"""Tests for the P10.3 deterministic guard and optional ONNX verifier."""

from __future__ import annotations

import copy
import uuid
from pathlib import Path

import pytest

from behyaab.answers import AnswerPayload, AnswerSource
from behyaab.verifier import (
    NLI_MODEL_SPECS,
    OnnxNliClassifier,
    Verifier,
    aggregate_nli,
    assess_sentence,
    create_verifier,
    deterministic_verdict,
    extract_numbers,
    filtered_fields,
    nli_label,
    source_evidence,
    verify_answer,
)

PART_NAME = "رگولاتور ولتاژ خطی 5 ولت LM7805 (TO-220)"
LISTING_NAME = "کافه کتاب مرکزی"

PART_FIELDS = {
    "name": PART_NAME,
    "part_code": "LM7805",
    "category": "رگولاتور",
    "brand": "Texas Instruments",
    "package": "TO-220",
    "shelf": "A-03",
    "stock": 7,
    "in_stock": True,
    "sale_price": 12000,
    "purchase_price": 9000,
}

LISTING_FIELDS = {
    "name": LISTING_NAME,
    "category": "کافه",
    "neighborhood": "محله بازار",
    "services": ["قهوه", "کتاب"],
    "address": "محله بازار، خیابان کارگر، پلاک 13",
    "phone": "026-5550169",
    "rating": 4.2,
    "price_range": "متوسط",
}


def make_source(fields: dict, index: int = 1) -> AnswerSource:
    return AnswerSource(
        index=index,
        id=uuid.uuid5(uuid.NAMESPACE_URL, f"behyaab:verifier-test:{index}"),
        external_id=f"TEST-{index}",
        score=1.0,
        fields=dict(fields),
    )


class FakeClassifier:
    model_id = "fake/nli"

    def __init__(self, responder):
        self.responder = responder
        self.calls: list[list[tuple[str, str]]] = []

    def classify(self, pairs):
        batch = list(pairs)
        self.calls.append(batch)
        return [self.responder(premise, claim) for premise, claim in batch]


def probabilities(supported: float, not_entailed: float, contradicted: float):
    return {
        "supported": supported,
        "not_entailed": not_entailed,
        "contradicted": contradicted,
    }


def test_extract_numbers_handles_digits_thousands_decimals_and_words():
    assert [item.value for item in extract_numbers("۱۲٬۰۰۰ تومان")] == [12000.0]
    assert [item.value for item in extract_numbers("چهارده هزار تومان")] == [14000.0]
    assert [item.value for item in extract_numbers("بیست و سه عدد")] == [23.0]
    assert [item.value for item in extract_numbers("چهارصد و پنجاه")] == [450.0]
    assert [item.value for item in extract_numbers("4.2")] == [4.2]
    # Indefinite article "یک رستوران" is not a numeric claim.
    assert extract_numbers("یک رستوران خوب") == []
    assert [item.value for item in extract_numbers("یک خدمت")] == [1.0]


@pytest.mark.parametrize(
    "sentence",
    [
        f"قیمت فروش {PART_NAME} ۱۲٬۰۰۰ تومان است [1].",
        f"قیمت فروش {PART_NAME} دوازده هزار تومان است [1].",
        f"{PART_NAME} با کد LM7805 در قفسه A-03 قرار دارد [1].",
        f"{PART_NAME} از برند Texas Instruments و در بسته بندی TO-220 عرضه می‌شود [1].",
        f"{PART_NAME} در دسته رگولاتور قرار می‌گیرد [1].",
        f"از {PART_NAME} به کد LM7805 ۷ عدد موجود است [1].",
        f"{PART_NAME} در حال حاضر موجود است [1].",
    ],
)
def test_guard_supports_valid_part_claims(sentence: str):
    verdict, reasons = deterministic_verdict(sentence, [make_source(PART_FIELDS)])
    assert verdict == "supported", reasons
    assert all(reason.startswith("verified:") for reason in reasons)


