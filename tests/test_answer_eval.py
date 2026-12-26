"""Tests for faithfulness and refusal evaluation (P5.6)."""

from __future__ import annotations

import importlib.util
import json
import uuid
from pathlib import Path

import pytest

from behyaab.answer_eval import (
    evaluate_cases,
    score_case,
    sentence_support,
    split_sentences,
    summarize,
)
from behyaab.answers import AnswerPayload, AnswerSource

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "benchmarks" / "evaluate_answers.py"


def load_benchmark_module():
    spec = importlib.util.spec_from_file_location("evaluate_answers", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


benchmark = load_benchmark_module()


def source(index: int = 1, external_id: str = "SKU-1") -> AnswerSource:
    return AnswerSource(
        index=index,
        id=uuid.uuid4(),
        external_id=external_id,
        score=1.0,
        fields={
            "name": "رگولاتور ولتاژ خطی 5 ولت 78L05 (TO-92)",
            "part_code": "78L05",
            "shelf": "B-14",
            "purchase_price": 4000,
            "sale_price": 6000,
        },
    )


def payload(
    answer: str,
    *,
    status: str = "ok",
    sources: list[AnswerSource] | None = None,
    citations: list[AnswerSource] | None = None,
) -> AnswerPayload:
    sources = sources if sources is not None else [source()]
    return AnswerPayload(
        query="سوال",
        status=status,
        answer=answer,
        provider="cloud" if status != "i_dont_know" else "none",
        citations=citations or [],
        sources=sources,
    )


def test_split_sentences_keeps_decimal_codes_and_drops_citation_only():
    text = "رگولاتور AMS1117-5.0 را داریم [1]. قیمتش ۱۲٬۰۰۰ تومان است [1]؟ [1]"
    assert split_sentences(text) == [
        "رگولاتور AMS1117-5.0 را داریم [1].",
        "قیمتش ۱۲٬۰۰۰ تومان است [1]؟",
    ]


def test_sentence_support_checks_numbers_codes_and_words():
    item = source()
    assert sentence_support("رگولاتور 5 ولت با کد 78L05 در قفسه B-14 است [1].", [item])
    assert not sentence_support("قیمت خرید آن ۹٬۰۰۰ تومان است [1].", [item])
    assert not sentence_support("رگولاتور با کد 79L05 موجود است [1].", [item])
    assert not sentence_support("خازن الکترولیتی موجود است [1].", [item])
    assert not sentence_support("رگولاتور 5 ولت موجود است.", [])

    ams = AnswerSource(
        index=1,
        id=uuid.uuid4(),
        external_id="SKU-2",
        score=1.0,
        fields={
            "name": "رگولاتور ولتاژ خطی 5 ولت AMS1117-5.0 (SOT-223)",
            "part_code": "AMS1117-5.0",
            "sale_price": 12000,
        },
    )
    assert sentence_support("رگولاتور AMS1117-5.0 با قیمت ۱۲٬۰۰۰ تومان است [1].", [ams])
    assert not sentence_support(
        "رگولاتور AMS1117-5.0 با قیمت ۱۳٬۰۰۰ تومان است [1].", [ams]
    )


def test_score_case_faithfulness_citations_and_invalid_refs():
    item = source()
    case = {
        "id": "case-1",
        "split": "dev",
        "kind": "answerable",
        "expected_source_ids": ["SKU-1"],
    }
    good = payload(
        "رگولاتور 5 ولت با کد 78L05 در قفسه B-14 است [1]. "
        "قیمت خرید آن ۹٬۰۰۰ تومان است [1]. این قطعه عالی است.",
        citations=[item],
    )
    scored = score_case(case, good)
    assert scored["status_correct"] is True
    assert scored["total_sentences"] == 3
    assert scored["cited_sentences"] == 2
    assert scored["supported_sentences"] == 1
    assert scored["citation_markers"] == 2
    assert scored["valid_citation_markers"] == 2
    assert scored["invalid_citation_markers"] == 0
    assert scored["expected_source_cited"] is True
    assert [s["supported"] for s in scored["sentences"]] == [True, False, False]

    invalid = payload("قیمت ۴۰۰۰ تومان است [۳].", sources=[item])
    scored_invalid = score_case(case, invalid)
    assert scored_invalid["total_sentences"] == 1
    assert scored_invalid["cited_sentences"] == 0
    assert scored_invalid["supported_sentences"] == 0
    assert scored_invalid["citation_markers"] == 1
    assert scored_invalid["valid_citation_markers"] == 0
    assert scored_invalid["invalid_citation_markers"] == 1
    assert scored_invalid["expected_source_cited"] is False


def test_evaluate_cases_refusal_metrics_and_by_split():
    item = source()
    cases = [
        {
            "id": "a-ok",
            "split": "dev",
            "kind": "answerable",
            "expected_source_ids": ["SKU-1"],
        },
        {"id": "a-refuse", "split": "dev", "kind": "answerable"},
        {"id": "u-refuse", "split": "test", "kind": "unanswerable"},
        {"id": "u-hallucinate", "split": "test", "kind": "unanswerable"},
    ]
    payloads = [
        payload(
            "رگولاتور 5 ولت 78L05 در قفسه B-14 است [1].",
            citations=[item],
        ),
        payload("نمی‌دانم", status="i_dont_know", sources=[item]),
        payload("نمی‌دانم", status="i_dont_know", sources=[item]),
        payload("قفسه این قطعه 999 است [1].", sources=[item]),
    ]
    result = evaluate_cases(cases, payloads)
    summary = result["summary"]
    assert summary["cases"] == 4
    assert summary["overall_status_accuracy"] == 0.5
    assert summary["faithfulness"] == 0.5
    assert summary["citation_coverage"] == 1.0
    assert summary["citation_validity"] == 1.0
    assert summary["answerable"]["total"] == 2
    assert summary["answerable"]["answered_ok"] == 1
    assert summary["answerable"]["false_refusals"] == 1
    assert summary["answerable"]["false_refusal_rate"] == 0.5
    assert summary["answerable"]["expected_source_cited_rate"] == 0.5
    assert summary["unanswerable"]["total"] == 2
    assert summary["unanswerable"]["refusals"] == 1
    assert summary["unanswerable"]["refusal_rate"] == 0.5
    assert result["by_split"]["dev"]["cases"] == 2
    assert result["by_split"]["test"]["cases"] == 2
    assert result["by_split"]["dev"]["faithfulness"] == 1.0

    with pytest.raises(ValueError):
        evaluate_cases(cases, payloads[:2])
    empty = summarize([])
    assert empty["cases"] == 0
    assert empty["faithfulness"] == 0.0
    assert empty["answerable"]["false_refusal_rate"] == 0.0


def test_smoke_answer_evaluation_cli(tmp_path):
    output = tmp_path / "answer_eval.json"
    benchmark.main(["--smoke", "--output", str(output)])
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["smoke"] is True
    assert report["provider"] == "smoke"
    assert report["model"] == "smoke/scripted"
    assert len(report["cases"]) == 24
    summary = report["summary"]
    assert summary["cases"] == 24
    assert summary["overall_status_accuracy"] == 1.0
    assert summary["faithfulness"] == 1.0
    assert summary["citation_coverage"] == 1.0
    assert summary["citation_validity"] == 1.0
    assert summary["answerable"]["total"] == 12
    assert summary["answerable"]["answered_ok"] == 12
    assert summary["answerable"]["false_refusals"] == 0
    assert summary["answerable"]["false_refusal_rate"] == 0.0
    assert summary["answerable"]["expected_source_cited_rate"] == 1.0
    assert summary["unanswerable"]["total"] == 12
    assert summary["unanswerable"]["refusals"] == 12
    assert summary["unanswerable"]["refusal_rate"] == 1.0
    assert report["by_split"]["dev"]["cases"] == 12
    assert report["by_split"]["test"]["cases"] == 12

    test_output = tmp_path / "answer_eval_test.json"
    benchmark.main(["--smoke", "--split", "test", "--output", str(test_output)])
    test_report = json.loads(test_output.read_text(encoding="utf-8"))
    assert test_report["split"] == "test"
    assert len(test_report["cases"]) == 12
    assert {case["split"] for case in test_report["cases"]} == {"test"}
