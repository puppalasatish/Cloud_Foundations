"""Order storage with a transactional outbox.

The order row and the event describing it are written together (one lock here,
one DB transaction in real life). A relay then publishes outbox rows to the
broker. If publishing fails the row stays in the outbox and is retried, so we
never end up with "order saved but event lost".
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from common.broker import Broker

log = logging.getLogger("orders.outbox")


@dataclass
class OutboxEntry:
    id: str
    topic: str
    payload: dict[str, Any]
    attempts: int = 0


@dataclass
class OrderStore:
    orders: dict[str, dict[str, Any]] = field(default_factory=dict)
    outbox: list[OutboxEntry] = field(default_factory=list)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def save(self, order: dict[str, Any], event_type: str) -> None:
        async with self._lock:
            self.orders[order["id"]] = order
            self.outbox.append(
                OutboxEntry(
                    id=uuid.uuid4().hex,
                    topic=event_type,
                    payload={
                        "type": event_type,
                        "event_id": uuid.uuid4().hex,
                        "order_id": order["id"],
                        "book_id": order["book_id"],
                        "quantity": order["quantity"],
                        "occurred_at": time.time(),
                    },
                )
            )


class OutboxRelay:
    def __init__(self, store: OrderStore, broker: Broker, on_published=None) -> None:
        self.store = store
        self.broker = broker
        self.on_published = on_published
        self._lock = asyncio.Lock()

    async def flush(self) -> int:
        """Publish pending entries in order; stop at the first failure to keep ordering."""
        sent = 0
        async with self._lock:  # request path and background relay may both call flush()
            while self.store.outbox:
                entry = self.store.outbox[0]
                try:
                    await self.broker.publish(entry.topic, entry.payload)
                except Exception:
                    entry.attempts += 1
                    log.warning("outbox publish failed", extra={"topic": entry.topic})
                    break
                self.store.outbox.pop(0)
                sent += 1
                if self.on_published:
                    self.on_published(entry.topic)
        return sent

    async def run_forever(self, interval: float = 1.0) -> None:
        while True:
            await self.flush()
            await asyncio.sleep(interval)
