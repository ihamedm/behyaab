# Verified answers · detector survey (Phase 10, P10.1)

Date: 2026-12-29
Status: research survey; no production verifier code, model download or
benchmark run in this task. Quoted accuracy figures are from model cards and
papers; CPU latency is to be measured in P10.3 on the reference machines.

This note surveys existing answer-faithfulness detectors and Persian resources
for v1.2 "verified answers". It records what can be reused on CPU under a
permissive licence, what must be treated only as an English reference baseline,
and what P10.2 (Persian claim/evidence dataset) and P10.3 (baselines and a
small CPU verifier) should build and measure. Links and repository states were
checked on 2026-12-29. All examples below are synthetic; no customer data is
included.

## 1. What Behyaab needs to verify

Behyaab answers are produced by `answers.py` from numbered sources
(`AnswerPayload.sources`, up to 800 characters per source in the prompt) and
contain sentence-level citations such as `[1]` or `[۲]`. A generated answer
may have three states: `ok`, `i_dont_know` or `results_only`. The v1.2 goal is
to check an `ok` answer against its retrieved sources and, in P10.4, highlight
unsupported sentences.

The verifier must satisfy these project constraints:

- **Persian first**: input is Persian prose over semi-structured catalogue or
  directory fields (names, part codes, prices, stock, shelf, addresses).
- **CPU only and self-hosted**: must run on the reference hosts in
  `docs/adr/0003-reference-machine.md` (Apple M4 and a 2015 Intel Mac) without a
  GPU or mandatory cloud call.
- **Permissive licensing**: compatible with the project's Apache-2.0 licence;
  non-commercial models and datasets are out of scope.
- **Black-box answers**: verification sees only the final answer and sources,
  not generator logits or hidden states.
- **Server-side safety**: restricted fields must already be filtered before
  verification; prices, stock and shelf codes must be checked against database
  values, never generated or recalculated by the verifier.

Two distinct questions are often conflated in the literature:

1. **Citation validity/correctness**: does `[n]` point to a supplied source?
2. **Faithfulness/support**: is the sentence's claim actually entailed by the
   cited evidence? A sentence can cite a real source and still contradict it or
   add unsupported facts.

The P5.6 evaluation checks citation validity plus a lexical heuristic. This
survey focuses on the second question: sentence/claim-level evidence support,
remembering that "not supported" covers both contradiction and missing
evidence.

## 2. Current baseline: the P5.6 deterministic scorer

`src/behyaab/answer_eval.py` splits the answer into sentences, resolves `[n]`
markers, and marks a sentence supported when its cited source contains all of
its numeric tokens and Latin part codes and at least one of its Persian
content words. It is offline, fast, deterministic and needs no model. The
24-case synthetic smoke set reports 24/24 status accuracy, faithfulness 1.0,
citation coverage/validity 1.0, false-refusal 0.0 and refusal 1.0.

That is a useful smoke check, but it is not a semantic verifier. With a
synthetic source `part_code: 78L05`, `stock: 120`, `sale_price: 6000`, the
current `sentence_support` function returns `True` for all of these:

- `رگولاتور 78L05 موجودی ندارد.` — contradicts `stock: 120`;
- `قیمت فروش رگولاتور 78L05 شش هزار تومان است.` — matches only because no
  digit token is present; Persian number words are not compared;
- `رگولاتور 78L05 دارای 120 عدد موجودی است.` — genuinely supported.

It returns `False` only when a number, Latin code or content word is absent
(`خازن الکترولیتی 470 میکروفاراد موجود است.`). In other words, surface overlap
hides negation, wrong numbers written as words, wrong subjects and
contradictions. The 24 cases are also too small and answerability-oriented to
measure sentence-level verification. The v1.2 dataset and verifier must close
both gaps.

## 3. Detector families

### 3.1 Deterministic lexical/numeric/citation checks

