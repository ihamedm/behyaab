"""Tests for workflow validation, execution and persistence (P9.2)."""

from __future__ import annotations

import os
import time
import uuid

import psycopg
import pytest

from behyaab.db import apply_migrations
from behyaab.workflows import (
    DEFAULT_HANDLERS,
    NodeExecution,
    WorkflowExecutor,
    WorkflowValidationError,
    collect_validation_issues,
    create_workflow,
    execute_workflow,
    get_workflow,
    list_workflows,
    record_workflow_run,
    resolve_templates,
    update_workflow,
    validate_template_string,
    validate_workflow,
)

WORKSPACE_ID = "8a3f0d6e-2c1b-4f5a-9d7e-1b2c3d4e5f60"
COLLECTION_ID = "e972a3b5-c820-4472-a8a4-b05b87ef4715"
TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


def make_workflow(nodes, edges=None, **overrides):
    definition = {
        "schema_version": "1.0",
        "id": str(uuid.uuid4()),
        "workspace_id": WORKSPACE_ID,
        "collection_id": COLLECTION_ID,
        "name": "Test workflow",
        "description": "",
        "enabled": True,
        "version": 1,
        "entry": "n_input",
        "limits": {"timeout_ms": 15000, "max_steps": 16, "max_results": 20},
        "nodes": nodes,
        "edges": edges or [],
    }
    definition.update(overrides)
    return definition


def input_node():
    return {"id": "n_input", "type": "input", "label": "Input", "config": {}}


def reply_node(node_id="n_reply", config=None):
    return {
        "id": node_id,
        "type": "reply",
        "config": config or {"format": "text", "text": "ok"},
    }


def condition_node(
    node_id="n_condition",
    left="{{ steps.n_search.output.results.length }}",
    op="gt",
    right=0,
):
    return {
        "id": node_id,
        "type": "condition",
        "config": {"left": left, "op": op, "right": right},
    }


def rewrite_node(node_id="n_rewrite", **extra):
    node = {"id": node_id, "type": "rewrite", "config": {"mode": "auto"}}
    node.update(extra)
    return node


def search_node(node_id="n_search", **extra):
    node = {"id": node_id, "type": "search", "config": {"limit": 5}}
    node.update(extra)
    return node


def generate_node(node_id="n_generate", **extra):
    node = {"id": node_id, "type": "generate", "config": {"max_tokens": 32}}
    node.update(extra)
    return node


def edge(edge_id, source, target, source_port="out"):
    return {
        "id": edge_id,
        "source": source,
        "source_port": source_port,
        "target": target,
    }


def test_valid_minimal_workflow():
    definition = make_workflow(
        [input_node(), reply_node()], [edge("e1", "n_input", "n_reply")]
    )
    assert validate_workflow(definition) is definition


