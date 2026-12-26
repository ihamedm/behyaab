# Behyaab · Work log

Append only. Newest entry at the bottom. Format is defined in AGENTS.md.

## 2026-12-24 · QwenWork · P0.1
Did: moved task files (ROADMAP/BOARD/WORKLOG/BACKLOG) to tasks/; updated AGENTS.md and PROPOSAL.md paths; added Apache-2.0 LICENSE, bilingual README, docs/adr/.
Not finished: P0.1 done-when requires the repo to be public (owner action).
Next step: P0.2 FastAPI skeleton.
Problems: none.
Commits: this entry.

## 2026-12-24 · QwenWork · P0.2
Did: FastAPI skeleton under src/behyaab (app factory, env config via BEHYAAB_*, JSON stdout logging, /health); tests in tests/test_health.py.
Not finished: nothing.
Next step: P0.3 Docker Compose (api, worker, postgres).
Problems: uvicorn/starlette deprecation warning about httpx vs httpx2 in TestClient; harmless.
Commits: chore(board): start P0.2; feat(api): FastAPI skeleton [P0.2].

## 2026-12-25 · QwenWork · P0.3
Did: Dockerfile (python:3.12-slim, pip install .), compose.yaml with api/worker/postgres (healthchecks, restart: unless-stopped), pgvector v0.8.0 image built from source on postgres:16, .dockerignore, placeholder worker entry (src/behyaab/worker.py, real pipeline in P1.5).
Not finished: nothing.
Next step: P0.4 CI (lint, tests, build, secret scanning).
Problems: found an earlier untracked compose.yaml + docker/postgres-pgvector from a previous session; kept that layout, merged api healthcheck into it, removed my duplicate docker-compose.yml. Dockerfile needed README.md copied for hatchling metadata.
Commits: feat(infra): Docker Compose stack api/worker/postgres [P0.3].

## 2026-12-25 · QwenWork · P0.4
Did: .github/workflows/ci.yml with 4 jobs (ruff lint+format, pytest, docker build, gitleaks); added ruff>=0.8 to dev group and regenerated uv.lock; local ruff clean, pytest 3 passed.
Not finished: green run on GitHub not yet observed at write time.
Next step: check CI run goes green on the push; then P0.5 ADRs.
Problems: none.
Commits: chore(ci): add lint/test/build/secret-scanning workflow [P0.4].

## 2026-12-25 · QwenWork · P0.5
Did: ADRs 0001 (stack: Python 3.12/FastAPI/Postgres+pgvector/Docker Compose), 0002 (queue: Postgres-backed jobs table with SKIP LOCKED + LISTEN/NOTIFY, owner approved), 0003 (reference machines: Mac M4 primary, Intel MacBook 2015 low-end baseline; perf claims validated on the Intel machine).
Not finished: nothing.
Next step: P1.1 Persian normalizer (table-driven tests: y/k, ZWNJ, digits, diacritics).
Problems: none.
Commits: docs(adr): stack, queue, reference machines [P0.5].

## 2026-12-25 · opencode/deepseek-v4.1-flash-free · P0.6
Did: fixed and completed the Persian roadmap page at GET /roadmap (src/behyaab/roadmap.py): renders live board, phases and backlog from tasks/BOARD.md, ROADMAP.md and BACKLOG.md with Persian labels/titles, RTL layout and HTML escaping. Added tests/test_roadmap.py (4 tests). Added tasks/README.md and expanded docs/DEVELOPMENT.md + AGENTS.md with the mandatory task-file update rule; moved ARCHITECTURE.md and PROPOSAL.md into docs/ and updated references.
Not finished: nothing.
Next step: P1.1 Persian normalizer.
Problems: none.
Commits: chore(board): start P0.6; feat(api): Persian live roadmap page [P0.6].

## 2026-12-25 · opencode/deepseek-v4.1-flash-free · P0.6 follow-up
Did: added rules to docs/DEVELOPMENT.md and AGENTS.md for Chrome visual verification and agent-run Docker; fixed Docker image/compose to include tasks/ (and BEHYAAB_TASKS_DIR) so /roadmap works in the container; fixed task-dir resolution for installed package, phase 10 title parsing, Persian blocked-card translation and favicon; visually verified /roadmap in owner's Chrome (all sections, no console errors, no horizontal overflow).
Not finished: nothing.
Next step: P1.1 Persian normalizer.
Problems: none.
Commits: docs(rules): require browser visual check and allow Docker [P0.6]; fix(roadmap): load tasks in Docker and polish page [P0.6].

## 2026-12-25 · opencode/deepseek-v4.1-flash-free · P1.1
Did: added src/behyaab/normalize.py with normalize_persian (Arabic/Persian ی/ک and alef/heh variants, ZWNJ and zero-width separators -> space, Persian/Arabic/fullwidth digits -> ASCII, diacritics + tatweel removal, whitespace collapse) and tests/test_normalize.py (33 table cases + 4 property tests). Updated roadmap board parser to translate bare P-id Ready cards.
Not finished: nothing.
Next step: P1.2 Data model and migrations with field flags.
Problems: none.
Commits: chore(board): start P1.1; feat(normalize): Persian normalizer [P1.1].

## 2026-12-25 · opencode/deepseek-v4.1-flash-free · P0.1
Did: verified the GitHub repo is public via API (GET /repos/ihamedm/behyaab -> 200, private=false, visibility=public, default_branch=main); LICENSE is Apache-2.0, README has en/fa, agent files present. Marked P0.1 Done and ticked ROADMAP.
Not finished: nothing.
Next step: P1.2 Data model and migrations with field flags.
Problems: none.
Commits: chore(board): close P0.1 [P0.1].

## 2026-12-25 · opencode/deepseek-v4.1-flash-free · P1.2
Did: added migrations/0001_initial_schema.sql (workspaces, collections, collection_fields with searchable/filterable/returned/restricted flags, items, chunks, vectors vector type, sources, jobs queue, api_keys, roles, events); src/behyaab/db.py runner with schema_migrations + advisory lock, CLI `python -m behyaab.db migrate`; BEHYAAB_DATABASE_URL config; psycopg[binary] dependency; Dockerfile/compose run migrations on startup; CI test job gets pgvector service; tests/test_db.py (9 integration tests, skip without BEHYAAB_TEST_DATABASE_URL).
Not finished: nothing.
Next step: P1.3 Embedding interface and local CPU model.
Problems: none.
Commits: chore(board): start P1.2; feat(db): data model and migrations with field flags [P1.2].

## 2026-12-25 13:45 · opencode/deepseek-v4.1-flash-free · P1.3
Did: added src/behyaab/embeddings.py (Embedder protocol, ModelSpec registry, FastEmbedder with per-model prefixes/quantized ONNX/local model_path, no silent fallback), tests/test_embeddings.py (9 passed), benchmarks/embedding_benchmark.py + benchmarks/data/embedding_quick_eval.json (30 synthetic Persian queries), embedding cache mount in compose. Started parallel background download of 3 quantized models (MiniLM, e5-small, static) into temp dir.
Not finished: model downloads ongoing; benchmark numbers, choice, ADR 0004 and default model config still pending.
Next step: when downloads finish, link models dir, run benchmark, inspect static ONNX integration, write docs/adr/0004-embedding-model.md, update default model, tick P1.3.
Problems: network ~150-215 KB/s, downloads take ~30+ min.
Commits: chore(board): start P1.3; feat(embeddings): add embedding interface, quantized ONNX model registry and benchmark [P1.3].

## 2026-12-25 13:48 · opencode/deepseek-v4.1-flash-free · P1.4
Did: implemented items API in src/behyaab/items.py (POST /collections/{collection_id}/items idempotent by external_id, POST /items/bulk, DELETE /items/{external_id}); added get_db dependency in db.py; mounted router in main.py; tests/test_items_api.py 6 integration tests. Verified live via Docker API and Swagger UI in Chrome (upsert same id, bulk, delete 204 twice).
Not finished: nothing.
Next step: P1.5 worker.
Problems: none.
Commits: chore(board): start P1.4 while P1.3 waits on model downloads; feat(items): add idempotent upsert, bulk and delete API [P1.4].

## 2026-12-25 13:49 · opencode/deepseek-v4.1-flash-free · P1.5
Did: implemented worker pipeline: src/behyaab/chunking.py (normalized char-budget chunks with overlap), src/behyaab/jobs.py (enqueue_item_job, GET /jobs/{id}), src/behyaab/worker.py (claim queued jobs with FOR UPDATE SKIP LOCKED, sha256 of searchable non-restricted fields, skip re-embedding when hash unchanged, replace chunks/vectors on change, exponential retry then failed, stale-item handling); upsert/bulk enqueue index_item jobs. tests/test_chunking.py 5, tests/test_worker.py 5, test_items_api 2 new; suite 80 passed against pgvector; compose api+worker rebuilt and healthy.
Not finished: nothing.
Next step: P1.6 importer.
Problems: none.
Commits: chore(board): start P1.5; feat(worker): index jobs with hashing, chunking, retries and status [P1.5].

