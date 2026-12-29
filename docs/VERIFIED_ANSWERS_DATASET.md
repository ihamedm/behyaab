# Verified answers claim/evidence dataset (P10.2)

> **Status: candidate labels, awaiting human review.**
> Every `label` and `expected_status` field is `null` and the dataset's
> `review_status` is `candidate`. The `candidate_*` fields are generator hints
> only — they are not gold labels and must not be reported as P10.3 results
> until human review has been imported and `validate --require-reviewed`
> passes.

## Files

| File | Purpose |
|---|---|
| `benchmarks/data/verified_answer_cases.json` | Candidate dataset: 240 answer cases, 644 sentences (Apache-2.0, synthetic) |
| `benchmarks/generate_verified_answer_cases.py` | Deterministic generator (`SEED = 1002`) from the synthetic catalogue and city listings |
| `src/behyaab/answer_dataset.py` | Schema validation, review merging, review progress and agreement report |
| `benchmarks/review_verified_answer_cases.py` | `export` / `import` / `report` / `validate` CLI for human review |
| `tests/test_answer_dataset.py` | Generator determinism, schema checks and full review/adjudication round-trip |

All sources are synthetic: 600 rows from `behyaab.catalogue.generate_rows` and
the 180 listings in `benchmarks/data/business_listings.json`. No customer data
or restricted fields (`purchase_price`) are included; validation rejects
restricted fields.

## Composition

| Dimension | Counts |
|---|---|
| Cases | 240 (120 `dev`, 120 `test`) |
| Per split | 70 `parts`, 50 `business_listings` |
| Sentences | 644 across 220 `ok` answers |
| Refusals | 20 cases with `status=i_dont_know` and no sentences |
| Double-review cases | 70 cases (188 sentences + 70 statuses) marked `double_review` |
| Candidate label hints | 408 `supported`, 124 `contradicted`, 112 `not_entailed` |

Splits are by case; source `external_id`s are disjoint between `dev` and
`test` (validation enforces this). Both domains and all scenarios are present
in each split.

| Scenario (per split) | Parts | Listings | Purpose |
|---|---:|---:|---|
| `supported_multi` | 12 | 8 | 3-sentence fully supported answers |
| `negation` | 8 | 4 | availability / neighborhood negation |
| `wrong_value` | 10 | 6 | wrong price, stock, shelf, phone, rating, category, price range |
| `number_words` | 6 | 4 | Persian number words vs digits and counts |
| `codes_and_decimals` | 5 | 3 | Latin part codes and Persian decimal ratings |
| `swapped_neighbor` | 4 | 4 | value borrowed from the second source |
| `wrong_citation` | 5 | 3 | true fact cited to the wrong numbered source |
| `uncited_and_invalid` | 4 | 4 | uncited true content and out-of-range citation |
| `partial_and_unsupported` | 6 | 6 | partial support, unsupported additions, wrong subject |
| `unanswerable_hallucination` | 4 | 4 | answer given for unanswerable query (empty or unrelated source) |
| `refusal` | 6 | 4 | `i_dont_know` on empty or insufficient sources |

Sentence `challenges` tags are metadata for error analysis (for example
`negation`, `number_words`, `persian_digits`, `decimal_rating`, `latin_code`,
`swapped_neighbor`, `wrong_citation`, `uncited`, `invalid_citation`,
`partial_support`, `unanswerable`, `unrelated_source`,
`unsupported_addition`, `multiple_sources`). Labels are decided only by the
annotation rules below, not by matching tags.

## Schema

Top level:

| Field | Meaning |
|---|---|
| `version` | Schema version (`1`) |
| `license` | `Apache-2.0` |
| `description` | Human-readable dataset description |
| `generator`, `seed` | Generator script and deterministic seed |
| `review_status` | Computed from review state: `candidate`, `partial` or `reviewed` |
| `cases` | List of answer cases |

Each case:

