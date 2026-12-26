"""Tests for the synthetic Persian retrieval question set (P4.1)."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from behyaab.catalogue import generate_rows

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS_PATH = ROOT / "benchmarks" / "data" / "retrieval_questions.json"
LISTINGS_PATH = ROOT / "benchmarks" / "data" / "business_listings.json"


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_question_set_has_both_domains_and_stratified_splits():
    data = load_json(QUESTIONS_PATH)
    questions = data["questions"]
    assert len(questions) >= 200
    counts = Counter((q["domain"], q["split"]) for q in questions)
    assert counts[("parts", "dev")] >= 50
    assert counts[("parts", "test")] >= 50
    assert counts[("business_listings", "dev")] >= 50
    assert counts[("business_listings", "test")] >= 50
    assert {q["split"] for q in questions} == {"dev", "test"}

    ids = [q["id"] for q in questions]
    queries = [q["query"] for q in questions]
    assert len(ids) == len(set(ids))
    assert len(queries) == len(set(queries))
    assert all(q["query"].strip() for q in questions)


def test_every_question_has_valid_unique_gold_results():
    data = load_json(QUESTIONS_PATH)
    questions = data["questions"]
    listings = load_json(LISTINGS_PATH)["listings"]
    catalogue_ids = {row["external_id"] for row in generate_rows()}
    listing_ids = {item["id"] for item in listings}

    for question in questions:
        gold = question["gold"]
        assert gold, question["id"]
        assert len(gold) == len(set(gold)), question["id"]
        if question["domain"] == "parts":
            assert set(gold) <= catalogue_ids, question["id"]
        elif question["domain"] == "business_listings":
            assert set(gold) <= listing_ids, question["id"]
        else:
            raise AssertionError(f"unknown domain: {question['domain']}")


def test_business_listings_corpus_shape():
    data = load_json(LISTINGS_PATH)
    listings = data["listings"]
    assert data["count"] == len(listings) >= 100
    ids = [item["id"] for item in listings]
    assert len(ids) == len(set(ids))
    assert len({item["id"] for item in listings}) == len(listings)
    categories = {item["category"] for item in listings}
    assert len(categories) >= 10
    neighborhoods = {item["neighborhood"] for item in listings}
    assert len(neighborhoods) >= 5
    for item in listings:
        assert item["name"] and item["description"] and item["address"]
        assert item["services"]
        assert item["category"] in item["description"]
