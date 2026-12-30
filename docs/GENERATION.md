# Generation providers

Behyaab's search works without a generation provider. Generation is a
separate, optional module (`src/behyaab/generation.py`) that turns a
conversation into one assistant reply. Phase 5 builds the answer layer on top
of it: the OpenAI-compatible cloud adapter (P5.1), a local adapter (P5.2),
the fallback chain (P5.3), and cited streaming answers (P5.4).

## Interface

```python
from behyaab.generation import ChatMessage, GenerationResult, Generator


class Generator(Protocol):
    provider: str
    model_id: str

    def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        max_tokens: int | None = None,
        temperature: float = 0.0,
    ) -> GenerationResult: ...
```

- `ChatMessage(role, content)` supports the `system`, `user` and `assistant`
  roles.
- `GenerationResult` carries `text`, `model`, optional `prompt_tokens`,
  `completion_tokens`, `total_tokens` and `finish_reason` (used later for token
  and cost logging).
- Failures raise `GenerationError`; callers such as the P5.3 fallback chain can
  catch it and move to the next provider.

## OpenAI-compatible cloud provider

`OpenAICompatibleGenerator` calls `POST {base_url}/chat/completions` (the
`/chat/completions` suffix is not duplicated if already present) using only
the Python standard library. It sends `model`, `messages`, `temperature` and
optional `max_tokens`, and parses `choices[0].message.content`, `model`,
`finish_reason` and `usage` from the response. The `Authorization` header is
included only when an API key is set, so local OpenAI-compatible servers that
do not need a key also work.

Configuration is read from environment variables:

| Variable | Default | Meaning |
|---|---|---|
| `BEHYAAB_CLOUD_LLM_ENABLED` | `true` | Set `false` to disable sending queries to a cloud provider. |
| `BEHYAAB_CLOUD_LLM_BASE_URL` | empty | OpenAI-compatible API base, e.g. `https://api.openai.com/v1`. |
| `BEHYAAB_CLOUD_LLM_API_KEY` | empty | Bearer token for the cloud provider. |
| `BEHYAAB_CLOUD_LLM_MODEL` | empty | Provider model name, e.g. `gpt-4o-mini`. |
| `BEHYAAB_CLOUD_LLM_TIMEOUT_SECONDS` | `30` | Per-request timeout in seconds. |

`create_cloud_generator()` returns `None` when the provider is disabled or
missing `base_url`/`model`; `cloud_generation_configured()` reports the same
state. Raw queries are sent to the configured cloud provider only when the
provider is enabled and configured.

## Local model adapter

`LocalGenerator` reuses the same OpenAI-compatible protocol for local servers:
Ollama exposes `http://localhost:11434/v1`, and `llama-server` exposes
`http://localhost:8080/v1`. It identifies itself with `provider = "local"` and
is configured by:

| Variable | Default | Meaning |
|---|---|---|
| `BEHYAAB_LOCAL_LLM_ENABLED` | `true` | Set `false` to disable the local provider. |
| `BEHYAAB_LOCAL_LLM_BASE_URL` | `http://localhost:11434/v1` | OpenAI-compatible local base URL. |
| `BEHYAAB_LOCAL_LLM_API_KEY` | empty | Optional token for local servers that require one. |
| `BEHYAAB_LOCAL_LLM_MODEL` | empty | Local model name, e.g. `qwen2.5:1.5b`; required. |
| `BEHYAAB_LOCAL_LLM_TIMEOUT_SECONDS` | `120` | Per-request timeout in seconds. |

`create_local_generator()` returns `None` when disabled or when no model is
configured; `local_generation_configured()` reports the same state.

Benchmark a running local server (latency, chars/s and token usage):

```bash
PYTHONPATH=src python benchmarks/benchmark_local_generation.py \
  --base-url http://localhost:11434/v1 --model qwen2.5:1.5b \
  --output benchmarks/results/local_generation_2026-12-26.json
```

`--smoke` runs the same report offline with a deterministic smoke generator
and needs no model or server.

## Fallback chain

`src/behyaab/fallback.py` implements the order cloud -> local -> results-only:

```python
from behyaab.fallback import create_fallback_generator
from behyaab.generation import ChatMessage

outcome = create_fallback_generator().generate(
    [ChatMessage("user", "رگولاتور پنج ولت چه مدل‌هایی دارد؟")],
    max_tokens=256,
)
if outcome.results_only:
    ...  # show search results without a generated answer
else:
    print(outcome.provider, outcome.result.text)
```

- `FallbackGenerator(cloud=..., local=...)` tries the cloud provider first and
  catches `GenerationError`/`OSError` (timeouts, network outages, HTTP errors);
  it then tries the local provider.
- `FallbackOutcome(result, provider, attempts, errors)` reports which provider
  answered (`cloud`, `local`, or `results-only`), which providers were tried
  and sanitized errors. If no provider is configured or all fail,
  `provider == "results-only"` and `result is None`; callers should present
  retrieved results without a generated answer.
- Provider timeouts come from `BEHYAAB_CLOUD_LLM_TIMEOUT_SECONDS` and
  `BEHYAAB_LOCAL_LLM_TIMEOUT_SECONDS`; a timed-out provider moves to the next
  step. Programming errors such as invalid messages are not swallowed.
- `create_fallback_generator()` uses `create_cloud_generator()` and
  `create_local_generator()`; disabled or unconfigured providers are skipped.
