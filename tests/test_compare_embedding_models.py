"""Tests for the embedding model comparison runner (P4.4)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "benchmarks" / "compare_embedding_models.py"


def load_compare_module():
    spec = importlib.util.spec_from_file_location(
        "compare_embedding_models", SCRIPT_PATH
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


compare = load_compare_module()


def test_run_comparison_combines_reports_and_keeps_database_url_out_of_output(
    monkeypatch, tmp_path
):
    calls = []

    def fake_run(cmd, **kwargs):
        model = cmd[cmd.index("--embedding-model") + 1]
        output = Path(cmd[cmd.index("--output") + 1])
        output.write_text(
            json.dumps(
                {
                    "embedding_model": model,
                    "embedding_dimensions": 384,
                    "k_values": [1, 5, 10],
                    "index_seconds": 0.5,
                    "dataset": {
                        "parts_items": 0,
                        "business_listings": 180,
                        "queries": 12,
                    },
                    "metrics": {
                        "overall": {
                            "queries": 12,
                            "recall@1": 1.0,
                            "recall@5": 1.0,
                            "recall@10": 1.0,
                            "mrr": 1.0,
                            "ndcg@10": 1.0,
                            "latency_ms": {"mean": 1.0, "p50": 1.0, "p95": 1.0},
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        calls.append((cmd, kwargs["env"]))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(compare.subprocess, "run", fake_run)
    monkeypatch.setattr(
        compare,
        "machine_info",
        lambda: {
            "system": "Linux",
            "machine": "x86_64",
            "cpu": "test-cpu",
            "python": "3.12",
        },
    )
    database_url = "postgresql://user:secret@db-host/behyaab_test"
    staged_dir = tmp_path / "models"
    (staged_dir / "fake" / "static").mkdir(parents=True)
    comparison = compare.run_comparison(
        database_url=database_url,
        models=["fake/static", "fake/cached"],
        models_dir=staged_dir,
        mode="vector",
        domain="business_listings",
        split="dev",
        variants=True,
    )

    assert [row["model"] for row in comparison["results"]] == [
        "fake/static",
        "fake/cached",
    ]
    assert comparison["mode"] == "vector"
    assert comparison["domain"] == "business_listings"
    assert comparison["split"] == "dev"
    assert comparison["variants"] is True
    assert comparison["machine"]["cpu"]
    assert database_url not in json.dumps(comparison)

    first_cmd, _first_env = calls[0]
    assert "--variants" in first_cmd
    assert first_cmd[first_cmd.index("--domain") + 1] == "business_listings"
    assert first_cmd[first_cmd.index("--model-path") + 1] == str(
        staged_dir / "fake" / "static"
    )
    assert "--model-path" not in calls[1][0]
    assert all(database_url not in cmd for cmd, _env in calls)
    assert all(env["BEHYAAB_DATABASE_URL"] == database_url for _cmd, env in calls)


def test_run_comparison_raises_on_model_failure(monkeypatch):
    def fake_run(cmd, **kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="model exploded")

    monkeypatch.setattr(compare.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="fake/bad: model exploded"):
        compare.run_comparison(
            database_url="postgresql://user:secret@db-host/test",
            models=["fake/bad"],
            models_dir=None,
            mode="vector",
            domain="business_listings",
            split="all",
            variants=False,
        )
