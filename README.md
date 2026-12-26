# Cloud Foundations

Microservices architecture, core cloud concepts, containerization with Docker, and container
orchestration with Kubernetes.

This repo is where I put the fundamentals into practice. Instead of keeping notes and examples
apart, I built one small system, **bookshelf**, and took it all the way from plain Python
processes to Docker Compose, Kubernetes (kustomize and Helm) and an example Terraform
cluster. The [notes](notes/) explain the concepts and point back to the code that uses them.

It is a learning project, so the services are small on purpose. I still tried to give them the
production habits that matter: health probes, structured logs, metrics, timeouts, retries,
idempotency and least-privilege containers.

## Architecture

```mermaid
flowchart LR
  client([client]) -->|HTTP /api/*| gw

  subgraph bookshelf
    gw[gateway :8000<br/>routing · rate limit · retries]
    cat[catalog-service :8001<br/>books · stock reservations · top-books view]
    ord[orders-service :8002<br/>saga · outbox · circuit breaker]
    broker[(broker<br/>in-memory or Redis)]
  end

  gw -->|/api/books, /api/stats| cat
  gw -->|/api/orders| ord
  ord -->|reserve / release stock<br/>Idempotency-Key, retries, breaker| cat
  ord -->|order.created / order.cancelled<br/>via outbox relay| broker
  broker -->|subscribe| cat

  prom[Prometheus] -.->|scrape /metrics| gw & cat & ord
  graf[Grafana] -.-> prom
```

What happens when an order is placed:

```mermaid
sequenceDiagram
  participant C as client
  participant G as gateway
  participant O as orders
  participant K as catalog
  participant B as broker
  C->>G: POST /api/orders (Idempotency-Key: k1)
  G->>O: forward (+ X-Request-ID)
  O->>K: POST /books/{id}/reservations (Idempotency-Key: reserve:k1)
  K-->>O: 201 reservation
  O->>O: save order + outbox entry together
  O-->>G: 201 order
  G-->>C: 201 order
  O->>B: relay publishes order.created
  B->>K: update the top-books view
  Note over C,O: Repeating the request with k1 returns the same order. Stock is not reserved twice.
```

| Service | Port | Responsibilities |
|---|---|---|
| `gateway` | 8000 | Single entry point. Routes `/api/*`, applies a per-client token-bucket rate limit, retries only safe or idempotent requests, maps upstream failures to 502/503/504 |
| `catalog` | 8001 | Book data and stock. Idempotent stock reservations. Builds a read-only "top books" view from order events (CQRS-style) |
| `orders` | 8002 | Order workflow as a small saga: reserve stock, then record the order. Cancelling releases the stock. Uses an outbox for events and a circuit breaker around catalog calls |
| `common` | – | Shared code: env-based settings, JSON logging with request IDs, Prometheus metrics, retry/breaker/token bucket, idempotency store, broker abstraction, health endpoints |

Every service exposes `/healthz` (liveness), `/readyz` (readiness) and `/metrics` (Prometheus).

## Run locally (plain Python)

Needs Python 3.11+ (I use 3.13).

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r app/requirements-dev.txt

python scripts/run_local.py          # starts catalog, orders and gateway; Ctrl+C stops all three
```

In another terminal:

```bash
curl http://127.0.0.1:8000/api/books
curl -X POST http://127.0.0.1:8000/api/orders \
     -H "Content-Type: application/json" -H "Idempotency-Key: demo-1" \
     -d '{"book_id": "b-001", "quantity": 1, "customer": "me"}'
curl http://127.0.0.1:8000/api/status        # upstream health as the gateway sees it

python scripts/smoke_test.py                 # end-to-end check: idempotency, stock, cancel
```

Tests and lint (from `app/`):

```bash
cd app
pytest -q
ruff check . && ruff format --check .
```

## Run with Docker Compose

```bash
docker compose up --build -d                              # gateway, catalog, orders and Redis
python scripts/smoke_test.py                              # same smoke test, now against containers
docker compose --profile observability up -d              # add Prometheus (:9090) and Grafana (:3000)
docker compose down -v
```

In Compose the services use Redis as the broker (`BROKER_URL=redis://...`). The containers run
as a non-root user with a read-only root filesystem, all capabilities dropped and
`no-new-privileges`. Grafana loads a ready-made RED dashboard from `monitoring/grafana/`.

## Deploy to a local Kubernetes cluster (kind)

```bash
# 1. Cluster: 1 control plane + 2 workers, ingress on localhost:8080
kind create cluster --name bookshelf --config k8s/kind/cluster.yaml

# 2. Build the images and load them into the cluster (no registry needed)
for s in catalog orders gateway; do
  docker build -f app/$s/Dockerfile -t bookshelf/$s:dev app
  kind load docker-image bookshelf/$s:dev --name bookshelf
done

# 3. Ingress controller (kind-specific manifest)
kubectl apply -f https://raw.githubusercontent.com/kubernetes/ingress-nginx/main/deploy/static/provider/kind/deploy.yaml
kubectl -n ingress-nginx wait --for=condition=ready pod -l app.kubernetes.io/component=controller --timeout=180s

# 4. The app (dev overlay: namespace bookshelf-dev, 1 replica each, DEBUG logs)
kubectl apply -k k8s/overlays/dev
kubectl -n bookshelf-dev rollout status deploy/gateway

# 5. Try it
curl http://bookshelf.localtest.me:8080/api/books     # through the ingress
kubectl -n bookshelf-dev port-forward svc/gateway 8000:8000   # or directly
python scripts/smoke_test.py --base-url http://127.0.0.1:8000
```

