"""Idempotency-key store so clients can safely retry POST requests."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

IDEMPOTENCY_HEADER = "Idempotency-Key"


class IdempotencyConflict(Exception):
    """Same key reused with a different request body."""


@dataclass
class StoredResponse:
    fingerprint: str
    status_code: int
    body: Any
    expires_at: float


def fingerprint(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, default=str).encode()
    return hashlib.sha256(raw).hexdigest()


class IdempotencyStore:
    """In-memory store. In production this would live in Redis or the service DB,
    ideally written in the same transaction as the business change."""

    def __init__(self, ttl_seconds: float = 3600.0, clock: Callable[[], float] = time.time):
        self.ttl = ttl_seconds
        self._clock = clock
        self._items: dict[str, StoredResponse] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def lock(self, key: str) -> asyncio.Lock:
        return self._locks.setdefault(key, asyncio.Lock())

    def get(self, key: str, fp: str) -> StoredResponse | None:
        item = self._items.get(key)
        if item is None:
            return None
        if item.expires_at < self._clock():
            self._items.pop(key, None)
            self._locks.pop(key, None)
            return None
        if item.fingerprint != fp:
            raise IdempotencyConflict(key)
        return item

    def put(self, key: str, fp: str, status_code: int, body: Any) -> None:
        self._items[key] = StoredResponse(fp, status_code, body, self._clock() + self.ttl)


async def run_idempotent(
    store: IdempotencyStore,
    key: str | None,
    payload: Any,
    action: Callable[[], Awaitable[tuple[int, Any]]],
) -> tuple[int, Any, bool]:
    """Execute ``action`` at most once per key. Returns (status, body, replayed).

    Server errors (5xx) are not cached so the client can retry them.
    Raises ``IdempotencyConflict`` if the key is reused with a different payload.
    """
    if not key:
        status, body = await action()
        return status, body, False
    fp = fingerprint(payload)
    async with store.lock(key):
        existing = store.get(key, fp)
        if existing is not None:
            return existing.status_code, existing.body, True
        status, body = await action()
        if status < 500:
            store.put(key, fp, status, body)
        return status, body, False
