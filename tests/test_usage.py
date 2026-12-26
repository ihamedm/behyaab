"""Tests for token, cost and latency logging and spend limits (P5.7)."""

from __future__ import annotations

import json
import logging
import os
import uuid
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab import usage as usage_module
from behyaab.api_keys import create_api_key
from behyaab.config import Settings
from behyaab.db import apply_migrations, get_db
from behyaab.fallback import FallbackGenerator, FallbackOutcome
from behyaab.generation import ChatMessage, GenerationResult, StreamChunk
from behyaab.logging_config import JsonFormatter
from behyaab.main import create_app
from behyaab.usage import (
    SpendLimitExceeded,
    Usage,
    check_spend_limits,
    compute_cost,
    estimate_tokens,
    record_usage,
    spend_since,
    usage_from_outcome,
)

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


def usage_settings(**overrides: Any) -> SimpleNamespace:
    values = {
        "cloud_llm_input_cost_per_million_usd": 0.0,
        "cloud_llm_output_cost_per_million_usd": 0.0,
        "daily_spend_limit_usd": 0.0,
        "monthly_spend_limit_usd": 0.0,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_estimate_tokens_and_cost(monkeypatch):
    monkeypatch.setattr(
        usage_module,
        "settings",
        usage_settings(
            cloud_llm_input_cost_per_million_usd=2.0,
            cloud_llm_output_cost_per_million_usd=4.0,
        ),
    )
    assert estimate_tokens("") == 0
    assert estimate_tokens("a") == 1
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2
    assert compute_cost("cloud", 1_000_000, 0) == 2.0
    assert compute_cost("cloud", 0, 500_000) == 2.0
    assert compute_cost("cloud", 100, 20) == 0.00028
    assert compute_cost("local", 1_000_000, 1_000_000) == 0.0


def test_usage_from_outcome_reported_estimated_and_results_only(monkeypatch):
    monkeypatch.setattr(
        usage_module,
        "settings",
        usage_settings(
            cloud_llm_input_cost_per_million_usd=1.0,
            cloud_llm_output_cost_per_million_usd=2.0,
        ),
    )
    messages = [ChatMessage("user", "x" * 400)]

    reported = usage_from_outcome(
        FallbackOutcome(
            result=GenerationResult(
                text="پاسخ",
                model="gpt-test",
                prompt_tokens=100,
                completion_tokens=20,
                total_tokens=120,
            ),
            provider="cloud",
            attempts=("cloud",),
        ),
        messages,
        "پاسخ",
        123,
    )
    assert reported == Usage(
        provider="cloud",
        model="gpt-test",
        prompt_tokens=100,
        completion_tokens=20,
        total_tokens=120,
        cost_usd=0.00014,
        latency_ms=123,
        estimated=False,
        attempts=("cloud",),
    )
    logged = reported.as_dict(
        status="ok",
        workspace_id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
        collection_id=uuid.UUID("22222222-2222-2222-2222-222222222222"),
    )
    assert logged["workspace_id"] == "11111111-1111-1111-1111-111111111111"
    assert logged["status"] == "ok"
    assert logged["attempts"] == ["cloud"]

    estimated = usage_from_outcome(
        FallbackOutcome(
            result=GenerationResult(text="abcd", model="m"),
            provider="cloud",
        ),
        [ChatMessage("user", "12345678")],
        "abcd",
        7,
    )
    assert estimated.prompt_tokens == 2
    assert estimated.completion_tokens == 1
    assert estimated.total_tokens == 3
    assert estimated.estimated is True
    assert estimated.cost_usd == 4e-06
    assert estimated.latency_ms == 7

    local = usage_from_outcome(
        FallbackOutcome(
            result=GenerationResult(
                text="محلی",
                model="local-model",
                prompt_tokens=100,
                completion_tokens=50,
                total_tokens=150,
            ),
            provider="local",
            attempts=("cloud", "local"),
        ),
        messages,
        "محلی",
        55,
    )
    assert local.cost_usd == 0.0
    assert local.estimated is False
    assert local.attempts == ("cloud", "local")

    results_only = usage_from_outcome(
        FallbackOutcome(
            result=None,
            provider="results-only",
            attempts=("cloud", "local"),
            errors=("cloud: timeout", "local: outage"),
        ),
        messages,
        "notice",
        40,
    )
    assert results_only.provider == "results-only"
    assert results_only.total_tokens == 0
    assert results_only.cost_usd == 0.0
    assert results_only.latency_ms == 40
    assert results_only.attempts == ("cloud", "local")

    no_model = usage_from_outcome(None, messages, "نمی‌دانم", 0)
    assert no_model.provider == "none"
    assert no_model.total_tokens == 0
    assert no_model.latency_ms == 0


def test_settings_read_usage_and_spend_limits(monkeypatch):
    monkeypatch.setenv("BEHYAAB_CLOUD_LLM_INPUT_COST_PER_MILLION_USD", "1.5")
    monkeypatch.setenv("BEHYAAB_CLOUD_LLM_OUTPUT_COST_PER_MILLION_USD", "6")
    monkeypatch.setenv("BEHYAAB_DAILY_SPEND_LIMIT_USD", "2.5")
    monkeypatch.setenv("BEHYAAB_MONTHLY_SPEND_LIMIT_USD", "40")
    settings = Settings.from_env()
    assert settings.cloud_llm_input_cost_per_million_usd == 1.5
    assert settings.cloud_llm_output_cost_per_million_usd == 6.0
    assert settings.daily_spend_limit_usd == 2.5
    assert settings.monthly_spend_limit_usd == 40.0


def test_json_formatter_includes_structured_extras():
    record = logging.LogRecord(
        "behyaab.usage", logging.INFO, __file__, 1, "answer usage", (), None
    )
    record.usage = {"total_tokens": 5, "cost_usd": 0.01}
    payload = json.loads(JsonFormatter().format(record))
    assert payload["message"] == "answer usage"
    assert payload["usage"] == {"total_tokens": 5, "cost_usd": 0.01}


class FakeEmbedder:
    model_id = "fake/model"
    dimensions = 3

    def embed_documents(self, texts):
        raise AssertionError("answer query must only embed queries")

    def embed_query(self, text):
        return [1.0, 0.0, 0.0]


class FakeProvider:
    provider = "cloud"
    model_id = "fake/cloud"

    def __init__(self, text: str = "رگولاتور ولتاژ خطی 5 ولت [1]."):
        self.text = text
        self.calls: list[list[ChatMessage]] = []

    def generate(self, messages, *, max_tokens=None, temperature=0.0):
        self.calls.append(list(messages))
        return GenerationResult(
            text=self.text,
            model=self.model_id,
            prompt_tokens=100,
            completion_tokens=20,
            total_tokens=120,
        )

    def stream_chunks(self, messages, *, max_tokens=None, temperature=0.0):
        self.calls.append(list(messages))
        yield StreamChunk(delta="رگولاتور ")
        yield StreamChunk(delta="5 ولت [1].")
        yield StreamChunk(
            result=GenerationResult(
                text=self.text,
                model=self.model_id,
                prompt_tokens=30,
                completion_tokens=8,
                total_tokens=38,
            )
        )


@requires_db
class TestUsageAccounting:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture(autouse=True)
    def cleanup(self):
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute("DELETE FROM workspaces WHERE name LIKE 'usage-test-%'")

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
            " VALUES ('usage-test-' || gen_random_uuid()::text) RETURNING id"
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
        _, token = create_api_key(conn, workspace_id, "public", ["search"])
        return {
            "workspace_id": str(workspace_id),
            "collection_id": str(collection_id),
            "token": token,
        }

    def test_answer_usage_recorded_and_logged(
        self, client, conn, provider, monkeypatch, caplog
    ):
        monkeypatch.setattr(
            usage_module,
            "settings",
            usage_settings(
                cloud_llm_input_cost_per_million_usd=2.0,
                cloud_llm_output_cost_per_million_usd=4.0,
            ),
        )
        ids = self._seed(conn)
        with caplog.at_level(logging.INFO, logger="behyaab.usage"):
            response = client.post(
                f"/collections/{ids['collection_id']}/answer",
                headers={"X-API-Key": ids["token"]},
                json={"query": "رگولاتور پنج ولت", "stream": False},
            )
        assert response.status_code == 200
        assert response.json()["status"] == "ok"
        row = conn.execute(
            "SELECT workspace_id, collection_id, provider, model, prompt_tokens,"
            " completion_tokens, total_tokens, cost_usd, latency_ms, status,"
            " estimated"
            " FROM llm_usage WHERE workspace_id = %s",
            (ids["workspace_id"],),
        ).fetchone()
        assert row is not None
        assert str(row[0]) == ids["workspace_id"]
        assert str(row[1]) == ids["collection_id"]
        assert row[2] == "cloud"
        assert row[3] == "fake/cloud"
        assert (row[4], row[5], row[6]) == (30, 8, 38)
        assert row[7] == pytest.approx(0.000092)
        assert row[8] >= 0
        assert row[9] == "ok"
        assert row[10] is False

        records = [r for r in caplog.records if r.name == "behyaab.usage"]
        assert records
        logged = records[-1].usage
        assert logged["provider"] == "cloud"
        assert logged["total_tokens"] == 38
        assert logged["cost_usd"] == pytest.approx(0.000092)
        assert logged["status"] == "ok"
        assert logged["attempts"] == ["cloud"]
        assert "answer usage" in records[-1].getMessage()

    def test_stream_answer_records_provider_usage(self, client, conn, provider):
        ids = self._seed(conn)
        response = client.post(
            f"/collections/{ids['collection_id']}/answer",
            headers={"X-API-Key": ids["token"]},
            json={"query": "رگولاتور پنج ولت", "stream": True},
        )
        assert response.status_code == 200
        assert "event: done" in response.text
        row = conn.execute(
            "SELECT provider, prompt_tokens, completion_tokens, total_tokens,"
            " latency_ms, status, estimated"
            " FROM llm_usage WHERE workspace_id = %s",
            (ids["workspace_id"],),
        ).fetchone()
        assert row is not None
        assert row[0] == "cloud"
        assert (row[1], row[2], row[3]) == (30, 8, 38)
        assert row[4] >= 0
        assert row[5] == "ok"
        assert row[6] is False

    def test_no_sources_records_zero_usage(self, client, conn):
        ids = self._seed(conn)
        response = client.post(
            f"/collections/{ids['collection_id']}/answer",
            headers={"X-API-Key": ids["token"]},
            json={
                "query": "رگولاتور",
                "filters": {"shelf": "Z-99"},
                "stream": False,
            },
        )
        assert response.status_code == 200
        assert response.json()["status"] == "i_dont_know"
        row = conn.execute(
            "SELECT provider, total_tokens, cost_usd, latency_ms, status"
            " FROM llm_usage WHERE workspace_id = %s",
            (ids["workspace_id"],),
        ).fetchone()
        assert row == ("none", 0, 0.0, 0, "i_dont_know")

    def test_daily_and_monthly_spend_limits_block_generation(
        self, client, conn, provider, monkeypatch
    ):
        ids = self._seed(conn)
        workspace_id = uuid.UUID(ids["workspace_id"])
        collection_id = uuid.UUID(ids["collection_id"])
        conn.execute(
            "INSERT INTO llm_usage"
            " (workspace_id, collection_id, provider, model, total_tokens,"
            "  cost_usd, latency_ms, status, estimated)"
            " VALUES (%s, %s, 'cloud', 'fake/cloud', 10, 0.75, 5, 'ok', false)",
            (workspace_id, collection_id),
        )

        monkeypatch.setattr(
            usage_module,
            "settings",
            usage_settings(daily_spend_limit_usd=0.5),
        )
        url = f"/collections/{ids['collection_id']}/answer"
        headers = {"X-API-Key": ids["token"]}
        blocked = client.post(url, headers=headers, json={"query": "رگولاتور"})
        assert blocked.status_code == 429
        assert "daily spend limit" in blocked.json()["detail"]
        assert provider.calls == []

        monkeypatch.setattr(
            usage_module,
            "settings",
            usage_settings(monthly_spend_limit_usd=0.5),
        )
        blocked_monthly = client.post(
            url, headers=headers, json={"query": "رگولاتور", "stream": False}
        )
        assert blocked_monthly.status_code == 429
        assert "monthly spend limit" in blocked_monthly.json()["detail"]
        assert provider.calls == []

        monkeypatch.setattr(
            usage_module,
            "settings",
            usage_settings(daily_spend_limit_usd=0.5, monthly_spend_limit_usd=0.5),
        )
        with pytest.raises(SpendLimitExceeded, match="daily spend limit"):
            check_spend_limits(conn, workspace_id)
        assert spend_since(
            conn, workspace_id, usage_module._period_starts()[0]
        ) == pytest.approx(0.75)

        other_workspace = uuid.uuid4()
        assert (
            spend_since(conn, other_workspace, usage_module._period_starts()[0]) == 0.0
        )

    def test_record_usage_helper_writes_row(self, conn):
        ids = self._seed(conn)
        workspace_id = uuid.UUID(ids["workspace_id"])
        collection_id = uuid.UUID(ids["collection_id"])
        usage = Usage(
            provider="local",
            model="local-model",
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
            cost_usd=0.0,
            latency_ms=42,
            estimated=False,
            attempts=("cloud", "local"),
        )
        logged = record_usage(
            conn,
            workspace_id,
            collection_id,
            usage,
            status="i_dont_know",
        )
        assert logged["provider"] == "local"
        row = conn.execute(
            "SELECT provider, model, total_tokens, latency_ms, status"
            " FROM llm_usage WHERE workspace_id = %s",
            (workspace_id,),
        ).fetchone()
        assert row == ("local", "local-model", 15, 42, "i_dont_know")
