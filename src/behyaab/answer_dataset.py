"""Schema, validation and review helpers for the P10.2 dataset.

The dataset holds synthetic Persian answer cases with sentence-level
claim/evidence labels: ``supported``, ``contradicted`` and ``not_entailed``.
Generated files start with ``candidate_*`` labels and empty ``label`` /
``expected_status`` fields; only human review sets the final labels.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from itertools import combinations
from typing import Any

from behyaab.answer_eval import citation_indices, split_sentences

LABELS = ("supported", "contradicted", "not_entailed")
EXPECTED_STATUSES = ("ok", "i_dont_know")
OBSERVED_STATUSES = ("ok", "i_dont_know", "results_only")
REVIEW_STATUSES = ("candidate", "partial", "reviewed")
RESTRICTED_FIELDS = frozenset({"purchase_price"})


def _review_error(review: Any, where: str, labels: Sequence[str]) -> str | None:
    if not isinstance(review, Mapping):
        return f"{where}: review must be an object"
    reviewer = review.get("reviewer")
    if not isinstance(reviewer, str) or not reviewer.strip():
        return f"{where}: reviewer must be a non-empty string"
    label = review.get("label")
    if label not in labels:
        return f"{where}: invalid review label {label!r}"
    if not isinstance(review.get("note", ""), str):
        return f"{where}: note must be a string"
    return None


def _valid_citations(indices: Sequence[int], source_count: int) -> list[int]:
    return [
        index
        for index in dict.fromkeys(indices)
        if isinstance(index, int) and 1 <= index <= source_count
    ]


def _resolve_reviews(
    reviews: Sequence[Mapping[str, Any]],
    adjudication: Mapping[str, Any] | None,
) -> str | None:
    if adjudication is not None:
        return str(adjudication["label"])
    labels = {str(review["label"]) for review in reviews}
    return next(iter(labels)) if len(labels) == 1 else None


def _refresh_case(case: dict[str, Any]) -> None:
    for sentence in case.get("sentences", []):
        sentence["label"] = _resolve_reviews(
            sentence.get("reviews", []), sentence.get("adjudication")
        )
    case["expected_status"] = _resolve_reviews(
        case.get("status_reviews", []), case.get("status_adjudication")
    )


def _computed_review_status(dataset: Mapping[str, Any]) -> str:
    cases = dataset.get("cases", [])
    if not isinstance(cases, list) or not cases:
        return "candidate"
    has_review = False
    all_resolved = True
    for case in cases:
        if not isinstance(case, Mapping):
            return "candidate"
        required = 2 if case.get("double_review") else 1
        status_reviews = case.get("status_reviews", [])
        if status_reviews or case.get("status_adjudication"):
            has_review = True
        if (
            case.get("expected_status") is None
            or not isinstance(status_reviews, list)
            or len(status_reviews) < required
        ):
            all_resolved = False
        for sentence in case.get("sentences", []):
            if not isinstance(sentence, Mapping):
                return "candidate"
            reviews = sentence.get("reviews", [])
            if reviews or sentence.get("adjudication"):
                has_review = True
            if (
                sentence.get("label") is None
                or not isinstance(reviews, list)
                or len(reviews) < required
            ):
                all_resolved = False
    if all_resolved:
        return "reviewed"
    return "partial" if has_review else "candidate"


def validate_dataset(
    dataset: Mapping[str, Any], *, require_reviewed: bool = False
) -> list[str]:
    """Return human-readable schema/review issues; empty list means valid."""
    issues: list[str] = []
    if not isinstance(dataset, Mapping):
        return ["dataset must be a JSON object"]
    if dataset.get("version") != 1:
        issues.append("version must be 1")
    if (
        not isinstance(dataset.get("description"), str)
        or not dataset["description"].strip()
    ):
        issues.append("description must be a non-empty string")
    cases = dataset.get("cases")
    if not isinstance(cases, list) or not cases:
        issues.append("cases must be a non-empty list")
        return issues

    seen_case_ids: set[str] = set()
    ids_by_split: dict[str, set[str]] = {"dev": set(), "test": set()}
    double_count = 0
    for case_index, case in enumerate(cases):
        where = f"case[{case_index}]"
        if not isinstance(case, Mapping):
            issues.append(f"{where}: must be an object")
            continue
        case_id = case.get("id")
        if not isinstance(case_id, str) or not case_id:
            issues.append(f"{where}: id must be a non-empty string")
            case_id = f"case[{case_index}]"
        else:
            where = f"case {case_id}"
            if case_id in seen_case_ids:
                issues.append(f"{where}: duplicate id")
            seen_case_ids.add(case_id)
        split = case.get("split")
        if split not in ("dev", "test"):
            issues.append(f"{where}: split must be dev or test")
        if case.get("domain") not in ("parts", "business_listings"):
            issues.append(f"{where}: unknown domain {case.get('domain')!r}")
        if not isinstance(case.get("scenario"), str) or not case["scenario"].strip():
            issues.append(f"{where}: scenario must be a non-empty string")
        if not isinstance(case.get("query"), str) or not case["query"].strip():
            issues.append(f"{where}: query must be a non-empty string")
        if not isinstance(case.get("answer"), str) or not case["answer"].strip():
            issues.append(f"{where}: answer must be a non-empty string")
        if case.get("status") not in OBSERVED_STATUSES:
            issues.append(f"{where}: invalid status {case.get('status')!r}")
        if case.get("candidate_expected_status") not in EXPECTED_STATUSES:
            issues.append(f"{where}: invalid candidate_expected_status")
        if case.get("expected_status") not in (None, *EXPECTED_STATUSES):
            issues.append(f"{where}: invalid expected_status")
        if not isinstance(case.get("double_review"), bool):
            issues.append(f"{where}: double_review must be a boolean")
        elif case["double_review"]:
            double_count += 1

        sources = case.get("sources")
        source_count = 0
        if not isinstance(sources, list):
            issues.append(f"{where}: sources must be a list")
            sources = []
        else:
            source_ids: set[str] = set()
            for source_index, source in enumerate(sources):
                swhere = f"{where} source[{source_index}]"
                if not isinstance(source, Mapping):
                    issues.append(f"{swhere}: must be an object")
                    continue
                external_id = source.get("external_id")
                if not isinstance(external_id, str) or not external_id:
                    issues.append(f"{swhere}: external_id must be a non-empty string")
                elif external_id in source_ids:
                    issues.append(f"{swhere}: duplicate external_id {external_id}")
                else:
                    source_ids.add(external_id)
                fields = source.get("fields")
                if not isinstance(fields, Mapping) or not fields:
                    issues.append(f"{swhere}: fields must be a non-empty object")
                    continue
                bad_fields = sorted(RESTRICTED_FIELDS & set(fields))
                if bad_fields:
                    issues.append(
                        f"{swhere}: restricted fields present: {', '.join(bad_fields)}"
                    )
                if "score" in source and (
                    isinstance(source["score"], bool)
                    or not isinstance(source["score"], (int, float))
                ):
                    issues.append(f"{swhere}: score must be a number")
            source_count = len(sources)
            if split in ids_by_split:
                ids_by_split[split].update(source_ids)

        sentences = case.get("sentences")
        if not isinstance(sentences, list):
            issues.append(f"{where}: sentences must be a list")
            sentences = []
        status = case.get("status")
        if status == "ok" and not sentences:
            issues.append(f"{where}: ok answer must have sentences")
        if status != "ok" and sentences:
            issues.append(f"{where}: non-ok answer must not have sentences")
        if sentences and isinstance(case.get("answer"), str):
            joined = " ".join(
                str(s.get("text", "")) for s in sentences if isinstance(s, Mapping)
            )
            if case["answer"] != joined:
                issues.append(f"{where}: answer must equal joined sentence texts")
            split_texts = split_sentences(case["answer"])
            stored_texts = [s.get("text") for s in sentences if isinstance(s, Mapping)]
            if split_texts != stored_texts:
                issues.append(f"{where}: split_sentences(answer) != sentence texts")

        sentence_ids: set[int] = set()
        for sentence_index, sentence in enumerate(sentences):
            swhere = f"{where} sentence[{sentence_index}]"
            if not isinstance(sentence, Mapping):
                issues.append(f"{swhere}: must be an object")
                continue
            index = sentence.get("index")
            if index != sentence_index or index in sentence_ids:
                issues.append(f"{swhere}: index must match position")
            sentence_ids.add(index if isinstance(index, int) else -1)
            text = sentence.get("text")
            if not isinstance(text, str) or not text.strip():
                issues.append(f"{swhere}: text must be a non-empty string")
                text = ""
            start = sentence.get("start")
            end = sentence.get("end")
            if (
                isinstance(start, int)
                and isinstance(end, int)
                and isinstance(case.get("answer"), str)
                and case["answer"][start:end] != text
            ):
                issues.append(f"{swhere}: start/end do not match text")
            raw_citations = citation_indices(text) if text else []
            if sentence.get("citations") != raw_citations:
                issues.append(f"{swhere}: citations do not match text")
            expected_valid = _valid_citations(raw_citations, source_count)
            if sentence.get("valid_citations") != expected_valid:
                issues.append(f"{swhere}: valid_citations do not match sources")
            challenges = sentence.get("challenges")
            if not isinstance(challenges, list) or not all(
                isinstance(tag, str) and tag for tag in challenges
            ):
                issues.append(f"{swhere}: challenges must be a list of strings")
            if sentence.get("candidate_label") not in LABELS:
                issues.append(f"{swhere}: invalid candidate_label")
            if sentence.get("label") not in (None, *LABELS):
                issues.append(f"{swhere}: invalid label")
            reviews = sentence.get("reviews")
            if not isinstance(reviews, list):
                issues.append(f"{swhere}: reviews must be a list")
                reviews = []
            seen_reviewers: set[str] = set()
            for review in reviews:
                error = _review_error(review, swhere, LABELS)
                if error:
                    issues.append(error)
                    continue
                if review["reviewer"] in seen_reviewers:
                    issues.append(f"{swhere}: duplicate reviewer {review['reviewer']}")
                seen_reviewers.add(review["reviewer"])
            adjudication = sentence.get("adjudication")
            if adjudication is not None:
                error = _review_error(adjudication, f"{swhere} adjudication", LABELS)
                if error:
                    issues.append(error)
            if not any(
                error
                for error in (_review_error(r, swhere, LABELS) for r in reviews)
                if error
            ) and not (
                adjudication is not None and _review_error(adjudication, swhere, LABELS)
            ):
                expected_label = _resolve_reviews(reviews, adjudication)
                if sentence.get("label") != expected_label:
                    issues.append(f"{swhere}: label does not match reviews")

        status_reviews = case.get("status_reviews")
        if not isinstance(status_reviews, list):
            issues.append(f"{where}: status_reviews must be a list")
            status_reviews = []
        seen_status_reviewers: set[str] = set()
        for review in status_reviews:
            error = _review_error(review, f"{where} status review", EXPECTED_STATUSES)
            if error:
                issues.append(error)
                continue
            if review["reviewer"] in seen_status_reviewers:
                issues.append(
                    f"{where}: duplicate status reviewer {review['reviewer']}"
                )
            seen_status_reviewers.add(review["reviewer"])
        status_adjudication = case.get("status_adjudication")
        if status_adjudication is not None:
            error = _review_error(
                status_adjudication,
                f"{where} status adjudication",
                EXPECTED_STATUSES,
            )
            if error:
                issues.append(error)
        if not any(
            error
            for error in (
                _review_error(r, f"{where} status review", EXPECTED_STATUSES)
                for r in status_reviews
            )
            if error
        ) and not (
            status_adjudication is not None
            and _review_error(
                status_adjudication, f"{where} status review", EXPECTED_STATUSES
            )
        ):
            expected_status = _resolve_reviews(status_reviews, status_adjudication)
            if case.get("expected_status") != expected_status:
                issues.append(f"{where}: expected_status does not match reviews")

    leaked = sorted(ids_by_split["dev"] & ids_by_split["test"])
    if leaked:
        issues.append(f"source ids leaked across dev/test: {', '.join(leaked[:5])}")
    if double_count == 0:
        issues.append("at least one case must be marked double_review")
    if dataset.get("review_status") not in REVIEW_STATUSES:
        issues.append("invalid review_status")
    else:
        computed = _computed_review_status(dataset)
        if dataset["review_status"] != computed:
            issues.append(
                f"review_status is {dataset['review_status']!r} but computed {computed!r}"
            )
    if require_reviewed:
        if _computed_review_status(dataset) != "reviewed":
            issues.append("dataset is not fully human-reviewed")
        for case in cases:
            if not isinstance(case, Mapping):
                continue
            case_id = case.get("id")
            status_reviews = case.get("status_reviews")
            required = 2 if case.get("double_review") else 1
            if not isinstance(status_reviews, list) or len(status_reviews) < required:
                issues.append(
                    f"case {case_id}: needs {required} human status review(s)"
                )
            for sentence in case.get("sentences", []):
                if not isinstance(sentence, Mapping):
                    continue
                reviews = sentence.get("reviews")
                if not isinstance(reviews, list) or len(reviews) < required:
                    issues.append(
                        f"case {case_id} sentence[{sentence.get('index')}]: "
                        f"needs {required} human review(s)"
                    )
    return issues


def apply_reviews(
    dataset: dict[str, Any],
    *,
    reviewer: str,
    sentence_reviews: Sequence[Mapping[str, Any]] = (),
    status_reviews: Sequence[Mapping[str, Any]] = (),
    adjudicate: bool = False,
) -> dict[str, Any]:
    """Merge reviewer labels into a dataset and refresh resolved labels."""
    if not isinstance(reviewer, str) or not reviewer.strip():
        raise ValueError("reviewer must be a non-empty string")
    reviewer = reviewer.strip()
    cases_by_id = {case["id"]: case for case in dataset.get("cases", [])}
    for row in sentence_reviews:
        case = cases_by_id.get(row.get("case_id"))
        if case is None:
            raise ValueError(f"unknown case_id {row.get('case_id')!r}")
        index = row.get("sentence_index")
        matches = [
            sentence for sentence in case["sentences"] if sentence.get("index") == index
        ]
        if not matches:
            raise ValueError(
                f"unknown sentence_index {index!r} for case {case['id']!r}"
            )
        label = row.get("label")
        if label not in LABELS:
            raise ValueError(f"invalid label {label!r} for case {case['id']!r}")
        record = {
            "reviewer": reviewer,
            "label": label,
            "note": str(row.get("note", "") or "").strip(),
        }
        sentence = matches[0]
        if adjudicate:
            sentence["adjudication"] = record
        else:
            existing = [
                item for item in sentence["reviews"] if item.get("reviewer") == reviewer
            ]
            if existing:
                existing[0].update(record)
            else:
                sentence["reviews"].append(record)
    for row in status_reviews:
        case = cases_by_id.get(row.get("case_id"))
        if case is None:
            raise ValueError(f"unknown case_id {row.get('case_id')!r}")
        label = row.get("label")
        if label not in EXPECTED_STATUSES:
            raise ValueError(f"invalid status label {label!r} for case {case['id']!r}")
        record = {
            "reviewer": reviewer,
            "label": label,
            "note": str(row.get("note", "") or "").strip(),
        }
        if adjudicate:
            case["status_adjudication"] = record
        else:
            existing = [
                item
                for item in case["status_reviews"]
                if item.get("reviewer") == reviewer
            ]
            if existing:
                existing[0].update(record)
            else:
                case["status_reviews"].append(record)
    for case in dataset.get("cases", []):
        _refresh_case(case)
    dataset["review_status"] = _computed_review_status(dataset)
    return {
        "reviewer": reviewer,
        "sentence_rows": len(sentence_reviews),
        "status_rows": len(status_reviews),
        "adjudicate": adjudicate,
        "progress": review_progress(dataset),
    }


def review_progress(dataset: Mapping[str, Any]) -> dict[str, Any]:
    cases = dataset.get("cases", [])
    sentences = [
        sentence
        for case in cases
        for sentence in case.get("sentences", [])
        if isinstance(case, Mapping) and isinstance(sentence, Mapping)
    ]
    labelled = sum(1 for s in sentences if s.get("label") is not None)
    statuses = sum(
        1
        for c in cases
        if isinstance(c, Mapping) and c.get("expected_status") is not None
    )
    return {
        "cases": len(cases),
        "sentences": len(sentences),
        "labelled_sentences": labelled,
        "reviewed_statuses": statuses,
        "review_status": _computed_review_status(dataset),
    }


def _cohen_kappa(pairs: Sequence[tuple[str, str]]) -> float | None:
    if not pairs:
        return None
    total = len(pairs)
    observed = sum(1 for left, right in pairs if left == right) / total
    labels = sorted({label for pair in pairs for label in pair})
    left_counts = {label: sum(1 for l, _ in pairs if l == label) for label in labels}
    right_counts = {label: sum(1 for _, r in pairs if r == label) for label in labels}
    expected = sum(
        (left_counts[label] / total) * (right_counts[label] / total) for label in labels
    )
    if expected >= 1.0:
        return 1.0 if observed >= 1.0 else 0.0
    return round((observed - expected) / (1.0 - expected), 4)


def _pair_stats(pairs: Sequence[tuple[str, str]]) -> dict[str, Any]:
    if not pairs:
        return {"shared": 0, "agreement": None, "cohen_kappa": None}
    agreement = sum(1 for left, right in pairs if left == right) / len(pairs)
    return {
        "shared": len(pairs),
        "agreement": round(agreement, 4),
        "cohen_kappa": _cohen_kappa(pairs),
    }


def agreement_report(dataset: Mapping[str, Any]) -> dict[str, Any]:
    cases = [case for case in dataset.get("cases", []) if isinstance(case, Mapping)]
    sentences = [
        sentence
        for case in cases
        for sentence in case.get("sentences", [])
        if isinstance(sentence, Mapping)
    ]
    reviewer_sentences: dict[str, dict[tuple[str, int], str]] = {}
    reviewer_statuses: dict[str, dict[str, str]] = {}
    adjudicators: set[str] = set()
    for case in cases:
        for sentence in case.get("sentences", []):
            if not isinstance(sentence, Mapping):
                continue
            key = (str(case.get("id")), int(sentence.get("index", -1)))
            for review in sentence.get("reviews", []):
                reviewer_sentences.setdefault(review["reviewer"], {})[key] = review[
                    "label"
                ]
            if sentence.get("adjudication"):
                adjudicators.add(sentence["adjudication"]["reviewer"])
        for review in case.get("status_reviews", []):
            reviewer_statuses.setdefault(review["reviewer"], {})[
                str(case.get("id"))
            ] = review["label"]
        if case.get("status_adjudication"):
            adjudicators.add(case["status_adjudication"]["reviewer"])

    reviewers = sorted(set(reviewer_sentences) | set(reviewer_statuses))
    total_sentences = len(sentences)
    total_cases = len(cases)
    reviewers_summary = {}
    for reviewer in reviewers:
        s_count = len(reviewer_sentences.get(reviewer, {}))
        c_count = len(reviewer_statuses.get(reviewer, {}))
        reviewers_summary[reviewer] = {
            "sentence_reviews": s_count,
            "sentence_coverage": round(s_count / total_sentences, 4)
            if total_sentences
            else 0.0,
            "status_reviews": c_count,
            "status_coverage": round(c_count / total_cases, 4) if total_cases else 0.0,
        }

    pairwise = []
    for left, right in combinations(reviewers, 2):
        left_s = reviewer_sentences.get(left, {})
        right_s = reviewer_sentences.get(right, {})
        shared_keys = sorted(set(left_s) & set(right_s))
        sentence_pairs = [(left_s[key], right_s[key]) for key in shared_keys]
        left_c = reviewer_statuses.get(left, {})
        right_c = reviewer_statuses.get(right, {})
        shared_cases = sorted(set(left_c) & set(right_c))
        status_pairs = [(left_c[key], right_c[key]) for key in shared_cases]
        if not sentence_pairs and not status_pairs:
            continue
        pairwise.append(
            {
                "reviewers": [left, right],
                "sentences": _pair_stats(sentence_pairs),
                "statuses": _pair_stats(status_pairs),
            }
        )

    unresolved_sentences = []
    unresolved_statuses = []
    for case in cases:
        for sentence in case.get("sentences", []):
            reviews = sentence.get("reviews", [])
            if (
                sentence.get("adjudication") is None
                and len({review["label"] for review in reviews}) > 1
            ):
                unresolved_sentences.append(
                    {
                        "case_id": case.get("id"),
                        "sentence_index": sentence.get("index"),
                        "reviews": {
                            review["reviewer"]: review["label"] for review in reviews
                        },
                    }
                )
        status_reviews = case.get("status_reviews", [])
        if (
            case.get("status_adjudication") is None
            and len({review["label"] for review in status_reviews}) > 1
        ):
            unresolved_statuses.append(
                {
                    "case_id": case.get("id"),
                    "reviews": {
                        review["reviewer"]: review["label"] for review in status_reviews
                    },
                }
            )

    compared_labels = [
        (sentence["candidate_label"], sentence["label"])
        for sentence in sentences
        if sentence.get("label") is not None
    ]
    compared_statuses = [
        (str(case.get("candidate_expected_status")), str(case.get("expected_status")))
        for case in cases
        if case.get("expected_status") is not None
    ]
    label_distribution = {label: 0 for label in LABELS}
    for sentence in sentences:
        if sentence.get("label") in label_distribution:
            label_distribution[sentence["label"]] += 1
    candidate_distribution = {label: 0 for label in LABELS}
    for sentence in sentences:
        if sentence.get("candidate_label") in candidate_distribution:
            candidate_distribution[sentence["candidate_label"]] += 1
    return {
        "progress": review_progress(dataset),
        "reviewers": reviewers_summary,
        "adjudicators": sorted(adjudicators),
        "pairwise": pairwise,
        "candidate_vs_reviewed": {
            "sentences": _pair_stats(compared_labels),
            "statuses": _pair_stats(compared_statuses),
        },
        "unresolved": {
            "sentences": unresolved_sentences,
            "statuses": unresolved_statuses,
        },
        "adjudicated": {
            "sentences": sum(1 for s in sentences if s.get("adjudication") is not None),
            "statuses": sum(
                1 for c in cases if c.get("status_adjudication") is not None
            ),
        },
        "candidate_label_distribution": candidate_distribution,
        "label_distribution": label_distribution,
    }
