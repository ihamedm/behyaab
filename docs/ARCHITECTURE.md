# Behyaab · Architecture

## Core idea
One search core, several faces: search API, chat widget, admin dashboard, workflows.

```
Sources (push API · crawler · Excel/CSV · database)
   -> change detection -> queue -> normalize, chunk, embed -> index
Query -> understand -> hybrid search + filters -> rerank -> permission filter
   -> results (API)  and/or  cited answer (chat)
```

## Data model
- Workspace, Collection (with a field schema), Item (external_id, text fields, structured fields, content_hash), Chunk, Vector, Source, Job, API key, Role, Event.
- Field flags: `searchable`, `filterable`, `returned`, `restricted`.

## Always up to date
- Upsert and delete by `external_id`.
- Only changes in searchable text trigger re-embedding; price and stock updates are plain database writes.
- Target: a pushed item is searchable within 60 seconds under normal load.
- Periodic reconciliation removes items deleted at the source.

## Search
- Persian normalization on both sides.
- Lexical (words and character n-grams) + exact/fuzzy codes (part numbers) + vectors, fused with RRF.
- Optional reranker.

## Models
- Embeddings: one local model per index. Vectors from different models are not comparable, so there is no silent embedding fallback; changing model means re-indexing.
- Generation: cloud provider first, local model as fallback, then results-only if both fail or are too slow.
- Query data sent to a cloud provider is shown in settings and can be disabled.

## Stack
Python 3.12, FastAPI, PostgreSQL + pgvector, background worker (ADR), Ollama or llama.cpp (ADR), React + TypeScript (dashboard, React Flow for workflows), Preact + Shadow DOM (widget), Docker Compose.

Workflow JSON schema and node contract: `docs/adr/0005-workflow-schema.md`.
Workflow runtime, editor/validation, test runs/versioning, public runtime and HTTP node allowlist/secrets: `docs/WORKFLOWS.md`.

## Security
Hashed API keys with scopes (public search vs private), server-side field permissions, rate and spend limits, allowed domains, SSRF protection for crawler and HTTP nodes, prompt-injection and XSS tests, audit log.
