# Workflows runtime, editor, versioning and HTTP node (Phase 9)

Workflow definitions use schema `1.0` from
`docs/adr/0005-workflow-schema.md`. Migration `0011_workflows.sql` stores
workflows, immutable versions and runs; `src/behyaab/workflows.py` validates,
executes and persists them, and `src/behyaab/workflow_runtime.py` exposes the
public runtime endpoint. Node handlers include input, rewrite, search, filter,
condition, rerank, generate, reply and HTTP.

## Visual editor and validation (P9.5)

The dashboard workflow pages live under `/dashboard/workflows` and require the
workspace session cookie. Migration `0013_workflow_editor.sql` adds
`workflows.draft_json` and the role permissions `manage_workflows` (owner and
admin default) and `view_workflows` (all roles including viewer). Pages and
workspace-scoped resources return `404` for another workspace.

- `GET /dashboard/workflows` — bilingual list of workspace workflows with
  version, collection, enabled state and a starter-workflow form for managers.
- `POST /dashboard/workflows` — requires `manage_workflows`; creates a valid
  starter `input → reply` workflow (name 1..120 characters, collection in the
  same workspace) and redirects to the editor. Invalid input, duplicate names
  and foreign collections return `400`.
- `GET /dashboard/workflows/{id}` — the visual editor. `view_workflows` users
  get a read-only canvas; `manage_workflows` users can edit, save drafts and
  publish. The current draft is shown when one exists, otherwise the published
  definition.
- `POST /dashboard/workflows/validate` — accepts `{"definition": {...}}` (JSON
  body max 256 KB) and returns `{"valid": bool, "issues": [{path, code,
  message}]}`. It calls the same `collect_validation_issues` function used by
  create/publish/run plus workspace collection-ownership checks. Messages are
  localized in Persian or English from the `behyaab_lang` cookie / `?lang=`;
  `path` and `code` stay stable. Validation is available to viewers too.
- `POST /dashboard/workflows/{id}/draft` — requires `manage_workflows`; stores
  the editable definition in `draft_json` even when it is invalid. The server
  always normalizes `id`, `workspace_id`, `collection_id` and `version` to the
  workflow row. Returns `{saved, valid, version, issues}`.
- `POST /dashboard/workflows/{id}/publish` — requires `manage_workflows`;
  validates the submitted definition (or the saved draft when the body has no
  `definition`) with the same validator. Invalid definitions return `400` with
  `{published: false, issues}` and never change `current_version` or write a
  version row. A valid publish atomically increments `current_version`, writes
  an immutable `workflow_versions` row, updates the workflow row and clears
  `draft_json`; duplicate workspace names return `400`.

The editor is a React + TypeScript app using `@xyflow/react` (React Flow),
source in `frontend/workflows/`:

- Palette drag-and-drop (or click) adds the nine node types; nodes can be
  connected by dragging output handles (`true`/`false` on condition nodes) to
  input handles, moved, and deleted while a manager.
- Palette/config/draft/publish actions and validation feedback are bilingual.
  The validation panel updates with a short debounce, marks invalid nodes and
  lets the user select the offending node; JSON configuration is edited as an
  object per selected node.
- Layout metadata is kept in the definition's `ui` object only
  (`ui.positions`, `ui.zoom`); the editor derives fallback positions for nodes
  without one and does not store React Flow state in the workflow graph.
- The production bundle and stylesheet are committed at
  `src/behyaab/static/workflows/editor.js` and `editor.css`, so the API image
  needs no Node.js at runtime. Rebuild after frontend changes with:

```bash
cd frontend/workflows
npm ci
npm run typecheck
npm run build
```

## Test runs, traces and versioning (P9.6)

- `POST /dashboard/workflows/{id}/test-run` — requires `manage_workflows`
  (JSON body max 256 KB). Body: optional `definition` (defaults to the saved
  draft, otherwise the published definition), and `trigger` or top-level
  `query`/`filters`/`variables`/`conversation_id`. `query` is required and
  limited to 2000 characters. The definition goes through the shared validator
  plus workspace collection ownership; invalid definitions return `400`
  `{ran: false, issues}` without executing or recording anything. A valid run
  executes through the shared runtime, persists a `workflow_runs` row (version
  = current published `current_version`, trigger, output, trace, elapsed time)
  and records a `workflow_run` analytics event (`workflow_id`,
  `workflow_version`, `status`, `duration_ms`, `node_count`, template; never
  the query text). Test runs do not change versions or the draft.
