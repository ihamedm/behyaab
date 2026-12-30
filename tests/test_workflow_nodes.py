"""Tests for workflow node handlers: rewrite, search, filter, rerank, generate (P9.3)."""

from __future__ import annotations

import json
import os
import uuid
from typing import Any

import psycopg
import pytest

from behyaab import workflows
from behyaab.db import apply_migrations
from behyaab.fallback import FallbackGenerator
from behyaab.generation import GenerationResult
from behyaab.usage import SpendLimitExceeded
from behyaab.workflows import WorkflowExecutor, execute_workflow

WORKSPACE_ID = uuid.UUID("8a3f0d6e-2c1b-4f5a-9d7e-1b2c3d4e5f60")
COLLECTION_ID = uuid.UUID("e972a3b5-c820-4472-a8a4-b05b87ef4715")
TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


def make_workflow(nodes, edges, **overrides):
    definition = {
        "schema_version": "1.0",
        "id": str(uuid.uuid4()),
        "workspace_id": str(WORKSPACE_ID),
        "collection_id": str(COLLECTION_ID),
        "name": "Node test",
        "description": "",
        "enabled": True,
        "version": 1,
        "entry": "n_input",
        "limits": {"timeout_ms": 15000, "max_steps": 16, "max_results": 20},
        "nodes": nodes,
        "edges": edges,
    }
    definition.update(overrides)
    return definition


def node(node_id, node_type, config=None, **extra):
    payload = {"id": node_id, "type": node_type, "config": config or {}}
    payload.update(extra)
    return payload


def edge(edge_id, source, target, source_port="out"):
    return {
        "id": edge_id,
        "source": source,
        "source_port": source_port,
        "target": target,
    }


def test_rewrite_node_dictionary_and_follow_up():
    dictionary = make_workflow(
        [
            node("n_input", "input"),
            node("n_rewrite", "rewrite", {"mode": "auto"}),
            node("n_reply", "reply", {"format": "json"}),
        ],
        [
            edge("e1", "n_input", "n_rewrite"),
            edge("e2", "n_rewrite", "n_reply"),
        ],
    )
    result = execute_workflow(dictionary, {"query": "رگلاتور پنج ولت"})
    assert result["status"] == "ok"
    output = result["output"]
    assert output["original_query"] == "رگلاتور پنج ولت"
    assert output["query"] == "رگولاتور 5 ولت"
    assert output["rewritten"] == "رگولاتور 5 ولت"
    assert output["is_follow_up"] is False
    assert output["added_terms"] == []

    finglish = execute_workflow(dictionary, {"query": "regulator LDO 5 volt brand MIC"})
    assert finglish["output"]["rewritten"] == "رگولاتور LDO 5 ولت برند MIC"

    follow_up = execute_workflow(
        dictionary,
        {"query": "قیمتش چنده؟"},
        conversation={
            "messages": [
                {"role": "user", "content": "رگولاتور پنج ولت چه مدل‌هایی دارد؟"},
                {"role": "assistant", "content": "دو مدل [1]."},
            ]
        },
    )
    assert follow_up["output"]["is_follow_up"] is True
    assert "رگولاتور 5 ولت" in follow_up["output"]["query"]
    assert "قیمت" in follow_up["output"]["query"]


def _fake_search_items():
    return {
        "results": [
            {
                "id": str(uuid.uuid4()),
                "external_id": "SKU-1",
                "fields": {"name": "رگولاتور", "category": "eq"},
                "score": 0.9,
            },
            {
                "id": str(uuid.uuid4()),
                "external_id": "SKU-2",
                "fields": {"name": "خازن", "category": "other"},
                "score": 0.4,
            },
            {
                "id": str(uuid.uuid4()),
                "external_id": "SKU-3",
                "fields": {"name": "دیود", "category": "eq"},
                "score": 0.7,
            },
        ],
        "count": 3,
    }


