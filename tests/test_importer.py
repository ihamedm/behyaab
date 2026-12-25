"""Tests for the CSV/XLSX importer."""

import os
import uuid
from datetime import date
from pathlib import Path

import psycopg
import pytest
from openpyxl import Workbook
from pydantic import ValidationError

from behyaab.db import apply_migrations
from behyaab.importer import ColumnMapping, import_table, read_table

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


def test_read_table_csv_skips_blank_rows(tmp_path: Path):
    path = tmp_path / "items.csv"
    path.write_text(
        "\ufeffکد,نام\n1001,رگولاتور\n,\n1002,منبع تغذیه\n",
        encoding="utf-8",
    )
    headers, rows = read_table(path)
    assert headers == ["کد", "نام"]
    assert rows == [
        {"کد": "1001", "نام": "رگولاتور"},
        {"کد": "1002", "نام": "منبع تغذیه"},
    ]


def test_read_table_xlsx_reads_headers_and_values(tmp_path: Path):
    path = tmp_path / "items.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["کد", "نام", "قیمت", "تاریخ"])
    sheet.append([1001, "رگولاتور", 125000, date(2026, 1, 2)])
    sheet.append([None, None, None, None])
    sheet.append([1002, "منبع تغذیه", 250000.5, None])
    workbook.save(path)

    headers, rows = read_table(path)
    assert headers == ["کد", "نام", "قیمت", "تاریخ"]
    assert len(rows) == 2
    assert rows[0]["نام"] == "رگولاتور"
    assert rows[0]["قیمت"] == 125000
    assert rows[1]["کد"] == 1002.0


def test_mapping_normalizes_shorthand_and_rejects_duplicates():
    mapping = ColumnMapping.model_validate(
        {"external_id": " کد ", "columns": {"نام": " name "}}
    )
    assert mapping.external_id == "کد"
    assert mapping.columns["نام"].name == "name"
    assert mapping.columns["نام"].type == "text"

    with pytest.raises(ValidationError, match="duplicate field name"):
        ColumnMapping.model_validate(
            {"external_id": "کد", "columns": {"نام": "name", "عنوان": "name"}}
        )
    with pytest.raises(ValidationError):
        ColumnMapping.model_validate({"external_id": "کد", "columns": {}})