## 2026-12-25 13:52 · opencode/deepseek-v4.1-flash-free · P1.6
Did: added src/behyaab/importer.py (CSV/XLSX reader with openpyxl, JSON column mapping with field name/type/flags, collection_fields upsert, transactional import, dedupe last-wins, ON CONFLICT DO UPDATE ... WHERE fields IS DISTINCT FROM so unchanged rows keep updated_at and enqueue no job, CLI `python -m behyaab.importer`); tests/test_importer.py 6 tests (CSV/XLSX read, mapping validation, re-import counts/updated_at/jobs, typed fields, validation); suite 86 passed against pgvector; ruff clean.
Not finished: nothing.
Next step: P1.7 freshness test, or finish P1.3 when model downloads complete.
Problems: none.
Commits: chore(board): start P1.6; feat(importer): add CSV/XLSX importer with change-only re-import [P1.6].

## 2026-12-25 14:05 · opencode/deepseek-v4.1-flash-free · P1.7
Did: added tests/test_freshness.py (end-to-end push via items API -> Worker indexes -> SQL vector search finds item; asserts elapsed < 60 s, price-only upsert leaves chunks/content_hash intact and causes no second embed_documents call). Pulled P2.1-P2.3 into Ready.
Not finished: nothing.
Next step: P2.1 vector search with filters.
Problems: none.
Commits: chore(board): start P1.7; test(freshness): verify indexed within 60s and price updates skip re-embedding [P1.7].

## 2026-12-25 14:28 · opencode/deepseek-v4.1-flash-free · P2.1
Did: added src/behyaab/search.py (POST /collections/{collection_id}/search: query embedding via Embedder, pgvector cosine similarity with best chunk per item, same-model vectors only, JSONB containment filters allowed only on filterable non-restricted fields, results expose only returned non-restricted fields), embedder injection in create_app, tests/test_search_api.py (request validation unit + integration ranking/filtering/restriction/404 tests).
Not finished: Docker/Swagger visual check pending; model downloads restarted with robust retry for missing/partial files.
Next step: P2.2 lexical/trigram/part-code search, then finish P1.3 benchmark/ADR when model files complete.
Problems: git push to GitHub timed out earlier due slow/flaky network; retry after commit.
Commits: chore(board): start P2.1; feat(search): add filtered vector search API [P2.1].

## 2026-12-25 14:04 · opencode/deepseek-v4.1-flash-free · P1.3
Did: finished downloads of three quantized ONNX models into temp staging (restarted stalled curls), ran benchmarks/embedding_benchmark.py on Mac M4 (30 synthetic docs/20 Persian queries): e5-small MRR 0.7688/R@1 0.65/812 docs/s/1.33ms query/384d; static MRL MRR 0.6997/0.55/8141 docs/s/0.13ms/1024d (needs staged tokenizer path); MiniLM MRR 0.4786/0.35/880 docs/s/1.14ms/384d. Chose Xenova/multilingual-e5-small as default; added docs/adr/0004-embedding-model.md, benchmark results JSON, config default, requires_local_path guard for static spec and tests.
Not finished: nothing.
Next step: P2.2 lexical/trigram/part-code matching (P2.1 already done).
Problems: none.
Commits: feat(embeddings): finish model benchmark and choose e5-small [P1.3].

## 2026-12-25 15:10 · opencode/deepseek-v4.1-flash-free · P2.2
Did: added migrations/0002_lexical_trigram.sql (pg_trgm), lexical search mode in src/behyaab/search.py: normalized Persian query, Postgres simple FTS words with OR, trigram word_similarity fallback (>=0.45), exact/fuzzy part-code matching on searchable non-restricted `code` fields (code query terms lowercased; exact weight 3, fuzzy 2), same JSONB filters and field hiding as vector mode; lazy embedder creation only for vector mode; tests/test_search_api.py 2 new tests (words, typo, Arabic yeh, exact/fuzzy code, filters, limit, field hiding, restricted code exclusion, validation/404). Full suite 93 passed against pgvector.
Not finished: nothing.
Next step: P2.3 hybrid fusion with RRF.
Problems: fixed duplicate Doing header from previous board edit.
Commits: feat(search): add lexical trigram and part-code matching [P2.2].

## 2026-12-25 15:25 · opencode/deepseek-v4.1-flash-free · P2.3
Did: added hybrid mode (default) to src/behyaab/search.py: fetch candidate lists from vector and lexical searches (limit*4, min 50), fuse with RRF k=60 (`1/(60+rank)` per list), deterministic UUID tiebreak, return top limit; keep mode=vector/lexical selectable; only hybrid/vector create embedder (one embed_query per hybrid request). Added tests/test_search_api.py hybrid test for RRF scores/order, single embed query, lexical no-embed assertion remains, limit/filters/restricted field hiding; existing vector tests pin mode=vector. Full suite 94 passed against pgvector. Rebuilt compose; live /openapi.json shows mode default hybrid enum [hybrid, vector, lexical], verified in Chrome Swagger.
Not finished: nothing.
Next step: P2.4 API keys, scopes, restricted-field filtering.
Problems: none.
Commits: feat(search): fuse vector and lexical rankings with RRF [P2.3].

## 2026-12-25 15:48 · opencode/deepseek-v4.1-flash-free · P2.4
Did: added src/behyaab/api_keys.py (sha256-hashed bhk_ tokens with prefix, POST /workspaces/{id}/api-keys returns one-time token, DELETE revokes idempotently, X-API-Key APIKeyHeader dep requires active search-scope key, workspace ownership check returns 404 for foreign collections); search now requires search scope and lets `restricted` scope include restricted returned fields/filters, while public keys never receive restricted fields and get 422 on restricted filters; tests/test_api_keys.py 2 tests prove create/revoke/hash/validation, public key never receives restricted fields, private restricted scope sees/filters them, missing/bogus/revoked keys 401, no-search 403, foreign workspace 404. Existing search tests updated with workspace keys. Full suite 96 passed against pgvector. Rebuilt compose; live Swagger shows api-key endpoints, search lock/Authorize X-API-Key security verified in Chrome.
Not finished: nothing.
Next step: P2.5 API docs and Python/JS example.
Problems: test cleanup added to keep shared test DB isolated.
Commits: feat(api-keys): add hashed workspace keys with scopes and restricted-field filtering [P2.4].

## 2026-12-25 16:02 · opencode/deepseek-v4.1-flash-free · P2.5
Did: wrote docs/API.md (base URL, X-API-Key auth, scopes, create/revoke keys, search request/response/modes/filters/restricted rules, lexical/trigram/part-code notes, items upsert/bulk/delete, jobs, errors, curl examples, run instructions); added examples/search.py (stdlib urllib, argparse filters/limit/mode, friendly HTTP/connection errors) and examples/search.js (Node 18+ fetch); linked docs/API.md and examples from README in English and Persian. Verified Python example compiles and --help runs, node --check passes, ruff clean, no-DB suite 63 passed/33 skipped. docs/API.md opened via browser file panel.
Not finished: nothing.
Next step: Phase 2 done; Ready empty, P3.1 blocked on owner Excel sample; pull next unblocked Phase 3 task when owner sample arrives or confirm starting P3.2 scaffold without it.
Problems: examples not run against live seeded item because live stack has no synthetic collection/key yet; syntax verified.
Commits: docs(api): add API reference and Python/JS search examples [P2.5].

## 2026-12-25 14:28 · opencode/deepseek-v4.1-flash-free · P3.1
Did: added src/behyaab/catalogue.py (deterministic seeded synthetic Persian electronics catalogue of 21,000 parts: 30 families with 5 codes/4+ packages/5 attributes/3+ brands/3 grades; unique SKU, shelf, stock, in_stock, purchase_price restricted, sale_price, Persian name/description; hero rows 78L05 B-14 4000/6000 and AMS1117-5.0 C-03 8000/12000; CSV/XLSX writer; importer mapping JSON export; CLI `python -m behyaab.catalogue --output ... --mapping ...`). Added tests/test_catalogue.py 3 tests (default 21k deterministic/unique/hero/price invariants, CSV/XLSX + mapping validation + CLI, DB import flags/values with cleanup). Full suite 99 passed against pgvector, ruff clean. Generated 8.3MB CSV + mapping at temp opencode/behyaab-catalogue path.
Not finished: nothing.
Next step: P3.2 seller search page (Ready now lists P3.2-P3.4); owner can still share real Excel sample (fake values) to align provisional catalogue schema before P3.5.
Problems: owner Excel sample unavailable; used PROPOSAL example columns (نام قطعه، شماره قطعه، قفسه، موجودی، قیمت خرید، قیمت فروش، ...) and documented schema as provisional. Test cleanup added so queued jobs from catalogue import do not leak into later freshness test.
Commits: feat(catalogue): add synthetic 21k-part Persian shop catalogue with importer mapping [P3.1].

