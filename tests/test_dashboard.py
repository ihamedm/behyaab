"""Tests for dashboard collections, field mapping, imports and jobs (P6.2)."""

from __future__ import annotations

import io
import os
import re

import psycopg
import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from behyaab import dashboard as dashboard_module
from behyaab.auth import COOKIE_NAME, create_session, create_user
from behyaab.db import apply_migrations, get_db
from behyaab.main import create_app

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)

CSV_DATA = (
    "\ufeffکد,نام,قیمت,خرید\n"
    "SKU-1,رگولاتور پنج ولت,125000,80000\n"
    "SKU-2,منبع تغذیه ۱۲ ولت,250000,170000\n"
    ",,,,,,\n"
)

IMPORT_FIELDS = {
    "external_id": "کد",
    "include_1": "on",
    "field_1": "نام",
    "ftype_1": "text",
    "searchable_1": "on",
    "returned_1": "on",
    "include_2": "on",
    "field_2": "قیمت",
    "ftype_2": "number",
    "filterable_2": "on",
    "returned_2": "on",
    "include_3": "on",
    "field_3": "خرید",
    "ftype_3": "number",
    "returned_3": "on",
    "restricted_3": "on",
}


@requires_db
class TestDashboardCollections:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture(autouse=True)
    def cleanup(self, tmp_path, monkeypatch):
        monkeypatch.setattr(dashboard_module, "IMPORT_DIR", tmp_path / "imports")
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute("DELETE FROM workspaces WHERE name LIKE 'dash-test-%'")

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    @pytest.fixture()
    def workspace(self, conn):
        row = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('dash-test-' || gen_random_uuid()::text)"
            " RETURNING id, name"
        ).fetchone()
        return row[0], row[1]

    @pytest.fixture()
    def client(self):
        app = create_app()

        def override_get_db():
            with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
                yield connection

        app.dependency_overrides[get_db] = override_get_db
        with TestClient(app) as test_client:
            yield test_client

    def _login(self, conn, workspace_id, role="admin"):
        user = create_user(
            conn,
            workspace_id,
            f"{role}-{workspace_id}@dash-test.example",
            "secret-pass-123",
            role=role,
            name=f"کاربر {role}",
        )
        return {COOKIE_NAME: create_session(conn, user.id)}, user

    def _use(self, client, cookies):
        client.cookies.clear()
        for name, value in cookies.items():
            client.cookies.set(name, value)

    def _create_collection(self, client, name="قطعات"):
        response = client.post(
            "/dashboard/collections",
            data={"name": name},
            follow_redirects=False,
        )
        assert response.status_code == 303
        return response.headers["location"].split("?")[0].rsplit("/", 1)[-1]

    def _upload(self, client, collection_id, content, filename="parts.csv"):
        return client.post(
            f"/dashboard/collections/{collection_id}/uploads",
            files={"file": (filename, content.encode("utf-8"), "text/csv")},
        )

    def _upload_id(self, html_text):
        match = re.search(r'name="upload_id" value="([0-9a-f]{32})"', html_text)
        assert match is not None
        return match.group(1)

    def _import_csv(self, client, collection_id, content=CSV_DATA):
        upload = self._upload(client, collection_id, content)
        assert upload.status_code == 200
        upload_id = self._upload_id(upload.text)
        return client.post(
            f"/dashboard/collections/{collection_id}/import",
            data={"upload_id": upload_id, **IMPORT_FIELDS},
            follow_redirects=False,
        )

    def test_permissions_create_list_escape_and_isolation(
        self, client, conn, workspace
    ):
        workspace_id, _ = workspace
        admin_cookies, _ = self._login(conn, workspace_id, "admin")
        viewer_cookies, _ = self._login(conn, workspace_id, "viewer")
        other_row = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('dash-test-other-' || gen_random_uuid()::text)"
            " RETURNING id"
        ).fetchone()
        other_cookies, _ = self._login(conn, other_row[0], "owner")

        redirect = client.get("/dashboard/collections", follow_redirects=False)
        assert redirect.status_code == 303
        assert redirect.headers["location"] == "/login?next=/dashboard/collections"

        self._use(client, viewer_cookies)
        forbidden = client.post("/dashboard/collections", data={"name": "ممنوع"})
        assert forbidden.status_code == 403
        assert "دسترسی غیرمجاز" in forbidden.text

        empty = client.get("/dashboard/collections")
        assert empty.status_code == 200
        assert "هنوز کالکشنی وجود ندارد." in empty.text
        assert "ایجاد کالکشن جدید" not in empty.text

        self._use(client, admin_cookies)
        blank = client.post("/dashboard/collections", data={"name": "   "})
        assert blank.status_code == 400
        assert "نام کالکشن باید بین ۱ تا ۲۰۰ نویسه باشد." in blank.text

        collection_id = self._create_collection(client, "<b>قطعات</b>")
        duplicate = client.post(
            "/dashboard/collections", data={"name": " <b>قطعات</b> "}
        )
        assert duplicate.status_code == 400
        assert "کالکشنی با این نام در این فضای کاری وجود دارد." in duplicate.text

        self._use(client, viewer_cookies)
        listing = client.get("/dashboard/collections")
        assert listing.status_code == 200
        assert "&lt;b&gt;قطعات&lt;/b&gt;" in listing.text
        assert "<b>قطعات</b>" not in listing.text
        assert f"/dashboard/collections/{collection_id}" in listing.text
        assert listing.headers["cache-control"] == "no-store"

        detail = client.get(f"/dashboard/collections/{collection_id}")
        assert detail.status_code == 200
        assert "&lt;b&gt;قطعات&lt;/b&gt;" in detail.text
        assert "هنوز فیلدی ثبت نشده است." in detail.text
        assert (
            f'action="/dashboard/collections/{collection_id}/fields"' not in detail.text
        )
        assert "بارگذاری و پیش‌نمایش" not in detail.text

        # Viewers cannot edit fields or upload/import data.
        assert (
            client.post(
                f"/dashboard/collections/{collection_id}/fields",
                data={"field_count": "0"},
            ).status_code
            == 403
        )
        assert self._upload(client, collection_id, CSV_DATA).status_code == 403
        assert (
            client.post(
                f"/dashboard/collections/{collection_id}/import",
                data={"upload_id": "0" * 32, "external_id": "کد"},
            ).status_code
            == 403
        )

        # Another workspace cannot see or edit this collection.
        self._use(client, other_cookies)
        assert client.get(f"/dashboard/collections/{collection_id}").status_code == 404
        assert (
            client.post(
                f"/dashboard/collections/{collection_id}/fields",
                data={"field_count": "0"},
            ).status_code
            == 404
        )
        assert (
            f"/dashboard/collections/{collection_id}"
            not in client.get("/dashboard/collections").text
        )

    def test_upload_preview_import_reimport_and_jobs(self, client, conn, workspace):
        workspace_id, _ = workspace
        cookies, _ = self._login(conn, workspace_id, "admin")
        self._use(client, cookies)
        collection_id = self._create_collection(client)

        upload = self._upload(
            client,
            collection_id,
            CSV_DATA,
            filename="<img src=x onerror=alert(1)>.csv",
        )
        assert upload.status_code == 200
        assert "&lt;img src=x onerror=alert(1)&gt;.csv" in upload.text
        assert "<img src=x onerror" not in upload.text
        assert "۴ ستون، ۲ ردیف" in upload.text
        upload_id = self._upload_id(upload.text)
        upload_path = dashboard_module.IMPORT_DIR / f"{upload_id}.csv"
        assert upload_path.exists()

        imported = client.post(
            f"/dashboard/collections/{collection_id}/import",
            data={"upload_id": upload_id, **IMPORT_FIELDS},
            follow_redirects=False,
        )
        assert imported.status_code == 303
        assert imported.headers["location"].endswith("?imported=2,0,0")
        assert not upload_path.exists()

        detail = client.get(imported.headers["location"])
        assert detail.status_code == 200
        assert "۲ آیتم جدید" in detail.text
        assert "نوع" in detail.text
        assert "محرمانه" in detail.text

        fields = conn.execute(
            "SELECT name, field_type, searchable, filterable, returned, restricted"
            " FROM collection_fields WHERE collection_id = %s ORDER BY ordinal",
            (collection_id,),
        ).fetchall()
        assert fields == [
            ("نام", "text", True, False, True, False),
            ("قیمت", "number", False, True, True, False),
            ("خرید", "number", False, False, True, True),
        ]
        items = conn.execute(
            "SELECT external_id, fields FROM items WHERE collection_id = %s"
            " ORDER BY external_id",
            (collection_id,),
        ).fetchall()
        assert items == [
            ("SKU-1", {"نام": "رگولاتور پنج ولت", "قیمت": 125000, "خرید": 80000}),
            ("SKU-2", {"نام": "منبع تغذیه ۱۲ ولت", "قیمت": 250000, "خرید": 170000}),
        ]
        jobs = conn.execute(
            "SELECT status, kind FROM jobs WHERE collection_id = %s",
            (collection_id,),
        ).fetchall()
        assert jobs == [("queued", "index_item"), ("queued", "index_item")]

        listing = client.get("/dashboard/collections")
        assert "در صف: ۲" in listing.text

        # Re-uploading the same file enqueues no new jobs.
        unchanged = self._import_csv(client, collection_id)
        assert unchanged.status_code == 303
        assert unchanged.headers["location"].endswith("?imported=0,0,2")
        assert (
            conn.execute(
                "SELECT count(*) FROM jobs WHERE collection_id = %s", (collection_id,)
            ).fetchone()[0]
            == 2
        )

        changed_csv = CSV_DATA.replace("125000", "130000")
        changed = self._import_csv(client, collection_id, changed_csv)
        assert changed.status_code == 303
        assert changed.headers["location"].endswith("?imported=0,1,1")
        assert (
            conn.execute(
                "SELECT count(*) FROM jobs WHERE collection_id = %s", (collection_id,)
            ).fetchone()[0]
            == 3
        )

        # Job status page shows job and collection counts.
        jobs_page = client.get("/dashboard/jobs")
        assert jobs_page.status_code == 200
        assert "در صف: ۳" in jobs_page.text
        assert "نمایه‌سازی آیتم" in jobs_page.text
        assert "قطعات" in jobs_page.text
        assert jobs_page.headers["cache-control"] == "no-store"
        other = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('dash-test-jobs-' || gen_random_uuid()::text)"
            " RETURNING id"
        ).fetchone()[0]
        other_cookies, _ = self._login(conn, other, "owner")
        self._use(client, other_cookies)
        other_jobs = client.get("/dashboard/jobs")
        assert other_jobs.status_code == 200
        assert "قطعات" not in other_jobs.text
        assert "هنوز کاری ثبت نشده است." in other_jobs.text

        # Editing field mapping persists and preserves row count checks.
        self._use(client, cookies)
        field_rows = conn.execute(
            "SELECT name FROM collection_fields WHERE collection_id = %s"
            " ORDER BY ordinal",
            (collection_id,),
        ).fetchall()
        names = [row[0] for row in field_rows]
        data = {"field_count": str(len(names))}
        for index, name in enumerate(names):
            data[f"fname_{index}"] = name
            data[f"ftype_{index}"] = "code" if name == "نام" else "number"
            if name != "خرید":
                data[f"searchable_{index}"] = "on"
                data[f"returned_{index}"] = "on"
            if name == "قیمت":
                data[f"filterable_{index}"] = "on"
            if name == "خرید":
                data[f"restricted_{index}"] = "on"
        saved = client.post(
            f"/dashboard/collections/{collection_id}/fields",
            data=data,
            follow_redirects=False,
        )
        assert saved.status_code == 303
        assert saved.headers["location"].endswith("?fields_saved=1")
        after = conn.execute(
            "SELECT name, field_type, searchable, filterable, returned, restricted"
            " FROM collection_fields WHERE collection_id = %s ORDER BY ordinal",
            (collection_id,),
        ).fetchall()
        assert after == [
            ("نام", "code", True, False, True, False),
            ("قیمت", "number", True, True, True, False),
            ("خرید", "number", False, False, False, True),
        ]
        # Changing searchable/restricted re-enqueues the collection's items.
        assert (
            conn.execute(
                "SELECT count(*) FROM jobs WHERE collection_id = %s", (collection_id,)
            ).fetchone()[0]
            == 5
        )
        saved_again = client.post(
            f"/dashboard/collections/{collection_id}/fields",
            data=data,
            follow_redirects=False,
        )
        assert saved_again.status_code == 303
        assert (
            conn.execute(
                "SELECT count(*) FROM jobs WHERE collection_id = %s", (collection_id,)
            ).fetchone()[0]
            == 5
        )
        unrestricted = {k: v for k, v in data.items() if k != "restricted_2"}
        toggled = client.post(
            f"/dashboard/collections/{collection_id}/fields",
            data=unrestricted,
            follow_redirects=False,
        )
        assert toggled.status_code == 303
        assert (
            conn.execute(
                "SELECT count(*) FROM jobs WHERE collection_id = %s", (collection_id,)
            ).fetchone()[0]
            == 7
        )
        assert conn.execute(
            "SELECT restricted FROM collection_fields"
            " WHERE collection_id = %s AND name = 'خرید'",
            (collection_id,),
        ).fetchone() == (False,)
        assert (
            client.post(
                f"/dashboard/collections/{collection_id}/fields",
                data={**data, "ftype_0": "bogus"},
            ).status_code
            == 400
        )
        assert (
            client.post(
                f"/dashboard/collections/{collection_id}/fields",
                data={"field_count": "99"},
            ).status_code
            == 400
        )
        assert (
            client.post(
                f"/dashboard/collections/{collection_id}/fields",
                data={**data, "fname_0": "ناموجود"},
            ).status_code
            == 400
        )
        assert conn.execute(
            "SELECT name FROM collection_fields WHERE collection_id = %s"
            " ORDER BY ordinal",
            (collection_id,),
        ).fetchall() == [("نام",), ("قیمت",), ("خرید",)]

    def test_upload_xlsx_and_validation_errors(
        self, client, conn, workspace, monkeypatch
    ):
        workspace_id, _ = workspace
        cookies, _ = self._login(conn, workspace_id, "admin")
        self._use(client, cookies)
        collection_id = self._create_collection(client)

        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["کد", "نام"])
        sheet.append([1001, "رگولاتور"])
        buffer = io.BytesIO()
        workbook.save(buffer)
        xlsx_upload = client.post(
            f"/dashboard/collections/{collection_id}/uploads",
            files={
                "file": (
                    "parts.xlsx",
                    buffer.getvalue(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert xlsx_upload.status_code == 200
        assert "۲ ستون، ۱ ردیف" in xlsx_upload.text
        upload_id = self._upload_id(xlsx_upload.text)
        imported = client.post(
            f"/dashboard/collections/{collection_id}/import",
            data={
                "upload_id": upload_id,
                "external_id": "کد",
                "include_0": "on",
                "field_0": "کد",
                "ftype_0": "code",
                "searchable_0": "on",
                "returned_0": "on",
                "include_1": "on",
                "field_1": "نام",
                "ftype_1": "text",
                "searchable_1": "on",
                "returned_1": "on",
            },
            follow_redirects=False,
        )
        assert imported.status_code == 303
        assert imported.headers["location"].endswith("?imported=1,0,0")
        assert conn.execute(
            "SELECT field_type, searchable FROM collection_fields"
            " WHERE collection_id = %s AND name = 'کد'",
            (collection_id,),
        ).fetchone() == ("code", True)

        unsupported = self._upload(
            client, collection_id, "a,b\n1,2\n", filename="parts.txt"
        )
        assert unsupported.status_code == 400
        assert "فقط فایل‌های CSV یا XLSX پذیرفته می‌شوند." in unsupported.text

        corrupt = client.post(
            f"/dashboard/collections/{collection_id}/uploads",
            files={"file": ("broken.xlsx", b"not a zip", "application/octet-stream")},
        )
        assert corrupt.status_code == 400
        assert "خواندن فایل ممکن نشد" in corrupt.text

        monkeypatch.setattr(dashboard_module, "MAX_UPLOAD_BYTES", 10)
        too_big = self._upload(client, collection_id, CSV_DATA)
        assert too_big.status_code == 413
        assert "بیش از ۲۰ مگابایت" in too_big.text
        monkeypatch.setattr(dashboard_module, "MAX_UPLOAD_BYTES", 20 * 1024 * 1024)

        upload = self._upload(client, collection_id, CSV_DATA)
        upload_id = self._upload_id(upload.text)
        bad_external = client.post(
            f"/dashboard/collections/{collection_id}/import",
            data={
                "upload_id": upload_id,
                "external_id": "ستون‌ناموجود",
                "include_1": "on",
                "field_1": "نام",
            },
        )
        assert bad_external.status_code == 400
        assert "ستون شناسه بیرونی" in bad_external.text

        upload = self._upload(client, collection_id, CSV_DATA)
        upload_id = self._upload_id(upload.text)
        duplicate_fields = client.post(
            f"/dashboard/collections/{collection_id}/import",
            data={
                "upload_id": upload_id,
                "external_id": "کد",
                "include_1": "on",
                "field_1": "نام",
                "include_2": "on",
                "field_2": "نام",
            },
        )
        assert duplicate_fields.status_code == 400
        assert "ورود داده انجام نشد" in duplicate_fields.text

        bad_id = client.post(
            f"/dashboard/collections/{collection_id}/import",
            data={"upload_id": "../../etc/passwd", "external_id": "کد"},
        )
        assert bad_id.status_code == 400
        assert "شناسه فایل بارگذاری نامعتبر است" in bad_id.text

        missing_file = client.post(
            f"/dashboard/collections/{collection_id}/import",
            data={"upload_id": "f" * 32, "external_id": "کد"},
        )
        assert missing_file.status_code == 400
        assert "فایل بارگذاری پیدا نشد" in missing_file.text

        missing_collection = client.get(
            "/dashboard/collections/00000000-0000-0000-0000-000000000000"
        )
        assert missing_collection.status_code == 404
        assert "یافت نشد" in missing_collection.text