@requires_db
class TestImporterDatabase:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    @pytest.fixture()
    def collection_id(self, conn):
        workspace_id = conn.execute(
            "INSERT INTO workspaces (name) VALUES (gen_random_uuid()::text) RETURNING id"
        ).fetchone()[0]
        return conn.execute(
            "INSERT INTO collections (workspace_id, name)"
            " VALUES (%s, gen_random_uuid()::text) RETURNING id",
            (workspace_id,),
        ).fetchone()[0]

    @staticmethod
    def mapping():
        return ColumnMapping.model_validate(
            {
                "external_id": "کد",
                "columns": {
                    "نام": {"name": "name", "searchable": True},
                    "قیمت": {"name": "price", "type": "number", "filterable": True},
                    "قفسه": {"name": "shelf", "searchable": True},
                    "مخفی": {
                        "name": "secret",
                        "searchable": True,
                        "restricted": True,
                        "returned": False,
                    },
                },
            }
        )

    def test_reimport_changes_only_changed_rows(
        self, tmp_path: Path, conn, collection_id
    ):
        path = tmp_path / "parts.csv"
        original = (
            "کد,نام,قیمت,قفسه,مخفی\n"
            "SKU-1,رگولاتور ۵ ولت,100,قفسه ۳,راز\n"
            "SKU-2,منبع تغذیه,200,قفسه ۴,راز ۲\n"
        )
        path.write_text(original, encoding="utf-8")

        def job_count():
            return conn.execute(
                "SELECT count(*) FROM jobs WHERE collection_id = %s", (collection_id,)
            ).fetchone()[0]

        first = import_table(conn, collection_id, path, self.mapping())
        assert (first.inserted, first.updated, first.unchanged) == (2, 0, 0)
        rows = conn.execute(
            "SELECT external_id, id, fields, updated_at FROM items"
            " WHERE collection_id = %s ORDER BY external_id",
            (collection_id,),
        ).fetchall()
        assert rows[0][0] == "SKU-1"
        assert rows[0][2] == {
            "name": "رگولاتور ۵ ولت",
            "price": 100,
            "shelf": "قفسه ۳",
            "secret": "راز",
        }
        assert rows[1][2]["price"] == 200
        assert job_count() == 2
        flags = conn.execute(
            "SELECT field_type, searchable, filterable, returned, restricted"
            " FROM collection_fields WHERE collection_id = %s AND name = 'secret'",
            (collection_id,),
        ).fetchone()
        assert flags == ("text", True, False, False, True)
        items = {row[0]: (row[1], row[3]) for row in rows}

        second = import_table(conn, collection_id, path, self.mapping())
        assert (second.inserted, second.updated, second.unchanged) == (0, 0, 2)
        assert job_count() == 2
        current = conn.execute(
            "SELECT external_id, id, updated_at FROM items"
            " WHERE collection_id = %s ORDER BY external_id",
            (collection_id,),
        ).fetchall()
        assert [(row[0], row[1], row[2]) for row in current] == [
            ("SKU-1", items["SKU-1"][0], items["SKU-1"][1]),
            ("SKU-2", items["SKU-2"][0], items["SKU-2"][1]),
        ]

        path.write_text(original.replace(",100,", ",150,"), encoding="utf-8")
        third = import_table(conn, collection_id, path, self.mapping())
        assert (third.inserted, third.updated, third.unchanged) == (0, 1, 1)
        assert job_count() == 3
        current = conn.execute(
            "SELECT external_id, id, fields, updated_at FROM items"
            " WHERE collection_id = %s ORDER BY external_id",
            (collection_id,),
        ).fetchall()
        assert current[0][1] == items["SKU-1"][0]
        assert current[0][2]["price"] == 150
        assert current[0][3] > items["SKU-1"][1]
        assert current[1][3] == items["SKU-2"][1]

        path.write_text(
            original.replace(",100,", ",150,") + "SKU-3,خازن,50,قفسه ۱,راز ۳\n",
            encoding="utf-8",
        )
        fourth = import_table(conn, collection_id, path, self.mapping())
        assert (fourth.inserted, fourth.updated, fourth.unchanged) == (1, 0, 2)
        assert job_count() == 4

    def test_import_xlsx_with_typed_fields(self, tmp_path: Path, conn, collection_id):
        path = tmp_path / "parts.xlsx"
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["کد", "نام", "قیمت", "فعال", "تاریخ"])
        sheet.append([1001, "رگولاتور", 125000, True, date(2026, 1, 2)])
        workbook.save(path)
        mapping = ColumnMapping.model_validate(
            {
                "external_id": "کد",
                "columns": {
                    "نام": {"name": "name", "searchable": True},
                    "قیمت": {"name": "price", "type": "number"},
                    "فعال": {"name": "active", "type": "boolean"},
                    "تاریخ": {"name": "added", "type": "date"},
                },
            }
        )

        result = import_table(conn, collection_id, path, mapping)
        assert (result.inserted, result.updated, result.unchanged) == (1, 0, 0)
        row = conn.execute(
            "SELECT external_id, fields FROM items WHERE collection_id = %s",
            (collection_id,),
        ).fetchone()
        assert row[0] == "1001"
        assert row[1]["name"] == "رگولاتور"
        assert row[1]["price"] == 125000
        assert row[1]["active"] is True
        assert row[1]["added"].startswith("2026-01-02")

    def test_import_validates_columns_rows_and_collection(
        self, tmp_path: Path, conn, collection_id
    ):
        path = tmp_path / "parts.csv"
        mapping = self.mapping()
        path.write_text("کد,نام\nSKU-1,رگولاتور\n", encoding="utf-8")
        with pytest.raises(ValueError, match="mapped columns missing"):
            import_table(conn, collection_id, path, mapping)

        path.write_text(
            "کد,نام,قیمت,قفسه,مخفی\n,رگولاتور,100,قفسه ۱,راز\n", encoding="utf-8"
        )
        with pytest.raises(ValueError, match="blank external_id"):
            import_table(conn, collection_id, path, mapping)
        assert (
            conn.execute(
                "SELECT count(*) FROM items WHERE collection_id = %s", (collection_id,)
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM collection_fields WHERE collection_id = %s",
                (collection_id,),
            ).fetchone()[0]
            == 0
        )

        path.write_text(
            "کد,نام,قیمت,قفسه,مخفی\nSKU-1,رگولاتور,100,قفسه ۱,راز\n", encoding="utf-8"
        )
        with pytest.raises(LookupError, match="collection not found"):
            import_table(conn, uuid.uuid4(), path, mapping)
