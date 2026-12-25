"""Quick speed and quality benchmark for CPU embedding models (P1.3).

Usage:
    python benchmarks/embedding_benchmark.py
    python benchmarks/embedding_benchmark.py --models Xenova/multilingual-e5-small
"""

from __future__ import annotations

import argparse
import json
import platform
import time
from pathlib import Path

import numpy as np

from behyaab.embeddings import FastEmbedder

ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "benchmarks" / "data" / "embedding_quick_eval.json"

DEFAULT_MODELS = [
    "Xenova/paraphrase-multilingual-MiniLM-L12-v2",
    "Xenova/multilingual-e5-small",
    "sentence-transformers/static-similarity-mrl-multilingual-v1",
]


def evaluate(model_name: str, data: dict, model_path: Path | None = None) -> dict:
    documents = data["documents"]
    queries = data["queries"]
    doc_ids = [doc["id"] for doc in documents]
    doc_index = {doc_id: i for i, doc_id in enumerate(doc_ids)}

    load_start = time.perf_counter()
    embedder = FastEmbedder(model_name=model_name, model_path=model_path)
    load_seconds = time.perf_counter() - load_start

    docs_start = time.perf_counter()
    doc_vectors = np.array(
        embedder.embed_documents([doc["text"] for doc in documents]),
        dtype=np.float32,
    )
    docs_seconds = time.perf_counter() - docs_start

    queries_start = time.perf_counter()
    query_vectors = np.array(
        [embedder.embed_query(query["query"]) for query in queries],
        dtype=np.float32,
    )
    queries_seconds = time.perf_counter() - queries_start

    scores = query_vectors @ doc_vectors.T

    reciprocal_ranks = []
    hits_at_1 = hits_at_3 = hits_at_5 = 0
    for row, query in zip(scores, queries, strict=True):
        ranking = np.argsort(-row)
        relevant = {doc_index[item] for item in query["relevant"]}
        rank = next(
            (position + 1 for position, idx in enumerate(ranking) if idx in relevant),
            len(ranking) + 1,
        )
        reciprocal_ranks.append(1.0 / rank)
        hits_at_1 += rank <= 1
        hits_at_3 += rank <= 3
        hits_at_5 += rank <= 5

    count = len(queries)
    return {
        "model": model_name,
        "dimensions": int(doc_vectors.shape[1]),
        "documents": len(documents),
        "queries": count,
        "model_load_seconds": round(load_seconds, 3),
        "docs_per_second": round(len(documents) / docs_seconds, 2),
        "ms_per_doc": round(1000 * docs_seconds / len(documents), 2),
        "ms_per_query": round(1000 * queries_seconds / count, 2),
        "recall_at_1": round(hits_at_1 / count, 4),
        "recall_at_3": round(hits_at_3 / count, 4),
        "recall_at_5": round(hits_at_5 / count, 4),
        "mrr": round(sum(reciprocal_ranks) / count, 4),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", nargs="+", default=DEFAULT_MODELS)
    parser.add_argument(
        "--models-dir",
        type=Path,
        default=None,
        help="directory containing pre-downloaded <model name>/ model folders",
    )
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    results = []
    for model_name in args.models:
        print(f"Running {model_name} ...", flush=True)
        model_path = args.models_dir / model_name if args.models_dir else None
        result = evaluate(model_name, data, model_path=model_path)
        results.append(result)
        print(
            f"  MRR={result['mrr']} R@1={result['recall_at_1']} "
            f"R@3={result['recall_at_3']} docs/s={result['docs_per_second']} "
            f"ms/query={result['ms_per_query']}",
            flush=True,
        )

    output = {
        "machine": f"{platform.system()} {platform.machine()} {platform.processor()}".strip(),
        "python": platform.python_version(),
        "results": results,
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    if args.output:
        args.output.write_text(
            json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    main()