- Trace entries contain `node_id`, `type`, `status` (`ok`/`error`/`skipped`),
  `started_at`, `duration_ms`, `error_code`/`error_message`, and
  `output_bytes`/`output_summary` (byte size and a value-free shape summary
  such as `object(2 keys): query, results`). Restricted fields and full output
  are not stored in the trace. The run envelope has `run_id`, `workflow_id`,
  `workflow_version`, `status`, `output`, `error`, `trace`, `elapsed_ms` and
  `usage`. A valid run that finishes with a node error still returns `200`
  with `status: "error"` after recording the failed run.
- `GET /dashboard/workflows/{id}/versions` — requires `view_workflows`; lists
  immutable versions newest first and the latest 20 `workflow_runs` with
  expandable per-node trace and output. `?version=N` shows a stored definition
  (`404` when the version is missing). Workspace scoping returns `404` for
  workflows in another workspace.
- `POST /dashboard/workflows/{id}/versions/{version}/restore` — requires
  `manage_workflows`; validates and republishes that stored definition as a
  new version via `update_workflow` and clears the draft. Duplicate names
  return `400`; history is never rewritten.
- The React editor toolbar links to the versions page. Managers also get a
  **Test run** panel with a query input, output viewer and clickable per-node
  trace rows; canvas nodes are highlighted by status (`ok`, `error`,
  `skipped`). Viewers get read-only editor and versions pages.

## Templates and per-workflow statistics (P9.7)

- `src/behyaab/workflow_templates.py` ships two read-only demo templates.
  `parts-fallback` rewrites the query, runs a hybrid search (limit 5), checks
  `results.length > 0`, generates a cited answer on match, or replies with a
  Persian phone fallback (`{{ vars.fallback_phone ?? "۰۲۶-۵۵۵۰۰۰۰۰" }}`) when
  empty. `directory-recommendation` uses the same search/condition branch and
  generates a short cited recommendation with the Persian directory prompt
  (`max_tokens: 180`) or a no-match reply. Both carry
  `metadata.template` (<template id>), use the shared validator, and are
  copied fresh into the selected workspace collection.
- `GET /dashboard/workflows` shows a Templates card to `manage_workflows`
  users with localized name/description, a name field and workspace collection
  select. `POST /dashboard/workflows/templates/{template_id}` requires
  `manage_workflows`; unknown templates return `404`, invalid/foreign
  collections and duplicate names return `400` with a localized error, and
  success redirects (`303`) to the editor. Templates are not copied
  automatically; collections are never seeded by this endpoint.
- `get_workflow_statistics(conn, workflow_id, workspace_id, days=30)` is
  workspace-scoped and aggregates `workflow_runs` inside the analytics window:
  total/ok/error runs, success rate, average and P95 duration in ms, last run
  time, and a per-version breakdown. `GET /dashboard/workflows/{id}/versions`
  renders this **Workflow statistics / آمار گردش‌کار** card (localized digits,
  `fa`/`en`) above version history, or a localized empty state when no runs
  exist in the window. Test runs and public runtime runs are both counted;
  expired runs are excluded by the retention purge.
- A condition node between search and generate passes a boolean to the next
  node; `_extract_results_input` reuses the most recent upstream `Results` or
  `Answer` payload from the step context so `search → condition → generate`
  templates execute without extra wiring.

## Public runtime (P9.6)

`POST /collections/{collection_id}/workflows/{slug}/run` requires a
search-scoped `X-API-Key` (see `docs/API.md`). Within the collection, `{slug}`
resolves by workflow UUID, exact name (case-insensitive) or ASCII slugified
name (`Parts fallback` → `parts-fallback`). The collection and workflow must
belong to the key's workspace (`404` otherwise); disabled workflows return
`409`. The endpoint runs the published definition at `current_version`, records
`workflow_runs` and the `workflow_run` event with the same trace shape, and
returns the same run envelope. Test and public runs are pruned by the
workspace analytics retention window (`docs/ANALYTICS.md`).

## HTTP node (P9.4)

```json
{
  "method": "POST",
  "url": "https://api.example.com/notify",
  "headers": {
    "Content-Type": "application/json",
    "X-Api-Secret": "{{ secrets.header_secret }}"
  },
  "body": "{\"query\": \"{{trigger.query}}\"}",
  "auth": {"type": "bearer", "secret_ref": "api_key"},
  "timeout_ms": 3000
}
```

