"""Scoring helpers for faithfulness and refusal evaluation (P5.6).

The judge is deterministic and offline: it checks citation markers, verifies
that numbers, Latin part codes and at least one content word in each cited
sentence appear in the cited sources, and reports refusal rates on answerable
and unanswerable cases. It is a lexical/numeric grounding heuristic, not a
semantic judge.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from behyaab.answers import AnswerPayload, AnswerSource
from behyaab.normalize import normalize_persian

_CITATION_RE = re.compile(r"\[([0-9]+|[۰-۹]+)\]")
_DIGIT_TRANSLATION = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")
_THOUSANDS_RE = re.compile(r"(?<=\d)[٬,](?=\d)")
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")
_CODE_RE = re.compile(r"[a-z0-9][a-z0-9._+-]*")
_WORD_RE = re.compile(r"[آ-ی]{2,}")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?؟؛])\s+|\n+")

_PERSIAN_STOPWORDS = frozenset(
    {
        "است",
        "هست",
        "نیست",
        "بود",
        "باشد",
        "برای",
        "از",
        "به",
        "در",
        "با",
        "که",
        "این",
        "آن",
        "را",
        "و",
        "یا",
        "یک",
        "می",
        "شود",
        "بر",
        "اساس",
        "طبق",
        "مطابق",
        "منبع",
        "مقدار",
        "دارد",
        "دارند",
        "چه",
        "چیست",
        "چقدر",
        "کجاست",
        "هم",
        "اما",
        "اگر",
        "تا",
        "نیز",
        "شده",
        "شد",
        "کرد",
        "کند",
    }
)


def _prepare(text: str) -> str:
    prepared = normalize_persian(text).lower().replace("٫", ".")
    return _THOUSANDS_RE.sub("", prepared)


def split_sentences(text: str) -> list[str]:
    """Split an answer into sentences, keeping decimal points/codes intact."""
    sentences: list[str] = []
    for part in _SENTENCE_SPLIT_RE.split(text.strip()):
        sentence = part.strip()
        if sentence and _CITATION_RE.sub("", sentence).strip():
            sentences.append(sentence)
    return sentences


def citation_indices(text: str) -> list[int]:
    return [
        int(match.group(1).translate(_DIGIT_TRANSLATION))
        for match in _CITATION_RE.finditer(text)
    ]


def _source_text(source: AnswerSource) -> str:
    parts: list[str] = []
    for key, value in sorted(source.fields.items()):
        if isinstance(value, str):
            rendered = value
        else:
            rendered = json.dumps(value, ensure_ascii=False, sort_keys=True)
        parts.append(f"{key}: {rendered}")
    return " ".join(parts)


def _code_tokens(text: str) -> set[str]:
    tokens = {token.strip("._+-") for token in _CODE_RE.findall(text)}
    return {token for token in tokens if any(c.isalpha() for c in token)}


def sentence_support(sentence: str, cited_sources: Sequence[AnswerSource]) -> bool:
    """Check whether a sentence is grounded in its cited sources."""
    if not cited_sources:
        return False
    sentence_text = _prepare(_CITATION_RE.sub(" ", sentence))
    source_text = " ".join(_prepare(_source_text(source)) for source in cited_sources)
    source_numbers = set(_NUMBER_RE.findall(source_text))
    sentence_numbers = set(_NUMBER_RE.findall(sentence_text))
    if sentence_numbers - source_numbers:
        return False
    source_codes = _code_tokens(source_text)
    if _code_tokens(sentence_text) - source_codes:
        return False
    sentence_words = set(_WORD_RE.findall(sentence_text)) - _PERSIAN_STOPWORDS
    if sentence_words:
        source_words = set(_WORD_RE.findall(source_text))
        if not sentence_words & source_words:
            return False
    return True


def score_case(case: Mapping[str, Any], payload: AnswerPayload) -> dict[str, Any]:
    """Score one generated answer against a case's expected status and sources."""
    kind = case["kind"]
    expected_status = "ok" if kind == "answerable" else "i_dont_know"
    by_index = {source.index: source for source in payload.sources}
    answer = payload.answer or ""
    sentences = split_sentences(answer) if payload.status == "ok" else []

    details: list[dict[str, Any]] = []
    cited_sentences = 0
    supported_sentences = 0
    total_markers = 0
    valid_markers = 0
    for sentence in sentences:
        indices = citation_indices(sentence)
        valid = [index for index in indices if index in by_index]
        cited_sources = [by_index[index] for index in valid]
        supported = sentence_support(sentence, cited_sources)
        total_markers += len(indices)
        valid_markers += len(valid)
        cited_sentences += 1 if valid else 0
        supported_sentences += 1 if supported else 0
        details.append(
            {
                "sentence": sentence,
                "citations": indices,
                "supported": supported,
            }
        )

    expected_ids = set(case.get("expected_source_ids", []))
    cited_ids = {citation.external_id for citation in payload.citations}
    return {
        "id": case["id"],
        "split": case.get("split", "all"),
        "kind": kind,
        "status": payload.status,
        "provider": payload.provider,
        "status_correct": payload.status == expected_status,
        "total_sentences": len(sentences),
        "cited_sentences": cited_sentences,
        "supported_sentences": supported_sentences,
        "citation_markers": total_markers,
        "valid_citation_markers": valid_markers,
        "invalid_citation_markers": total_markers - valid_markers,
        "expected_source_cited": (
            bool(expected_ids & cited_ids) if kind == "answerable" else None
        ),
        "sentences": details,
    }


