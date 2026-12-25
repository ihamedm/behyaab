# ADR 0004 · Embedding model

Date: 2026-12-25
Status: accepted

## Context

Behyaab runs on CPU only and must embed Persian business listings quickly
enough to keep indexing fresh and search latency low. We need a local
multilingual embedding model with quantized ONNX weights, no per-query cloud
call, and a clear answer for which model ships as the default. P1.3 required
comparing three candidates on speed and quick Persian retrieval quality.

The benchmark ran on the primary reference host (MacBook, Apple M4, arm64,
Darwin, Python 3.12.6) with `fastembed` 0.10.0 and onnxruntime CPU. The quick
evaluation set has 30 synthetic electronics listings and 20 Persian queries.
It is an early signal for model selection, not the Phase 4 gold set.

## Candidates and measured results

All three models use quantized int8 ONNX weights, 30 documents and 20 queries.
Command:

```bash
python benchmarks/embedding_benchmark.py \
  --models-dir <dir> \
  --output benchmarks/results/embedding_quick_eval_2026-12-25.json
```

| Model | Dim | ONNX weights | Load (s) | Docs/s | ms/doc | ms/query | R@1 | R@3 | R@5 | MRR |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `Xenova/multilingual-e5-small` | 384 | 118.3 MB | 0.213 | 811.75 | 1.23 | 1.33 | 0.65 | 0.90 | 0.90 | **0.7688** |
| `sentence-transformers/static-similarity-mrl-multilingual-v1` | 1024 | 108.4 MB | 0.063 | 8141.20 | 0.12 | 0.13 | 0.55 | 0.80 | 0.90 | 0.6997 |
| `Xenova/paraphrase-multilingual-MiniLM-L12-v2` | 384 | 118.3 MB | 0.351 | 879.96 | 1.14 | 1.14 | 0.35 | 0.50 | 0.65 | 0.4786 |

Full numbers are in `benchmarks/results/embedding_quick_eval_2026-12-25.json`.
Each model directory also includes a ~17 MB tokenizer for MiniLM/E5; static
uses a 2.5 MB tokenizer.

## Decision

Use **`Xenova/multilingual-e5-small`** (quantized `onnx/model_quantized.onnx`)
as the default embedding model.

- Best quick Persian retrieval quality by a wide margin (MRR 0.769, R@3 0.90).
- Keeps 384-dimensional vectors (the static model needs 1024, quadrupling vector
  storage and index memory).
- Comfortably fast on CPU (~1.3 ms/query, ~812 docs/s on M4) and only ~0.2 s to
  load; the static model is faster but its quality is lower.
- E5 requires distinct query/passage prefixes (`query: ` / `passage: `), which
  `FastEmbedder` applies in `embed_query` and `embed_documents`.

The static model stays in the registry for benchmark comparison only: its
Hugging Face repo puts the tokenizer under `0_StaticEmbedding/` with no root
tokenizer config, so it requires a locally staged `model_path` and is not a
drop-in fastembed download.

## Consequences

- `settings.embedding_model` defaults to `Xenova/multilingual-e5-small`; the
  model is cached under `~/.cache/behyaab/embeddings` (Docker volume
  `model_cache`).
- First startup downloads ~118 MB quantized weights plus tokenizer from
  Hugging Face. Offline deployments can pre-populate the cache or mount a
  staged model directory.
- Every stored vector carries its model id; vectors from different models are
  never compared. Changing the default model requires re-indexing.
- The quick set is small; re-run the comparison on the Phase 4 gold question
  set before changing defaults.
