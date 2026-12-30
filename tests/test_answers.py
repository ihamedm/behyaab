"""Tests for cited answers, SSE streaming and I-don't-know behavior (P5.4)."""

from __future__ import annotations

import json
import os
import uuid
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from behyaab.answers import (
    I_DONT_KNOW_TEXT,
    RESULTS_ONLY_TEXT,
    AnswerPayload,
    AnswerRequest,
    AnswerSource,
    build_messages,
    build_sources,
    extract_citations,
    generate_answer,
    is_refusal,
    stream_answer_events,
)
from behyaab.api_keys import create_api_key
from behyaab.db import apply_migrations, get_db
from behyaab.fallback import FallbackGenerator
from behyaab.generation import GenerationError, GenerationResult
from behyaab.main import create_app
from behyaab.search import SearchResult

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


class FakeProvider:
    provider = "cloud"
    model_id = "fake/cloud"

    def __init__(
        self,
        text: str = "پاسخ [1].",
        *,
        error: Exception | None = None,
        stream_chunks: list[str] | None = None,
    ):
        self.text = text
        self.error = error
        self.stream_chunks = stream_chunks
        self.calls: list[list[Any]] = []

    def generate(self, messages, *, max_tokens=None, temperature=0.0):
        self.calls.append(list(messages))
        if self.error is not None:
            raise self.error
        return GenerationResult(text=self.text, model=self.model_id)

    def stream(self, messages, *, max_tokens=None, temperature=0.0):
        self.calls.append(list(messages))
        if self.error is not None:
            raise self.error
        chunks = self.stream_chunks if self.stream_chunks is not None else [self.text]
        yield from chunks


def sample_results() -> list[SearchResult]:
    return [
        SearchResult(
            id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
            external_id="SKU-1",
            fields={"name": "رگولاتور ولتاژ خطی 5 ولت", "part_code": "78L05"},
            score=0.9,
        ),
        SearchResult(
            id=uuid.UUID("22222222-2222-2222-2222-222222222222"),
            external_id="SKU-2",
            fields={"name": "خازن الکترولیتی", "part_code": "CAP-470"},
            score=0.4,
        ),
    ]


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


def test_answer_request_validation():
    default = AnswerRequest.model_validate({"query": "  سوال  "})
    assert default.query == "سوال"
    assert default.limit == 5
    assert default.stream is True
    for bad in (
        {"query": "   "},
        {"query": "x", "limit": 0},
        {"query": "x", "limit": 21},
    ):
        with pytest.raises(ValidationError):
            AnswerRequest.model_validate(bad)


def test_build_sources_messages_and_truncation():
    sources = build_sources(sample_results())
    assert [source.index for source in sources] == [1, 2]
    messages = build_messages("رگولاتور پنج ولت", sources)
    assert [message.role for message in messages] == ["system", "user"]
    assert "فقط بر اساس منابع" in messages[0].content
    assert "نمی‌دانم" in messages[0].content
    user = messages[1].content
    assert "[1] (شناسه: SKU-1)" in user
    assert "78L05" in user
    assert "[2] (شناسه: SKU-2)" in user
    assert "پرسش کاربر: رگولاتور پنج ولت" in user

    long_source = AnswerSource(
        index=1,
        id=uuid.uuid4(),
        external_id="LONG-1",
        score=1.0,
        fields={"description": "الف" * 2000},
    )
    long_messages = build_messages("سوال", [long_source])
    assert "…" in long_messages[1].content
    assert len(long_messages[1].content) < 1200


def test_extract_citations_and_refusal_detection():
    sources = build_sources(sample_results())
    assert extract_citations("طبق [2] و [1] و باز [2] و [۹] و [x]", sources) == [
        sources[1],
        sources[0],
    ]
    assert extract_citations("با [۲] توضیح داده شده", sources) == [sources[1]]
    assert extract_citations("بدون ارجاع", sources) == []

    for text in ("نمی‌دانم", "نمی دانم.", "I don't know", "اطلاعاتی ندارم."):
        assert is_refusal(text) is True
    assert is_refusal("رگولاتور 5 ولت موجود است [1].") is False


def test_generate_answer_ok_refusal_results_only_and_no_sources():
    sources = build_sources(sample_results())
    messages = build_messages("سوال", sources)

    provider = FakeProvider("رگولاتور 5 ولت [1] است و خازن [2].")
    payload = generate_answer(
        "سوال", sources, messages, FallbackGenerator(cloud=provider)
    )
    assert isinstance(payload, AnswerPayload)
    assert payload.status == "ok"
    assert payload.provider == "cloud"
    assert payload.answer == "رگولاتور 5 ولت [1] است و خازن [2]."
    assert [c.index for c in payload.citations] == [1, 2]
    assert len(payload.sources) == 2
    assert len(provider.calls) == 1

    refusing = FakeProvider("نمی‌دانم")
    refusal = generate_answer(
        "سوال", sources, messages, FallbackGenerator(cloud=refusing)
    )
    assert refusal.status == "i_dont_know"
    assert refusal.answer == "نمی‌دانم"
    assert refusal.citations == []
    assert refusal.provider == "cloud"
    assert refusal.sources == sources

    results_only = generate_answer("سوال", sources, messages, FallbackGenerator())
    assert results_only.status == "results_only"
    assert results_only.answer == RESULTS_ONLY_TEXT
    assert results_only.provider == "results-only"
    assert results_only.citations == []
    assert results_only.sources == sources

    unused = FakeProvider()
    no_sources = generate_answer("سوال", [], [], FallbackGenerator(cloud=unused))
    assert no_sources.status == "i_dont_know"
    assert no_sources.answer == I_DONT_KNOW_TEXT
    assert no_sources.provider == "none"
    assert no_sources.citations == []
    assert unused.calls == []


