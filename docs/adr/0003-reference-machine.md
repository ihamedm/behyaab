# ADR 0003 · Reference machines

Date: 2026-12-25
Status: accepted (owner provided 2026-12-25)

## Context

All performance numbers (embedding throughput, query latency, local generation
tokens/s) must be reproducible on hardware the project actually targets.

## Decision

Two reference machines, both owned by the project owner:

| Role | Machine | Notes |
|---|---|---|
| Primary dev/benchmark host | MacBook, Apple M4 (arm64) | Docker via Docker Desktop |
| Low-end baseline | MacBook 2015, Intel CPU (x86_64) | The "worst case" for CPU-only claims |

Benchmark reports must state which machine produced the numbers.
Claims like "searchable within 60 s" or "under 2 s query latency" are validated
on the Intel 2015 machine, since it is the weaker host.

## Consequences

- Docker images and any native wheels must build/run on both arm64 and x86_64
  (already true: pgvector image is built from source, see `docker/`).
- The 2015 Intel Mac has no GPU and limited cores; local generation there will
  be slow, reinforcing the "search does not depend on generation" design.
- CI stays on GitHub runners; reference machines are for local benchmarks only.