The existing `answer_eval.py` approach belongs here. Regex and normalisation
checks are ideal as always-on guards: citation format and validity, exact
numeric/code presence, cheap refusal/status handling, and a hard numeric/code
mismatch veto (if a sentence states a different price or part code than the
source, that is a contradiction regardless of semantic score). They are not
enough alone because Persian morphology, negation, number words and semantic
entailment defeat word overlap.

### 3.2 NLI cross-encoders

Treat each answer sentence (claim) and the cited source text (premise) as an
NLI pair: `entailment` means supported; `neutral` and `contradiction` mean
unsupported (with contradiction available as a useful subtype). Cross-encoders
are small encoders, deterministic at temperature-free inference, run in
`onnxruntime` on CPU and can be quantised to int8. Two groups exist:

- **Multilingual MNLI/XNLI encoders** trained on English MNLI and 15 XNLI
  languages, with 100-language pretraining. Persian is *not* in XNLI/MNLI; the
  model cards explicitly warn that transfer to untrained languages is likely
  weaker. They are still the cheapest zero-shot CPU candidates and must be
  measured, not assumed.
- **Persian NLI encoders** fine-tuned on FarsTail and/or FarSick. They are the
  natural Persian-native candidates, but they were trained on general NLI/STS
  rather than RAG citation verification, and may not be available as ONNX.

Practical issues for any NLI verifier: source fields are `key: value` text, not
a single prose premise; evidence may be much longer than a sentence; one
sentence can mix a supported and an unsupported claim; an answer may cite
multiple sources or none; and the entailment threshold needs tuning on Persian
dev data. A claim/evidence pair may also need to be evaluated against each
cited source separately or concatenated, depending on P10.2 results.

### 3.3 QA / factual-consistency / hallucination encoders

A separate family is trained specifically for claim/document or
sentence/document consistency. Most well-known models are English-only:

- **MiniCheck** (MIT weights, Apache-2.0 code): sentence-level binary
  supported/unsupported over a document; Flan-T5-Large (0.8B) and
  DeBERTa-v3-Large/RoBERTa-Large (0.4B) variants; English only.
- **AlignScore** (MIT): RoBERTa-large factual-consistency scorer; English.
- **HHEM-2.1-Open** (Apache-2.0, 109.6M, Flan-T5-base): pair-level factual
  consistency score; model card marks `language: en` and it is gated; custom
  code; English-only.
- **SummaC** (code Apache-2.0; ALBERT VitaminC/MNLI weights have no declared
  licence on the model card): English summary/document consistency.

These are important reference points for P10.3 (to show what a task-specific
English encoder achieves) but cannot be dropped into Persian production
without new Persian training data. Their non-Persian status is a finding, not
a tuning detail.

**LettuceDetect / audit models** are the notable multilingual exception found:

- `KRLabsOrg/lettucedect-ultrabert-380m` (Apache-2.0, 378M, 1.51 GB
  safetensors): token-level binary hallucination spans on context + question +
  answer. It includes Persian in its 14-language PsiloQA evaluation and reports
  Persian span-F1 **0.612** and IoU **0.707** on 100 rows (about ±0.05 noise;
  English 0.789, overall 14-language 0.728). It handles long context (8K
  trained, 32K native) and gives span highlights, which fits P10.4's UI goal.
- `KRLabsOrg/audit-small` (Apache-2.0, 381M): one-pass claim check with a
  4-way verdict (`supported` / `partly supported` / `not supported` /
  `contradicted`) plus supporting/contradicting spans; broader language
  coverage is stated but no Persian-specific scores are published.
- Costs: requires PyTorch, `transformers >= 5`, `trust_remote_code=True` and
  remote model code; no ONNX export or CPU latency is published (the card
  reports GPU timings on an A40). It is a strong research candidate for a
  100-row signal, not a drop-in dependency for Behyaab's CPU stack.

### 3.4 LLM-as-judge and claim-decomposition frameworks