def test_validation_collects_structural_and_config_issues():
    base = make_workflow(
        [input_node(), reply_node()], [edge("e1", "n_input", "n_reply")]
    )
    assert (
        collect_validation_issues({**base, "schema_version": "9.0"})[0].code
        == "unsupported_version"
    )
    issues = collect_validation_issues({**base, "workspace_id": "not-a-uuid"})
    assert any(issue.code == "uuid" for issue in issues)

    bad_node = {
        "id": "n_bad",
        "type": "bogus",
        "config": {},
    }
    issues = collect_validation_issues(
        make_workflow(
            [input_node(), reply_node(), bad_node], [edge("e1", "n_input", "n_reply")]
        )
    )
    assert any(issue.code == "invalid_type" for issue in issues)

    unknown_config = make_workflow(
        [input_node(), reply_node(), search_node(config={"limit": 5, "bogus": 1})],
        [
            edge("e1", "n_input", "n_search"),
            edge("e2", "n_search", "n_reply"),
        ],
    )
    issues = collect_validation_issues(unknown_config)
    assert any(issue.code == "unknown_config_key" for issue in issues)

    bad_values = make_workflow(
        [
            input_node(),
            {"id": "n_search", "type": "search", "config": {"mode": "bad", "limit": 0}},
            {
                "id": "n_generate",
                "type": "generate",
                "config": {"max_tokens": 0, "temperature": 2},
            },
            {
                "id": "n_condition",
                "type": "condition",
                "config": {"left": "x", "op": "bogus"},
            },
            {
                "id": "n_http",
                "type": "http",
                "config": {"method": "TRACE", "url": "", "timeout_ms": 0},
            },
            {"id": "n_reply", "type": "reply", "config": {"format": "text"}},
        ],
        [edge("e1", "n_input", "n_reply")],
    )
    codes = {issue.code for issue in collect_validation_issues(bad_values)}
    assert "invalid_value" in codes
    assert "range" in codes
    assert "required" in codes

    duplicate_ids = make_workflow(
        [input_node(), reply_node(), reply_node("n_reply")],
        [edge("e1", "n_input", "n_reply")],
    )
    assert any(
        issue.code == "duplicate_id"
        for issue in collect_validation_issues(duplicate_ids)
    )

    no_reply = make_workflow([input_node()], [])
    issues = collect_validation_issues(no_reply)
    assert any(issue.code == "reply_count" for issue in issues)

    two_inputs = make_workflow(
        [input_node(), {**input_node(), "id": "n_input2"}, reply_node()],
        [edge("e1", "n_input", "n_reply")],
    )
    issues = collect_validation_issues(two_inputs)
    assert any(issue.code == "input_count" for issue in issues)


def test_validation_condition_ports_and_cycle_detection():
    missing_false = make_workflow(
        [
            input_node(),
            {"id": "n_search", "type": "search", "config": {"limit": 5}},
            condition_node(),
            reply_node("n_true"),
        ],
        [
            edge("e1", "n_input", "n_search"),
            edge("e2", "n_search", "n_condition"),
            edge("e3", "n_condition", "n_true", "true"),
        ],
    )
    issues = collect_validation_issues(missing_false)
    assert any(issue.code == "condition_ports" for issue in issues)

    cyclic = make_workflow(
        [
            input_node(),
            reply_node(),
            rewrite_node("n_a"),
            rewrite_node("n_b"),
        ],
        [
            edge("e1", "n_input", "n_reply"),
            edge("e2", "n_a", "n_b"),
            edge("e3", "n_b", "n_a"),
        ],
    )
    issues = collect_validation_issues(cyclic)
    assert any(issue.code == "cycle" for issue in issues)
    assert [issue.code for issue in issues] == ["cycle"]


def test_validation_templates_and_condition_config():
    bad_template = make_workflow(
        [
            input_node(),
            reply_node(
                "n_reply", {"format": "text", "text": "{{ steps.missing.output }}"}
            ),
        ],
        [edge("e1", "n_input", "n_reply")],
    )
    issues = collect_validation_issues(bad_template)
    assert any(issue.code == "template_path" for issue in issues)

    secret_root = make_workflow(
        [
            input_node(),
            reply_node("n_reply", {"format": "text", "text": "{{ secrets.key }}"}),
        ],
        [edge("e1", "n_input", "n_reply")],
    )
    assert any(
        issue.code == "template_root"
        for issue in collect_validation_issues(secret_root)
    )
    assert any(
        issue.code == "template_syntax"
        for issue in validate_template_string("{{ unclosed")
    )

    missing_right = make_workflow(
        [
            input_node(),
            {
                "id": "n_condition",
                "type": "condition",
                "config": {"left": "a", "op": "eq"},
            },
            reply_node("n_true"),
            reply_node("n_false"),
        ],
        [
            edge("e1", "n_input", "n_condition"),
            edge("e2", "n_condition", "n_true", "true"),
            edge("e3", "n_condition", "n_false", "false"),
        ],
    )
    assert any(
        issue.code == "required" for issue in collect_validation_issues(missing_right)
    )

    forward_refs = make_workflow(
        [
            input_node(),
            reply_node(
                "n_reply",
                {"format": "text", "text": "{{ steps.n_rewrite.output.query }}"},
            ),
            rewrite_node("n_rewrite"),
        ],
        [
            edge("e1", "n_input", "n_rewrite"),
            edge("e2", "n_rewrite", "n_reply"),
        ],
    )
    validate_workflow(forward_refs)


