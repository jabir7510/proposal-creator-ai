# ADR 0014: Observability for the demo

Status: accepted

## Decision

Observability for the demo is three things, all inside the existing stack:

1. **Structured JSON logs** (structlog) with secret scrubbing.
2. **Correlation IDs end to end.** The request middleware binds `correlation_id`; `create_job` stores
   it on the job and outbox row; the relay sends it as a Celery header; `run_job` binds
   `correlation_id`, `job_id`, `workspace_id`, `prospect_id` and `task_name` for the whole task and
   resets them afterwards. One ID finds the request, the job and the worker logs.
3. **`GET /api/v1/admin/metrics`**, Prometheus text format, admin only (`METRICS_READ`). HTTP
   request counters and a latency histogram labelled by method, route template and status class,
   kept in a small in-process registry; job, queue-age, outbox, email-delivery and AI-token figures
   come from one aggregate SQL query per family. Labels never contain IDs, emails or secrets.

## Deferred

- **OpenTelemetry tracing**: needs a collector and a backend, which is new infrastructure
  (CLAUDE.md section 2). Correlation IDs give the same request-to-worker link for a single-node demo.
- **Error tracking (Sentry or similar)**: needs an external service and a data-scrubbing review, as
  errors can carry document text. Unhandled errors are already logged with type and request ID.
- **A Prometheus server and dashboards**: the endpoint is scrape-ready, so adding one later needs no
  code change.

## Consequences

- HTTP metrics are per process and reset on restart; with several API workers each reports its own
  counters (acceptable for the demo, and the reason a multiprocess client was not added).
- Job and queue figures are queried on scrape, so they are exact, and a scrape costs a handful of
  aggregates.
- Revisit tracing and error tracking before any production deployment.
