# Behyaab · Technical report (Phase 4 · Persian retrieval quality)

Date: 2026-12-26

This report summarizes the Phase 4 retrieval evaluation of Behyaab: the
datasets, the measured comparisons, the defaults shipped after Phase 4, and
what still has to be measured on larger hardware. All data is synthetic; no
real customer data is included. Results files are kept under
`benchmarks/results/` and every command below runs on CPU only.

## 1. Retrieval pipeline

```
query
  -> normalize_persian            Persian/Arabic letter variants, ZWNJ, digits, diacritics
  -> rewrite_query                alias dictionary + synonym groups + number expansion (P4.7)
  -> hybrid retrieval
       vector:   e5-small quantized ONNX cosine over chunks (same model id only)
       lexical:  PostgreSQL FTS words + word trigrams + exact/fuzzy part-code matching
       fusion:   weighted RRF (k = 60, vector 1x + lexical 2x by default)
  -> optional reranker            CPU cross-encoder, disabled by default (P4.6)
  -> permission filter            returned/restricted fields filtered on the server
  -> results
```

Restricted fields (for example `purchase_price`) are never indexed into
searchable text, never reach an embedding or reranker model, and are omitted
from results unless the API key has the `restricted` scope. Prices, stock and
shelf codes always come from the database.

## 2. Evaluation data and host

- `benchmarks/data/retrieval_questions.json`: 240 Persian questions with binary
  gold sets and dev/test splits (120 `parts`, 120 `business_listings`; 60 dev +
  60 test per domain).
- `benchmarks/data/retrieval_variants.json`: 1,200 surface-form variants (240
  base questions x 5 styles: formal, colloquial, Finglish, typo, ZWNJ).
- `benchmarks/data/business_listings.json`: 180 synthetic city business
  listings across 12 categories.
- `behyaab.catalogue.generate_rows()`: deterministic 21,000-part electronics
  catalogue used for the `parts` domain.

Metrics: Recall@k is macro-averaged against binary gold sets, MRR uses the
first relevant result, nDCG@10 uses binary gains, latency is per-query
`execute_search` wall time (mean/p50/p95). All measurements below were taken on
the low-end reference host (MacBook 2015, Intel Core i5-5257U, 2 cores, Linux
x86_64 container, Python 3.12.16), CPU only, with `--threads 2` where the
benchmark exposes the option. The host was shared with a desktop workload, so
absolute latency numbers are noisy; quality metrics are deterministic.

CI runs `benchmarks/retrieval_report.py --smoke` (180 listings, 12 dev
questions, deterministic hash embedder) against the pgvector test database.

## 3. Measured comparisons

### 3.1 Embedding models (P4.4)

Vector mode, 180 listings x 600 variant questions:

| Model | Dim | R@1 | R@5 | R@10 | MRR | nDCG@10 | p50 ms | Index s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `Xenova/paraphrase-multilingual-MiniLM-L12-v2` | 384 | 0.3069 | 0.5614 | 0.6333 | 0.4624 | 0.4933 | 31.6 | 9.4 |
| `Xenova/multilingual-e5-small` | 384 | 0.5600 | 0.8472 | 0.8875 | **0.7585** | **0.7863** | 35.7 | 9.2 |
| `sentence-transformers/static-similarity-mrl-multilingual-v1` | 1024 | **0.5697** | 0.8050 | 0.8628 | 0.7387 | 0.7645 | **21.4** | **1.7** |

e5-small leads on overall MRR/nDCG and on formal base questions (MRR 0.9093,
R@10 1.000) at half the vector dimensions of static MRL. Static wins only on
Finglish (MRR 0.2712 vs 0.1963). Decision: keep e5-small as the default.
Results: `benchmarks/results/embedding_models_listings_2026-12-26.json`.

### 3.2 Lexical methods and fusion weights (P4.5)

180 listings x 600 variant questions, e5-small:

| Lexical method | R@1 | R@5 | R@10 | MRR | nDCG@10 | p50 ms |
|---|---:|---:|---:|---:|---:|---:|
| `combined` (exact code x3 + code sim x2 + trigram + FTS x2) | **0.6514** | **0.7878** | **0.7983** | **0.7841** | **0.7854** | 52.6 |
| `no_code` | **0.6514** | **0.7878** | **0.7983** | **0.7841** | **0.7854** | 52.2 |
| `fts` | 0.6039 | 0.7744 | 0.7892 | 0.7444 | 0.7562 | 80.3 |
| `trigram` | 0.5614 | 0.6503 | 0.6533 | 0.6763 | 0.6522 | 83.5 |
| `code` | 0 | 0 | 0 | 0 | 0 | 57.1 |

Listings have no searchable code field, so `combined` equals `no_code` there;
part-code matching is covered by API tests. Weighted RRF:

| Weights (vector : lexical) | R@1 | R@5 | R@10 | MRR | nDCG@10 | p50 ms |
|---|---:|---:|---:|---:|---:|---:|
| vector only | 0.5600 | 0.8472 | 0.8875 | 0.7585 | 0.7863 | 31.9 |
| 2 : 1 | 0.5950 | 0.8531 | 0.8875 | 0.7845 | 0.8071 | 116.2 |
| 1 : 1 | 0.6408 | 0.8531 | 0.8875 | 0.8115 | 0.8277 | 107.9 |
| 1 : 2 | **0.6592** | **0.8539** | **0.8883** | **0.8229** | **0.8357** | 124.8 |

