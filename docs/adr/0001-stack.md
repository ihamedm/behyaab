# ADR 0001 · Technology stack

Date: 2026-12-25
Status: accepted (records the decision already made in docs/ARCHITECTURE.md)

## Context

Behyaab must be self-hostable, CPU-only, and maintainable by a solo owner with
agents. Persian retrieval quality is the research focus; everything else should
be boring and standard.

## Decision

- **Python 3.12** with a `src/` layout, packaged with hatchling, uv for tooling.
- **FastAPI** for the API; uvicorn as server.
- **PostgreSQL 16 + pgvector** for data, vectors and lexical search (one store).
- **Background worker** as a separate process consuming a Postgres-based queue
  (ADR 0002).
- **Local embeddings** via Ollama or llama.cpp; one model per index (ADR later, P1.3).
- **React + TypeScript** dashboard, **Preact + Shadow DOM** widget (later phases).
- **Docker Compose** for deployment (api, worker, postgres).

## Consequences

- One language for the core keeps agent work simple.
- Postgres-only avoids operating a second service (Redis/ES) on CPU-only hosts.
- Anything exotic (custom ANN index, separate search engine) needs a new ADR.
