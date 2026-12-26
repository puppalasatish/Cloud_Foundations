import asyncio
import json
import logging

import httpx
import pytest

from common.broker import InMemoryBroker, RedisBroker, broker_from_url
from common.idempotency import (
    IdempotencyConflict,
    IdempotencyStore,
    fingerprint,
    run_idempotent,
)
from common.logging_setup import JsonFormatter, request_id_var
from common.resilience import (
    BreakerState,
    CircuitBreaker,
    CircuitOpenError,
    TokenBucket,
    is_retryable,
    retry_async,
)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


async def _no_sleep(_: float) -> None:
    return None


# --- circuit breaker -------------------------------------------------------


def test_breaker_opens_after_threshold_and_fails_fast():
    clock = FakeClock()
    breaker = CircuitBreaker("dep", failure_threshold=2, reset_timeout=10, clock=clock)

    async def boom():
        raise httpx.ConnectError("down")

    for _ in range(2):
        with pytest.raises(httpx.ConnectError):
            asyncio.run(breaker.call(boom))
    assert breaker.state is BreakerState.OPEN

    async def ok():
        return "fine"

    with pytest.raises(CircuitOpenError):
        asyncio.run(breaker.call(ok))


def test_breaker_half_open_trial_closes_on_success_and_reopens_on_failure():
    clock = FakeClock()
    changes = []
    breaker = CircuitBreaker(
        "dep", failure_threshold=1, reset_timeout=5, clock=clock, on_state_change=changes.append
    )
    breaker.record_failure()
    assert breaker.state is BreakerState.OPEN

    clock.now = 5
    assert breaker.state is BreakerState.HALF_OPEN
    assert breaker.allow() is True
    assert breaker.allow() is False  # only one trial call at a time
    breaker.record_failure()
    assert breaker.state is BreakerState.OPEN

    clock.now = 11
    assert breaker.allow() is True
    breaker.record_success()
    assert breaker.state is BreakerState.CLOSED
    assert changes == [
        BreakerState.OPEN,
        BreakerState.HALF_OPEN,
        BreakerState.OPEN,
        BreakerState.HALF_OPEN,
        BreakerState.CLOSED,
    ]


# --- retry -------------------------------------------------------------------


def test_retry_recovers_from_transient_errors():
    calls = {"n": 0}

    async def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise httpx.ReadTimeout("slow")
        return "ok"

    assert asyncio.run(retry_async(flaky, retries=2, sleep=_no_sleep)) == "ok"
    assert calls["n"] == 3


def test_retry_gives_up_and_skips_non_retryable_errors():
    calls = {"n": 0}

    async def bad_request():
        calls["n"] += 1
        raise ValueError("not transient")

    with pytest.raises(ValueError):
        asyncio.run(retry_async(bad_request, retries=5, sleep=_no_sleep))
    assert calls["n"] == 1


def test_is_retryable_status_codes():
    req = httpx.Request("GET", "http://x")
    err503 = httpx.HTTPStatusError("x", request=req, response=httpx.Response(503, request=req))
    err404 = httpx.HTTPStatusError("x", request=req, response=httpx.Response(404, request=req))
    assert is_retryable(err503)
    assert not is_retryable(err404)


# --- token bucket ------------------------------------------------------------


def test_token_bucket_refills_over_time():
    clock = FakeClock()
    bucket = TokenBucket(rate=2, burst=2, clock=clock)
    assert bucket.try_acquire() and bucket.try_acquire()
    assert not bucket.try_acquire()
    clock.now = 0.5  # 0.5s * 2 tokens/s = 1 token
    assert bucket.try_acquire()
    assert not bucket.try_acquire()


# --- idempotency -------------------------------------------------------------


def test_idempotency_store_replays_and_detects_conflicts():
    clock = FakeClock()
    store = IdempotencyStore(ttl_seconds=10, clock=clock)
    fp = fingerprint({"book_id": "b1", "quantity": 1})
    store.put("k1", fp, 201, {"id": "o1"})

    assert store.get("k1", fp).body == {"id": "o1"}
    with pytest.raises(IdempotencyConflict):
        store.get("k1", fingerprint({"book_id": "b1", "quantity": 2}))

    clock.now = 11
    assert store.get("k1", fp) is None


def test_run_idempotent_executes_once_and_does_not_cache_server_errors():
    store = IdempotencyStore()
    calls = {"n": 0}

    async def action():
        calls["n"] += 1
        return 201, {"n": calls["n"]}

    first = asyncio.run(run_idempotent(store, "k", {"a": 1}, action))
    again = asyncio.run(run_idempotent(store, "k", {"a": 1}, action))
    assert first == (201, {"n": 1}, False)
    assert again == (201, {"n": 1}, True)
    assert calls["n"] == 1

    async def failing():
        calls["n"] += 1
        return 503, {"error": "busy"}

    asyncio.run(run_idempotent(store, "k2", {}, failing))
    asyncio.run(run_idempotent(store, "k2", {}, failing))
    assert calls["n"] == 3


# --- broker ------------------------------------------------------------------


def test_in_memory_broker_delivers_and_isolates_failing_handlers():
    broker = InMemoryBroker()
    seen = []

    async def bad(_):
        raise RuntimeError("consumer bug")

    async def good(event):
        seen.append(event)

    broker.subscribe("order.created", bad)
    broker.subscribe("order.created", good)
    asyncio.run(broker.publish("order.created", {"id": "o1"}))
    asyncio.run(broker.publish("other.topic", {"id": "x"}))

    assert seen == [{"id": "o1"}]
    assert len(broker.published) == 2


def test_broker_from_url():
    assert isinstance(broker_from_url("memory://"), InMemoryBroker)
    assert isinstance(broker_from_url("redis://redis:6379/0"), RedisBroker)
    with pytest.raises(ValueError):
        broker_from_url("kafka://nope")


def test_redis_broker_round_trip(monkeypatch):
    fakeredis = pytest.importorskip("fakeredis")
    import redis.asyncio

    server = fakeredis.FakeServer()
    monkeypatch.setattr(
        redis.asyncio, "from_url", lambda url, **kw: fakeredis.FakeAsyncRedis(server=server, **kw)
    )

    async def scenario():
        consumer, producer = RedisBroker("redis://test"), RedisBroker("redis://test")
        received = []

        async def handler(event):
            received.append(event)

        consumer.subscribe("order.created", handler)
        await consumer.start()
        await producer.start()
        try:
            for _ in range(50):  # pub/sub only delivers once the subscription is live
                await producer.publish("order.created", {"order_id": "o1"})
                await asyncio.sleep(0.02)
                if received:
                    break
            return received[0], await producer.healthy()
        finally:
            await consumer.stop()
            await producer.stop()

    assert asyncio.run(scenario()) == ({"order_id": "o1"}, True)


# --- logging -----------------------------------------------------------------


def test_json_formatter_includes_request_id_and_extras():
    token = request_id_var.set("abc123")
    try:
        record = logging.makeLogRecord(
            {"name": "t", "levelname": "INFO", "msg": "hello", "levelno": 20}
        )
        record.order_id = "o1"
        line = json.loads(JsonFormatter("svc").format(record))
    finally:
        request_id_var.reset(token)
    assert line["service"] == "svc"
    assert line["request_id"] == "abc123"
    assert line["order_id"] == "o1"
    assert line["msg"] == "hello"