**RAGAS** and **DeepEval** (both Apache-2.0) implement faithfulness by using a
generative LLM to split the answer into statements and judge each statement
against retrieved context. **FActScore** (MIT code) decomposes long-form text
into atomic facts and checks them with retrieval and a strong model.
**Patronus Lynx-8B** (CC-BY-NC-4.0, 8B, English) is a hallucination-detection
LLM and is non-commercial; **HHEM-2.3** and cloud groundedness/guardrail APIs
are hosted commercial services.

These can be useful as an expensive offline upper bound or as a candidate
generator for human review in P10.2, but not as the production CPU verifier:
they need a generative model (extra cost, latency, non-determinism,
hallucinated verdicts), may send Persian content to a third party, and are not
self-hosted. The current P10 stack has no runtime generation requirement; a
verifier that needs a second LLM would break the results-only and low-end CPU
promises.

### 3.5 Sampling and internal-signal methods

Self-check sampling (multiple generations compared with each other) and
generator-internal uncertainty heads (for example the Persian medical
single-pass uncertainty work on arXiv 2610.03482) require access to the
generator or its hidden states. Behyaab must verify answers from cloud and
local providers with a single black-box answer, so these methods are out of
scope for the v1.2 verifier.

### 3.6 Embedding similarity baseline

The existing `multilingual-e5-small` embedding can score sentence/source
cosine similarity cheaply. It is a good P10.3 baseline because it shows how
far topical similarity gets, but it cannot reliably detect negation or wrong
numbers and should not be shipped as the verifier.

## 4. Candidate comparison

### 4.1 CPU-capable open candidates

Licences below are from the model repository metadata/card on 2026-12-29.
"Persian evidence" means published evaluation or training evidence, not mere
100-language pretraining coverage.

| Candidate | Family | Licence | Size / files | Languages and Persian evidence | CPU fit | Output | Role |
|---|---|---|---:|---|---|---|---|
| `answer_eval.py` (current) | Deterministic heuristics | Project Apache-2.0 | No weights | Persian rules; 24 synthetic cases | Excellent | Sentence supported bool + citation/numeric metrics | Guardrail and baseline |
| Existing `multilingual-e5-small` | Embedding cosine | Already shipped | 118 MB ONNX | Persian retrieval evaluated in P1.3 | Excellent | Cosine score | Cheap baseline only |
| `MoritzLaurer/mDeBERTa-v3-base-mnli-xnli` | NLI cross-encoder | MIT | 279M; int8 ONNX 339 MB; fp32 ONNX 1.12 GB | 100-language pretraining; MNLI/XNLI training covers 15 languages, **not Persian**; cross-lingual transfer unmeasured | Good (int8 ONNX, onnxruntime/tokenizers already transitive deps) | 3-way NLI probabilities | Primary multilingual zero-shot candidate |
| `MoritzLaurer/multilingual-MiniLMv2-L6-mnli-xnli` | NLI cross-encoder | MIT | 107M; ONNX 428 MB fp32 (no quantised file in repo) | Same MNLI/XNLI training; Persian not in XNLI; 6-layer distilled model | Very good after local int8 export | 3-way NLI probabilities | Speed candidate |
| `joeddav/xlm-roberta-large-xnli` | NLI cross-encoder | MIT | 561M; 2.24 GB | Same XNLI coverage, not Persian; 100-language pretraining | Heavy for old CPU | 3-way NLI probabilities | Reference only |
| `parsi-ai-nlpclass/ParsBERT-nli-FarsTail-FarSick` | Persian NLI cross-encoder | Apache-2.0 | 118M; 473 MB safetensors, no ONNX | Persian native; fine-tuned on FarsTail + FarSick; card reports 0.8055 eval accuracy (general NLI, not RAG) | Good after ONNX export/quantisation | 3-way NLI probabilities | Primary Persian-native candidate |
| `m3hrdadfi/bert-fa-base-uncased-farstail` | Persian NLI cross-encoder | Apache-2.0 | BERT-base (~118M), PyTorch/JAX | Persian, FarsTail only | Good after export | 3-way NLI probabilities | Backup Persian baseline |
| `KRLabsOrg/lettucedect-ultrabert-380m` | Token-level hallucination span detector | Apache-2.0 | 378M; 1.51 GB safetensors, no ONNX | 14 PsiloQA languages; Persian span-F1 0.612 (n=100, ±0.05) | Poor today: PyTorch + transformers>=5 + remote code, no CPU numbers | Character spans + confidence | Research/upper-bound baseline; watch for ONNX |
| `KRLabsOrg/audit-small` | One-pass claim/audit checker | Apache-2.0 | 381M; safetensors, no ONNX | Multilingual fine-tuning; no published Persian-specific score | Same heavy runtime constraints | 4-way claim verdict + spans | Watch/research only |

