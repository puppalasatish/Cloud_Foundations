"""Small shared toolkit used by every bookshelf service.

Kept deliberately tiny: config, JSON logging, Prometheus metrics,
resilience helpers (retry + circuit breaker), idempotency and a broker
abstraction. Each service copies this package into its image.
"""
