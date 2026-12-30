# Answer verifier (P10.3)

Small CPU verifier for cited Persian answers. It combines an always-available
deterministic guard with an optional three-way NLI cross-encoder run directly
on `onnxruntime` + `tokenizers`. It never mutates an answer or its sources,
never reads restricted fields, and has no torch/transformers/cloud runtime
dependency.

The model survey and requirements are in `docs/VERIFIED_ANSWERS.md`;
the evaluation dataset and human-review workflow are in
`docs/VERIFIED_ANSWERS_DATASET.md`.

## Files

| File | Role |
|---|---|
| `src/behyaab/verifier.py` | deterministic guard, ONNX NLI classifier, `Verifier`, output contract |
| `benchmarks/evaluate_verifier.py` | baselines + metrics + latency/RSS benchmark CLI |
| `tests/test_verifier.py`, `tests/test_evaluate_verifier.py` | guard/NLI contract and benchmark smoke/review-guard tests |
| `src/behyaab/config.py` | `BEHYAAB_VERIFIER_MODEL`, `BEHYAAB_VERIFIER_CACHE_DIR` settings |
| `pyproject.toml` | direct `onnxruntime>=1.32` and `tokenizers>=0.23` dependencies |

## Deterministic guard

The guard is offline and always available. It runs first and its verdict is
final when it returns one; NLI is only called for sentences with no recognized
field claim.

- **Citations**: citation markers are parsed with
  `answer_eval.citation_indices`. A sentence with no citation, an invalid
  citation index, or no matching supplied source is `not_entailed` with reason
  `no_valid_citation`.
- **Subject**: if any cited source has a `name` field, the sentence must contain
  at least one cited source name; otherwise it is `not_entailed` with reason
  `wrong_subject_or_citation`. This rejects wrong-citation and unrelated-source
  sentences, but also means a sentence that refers to a source only by pronoun
  or a short partial name is not_entailed (refine in P10.4 if answers need it).
- **Restricted fields**: `purchase_price` and any caller-supplied
  `restricted_fields` are removed before evidence serialization and before any
  claim check. Evidence uses `answers._format_fields` on the filtered fields.
- **Availability and negation**:
  - `موجودی ندارد` / `موجود نیست` / `ناموجود` and `موجود است` check
    `in_stock`, `stock > 0` or `available`; a mismatch is `contradicted`,
    missing availability data is `not_entailed`.
  - `در محله X نیست` contradicts when the source neighborhood is `X` or
    `محله X`; otherwise it is `not_entailed` (`negation_unverified`).
- **Field claims** (all compared against the cited, name-matched sources):
  - sale price (`تومان`/`ریال`) against `sale_price`/`price`/`*_price`
    excluding `*range*`; exact within numeric tolerance;
  - stock count (`N عدد موجود`) against `stock`;
  - service count (`N خدمت`) against `len(services)`;
  - rating (`امتیاز ... X`) against `rating` (±0.05);
  - phone (`شماره تماس ...`), shelf (`قفسه CODE`), part/code (`کد CODE`),
    category (`دسته`, `یک X در Y است`), price range (`محدوده قیمت`),
    brand/package, neighborhood (`محله`), address (`نشانی`) and listed
    services (`خدمات`).
- **Unsupported additions**: commercial properties absent from the cited
  evidence (`گارانتی`, `ضمانت`, `رایگان`, `اقساط`, `پارکینگ`, `تخفیف`,
  `ضد استاتیک`/`ضداستاتیک`, `ارسال سریع`) make the sentence `not_entailed`
  (`unsupported_addition:<term>`). This is checked before numeric rules.
- **Numeric and code veto**: any remaining number in the sentence that is not
  in the matched evidence (and not a verified service count) is `contradicted`
  (`numeric_mismatch`); any Latin-alphanumeric code token not in the evidence
  is `contradicted` (`code_mismatch`).
- **Unknown claims**: a recognized field whose source has no data for it, or a
  sentence mixing a recognized claim with an unknown one, is `not_entailed`
  (`unverified_claim:<field>`) rather than supported.
- **Supported**: at least one claim was verified, no contradiction/unknown
  claim/unsupported addition remains; reasons list `verified:<claim>`.
- **Deterministic mode**: if no field claim is recognized, the sentence is
  `not_entailed` (`no_field_claim`). There is no fallback to the P5.6 lexical
  heuristic; P5.6 is evaluated separately as its own baseline.

Number parsing handles Persian/Arabic/fullwidth digits, `٬`/`,` thousands
separators, `٫`/`.` decimals, and Persian number words (`چهارده هزار` = 14000,
`بیست و سه` = 23, `چهارصد و پنجاه` = 450, `هزار` = 1000, `میلیون`).
A bare `یک` is treated as an indefinite article (`یک رستوران`) unless followed
by a unit/scale token (`یک خدمت`, `یک هزار`).

