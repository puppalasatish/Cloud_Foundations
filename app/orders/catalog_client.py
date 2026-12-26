"""HTTP client for catalog-service with timeouts, retries and a circuit breaker."""

from __future__ import annotations

from typing import Any

import httpx

from common.logging_setup import request_id_var
from common.observability import REQUEST_ID_HEADER
from common.resilience import CircuitBreaker, CircuitOpenError, retry_async


class CatalogError(Exception):
    pass


class BookNotFound(CatalogError):
    pass


class OutOfStock(CatalogError):
    pass


class CatalogUnavailable(CatalogError):
    pass


class CatalogClient:
    def __init__(
        self,
        base_url: str,
        breaker: CircuitBreaker,
        timeout: float = 2.0,
        retries: int = 2,
        retry_base_delay: float = 0.1,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.breaker = breaker
        self.retries = retries
        self.retry_base_delay = retry_base_delay
        # Separate connect/read budgets: fail fast on a dead host, allow a bit for slow reads.
        self._http = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(timeout, connect=min(timeout, 1.0)),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        headers = {REQUEST_ID_HEADER: request_id_var.get(), **kwargs.pop("headers", {})}

        async def attempt() -> httpx.Response:
            response = await self._http.request(method, url, headers=headers, **kwargs)
            if response.status_code >= 500:
                # 5xx counts as a breaker failure and may be retried; 4xx is a valid answer.
                response.raise_for_status()
            return response

        try:
            return await retry_async(
                lambda: self.breaker.call(attempt),
                retries=self.retries,
                base_delay=self.retry_base_delay,
            )
        except CircuitOpenError as exc:
            raise CatalogUnavailable(str(exc)) from exc
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            raise CatalogUnavailable(f"catalog call failed: {exc!r}") from exc

    async def reserve(
        self, book_id: str, quantity: int, order_id: str, idempotency_key: str
    ) -> dict[str, Any]:
        # Safe to retry because catalog de-duplicates on the Idempotency-Key.
        response = await self._request(
            "POST",
            f"/books/{book_id}/reservations",
            json={"quantity": quantity, "order_id": order_id},
            headers={"Idempotency-Key": idempotency_key},
        )
        if response.status_code == 404:
            raise BookNotFound(book_id)
        if response.status_code == 409:
            raise OutOfStock(book_id)
        response.raise_for_status()
        return response.json()

    async def release(self, reservation_id: str) -> None:
        response = await self._request("DELETE", f"/reservations/{reservation_id}")
        response.raise_for_status()