def test_filter_node_conditions_match_and_max_results():
    def search_handler(node_cfg, context):
        return _fake_search_items()

    definition = make_workflow(
        [
            node("n_input", "input"),
            node("n_search", "search", {"limit": 5}),
            node(
                "n_filter",
                "filter",
                {
                    "conditions": [
                        {"field": "fields.category", "op": "eq", "value": "eq"},
                        {"field": "fields.name", "op": "contains", "value": "رگولاتور"},
                    ],
                    "match": "any",
                    "max_results": 2,
                },
            ),
            node("n_reply", "reply", {"format": "json"}),
        ],
        [
            edge("e1", "n_input", "n_search"),
            edge("e2", "n_search", "n_filter"),
            edge("e3", "n_filter", "n_reply"),
        ],
    )
    result = WorkflowExecutor({"search": search_handler}).run(
        definition, {"query": "رگولاتور"}
    )
    assert result["status"] == "ok"
    output = result["output"]
    assert output["count"] == 2
    assert [item["external_id"] for item in output["results"]] == ["SKU-1", "SKU-3"]

    all_match = make_workflow(
        definition["nodes"][:3],
        definition["edges"][:2],
    )
    all_match["nodes"][2] = node(
        "n_filter",
        "filter",
        {
            "conditions": [
                {"field": "fields.category", "op": "eq", "value": "eq"},
                {"field": "fields.name", "op": "contains", "value": "رگولاتور"},
            ],
            "match": "all",
        },
    )
    all_match["nodes"].append(node("n_reply", "reply", {"format": "json"}))
    all_match["edges"].append(edge("e3", "n_filter", "n_reply"))
    filtered = WorkflowExecutor({"search": search_handler}).run(
        all_match, {"query": "رگولاتور"}
    )
    assert [item["external_id"] for item in filtered["output"]["results"]] == ["SKU-1"]

    exists = make_workflow(
        [
            node("n_input", "input"),
            node("n_search", "search", {"limit": 5}),
            node(
                "n_filter",
                "filter",
                {"conditions": [{"field": "fields.missing", "op": "exists"}]},
            ),
            node("n_reply", "reply", {"format": "json"}),
        ],
        definition["edges"],
    )
    empty = WorkflowExecutor({"search": search_handler}).run(
        exists, {"query": "رگولاتور"}
    )
    assert empty["output"] == {"results": [], "count": 0}


flaky_scores: list[float] = []


class FakeReranker:
    def __init__(self, scores=None, error=None):
        self.scores = scores or [0.1, 0.9, 0.5]
        self.error = error

    def rerank(self, query, documents):
        flaky_scores.append(1.0)
        if self.error is not None:
            raise self.error
        assert query
        assert all(isinstance(document, str) for document in documents)
        return self.scores


def test_rerank_node_top_k_and_missing_model_continue():
    def search_handler(node_cfg, context):
        return _fake_search_items()

    definition = make_workflow(
        [
            node("n_input", "input"),
            node("n_search", "search", {"limit": 5}),
            node("n_rerank", "rerank", {"top_k": 2}),
            node("n_reply", "reply", {"format": "json"}),
        ],
        [
            edge("e1", "n_input", "n_search"),
            edge("e2", "n_search", "n_rerank"),
            edge("e3", "n_rerank", "n_reply"),
        ],
    )
    result = WorkflowExecutor({"search": search_handler}, reranker=FakeReranker()).run(
        definition, {"query": "رگولاتور"}
    )
    assert result["status"] == "ok"
    output = result["output"]
    assert [item["external_id"] for item in output["results"]] == ["SKU-2", "SKU-3"]
    assert output["results"][0]["score"] == 0.9

    missing = WorkflowExecutor({"search": search_handler}).run(
        definition, {"query": "رگولاتور"}
    )
    assert missing["status"] == "error"
    assert missing["error"]["code"] == "reranker_unavailable"
    assert missing["error"]["node_id"] == "n_rerank"

    continued = make_workflow(
        [
            node("n_input", "input"),
            node("n_search", "search", {"limit": 5}),
            node("n_rerank", "rerank", {"top_k": 2}, on_error="continue"),
            node("n_reply", "reply", {"format": "json"}),
        ],
        definition["edges"],
    )
    kept = WorkflowExecutor({"search": search_handler}).run(
        continued, {"query": "رگولاتور"}
    )
    assert kept["status"] == "ok"
    assert [item["external_id"] for item in kept["output"]["results"]] == [
        "SKU-1",
        "SKU-2",
        "SKU-3",
    ]
    statuses = {row["node_id"]: row["status"] for row in kept["trace"]}
    assert statuses["n_rerank"] == "error"
    assert statuses["n_reply"] == "ok"


