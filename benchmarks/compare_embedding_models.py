"""Compare embedding models on the Phase 4 retrieval benchmark (P4.4).

Runs benchmarks/retrieval_report.py once per model and writes one combined JSON
report with machine metadata and each model's metrics. Static models require a
staged local directory under --models-dir/<model-name>.

Example:
    python benchmarks/compare_embedding_models.py --mode vector \
        --domain business_listings --variants \
        --database-url postgresql://behyaab:behyaab@localhost:5432/behyaab_test \
        --models-dir <dir> \
        --output benchmarks/results/embedding_models_listings_2026-12-26.json
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
REPORT_SCRIPT = ROOT / "benchmarks" / "retrieval_report.py"

DEFAULT_MODELS = [
    "Xenova/paraphrase-multilingual-MiniLM-L12-v2",
    "Xenova/multilingual-e5-small",
    "sentence-transformers/static-similarity-mrl-multilingual-v1",
]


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
    models: list[str],
    models_dir: Path | None,
    mode: str,
    domain: str,
    split: str,
    variants: bool,
) -> dict[str, Any]:
    if not database_url:
        raise RuntimeError("database URL is required")
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp:
        for index, model in enumerate(models):
            output = Path(tmp) / f"report-{index}.json"
            cmd = [
                sys.executable,
                str(REPORT_SCRIPT),
                "--mode",
                mode,
                "--domain",
                domain,
                "--split",
                split,
                "--embedding-model",
                model,
                "--output",
                str(output),
            ]
            if variants:
                cmd.append("--variants")
            model_path = models_dir / model if models_dir else None
            if model_path is not None and model_path.is_dir():
                cmd += ["--model-path", str(model_path)]
            env = dict(os.environ)
            env["BEHYAAB_DATABASE_URL"] = database_url
            completed = subprocess.run(
                cmd, capture_output=True, text=True, env=env, check=False
            )
            if completed.returncode != 0:
                detail = completed.stderr.strip() or completed.stdout.strip()
                raise RuntimeError(f"model comparison failed for {model}: {detail}")
            report = json.loads(output.read_text(encoding="utf-8"))
            results.append(
                {
                    "model": report["embedding_model"],
                    "dimensions": report["embedding_dimensions"],
                    "k_values": report["k_values"],
                    "index_seconds": report["index_seconds"],
                    "dataset": report["dataset"],
                    "metrics": report["metrics"],
                }
            )
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "machine": machine_info(),
        "mode": mode,
        "domain": domain,
        "split": split,
        "variants": variants,
        "results": results,
    }


def print_summary(comparison: dict[str, Any]) -> None:
    machine = comparison["machine"]
    print(
        f"machine: {machine['cpu']} ({machine['system']} {machine['machine']}), "
        f"python {machine['python']}"
    )
    print(
        f"mode={comparison['mode']} domain={comparison['domain']} "
        f"split={comparison['split']} variants={comparison['variants']}"
    )
    for row in comparison["results"]:
        metrics = row["metrics"]["overall"]
        latency = metrics["latency_ms"]
        print(
            f"{row['model']} | dim={row['dimensions']} "
            f"queries={metrics['queries']} "
            f"R@1={metrics['recall@1']:.4f} R@5={metrics['recall@5']:.4f} "
            f"R@10={metrics['recall@10']:.4f} MRR={metrics['mrr']:.4f} "
            f"nDCG@10={metrics['ndcg@10']:.4f} "
            f"p50={latency['p50']:.1f}ms p95={latency['p95']:.1f}ms "
            f"index={row['index_seconds']}s"
        )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Compare embedding models on the Behyaab retrieval benchmark"
    )
    parser.add_argument(
        "--database-url",
        default=os.environ.get("BEHYAAB_DATABASE_URL")
        or os.environ.get("BEHYAAB_TEST_DATABASE_URL", ""),
    )
    parser.add_argument("--models", nargs="+", default=DEFAULT_MODELS)
    parser.add_argument(
        "--models-dir",
        type=Path,
        default=None,
        help="directory containing staged <model-name>/ local model folders",
    )
    parser.add_argument(
        "--mode", choices=("hybrid", "vector", "lexical"), default="vector"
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
        "--output",
        type=Path,
        default=None,
        help="write the combined comparison JSON here",
    )
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("--database-url or BEHYAAB_DATABASE_URL is required")

    comparison = run_comparison(
        database_url=args.database_url,
        models=args.models,
        models_dir=args.models_dir,
        mode=args.mode,
        domain=args.domain,
        split=args.split,
        variants=args.variants,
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
