"""Tests for the reranker interface (no model download required)."""

from __future__ import annotations

import argparse
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest

from behyaab import rerankers
from behyaab.rerankers import FastEmbedReranker, Reranker, create_reranker

ROOT = Path(__file__).resolve().parent.parent
MODEL_NAME = "BAAI/bge-reranker-v2-m3-int8"


class FakeTextCrossEncoder:
    instances: ClassVar[list[FakeTextCrossEncoder]] = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.calls: list[tuple[str, list[str]]] = []
        FakeTextCrossEncoder.instances.append(self)

    def rerank(self, query, documents):
        docs = list(documents)
        self.calls.append((query, docs))
        if getattr(self, "return_wrong_count", False):
            return [0.0]
        return [float(len(doc)) for doc in docs]


@pytest.fixture()
def fake_cross_encoder(monkeypatch):
    from fastembed.rerank import cross_encoder

    FakeTextCrossEncoder.instances = []
    monkeypatch.setattr(cross_encoder, "TextCrossEncoder", FakeTextCrossEncoder)
    return FakeTextCrossEncoder


def test_protocol_and_rerank_scores_in_order(fake_cross_encoder):
    reranker = FastEmbedReranker(MODEL_NAME, cache_dir="/tmp/rerank", threads=2)
    assert isinstance(reranker, Reranker)
    assert reranker.model_id == MODEL_NAME
    scores = reranker.rerank("رگولاتور", ["الف", "بب"])
    assert scores == [3.0, 2.0]
    fake = fake_cross_encoder.instances[-1]
    assert fake.kwargs["model_name"] == MODEL_NAME
    assert fake.kwargs["cache_dir"] == "/tmp/rerank"
    assert fake.kwargs["threads"] == 2
    assert fake.calls == [("رگولاتور", ["الف", "بب"])]


def test_empty_documents_and_input_validation(fake_cross_encoder):
    reranker = FastEmbedReranker(MODEL_NAME)
    assert reranker.rerank("رگولاتور", []) == []
    assert fake_cross_encoder.instances[-1].calls == []
    with pytest.raises(ValueError):
        reranker.rerank("   ", ["الف"])
    with pytest.raises(TypeError):
        reranker.rerank("رگولاتور", ["الف", 2])  # type: ignore[list-item]


def test_wrong_score_count_raises(fake_cross_encoder):
    reranker = FastEmbedReranker(MODEL_NAME)
    fake_cross_encoder.instances[-1].return_wrong_count = True
    with pytest.raises(RuntimeError, match="reranker returned 1 scores for 2"):
        reranker.rerank("رگولاتور", ["الف", "بب"])


def test_unknown_model_raises_without_fallback(fake_cross_encoder):
    with pytest.raises(ValueError, match="unsupported reranker model"):
        FastEmbedReranker("jinaai/jina-reranker-v2-base-multilingual")
    assert fake_cross_encoder.instances == []


def test_create_reranker_uses_settings(fake_cross_encoder, monkeypatch):
    fake_settings = SimpleNamespace(
        reranker_model=MODEL_NAME, reranker_cache_dir="/tmp/settings-rerank"
    )
    monkeypatch.setattr(rerankers, "settings", fake_settings)
    reranker = create_reranker()
    assert isinstance(reranker, FastEmbedReranker)
    assert reranker.model_id == MODEL_NAME
    assert (
        fake_cross_encoder.instances[-1].kwargs["cache_dir"] == "/tmp/settings-rerank"
    )


def test_benchmark_smoke_reranker_orders_overlap_and_parses_candidates():
    spec = importlib.util.spec_from_file_location(
        "compare_reranker", ROOT / "benchmarks" / "compare_reranker.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    smoke = module.SmokeReranker()
    scores = smoke.rerank(
        "رگولاتور پنج ولت",
        ["خازن الکترولیتی", "رگولاتور ولتاژ 5 ولت"],
    )
    assert scores[1] > scores[0]
    assert smoke.rerank("", ["خازن"]) == [0.0]
    assert module.parse_candidates("10, 20") == (10, 20)
    with pytest.raises(argparse.ArgumentTypeError):
        module.parse_candidates("0")
    with pytest.raises(argparse.ArgumentTypeError):
        module.parse_candidates("abc")
