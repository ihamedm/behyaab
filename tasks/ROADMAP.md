# Behyaab · Roadmap

Hours are rough estimates of the owner's time with an agent. At ~8 h/week: v0.1 ≈ 3 months, v0.2 ≈ 5 months, v1.0 ≈ 7 months.

## Phase 0 · Foundation (~10 h)
- [x] P0.1 Public repo, Apache-2.0 LICENSE, README (en, fa), agent files. Done when: pushed and public. (GitHub API: private=false, visibility=public, default_branch=main; LICENSE Apache-2.0; README en/fa; AGENTS.md + docs/DEVELOPMENT.md)
- [x] P0.2 FastAPI skeleton, config, logging, health. Done when: test passes. (pytest: 3 passed, tests/test_health.py)
- [x] P0.3 Docker Compose (api, worker, postgres). Done when: works from a clean clone. (docker compose down -v && up -d --build: all services Up/healthy, GET /health = 200 ok)
- [x] P0.4 CI (lint, tests, build) and secret scanning. Done when: runs on every push. (.github/workflows/ci.yml: ruff, pytest, docker build, gitleaks; first run on edefa14: success)
- [x] P0.5 ADRs: stack, queue, reference machine. (docs/adr/0001-0003, queue and machines approved by owner)
- [x] P0.6 Persian roadmap page at GET /roadmap: live board, phases and backlog rendered from the task files. Done when: page tests pass and it shows board, phases and backlog in Persian. (tests/test_roadmap.py: 7 passed; ruff clean; visually verified in Docker + Chrome, no console errors)

## Phase 1 · Data core and live indexing (~30 h)
- [x] P1.1 Persian normalizer. Done when: table-driven tests cover ی/ک, ZWNJ, digits, diacritics. (src/behyaab/normalize.py; tests/test_normalize.py: 33 table cases + 4 tests; full suite 44 passed; ruff clean)
- [x] P1.2 Data model and migrations with field flags. (migrations/0001_initial_schema.sql: workspaces/collections/collection_fields/items/chunks/vectors/sources/jobs/api_keys/roles/events; field flags searchable/filterable/returned/restricted; tests/test_db.py 9 passed against pgvector; suite 53 passed; applied on compose startup)
- [x] P1.3 Embedding interface and local CPU model (ADR after comparing 3). Done when: speed and quick quality numbers recorded. (src/behyaab/embeddings.py + benchmarks/embedding_benchmark.py + results JSON; M4 quick eval 30 docs/20 queries: e5-small MRR 0.7688 R@1 0.65 R@3 0.90 812 docs/s 1.33ms/query 384d; MiniLM MRR 0.4786; static MRR 0.6997 1024d; chosen e5-small, docs/adr/0004-embedding-model.md)
- [x] P1.4 Items API: upsert, delete, bulk. Done when: idempotent by external_id. (src/behyaab/items.py: POST /collections/{collection_id}/items, POST .../items/bulk, DELETE .../items/{external_id}; tests/test_items_api.py 6 tests; full suite 68 passed against pgvector; verified via Docker API and Swagger UI in Chrome)
- [x] P1.5 Worker: hash, chunk, embed, retry, job status. (src/behyaab/worker.py + chunking.py + jobs.py: claim SKIP LOCKED, sha256 of normalized searchable non-restricted fields, skip re-embedding when his unchanged, chunk/vector replace, exponential retry then failed, GET /jobs/{id}; tests/test_worker.py 5 tests, tests/test_chunking.py 5, suite 80 passed against pgvector)
- [x] P1.6 Excel/CSV importer with column mapping. Done when: re-import changes only changed rows. (src/behyaab/importer.py: CSV/XLSX reader, JSON column mapping with types/flags, CLI; ON CONFLICT ... WHERE fields IS DISTINCT FROM updates only changed rows, unchanged rows keep updated_at and enqueue no job; tests/test_importer.py 6 tests, suite 86 passed against pgvector)
- [x] P1.7 Freshness test. Done when: a pushed item is searchable within 60 s; a price change causes no re-embedding. (tests/test_freshness.py: pushed item via API indexed by Worker and found by vector similarity query in <60s; price-only change enqueues job but worker makes no new embed call, chunks and content_hash unchanged; suite 87 passed against pgvector)