class FakeCloudProvider:
    provider = "cloud"
    model_id = "fake/cloud"

    def __init__(self, text="رگولاتور ولتاژ خطی 5 ولت [1]."):
        self.text = text
        self.calls: list[dict[str, Any]] = []

    def generate(self, messages, *, max_tokens=None, temperature=0.0):
        self.calls.append(
            {
                "messages": list(messages),
                "max_tokens": max_tokens,
                "temperature": temperature,
            }
        )
        return GenerationResult(
            text=self.text,
            model=self.model_id,
            prompt_tokens=11,
            completion_tokens=7,
            total_tokens=18,
            finish_reason="stop",
        )


@pytest.fixture()
def fake_generation_services(monkeypatch):
    provider = FakeCloudProvider()
    chain = FallbackGenerator(cloud=provider)
    recorded: list[dict[str, Any]] = []
    spend_calls: list[tuple[Any, Any]] = []

    def fake_check_spend(conn, workspace_id):
        spend_calls.append((conn, workspace_id))

    def fake_record_usage(conn, workspace_id, collection_id, usage, *, status):
        recorded.append(
            {
                "conn": conn,
                "workspace_id": workspace_id,
                "collection_id": collection_id,
                "usage": usage,
                "status": status,
            }
        )

    monkeypatch.setattr(workflows, "check_spend_limits", fake_check_spend)
    monkeypatch.setattr(workflows, "record_usage", fake_record_usage)
    monkeypatch.setattr(
        workflows, "create_workspace_fallback_generator", lambda conn, ws: chain
    )
    return provider, chain, recorded, spend_calls


def test_generate_node_citations_usage_and_prompt(fake_generation_services):
    provider, chain, recorded, spend_calls = fake_generation_services

    def search_handler(node_cfg, context):
        items = _fake_search_items()
        items["results"] = items["results"][:1]
        items["count"] = 1
        return items

    definition = make_workflow(
        [
            node("n_input", "input"),
            node("n_search", "search", {"limit": 5}),
            node(
                "n_generate",
                "generate",
                {"max_tokens": 64, "temperature": 0.2, "include_history": True},
            ),
            node("n_reply", "reply", {"format": "auto"}),
        ],
        [
            edge("e1", "n_input", "n_search"),
            edge("e2", "n_search", "n_generate"),
            edge("e3", "n_generate", "n_reply"),
        ],
    )
    sentinel_conn = object()
    result = WorkflowExecutor(
        {"search": search_handler},
        conn=sentinel_conn,
        get_fallback_generator=lambda: chain,
    ).run(
        definition,
        {"query": "رگولاتور پنج ولت"},
        workspace_id=WORKSPACE_ID,
        collection_id=COLLECTION_ID,
        conversation={
            "messages": [
                {"role": "user", "content": "سوال قبلی"},
                {"role": "assistant", "content": "پاسخ قبلی"},
            ]
        },
    )
    assert result["status"] == "ok"
    output = result["output"]
    assert output["status"] == "ok"
    assert output["answer"] == provider.text
    assert output["provider"] == "cloud"
    assert [citation["external_id"] for citation in output["citations"]] == ["SKU-1"]
    assert output["sources"][0]["external_id"] == "SKU-1"
    usage_summary = dict(result["usage"])
    assert usage_summary.pop("latency_ms") >= 0
    assert usage_summary == {
        "provider": "cloud",
        "model": "fake/cloud",
        "prompt_tokens": 11,
        "completion_tokens": 7,
        "total_tokens": 18,
        "cost_usd": 0.0,
        "estimated": False,
        "attempts": ["cloud"],
    }
    assert len(spend_calls) == 1
    assert spend_calls[0] == (sentinel_conn, WORKSPACE_ID)
    assert len(recorded) == 1
    usage_row = recorded[0]
    assert usage_row["status"] == "ok"
    assert usage_row["workspace_id"] == WORKSPACE_ID
    assert usage_row["collection_id"] == COLLECTION_ID
    assert usage_row["usage"].total_tokens == 18
    call = provider.calls[-1]
    assert call["max_tokens"] == 64
    assert call["temperature"] == 0.2
    roles = [message.role for message in call["messages"]]
    assert roles == ["system", "user", "assistant", "user"]
    assert "سوال قبلی" in call["messages"][1].content
    assert "[1] (شناسه: SKU-1)" in call["messages"][-1].content


