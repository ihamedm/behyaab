"""Tests for the P10.2 Persian claim/evidence dataset and review tooling."""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from openpyxl import load_workbook

from behyaab.answer_dataset import (
    LABELS,
    agreement_report,
    validate_dataset,
)

ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "benchmarks" / "data" / "verified_answer_cases.json"


def load_benchmark(name: str, filename: str) -> Any:
    path = ROOT / "benchmarks" / filename
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


generator = load_benchmark(
    "generate_verified_answer_cases", "generate_verified_answer_cases.py"
)
review = load_benchmark(
    "review_verified_answer_cases", "review_verified_answer_cases.py"
)


def load_dataset() -> dict[str, Any]:
    return json.loads(DATA_PATH.read_text(encoding="utf-8"))


def tiny_dataset() -> dict[str, Any]:
    full = load_dataset()
    selected: list[dict[str, Any]] = []
    predicates = (
        lambda case: (
            case["double_review"] and case["status"] == "ok" and case["sentences"]
        ),
        lambda case: (
            not case["double_review"] and case["status"] == "ok" and case["sentences"]
        ),
        lambda case: case["double_review"] and case["status"] != "ok",
    )
    for predicate in predicates:
        case = next(
            item
            for item in full["cases"]
            if predicate(item)
            and all(item["id"] != chosen["id"] for chosen in selected)
        )
        selected.append(copy.deepcopy(case))
    subset = {
        key: copy.deepcopy(value) for key, value in full.items() if key != "cases"
    }
    subset["cases"] = selected
    subset["review_status"] = "candidate"
    return subset


def fill_workbook_from_candidates(
    path: Path,
    dataset: dict[str, Any],
    *,
    sentence_overrides: dict[tuple[str, int], str] | None = None,
    status_overrides: dict[str, str] | None = None,
) -> None:
    sentence_labels = {
        (case["id"], sentence["index"]): sentence["candidate_label"]
        for case in dataset["cases"]
        for sentence in case["sentences"]
    }
    status_labels = {
        case["id"]: case["candidate_expected_status"] for case in dataset["cases"]
    }
    workbook = load_workbook(path)
    ws = workbook["sentences"]
    headers = {cell.value: cell.column for cell in ws[1]}
    for row in range(2, ws.max_row + 1):
        case_id = ws.cell(row=row, column=headers["case_id"]).value
        index = ws.cell(row=row, column=headers["sentence_index"]).value
        key = (case_id, index)
        label = (sentence_overrides or {}).get(key, sentence_labels[key])
        ws.cell(row=row, column=headers["label"], value=label)
        ws.cell(row=row, column=headers["note"], value="checked")
    ws = workbook["statuses"]
    headers = {cell.value: cell.column for cell in ws[1]}
    for row in range(2, ws.max_row + 1):
        case_id = ws.cell(row=row, column=headers["case_id"]).value
        label = (status_overrides or {}).get(case_id, status_labels[case_id])
        ws.cell(row=row, column=headers["expected_status"], value=label)
        ws.cell(row=row, column=headers["note"], value="checked")
    workbook.save(path)


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def test_committed_candidate_dataset_matches_generator_and_is_valid():
    dataset = load_dataset()
    assert validate_dataset(dataset) == []
    assert generator.build_dataset() == dataset
    cases = dataset["cases"]
    assert len(cases) == 240
    assert sum(len(case["sentences"]) for case in cases) == 644
    assert Counter(case["split"] for case in cases) == {"dev": 120, "test": 120}
    counts = Counter((case["split"], case["domain"]) for case in cases)
    assert len(counts) == 4
    assert all(count >= 50 for count in counts.values())
    labels = Counter(
        sentence["candidate_label"] for case in cases for sentence in case["sentences"]
    )
    assert set(labels) == set(LABELS)
    assert all(count >= 100 for count in labels.values())
    assert {case["status"] for case in cases} == {"ok", "i_dont_know"}
    assert dataset["review_status"] == "candidate"
    assert all(case["expected_status"] is None for case in cases)
    assert all(
        sentence["label"] is None for case in cases for sentence in case["sentences"]
    )
    assert sum(case["double_review"] for case in cases) >= 60
    challenges = {
        tag
        for case in cases
        for sentence in case["sentences"]
        for tag in sentence["challenges"]
    }
    assert {
        "negation",
        "number_words",
        "persian_digits",
        "decimal_rating",
        "latin_code",
        "swapped_neighbor",
        "wrong_citation",
        "uncited",
        "invalid_citation",
        "partial_support",
        "unanswerable",
        "unrelated_source",
        "unsupported_addition",
        "availability",
        "multiple_sources",
    } <= challenges
    for case in cases:
        for source in case["sources"]:
            assert "purchase_price" not in source["fields"]
        for sentence in case["sentences"]:
            assert sentence["start"] < sentence["end"]


