"""Push rows from a CSV or XLSX file to Behyaab through the items API.

The mapping JSON has the same shape as the importer mapping:

  {"external_id": "id", "columns": {
      "name": {"name": "name", "searchable": true},
      "price": {"name": "price", "type": "number"}
  }}

The server collection schema (field flags) is managed separately; this script
only maps source columns to field names and types before calling
POST /collections/{collection_id}/items/bulk in batches of 1000.

Environment:
  BEHYAAB_URL (default http://localhost:8000)
  BEHYAAB_API_KEY (optional; sent as X-API-Key for deployments that require it)
  BEHYAAB_COLLECTION_ID

Usage:
  python examples/push_items.py --file parts.xlsx --mapping mapping.json
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

MAX_BATCH_SIZE = 1000


def _cell_text(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _coerce(value: Any, field_type: str) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    if field_type == "number":
        if isinstance(value, bool):
            raise ValueError("not a number")
        if isinstance(value, int | float):
            return value
        text = str(value).replace(",", "").strip()
        try:
            return int(text)
        except ValueError:
            try:
                return float(text)
            except ValueError as exc:
                raise ValueError("not a number") from exc
    if field_type == "boolean":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in {"1", "true", "yes", "y", "بله", "درست"}:
            return True
        if text in {"0", "false", "no", "n", "خیر", "غلط"}:
            return False
        raise ValueError("not a boolean")
    if field_type == "date":
        return _cell_text(value)
    return _cell_text(value)


def _rows(path: Path) -> Iterator[list[Any]]:
    if path.suffix.lower() == ".csv":
        with path.open(newline="", encoding="utf-8-sig") as handle:
            yield from csv.reader(handle)
        return
    if path.suffix.lower() == ".xlsx":
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise SystemExit("openpyxl is required for .xlsx files") from exc
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            sheet = workbook.active
            for row in sheet.iter_rows(values_only=True):
                yield list(row)
        finally:
            workbook.close()
        return
    raise ValueError(f"unsupported file type: {path.suffix} (use .csv or .xlsx)")


def _parse_mapping(data: Any) -> tuple[str, list[tuple[str, str, str]]]:
    if not isinstance(data, dict):
        raise TypeError("mapping must be a JSON object")
    external_id = str(data.get("external_id", "")).strip()
    if not external_id:
        raise ValueError("mapping external_id must not be blank")
    raw_columns = data.get("columns")
    if not isinstance(raw_columns, dict) or not raw_columns:
        raise ValueError("mapping columns must be a non-empty object")
    columns: list[tuple[str, str, str]] = []
    names: set[str] = set()
    for source, value in raw_columns.items():
        if isinstance(value, str):
            name, field_type = value.strip(), "text"
        elif isinstance(value, dict):
            name = str(value.get("name", "")).strip()
            field_type = str(value.get("type", "text")).strip() or "text"
        else:
            raise TypeError("mapping column must be a string or object")
        if not source.strip() or not name:
            raise ValueError("mapping column and field names must not be blank")
        if name in names:
            raise ValueError("duplicate field name in mapping")
        names.add(name)
        columns.append((str(source), name, field_type))
    return external_id, columns


def _items(
    path: Path, external_id_column: str, columns: list[tuple[str, str, str]]
) -> list[dict[str, Any]]:
    rows = [row for row in _rows(path) if any(v is not None and v != "" for v in row)]
    if not rows:
        return []
    headers = ["" if value is None else _cell_text(value) for value in rows[0]]
    missing = [
        name
        for name in [external_id_column, *(c[0] for c in columns)]
        if name not in headers
    ]
    if missing:
        raise ValueError(f"missing columns in file: {', '.join(missing)}")
    index = {header: position for position, header in enumerate(headers)}
    items: list[dict[str, Any]] = []
    for line, raw in enumerate(rows[1:], start=2):
        external_value = (
            raw[index[external_id_column]]
            if index[external_id_column] < len(raw)
            else None
        )
        if external_value is None or _cell_text(external_value) == "":
            raise ValueError(f"row {line}: blank external_id")
        fields: dict[str, Any] = {}
        for source, name, field_type in columns:
            position = index[source]
            value = raw[position] if position < len(raw) else None
            try:
                coerced = _coerce(value, field_type)
            except ValueError as exc:
                raise ValueError(
                    f"row {line}: invalid {field_type} in {source!r}"
                ) from exc
            if coerced is not None:
                fields[name] = coerced
        items.append({"external_id": _cell_text(external_value), "fields": fields})
    return items


def _post_batch(
    base_url: str, collection_id: str, batch: list[dict[str, Any]], api_key: str | None
) -> None:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["X-API-Key"] = api_key
    request = Request(
        f"{base_url}/collections/{collection_id}/items/bulk",
        data=json.dumps({"items": batch}, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urlopen(request, timeout=120) as response:
        response.read()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--file", required=True, type=Path)
    parser.add_argument("--mapping", required=True, type=Path)
    parser.add_argument(
        "--collection-id", default=os.environ.get("BEHYAAB_COLLECTION_ID")
    )
    parser.add_argument(
        "--url", default=os.environ.get("BEHYAAB_URL", "http://localhost:8000")
    )
    parser.add_argument("--api-key", default=os.environ.get("BEHYAAB_API_KEY"))
    parser.add_argument("--batch-size", type=int, default=MAX_BATCH_SIZE)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    if not args.collection_id:
        parser.error("set --collection-id or BEHYAAB_COLLECTION_ID")
    if not 1 <= args.batch_size <= MAX_BATCH_SIZE:
        parser.error(f"--batch-size must be between 1 and {MAX_BATCH_SIZE}")

    try:
        mapping_data = json.loads(args.mapping.read_text(encoding="utf-8"))
        external_id_column, columns = _parse_mapping(mapping_data)
        items = _items(args.file, external_id_column, columns)
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        print(f"Mapping failed: {exc}", file=sys.stderr)
        return 1

    batches = [
        items[start : start + args.batch_size]
        for start in range(0, len(items), args.batch_size)
    ]
    if not args.dry_run:
        base_url = args.url.rstrip("/")
        try:
            for batch in batches:
                _post_batch(base_url, args.collection_id, batch, args.api_key)
        except HTTPError as exc:
            print(
                f"HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')}",
                file=sys.stderr,
            )
            return 1
        except (URLError, TimeoutError) as exc:
            reason = getattr(exc, "reason", exc)
            print(f"Request failed: {reason}", file=sys.stderr)
            return 1
    print(
        json.dumps(
            {
                "items": len(items),
                "batches": len(batches),
                "dry_run": args.dry_run,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