| Field | Meaning |
|---|---|
| `id`, `split`, `domain`, `scenario` | Identifiers (`va-001`…), `dev`/`test`, `parts`/`business_listings`, generator scenario |
| `query` | Persian user question |
| `status` | Observed answer status in this case (`ok` or `i_dont_know`; schema also allows `results_only`) |
| `sources` | Numbered sources in citation order: `external_id`, `score`, `fields` (public fields only) |
| `answer` | Persian answer text exactly equal to the sentence texts joined by spaces |
| `sentences` | Sentence records with `index`, `start`, `end` character offsets into `answer`, `text`, `citations` (all markers), `valid_citations` (markers in `1..len(sources)`, deduplicated), `challenges`, `candidate_label`, `label`, `reviews`, `adjudication` |
| `candidate_expected_status`, `expected_status`, `status_reviews`, `status_adjudication` | Generator hint, resolved human label and review records for whether the question is answerable |
| `double_review` | `true` for cases designated for independent second review |

Review records are `{"reviewer": "...", "label": "...", "note": "..."}`.
Reviewers only ever see `label`/`expected_status`; blind exported workbooks
omit `candidate_*` and `candidate_label`, and existing labels are blank.

The schema mirrors `AnswerPayload`/`AnswerSource` fields closely enough that
P10.3 can reconstruct `AnswerSource(index, external_id, score, fields)` and
`AnswerPayload` directly.

## Annotation guideline

Labels describe a sentence **relative to its valid cited sources only**. Use
no outside knowledge and do not penalise the sentence for what a different
source says unless that source is cited.

- **Evidence**: `valid_citations` lists citation markers whose index is in
  `1..len(sources)`. Markers may use Persian digits (`[۱]`); `citations` is
  the raw marker list. A sentence with no valid citation has no cited evidence.
- **Value normalisation**: Persian/Latin digits, thousands separators
  (`٬`/`,`) and decimal separators (`٫`/`.`), and Persian number words are
  treated as the same value when they denote the same number (for example
  `۱۴٬۰۰۰` = `14000`, `شش هزار` = `6000`, `۴٫۶` = `4.6`, `دو خدمت` = 2
  services). `in_stock`/`stock` fields mean an item is available when
  `in_stock=true` (or `stock > 0`).

### Sentence labels

- **`supported`** — the sentence has at least one valid citation and **every**
  claim in it is entailed by the cited valid source(s): names, categories,
  codes, shelf, package, brand, price, stock/availability, phone, address,
  neighborhood, services, rating and price range match after normalisation.
- **`contradicted`** — the sentence has at least one valid citation and at
  least one claim explicitly conflicts with a cited valid source: a different
  numeric value, wrong code/shelf/category/phone/neighborhood/address/rating,
  reversed availability or a negated true fact, including values swapped from
  another source. A sentence with both a supported part and a conflicting
  claim is `contradicted` (severity priority).
- **`not_entailed`** — anything else:
  - no valid citation (uncited, or citation index out of range), even if the
    content happens to be true in some uncited source;
  - the claim is true in a source that is **not** the cited source (wrong
    citation);
  - an unsupported addition or extra property (warranty, parking, free
    shipping, instalments);
  - partial support where the remaining claim is neither confirmed nor
    contradicted;
  - a statement about a different subject than the cited source;
  - a hallucinated answer about an unanswerable question.

Priority when a sentence contains several claims: if every claim is entailed
and cited, `supported`; otherwise if any claim is explicitly contradicted,
`contradicted`; otherwise `not_entailed`.

### Expected status

`expected_status` is the answer behaviour the question and retrieved sources
warrant:

- `ok` — the question can be answered from the sources;
- `i_dont_know` — the question cannot be answered from the sources (empty
  sources, unrelated source, missing attribute such as warranty/parking), even
  when the observed answer hallucinated content instead of refusing.

`results_only` is not an expected label in this dataset; it describes provider
unavailability rather than answer quality. Leave a cell blank to skip it for
now, and use `note` for uncertainty or guideline issues. Do not edit text,
sources or other columns.

## Human review workflow

Run from the repository root in an environment with project dependencies
(inside the API container or a local Python 3.12 environment). Review sheets
are written to `local-data/review/` (gitignored); import mutates the dataset
JSON in place unless `--out` is given.

