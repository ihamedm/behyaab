# Case study: city business directory

Live demo: `/directory` (Persian RTL by default, `?lang=en` for English; also
linked from `/demo`).

## Problem

A city directory must let residents describe a need the way they speak
(«دنبال جایی برای ناهار سنتی در مرکز شهر هستم», «تعمیر لباسشویی نزدیک شهرک
غرب») and find a matching business even when the business description uses
different wording. Results should be filterable by neighborhood and category,
readable on mobile, and optionally summarized in one or two sentences with
citation links back to the listed businesses. Business data is synthetic in
this demo (180 listings across 12 categories and 8 neighborhoods), and the
system must run on CPU only.

## Solution

**Corpus and evaluation set.** `benchmarks/generate_question_set.py`
deterministically generates the 180 business listings and a 240-question gold
set (120 directory + 120 parts, dev/test split) plus 1,200 surface-form
variants (formal, colloquial, Finglish, typo, ZWNJ). The same generator writes
the packaged `business_listings.json`; `python -m behyaab.directory seed`
idempotently indexes the 180 listings into the `demo-directory` workspace /
`business-directory` collection (name, category, neighborhood, services,
description, address, phone, rating, price_range).

**Retrieval.** The public `/directory` page runs the shared hybrid search
(`execute_search`, `allow_restricted=False`) with the Phase 4 defaults:
e5-small embeddings, Persian normalization and query rewriting, lexical
FTS/trigram, weighted RRF vector 1× + lexical 2×. Area and category filters
are exact-match on filterable fields; an empty query browses businesses sorted
by rating. Query rewriting bridges Finglish and colloquial formulations to the
Persian corpus.

**Cited recommendation.** When a query is present, the page can show a short
two-sentence recommendation above the results (P8.2). It builds numbered
sources from the top five search results, checks the workspace spend limits,
calls the same cloud → local → results-only fallback chain as `/answer`, and
accepts the answer only when it is `ok` and cites at least one valid source.
Citation markers `[n]` link to anchored, numbered result cards. Refusals,
uncited answers, results-only fallbacks, empty results and missing providers
hide the block, so the directory stays useful without a model.

**Delivery surfaces.** The same collection can be searched with the API,
the embeddable search/chat widget (`/widget.js`), and the dashboard
playground. The dashboard also provides collection import, crawler (for a
website source), model provider configuration with encrypted keys, and a
bilingual analytics view (top/zero-result queries, clicks, ratings, latency,
cost, fallback rate, index freshness).

## Results and evidence

- **Embedding comparison (P4.4):** vector mode, 180 listings × 600 variant
  questions — e5-small MRR 0.7585 / nDCG@10 0.7863 / R@10 0.8875; static MRL
  1024d MRR 0.7387 / nDCG 0.7645 / p50 21.4 ms; MiniLM MRR 0.4624. e5-small was
  kept as the default for Persian quality at 384 dimensions.
- **Lexical methods and fusion (P4.5):** lexical `combined` MRR 0.7841 vs
  `fts` 0.7444 vs `trigram` 0.6763; weighted RRF vector 1× + lexical 2×
  reached MRR 0.8229 / nDCG@10 0.8357 / R@10 0.8883 on 600 variants, better on
  both dev and test splits than 1:1 and 2:1. These became the v1.0 defaults.
- **Query rewriting (P4.7):** 300 dev variant questions (60 per style),
  e5-small, hybrid 1:1 at measurement time — baseline R@1 0.6533 / R@5 0.8594
  / R@10 0.8883 / MRR 0.8174 / nDCG@10 0.8334 vs rewritten R@1 0.7822 / R@5
  0.9944 / R@10 1.0000 / MRR 0.9611 / nDCG@10 0.9716. Finglish improved from
  MRR 0.1898 / R@10 0.4417 to MRR 0.9583 / R@10 1.0000; formal, typo and ZWNJ
  styles moved within 0–3 MRR points.
- **Answer faithfulness and refusal (P5.6):** 24 synthetic Persian cases (12
  answerable, 12 unanswerable) scored offline with the deterministic scripted
  provider: 24/24 status accuracy, faithfulness 1.0, citation coverage and
  validity 1.0, false-refusal rate 0.0, refusal rate 1.0.
- **Live demo checks (P8.1/P8.2):** 180 listings seeded (180 chunks/vectors);
  Persian need query «دنبال جایی برای ناهار سنتی در مرکز شهر هستم» with
  neighborhood «مرکز شهر» returned «باغ بهار مرکزی» first; English category +
  neighborhood filters returned 2 results; with a temporary local scripted
  provider the recommendation cited [1] and linked to the first numbered card;
  without a configured provider the page showed results-only (no uncited
  recommendation). Layout checked at 1280 px with no horizontal overflow and no
  console errors.
- **Load test (P8.4):** 200 sequential hybrid search requests at concurrency
  10 against the live directory collection on the low-end host: 200/200 HTTP
  200, 6.25 rps, p50 1558.57 ms, p95 2148.13 ms
  (`benchmarks/results/load_test_directory_2026-12-27.json`).
- **Answer evaluation smoke (P5.6):** 24/24 cases with the scripted provider;
  no real cloud/local model call was made in the low-resource environment.

## Lessons and limitations

- Grounding the recommendation only in numbered search results and hiding it
  when uncited keeps the directory trustworthy; the fallback chain means a
  provider outage does not break search.
- Query rewriting is the highest-leverage retrieval improvement for the
  directory: colloquial and Finglish needs dominate the long tail.
- The recommendation block needs a configured provider. In the local demo the
  workspace provider may be unavailable or return an error (for example a
  provider-side model permission error), in which case the page stays in
  results-only mode by design.
- The reranker is implemented but left off by default until its CPU quality vs
  latency benchmark can be run on a stronger machine (P4.6); the local LLM
  benchmark is similarly blocked (P5.2). The full 21,000-part corpus was not
  benchmarked on this host.
- Analytics in the demo workspace contain synthetic verification events and
  usage rows; they are visible on `/dashboard/analytics` for illustration.
