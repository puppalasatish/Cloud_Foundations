import httpx
import pytest
from fastapi.testclient import TestClient

from common.config import Settings
from gateway.main import RateLimiter, create_app


class Upstreams:
    """Fake catalog + orders behind one MockTransport, routed by host."""

    def __init__(self) -> None:
        self.seen: list[httpx.Request] = []
        self.orders_status = 201
        self.catalog_failures = 0
        self.catalog_raise: Exception | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        host, path = request.url.host, request.url.path
        if host == "catalog":
            if self.catalog_raise:
                raise self.catalog_raise
            if self.catalog_failures > 0:
                self.catalog_failures -= 1
                return httpx.Response(503, json={"detail": "busy"})
            if path == "/readyz":
                return httpx.Response(200, json={"status": "ready"})
            if path == "/books":
                return httpx.Response(200, json=[{"id": "b-001"}])
            return httpx.Response(404, json={"detail": "book not found"})
        if host == "orders":
            if path == "/readyz":
                return httpx.Response(503, json={"status": "not_ready"})
            if request.method == "POST" and path == "/orders":
                return httpx.Response(self.orders_status, json={"id": "o-1"})
        return httpx.Response(404)


@pytest.fixture
def upstreams():
    return Upstreams()


def make_client(upstreams, **overrides):
    cfg = Settings(
        service_name="gateway",
        catalog_url="http://catalog",
        orders_url="http://orders",
        **{"http_retries": 2, **overrides},
    )
    app = create_app(cfg, transport=httpx.MockTransport(upstreams.handler), retry_base_delay=0.001)
    return TestClient(app)


def test_routes_to_catalog_and_propagates_request_id(upstreams):
    with make_client(upstreams) as client:
        r = client.get("/api/books", headers={"X-Request-ID": "rid-42"})
        assert r.status_code == 200
        assert r.json() == [{"id": "b-001"}]
        assert r.headers["X-Request-ID"] == "rid-42"
        assert client.get("/api/books/missing").status_code == 404
        assert client.get("/api/unknown").status_code == 404
    assert upstreams.seen[0].headers["X-Request-ID"] == "rid-42"
    assert upstreams.seen[0].url.path == "/books"


def test_forwards_idempotency_key_to_orders(upstreams):
    with make_client(upstreams) as client:
        r = client.post(
            "/api/orders",
            json={"book_id": "b-001", "quantity": 1, "customer": "sam"},
            headers={"Idempotency-Key": "abc"},
        )
        assert r.status_code == 201
    assert upstreams.seen[-1].headers["Idempotency-Key"] == "abc"


def test_get_is_retried_on_503(upstreams):
    upstreams.catalog_failures = 2
    with make_client(upstreams) as client:
        assert client.get("/api/books").status_code == 200
    assert len(upstreams.seen) == 3


def test_post_without_idempotency_key_is_not_retried(upstreams):
    upstreams.orders_status = 503
    with make_client(upstreams) as client:
        r = client.post("/api/orders", json={})
        assert r.status_code == 503
    assert len(upstreams.seen) == 1


def test_timeouts_and_connection_errors_map_to_504_and_502(upstreams):
    with make_client(upstreams, http_retries=0) as client:
        upstreams.catalog_raise = httpx.ReadTimeout("slow")
        assert client.get("/api/books").status_code == 504
        upstreams.catalog_raise = httpx.ConnectError("refused")
        assert client.get("/api/books").status_code == 502


def test_breaker_opens_per_upstream(upstreams):
    upstreams.catalog_raise = httpx.ConnectError("refused")
    with make_client(upstreams, http_retries=0, breaker_failure_threshold=2) as client:
        client.get("/api/books")
        client.get("/api/books")
        r = client.get("/api/books")
        assert r.status_code == 503
        assert "circuit open" in r.json()["detail"]
        assert client.app.state.breakers["orders"].state == "closed"


def test_rate_limit_returns_429(upstreams):
    with make_client(upstreams, rate_limit_per_second=0.001, rate_limit_burst=2) as client:
        codes = [client.get("/api/books").status_code for _ in range(3)]
        assert codes == [200, 200, 429]
        assert client.get("/healthz").status_code == 200  # health is never rate limited


def test_status_aggregates_upstream_readiness(upstreams):
    with make_client(upstreams) as client:
        r = client.get("/api/status")
        assert r.status_code == 503
        body = r.json()
        assert body["status"] == "degraded"
        assert body["upstreams"]["catalog"]["ready"] is True
        assert body["upstreams"]["orders"]["ready"] is False


def test_rate_limiter_is_per_client():
    limiter = RateLimiter(rate=0.001, burst=1)
    assert limiter.allow("a")
    assert not limiter.allow("a")
    assert limiter.allow("b")
