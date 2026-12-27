# Analytics

Behyaab stores product analytics as rows in the existing `events` table per
workspace (`workspace_id`, optional `collection_id`, `event_type`, `payload`,
`created_at`). Private fields and secrets are never added to event payloads.

## Event model (P7.1)

`src/behyaab/events.py` defines the allowed event types and the recorder:

| Event type | Payload (masked before insert) |
| --- | --- |
| `search` | `query`, `result_count`, `zero_results`, `mode` (recorded by `POST /collections/{id}/search`) |
| `search_failed` | `query`, `role`, `reason` (seller demo lexical miss; `reason` is `no_lexical_matches`) |
| `click` | reserved for result-click analytics in P7.2 |
| `rating` | reserved for answer/result rating analytics in P7.2 |

`record_event(conn, workspace_id, event_type, payload, collection_id=None)`
rejects unknown event types. `record_event_for_collection(...)` resolves the
workspace from the collection and returns `False` when the collection does not
exist. Event writes from search analytics never fail the search request; a
warning is logged instead.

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
  each workspace's window. The worker runs it on startup and at most once per
  hour (`EVENT_PURGE_INTERVAL_SECONDS`). Deletion is permanent and does not
  affect collections, jobs or conversations.
- `get_event_retention_days` / `set_event_retention_days` validate the range
  and are workspace-scoped.

## Verification

`tests/test_events.py` covers PII masking of strings/nested keys, invalid
event types, retention validation and purging, search API event logging with a
masked query, and dashboard retention permissions in Persian and English.