- Supported methods: `GET`, `POST`, `PUT`, `PATCH`, `DELETE`.
- `url` must resolve to a public `http`/`https` URL without credentials; the
  validator rejects static invalid URLs and local hostnames early. At runtime
  every request and every manual redirect hop (maximum 5) is revalidated with
  `validate_public_url` from `crawler.py` (blocks loopback, private, link-local,
  CGNAT, multicast, reserved, unspecified and IPv4-mapped addresses) and the
  workspace HTTP allowlist.
- The allowlist is configured on `/dashboard` under **Workflow HTTP node /
  گره HTTP در جریان‌های کاری** (requires `manage_providers`; the same
  permission as model settings). Entries are exact hostnames or
  `*.example.com` wildcards, up to 50. Form: `POST
  /dashboard/workflow-http/allowlist`. An empty allowlist disables the node
  (`http_not_allowed`).
- **Secrets** are not stored in workflow JSON. `auth` accepts
  `{"type": "bearer", "secret_ref": "name"}` and header values may use
  `{{ secrets.name }}` (only in HTTP headers, never in URL/body). Names match
  `[A-Za-z_][A-Za-z0-9_]{0,63}`. Workspace HTTP secrets are stored encrypted
  with the existing `BEHYAAB_PROVIDER_ENCRYPTION_KEY` mechanism in
  `workspace_http_secrets` (`migrations/0012_workflow_http.sql`); the dashboard
  lists names only and never renders values (`POST
  /dashboard/workflow-http/secrets`, `POST
  /dashboard/workflow-http/secrets/delete`). Secret values are resolved
  server-side and never appear in output, errors, logs or traces.
- Request headers are validated: token header names, no duplicate
  case-insensitive names, no CR/LF injection, max 8192 characters; hop-by-hop
  and host override headers (`Host`, `Content-Length`, `Transfer-Encoding`,
  `Connection`, `Upgrade`, proxy headers) are rejected. Request bodies are
  limited to 256 KB.
- Timeout defaults to `3000 ms` (max `5000 ms`, node/workflow timeout caps also
  apply), no automatic retries. Response bodies are capped at 512 KB and marked
  `truncated: true` when cut. Only safe response headers (`content-type`,
  `content-length`, `cache-control`, `retry-after`, `x-request-id`,
  `location`) are returned; `Set-Cookie` and arbitrary headers are dropped.
- Output is `{status_code, headers, body_text, json, truncated, elapsed_ms}`.
  Non-redirect HTTP error statuses are returned as normal output (so a
  condition node can branch on `status_code`); network/shape/allowlist failures
  are node errors: `http_not_allowed`, `http_blocked`, `http_error`,
  `secret_not_found`, `secret_unavailable`, `invalid_config`,
  `request_too_large`.
- Known residual risk: DNS is validated before connecting and the HTTP client
  re-resolves the host (documented shortcut, same as the crawler); pin the
  validated IP if untrusted DNS rebinding is in scope.

## Verification

`tests/test_workflow_editor.py` covers role permissions, workspace isolation,
create/list/editor pages, live validation endpoint and shared validator parity,
Persian/English issue messages, invalid drafts, draft normalization, publish
validation/atomic versioning/name conflicts, `ui.positions`/`ui.zoom`
persistence, safe JSON/HTML escaping, viewer read-only access and served editor
assets.

`tests/test_workflow_runs.py` covers trace output metadata, test-run
permissions and workspace isolation, validation-before-execution with no
runs/events on rejection, saved-draft test runs, persisted runs and
`workflow_run` events without query text, localized issues, version history
and restore/escaping, read-only viewers, public runtime auth/scopes/slug/
disabled/404/422 handling, and retention pruning of `workflow_runs`.

`tests/test_workflow_templates.py` covers template listing/localization,
validation and fresh copies, match/fallback branch execution and
`vars.fallback_phone`, template copy permissions/workspace isolation/duplicate
names/escaping, and per-workflow statistics window/scoping/empty state/
Persian-English rendering.

`tests/test_workflow_http.py` covers validator rules (URL shape, local hosts,
credentials, headers, secret templates, auth, timeout), allowlist parsing and
wildcard matching, SSRF blocking before connect, encrypted secret storage and
resolution, dashboard allowlist/secret management with permissions and
Persian/English labels, local server execution with bearer + header secrets,
safe response header filtering, manual redirect revalidation, response
truncation, empty-allowlist and missing-secret errors, and the 3000 ms default
timeout.

Dashboard management UI: `docs/DASHBOARD.md`. Schema contract:
`docs/adr/0005-workflow-schema.md`.
