# Behyaab · Board

## Doing (max 1)
<!-- card: - [P1.3] title · agent · started · branch · Next step: ... -->
- [P2.4] API keys, scopes, restricted-field filtering · opencode/deepseek-v4.1-flash-free · 2026-12-25 · main · Next step: hashed API key create/revoke, X-API-Key auth scopes, public/private restricted field filtering

## Ready

## Review (waiting for owner)

## Blocked
- Owner: sample of the shop's Excel columns (fake values), needed for P3.1

## Done
- [P2.3] Hybrid fusion (RRF) · opencode/deepseek-v4.1-flash-free · 2026-12-25 · main · src/behyaab/search.py default mode=hybrid: fetches candidates (4x limit, min 50) from vector and lexical rankings and fuses with RRF k=60 (1/(60+rank)), deterministic id tiebreak; vector/lexical modes remain selectable; tests/test_search_api.py hybrid fusion test (RRF score math, order, limit, filters, restricted field hiding, single query embed, lexical makes no embed call); suite 94 passed against pgvector; live OpenAPI default mode=hybrid verified in Chrome.
- [P2.2] Lexical, trigram and part-code matching · opencode/deepseek-v4.1-flash-free · 2026-12-25 · main · src/behyaab/search.py mode=lexical: normalized Persian words via Postgres FTS, word trigram fallback (>=0.45), exact (3x) and fuzzy (2x, >=0.45) code-field matching over searchable non-restricted code fields, JSONB filters and returned/restricted field hiding; migrations/0002_lexical_trigram.sql enables pg_trgm; tests/test_search_api.py 2 new tests (suite 93 passed against pgvector).
- [P1.3] Embedding interface and local CPU model · opencode/deepseek-v4.1-flash-free · 2026-12-25 · main · benchmark 3 quantized ONNX models on M4: e5-small chosen (MRR 0.769, R@1 0.65, 812 docs/s, 1.33ms/query, 384 dim); MiniLM MRR 0.479; static MRR 0.700 (1024 dim, requires staged local path); docs/adr/0004-embedding-model.md; default settings embedding_model=Xenova/multilingual-e5-small; tests suite 91 passed against pgvector.
- [P2.1] Vector search with filters · opencode/deepseek-v4.1-flash-free · 2026-12-25 · main · src/behyaab/search.py (POST /collections/{id}/search: embed query, pgvector cosine best-chunk ranking, model id isolation, filterable+non-restricted filters via JSONB containment, returns only returned+non-restricted fields), create_app(embedder=...) injection; tests/test_search_api.py 3 tests (unit SearchRequest + DB ranking/filters/field hiding/validation); suite 90 passed against pgvector.
- [P1.7] Freshness test · opencode/deepseek-v4.1-flash-free · 2026-12-25 · main · tests/test_freshness.py: pushes item through API, worker indexes with fake embedder, SQL vector search finds it in <60s, price-only upsert triggers worker but makes no new embedding call and keeps same chunks/content_hash; suite 87 passed against pgvector.
- [P1.6] Excel/CSV importer with column mapping · opencode/deepseek-v4.1-flash-free · 2026-12-25 · main · src/behyaab/importer.py (read CSV/XLSX, JSON column mapping with field flags/types, upsert collection_fields, ON CONFLICT ... WHERE fields IS DISTINCT FROM skips unchanged rows and enqueues jobs only for inserted/changed); CLI python -m behyaab.importer; tests/test_importer.py 6 tests (suite 86 passed against pgvector); openpyxl 3.1.5 dependency.
- [P1.5] Worker: hash, chunk, embed, retry, job status · opencode/deepseek-v4.1-flash-free · 2026-12-25 · main · src/behyaab/worker.py (claim FOR UPDATE SKIP LOCKED, searchable-field hash skip, delete/reinsert chunks+vectors with model id, retry backoff 5s/10s then failed), src/behyaab/chunking.py, src/behyaab/jobs.py (GET /jobs/{id}, enqueue index_item), item upsert/bulk enqueue jobs; tests/test_chunking.py 5 + tests/test_worker.py 5 + test_items_api 2 new; suite 80 passed against pgvector.
- [P1.4] Items API: upsert, delete, bulk · opencode/deepseek-v4.1-flash-free · 2026-12-25 · main · src/behyaab/items.py (POST /collections/{id}/items upsert, POST /items/bulk, DELETE /items/{external_id}); tests/test_items_api.py 6 tests (suite 68 passed with pgvector); idempotent by external_id (same id, 1 row); verified via Docker API + Swagger UI in Chrome.
- [P1.2] Data model and migrations with field flags · opencode/deepseek-v4.1-flash-free · 2026-12-25 · main · migrations/0001_initial_schema.sql (11 tables + pgvector vectors, field flags searchable/filterable/returned/restricted); src/behyaab/db.py migration runner wired into Dockerfile/compose; CI Postgres service; tests/test_db.py 9 tests (suite 53 passed).
- [P0.1] Repository and agent files · QwenWork · 2026-12-24 · main · confirmed public via GitHub API (visibility=public, private=false, default_branch=main); Apache-2.0 LICENSE, README (en/fa), AGENTS.md + docs/DEVELOPMENT.md.
- [P1.1] Persian normalizer · opencode/deepseek-v4.1-flash-free · 2026-12-25 · main · src/behyaab/normalize.py (normalize_persian: ی/ک, ZWNJ, digits, diacritics) + tests/test_normalize.py (33 table cases + 4 tests; suite 44 passed; ruff clean).
- [P0.6] Persian roadmap page · opencode/deepseek-v4.1-flash-free · 2026-12-25 · main · GET /roadmap renders board, phases and backlog live in Persian (tests/test_roadmap.py: 7 passed); verified visually in Chrome via Docker; added tasks/README.md and docs/DEVELOPMENT.md rules; root md files moved to docs/.
- [P0.5] ADRs · QwenWork · 2026-12-25 · main · docs/adr/0001 stack, 0002 Postgres-backed queue (owner approved), 0003 reference machines (Mac M4 primary, Intel MacBook 2015 low-end baseline).
- [P0.4] CI · QwenWork · 2026-12-25 · main · GitHub Actions: lint (ruff), tests (pytest), docker build, gitleaks secret scanning on every push/PR.
- [P0.3] Docker Compose · QwenWork · 2026-12-25 · main · compose.yaml (api/worker/postgres, healthchecks, restart), Dockerfile, .dockerignore, pgvector image built from source, placeholder worker.
- [P0.2] Backend skeleton · QwenWork · 2026-12-24 · main · FastAPI app factory, env config (BEHYAAB_*), JSON logging, /health, pytest (3 passed).
