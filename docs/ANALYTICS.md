# Analytics

Behyaab stores product analytics as rows in the existing `events` table per
workspace (`workspace_id`, optional `collection_id`, `event_type`, `payload`,
`created_at`). Private fields and secrets are never added to event payloads.

## Event model (P7.1)

`src/behyaab/events.py` defines the allowed event types and the recorder:

| Event type | Payload (masked before insert) |
| --- | --- |
| `search` | `query`, `result_count`, `zero_results`, `mode`, `latency_ms` (recorded by `POST /collections/{id}/search`) |
| `search_failed` | `query`, `role`, `reason` (seller demo lexical miss; `reason` is `no_lexical_matches`) |
| `click` | `external_id`, optional `query` (recorded by `POST /collections/{id}/events`) |
| `rating` | `rating` 1–5, optional `query` / `external_id` (recorded by `POST /collections/{id}/events`) |
| `workflow_run` | `workflow_id`, `workflow_version`, `status`, `duration_ms`, `node_count`, `template` (test and public workflow runs; never the query text) |

`record_event(conn, workspace_id, event_type, payload, collection_id=None)`
rejects unknown event types. `record_event_for_collection(...)` resolves the
workspace from the collection and returns `False` when the collection does not
exist. Event writes from search analytics never fail the search request; a
warning is logged instead.

### Click and rating ingestion (P7.2)

`POST /collections/{collection_id}/events` accepts a search-scoped
`X-API-Key` and JSON `{event_type, query?, external_id?, rating?}`. A `click`
requires a non-blank `external_id`; a `rating` requires an integer `rating`
between 1 and 5. The collection must belong to the key's workspace (otherwise
`404`). The endpoint validates the body (`422`), masks the payload and returns
`202 {"status": "accepted"}`. It never changes search results or item data.

## Dashboard analytics (P7.2)

`GET /dashboard/analytics` requires a session and the `view_usage` permission
(owner, admin and viewer by default). It shows the last 30 days
(`ANALYTICS_WINDOW_DAYS`) for the signed-in workspace:

- **Top queries** — `search` events grouped by masked `query`, count descending;
- **Zero-result queries** — `search` events with `zero_results = true` plus
  `search_failed` events, grouped by query;
- **Clicks** — `click` events grouped by `external_id`,
- **Ratings** — count and average rating plus the 10 most recent ratings
  (rating, query, external item ID, time; invalid ratings are ignored).

All queries are workspace-scoped and parameterized; user-entered query text is
HTML-escaped. The page is bilingual Persian/English like the rest of the
dashboard (`docs/DASHBOARD.md`), uses the P7.1 masking/retention model, and is
read-only. Owners also see the retention form on `/dashboard`.

## Operational metrics (P7.3)

`src/behyaab/metrics.py` computes workspace-scoped operational metrics for the
same 30-day window (`ANALYTICS_WINDOW_DAYS`) on `/dashboard/analytics`:

- **Latency** — answer samples, average, P50 and P95 from
  `llm_usage.latency_ms`; search samples, average, P50 and P95 from `search`
  events with `payload.latency_ms`. Search events created before P7.3 have no
  `latency_ms` and are ignored. `search.py` measures the search pipeline in
  milliseconds around `execute_search` (analytics write time is excluded).
- **Cost and fallback rate** — answer count, total tokens and
  `SUM(llm_usage.cost_usd)` from `llm_usage`. `migrations/0009_usage_attempts.sql`
  adds `llm_usage.attempts text[]` (populated by `record_usage` from the
  fallback outcome). A row counts as a fallback when more than one provider was
  attempted (`cardinality(attempts) > 1`) or when `results_only` was reached
  after trying at least one provider (`status = 'results_only' AND
  cardinality(attempts) > 0`). Rows with empty attempts (for example pre-P7.3
  history or no configured provider) are not counted as fallbacks. The page
  shows fallback count and percentage of answer requests.
- **Index freshness** — per collection: last successful `index_item` job
  `finished_at`, item count, unindexed items (`items.content_hash IS NULL`),
  and queued/running/failed `index_item` job counts. The value is live state,
  not limited to the 30-day window; `crawl_source` jobs are excluded.

Empty windows show bilingual empty states; costs render as USD with four
decimals, latency in ms with one decimal, and numbers follow the page language
(Persian digits on `fa`, Latin on `en`). All labels are localized and output is
HTML-escaped.

## Personal data masking

`mask_personal_data` recursively masks event payloads before they are stored:

- sensitive keys (`email`, `phone`, `mobile`, `ip`, `user_agent`, `password`,
  `token`, `api_key`, `authorization`, `cookie`, `session`, `national_id`,
  `passport`, `address`, `user_id`, `client_id`, name fields) become
  `"[masked]"`; and
- strings mask email addresses (`[email]`), IPv4 addresses (`[ip]`), Iranian
  mobile numbers (`[phone]`), 16-digit card numbers (`[card]`) and standalone
  10-digit national IDs (`[id]`).

Queries are still useful for analytics while phone numbers or emails pasted
into the search box do not reach the database in clear text. This is pattern
masking, not a formal anonymization guarantee: do not put secrets or customer
data into event payloads.

## Retention setting

`migrations/0008_event_retention.sql` adds `workspaces.event_retention_days`
(default `90`, allowed `1..3650`) and an index for event-type queries.

- Owners with `manage_workspace` can change the retention window on the
  dashboard (`/dashboard`, card **Analytics retention / نگهداری آمار**;
  `POST /dashboard/retention`). Other roles cannot submit the form (`403`).
- `purge_expired_events(conn, workspace_id=None)` deletes events older than
  each workspace's window. `purge_expired_workflow_runs(conn,
  workspace_id=None)` applies the same window to `workflow_runs` (test and
  public runs, P9.6). The worker runs both on startup and at most once per
  hour (`EVENT_PURGE_INTERVAL_SECONDS`). Deletion is permanent and does not
  affect collections, jobs or conversations.
- `get_event_retention_days` / `set_event_retention_days` validate the range
  and are workspace-scoped.

## Verification

`tests/test_events.py` covers PII masking of strings/nested keys, invalid
event types, retention validation and purging, search API event logging with a
masked query, and dashboard retention permissions in Persian and English.
`tests/test_analytics.py` covers click/rating ingestion validation, workspace
scoping and masking, 30-day aggregate ordering/window/rating summary, and the
bilingual analytics dashboard with `403` without `view_usage` and HTML
escaping. `tests/test_workflow_runs.py` covers `workflow_run` event payloads
and pruning of expired runs. `tests/test_workflow_templates.py` covers
per-workflow statistics aggregated from `workflow_runs` over the 30-day
window (workspace scoping, per-version breakdown, empty state, localized
dashboard rendering). `tests/test_metrics.py` covers persisted
`attempts`, answer/search latency percentiles and 30-day filtering,
cost/token/fallback-count math, per-collection freshness counts and
last-indexed time, and the bilingual operational metrics sections on the
dashboard.
