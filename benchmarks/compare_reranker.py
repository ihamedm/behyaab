"""Compare reranker quality against CPU latency (P4.6).

Seeds the selected corpus once, runs the hybrid baseline without reranking and
then the same hybrid retrieval with the optional cross-encoder reranker over
different candidate depths. Reports Recall@k, MRR, nDCG@10 plus total, search
and rerank-stage latency, and writes one JSON report with machine metadata.

Example:
    PYTHONPATH=src python benchmarks/compare_reranker.py \
        --domain business_listings \
        --database-url postgresql://behyaab:behyaab@localhost:5432/behyaab_test \
        --candidates 10,20 \
        --output benchmarks/results/reranker_listings_2026-12-26.json
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import statistics
import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg

from behyaab.embeddings import FastEmbedder
from behyaab.normalize import normalize_persian
from behyaab.rerankers import FastEmbedReranker
from behyaab.search import SearchRequest, execute_search

ROOT = Path(__file__).resolve().parent.parent
REPORT_PATH = ROOT / "benchmarks" / "retrieval_report.py"
DEFAULT_KS = (1, 5, 10)
DEFAULT_CANDIDATES = (10, 20)
DEFAULT_BASELINE_WEIGHTS = ((1.0, 1.0), (1.0, 2.0))
DEFAULT_RERANK_WEIGHTS = (1.0, 2.0)


def load_report_module():
    spec = importlib.util.spec_from_file_location("retrieval_report", REPORT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


report = load_report_module()


def cpu_label() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def machine_info() -> dict[str, str]:
    return {
        "system": platform.system(),
        "machine": platform.machine(),
        "processor": platform.processor() or "unknown",
        "cpu": cpu_label(),
        "python": platform.python_version(),
    }


class SmokeReranker:
    """Deterministic character-trigram overlap reranker used by smoke mode."""

    model_id = "benchmark/smoke-overlap-reranker"

    @staticmethod
    def _grams(text: str) -> set[str]:
        normalized = normalize_persian(text).lower()
        grams: set[str] = set()
        for token in normalized.split():
            for index in range(max(1, len(token) - 2)):
                grams.add(token[index : index + 3])
        return grams

    def rerank(self, query: str, documents: Sequence[str]) -> list[float]:
        query_grams = self._grams(query)
        if not query_grams:
            return [0.0 for _ in documents]
        return [
            len(query_grams & self._grams(document)) / len(query_grams)
            for document in documents
        ]


class TimedReranker:
    """Measure the time spent inside each rerank() call."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.model_id = inner.model_id
        self.last_ms = 0.0
        self.calls = 0
        self.documents = 0

    def rerank(self, query: str, documents: Sequence[str]) -> list[float]:
        started = time.perf_counter()
        scores = self.inner.rerank(query, documents)
        self.last_ms = (time.perf_counter() - started) * 1000.0
        self.calls += 1
        self.documents += len(documents)
        return scores


def latency_summary(per_case: list[dict[str, Any]], key: str) -> dict[str, float]:
    values = [item[key] for item in per_case]
    if not values:
        return {"mean": 0.0, "p50": 0.0, "p95": 0.0}
    return {
        "mean": round(statistics.fmean(values), 3),
        "p50": round(statistics.median(values), 3),
        "p95": round(report.percentile(values, 0.95), 3),
    }


def evaluate_reranked_cases(
    *,
    conn: psycopg.Connection,
    collections: dict[str, str],
    cases: list[dict[str, Any]],
    ks: tuple[int, ...],
    embedder: Any,
    reranker: TimedReranker,
    vector_weight: float,
    lexical_weight: float,
    rerank_candidates: int,
) -> list[dict[str, Any]]:
    get_embedder = lambda: embedder
    per_case: list[dict[str, Any]] = []
    k_max = max(ks)
    for case in cases:
        reranker.last_ms = 0.0
        started = time.perf_counter()
        results = execute_search(
            conn,
            uuid.UUID(collections[case["domain"]]),
            SearchRequest(query=case["query"], limit=k_max, mode="hybrid", rerank=True),
            get_embedder,
            allow_restricted=False,
            vector_weight=vector_weight,
            lexical_weight=lexical_weight,
            reranker=reranker,
            rerank_candidates=rerank_candidates,
        )
        total_ms = (time.perf_counter() - started) * 1000.0
        rerank_ms = reranker.last_ms
        retrieved = [result.external_id for result in results]
        per_case.append(
            {
                **case,
                "recall": {
                    k: report.recall_at_k(retrieved, case["gold"], k) for k in ks
                },
                "mrr": report.mrr(retrieved, case["gold"]),
                "ndcg": report.ndcg_at_k(retrieved, case["gold"], k_max),
                "latency_ms": total_ms,
                "rerank_latency_ms": rerank_ms,
                "search_latency_ms": max(0.0, total_ms - rerank_ms),
            }
        )
    return per_case


