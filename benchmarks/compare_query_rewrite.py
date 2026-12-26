"""Compare retrieval with and without query rewriting (P4.7).

Seeds the selected corpus once and runs the same hybrid search twice: the
pre-P4.7 baseline (normalization + number expansion) and the rewritten query
(alias/synonym dictionary). Writes one JSON report with machine metadata and
per-style rewrite statistics.

Example:
    PYTHONPATH=src python benchmarks/compare_query_rewrite.py \
        --domain business_listings --variants \
        --database-url postgresql://behyaab:behyaab@localhost:5432/behyaab_test \
        --threads 2 \
        --output benchmarks/results/query_rewrite_listings_2026-12-26.json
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
from behyaab.normalize import expand_query
from behyaab.rewrite import default_dictionary, rewrite_query

ROOT = Path(__file__).resolve().parent.parent
REPORT_PATH = ROOT / "benchmarks" / "retrieval_report.py"
DEFAULT_KS = (1, 5, 10)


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


def rewrite_statistics(cases: list[dict[str, Any]]) -> dict[str, Any]:
    stats: dict[str, Any] = {
        "queries": len(cases),
        "changed": 0,
        "changed_percent": 0.0,
        "by_style": {},
    }
    for case in cases:
        style = case["style"]
        bucket = stats["by_style"].setdefault(style, {"queries": 0, "changed": 0})
        bucket["queries"] += 1
        rewritten = rewrite_query(case["query"])
        baseline = expand_query(case["query"])
        changed = (
            rewritten.rewritten != baseline
            or rewritten.embedding_text != baseline
            or bool(rewritten.added_terms)
        )
        if changed:
            stats["changed"] += 1
            bucket["changed"] += 1
    if cases:
        stats["changed_percent"] = round(stats["changed"] * 100.0 / len(cases), 2)
    return stats


def run_comparison(
    *,
    database_url: str,
    domain: str,
    split: str,
    variants: bool,
    smoke: bool,
    embedding_model: str | None = None,
    model_path: str | Path | None = None,
    threads: int | None = None,
    ks: tuple[int, ...] = DEFAULT_KS,
) -> dict[str, Any]:
    if not database_url:
        raise RuntimeError("database URL is required")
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
    embedder: Any = (
        report.SmokeEmbedder()
        if smoke
        else FastEmbedder(
            model_name=embedding_model, model_path=model_path, threads=threads
        )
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

            results = []
            for name, query_rewrite in (("baseline", False), ("rewritten", True)):
                per_case = report.evaluate_cases(
                    conn=conn,
                    collections=collections,
                    cases=cases,
                    ks=ks,
                    mode="hybrid",
                    embedder=embedder,
                    query_rewrite=query_rewrite,
                )
                results.append(
                    {
                        "name": name,
                        "query_rewrite": query_rewrite,
                        "metrics": report.summarize_groups(per_case, ks),
                    }
                )
        finally:
            for workspace_id in workspace_ids:
                conn.execute("DELETE FROM workspaces WHERE id = %s", (workspace_id,))

    dictionary = default_dictionary()
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "machine": machine_info(),
        "domain": domain,
        "split": split,
        "variants": variants,
        "smoke": smoke,
        "embedding_model": embedder.model_id,
        "embedding_dimensions": embedder.dimensions,
        "onnx_threads": threads,
        "dictionary": {
            "aliases": dictionary.alias_count,
            "synonym_groups": dictionary.synonym_group_count,
        },
        "k_values": list(ks),
        "index_seconds": round(index_seconds, 3),
        "dataset": {
            "parts_items": len(parts_records) if needs_parts else 0,
            "business_listings": len(listing_records) if needs_listings else 0,
            "queries": len(cases),
        },
        "rewrite_stats": rewrite_statistics(cases),
        "results": results,
    }


def _format_metrics(metrics: dict[str, Any]) -> str:
    latency = metrics["latency_ms"]
    return (
        f"R@1={metrics['recall@1']:.4f} R@5={metrics['recall@5']:.4f} "
        f"R@10={metrics['recall@10']:.4f} MRR={metrics['mrr']:.4f} "
        f"nDCG@10={metrics['ndcg@10']:.4f} p50={latency['p50']:.1f}ms"
    )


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
        f"embedding={comparison['embedding_model']}"
    )
    stats = comparison["rewrite_stats"]
    print(
        f"rewrite changed {stats['changed']}/{stats['queries']} "
        f"({stats['changed_percent']:.1f}%)"
    )
    for row in comparison["results"]:
        print(f"{row['name']} {_format_metrics(row['metrics']['overall'])}")
        for style, metrics in row["metrics"]["by_style"].items():
            print(f"  style={style} {_format_metrics(metrics)}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Compare retrieval with and without query rewriting"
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
    parser.add_argument("--threads", type=int, default=None)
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
        threads=args.threads,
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
