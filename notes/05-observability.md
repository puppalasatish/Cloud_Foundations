# 05 · Observability

Monitoring tells me *that* something is wrong; observability lets me ask *why* without shipping
new code.

## Three signals

```mermaid
flowchart LR
  APP[service] -->|JSON lines to stdout| LOGS[(logs<br/>Loki / Elastic / Log Analytics)]
  APP -->|/metrics scrape| METRICS[(metrics<br/>Prometheus)]
  APP -->|OTLP spans| TRACES[(traces<br/>Tempo / Jaeger)]
  LOGS & METRICS & TRACES --> UI[Grafana]
```

| Signal | Good for | Cost driver | In this repo |
|---|---|---|---|
| **Logs** | Details of one event, errors, audit | Volume | Structured JSON, one line per request, `request_id` on every line |
| **Metrics** | Trends, alerting, SLOs | Label cardinality | Prometheus counters/histograms per service and *route template* |
| **Traces** | Where time goes across services | Sampling rate | Not wired up; `X-Request-ID` is the poor man's trace id |

Correlation is the whole game: the gateway assigns `X-Request-ID`, passes it to upstreams, and
`orders` forwards it to `catalog`, so one `grep` (or one log query) shows the full path of a
request. OpenTelemetry would replace this with W3C `traceparent` headers and real spans.

## What to measure

* **RED** for request-driven services: **R**ate, **E**rrors, **D**uration
  → `http_requests_total`, `http_request_duration_seconds` (see `monitoring/grafana`).
* **USE** for resources: **U**tilisation, **S**aturation, **E**rrors (CPU throttling, memory,
  queue depth).
* Plus a few business signals: orders placed, events published/consumed, breaker state.

Cardinality warning: labels like `user_id` or raw URL paths (`/books/b-001`) explode the number
of time series. The middleware records the route template (`/books/{book_id}`) instead.

## SLI, SLO, SLA, error budget

| Term | Meaning | Example |
|---|---|---|
| **SLI** | A measured ratio of good events | non-5xx gateway responses / all responses |
| **SLO** | Target for the SLI over a window | 99.5 % over 30 days |
| **SLA** | Contract with consequences | usually looser than the SLO |
| **Error budget** | `1 − SLO` | 0.5 % of requests ≈ 3.6 h of full outage per 30 days |

```mermaid
flowchart LR
  B{Budget left?} -->|yes| S[ship features, take risks]
  B -->|no / burning fast| F[freeze risky changes, fix reliability]
```

**Burn rate** = how fast the budget is being spent relative to plan. A burn rate of 1 uses
exactly the budget over the window; 14.4 for one hour uses ~2 % of a 30-day budget. Alerting
on burn rate over two windows (long + short) catches real incidents quickly and ignores short
blips – that's what `monitoring/alerts.yml` encodes.

Latency SLOs work better as "99 % of requests under 300 ms" (from histogram buckets) than as
averages – averages hide the tail.

## Logging practices

* Structured (JSON), one event per line, to stdout. The platform ships it.
* Stable keys: `ts`, `level`, `service`, `msg`, `request_id`, plus context (`order_id`, ...).
* No secrets or personal data; be careful with request bodies.
* Log levels mean something: `ERROR` = someone should look; `INFO` = business events;
  `DEBUG` = off in prod (the dev overlay turns it on).
* Health checks and `/metrics` are not logged – they would drown everything else.

## Dashboards and alerts

* One overview dashboard per service: RED + saturation + dependencies (breaker state).
* Alert on **symptoms users feel** (SLO burn, latency) rather than causes (CPU 80 %).
* Every page-worthy alert should have a runbook link and be actionable.
