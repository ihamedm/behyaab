# ADR 0005 · Workflow JSON schema and node contract

Date: 2026-12-27
Status: accepted (Phase 9 design baseline for P9.2–P9.7)

## Context

v1.0 ships search, cited answers, dashboard, widget, crawler and analytics.
Phase 9 (v1.1) adds a visual workflow builder: an admin composes nodes on a
canvas (React Flow) and runs the workflow from the dashboard, API or widget.
Typical workflows are:

- "Search the parts collection; if there are no results, show a fallback reply
  with a phone number; otherwise generate a cited answer."
- "Run the city directory search; if results exist, generate a short cited
  recommendation and reply."

The core must stay CPU-only, self-hosted, deterministic and safe: no arbitrary
code execution inside workflows, no secret or restricted-field leakage, no
SSRF via HTTP calls, no infinite loops, bounded CPU/memory/time per run, and a
schema that can be validated by both the editor and the server. The plan is
already described in `docs/ARCHITECTURE.md` ("Visual workflows", "HTTP node
with allow-list and SSRF protection"). This ADR fixes the JSON document, the
node/port/data contract, execution semantics, limits and validation rules so
P9.2–P9.7 can be implemented independently.

## Decision

### 1. Document format

A workflow is one versioned JSON document stored in PostgreSQL. It is **not**
the React Flow graph: layout coordinates live under `ui` and never affect
execution. `schema_version` is a string major.minor; only `"1.0"` is accepted
by v1.1 (unknown versions are rejected, future migrations upgrade older
versions on read/write).

```json
{
  "schema_version": "1.0",
  "id": "0b2c7c5e-2f0e-4d5e-9a41-8d1b0f2a6c11",
  "workspace_id": "8a3f0d6e-2c1b-4f5a-9d7e-1b2c3d4e5f60",
  "collection_id": "e972a3b5-c820-4472-a8a4-b05b87ef4715",
  "name": "Parts fallback",
  "description": "Search parts and answer, or show contact info when empty",
  "enabled": true,
  "version": 3,
  "entry": "n_input",
  "limits": {
    "timeout_ms": 15000,
    "max_steps": 64,
    "max_results": 20
  },
  "nodes": [
    {
      "id": "n_input",
      "type": "input",
      "label": "Input",
      "config": {},
      "timeout_ms": 1000,
      "on_error": "fail"
    },
    {
      "id": "n_rewrite",
      "type": "rewrite",
      "label": "Rewrite query",
      "config": {"mode": "auto"},
      "on_error": "fail"
    },
    {
      "id": "n_search",
      "type": "search",
      "label": "Search parts",
      "config": {
        "mode": "hybrid",
        "limit": 5,
        "filters": {},
        "rewrite": true,
        "rerank": false
      },
      "on_error": "fail"
    },
    {
      "id": "n_has_results",
      "type": "condition",
      "label": "Any results?",
      "config": {
        "left": "{{steps.n_search.output.results.length}}",
        "op": "gt",
        "right": "0"
      },
      "on_error": "fail"
    },
    {
      "id": "n_generate",
      "type": "generate",
      "label": "Generate answer",
      "config": {"max_tokens": 320, "temperature": 0},
      "on_error": "continue"
    },
    {
      "id": "n_reply_answer",
      "type": "reply",
      "label": "Reply with answer",
      "config": {"format": "auto"}
    },
    {
      "id": "n_reply_fallback",
      "type": "reply",
      "label": "Reply fallback",
      "config": {
        "format": "text",
        "text": "پاسخی پیدا نشد. برای مشاوره تماس بگیرید: ۰۲۶-۵۵۵۰۰۰۰۰"
      }
    }
  ],
  "edges": [
    {"id": "e1", "source": "n_input", "source_port": "out", "target": "n_rewrite"},
    {"id": "e2", "source": "n_rewrite", "source_port": "out", "target": "n_search"},
    {"id": "e3", "source": "n_search", "source_port": "out", "target": "n_has_results"},
    {"id": "e4", "source": "n_has_results", "source_port": "true", "target": "n_generate"},
    {"id": "e5", "source": "n_generate", "source_port": "out", "target": "n_reply_answer"},
    {"id": "e6", "source": "n_has_results", "source_port": "false", "target": "n_reply_fallback"}
  ],
  "ui": {
    "positions": {
      "n_input": {"x": 0, "y": 0},
      "n_rewrite": {"x": 220, "y": 0}
    },
    "zoom": 1.0
  },
  "metadata": {"template": null}
}
```

Validation rules for the document:

- `workspace_id` and `collection_id` are UUIDs; the collection must belong to
  the workspace (server-side ownership check).
- `name` is 1–120 characters, `description` up to 1000 characters, `version`
  is a positive integer managed by the server (never trusted from clients on
  write).
- `nodes` is a non-empty list (1–32 nodes), unique lowercase ID pattern
  `[a-zA-Z][a-zA-Z0-9_-]{0,39}`, `type` from the registry below.
- `edges` is a list (0–64), unique IDs, endpoints must exist, `source_port` /
  `target_port` must exist and be compatible (see ports).
- `entry` must reference the single `input` node; a workflow has exactly one
  `input`; at least one reachable `reply`.
- No cycles (DAG), every node reachable from `entry`, and every non-terminal
  path must end in a `reply`. Each non-input node has exactly one incoming
  edge (`input` has zero); condition has exactly two outgoing edges on `true`
  and `false`; all other non-terminal nodes have one `out` port and at most
  one outgoing edge; `reply` has no outgoing edges.
- `timeout_ms` defaults per node type, capped by the workflow and global
  limits; `limits.max_steps` defaults to `nodes.length + 8`, cap 64.
- All strings are UTF-8; user-visible labels are length-capped and escaped in
  the UI. Unknown node types or unknown config keys are rejected (no silent
  typos).

### 2. Node registry and contract

Every node has `id`, `type`, `label?`, `config`, `timeout_ms?` and `on_error`
(`"fail"` default, `"continue"` for optional enrichment nodes, `"skip"` marks
downstream nodes as skipped). Nodes run server-side and only exchange
JSON-serializable data. **Restricted fields never enter a workflow**: search,
rerank and generate nodes use the same server-side filtering as public search
(`allow_restricted=False`); a workflow cannot request restricted fields.

Common ports: `input` has no input port and one `out`; all execution nodes
have one input port (implicit target port `in`) and one `out`; `condition` has
`out` into two ports `true`/`false`; `reply` is terminal. Port payload types:

| Port type | Shape |
|---|---|
| `Trigger` | `{query, filters, conversation_id, variables}` |
| `Query` | `{original_query, query, rewritten, added_terms, is_follow_up}` |
| `Results` | `{results: [{id, external_id, fields, score}], count}` |
| `Answer` | `{status: ok\|i_dont_know\|results_only, answer, provider, citations, sources, conversation_id, rewritten_query}` |
| `Reply` | `{status, text, answer?, results?, citations?, provider?, conversation_id?}` |

#### `input`

Entry node. Config `{}`. Returns the trigger payload:

```json
{"query": "رگولاتور پنج ولت", "filters": {}, "conversation_id": null, "variables": {}}
```

`query` is required and non-blank (1–2000 chars); `filters` follow the search
API's filterable-field rules; `variables` is an arbitrary JSON object bounded
to 8 KB and never contains secrets (secrets are referenced separately, see
HTTP node).

#### `rewrite`

Config `{mode: "auto" | "follow_up" | "dictionary"}` (default `auto`). Calls
the existing `rewrite_query` and `rewrite_follow_up` implementation with the
optional conversation history supplied by the run context. Output `Query`:
`query` is the string the search node should use; `rewritten` is the
standalone rewritten text (may equal the input). Never throws for plausible
Persian queries; blank input fails validation.

#### `search`

Config:

```json
{
  "mode": "hybrid",
  "limit": 5,
  "filters": {},
  "rewrite": true,
  "rerank": false
}
```

- `collection_id` is taken from the workflow document (not per node).
- `limit` 1–20 (default 5, capped by workflow `limits.max_results`).
- Calls the shared `execute_search` with workspace scoping,
  `allow_restricted=False`, the default RRF weights and optional reranker
  (disabled by default, same behavior as the search API). `rewrite` defaults
  to `false` inside the node when a `rewrite` node already ran, otherwise
  `true` is allowed; the node output includes the effective query used.
- Output `Results` plus `latency_ms`. Search errors fail the node.

#### `filter`

Config `{conditions: [{field, op, value}], match: "all" | "any",
max_results}`. Operates on `Results` input (the upstream `search` or
`rerank` output; if placed after `generate`, operates on its `sources`).
Allowed `field`: `external_id`, `score`, or a returned field name (missing
field = condition false); `op`: `eq`, `ne`, `contains`, `in`, `gt`, `gte`,
`lt`, `lte`, `exists`. Values come from config or templates; lists/numbers
are compared type-safely. Never reads restricted fields (they are not in the
payload). Output `Results` with filtered items; `max_results` 1–20.

#### `condition`

Config `{left, op, right}` where `left`/`right` are literal values or
template strings; operators: `eq`, `ne`, `gt`, `gte`, `lt`, `lte`,
`contains`, `starts_with`, `ends_with`, `is_empty`, `not_empty`, `in`,
`truthy`. Evaluation is deterministic and side-effect free. Outputs two
ports: evaluates condition and activates exactly one of `true` / `false`;
conversion rules: missing path = false for predicates except `is_empty`/
`not_empty`; numeric strings are not coerced unless both sides are numeric;
comparisons between unlike types are false (never an exception). There is no
boolean expression parser/eval — conditions are structured predicates (a
workflow needing compound logic chains condition nodes).

#### `rerank`

Config `{top_k}` (1–20). Reranks the incoming `Results` with the optional CPU
cross-encoder (`rerankers.py`) using the query from the previous `rewrite` /
`search` output in the step context; only returned chunks/fields are used.
If the reranker model is unavailable or fails, `on_error: "continue"` preserves
the original order; `top_k` keeps the best `top_k` items. Output `Results`.
This node never sees restricted fields.

#### `generate`

Config:

```json
{
  "max_tokens": 320,
  "temperature": 0,
  "system_prompt": null,
  "include_history": true
}
```

- Uses the workspace provider chain (cloud → local → results-only), the same
  spend-limit check and `llm_usage` logging as `/answer`; the node reuses
  `answers.build_messages` / `generate_answer` and cites sources with `[n]`.
- Sources are built from the incoming `Results` (top 5 by default, bounded by
  workflow limits); the grounded Persian system prompt is the default;
  `system_prompt` may replace it only with an explicit admin-provided template
  and cannot request restricted fields. `temperature` 0–1, `max_tokens`
  1–1024.
- Output `Answer` (`status`, `answer`, `provider`, `citations`, `sources`,
  conversation fields). Spend-limit exhaustion fails the node with
  `error_code: "spend_limit"` without calling a provider; with
  `on_error: "continue"` the executor keeps the upstream `Results` so a later
  `reply` can return `results_only`-style output.
- The model never generates prices, stock or shelf codes; they are copied
  from source fields by prompt rules and verified in the answer evaluation.

#### `http` (P9.4)

Config:

```json
{
  "method": "POST",
  "url": "https://api.example.com/notify",
  "headers": {"Content-Type": "application/json"},
  "body": "{\"query\": \"{{trigger.query}}\"}",
  "auth": null,
  "timeout_ms": 3000
}
```

- Only `http` and `https` URLs; credentials in URLs are rejected. Every
  request (including each manual redirect, maximum 5 hops) is validated
  against the SSRF policy in `crawler.py` (no loopback, private, link-local,
  CGNAT, multicast, reserved or unspecified addresses; reject hostnames that
  resolve to them) and against the workspace HTTP allowlist. The allowlist is
  configured by an owner/admin per workspace (up to 50 exact hosts or
  `*.example.com` wildcards); an empty allowlist disables the node. DNS is
  validated before connecting and the connection is made to the validated
  address where the HTTP client allows it (documented rebinding residual risk).
- Default timeout 3000 ms (max 5000), max response body 512 KB (truncated and
  marked `truncated: true`), no automatic retries (an admin can use a
  condition/HTTP pair). Only response status, a subset of headers, text body
  (bounded) and parsed JSON (when content type is JSON) are passed on.
- Secrets are **not** stored in workflow JSON. `auth` is
  `{type: "bearer", secret_ref: "name"}`; referenced workspace HTTP secrets
  are encrypted with the same provider key mechanism and resolved server-side
  at run time, never returned, logged or rendered in traces. Headers may
  reference secrets the same way; arbitrary env/process values are not
  readable.
- Output `{status_code, headers, body_text, json, truncated, elapsed_ms}`.

#### `reply`

Terminal node. Config `{format: "auto" | "text" | "answer" | "json",
"text": "..."}`. `auto` uses the upstream `Answer` when present, otherwise
`Results` (`status: "results_only"` style with sources), otherwise text.
`text` renders a template; `answer` passes the `Answer` payload; `json`
returns the raw upstream object. Output `Reply` is the workflow result; the
executor stops that branch at `reply` and returns the first executed reply as
the workflow output. No outgoing edges.

### 3. Templates and expressions

Workflow config strings may contain `{{ path }}` placeholders resolved from a
read-only context: `trigger.*`, `steps.<node_id>.output.*`, `vars.*`,
`conversation.*` and `secrets.*` (HTTP auth only). Grammar: dotted segments,
array indexes and the `.length` pseudo-property on lists/strings/objects, e.g.
`{{ steps.n_search.output.results[0].external_id }}` and
`{{ steps.n_search.output.results.length }}`,
optional default `{{ path ?? "fallback" }}`. No function calls, operators,
loops, Python/JS evaluation, file access or environment access; a missing path
is an empty string unless a default is given. The validator parses every
template at save time and rejects invalid syntax or references to unknown
nodes (P9.5 editor shows hints from the same parser). Template output is
always data, never code.

### 4. Execution contract (P9.2)

- Entry point is the unique `input` node. The executor walks the DAG in
  topological order: a node executes once when its incoming edge is active; a
  condition activates exactly one outgoing edge and marks other branches as
  skipped. Nodes downstream of a skipped branch are not executed (skipped
  entries appear in the trace).
- Per-run context: `workspace_id`, `collection_id`, `workflow_id`,
  `workflow_version`, optional `conversation_id`, `trigger` payload, step
  outputs, `vars`, configured workspace providers/limits and a per-run clock.
- Envelopes: each executed node produces `output` (JSON) and a trace entry;
  a failed node follows `on_error`: `fail` aborts the run with
  `status: "error"`; `continue` stores no output (or the upstream object for
  `rerank`/`generate`) and proceeds to the next edge so a later `reply` can
  return a fallback; `skip` skips downstream.
- Limits (defaults, owner-tunable within caps): max 32 nodes, 64 edges, 64
  steps, workflow timeout 15 000 ms (cap 60 000 ms), per-node timeout as
  configured (search/rewrite/condition/filter 3 000 ms, generate 30 000 ms,
  HTTP 5 000 ms), max 20 results, max response body 512 KB, max trace JSON
  256 KB, max concurrent runs per workspace 4. The run fails with
  `error_code: "timeout"`, `"limit_exceeded"`, `"validation_error"` or the
  node's sanitized error; no partial secret/restricted data is logged.
- Run result:

```json
{
  "run_id": "uuid",
  "workflow_id": "uuid",
  "workflow_version": 3,
  "status": "ok | error",
  "output": {"status": "ok", "answer": "...", "sources": []},
  "error": null,
  "trace": [
    {"node_id": "n_search", "type": "search", "status": "ok",
     "started_at": "2026-12-27T10:00:00Z", "duration_ms": 42.1,
     "error_code": null}
  ],
  "elapsed_ms": 310.4,
  "usage": {"provider": "cloud", "prompt_tokens": 120,
            "completion_tokens": 40, "cost_usd": 0.0001}
}
```

- Trace stores timings, statuses, byte counts and redacted summaries; it never
  stores API keys, secrets, full HTML bodies or restricted fields.
- Determinism: with a fixed trigger, stored data and provider behavior, the
  same workflow version produces the same node path; no hidden randomness or
  wall-clock-dependent branches except explicit configured timeouts.

### 5. Persistence, permissions and API surface (P9.2/P9.6)

- New additive migration (P9.2): `workflows` (workspace_id, collection_id,
  name, enabled, current_version, draft_json, timestamps),
  `workflow_versions` (workflow_id, version, definition_json, created_by,
  created_at, immutable) and `workflow_runs` (workspace_id, workflow_id,
  version, trigger, status, elapsed_ms, trace_json, created_at, retention).
  Definition JSON is stored with `jsonb`; versions are immutable; runs keep a
  bounded trace and are pruned by the existing analytics retention setting.
- Permissions: `manage_workflows` (owner/admin default) for editor
  create/update/delete/publish/test-run; `view_workflows` (viewer default) for
  listing and read-only views; workspace scoping returns `404` across
  workspaces. HTTP/allowlist and secret management require
  `manage_providers`/`manage_workflows` as appropriate. Public run endpoint
  requires a `search`-scoped API key of the same workspace/collection.
- API (final paths fixed in P9.2/P9.5): dashboard pages under
  `/dashboard/workflows` (list, editor, run/test, versions); public runtime
  `POST /collections/{collection_id}/workflows/{slug}/run` with a
  `search`-scoped key and the same JSON response envelope; runs record a
  `workflow_run` analytics event (status, duration, node count, template) but
  never query text from restricted contexts.
- Templates (P9.7): the parts fallback workflow and the city directory
  recommendation workflow ship as seeded definitions using the node types
  above; template definitions include `metadata.template` and are copied into
  a workspace on request.

### 6. Validation and editor contract (P9.5)

The same validation function runs in the API on create/update/publish and is
exposed to the editor for live feedback. It checks the JSON schema, node
config keys, port compatibility, DAG/entry/reachability/terminal rules,
template syntax and references, HTTP URL/allowlist/secret references, limits
and workspace/collection ownership. Errors are a list of
`{path, code, message}` localized in Persian/English; the editor renders
nodes/edges from `definition_json` and stores only `ui.positions`/`zoom`
separately, preserving unknown-but-valid future fields only via schema
migration. Drafts may be invalid while being edited; publishing and running
require valid definitions and increment `version` atomically.

## Rejected alternatives

- **Free-form Python/JavaScript code nodes:** arbitrary execution inside the
  server is an unacceptable security and portability risk; the node registry
  plus structured predicates/HTTP templates covers the demo needs.
- **Storing React Flow state as the workflow:** UI layout is not a stable
  execution contract; keeping `ui` metadata separate lets the server validate
  and version the graph without editor-specific fields.
- **Using a general expression language (Jinja/Python eval):** template
  injection and sandbox escapes; the small `{{ path }}` grammar with no
  function calls is auditable and enough for parameter binding.
- **Unrestricted HTTP node with environment credentials:** SSRF and secret
  leakage risks; the allowlist + DNS/IP checks + encrypted secret references
  contain it.
- **Loops/cycles in v1:** unbounded cost on CPU-only hosts; v1 graphs are
  acyclic with a bounded step limit. Iteration is deferred to a later ADR if
  needed.
- **Letting workflows access restricted fields:** workflows run in a
  public-answer context; the existing server-side filtering and pricing rules
  still apply, so restricted fields cannot enter prompts, HTTP bodies or
  traces.

## Consequences

- P9.2 implements the DAG executor, validation, limits, migration and run
  endpoints against this contract; P9.3 implements the eight core node
  types; P9.4 adds the HTTP node and workspace allowlist/secret storage; P9.5
  builds the React Flow editor on the same validator; P9.6 adds version
  history, test runs and per-node traces; P9.7 seeds the two demo templates
  and statistics.
- Workflows stay CPU-only and compose existing services (search, answers,
  rewrite, rerank, providers, spend limits, analytics) rather than inventing
  a parallel engine.
- Schema versioning and immutable workflow versions make edits and runs
  reproducible and auditable.
- Future changes to node types, port types or limits require a new ADR or a
  documented schema minor-version migration.

## References

- `docs/ARCHITECTURE.md` — workflow vision and security principles
- `docs/API.md` — search, answer, events and key-scope contracts reused by nodes
- `docs/GENERATION.md` — provider fallback, streaming, spend limits and usage
- `docs/DASHBOARD.md` — roles, permissions, providers and bilingual UI
- `docs/OPERATIONS.md` — backup/restore/upgrade compatibility with new tables