Rejected for licensing or non-Persian scope in the same review:
`persiannlp/parsbert-base-parsinlu-entailment` and other ParsiNLU models are
**CC-BY-NC-SA-4.0** (non-commercial); English-only/SaaS or non-permissive
models are listed below.

### 4.2 Reference-only or rejected models (not production candidates)

| Candidate | Licence | Size | Why not usable directly |
|---|---|---:|---|
| MiniCheck Flan-T5-Large / DeBERTa-v3-Large / RoBERTa-Large | MIT weights, Apache-2.0 code | 0.8B / 0.4B / 0.4B | English-only training/data; useful English reference baseline |
| AlignScore-large | MIT | 355M, 1.42 GB | English factual-consistency metric; custom code |
| HHEM-2.1-Open | Apache-2.0 | 110M, 439 MB | English-only card (`en`), gated, custom code; hosted HHEM-2.3 is commercial |
| SummaC (`albert-xlarge-vitaminc-mnli`) | Code Apache-2.0; weights licence unspecified | 59M | English summary consistency; weights licence unclear |
| Patronus Lynx-8B Instruct | CC-BY-NC-4.0 | 8B | Non-commercial, 8B, English |
| RAGAS / DeepEval faithfulness | Apache-2.0 frameworks | Needs LLM | LLM-judge runtime dependency, non-deterministic, cloud/privacy cost; evaluation reference only |
| FActScore | MIT code | Needs retrieval + LLM | Long-form factuality pipeline, not a CPU pair classifier |
| ParsiNLU entailment models | CC-BY-NC-SA-4.0 | ~118M+ | Non-commercial licence incompatible with Apache-2.0 project goals |
| Cloud guardrails / HHEM-2.3 | Commercial | API | Network dependency, cost, privacy, unverified Persian guarantees |

### 4.3 Takeaway from the survey

No existing model is both (a) Persian-trained/evaluated for citation-level
answer verification, (b) permissively licensed, and (c) packaged as a small
CPU ONNX verifier. The closest open options are:

1. **Multilingual NLI ONNX** (`mDeBERTa-v3-base-mnli-xnli` int8, optionally
   `multilingual-MiniLMv2-L6-mnli-xnli`) — no Persian NLI training, but cheap,
   permissive and easy to run with the existing ONNX/tokenizers stack.
2. **Persian NLI** (`ParsBERT-nli-FarsTail-FarSick`) — Persian-native and
   Apache-2.0, but needs an ONNX export and validation beyond general NLI.
3. **LettuceDetect UltraBERT** — only model with published Persian span-level
   evidence, but a heavy PyTorch/remote-code dependency and only 100 Persian
   evaluation rows; keep as a research baseline rather than a product
   dependency for v1.2.

The old deterministic scorer remains necessary as a fast guardrail and as the
baseline to beat.

## 5. Persian datasets and benchmarks

No public human-reviewed Persian sentence-level claim/evidence or
citation-faithfulness dataset for RAG was found. The relevant resources are:

| Resource | Licence | Contents | Persian relevance | Usability for P10.2/P10.3 |
|---|---|---|---|---|
| **FarsTail** | Apache-2.0 | 10,367 NLI pairs: train 7,266 / val 1,537 / test 1,564; 3 classes; derived from multiple-choice questions | Persian native | Good for Persian NLI pretraining/checkpoint evaluation; not citation-answer claims, no source fields |
| **FarSick** | No licence file in repo (unclear) | 9,840 pairs: train 4,439 / trial 495 / test 4,906; translated/edited SICK captions; NLI + STS | Persian | Do not redistribute/train on until licence is clarified; domain mismatch |
| **ParsiNLU entailment** | CC-BY-NC-SA-4.0 | Persian NLI tasks | Persian | Reject: non-commercial |
| **PsiloQA** | CC-BY-4.0 | 70,044 rows across 14 languages incl. Persian; Wikipedia QA; machine-generated by GPT-4o and automatically annotated with GPT-4o span labels | Persian included; 100 test rows in LettuceDetect's Persian evaluation | Supplemental machine-labelled benchmark or pretraining resource with attribution; not human-reviewed citation claims |
| **PerHalluEval** | No dataset/licence found | Persian QA + summarization hallucination benchmark; 4,000 QA + 4,000 summary samples selected from PQuAD/PN-Summary; human validation described | Persian | Not publicly downloadable as of 2026-12-29 (no HF/GitHub release found); watch |
| **TUSI-Bench** | No dataset licence verified | Persian legal citation-grounded QA: 1,999 open questions + ~500 multiple-choice; LLM-as-judge evaluation | Persian legal domain | Paper points to `Marykka/TUSI-Bench` on HF, but the repo returned 401/unavailable on 2026-12-29; legal domain and no sentence claim labels |
| **RAGTruth** | Repository MIT | ~18k English RAG responses with span-level hallucination annotations | English; translations found for several languages, no Persian found | English reference/schema inspiration |
| **LLM-AggreFact** | CC-BY-ND-4.0 | English fact-checking/grounding benchmark | English only | Read-only reference; NoDerivatives limits reuse |
| **MEMERAG** | CC-BY-NC-4.0 (repo LICENSE) | Human-annotated RAG faithfulness on MIRACL questions; languages de/en/es/fr/hi | No Persian | Reject: no Persian and non-commercial |
| **MultiHal** | CC-BY-4.0 | Knowledge-graph grounded multilingual QA; German/Italian/French/Portuguese/Spanish | No Persian | Reject: no Persian |
| **Behyaab P5.6 set** | Project Apache-2.0 | 24 synthetic Persian answerability cases | Persian | Smoke/answerability only; not sentence-level gold labels |

The dataset gap is therefore real: P10.2 must create a Persian, human-reviewed
claim/evidence dataset that matches Behyaab's answer/source format. Machine
translation of English benchmarks, GPT labels or English NLI data cannot
substitute for human-reviewed Persian product-domain labels.

## 6. Recommendations for P10.2 (dataset)

Build a small, auditable, synthetic Persian dataset under a project-compatible
licence (Apache-2.0), never copying real customer data. The candidate dataset,
annotation guideline and review CLI are documented in
`docs/VERIFIED_ANSWERS_DATASET.md` (P10.2).

- **Format**: mirror `AnswerPayload`/`build_messages`: case id, split,
  domain/collection type, query, numbered sources (`external_id`, `fields`
  with searchable/returned fields only), answer status (`ok`/`i_dont_know`/
  `results_only`), answer text, and sentence-level annotations. Do not include
  restricted fields (`purchase_price` etc.).
- **Domains**: at least electronics parts shop and city business directory;
  mix in a few unrelated/empty-source cases and unanswerable questions.
