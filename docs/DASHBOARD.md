# Dashboard

Dashboard pages are server-rendered HTML, Persian RTL by default with an
English LTR option (P6.7). Login and roles are described first; collections,
field mapping, imports, job status, the search and chat playground and model
providers follow.

## Persian/English UI (P6.7)

- `GET /lang/{lang}` accepts `fa` (default) or `en`, stores the choice in the
  `behyaab_lang` cookie (one year, Lax, `Secure` when
  `BEHYAAB_SESSION_COOKIE_SECURE=true`) and redirects to a safe local `next`
  path. A `?lang=fa|en` query parameter also overrides the language for that
  request.
- Every dashboard, login, seller and widget page shows a language switch link.
  English pages use `<html lang="en" dir="ltr">` and Latin digits; Persian
  pages keep RTL and Persian digits. Labels, validation errors and provider
  errors are localized on the server; user content is escaped in both
  languages.
- The public `/roadmap` page remains Persian per `docs/DEVELOPMENT.md`.
- Owners (`manage_workspace`) also get the **Analytics retention / نگهداری
  آمار** form on `/dashboard` (`POST /dashboard/retention`) to choose how many
  days analytics events are kept; see `docs/ANALYTICS.md` (P7.1).
- Owners also get the **Widget allowed domains / دامنه‌های مجاز ویجت** form on
  `/dashboard` (`POST /dashboard/widget-domains`, P8.4): a comma-separated list
  of hosts (for example `https://example.com, *.example.com`, up to 50) that
  may frame the public widget; the widget page then sends
  `Content-Security-Policy: frame-ancestors 'self' <domains>`. An empty list
  keeps the permissive default. Invalid entries return `400`, non-owners get
  `403`; see `docs/WIDGET.md`.
- Owners/admins with `manage_providers` also get the **Workflow HTTP node /
  گره HTTP در جریان‌های کاری** card on `/dashboard`: comma-separated allowed
  hosts (`POST /dashboard/workflow-http/allowlist`, exact hosts or
  `*.example.com`, max 50; empty disables the workflow HTTP node) and encrypted
  HTTP secret names/values (`POST /dashboard/workflow-http/secrets`,
  `POST /dashboard/workflow-http/secrets/delete`); secret values are never
  rendered. See `docs/WORKFLOWS.md` (P9.4).
- Users with `view_usage` get an **Analytics / آمار و تحلیل** card and nav link
  to `GET /dashboard/analytics`: last 30 days of top queries, zero-result
  queries, clicks and ratings for the workspace, plus latency, cost,
  fallback-rate and per-collection index-freshness cards (P7.2/P7.3),
  read-only and bilingual.
- Users with `view_workflows` or `manage_workflows` get a **Workflows /
  گردش‌کارها** card linking to `GET /dashboard/workflows`: the React Flow
  editor, live validation, draft/publish flow (P9.5), test runs with per-node
  traces, version history/restore, recent run history (P9.6), demo workflow
  templates and per-workflow statistics (P9.7). Viewers get read-only views;
  owners/admins can create, copy templates, edit, save drafts, test-run,
  publish and restore. See `docs/WORKFLOWS.md`.
- The widget loader accepts `data-lang="en"` and the widget itself accepts
  `?lang=en` or the shared cookie, so embeds do not depend on the dashboard
  session. The iframe switch preserves the API key fragment.
- `src/behyaab/i18n.py` contains the shared language resolver, fallback
  dictionary helper and language switch URL builder.

## Login and roles (P6.1)

The server-rendered dashboard lives at `/dashboard`. It uses its own email and
password accounts, separate from API keys; one account belongs to one workspace
and holds one workspace role.

## Pages

- `GET /login` — Persian RTL login form; redirects to `/dashboard` when a valid
  session exists.
- `POST /login` — verifies the password and sets the `behyaab_session` cookie
  (`HttpOnly`, `SameSite=Lax`, seven-day lifetime, `Secure` when
  `BEHYAAB_SESSION_COOKIE_SECURE=true`). `next` is accepted only as a local
  path.
- `POST /logout` — revokes the session row and clears the cookie.
- `GET /dashboard` — requires a valid session and the `view_dashboard`
  permission; shows the workspace, account, role and permissions.