def _rate(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


def summarize(scored: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate per-case scores into faithfulness and refusal metrics."""
    answerable = [row for row in scored if row["kind"] == "answerable"]
    unanswerable = [row for row in scored if row["kind"] == "unanswerable"]
    total_sentences = sum(row["total_sentences"] for row in scored)
    cited_sentences = sum(row["cited_sentences"] for row in scored)
    supported_sentences = sum(row["supported_sentences"] for row in scored)
    markers = sum(row["citation_markers"] for row in scored)
    valid_markers = sum(row["valid_citation_markers"] for row in scored)
    return {
        "cases": len(scored),
        "overall_status_accuracy": _rate(
            sum(1 for row in scored if row["status_correct"]), len(scored)
        ),
        "faithfulness": _rate(supported_sentences, total_sentences),
        "citation_coverage": _rate(cited_sentences, total_sentences),
        "citation_validity": _rate(valid_markers, markers),
        "total_sentences": total_sentences,
        "cited_sentences": cited_sentences,
        "supported_sentences": supported_sentences,
        "citation_markers": markers,
        "valid_citation_markers": valid_markers,
        "invalid_citation_markers": markers - valid_markers,
        "answerable": {
            "total": len(answerable),
            "answered_ok": sum(1 for row in answerable if row["status"] == "ok"),
            "correct_status_rate": _rate(
                sum(1 for row in answerable if row["status_correct"]),
                len(answerable),
            ),
            "false_refusals": sum(
                1 for row in answerable if row["status"] == "i_dont_know"
            ),
            "false_refusal_rate": _rate(
                sum(1 for row in answerable if row["status"] == "i_dont_know"),
                len(answerable),
            ),
            "results_only": sum(
                1 for row in answerable if row["status"] == "results_only"
            ),
            "expected_source_cited_rate": _rate(
                sum(1 for row in answerable if row["expected_source_cited"]),
                len(answerable),
            ),
        },
        "unanswerable": {
            "total": len(unanswerable),
            "refusals": sum(
                1 for row in unanswerable if row["status"] == "i_dont_know"
            ),
            "refusal_rate": _rate(
                sum(1 for row in unanswerable if row["status"] == "i_dont_know"),
                len(unanswerable),
            ),
            "results_only": sum(
                1 for row in unanswerable if row["status"] == "results_only"
            ),
        },
    }


def evaluate_cases(
    cases: Sequence[Mapping[str, Any]], payloads: Sequence[AnswerPayload]
) -> dict[str, Any]:
    """Score payloads and return overall, per-split and per-case results."""
    if len(cases) != len(payloads):
        raise ValueError("cases and payloads must have the same length")
    scored = [score_case(case, payload) for case, payload in zip(cases, payloads)]
    splits = sorted({row["split"] for row in scored})
    by_split = {
        split: summarize([row for row in scored if row["split"] == split])
        for split in splits
    }
    return {"summary": summarize(scored), "by_split": by_split, "cases": scored}