def test_generate_answer_attaches_sentence_verification():
    from behyaab.verifier import Verifier

    sources = build_sources(sample_results())
    messages = build_messages("سوال", sources)
    text = (
        "رگولاتور ولتاژ خطی 5 ولت با کد 78L05 است [1]. "
        "رگولاتور ولتاژ خطی 5 ولت گارانتی دارد [1]."
    )
    provider = FakeProvider(text)
    payload = generate_answer(
        "سوال",
        sources,
        messages,
        FallbackGenerator(cloud=provider),
        verifier=Verifier(),
    )
    assert payload.answer == text
    assert [item["verdict"] for item in payload.verification] == [
        "supported",
        "not_entailed",
    ]
    assert payload.verification[1]["citations"] == [1]
    assert payload.sources == sources

    refusal = generate_answer(
        "سوال",
        sources,
        messages,
        FallbackGenerator(cloud=FakeProvider("نمی‌دانم")),
        verifier=Verifier(),
    )
    assert refusal.status == "i_dont_know"
    assert refusal.verification == []


def test_generate_answer_falls_back_from_cloud_to_local():
    sources = build_sources(sample_results())
    messages = build_messages("سوال", sources)
    cloud = FakeProvider(error=GenerationError("cloud timeout"))
    local = FakeProvider("پاسخ محلی [1].")
    local.provider = "local"
    payload = generate_answer(
        "سوال",
        sources,
        messages,
        FallbackGenerator(cloud=cloud, local=local),
    )
    assert payload.status == "ok"
    assert payload.provider == "local"
    assert payload.answer == "پاسخ محلی [1]."
    assert [c.index for c in payload.citations] == [1]


def test_stream_answer_events_sources_tokens_done():
    sources = build_sources(sample_results())
    messages = build_messages("سوال", sources)
    provider = FakeProvider(stream_chunks=["رگولاتور ", "5 ولت [1] است."])
    events = parse_sse(
        "".join(
            stream_answer_events(
                "سوال", sources, messages, FallbackGenerator(cloud=provider)
            )
        )
    )
    names = [name for name, _ in events]
    assert names[0] == "sources"
    assert names[-1] == "done"
    assert len(events[0][1]["sources"]) == 2
    tokens = [data["text"] for name, data in events if name == "token"]
    assert "".join(tokens) == "رگولاتور 5 ولت [1] است."
    done = events[-1][1]
    assert done["status"] == "ok"
    assert done["provider"] == "cloud"
    assert done["answer"] == "رگولاتور 5 ولت [1] است."
    assert [c["external_id"] for c in done["citations"]] == ["SKU-1"]
    assert [s["external_id"] for s in done["sources"]] == ["SKU-1", "SKU-2"]


def test_stream_answer_events_no_sources_and_results_only():
    provider = FakeProvider()
    no_source_events = parse_sse(
        "".join(stream_answer_events("سوال", [], [], FallbackGenerator(cloud=provider)))
    )
    assert no_source_events[0] == ("sources", {"sources": []})
    assert no_source_events[1] == ("token", {"text": I_DONT_KNOW_TEXT})
    assert no_source_events[2][1]["status"] == "i_dont_know"
    assert no_source_events[2][1]["provider"] == "none"
    assert provider.calls == []

    sources = build_sources(sample_results())
    messages = build_messages("سوال", sources)
    results_only_events = parse_sse(
        "".join(stream_answer_events("سوال", sources, messages, FallbackGenerator()))
    )
    assert results_only_events[1] == ("token", {"text": RESULTS_ONLY_TEXT})
    done = results_only_events[-1][1]
    assert done["status"] == "results_only"
    assert done["provider"] == "results-only"
    assert len(done["sources"]) == 2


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


