"""Smoke tests for the local generation benchmark script (P5.2)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "benchmarks" / "benchmark_local_generation.py"


def load_benchmark_module():
    spec = importlib.util.spec_from_file_location(
        "benchmark_local_generation", SCRIPT_PATH
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


benchmark = load_benchmark_module()


def test_smoke_benchmark_cli_writes_report(tmp_path):
    output = tmp_path / "local_generation.json"
    benchmark.main(["--smoke", "--output", str(output)])
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["smoke"] is True
    assert report["provider"] == "smoke-local"
    assert report["model"] == "benchmark/smoke-local-generator"
    assert report["summary"]["prompts"] == 5
    latency = report["summary"]["latency_ms"]
    assert latency["mean"] >= latency["p50"] >= 0.0
    assert latency["p95"] >= latency["p50"]
    assert len(report["samples"]) == 5
    for sample in report["samples"]:
        assert sample["response_chars"] > 0
        assert sample["completion_tokens"] > 0
        assert sample["chars_per_second"] >= 0.0
    assert report["summary"]["tokens_per_second"] > 0.0
