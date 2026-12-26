# Behyaab v0.2 release notes

Release date: 2026-12-26 · License: Apache-2.0 (code), CC BY 4.0 (benchmark data)

Behyaab v0.2 adds cited, streaming Persian answers on top of the v0.1 data core
and search API: pluggable cloud/local generation, fallback to results-only,
conversation memory, faithfulness evaluation, and token/cost/latency accounting
with spend limits. It still runs CPU-only with Docker Compose.

## What's included

- **Generation providers:** OpenAI-compatible cloud provider and local adapter
  (Ollama / llama.cpp), configured with `BEHYAAB_CLOUD_LLM_*` and
  `BEHYAAB_LOCAL_LLM_*`.
- **Fallback chain:** cloud -> local -> results-only. Timeouts, outages, HTTP
  and malformed-response errors fall through to the next option; when every
  provider fails or none is configured, the API returns retrieved results
  without a generated answer.
- **Cited streaming answers:** `POST /collections/{collection_id}/answer`
  (JSON or SSE `sources` / `token` / `done` events) numbers the top search
  results as sources, grounds the Persian prompt on them, extracts `[n]`
  citations, says «نمی‌دانم» (`i_dont_know`) when there are no sources or the
  model refuses, and never sends restricted fields to a model or public client.
- **Conversation memory:** `conversation_id` keeps multi-turn history;
  elliptical follow-ups (for example «قیمتش چنده؟») are rewritten with the
  recent question(s); restricted-key history is hidden from public keys.
- **Faithfulness and refusal evaluation:** 24 synthetic Persian cases and a
  deterministic offline scorer/CLI (`benchmarks/evaluate_answers.py --smoke`)
  reporting grounding, citation coverage/validity, false refusals and refusal
  rate, wired into CI.
- **Usage accounting and spend limits:** every answer request logs provider,
  model, prompt/completion/total tokens, estimated USD cost and latency to the
  `llm_usage` table and the `behyaab.usage` JSON log. OpenAI-compatible
  streaming requests ask for usage in the final SSE chunk; missing usage is
  estimated. Per-workspace UTC daily/monthly limits
  (`BEHYAAB_DAILY_SPEND_LIMIT_USD`, `BEHYAAB_MONTHLY_SPEND_LIMIT_USD`) return
  HTTP `429` before calling a model when reached.
- **Retrieval quality defaults from Phase 4:** `Xenova/multilingual-e5-small`
  embeddings, hybrid RRF with vector 1x + lexical 2x, combined lexical method,
  query rewriting with an alias/synonym dictionary, optional reranker off;
  benchmark report in `docs/TECHNICAL_REPORT.md` and datasets/scripts in
  `benchmarks/`.

## Configuration

Generation is optional; search works without any model. Example cloud setup:

```bash
export BEHYAAB_CLOUD_LLM_BASE_URL="https://api.openai.com/v1"
export BEHYAAB_CLOUD_LLM_API_KEY="[REDACTED]"
export BEHYAAB_CLOUD_LLM_MODEL="gpt-4o-mini"
export BEHYAAB_CLOUD_LLM_INPUT_COST_PER_MILLION_USD="0.15"
export BEHYAAB_CLOUD_LLM_OUTPUT_COST_PER_MILLION_USD="0.60"
export BEHYAAB_DAILY_SPEND_LIMIT_USD="5"
export BEHYAAB_MONTHLY_SPEND_LIMIT_USD="50"
```

Local generation uses `BEHYAAB_LOCAL_LLM_BASE_URL` (default
`http://localhost:11434/v1`) and `BEHYAAB_LOCAL_LLM_MODEL`. Prices and limits
default to `0` (cost `0`, no limit). See `docs/GENERATION.md` and
`docs/API.md` for all options and the answer API.

## Quick start

```bash
docker compose up -d --build
curl http://localhost:8000/health
# Swagger UI: http://localhost:8000/docs
# Roadmap:    http://localhost:8000/roadmap
```

Ask a cited question over an indexed collection:

```bash
curl -sS -X POST "http://localhost:8000/collections/$COLLECTION_ID/answer" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: $API_KEY" \
  -d '{"query": "رگولاتور پنج ولت چه مدل‌هایی دارد؟", "stream": false}'
```

Upgrade an existing v0.1 deployment with `docker compose up -d --build`;
migrations run on start and add the `llm_usage` table. For a fresh database
use `docker compose down -v && docker compose up -d --build`.

## Verification

- Test suite: 207 passed against pgvector (`ruff check` / `ruff format`
  clean), including unit/DB tests for streaming usage, cost/latency logging,
  spend-limit `429` behavior, conversations, cited answers and the offline
  answer-evaluation CLI.
- Answer evaluation smoke run: 24 cases, status accuracy 1.0, faithfulness 1.0,
  citation coverage/validity 1.0, false-refusal rate 0.0, refusal rate 1.0
  with the deterministic scripted provider.
- Live Docker checks: API/worker/postgres healthy; `/health`, `/roadmap`,
  `/docs` and the seller page verified in Chrome; v0.2 release page verified.

## Known limitations and blocked work

- No real cloud call was made in this release environment (no API key or local
  model installed). Provider protocols are covered with a fake HTTP/SSE server;
  the local model benchmark (P5.2) and reranker benchmark (P4.6) remain blocked
  on a stronger machine with a local model/local weights.
- Usage token counts are exact when reported by the provider and estimated
  (roughly 4 characters per token) otherwise; spend limits are checked at
  request start, so one in-flight request can take a workspace slightly over
  its limit.
- Price/cost configuration and spend limits are global server settings for now;
  per-workspace limits and a usage dashboard are later phases.
- Dashboard, widget, crawler, analytics UI, visual workflows and verified
  answers are not part of v0.2.

## Previous release

v0.1 notes: `docs/RELEASE_v0.1.md` · release:
https://github.com/ihamedm/behyaab/releases/tag/v0.1.0
