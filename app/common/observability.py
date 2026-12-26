"""Prometheus metrics + request middleware shared by all services."""

from __future__ import annotations

import logging
import time
import uuid

from fastapi import FastAPI, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

from .logging_setup import request_id_var

REQUEST_ID_HEADER = "X-Request-ID"
QUIET_PATHS = {"/metrics", "/healthz", "/readyz"}


class Metrics:
    """One registry per app instance so tests can build many apps safely."""

    def __init__(self, service: str) -> None:
        self.service = service
        self.registry = CollectorRegistry()
        self.requests = Counter(
            "http_requests_total",
            "HTTP requests handled",
            ["service", "method", "route", "status"],
            registry=self.registry,
        )
        self.latency = Histogram(
            "http_request_duration_seconds",
            "HTTP request latency",
            ["service", "method", "route"],
            buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
            registry=self.registry,
        )
        self.in_flight = Gauge(
            "http_requests_in_flight",
            "Requests currently being served",
            ["service"],
            registry=self.registry,
        )
        self.events = Counter(
            "events_total",
            "Domain events published or consumed",
            ["service", "topic", "direction"],
            registry=self.registry,
        )
        self.breaker_open = Gauge(
            "circuit_breaker_open",
            "1 when the circuit breaker to a dependency is open",
            ["service", "dependency"],
            registry=self.registry,
        )

    def render(self) -> Response:
        return Response(generate_latest(self.registry), media_type=CONTENT_TYPE_LATEST)


def instrument(app: FastAPI, metrics: Metrics, logger: logging.Logger) -> None:
    """Attach request-id propagation, access logging and RED metrics."""

    @app.middleware("http")
    async def _observe(request: Request, call_next):
        rid = request.headers.get(REQUEST_ID_HEADER) or uuid.uuid4().hex
        token = request_id_var.set(rid)
        metrics.in_flight.labels(metrics.service).inc()
        start = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers[REQUEST_ID_HEADER] = rid
            return response
        finally:
            elapsed = time.perf_counter() - start
            # Route template (e.g. /books/{book_id}) keeps label cardinality bounded.
            route = getattr(request.scope.get("route"), "path", "unmatched")
            metrics.in_flight.labels(metrics.service).dec()
            metrics.requests.labels(metrics.service, request.method, route, str(status)).inc()
            metrics.latency.labels(metrics.service, request.method, route).observe(elapsed)
            if route not in QUIET_PATHS:
                logger.info(
                    "request",
                    extra={
                        "method": request.method,
                        "path": request.url.path,
                        "status": status,
                        "duration_ms": round(elapsed * 1000, 2),
                    },
                )
            request_id_var.reset(token)

    @app.get("/metrics", include_in_schema=False)
    async def _metrics() -> Response:
        return metrics.render()