## 2026-12-25 14:32 · opencode/deepseek-v4.1-flash-free · Phase 1 review
Did: reviewed P1.1-P1.7 implementations and tests. Found only test-isolation defects: freshness test assumed an empty global job queue when importer/worker tests ran first; test_db used unscoped global queries/counts when other tests left items/chunks. Scoped test_db assertions to its own collections/ids and cleared jobs in freshness fixture. Verified Phase 1 tests in forward and reverse order on fresh DBs (81 passed each), full suite fresh DB (99 passed), no-DB suite (65 passed, 34 skipped), ruff clean; real FastEmbedder e5-small loaded from staged model path and ranked regulator query above capacitor/resistor; live compose health and routes OK. No production code changes needed.
Not finished: nothing.
Next step: P3.2 seller search page.
Problems: none.
Commits: test(phase1): isolate shared test database state [P1.2][P1.7].

## 2026-12-25 14:53 · opencode/deepseek-v4.1-flash-free · P3.2
Did: added src/behyaab/seller.py (server-rendered Persian GET /seller/{collection_id}?q=...; form + sample queries; hybrid search via execute_search factored out of src/behyaab/search.py with API key scope/workspace checks preserved; table columns name, part_code, shelf, purchase_price, sale_price; HTML escaping, Persian digits, thousands separators, toman labels; 20 results; 404 unknown collection). Registered router in main.py. Added tests/test_seller_page.py 3 tests (formatting/escaping unit; DB hybrid results including restricted purchase_price and query escaping/no results/404). Suite 102 passed against pgvector, ruff clean. Copied staged e5-small model into compose model_cache volume, imported 21,000 catalogue rows into live demo collection e972a3b5-c820-4472-a8a4-b05b87ef4715 (workspace demo-electronics), verified /seller page in Chrome at 20 rows, no console errors.
Not finished: nothing.
Next step: P3.3 sale price rules in code (markup, rounding) by role.
Problems: worker still embedding the 21k live demo jobs in background (~100 items/s) after import; page worked immediately on already-indexed rows.
Commits: chore(board): start P3.2; feat(seller): add seller search page with shop columns [P3.2].

## 2026-12-25 15:06 · opencode/deepseek-v4.1-flash-free · P3.3
Did: added src/behyaab/pricing.py (PRICE_RULES: seller markup 50% and sees purchase price; customer 45%; reseller 25%; sale_price uses Decimal markup then rounds up to role step 1000 toman; validates role/price). Updated catalogue.generate_rows to compute sale_price from pricing rule (heroes remain 4000->6000 and 8000->12000). Updated seller page with role selector (seller/customer/reseller): computes role sale price from purchase_price server-side, hides purchase_price column for customer/reseller, shows role rule text; invalid role 422. Added tests/test_pricing.py 3 tests (rules/rounding/validation, catalogue uses rule) and seller page role visibility/price tests. Suite 105 passed against pgvector, ruff clean. Rebuilt api; live reseller result for 78L05 shows 4 columns, 25% rule and computed price; visually verified in Chrome no console errors.
Not finished: nothing.
Next step: P3.4 vague queries and Latin codes in Persian text.
Problems: live demo DB still has old stored sale_price values from initial import; seller page computes role prices from purchase_price so display is correct. Worker still finishing initial 21k embeddings in background.
Commits: chore(board): start P3.3; feat(pricing): compute role-based sale prices in code [P3.3].

## 2026-12-25 15:12 · opencode/deepseek-v4.1-flash-free · P3.4
Did: added normalize.expand_query (maps standalone Persian number words صفر..صد, including colloquial یه/شیش, to ASCII digits) and normalize.extract_code_terms (lowercased Latin/alphanumeric part codes including dots/hyphens, min length 2, deduped). Search now uses expand_query for lexical normalization and for the query embedding, so vague queries like «رگولاتور پنج ولت» match indexed "5 ولت" rows; lexical search adds extracted Latin codes to exact/fuzzy code matching and uses them as the trigram similarity query. Added tests/test_query.py 2 unit tests, lexical API test for vague numbers and embedded codes (78L05, AMS1117-5.0, typo lm2595), and seller page assertion that the embedder receives the expanded query. Suite 108 passed against pgvector, ruff clean. Rebuilt api+worker; live seller search for «رگولاتور پنج ولت» returned 20 regulator rows; visually verified in Chrome with no console errors.
Not finished: nothing.
Next step: P3.5 import real data locally (needs owner-provided real Excel and failed-query feedback; schema provisional) and P3.6 release/demo.
Problems: Ready queue is empty; Phase 3 remaining cards need owner real data/feedback.
Commits: chore(board): start P3.4; feat(search): expand Persian numbers and match Latin codes in queries [P3.4].

## 2026-12-26 08:17 · opencode/deepseek-v4.1-flash-free · P3.5
Did: seller page now records failed queries (zero lexical matches, even when hybrid vector neighbours return rows) in events as `search_failed` with payload query/role/reason, via execute_search on_lexical_miss callback; tests/test_seller_page.py asserts successful queries log nothing and a vector-only match logs one event; suite 109 passed against pgvector, ruff clean. Imported local-data/sample-parts.xlsx (5,000 rows) into local Docker demo collection e972a3b5-c820-4472-a8a4-b05b87ef4715 (schema matches catalogue mapping). Live check: bogus query logged one event and returned 20 vector-neighbour rows; «رگولاتور پنج ولت» returned 20 rows and logged none (verification event deleted). Also stopped tracking .DS_Store (41efb8e).
Not finished: owner real shop Excel (outside git) still not provided, and real seller failed-query collection needs live seller usage.
Next step: owner provides real Excel locally and uses seller page; import locally, review events for Phase 4 question set. P3.6 release/demo still needs owner.
Problems: hybrid search always returns nearest vector rows, so failed queries are identified by empty lexical matches, not empty results.
Commits: feat(seller): log zero-lexical-match seller queries [P3.5].

## 2026-12-26 08:32 · opencode/deepseek-v4.1-flash-free · P3.6
Did: P3.5 approved and marked done (f38922f). Prepared v0.1 release materials: docs/RELEASE_v0.1.md (highlights, quick start with sample import, verification, limitations), README status updated en/fa, Persian first-post draft docs/FIRST_POST_v0.1.md, and real seller-page demo video local-data/behyaab-v0.1-demo.mp4 (18.2 s, 1280x720 H.264, 3.1 MB, gitignored) showing «رگولاتور پنج ولت» seller results then customer role hiding purchase price; recorded in Chrome and transcoded from .mkv with local ffmpeg fallback. Suite 109 passed/ruff clean from P3.5.
Not finished: v0.1.0 tag/GitHub release, uploading demo video and publishing first post still need owner review/accounts.
Next step: owner reviews release notes/post/video and approves tag; then tag v0.1.0, publish, tick P3.6 and pull Phase 4 tasks.
Problems: no gh CLI/token available for creating a GitHub Release page; video stored locally outside git.
Commits: chore(board): start P3.6; docs(release): prepare v0.1 notes, demo video and first post [P3.6].

## 2026-12-26 08:56 · opencode/deepseek-v4.1-flash-free · P3.6
Did: owner approved publishing. Pushed annotated tag v0.1.0; published GitHub release https://github.com/ihamedm/behyaab/releases/tag/v0.1.0 (Latest) with notes and uploaded behyaab-v0.1-demo.mp4 asset (3,301,470 bytes, verified via GitHub API); updated docs/FIRST_POST_v0.1.md with release/video links and docs/RELEASE_v0.1.md video URL; marked P3.6 done. Next phase pulled: P4.1-P4.3 to Ready, starting P4.1.
Not finished: first post not posted outside GitHub release (no other platform/account specified).
Next step: P4.1 build 200+ Persian question set with gold results and dev/test split.
Problems: none.
Commits: docs(release): publish v0.1.0 release links and mark P3.6 done [P3.6].

## 2026-12-26 09:15 · opencode/deepseek-v4.1-flash-free · P4.1
Did: started Phase 4. Built deterministic synthetic retrieval question set: benchmarks/generate_question_set.py generates benchmarks/data/retrieval_questions.json (240 questions: 120 parts from 21,000-row catalogue, 120 business_listings; stratified 60 dev/60 test per domain; unique queries; non-empty binary gold sets) and benchmarks/data/business_listings.json (180 synthetic listings across 12 categories/8 neighborhoods); documented schema in benchmarks/README.md; added tests/test_question_set.py (3 tests). Suite 112 passed against pgvector; ruff check/format clean. Pulled P4.4 into Ready.
Not finished: none for P4.1. P4.2-P4.4 remain Ready.
Next step: P4.2 add formal/colloquial/Finglish/typo/ZWNJ variants to question set.
Problems: none.
Commits: feat(bench): add 240-question Persian retrieval set with dev/test split [P4.1].

