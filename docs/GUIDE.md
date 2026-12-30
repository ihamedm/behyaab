# Behyaab user guide

Behyaab is a self-hosted, CPU-only Persian semantic search and RAG core. It
indexes your business data (Excel/CSV, push API or a small website crawler),
keeps it fresh, and exposes:

- hybrid Persian search (semantic + lexical + part-code matching),
- cited, streaming answers with conversation memory and "I don't know",
- a dashboard for collections, providers, crawler and analytics,
- an embeddable RTL/LTR search and chat widget.

All examples below use the local Docker Compose stack at
`http://localhost:8000`. Detailed references live in the `docs/` folder.

## 1. Quick start

Requirements: Docker with Compose, about 4 GB RAM, CPU only (no GPU needed).

```bash
cp .env.example .env          # optional: edit limits/encryption key
docker compose up -d --build
curl http://localhost:8000/health
```

Open the public pages:

| Page | URL | What it shows |
|---|---|---|
| Demo site | `/demo` | Landing links to all demos (Persian/English) |
| City directory | `/directory` | Need-based search over 180 synthetic businesses |
| Seller demo | `/seller/{collection_id}?q=رگولاتور پنج ولت` | Parts search with role-based prices |
| Roadmap | `/roadmap` | Live project board (Persian) |
| Swagger UI | `/docs` | Interactive API documentation |
| Dashboard | `/dashboard` | Sign-in required (next step) |

Every page has a Persian/English switch (`?lang=en` or the header link).

## 2. Create the first dashboard account and API key

There is no public sign-up. Create a workspace owner from the container:

```bash
docker compose exec api python -m behyaab.auth create-user \
  --workspace-id "$WORKSPACE_ID" \
  --email owner@example.com \
  --role owner \
  --name "Owner"
```

Omit `--password` to be prompted securely. Log in at `/login`.

API keys are separate from dashboard accounts and carry scopes:

| Scope | Allows |
|---|---|
| `search` | Search, answer and click/rating events |
| `restricted` | See/filter restricted fields when combined with `search` |
| `write` | Push/delete items and read job status |
| `admin` | Issue/revoke API keys for the same workspace |

Bootstrap the first key from the container (the token is printed once):

```bash
docker compose exec api python -m behyaab.api_keys create-key \
  --workspace-id "$WORKSPACE_ID" --name bootstrap --scopes admin,search
```

See `docs/API.md` for HTTP key management and rate limits
(`BEHYAAB_RATE_LIMIT_PER_MINUTE`, default 600).

## 3. Add data

### Option A — dashboard import (Excel/CSV)

1. Open `/dashboard/collections` and create a collection.
2. Upload a CSV or XLSX file (up to 20 MB) in the import form.
3. Map columns to fields and choose flags:
   - `searchable` — included in lexical/vector indexing (re-embedding only when
     this text changes),
   - `filterable` — usable in exact-match filters,
   - `returned` — may be returned to clients,
   - `restricted` — server-side filtered (for example purchase price); never
     indexed, never sent to a model or public client.
4. Import; the worker chunks and embeds changed rows. Watch `/dashboard/jobs`
   (or the job summary on the collections page). Target freshness: a pushed
   change is searchable within 60 seconds.

### Option B — HTTP API

Push one item (`POST /collections/{id}/items`) or a batch
(`POST /collections/{id}/items/bulk`, up to 1000 rows per request) with a
`write` key; `DELETE /collections/{id}/items/{external_id}` removes an item.
`examples/push_items.py` pushes CSV/XLSX files with an importer mapping JSON:

```bash
python examples/push_items.py --base-url http://localhost:8000 \
  --collection-id "$COLLECTION_ID" --mapping mapping.json \
  --file catalogue.xlsx --api-key "$WRITE_KEY"
```

Only changes in searchable text trigger re-embedding; price/stock-only updates
are plain database writes. See `docs/API.md` for the full schema.

### Seed the synthetic demos

```bash
# City directory (180 listings) — live at /directory
docker compose exec api python -m behyaab.directory seed
# Synthetic electronics catalogue / demo seller page
python -m behyaab.catalogue --output local-data/catalogue.csv --mapping local-data/mapping.json
```

## 4. Search and cited answers

Search:

```bash
curl -sS -X POST "http://localhost:8000/collections/$COLLECTION_ID/search" \
  -H "Content-Type: application/json" -H "X-API-Key: $SEARCH_KEY" \
  -d '{"query": "رگولاتور پنج ولت", "filters": {"in_stock": true}, "limit": 5}'
```