def test_generate_node_no_results_and_spend_limit(
    fake_generation_services, monkeypatch
):
    provider, chain, recorded, _spend = fake_generation_services

    def empty_search(node_cfg, context):
        return {"results": [], "count": 0}

    definition = make_workflow(
        [
            node("n_input", "input"),
            node("n_search", "search", {"limit": 5}),
            node("n_generate", "generate", {"max_tokens": 64}),
            node("n_reply", "reply", {"format": "auto"}),
        ],
        [
            edge("e1", "n_input", "n_search"),
            edge("e2", "n_search", "n_generate"),
            edge("e3", "n_generate", "n_reply"),
        ],
    )
    result = WorkflowExecutor(
        {"search": empty_search},
        conn=object(),
        get_fallback_generator=lambda: chain,
    ).run(
        definition,
        {"query": "ناموجود"},
        workspace_id=WORKSPACE_ID,
        collection_id=COLLECTION_ID,
    )
    assert result["status"] == "ok"
    assert result["output"]["status"] == "i_dont_know"
    assert result["output"]["provider"] == "none"
    assert provider.calls == []
    assert recorded[-1]["status"] == "i_dont_know"

    def limit_exceeded(conn, workspace_id):
        raise SpendLimitExceeded("daily", 5.0, 5.0)

    monkeypatch.setattr(workflows, "check_spend_limits", limit_exceeded)
    provider.calls.clear()
    blocked = WorkflowExecutor(
        {"search": _fake_search},
        conn=object(),
        get_fallback_generator=lambda: chain,
    ).run(
        definition,
        {"query": "رگولاتور"},
        workspace_id=WORKSPACE_ID,
        collection_id=COLLECTION_ID,
    )
    assert blocked["status"] == "error"
    assert blocked["error"]["code"] == "spend_limit"
    assert blocked["error"]["node_id"] == "n_generate"
    assert provider.calls == []


def _fake_search(node_cfg, context):
    return _fake_search_items()


def test_generate_node_spend_limit_continue_returns_results(
    fake_generation_services, monkeypatch
):
    provider, chain, _recorded, _spend = fake_generation_services

    def limit_exceeded(conn, workspace_id):
        raise SpendLimitExceeded("daily", 5.0, 5.0)

    monkeypatch.setattr(workflows, "check_spend_limits", limit_exceeded)
    definition = make_workflow(
        [
            node("n_input", "input"),
            node("n_search", "search", {"limit": 5}),
            node("n_generate", "generate", {"max_tokens": 64}, on_error="continue"),
            node("n_reply", "reply", {"format": "auto"}),
        ],
        [
            edge("e1", "n_input", "n_search"),
            edge("e2", "n_search", "n_generate"),
            edge("e3", "n_generate", "n_reply"),
        ],
    )
    result = WorkflowExecutor(
        {"search": _fake_search},
        conn=object(),
        get_fallback_generator=lambda: chain,
    ).run(
        definition,
        {"query": "رگولاتور"},
        workspace_id=WORKSPACE_ID,
        collection_id=COLLECTION_ID,
    )
    assert result["status"] == "ok"
    assert result["output"]["status"] == "results_only"
    assert len(result["output"]["results"]) == 3
    assert provider.calls == []
    trace = {row["node_id"]: row for row in result["trace"]}
    assert trace["n_generate"]["error_code"] == "spend_limit"
    assert trace["n_reply"]["status"] == "ok"


