# Workflows runtime and HTTP node (Phase 9)

Workflow definitions use schema `1.0` from
`docs/adr/0005-workflow-schema.md`. Migration `0011_workflows.sql` stores
workflows, immutable versions and runs; `src/behyaab/workflows.py` validates,
executes and persists them. Node handlers include input, rewrite, search,
filter, condition, rerank, generate, reply and HTTP.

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
