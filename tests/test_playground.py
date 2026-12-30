"""Tests for the dashboard search and chat playground (P6.4)."""

from __future__ import annotations

import json
import os
import re
import uuid
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab import usage as usage_module
from behyaab.answers import (
    I_DONT_KNOW_TEXT,
    RESULTS_ONLY_TEXT,
    AnswerPayload,
    AnswerSource,
)
from behyaab.auth import COOKIE_NAME, create_session, create_user
from behyaab.dashboard import _answer_html
from behyaab.db import apply_migrations, get_db
from behyaab.fallback import FallbackGenerator
from behyaab.generation import GenerationResult
from behyaab.main import create_app

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


class FakeEmbedder:
    model_id = "fake/model"
    dimensions = 3

    def embed_documents(self, texts):
        raise AssertionError("playground search must only embed queries")

    def embed_query(self, text):
        return [1.0, 0.0, 0.0]


class FakeProvider:
    def __init__(
        self,
        answer: str = "رگولاتور ولتاژ خطی 5 ولت [1].",
        *,
        model_id: str = "fake/cloud",
    ):
        self.provider = "cloud"
        self.model_id = model_id
        self.answer = answer
        self.calls: list = []

    def generate(self, messages, *, max_tokens=None, temperature=0.0):
        self.calls.append(list(messages))
        return GenerationResult(text=self.answer, model=self.model_id)


def test_answer_html_highlights_unsupported_and_contradicted_sentences():
    source = AnswerSource(
        index=1,
        id=uuid.uuid4(),
        external_id="SKU-1",
        score=0.9,
        fields={"name": "رگولاتور ولتاژ خطی 5 ولت"},
    )
    payload = AnswerPayload(
        query="سوال",
        status="ok",
        answer="جمله پشتیبانی‌شده [1]. جمله بدون پشتیبانی [1]. جمله متناقض [1].",
        provider="cloud",
        citations=[source],
        sources=[source],
        verification=[
            {
                "sentence_index": 0,
                "text": "جمله پشتیبانی‌شده [1].",
                "verdict": "supported",
            },
            {
                "sentence_index": 1,
                "text": "جمله بدون پشتیبانی [1].",
                "verdict": "not_entailed",
            },
            {
                "sentence_index": 2,
                "text": "جمله <script>x</script> متناقض [1].",
                "verdict": "contradicted",
            },
        ],
    )
    html = _answer_html(payload, rewritten_query=None, lang="en")
    assert 'class="sentence sentence-unsupported"' in html
    assert 'class="sentence sentence-contradicted"' in html
    assert "جمله &lt;script&gt;x&lt;/script&gt; متناقض [1]." in html
    assert "<script>x</script>" not in html
    assert "Unsupported" in html
    assert "Contradicts source" in html

    plain = payload.model_copy(update={"verification": []})
    assert "جمله پشتیبانی‌شده [1]." in _answer_html(
        plain, rewritten_query=None, lang="en"
    )


