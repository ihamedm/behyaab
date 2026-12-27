# Behyaab v1.0 release notes

Release date: 2026-12-27 · License: Apache-2.0 (code), CC BY 4.0 (benchmark data)

Behyaab v1.0 is the first full release: a self-hosted, CPU-only Persian
semantic search and RAG core with a bilingual dashboard, embeddable widget,
website crawler, analytics, two live demos, a generated city recommendation,
security hardening, and complete guides and case studies.

## What's new since v0.2

- **Dashboard and roles (P6.1):** email/password accounts separate from API
  keys, scrypt password hashing, hashed session cookies, workspace roles
  (`owner`, `admin`, `viewer`) and permissions; owner-only user management.
- **Collections, imports and jobs (P6.2):** dashboard collection creation,
  CSV/XLSX upload with column mapping and field flags, change-only imports,
  job summary and recent jobs; shared importer and worker queue.
- **Workspace model providers (P6.3):** per-workspace cloud/local provider
  settings with Fernet-encrypted API keys, priority fallback order, and
  `manage_providers` permission; keys are never rendered or logged.
- **Search and chat playground (P6.4):** dashboard playground with hybrid
  search and non-streaming cited chat, conversation memory, follow-up
  rewriting, spend limits, usage logging and citation display.
- **Embeddable widget (P6.5):** public Persian RTL / English LTR iframe page
  and one-line `widget.js` loader with search and cited chat, conversation
  memory, `search`-scoped keys, optional allowed-domain CSP.
- **Website crawler (P6.6):** SSRF-safe public URL validation, redirect
  revalidation, sitemap/robots discovery, same-host link fallback, scheduled
  re-crawl, change-only indexing and dashboard management.
- **Persian/English UI (P6.7):** language switch (`?lang=fa|en`, cookie) on
  dashboard, seller, widget and demo pages; English LTR layout and digits;
  `/roadmap` remains Persian per project rules.
- **Analytics (P7.1–P7.3):** masked event ingestion (search, failed search,
  click 1–5 rating), 30-day top queries, zero-result queries, clicks and
  ratings, search/answer latency percentiles, token/cost/fallback metrics and
  per-collection index freshness; configurable event retention.
- **City business directory demo (P8.1–P8.2):** public bilingual `/directory`
  with need-based hybrid search, neighborhood/category filters, rating-sorted
  browse, and a short cited recommendation above numbered results using the
  existing fallback chain and spend limits.
- **Customer integration (P8.3):** 5,000-row customer catalogue pushed through
  the public API (`examples/push_items.py`), restricted purchase price
  verified; worker indexed all rows.
- **Security and operations (P8.4):** API key scopes `search`/`restricted`/
  `write`/`admin`, workspace-scoped write/admin routes and cross-workspace
  404s, per-key sliding-window rate limiting (default 600/min, `429` +
  `Retry-After`), widget allowed-domain CSP, `nosniff`, key bootstrap CLI,
  stdlib load test, and `docs/OPERATIONS.md` with tested backup/restore/
  upgrade procedures.
- **Guides, contributing and demo site (P8.5):** English and Persian user
  guides (`docs/GUIDE.md`, `docs/GUIDE.fa.md`), `CONTRIBUTING.md`,
  `.env.example`, and a public bilingual `/demo` landing site linking the live
  demos.
- **Case studies:** electronics parts shop and city business directory in
  `docs/case-studies/`.

## Upgrade from v0.2

1. Back up the database and `.env` (see `docs/OPERATIONS.md`).
2. Pull the release tag and rebuild: `git fetch --tags && git checkout v1.0.0
   && docker compose up -d --build`.
3. Migrations `0005`–`0010` apply on startup (dashboard auth, providers,
   crawler, event retention, usage attempts, security/domains).
4. Keep the same `BEHYAAB_PROVIDER_ENCRYPTION_KEY` so stored workspace
   provider keys remain decryptable.
5. Existing API keys from v0.2 have only `search`/`restricted` scopes. Create
   `write` and `admin` keys with
   `docker compose exec api python -m behyaab.api_keys create-key ...`.
6. Set `BEHYAAB_SESSION_COOKIE_SECURE=true` when serving over HTTPS.

## Quick start

```bash
cp .env.example .env          # optional; set BEHYAAB_PROVIDER_ENCRYPTION_KEY for providers
docker compose up -d --build
curl http://localhost:8000/health
```

Open `http://localhost:8000/demo` for the demo site, `/directory` for the city
directory, `/seller/{collection_id}` for the parts seller page, `/roadmap` for
the live roadmap, `/docs` for Swagger, and `/login` for the dashboard (create
an owner with `python -m behyaab.auth create-user`). Full walkthrough:
`docs/GUIDE.md` / `docs/GUIDE.fa.md`.

## Verification

- Test suite: **289 passed** against pgvector; `ruff check` and
  `ruff format --check` clean.
- Retrieval evaluation (low-end 2015 Intel 2-core reference host, CPU only):
  e5-small embeddings, weighted RRF vector 1× + lexical 2×, query rewriting
  on; 300 dev variant questions showed MRR 0.8174 → 0.9611 and R@10 0.8883 →
  1.0000 with rewriting (details in `docs/TECHNICAL_REPORT.md` and
  `benchmarks/README.md`).
- Answer faithfulness/refusal smoke: 24/24 status accuracy, faithfulness 1.0,
  citation coverage/validity 1.0, false-refusal 0.0, refusal rate 1.0 with the
  deterministic scripted provider.
- Live Docker checks recorded during P8.1–P8.5: seeded directory (180
  listings), customer catalogue (5,000 rows via API), bilingual pages,
  dashboard/provider/crawler/analytics flows, widget embed, backup/restore
  into a scratch database and a 200-request load test (200/200 HTTP 200,
  6.25 rps, p50 1558.57 ms, p95 2148.13 ms on the low-end host).

## Known limitations and blocked work

- **Blocked benchmarks:** P4.6 CPU reranker quality/latency and P5.2 local
  model benchmark were not run on the 2-core reference host; both have exact
  rerun commands on `tasks/BOARD.md` and remain disabled/opt-in by default.
- No real cloud or local model call was made in the release environment (no
  credentials/model installed); provider protocols are covered by fake
  HTTP/SSE server tests. A workspace provider must be configured in
  `/dashboard/providers` for cited answers and directory recommendations.
- The full 21,000-part corpus retrieval comparison was not run on the
  low-end host; part-code matching is covered by API tests.
- Rate limiting is per-process (resets on restart and is not shared across
  replicas). Widget domain allowlisting is browser frame protection only; the
  public search key remains visible in the embed page by design.
- Crawler: `robots.txt` Disallow rules are not enforced (only sitemap entries
  are used) and DNS is validated before connecting (DNS-rebinding shortcut
  documented in `docs/DASHBOARD.md`).
- Analytics masking is pattern-based, not formal anonymization; the demo
  workspace contains synthetic verification events/usage rows for illustration.
- Phase 9 visual workflows and Phase 10 verified-answer research are not part
  of v1.0.

## Previous releases

- v0.2 notes: `docs/RELEASE_v0.2.md` · release:
  https://github.com/ihamedm/behyaab/releases/tag/v0.2.0
- v0.1 notes: `docs/RELEASE_v0.1.md` · release:
  https://github.com/ihamedm/behyaab/releases/tag/v0.1.0