def test_template_resolution_is_typed_and_safe():
    context = {
        "trigger": {"query": "رگولاتور", "filters": {}},
        "steps": {"n_search": {"output": {"results": [{"external_id": "SKU-1"}]}}},
        "vars": {"n": 3},
        "conversation": {},
    }
    assert resolve_templates("{{ trigger.query }}", context) == "رگولاتور"
    assert resolve_templates("q={{ trigger.query }}!", context) == "q=رگولاتور!"
    assert resolve_templates("{{ steps.n_search.output.results.length }}", context) == 1
    assert (
        resolve_templates("{{ steps.n_search.output.results[0].external_id }}", context)
        == "SKU-1"
    )
    assert resolve_templates("{{ vars.n }}", context) == 3
    assert resolve_templates('{{ vars.missing ?? "fallback" }}', context) == "fallback"
    assert resolve_templates("{{ vars.missing }}", context) == ""
    assert resolve_templates({"a": ["{{ vars.n }}"]}, context) == {"a": [3]}
    assert resolve_templates("{{ __import__('os') }}", context) == ""
    assert validate_template_string(
        "{{ steps.n_reply.output }}", node_id="n_reply", node_ids={"n_reply"}
    )


def test_executor_linear_and_condition_branch_skipping():
    true_reply = reply_node(
        "n_true", {"format": "text", "text": "yes {{ trigger.query }}"}
    )
    false_reply = reply_node("n_false", {"format": "text", "text": "no"})
    definition = make_workflow(
        [
            input_node(),
            condition_node(left="{{ trigger.query }}", op="eq", right="بله"),
            true_reply,
            false_reply,
        ],
        [
            edge("e1", "n_input", "n_condition"),
            edge("e2", "n_condition", "n_true", "true"),
            edge("e3", "n_condition", "n_false", "false"),
        ],
    )
    result = execute_workflow(definition, {"query": "بله"})
    assert result["status"] == "ok"
    assert result["output"] == {"status": "ok", "text": "yes بله"}
    statuses = {row["node_id"]: row["status"] for row in result["trace"]}
    assert statuses == {
        "n_input": "ok",
        "n_condition": "ok",
        "n_true": "ok",
        "n_false": "skipped",
    }
    assert result["error"] is None
    assert result["workflow_id"] == definition["id"]
    assert result["workflow_version"] == 1
    assert result["usage"] is None

    other = execute_workflow(definition, {"query": "خیر"})
    assert other["status"] == "ok"
    assert other["output"] == {"status": "ok", "text": "no"}
    statuses = {row["node_id"]: row["status"] for row in other["trace"]}
    assert statuses["n_true"] == "skipped"
    assert statuses["n_false"] == "ok"


def _fake_rewrite(node, context):
    return {
        "original_query": context.input["query"],
        "query": context.input["query"],
        "rewritten": context.input["query"],
        "added_terms": [],
        "is_follow_up": False,
    }


def _fake_search(node, context):
    query = context.input["query"]
    results = (
        [{"external_id": "SKU-1", "fields": {"name": "رگولاتور"}, "score": 0.9}]
        if "found" in query
        else []
    )
    return {"results": results, "count": len(results)}


def _fake_generate(node, context):
    return NodeExecution(
        output={
            "status": "ok",
            "answer": "پاسخ [1]",
            "provider": "cloud",
            "citations": [{"index": 1, "external_id": "SKU-1"}],
            "sources": context.input.get("results", []),
            "conversation_id": None,
            "rewritten_query": None,
        },
        usage={
            "provider": "cloud",
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "cost_usd": 0.0001,
        },
    )


