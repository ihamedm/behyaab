"""Tests for the P10.3 verifier baseline benchmark and review guard."""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
import uuid
from pathlib import Path

import pytest

from behyaab.answer_dataset import apply_reviews, validate_dataset
from behyaab.answers import AnswerSource

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "benchmarks" / "evaluate_verifier.py"


def load_benchmark_module():
    spec = importlib.util.spec_from_file_location("evaluate_verifier", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules["evaluate_verifier"] = module
    spec.loader.exec_module(module)
    return module


benchmark = load_benchmark_module()


def make_source(index: int = 1, fields: dict | None = None) -> AnswerSource:
    return AnswerSource(
        index=index,
        id=uuid.uuid5(uuid.NAMESPACE_URL, f"behyaab:evaluate-verifier:{index}"),
        external_id=f"TEST-{index}",
        score=1.0,
        fields=fields
        or {
            "name": "رگولاتور ولتاژ خطی 5 ولت TEST-5",
            "part_code": "TEST-5",
            "sale_price": 12000,
            "in_stock": True,
            "stock": 4,
        },
    )


def reviewed_subset() -> dict:
    full = benchmark.load_dataset(benchmark.DEFAULT_DATASET)
    pool = [
        case for case in full["cases"] if case["status"] == "ok" and case["sentences"]
    ]
    single = next(
        case for case in pool if not case["double_review"] and case["split"] == "dev"
    )
    double = next(
        case for case in pool if case["double_review"] and case["split"] == "test"
    )
    cases = [copy.deepcopy(single), copy.deepcopy(double)]
    dataset = {
        **{key: copy.deepcopy(value) for key, value in full.items() if key != "cases"},
        "cases": cases,
    }
    for reviewer in ("reviewer1", "reviewer2"):
        targets = (
            cases
            if reviewer == "reviewer1"
            else [case for case in cases if case["double_review"]]
        )
        apply_reviews(
            dataset,
            reviewer=reviewer,
            sentence_reviews=[
                {
                    "case_id": case["id"],
                    "sentence_index": sentence["index"],
                    "label": sentence["candidate_label"],
                }
                for case in targets
                for sentence in case["sentences"]
            ],
            status_reviews=[
                {
                    "case_id": case["id"],
                    "label": case["candidate_expected_status"],
                }
                for case in targets
            ],
        )
    return dataset


def test_smoke_cli_writes_report(tmp_path: Path):
    output = tmp_path / "verifier_smoke.json"
    assert benchmark.main(["--smoke", "--output", str(output)]) == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["config"]["smoke"] is True
    assert report["dataset"]["path"] == "smoke-fixture"
    assert report["dataset"]["review_status"] == "smoke-fixture"
    assert set(report["baselines"]) == {"p56", "deterministic", "nli", "guard+nli"}
    deterministic = report["baselines"]["deterministic"]["metrics"]["overall"]
    assert deterministic["accuracy"] == 1.0
    assert deterministic["contradiction_recall"] == 1.0
    assert deterministic["unsupported_recall"] == 1.0
    assert report["machine"]["python"]
    assert report["machine"]["onnxruntime"]
    assert report["machine"]["tokenizers"]


def test_real_run_refuses_candidate_dataset():
    with pytest.raises(SystemExit) as exc:
        benchmark.main(["--baselines", "deterministic"])
    assert "refusing to evaluate unreviewed dataset" in str(exc.value)
    full = benchmark.load_dataset(benchmark.DEFAULT_DATASET)
    with pytest.raises(SystemExit):
        benchmark.ensure_reviewed(full, benchmark.DEFAULT_DATASET)


def test_reviewed_subset_passes_guard_and_evaluates():
    dataset = reviewed_subset()
    assert validate_dataset(dataset, require_reviewed=True) == []
    benchmark.ensure_reviewed(dataset, Path("reviewed_fixture.json"))
    result = benchmark.evaluate_predictor(
        dataset, "all", benchmark.deterministic_predictor
    )
    metrics = result["metrics"]["overall"]
    assert metrics["sentences"] > 0
    assert metrics["accuracy"] == 1.0
    assert result["latency"]["sentence_ms"]["p95"] >= 0.0
    status = benchmark.status_metrics(dataset, "all")
    assert status["observed_status_accuracy"] == 1.0
    assert status["false_refusal_rate"] == 0.0


def test_classification_metrics_and_latency_summary():
    rows = [
        {
            "gold": "supported",
            "pred": "supported",
            "total_markers": 1,
            "valid_markers": 1,
        },
        {
            "gold": "supported",
            "pred": "supported",
            "total_markers": 1,
            "valid_markers": 0,
        },
        {
            "gold": "contradicted",
            "pred": "contradicted",
            "total_markers": 1,
            "valid_markers": 1,
        },
        {
            "gold": "contradicted",
            "pred": "supported",
            "total_markers": 1,
            "valid_markers": 1,
        },
        {
            "gold": "not_entailed",
            "pred": "not_entailed",
            "total_markers": 0,
            "valid_markers": 0,
        },
    ]
    metrics = benchmark.classification_metrics(rows)
    assert metrics["accuracy"] == 0.8
    assert metrics["per_class"]["supported"]["precision"] == 0.6667
    assert metrics["per_class"]["supported"]["recall"] == 1.0
    assert metrics["per_class"]["contradicted"]["f1"] == 0.6667
    assert metrics["per_class"]["not_entailed"]["f1"] == 1.0
    assert metrics["macro_f1"] == 0.8222
    assert metrics["unsupported_recall"] == 0.6667
    assert metrics["contradiction_recall"] == 0.5
    assert metrics["citation_validity"] == 0.75
    assert metrics["citation_coverage"] == 0.6
    assert metrics["citation_support_precision"] == 0.6667
    assert metrics["predicted_counts"] == {
        "supported": 3,
        "contradicted": 1,
        "not_entailed": 1,
    }
    latency = benchmark.latency_summary([10.0, 20.0, 30.0, 40.0], [5.0, 15.0])
    assert latency["sentence_ms"] == {"mean": 25.0, "p50": 20.0, "p95": 40.0}
    assert latency["answer_ms"] == {"mean": 10.0, "p50": 5.0, "p95": 15.0}


def test_nli_predictors_separate_vs_concatenated():
    class ScriptedClassifier:
        model_id = "scripted/nli"

        def __init__(self):
            self.calls = []

        def classify(self, pairs):
            batch = list(pairs)
            self.calls.append(batch)
            results = []
            for premise, _claim in batch:
                if "قطعه TEST-1" in premise and "قطعه TEST-2" not in premise:
                    results.append(
                        {"supported": 0.8, "not_entailed": 0.1, "contradicted": 0.1}
                    )
                else:
                    results.append(
                        {"supported": 0.1, "not_entailed": 0.1, "contradicted": 0.7}
                    )
            return results

    sources = [
        make_source(1, {"name": "قطعه TEST-1", "sale_price": 1000}),
        make_source(2, {"name": "قطعه TEST-2", "sale_price": 2000}),
    ]
    sentence = {"text": "قطعه TEST-1 کیفیت خوبی دارد [1] [2]."}
    classifier = ScriptedClassifier()
    separate = benchmark.make_nli_predictor(
        classifier,
        aggregation="separate",
        entailment_threshold=0.5,
        contradiction_threshold=0.5,
    )
    verdict, score = separate({"id": "c1"}, sentence, sources)
    assert verdict == "supported"
    assert score == 0.8
    assert len(classifier.calls[0]) == 2

    classifier = ScriptedClassifier()
    concatenated = benchmark.make_nli_predictor(
        classifier,
        aggregation="concatenated",
        entailment_threshold=0.5,
        contradiction_threshold=0.5,
    )
    verdict, score = concatenated({"id": "c1"}, sentence, sources)
    assert verdict == "contradicted"
    assert score == 0.7
    assert len(classifier.calls[0]) == 1
    assert " | " in classifier.calls[0][0][0]

    uncited = benchmark.make_nli_predictor(
        ScriptedClassifier(),
        aggregation="separate",
        entailment_threshold=0.5,
        contradiction_threshold=0.5,
    )
    assert uncited({"id": "c1"}, {"text": "بدون ارجاع"}, sources) == (
        "not_entailed",
        0.0,
    )


def test_e5_predictor_uses_cosine_threshold(monkeypatch):
    class FakeEmbedder:
        model_id = "fake/e5"

        def __init__(self, **_kwargs):
            self.embedded: list[str] = []

        def embed_query(self, text: str):
            return [1.0, 0.0]

        def embed_documents(self, texts):
            self.embedded.extend(texts)
            return [[0.8, 0.6] for _ in texts]

    monkeypatch.setattr("behyaab.embeddings.FastEmbedder", FakeEmbedder)
    predictor, meta = benchmark.make_e5_predictor(
        threshold=0.7, cache_dir=None, threads=None
    )
    sources = [make_source(1)]
    verdict, score = predictor({"id": "c1"}, {"text": "جمله خوبی [1]."}, sources)
    assert verdict == "supported"
    assert score == pytest.approx(0.8)
    assert meta["model"] == "fake/e5"
    assert meta["threshold"] == 0.7

    strict, _ = benchmark.make_e5_predictor(threshold=0.9, cache_dir=None, threads=None)
    assert strict({"id": "c1"}, {"text": "جمله خوبی [1]."}, sources)[0] == (
        "not_entailed"
    )
    assert predictor({"id": "c1"}, {"text": "بدون ارجاع"}, sources) == (
        "not_entailed",
        0.0,
    )
