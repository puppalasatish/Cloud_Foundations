import asyncio

import pytest
from fastapi.testclient import TestClient

from catalog.main import create_app
from common.broker import InMemoryBroker
from common.config import Settings


@pytest.fixture
def broker():
    return InMemoryBroker()


@pytest.fixture
def client(broker):
    app = create_app(Settings(service_name="catalog"), broker=broker)
    with TestClient(app) as c:
        yield c


def test_health_and_readiness(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    ready = client.get("/readyz")
    assert ready.status_code == 200
    assert ready.json()["checks"]["broker"] is True


def test_list_and_get_books(client):
    books = client.get("/books").json()
    assert {b["id"] for b in books} >= {"b-001", "b-002"}
    assert client.get("/books/b-001").json()["title"] == "Designing Small Services"
    assert client.get("/books/nope").status_code == 404


def test_reserve_decrements_stock_and_rejects_oversell(client):
    r = client.post("/books/b-002/reservations", json={"quantity": 2})
    assert r.status_code == 201
    assert r.json()["remaining_stock"] == 1

    r = client.post("/books/b-002/reservations", json={"quantity": 2})
    assert r.status_code == 409
    assert client.get("/books/b-002").json()["stock"] == 1


def test_reservation_is_idempotent(client):
    headers = {"Idempotency-Key": "order-123"}
    first = client.post("/books/b-001/reservations", json={"quantity": 1}, headers=headers)
    second = client.post("/books/b-001/reservations", json={"quantity": 1}, headers=headers)

    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    assert second.headers["Idempotent-Replayed"] == "true"
    assert client.get("/books/b-001").json()["stock"] == 4  # reserved once, not twice

    conflict = client.post("/books/b-001/reservations", json={"quantity": 3}, headers=headers)
    assert conflict.status_code == 422


def test_release_restores_stock_and_is_idempotent(client):
    res = client.post("/books/b-003/reservations", json={"quantity": 4}).json()
    assert client.get("/books/b-003").json()["stock"] == 6
    assert client.delete(f"/reservations/{res['reservation_id']}").status_code == 204
    assert client.delete(f"/reservations/{res['reservation_id']}").status_code == 204
    assert client.get("/books/b-003").json()["stock"] == 10


def test_validation_rejects_bad_quantity(client):
    assert client.post("/books/b-001/reservations", json={"quantity": 0}).status_code == 422


def test_order_events_feed_top_books_read_model(client, broker):
    async def emit():
        await broker.publish(
            "order.created", {"type": "order.created", "book_id": "b-003", "quantity": 2}
        )
        await broker.publish(
            "order.created", {"type": "order.created", "book_id": "b-001", "quantity": 1}
        )
        await broker.publish(
            "order.cancelled", {"type": "order.cancelled", "book_id": "b-001", "quantity": 1}
        )

    asyncio.run(emit())
    assert client.get("/stats/top-books").json() == [{"book_id": "b-003", "sold": 2}]


def test_metrics_and_request_id(client):
    r = client.get("/books", headers={"X-Request-ID": "trace-me"})
    assert r.headers["X-Request-ID"] == "trace-me"
    body = client.get("/metrics").text
    assert 'http_requests_total{method="GET",route="/books",service="catalog",status="200"}' in body