def test_executor_branch_workflow_with_usage_and_results_only():
    definition = make_workflow(
        [
            input_node(),
            rewrite_node(),
            search_node(),
            condition_node(),
            generate_node(),
            reply_node("n_reply_answer", {"format": "auto"}),
            reply_node(
                "n_reply_fallback",
                {
                    "format": "text",
                    "text": "یافت نشد: {{ steps.n_search.output.results.length }}",
                },
            ),
        ],
        [
            edge("e1", "n_input", "n_rewrite"),
            edge("e2", "n_rewrite", "n_search"),
            edge("e3", "n_search", "n_condition"),
            edge("e4", "n_condition", "n_generate", "true"),
            edge("e5", "n_generate", "n_reply_answer"),
            edge("e6", "n_condition", "n_reply_fallback", "false"),
        ],
    )
    handlers = {
        "rewrite": _fake_rewrite,
        "search": _fake_search,
        "generate": _fake_generate,
    }
    executor = WorkflowExecutor(handlers)
    found = executor.run(definition, {"query": "found regulator"})
    assert found["status"] == "ok"
    assert found["output"]["status"] == "ok"
    assert found["output"]["answer"] == "پاسخ [1]"
    assert found["output"]["provider"] == "cloud"
    assert found["usage"] == {
        "provider": "cloud",
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "cost_usd": 0.0001,
    }
    statuses = {row["node_id"]: row["status"] for row in found["trace"]}
    assert statuses["n_generate"] == "ok"
    assert statuses["n_reply_answer"] == "ok"
    assert statuses["n_reply_fallback"] == "skipped"

    missing = executor.run(definition, {"query": "missing"})
    assert missing["status"] == "ok"
    assert missing["output"] == {"status": "ok", "text": "یافت نشد: 0"}
    statuses = {row["node_id"]: row["status"] for row in missing["trace"]}
    assert statuses["n_generate"] == "skipped"
    assert statuses["n_reply_answer"] == "skipped"
    assert statuses["n_reply_fallback"] == "ok"

    results_only_workflow = make_workflow(
        [input_node(), search_node(), reply_node("n_reply", {"format": "auto"})],
        [
            edge("e1", "n_input", "n_search"),
            edge("e2", "n_search", "n_reply"),
        ],
    )
    fallback = WorkflowExecutor({"search": _fake_search}).run(
        results_only_workflow, {"query": "found"}
    )
    assert fallback["status"] == "ok"
    assert fallback["output"]["status"] == "results_only"
    assert fallback["output"]["results"][0]["external_id"] == "SKU-1"


def test_executor_timeouts_and_step_limits():
    def slow(node, context):
        time.sleep(0.4)
        return {"query": "late"}

    workflow = make_workflow(
        [input_node(), rewrite_node(timeout_ms=20), reply_node()],
        [
            edge("e1", "n_input", "n_rewrite"),
            edge("e2", "n_rewrite", "n_reply"),
        ],
    )
    started = time.monotonic()
    result = WorkflowExecutor({"rewrite": slow}).run(workflow, {"query": "سلام"})
    assert time.monotonic() - started < 0.35
    assert result["status"] == "error"
    assert result["error"]["code"] == "timeout"
    assert result["error"]["node_id"] == "n_rewrite"
    trace = {row["node_id"]: row for row in result["trace"]}
    assert trace["n_rewrite"]["status"] == "error"
    assert trace["n_rewrite"]["error_code"] == "timeout"

    workflow_timeout = make_workflow(
        [input_node(), rewrite_node(timeout_ms=1000), reply_node()],
        [
            edge("e1", "n_input", "n_rewrite"),
            edge("e2", "n_rewrite", "n_reply"),
        ],
        limits={"timeout_ms": 20, "max_steps": 16, "max_results": 20},
    )
    started = time.monotonic()
    timed_out = WorkflowExecutor({"rewrite": slow}).run(
        workflow_timeout, {"query": "سلام"}
    )
    assert time.monotonic() - started < 0.35
    assert timed_out["status"] == "error"
    assert timed_out["error"]["code"] == "timeout"

    limited = make_workflow(
        [input_node(), rewrite_node(), search_node(), reply_node()],
        [
            edge("e1", "n_input", "n_rewrite"),
            edge("e2", "n_rewrite", "n_search"),
            edge("e3", "n_search", "n_reply"),
        ],
        limits={"timeout_ms": 15000, "max_steps": 2, "max_results": 20},
    )
    limited_result = WorkflowExecutor(
        {"rewrite": _fake_rewrite, "search": _fake_search}
    ).run(limited, {"query": "found"})
    assert limited_result["status"] == "error"
    assert limited_result["error"]["code"] == "limit_exceeded"
    assert limited_result["error"]["node_id"] == "n_search"


