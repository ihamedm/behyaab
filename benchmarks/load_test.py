"""Concurrent search load test for a running Behyaab API (P8.4).

The script uses only the Python standard library and reports latency
percentiles, throughput and status counts as JSON. It never prints or stores
the API key.

Example:
    python benchmarks/load_test.py \
      --url http://localhost:8000 \
      --collection-id "$COLLECTION_ID" \
      --api-key "$BEHYAAB_API_KEY" \
      --requests 200 --concurrency 10 \
      --output benchmarks/results/load_test_directory_2026-12-27.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile; returns 0.0 for an empty list."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil((p / 100.0) * len(ordered)))
    return ordered[rank - 1]


def percentile_stats(values: list[float]) -> dict[str, float]:
    if not values:
        return {
            "min": 0.0,
            "p50": 0.0,
            "p90": 0.0,
            "p95": 0.0,
            "p99": 0.0,
            "max": 0.0,
            "mean": 0.0,
        }
    return {
        "min": round(min(values), 2),
        "p50": round(percentile(values, 50), 2),
        "p90": round(percentile(values, 90), 2),
        "p95": round(percentile(values, 95), 2),
        "p99": round(percentile(values, 99), 2),
        "max": round(max(values), 2),
        "mean": round(sum(values) / len(values), 2),
    }


def summarize(
    samples: list[tuple[int, float]],
    *,
    url: str,
    collection_id: str,
    query: str,
    mode: str,
    limit: int,
    concurrency: int,
    duration_seconds: float,
) -> dict[str, Any]:
    counts = Counter(status for status, _ in samples)
    successful = [latency for status, latency in samples if 200 <= status < 300]
    measured = successful if successful else [latency for _, latency in samples]
    total = len(samples)
    return {
        "timestamp": datetime.now(UTC).isoformat(),
        "url": url,
        "collection_id": collection_id,
        "method": "POST /collections/{collection_id}/search",
        "query": query,
        "mode": mode,
        "limit": limit,
        "requests": total,
        "concurrency": concurrency,
        "duration_seconds": round(duration_seconds, 3),
        "throughput_rps": round(total / duration_seconds, 2)
        if duration_seconds > 0
        else 0.0,
        "status_counts": dict(
            sorted((str(key), value) for key, value in counts.items())
        ),
        "successful_requests": len(successful),
        "success_rate": round(len(successful) / total, 4) if total else 0.0,
        "latency_ms": percentile_stats(measured),
    }


def _search_once(
    url: str,
    collection_id: str,
    api_key: str,
    payload: dict[str, Any],
    timeout: float,
) -> tuple[int, float]:
    request = Request(
        f"{url}/collections/{collection_id}/search",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-API-Key": api_key,
        },
        method="POST",
    )
    started = time.perf_counter()
    try:
        with urlopen(request, timeout=timeout) as response:
            response.read()
            status = response.status
    except HTTPError as exc:
        exc.read()
        status = exc.code
    except (URLError, TimeoutError, OSError):
        status = 0
    return status, (time.perf_counter() - started) * 1000.0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--url", default=os.environ.get("BEHYAAB_URL", "http://localhost:8000")
    )
    parser.add_argument(
        "--collection-id", default=os.environ.get("BEHYAAB_COLLECTION_ID")
    )
    parser.add_argument("--api-key", default=os.environ.get("BEHYAAB_API_KEY"))
    parser.add_argument("--query", default="رگولاتور پنج ولت")
    parser.add_argument(
        "--mode", choices=("hybrid", "vector", "lexical"), default="hybrid"
    )
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--requests", type=int, default=100)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)

    if not args.collection_id:
        parser.error("set --collection-id or BEHYAAB_COLLECTION_ID")
    if not args.api_key:
        parser.error("set --api-key or BEHYAAB_API_KEY")
    if args.requests < 1:
        parser.error("--requests must be at least 1")
    if args.concurrency < 1:
        parser.error("--concurrency must be at least 1")
    if args.warmup < 0:
        parser.error("--warmup must not be negative")
    if args.limit < 1 or args.limit > 100:
        parser.error("--limit must be between 1 and 100")

    base_url = args.url.rstrip("/")
    payload = {"query": args.query, "mode": args.mode, "limit": args.limit}
    for _ in range(args.warmup):
        _search_once(base_url, args.collection_id, args.api_key, payload, args.timeout)

    samples: list[tuple[int, float]] = []
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = [
            pool.submit(
                _search_once,
                base_url,
                args.collection_id,
                args.api_key,
                payload,
                args.timeout,
            )
            for _ in range(args.requests)
        ]
        for future in as_completed(futures):
            samples.append(future.result())
    duration = time.perf_counter() - started

    report = summarize(
        samples,
        url=base_url,
        collection_id=args.collection_id,
        query=args.query,
        mode=args.mode,
        limit=args.limit,
        concurrency=args.concurrency,
        duration_seconds=duration,
    )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["success_rate"] == 1.0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