@pytest.mark.parametrize(
    "sentence",
    [
        f"{LISTING_NAME} یک کافه در محله بازار است [1].",
        f"نشانی {LISTING_NAME} در محله بازار، خیابان کارگر، پلاک 13 قرار دارد [1].",
        f"شماره تماس {LISTING_NAME} 026-5550169 است [1].",
        f"امتیاز {LISTING_NAME} ۴٫۲ است [1].",
        f"محدوده قیمت {LISTING_NAME} متوسط است [1].",
        f"{LISTING_NAME} خدمات قهوه و کتاب ارائه می‌دهد [1].",
        f"{LISTING_NAME} دارای 2 خدمت است [1].",
    ],
)
def test_guard_supports_valid_listing_claims(sentence: str):
    verdict, reasons = deterministic_verdict(sentence, [make_source(LISTING_FIELDS)])
    assert verdict == "supported", reasons
    assert all(reason.startswith("verified:") for reason in reasons)


def test_guard_supports_negative_availability_when_out_of_stock():
    fields = {**PART_FIELDS, "stock": 0, "in_stock": False}
    source = make_source(fields)
    verdict, reasons = deterministic_verdict(
        f"{PART_NAME} در حال حاضر موجودی ندارد [1].", [source]
    )
    assert verdict == "supported"
    assert "verified:availability" in reasons


@pytest.mark.parametrize(
    ("sentence", "reason"),
    [
        (f"قیمت فروش {PART_NAME} ۱۳٬۰۰۰ تومان است [1].", "price_mismatch"),
        (f"قفسه A-09 مخصوص {PART_NAME} است [1].", "shelf_mismatch"),
        (
            f"{PART_NAME} با کد LM7812 در قفسه A-03 قرار دارد [1].",
            "code_mismatch",
        ),
        (f"{PART_NAME} در دسته خازن قرار می‌گیرد [1].", "category_mismatch"),
        (
            f"از {PART_NAME} به کد LM7805 3 عدد موجود است [1].",
            "stock_mismatch",
        ),
        (f"{PART_NAME} در حال حاضر موجودی ندارد [1].", "availability_negation"),
        (
            f"{PART_NAME} از برند Siemens و در بسته بندی TO-220 عرضه می‌شود [1].",
            "brand_mismatch",
        ),
        (
            f"{PART_NAME} از برند Texas Instruments و در بسته بندی TO-3 عرضه می‌شود [1].",
            "package_mismatch",
        ),
    ],
)
def test_guard_detects_part_contradictions(sentence: str, reason: str):
    verdict, reasons = deterministic_verdict(sentence, [make_source(PART_FIELDS)])
    assert verdict == "contradicted"
    assert reason in reasons


@pytest.mark.parametrize(
    ("sentence", "reason"),
    [
        (
            f"{LISTING_NAME} یک رستوران در محله بازار است [1].",
            "category_mismatch",
        ),
        (
            f"{LISTING_NAME} در محله خیابان امام قرار دارد [1].",
            "neighborhood_mismatch",
        ),
        (
            f"{LISTING_NAME} در محله بازار نیست [1].",
            "neighborhood_negation",
        ),
        (
            f"شماره تماس {LISTING_NAME} 026-5550000 است [1].",
            "phone_mismatch",
        ),
        (f"امتیاز {LISTING_NAME} 4.9 است [1].", "rating_mismatch"),
        (
            f"محدوده قیمت {LISTING_NAME} ارزان است [1].",
            "price_range_mismatch",
        ),
        (
            f"نشانی {LISTING_NAME} در محله بازار، خیابان دیگر، پلاک 99 قرار دارد [1].",
            "address_mismatch",
        ),
        (f"{LISTING_NAME} دارای 3 خدمت است [1].", "services_count_mismatch"),
    ],
)
def test_guard_detects_listing_contradictions(sentence: str, reason: str):
    verdict, reasons = deterministic_verdict(sentence, [make_source(LISTING_FIELDS)])
    assert verdict == "contradicted"
    assert reason in reasons


def test_guard_detects_positive_availability_for_out_of_stock_part():
    fields = {**PART_FIELDS, "stock": 0, "in_stock": False}
    verdict, reasons = deterministic_verdict(
        f"{PART_NAME} در حال حاضر موجود است [1].", [make_source(fields)]
    )
    assert verdict == "contradicted"
    assert "availability" in reasons