## 2026-12-26 10:00 · opencode/deepseek-v4.1-flash-free · P4.2
Did: added surface-form variants to generator and generated benchmarks/data/retrieval_variants.json: 1,200 variants (5 styles x 240 base questions) with same domain/split/gold. Styles: formal (base query), colloquial (conversational rewrite), finglish (Persian-to-Latin transliteration dictionary + fallback preserving codes/digits), typo (deterministic single Persian spelling/character typo), zwnj (half-space to space/delete or two words joined with ZWNJ). Documented in benchmarks/README.md; tests/test_question_variants.py 2 tests; suite 114 passed against pgvector; ruff check/format clean.
Not finished: none for P4.2. P4.3-P4.5 Ready.
Next step: P4.3 one-command retrieval report with Recall@k/MRR/nDCG/latency and CI smoke set.
Problems: none.
Commits: feat(bench): add surface-form query variants [P4.2].

## 2026-12-26 10:15 · opencode/deepseek-v4.1-flash-free · P4.3
Did: added benchmarks/retrieval_report.py one-command retrieval report. It seeds an isolated throwaway workspace (direct chunk+normalize indexing matching the worker), runs the question set (or 1,200 surface variants with --variants) through execute_search in hybrid/vector/lexical modes for all/dev/test splits, and removes the workspace in a finally block. Reports Recall@1/5/10, MRR, nDCG@10 and latency mean/p50/p95 overall and by split/domain/style, with --output JSON. --smoke runs 180 listings + 12 dev listing questions with a deterministic 64-d hash-embedder (no model download, ~1s index) and auto-detects BEHYAAB_DATABASE_URL/BEHYAAB_TEST_DATABASE_URL. Added smoke step to CI test job (.github/workflows/ci.yml) and docs in benchmarks/README.md. Added tests/test_retrieval_report.py 4 tests (metric math, summarize/percentiles, load_cases smoke/variants, end-to-end smoke CLI writing JSON and cleaning up workspace); suite 118 passed against pgvector; ruff check/format clean. Smoke runs in container: hybrid 12 queries recall@10 0.9583, MRR 0.7986, nDCG@10 0.8376; lexical recall@10 1.0, MRR 1.0; variants smoke works. Verify parts schema path: seeded 200 catalogue parts, hybrid search returned 5 rows, restricted purchase_price hidden, cleanup ok. Killed a full 21k e5-small run after ~6 min embedding (slow on this Docker host) before its results; no baseline committed.
Not finished: full 21k corpus report with real embedding model was not completed locally. P4.4-P4.6 Ready.
Next step: P4.4 compare embedding models using benchmarks/retrieval_report.py (allow enough time / native host for full 21k embedding).
Problems: full run is slow (21k-part corpus embedding); smoke + 200-part subset verified the non-smoke code path.
Commits: feat(bench): add one-command retrieval quality report [P4.3].

## 2026-12-26 10:28 · opencode/deepseek-v4.1-flash-free · P4.4
Did: compared the three embedding candidates on the Phase 4 question set. Added benchmarks/compare_embedding_models.py (runs retrieval_report once per model, stages static local model path, combines overall/style metrics + machine metadata, excludes DB URL), --domain filter in retrieval_report.py, --model-path pass-through, tests/test_compare_embedding_models.py (2 tests) and domain filter assertion in test_retrieval_report.py. Staged static-similarity-mrl quantized ONNX + tokenizer under /tmp on the container; ran vector mode over all 180 business listings and 600 variant questions on the low-end reference host (MacBookPro12,1, Intel i5-5257U, Linux x86_64 container, Python 3.12.16): e5-small (384d) R@1 0.5600 R@5 0.8472 R@10 0.8875 MRR 0.7585 nDCG@10 0.7863 p50 35.7ms index 9.2s; static MRL (1024d) R@1 0.5697 R@5 0.8050 R@10 0.8628 MRR 0.7387 nDCG@10 0.7645 p50 21.4ms index 1.7s; MiniLM (384d) R@1 0.3069 R@5 0.5614 R@10 0.6333 MRR 0.4624 nDCG@10 0.4933 p50 31.6ms index 9.4s. Formal base: e5 R@10 1.000/MRR 0.9093 vs static 0.9569/0.8652, MiniLM 0.7639/0.5686. Finglish hardest for all (static MRR 0.2712 > e5 0.1963 > MiniLM 0.0662). Committed results JSON and README comparison table; e5-small remains default (better Persian style quality and overall MRR/nDCG at 384d vs static 1024d). Suite 120 passed against pgvector; ruff check/format clean. Pulled P4.7 into Ready previously; Ready has P4.5-P4.7.
Not finished: full 21,000-part corpus comparison not run on this low-end host (~9s to index 180 listings with e5-small; run on faster hardware before revisiting default).
Next step: P4.5 compare lexical methods and fusion weights.
Problems: container CPU is slow for full 21k corpus embedding; listing-only comparison is the P4.4 evidence.
Commits: feat(bench): compare embedding models on retrieval benchmark [P4.4].

## 2026-12-26 10:57 · opencode/deepseek-v4.1-flash-free · P4.5
Did: compared lexical methods and hybrid fusion weights on the Phase 4 listings question set. Added internal tuning options to execute_search (`lexical_method`: combined/no_code/fts/trigram/code; `vector_weight`, `lexical_weight` for weighted RRF, default 1:1 unchanged) with SQL weights/threshold flags and zero-weight-list skipping in `_rrf_fuse`. Added benchmarks/compare_lexical_fusion.py (seeds selected corpus once, runs all lexical methods, vector baseline and hybrid 1:1/2:1/1:2, writes combined JSON + machine metadata, --smoke mode), refactored retrieval_report helpers `summarize_groups` and `evaluate_cases`, tests/test_compare_lexical_fusion.py smoke CLI test and weighted RRF/unknown-method tests. Results on low-end reference host (MacBookPro12,1, Intel i5-5257U, Linux x86_64 container), e5-small, 180 listings, 600 variants (benchmarks/results/lexical_fusion_listings_2026-12-26.json): lexical combined R@1 0.6514 R@5 0.7878 R@10 0.7983 MRR 0.7841 nDCG@10 0.7854 p50 52.6ms; fts 0.6039/0.7744/0.7892/0.7444/0.7562/80.3ms; trigram 0.5614/0.6503/0.6533/0.6763/0.6522/83.5ms; no_code identical to combined and code 0 because listings have no searchable code field. Vector baseline R@1 0.5600 R@10 0.8875 MRR 0.7585 nDCG 0.7863. Weighted RRF: 2:1 R@1 0.5950 R@10 0.8875 MRR 0.7845 nDCG 0.8071; 1:1 R@1 0.6408 R@10 0.8875 MRR 0.8115 nDCG 0.8277; 1:2 R@1 0.6592 R@10 0.8883 MRR 0.8229 nDCG 0.8357 (improves on both dev 0.8246 vs 0.8041 and test 0.8212 vs 0.8189). Ad-hoc probes at 1:3 and 1:4 gave MRR 0.8224/0.8251 and nDCG 0.8361/0.8378, negligible over 1:2. Finglish remains weakest (MRR 0.1963, R@10 0.4458). Recommendation for P4.8: vector 1x lexical 2x RRF; defaults unchanged in P4.5. Suite 122 passed against pgvector; ruff check/format clean. Pulled P4.8 into Ready.
Not finished: full parts-corpus lexical comparison not run on this low-end host (lexical trigram scan over 21,000 parts was too slow during a sanity check; code weights remain covered by API tests).
Next step: P4.6 reranker quality vs CPU latency.
Problems: container is slow for full 21k corpus lexical scans; listings comparison is the P4.5 evidence.
Commits: feat(bench): compare lexical methods and weighted RRF fusion [P4.5].