def select_cases(
    cases: list[dict[str, Any]],
    *,
    style: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Filter by style and take a deterministic stratified subset.

    Round-robin over (domain, split, style) groups keeps dev/test and surface
    styles balanced, then the original question order is restored.
    """
    if style is not None:
        cases = [case for case in cases if case["style"] == style]
    if limit is None or limit >= len(cases):
        if limit is not None and limit < 1:
            raise ValueError("limit must be positive")
        return cases
    if limit < 1:
        raise ValueError("limit must be positive")
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for case in cases:
        key = (case["domain"], case["split"], case["style"])
        groups.setdefault(key, []).append(case)
    selected: list[dict[str, Any]] = []
    positions = dict.fromkeys(groups, 0)
    keys = sorted(groups)
    while len(selected) < limit:
        added = False
        for key in keys:
            if len(selected) >= limit:
                break
            if positions[key] < len(groups[key]):
                selected.append(groups[key][positions[key]])
                positions[key] += 1
                added = True
        if not added:
            break
    order = {id(case): index for index, case in enumerate(cases)}
    return sorted(selected, key=lambda case: order[id(case)])


def run_comparison(
    *,
    database_url: str,
    domain: str,
    split: str,
    variants: bool,
    smoke: bool,
    candidates: tuple[int, ...] = DEFAULT_CANDIDATES,
    embedding_model: str | None = None,
    model_path: str | Path | None = None,
    reranker_model: str | None = None,
    reranker_cache_dir: str | Path | None = None,
    threads: int | None = None,
    style: str | None = None,
    limit: int | None = None,
    ks: tuple[int, ...] = DEFAULT_KS,
    baseline_weights: tuple[tuple[float, float], ...] = DEFAULT_BASELINE_WEIGHTS,
    rerank_weights: tuple[float, float] = DEFAULT_RERANK_WEIGHTS,
) -> dict[str, Any]:
    if not database_url:
        raise RuntimeError("database URL is required")
    if not candidates or any(depth < 1 for depth in candidates):
        raise ValueError("candidates must be positive integers")
    cases = report.load_cases(
        variants=variants, split=split, smoke=smoke, domain=domain
    )
    cases = select_cases(cases, style=style, limit=limit)
    if not cases:
        raise RuntimeError("no questions selected")
    needs_parts = not smoke and any(case["domain"] == "parts" for case in cases)
    needs_listings = smoke or any(
        case["domain"] == "business_listings" for case in cases
    )
    parts_records, parts_specs = (
        report._load_parts_records() if needs_parts else ([], [])
    )
    listing_records, listing_specs = (
        report._load_listing_records() if needs_listings else ([], [])
    )
    if smoke:
        embedder: Any = report.SmokeEmbedder()
        reranker: Any = SmokeReranker()
    else:
        embedder = FastEmbedder(
            model_name=embedding_model, model_path=model_path, threads=threads
        )
        reranker = FastEmbedReranker(
            model_name=reranker_model, cache_dir=reranker_cache_dir, threads=threads
        )

    index_start = time.perf_counter()
    collections: dict[str, str] = {}
    workspace_ids: list[uuid.UUID] = []
    with psycopg.connect(database_url, autocommit=True) as conn:
        report.apply_migrations(conn)
        try:
            if needs_listings:
                collection_id, workspace_id = report.seed_collection(
                    conn, listing_records, listing_specs, embedder
                )
                collections["business_listings"] = collection_id
                workspace_ids.append(workspace_id)
            if needs_parts:
                collection_id, workspace_id = report.seed_collection(
                    conn, parts_records, parts_specs, embedder
                )
                collections["parts"] = collection_id
                workspace_ids.append(workspace_id)
            index_seconds = time.perf_counter() - index_start
            print(
                f"seeded {len(cases)} questions in {index_seconds:.1f}s",
                flush=True,
            )

            baseline_results = []
            for vector_weight, lexical_weight in baseline_weights:
                per_case = report.evaluate_cases(
                    conn=conn,
                    collections=collections,
                    cases=cases,
                    ks=ks,
                    mode="hybrid",
                    embedder=embedder,
                    vector_weight=vector_weight,
                    lexical_weight=lexical_weight,
                )
                print(
                    f"baseline hybrid_{vector_weight:g}:{lexical_weight:g} done",
                    flush=True,
                )
                baseline_results.append(
                    {
                        "name": f"hybrid_{vector_weight:g}:{lexical_weight:g}",
                        "vector_weight": vector_weight,
                        "lexical_weight": lexical_weight,
                        "metrics": report.summarize_groups(per_case, ks),
                    }
                )

            rerank_results = []
            vector_weight, lexical_weight = rerank_weights
            for depth in candidates:
                print(f"rerank top {depth} start", flush=True)
                timed = TimedReranker(reranker)
                per_case = evaluate_reranked_cases(
                    conn=conn,
                    collections=collections,
                    cases=cases,
                    ks=ks,
                    embedder=embedder,
                    reranker=timed,
                    vector_weight=vector_weight,
                    lexical_weight=lexical_weight,
                    rerank_candidates=depth,
                )
                print(f"rerank top {depth} done", flush=True)
                rerank_results.append(
                    {
                        "vector_weight": vector_weight,
                        "lexical_weight": lexical_weight,
                        "candidates": depth,
                        "metrics": report.summarize_groups(per_case, ks),
                        "rerank_latency_ms": latency_summary(
                            per_case, "rerank_latency_ms"
                        ),
                        "search_latency_ms": latency_summary(
                            per_case, "search_latency_ms"
                        ),
                        "rerank_calls": timed.calls,
                        "reranked_documents": timed.documents,
                    }
                )
        finally:
            for workspace_id in workspace_ids:
                conn.execute("DELETE FROM workspaces WHERE id = %s", (workspace_id,))

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "machine": machine_info(),
        "split": split,
        "domain": domain,
        "variants": variants,
        "smoke": smoke,
        "style": style,
        "limit": limit,
        "embedding_model": embedder.model_id,
        "embedding_dimensions": embedder.dimensions,
        "reranker_model": reranker.model_id,
        "onnx_threads": threads,
        "k_values": list(ks),
        "index_seconds": round(index_seconds, 3),
        "dataset": {
            "parts_items": len(parts_records) if needs_parts else 0,
            "business_listings": len(listing_records) if needs_listings else 0,
            "queries": len(cases),
        },
        "baselines": baseline_results,
        "reranked": rerank_results,
    }


def _format_metrics(metrics: dict[str, Any]) -> str:
    latency = metrics["latency_ms"]
    return (
        f"R@1={metrics['recall@1']:.4f} R@5={metrics['recall@5']:.4f} "
        f"R@10={metrics['recall@10']:.4f} MRR={metrics['mrr']:.4f} "
        f"nDCG@10={metrics['ndcg@10']:.4f} p50={latency['p50']:.1f}ms "
        f"p95={latency['p95']:.1f}ms"
    )


def print_summary(comparison: dict[str, Any]) -> None:
    machine = comparison["machine"]
    print(
        f"machine: {machine['cpu']} ({machine['system']} {machine['machine']}), "
        f"python {machine['python']}"
    )
    print(
        f"domain={comparison['domain']} split={comparison['split']} "
        f"variants={comparison['variants']} style={comparison['style']} "
        f"limit={comparison['limit']} smoke={comparison['smoke']} "
        f"queries={comparison['dataset']['queries']} "
        f"embedding={comparison['embedding_model']} "
        f"reranker={comparison['reranker_model']}"
    )
    for row in comparison["baselines"]:
        print(f"{row['name']} {_format_metrics(row['metrics']['overall'])}")
    for row in comparison["reranked"]:
        rerank_latency = row["rerank_latency_ms"]
        print(
            f"rerank top {row['candidates']} "
            f"{_format_metrics(row['metrics']['overall'])} "
            f"rerank_p50={rerank_latency['p50']:.1f}ms "
            f"rerank_mean={rerank_latency['mean']:.1f}ms"
        )


def parse_candidates(value: str) -> tuple[int, ...]:
    try:
        depths = tuple(int(part.strip()) for part in value.split(",") if part.strip())
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "candidates must be comma-separated integers"
        ) from exc
    if not depths or any(depth < 1 for depth in depths):
        raise argparse.ArgumentTypeError("candidates must be positive integers")
    return depths


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Compare reranker quality against CPU latency"
    )
    parser.add_argument(
        "--database-url",
        default=os.environ.get("BEHYAAB_DATABASE_URL")
        or os.environ.get("BEHYAAB_TEST_DATABASE_URL", ""),
    )
    parser.add_argument(
        "--domain",
        choices=("all", "parts", "business_listings"),
        default="all",
    )
    parser.add_argument("--split", choices=("all", "dev", "test"), default="all")
    parser.add_argument(
        "--variants", action="store_true", help="evaluate surface-form variants"
    )
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="fast run: 180 listings, 12 dev questions, hash embedder and smoke reranker",
    )
    parser.add_argument("--embedding-model", default=None)
    parser.add_argument("--model-path", type=Path, default=None)
    parser.add_argument("--reranker-model", default=None)
    parser.add_argument("--reranker-cache-dir", type=Path, default=None)
    parser.add_argument(
        "--threads",
        type=int,
        default=None,
        help="ONNX runtime threads for embedder and reranker (default: runtime auto)",
    )
    parser.add_argument(
        "--candidates",
        type=parse_candidates,
        default=DEFAULT_CANDIDATES,
        help="comma-separated rerank candidate depths (default 10,20)",
    )
    parser.add_argument(
        "--style",
        choices=("base", "formal", "colloquial", "finglish", "typo", "zwnj"),
        default=None,
        help="only evaluate variants of this surface style",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="deterministic stratified subset size across domain/split/style",
    )
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("--database-url or BEHYAAB_DATABASE_URL is required")

    comparison = run_comparison(
        database_url=args.database_url,
        domain=args.domain,
        split=args.split,
        variants=args.variants,
        smoke=args.smoke,
        candidates=args.candidates,
        embedding_model=args.embedding_model,
        model_path=args.model_path,
        reranker_model=args.reranker_model,
        reranker_cache_dir=args.reranker_cache_dir,
        threads=args.threads,
        style=args.style,
        limit=args.limit,
    )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(comparison, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    print_summary(comparison)
    if args.output:
        print(f"report: {args.output}")


if __name__ == "__main__":
    main()