class FakeEmbedder:
    model_id = "fake/model"
    dimensions = 3

    def embed_documents(self, texts):
        raise AssertionError("query nodes only embed queries")

    def embed_query(self, text):
        return [1.0, 0.0, 0.0]


@requires_db
class TestSearchNodeDatabase:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture(autouse=True)
    def cleanup(self):
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute(
                "DELETE FROM workspaces WHERE name LIKE 'workflow-node-test-%'"
            )

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    def test_search_node_uses_shared_search_and_hides_restricted_fields(self, conn):
        workspace_id = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('workflow-node-test-' || gen_random_uuid()::text) RETURNING id"
        ).fetchone()[0]
        collection_id = conn.execute(
            "INSERT INTO collections (workspace_id, name)"
            " VALUES (%s, gen_random_uuid()::text) RETURNING id",
            (workspace_id,),
        ).fetchone()[0]
        fields = [
            ("name", "text", True, False, True, False),
            ("category", "text", True, True, True, False),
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
                        "category": "eq",
                        "purchase_price": 4000,
                    },
                    ensure_ascii=False,
                ),
            ),
        ).fetchone()[0]
        chunk_id = conn.execute(
            "INSERT INTO chunks (item_id, chunk_index, text)"
            " VALUES (%s, 0, 'رگولاتور ولتاژ خطی 5 ولت') RETURNING id",
            (item_id,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO vectors (chunk_id, model, embedding)"
            " VALUES (%s, 'fake/model', %s::vector)",
            (chunk_id, json.dumps([1.0, 0.0, 0.0])),
        )
        definition = make_workflow(
            [
                node("n_input", "input"),
                node("n_rewrite", "rewrite", {"mode": "auto"}),
                node("n_search", "search", {"limit": 5, "mode": "hybrid"}),
                node("n_reply", "reply", {"format": "json"}),
            ],
            [
                edge("e1", "n_input", "n_rewrite"),
                edge("e2", "n_rewrite", "n_search"),
                edge("e3", "n_search", "n_reply"),
            ],
        )
        definition["workspace_id"] = str(workspace_id)
        definition["collection_id"] = str(collection_id)
        embedder = FakeEmbedder()
        result = WorkflowExecutor(conn=conn, get_embedder=lambda: embedder).run(
            definition,
            {"query": "رگلاتور پنج ولت", "filters": {"category": "eq"}},
            workspace_id=workspace_id,
            collection_id=collection_id,
        )
        assert result["status"] == "ok"
        output = result["output"]
        assert output["count"] == 1
        item = output["results"][0]
        assert item["external_id"] == "SKU-1"
        assert item["fields"] == {
            "name": "رگولاتور ولتاژ خطی 5 ولت",
            "category": "eq",
        }
        assert "purchase_price" not in item["fields"]
        assert output["query"] == "رگولاتور 5 ولت"

        filtered_out = WorkflowExecutor(conn=conn, get_embedder=lambda: embedder).run(
            definition,
            {"query": "رگولاتور", "filters": {"category": "other"}},
            workspace_id=workspace_id,
            collection_id=collection_id,
        )
        assert filtered_out["status"] == "ok"
        assert filtered_out["output"]["results"] == []