def test_guard_marks_uncited_invalid_wrong_subject_and_additions_not_entailed():
    source = make_source(PART_FIELDS)
    assert deterministic_verdict(
        f"قیمت فروش {PART_NAME} 12,000 تومان است.", [source]
    ) == ("not_entailed", ["no_valid_citation"])
    assert deterministic_verdict(
        f"قیمت فروش {PART_NAME} 12,000 تومان است [2].", [source]
    ) == ("not_entailed", ["no_valid_citation"])
    verdict, reasons = deterministic_verdict(
        "خازن الکترولیتی 100 میکروفاراد موجود است [1].", [source]
    )
    assert verdict == "not_entailed"
    assert reasons == ["wrong_subject_or_citation"]
    verdict, reasons = deterministic_verdict(
        f"قیمت فروش {PART_NAME} 12,000 تومان است و گارانتی دارد [1].", [source]
    )
    assert verdict == "not_entailed"
    assert "unsupported_addition:گارانتی" in reasons
    verdict, reasons = deterministic_verdict(
        f"{PART_NAME} با کد LM7805 در قفسه A-03 است و دارای گارانتی دو ساله است [1].",
        [source],
    )
    assert verdict == "not_entailed"
    assert "unsupported_addition:گارانتی" in reasons
    verdict, reasons = deterministic_verdict(
        f"{PART_NAME} ضداستاتیک است [1].", [source]
    )
    assert verdict == "not_entailed"
    assert "unsupported_addition:ضداستاتیک" in reasons


def test_restricted_fields_are_filtered_and_never_verify_claims():
    fields = {key: value for key, value in PART_FIELDS.items() if key != "sale_price"}
    source = make_source(fields)
    evidence = source_evidence(source)
    assert "purchase_price" not in evidence
    assert "9000" not in evidence
    assert "purchase_price" not in filtered_fields(source)
    verdict, reasons = deterministic_verdict(
        f"قیمت خرید {PART_NAME} ۹٬۰۰۰ تومان است [1].", [source]
    )
    assert verdict == "not_entailed"
    assert reasons == ["unverified_claim:price"]
    # Custom restricted fields are also removed from evidence and guard input.
    source = make_source(PART_FIELDS)
    evidence = source_evidence(source, restricted_fields=("sale_price",))
    assert "sale_price" not in evidence
    assessment = assess_sentence(
        f"قیمت فروش {PART_NAME} 12,000 تومان است [1].",
        [source],
        restricted_fields=("sale_price",),
    )
    assert assessment.verdict == "not_entailed"


def test_verifier_sentence_contract_splits_sentences_and_keeps_inputs():
    sources = [make_source(PART_FIELDS)]
    before = copy.deepcopy(sources[0].fields)
    text = (
        f"قیمت فروش {PART_NAME} 12000 تومان است [1]. "
        f"قیمت فروش {PART_NAME} 13000 تومان است [1]. "
        "این جمله بدون ارجاع است."
    )
    payload = AnswerPayload(
        query="قیمت؟",
        status="ok",
        answer=text,
        provider="none",
        citations=[],
        sources=sources,
    )
    results = verify_answer(payload, model_name="")
    assert len(results) == 3
    assert results[0]["sentence_index"] == 0
    assert results[0]["verdict"] == "supported"
    assert results[0]["citations"] == [1]
    assert results[0]["source_verdicts"][0]["source_index"] == 1
    assert results[1]["verdict"] == "contradicted"
    assert results[2]["verdict"] == "not_entailed"
    assert results[2]["source_verdicts"] == []
    assert "no_valid_citation" in results[2]["reasons"]
    assert sources[0].fields == before
    assert payload.answer == text


