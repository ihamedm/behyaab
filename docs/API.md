# Behyaab HTTP API

Base URL: `http://localhost:8000` (local Compose stack). Interactive OpenAPI
documentation is served at `/docs`, and the machine-readable spec at
`/openapi.json`.

## Authentication

Search requests use a workspace API key in the `X-API-Key` header:

```http
X-API-Key: bhk_...
```

Keys are stored as SHA-256 hashes; the plaintext token is returned only once
when the key is created.

### Create a key

```bash
curl -sS -X POST "http://localhost:8000/workspaces/$WORKSPACE_ID/api-keys" \
  -H "Content-Type: application/json" \
  -d '{"name": "shop-widget", "scopes": ["search"]}'
```

Request fields:

| Field | Description |
|---|---|
| `name` | Key label, 1–200 characters. |
| `scopes` | Non-empty list of `search` and/or `restricted`; defaults to `["search"]`. |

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

Scopes:

- `search` — required to call the search endpoint.
- `restricted` — allows restricted fields (e.g. purchase price) that are also
  marked `returned` to appear in results, and allows filtering on restricted
  fields. Restricted fields are never indexed into searchable text or code
  matching. Keys without this scope never receive restricted fields and get
  `422` when filtering on them.

### Revoke a key

```bash
curl -sS -X DELETE "http://localhost:8000/workspaces/$WORKSPACE_ID/api-keys/$KEY_ID"
```

Returns `204`. Revocation is idempotent; a revoked or missing key is rejected
with `401` on search.

## Search

`POST /collections/{collection_id}/search` with `X-API-Key`.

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

## Answers (cited, streaming)

`POST /collections/{collection_id}/answer` with `X-API-Key`. It runs hybrid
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

Streaming events (`text/event-stream`): `sources` (all sources with index,
id, external_id, score and returned fields), one or more `token` events with
`{"text": "..."}` deltas, then `done` with the complete `AnswerPayload`.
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

Push items idempotently by `(collection_id, external_id)`. Changed searchable
fields enqueue an indexing job; price/stock-only updates keep vectors and skip
re-embedding.

To push an existing CSV/XLSX file through the API, `examples/push_items.py`
uses the importer mapping JSON format and posts batches of up to 1000 items to
`/items/bulk`. Configure the collection fields first (dashboard or importer).

```bash
python examples/push_items.py \
  --url http://localhost:8000 \
  --collection-id "$COLLECTION_ID" \
  --file parts.xlsx \
  --mapping mapping.json
```

The script is standard-library only for CSV; reading `.xlsx` needs `openpyxl`
(installed in the API container). It forwards `--api-key` or
`BEHYAAB_API_KEY` as `X-API-Key` when set and omits blank cells. Re-running the
same file is safe: items are upserted by `external_id` and unchanged searchable
content is not re-embedded.

### Upsert one item

`POST /collections/{collection_id}/items`

```bash
curl -sS -X POST "http://localhost:8000/collections/$COLLECTION_ID/items" \
  -H "Content-Type: application/json" \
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
1000 items). Rows are upserted in one transaction; all affected items enqueue
indexing jobs.

### Delete one item

`DELETE /collections/{collection_id}/items/{external_id}` returns `204`.
Chunks and vectors cascade-delete with the item.

## Jobs

`GET /jobs/{job_id}` returns the status of an indexing job (`queued`,
`running`, `done`, `failed`, `cancelled`), attempts, timestamps and error.
Items pushed through the API are searchable within 60 seconds under normal
load.

## Errors

| Status | Meaning |
|---|---|
| `401` | Missing, invalid or revoked `X-API-Key`. |
| `403` | Key is valid but lacks the `search` scope. |
| `404` | Collection (or key/workspace for that route) not found, including collections in another workspace. |
| `422` | Validation error, invalid `filters` field or invalid `mode`. |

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