- `GET /dashboard/users` — requires `manage_users` (owner by default) and lists
  active users in the workspace.
- `GET /dashboard/workflows` — requires `view_workflows` (owner/admin/viewer)
  and lists workspace workflows; managers also get a starter-workflow form
  (`POST /dashboard/workflows`, `manage_workflows`) and a Templates card that
  copies `parts-fallback` or `directory-recommendation` into a workspace
  collection (`POST /dashboard/workflows/templates/{template_id}`,
  `manage_workflows`, redirects to the editor).
- `GET /dashboard/workflows/{id}` — workflow editor UI; `404` for workflows in
  another workspace. Requires `view_workflows`; editing, drafts and publishing
  require `manage_workflows` (`POST /dashboard/workflows/validate`,
  `POST /dashboard/workflows/{id}/draft`,
  `POST /dashboard/workflows/{id}/publish`). Validation/draft/publish return
  JSON `{path, code, message}` issues localized in Persian/English; drafts may
  be invalid while publishing requires a valid definition.
- `POST /dashboard/workflows/{id}/test-run` — requires `manage_workflows`;
  executes submitted or draft/published definitions with a test query,
  persists a `workflow_runs` row and a `workflow_run` analytics event, and
  returns the run envelope with per-node trace (no version or draft change).
  Invalid definitions return `400 {ran: false, issues}` without recording.
- `GET /dashboard/workflows/{id}/versions` — requires `view_workflows`; shows
  immutable version history, optional `?version=N` definition view, the
  latest 20 runs with expandable trace/output and per-workflow statistics
  (30-day runs, success rate, average/P95 duration, last run, per-version
  breakdown).
- `POST /dashboard/workflows/{id}/versions/{version}/restore` — requires
  `manage_workflows`; republishes that version as a new immutable version and
  clears the draft. See `docs/WORKFLOWS.md`.

Unauthenticated page requests redirect to `/login`; a logged-in user without a
permission gets HTTP `403`.

## Roles and permissions

Roles are rows in the existing `roles` table per workspace. Default roles are
created lazily when a user with that role is first added:

| Role | Persian label | Permissions |
| --- | --- | --- |
| `owner` | مالک | `manage_workspace`, `manage_users`, `manage_collections`, `manage_providers`, `manage_workflows`, `view_collections`, `view_workflows`, `view_usage`, `view_dashboard` |
| `admin` | مدیر | `manage_collections`, `manage_providers`, `manage_workflows`, `view_collections`, `view_workflows`, `view_usage`, `view_dashboard` |
| `viewer` | بیننده | `view_collections`, `view_workflows`, `view_usage`, `view_dashboard` |

## Security

- Passwords are hashed with scrypt (`n=2^14`, `r=8`, `p=1`, random 16-byte
  salt); minimum length is 8 characters. Passwords and hashes are never logged
  or rendered.
- Session tokens are random and only their SHA-256 hash is stored in
  `dashboard_sessions`; expired, revoked or deactivated-user sessions fail
  closed. Successful logins, failures and revocations are logged to
  `behyaab.auth` without secrets.
- Login responses and authenticated pages send `Cache-Control: no-store`.
- Set `BEHYAAB_SESSION_COOKIE_SECURE=true` when serving over HTTPS.
- API key and write/admin endpoint security, per-key rate limiting, widget
  domain allowlisting, and backup/restore/upgrade procedures are documented in
  `docs/API.md`, `docs/WIDGET.md` and `docs/OPERATIONS.md` (P8.4).

## Creating the first user

There is no public signup. Create accounts from the server or container:

```bash
python -m behyaab.auth create-user \
  --workspace-id "$WORKSPACE_ID" \
  --email owner@example.com \
  --role owner \
  --name "Owner"
```

Omit `--password` to be prompted securely, or pass it for scripted local setup.
Run inside Docker with:

```bash
docker compose exec api python -m behyaab.auth create-user ...
```

Migrations add `dashboard_users` and `dashboard_sessions`
(`migrations/0005_dashboard_auth.sql`).

## Collections, field mapping, imports and jobs (P6.2)

All pages require a session and the `view_collections` permission; mutations
require `manage_collections` (owner and admin by default) and return `403`
otherwise. Collections are always scoped to the signed-in user's workspace, so
a collection in another workspace returns `404`.

