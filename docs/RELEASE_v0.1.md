# Behyaab v0.1 release notes

Release date: 2026-12-26 · License: Apache-2.0 (code), CC BY 4.0 (benchmark data)

Behyaab v0.1 is the first working release: the data core, search API, and
electronics-shop seller demo. It runs CPU-only with Docker Compose.

## What's included

- **Data core:** PostgreSQL + pgvector migrations, workspaces, collections,
  field flags, items, chunks, vectors, jobs, events, and hashed API keys.
- **Importer:** Excel/CSV import via JSON column mapping (`python -m
  behyaab.importer`); unchanged rows are skipped and price/stock-only edits do
  not trigger re-embedding.
- **Indexing:** background worker with change detection, chunking, local
  `Xenova/multilingual-e5-small` embeddings, retries, and job status API.
- **Search API:** hybrid (vector + lexical + trigram + part-code, fused with
  RRF), vector, and lexical modes; JSONB filters; server-side returned and
  restricted field filtering; API-key scopes.
- **Persian queries:** normalization and expansion of Persian number words
  (`رگولاتور پنج ولت`), plus Latin part codes inside Persian text.
- **Seller demo page:** `/seller/{collection_id}` in Persian with name, part
  code, shelf, purchase price and sale price; role selector (`seller`,
  `customer`, `reseller`) computes sale price in code and hides purchase price
  from non-seller roles.
- **Failed-query log:** seller queries with no lexical match are recorded in
  the `events` table as `search_failed` for later review.
- **Sample data:** deterministic 21,000-part synthetic catalogue generator and
  `local-data/sample-parts.xlsx` (5,000 rows) with importer mapping.
- **Docs:** `README.md` (English/Persian), `docs/API.md`, Swagger at `/docs`,
  live Persian roadmap at `/roadmap`, Python/JS examples in `examples/`.

## Quick start

```bash
docker compose up -d --build
curl http://localhost:8000/health
# Swagger UI: http://localhost:8000/docs
# Roadmap:    http://localhost:8000/roadmap
```

Load the sample catalogue into the local stack:

```bash
# 1. Create a workspace and collection, and note the collection UUID.
docker compose exec -T postgres psql -U behyaab -d behyaab -v ON_ERROR_STOP=1 <<'SQL'
INSERT INTO workspaces (name) VALUES ('demo-shop') ON CONFLICT (name) DO NOTHING;
INSERT INTO collections (workspace_id, name)
SELECT id, 'sample-parts' FROM workspaces WHERE name = 'demo-shop'
ON CONFLICT (workspace_id, name) DO NOTHING;
SELECT c.id FROM collections c JOIN workspaces w ON w.id = c.workspace_id
WHERE w.name = 'demo-shop' AND c.name = 'sample-parts';
SQL

# 2. Generate the mapping and copy the sample file into the API container.
docker compose exec -T api python -c \
  "import json; from behyaab.catalogue import MAPPING; print(json.dumps(MAPPING, ensure_ascii=False))" \
  > /tmp/sample-parts-mapping.json
docker compose cp local-data/sample-parts.xlsx api:/tmp/sample-parts.xlsx
docker compose cp /tmp/sample-parts-mapping.json api:/tmp/mapping.json

# 3. Import (replace COLLECTION_ID with the UUID from step 1).
docker compose exec -T api python -m behyaab.importer \
  --collection-id COLLECTION_ID \
  --file /tmp/sample-parts.xlsx \
  --mapping /tmp/mapping.json
```

Open the seller page (first request downloads the embedding model; the worker
embeds rows in the background):

```
http://localhost:8000/seller/COLLECTION_ID?q=رگولاتور پنج ولت
```

## Verification

- Test suite: 109 passed against pgvector (`ruff check` clean).
- Docker Compose stack: `api`, `worker`, `postgres` healthy.
- Live checks: `/health`, `/roadmap`, `/docs`, and `/seller/...` verified in
  Chrome; vague Persian query returns 20 results; failed-query event logged for
  a query with no lexical match and removed after verification.

## Demo video

Attached to the GitHub release: https://github.com/ihamedm/behyaab/releases/download/v0.1.0/behyaab-v0.1-demo.mp4
(18 s, 1280×720, no audio; local copy `local-data/behyaab-v0.1-demo.mp4`,
not committed). Shows `رگولاتور پنج ولت` as the seller role (purchase and sale
prices), then switches to the customer role (purchase price column removed,
45% rule price).

## Not in v0.1

Chat/generation, dashboard, widget, crawler, visual workflows, reranker, and
the workspace/collection management UI are later phases; create workspaces and
collections via SQL for now. Real shop data is imported locally only and is
never committed. Failed-query detection covers queries with no lexical match,
not lexically matched but irrelevant results.
