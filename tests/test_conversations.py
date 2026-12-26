"""Tests for conversation memory and follow-up rewriting (P5.5)."""

from __future__ import annotations

import json
import os
import uuid
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab.answers import build_messages
from behyaab.api_keys import create_api_key
from behyaab.conversations import (
    append_message,
    create_conversation,
    get_conversation,
    load_history,
)
from behyaab.db import apply_migrations, get_db
from behyaab.fallback import FallbackGenerator
from behyaab.generation import ChatMessage, GenerationResult
from behyaab.main import create_app
from behyaab.rewrite import rewrite_follow_up

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


def parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in text.strip().split("\n\n"):
        lines = block.splitlines()
        event = next(
            (
                line.split(":", 1)[1].strip()
                for line in lines
                if line.startswith("event:")
            ),
            "",
        )
        data = next(
            (
                line.split(":", 1)[1].strip()
                for line in lines
                if line.startswith("data:")
            ),
            "{}",
        )
        events.append((event, json.loads(data)))
    return events


def test_rewrite_follow_up_uses_recent_user_questions():
    first = "رگولاتور پنج ولت چه مدل‌هایی دارد؟"
    history = [("user", first), ("assistant", "دو مدل رگولاتور [1].")]

    follow_up = rewrite_follow_up("قیمتش چنده؟", history)
    assert follow_up.is_follow_up is True
    assert follow_up.rewritten_query == f"{first} قیمتش چنده؟"
    assert follow_up.used_history == (first,)

    connector = rewrite_follow_up("و موجودی؟", history)
    assert connector.is_follow_up is True
    assert connector.rewritten_query.startswith(first)

    generic = rewrite_follow_up("قیمت چنده؟", history)
    assert generic.is_follow_up is True

    new_topic = rewrite_follow_up("خازن ۱۰ میکروفاراد", history)
    assert new_topic.is_follow_up is False
    assert new_topic.rewritten_query == "خازن ۱۰ میکروفاراد"
    assert new_topic.used_history == ()

    price_with_topic = rewrite_follow_up("قیمت خازن", history)
    assert price_with_topic.is_follow_up is False

    no_history = rewrite_follow_up("قیمتش چنده؟", [])
    assert no_history.is_follow_up is False
    assert no_history.rewritten_query == "قیمتش چنده؟"

    two_previous = [
        ("user", "رگولاتور پنج ولت"),
        ("assistant", "پاسخ"),
        ("user", "مدل‌های دیگر؟"),
        ("assistant", "پاسخ دوم"),
    ]
    combined = rewrite_follow_up("قیمتش چنده؟", two_previous)
    assert combined.is_follow_up is True
    assert combined.used_history == ("رگولاتور پنج ولت", "مدل‌های دیگر؟")
    assert combined.rewritten_query == ("رگولاتور پنج ولت مدل‌های دیگر؟ قیمتش چنده؟")

    empty = rewrite_follow_up("   ", history)
    assert empty.rewritten_query == ""


def test_build_messages_includes_and_truncates_history():
    from behyaab.answers import AnswerSource

    source = AnswerSource(
        index=1,
        id=uuid.uuid4(),
        external_id="SKU-1",
        score=1.0,
        fields={"name": "رگولاتور ولتاژ"},
    )
    history = [
        ChatMessage("user", "رگولاتور پنج ولت چه مدل‌هایی دارد؟"),
        ChatMessage("assistant", "پاسخ طولانی " * 200),
    ]
    messages = build_messages("قیمتش چنده؟", [source], history)
    assert [message.role for message in messages] == [
        "system",
        "user",
        "assistant",
        "user",
    ]
    assert messages[1].content == "رگولاتور پنج ولت چه مدل‌هایی دارد؟"
    assert messages[2].content.endswith("…")
    assert len(messages[2].content) <= 601
    assert "قیمتش چنده؟" in messages[3].content
    assert "[1] (شناسه: SKU-1)" in messages[3].content

    no_history = build_messages("سوال", [source])
    assert [message.role for message in no_history] == ["system", "user"]


class FakeEmbedder:
    model_id = "fake/model"
    dimensions = 3

    def __init__(self):
        self.queries: list[str] = []

    def embed_documents(self, texts):
        raise AssertionError("answer query must only embed queries")

    def embed_query(self, text):
        self.queries.append(text)
        return [1.0, 0.0, 0.0]


class FakeProvider:
    provider = "cloud"
    model_id = "fake/cloud"

    def __init__(self, text: str = "رگولاتور ولتاژ خطی 5 ولت [1]."):
        self.text = text
        self.stream_chunks: list[str] | None = None
        self.calls: list[list[Any]] = []

    def generate(self, messages, *, max_tokens=None, temperature=0.0):
        self.calls.append(list(messages))
        return GenerationResult(text=self.text, model=self.model_id)

    def stream(self, messages, *, max_tokens=None, temperature=0.0):
        self.calls.append(list(messages))
        chunks = self.stream_chunks if self.stream_chunks is not None else [self.text]
        yield from chunks


