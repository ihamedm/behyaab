"""Tests for demo workflow templates and per-workflow statistics (P9.7)."""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab.auth import create_user
from behyaab.db import apply_migrations, get_db
from behyaab.main import create_app
from behyaab.workflow_templates import (
    PARTS_FALLBACK_PHONE,
    build_template_definition,
    list_workflow_templates,
)
from behyaab.workflows import (
    WorkflowExecutor,
    _extract_results_input,
    collect_validation_issues,
    create_workflow,
    get_workflow,
    get_workflow_statistics,
    update_workflow,
)

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


def valid_definition(
    workspace_id: uuid.UUID,
    collection_id: uuid.UUID,
    *,
    name: str = "Stats flow",
) -> dict:
    return {
        "schema_version": "1.0",
        "workspace_id": str(workspace_id),
        "collection_id": str(collection_id),
        "name": name,
        "description": "",
        "enabled": True,
        "version": 1,
        "entry": "n_input",
        "limits": {"timeout_ms": 15000, "max_steps": 16, "max_results": 20},
        "nodes": [
            {"id": "n_input", "type": "input", "label": "Input", "config": {}},
            {
                "id": "n_reply",
                "type": "reply",
                "label": "Reply",
                "config": {"format": "text", "text": "{{ trigger.query }}"},
            },
        ],
        "edges": [
            {
                "id": "e1",
                "source": "n_input",
                "source_port": "out",
                "target": "n_reply",
                "target_port": "in",
            }
        ],
        "ui": {"positions": {}, "zoom": 1},
        "metadata": {},
    }


def test_demo_templates_validate_and_branch():
    templates = list_workflow_templates("en")
    assert [item["id"] for item in templates] == [
        "parts-fallback",
        "directory-recommendation",
    ]
    assert (
        templates[0]["description"] != list_workflow_templates("fa")[0]["description"]
    )

    workspace_id = uuid.uuid4()
    collection_id = uuid.uuid4()
    for item in templates:
        definition = build_template_definition(item["id"], workspace_id, collection_id)
        assert definition["metadata"]["template"] == item["id"]
        assert definition["workspace_id"] == str(workspace_id)
        assert definition["collection_id"] == str(collection_id)
        assert (
            collect_validation_issues(
                definition,
                expected_workspace_id=workspace_id,
                expected_collection_id=collection_id,
            )
            == []
        )
        assert definition["ui"]["positions"]

    parts = build_template_definition(
        "parts-fallback", workspace_id, collection_id, name="Custom parts"
    )
    assert parts["name"] == "Custom parts"
    assert parts["description"].startswith("Search the parts collection")
    nodes = {node["id"]: node for node in parts["nodes"]}
    assert nodes["n_reply_fallback"]["config"]["text"].endswith(
        f'{{{{ vars.fallback_phone ?? "{PARTS_FALLBACK_PHONE}" }}}}'
    )
    assert nodes["n_search"]["config"]["rewrite"] is False
    assert nodes["n_has_results"]["config"]["right"] == 0
    # Fresh copies on every call.
    mutated = build_template_definition("parts-fallback", workspace_id, collection_id)
    mutated["nodes"].clear()
    assert (
        len(
            build_template_definition("parts-fallback", workspace_id, collection_id)[
                "nodes"
            ]
        )
        == 7
    )

    directory = build_template_definition(
        "directory-recommendation", workspace_id, collection_id
    )
    directory_nodes = {node["id"]: node for node in directory["nodes"]}
    assert directory_nodes["n_generate"]["config"]["max_tokens"] == 180
    assert "[شماره]" in directory_nodes["n_generate"]["config"]["system_prompt"]
    with pytest.raises(KeyError):
        build_template_definition("missing", workspace_id, collection_id)

    def search_handler(node, context):
        if "ناموجود" in context.trigger["query"]:
            return {"results": [], "count": 0, "query": "x", "latency_ms": 1}
        return {
            "results": [
                {
                    "id": str(uuid.uuid4()),
                    "external_id": "SKU-1",
                    "fields": {"name": "رگولاتور"},
                    "score": 0.9,
                }
            ],
            "count": 1,
            "query": "x",
            "latency_ms": 1,
        }

    def generate_handler(node, context):
        items = _extract_results_input(context)
        assert [item["external_id"] for item in items] == ["SKU-1"]
        return {
            "status": "ok",
            "answer": "پاسخ استناددار [1]",
            "provider": "cloud",
            "citations": [],
            "sources": [],
        }

    handlers = {"search": search_handler, "generate": generate_handler}
    found = WorkflowExecutor(handlers).run(parts, {"query": "رگولاتور"})
    assert found["status"] == "ok"
    assert found["output"]["answer"] == "پاسخ استناددار [1]"
    statuses = {entry["node_id"]: entry["status"] for entry in found["trace"]}
    assert statuses["n_generate"] == "ok"
    assert statuses["n_reply_fallback"] == "skipped"

    empty = WorkflowExecutor(handlers).run(parts, {"query": "ناموجود"})
    assert empty["status"] == "ok"
    assert PARTS_FALLBACK_PHONE in empty["output"]["text"]
    statuses = {entry["node_id"]: entry["status"] for entry in empty["trace"]}
    assert statuses["n_generate"] == "skipped"
    assert statuses["n_reply_fallback"] == "ok"

    custom_phone = WorkflowExecutor(handlers).run(
        parts,
        {"query": "ناموجود", "variables": {"fallback_phone": "021-11111111"}},
    )
    assert "021-11111111" in custom_phone["output"]["text"]

    directory_empty = WorkflowExecutor(handlers).run(directory, {"query": "ناموجود"})
    assert directory_empty["status"] == "ok"
    assert "کسب‌وکاری" in directory_empty["output"]["text"]