- `mode`: `hybrid` (default), `vector` or `lexical`.
- `rewrite: true` (default) applies the Persian synonym/alias dictionary
  (Finglish, colloquial, spelling variants).
- `rerank: true` is optional (CPU cross-encoder, disabled by default).
- Prices, stock and shelf codes come from the database fields; a model never
  calculates them.

Grounded answer:

```bash
curl -sS -X POST "http://localhost:8000/collections/$COLLECTION_ID/answer" \
  -H "Content-Type: application/json" -H "X-API-Key: $SEARCH_KEY" \
  -d '{"query": "رگولاتور پنج ولت چه مدل‌هایی دارد؟", "stream": false}'
```

The response contains `status` (`ok`, `i_dont_know`, `results_only`),
`answer`, `citations`, `sources`, `conversation_id`, `rewritten_query` and
`verification` (per-sentence `supported` / `contradicted` / `not_entailed`
verdicts). The dashboard playground, widget and directory recommendation
highlight unsupported sentences; by default the deterministic guard runs and
`BEHYAAB_VERIFIER_MODEL` optionally enables a staged ONNX NLI model.
With `"stream": true` the endpoint returns Server-Sent Events:
`sources` → `token` deltas → `done`. Send the returned `conversation_id` on
the next request for follow-ups; elliptical questions such as «قیمتش چنده؟»
are combined with the recent question. If no source matches, or the model
refuses, the answer is `i_dont_know`; when all providers fail it degrades to
`results_only` with the retrieved sources. See `docs/API.md`.

## 5. Configure text generation (optional)

Search works without any model. For cited generated answers configure a
provider in `/dashboard/providers` (owner permission required):

- **Cloud:** any OpenAI-compatible endpoint — base URL, API key, model name.
  Keys are encrypted at rest with `BEHYAAB_PROVIDER_ENCRYPTION_KEY`; generate a
  Fernet key with
  `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
  and keep it in `.env` or a secret store.
- **Local:** Ollama (`http://localhost:11434/v1`) or `llama-server`
  (`http://localhost:8080/v1`) — base URL and model name.
- **Fallback order:** cloud first, then local, then results-only.
- **Spend limits:** set daily/monthly USD limits in the provider page or via
  `BEHYAAB_DAILY_SPEND_LIMIT_USD` / `BEHYAAB_MONTHLY_SPEND_LIMIT_USD`; over
  limit returns `429` before calling a model. Every answer logs tokens, cost
  and latency to `llm_usage`. The provider page warns that queries leave your
  server when cloud generation is enabled.

Details: `docs/GENERATION.md` and `docs/DASHBOARD.md`.

## 6. Embed the search and chat widget

1. Create a **search-only** key (never give a public widget a `restricted`
   key):
   ```bash
   docker compose exec api python -m behyaab.api_keys create-key \
     --workspace-id "$WORKSPACE_ID" --name website-widget --scopes search
   ```
2. Optionally restrict embedding domains in `/dashboard` → **Widget allowed
   domains** (`https://shop.example.com, *.example.com`).
3. Add one line to your site:
   ```html
   <script src="http://localhost:8000/widget.js" data-collection-id="COLLECTION_ID" data-api-key="[REDACTED]" async></script>
   ```
   Add `data-lang="en"` for English LTR (default Persian RTL).
4. Test directly at
   `http://localhost:8000/widget/COLLECTION_ID#key=SEARCH_KEY`.

Full details and a Persian quick install are in `docs/WIDGET.md`.

## 7. Website crawler

Open `/dashboard/crawler` (manage permission required) to add a source URL,
choose a re-crawl interval and click «اجرای فوری». The crawler:

- accepts only public http(s) URLs and rejects private/loopback addresses and
  non-public redirects (SSRF protection),
- discovers pages from `robots.txt` sitemap entries or `/sitemap.xml`, with a
  same-host link fallback,
- extracts title and visible text, creates `url` / `title` / `content` fields
  and enqueues indexing only for new or changed pages.

Limits come from `BEHYAAB_CRAWL_TIMEOUT_SECONDS`, `BEHYAAB_CRAWL_MAX_PAGES` and
`BEHYAAB_CRAWL_MAX_BYTES`. `robots.txt` Disallow rules are not enforced; see
`docs/DASHBOARD.md` for current limitations.

## 8. Analytics and retention

Users with `view_usage` see `/dashboard/analytics` (30-day window): top
queries, zero-result queries, clicks, ratings, search/answer latency, cost,
fallback rate and per-collection index freshness. Click and rating events can
be posted by your frontend with a search key:

```bash
curl -sS -X POST "http://localhost:8000/collections/$COLLECTION_ID/events" \
  -H "Content-Type: application/json" -H "X-API-Key: $SEARCH_KEY" \
  -d '{"type": "click", "external_id": "SKU-1", "query": "رگولاتور"}'
```

Events are masked for personal data and pruned by the retention setting
(default 90 days) on `/dashboard`. See `docs/ANALYTICS.md`.

## 9. Operations and security checklist

- Back up with `pg_dump` before every upgrade; restore and upgrade steps are
  in `docs/OPERATIONS.md`. Keep `BEHYAAB_PROVIDER_ENCRYPTION_KEY` and `.env`
  safe — without the same key stored provider API keys cannot be decrypted.
- Never commit `.env`, backups or real customer data; use synthetic data in
  the repository.
- Use least-privilege API keys: public client → `search`; ingestion →
  `write`; admin automation → `admin`; restricted fields only for trusted
  internal callers.
- Set `BEHYAAB_SESSION_COOKIE_SECURE=true` behind HTTPS.
- Prices, stock and shelf codes must always come from retrieved database
  fields, never from model generation.
- Rotate keys from the API/dashboard if a public key leaks; domain
  allowlisting is browser frame protection, not a secret.
- Run the test suite with `pytest` against a disposable pgvector database;
  CI also runs lint, Docker build, secret scanning and smoke benchmarks.

## 10. Troubleshooting

| Symptom | What to check |
|---|---|
| `/answer` returns `results_only` | No provider configured, provider disabled, key invalid/403, or spend limit reached. Check `/dashboard/providers` and `llm_usage`. |
| Answer says «نمی‌دانم» (`i_dont_know`) | No search result matched the filters, or the sources do not contain the answer. Try a different query or remove filters. |
| Search returns nothing after import | Check job status in `/dashboard/jobs` and `content_hash`/chunks; wait up to 60 s for the worker. |
| `401`/`403` from the API | Missing/revoked key or missing scope (`search`, `write`, `admin`, `restricted`). |
| `429` | Rate limit (`BEHYAAB_RATE_LIMIT_PER_MINUTE`) or daily/monthly spend limit. |
| `422` on filters | Field is not `filterable` or is `restricted` for a public key. |
| Dashboard redirects to `/login` | Session expired or not signed in. |
| Widget blank | Use a `search` key, correct collection ID and allowed domain; check browser console. |
| Crawler rejects a URL | Private/loopback/invalid URL or blocked redirect; only public http(s) pages are allowed. |

## 11. Documentation map

- `README.md` — project overview (English + Persian) and quick links
- `docs/API.md` — HTTP API, keys/scopes, search, answers, items, events
- `docs/DASHBOARD.md` — login/roles, collections, imports, providers,
  playground, crawler, widget domains
- `docs/GENERATION.md` — provider interface, cloud/local adapters, fallback,
  streaming, spend limits
- `docs/VERIFIED_ANSWERS.md` — Phase 10 answer-detector survey, Persian/licensing/CPU findings and v1.2 plan
- `docs/VERIFIED_ANSWERS_DATASET.md` — P10.2 claim/evidence dataset schema, annotation guideline and review workflow
- `docs/VERIFIER.md` — P10.3 CPU answer verifier (deterministic guard + optional ONNX NLI), output contract and benchmark
- `docs/WIDGET.md` — one-line widget embed (English + Persian quick install)
- `docs/ANALYTICS.md` — events, masking, retention, metrics
- `docs/OPERATIONS.md` — backup, restore, upgrade, security checklist
- `docs/TECHNICAL_REPORT.md` — Phase 4 retrieval evaluation and defaults
- `docs/GUIDE.fa.md` — راهنمای فارسی
- `docs/case-studies/` — electronics shop and city directory case studies
- `docs/RELEASE_v1.0.md` — v1.0 release notes
- `CONTRIBUTING.md` — development workflow and pull requests
- `docs/adr/0005-workflow-schema.md` — workflow JSON schema and node contract (Phase 9)
- `docs/WORKFLOWS.md` — workflow runtime, visual editor/validation (P9.5), test runs/traces/versioning and public runtime (P9.6), demo templates and per-workflow statistics (P9.7), and HTTP node allowlist/secrets (P9.4)
- `docs/design/README.md` — UI design system and screen mockups (`tokens.css`, fonts, icons)
- `tasks/ROADMAP.md` — phases, tasks and status
