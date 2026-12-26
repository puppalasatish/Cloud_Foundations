"""orders-service: places and cancels orders.

Placing an order is a tiny saga:
  1. reserve stock in catalog-service (remote, idempotent)
  2. save the order + an outbox event locally
  3. relay publishes `order.created`
Cancelling runs the compensation: release the reservation, then emit `order.cancelled`.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from common.broker import Broker, broker_from_url
from common.config import Settings
from common.health import Lifecycle, add_health_routes
from common.idempotency import (
    IDEMPOTENCY_HEADER,
    IdempotencyConflict,
    IdempotencyStore,
    run_idempotent,
)
from common.logging_setup import configure_logging
from common.observability import Metrics, instrument
from common.resilience import BreakerState, CircuitBreaker

from .catalog_client import BookNotFound, CatalogClient, CatalogUnavailable, OutOfStock
from .store import OrderStore, OutboxRelay


class OrderRequest(BaseModel):
    book_id: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=10)
    customer: str = Field(min_length=1, max_length=64)


def create_app(
    settings: Settings | None = None,
    broker: Broker | None = None,
    catalog_transport: httpx.AsyncBaseTransport | None = None,
    retry_base_delay: float = 0.1,
    relay_interval: float = 1.0,
) -> FastAPI:
    settings = settings or Settings.from_env("orders")
    logger = configure_logging(settings.service_name, settings.log_level)
    metrics = Metrics(settings.service_name)
    broker = broker or broker_from_url(settings.broker_url, settings.broker_password)
    store = OrderStore()
    idempotency = IdempotencyStore(settings.idempotency_ttl_seconds)
    lifecycle = Lifecycle()

    def breaker_changed(state: BreakerState) -> None:
        metrics.breaker_open.labels(settings.service_name, "catalog").set(
            1 if state is BreakerState.OPEN else 0
        )
        logger.warning(
            "circuit breaker state change", extra={"dependency": "catalog", "state": state}
        )

    breaker = CircuitBreaker(
        "catalog",
        failure_threshold=settings.breaker_failure_threshold,
        reset_timeout=settings.breaker_reset_seconds,
        on_state_change=breaker_changed,
    )
    relay = OutboxRelay(
        store,
        broker,
        on_published=lambda topic: metrics.events.labels(settings.service_name, topic, "out").inc(),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.catalog = CatalogClient(
            settings.catalog_url,
            breaker,
            timeout=settings.http_timeout_seconds,
            retries=settings.http_retries,
            retry_base_delay=retry_base_delay,
            transport=catalog_transport,
        )
        await broker.start()
        relay_task = asyncio.create_task(relay.run_forever(relay_interval))
        lifecycle.started = True
        logger.info("startup complete", extra={"catalog_url": settings.catalog_url})
        yield
        lifecycle.draining = True
        relay_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await relay_task
        await relay.flush()  # best effort: don't strand events on shutdown
        await broker.stop()
        await app.state.catalog.aclose()
        logger.info("shutdown complete")

    app = FastAPI(title="orders-service", version="0.1.0", lifespan=lifespan)
    app.state.store = store
    app.state.breaker = breaker
    app.state.relay = relay
    instrument(app, metrics, logger)
    # Readiness only checks what this pod owns. If catalog is down we still serve
    # reads and return fast 503s on writes instead of being pulled from the Service.
    add_health_routes(app, lifecycle, {"broker": broker.healthy})

    def unavailable(detail: str) -> tuple[int, dict[str, Any]]:
        return 503, {"detail": detail, "retry_after_seconds": int(settings.breaker_reset_seconds)}

    @app.post("/orders", status_code=201)
    async def place_order(
        body: OrderRequest,
        idempotency_key: str | None = Header(default=None, alias=IDEMPOTENCY_HEADER),
    ) -> JSONResponse:
        if not idempotency_key:
            raise HTTPException(400, f"{IDEMPOTENCY_HEADER} header is required for POST /orders")

        async def action() -> tuple[int, Any]:
            order_id = f"o-{uuid.uuid4().hex[:12]}"
            try:
                reservation = await app.state.catalog.reserve(
                    body.book_id,
                    body.quantity,
                    order_id,
                    idempotency_key=f"reserve:{idempotency_key}",
                )
            except BookNotFound:
                return 404, {"detail": "book not found"}
            except OutOfStock:
                return 409, {"detail": "insufficient stock", "book_id": body.book_id}
            except CatalogUnavailable as exc:
                logger.warning("catalog unavailable", extra={"error": str(exc)})
                return unavailable("catalog temporarily unavailable, please retry")

            order = {
                "id": order_id,
                "status": "CONFIRMED",
                "reservation_id": reservation["reservation_id"],
                "created_at": time.time(),
                **body.model_dump(),
            }
            await store.save(order, "order.created")
            await relay.flush()
            logger.info("order placed", extra={"order_id": order_id, "book_id": body.book_id})
            return 201, order

        try:
            status, payload, replayed = await run_idempotent(
                idempotency, idempotency_key, body.model_dump(), action
            )
        except IdempotencyConflict:
            raise HTTPException(422, "Idempotency-Key reused with a different body") from None
        headers = {"Idempotent-Replayed": "true"} if replayed else {}
        if status == 503:
            headers["Retry-After"] = str(payload["retry_after_seconds"])
        return JSONResponse(payload, status_code=status, headers=headers)

    @app.get("/orders")
    async def list_orders() -> list[dict[str, Any]]:
        return list(store.orders.values())

    @app.get("/orders/{order_id}")
    async def get_order(order_id: str) -> dict[str, Any]:
        order = store.orders.get(order_id)
        if order is None:
            raise HTTPException(404, "order not found")
        return order

    @app.post("/orders/{order_id}/cancel")
    async def cancel_order(order_id: str) -> JSONResponse:
        order = store.orders.get(order_id)
        if order is None:
            raise HTTPException(404, "order not found")
        if order["status"] == "CANCELLED":
            return JSONResponse(order)  # cancelling twice is a no-op
        try:
            await app.state.catalog.release(order["reservation_id"])
        except CatalogUnavailable:
            status, payload = unavailable("could not release stock, please retry")
            return JSONResponse(payload, status_code=status)
        updated = {**order, "status": "CANCELLED"}
        await store.save(updated, "order.cancelled")
        await relay.flush()
        logger.info("order cancelled", extra={"order_id": order_id})
        return JSONResponse(updated)

    @app.get("/dependencies")
    async def dependencies() -> dict[str, Any]:
        return {"catalog": {"circuit": breaker.state.value, "url": settings.catalog_url}}

    return app


app = create_app()