Vector 1x + lexical 2x is best on both dev and test splits (MRR +0.0114, nDCG
+0.0080, R@1 +0.0184 over 1:1). Decision: set this as the default in P4.8.
Results: `benchmarks/results/lexical_fusion_listings_2026-12-26.json`.

### 3.3 Query rewriting, synonym and alias dictionary (P4.7)

`src/behyaab/rewrite.py` uses `src/behyaab/data/query_dictionary.json` with 341
aliases (254 Finglish transliterations, English/loanword/colloquial/spelling
variants and conversational-frame removals) and 13 synonym groups. Aliases are
applied whole-word with boundaries that keep dotted/hyphenated part codes
intact; numbers expand after aliasing; synonyms add missing terms without
dropping the original query.

Dev split variants (300 questions, 60 per style), 180 listings, e5-small,
hybrid default of that time (1:1):

| Run | R@1 | R@5 | R@10 | MRR | nDCG@10 | p50 ms |
|---|---:|---:|---:|---:|---:|---:|
| baseline (`rewrite: false`) | 0.6533 | 0.8594 | 0.8883 | 0.8174 | 0.8334 | 101.1 |
| rewritten (`rewrite: true`) | **0.7822** | **0.9944** | **1.0000** | **0.9611** | **0.9716** | 101.2 |

278/300 queries changed. By style (MRR baseline -> rewritten): Finglish 0.1898
-> 0.9583 (R@10 0.4417 -> 1.0000), colloquial 0.9667 -> 0.9667, formal 0.9750
-> 0.9667, typo 0.9806 -> 0.9472, zwnj 0.9750 -> 0.9667. Rewriting adds
+0.1437 MRR / +0.1382 nDCG@10 overall with unchanged latency, almost entirely
by rescuing Finglish queries; already-strong styles dip 0-3 MRR points on
these 60-question samples. Decision: `rewrite` defaults to `true`. Results:
`benchmarks/results/query_rewrite_listings_dev_2026-12-26.json`.

### 3.4 Reranker: quality vs CPU latency (P4.6, blocked)

The optional cross-encoder stage is implemented (`src/behyaab/rerankers.py`,
`BAAI/bge-reranker-v2-m3-int8`, Apache-2.0 quantized ONNX) and exposed behind
`rerank: true` (default `false`). Only indexed searchable chunk text is sent to
the model. The low-end reference host could not finish a real reranker
benchmark (a 60-question x top-10 run did not complete in over 40 minutes with
host load average 60-220; probe latency was roughly 0.7-1 s/document). The task
is recorded as Blocked in `tasks/BOARD.md`; rerun
`benchmarks/compare_reranker.py` on a machine with more CPU and update this
report before changing the reranker default.

## 4. Defaults shipped after Phase 4 (P4.8)

| Setting | Default | Evidence |
|---|---|---|
| Embedding model | `Xenova/multilingual-e5-small` (384d, quantized ONNX, CPU) | P4.4 |
| Hybrid fusion | weighted RRF, `k = 60`, vector 1x + lexical 2x | P4.5 |
| Lexical method | `combined` (exact/fuzzy codes + trigram + FTS) | P4.2/P4.5 |
| Query rewriting | on (`rewrite: true`), 341 aliases + 13 synonym groups | P4.7 |
| Reranker | off (`rerank: false`), opt-in | P4.6 pending measurement |
| Field access | server-side returned/restricted filtering unchanged | P2.4 |

## 5. Reproduce

```bash
# Retrieval report (smoke, CI):
PYTHONPATH=src python benchmarks/retrieval_report.py --smoke --database-url "$BEHYAAB_TEST_DATABASE_URL"

# Embedding model comparison:
PYTHONPATH=src python benchmarks/compare_embedding_models.py \
  --mode vector --domain business_listings --variants \
  --output benchmarks/results/embedding_models_listings_2026-12-26.json

# Lexical methods and weighted RRF:
PYTHONPATH=src python benchmarks/compare_lexical_fusion.py \
  --domain business_listings --variants \
  --output benchmarks/results/lexical_fusion_listings_2026-12-26.json

# Query rewriting before/after:
PYTHONPATH=src python benchmarks/compare_query_rewrite.py \
  --domain business_listings --variants --split dev --threads 2 \
  --output benchmarks/results/query_rewrite_listings_dev_2026-12-26.json

# Reranker (run on a machine with more CPU):
PYTHONPATH=src python benchmarks/compare_reranker.py \
  --domain business_listings --limit 60 --candidates 10 --threads 2 \
  --output benchmarks/results/reranker_listings_base60_2026-12-26.json
```

Detailed command options and per-style tables live in `benchmarks/README.md`.

## 6. Limitations and next steps

- The full 21,000-part corpus comparison was not run on the low-end host for
  P4.4/P4.5/P4.7 (embedding and lexical scans are slow there). Part-code
  matching is covered by API tests, but quality numbers on parts should be
  collected on stronger hardware.
- P4.5 and P4.7 metrics were measured on the listings corpus and variant subsets
  (600 and 300 questions respectively); the test split of P4.7 and combined
  final defaults (1:2 fusion + rewriting) were not re-measured end-to-end on
  this host.
- P4.6 reranker quality/latency remains to be measured; it stays opt-in and
  disabled by default until then.