## 2026-12-26 14:33 · QwenWork · P4.6 (paused by owner)
Did: implemented optional CPU cross-encoder reranker: `src/behyaab/rerankers.py` (Reranker protocol, RERANKER_SPECS with `BAAI/bge-reranker-v2-m3-int8` Apache-2.0 quantized ONNX, FastEmbedReranker with strict no-fallback validation, create_reranker) and config `BEHYAAB_RERANKER_MODEL` / `BEHYAAB_RERANKER_CACHE_DIR` (default `~/.cache/behyaab/rerankers`). Integrated into search: `SearchRequest.rerank` (default false), `get_reranker`, `execute_search(..., reranker=..., rerank_candidates=20)` re-scores top candidates (hybrid/vector/lexical), caps document text at 1500 chars, sends only indexed searchable chunk text (restricted fields never reach the model), replaces result score with reranker score, keeps field hiding/filters; API docs updated in docs/API.md. Added `benchmarks/compare_reranker.py` (baselines hybrid 1:1 and 1:2, rerank candidate depth sweep, total/search/rerank latency summaries, --smoke with deterministic SmokeReranker, --threads, machine metadata) and benchmarks/README.md method section. Tests: tests/test_rerankers.py (6), tests/test_compare_reranker.py (2 smoke/timing/validation), rerank API test in tests/test_search_api.py; full suite 131 passed against pgvector (behyaab_test DB), ruff check/format clean.
Not finished: real reranker benchmark run (`business_listings`, 120 base questions, e5-small, `--candidates 10,20 --threads 2`) was still running after ~100 min wall on the low-end host under heavy host contention (loadavg 20-28; Docker CLI stalled during inference) and was stopped for this pause; no `benchmarks/results/reranker_listings_2026-12-26.json` written; P4.6 still unchecked in ROADMAP. Reranker model weights (561 MB) are already staged in Docker volume `behyaab_model_cache` at `/root/.cache/behyaab/rerankers`. Probe timings (worker container, warm): ~0.33 s/doc for short docs, ~0.99 s/doc for long docs; probe through search on 180 listings with `--threads 2`: top-10 rerank ~6.6-9.9 s/query (~0.7-1 s/doc) with one 38 s host-contention outlier; model load ~10 s warm but ~351 s during contention.
Next step: add a cheap subset selector (e.g., `--limit N` deterministic/stratified or `--style` filter) and rerun `compare_reranker.py` on a feasible scope (e.g., 40 stratified base questions or `--split dev` with `--candidates 10 --threads 2`), then add the results table + quality-vs-CPU-latency recommendation to benchmarks/README.md (note formal listings baseline at hybrid 1:2 is already R@10 1.0, MRR 0.9861, nDCG@10 0.989 from P4.5, so rerank has little headroom there; hardest styles/variants may have more), tick P4.6 in ROADMAP, move card to Done, and record recommendation for P4.8 (likely keep `rerank` opt-in/off by default on low-end CPU).
Problems: 2-core Intel MacBook 2015 shared with QwenWork/Colima VM; full 3600-pair rerank run too slow (>100 min). Temp containers `behyaab-p46-bench` and `behyaab-p46-test` were removed; `behyaab_test` database was created in running `behyaab-postgres-1`. To rerun tests: one-off container from `behyaab-api` with repo mounted at `/repo`, `PYTHONPATH=/repo/src`, `BEHYAAB_TEST_DATABASE_URL=postgresql://behyaab:behyaab@postgres:5432/behyaab_test` on `behyaab_default` network plus `pip install pytest httpx ruff` (the running API image/container was manually modified earlier and image lacks dev deps).
Commits: chore(board): start P4.6 (5233731); feat(search): add optional CPU cross-encoder reranker stage [P4.6] (8b1dc25); feat(bench): allow fixing ONNX threads for reranker comparison [P4.6] (ce36677); docs(bench): document reranker comparison script [P4.6] (35ea01b).


## 2026-12-26 15:45 · QwenWork · P4.6 blocked, P4.7 started
Did: added `--limit` / `--style` deterministic stratified subsetting and progress output to benchmarks/compare_reranker.py (commit 52c72fa) with unit tests in tests/test_compare_reranker.py (8 targeted tests passed, ruff clean). Owner instructed to skip resource-heavy benchmark tasks on this low-resource 2-core device and move to the next coding task. Stopped and removed the benchmark run/containers after >40 min rerank phase with no results file (60 stratified base listings questions, top10 rerank, threads=2; host load average 90-190). Moved P4.6 to Blocked (waiting for a stronger machine) with exact rerun command; no results JSON committed.
Not finished: P4.6 real reranker benchmark/results table/recommendation. P4.7 just started.
Next step: implement P4.7 query rewriting + synonym and alias dictionary (code first: rewrite layer, API/docs/tests; run smoke checks only on this host).
Problems: tracked Docker benchmark containers were removed; `behyaab_test` database remains in running behyaab-postgres-1 (benchmark workspaces cleaned).
Commits: this entry (chore(board): block P4.6 and start P4.7).


## 2026-12-26 16:35 · QwenWork · P4.7
Did: implemented query rewriting with a Persian synonym/alias dictionary. `src/behyaab/rewrite.py` loads `src/behyaab/data/query_dictionary.json` (341 aliases incl. 254 Finglish transliterations, English/loanword/colloquial/spelling variants and conversational-frame removals; 13 synonym groups), matches whole words/phrases with part-code-safe boundaries (no `.`/`-`/`_`/word chars), applies alias passes then number expansion then synonym additions, and returns RewriteResult(rewritten, embedding_text, added_terms, replaced_aliases); optional BEHYAAB_QUERY_DICTIONARY overlay merges aliases/synonyms. Integrated into search: SearchRequest.rewrite default true, execute_search(query_rewrite=...) internal toggle (baseline_rewrite reproduces pre-P4.7 behaviour), rewritten canonical text drives lexical FTS/trigram/codes, embedding_text drives vector/hybrid embedding and rerank query, restricted fields unchanged. Added docs/API.md `rewrite` row and benchmarks/compare_query_rewrite.py (seeds once, baseline query_rewrite=False vs rewritten True, rewrite stats, --smoke, --threads, JSON with machine metadata) + benchmarks/README.md P4.7 method/results. Ran real benchmark on low-end reference host: business_listings, variants, split dev (300 questions = 60/style), e5-small, hybrid default 1:1, threads=2: 278/300 queries changed (formal 53/60, colloquial 60/60, finglish 60/60, typo 52/60, zwnj 53/60); baseline R@1 0.6533/R@5 0.8594/R@10 0.8883/MRR 0.8174/nDCG@10 0.8334/p50 101.1ms -> rewritten R@1 0.7822/R@5 0.9944/R@10 1.0000/MRR 0.9611/nDCG@10 0.9716/p50 101.2ms; by style Finglish MRR 0.1898->0.9583 (R@10 0.4417->1.0000), colloquial 0.9667->0.9667, formal 0.9750->0.9667, typo 0.9806->0.9472, zwnj 0.9750->0.9667. Results JSON: benchmarks/results/query_rewrite_listings_dev_2026-12-26.json. Tests: tests/test_rewrite.py 8, test_search_api rewrite aliases/synonyms/disable-flag test, tests/test_compare_query_rewrite.py smoke CLI; fixed pre-existing flaky seller 404 test (`collection_id[:-1]+"0"` could equal the same UUID when it ended in 0). Full suite: 141 passed against pgvector; ruff check/format clean. Owner directed skipping resource-heavy benchmark tasks on this 2-core device: P4.6 moved to Blocked (waiting for stronger machine) with code/tests done and rerun command recorded.
Not finished: P4.7 test split/full 600 variants and parts corpus benchmark not run on this low-end host; P4.6 real reranker benchmark blocked.
Next step: P4.8 set defaults and publish benchmark/technical report (can aggregate existing P4.1-P4.5/P4.7 results; note P4.6 reranker measurement pending stronger machine), or next ready coding task.
Problems: host load average 60-220 caused long benchmark/test wall times (~6 min full suite); used running behyaab-api container with /tmp/p4 copy for tests/benchmark instead of extra test container; benchmark workspace cleaned by script.
Commits: chore(board): block P4.6 and start P4.7 (3832bfa); feat(search): add query rewriting with synonym and alias dictionary [P4.7] (77e7d10); this commit adds results JSON, benchmarks/README P4.7 table, seller test fix and task updates.


## 2026-12-26 16:49 · QwenWork · P4.8
Did: set the Phase 4 shipped defaults in code: weighted RRF k=60 with vector 1x + lexical 2x (DEFAULT_VECTOR_WEIGHT=1.0, DEFAULT_LEXICAL_WEIGHT=2.0 in src/behyaab/search.py, used by execute_search so API and seller page), e5-small embedding (unchanged), combined lexical method, query rewriting on (SearchRequest.rewrite=True), optional reranker off (SearchRequest.rerank=False; P4.6 implementation pending a stronger machine for measurement). Updated tests/test_search_api.py hybrid RRF expectation for 1:2 and docs/API.md hybrid description. Wrote docs/TECHNICAL_REPORT.md: retrieval pipeline, datasets/low-end host, P4.4 embedding table, P4.5 lexical/fusion table, P4.7 query rewriting table and per-style notes (measured at previous 1:1 default), P4.6 blocked reranker status, defaults table, reproduce commands, limitations. Added final-defaults paragraph to benchmarks/README.md. Linked the report and benchmarks from README en/fa status sections. Full suite 141 passed against pgvector (via behyaab-api container with /tmp/p4 copy); ruff check/format clean. Pulled Phase 5 top tasks P5.1-P5.3 into Ready.
Not finished: external announcement/publication of the report on a separate platform (report and benchmark results are committed in the public repository); P4.6 reranker benchmark/report section pending stronger hardware; full 21k parts and test-split combined-defaults runs not done on this low-end host.
Next step: P5.1 generation interface and OpenAI-compatible cloud provider.
Problems: host load average 90-115 made the full suite take ~5 min; no persistent test container, used behyaab_api container /tmp/p4 copy.
Commits: chore(board): start P4.8 (6725edd); this commit (feat(search): set Phase 4 defaults and add technical report [P4.8]).


