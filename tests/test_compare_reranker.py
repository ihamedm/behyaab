"""Tests for the reranker quality vs CPU latency comparison (P4.6)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path

import psycopg
import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "benchmarks" / "compare_reranker.py"
TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


def load_compare_module():
    spec = importlib.util.spec_from_file_location("compare_reranker", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


compare = load_compare_module()


@requires_db
def test_smoke_comparison_cli_reports_baselines_and_rerank_and_cleans_up(tmp_path):
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        compare.report.apply_migrations(conn)
        before = conn.execute(
            "SELECT count(*) FROM workspaces WHERE name LIKE 'benchmark-%'"
        ).fetchone()[0]
    output = tmp_path / "comparison.json"
    compare.main(
        [
            "--smoke",
            "--candidates",
            "10,20",
            "--database-url",
            TEST_DB_URL,
            "--output",
            str(output),
        ]
    )
    result = json.loads(output.read_text(encoding="utf-8"))

    assert result["smoke"] is True
    assert result["embedding_model"] == "benchmark/smoke-hash-ngrams"
    assert result["reranker_model"] == "benchmark/smoke-overlap-reranker"
    assert result["onnx_threads"] is None
    assert result["style"] is None
    assert result["limit"] is None
    assert result["dataset"] == {
        "parts_items": 0,
        "business_listings": 180,
        "queries": 12,
    }
    baselines = [row["name"] for row in result["baselines"]]
    assert baselines == ["hybrid_1:1", "hybrid_1:2"]
    for row in result["baselines"]:
        overall = row["metrics"]["overall"]
        assert overall["queries"] == 12
        assert 0.0 <= overall["mrr"] <= 1.0
    depths = [row["candidates"] for row in result["reranked"]]
    assert depths == [10, 20]
    for row in result["reranked"]:
        assert (row["vector_weight"], row["lexical_weight"]) == (1.0, 2.0)
        overall = row["metrics"]["overall"]
        assert overall["queries"] == 12
        assert 0.0 <= overall["recall@10"] <= 1.0
        assert 0.0 <= overall["ndcg@10"] <= 1.0
        assert set(row["metrics"]["by_style"]) == {"base"}
        assert row["rerank_calls"] == 12
        assert 12 <= row["reranked_documents"] <= 12 * row["candidates"]
        assert row["rerank_latency_ms"]["p50"] <= row["rerank_latency_ms"]["p95"]
        assert row["search_latency_ms"]["p50"] >= 0.0
        assert overall["latency_ms"]["p50"] >= row["rerank_latency_ms"]["p50"]

    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        after = conn.execute(
            "SELECT count(*) FROM workspaces WHERE name LIKE 'benchmark-%'"
        ).fetchone()[0]
    assert after == before


def test_candidates_validation_and_timed_reranker():
    with pytest.raises(argparse.ArgumentTypeError):
        compare.parse_candidates("")
    with pytest.raises(argparse.ArgumentTypeError):
        compare.parse_candidates("-1")

    class Echo:
        model_id = "echo/reranker"

        def rerank(self, query, documents):
            return [float(index) for index, _ in enumerate(documents)]

    timed = compare.TimedReranker(Echo())
    assert timed.rerank("q", ["a", "b", "c"]) == [0.0, 1.0, 2.0]
    assert timed.calls == 1
    assert timed.documents == 3
    assert timed.last_ms >= 0.0
    assert compare.latency_summary([{"x": 1.0}, {"x": 2.0}, {"x": 3.0}], "x") == {
        "mean": 2.0,
        "p50": 2.0,
        "p95": 3.0,
    }