## Optional ONNX NLI

`OnnxNliClassifier` loads a staged local model with `onnxruntime` and
`tokenizers` directly. It never downloads files at runtime and never falls
back silently: an unknown model name raises `ValueError`; a missing model or
tokenizer file raises `FileNotFoundError`; a missing/unknown label mapping
raises `ValueError`.

Registered models:

| Model | Source | Licence | Staged file under `<cache>/<slug>/` |
|---|---|---|---|
| mDeBERTa (primary) | `MoritzLaurer/mDeBERTa-v3-base-mnli-xnli` | MIT | `onnx/model_quantized.onnx` (338,679,133 bytes) |
| MiniLMv2 (speed variant) | `MoritzLaurer/multilingual-MiniLMv2-L6-mnli-xnli` | MIT | `onnx/model.onnx` (428,127,016 bytes) |

Each model directory also contains `config.json`, `tokenizer.json`,
`tokenizer_config.json` and `special_tokens_map.json`. The default cache root
is `~/.cache/behyaab/verifier` (`BEHYAAB_VERIFIER_CACHE_DIR`). The Docker
development stack stages both models in the `behyaab_model_cache` volume.

Label order is read from `config.json` `id2label` and mapped to canonical
verdicts (`entailment` -> `supported`, `neutral` -> `not_entailed`,
`contradiction` -> `contradicted`); ONNX inputs are whichever of
`input_ids`/`attention_mask`/`token_type_ids` the model declares. Model files
are loaded once; pair classification uses batched tokenization and
padding/truncation.

**Long context window.** The tokenizer truncates each pair to 512 tokens
including special tokens with `strategy="only_first"`, so the evidence
(premise) is truncated from the end while the sentence claim is preserved.
Evidence is serialized with sorted field keys, so very long source fields can
lose later fields (e.g. `sale_price` after a long `description`). This is a
documented limit; keep source evidence concise or split long fields in P10.4
if needed.

**Persian-native challenger not registered.** `parsi-ai-nlpclass/ParsBERT-nli-FarsTail-FarSick`
(Apache-2.0) has no ONNX artifact in its repository, the project image has no
torch/transformers export tooling, and its `LABEL_0/1/2` order is unverified.
It is intentionally omitted rather than guessed; add it only after a staged
ONNX file and verified label order exist. `m3hrdadfi/bert-fa-base-uncased-farstail`
and the optional research baseline are also not implemented.

### Verdicts, thresholds and aggregation

- Guard decision: verdict is the guard result, `score` is `1.0` (categorical
  decision, not a calibrated probability), and `source_verdicts` has one entry
  per valid cited source with the same verdict and empty `scores: {}`.
- NLI path (only when the guard recognizes no field claim):
  - per source, `supported` if `p_supported >= entailment_threshold` (default
    `0.5`), else `contradicted` if `p_contradicted >= contradiction_threshold`
    (default `0.5`), else `not_entailed`;
  - sentence verdict aggregation: any source `supported` -> `supported`, else
    any source `contradicted` -> `contradicted`, else `not_entailed`;
  - `score` is the maximum probability of the chosen verdict across cited
    sources.
- `aggregation="separate"` scores the sentence against each valid cited source
  as its own premise; `aggregation="concatenated"` joins cited evidence with
  ` | ` into one premise.
- Non-`ok` answers return `[]` (nothing to verify).

## Output contract

`verify_answer`, `verify_text` and `Verifier.verify_sentence` return a list of
per-sentence records, in sentence order, without mutating the answer, prices or
sources:

```json
{
  "sentence_index": 0,
  "text": "قیمت فروش قطعه 12000 تومان است [1].",
  "citations": [1],
  "verdict": "supported",
  "score": 1.0,
  "source_verdicts": [
    {"source_index": 1, "verdict": "supported", "scores": {}}
  ],
  "reasons": ["verified:price"]
}
```

`verdict` is one of `supported`, `contradicted`, `not_entailed`. `citations`
keeps the raw citation indices in the sentence; `source_verdicts` only
includes valid cited sources (for NLI, with canonical probability keys
`supported`, `not_entailed`, `contradicted`). Uncited sentences are explicitly
`not_entailed` with `no_valid_citation` and an empty `source_verdicts` list.
`verify_answer` accepts an `AnswerPayload` (using `answer.sources` unless
sources are passed) or a string with sources.

## Settings and API

- `BEHYAAB_VERIFIER_MODEL`: registered model name, `deterministic`, or empty
  (default: deterministic only, no model load).