def test_verifier_skips_non_ok_answers_and_accepts_string_input():
    verdict = verify_answer(
        f"قیمت فروش {PART_NAME} 12000 تومان است [1].",
        [make_source(PART_FIELDS)],
        model_name="",
    )
    assert verdict[0]["verdict"] == "supported"
    refused = AnswerPayload(
        query="سوال",
        status="i_dont_know",
        answer="",
        provider="none",
        citations=[],
        sources=[],
    )
    assert verify_answer(refused, model_name="") == []
    assert Verifier().verify_answer(refused) == []


def test_nli_paths_per_source_aggregation_thresholds_and_guard_override():
    part = make_source(PART_FIELDS, index=1)
    listing = make_source(LISTING_FIELDS, index=2)
    sources = [part, listing]

    def responder(premise: str, _claim: str):
        if "LM7805" in premise:
            return probabilities(0.9, 0.05, 0.05)
        return probabilities(0.1, 0.1, 0.8)

    classifier = FakeClassifier(responder)
    sentence = f"{PART_NAME} کیفیت ساخت بالایی دارد [1] [2]."
    separate = Verifier(classifier, aggregation="separate")
    result = separate.verify_sentence(0, sentence, sources)
    assert result["verdict"] == "supported"
    assert result["score"] == 0.9
    assert [item["source_index"] for item in result["source_verdicts"]] == [1, 2]
    assert [item["verdict"] for item in result["source_verdicts"]] == [
        "supported",
        "contradicted",
    ]
    assert len(classifier.calls) == 1
    assert len(classifier.calls[0]) == 2
    assert "nli:separate" in result["reasons"]

    classifier = FakeClassifier(responder)
    concatenated = Verifier(classifier, aggregation="concatenated")
    result = concatenated.verify_sentence(0, sentence, sources)
    assert result["verdict"] == "supported"
    assert len(classifier.calls) == 1
    assert len(classifier.calls[0]) == 1
    assert " | " in classifier.calls[0][0][0]
    assert "nli:concatenated" in result["reasons"]

    # A deterministic mismatch overrides NLI without calling the model.
    classifier = FakeClassifier(responder)
    verifier = Verifier(classifier)
    guarded = verifier.verify_sentence(
        0,
        f"قیمت فروش {PART_NAME} 13000 تومان است [1].",
        sources,
    )
    assert guarded["verdict"] == "contradicted"
    assert guarded["score"] == 1.0
    assert classifier.calls == []

    # Uncited sentences stay explicitly not_entailed.
    classifier = FakeClassifier(responder)
    result = Verifier(classifier).verify_sentence(0, "جمله بدون ارجاع", sources)
    assert result["verdict"] == "not_entailed"
    assert result["source_verdicts"] == []
    assert classifier.calls == []


def test_nli_label_and_aggregation_thresholds():
    assert nli_label(probabilities(0.4, 0.25, 0.35)) == "not_entailed"
    assert nli_label(probabilities(0.4, 0.25, 0.35), entailment_threshold=0.3) == (
        "supported"
    )
    assert (
        nli_label(probabilities(0.3, 0.2, 0.5), contradiction_threshold=0.6)
        == "not_entailed"
    )
    assert aggregate_nli([]) == ("not_entailed", 0.0)
    assert aggregate_nli(
        [
            probabilities(0.1, 0.8, 0.1),
            probabilities(0.6, 0.2, 0.2),
        ]
    ) == ("supported", 0.6)
    assert aggregate_nli(
        [
            probabilities(0.1, 0.8, 0.1),
            probabilities(0.1, 0.1, 0.55),
        ]
    ) == ("contradicted", 0.55)


def test_no_silent_fallback_for_unknown_or_missing_models(tmp_path: Path):
    assert create_verifier(model_name="").model_id == "deterministic"
    assert create_verifier(model_name="deterministic").model_id == "deterministic"
    with pytest.raises(ValueError):
        create_verifier(model_name="unknown/model")
    with pytest.raises(ValueError):
        OnnxNliClassifier("unknown/model", cache_dir=tmp_path)
    for model_name in NLI_MODEL_SPECS:
        with pytest.raises(FileNotFoundError):
            create_verifier(model_name=model_name, cache_dir=tmp_path)
    with pytest.raises(ValueError):
        Verifier(aggregation="average")
