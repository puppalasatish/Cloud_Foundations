import json

import httpx
import pytest
from fastapi.testclient import TestClient

from common.broker import InMemoryBroker
from common.config import Settings
from orders.main import create_app


class FakeCatalog:
    """Stand-in for catalog-service, plugged in via httpx.MockTransport."""

    def __init__(self) -> None:
        self.stock = {"b-001": 2}
        self.reservations: dict[str, str] = {}
        self.by_key: dict[str, dict] = {}
        self.fail_next = 0
        self.calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        self.last_request_id = request.headers.get("X-Request-ID")
        if self.fail_next > 0:
            self.fail_next -= 1
            return httpx.Response(503, json={"detail": "busy"})
        if request.method == "POST":
            key = request.headers.get("Idempotency-Key")
            if key in self.by_key:
                return httpx.Response(201, json=self.by_key[key])
            book_id = request.url.path.split("/")[2]
            qty = json.loads(request.content)["quantity"]
            if book_id not in self.stock:
                return httpx.Response(404, json={"detail": "book not found"})
            if self.stock[book_id] < qty:
                return httpx.Response(409, json={"detail": "insufficient stock"})
            self.stock[book_id] -= qty
            rid = f"r-{len(self.reservations) + 1}"
            self.reservations[rid] = book_id
            body = {"reservation_id": rid, "book_id": book_id, "quantity": qty}
            self.by_key[key] = body
            return httpx.Response(201, json=body)
        if request.method == "DELETE":
            rid = request.url.path.split("/")[-1]
            if rid in self.reservations:
                self.stock[self.reservations.pop(rid)] += 1
            return httpx.Response(204)
        return httpx.Response(405)


@pytest.fixture
def catalog():
    return FakeCatalog()


@pytest.fixture
def broker():
    return InMemoryBroker()


def make_client(catalog, broker, **settings):
    cfg = Settings(service_name="orders", **{"http_retries": 2, **settings})
    app = create_app(
        cfg,
        broker=broker,
        catalog_transport=httpx.MockTransport(catalog.handler),
        retry_base_delay=0.001,
        relay_interval=60,
    )
    return TestClient(app)


ORDER = {"book_id": "b-001", "quantity": 1, "customer": "sam"}


def test_place_order_reserves_stock_and_publishes_event(catalog, broker):
    with make_client(catalog, broker) as client:
        r = client.post(
            "/orders", json=ORDER, headers={"Idempotency-Key": "k1", "X-Request-ID": "rid-7"}
        )
        assert r.status_code == 201
        order = r.json()
        assert order["status"] == "CONFIRMED"
        assert client.get(f"/orders/{order['id']}").json()["id"] == order["id"]
    assert catalog.stock["b-001"] == 1
    assert catalog.last_request_id == "rid-7"  # correlation id crosses the service hop
    assert [t for t, _ in broker.published] == ["order.created"]
    assert broker.published[0][1]["order_id"] == order["id"]


def test_idempotency_key_is_required(catalog, broker):
    with make_client(catalog, broker) as client:
        assert client.post("/orders", json=ORDER).status_code == 400


def test_client_retry_with_same_key_does_not_double_order(catalog, broker):
    with make_client(catalog, broker) as client:
        h = {"Idempotency-Key": "same"}
        a = client.post("/orders", json=ORDER, headers=h)
        b = client.post("/orders", json=ORDER, headers=h)
        assert a.json() == b.json()
        assert b.headers["Idempotent-Replayed"] == "true"
        assert len(client.get("/orders").json()) == 1
    assert catalog.stock["b-001"] == 1
    assert len(broker.published) == 1


def test_out_of_stock_and_unknown_book(catalog, broker):
    with make_client(catalog, broker) as client:
        big = {**ORDER, "quantity": 5}
        assert client.post("/orders", json=big, headers={"Idempotency-Key": "a"}).status_code == 409
        unknown = {**ORDER, "book_id": "zzz"}
        r = client.post("/orders", json=unknown, headers={"Idempotency-Key": "b"})
        assert r.status_code == 404
    assert broker.published == []


def test_transient_catalog_errors_are_retried(catalog, broker):
    catalog.fail_next = 2
    with make_client(catalog, broker) as client:
        r = client.post("/orders", json=ORDER, headers={"Idempotency-Key": "k"})
        assert r.status_code == 201
    assert catalog.calls == 3


def test_circuit_breaker_opens_and_fails_fast(catalog, broker):
    catalog.fail_next = 100
    with make_client(catalog, broker, breaker_failure_threshold=3, http_retries=0) as client:
        for i in range(3):
            r = client.post("/orders", json=ORDER, headers={"Idempotency-Key": f"x{i}"})
            assert r.status_code == 503
        calls_before = catalog.calls
        r = client.post("/orders", json=ORDER, headers={"Idempotency-Key": "fast"})
        assert r.status_code == 503
        assert "Retry-After" in r.headers
        assert catalog.calls == calls_before  # short-circuited, catalog not called
        assert client.get("/dependencies").json()["catalog"]["circuit"] == "open"
        assert (
            'circuit_breaker_open{dependency="catalog",service="orders"} 1.0'
            in client.get("/metrics").text
        )


def test_cancel_runs_compensation_and_emits_event(catalog, broker):
    with make_client(catalog, broker) as client:
        order = client.post("/orders", json=ORDER, headers={"Idempotency-Key": "c"}).json()
        r = client.post(f"/orders/{order['id']}/cancel")
        assert r.json()["status"] == "CANCELLED"
        assert client.post(f"/orders/{order['id']}/cancel").json()["status"] == "CANCELLED"
    assert catalog.stock["b-001"] == 2
    assert [t for t, _ in broker.published] == ["order.created", "order.cancelled"]


def test_outbox_keeps_events_when_broker_is_down(catalog):
    class FlakyBroker(InMemoryBroker):
        down = True

        async def publish(self, topic, event):
            if self.down:
                raise ConnectionError("broker down")
            await super().publish(topic, event)

    broker = FlakyBroker()
    with make_client(catalog, broker) as client:
        r = client.post("/orders", json=ORDER, headers={"Idempotency-Key": "o"})
        assert r.status_code == 201  # the order is not lost because the broker is down
        relay = client.app.state.relay
        assert len(client.app.state.store.outbox) == 1
        broker.down = False
        assert client.portal.call(relay.flush) == 1
    assert [t for t, _ in broker.published] == ["order.created"]
