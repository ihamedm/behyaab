"""Tests for the synthetic electronics-shop catalogue."""

from __future__ import annotations

import json
import os
from pathlib import Path

import psycopg
import pytest

from behyaab.catalogue import (
    CAPACITY,
    DEFAULT_COUNT,
    HEADER_BY_FIELD,
    MAPPING,
    generate_rows,
    main,
    write_catalogue,
)
from behyaab.db import apply_migrations
from behyaab.importer import ColumnMapping, import_table, read_table

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


def test_generate_catalogue_is_deterministic_and_large():
    assert DEFAULT_COUNT >= 20000
    assert CAPACITY >= DEFAULT_COUNT
    rows = generate_rows()
    assert len(rows) == DEFAULT_COUNT
    assert len({row["external_id"] for row in rows}) == DEFAULT_COUNT
    assert rows == generate_rows()
    assert rows != generate_rows(seed=1405)

    assert len({row["external_id"] for row in rows}) == len(rows)
    assert len({row["category"] for row in rows}) >= 20
    assert any(row["part_code"] == "78L05" for row in rows)
    assert any(row["part_code"] == "AMS1117-5.0" for row in rows)
    assert any(row["stock"] == 0 and not row["in_stock"] for row in rows)
    assert all(row["in_stock"] == (row["stock"] > 0) for row in rows)
    assert all(row["sale_price"] > row["purchase_price"] > 0 for row in rows)

    hero_78 = next(
        row for row in rows if row["part_code"] == "78L05" and row["shelf"] == "B-14"
    )
    assert hero_78["package"] == "TO-92"
    assert hero_78["stock"] == 120
    assert (hero_78["purchase_price"], hero_78["sale_price"]) == (4000, 6000)
    assert "رگولاتور" in hero_78["description"]
    assert "5 ولت" in hero_78["description"]
    hero_ams = next(
        row
        for row in rows
        if row["part_code"] == "AMS1117-5.0" and row["shelf"] == "C-03"
    )
    assert hero_ams["package"] == "SOT-223"
    assert hero_ams["stock"] == 45
    assert (hero_ams["purchase_price"], hero_ams["sale_price"]) == (8000, 12000)

    for bad in (0, -1, CAPACITY + 1):
        with pytest.raises(ValueError):
            generate_rows(bad)


def test_write_csv_xlsx_and_mapping(tmp_path: Path):
    rows = generate_rows(60)
    csv_path = tmp_path / "parts.csv"
    write_catalogue(csv_path, rows)
    headers, records = read_table(csv_path)
    assert headers == list(HEADER_BY_FIELD.values())
    assert len(records) == 60
    assert records[0]["کد کالا"] == "SKU-000001"
    assert records[0]["نام قطعه"] == rows[0]["name"]
    assert records[0]["قیمت خرید"] == "4000"
    assert records[0]["موجود"] == "True"

    mapping = ColumnMapping.model_validate(MAPPING)
    purchase = mapping.columns["قیمت خرید"]
    assert (purchase.name, purchase.type, purchase.restricted, purchase.returned) == (
        "purchase_price",
        "number",
        True,
        True,
    )
    assert mapping.columns["شماره قطعه"].type == "code"
    assert mapping.columns["موجود"].type == "boolean"
    assert mapping.columns["توضیحات"].searchable is True

    xlsx_path = tmp_path / "parts.xlsx"
    write_catalogue(xlsx_path, rows[:10])
    x_headers, x_records = read_table(xlsx_path)
    assert x_headers == headers
    assert len(x_records) == 10
    assert x_records[0]["قیمت خرید"] == 4000
    assert x_records[0]["موجود"] is True

    mapping_path = tmp_path / "mapping.json"
    main(
        [
            "--output",
            str(tmp_path / "cli.csv"),
            "--mapping",
            str(mapping_path),
            "--count",
            "30",
        ]
    )
    assert json.loads(mapping_path.read_text(encoding="utf-8")) == MAPPING
    assert len(read_table(tmp_path / "cli.csv")[1]) == 30
    with pytest.raises(ValueError):
        write_catalogue(tmp_path / "parts.txt", rows[:1])


@requires_db
def test_import_catalogue_subset_with_flags(tmp_path: Path):
    rows = generate_rows(40)
    path = tmp_path / "parts.csv"
    write_catalogue(path, rows)
    mapping = ColumnMapping.model_validate(MAPPING)

    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        apply_migrations(conn)
        workspace_id = conn.execute(
            "INSERT INTO workspaces (name) VALUES (gen_random_uuid()::text)"
            " RETURNING id"
        ).fetchone()[0]
        collection_id = conn.execute(
            "INSERT INTO collections (workspace_id, name)"
            " VALUES (%s, gen_random_uuid()::text) RETURNING id",
            (workspace_id,),
        ).fetchone()[0]

        try:
            result = import_table(conn, collection_id, path, mapping)
            assert (result.inserted, result.updated, result.unchanged) == (40, 0, 0)
            flags = {
                row[0]: tuple(row[1:])
                for row in conn.execute(
                    "SELECT name, field_type, searchable, filterable, returned,"
                    " restricted FROM collection_fields WHERE collection_id = %s",
                    (collection_id,),
                ).fetchall()
            }
            assert flags["purchase_price"] == ("number", False, True, True, True)
            assert flags["sale_price"] == ("number", False, True, True, False)
            assert flags["part_code"] == ("code", True, True, True, False)
            assert flags["description"] == ("text", True, False, True, False)

            external_id, fields = conn.execute(
                "SELECT external_id, fields FROM items"
                " WHERE collection_id = %s AND external_id = 'SKU-000001'",
                (collection_id,),
            ).fetchone()
            assert external_id == "SKU-000001"
            assert fields["purchase_price"] == 4000
            assert fields["sale_price"] == 6000
            assert fields["in_stock"] is True
            assert fields["shelf"] == "B-14"
            assert "رگولاتور" in fields["description"]
        finally:
            conn.execute("DELETE FROM workspaces WHERE id = %s", (workspace_id,))
