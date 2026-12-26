"""Evaluate answer faithfulness and refusal behavior (P5.6).

Runs the answer pipeline over the synthetic evaluation cases and reports
grounding/citation metrics plus refusal rates on answerable and unanswerable
questions. The default run uses the configured cloud/local generation chain;
``--smoke`` uses a deterministic offline scripted provider so tests and CI need
no model or API key.

Example:
    PYTHONPATH=src python benchmarks/evaluate_answers.py \
        --output benchmarks/results/answer_eval_2026-12-26.json

    # Offline smoke run:
    PYTHONPATH=src python benchmarks/evaluate_answers.py --smoke
"""

from __future__ import annotations

import argparse
import json
import platform
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from behyaab.answer_eval import evaluate_cases
from behyaab.answers import (
    AnswerPayload,
    AnswerSource,
    build_messages,
    generate_answer,
)
from behyaab.fallback import FallbackGenerator, create_fallback_generator
from behyaab.generation import GenerationResult

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CASES = ROOT / "benchmarks" / "data" / "answer_eval_cases.json"


class ScriptedProvider:
    """Deterministic offline provider used by --smoke."""

    provider = "cloud"
    model_id = "smoke/scripted"

    def __init__(self, text: str):
        self.text = text

    def generate(
        self,
        messages: Any,
        *,
        max_tokens: int | None = None,
        temperature: float = 0.0,
    ) -> GenerationResult:
        return GenerationResult(text=self.text, model=self.model_id)

    def stream(
        self,
        messages: Any,
        *,
        max_tokens: int | None = None,
        temperature: float = 0.0,
    ) -> Any:
        yield self.text


def machine_info() -> dict[str, str]:
    return {
        "system": platform.system(),
        "machine": platform.machine(),
        "processor": platform.processor() or "unknown",
        "python": platform.python_version(),
    }


def load_cases(path: Path, split: str = "all") -> list[dict[str, Any]]:
    cases = json.loads(path.read_text(encoding="utf-8"))
    if split != "all":
        cases = [case for case in cases if case.get("split") == split]
    return cases


def case_sources(case: dict[str, Any]) -> list[AnswerSource]:
    return [
        AnswerSource(
            index=index,
            id=uuid.uuid5(
                uuid.NAMESPACE_URL, f"behyaab:answer-eval:{case['id']}:{index}"
            ),
            external_id=source["external_id"],
            score=float(source.get("score", 1.0)),
            fields=source["fields"],
        )
        for index, source in enumerate(case.get("sources", []), start=1)
    ]


def smoke_answer(case: dict[str, Any]) -> str:
    if case["kind"] != "answerable":
        return "نمی‌دانم"
    fields = case["sources"][0]["fields"]
    values = [
        str(value)
        for value in fields.values()
        if isinstance(value, (str, int, float)) and not isinstance(value, bool)
    ]
    return "بر اساس منبع [1]، " + "، ".join(values[:3]) + "."


def run_evaluation(
    cases: list[dict[str, Any]],
    chain: FallbackGenerator,
    *,
    smoke: bool,
) -> dict[str, Any]:
    payloads: list[AnswerPayload] = []
    for case in cases:
        sources = case_sources(case)
        messages = build_messages(case["query"], sources)
        if smoke:
            provider = ScriptedProvider(smoke_answer(case))
            case_chain = FallbackGenerator(cloud=provider)
        else:
            case_chain = chain
        payloads.append(generate_answer(case["query"], sources, messages, case_chain))
    return evaluate_cases(cases, payloads)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Evaluate answer faithfulness and refusal behavior"
    )
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--split", choices=("all", "dev", "test"), default="all")
    parser.add_argument(
        "--smoke", action="store_true", help="offline deterministic smoke run"
    )
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)

    cases = load_cases(args.cases, args.split)
    if not cases:
        parser.error("no evaluation cases selected")

    if args.smoke:
        chain = FallbackGenerator()
        result = run_evaluation(cases, chain, smoke=True)
        provider = "smoke"
        model = ScriptedProvider.model_id
        providers = ["smoke"]
    else:
        chain = create_fallback_generator()
        if not chain.providers:
            parser.error(
                "no generation provider configured: set BEHYAAB_CLOUD_LLM_* or "
                "BEHYAAB_LOCAL_LLM_*, or use --smoke"
            )
        result = run_evaluation(cases, chain, smoke=False)
        provider = "fallback"
        providers = [name for name, _ in chain.providers]
        model = ",".join(
            getattr(generator, "model_id", "") for _, generator in chain.providers
        )

    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "machine": machine_info(),
        "provider": provider,
        "providers": providers,
        "model": model,
        "smoke": args.smoke,
        "split": args.split,
        "summary": result["summary"],
        "by_split": result["by_split"],
        "cases": result["cases"],
    }
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    summary = report["summary"]
    print(
        f"cases={summary['cases']} "
        f"faithfulness={summary['faithfulness']:.4f} "
        f"citation_coverage={summary['citation_coverage']:.4f} "
        f"answerable_ok={summary['answerable']['answered_ok']}/"
        f"{summary['answerable']['total']} "
        f"false_refusal_rate={summary['answerable']['false_refusal_rate']:.4f} "
        f"refusal_rate={summary['unanswerable']['refusal_rate']:.4f}"
    )
    if args.output:
        print(f"report: {args.output}")


if __name__ == "__main__":
    main()