## Phase 2 · Search API (~24 h)
- [x] P2.1 Vector search with filters. (src/behyaab/search.py: POST /collections/{collection_id}/search, pgvector cosine best chunk per item, model isolation, filterable non-restricted filters, server-side returned/restricted field filtering; tests/test_search_api.py 3 tests; suite 90 passed against pgvector)
- [x] P2.2 Lexical, trigram and part-code matching. (src/behyaab/search.py mode=lexical: Postgres simple FTS over normalized Persian query `رگولاتور`/`رگلاتور`, word trigram fallback >=0.45, exact/fuzzy matching on searchable non-restricted code fields, filters and field hiding; migrations/0002_lexical_trigram.sql adds pg_trgm; tests/test_search_api.py 2 tests; suite 93 passed against pgvector)
- [x] P2.3 Hybrid fusion (RRF). (src/behyaab/search.py default mode=hybrid: candidate lists (4x limit, min 50) from vector and lexical modes fused with RRF k=60, vector/lexical modes still selectable; tests/test_search_api.py hybrid test verifies RRF scores/order, single embed query, limit/filters/field hiding; suite 94 passed against pgvector)
- [x] P2.4 API keys, scopes, restricted-field filtering. Done when: tests prove a public key never receives restricted fields. (src/behyaab/api_keys.py hashed API keys, create/revoke endpoints, X-API-Key auth search scope, workspace isolation; restricted scope sees restricted fields while public search key never receives them and restricted filter rejected; tests/test_api_keys.py 2 tests; suite 96 passed against pgvector)
- [x] P2.5 API docs and a Python/JS example. (docs/API.md covers auth/scopes, search modes/filters/RRF/restricted rules, items/jobs/errors and curl; examples/search.py stdlib + examples/search.js Node fetch; README links en/fa; syntax checks py_compile/--help/node --check; suite 63 passed/33 skipped without DB)