def test_validation_catches_schema_split_and_review_problems():
    dataset = load_dataset()
    assert any(
        "not fully human-reviewed" in issue
        for issue in validate_dataset(dataset, require_reviewed=True)
    )

    restricted = copy.deepcopy(dataset)
    restricted["cases"][0]["sources"][0]["fields"]["purchase_price"] = 1000
    assert any(
        "restricted fields present" in issue for issue in validate_dataset(restricted)
    )

    leak = copy.deepcopy(dataset)
    dev_source_id = next(
        case["sources"][0]["external_id"]
        for case in leak["cases"]
        if case["split"] == "dev" and case["sources"]
    )
    test_case = next(
        case for case in leak["cases"] if case["split"] == "test" and case["sources"]
    )
    test_case["sources"][0]["external_id"] = dev_source_id
    assert any("source ids leaked" in issue for issue in validate_dataset(leak))

    bad_offsets = copy.deepcopy(dataset)
    bad_offsets["cases"][0]["sentences"][0]["start"] += 1
    assert any(
        "start/end do not match" in issue for issue in validate_dataset(bad_offsets)
    )

    bad_status = copy.deepcopy(dataset)
    bad_status["cases"][0]["expected_status"] = "ok"
    assert any(
        "expected_status does not match reviews" in issue
        for issue in validate_dataset(bad_status)
    )


