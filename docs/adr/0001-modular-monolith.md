# ADR 0001: Modular monolith with queue-specific Celery workers

Status: Accepted (2026-12-05)

## Context
The spec (sections 3.3, 21) asks for a small first release with clean boundaries.

## Decision
One FastAPI application and one codebase for workers. Layers: `api` (HTTP only) -> `services` (writes, state transitions) -> `repositories` (queries) and `providers` (external systems); `domain` holds pure rules and imports no I/O. Celery tasks only delegate to services.

## Consequences
No microservices, Kafka, LangChain or Kubernetes. Workers scale independently by queue.