@requires_db
class TestPlayground:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture(autouse=True)
    def cleanup(self):
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute("DELETE FROM workspaces WHERE name LIKE 'play-test-%'")

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    @pytest.fixture()
    def app(self):
        application = create_app(embedder=FakeEmbedder())

        def override_get_db():
            with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
                yield connection

        application.dependency_overrides[get_db] = override_get_db
        return application

    @pytest.fixture()
    def client(self, app):
        with TestClient(app) as test_client:
            yield test_client

    def _workspace(self, conn, label: str = "play-test"):
        row = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES (%s || '-' || gen_random_uuid()::text) RETURNING id",
            (label,),
        ).fetchone()
        return row[0]

    def _collection(
        self,
        conn,
        workspace_id,
        *,
        name: str = "قطعات <b>ویژه</b>",
        with_item: bool = True,
    ):
        collection_id = conn.execute(
            "INSERT INTO collections (workspace_id, name) VALUES (%s, %s) RETURNING id",
            (workspace_id, name),
        ).fetchone()[0]
        fields = [
            ("name", "text", True, False, True, False),
            ("part_code", "code", True, False, True, False),
            ("purchase_price", "number", False, False, True, True),
        ]
        for ordinal, field in enumerate(fields, start=1):
            conn.execute(
                "INSERT INTO collection_fields"
                " (collection_id, name, field_type, searchable, filterable,"
                "  returned, restricted, ordinal)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (collection_id, *field, ordinal),
            )
        if with_item:
            item_id = conn.execute(
                "INSERT INTO items (collection_id, external_id, fields)"
                " VALUES (%s, 'SKU-1', %s) RETURNING id",
                (
                    collection_id,
                    json.dumps(
                        {
                            "name": "رگولاتور ولتاژ خطی 5 ولت",
                            "part_code": "78L05",
                            "purchase_price": 80000,
                        },
                        ensure_ascii=False,
                    ),
                ),
            ).fetchone()[0]
            chunk_id = conn.execute(
                "INSERT INTO chunks (item_id, chunk_index, text)"
                " VALUES (%s, 0, 'رگولاتور ولتاژ خطی 5 ولت 78L05') RETURNING id",
                (item_id,),
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO vectors (chunk_id, model, embedding)"
                " VALUES (%s, 'fake/model', %s::vector)",
                (chunk_id, json.dumps([1.0, 0.0, 0.0])),
            )
        return collection_id

    def _login(self, conn, workspace_id, role="viewer"):
        user = create_user(
            conn,
            workspace_id,
            f"{role}-{workspace_id}@play-test.example",
            "secret-pass-123",
            role=role,
            name=f"کاربر {role}",
        )
        return {COOKIE_NAME: create_session(conn, user.id)}

    def _use(self, client, cookies):
        client.cookies.clear()
        for name, value in cookies.items():
            client.cookies.set(name, value)

    def test_playground_permissions_escaping_and_restricted_fields(self, client, conn):
        workspace_id = self._workspace(conn)
        collection_id = str(self._collection(conn, workspace_id))
        cookies = self._login(conn, workspace_id, "viewer")

        redirect = client.get("/dashboard/playground", follow_redirects=False)
        assert redirect.status_code == 303
        assert redirect.headers["location"] == "/login?next=/dashboard/playground"

        self._use(client, cookies)
        dashboard = client.get("/dashboard")
        assert 'href="/dashboard/playground"' in dashboard.text
        assert "آزمایش جست‌وجو و پاسخ استناددار روی داده‌ها" in dashboard.text

        page = client.get("/dashboard/playground")
        assert page.status_code == 200
        assert page.headers["cache-control"] == "no-store"
        assert "آزمایشگاه جست‌وجو و پرسش" in page.text
        assert "قطعات &lt;b&gt;ویژه&lt;/b&gt;" in page.text
        assert "قطعات <b>ویژه</b>" not in page.text
        assert 'name="mode"' in page.text

        query = "<b>رگولاتور</b> پنج ولت"
        search = client.post(
            "/dashboard/playground",
            data={"collection_id": collection_id, "mode": "search", "query": query},
        )
        assert search.status_code == 200
        assert search.headers["cache-control"] == "no-store"
        assert "نتایج جست‌وجو" in search.text
        assert "رگولاتور ولتاژ خطی 5 ولت" in search.text
        assert "78L05" in search.text
        assert "&lt;b&gt;رگولاتور&lt;/b&gt; پنج ولت" in search.text
        assert "<b>رگولاتور</b> پنج ولت" not in search.text
        assert "80000" not in search.text
        assert "purchase_price" not in search.text

        other_workspace = self._workspace(conn)
        foreign_collection = self._collection(
            conn, other_workspace, name="محرمانه-دیگر", with_item=False
        )
        foreign = client.post(
            "/dashboard/playground",
            data={
                "collection_id": str(foreign_collection),
                "mode": "search",
                "query": "رگولاتور",
            },
        )
        assert foreign.status_code == 400
        assert "کالکشن انتخاب‌شده پیدا نشد." in foreign.text
        assert "محرمانه-دیگر" not in foreign.text

        for data in (
            {"collection_id": "not-a-uuid", "mode": "search", "query": "x"},
            {"collection_id": collection_id, "mode": "search", "query": "   "},
            {
                "collection_id": collection_id,
                "mode": "search",
                "query": "x" * 2001,
            },
            {"collection_id": collection_id, "mode": "other", "query": "x"},
        ):
            bad = client.post("/dashboard/playground", data=data)
            assert bad.status_code == 400
            assert bad.headers["cache-control"] == "no-store"

        conn.execute(
            "UPDATE roles SET permissions = %s::text[]"
            " WHERE workspace_id = %s AND name = 'viewer'",
            (["view_dashboard"], workspace_id),
        )
        assert client.get("/dashboard").status_code == 200
        assert 'href="/dashboard/playground"' not in client.get("/dashboard").text
        assert client.get("/dashboard/playground").status_code == 403
        assert (
            client.post(
                "/dashboard/playground",
                data={
                    "collection_id": collection_id,
                    "mode": "search",
                    "query": "رگولاتور",
                },
            ).status_code
            == 403
        )

    def test_playground_chat_answer_usage_and_follow_up(self, client, conn, app):
        workspace_id = self._workspace(conn)
        collection_id = str(self._collection(conn, workspace_id))
        fake = FakeProvider(answer="پاسخ آزمایشی <script>alert(1)</script> [1].")
        app.state.fallback_generator = FallbackGenerator(cloud=fake)
        self._use(client, self._login(conn, workspace_id, "viewer"))

        first = client.post(
            "/dashboard/playground",
            data={
                "collection_id": collection_id,
                "mode": "chat",
                "query": "رگولاتور پنج ولت چه مدلی دارد؟",
            },
        )
        assert first.status_code == 200
        assert first.headers["cache-control"] == "no-store"
        assert "پاسخ استناددار" in first.text
        assert "تولیدکننده: cloud" in first.text
        assert "پاسخ آزمایشی &lt;script&gt;alert(1)&lt;/script&gt; [1]." in first.text
        assert "<script>alert(1)</script>" not in first.text
        assert 'class="sentence sentence-unsupported"' in first.text
        assert "پشتیبانی‌نشده" in first.text
        assert "SKU-1" in first.text
        assert "✓" in first.text
        assert "80000" not in first.text
        assert "purchase_price" not in first.text
        conversation_match = re.search(
            r'name="conversation_id" value="([0-9a-f-]{36})"', first.text
        )
        assert conversation_match is not None
        conversation_id = conversation_match.group(1)

        assert len(fake.calls) == 1
        prompt = "\n".join(message.content for message in fake.calls[0])
        assert "رگولاتور ولتاژ خطی 5 ولت" in prompt
        assert "منابع:" in prompt
        assert "80000" not in prompt
        assert "purchase_price" not in prompt

        messages = conn.execute(
            "SELECT role, content, citations FROM conversation_messages"
            " WHERE conversation_id = %s ORDER BY created_at, id",
            (conversation_id,),
        ).fetchall()
        assert [(row[0], row[1]) for row in messages] == [
            ("user", "رگولاتور پنج ولت چه مدلی دارد؟"),
            ("assistant", "پاسخ آزمایشی <script>alert(1)</script> [1]."),
        ]
        citations = messages[1][2]
        assert isinstance(citations, list) and citations[0]["external_id"] == "SKU-1"

        usage = conn.execute(
            "SELECT provider, model, status FROM llm_usage"
            " WHERE workspace_id = %s AND collection_id = %s",
            (workspace_id, collection_id),
        ).fetchall()
        assert usage == [("cloud", "fake/cloud", "ok")]

        missing = client.post(
            "/dashboard/playground",
            data={
                "collection_id": collection_id,
                "mode": "chat",
                "query": "قیمتش چنده؟",
                "conversation_id": "00000000-0000-0000-0000-000000000000",
            },
        )
        assert missing.status_code == 400
        assert "گفت‌وگوی انتخاب‌شده پیدا نشد." in missing.text
        assert len(fake.calls) == 1

        follow_up = client.post(
            "/dashboard/playground",
            data={
                "collection_id": collection_id,
                "mode": "chat",
                "query": "قیمتش چنده؟",
                "conversation_id": conversation_id,
            },
        )
        assert follow_up.status_code == 200
        assert "پرسش بازنویسی‌شده:" in follow_up.text
        assert "رگولاتور پنج ولت" in follow_up.text
        assert conversation_id in follow_up.text
        assert len(fake.calls) == 2
        follow_up_prompt = "\n".join(message.content for message in fake.calls[1])
        assert "پاسخ آزمایشی" in follow_up_prompt
        assert "قیمتش چنده؟" in follow_up_prompt
        assert (
            conn.execute(
                "SELECT count(*) FROM conversation_messages WHERE conversation_id = %s",
                (conversation_id,),
            ).fetchone()[0]
            == 4
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM llm_usage WHERE workspace_id = %s",
                (workspace_id,),
            ).fetchone()[0]
            == 2
        )

    def test_playground_results_only_and_no_sources(self, client, conn, app):
        workspace_id = self._workspace(conn)
        empty_collection = str(
            self._collection(conn, workspace_id, name="خالی", with_item=False)
        )
        fake = FakeProvider()
        app.state.fallback_generator = FallbackGenerator(cloud=fake)
        self._use(client, self._login(conn, workspace_id, "viewer"))

        empty = client.post(
            "/dashboard/playground",
            data={
                "collection_id": empty_collection,
                "mode": "chat",
                "query": "رگولاتور پنج ولت",
            },
        )
        assert empty.status_code == 200
        assert "پاسخی پیدا نشد" in empty.text
        assert I_DONT_KNOW_TEXT in empty.text
        assert fake.calls == []

        collection_id = str(
            self._collection(conn, workspace_id, name="پر", with_item=True)
        )
        app.state.fallback_generator = FallbackGenerator()
        results_only = client.post(
            "/dashboard/playground",
            data={
                "collection_id": collection_id,
                "mode": "chat",
                "query": "رگولاتور پنج ولت",
            },
        )
        assert results_only.status_code == 200
        assert "فقط نتایج" in results_only.text
        assert RESULTS_ONLY_TEXT in results_only.text
        assert "تولیدکننده: results-only" in results_only.text
        assert "SKU-1" in results_only.text
        assert "80000" not in results_only.text
        assert fake.calls == []
        usage = conn.execute(
            "SELECT provider, status FROM llm_usage WHERE workspace_id = %s"
            " AND collection_id = %s",
            (workspace_id, collection_id),
        ).fetchall()
        assert usage == [("results-only", "results_only")]

    def test_playground_spend_limit_blocks_chat_but_not_search(
        self, client, conn, app, monkeypatch
    ):
        workspace_id = self._workspace(conn)
        collection_id = str(self._collection(conn, workspace_id))
        fake = FakeProvider()
        app.state.fallback_generator = FallbackGenerator(cloud=fake)
        self._use(client, self._login(conn, workspace_id, "viewer"))
        monkeypatch.setattr(
            usage_module,
            "settings",
            SimpleNamespace(daily_spend_limit_usd=0.5, monthly_spend_limit_usd=0.0),
        )
        conn.execute(
            "INSERT INTO llm_usage"
            " (workspace_id, collection_id, provider, model, prompt_tokens,"
            "  completion_tokens, total_tokens, cost_usd, latency_ms, status,"
            "  estimated)"
            " VALUES (%s, %s, 'cloud', 'fake', 10, 10, 20, 1.0, 10, 'ok', false)",
            (workspace_id, collection_id),
        )

        blocked = client.post(
            "/dashboard/playground",
            data={
                "collection_id": collection_id,
                "mode": "chat",
                "query": "رگولاتور پنج ولت",
            },
        )
        assert blocked.status_code == 429
        assert "سقف مصرف" in blocked.text
        assert fake.calls == []
        assert (
            conn.execute(
                "SELECT count(*) FROM conversations WHERE workspace_id = %s",
                (workspace_id,),
            ).fetchone()[0]
            == 0
        )

        search = client.post(
            "/dashboard/playground",
            data={
                "collection_id": collection_id,
                "mode": "search",
                "query": "رگولاتور پنج ولت",
            },
        )
        assert search.status_code == 200
        assert "رگولاتور ولتاژ خطی 5 ولت" in search.text
