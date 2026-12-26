"""A minimal publish/subscribe abstraction.

``InMemoryBroker`` is the default and is what the tests use. ``RedisBroker``
uses Redis pub/sub so separate containers can exchange events. Swapping in
Kafka/NATS/SQS would only mean adding another implementation.
"""

from __future__ import annotations

import asyncio
import json
import logging
from abc import ABC, abstractmethod
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any

Handler = Callable[[dict[str, Any]], Awaitable[None]]
log = logging.getLogger("broker")


class Broker(ABC):
    def __init__(self) -> None:
        self._handlers: dict[str, list[Handler]] = defaultdict(list)

    def subscribe(self, topic: str, handler: Handler) -> None:
        self._handlers[topic].append(handler)

    async def _dispatch(self, topic: str, event: dict[str, Any]) -> None:
        for handler in self._handlers.get(topic, []):
            try:
                await handler(event)
            except Exception:  # one bad consumer must not break the others
                log.exception("event handler failed", extra={"topic": topic})

    @abstractmethod
    async def publish(self, topic: str, event: dict[str, Any]) -> None: ...

    async def start(self) -> None:
        """Optional hook: open connections, start consumers."""
        return None

    async def stop(self) -> None:
        """Optional hook: close connections."""
        return None

    async def healthy(self) -> bool:
        return True


class InMemoryBroker(Broker):
    """Delivers events to handlers in the same process, in order."""

    def __init__(self) -> None:
        super().__init__()
        self.published: list[tuple[str, dict[str, Any]]] = []

    async def publish(self, topic: str, event: dict[str, Any]) -> None:
        self.published.append((topic, event))
        await self._dispatch(topic, event)


class RedisBroker(Broker):
    """Redis pub/sub. Fire-and-forget: fine for a demo, not a durable log."""

    def __init__(self, url: str, password: str | None = None) -> None:
        super().__init__()
        self.url = url
        self._password = password or None
        self._redis = None
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        import redis.asyncio as redis  # optional dependency, imported lazily

        self._redis = redis.from_url(self.url, password=self._password, decode_responses=True)
        if self._handlers:
            self._task = asyncio.create_task(self._listen_forever())

    async def _listen_forever(self) -> None:
        # Pub/sub drops messages while disconnected; resubscribe and carry on.
        while True:
            try:
                pubsub = self._redis.pubsub()
                await pubsub.subscribe(*self._handlers.keys())
                await self._listen(pubsub)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("redis subscription lost, retrying in 1s")
                await asyncio.sleep(1)

    async def _listen(self, pubsub) -> None:
        async for message in pubsub.listen():
            if message.get("type") != "message":
                continue
            try:
                event = json.loads(message["data"])
            except (TypeError, ValueError):
                log.warning("dropping malformed event")
                continue
            await self._dispatch(message["channel"], event)

    async def publish(self, topic: str, event: dict[str, Any]) -> None:
        await self._redis.publish(topic, json.dumps(event))

    async def healthy(self) -> bool:
        try:
            return bool(await self._redis.ping())
        except Exception:
            return False

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
        if self._redis is not None:
            await self._redis.aclose()


def broker_from_url(url: str, password: str | None = None) -> Broker:
    if url.startswith(("redis://", "rediss://")):
        return RedisBroker(url, password)
    if url.startswith("memory://"):
        return InMemoryBroker()
    raise ValueError(f"unsupported BROKER_URL scheme: {url}")