@requires_db
class TestWorkflowTemplatesAndStatistics:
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
                "DELETE FROM workspaces WHERE name LIKE 'workflow-templates-test-%'"
            )

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    @pytest.fixture()
    def client(self):
        app = create_app()

        def override_get_db():
            with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
                yield connection

        app.dependency_overrides[get_db] = override_get_db
        with TestClient(app) as test_client:
            yield test_client

    def make_workspace(self, conn, suffix: str = "a"):
        name = f"workflow-templates-test-{suffix}-{uuid.uuid4()}"
        workspace_id = conn.execute(
            "INSERT INTO workspaces (name) VALUES (%s) RETURNING id", (name,)
        ).fetchone()[0]
        return workspace_id

    def make_collection(self, conn, workspace_id, name: str = "Parts"):
        return conn.execute(
            "INSERT INTO collections (workspace_id, name) VALUES (%s, %s) RETURNING id",
            (workspace_id, name),
        ).fetchone()[0]

    def login(self, client, email: str, password: str = "secret-pass-123"):
        client.post("/logout", follow_redirects=False)
        response = client.post(
            "/login",
            data={"email": email, "password": password},
            follow_redirects=False,
        )
        assert response.status_code == 303

    def test_templates_listing_copy_permissions_and_isolation(self, client, conn):
        workspace_id = self.make_workspace(conn)
        other_workspace_id = self.make_workspace(conn, "other")
        collection_id = self.make_collection(conn, workspace_id)
        foreign_collection_id = self.make_collection(conn, other_workspace_id)
        owner = create_user(
            conn,
            workspace_id,
            "owner@workflow-templates.example",
            "secret-pass-123",
            role="owner",
        )
        viewer = create_user(
            conn,
            workspace_id,
            "viewer@workflow-templates.example",
            "secret-pass-123",
            role="viewer",
        )
        other_owner = create_user(
            conn,
            other_workspace_id,
            "other@workflow-templates.example",
            "secret-pass-123",
            role="owner",
        )

        anonymous = client.post(
            "/dashboard/workflows/templates/parts-fallback",
            data={"collection_id": str(collection_id)},
            follow_redirects=False,
        )
        assert anonymous.status_code == 303
        assert anonymous.headers["location"].startswith("/login")

        self.login(client, viewer.email)
        viewer_listing = client.get("/dashboard/workflows?lang=en")
        assert viewer_listing.status_code == 200
        assert "Templates" not in viewer_listing.text
        assert "Use template" not in viewer_listing.text
        assert (
            client.post(
                "/dashboard/workflows/templates/parts-fallback?lang=en",
                data={"collection_id": str(collection_id)},
            ).status_code
            == 403
        )

        self.login(client, owner.email)
        listing = client.get("/dashboard/workflows?lang=en")
        assert listing.status_code == 200
        html = listing.text
        assert "Templates" in html
        assert "Parts fallback" in html
        assert "Directory recommendation" in html
        assert "/dashboard/workflows/templates/parts-fallback" in html
        assert "/dashboard/workflows/templates/directory-recommendation" in html
        assert "Use template" in html
        persian = client.get("/dashboard/workflows?lang=fa")
        assert "قالب‌های آماده" in persian.text
        assert "استفاده از قالب" in persian.text

        unknown = client.post(
            "/dashboard/workflows/templates/unknown?lang=en",
            data={"collection_id": str(collection_id)},
        )
        assert unknown.status_code == 404
        assert "Template not found" in unknown.text
        invalid = client.post(
            "/dashboard/workflows/templates/parts-fallback?lang=en",
            data={"collection_id": "not-a-uuid"},
        )
        assert invalid.status_code == 400
        assert "invalid" in invalid.text
        foreign = client.post(
            "/dashboard/workflows/templates/parts-fallback?lang=en",
            data={"collection_id": str(foreign_collection_id)},
        )
        assert foreign.status_code == 400
        assert "not found in this workspace" in foreign.text

        created = client.post(
            "/dashboard/workflows/templates/parts-fallback?lang=en",
            data={"collection_id": str(collection_id)},
            follow_redirects=False,
        )
        assert created.status_code == 303
        location = created.headers["location"]
        workflow_id = uuid.UUID(location.rsplit("/", 1)[1])
        stored = get_workflow(conn, workflow_id, workspace_id)
        assert stored is not None
        assert stored["name"] == "Parts fallback"
        assert stored["current_version"] == 1
        assert stored["definition"]["metadata"]["template"] == "parts-fallback"
        assert stored["definition"]["workspace_id"] == str(workspace_id)
        assert stored["definition"]["collection_id"] == str(collection_id)
        editor = client.get(f"{location}?lang=en")
        assert editor.status_code == 200
        assert "Parts fallback" in editor.text

        duplicate = client.post(
            "/dashboard/workflows/templates/parts-fallback?lang=en",
            data={"collection_id": str(collection_id)},
        )
        assert duplicate.status_code == 400
        assert "already exists" in duplicate.text

        custom = client.post(
            "/dashboard/workflows/templates/directory-recommendation?lang=en",
            data={
                "collection_id": str(collection_id),
                "name": "Directory demo",
            },
            follow_redirects=False,
        )
        assert custom.status_code == 303
        directory_id = uuid.UUID(custom.headers["location"].rsplit("/", 1)[1])
        directory_stored = get_workflow(conn, directory_id, workspace_id)
        assert directory_stored is not None
        assert directory_stored["name"] == "Directory demo"
        assert (
            directory_stored["definition"]["metadata"]["template"]
            == "directory-recommendation"
        )
        assert directory_stored["definition"]["description"].startswith(
            "Search the city directory"
        )
        escaped = client.post(
            "/dashboard/workflows/templates/parts-fallback?lang=en",
            data={
                "collection_id": str(collection_id),
                "name": '<script>alert("x")</script>',
            },
            follow_redirects=False,
        )
        assert escaped.status_code == 303
        escaped_page = client.get(f"{escaped.headers['location']}?lang=en")
        assert '<script>alert("x")</script>' not in escaped_page.text
        assert "\\u003cscript\\u003e" in escaped_page.text

        self.login(client, other_owner.email)
        assert client.get(f"{location}?lang=en").status_code == 404
        cross = client.post(
            "/dashboard/workflows/templates/directory-recommendation?lang=en",
            data={"collection_id": str(collection_id), "name": "Cross"},
        )
        assert cross.status_code == 400
        assert "not found in this workspace" in cross.text

    def test_per_workflow_statistics_and_versions_page(self, client, conn):
        workspace_id = self.make_workspace(conn)
        other_workspace_id = self.make_workspace(conn, "other")
        collection_id = self.make_collection(conn, workspace_id)
        other_collection_id = self.make_collection(conn, other_workspace_id)
        owner = create_user(
            conn,
            workspace_id,
            "stats@workflow-templates.example",
            "secret-pass-123",
            role="owner",
        )
        viewer = create_user(
            conn,
            workspace_id,
            "stats-viewer@workflow-templates.example",
            "secret-pass-123",
            role="viewer",
        )
        definition = valid_definition(workspace_id, collection_id)
        definition.pop("workspace_id")
        definition.pop("collection_id")
        created = create_workflow(
            conn, workspace_id, collection_id, definition, created_by=owner.id
        )
        workflow_id = uuid.UUID(created["id"])
        second = valid_definition(workspace_id, collection_id, name="Second flow")
        second.pop("workspace_id")
        second.pop("collection_id")
        update_workflow(conn, workflow_id, workspace_id, second, created_by=owner.id)

        other_workflow = valid_definition(
            workspace_id, collection_id, name="Other flow"
        )
        other_workflow.pop("workspace_id")
        other_workflow.pop("collection_id")
        other_id = create_workflow(conn, workspace_id, collection_id, other_workflow)[
            "id"
        ]
        foreign_definition = valid_definition(other_workspace_id, other_collection_id)
        foreign_definition.pop("workspace_id")
        foreign_definition.pop("collection_id")
        foreign_id = create_workflow(
            conn, other_workspace_id, other_collection_id, foreign_definition
        )["id"]

        def insert_run(
            wid: uuid.UUID,
            ws: uuid.UUID,
            *,
            version: int,
            status: str,
            elapsed_ms: float,
            age_days: float,
        ) -> uuid.UUID:
            row = conn.execute(
                "INSERT INTO workflow_runs"
                " (workspace_id, workflow_id, workflow_version, status, elapsed_ms,"
                "  trace_json, created_at)"
                " VALUES (%s, %s, %s, %s, %s, '[]'::jsonb,"
                "  now() - (%s * interval '1 day')) RETURNING id",
                (ws, wid, version, status, elapsed_ms, age_days),
            ).fetchone()
            return row[0]

        insert_run(
            workflow_id,
            workspace_id,
            version=1,
            status="ok",
            elapsed_ms=100,
            age_days=2,
        )
        insert_run(
            workflow_id,
            workspace_id,
            version=1,
            status="ok",
            elapsed_ms=300,
            age_days=1,
        )
        insert_run(
            workflow_id,
            workspace_id,
            version=1,
            status="error",
            elapsed_ms=500,
            age_days=1,
        )
        insert_run(
            workflow_id,
            workspace_id,
            version=2,
            status="ok",
            elapsed_ms=200,
            age_days=0,
        )
        insert_run(
            workflow_id,
            workspace_id,
            version=1,
            status="ok",
            elapsed_ms=9000,
            age_days=40,
        )
        insert_run(
            uuid.UUID(other_id),
            workspace_id,
            version=1,
            status="error",
            elapsed_ms=10,
            age_days=0,
        )
        insert_run(
            uuid.UUID(foreign_id),
            other_workspace_id,
            version=1,
            status="ok",
            elapsed_ms=20,
            age_days=0,
        )

        stats = get_workflow_statistics(conn, workflow_id, workspace_id)
        assert stats is not None
        assert stats["window_days"] == 30
        assert stats["total_runs"] == 4
        assert stats["ok_runs"] == 3
        assert stats["error_runs"] == 1
        assert stats["success_rate"] == 75.0
        assert stats["average_ms"] == pytest.approx(275.0)
        assert stats["p95_ms"] == pytest.approx(470.0)
        assert stats["last_run_at"] is not None
        assert [(row["version"], row["total_runs"]) for row in stats["versions"]] == [
            (2, 1),
            (1, 3),
        ]
        v1 = stats["versions"][1]
        assert v1["ok_runs"] == 2 and v1["error_runs"] == 1
        assert v1["average_ms"] == pytest.approx(300.0)
        assert get_workflow_statistics(conn, workflow_id, other_workspace_id) is None
        with pytest.raises(ValueError):
            get_workflow_statistics(conn, workflow_id, workspace_id, days=0)

        self.login(client, viewer.email)
        page = client.get(f"/dashboard/workflows/{workflow_id}/versions?lang=en")
        assert page.status_code == 200
        html = page.text
        assert "Workflow statistics" in html
        assert "Runs" in html and "Success rate" in html
        assert "75.0%" in html
        assert "275.0" in html and "470.0" in html
        assert "Successful / failed" in html
        assert "Average (ms)" in html
        persian = client.get(f"/dashboard/workflows/{workflow_id}/versions?lang=fa")
        assert "آمار گردش‌کار" in persian.text
        assert "۷۵.۰٪" in persian.text
        assert "۲۷۵.۰" in persian.text

        empty_definition = valid_definition(
            workspace_id, collection_id, name="No runs yet"
        )
        empty_definition.pop("workspace_id")
        empty_definition.pop("collection_id")
        empty_id = create_workflow(conn, workspace_id, collection_id, empty_definition)[
            "id"
        ]
        empty_page = client.get(f"/dashboard/workflows/{empty_id}/versions?lang=en")
        assert empty_page.status_code == 200
        assert "No runs recorded in the last 30 days." in empty_page.text
