"""Tests for surface-form question variants (P4.2)."""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS_PATH = ROOT / "benchmarks" / "data" / "retrieval_questions.json"
VARIANTS_PATH = ROOT / "benchmarks" / "data" / "retrieval_variants.json"
STYLES = ("formal", "colloquial", "finglish", "typo", "zwnj")


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_variants_cover_every_base_question_and_style():
    base_questions = load_json(QUESTIONS_PATH)["questions"]
    data = load_json(VARIANTS_PATH)
    variants = data["variants"]
    assert tuple(data["styles"]) == STYLES
    assert data["count"] == len(variants) == len(base_questions) * len(STYLES)

    by_base: dict[str, dict[str, dict]] = {}
    for variant in variants:
        by_base.setdefault(variant["base_id"], {})[variant["style"]] = variant

    assert len(by_base) == len(base_questions)
    for question in base_questions:
        styles = by_base[question["id"]]
        assert set(styles) == set(STYLES)
        for style, variant in styles.items():
            assert variant["id"] == f"{question['id']}-{style}"
            assert variant["domain"] == question["domain"]
            assert variant["split"] == question["split"]
            assert variant["gold"] == question["gold"]

    ids = [variant["id"] for variant in variants]
    assert len(ids) == len(set(ids))
    counts = Counter(variant["style"] for variant in variants)
    assert all(counts[style] == len(base_questions) for style in STYLES)


def test_variants_are_surface_changes_with_same_gold():
    base_questions = {
        question["id"]: question for question in load_json(QUESTIONS_PATH)["questions"]
    }
    variants = load_json(VARIANTS_PATH)["variants"]
    for variant in variants:
        base_query = base_questions[variant["base_id"]]["query"]
        query = variant["query"]
        assert query.strip()
        if variant["style"] == "formal":
            assert query == base_query
        else:
            assert query != base_query
        if variant["style"] == "finglish":
            assert not re.search(r"[\u0600-\u06FF\u200c]", query)
        if variant["style"] == "zwnj":
            assert "\u200c" in query or "\u200c" in base_query