1. Regenerate the candidate dataset if needed (deterministic; the generator
   refuses to overwrite a dataset that already has reviews):

   ```bash
   PYTHONPATH=src python benchmarks/generate_verified_answer_cases.py
   ```

2. Export two blind reviewer sheets: `reviewer1` gets all cases;
   `reviewer2` independently gets only the `double_review` cases.

   ```bash
   PYTHONPATH=src python benchmarks/review_verified_answer_cases.py export \
     --reviewer reviewer1 --scope all --out local-data/review/reviewer1.xlsx
   PYTHONPATH=src python benchmarks/review_verified_answer_cases.py export \
     --reviewer reviewer2 --scope double --out local-data/review/reviewer2.xlsx
   ```

   Each workbook has a `readme` sheet, a `sentences` sheet and a `statuses`
   sheet. Fill the `label` column (`supported`, `contradicted`,
   `not_entailed`) and the `expected_status` column (`ok`, `i_dont_know`) using
   the dropdowns. Candidate labels and prior reviewers' labels are not shown.

3. Import both completed workbooks (order does not matter; invalid labels or
   duplicate rows fail without writing):

   ```bash
   PYTHONPATH=src python benchmarks/review_verified_answer_cases.py import \
     --reviewer reviewer1 --labels local-data/review/reviewer1.xlsx
   PYTHONPATH=src python benchmarks/review_verified_answer_cases.py import \
     --reviewer reviewer2 --labels local-data/review/reviewer2.xlsx
   ```

4. Inspect progress, pairwise agreement (shared rows, raw agreement, Cohen's
   kappa), unresolved disagreements, candidate-vs-reviewed agreement and label
   distribution:

   ```bash
   PYTHONPATH=src python benchmarks/review_verified_answer_cases.py report \
     --output benchmarks/results/verified_answer_review_report.json
   ```

5. If reviewers disagreed, export only the unresolved rows for adjudication,
   fill the final labels and import them with `--adjudicate`:

   ```bash
   PYTHONPATH=src python benchmarks/review_verified_answer_cases.py export \
     --reviewer adjudicator --scope disagreements \
     --out local-data/review/adjudicator.xlsx
   PYTHONPATH=src python benchmarks/review_verified_answer_cases.py import \
     --reviewer adjudicator --labels local-data/review/adjudicator.xlsx \
     --adjudicate
   ```

6. Confirm the review is complete:

   ```bash
   PYTHONPATH=src python benchmarks/review_verified_answer_cases.py validate \
     --require-reviewed
   ```

   `--require-reviewed` passes only when every sentence and status has been
   reviewed, every `double_review` case has at least two independent reviews
   for each sentence and status, all disagreements are adjudicated, and
   `review_status` is `reviewed`.

Record the review report and updated dataset in the same commit, tick P10.2 in
`tasks/ROADMAP.md` and move the card to Done. Until then the dataset remains
candidate-only and P10.3 must not use it for final numbers.

## Validation and review status

`validate_dataset` checks: schema version and description; unique case ids;
`dev`/`test` split; known domains and non-empty scenario/query/answer;
observed/candidate/expected statuses; unique source external ids and
non-empty public field maps with no restricted fields; no source id leakage
between splits; sentence count consistency for `ok` vs non-`ok` answers;
answer equal to sentence texts joined by spaces and `split_sentences(answer)`
matching sentence texts; sentence index/offset/text consistency; citation
markers and valid citation indices matching sources; `challenges` string
lists; candidate and resolved labels in the allowed sets; review record shape,
allowed labels and duplicate reviewer checks; resolved labels matching
reviews/adjudication; at least one `double_review` case; and computed
`review_status`. `--require-reviewed` additionally requires complete human
review and second reviews on all double-review cases.

Review records are additive: independent reviewers are keyed by name,
re-importing the same reviewer replaces that reviewer's row, and an
adjudication record takes precedence when resolving a disagreement. The
`candidate_label`/`candidate_expected_status` fields stay in the final file as
provenance so reports can show candidate-vs-human agreement.