- `FallbackGenerator(..., order=("local", "cloud"))` changes the attempt order;
  `order` must be a permutation of `("cloud", "local")`.

## Workspace provider settings (P6.3)

The dashboard page `/dashboard/providers` (permission `manage_providers`) saves
per-workspace cloud and local provider settings plus fallback order in
`workspace_providers` (`migrations/0006_workspace_providers.sql`). API keys are
encrypted with Fernet using `BEHYAAB_PROVIDER_ENCRYPTION_KEY` and are never
returned to the browser or logged. Generate a key with:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

The answer endpoint resolves the chain per workspace: if the workspace has
saved rows, they are used in priority order and disabled providers are skipped
(disabling both gives `results_only`); if the workspace has no rows, the
environment-variable chain above is used. A stored key that cannot be decrypted
(missing or changed encryption key) skips that provider with a warning. See
`docs/DASHBOARD.md` for the page details.

## Example

```python
from behyaab.generation import ChatMessage, create_cloud_generator

generator = create_cloud_generator()
if generator is not None:
    result = generator.generate(
        [
            ChatMessage("system", "فقط از متن داده‌شده پاسخ بده."),
            ChatMessage("user", "رگولاتور پنج ولت چه مدل‌هایی دارد؟"),
        ],
        max_tokens=256,
    )
    print(result.text)
```

## Answers (P5.4)

`POST /collections/{collection_id}/answer` (see `docs/API.md`) uses the
fallback chain to produce cited Persian answers over search results. Streaming
uses OpenAI-compatible SSE deltas (`stream: true` in the provider request);
answers include `[n]` citations, refuse with `i_dont_know` when no sources are
found or the model says it does not know, and fall back to `results_only` when
all providers fail. Conversations are persisted (`conversations` tables) and
elliptical follow-ups such as «قیمتش چنده؟» are rewritten with the recent user
question(s) using `rewrite.rewrite_follow_up`; restricted-key message history
is hidden from public keys. Each `ok` answer also includes `verification`, the
per-sentence verifier output; the dashboard playground, widget and directory
recommendation highlight unsupported sentences with the deterministic guard
(and optional staged ONNX NLI when `BEHYAAB_VERIFIER_MODEL` is set). See
`docs/VERIFIER.md`.

## Faithfulness and refusal evaluation (P5.6)

`benchmarks/evaluate_answers.py` runs the answer pipeline over 24 synthetic
Persian cases (`benchmarks/data/answer_eval_cases.json`: answerable with
sources, unanswerable with empty sources, and unanswerable with unrelated
sources) and reports citation/fact-grounding and refusal metrics using the
deterministic checks in `src/behyaab/answer_eval.py`. The default run uses the
configured cloud/local chain; `--smoke` uses an offline scripted provider and
needs no model. See `benchmarks/README.md` for the metrics, commands and
current smoke numbers. The check is a lexical/numeric heuristic, not a
semantic judge. The Phase 10 detector survey and v1.2 plan are in
`docs/VERIFIED_ANSWERS.md`; the P10.2 candidate claim/evidence dataset and
human-review workflow are in `docs/VERIFIED_ANSWERS_DATASET.md`; the P10.3
deterministic guard + optional ONNX NLI verifier and baseline benchmark are in
`docs/VERIFIER.md`.

## Token, cost and latency logging; spend limits (P5.7)

Every answer request records one row in `llm_usage` (migration `0004`) with
workspace/collection, status, provider, model, prompt/completion/total tokens,
estimated cost in USD, generation latency in milliseconds and a flag saying
whether tokens were estimated. The same data is emitted as one structured JSON
log line from logger `behyaab.usage` (`message: "answer usage: ..."` plus a
`usage` object). Streaming provider requests ask for
`stream_options.include_usage` so the final SSE usage chunk can be logged;
if a provider does not report usage, tokens are estimated at roughly 4
characters per token and `estimated` is `true`. Local providers cost `0`.

Cost prices and workspace spend limits come from environment variables:

| Variable | Default | Meaning |
|---|---|---|
| `BEHYAAB_CLOUD_LLM_INPUT_COST_PER_MILLION_USD` | `0` | Cloud input price per 1M prompt tokens in USD. |
| `BEHYAAB_CLOUD_LLM_OUTPUT_COST_PER_MILLION_USD` | `0` | Cloud output price per 1M completion tokens in USD. |
| `BEHYAAB_DAILY_SPEND_LIMIT_USD` | `0` | Per-workspace UTC daily limit; `0` disables it. |
| `BEHYAAB_MONTHLY_SPEND_LIMIT_USD` | `0` | Per-workspace UTC monthly limit; `0` disables it. |

Before an answer request creates a conversation or calls a model, the API sums
the workspace's `llm_usage.cost_usd` for the current UTC day and month. When a
configured limit is reached it returns HTTP `429` with a detail naming the
daily or monthly limit and does not call any provider. Limits and prices are
global server settings for now; per-workspace overrides and a usage dashboard
belong to later phases.

## Safety

- API keys are never logged and are redacted from provider error messages.
- HTTP status errors, timeouts, network errors, invalid JSON and malformed
  responses all raise `GenerationError` with a short, sanitized message.
- Restricted fields never enter generation prompts: retrieval filters them on
  the server before results are passed to any model.
- Answer prompts must instruct the model that prices, stock and shelf codes
  come from retrieved database fields, never from the model's own generation.