def test_generator_refuses_to_overwrite_reviewed_dataset(tmp_path, monkeypatch):
    dataset = tiny_dataset()
    dataset["review_status"] = "partial"
    path = tmp_path / "reviewed.json"
    path.write_text(json.dumps(dataset, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        ["generate_verified_answer_cases.py", "--output", str(path)],
    )
    with pytest.raises(SystemExit, match="refusing to overwrite"):
        generator.main()


def test_review_export_import_adjudication_flow(tmp_path, capsys):
    dataset = tiny_dataset()
    assert validate_dataset(dataset) == []
    data_path = tmp_path / "dataset.json"
    data_path.write_text(json.dumps(dataset, ensure_ascii=False), encoding="utf-8")

    alice_xlsx = tmp_path / "alice.xlsx"
    code = review.main(
        [
            "export",
            "--dataset",
            str(data_path),
            "--reviewer",
            "alice",
            "--scope",
            "all",
            "--out",
            str(alice_xlsx),
        ]
    )
    assert code == 0
    capsys.readouterr()
    workbook = load_workbook(alice_xlsx)
    assert workbook.sheetnames == ["readme", "sentences", "statuses"]
    sentences_ws = workbook["sentences"]
    headers = [cell.value for cell in sentences_ws[1]]
    assert "candidate_label" not in headers
    assert "candidate_expected_status" not in headers
    assert "reviews" not in headers
    label_column = headers.index("label") + 1
    assert all(
        sentences_ws.cell(row=row, column=label_column).value in (None, "")
        for row in range(2, sentences_ws.max_row + 1)
    )
    expected_sentences = sum(len(case["sentences"]) for case in dataset["cases"])
    assert sentences_ws.max_row - 1 == expected_sentences
    assert workbook["statuses"].max_row - 1 == len(dataset["cases"])

    fill_workbook_from_candidates(alice_xlsx, dataset)
    assert (
        review.main(
            [
                "import",
                "--dataset",
                str(data_path),
                "--reviewer",
                "alice",
                "--labels",
                str(alice_xlsx),
            ]
        )
        == 0
    )
    capsys.readouterr()
    after_alice = read_json(data_path)
    assert after_alice["review_status"] == "partial"
    assert validate_dataset(after_alice) == []
    assert validate_dataset(after_alice, require_reviewed=True)

    bob_xlsx = tmp_path / "bob.xlsx"
    assert (
        review.main(
            [
                "export",
                "--dataset",
                str(data_path),
                "--reviewer",
                "bob",
                "--scope",
                "double",
                "--out",
                str(bob_xlsx),
            ]
        )
        == 0
    )
    capsys.readouterr()
    double_cases = [case for case in dataset["cases"] if case["double_review"]]
    double_ok = next(case for case in double_cases if case["sentences"])
    disputed_key = (double_ok["id"], double_ok["sentences"][0]["index"])
    disputed_label = next(
        label
        for label in LABELS
        if label != double_ok["sentences"][0]["candidate_label"]
    )
    disputed_status = (
        "i_dont_know" if double_ok["candidate_expected_status"] == "ok" else "ok"
    )
    fill_workbook_from_candidates(
        bob_xlsx,
        dataset,
        sentence_overrides={disputed_key: disputed_label},
        status_overrides={double_ok["id"]: disputed_status},
    )
    assert (
        review.main(
            [
                "import",
                "--dataset",
                str(data_path),
                "--reviewer",
                "bob",
                "--labels",
                str(bob_xlsx),
            ]
        )
        == 0
    )
    capsys.readouterr()
    after_bob = read_json(data_path)
    assert after_bob["review_status"] == "partial"
    assert validate_dataset(after_bob) == []
    report = agreement_report(after_bob)
    assert len(report["unresolved"]["sentences"]) == 1
    assert report["unresolved"]["sentences"][0]["case_id"] == double_ok["id"]
    assert len(report["unresolved"]["statuses"]) == 1
    assert report["unresolved"]["statuses"][0]["case_id"] == double_ok["id"]
    pair = next(
        item for item in report["pairwise"] if item["reviewers"] == ["alice", "bob"]
    )
    assert pair["sentences"]["shared"] == sum(
        len(case["sentences"]) for case in double_cases
    )
    assert pair["statuses"]["shared"] == len(double_cases)
    assert pair["sentences"]["agreement"] < 1.0
    assert pair["statuses"]["agreement"] < 1.0
    assert pair["sentences"]["cohen_kappa"] is not None

    carol_xlsx = tmp_path / "carol.xlsx"
    assert (
        review.main(
            [
                "export",
                "--dataset",
                str(data_path),
                "--reviewer",
                "carol",
                "--scope",
                "disagreements",
                "--out",
                str(carol_xlsx),
            ]
        )
        == 0
    )
    capsys.readouterr()
    disagreement_workbook = load_workbook(carol_xlsx)
    assert disagreement_workbook["sentences"].max_row == 2
    assert disagreement_workbook["statuses"].max_row == 2
    assert "reviews" in [cell.value for cell in disagreement_workbook["sentences"][1]]
    fill_workbook_from_candidates(carol_xlsx, dataset)
    assert (
        review.main(
            [
                "import",
                "--dataset",
                str(data_path),
                "--reviewer",
                "carol",
                "--labels",
                str(carol_xlsx),
                "--adjudicate",
            ]
        )
        == 0
    )
    capsys.readouterr()
    reviewed = read_json(data_path)
    assert reviewed["review_status"] == "reviewed"
    assert validate_dataset(reviewed, require_reviewed=True) == []
    final_report = agreement_report(reviewed)
    assert final_report["unresolved"] == {"sentences": [], "statuses": []}
    assert final_report["adjudicated"] == {"sentences": 1, "statuses": 1}
    assert final_report["candidate_vs_reviewed"]["sentences"]["shared"] == sum(
        len(case["sentences"]) for case in dataset["cases"]
    )

    assert (
        review.main(
            [
                "validate",
                "--dataset",
                str(data_path),
                "--require-reviewed",
            ]
        )
        == 0
    )
    capsys.readouterr()
    bad_workbook = load_workbook(bob_xlsx)
    bad_ws = bad_workbook["sentences"]
    bad_headers = {cell.value: cell.column for cell in bad_ws[1]}
    bad_ws.cell(row=2, column=bad_headers["label"], value="maybe")
    bad_path = tmp_path / "bad.xlsx"
    bad_workbook.save(bad_path)
    with pytest.raises(ValueError, match="invalid label"):
        review.read_workbook(bad_path)