def test_executor_on_error_policies_and_missing_handlers():
    def boom(node, context):
        raise RuntimeError("boom")

    continued = make_workflow(
        [
            input_node(),
            rewrite_node(on_error="continue"),
            reply_node(
                "n_reply",
                {"format": "text", "text": "q={{ steps.n_rewrite.output.query }}"},
            ),
        ],
        [
            edge("e1", "n_input", "n_rewrite"),
            edge("e2", "n_rewrite", "n_reply"),
        ],
    )
    result = WorkflowExecutor({"rewrite": boom}).run(continued, {"query": "سلام"})
    assert result["status"] == "ok"
    assert result["output"] == {"status": "ok", "text": "q=سلام"}
    trace = {row["node_id"]: row for row in result["trace"]}
    assert trace["n_rewrite"]["status"] == "error"
    assert trace["n_rewrite"]["error_code"] == "node_error"
    assert trace["n_reply"]["status"] == "ok"

    skipped = make_workflow(
        [input_node(), rewrite_node(on_error="skip"), reply_node()],
        [
            edge("e1", "n_input", "n_rewrite"),
            edge("e2", "n_rewrite", "n_reply"),
        ],
    )
    skip_result = WorkflowExecutor({"rewrite": boom}).run(skipped, {"query": "سلام"})
    assert skip_result["status"] == "error"
    assert skip_result["error"]["code"] == "no_reply"
    assert {row["node_id"]: row["status"] for row in skip_result["trace"]} == {
        "n_input": "ok",
        "n_rewrite": "error",
        "n_reply": "skipped",
    }

    unimplemented = make_workflow(
        [
            input_node(),
            {"id": "n_http", "type": "http", "config": {"url": "https://example.com"}},
            reply_node(),
        ],
        [edge("e1", "n_input", "n_http"), edge("e2", "n_http", "n_reply")],
    )
    result = WorkflowExecutor({"http": None}).run(unimplemented, {"query": "سلام"})
    assert result["status"] == "error"
    assert result["error"]["code"] == "not_implemented"
    assert result["error"]["node_id"] == "n_http"

    invalid_trigger = make_workflow(
        [input_node(), reply_node()], [edge("e1", "n_input", "n_reply")]
    )
    result = execute_workflow(invalid_trigger, {"query": "   "})
    assert result["status"] == "error"
    assert result["error"]["code"] == "invalid_input"
    assert result["error"]["node_id"] == "n_input"

    invalid_definition = execute_workflow({"schema_version": "0"}, {"query": "x"})
    assert invalid_definition["status"] == "error"
    assert invalid_definition["error"]["code"] == "validation_error"
    assert invalid_definition["trace"] == []
    assert "input" in DEFAULT_HANDLERS


def test_reply_formats_json_answer_and_errors():
    json_workflow = make_workflow(
        [input_node(), reply_node("n_reply", {"format": "json"})],
        [edge("e1", "n_input", "n_reply")],
    )
    result = execute_workflow(json_workflow, {"query": "سلام"})
    assert result["output"] == {
        "query": "سلام",
        "filters": {},
        "conversation_id": None,
        "variables": {},
    }
    answer_workflow = make_workflow(
        [input_node(), search_node(), reply_node("n_reply", {"format": "answer"})],
        [edge("e1", "n_input", "n_search"), edge("e2", "n_search", "n_reply")],
    )
    wrong = WorkflowExecutor({"search": _fake_search}).run(
        answer_workflow, {"query": "found"}
    )
    assert wrong["status"] == "error"
    assert wrong["error"]["code"] == "invalid_input"


