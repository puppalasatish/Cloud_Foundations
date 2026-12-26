# Notes

Short notes I wrote while building this repo. Each one links back to the code where the idea is
actually used, because that is how it stuck for me.

| # | Topic | Where it shows up in the code |
|---|---|---|
| 01 | [Cloud fundamentals](01-cloud-fundamentals.md) – regions/AZs, IaaS/PaaS/SaaS, shared responsibility, 12-factor | `app/common/config.py`, `terraform/` |
| 02 | [Microservices patterns](02-microservices-patterns.md) – gateway, discovery, saga, outbox, CQRS, breaker, bulkhead, rate limiting | `app/gateway`, `app/orders` |
| 03 | [Docker internals](03-docker-internals.md) – namespaces, cgroups, layers, image hardening | `app/*/Dockerfile`, `docker-compose.yml` |
| 04 | [Kubernetes core](04-kubernetes-core.md) – control plane, scheduling, probes, rollouts, autoscaling, RBAC, networking | `k8s/`, `helm/` |
| 05 | [Observability](05-observability.md) – logs/metrics/traces, SLI/SLO/error budgets | `app/common/observability.py`, `monitoring/` |
| 06 | [Cheat sheet](06-cheatsheet.md) – docker / kubectl / helm commands I actually use | – |

Diagrams are Mermaid, so they render directly on GitHub.

For broader reading on these topics I keep a list of references at
[softbooktech.com/library](https://www.softbooktech.com/library/).