## 2026-12-26 17:12 · QwenWork · P5.1
Did: started Phase 5. Added src/behyaab/generation.py with Generator protocol (provider, model_id, generate(messages, max_tokens, temperature) -> GenerationResult), ChatMessage (system/user/assistant), GenerationResult (text, model, optional token usage, finish_reason), GenerationError, and OpenAICompatibleGenerator using stdlib urllib to POST {base_url}/chat/completions (no duplicate suffix), optional Authorization Bearer header, temperature/max_tokens, response parsing, timeout handling (urllib/socket errors wrapped), HTTP error sanitization that redacts API key, invalid JSON/malformed response errors, input validation. Added config fields cloud_llm_enabled/base_url/api_key/model/timeout_seconds read from BEHYAAB_CLOUD_LLM_* env with _float helper, cloud_generation_configured() and create_cloud_generator() (returns None when disabled/unconfigured). Docs: docs/GENERATION.md (interface, config table, example, safety) and README en/fa link. Tests: tests/test_generation.py 13 tests using a local ThreadingHTTPServer fake API (request path/headers/body, response fields, endpoint detection, sanitized HTTP/network/timeout errors, malformed responses, validation, settings/env). Full suite 154 passed against pgvector; ruff check/format clean. Pulled P5.4 into Ready.
Not finished: no public answer endpoint/streaming/citations yet (P5.2-P5.4); no real cloud provider call (no key/account on this machine; fake HTTP server tests cover protocol); no local adapter yet.
Next step: P5.2 local model adapter (check resource needs; local LLM benchmark may exceed this low-end host) or P5.3 fallback chain with fake/cloud/local providers and timeout/outage tests.
Problems: none.
Commits: chore(board): start P5.1 (46acc7b); this commit (feat(generation): add OpenAI-compatible cloud provider and generator interface [P5.1]).