- **Labels**: start with three sentence-level classes —
  `supported` (entailed by cited valid source), `contradicted` (explicitly
  conflicts with cited source), `not_entailed` (neither; includes missing
  evidence, wrong subject, unsupported addition). This gives P10.4 a direct
  "unsupported" highlight target while preserving contradiction as a severity
  signal. Include the set of valid cited source indices per sentence, and mark
  whether a sentence has no citation.
- **Challenge coverage**: negation, Persian number words vs digits, Persian
  digits and thousands separators, decimal prices, Latin part codes, swapped
  neighbours (wrong part/shelf/price), stock/availability changes, partial
  support in a multi-claim sentence, multi-sentence answers, citation to the
  wrong source, uncited supported sentences, empty/unrelated sources and
  refusal/unknown states. Use synthetic values only.
- **Human review**: write an annotation guideline, annotate independently with
  two reviewers on a meaningful subset (at least all disagreements and a
  double-annotated sample), adjudicate, and report agreement (e.g. Cohen's
  kappa) and label distribution. No LLM-only gold labels.
- **Splits**: split by case (not sentence) into fixed dev/test sets to avoid
  leakage; keep both domains represented in each.
- **Scale**: start with roughly 200–300 answer cases (~600–1,000 sentences) —
  enough for a reliable baseline comparison without blocking on annotation
  budget; expand only after P10.3 shows where errors concentrate.
- **Metrics**: sentence-level support accuracy, macro F1 over the three
  classes, unsupported recall and contradiction recall; citation validity and
  citation support precision; status/refusal accuracy; per-domain and
  per-split numbers; calibration/threshold curves if the candidate emits
  scores; latency and memory on M4 and the 2015 Intel host.

## 7. Recommendations for P10.3 (baselines and small CPU verifier)

Implementation notes and the current status are in `docs/VERIFIER.md` (the
dataset evaluation still waits for the P10.2 human review).

Evaluate all candidates on the fixed P10.2 dev split, then report test numbers
without tuning on test:

1. **P5.6 deterministic scorer** — existing baseline and always-on guardrail.
2. **Deterministic + numeric/code veto** — add explicit contradiction rules for
   numeric/code mismatch and citation validity; this is the floor any semantic
   model must beat.
3. **Embedding cosine** — sentence vs cited source with existing e5-small;
   quantifies topical-similarity ceiling.
4. **Multilingual NLI zero-shot** — `MoritzLaurer/mDeBERTa-v3-base-mnli-xnli`
   (int8 ONNX, 339 MB) as primary, with
   `MoritzLaurer/multilingual-MiniLMv2-L6-mnli-xnli` as the speed variant if
   latency on the old host is too high. Evaluate sentence against cited
   source(s); compare each cited source separately vs concatenated and
   neutral+contradiction vs entailment thresholds on dev.
5. **Persian NLI** — `parsi-ai-nlpclass/ParsBERT-nli-FarsTail-FarSick`
   (Apache-2.0, 118M), exported to ONNX and quantised in P10.3 if tooling is
   available; compare directly with the multilingual NLI baseline. Keep
   `m3hrdadfi/bert-fa-base-uncased-farstail` as a fallback Persian checkpoint.
6. **Optional research baseline** — `KRLabsOrg/lettucedect-ultrabert-380m` or
   an LLM judge only if resources/provider are explicitly available; report as
   reference, not as a runtime dependency.

Recommended implementation shape for the small verifier (P10.3, not this
task):

- **Runtime**: use `onnxruntime` + `tokenizers` directly with quantised ONNX
  artifacts staged in the existing model cache; avoid adding PyTorch or
  `transformers` as production dependencies. If direct imports are added to
  project code, declare them explicitly in `pyproject.toml` rather than
  relying on transitive `fastembed` dependencies. No silent model fallback
  (same rule as embeddings/rerankers): unknown model or load error must be
  explicit, with the old deterministic check kept as the safe non-model path.