@requires_db
class TestConversationMemory:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture(autouse=True)
    def cleanup(self):
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute("DELETE FROM workspaces WHERE name LIKE 'conversation-test-%'")

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    @pytest.fixture()
    def provider(self):
        return FakeProvider()

    @pytest.fixture()
    def client(self, provider):
        app = create_app(embedder=FakeEmbedder())
        app.state.fallback_generator = FallbackGenerator(cloud=provider)

        def override_get_db():
            with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
                yield connection

        app.dependency_overrides[get_db] = override_get_db
        with TestClient(app) as test_client:
            yield test_client

    @staticmethod
    def _seed(conn: psycopg.Connection) -> dict[str, str]:
        workspace_id = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('conversation-test-' || gen_random_uuid()::text) RETURNING id"
        ).fetchone()[0]
        collection_id = conn.execute(
            "INSERT INTO collections (workspace_id, name)"
            " VALUES (%s, gen_random_uuid()::text) RETURNING id",
            (workspace_id,),
        ).fetchone()[0]
        fields = [
            ("name", "text", True, False, True, False),
            ("part_code", "code", True, True, True, False),
            ("shelf", "code", False, True, True, False),
            ("purchase_price", "number", False, True, True, True),
        ]
        for ordinal, field in enumerate(fields, start=1):
            conn.execute(
                "INSERT INTO collection_fields"
                " (collection_id, name, field_type, searchable, filterable,"
                " returned, restricted, ordinal)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (collection_id, *field, ordinal),
            )
        item_id = conn.execute(
            "INSERT INTO items (collection_id, external_id, fields)"
            " VALUES (%s, 'SKU-1', %s) RETURNING id",
            (
                collection_id,
                json.dumps(
                    {
                        "name": "رگولاتور ولتاژ خطی 5 ولت",
                        "part_code": "78L05",
                        "shelf": "B-14",
                        "purchase_price": 4000,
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
        _, public_token = create_api_key(conn, workspace_id, "public", ["search"])
        _, restricted_token = create_api_key(
            conn, workspace_id, "private", ["search", "restricted"]
        )
        return {
            "workspace_id": str(workspace_id),
            "collection_id": str(collection_id),
            "public": public_token,
            "restricted": restricted_token,
        }

    def test_follow_up_memory_and_stream_persistence(self, client, conn, provider):
        ids = self._seed(conn)
        url = f"/collections/{ids['collection_id']}/answer"
        headers = {"X-API-Key": ids["public"]}
        first_query = "رگولاتور پنج ولت چه مدل‌هایی دارد؟"
        provider.text = "دو مدل رگولاتور ولتاژ خطی 5 ولت [1]."

        first = client.post(
            url,
            headers=headers,
            json={"query": first_query, "stream": False},
        )
        assert first.status_code == 200
        first_data = first.json()
        conversation_id = first_data["conversation_id"]
        assert conversation_id is not None
        assert first_data["rewritten_query"] is None
        assert [m.role for m in provider.calls[-1]] == ["system", "user"]
        rows = conn.execute(
            "SELECT role, content, rewritten_query, restricted"
            " FROM conversation_messages WHERE conversation_id = %s"
            " ORDER BY created_at, id",
            (conversation_id,),
        ).fetchall()
        assert [(row[0], row[1], row[2], row[3]) for row in rows] == [
            ("user", first_query, None, False),
            ("assistant", provider.text, None, False),
        ]

        provider.text = "قیمت آن ۶۰۰۰ تومان است [1]."
        second = client.post(
            url,
            headers=headers,
            json={
                "query": "قیمتش چنده؟",
                "conversation_id": conversation_id,
                "stream": False,
            },
        )
        assert second.status_code == 200
        second_data = second.json()
        assert second_data["conversation_id"] == conversation_id
        assert second_data["rewritten_query"] == f"{first_query} قیمتش چنده؟"
        assert second_data["status"] == "ok"
        history_roles = [m.role for m in provider.calls[-1]]
        assert history_roles == ["system", "user", "assistant", "user"]
        assert provider.calls[-1][1].content == first_query
        assert provider.calls[-1][2].content == "دو مدل رگولاتور ولتاژ خطی 5 ولت [1]."
        assert "قیمتش چنده؟" in provider.calls[-1][3].content
        rows = conn.execute(
            "SELECT role, rewritten_query FROM conversation_messages"
            " WHERE conversation_id = %s ORDER BY created_at, id",
            (conversation_id,),
        ).fetchall()
        assert len(rows) == 4
        assert rows[2][0] == "user"
        assert rows[2][1] == f"{first_query} قیمتش چنده؟"

        provider.stream_chunks = ["موجود ", "است [1]."]
        streamed = client.post(
            url,
            headers=headers,
            json={
                "query": "موجودی‌ش چنده؟",
                "conversation_id": conversation_id,
                "stream": True,
            },
        )
        assert streamed.status_code == 200
        events = parse_sse(streamed.text)
        done = events[-1][1]
        assert events[-1][0] == "done"
        assert done["conversation_id"] == conversation_id
        assert "قیمتش چنده؟" in done["rewritten_query"]
        assert done["answer"] == "موجود است [1]."
        rows = conn.execute(
            "SELECT role, content FROM conversation_messages"
            " WHERE conversation_id = %s ORDER BY created_at, id",
            (conversation_id,),
        ).fetchall()
        assert len(rows) == 6
        assert rows[-1] == ("assistant", "موجود است [1].")

    def test_conversation_not_found_and_foreign_workspace(self, client, conn):
        ids = self._seed(conn)
        url = f"/collections/{ids['collection_id']}/answer"
        headers = {"X-API-Key": ids["public"]}
        missing = client.post(
            url,
            headers=headers,
            json={
                "query": "رگولاتور",
                "conversation_id": str(uuid.uuid4()),
                "stream": False,
            },
        )
        assert missing.status_code == 404

        other_workspace = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('conversation-test-other-' || gen_random_uuid()::text)"
            " RETURNING id"
        ).fetchone()[0]
        other_collection = conn.execute(
            "INSERT INTO collections (workspace_id, name)"
            " VALUES (%s, gen_random_uuid()::text) RETURNING id",
            (other_workspace,),
        ).fetchone()[0]
        foreign = create_conversation(conn, other_workspace, other_collection)
        assert (
            get_conversation(
                conn,
                foreign,
                uuid.UUID(ids["workspace_id"]),
                uuid.UUID(ids["collection_id"]),
            )
            is None
        )
        response = client.post(
            url,
            headers=headers,
            json={
                "query": "رگولاتور",
                "conversation_id": str(foreign),
                "stream": False,
            },
        )
        assert response.status_code == 404

    def test_restricted_history_is_hidden_from_public_key(self, client, conn, provider):
        ids = self._seed(conn)
        url = f"/collections/{ids['collection_id']}/answer"
        provider.text = "قیمت خرید 4000 تومان است [1]."
        restricted = client.post(
            url,
            headers={"X-API-Key": ids["restricted"]},
            json={"query": "رگولاتور پنج ولت", "stream": False},
        )
        assert restricted.status_code == 200
        restricted_data = restricted.json()
        conversation_id = restricted_data["conversation_id"]
        assert restricted_data["sources"][0]["fields"]["purchase_price"] == 4000
        assert "4000" in provider.calls[-1][1].content

        history = load_history(conn, uuid.UUID(conversation_id), allow_restricted=True)
        assert len(history) == 2
        assert (
            load_history(conn, uuid.UUID(conversation_id), allow_restricted=False) == []
        )

        provider.text = "پاسخ عمومی [1]."
        public = client.post(
            url,
            headers={"X-API-Key": ids["public"]},
            json={
                "query": "قیمتش چنده؟",
                "conversation_id": conversation_id,
                "stream": False,
            },
        )
        assert public.status_code == 200
        public_data = public.json()
        assert public_data["rewritten_query"] is None
        assert [m.role for m in provider.calls[-1]] == ["system", "user"]
        assert all("4000" not in m.content for m in provider.calls[-1])
        assert "purchase_price" not in public_data["sources"][0]["fields"]
        flags = conn.execute(
            "SELECT restricted FROM conversation_messages"
            " WHERE conversation_id = %s ORDER BY created_at, id",
            (conversation_id,),
        ).fetchall()
        assert [flag[0] for flag in flags] == [True, True, False, False]

    def test_append_message_and_get_conversation_helpers(self, conn):
        ids = self._seed(conn)
        workspace_id = uuid.UUID(ids["workspace_id"])
        collection_id = uuid.UUID(ids["collection_id"])
        conversation_id = create_conversation(conn, workspace_id, collection_id)
        conversation = get_conversation(
            conn, conversation_id, workspace_id, collection_id
        )
        assert conversation is not None
        assert conversation.id == conversation_id
        append_message(
            conn,
            conversation_id,
            "user",
            "سوال",
            rewritten_query="سوال کامل",
            restricted=False,
        )
        append_message(
            conn,
            conversation_id,
            "assistant",
            "پاسخ",
            restricted=True,
            citations=[{"index": 1}],
        )
        assert load_history(conn, conversation_id, allow_restricted=False) == [
            ChatMessage("user", "سوال")
        ]
        assert [
            m.content
            for m in load_history(conn, conversation_id, allow_restricted=True)
        ] == ["سوال", "پاسخ"]