- `BEHYAAB_VERIFIER_CACHE_DIR`: staged model root (default
  `~/.cache/behyaab/verifier`).

### Runtime integration and highlighting (P10.4)

`/answer` runs the verifier for every `ok` answer and returns the per-sentence
list in `AnswerPayload.verification` (also present in the SSE `done` event).
`i_dont_know` and `results_only` payloads return `[]`. Restricted field names
for the collection are read from `collection_fields` and stripped from the
evidence passed to the verifier, in addition to the default `purchase_price`
filter; verification never changes the answer or source payload.

The dashboard playground, the embeddable widget and the directory
short-recommendation card highlight `not_entailed` sentences as unsupported
(`sentence-unsupported`) and `contradicted` sentences as contradicting the
source (`sentence-contradicted`) with a short legend. The deterministic guard
is the default; setting `BEHYAAB_VERIFIER_MODEL` switches to the optional ONNX
NLI model and still fails explicitly on a missing or unknown model (no silent
fallback). Publication of the reviewed dataset, selected model and final
report remains blocked on the P10.2 human review and P10.3 benchmark.

```python
from behyaab.verifier import create_verifier, verify_answer

verifier = create_verifier()  # deterministic unless BEHYAAB_VERIFIER_MODEL is set
results = verifier.verify_answer(payload)
```

## Benchmark

`benchmarks/evaluate_verifier.py` evaluates all baselines on the P10.2 dataset:

- `p56`: existing `answer_eval.sentence_support` lexical/numeric heuristic
  (never emits `contradicted`);
- `deterministic`: strict citation/numeric/code/negation guard;
- `embedding`: existing `Xenova/multilingual-e5-small` cosine similarity of
  claim vs cited evidence with `--e5-threshold` (default 0.5);
- `nli`: raw staged ONNX NLI (mDeBERTa and/or MiniLMv2), separate or
  concatenated evidence, with entailment/contradiction thresholds;
- `guard+nli`: the P10.3 verifier (guard override + NLI fallback).

Reported metrics are accuracy, 3-class macro F1 and per-class
precision/recall/F1, unsupported recall (gold non-supported predicted
non-supported), contradiction recall, citation validity, citation coverage,
citation support precision, predicted/gold counts, status accuracy with
false-refusal/refusal rates, per-split and per-domain breakdowns, per-sentence
and per-answer latency (mean/p50/p95), load time, RSS and machine metadata.

**Review guard.** Real runs call `validate_dataset(dataset, require_reviewed=True)`
and refuse to start with a clear error until the P10.2 human review is imported
and `labels` are resolved. Candidate generator hints are never reported as
results. `--smoke` runs a small synthetic offline fixture with a scripted NLI
classifier; it is only a wiring check (no dataset metrics, no model files).

```bash
# Offline smoke fixture (CI)
PYTHONPATH=src python benchmarks/evaluate_verifier.py --smoke

# Real evaluation after P10.2 human review is complete
PYTHONPATH=src python benchmarks/evaluate_verifier.py \
  --split dev --threads 2 \
  --nli-models MoritzLaurer/mDeBERTa-v3-base-mnli-xnli \
    MoritzLaurer/multilingual-MiniLMv2-L6-mnli-xnli \
  --output benchmarks/results/verifier_dev_2026-12-30.json
```

### Current status (2026-12-30)

- P10.2 human review is still pending (`review_status: candidate`), so **no
  dataset metrics have been reported**; P10.3 model/threshold selection waits
  for the reviewed dev split.
- Both ONNX models are staged and load/run on the low-end 2015 Intel Docker
  reference host (MacBook 2015, i5-5257U, Linux x86_64 container, Python
  3.12.16, onnxruntime 1.32.0, tokenizers 0.23.3, 2 threads), verified on
  synthetic pairs only:
  - mDeBERTa int8 (338.7 MB model): ~8.8 s load, RSS ~940 MB, one cold NLI
    pair ~210 ms (guard-only sentences sub-ms);
  - MiniLMv2 fp32 (428.1 MB model): ~17.9 s load, RSS ~1.16 GB, one cold NLI
    pair ~358 ms in the same 5-sentence smoke. These are single-process
    preliminary numbers, not a latency benchmark; MiniLMv2 is the intended
    speed variant (107M parameters) but its staged artifact is unquantized,
    so the reviewed-dataset benchmark must compare both models and may prefer
    a quantized MiniLMv2 export.
- M4 reference-machine latency/RSS has not been measured yet (not available
  in this environment). Full dataset latency and per-answer numbers will be
  measured on both reference machines after P10.2 review.
