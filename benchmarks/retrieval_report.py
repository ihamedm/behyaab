"""One-command retrieval quality report (P4.3).

Examples:
    # Full report against a migrated database (uses the local embedding model):
    BEHYAAB_DATABASE_URL=postgresql://... python benchmarks/retrieval_report.py \
        --output benchmarks/results/retrieval_report.json

    # Include surface-form variants:
    BEHYAAB_DATABASE_URL=postgresql://... python benchmarks/retrieval_report.py \
        --variants --split test

    # Fast smoke run for CI (no model download, 180 listings, 12 queries):
    python benchmarks/retrieval_report.py --smoke \
        --database-url postgresql://behyaab:behyaab@localhost:5432/behyaab_test
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import time
import uuid
import zlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from behyaab.catalogue import MAPPING, generate_rows
from behyaab.chunking import chunk_text
from behyaab.db import apply_migrations
from behyaab.embeddings import Embedder, FastEmbedder
from behyaab.importer import ColumnMapping
from behyaab.normalize import normalize_persian
from behyaab.search import SearchRequest, execute_search

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS_PATH = ROOT / "benchmarks" / "data" / "retrieval_questions.json"
VARIANTS_PATH = ROOT / "benchmarks" / "data" / "retrieval_variants.json"
LISTINGS_PATH = ROOT / "benchmarks" / "data" / "business_listings.json"

DEFAULT_KS = (1, 5, 10)
SMOKE_QUESTIONS = 12
EMBED_BATCH_SIZE = 128

LISTING_FIELDS: list[tuple[str, str, bool, bool, bool, bool]] = [
    ("name", "text", True, True, True, False),
    ("category", "text", True, True, True, False),
    ("neighborhood", "text", True, True, True, False),
    ("services", "text", True, False, True, False),
    ("description", "text", True, False, True, False),
    ("address", "text", False, False, True, False),
    ("phone", "code", False, False, True, False),
    ("rating", "number", False, True, True, False),
    ("price_range", "text", False, True, True, False),
]


class SmokeEmbedder:
    """Tiny deterministic embedder used by smoke mode; no model download."""

    model_id = "benchmark/smoke-hash-ngrams"
    dimensions = 64

    def _vector(self, text: str) -> list[float]:
        normalized = normalize_persian(text).lower()
        values = [0.0] * self.dimensions
        for token in normalized.split():
            for index in range(max(1, len(token) - 2)):
                gram = token[index : index + 3]
                bucket = zlib.crc32(gram.encode("utf-8")) % self.dimensions
                values[bucket] += 1.0
        norm = math.sqrt(sum(value * value for value in values))
        if norm > 0:
            values = [value / norm for value in values]
        return values

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("query must be a non-empty string")
        return self._vector(text)


def _mapping_specs() -> list[tuple[str, str, bool, bool, bool, bool]]:
    mapping = ColumnMapping.model_validate(MAPPING)
    return [
        (
            spec.name,
            spec.type,
            spec.searchable,
            spec.filterable,
            spec.returned,
            spec.restricted,
        )
        for spec in mapping.columns.values()
    ]


def _load_parts_records() -> tuple[list[tuple[str, dict[str, Any]]], list[tuple]]:
    specs = _mapping_specs()
    record_specs = specs
    rows = generate_rows()
    records = []
    for row in rows:
        external_id = row["external_id"]
        fields = {spec[0]: row[spec[0]] for spec in record_specs if spec[0] in row}
        records.append((external_id, fields))
    return records, specs


def _load_listing_records() -> tuple[list[tuple[str, dict[str, Any]]], list[tuple]]:
    data = json.loads(LISTINGS_PATH.read_text(encoding="utf-8"))
    records = []
    for item in data["listings"]:
        fields = {
            "name": item["name"],
            "category": item["category"],
            "neighborhood": item["neighborhood"],
            "services": "، ".join(item["services"]),
            "description": item["description"],
            "address": item["address"],
            "phone": item["phone"],
            "rating": item["rating"],
            "price_range": item["price_range"],
        }
        records.append((item["id"], fields))
    return records, LISTING_FIELDS


def _searchable_text(
    fields: dict[str, Any], specs: list[tuple[str, str, bool, bool, bool, bool]]
) -> str:
    pieces: list[str] = []
    for name, _field_type, searchable, _filterable, _returned, restricted in specs:
        if not searchable or restricted:
            continue
        value = fields.get(name)
        if value is None:
            continue
        if isinstance(value, str):
            pieces.append(value)
        else:
            pieces.append(json.dumps(value, ensure_ascii=False, sort_keys=True))
    return "\n".join(pieces)


def seed_collection(
    conn: psycopg.Connection,
    records: list[tuple[str, dict[str, Any]]],
    specs: list[tuple[str, str, bool, bool, bool, bool]],
    embedder: Embedder | None,
) -> tuple[str, uuid.UUID]:
    """Create an isolated workspace/collection and index records directly."""
    workspace_id = uuid.uuid4()
    collection_id = uuid.uuid4()
    workspace_name = f"benchmark-{workspace_id}"
    with conn.transaction():
        conn.execute(
            "INSERT INTO workspaces (id, name) VALUES (%s, %s)",
            (workspace_id, workspace_name),
        )
        conn.execute(
            "INSERT INTO collections (id, workspace_id, name) VALUES (%s, %s, %s)",
            (collection_id, workspace_id, "benchmark"),
        )
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO collection_fields"
                " (collection_id, name, field_type, searchable, filterable, returned,"
                " restricted, ordinal)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    (collection_id, *spec, ordinal)
                    for ordinal, spec in enumerate(specs, start=1)
                ],
            )

        items_rows = []
        chunk_rows = []
        chunk_ids: list[uuid.UUID] = []
        chunk_texts: list[str] = []
        for external_id, fields in records:
            item_id = uuid.uuid4()
            items_rows.append((item_id, collection_id, external_id, Jsonb(fields)))
            normalized = normalize_persian(_searchable_text(fields, specs))
            for index, text in enumerate(chunk_text(normalized)):
                chunk_id = uuid.uuid4()
                chunk_rows.append((chunk_id, item_id, index, text))
                chunk_ids.append(chunk_id)
                chunk_texts.append(text)

        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO items (id, collection_id, external_id, fields)"
                " VALUES (%s, %s, %s, %s)",
                items_rows,
            )
            cur.executemany(
                "INSERT INTO chunks (id, item_id, chunk_index, text)"
                " VALUES (%s, %s, %s, %s)",
                chunk_rows,
            )
            if embedder is not None and chunk_texts:
                vector_rows = []
                for start in range(0, len(chunk_texts), EMBED_BATCH_SIZE):
                    batch = chunk_texts[start : start + EMBED_BATCH_SIZE]
                    vectors = embedder.embed_documents(batch)
                    if len(vectors) != len(batch):
                        raise RuntimeError(
                            "embedder returned the wrong number of vectors"
                        )
                    for offset, vector in enumerate(vectors):
                        vector_rows.append(
                            (
                                chunk_ids[start + offset],
                                embedder.model_id,
                                json.dumps([float(value) for value in vector]),
                            )
                        )
                cur.executemany(
                    "INSERT INTO vectors (chunk_id, model, embedding)"
                    " VALUES (%s, %s, %s::vector)",
                    vector_rows,
                )
    return str(collection_id), workspace_id


def load_cases(
    *,
    variants: bool,
    split: str,
    smoke: bool,
    domain: str = "all",
) -> list[dict[str, Any]]:
    path = VARIANTS_PATH if variants else QUESTIONS_PATH
    data = json.loads(path.read_text(encoding="utf-8"))
    key = "variants" if variants else "questions"
    items = data[key]
    cases: list[dict[str, Any]] = []
    for item in items:
        if split != "all" and item["split"] != split:
            continue
        if domain != "all" and item["domain"] != domain:
            continue
        if smoke and (item["domain"] != "business_listings" or item["split"] != "dev"):
            continue
        cases.append(
            {
                "id": item["id"],
                "domain": item["domain"],
                "split": item["split"],
                "style": item.get("style", "base"),
                "query": item["query"],
                "gold": set(item["gold"]),
            }
        )
    if smoke:
        cases = cases[:SMOKE_QUESTIONS]
    return cases


def recall_at_k(retrieved: list[str], gold: set[str], k: int) -> float:
    return len(set(retrieved[:k]) & gold) / len(gold)


def mrr(retrieved: list[str], gold: set[str]) -> float:
    for rank, external_id in enumerate(retrieved, start=1):
        if external_id in gold:
            return 1.0 / rank
    return 0.0


def ndcg_at_k(retrieved: list[str], gold: set[str], k: int) -> float:
    dcg = sum(
        1.0 / math.log2(rank + 1)
        for rank, external_id in enumerate(retrieved[:k], start=1)
        if external_id in gold
    )
    ideal_count = min(len(gold), k)
    ideal = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_count + 1))
    return dcg / ideal if ideal else 0.0


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, math.ceil(fraction * len(ordered)) - 1)
    return ordered[index]


def summarize(metrics: list[dict[str, Any]], ks: tuple[int, ...]) -> dict[str, Any]:
    count = len(metrics)
    if count == 0:
        return {"queries": 0}
    k_max = max(ks)
    latencies = [item["latency_ms"] for item in metrics]
    summary: dict[str, Any] = {"queries": count}
    for k in ks:
        summary[f"recall@{k}"] = round(
            sum(item["recall"][k] for item in metrics) / count, 4
        )
    summary["mrr"] = round(sum(item["mrr"] for item in metrics) / count, 4)
    summary[f"ndcg@{k_max}"] = round(sum(item["ndcg"] for item in metrics) / count, 4)
    summary["latency_ms"] = {
        "mean": round(statistics.fmean(latencies), 3),
        "p50": round(statistics.median(latencies), 3),
        "p95": round(percentile(latencies, 0.95), 3),
    }
    return summary


def summarize_groups(
    per_case: list[dict[str, Any]], ks: tuple[int, ...]
) -> dict[str, Any]:
    by_split = {
        name: summarize([item for item in per_case if item["split"] == name], ks)
        for name in ("dev", "test")
        if any(item["split"] == name for item in per_case)
    }
    by_domain = {
        name: summarize([item for item in per_case if item["domain"] == name], ks)
        for name in ("parts", "business_listings")
        if any(item["domain"] == name for item in per_case)
    }
    by_style = {
        name: summarize([item for item in per_case if item["style"] == name], ks)
        for name in sorted({item["style"] for item in per_case})
    }
    return {
        "overall": summarize(per_case, ks),
        "by_split": by_split,
        "by_domain": by_domain,
        "by_style": by_style,
    }


def evaluate_cases(
    *,
    conn: psycopg.Connection,
    collections: dict[str, str],
    cases: list[dict[str, Any]],
    ks: tuple[int, ...],
    mode: str,
    embedder: Embedder | None,
    **search_options: Any,
) -> list[dict[str, Any]]:
    get_embedder = lambda: embedder
    per_case: list[dict[str, Any]] = []
    k_max = max(ks)
    for case in cases:
        started = time.perf_counter()
        results = execute_search(
            conn,
            uuid.UUID(collections[case["domain"]]),
            SearchRequest(query=case["query"], limit=k_max, mode=mode),
            get_embedder,
            allow_restricted=False,
            **search_options,
        )
        latency_ms = (time.perf_counter() - started) * 1000.0
        retrieved = [result.external_id for result in results]
        per_case.append(
            {
                **case,
                "recall": {k: recall_at_k(retrieved, case["gold"], k) for k in ks},
                "mrr": mrr(retrieved, case["gold"]),
                "ndcg": ndcg_at_k(retrieved, case["gold"], k_max),
                "latency_ms": latency_ms,
            }
        )
    return per_case


def run_report(
    *,
    database_url: str,
    mode: str,
    split: str,
    variants: bool,
    smoke: bool,
    ks: tuple[int, ...],
    embedding_model: str | None = None,
    model_path: str | Path | None = None,
    domain: str = "all",
) -> dict[str, Any]:
    if not database_url:
        raise RuntimeError("database URL is required")
    cases = load_cases(variants=variants, split=split, smoke=smoke, domain=domain)
    if not cases:
        raise RuntimeError("no questions selected")
    needs_parts = not smoke and any(case["domain"] == "parts" for case in cases)
    needs_listings = smoke or any(
        case["domain"] == "business_listings" for case in cases
    )
    parts_records, parts_specs = _load_parts_records() if needs_parts else ([], [])
    listing_records, listing_specs = (
        _load_listing_records() if needs_listings else ([], [])
    )

    if smoke:
        embedder: Embedder | None = None if mode == "lexical" else SmokeEmbedder()
    elif mode == "lexical":
        embedder = None
    else:
        embedder = FastEmbedder(model_name=embedding_model, model_path=model_path)

    index_start = time.perf_counter()
    collections: dict[str, str] = {}
    workspace_ids: list[uuid.UUID] = []
    with psycopg.connect(database_url, autocommit=True) as conn:
        apply_migrations(conn)
        try:
            if needs_listings:
                collection_id, workspace_id = seed_collection(
                    conn, listing_records, listing_specs, embedder
                )
                collections["business_listings"] = collection_id
                workspace_ids.append(workspace_id)
            if needs_parts:
                collection_id, workspace_id = seed_collection(
                    conn, parts_records, parts_specs, embedder
                )
                collections["parts"] = collection_id
                workspace_ids.append(workspace_id)
            index_seconds = time.perf_counter() - index_start
            per_case = evaluate_cases(
                conn=conn,
                collections=collections,
                cases=cases,
                ks=ks,
                mode=mode,
                embedder=embedder,
            )
        finally:
            for workspace_id in workspace_ids:
                conn.execute("DELETE FROM workspaces WHERE id = %s", (workspace_id,))

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": mode,
        "split": split,
        "domain": domain,
        "variants": variants,
        "smoke": smoke,
        "embedding_model": embedder.model_id if embedder else None,
        "embedding_dimensions": embedder.dimensions if embedder else None,
        "k_values": list(ks),
        "index_seconds": round(index_seconds, 3),
        "dataset": {
            "parts_items": len(parts_records) if needs_parts else 0,
            "business_listings": len(listing_records) if needs_listings else 0,
            "queries": len(per_case),
        },
        "metrics": summarize_groups(per_case, ks),
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Behyaab retrieval quality report")
    parser.add_argument(
        "--database-url",
        default=os.environ.get("BEHYAAB_DATABASE_URL")
        or os.environ.get("BEHYAAB_TEST_DATABASE_URL", ""),
    )
    parser.add_argument(
        "--mode", choices=("hybrid", "vector", "lexical"), default="hybrid"
    )
    parser.add_argument("--split", choices=("all", "dev", "test"), default="all")
    parser.add_argument(
        "--domain",
        choices=("all", "parts", "business_listings"),
        default="all",
    )
    parser.add_argument(
        "--variants", action="store_true", help="evaluate surface-form variants"
    )
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="fast CI run: 180 listings, 12 dev questions, hash embedder",
    )
    parser.add_argument(
        "--embedding-model",
        default=None,
        help="override BEHYAAB_EMBEDDING_MODEL for full runs",
    )
    parser.add_argument(
        "--model-path",
        type=Path,
        default=None,
        help="staged local model directory (required for static models)",
    )
    parser.add_argument(
        "--output", type=Path, default=None, help="write the full JSON report here"
    )
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("--database-url or BEHYAAB_DATABASE_URL is required")

    report = run_report(
        database_url=args.database_url,
        mode=args.mode,
        split=args.split,
        variants=args.variants,
        smoke=args.smoke,
        ks=DEFAULT_KS,
        embedding_model=args.embedding_model,
        model_path=args.model_path,
        domain=args.domain,
    )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    overall = report["metrics"]["overall"]
    print(
        f"mode={report['mode']} split={report['split']} "
        f"domain={report['domain']} variants={report['variants']} "
        f"smoke={report['smoke']} queries={overall['queries']} "
        f"model={report['embedding_model']} "
        f"index_seconds={report['index_seconds']}"
    )
    print(json.dumps(overall, ensure_ascii=False))
    for group_name in ("by_split", "by_domain", "by_style"):
        for name, metrics in report["metrics"][group_name].items():
            print(f"{group_name}.{name} {json.dumps(metrics, ensure_ascii=False)}")
    if args.output:
        print(f"report: {args.output}")


if __name__ == "__main__":
    main()
