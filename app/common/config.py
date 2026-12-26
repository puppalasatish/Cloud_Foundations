"""Twelve-factor style configuration: everything comes from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _env_float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def _env_int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


@dataclass(frozen=True)
class Settings:
    service_name: str
    log_level: str = "INFO"
    broker_url: str = "memory://"
    broker_password: str = ""
    catalog_url: str = "http://localhost:8001"
    orders_url: str = "http://localhost:8002"
    http_timeout_seconds: float = 2.0
    http_retries: int = 2
    breaker_failure_threshold: int = 5
    breaker_reset_seconds: float = 30.0
    rate_limit_per_second: float = 20.0
    rate_limit_burst: int = 40
    idempotency_ttl_seconds: float = 3600.0

    @classmethod
    def from_env(cls, service_name: str) -> Settings:
        return cls(
            service_name=_env("SERVICE_NAME", service_name),
            log_level=_env("LOG_LEVEL", "INFO").upper(),
            broker_url=_env("BROKER_URL", "memory://"),
            broker_password=_env("REDIS_PASSWORD", ""),
            catalog_url=_env("CATALOG_URL", "http://localhost:8001"),
            orders_url=_env("ORDERS_URL", "http://localhost:8002"),
            http_timeout_seconds=_env_float("HTTP_TIMEOUT_SECONDS", 2.0),
            http_retries=_env_int("HTTP_RETRIES", 2),
            breaker_failure_threshold=_env_int("BREAKER_FAILURE_THRESHOLD", 5),
            breaker_reset_seconds=_env_float("BREAKER_RESET_SECONDS", 30.0),
            rate_limit_per_second=_env_float("RATE_LIMIT_PER_SECOND", 20.0),
            rate_limit_burst=_env_int("RATE_LIMIT_BURST", 40),
            idempotency_ttl_seconds=_env_float("IDEMPOTENCY_TTL_SECONDS", 3600.0),
        )