`localtest.me` resolves to 127.0.0.1, so no hosts-file edit is needed.

**minikube** works the same way. Use `minikube start`, then `minikube image load bookshelf/<svc>:dev`
and `minikube addons enable ingress`.

Notes:
- The HPAs need metrics-server.
- NetworkPolicies are only enforced if the CNI supports them (Calico or Cilium). kind's default
  CNI does not.

### Or with Helm

```bash
helm upgrade --install demo helm/bookshelf -n bookshelf --create-namespace \
  --set image.registry=bookshelf --set image.prefix="" --set image.tag=dev
helm test demo -n bookshelf
```

The prod overlay (`k8s/overlays/prod`) uses `ghcr.io/puppalasatish/bookshelf-*` images, 3+ replicas,
a strict zone spread and TLS on the ingress. It shows what changes between environments. It is
not a real deployment.

## Repo map

```
.
├── app/                    # Python source; also the Docker build context
│   ├── common/             # shared toolkit (config, logging, metrics, resilience, broker, health)
│   ├── catalog/            # catalog-service + Dockerfile + tests
│   ├── orders/             # orders-service + Dockerfile + tests
│   ├── gateway/            # API gateway + Dockerfile + tests
│   ├── requirements*.txt   # pinned runtime / dev dependencies
│   └── pyproject.toml      # pytest + ruff config
├── scripts/                # run_local.py (3 processes), smoke_test.py (end-to-end check)
├── docker-compose.yml      # services + Redis (+ Prometheus/Grafana profile)
├── monitoring/             # Prometheus config, SLO burn-rate alerts, Grafana dashboard
├── k8s/                    # kustomize base + dev/prod overlays, kind cluster config
├── helm/bookshelf/         # minimal Helm chart (same app, templated)
├── terraform/aks-example/  # EXAMPLE ONLY: AKS skeleton, no credentials, not applied
├── notes/                  # concept notes with Mermaid diagrams + cheat sheet
└── .github/workflows/      # CI: lint, tests, image builds, manifest validation
```

## Notes

| # | Topic |
|---|---|
| 01 | [Cloud fundamentals](notes/01-cloud-fundamentals.md): regions and AZs, IaaS/PaaS/SaaS, shared responsibility, 12-factor |
| 02 | [Microservices patterns](notes/02-microservices-patterns.md): gateway, discovery, saga, outbox, CQRS, circuit breaker, bulkhead, rate limiting |
| 03 | [Docker internals](notes/03-docker-internals.md): namespaces, cgroups, layers, image hardening |
| 04 | [Kubernetes core](notes/04-kubernetes-core.md): control plane, scheduling, probes, rollouts, autoscaling, RBAC, networking |
| 05 | [Observability](notes/05-observability.md): logs, metrics, traces, SLI/SLO and error budgets |
| 06 | [Cheat sheet](notes/06-cheatsheet.md): docker, kubectl, kind, helm |

## CI

`.github/workflows/ci.yml` runs on every push and pull request:

1. **ruff** lint and format check, then **pytest** for all services.
2. **hadolint** and a **docker build** for each service. It also checks that each image runs as non-root.
3. **kubeconform** (strict, Kubernetes 1.30) on both rendered kustomize overlays and on the
   rendered Helm chart, plus `helm lint` and `promtool` checks.
4. `terraform fmt -check` and `terraform validate` for the example.

## What I learned

- **Most distributed-systems bugs come from retries.** Once I added retries to the gateway and
  to orders, I had to add idempotency keys too. Without them, a timeout followed by a retry
  could reserve stock twice. The gateway now retries a POST only when the request carries an
  `Idempotency-Key`.
- **Liveness and readiness probes do different jobs.** My first version of `/readyz` checked
  downstream services. In a partial outage that would have taken every pod out of rotation at
  once, so I changed readiness to check only what the pod itself owns.
- **The outbox pattern fixes "saved but never published".** Writing the event in the same step
  as the order, and publishing it afterwards, removed a whole class of inconsistency.
- **Container hardening is mostly a list of defaults.** Non-root UID, read-only root
  filesystem, dropped capabilities, a slim base image and a multi-stage build. None of these
  is hard on its own. The value comes from doing all of them every time.
- **Kustomize and Helm solve different problems.** Overlays made the dev/prod differences
  very easy to read. Helm was better when I wanted one package with many knobs. Writing both
  showed me what each one adds.
- **Validating manifests before deploying saves time.** `kubeconform -strict` caught typos in
  field names that `kubectl apply` would only have reported against a live cluster.

For further reading on these topics, I keep a list of references at the
[SoftBook Tech library](https://www.softbooktech.com/library/).

## License

[MIT](LICENSE) © 2026 Satish Puppala
