# 02 · Microservices patterns

Microservices are mostly about **independent deployability** and **team ownership**. The price
is a distributed system: partial failures, network latency, no cross-service transactions.
Almost every pattern below exists to pay that price.

## The bookshelf system

```mermaid
flowchart LR
  C((client)) -->|HTTPS| GW[gateway]
  GW -->|GET /books| CAT[catalog]
  GW -->|POST /orders| ORD[orders]
  ORD -->|reserve / release<br/>retry + breaker| CAT
  ORD -. order.created / order.cancelled .-> BR[(broker<br/>Redis pub/sub)]
  BR -. events .-> CAT
```

## API gateway

One public entry point that handles cross-cutting concerns so services don't each re-implement
them: routing, TLS termination, authN, **rate limiting**, request IDs, response shaping.

* In `app/gateway/main.py`: routing table, per-client token bucket, per-upstream circuit
  breakers, retries **only** for safe methods or requests carrying an `Idempotency-Key`.
* Risk: it becomes a "god service". Keep business logic out of it.
* Variant: **BFF** (backend-for-frontend) – one gateway per client type (web, mobile).

## Service discovery

How does `orders` find `catalog`?

| Style | How | Here |
|---|---|---|
| Server-side via DNS + virtual IP | Call `http://catalog:8001`; DNS gives a Service IP, kube-proxy/eBPF picks a healthy pod | ✅ Kubernetes Service, compose network |
| Client-side registry | Client asks Consul/Eureka for instances and load-balances itself | – |
| Service mesh | Sidecar/ambient proxy does discovery, mTLS, retries | – |

Readiness probes are what keep unhealthy pods *out* of discovery.

## Saga (instead of distributed transactions)

A saga is a sequence of local transactions; if a later step fails, earlier steps are undone with
**compensating actions**.

```mermaid
sequenceDiagram
  participant Client
  participant Orders
  participant Catalog
  participant Broker
  Client->>Orders: POST /orders (Idempotency-Key)
  Orders->>Catalog: POST /books/{id}/reservations (Idempotency-Key)
  Catalog-->>Orders: 201 reservation
  Orders->>Orders: save order + outbox row (one local tx)
  Orders-->>Client: 201 CONFIRMED
  Orders-)Broker: order.created (outbox relay)
  Note over Client,Catalog: later...
  Client->>Orders: POST /orders/{id}/cancel
  Orders->>Catalog: DELETE /reservations/{rid} (compensation, idempotent)
  Orders-)Broker: order.cancelled
```

* **Orchestration** (a coordinator tells each step what to do – what `orders` does here) vs
  **choreography** (services react to each other's events). Orchestration is easier to follow;
  choreography couples less but is harder to debug.
* Compensations must be **idempotent** (`DELETE` twice is fine) and **retryable**.
* Sagas give *eventual* consistency: there is a window where stock is reserved but the order is
  not visible yet. Design the UI/API around that.

## Transactional outbox

Problem: "save to DB, then publish event" – if the process dies between the two, the event is
lost; if you publish first, you may announce something that never got saved.

Fix: write the event into an **outbox table in the same transaction** as the business row; a
relay publishes it later and deletes/marks it. See `app/orders/store.py`.

* Delivery becomes **at-least-once** → consumers must de-duplicate (`event_id`).
* Production versions use CDC (e.g. Debezium reading the DB log) instead of polling.

## Idempotency keys

Clients retry on timeouts; without protection that means duplicate orders. The client sends an
`Idempotency-Key`; the server stores `(key → request hash, response)` and replays the stored
response for repeats, or returns 422 if the same key comes with a different body
(`app/common/idempotency.py`). The orders service derives the catalog key from the client key, so
the guarantee holds end-to-end.

## CQRS

Separate the **write model** (commands, invariants) from **read models** (queries, shaped for
the screen). The read model is updated from events and is eventually consistent.

Tiny version here: catalog's `/stats/top-books` is a projection built from `order.*` events,
not computed from the orders database.

Use it when reads and writes have very different shapes or scale; it is overkill for CRUD.

## Circuit breaker

```mermaid
stateDiagram-v2
  [*] --> Closed
  Closed --> Open: failures >= threshold
  Open --> HalfOpen: reset timeout elapsed
  HalfOpen --> Closed: trial call succeeds
  HalfOpen --> Open: trial call fails
```

Stops hammering a dependency that is already down, and makes callers **fail fast** (a quick 503
with `Retry-After` beats a 30-second hang). `app/common/resilience.py` has a small
implementation with an injectable clock so the tests don't sleep.

Pair it with:

* **Timeouts** on every network call (connect and read separately).
* **Retries with exponential backoff + jitter**, capped, and only for idempotent operations.
  Retries without a breaker can turn a blip into a retry storm.

## Bulkhead

Isolate resources so one slow dependency can't exhaust everything – like compartments in a
ship. Examples:

* Separate connection pools per upstream (the gateway has one `httpx.AsyncClient` per upstream
  with its own `Limits`).
* Separate thread pools/queues per workload type.
* At platform level: separate node pools, resource **limits**, namespaces with quotas.

## Rate limiting

| Algorithm | Behaviour |
|---|---|
| Fixed window | Simple; allows bursts at window edges |
| Sliding window | Smoother; more state |
| **Token bucket** | Average rate + controlled burst (used in the gateway) |
| Leaky bucket | Smooths output to a constant rate |

The gateway's limiter is **per process**. With 3 replicas the effective limit is ~3×; a shared
limit needs Redis (or the ingress controller's limiter, as in the prod overlay annotation).
Always return `429` with `Retry-After`.

## Other things worth knowing

* **Database per service** – no shared tables; integrate via APIs/events.
* **Strangler fig** – migrate a monolith by routing slices of traffic to new services.
* **Sidecar** – helper container in the same pod (log shipper, proxy).
* **Anti-corruption layer** – translate a legacy/external model at the boundary.
* **Backpressure** – bounded queues and 429/503 instead of unbounded buffering.