@requires_db
class TestWorkflowPersistence:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture(autouse=True)
    def cleanup(self):
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute("DELETE FROM workspaces WHERE name LIKE 'workflow-test-%'")

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    def test_create_update_version_list_and_record_run(self, conn):
        workspace_id = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('workflow-test-' || gen_random_uuid()::text) RETURNING id"
        ).fetchone()[0]
        collection_id = conn.execute(
            "INSERT INTO collections (workspace_id, name)"
            " VALUES (%s, gen_random_uuid()::text) RETURNING id",
            (workspace_id,),
        ).fetchone()[0]
        definition = make_workflow(
            [
                input_node(),
                reply_node(
                    "n_reply", {"format": "text", "text": "{{ trigger.query }}"}
                ),
            ],
            [edge("e1", "n_input", "n_reply")],
        )
        definition.pop("id")
        created = create_workflow(conn, workspace_id, collection_id, definition)
        workflow_id = uuid.UUID(created["id"])
        assert created["current_version"] == 1
        assert created["definition"]["version"] == 1
        assert created["definition"]["workspace_id"] == str(workspace_id)
        assert created["definition"]["collection_id"] == str(collection_id)
        assert len(list_workflows(conn, workspace_id)) == 1
        loaded = get_workflow(conn, workflow_id, workspace_id)
        assert loaded is not None and loaded["name"] == "Test workflow"
        assert get_workflow(conn, workflow_id, uuid.uuid4()) is None

        changed = dict(created["definition"], name="Renamed workflow")
        updated = update_workflow(conn, workflow_id, workspace_id, changed)
        assert updated is not None
        assert updated["current_version"] == 2
        assert updated["name"] == "Renamed workflow"
        assert update_workflow(conn, workflow_id, uuid.uuid4(), changed) is None
        versions = conn.execute(
            "SELECT version, definition_json->>'name' FROM workflow_versions"
            " WHERE workflow_id = %s ORDER BY version",
            (workflow_id,),
        ).fetchall()
        assert versions == [(1, "Test workflow"), (2, "Renamed workflow")]

        result = execute_workflow(updated["definition"], {"query": "سلام"})
        run_id = record_workflow_run(
            conn,
            workspace_id,
            workflow_id,
            result,
            trigger={"query": "سلام"},
        )
        row = conn.execute(
            "SELECT status, workflow_version, output_json, trace_json, trigger"
            " FROM workflow_runs WHERE id = %s",
            (run_id,),
        ).fetchone()
        assert row[0] == "ok"
        assert row[1] == 2
        assert row[2] == {"status": "ok", "text": "سلام"}
        assert len(row[3]) == 2
        assert row[4] == {"query": "سلام"}

        other_collection = conn.execute(
            "INSERT INTO collections (workspace_id, name)"
            " VALUES (%s, gen_random_uuid()::text) RETURNING id",
            (workspace_id,),
        ).fetchone()[0]
        foreign_workspace = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('workflow-test-other-' || gen_random_uuid()::text) RETURNING id"
        ).fetchone()[0]
        with pytest.raises(LookupError):
            create_workflow(conn, foreign_workspace, other_collection, definition)

    def test_validation_error_before_database_write(self, conn):
        workspace_id = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('workflow-test-' || gen_random_uuid()::text) RETURNING id"
        ).fetchone()[0]
        collection_id = conn.execute(
            "INSERT INTO collections (workspace_id, name)"
            " VALUES (%s, gen_random_uuid()::text) RETURNING id",
            (workspace_id,),
        ).fetchone()[0]
        bad = make_workflow([input_node()], [], name="Bad")
        with pytest.raises(WorkflowValidationError):
            create_workflow(conn, workspace_id, collection_id, bad)
        count = conn.execute(
            "SELECT count(*) FROM workflows WHERE workspace_id = %s",
            (workspace_id,),
        ).fetchone()[0]
        assert count == 0