@requires_db
class TestAnswerEndpoint:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture(autouse=True)
    def cleanup(self):
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute("DELETE FROM workspaces WHERE name LIKE 'answer-test-%'")

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    @pytest.fixture()
    def provider(self):
        return FakeProvider(
            "رگولاتور ولتاژ خطی 5 ولت با کد 78L05 در قفسه B-14 است [1]."
        )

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
    def _seed(conn: psycopg.Connection) -> tuple[str, str, str]:
        workspace_id = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('answer-test-' || gen_random_uuid()::text) RETURNING id"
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
        return str(collection_id), public_token, restricted_token

    def test_non_stream_answer_citations_and_restricted_fields(
        self, client, conn, provider
    ):
        collection_id, public_token, restricted_token = self._seed(conn)
        url = f"/collections/{collection_id}/answer"
        response = client.post(
            url,
            headers={"X-API-Key": public_token},
            json={"query": "رگولاتور پنج ولت", "stream": False},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert data["provider"] == "cloud"
        assert data["answer"] == provider.text
        assert [source["external_id"] for source in data["sources"]] == ["SKU-1"]
        assert [citation["external_id"] for citation in data["citations"]] == ["SKU-1"]
        assert data["verification"][0]["verdict"] == "supported"
        assert data["verification"][0]["citations"] == [1]
        public_fields = data["sources"][0]["fields"]
        assert public_fields == {
            "name": "رگولاتور ولتاژ خطی 5 ولت",
            "part_code": "78L05",
            "shelf": "B-14",
        }
        assert "purchase_price" not in public_fields
        messages = provider.calls[-1]
        assert messages[0].role == "system"
        assert "SKU-1" in messages[1].content
        assert "78L05" in messages[1].content
        assert "4000" not in messages[1].content

        restricted = client.post(
            url,
            headers={"X-API-Key": restricted_token},
            json={"query": "رگولاتور پنج ولت", "stream": False},
        )
        assert restricted.status_code == 200
        restricted_data = restricted.json()
        assert restricted_data["sources"][0]["fields"]["purchase_price"] == 4000
        assert restricted_data["verification"] == data["verification"]
        assert "4000" in provider.calls[-1][1].content

    def test_stream_answer_endpoint_emits_sources_tokens_done(
        self, client, conn, provider
    ):
        collection_id, public_token, _ = self._seed(conn)
        provider.stream_chunks = ["رگولاتور ", "ولتاژ 5 ولت [1] است."]
        response = client.post(
            f"/collections/{collection_id}/answer",
            headers={"X-API-Key": public_token},
            json={"query": "رگولاتور پنج ولت"},
        )
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        events = parse_sse(response.text)
        assert [name for name, _ in events] == ["sources", "token", "token", "done"]
        assert events[0][1]["sources"][0]["external_id"] == "SKU-1"
        tokens = [data["text"] for name, data in events if name == "token"]
        assert "".join(tokens) == "رگولاتور ولتاژ 5 ولت [1] است."
        done = events[-1][1]
        assert done["status"] == "ok"
        assert done["answer"] == "رگولاتور ولتاژ 5 ولت [1] است."
        assert [c["external_id"] for c in done["citations"]] == ["SKU-1"]
        assert done["provider"] == "cloud"
        assert done["verification"][0]["text"] == done["answer"]
        assert done["verification"][0]["citations"] == [1]

    def test_answer_i_dont_know_and_results_only(self, client, conn, provider):
        collection_id, public_token, _ = self._seed(conn)
        url = f"/collections/{collection_id}/answer"
        headers = {"X-API-Key": public_token}

        empty = client.post(
            url,
            headers=headers,
            json={"query": "رگولاتور", "filters": {"shelf": "Z-99"}, "stream": False},
        )
        assert empty.status_code == 200
        empty_data = empty.json()
        assert empty_data["status"] == "i_dont_know"
        assert empty_data["answer"] == I_DONT_KNOW_TEXT
        assert empty_data["provider"] == "none"
        assert empty_data["sources"] == []
        assert empty_data["citations"] == []
        assert provider.calls == []

        provider.text = "نمی‌دانم"
        refusal = client.post(
            url, headers=headers, json={"query": "رگولاتور", "stream": False}
        )
        assert refusal.status_code == 200
        refusal_data = refusal.json()
        assert refusal_data["status"] == "i_dont_know"
        assert refusal_data["answer"] == "نمی‌دانم"
        assert refusal_data["citations"] == []
        assert refusal_data["provider"] == "cloud"

        client.app.state.fallback_generator = FallbackGenerator(
            cloud=FakeProvider(error=GenerationError("cloud timeout")),
            local=FakeProvider(error=GenerationError("local outage")),
        )
        results_only = client.post(
            url, headers=headers, json={"query": "رگولاتور", "stream": False}
        )
        assert results_only.status_code == 200
        data = results_only.json()
        assert data["status"] == "results_only"
        assert data["answer"] == RESULTS_ONLY_TEXT
        assert data["provider"] == "results-only"
        assert data["citations"] == []
        assert len(data["sources"]) == 1

    def test_answer_auth_and_errors(self, client, conn):
        collection_id, public_token, _ = self._seed(conn)
        url = f"/collections/{collection_id}/answer"
        assert (
            client.post(url, json={"query": "رگولاتور", "stream": False}).status_code
            == 401
        )
        assert (
            client.post(
                f"/collections/{uuid.uuid4()}/answer",
                headers={"X-API-Key": public_token},
                json={"query": "رگولاتور", "stream": False},
            ).status_code
            == 404
        )
        assert (
            client.post(
                url,
                headers={"X-API-Key": public_token},
                json={"query": "   "},
            ).status_code
            == 422
        )
        assert (
            client.post(
                url,
                headers={"X-API-Key": public_token},
                json={"query": "رگولاتور", "limit": 21},
            ).status_code
            == 422
        )
