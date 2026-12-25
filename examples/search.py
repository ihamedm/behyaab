"""Call the Behyaab search API from Python (standard library only).

Environment:
  BEHYAAB_URL (default http://localhost:8000)
  BEHYAAB_API_KEY
  BEHYAAB_COLLECTION_ID

Usage:
  python examples/search.py "رگولاتور پنج ولت" --limit 5
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("query", nargs="?", default="رگولاتور پنج ولت")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument(
        "--mode", choices=("hybrid", "vector", "lexical"), default="hybrid"
    )
    parser.add_argument(
        "--filters", default="{}", help="JSON object of exact field filters"
    )
    args = parser.parse_args()

    base_url = os.environ.get("BEHYAAB_URL", "http://localhost:8000").rstrip("/")
    api_key = os.environ.get("BEHYAAB_API_KEY")
    collection_id = os.environ.get("BEHYAAB_COLLECTION_ID")
    if not api_key or not collection_id:
        parser.error("set BEHYAAB_API_KEY and BEHYAAB_COLLECTION_ID")

    body = json.dumps(
        {
            "query": args.query,
            "limit": args.limit,
            "mode": args.mode,
            "filters": json.loads(args.filters),
        }
    ).encode("utf-8")
    request = Request(
        f"{base_url}/collections/{collection_id}/search",
        data=body,
        headers={"Content-Type": "application/json", "X-API-Key": api_key},
        method="POST",
    )
    try:
        with urlopen(request, timeout=30) as response:
            results = json.load(response)
    except HTTPError as exc:
        print(
            f"HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')}", file=sys.stderr
        )
        return 1
    except URLError as exc:
        print(f"Request failed: {exc.reason}", file=sys.stderr)
        return 1
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
