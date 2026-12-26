"""Tests for the retrieval quality report (P4.3)."""

from __future__ import annotations

import importlib.util
import json
import math
import os
from pathlib import Path

import psycopg
import pytest

ROOT = Path(__file__).resolve().parent.parent
REPORT_PATH = ROOT / "benchmarks" / "retrieval_report.py"
TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


def load_report_module():
    spec = importlib.util.spec_from_file_location("retrieval_report", REPORT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


report = load_report_module()


def test_recall_mrr_and_ndcg_for_binary_gold_sets():
    gold = {"a", "b"}
    assert report.recall_at_k(["a"], gold, 1) == 0.5
    assert report.recall_at_k(["a", "a", "b"], gold, 2) == 0.5
    assert report.recall_at_k(["a", "b"], gold, 2) == 1.0
    assert report.recall_at_k(["x"], gold, 5) == 0.0

    assert report.mrr(["a"], gold) == 1.0
    assert report.mrr(["x", "b"], gold) == 0.5
    assert report.mrr(["x"], gold) == 0.0

    assert report.ndcg_at_k(["a"], gold, 10) == pytest.approx(
        1 / (1 + 1 / math.log2(3))
    )
    assert report.ndcg_at_k(["x", "a"], {"a"}, 2) == pytest.approx(1 / math.log2(3))
    expected = (1 + 1 / math.log2(4)) / (1 + 1 / math.log2(3))
    assert report.ndcg_at_k(["a", "x", "b"], gold, 3) == pytest.approx(expected)
    assert report.ndcg_at_k([], gold, 10) == 0.0


def test_summarize_reports_metrics_and_latency_percentiles():
    metrics = [
        {
            "recall": {1: 1.0, 5: 1.0},
            "mrr": 1.0,
            "ndcg": 1.0,
            "latency_ms": 10.0,
        },
        {
            "recall": {1: 0.0, 5: 0.5},
            "mrr": 0.5,
            "ndcg": 0.5,
            "latency_ms": 40.0,
        },
    ]
    summary = report.summarize(metrics, (1, 5))
    assert summary["queries"] == 2
    assert summary["recall@1"] == 0.5
    assert summary["recall@5"] == 0.75
    assert summary["mrr"] == 0.75
    assert summary["ndcg@5"] == 0.75
    assert summary["latency_ms"] == {"mean": 25.0, "p50": 25.0, "p95": 40.0}
    assert report.summarize([], (1, 5)) == {"queries": 0}


def test_load_cases_selects_smoke_and_variant_subsets():
    smoke = report.load_cases(variants=False, split="all", smoke=True)
    assert len(smoke) == 12
    assert all(case["domain"] == "business_listings" for case in smoke)
    assert all(case["split"] == "dev" for case in smoke)
    assert all(case["style"] == "base" for case in smoke)

    listings = report.load_cases(
        variants=False, split="all", smoke=False, domain="business_listings"
    )
    assert len(listings) == 120
    assert all(case["domain"] == "business_listings" for case in listings)

    variants = report.load_cases(variants=True, split="test", smoke=False)
    assert len(variants) == 600
    assert {case["style"] for case in variants} == {
        "formal",
        "colloquial",
        "finglish",
        "typo",
        "zwnj",
    }
    assert all(case["split"] == "test" for case in variants)
    assert len({case["id"] for case in variants}) == len(variants)


@requires_db
def test_smoke_report_cli_runs_end_to_end_and_cleans_up(tmp_path):
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        report.apply_migrations(conn)
        before = conn.execute(
            "SELECT count(*) FROM workspaces WHERE name LIKE 'benchmark-%'"
        ).fetchone()[0]
    output = tmp_path / "report.json"
    report.main(["--smoke", "--database-url", TEST_DB_URL, "--output", str(output)])
    result = json.loads(output.read_text(encoding="utf-8"))

    overall = result["metrics"]["overall"]
    assert overall["queries"] == 12
    for k in (1, 5, 10):
        assert 0.0 <= overall[f"recall@{k}"] <= 1.0
    assert 0.0 <= overall["mrr"] <= 1.0
    assert 0.0 <= overall["ndcg@10"] <= 1.0
    latencies = overall["latency_ms"]
    assert 0.0 <= latencies["p50"] <= latencies["p95"]
    assert latencies["mean"] >= 0.0
    assert result["dataset"] == {
        "parts_items": 0,
        "business_listings": 180,
        "queries": 12,
    }
    assert result["mode"] == "hybrid"
    assert result["smoke"] is True
    assert result["embedding_model"] == "benchmark/smoke-hash-ngrams"
    assert set(result["metrics"]["by_domain"]) == {"business_listings"}
    assert set(result["metrics"]["by_style"]) == {"base"}

    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        after = conn.execute(
            "SELECT count(*) FROM workspaces WHERE name LIKE 'benchmark-%'"
        ).fetchone()[0]
    assert after == before
