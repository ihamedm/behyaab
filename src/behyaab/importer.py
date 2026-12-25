"""Excel/CSV importer with column mapping and change-only re-imports.

Re-import compares mapped fields in Postgres and updates only rows whose fields
changed, so unchanged rows keep their timestamp and enqueue no indexing job.
"""

from __future__ import annotations

import argparse
import csv
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, model_validator

from behyaab.config import settings
from behyaab.jobs import enqueue_item_job

FieldType = Literal["text", "code", "number", "boolean", "date"]


class ColumnSpec(BaseModel):
    name: str = Field(min_length=1)
    type: FieldType = "text"
    searchable: bool = False
    filterable: bool = False
    returned: bool = True
    restricted: bool = False


class ColumnMapping(BaseModel):
    external_id: str = Field(min_length=1)
    columns: dict[str, str | ColumnSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def normalize_columns(self) -> ColumnMapping:
        specs: dict[str, ColumnSpec] = {}
        names: set[str] = set()
        for source, value in self.columns.items():
            source = source.strip()
            if not source:
                raise ValueError("mapping column name must not be blank")
            spec = ColumnSpec(name=value) if isinstance(value, str) else value
            spec.name = spec.name.strip()
            if not spec.name:
                raise ValueError(f"field name for column {source!r} must not be blank")
            if spec.name in names:
                raise ValueError(f"duplicate field name in mapping: {spec.name}")
            names.add(spec.name)
            specs[source] = spec
        self.external_id = self.external_id.strip()
        if not self.external_id:
            raise ValueError("external_id column must not be blank")
        self.columns = specs
        return self


@dataclass(frozen=True)
class ImportResult:
    inserted: int
    updated: int
    unchanged: int


def _cell_text(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _coerce(value: Any, field_type: FieldType) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    if field_type == "number":
        if isinstance(value, bool):
            raise ValueError(f"not a number: {value!r}")
        if isinstance(value, int | float):
            return value
        text = str(value).replace(",", "").strip()
        try:
            return int(text)
        except ValueError:
            try:
                return float(text)
            except ValueError as exc:
                raise ValueError(f"not a number: {value!r}") from exc
    if field_type == "boolean":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in {"1", "true", "yes", "y", "بله", "درست"}:
            return True
        if text in {"0", "false", "no", "n", "خیر", "غلط"}:
            return False
        raise ValueError(f"not a boolean: {value!r}")
    if field_type == "date":
        if isinstance(value, datetime | date):
            return value.isoformat()
        return _cell_text(value)
    return _cell_text(value)


def _csv_rows(path: Path, encoding: str) -> Iterator[list[Any]]:
    with path.open(newline="", encoding=encoding) as handle:
        yield from csv.reader(handle)


def _xlsx_rows(path: Path) -> Iterator[list[Any]]:
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook.active
        for row in sheet.iter_rows(values_only=True):
            yield list(row)
    finally:
        workbook.close()


def read_table(
    path: Path, encoding: str = "utf-8-sig"
) -> tuple[list[str], list[dict[str, Any]]]:
    """Read a CSV or XLSX file into (headers, rows keyed by header)."""
    suffix = path.suffix.lower()
    if suffix == ".csv":
        raw_rows = _csv_rows(path, encoding)
    elif suffix == ".xlsx":
        raw_rows = _xlsx_rows(path)
    else:
        raise ValueError(f"unsupported file type: {path.suffix} (use .csv or .xlsx)")

    rows = (
        list(row) for row in raw_rows if any(v is not None and v != "" for v in row)
    )
    try:
        header_row = next(rows)
    except StopIteration as exc:
        raise ValueError("file is empty") from exc
    headers = ["" if value is None else _cell_text(value) for value in header_row]
    if any(not header for header in headers):
        raise ValueError("every header cell must be non-empty")
    if len(set(headers)) != len(headers):
        raise ValueError("duplicate header names in file")

    records: list[dict[str, Any]] = []
    for raw in rows:
        padded = raw + [None] * (len(headers) - len(raw))
        records.append(dict(zip(headers, padded, strict=False)))
    return headers, records


def _row_fields(
    mapping: ColumnMapping, row: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    external_value = row.get(mapping.external_id)
    if external_value is None or _cell_text(external_value) == "":
        raise ValueError(f"blank external_id in column {mapping.external_id!r}")
    external_id = _cell_text(external_value)
    fields: dict[str, Any] = {}
    for source, spec in mapping.columns.items():
        value = _coerce(row.get(source), spec.type)
        if value is not None:
            fields[spec.name] = value
    return external_id, fields


def _apply_mapping(
    conn: psycopg.Connection, collection_id: UUID, mapping: ColumnMapping
) -> None:
    exists = conn.execute(
        "SELECT 1 FROM collections WHERE id = %s", (collection_id,)
    ).fetchone()
    if exists is None:
        raise LookupError(f"collection not found: {collection_id}")
    for ordinal, spec in enumerate(mapping.columns.values()):
        conn.execute(
            "INSERT INTO collection_fields"
            " (collection_id, name, field_type, searchable, filterable, returned,"
            " restricted, ordinal)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (collection_id, name) DO UPDATE SET"
            " field_type = EXCLUDED.field_type,"
            " searchable = EXCLUDED.searchable,"
            " filterable = EXCLUDED.filterable,"
            " returned = EXCLUDED.returned,"
            " restricted = EXCLUDED.restricted,"
            " ordinal = EXCLUDED.ordinal",
            (
                collection_id,
                spec.name,
                spec.type,
                spec.searchable,
                spec.filterable,
                spec.returned,
                spec.restricted,
                ordinal,
            ),
        )


def import_table(
    conn: psycopg.Connection,
    collection_id: UUID,
    path: Path,
    mapping: ColumnMapping,
    encoding: str = "utf-8-sig",
) -> ImportResult:
    """Import a CSV/XLSX file into a collection, touching only changed rows."""
    headers, rows = read_table(path, encoding)
    if mapping.external_id not in headers:
        raise ValueError(f"missing external_id column in file: {mapping.external_id!r}")
    missing = [source for source in mapping.columns if source not in headers]
    if missing:
        raise ValueError(f"mapped columns missing from file: {', '.join(missing)}")

    item_rows: dict[str, dict[str, Any]] = {}
    for row in rows:
        external_id, fields = _row_fields(mapping, row)
        item_rows[external_id] = fields

    inserted = updated = unchanged = 0
    with conn.transaction():
        _apply_mapping(conn, collection_id, mapping)
        for external_id, fields in item_rows.items():
            result = conn.execute(
                "INSERT INTO items (collection_id, external_id, fields)"
                " VALUES (%s, %s, %s)"
                " ON CONFLICT (collection_id, external_id) DO UPDATE"
                " SET fields = EXCLUDED.fields, updated_at = now()"
                " WHERE items.fields IS DISTINCT FROM EXCLUDED.fields"
                " RETURNING id, (xmax = 0) AS inserted",
                (collection_id, external_id, Jsonb(fields)),
            ).fetchone()
            if result is None:
                unchanged += 1
                continue
            item_id, was_inserted = result
            if was_inserted:
                inserted += 1
            else:
                updated += 1
            enqueue_item_job(conn, collection_id, item_id)
    return ImportResult(inserted=inserted, updated=updated, unchanged=unchanged)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Import CSV/XLSX rows into a collection"
    )
    parser.add_argument("--collection-id", required=True, type=UUID)
    parser.add_argument("--file", required=True, type=Path)
    parser.add_argument("--mapping", required=True, type=Path)
    parser.add_argument("--encoding", default="utf-8-sig")
    args = parser.parse_args(argv)

    mapping = ColumnMapping.model_validate_json(
        args.mapping.read_text(encoding="utf-8")
    )
    if not settings.database_url:
        raise RuntimeError("BEHYAAB_DATABASE_URL is not set")
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        result = import_table(
            conn, args.collection_id, args.file, mapping, args.encoding
        )
    print(json.dumps(result.__dict__, ensure_ascii=False))


if __name__ == "__main__":
    main()