## Phase 3 · Demo 1: electronics shop (~24 h)
- [x] P3.1 Synthetic catalogue (20k+ parts) shaped like the real Excel. (src/behyaab/catalogue.py deterministic 21,000-part catalogue across 30 electronics families with CSV/XLSX output, importer mapping and restricted purchase_price; tests/test_catalogue.py 3 tests; suite 99 passed against pgvector; schema provisional from PROPOSAL example pending owner sample)
- [x] P3.2 Seller search page: name, part number, shelf, purchase price, sale price. (src/behyaab/seller.py GET /seller/{collection_id}?q=... renders Persian table of name, part number, shelf, purchase price and sale price via shared hybrid search; tests/test_seller_page.py 3 tests; suite 102 passed against pgvector; live 21,000-part collection visually verified in Chrome)
- [x] P3.3 Sale price rules in code (markup, rounding), by role. (src/behyaab/pricing.py role rules seller/customer/reseller with markup and round-up step; catalogue and seller page use the rule; customer/reseller never receive purchase price column; tests/test_pricing.py 3 tests + seller page role tests; suite 105 passed against pgvector; live role view visually verified in Chrome)
- [x] P3.4 Vague queries: "رگولاتور پنج ولت", Latin codes in Persian text. (src/behyaab/normalize.py expand_query maps standalone Persian number words to digits for lexical+embedding; extract_code_terms feeds Latin part codes in mixed Persian text into code and trigram matching; tests/test_query.py 2 tests + lexical API test + seller page embedding test; suite 108 passed against pgvector; live seller page visually verified in Chrome)
- [x] P3.5 Import the real data locally (outside git) and collect failed queries from the seller. (owner approved 2026-12-26; local-data/sample-parts.xlsx 5,000 rows imported into Docker demo collection; seller page logs zero-lexical-match queries to events as search_failed with query/role/reason; tests/test_seller_page.py assertions + suite 109 passed against pgvector; ruff clean; live verified bogus query logs one event, «رگولاتور پنج ولت» returns 20 rows and logs none)
- [x] P3.6 Release v0.1, demo video, first post. (owner approved 2026-12-26; tag v0.1.0 pushed; GitHub release https://github.com/ihamedm/behyaab/releases/tag/v0.1.0 with 18s demo video attachment behyaab-v0.1-demo.mp4 verified via GitHub API; release notes docs/RELEASE_v0.1.md; README status en/fa; first post docs/FIRST_POST_v0.1.md with video link)

## Phase 4 · Persian retrieval quality (~36 h)
- [x] P4.1 Question set (200+) with gold results for parts and business listings; dev/test split. (benchmarks/generate_question_set.py deterministic; benchmarks/data/retrieval_questions.json 240 questions: 120 parts + 120 business_listings, 60 dev/60 test per domain, unique queries, binary gold item external_ids/listings ids; benchmarks/data/business_listings.json 180 synthetic listings across 12 categories; tests/test_question_set.py 3 tests; suite 112 passed against pgvector; ruff check/format clean)
- [x] P4.2 Variants: formal, colloquial, Finglish, typo, ZWNJ. (benchmarks/generate_question_set.py emits benchmarks/data/retrieval_variants.json: 1,200 variants = 240 base questions x 5 styles formal/colloquial/finglish/typo/zwnj preserving domain/split/gold; deterministic transforms for conversational phrasing, Latin transliteration, single Persian typo, ZWNJ/spacing; tests/test_question_variants.py 2 tests; suite 114 passed against pgvector; ruff check/format clean)
- [x] P4.3 One-command report: Recall@k, MRR, nDCG, latency; smoke set in CI. (benchmarks/retrieval_report.py seeds an isolated workspace and runs execute_search for parts/listings in hybrid/vector/lexical modes with --split, --variants and optional JSON --output, reporting Recall@1/5/10, MRR, nDCG@10 and latency mean/p50/p95 overall and by split/domain/style; --smoke uses 180 listings, 12 dev queries and a deterministic hash embedder with no model download; CI test job runs the smoke command; tests/test_retrieval_report.py 4 tests incl smoke CLI end-to-end + workspace cleanup; suite 118 passed against pgvector; ruff check/format clean; smoke hybrid recall@10 0.9583/MRR 0.7986 and lexical smoke recall@10 1.0; parts seeding verified on a 200-item subset).
- [x] P4.4 Compare embedding models. (benchmarks/compare_embedding_models.py runs retrieval_report per model with --domain/--model-path and writes combined JSON with machine metadata; benchmarks/results/embedding_models_listings_2026-12-26.json on low-end reference host MacBook 2015 (Intel i5-5257U, Linux x86_64 container), vector mode, 180 listings x 600 variant queries: e5-small MRR 0.7585/nDCG@10 0.7863/R@10 0.8875/p50 35.7ms; static-similarity-mrl 1024d MRR 0.7387/nDCG 0.7645/R@10 0.8628/p50 21.4ms/index 1.7s; MiniLM MRR 0.4624/nDCG 0.4933/R@10 0.6333; formal base R@10 e5 1.000; Finglish hardest for all; e5-small stays default; benchmarks/README.md table; tests/test_compare_embedding_models.py 2 tests + domain filter test; suite 120 passed against pgvector; ruff check/format clean; full 21k-part comparison not run on this host)
- [x] P4.5 Compare lexical methods and fusion weights. (internal execute_search accepts lexical_method combined/no_code/fts/trigram/code and vector/lexical RRF weights; benchmarks/compare_lexical_fusion.py seeds once, compares lexical methods, vector baseline and hybrid 1:1, 2:1, 1:2; benchmarks/results/lexical_fusion_listings_2026-12-26.json on low-end reference host MacBook 2015 (Intel i5-5257U, Linux x86_64 container), e5-small, 180 listings x 600 variants: lexical combined MRR 0.7841/nDCG@10 0.7854/R@10 0.7983 > fts 0.7444/0.7562/0.7892 > trigram 0.6763/0.6522/0.6533; hybrid 1:1 MRR 0.8115/nDCG 0.8277/R@1 0.6408 vs 2:1 0.7845/0.8071/0.5950 and 1:2 0.8229/0.8357/0.6592, consistent on dev and test; recommends P4.8 vector 1x lexical 2x; tests/test_compare_lexical_fusion.py + weighted RRF unit test; suite 122 passed against pgvector; ruff check/format clean; full parts comparison not run on this host)
- [ ] P4.6 Reranker: quality vs CPU latency.
- [x] P4.7 Query rewriting, synonym and alias dictionary. (src/behyaab/rewrite.py + src/behyaab/data/query_dictionary.json: 341 aliases and 13 synonym groups; aliases map Finglish/English/loanword/colloquial/spelling variants to canonical Persian and strip conversational frames, synonyms add missing terms without dropping the original query, numbers expand after aliasing, dotted/hyphenated part codes are preserved, optional BEHYAAB_QUERY_DICTIONARY overlay; SearchRequest.rewrite defaults true and execute_search has a query_rewrite option; apply after rerank stage; docs/API.md; benchmarks/compare_query_rewrite.py with --smoke and listings run; benchmarks/results/query_rewrite_listings_dev_2026-12-26.json on low-end reference host (e5-small, hybrid 1:1, 180 listings x 300 dev variants, --threads 2, 278/300 queries changed): baseline R@1 0.6533/R@5 0.8594/R@10 0.8883/MRR 0.8174/nDCG@10 0.8334 vs rewritten R@1 0.7822/R@5 0.9944/R@10 1.0000/MRR 0.9611/nDCG@10 0.9716 (+0.1437 MRR/+0.1382 nDCG/+0.1117 R@10); Finglish MRR 0.1898->0.9583 and R@10 0.4417->1.0000, formal/typo/zwnj small 0-3 point MRR dips; tests/test_rewrite.py 8 tests + search API rewrite test + smoke CLI test; full suite 141 passed against pgvector; ruff clean; test split/full 600 variants and parts not run on this low-end host)
- [x] P4.8 Set defaults and publish the benchmark and technical report. (shipped defaults: e5-small embedding, weighted RRF k=60 vector 1x + lexical 2x in src/behyaab/search.py DEFAULT_VECTOR_WEIGHT/DEFAULT_LEXICAL_WEIGHT, combined lexical method, query rewriting on (P4.7), optional reranker off (P4.6 implementation pending measurement); docs/TECHNICAL_REPORT.md summarizes Phase 4 pipeline, datasets, P4.4 embedding table, P4.5 lexical/fusion table, P4.7 rewriting table, P4.6 blocked status, defaults, reproduce commands and limitations; README en/fa and docs/API.md and benchmarks/README.md linked/updated; hybrid API test updated for 1:2 RRF scores; full suite 141 passed against pgvector; ruff clean; report and results committed to the public repo; external announcement/publication on a separate platform not done)

## Phase 5 · Answers and chat (~30 h)
- [x] P5.1 Generation interface and OpenAI-compatible cloud provider. (src/behyaab/generation.py: Generator protocol + ChatMessage/GenerationResult/GenerationError types and OpenAICompatibleGenerator calling POST {base_url}/chat/completions with stdlib urllib, temperature/max_tokens, usage/finish_reason parsing, optional API key Authorization header, timeout/network/HTTP/JSON/malformed-response handling with sanitized errors that redact the key; config BEHYAAB_CLOUD_LLM_ENABLED/BASE_URL/API_KEY/MODEL/TIMEOUT_SECONDS with cloud_generation_configured/create_cloud_generator; docs/GENERATION.md and README en/fa link; tests/test_generation.py 13 tests with local fake HTTP server covering request shape, headers, endpoint detection, errors/timeout/malformed responses, validation, settings env; full suite 154 passed; ruff clean; no public answer endpoint yet, streaming/local/fallback in P5.2-P5.4)
- [ ] P5.2 Local model adapter and benchmark on the reference machine. (adapter+script+smoke tests done 2026-12-26: LocalGenerator reuses OpenAI-compatible protocol with provider=local for Ollama/llama.cpp servers, config BEHYAAB_LOCAL_LLM_ENABLED/BASE_URL/API_KEY/MODEL/TIMEOUT_SECONDS + create_local_generator/local_generation_configured, docs/GENERATION.md local section, benchmarks/benchmark_local_generation.py with --smoke and JSON latency/chars-per-second/token report, tests/test_generation.py + test_benchmark_local_generation.py 17 passed; real local-model benchmark on reference machine BLOCKED: no ollama/llama.cpp/model installed and 2-core host; run on stronger machine with a local model and record results JSON before ticking this box)
- [ ] P5.3 Fallback chain: cloud, local, results-only. Done when: tests simulate timeout and outage.
- [ ] P5.4 Cited, streaming answers and "I don't know".
- [ ] P5.5 Conversation memory and follow-up rewriting.
- [ ] P5.6 Faithfulness and refusal evaluation.
- [ ] P5.7 Token, cost and latency logging; spend limits. Release v0.2.

## Phase 6 · Dashboard and widget (~44 h)
- [ ] P6.1 Login and roles.
- [ ] P6.2 Collections, field mapping, imports, job status.
- [ ] P6.3 Model providers with encrypted keys and fallback order.
- [ ] P6.4 Search and chat playground.
- [ ] P6.5 RTL widget (search and chat), one-line install, iframe.
- [ ] P6.6 Website crawler with sitemap and scheduled re-sync, SSRF protection.
- [ ] P6.7 Persian/English UI.

## Phase 7 · Analytics (~16 h)
- [ ] P7.1 Event model and retention setting; mask personal data.
- [ ] P7.2 Top queries, zero-result queries, clicks, ratings.
- [ ] P7.3 Latency, cost, fallback rate, index freshness.

## Phase 8 · Demo 2 and v1.0 (~28 h)
- [ ] P8.1 City business directory demo with synthetic data: need-based search, area and category filters.
- [ ] P8.2 Generated short recommendation above the results, cited.
- [ ] P8.3 Customer integration through the API (with written permission for data).
- [ ] P8.4 Security and load tests; backup, restore, upgrade guide.
- [ ] P8.5 Guides (en, fa), CONTRIBUTING, demo site.
- [ ] P8.6 Release v1.0 and write the case studies.

## Phase 9 · v1.1 visual workflows (~50 h)
- [ ] P9.1 ADR: workflow JSON schema and node contract.
- [ ] P9.2 Executor without cycles, with timeouts and limits.
- [ ] P9.3 Nodes: input, rewrite, search, filter, condition, rerank, generate, reply.
- [ ] P9.4 HTTP node with allow-list and SSRF protection.
- [ ] P9.5 Drag-and-drop editor (React Flow) and validation.
- [ ] P9.6 Test run with per-node trace; versioning.
- [ ] P9.7 Templates for the two demos; per-workflow statistics.

## Phase 10 · v1.2 verified answers (research, ~40 h)
- [ ] P10.1 Survey existing detectors.
- [ ] P10.2 Persian claim/evidence dataset with human review.
- [ ] P10.3 Baselines, then a small CPU verifier.
- [ ] P10.4 Highlight unsupported sentences; publish dataset, model and report.