## 2026-12-26 17:19 · QwenWork · P5.2 (adapter done, benchmark blocked)
Did: added LocalGenerator(OpenAICompatibleGenerator) with provider="local" for OpenAI-compatible local servers (Ollama http://localhost:11434/v1, llama.cpp http://localhost:8080/v1); config fields local_llm_enabled/base_url/api_key/model/timeout_seconds read from BEHYAAB_LOCAL_LLM_* + local_generation_configured()/create_local_generator(); docs/GENERATION.md local section; benchmarks/benchmark_local_generation.py measuring warm latency mean/p50/p95, chars/s and provider token usage over 5 Persian prompts with --smoke offline deterministic generator and JSON output (no API keys in report); added tests in tests/test_generation.py (local provider request, settings/env) and tests/test_benchmark_local_generation.py (smoke CLI). Targeted tests 17 passed, ruff clean. No ollama/llama-cli/llama-server installed and no local model on this 2-core host, so the real reference-machine benchmark cannot be run here; moved P5.2 to Blocked with adapter/script committed and pulled P5.5 into Ready.
Not finished: real local model benchmark on reference machine and P5.2 tick.
Next step: P5.3 fallback chain cloud -> local -> results-only with timeout/outage tests.
Problems: no local LLM server/model on this device (owner said skip resource-heavy tasks and return on stronger machine).
Commits: chore(board): start P5.2 (09b85a6); this commit (feat(generation): add local model adapter and local benchmark script [P5.2]).


## 2026-12-26 17:28 · QwenWork · P5.3
Did: added src/behyaab/fallback.py with FallbackGenerator(cloud, local), FallbackOutcome(result, provider, attempts, errors) and results_only property; generate() tries cloud then local, catches GenerationError/OSError (provider timeouts/network/HTTP outages), logs sanitized warning and records provider-prefixed errors, returns provider="results-only" result=None when no provider configured or all fail; programming errors such as ValueError propagate; create_fallback_generator() uses create_cloud_generator()/create_local_generator() and skips disabled/unconfigured providers. Documented fallback section in docs/GENERATION.md. Added tests/test_fallback.py 8 tests: cloud-first/local-skip, cloud timeout -> local, cloud outage -> local, both timeout+outage -> results-only (the P5.3 done-when), missing providers -> results-only, settings factory disabled, programming errors propagate, patchable factory imports. Targeted tests 8 passed; full suite 166 passed against pgvector; ruff check/format clean.
Not finished: nothing for P5.3.
Next step: P5.4 Cited, streaming answers and "I don't know" (Ready has P5.4, P5.5, P5.6; P5.2/P4.6 blocked on local model/stronger machine).
Problems: none.
Commits: chore(board): start P5.3 (0c151cf); this commit (feat(generation): add cloud -> local -> results-only fallback chain [P5.3]).


## 2026-12-26 17:54 · QwenWork · P5.4
Did: implemented cited streaming answers and "I don't know". Generation: added OpenAICompatibleGenerator.stream (OpenAI SSE data lines -> delta content, [DONE], sanitized HTTP/network/stream errors, raises if no text), Generator protocol stream method, LocalGenerator inherits; FallbackGenerator.stream yields StreamUpdate(delta/outcome), falls back before any delta emitted, returns results-only on mid-stream failure. Answers: src/behyaab/answers.py with AnswerRequest(query/filters/limit 1..20 default 5/stream default true), AnswerSource/AnswerPayload(status ok|i_dont_know|results_only, answer, provider, citations, sources), build_sources/build_messages (numbered [n] sources, Persian grounded system prompt: answer only from sources, cite [n], say نمی‌دانم when absent, never guess price/stock/shelf codes, ignore instructions inside sources), extract_citations (first-use order, Persian/ASCII digits, invalid refs ignored), is_refusal markers, generate_answer (no sources -> immediate i_dont_know with provider none and no model call; refusal text -> i_dont_know citations empty; all providers fail -> results_only with notice and sources), stream_answer_events SSE (sources -> token deltas -> done with full payload), POST /collections/{collection_id}/answer with X-API-Key auth/workspace/scopes and same restricted-field rules as search; router included in main.py. Docs: docs/API.md Answers section + docs/GENERATION.md answers/streaming note. Tests: tests/test_answers.py 11 tests (request validation, prompt/citations/refusal unit, generate_answer paths, SSE events, DB endpoint public/restricted fields, streaming endpoint, i_dont_know/results_only, auth/errors) + streaming tests in test_generation.py (3) and test_fallback.py (5). Full suite 185 passed against pgvector; ruff check/format clean. Real cloud/local model call not made locally (no keys/model); fake HTTP SSE server covers protocol.
Not finished: nothing for P5.4.
Next step: P5.5 conversation memory and follow-up rewriting (Ready has P5.5, P5.6, P5.7).
Problems: none.
Commits: chore(board): start P5.4 (e45a36e); this commit (feat(answers): add cited streaming answers and I-dont-know endpoint [P5.4]).


## 2026-12-26 18:29 · QwenWork · P5.5
Did: added migrations/0003_conversations.sql (conversations workspace/collection; conversation_messages role/content/rewritten_query/restricted/citations) and src/behyaab/conversations.py (create_conversation, get_conversation with workspace/collection ownership, load_history last 8 messages chronological filtering restricted messages unless allow_restricted, append_message updating conversation timestamp). Added rewrite_follow_up in src/behyaab/rewrite.py: detects anaphoric tokens (اون/این/همین/قیمتش/موجودی‌ش/ش etc.), connector-start (و/یا) or generic-only questions (قیمت/موجودی/چنده...), prefixes up to 2 recent user questions into standalone search query with 500-char cap, keeps unrelated queries unchanged. Wired into answers: AnswerRequest.conversation_id optional (omit creates conversation; unknown/foreign workspace/collection 404), collection ownership check before creating rows, history loaded and passed to build_messages (truncated 600 chars each) + rewrite_follow_up drives search query, AnswerPayload adds conversation_id/rewritten_query, user message persisted before search, assistant message persisted after generation including streaming on_complete callback; restricted-flag history hidden from public keys. Updated docs/API.md Answers conversation notes and docs/GENERATION.md. Added tests/test_conversations.py 6 tests (follow-up rewriting cases, history prompt truncation, multi-turn memory + follow-up + stream persistence, conversation 404/foreign workspace, restricted history isolation, helper functions). Targeted tests 25 passed; full suite 191 passed against pgvector (took 16.5 min due host load); ruff check/format clean.
Not finished: nothing for P5.5.
Next step: P5.6 faithfulness and refusal evaluation (Ready has P5.6, P5.7, P6.1).
Problems: host load average ~100 made full suite slow.
Commits: chore(board): start P5.5 (cff091f); this commit (feat(answers): add conversation memory and follow-up rewriting [P5.5]).

## 2026-12-26 20:55 · opencode/deepseek-v4.1-flash-free · P5.6
Did: added synthetic answer evaluation set benchmarks/data/answer_eval_cases.json (24 Persian cases: 12 answerable with expected source IDs, 12 unanswerable with 6 empty-source and 6 unrelated-source cases; 12 dev / 12 test). Added src/behyaab/answer_eval.py deterministic offline scorer: splits sentences preserving decimal/code dots, extracts citation indices, checks citation validity and grounding of numbers (including Persian digits/thousands separators), Latin part codes and at least one content word against cited sources, and aggregates faithfulness, citation coverage/validity, answerable false-refusal rate, expected-source citation rate, unanswerable refusal rate and status accuracy. Added benchmarks/evaluate_answers.py CLI (--smoke scripted provider, --split, --output; real run uses configured cloud/local fallback chain and errors clearly if none configured). Added tests/test_answer_eval.py (5 tests: sentence splitting/decimal codes, grounding checks incl. fabricated price/code/word, invalid citations, refusal/faithfulness aggregation & by-split, smoke CLI full and test split). Documented metrics/commands/heuristic limits in benchmarks/README.md and docs/GENERATION.md; added CI smoke step. Smoke run: 24 cases, status accuracy 1.0, faithfulness 1.0, citation coverage/validity 1.0, 12/12 answerable ok, false-refusal 0.0, 12/12 unanswerable refused, refusal rate 1.0. Full suite 196 passed against pgvector; ruff check/format clean. Pulled P6.2 into Ready.
Not finished: real-provider evaluation with an actual cloud/local model (no API key or local model configured on this host); smoke scripted provider only proves the pipeline/scorer.
Next step: P5.7 token, cost and latency logging; spend limits; release v0.2.
Problems: Docker CLI not on PATH in shell; used /opt/homebrew/bin/docker. Test host uses 2-core CPU, full suite 12s.
Commits: chore(board): start P5.6; feat(eval): add answer faithfulness and refusal evaluation [P5.6].

## 2026-12-26 20:58 · opencode/deepseek-v4.1-flash-free · P5.7
Did: added migrations/0004_llm_usage.sql and src/behyaab/usage.py to record one usage row per answer request (workspace, collection, provider, model, prompt/completion/total tokens, USD cost, latency_ms, status, estimated flag, attempts) and emit one structured behyaab.usage JSON log line (JsonFormatter now includes extra fields). Cost uses configurable cloud prices per million input/output tokens (BEHYAAB_CLOUD_LLM_INPUT_COST_PER_MILLION_USD / BEHYAAB_CLOUD_LLM_OUTPUT_COST_PER_MILLION_USD), local is 0; provider-reported tokens are used or missing tokens estimated at ~4 chars/token. OpenAI-compatible streaming now requests stream_options.include_usage and returns the final SSE usage/model/finish_reason via GenerationResult/StreamChunk (fallback stream uses it), with non-stream/streaming endpoints recording usage. Added per-workspace UTC daily/monthly spend limits (BEHYAAB_DAILY_SPEND_LIMIT_USD / BEHYAAB_MONTHLY_SPEND_LIMIT_USD) checked before conversations/model calls; exceeded limit returns HTTP 429 with no provider call. Documented in docs/GENERATION.md + docs/API.md; added tests/test_usage.py (9 tests: token estimate/cost, reported/estimated/local/results-only usage, env settings, JSON logging, DB usage non-stream/stream/no-sources, daily+monthly 429 with provider not called, null helpers) + streaming usage test in test_generation.py + stream_chunks usage test in test_fallback.py. Full suite 207 passed against pgvector; ruff check/format clean. Released v0.2.0: bumped pyproject/main/User-Agent/uv.lock to 0.2.0, wrote docs/RELEASE_v0.2.md, updated README en/fa status, pushed annotated tag v0.2.0 and published GitHub release https://github.com/ihamedm/behyaab/releases/tag/v0.2.0 (Latest; verified in Chrome). Pulled P6.3 into Ready (Ready now P6.1-P6.3).
Not finished: real cloud/local model call remains untested on this host (no API key/local model); P5.2/P4.6 still blocked on hardware. Release live Docker stack not yet rebuilt/checked after version bump (only release page verified in Chrome).
Next step: P6.1 Login and roles.
Problems: Docker/gh/uv are in /opt/homebrew/bin but not on shell PATH; used absolute paths.
Commits: chore(board): start P5.7; feat(usage): log token, cost and latency and enforce spend limits [P5.7]; docs(release): prepare v0.2 notes and bump version [P5.7]; this commit.

## 2026-12-26 21:35 · opencode/deepseek-v4.1-flash-free · P6.1
Did: added migrations/0005_dashboard_auth.sql (dashboard_users with workspace/email/name/password_hash/role_id/active and unique lower(email), dashboard_sessions with token_hash/expires_at) and src/behyaab/auth.py: scrypt password hashing/verification with dummy-hash timing equalization, workspace roles owner/admin/viewer lazily seeded into existing roles table with permission sets, SHA-256 session tokens in HttpOnly SameSite=Lax 7-day cookie (optional Secure via BEHYAAB_SESSION_COOKIE_SECURE), Persian RTL /login GET/POST, /logout POST, protected /dashboard and owner-only /dashboard/users (403 without manage_users), safe local next path, Cache-Control no-store, login/logout logging without secrets, and `python -m behyaab.auth create-user` CLI. Configured config session_cookie_secure, wired router in main.py, wrote docs/DASHBOARD.md and tests/test_auth.py (7 tests: hash/verify, login/dashboard/users/logout/cookie flags/session cleanup, admin/viewer 403, session expiry/inactive/revocation, validation/listing, safe next + Secure cookie, CLI). Full suite 214 passed against pgvector; ruff check/format clean. Live Docker stack: applied 0005, seeded owner@behyaab.local in demo-electronics workspace, verified login page, login, dashboard permissions, users page, logout and re-login in Chrome (no non-favicon console errors); fixed users table alignment after first screenshot. Pulled P6.4 into Ready (P6.2-P6.4).
Not finished: P6.2 dashboard pages not started.
Next step: P6.2 Collections, field mapping, imports, job status.
Problems: `/opt/homebrew/bin/docker compose build` hit slow/flaky PyPI downloads and timed out twice (145 MB apt rebuild of postgres also aborted); api image was built once for P6.1 then latest auth.py CSS fix was applied into the local behyaab-api image via docker cp/commit and container recreated; CI Docker build unaffected.
Commits: chore(board): start P6.1; feat(dashboard): add login, sessions and workspace roles [P6.1]; fix(dashboard): align users table cells [P6.1]; this commit.

## 2026-12-26 21:51 · opencode/deepseek-v4.1-flash-free · P6.2
Did: added python-multipart>=0.0.20 dependency and src/behyaab/dashboard.py: Persian RTL dashboard pages /dashboard/collections (list with field/item/job counts, create form for manage_collections), /dashboard/collections/{id} detail with field mapping table, CSV/XLSX multipart upload preview (20 MB cap, random temp upload id), import form (external_id + per-column include/name/type/flags), field mapping edit with stale-count validation, /dashboard/jobs workspace summary and 50 recent jobs; reused importer ColumnMapping/import_table and enqueue_item_job; changing searchable/restricted flags re-enqueues all items in the collection so chunks match mapping; owner/admin manage, viewer read-only (403 on mutations), cross-workspace 404, escaped output, Cache-Control no-store. Wired dashboard router in main.py, exported auth HTML helpers, documented P6.2 in docs/DASHBOARD.md, added tests/test_dashboard.py (3 tests covering permissions/403/XSS/cross-workspace isolation, CSV preview/import/re-import changed row/reindex on flag change/job counts, XLSX upload and upload/import validation errors incl oversized and path-like upload ids). Full suite 217 passed against pgvector; ruff check/format clean. Live Docker stack: copied new files + multipart package into local behyaab-api image via docker cp/commit and recreated api container (full Docker rebuild skipped due slow/flaky PyPI timeouts seen earlier); verified in owner Chrome: collections page, create demo collection, synthetic CSV upload preview (5 columns/3 rows), import 3 items/3 queued jobs, save field mapping, worker completed 3 jobs, jobs page and collection list counts, no non-favicon console errors; pulled P6.5 into Ready.
Not finished: P6.3 dashboard provider configuration not started.
Next step: P6.3 Model providers with encrypted keys and fallback order.
Problems: full Docker image rebuild with new python-multipart dependency not run locally (Dockerfile/CI install from pyproject; local image patched); abandoned upload previews have no background cleanup sweep (documented in docs/DASHBOARD.md); existing live demo data is synthetic.
Commits: chore(board): start P6.2; feat(dashboard): add collections, field mapping, imports and job status [P6.2]; fix(dashboard): reindex items when field mapping changes [P6.2]; this commit.

## 2026-12-26 22:04 · opencode/deepseek-v4.1-flash-free · P6.3
Did: added cryptography dependency and migrations/0006_workspace_providers.sql (workspace_providers: one cloud/local row per workspace with enabled/base_url/model/encrypted API key/timeout/priority). Added src/behyaab/provider_config.py: Fernet encrypt/decrypt using BEHYAAB_PROVIDER_ENCRYPTION_KEY with clear errors when missing/invalid/tampered, validation of base_url/model/timeouts and order, save_provider_settings preserving blank keys and clearing via empty input, load_provider_settings, and create_workspace_fallback_generator returning the workspace chain in stored priority order (skipping disabled providers or undecryptable keys fail-closed, results-only when both disabled, env chain when workspace has no rows). Extended FallbackGenerator with validated order param while keeping cloud-first default. Added /dashboard/providers GET/POST in dashboard.py gated by manage_providers (403 otherwise): Persian RTL form for cloud/local providers and cloud_first/local_first order, explicit notice that enabling cloud sends query/source text, key status without revealing key or ciphertext, clear-key checkbox, blank preserves key, 400 for invalid config or missing encryption key, Cache-Control no-store, HTML escaping, logs only ids/order/enabled flags. Wired answers.py get_fallback_generator to resolve workspace chain per request (app.state test override preserved); dashboard card link in auth.py; compose.yaml passes BEHYAAB_PROVIDER_ENCRYPTION_KEY; docs DASHBOARD/GENERATION/API updated. Added tests/test_providers.py 5 tests: encryption round-trip/tamper/missing+invalid key; local-first fallback order and invalid order rejection; page permissions/validation/save encryption/no secret leak/blank preserve/clear/order swap/missing key; workspace chain order/disabled results-only/cross-workspace isolation/changed-key fail-closed; end-to-end answer endpoint using encrypted workspace local provider (SSE provider via fake HTTP server) and disabled providers returning results_only without model call. Full suite 222 passed against pgvector; ruff check/format clean. Live Docker: installed cryptography into behyaab-api container via pip (Linux aarch64 wheel), copied changed source files and migration 0006, committed image and recreated api via compose with generated BEHYAAB_PROVIDER_ENCRYPTION_KEY; 0006 applied, /health 200. Verified in owner Chrome: /dashboard/providers initial env-fallback notice, selected local_first, enabled cloud+local with synthetic keys, saved notice, masked key statuses and clear checkboxes, no key plaintext in HTML, DB rows encrypted (120-char Fernet tokens, no plaintext, priorities local=1 cloud=2), no non-favicon console errors, RTL width 1393 no horizontal scroll; cleaned synthetic provider rows afterward so demo workspace is back to env fallback. Pulled P6.6 into Ready.
Not finished: P6.4 playground not started.
Next step: P6.4 Search and chat playground.
Problems: local Docker rebuild from Dockerfile not run (PyPI slow); cryptography installed in running container and api image committed locally, while CI/Dockerfile build will install it from pyproject/uv.lock; stored keys become unreadable if BEHYAAB_PROVIDER_ENCRYPTION_KEY changes (providers skipped fail-closed; documented); per-workspace provider page has no "reset to env settings" button (save with both providers disabled or delete rows).
Commits: chore(board): start P6.3; feat(dashboard): add encrypted model providers and fallback order [P6.3]; this commit.

## 2026-12-26 22:39 · opencode/deepseek-v4.1-flash-free · P6.4
Did: added dashboard search and chat playground at /dashboard/playground (GET/POST) in src/behyaab/dashboard.py, requiring session and view_collections. Persian RTL form chooses a workspace collection, mode (search / cited chat) and query. Search mode runs shared hybrid execute_search (top 10) with allow_restricted=False and renders external IDs, returned fields and scores. Chat mode runs the cited-answer pipeline non-streaming: spend-limit check first (429 error banner, no conversation or model call), create or continue a conversation via hidden conversation_id (foreign/unknown conversation 400), load history, follow-up rewriting via rewrite_follow_up, persist user message, top-5 search with allow_restricted=False, build_messages, workspace fallback chain via get_fallback_generator, generate_answer with usage recorded to llm_usage, persist assistant message with citations, and render status (ok / i_dont_know / results_only), provider, rewritten query, escaped answer and sources/citation table. No-source and results-only paths skip/avoid the model appropriately. Validation errors (unknown/foreign collection, blank or >2000-char query, invalid mode) return 400 with the form; Cache-Control no-store; HTML escaping everywhere; logs only workspace/user/collection IDs and statuses. Restricted fields are never rendered or sent to model prompts. Added dashboard card link in auth.py (replacing placeholder) and playground nav link in dashboard header; docs/DASHBOARD.md P6.4 section. Added tests/test_playground.py 4 tests: permissions/403 when view_collections removed/escaping/restricted hidden/400 validation and cross-workspace collection isolation; chat answer HTML escaping + citations + conversation messages + llm_usage row + restricted field absent from provider prompt + foreign conversation 400 + follow-up rewrite/history/provider second call; empty collection i_dont_know without provider call + disabled providers results_only with sources/usage; spend limit 429 blocks chat with no conversation/provider call while search still works. Full suite 226 passed against pgvector; ruff check/format clean. Live Docker: copied dashboard.py/auth.py into behyaab-api-1, committed local image and recreated api via compose (health 200). Verified in owner Chrome: dashboard card and header link, playground loaded demo collection; search "رگولاتور پنج ولت" returned 3 results with restricted خرید field hidden; chat mode showed results_only notice and 3 sources with conversation id hidden field (no model configured in demo workspace); RTL layout width 1393 no horizontal scroll; console errors only favicon.ico 404. Cleaned up synthetic verification conversation and llm_usage row; pulled P6.7 into Ready.
Not finished: P6.5 RTL widget not started.
Next step: P6.5 RTL widget (search and chat), one-line install, iframe.
Problems: playground chat is non-streaming server-rendered (updates on submit) and hidden conversation_id is per-rendered-form so changing collection without clearing causes a friendly 400; live demo verified results_only only because no cloud/local model is configured locally (ok-path covered by automated tests with FakeProvider); Docker image was patched via docker cp/commit instead of full rebuild (same dependency set as P6.3, no new migration).
Commits: chore(board): start P6.4; feat(dashboard): add search and chat playground [P6.4]; this commit.

## 2026-12-26 22:21 · opencode/deepseek-v4.1-flash-free · P6.5
Did: added public RTL search and chat widget in src/behyaab/widget.py and wired its router in main.py. GET /widget/{collection_id} returns a Persian RTL iframe page for an existing collection (404 otherwise; Cache-Control no-store, Content-Security-Policy frame-ancestors *, Referrer-Policy no-referrer) with tabs for جست‌وجو and پرسش, collection title (HTML-escaped), search input, busy/error/status states and new-chat button. Inline vanilla JS reads the API key from the URL fragment (#key=...), calls same-origin POST /collections/{id}/search (top 5, hybrid) for search and POST /collections/{id}/answer (stream=false, conversation_id retained for follow-ups) for chat, renders results/answers/sources/citations with DOM textContent only, shows Persian statuses (ok/i_dont_know/results_only) and mapped Persian errors for 401/403/404/429/422/network failures. GET /widget.js serves the one-line loader that reads data-collection-id and data-api-key from its script tag and inserts a responsive 720x640 RTL iframe with the key in the fragment so the key is not sent in the iframe page request; API requests use search-scoped X-API-Key same-origin, so restricted fields stay server-filtered. Added docs/WIDGET.md (key creation, one-line install, direct iframe snippet, behavior/limitations in English plus Persian quick install) and linked it from README en/fa. Added tests/test_widget.py 2 tests: public page/loader escaping, security headers, RTL markup, 404 unknown collection and loader script content; search+chat API flow with a search-scoped key confirming restricted field is absent from search results, answer sources and provider prompt. Found and fixed a JS runtime bug in browser testing (String.translate does not exist in JS; replaced with regex digit mapping) in a follow-up commit. Full suite 228 passed against pgvector; ruff check/format clean. Live Docker: copied widget.py/main.py into behyaab-api-1, recreated api plumbing preserved provider encryption env, then after the JS fix copied updated widget.py, restarted api and re-committed local behyaab-api:latest image; /health 200 and /widget.js 200. Verified in owner Chrome: hosted a temporary synthetic customer page with the one-line script and confirmed the injected iframe (720x640, RTL, title), opened the widget URL directly with a temporary search-only key, ran search "رگولاتور پنج ولت" (3 results, خرید hidden, Persian digits) and chat (results_only answer + 3 sources + new-chat button), width 1393 with no horizontal scroll and zero console errors; temporary host server, key, conversations and llm_usage rows cleaned up afterward. Kept widget tab open with rendered chat result for the owner.
Not finished: P6.6 website crawler not started.
Next step: P6.6 Website crawler with sitemap and scheduled re-sync, SSRF protection.
Problems: widget chat is non-streaming (search and answer JSON APIs) for simplicity; key is visible to the embedding page by design and must be search-scoped (docs warning); no per-workspace allowed-domain list yet (documented shortcut for P8.4 security pass). Docker image was patched via docker cp/commit rather than full rebuild (same dependency set, no migration).
Commits: chore(board): start P6.5; feat(widget): add embeddable RTL search and chat widget [P6.5]; fix(widget): convert Persian digits without String.translate [P6.5]; this commit.
