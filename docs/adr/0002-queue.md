# ADR 0002 · Background job queue

Date: 2026-12-25
Status: accepted (owner approved 2026-12-25)

## Context

Indexing (hash, chunk, embed) must run in the background: a pushed item becomes
searchable within 60 s. The stack is Postgres-only and CPU-only; we want the
simplest thing that survives worker crashes and restarts.

## Options considered

1. **Postgres-based queue** (jobs table or `pgmq` with `LISTEN/NOTIFY`).
2. Redis + RQ / Celery.
3. Celery on Postgres backend.

## Decision

Use a **Postgres-backed queue** (jobs table with `FOR UPDATE SKIP LOCKED`, plus
`LISTEN/NOTIFY` for wakeups). No extra service in Compose, transactional with
the data it indexes, and crash recovery is "restart and re-scan".

## Consequences

- One less service to run and monitor; volume backups cover queue state.
- Throughput is far below Redis, but our target (60 s freshness, thousands of
  items per import) is comfortably within Postgres capability.
- Retry/backoff is implemented in the worker (P1.5) on top of the jobs table.
- If Phase 3/4 load ever exceeds Postgres comfort, revisit with a new ADR.
