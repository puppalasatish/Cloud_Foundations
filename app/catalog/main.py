"""catalog-service: owns books and stock.

Endpoints
  GET  /books                                  list books
  GET  /books/{book_id}                        one book
  POST /books/{book_id}/reservations           reserve stock (idempotent via Idempotency-Key)
  DELETE /reservations/{reservation_id}        release stock (saga compensation)
  GET  /stats/top-books                        read model built from order events
"""

from __future__ import annotations

import asyncio
import uuid
from collections import Counter
from contextlib import asynccontextmanager
from typing import Any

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

# (id, title, author, price, stock)
_SEED = [
    ("b-001", "Designing Small Services", "A. Rao", 29.0, 5),
    ("b-002", "Containers by Example", "M. Iyer", 24.5, 3),
    ("b-003", "Kubernetes Field Notes", "K. Shah", 32.0, 10),
    ("b-004", "Observability Basics", "R. Nair", 19.0, 0),
]
SEED_BOOKS = [
    dict(zip(("id", "title", "author", "price", "stock"), row, strict=True)) for row in _SEED
]


class Book(BaseModel):
    id: str
    title: str
    author: str
    price: float
    stock: int


class ReservationRequest(BaseModel):
    quantity: int = Field(gt=0, le=10)
    order_id: str | None = None


class Reservation(BaseModel):
    reservation_id: str
    book_id: str
    quantity: int
    remaining_stock: int


class CatalogStore:
    """In-memory repository. The lock keeps check-then-decrement atomic."""

    def __init__(self, books: list[dict[str, Any]]) -> None:
        self.books = {b["id"]: Book(**b) for b in books}
        self.reservations: dict[str, Reservation] = {}
        self.sales: Counter[str] = Counter()
        self._lock = asyncio.Lock()

    async def reserve(self, book_id: str, quantity: int) -> Reservation:
        async with self._lock:
            book = self.books.get(book_id)
            if book is None:
                raise KeyError(book_id)
            if book.stock < quantity:
                raise ValueError("insufficient stock")
            book.stock -= quantity
            res = Reservation(
                reservation_id=f"r-{uuid.uuid4().hex[:12]}",
                book_id=book_id,
                quantity=quantity,
                remaining_stock=book.stock,
            )
            self.reservations[res.reservation_id] = res
            return res

    async def release(self, reservation_id: str) -> Reservation | None:
        async with self._lock:
            res = self.reservations.pop(reservation_id, None)
            if res is not None:
                self.books[res.book_id].stock += res.quantity
            return res


def create_app(settings: Settings | None = None, broker: Broker | None = None) -> FastAPI:
    settings = settings or Settings.from_env("catalog")
    logger = configure_logging(settings.service_name, settings.log_level)
    metrics = Metrics(settings.service_name)
    broker = broker or broker_from_url(settings.broker_url, settings.broker_password)
    store = CatalogStore(SEED_BOOKS)
    idempotency = IdempotencyStore(settings.idempotency_ttl_seconds)
    lifecycle = Lifecycle()

    async def on_order_event(event: dict[str, Any]) -> None:
        # Eventually consistent read model (a tiny CQRS projection).
        delta = event.get("quantity", 0)
        if event.get("type") == "order.cancelled":
            delta = -delta
        store.sales[event.get("book_id", "?")] += delta
        metrics.events.labels(settings.service_name, event.get("type", "?"), "in").inc()
        logger.info(
            "event consumed", extra={"topic": event.get("type"), "order_id": event.get("order_id")}
        )

    broker.subscribe("order.created", on_order_event)
    broker.subscribe("order.cancelled", on_order_event)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await broker.start()
        lifecycle.started = True
        logger.info("startup complete", extra={"broker": type(broker).__name__})
        yield
        lifecycle.draining = True
        await broker.stop()
        logger.info("shutdown complete")

    app = FastAPI(title="catalog-service", version="0.1.0", lifespan=lifespan)
    app.state.store = store
    app.state.broker = broker
    instrument(app, metrics, logger)
    add_health_routes(app, lifecycle, {"broker": broker.healthy})

    @app.get("/books", response_model=list[Book])
    async def list_books() -> list[Book]:
        return list(store.books.values())

    @app.get("/books/{book_id}", response_model=Book)
    async def get_book(book_id: str) -> Book:
        book = store.books.get(book_id)
        if book is None:
            raise HTTPException(status_code=404, detail="book not found")
        return book

    @app.post("/books/{book_id}/reservations", status_code=201)
    async def reserve(
        book_id: str,
        body: ReservationRequest,
        idempotency_key: str | None = Header(default=None, alias=IDEMPOTENCY_HEADER),
    ) -> JSONResponse:
        async def action() -> tuple[int, Any]:
            try:
                res = await store.reserve(book_id, body.quantity)
            except KeyError:
                return 404, {"detail": "book not found"}
            except ValueError:
                return 409, {"detail": "insufficient stock"}
            logger.info(
                "stock reserved",
                extra={"book_id": book_id, "quantity": body.quantity, "order_id": body.order_id},
            )
            return 201, res.model_dump()

        try:
            status, payload, replayed = await run_idempotent(
                idempotency, idempotency_key, {"book_id": book_id, **body.model_dump()}, action
            )
        except IdempotencyConflict:
            raise HTTPException(422, "Idempotency-Key reused with a different body") from None
        headers = {"Idempotent-Replayed": "true"} if replayed else {}
        return JSONResponse(payload, status_code=status, headers=headers)

    @app.delete("/reservations/{reservation_id}", status_code=204)
    async def release(reservation_id: str) -> None:
        # Deleting twice is fine: compensation must be idempotent too.
        res = await store.release(reservation_id)
        if res is not None:
            logger.info("reservation released", extra={"reservation_id": reservation_id})

    @app.get("/stats/top-books")
    async def top_books(limit: int = 3) -> list[dict[str, Any]]:
        return [
            {"book_id": book_id, "sold": sold}
            for book_id, sold in store.sales.most_common(limit)
            if sold > 0
        ]

    return app


app = create_app()
