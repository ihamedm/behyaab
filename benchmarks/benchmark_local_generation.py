"""Benchmark a local OpenAI-compatible generation server (P5.2).

Measures warm request latency (mean/p50/p95), output characters/second and
provider-reported token usage for a handful of short Persian prompts against a
local Ollama or llama.cpp OpenAI-compatible endpoint.

Example:
    PYTHONPATH=src python benchmarks/benchmark_local_generation.py \
        --base-url http://localhost:11434/v1 --model qwen2.5:1.5b \
        --output benchmarks/results/local_generation_2026-12-26.json

    # Offline smoke test (no server required):
    PYTHONPATH=src python benchmarks/benchmark_local_generation.py --smoke
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from behyaab.config import settings
from behyaab.generation import (
    ChatMessage,
    GenerationError,
    Generator,
    LocalGenerator,
    create_local_generator,
)

ROOT = Path(__file__).resolve().parent.parent

DEFAULT_PROMPTS = (
    "در یک جمله بگو رگولاتور ولتاژ چه کاری انجام می‌دهد.",
    "خازن الکترولیتی را کوتاه توضیح بده.",
    "تفاوت مبدل کاهنده و افزاینده چیست؟",
    "برای اندازه‌گیری دما چه حسگری مناسب است؟",
    "سه نکته کوتاه برای انتخاب منبع تغذیه بگو.",
)


class SmokeGenerator:
    """Deterministic offline generator used by --smoke."""

    provider = "smoke-local"
    model_id = "benchmark/smoke-local-generator"

    def generate(
        self,
        messages: Any,
        *,
        max_tokens: int | None = None,
        temperature: float = 0.0,
    ) -> Any:
        from behyaab.generation import GenerationResult

        prompt = messages[-1].content if messages else ""
        words = prompt.split()
        text = " ".join(words[: max(1, min(len(words), max_tokens or 32))])
        return GenerationResult(
            text=text,
            model=self.model_id,
            prompt_tokens=len(words),
            completion_tokens=len(text.split()),
            total_tokens=len(words) + len(text.split()),
            finish_reason="stop",
        )


def cpu_label() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def machine_info() -> dict[str, str]:
    return {
        "system": platform.system(),
        "machine": platform.machine(),
        "processor": platform.processor() or "unknown",
        "cpu": cpu_label(),
        "python": platform.python_version(),
    }


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, math.ceil(fraction * len(ordered)) - 1)
    return ordered[index]


def run_benchmark(
    *,
    generator: Generator,
    prompts: tuple[str, ...] = DEFAULT_PROMPTS,
    max_tokens: int = 64,
    temperature: float = 0.0,
    smoke: bool = False,
) -> dict[str, Any]:
    if not prompts:
        raise ValueError("at least one prompt is required")
    samples: list[dict[str, Any]] = []
    for prompt in prompts:
        started = time.perf_counter()
        result = generator.generate(
            [
                ChatMessage(
                    "system",
                    "فقط پاسخ کوتاه و دقیق فارسی بده.",
                ),
                ChatMessage("user", prompt),
            ],
            max_tokens=max_tokens,
            temperature=temperature,
        )
        latency_ms = (time.perf_counter() - started) * 1000.0
        chars = len(result.text)
        samples.append(
            {
                "prompt": prompt,
                "response_chars": chars,
                "latency_ms": latency_ms,
                "prompt_tokens": result.prompt_tokens,
                "completion_tokens": result.completion_tokens,
                "finish_reason": result.finish_reason,
                "chars_per_second": round(chars / (latency_ms / 1000.0), 2)
                if latency_ms > 0
                else 0.0,
            }
        )
    latencies = [sample["latency_ms"] for sample in samples]
    completion_tokens = [
        sample["completion_tokens"]
        for sample in samples
        if sample["completion_tokens"] is not None
    ]
    summary: dict[str, Any] = {
        "prompts": len(samples),
        "latency_ms": {
            "mean": round(statistics.fmean(latencies), 2),
            "p50": round(statistics.median(latencies), 2),
            "p95": round(percentile(latencies, 0.95), 2),
        },
        "chars_per_second_mean": round(
            statistics.fmean([s["chars_per_second"] for s in samples]), 2
        ),
    }
    if completion_tokens:
        total_tokens = sum(completion_tokens)
        total_seconds = sum(latencies) / 1000.0
        summary["completion_tokens_total"] = total_tokens
        summary["tokens_per_second"] = (
            round(total_tokens / total_seconds, 2) if total_seconds > 0 else 0.0
        )
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "machine": machine_info(),
        "provider": generator.provider,
        "model": generator.model_id,
        "smoke": smoke,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "summary": summary,
        "samples": samples,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Benchmark a local OpenAI-compatible generation server"
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("BEHYAAB_LOCAL_LLM_BASE_URL", ""),
        help="OpenAI-compatible base URL (overrides BEHYAAB_LOCAL_LLM_BASE_URL)",
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("BEHYAAB_LOCAL_LLM_MODEL", ""),
        help="local model name (overrides BEHYAAB_LOCAL_LLM_MODEL)",
    )
    parser.add_argument("--timeout-seconds", type=float, default=None)
    parser.add_argument("--max-tokens", type=int, default=64)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument(
        "--smoke", action="store_true", help="offline deterministic smoke run"
    )
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)

    generator: Generator
    if args.smoke:
        generator = SmokeGenerator()
    else:
        if args.base_url or args.model:
            if not args.base_url or not args.model:
                parser.error("--base-url and --model must be provided together")
            generator = LocalGenerator(
                base_url=args.base_url,
                model=args.model,
                api_key=settings.local_llm_api_key,
                timeout_seconds=args.timeout_seconds or 120.0,
            )
        else:
            configured = create_local_generator()
            if configured is None:
                parser.error(
                    "local generation is not configured: set BEHYAAB_LOCAL_LLM_BASE_URL "
                    "and BEHYAAB_LOCAL_LLM_MODEL, or pass --base-url/--model"
                )
            generator = configured

    try:
        report = run_benchmark(
            generator=generator,
            max_tokens=args.max_tokens,
            temperature=args.temperature,
            smoke=args.smoke,
        )
    except GenerationError as exc:
        parser.exit(1, f"local generation failed: {exc}\n")
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    summary = report["summary"]
    latency = summary["latency_ms"]
    print(
        f"provider={report['provider']} model={report['model']} "
        f"prompts={summary['prompts']} p50={latency['p50']:.1f}ms "
        f"p95={latency['p95']:.1f}ms "
        f"chars/s={summary['chars_per_second_mean']:.1f}"
    )
    if args.output:
        print(f"report: {args.output}")


if __name__ == "__main__":
    main()