- `GET /dashboard/collections` — lists collections with field, item and queued/
  running/failed job counts. Owners and admins also get a create form.
- `POST /dashboard/collections` — creates a collection (trimmed name, 1-200
  characters, unique per workspace).
- `GET /dashboard/collections/{id}` — collection detail: field mapping table,
  CSV/XLSX upload, per-collection job summary and recent job list.
- `POST /dashboard/collections/{id}/fields` — updates field type and the
  `searchable`, `filterable`, `returned` and `restricted` flags for every field.
  Submissions carry a field count so a stale form is rejected with `400`.
  Changing `searchable` or `restricted` re-enqueues all items in the collection
  so indexed chunks match the new mapping; the worker excludes `restricted`
  fields from indexing and public output.
- `POST /dashboard/collections/{id}/uploads` — accepts `.csv` or `.xlsx` up to
  20 MB (`multipart/form-data`, field name `file`), stores a temporary copy with
  a random ID, and renders a preview with row/column counts and a mapping form.
  Invalid extensions, corrupt files and oversized files return `400`/`413`.
- `POST /dashboard/collections/{id}/import` — validates the mapping (external ID
  column and unique field names), runs the shared importer with change-only
  upsert, deletes the temporary upload, enqueues one `index_item` job per new or
  changed item and redirects to the detail page with inserted/updated/unchanged
  counts.
- `GET /dashboard/jobs` — workspace job status summary (`queued`, `running`,
  `done`, `failed`) and the 50 most recent jobs with collection, attempt counts,
  error text and timestamps.

User-supplied text (collection names, field names, file names, error messages)
is HTML-escaped, and all authenticated dashboard responses send
`Cache-Control: no-store`. Temporary uploads are deleted after import; files
from abandoned previews stay in the container temp directory until cleanup
(there is no background sweep yet).

## Search and chat playground (P6.4)

The playground requires a session and the `view_collections` permission
(owner, admin and viewer by default); unauthenticated requests redirect to
`/login?next=/dashboard/playground` and other signed-in users get `403`.

- `GET /dashboard/playground` — Persian RTL form to pick a workspace
  collection, a mode (search or cited chat) and a query.
- `POST /dashboard/playground` — runs the request and renders the result on
  the same page with `Cache-Control: no-store`:
  - `search` mode runs the shared hybrid search (top 10) and lists external
    IDs, returned fields and scores.
  - `chat` mode runs the answer pipeline (top 5 sources, follow-up rewriting,
    conversation memory, spend limits and usage logging): it creates a
    conversation or continues one via the hidden `conversation_id`, renders
    the cited answer, provider, status (`ok`, `i_dont_know` or `results_only`)
    and retrieved sources, and records usage in `llm_usage`. Results-only and
    no-source answers skip the model when appropriate. Hitting the workspace
    spend limit returns `429` with an error banner without calling a model.
  - Errors (unknown/foreign collection, foreign conversation, blank or too
    long query, invalid mode) return `400`.

The playground uses the workspace's provider settings from `/dashboard/providers`
(or environment settings when none are saved). It always searches with
restricted fields disabled: restricted fields are never rendered and are never
sent to a model in chat prompts or sources. User-supplied text (queries,
answers, fields, collection names) is HTML-escaped.

## Website crawler (P6.6)

The crawler requires a session and the `view_collections` permission to view
`/dashboard/crawler`; adding, running, toggling and deleting sources require
`manage_collections` (owner and admin by default). Other signed-in users get
`403`, and sources or collections in another workspace return `404`.

- `GET /dashboard/crawler` — Persian RTL form to add a crawler source
  (collection, public `http`/`https` start URL, sync interval 1-10080 minutes)
  and a table of the workspace crawler sources with interval, enabled state,
  next/last run, last status/pages/error and run-now, enable/disable and delete
  actions.
- `POST /dashboard/crawler/sources` — validates the URL and schedule, creates
  the `url`, `title`, `content` fields (searchable, non-restricted) on the
  collection if missing, stores a `sources` row with `kind = 'crawler'` and
  `config = {"start_url": ...}` and schedules it immediately.
