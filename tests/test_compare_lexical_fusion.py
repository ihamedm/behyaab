"""Tests for the lexical method and fusion weight comparison (P4.5)."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import psycopg
import pytest

from behyaab.search import LEXICAL_METHODS

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "benchmarks" / "compare_lexical_fusion.py"
TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


def load_compare_module():
    spec = importlib.util.spec_from_file_location("compare_lexical_fusion", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


compare = load_compare_module()


@requires_db
def test_smoke_comparison_cli_reports_methods_and_weights_and_cleans_up(tmp_path):
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        compare.report.apply_migrations(conn)
        before = conn.execute(
            "SELECT count(*) FROM workspaces WHERE name LIKE 'benchmark-%'"
        ).fetchone()[0]
    output = tmp_path / "comparison.json"
    compare.main(["--smoke", "--database-url", TEST_DB_URL, "--output", str(output)])
    result = json.loads(output.read_text(encoding="utf-8"))

    assert result["smoke"] is True
    assert result["embedding_model"] == "benchmark/smoke-hash-ngrams"
    assert result["dataset"] == {
        "parts_items": 0,
        "business_listings": 180,
        "queries": 12,
    }
    assert [row["method"] for row in result["lexical_methods"]] == list(LEXICAL_METHODS)
    for row in result["lexical_methods"]:
        overall = row["metrics"]["overall"]
        assert overall["queries"] == 12
        assert 0.0 <= overall["recall@10"] <= 1.0
        assert overall["latency_ms"]["p50"] <= overall["latency_ms"]["p95"]
    assert result["baselines"]["vector"]["overall"]["queries"] == 12
    weights = [
        (row["vector_weight"], row["lexical_weight"])
        for row in result["fusion_weights"]
    ]
    assert weights == [(1.0, 1.0), (2.0, 1.0), (1.0, 2.0)]
    for row in result["fusion_weights"]:
        overall = row["metrics"]["overall"]
        assert overall["queries"] == 12
        assert 0.0 <= overall["mrr"] <= 1.0
        assert set(row["metrics"]["by_style"]) == {"base"}

    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        after = conn.execute(
            "SELECT count(*) FROM workspaces WHERE name LIKE 'benchmark-%'"
        ).fetchone()[0]
    assert after == before
