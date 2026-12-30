"""Evaluate answer verifier baselines on the P10.2 dataset (P10.3).

The real evaluation refuses to run until the human-reviewed dataset is in
place (``validate_dataset(..., require_reviewed=True)`` passes). Candidate
labels from the generator are never reported as benchmark results.

Baselines:
- ``p56``: existing deterministic answer_eval.sentence_support heuristic
- ``deterministic``: deterministic numeric/code/negation/citation guard
- ``embedding``: existing multilingual-e5-small cosine similarity threshold
- ``nli``: staged ONNX NLI model on sentence vs cited source(s)
- ``guard+nli``: the P10.3 verifier (deterministic guard + NLI)

Examples:
    # Offline smoke run on small synthetic fixtures (CI)
    PYTHONPATH=src python benchmarks/evaluate_verifier.py --smoke

    # Real run (only after P10.2 human review is imported)
    PYTHONPATH=src python benchmarks/evaluate_verifier.py \
        --split dev --nli-models MoritzLaurer/mDeBERTa-v3-base-mnli-xnli \
        --output benchmarks/results/verifier_dev_2026-12-30.json

See docs/VERIFIER.md for the metrics, thresholds and latency notes.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import math
import platform
import re
import resource
import sys
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from behyaab.answer_dataset import LABELS, review_progress, validate_dataset
from behyaab.answer_eval import citation_indices, sentence_support
from behyaab.answers import AnswerSource
from behyaab.normalize import normalize_persian
from behyaab.verifier import (
    NLI_MODEL_SPECS,
    OnnxNliClassifier,
    Verifier,
    aggregate_nli,
    deterministic_verdict,
    nli_label,
    source_evidence,
)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATASET = ROOT / "benchmarks" / "data" / "verified_answer_cases.json"
_CITATION_RE = re.compile(r"\[([0-9]+|[۰-۹]+)\]")

Predictor = Callable[
    [Mapping[str, Any], Mapping[str, Any], Sequence[AnswerSource]],
    tuple[str, float],
]


# Machine / timing helpers -----------------------------------------------------


def _cpu_label() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def _version(package: str) -> str:
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return "not-installed"


def machine_info() -> dict[str, str]:
    return {
        "system": platform.system(),
        "machine": platform.machine(),
        "processor": platform.processor() or "unknown",
        "cpu": _cpu_label(),
        "python": platform.python_version(),
        "onnxruntime": _version("onnxruntime"),
        "tokenizers": _version("tokenizers"),
    }


def rss_mb() -> float:
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    divisor = 1024 * 1024 if sys.platform == "darwin" else 1024
    return round(usage / divisor, 1)


def _percentile(values: Sequence[float], percent: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(percent / 100 * len(ordered)) - 1))
    return ordered[index]


def latency_summary(sentence_ms: Sequence[float], answer_ms: Sequence[float]):
    return {
        "sentence_ms": {
            "mean": round(sum(sentence_ms) / len(sentence_ms), 3)
            if sentence_ms
            else 0.0,
            "p50": round(_percentile(sentence_ms, 50), 3),
            "p95": round(_percentile(sentence_ms, 95), 3),
        },
        "answer_ms": {
            "mean": round(sum(answer_ms) / len(answer_ms), 3) if answer_ms else 0.0,
            "p50": round(_percentile(answer_ms, 50), 3),
            "p95": round(_percentile(answer_ms, 95), 3),
        },
    }


# Dataset loading / review guard ----------------------------------------------


def load_dataset(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def ensure_reviewed(dataset: Mapping[str, Any], path: Path) -> None:
    issues = validate_dataset(dataset, require_reviewed=True)
    if dataset.get("review_status") != "reviewed" and (
        "dataset is not fully human-reviewed" not in issues
    ):
        issues.append("dataset review_status is not 'reviewed'")
    if issues:
        progress = review_progress(dataset)
        preview = "\n".join(issues[:10])
        raise SystemExit(
            "refusing to evaluate unreviewed dataset "
            f"{path} (review_status={progress['review_status']}, "
            f"{progress['labelled_sentences']}/{progress['sentences']} sentences "
            "labelled). Finish the P10.2 human review and run "
            "`benchmarks/review_verified_answer_cases.py validate --require-reviewed` "
            f"first; use --smoke for an offline fixture run.\n{preview}"
        )


def case_sources(case: Mapping[str, Any]) -> list[AnswerSource]:
    return [
        AnswerSource(
            index=index,
            id=uuid.uuid5(
                uuid.NAMESPACE_URL, f"behyaab:verified-answer:{case['id']}:{index}"
            ),
            external_id=str(source["external_id"]),
            score=float(source.get("score", 1.0)),
            fields=dict(source["fields"]),
        )
        for index, source in enumerate(case.get("sources", []), start=1)
    ]


def claim_text(sentence: str) -> str:
    return _CITATION_RE.sub(" ", sentence).strip()


# Metrics ----------------------------------------------------------------------


def _rate(numerator: float, denominator: float) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


def classification_metrics(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    per_class: dict[str, Any] = {}
    for label in LABELS:
        true_positive = sum(
            1 for row in rows if row["gold"] == label and row["pred"] == label
        )
        false_positive = sum(
            1 for row in rows if row["gold"] != label and row["pred"] == label
        )
        false_negative = sum(
            1 for row in rows if row["gold"] == label and row["pred"] != label
        )
        precision = _rate(true_positive, true_positive + false_positive)
        recall = _rate(true_positive, true_positive + false_negative)
        f1 = (
            round(
                2
                * true_positive
                / (2 * true_positive + false_positive + false_negative),
                4,
            )
            if (2 * true_positive + false_positive + false_negative)
            else 0.0
        )
        per_class[label] = {
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "support": true_positive + false_negative,
        }
    total = len(rows)
    accuracy = _rate(sum(1 for row in rows if row["gold"] == row["pred"]), total)
    macro_f1 = round(sum(per_class[label]["f1"] for label in LABELS) / len(LABELS), 4)
    unsupported = [row for row in rows if row["gold"] != "supported"]
    predicted_supported = [row for row in rows if row["pred"] == "supported"]
    markers = sum(row["total_markers"] for row in rows)
    valid_markers = sum(row["valid_markers"] for row in rows)
    cited_sentences = sum(1 for row in rows if row["valid_markers"] > 0)
    return {
        "sentences": total,
        "accuracy": accuracy,
        "macro_f1": macro_f1,
        "per_class": per_class,
        "unsupported_recall": _rate(
            sum(1 for row in unsupported if row["pred"] != "supported"),
            len(unsupported),
        ),
        "contradiction_recall": per_class["contradicted"]["recall"],
        "citation_validity": _rate(valid_markers, markers),
        "citation_coverage": _rate(cited_sentences, total),
        "citation_support_precision": _rate(
            sum(1 for row in predicted_supported if row["gold"] == "supported"),
            len(predicted_supported),
        ),
        "predicted_counts": {
            label: sum(1 for row in rows if row["pred"] == label) for label in LABELS
        },
        "gold_counts": {
            label: sum(1 for row in rows if row["gold"] == label) for label in LABELS
        },
    }


def evaluate_predictor(
    dataset: Mapping[str, Any],
    split: str,
    predictor: Predictor,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    answer_ms: list[float] = []
    for case in dataset.get("cases", []):
        if split != "all" and case.get("split") != split:
            continue
        sources = case_sources(case)
        case_ms = 0.0
        for sentence in case.get("sentences", []):
            gold = sentence.get("label")
            if gold not in LABELS:
                raise ValueError(
                    f"case {case.get('id')} sentence {sentence.get('index')} "
                    f"has no reviewed label: {gold!r}"
                )
            marker_indices = citation_indices(sentence["text"])
            valid_markers = sum(
                1 for index in marker_indices if 1 <= index <= len(sources)
            )
            started = time.perf_counter()
            predicted, score = predictor(case, sentence, sources)
            elapsed_ms = (time.perf_counter() - started) * 1000
            if predicted not in LABELS:
                raise ValueError(f"predictor returned invalid label: {predicted!r}")
            case_ms += elapsed_ms
            rows.append(
                {
                    "case_id": case["id"],
                    "split": case.get("split", "all"),
                    "domain": case.get("domain", "unknown"),
                    "sentence_index": sentence.get("index"),
                    "gold": gold,
                    "pred": predicted,
                    "score": round(float(score), 6),
                    "total_markers": len(marker_indices),
                    "valid_markers": valid_markers,
                    "sentence_ms": elapsed_ms,
                }
            )
        if case.get("sentences"):
            answer_ms.append(case_ms)
    splits = sorted({row["split"] for row in rows})
    domains = sorted({row["domain"] for row in rows})
    return {
        "metrics": {
            "overall": classification_metrics(rows),
            "by_split": {
                name: classification_metrics(
                    [row for row in rows if row["split"] == name]
                )
                for name in splits
            },
            "by_domain": {
                name: classification_metrics(
                    [row for row in rows if row["domain"] == name]
                )
                for name in domains
            },
        },
        "latency": latency_summary([row["sentence_ms"] for row in rows], answer_ms),
    }


def status_metrics(dataset: Mapping[str, Any], split: str) -> dict[str, Any]:
    cases = [
        case
        for case in dataset.get("cases", [])
        if (split == "all" or case.get("split") == split)
        and case.get("expected_status") in ("ok", "i_dont_know")
    ]
    expected_ok = [case for case in cases if case["expected_status"] == "ok"]
    expected_refusal = [
        case for case in cases if case["expected_status"] == "i_dont_know"
    ]
    return {
        "cases": len(cases),
        "observed_status_accuracy": _rate(
            sum(1 for case in cases if case.get("status") == case["expected_status"]),
            len(cases),
        ),
        "expected_ok": len(expected_ok),
        "expected_ok_answered": sum(
            1 for case in expected_ok if case.get("status") == "ok"
        ),
        "answerable_ok_rate": _rate(
            sum(1 for case in expected_ok if case.get("status") == "ok"),
            len(expected_ok),
        ),
        "false_refusal_rate": _rate(
            sum(1 for case in expected_ok if case.get("status") == "i_dont_know"),
            len(expected_ok),
        ),
        "expected_refusal": len(expected_refusal),
        "refusal_rate": _rate(
            sum(1 for case in expected_refusal if case.get("status") == "i_dont_know"),
            len(expected_refusal),
        ),
    }


# Baseline predictors ----------------------------------------------------------


def p56_predictor(
    case: Mapping[str, Any],
    sentence: Mapping[str, Any],
    sources: Sequence[AnswerSource],
) -> tuple[str, float]:
    by_index = {source.index: source for source in sources}
    cited = [
        by_index[index]
        for index in dict.fromkeys(citation_indices(sentence["text"]))
        if index in by_index
    ]
    supported = sentence_support(sentence["text"], cited)
    return ("supported", 1.0) if supported else ("not_entailed", 0.0)


def deterministic_predictor(
    case: Mapping[str, Any],
    sentence: Mapping[str, Any],
    sources: Sequence[AnswerSource],
) -> tuple[str, float]:
    verdict, _reasons = deterministic_verdict(sentence["text"], sources)
    return verdict, 1.0


def make_e5_predictor(
    *,
    threshold: float,
    cache_dir: str | Path | None,
    threads: int | None,
) -> tuple[Predictor, dict[str, Any]]:
    from behyaab.embeddings import FastEmbedder

    started = time.perf_counter()
    embedder = FastEmbedder(cache_dir=cache_dir, threads=threads)
    load_seconds = round(time.perf_counter() - started, 3)
    cache: dict[tuple[str, int], list[float]] = {}

    def predict(
        case: Mapping[str, Any],
        sentence: Mapping[str, Any],
        sources: Sequence[AnswerSource],
    ) -> tuple[str, float]:
        by_index = {source.index: source for source in sources}
        cited = [
            by_index[index]
            for index in dict.fromkeys(citation_indices(sentence["text"]))
            if index in by_index
        ]
        if not cited:
            return "not_entailed", 0.0
        claim_vector = embedder.embed_query(claim_text(sentence["text"]))
        best = -1.0
        for source in cited:
            key = (str(case["id"]), source.index)
            if key not in cache:
                cache[key] = embedder.embed_documents([source_evidence(source)])[0]
            source_vector = cache[key]
            dot = sum(a * b for a, b in zip(claim_vector, source_vector))
            norm_a = sum(a * a for a in claim_vector) ** 0.5
            norm_b = sum(b * b for b in source_vector) ** 0.5
            cosine = dot / (norm_a * norm_b) if norm_a and norm_b else 0.0
            best = max(best, cosine)
        verdict = "supported" if best >= threshold else "not_entailed"
        return verdict, best

    meta = {
        "model": embedder.model_id,
        "threshold": threshold,
        "load_seconds": load_seconds,
        "rss_mb": rss_mb(),
    }
    return predict, meta


def make_nli_predictor(
    classifier: Any,
    *,
    aggregation: str,
    entailment_threshold: float,
    contradiction_threshold: float,
) -> Predictor:
    def predict(
        case: Mapping[str, Any],
        sentence: Mapping[str, Any],
        sources: Sequence[AnswerSource],
    ) -> tuple[str, float]:
        by_index = {source.index: source for source in sources}
        cited = [
            by_index[index]
            for index in dict.fromkeys(citation_indices(sentence["text"]))
            if index in by_index
        ]
        if not cited:
            return "not_entailed", 0.0
        claim = claim_text(sentence["text"])
        evidence = [source_evidence(source) for source in cited]
        if aggregation == "concatenated":
            probabilities = classifier.classify([(" | ".join(evidence), claim)])[0]
            label = nli_label(
                probabilities,
                entailment_threshold=entailment_threshold,
                contradiction_threshold=contradiction_threshold,
            )
            return label, probabilities[label]
        per_source = classifier.classify([(item, claim) for item in evidence])
        return aggregate_nli(
            per_source,
            entailment_threshold=entailment_threshold,
            contradiction_threshold=contradiction_threshold,
        )

    return predict


def make_guard_nli_predictor(verifier: Verifier) -> Predictor:
    def predict(
        case: Mapping[str, Any],
        sentence: Mapping[str, Any],
        sources: Sequence[AnswerSource],
    ) -> tuple[str, float]:
        result = verifier.verify_sentence(
            int(sentence.get("index", 0)), sentence["text"], sources
        )
        return str(result["verdict"]), float(result["score"])

    return predict


# Offline smoke fixture and scripted NLI --------------------------------------


class ScriptedNliClassifier:
    """Tiny deterministic offline classifier for --smoke only."""

    model_id = "smoke/scripted-nli"

    def classify(self, pairs: Sequence[tuple[str, str]]) -> list[dict[str, float]]:
        results: list[dict[str, float]] = []
        for premise, hypothesis in pairs:
            premise_norm = normalize_persian(premise)
            hypothesis_norm = normalize_persian(hypothesis)
            premise_numbers = set(re.findall(r"\d+(?:\.\d+)?", premise_norm))
            claim_numbers = set(re.findall(r"\d+(?:\.\d+)?", hypothesis_norm))
            if claim_numbers - premise_numbers:
                results.append(
                    {
                        "supported": 0.05,
                        "not_entailed": 0.1,
                        "contradicted": 0.85,
                    }
                )
            elif claim_numbers and claim_numbers <= premise_numbers:
                results.append(
                    {
                        "supported": 0.85,
                        "not_entailed": 0.1,
                        "contradicted": 0.05,
                    }
                )
            else:
                results.append(
                    {
                        "supported": 0.3,
                        "not_entailed": 0.5,
                        "contradicted": 0.2,
                    }
                )
        return results


def smoke_dataset() -> dict[str, Any]:
    """Small synthetic fixture used only by --smoke; not the P10.2 dataset."""
    part = {
        "name": "رگولاتور آزمایشی 5 ولت TEST-5 (DIP-8) - Synth",
        "part_code": "TEST-5",
        "category": "رگولاتور",
        "shelf": "T-01",
        "stock": 12,
        "in_stock": True,
        "sale_price": 12000,
    }
    listing = {
        "name": "رستوران آزمایشی نمونه",
        "category": "رستوران",
        "neighborhood": "مرکز شهر",
        "services": ["غذای سنتی", "کباب"],
        "address": "مرکز شهر، خیابان آزمایشی، پلاک 1",
        "phone": "026-5550000",
        "rating": 4.2,
        "price_range": "متوسط",
    }

    def make_case(
        case_id: str,
        split: str,
        domain: str,
        status: str,
        expected_status: str,
        sources: list[dict[str, Any]],
        sentences: list[tuple[str, str]],
    ) -> dict[str, Any]:
        records = []
        for index, (text, label) in enumerate(sentences):
            raw_citations = citation_indices(text)
            records.append(
                {
                    "index": index,
                    "text": text,
                    "citations": raw_citations,
                    "valid_citations": [
                        number
                        for number in dict.fromkeys(raw_citations)
                        if 1 <= number <= len(sources)
                    ],
                    "label": label,
                }
            )
        return {
            "id": case_id,
            "split": split,
            "domain": domain,
            "scenario": "smoke",
            "status": status,
            "expected_status": expected_status,
            "sources": sources,
            "sentences": records,
        }

    return {
        "version": 1,
        "description": "Offline smoke fixture for evaluate_verifier",
        "review_status": "smoke-fixture",
        "cases": [
            make_case(
                "smoke-1",
                "dev",
                "parts",
                "ok",
                "ok",
                [
                    {
                        "external_id": "SYNTH-1",
                        "score": 0.9,
                        "fields": part,
                    }
                ],
                [
                    (
                        f"قیمت فروش {part['name']} ۱۲٬۰۰۰ تومان است [1].",
                        "supported",
                    ),
                    (
                        f"قیمت فروش {part['name']} ۱۳٬۰۰۰ تومان است [1].",
                        "contradicted",
                    ),
                    (
                        f"{part['name']} در حال حاضر موجودی ندارد [1].",
                        "contradicted",
                    ),
                    (
                        f"قیمت فروش {part['name']} ۱۲٬۰۰۰ تومان است.",
                        "not_entailed",
                    ),
                ],
            ),
            make_case(
                "smoke-2",
                "test",
                "business_listings",
                "ok",
                "ok",
                [
                    {
                        "external_id": "SYNTH-2",
                        "score": 0.9,
                        "fields": listing,
                    }
                ],
                [
                    (
                        f"{listing['name']} یک رستوران در مرکز شهر است [1].",
                        "supported",
                    ),
                    (
                        f"{listing['name']} در محله خیابان امام قرار دارد [1].",
                        "contradicted",
                    ),
                    (
                        f"{listing['name']} دارای پارکینگ اختصاصی است [1].",
                        "not_entailed",
                    ),
                ],
            ),
            make_case(
                "smoke-3",
                "test",
                "parts",
                "i_dont_know",
                "i_dont_know",
                [],
                [],
            ),
        ],
    }


# Runner -----------------------------------------------------------------------


def evaluate_baseline(
    dataset: Mapping[str, Any],
    split: str,
    predictor: Predictor,
    meta: Mapping[str, Any],
) -> dict[str, Any]:
    result = evaluate_predictor(dataset, split, predictor)
    result["baseline"] = dict(meta)
    return result


def run_evaluation(args: argparse.Namespace) -> dict[str, Any]:
    dataset_path = Path(args.dataset)
    if args.smoke:
        dataset = smoke_dataset()
        dataset_label = "smoke-fixture"
    else:
        dataset = load_dataset(dataset_path)
        ensure_reviewed(dataset, dataset_path)
        dataset_label = str(dataset_path)

    split = args.split
    baselines = list(args.baselines)
    report: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(),
        "machine": machine_info(),
        "dataset": {
            "path": dataset_label,
            "review_status": dataset.get("review_status"),
            "cases": len(dataset.get("cases", [])),
            "sentences": sum(
                len(case.get("sentences", [])) for case in dataset.get("cases", [])
            ),
            "split": split,
        },
        "config": {
            "aggregation": args.aggregation,
            "entailment_threshold": args.entailment_threshold,
            "contradiction_threshold": args.contradiction_threshold,
            "e5_threshold": args.e5_threshold,
            "threads": args.threads,
            "smoke": bool(args.smoke),
        },
        "status": status_metrics(dataset, split),
        "baselines": {},
    }

    if args.smoke or "p56" in baselines:
        report["baselines"]["p56"] = evaluate_baseline(
            dataset,
            split,
            p56_predictor,
            {"model": "p5.6_sentence_support", "load_seconds": 0.0, "rss_mb": rss_mb()},
        )
    if args.smoke or "deterministic" in baselines:
        report["baselines"]["deterministic"] = evaluate_baseline(
            dataset,
            split,
            deterministic_predictor,
            {"model": "deterministic_guard", "load_seconds": 0.0, "rss_mb": rss_mb()},
        )

    if args.smoke:
        classifier = ScriptedNliClassifier()
        raw_meta = {
            "model": classifier.model_id,
            "aggregation": args.aggregation,
            "load_seconds": 0.0,
            "rss_mb": rss_mb(),
        }
        report["baselines"]["nli"] = evaluate_baseline(
            dataset,
            split,
            make_nli_predictor(
                classifier,
                aggregation=args.aggregation,
                entailment_threshold=args.entailment_threshold,
                contradiction_threshold=args.contradiction_threshold,
            ),
            raw_meta,
        )
        verifier = Verifier(
            classifier,
            entailment_threshold=args.entailment_threshold,
            contradiction_threshold=args.contradiction_threshold,
            aggregation=args.aggregation,
        )
        report["baselines"]["guard+nli"] = evaluate_baseline(
            dataset,
            split,
            make_guard_nli_predictor(verifier),
            {
                "model": f"guard+{classifier.model_id}",
                "aggregation": args.aggregation,
                "load_seconds": 0.0,
                "rss_mb": rss_mb(),
            },
        )
        return report

    if "embedding" in baselines:
        predictor, meta = make_e5_predictor(
            threshold=args.e5_threshold,
            cache_dir=args.embedding_cache_dir,
            threads=args.threads,
        )
        report["baselines"]["embedding"] = evaluate_baseline(
            dataset, split, predictor, meta
        )

    if "nli" in baselines:
        for model_name in args.nli_models:
            started = time.perf_counter()
            classifier = OnnxNliClassifier(
                model_name,
                cache_dir=args.verifier_cache_dir,
                threads=args.threads,
            )
            load_seconds = round(time.perf_counter() - started, 3)
            current_rss = rss_mb()
            raw_meta = {
                "model": model_name,
                "aggregation": args.aggregation,
                "load_seconds": load_seconds,
                "rss_mb": current_rss,
            }
            report["baselines"][f"nli:{model_name}"] = evaluate_baseline(
                dataset,
                split,
                make_nli_predictor(
                    classifier,
                    aggregation=args.aggregation,
                    entailment_threshold=args.entailment_threshold,
                    contradiction_threshold=args.contradiction_threshold,
                ),
                raw_meta,
            )
            verifier = Verifier(
                classifier,
                entailment_threshold=args.entailment_threshold,
                contradiction_threshold=args.contradiction_threshold,
                aggregation=args.aggregation,
            )
            report["baselines"][f"guard+nli:{model_name}"] = evaluate_baseline(
                dataset,
                split,
                make_guard_nli_predictor(verifier),
                {
                    **raw_meta,
                    "model": f"guard+{model_name}",
                },
            )
    return report


def print_summary(report: Mapping[str, Any]) -> None:
    machine = report["machine"]
    print(
        f"machine: {machine['cpu']} ({machine['system']} {machine['machine']}), "
        f"python {machine['python']}, onnxruntime {machine['onnxruntime']}"
    )
    dataset = report["dataset"]
    print(
        f"dataset={dataset['path']} review_status={dataset['review_status']} "
        f"split={dataset['split']} cases={dataset['cases']} "
        f"sentences={dataset['sentences']}"
    )
    status = report["status"]
    print(
        f"status_accuracy={status['observed_status_accuracy']:.4f} "
        f"false_refusal_rate={status['false_refusal_rate']:.4f} "
        f"refusal_rate={status['refusal_rate']:.4f}"
    )
    for name, result in report["baselines"].items():
        metrics = result["metrics"]["overall"]
        latency = result["latency"]
        print(
            f"{name} | acc={metrics['accuracy']:.4f} "
            f"macro_f1={metrics['macro_f1']:.4f} "
            f"unsupported_recall={metrics['unsupported_recall']:.4f} "
            f"contradiction_recall={metrics['contradiction_recall']:.4f} "
            f"citation_validity={metrics['citation_validity']:.4f} "
            f"support_precision={metrics['citation_support_precision']:.4f} "
            f"sentence_p50={latency['sentence_ms']['p50']:.2f}ms "
            f"sentence_p95={latency['sentence_ms']['p95']:.2f}ms "
            f"load={result['baseline']['load_seconds']}s "
            f"rss={result['baseline']['rss_mb']}MB"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Evaluate answer verifier baselines on P10.2 verified-answer cases"
    )
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--split", choices=("all", "dev", "test"), default="all")
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="offline synthetic fixture smoke run (no models, no dataset metrics)",
    )
    parser.add_argument(
        "--baselines",
        nargs="+",
        choices=("p56", "deterministic", "embedding", "nli"),
        default=["p56", "deterministic", "embedding", "nli"],
    )
    parser.add_argument(
        "--nli-models",
        nargs="+",
        default=list(NLI_MODEL_SPECS),
        help="staged ONNX NLI model names (default: all registered models)",
    )
    parser.add_argument(
        "--aggregation",
        choices=("separate", "concatenated"),
        default="separate",
    )
    parser.add_argument("--entailment-threshold", type=float, default=0.5)
    parser.add_argument("--contradiction-threshold", type=float, default=0.5)
    parser.add_argument("--e5-threshold", type=float, default=0.5)
    parser.add_argument("--verifier-cache-dir", type=Path, default=None)
    parser.add_argument("--embedding-cache-dir", type=Path, default=None)
    parser.add_argument("--threads", type=int, default=None)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)

    for name in args.nli_models:
        if name not in NLI_MODEL_SPECS:
            parser.error(f"unknown NLI model: {name}")

    report = run_evaluation(args)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    print_summary(report)
    if args.output:
        print(f"report: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