- **Per-sentence pipeline**: split sentences (reuse `answer_eval.split_sentences`
  or a shared helper), resolve valid citations, serialise cited source fields
  the same way `answers._format_fields` does, run the pair classifier, then
  combine with deterministic numeric/code/citation guards. Handle uncited
  sentences explicitly (e.g. mark unsupported or unevaluated according to the
  P10.2 label policy) and long evidence/context with a documented window.
- **Output contract**: list of `{sentence_index, text, citations,
  verdict/score, source_verdicts}`; never mutate answer text, prices or
  sources; restrict verification input to returned/non-restricted fields.
- **Latency measurement**: report load time, per-sentence and per-answer
  latency and RSS on both reference machines. Keep the model optional/configurable
  and measure whether interactive latency is acceptable on the 2015 Intel host;
  if not, prefer the smaller MiniLMv2 or keep verification off by default.
- **No winner before data**: do not pick a model or threshold from English
  benchmarks or from this survey alone. Choose after P10.2/P10.3 numbers; the
  primary recommendation is to test multilingual mDeBERTa/MiniLM NLI and
  Persian ParsBERT NLI side by side on the human-reviewed Persian set.

Recommended default path if no further evidence changes it: P10.2
human-reviewed 3-class Persian dataset with source-cited sentences; P10.3
deterministic guardrail + int8 ONNX NLI (mDeBERTa-v3-base-mnli-xnli primary,
MiniLMv2-L6 speed variant, ParsBERT Persian-native challenger); P10.4 reuse
sentence verdicts for highlighting unsupported text.

## 8. Sources checked (2026-12-29)

- Existing project: `src/behyaab/answer_eval.py`, `src/behyaab/answers.py`,
  `benchmarks/evaluate_answers.py`, `benchmarks/data/answer_eval_cases.json`,
  `docs/GENERATION.md`, `benchmarks/README.md`, `docs/adr/0003-reference-machine.md`.
- NLI models: Hugging Face model cards/APIs for
  `MoritzLaurer/mDeBERTa-v3-base-mnli-xnli`,
  `MoritzLaurer/multilingual-MiniLMv2-L6-mnli-xnli`,
  `joeddav/xlm-roberta-large-xnli`,
  `parsi-ai-nlpclass/ParsBERT-nli-FarsTail-FarSick`,
  `m3hrdadfi/bert-fa-base-uncased-farstail`,
  `persiannlp/parsbert-base-parsinlu-entailment`.
- Factual-consistency/hallucination models:
  `lytang/MiniCheck-*` (and `github.com/Liyan06/MiniCheck`),
  `liuyanyi/AlignScore-large-hf` (`github.com/yuh-zha/AlignScore`),
  `vectara/hallucination_evaluation_model`,
  `tals/albert-xlarge-vitaminc-mnli` (`github.com/tingofurro/summac`),
  `KRLabsOrg/lettucedect-ultrabert-380m`, `KRLabsOrg/audit-small`,
  `PatronusAI/Llama-3-Patronus-Lynx-8B-Instruct`,
  `explodinggradients/ragas`, `confident-ai/deepeval`, `shmsw25/FActScore`.
- Datasets/benchmarks: `dml-qom/FarsTail` + `ParsiAI/FarsTail`,
  `ZahraGhasemi-AI/FarSick`, `s-nlp/PsiloQA` (arXiv 2510.04849),
  PerHalluEval (arXiv 2509.21104), TUSI-Bench (arXiv 2611.21823 and
  `Marykka/TUSI-Bench` unavailable 401), `amazon-science/MEMERAG`
  (arXiv 2502.17163), MultiHal (arXiv 2505.14101), RAGTruth
  (`ParticleMedia/RAGTruth`, arXiv 2401.00396), `lytang/LLM-AggreFact`.
- Additional context: Persian RAG/retrieval benchmarks and hallucination work
  found while searching (e.g. arXiv 2411.02832, 2501.04858, 2510.25621,
  2610.03482) were reviewed at abstract level; none supplied a public
  human-reviewed Persian sentence-level claim/evidence corpus.
