# Behyaab HTTP API

Base URL: `http://localhost:8000` (local Compose stack). Interactive OpenAPI
documentation is served at `/docs`, and the machine-readable spec at
`/openapi.json`.

## Authentication

Requests use a workspace API key in the `X-API-Key` header:

```http
X-API-Key: bhk_...
```

Keys are stored as SHA-256 hashes; the plaintext token is returned only once
when the key is created. Each key is scoped to one workspace and carries one or
more scopes:

| Scope | Allows |
|---|---|
| `search` | `POST /collections/{id}/search`, `/answer`, `/events`, `/workflows/{slug}/run` (read-only retrieval) |
| `restricted` | Also receive/filter restricted fields when combined with `search` |
| `write` | `POST /collections/{id}/items`, `/items/bulk`, `DELETE .../items/{external_id}`, `GET /jobs/{job_id}` |
| `admin` | Issue and revoke API keys through `/workspaces/{id}/api-keys` |

A missing, invalid or revoked key returns `401`; a valid key without the
required scope returns `403`. Requests are rate-limited per key per minute
(`BEHYAAB_RATE_LIMIT_PER_MINUTE`, default `600`, `0` disables); excess requests
return `429` with a `Retry-After` header.

### Bootstrap the first key

Because key management itself requires an `admin` key, create the first key
from inside the API container:

```bash
docker compose exec api python -m behyaab.api_keys create-key \
  --workspace-id "$WORKSPACE_ID" \
  --name bootstrap-admin \
  --scopes admin,search
```

The command prints the one-time token as JSON; store it securely. Use the same
command with `--scopes write,search` for ingestion jobs.

### Create a key

Create additional keys with an `admin`-scoped key:

```bash
curl -sS -X POST "http://localhost:8000/workspaces/$WORKSPACE_ID/api-keys" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: $BEHYAAB_ADMIN_KEY" \
  -d '{"name": "shop-widget", "scopes": ["search"]}'
```

Request fields:

| Field | Description |
|---|---|
| `name` | Key label, 1–200 characters. |
| `scopes` | Non-empty list of `search`, `restricted`, `write` and/or `admin`; defaults to `["search"]`. Duplicate scopes are removed. |

Response (`201`):

```json
{
  "id": "0f5c9d5e-4b1e-4a6a-9a4d-2e9f3c7a1b2c",
  "workspace_id": "...",
  "name": "shop-widget",
  "key_prefix": "bhk_abcdefgh",
  "scopes": ["search"],
  "created_at": "2026-12-25T12:00:00Z",
  "token": "bhk_..."
}
```

`restricted` allows restricted fields (e.g. purchase price) that are also
marked `returned` to appear in results, and allows filtering on restricted
fields. Restricted fields are never indexed into searchable text or code
matching. Keys without this scope never receive restricted fields and get
`422` when filtering on them. API key create/revoke routes require `admin` and
only affect the key's own workspace; a foreign workspace returns `404`.

### Revoke a key

```bash
curl -sS -X DELETE "http://localhost:8000/workspaces/$WORKSPACE_ID/api-keys/$KEY_ID" \
  -H "X-API-Key: $BEHYAAB_ADMIN_KEY"
```

Returns `204`. Revocation is idempotent; a revoked or missing key is rejected
with `401` on protected routes.

## Search

`POST /collections/{collection_id}/search` with a `search`-scoped `X-API-Key`.

```bash
curl -sS -X POST "http://localhost:8000/collections/$COLLECTION_ID/search" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: $BEHYAAB_API_KEY" \
  -d '{
    "query": "رگولاتور پنج ولت",
    "filters": {"category": "eq"},
    "limit": 5,
    "mode": "hybrid"
  }'
```

Request body:

| Field | Required | Description |
|---|---|---|
| `query` | yes | Search text, non-blank (up to 2000 chars). Normalized server-side for Persian variants, digits, diacritics and ZWNJ. |
| `filters` | no | Exact-match filters on fields marked `filterable` (and not `restricted` for public keys). Keys must exist in the collection schema; otherwise `422`. |
| `limit` | no | Result count, 1–100; default `10`. |
| `mode` | no | `hybrid` (default), `vector` or `lexical`. Hybrid fuses vector cosine ranking and lexical word/trigram/part-code ranking with weighted RRF (`k = 60`, vector 1× + lexical 2× by default). |
| `rerank` | no | `true` re-scores the top candidates with the local CPU cross-encoder reranker before returning the first `limit` rows; default `false`. Adds model latency per candidate (see the P4.6 benchmark); restricted fields are never part of the reranker input. |
| `rewrite` | no | `false` disables query rewriting (default `true`). Rewriting applies the Persian synonym/alias dictionary: Finglish and colloquial forms become canonical Persian, product codes are preserved, and synonym groups add missing terms to both lexical and vector queries. Extend the dictionary with `BEHYAAB_QUERY_DICTIONARY` pointing to a JSON file with `aliases` and `synonyms`. |

Response (`200`) is a list sorted by `score` descending:

```json
[
  {
    "id": "0f5c9d5e-4b1e-4a6a-9a4d-2e9f3c7a1b2c",
    "external_id": "SKU-1",
    "fields": {
      "name": "رگولاتور ولتاژ",
      "category": "eq",
      "part_code": "LM2596"
    },
    "score": 0.03252247488101534
  }
]
```

Only fields marked `returned` and not `restricted` are exposed; a key with the
`restricted` scope also receives returned restricted fields. The `score`
depends on `mode` (RRF score for `hybrid`, cosine similarity for `vector`,
lexical score for `lexical`); with `rerank: true` it is the reranker relevance
score.

Lexical matching covers normalized words (PostgreSQL simple FTS), character
trigrams (fuzzy tolerance) and exact/fuzzy part-code matching on fields whose
type is `code` (marked `searchable` and not `restricted`).

Each successful search records a `search` analytics event (`query`,
`result_count`, `zero_results`, `mode`, `latency_ms`) in the workspace;
personal data in the query is masked before storage and the event is purged
after the workspace's retention window (`docs/ANALYTICS.md`, P7.1/P7.3).

## Analytics events

`POST /collections/{collection_id}/events` with a search-scoped `X-API-Key`
records user feedback for the dashboard analytics page (`/dashboard/analytics`,
P7.2):

```bash
curl -sS -X POST "http://localhost:8000/collections/$COLLECTION_ID/events" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: $BEHYAAB_API_KEY" \
  -d '{"event_type": "click", "query": "رگولاتور پنج ولت", "external_id": "SKU-1"}'
```

Request body:

| Field | Required | Description |
|---|---|---|
| `event_type` | yes | `click` or `rating`. |
| `external_id` | for `click` | Non-blank clicked item external ID (max 500 chars). |
| `rating` | for `rating` | Integer 1–5. |
| `query` | no | Search query text, up to 2000 chars; personal data is masked before storage. |

Returns `202 {"status": "accepted"}`. A collection outside the key's workspace
returns `404`; invalid bodies return `422`; missing/revoked keys return `401`.
Restricted fields and collection data are never accepted or stored by this
endpoint.

## Workflows

`POST /collections/{collection_id}/workflows/{slug}/run` with a search-scoped
`X-API-Key` executes a published workflow for the collection:

```bash
curl -sS -X POST "http://localhost:8000/collections/$COLLECTION_ID/workflows/parts-fallback/run" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: $BEHYAAB_API_KEY" \
  -d '{"query": "رگولاتور پنج ولت"}'
```

`{slug}` resolves within the collection by workflow UUID, exact name
(case-insensitive) or ASCII slugified name (`Parts fallback` →
`parts-fallback`). The collection and workflow must belong to the key's
workspace (`404` otherwise); disabled workflows return `409`.

Request body:

| Field | Required | Description |
|---|---|---|
| `query` | yes | Trigger query, non-blank after trimming (up to 2000 chars). |
| `filters` | no | Trigger filters object passed to the workflow. |
| `variables` | no | Trigger variables object passed to the workflow. |
| `conversation_id` | no | Trigger conversation identifier (up to 100 chars). |

Response (`200`) is the run envelope `{run_id, workflow_id, workflow_version,
status, output, error, trace, elapsed_ms, usage}`. `status` is `ok` or `error`;
the run still returns `200` after execution when a node fails. Each trace entry
has `node_id`, `type`, `status` (`ok`/`error`/`skipped`), `started_at`,
`duration_ms`, error fields and value-free `output_bytes`/`output_summary`.
The run is stored in `workflow_runs` and a `workflow_run` analytics event is
recorded without query text. Invalid bodies return `422`; restricted fields are
never injected by the runtime; see `docs/WORKFLOWS.md`.

## Answers (cited, streaming)

`POST /collections/{collection_id}/answer` with a `search`-scoped `X-API-Key`. It runs hybrid
search with the same filters and field permissions as search, numbers the top
results as sources (`[1]`, `[2]`, ...) and asks the generation fallback chain
for a grounded Persian answer. The chain uses the workspace's saved provider
settings and fallback order (`/dashboard/providers`, P6.3) when present,
otherwise cloud then local from environment settings.

```bash
curl -sS -X POST "http://localhost:8000/collections/$COLLECTION_ID/answer" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: [REDACTED]" \
  -d '{"query": "رگولاتور پنج ولت چه مدل‌هایی دارد؟", "limit": 5, "stream": true}'
```

Request body:

| Field | Required | Description |
|---|---|---|
| `query` | yes | Search question, non-blank (up to 2000 chars). |
| `filters` | no | Same filterable-field rules as search (restricted filters need the `restricted` scope). |
| `limit` | no | Number of search results used as sources, 1–20; default `5`. |
| `stream` | no | `true` (default) returns Server-Sent Events; `false` returns one JSON `AnswerPayload`. |
| `conversation_id` | no | Existing conversation UUID (from a previous answer's `conversation_id`); omit to start a new conversation. Unknown/foreign conversations return `404`. |

Response status in `AnswerPayload`:

- `ok` — `answer` contains `[n]` citation markers; `citations` lists the cited
  sources in first-use order and `sources` lists all retrieved sources.
- `i_dont_know` — no search results (model is not called) or the model returned
  a refusal/unknown answer (e.g. `نمی‌دانم`); `citations` is empty.
- `results_only` — all generation providers failed or none is configured;
  `answer` is a short notice and `sources` still contains the search results.

Every answer also carries `verification`, the per-sentence verifier output
(`sentence_index`, `text`, `citations`, `verdict` one of `supported` /
`contradicted` / `not_entailed`, `score`, `source_verdicts`, `reasons`); it is
an empty list for `i_dont_know` and `results_only` answers. By default the
deterministic guard checks citations, subject, negation, prices, codes and
unsupported additions; setting `BEHYAAB_VERIFIER_MODEL` enables the optional
staged ONNX NLI model (see `docs/VERIFIER.md`). Verification only reads
returned non-restricted fields and never changes the answer or sources.

Streaming events (`text/event-stream`): `sources` (all sources with index,
id, external_id, score and returned fields), one or more `token` events with
`{"text": "..."}` deltas, then `done` with the complete `AnswerPayload`,
including `verification`.
Restricted fields are filtered before results or prompts reach any model or
public client, exactly like search. If a configured workspace spend limit
(`BEHYAAB_DAILY_SPEND_LIMIT_USD` / `BEHYAAB_MONTHLY_SPEND_LIMIT_USD`) is
reached, the endpoint returns `429` before calling any model; every answer
request records token, cost and latency usage in `llm_usage` and the
`behyaab.usage` log (see `docs/GENERATION.md`).

Every answer response includes `conversation_id`; when the question is
rewritten as a follow-up, `rewritten_query` contains the standalone search
query. Conversation memory is stored in `conversations` and
`conversation_messages`: the last messages of a conversation are added to the
prompt, and short/elliptical follow-ups such as «قیمتش چنده؟» or «و موجودی؟»
are combined with the recent user question(s) before searching. An answer
created under a `restricted` key is flagged and its history is hidden from
public keys using the same conversation. Streaming responses persist the
assistant message when the stream completes.

## Items

Push items idempotently by `(collection_id, external_id)`. All write routes
and job lookups require a `write`-scoped `X-API-Key` in the same workspace;
a collection in another workspace returns `404`. Changed searchable fields
enqueue an indexing job; price/stock-only updates keep vectors and skip
re-embedding.

To push an existing CSV/XLSX file through the API, `examples/push_items.py`
uses the importer mapping JSON format and posts batches of up to 1000 items to
`/items/bulk`. Configure the collection fields first (dashboard or importer)
and use a key with the `write` scope.

```bash
python examples/push_items.py \
  --url http://localhost:8000 \
  --collection-id "$COLLECTION_ID" \
  --api-key "$BEHYAAB_WRITE_KEY" \
  --file parts.xlsx \
  --mapping mapping.json
```

The script is standard-library only for CSV; reading `.xlsx` needs `openpyxl`
(installed in the API container). It forwards `--api-key` or
`BEHYAAB_API_KEY` as `X-API-Key` and omits blank cells. Re-running the same
file is safe: items are upserted by `external_id` and unchanged searchable
content is not re-embedded.

### Upsert one item

`POST /collections/{collection_id}/items`

```bash
curl -sS -X POST "http://localhost:8000/collections/$COLLECTION_ID/items" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: $BEHYAAB_WRITE_KEY" \
  -d '{
    "external_id": "SKU-1",
    "fields": {
      "name": "رگولاتور ولتاژ",
      "category": "eq",
      "price": 125000
    }
  }'
```

Fields in the collection schema control indexing: `searchable` text is
normalized, chunked and embedded; `restricted` fields are kept out of search
and public responses.

### Bulk upsert

`POST /collections/{collection_id}/items/bulk` with `{"items": [...]}` (up to
1000 items) and a `write` key. Rows are upserted in one transaction; all
affected items enqueue indexing jobs.

### Delete one item

`DELETE /collections/{collection_id}/items/{external_id}` with a `write` key
returns `204`. Chunks and vectors cascade-delete with the item.

## Jobs

`GET /jobs/{job_id}` with a `write` key returns the status of an indexing job
(`queued`, `running`, `done`, `failed`, `cancelled`), attempts, timestamps and
error. Jobs in another workspace return `404`. Items pushed through the API
are searchable within 60 seconds under normal load.

## Errors

| Status | Meaning |
|---|---|
| `401` | Missing, invalid or revoked `X-API-Key`. |
| `403` | Key is valid but lacks the scope required by the route (`search`, `write` or `admin`). |
| `404` | Collection (or key/workspace/job for that route) not found, including resources in another workspace. |
| `422` | Validation error, invalid `filters` field or invalid `mode`. |
| `429` | Per-key rate limit exceeded (`Retry-After`) or workspace spend limit reached on `/answer`. |

## Examples

Runnable clients live in `examples/`:

```bash
export BEHYAAB_URL=http://localhost:8000
export BEHYAAB_API_KEY=bhk_...
export BEHYAAB_COLLECTION_ID=...

python examples/search.py "رگولاتور پنج ولت" --limit 5
node examples/search.js "رگولاتور پنج ولت"
```

Both send `mode: "hybrid"` and print the JSON result list.
