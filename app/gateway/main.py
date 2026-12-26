"""gateway: the single public entry point.

Responsibilities kept small on purpose:
  * route /api/books|stats -> catalog, /api/orders -> orders
  * per-client rate limiting (token bucket) -> 429
  * timeouts, retries (only for safe requests) and one circuit breaker per upstream
  * request-id propagation so one request can be followed across services
  * /api/status aggregates upstream readiness
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from common.config import Settings
from common.health import Lifecycle, add_health_routes
from common.idempotency import IDEMPOTENCY_HEADER
from common.logging_setup import configure_logging, request_id_var
from common.observability import REQUEST_ID_HEADER, Metrics, instrument
from common.resilience import (
    BreakerState,
    CircuitBreaker,
    CircuitOpenError,
    TokenBucket,
    retry_async,
)

ROUTES = {"books": "catalog", "stats": "catalog", "orders": "orders"}
FORWARDED_HEADERS = ("content-type", "accept", IDEMPOTENCY_HEADER.lower())
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
MAX_TRACKED_CLIENTS = 10_000


class RateLimiter:
    """One token bucket per client, with LRU eviction so memory stays bounded."""

    def __init__(self, rate: float, burst: int) -> None:
        self.rate = rate
        self.burst = burst
        self._buckets: OrderedDict[str, TokenBucket] = OrderedDict()

    def allow(self, client: str) -> bool:
        bucket = self._buckets.pop(client, None) or TokenBucket(self.rate, self.burst)
        self._buckets[client] = bucket
        if len(self._buckets) > MAX_TRACKED_CLIENTS:
            self._buckets.popitem(last=False)
        return bucket.try_acquire()


def create_app(
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    retry_base_delay: float = 0.1,
) -> FastAPI:
    settings = settings or Settings.from_env("gateway")
    logger = configure_logging(settings.service_name, settings.log_level)
    metrics = Metrics(settings.service_name)
    lifecycle = Lifecycle()
    limiter = RateLimiter(settings.rate_limit_per_second, settings.rate_limit_burst)
    upstream_urls = {"catalog": settings.catalog_url, "orders": settings.orders_url}

    def make_breaker(name: str) -> CircuitBreaker:
        def changed(state: BreakerState) -> None:
            metrics.breaker_open.labels(settings.service_name, name).set(
                1 if state is BreakerState.OPEN else 0
            )
            logger.warning(
                "circuit breaker state change", extra={"dependency": name, "state": state}
            )

        return CircuitBreaker(
            name,
            failure_threshold=settings.breaker_failure_threshold,
            reset_timeout=settings.breaker_reset_seconds,
            on_state_change=changed,
        )

    breakers = {name: make_breaker(name) for name in upstream_urls}
    clients: dict[str, httpx.AsyncClient] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        timeout = httpx.Timeout(settings.http_timeout_seconds, connect=1.0)
        limits = httpx.Limits(max_connections=100, max_keepalive_connections=20)
        for name, url in upstream_urls.items():
            clients[name] = httpx.AsyncClient(
                base_url=url, timeout=timeout, limits=limits, transport=transport
            )
        lifecycle.started = True
        logger.info("startup complete", extra={"upstreams": upstream_urls})
        yield
        lifecycle.draining = True
        for client in clients.values():
            await client.aclose()

    app = FastAPI(title="bookshelf-gateway", version="0.1.0", lifespan=lifespan)
    app.state.breakers = breakers

    @app.middleware("http")
    async def rate_limit(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            client = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (
                request.client.host if request.client else "unknown"
            )
            if not limiter.allow(client):
                return JSONResponse(
                    {"detail": "rate limit exceeded"}, status_code=429, headers={"Retry-After": "1"}
                )
        return await call_next(request)

    # Registered after rate_limit so it wraps it: 429s are logged and counted too.
    instrument(app, metrics, logger)
    add_health_routes(app, lifecycle, {})

    async def forward(upstream: str, method: str, path: str, request: Request) -> Response:
        headers = {k: v for k, v in request.headers.items() if k.lower() in FORWARDED_HEADERS}
        headers[REQUEST_ID_HEADER] = request_id_var.get()
        body = await request.body()
        # Retrying a POST without an idempotency key could create duplicates.
        can_retry = method in SAFE_METHODS or IDEMPOTENCY_HEADER.lower() in headers
        client, breaker = clients[upstream], breakers[upstream]

        async def attempt() -> httpx.Response:
            resp = await client.request(
                method, path, params=request.query_params, content=body, headers=headers
            )
            if resp.status_code in (502, 503, 504):
                resp.raise_for_status()
            return resp

        try:
            resp = await retry_async(
                lambda: breaker.call(attempt),
                retries=settings.http_retries if can_retry else 0,
                base_delay=retry_base_delay,
            )
        except CircuitOpenError:
            return JSONResponse(
                {"detail": f"{upstream} unavailable (circuit open)"},
                status_code=503,
                headers={"Retry-After": str(int(settings.breaker_reset_seconds))},
            )
        except httpx.HTTPStatusError as exc:
            resp = exc.response
        except httpx.TimeoutException:
            return JSONResponse({"detail": f"{upstream} timed out"}, status_code=504)
        except httpx.TransportError:
            return JSONResponse({"detail": f"{upstream} unreachable"}, status_code=502)

        passthrough = {
            k: v
            for k, v in resp.headers.items()
            if k.lower() in ("content-type", "retry-after", "idempotent-replayed")
        }
        return Response(resp.content, status_code=resp.status_code, headers=passthrough)

    # Declared before the catch-all proxy route so it is matched first.
    @app.get("/api/status")
    async def status() -> JSONResponse:
        async def probe(name: str) -> tuple[str, dict[str, Any]]:
            try:
                r = await clients[name].get("/readyz", timeout=1.0)
                return name, {"ready": r.status_code == 200, "circuit": breakers[name].state}
            except httpx.HTTPError as exc:
                return name, {"ready": False, "error": type(exc).__name__}

        results = dict(await asyncio.gather(*(probe(n) for n in upstream_urls)))
        all_ready = all(r["ready"] for r in results.values())
        return JSONResponse(
            {"status": "ok" if all_ready else "degraded", "upstreams": results},
            status_code=200 if all_ready else 503,
        )

    @app.api_route("/api/{resource}", methods=["GET", "POST"])
    @app.api_route("/api/{resource}/{rest:path}", methods=["GET", "POST", "DELETE"])
    async def proxy(resource: str, request: Request, rest: str = "") -> Response:
        upstream = ROUTES.get(resource)
        if upstream is None:
            return JSONResponse({"detail": "not found"}, status_code=404)
        path = f"/{resource}/{rest}" if rest else f"/{resource}"
        return await forward(upstream, request.method, path, request)

    return app


app = create_app()
