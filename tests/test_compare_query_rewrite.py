"""Tests for the query rewriting comparison script (P4.7)."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import psycopg
import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "benchmarks" / "compare_query_rewrite.py"
TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


def load_compare_module():
    spec = importlib.util.spec_from_file_location("compare_query_rewrite", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


compare = load_compare_module()


@requires_db
def test_smoke_comparison_reports_baseline_and_rewritten_and_cleans_up(tmp_path):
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
    assert result["dictionary"]["aliases"] > 300
    assert result["dictionary"]["synonym_groups"] >= 10
    assert result["dataset"] == {
        "parts_items": 0,
        "business_listings": 180,
        "queries": 12,
    }
    assert [row["name"] for row in result["results"]] == ["baseline", "rewritten"]
    assert [row["query_rewrite"] for row in result["results"]] == [False, True]
    for row in result["results"]:
        overall = row["metrics"]["overall"]
        assert overall["queries"] == 12
        assert 0.0 <= overall["recall@10"] <= 1.0
        assert 0.0 <= overall["mrr"] <= 1.0
        assert 0.0 <= overall["ndcg@10"] <= 1.0
        assert set(row["metrics"]["by_style"]) == {"base"}
    stats = result["rewrite_stats"]
    assert stats["queries"] == 12
    assert 0 <= stats["changed"] <= 12
    assert stats["by_style"]["base"]["queries"] == 12

    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        after = conn.execute(
            "SELECT count(*) FROM workspaces WHERE name LIKE 'benchmark-%'"
        ).fetchone()[0]
    assert after == before
