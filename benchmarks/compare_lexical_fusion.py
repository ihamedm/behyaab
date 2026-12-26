"""Compare lexical methods and hybrid fusion weights (P4.5).

Seeds the selected corpus once, evaluates every lexical method in lexical mode,
then vector baseline and hybrid runs with weighted RRF. Writes one JSON report
with machine metadata.

Example:
    PYTHONPATH=src python benchmarks/compare_lexical_fusion.py \
        --domain business_listings --variants \
        --database-url postgresql://behyaab:behyaab@localhost:5432/behyaab_test \
        --output benchmarks/results/lexical_fusion_listings_2026-12-26.json
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg

from behyaab.embeddings import FastEmbedder
from behyaab.search import LEXICAL_METHODS

ROOT = Path(__file__).resolve().parent.parent
REPORT_PATH = ROOT / "benchmarks" / "retrieval_report.py"
DEFAULT_KS = (1, 5, 10)
DEFAULT_FUSION_WEIGHTS = [(1.0, 1.0), (2.0, 1.0), (1.0, 2.0)]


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


def run_comparison(
    *,
    database_url: str,
    domain: str,
    split: str,
    variants: bool,
    smoke: bool,
    embedding_model: str | None = None,
    model_path: str | Path | None = None,
    ks: tuple[int, ...] = DEFAULT_KS,
    fusion_weights: list[tuple[float, float]] | None = None,
) -> dict[str, Any]:
    if not database_url:
        raise RuntimeError("database URL is required")
    if fusion_weights is None:
        fusion_weights = DEFAULT_FUSION_WEIGHTS
    cases = report.load_cases(
        variants=variants, split=split, smoke=smoke, domain=domain
    )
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
    embedder = (
        report.SmokeEmbedder()
        if smoke
        else FastEmbedder(model_name=embedding_model, model_path=model_path)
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

            lexical_results = []
            for method in LEXICAL_METHODS:
                per_case = report.evaluate_cases(
                    conn=conn,
                    collections=collections,
                    cases=cases,
                    ks=ks,
                    mode="lexical",
                    embedder=None,
                    lexical_method=method,
                )
                lexical_results.append(
                    {
                        "method": method,
                        "metrics": report.summarize_groups(per_case, ks),
                    }
                )

            vector_cases = report.evaluate_cases(
                conn=conn,
                collections=collections,
                cases=cases,
                ks=ks,
                mode="vector",
                embedder=embedder,
            )
            vector_baseline = report.summarize_groups(vector_cases, ks)

            fusion_results = []
            for vector_weight, lexical_weight in fusion_weights:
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
                fusion_results.append(
                    {
                        "vector_weight": vector_weight,
                        "lexical_weight": lexical_weight,
                        "metrics": report.summarize_groups(per_case, ks),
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
        "embedding_model": embedder.model_id,
        "embedding_dimensions": embedder.dimensions,
        "k_values": list(ks),
        "index_seconds": round(index_seconds, 3),
        "dataset": {
            "parts_items": len(parts_records) if needs_parts else 0,
            "business_listings": len(listing_records) if needs_listings else 0,
            "queries": len(cases),
        },
        "lexical_methods": lexical_results,
        "baselines": {"vector": vector_baseline},
        "fusion_weights": fusion_results,
    }


def print_summary(comparison: dict[str, Any]) -> None:
    machine = comparison["machine"]
    print(
        f"machine: {machine['cpu']} ({machine['system']} {machine['machine']}), "
        f"python {machine['python']}"
    )
    print(
        f"domain={comparison['domain']} split={comparison['split']} "
        f"variants={comparison['variants']} smoke={comparison['smoke']} "
        f"queries={comparison['dataset']['queries']} "
        f"model={comparison['embedding_model']}"
    )
    for row in comparison["lexical_methods"]:
        metrics = row["metrics"]["overall"]
        latency = metrics["latency_ms"]
        print(
            f"lexical={row['method']} R@1={metrics['recall@1']:.4f} "
            f"R@5={metrics['recall@5']:.4f} R@10={metrics['recall@10']:.4f} "
            f"MRR={metrics['mrr']:.4f} nDCG@10={metrics['ndcg@10']:.4f} "
            f"p50={latency['p50']:.1f}ms"
        )
    metrics = comparison["baselines"]["vector"]["overall"]
    latency = metrics["latency_ms"]
    print(
        f"vector R@1={metrics['recall@1']:.4f} R@5={metrics['recall@5']:.4f} "
        f"R@10={metrics['recall@10']:.4f} MRR={metrics['mrr']:.4f} "
        f"nDCG@10={metrics['ndcg@10']:.4f} p50={latency['p50']:.1f}ms"
    )
    for row in comparison["fusion_weights"]:
        metrics = row["metrics"]["overall"]
        latency = metrics["latency_ms"]
        print(
            f"weights={row['vector_weight']}:{row['lexical_weight']} "
            f"R@1={metrics['recall@1']:.4f} R@5={metrics['recall@5']:.4f} "
            f"R@10={metrics['recall@10']:.4f} MRR={metrics['mrr']:.4f} "
            f"nDCG@10={metrics['ndcg@10']:.4f} p50={latency['p50']:.1f}ms"
        )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Compare lexical methods and hybrid fusion weights"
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
        help="fast run: 180 listings, 12 dev questions, hash embedder",
    )
    parser.add_argument("--embedding-model", default=None)
    parser.add_argument("--model-path", type=Path, default=None)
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
        embedding_model=args.embedding_model,
        model_path=args.model_path,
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
