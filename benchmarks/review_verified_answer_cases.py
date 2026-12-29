"""Review tooling for the P10.2 Persian claim/evidence dataset.

Commands:
    export   write a blind reviewer workbook (no candidate or existing labels)
    import   merge a filled workbook into the dataset JSON
    report   print progress, agreement and unresolved disagreements
    validate check schema, labels, splits and (optionally) completed review

Example human-review cycle:
    PYTHONPATH=src python benchmarks/review_verified_answer_cases.py export \
        --reviewer reviewer1 --scope all --out local-data/review/reviewer1.xlsx
    PYTHONPATH=src python benchmarks/review_verified_answer_cases.py import \
        --reviewer reviewer1 --labels local-data/review/reviewer1.xlsx

See docs/VERIFIED_ANSWERS_DATASET.md for the annotation guideline.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from behyaab.answer_dataset import (
    EXPECTED_STATUSES,
    LABELS,
    agreement_report,
    apply_reviews,
    review_progress,
    validate_dataset,
)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATASET = ROOT / "benchmarks" / "data" / "verified_answer_cases.json"

SENTENCE_HEADERS = (
    "case_id",
    "sentence_index",
    "label",
    "note",
    "sentence",
    "citations",
    "valid_citations",
    "query",
    "sources",
    "answer",
    "split",
    "domain",
    "scenario",
)
STATUS_HEADERS = (
    "case_id",
    "expected_status",
    "note",
    "query",
    "answer",
    "sources",
    "split",
    "domain",
    "scenario",
)
COLUMN_WIDTHS = {
    "case_id": 10,
    "sentence_index": 8,
    "label": 18,
    "expected_status": 16,
    "note": 28,
    "sentence": 70,
    "citations": 11,
    "valid_citations": 14,
    "query": 42,
    "sources": 75,
    "answer": 75,
    "reviews": 45,
    "split": 7,
    "domain": 18,
    "scenario": 26,
}
WRAP_HEADERS = {"sentence", "query", "sources", "answer", "reviews"}


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, dataset: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(dataset, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _render_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "، ".join(str(item) for item in value)
    return str(value)


def format_sources(sources: Sequence[Mapping[str, Any]]) -> str:
    if not sources:
        return "(no sources)"
    lines = []
    for number, source in enumerate(sources, start=1):
        fields = " · ".join(
            f"{key}: {_render_value(value)}"
            for key, value in source.get("fields", {}).items()
        )
        lines.append(f"[{number}] {source.get('external_id', '')} — {fields}")
    return "\n".join(lines)


def _reviews_text(reviews: Sequence[Mapping[str, Any]]) -> str:
    parts = []
    for review in reviews:
        note = str(review.get("note", "") or "").strip()
        suffix = f" ({note})" if note else ""
        parts.append(f"{review['reviewer']}={review['label']}{suffix}")
    return " | ".join(parts)


def _write_sheet(
    ws: Any,
    headers: Sequence[str],
    rows: Sequence[Sequence[Any]],
    *,
    label_header: str,
    allowed_labels: Sequence[str],
) -> None:
    ws.append(list(headers))
    header_fill = PatternFill("solid", fgColor="E8EDF5")
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(vertical="top", wrap_text=True)
    for row in rows:
        ws.append(list(row))
    for index, header in enumerate(headers, start=1):
        letter = get_column_letter(index)
        ws.column_dimensions[letter].width = COLUMN_WIDTHS.get(header, 16)
        if header in WRAP_HEADERS:
            for cell in ws[letter][1:]:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
    ws.freeze_panes = "A2"
    if rows:
        ws.auto_filter.ref = ws.dimensions
        label_column = get_column_letter(headers.index(label_header) + 1)
        validation = DataValidation(
            type="list",
            formula1='"' + ",".join(allowed_labels) + '"',
            allow_blank=True,
        )
        ws.add_data_validation(validation)
        validation.add(f"{label_column}2:{label_column}{len(rows) + 1}")


def _selected_cases(dataset: Mapping[str, Any], scope: str) -> list[Mapping[str, Any]]:
    cases = [case for case in dataset.get("cases", []) if isinstance(case, Mapping)]
    if scope == "all":
        return cases
    if scope == "double":
        return [case for case in cases if case.get("double_review")]
    if scope == "disagreements":
        selected = []
        for case in cases:
            sentence_disagreement = any(
                sentence.get("adjudication") is None
                and len({review["label"] for review in sentence.get("reviews", [])}) > 1
                for sentence in case.get("sentences", [])
            )
            status_disagreement = (
                case.get("status_adjudication") is None
                and len({review["label"] for review in case.get("status_reviews", [])})
                > 1
            )
            if sentence_disagreement or status_disagreement:
                selected.append(case)
        return selected
    raise ValueError(f"unknown scope: {scope}")


def build_workbook(
    dataset: Mapping[str, Any], *, reviewer: str, scope: str
) -> tuple[Workbook, dict[str, int]]:
    if scope not in ("all", "double", "disagreements"):
        raise ValueError(f"unknown scope: {scope}")
    if not reviewer.strip():
        raise ValueError("reviewer must be a non-empty string")
    cases = _selected_cases(dataset, scope)
    sentence_rows: list[list[Any]] = []
    status_rows: list[list[Any]] = []
    sentence_headers = list(SENTENCE_HEADERS)
    status_headers = list(STATUS_HEADERS)
    if scope == "disagreements":
        sentence_headers.insert(4, "reviews")
        status_headers.insert(3, "reviews")

    for case in cases:
        sources_text = format_sources(case.get("sources", []))
        status_reviews = case.get("status_reviews", [])
        if scope != "disagreements" or (
            case.get("status_adjudication") is None
            and len({review["label"] for review in status_reviews}) > 1
        ):
            row = {
                "case_id": case["id"],
                "expected_status": "",
                "note": "",
                "query": case["query"],
                "answer": case["answer"],
                "sources": sources_text,
                "split": case["split"],
                "domain": case["domain"],
                "scenario": case.get("scenario", ""),
            }
            if scope == "disagreements":
                row["reviews"] = _reviews_text(status_reviews)
            status_rows.append([row[header] for header in status_headers])
        for sentence in case.get("sentences", []):
            reviews = sentence.get("reviews", [])
            if scope == "disagreements" and not (
                sentence.get("adjudication") is None
                and len({review["label"] for review in reviews}) > 1
            ):
                continue
            row = {
                "case_id": case["id"],
                "sentence_index": sentence["index"],
                "label": "",
                "note": "",
                "sentence": sentence["text"],
                "citations": ",".join(str(n) for n in sentence.get("citations", [])),
                "valid_citations": ",".join(
                    str(n) for n in sentence.get("valid_citations", [])
                ),
                "query": case["query"],
                "sources": sources_text,
                "answer": case["answer"],
                "split": case["split"],
                "domain": case["domain"],
                "scenario": case.get("scenario", ""),
            }
            if scope == "disagreements":
                row["reviews"] = _reviews_text(reviews)
            sentence_rows.append([row[header] for header in sentence_headers])

    workbook = Workbook()
    readme = workbook.active
    readme.title = "readme"
    for line in (
        "Behyaab P10.2 verified-answer annotation sheet",
        f"Reviewer: {reviewer}",
        f"Scope: {scope}",
        "",
        (
            "Fill only the label column in 'sentences' and the expected_status "
            "column in 'statuses'."
        ),
        "Use the dropdown values; leave a row blank to skip it for now.",
        "Do not edit other columns. Save as .xlsx and return it for import.",
        "",
        (
            "supported: every claim is entailed by valid cited source(s); "
            "numbers/codes match after digit/number-word normalization."
        ),
        (
            "contradicted: sentence has a valid citation and explicitly conflicts "
            "with the cited source (wrong value, negation, wrong neighbour)."
        ),
        (
            "not_entailed: missing/invalid citation, wrong cited source, "
            "unsupported addition, partial support with extra claim, or unrelated subject."
        ),
        (
            "expected_status: ok if the question is answerable from the sources, "
            "i_dont_know if refusal is the right behaviour."
        ),
    ):
        readme.append([line])
    readme.column_dimensions["A"].width = 110

    sentences_ws = workbook.create_sheet("sentences")
    _write_sheet(
        sentences_ws,
        sentence_headers,
        sentence_rows,
        label_header="label",
        allowed_labels=LABELS,
    )
    statuses_ws = workbook.create_sheet("statuses")
    _write_sheet(
        statuses_ws,
        status_headers,
        status_rows,
        label_header="expected_status",
        allowed_labels=EXPECTED_STATUSES,
    )
    return workbook, {
        "cases": len(cases),
        "sentence_rows": len(sentence_rows),
        "status_rows": len(status_rows),
    }


def _sheet_rows(
    ws: Any,
    *,
    required_headers: Sequence[str],
) -> list[dict[str, Any]]:
    rows = ws.iter_rows(values_only=True)
    try:
        raw_headers = next(rows)
    except StopIteration:
        raise ValueError(f"sheet {ws.title!r} is empty") from None
    headers = [str(value).strip() if value is not None else "" for value in raw_headers]
    index_by_header = {header: i for i, header in enumerate(headers) if header}
    missing = [header for header in required_headers if header not in index_by_header]
    if missing:
        raise ValueError(f"sheet {ws.title!r} is missing columns: {', '.join(missing)}")
    records: list[dict[str, Any]] = []
    for row_number, raw in enumerate(rows, start=2):
        record = {"__row__": row_number}
        for header, index in index_by_header.items():
            record[header] = raw[index] if index < len(raw) else None
        records.append(record)
    return records


def read_workbook(path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    workbook = load_workbook(path, data_only=True, read_only=True)
    for sheet in ("sentences", "statuses"):
        if sheet not in workbook.sheetnames:
            raise ValueError(f"workbook is missing the {sheet!r} sheet")
    sentence_records = _sheet_rows(
        workbook["sentences"], required_headers=("case_id", "sentence_index", "label")
    )
    status_records = _sheet_rows(
        workbook["statuses"], required_headers=("case_id", "expected_status")
    )
    sentence_reviews: list[dict[str, Any]] = []
    status_reviews: list[dict[str, Any]] = []
    seen_sentences: set[tuple[str, int]] = set()
    for record in sentence_records:
        raw_label = record.get("label")
        if raw_label is None or not str(raw_label).strip():
            continue
        row_number = record["__row__"]
        case_id = str(record.get("case_id") or "").strip()
        raw_index = record.get("sentence_index")
        try:
            sentence_index = int(raw_index)
        except (TypeError, ValueError):
            raise ValueError(
                f"sentences row {row_number}: invalid sentence_index {raw_index!r}"
            ) from None
        label = str(raw_label).strip()
        if label not in LABELS:
            raise ValueError(
                f"sentences row {row_number}: invalid label {label!r}; "
                f"expected one of {', '.join(LABELS)}"
            )
        key = (case_id, sentence_index)
        if key in seen_sentences:
            raise ValueError(f"sentences row {row_number}: duplicate row for {key}")
        seen_sentences.add(key)
        sentence_reviews.append(
            {
                "case_id": case_id,
                "sentence_index": sentence_index,
                "label": label,
                "note": str(record.get("note") or ""),
            }
        )
    seen_statuses: set[str] = set()
    for record in status_records:
        raw_label = record.get("expected_status")
        if raw_label is None or not str(raw_label).strip():
            continue
        row_number = record["__row__"]
        case_id = str(record.get("case_id") or "").strip()
        label = str(raw_label).strip()
        if label not in EXPECTED_STATUSES:
            raise ValueError(
                f"statuses row {row_number}: invalid expected_status {label!r}; "
                f"expected one of {', '.join(EXPECTED_STATUSES)}"
            )
        if case_id in seen_statuses:
            raise ValueError(f"statuses row {row_number}: duplicate row for {case_id}")
        seen_statuses.add(case_id)
        status_reviews.append(
            {
                "case_id": case_id,
                "label": label,
                "note": str(record.get("note") or ""),
            }
        )
    return sentence_reviews, status_reviews


def cmd_export(args: argparse.Namespace) -> int:
    dataset = _load(Path(args.dataset))
    workbook, counts = build_workbook(dataset, reviewer=args.reviewer, scope=args.scope)
    if counts["sentence_rows"] == 0 and counts["status_rows"] == 0:
        raise SystemExit(f"no rows to export for scope {args.scope!r}")
    output = Path(args.out)
    output.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(output)
    print(
        json.dumps(
            {
                "output": str(output),
                "reviewer": args.reviewer,
                "scope": args.scope,
                **counts,
            },
            ensure_ascii=False,
        )
    )
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    dataset_path = Path(args.dataset)
    dataset = _load(dataset_path)
    sentence_reviews, status_reviews = read_workbook(Path(args.labels))
    if not sentence_reviews and not status_reviews:
        raise SystemExit("workbook has no labelled rows")
    try:
        result = apply_reviews(
            dataset,
            reviewer=args.reviewer,
            sentence_reviews=sentence_reviews,
            status_reviews=status_reviews,
            adjudicate=args.adjudicate,
        )
    except ValueError as error:
        raise SystemExit(str(error)) from None
    issues = validate_dataset(dataset)
    if issues:
        print(
            json.dumps(
                {"output": None, "validation_issues": issues},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1
    output = Path(args.out) if args.out else dataset_path
    _write(output, dataset)
    print(
        json.dumps(
            {
                **result,
                "output": str(output),
                "validation_issues": issues,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    dataset = _load(Path(args.dataset))
    report = agreement_report(dataset)
    report["validation_issues"] = validate_dataset(dataset)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    dataset = _load(Path(args.dataset))
    issues = validate_dataset(dataset, require_reviewed=args.require_reviewed)
    print(
        json.dumps(
            {
                "valid": not issues,
                "require_reviewed": args.require_reviewed,
                "issues": issues,
                "progress": review_progress(dataset),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 1 if issues else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    dataset_help = (
        "dataset JSON path (default: benchmarks/data/verified_answer_cases.json)"
    )

    def add_dataset(subparser: argparse.ArgumentParser) -> None:
        subparser.add_argument(
            "--dataset", default=str(DEFAULT_DATASET), help=dataset_help
        )

    export = subparsers.add_parser("export", help="write a reviewer workbook")
    add_dataset(export)
    export.add_argument("--reviewer", required=True)
    export.add_argument(
        "--scope",
        choices=("all", "double", "disagreements"),
        default="all",
    )
    export.add_argument("--out", required=True)
    export.set_defaults(func=cmd_export)

    import_cmd = subparsers.add_parser(
        "import", help="merge a filled reviewer workbook"
    )
    add_dataset(import_cmd)
    import_cmd.add_argument("--reviewer", required=True)
    import_cmd.add_argument("--labels", required=True)
    import_cmd.add_argument("--out", default=None)
    import_cmd.add_argument("--adjudicate", action="store_true")
    import_cmd.set_defaults(func=cmd_import)

    report = subparsers.add_parser("report", help="print agreement report")
    add_dataset(report)
    report.add_argument("--output", default=None)
    report.set_defaults(func=cmd_report)

    validate = subparsers.add_parser("validate", help="validate the dataset")
    add_dataset(validate)
    validate.add_argument("--require-reviewed", action="store_true")
    validate.set_defaults(func=cmd_validate)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