- `POST /dashboard/crawler/{id}/run` — enqueues a `crawl_source` job now unless
  one is already queued or running for the source.
- `POST /dashboard/crawler/{id}/toggle` — flips `enabled`.
- `POST /dashboard/crawler/{id}/delete` — removes the source; crawled items
  stay in the collection.

The worker (`python -m behyaab.worker`) enqueues due enabled sources as
`crawl_source` jobs and advances `next_run_at` by the source interval. A crawl:

1. Reads `robots.txt` for `Sitemap:` entries (falling back to `/sitemap.xml`);
   parses sitemap indexes too, staying on the start host and capping at
   `BEHYAAB_CRAWL_MAX_PAGES` pages.
2. Fetches HTML pages (other content types are skipped) and follows internal
   links on the same host if the sitemap yields few pages. Extracts the title,
   visible text (scripts/styles excluded) and links; caps text at 20,000
   characters and titles at 300.
3. Upserts items with `external_id = final_url` and fields `url`, `title`,
   `content`. Only new or changed pages enqueue `index_item` jobs, so
   re-syncs of unchanged pages do not re-embed them.
4. Records `last_status`, `last_pages`, `last_error` and `last_run_at`. Failed
   crawls retry with the standard job backoff and surface the error on the
   dashboard.

SSRF protection: only `http`/`https` URLs without credentials are allowed;
local hostnames (`localhost`, `.localhost`, `.local`, `.internal`) and every
non-public resolved address (loopback, private, link-local, CGNAT, multicast,
reserved, unspecified, IPv4-mapped IPv6) are rejected before every fetch,
including redirects and sitemap/page URLs. Redirects are followed manually
up to 5 hops, each revalidated, and responses are capped at
`BEHYAAB_CRAWL_MAX_BYTES`; fetches time out after
`BEHYAAB_CRAWL_TIMEOUT_SECONDS`. Environment variables `BEHYAAB_CRAWL_MAX_PAGES`,
`BEHYAAB_CRAWL_MAX_BYTES` and `BEHYAAB_CRAWL_TIMEOUT_SECONDS` tune limits;
the worker defaults are in `compose.yaml`. `migrations/0007_crawl_sources.sql`
adds the scheduling columns to `sources`.

Known limits: DNS is validated before connecting and re-resolved by the HTTP
client (pin the validated IP if untrusted DNS rebinding is in scope), and
robots.txt `Disallow` rules are not enforced yet.

## Model providers with encrypted keys and fallback order (P6.3)

The provider settings page requires the `manage_providers` permission (owner
and admin by default); other signed-in users get `403`.

- `GET /dashboard/providers` — Persian RTL form for the cloud provider
  (OpenAI-compatible: base URL, model, API key), the local provider
  (Ollama / llama.cpp OpenAI-compatible base URL, model, optional API key)
  and the fallback order (`cloud first` or `local first`). It states that
  enabling the cloud model sends the user query and retrieved source text to
  the cloud service.
- `POST /dashboard/providers` — validates and stores both provider rows for
  the signed-in user's workspace. A provider is used only when its `enabled`
  flag is set. Leaving a key field empty keeps the stored key; the clear
  checkbox removes it. Saved keys are never rendered back into HTML, and the
  logs contain only workspace/user IDs, order and enabled flags.

API keys are encrypted at rest with Fernet (`cryptography`) using the key in
`BEHYAAB_PROVIDER_ENCRYPTION_KEY`; `migrations/0006_workspace_providers.sql`
adds `workspace_providers`. Generate a key with:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Set it in the API environment (for Docker Compose, export it before
`docker compose up -d`; `compose.yaml` passes it through). If the variable is
missing or invalid, saving a new key fails with `400`; `workspace_providers`
rows are not changed. Changing the encryption key later makes existing
provider keys unreadable: those providers are skipped during answers (fail
closed) and the encrypted key must be re-entered.

Until a workspace saves provider settings, answers use the environment
settings (`BEHYAAB_CLOUD_LLM_*` / `BEHYAAB_LOCAL_LLM_*`). Once saved, only the
workspace's rows and fallback order apply; disabling both providers yields
`results_only` answers without calling any model. Keys are decrypted only in
memory when building the fallback chain for an answer request.
