"""Liveness and readiness endpoints.

/healthz  -> "is the process alive?"  (restart me if this fails)
/readyz   -> "can I take traffic now?" (remove me from the Service if this fails)
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import FastAPI
from fastapi.responses import JSONResponse

Check = Callable[[], Awaitable[bool]]


class Lifecycle:
    """Tracks whether startup finished and shutdown has begun."""

    def __init__(self) -> None:
        self.started = False
        self.draining = False


def add_health_routes(app: FastAPI, lifecycle: Lifecycle, checks: dict[str, Check]) -> None:
    @app.get("/healthz", tags=["health"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", tags=["health"])
    async def readyz() -> JSONResponse:
        results: dict[str, bool] = {
            "started": lifecycle.started,
            "not_draining": not lifecycle.draining,
        }
        for name, check in checks.items():
            try:
                results[name] = await check()
            except Exception:
                results[name] = False
        ready = all(results.values())
        return JSONResponse(
            {"status": "ready" if ready else "not_ready", "checks": results},
            status_code=200 if ready else 503,
        )
