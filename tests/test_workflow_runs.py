"""Tests for workflow test runs, traces, versioning and public runtime (P9.6)."""

from __future__ import annotations

import json
import os
import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab.api_keys import create_api_key
from behyaab.auth import create_user
from behyaab.db import apply_migrations, get_db
from behyaab.events import purge_expired_workflow_runs
from behyaab.main import create_app
from behyaab.workflow_runtime import workflow_slug
from behyaab.workflows import (
    create_workflow,
    get_workflow,
    save_workflow_draft,
)

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


def valid_definition(
    workspace_id: uuid.UUID,
    collection_id: uuid.UUID,
    *,
    name: str = "Parts workflow",
    with_condition: bool = False,
    template: str | None = None,
) -> dict:
    if with_condition:
        nodes = [
            {"id": "n_input", "type": "input", "label": "Input", "config": {}},
            {
                "id": "n_condition",
                "type": "condition",
                "label": "Has query",
                "config": {
                    "left": "{{ trigger.query }}",
                    "op": "not_empty",
                },
            },
            {
                "id": "n_reply_true",
                "type": "reply",
                "label": "True reply",
                "config": {"format": "text", "text": "{{ trigger.query }}"},
            },
            {
                "id": "n_reply_false",
                "type": "reply",
                "label": "False reply",
                "config": {"format": "text", "text": "fallback"},
            },
        ]
        edges = [
            {
                "id": "e1",
                "source": "n_input",
                "source_port": "out",
                "target": "n_condition",
            },
            {
                "id": "e2",
                "source": "n_condition",
                "source_port": "true",
                "target": "n_reply_true",
            },
            {
                "id": "e3",
                "source": "n_condition",
                "source_port": "false",
                "target": "n_reply_false",
            },
        ]
    else:
        nodes = [
            {"id": "n_input", "type": "input", "label": "Input", "config": {}},
            {
                "id": "n_reply",
                "type": "reply",
                "label": "Reply",
                "config": {"format": "text", "text": "{{ trigger.query }}"},
            },
        ]
        edges = [
            {
                "id": "e1",
                "source": "n_input",
                "source_port": "out",
                "target": "n_reply",
            }
        ]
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
        "nodes": nodes,
        "edges": edges,
        "ui": {"positions": {}, "zoom": 1},
        "metadata": {"template": template},
    }


def read_editor_data(html: str) -> dict:
    marker = '<script type="application/json" id="workflow-editor-data">'
    start = html.index(marker) + len(marker)
    end = html.index("</script>", start)
    return json.loads(html[start:end])


def test_workflow_slug_and_trace_output_metadata():
    assert workflow_slug("Parts fallback") == "parts-fallback"
    assert workflow_slug("  Parts  2  ") == "parts-2"
    assert workflow_slug("رگولاتور") == ""

    definition = valid_definition(
        uuid.UUID("11111111-1111-1111-1111-111111111111"),
        uuid.UUID("22222222-2222-2222-2222-222222222222"),
        with_condition=True,
    )
    from behyaab.workflows import execute_workflow

    result = execute_workflow(definition, {"query": "سلام"})
    assert result["status"] == "ok"
    trace = {entry["node_id"]: entry for entry in result["trace"]}
    assert trace["n_input"]["status"] == "ok"
    assert trace["n_input"]["output_bytes"] > 0
    assert trace["n_input"]["output_summary"].startswith("object(")
    assert trace["n_reply_false"]["status"] == "skipped"
    assert trace["n_reply_false"]["output_bytes"] == 0


@requires_db
class TestWorkflowRuns:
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
                "DELETE FROM workspaces WHERE name LIKE 'workflow-runs-test-%'"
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
        name = f"workflow-runs-test-{suffix}-{uuid.uuid4()}"
        workspace_id = conn.execute(
            "INSERT INTO workspaces (name) VALUES (%s) RETURNING id", (name,)
        ).fetchone()[0]
        return workspace_id, name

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

    def test_test_run_permissions_trace_records_and_events(self, client, conn):
        workspace_id, _ = self.make_workspace(conn)
        other_workspace_id, _ = self.make_workspace(conn, "other")
        collection_id = self.make_collection(conn, workspace_id)
        owner = create_user(
            conn,
            workspace_id,
            "owner@workflow-runs.example",
            "secret-pass-123",
            role="owner",
        )
        viewer = create_user(
            conn,
            workspace_id,
            "viewer@workflow-runs.example",
            "secret-pass-123",
            role="viewer",
        )
        other_owner = create_user(
            conn,
            other_workspace_id,
            "other@workflow-runs.example",
            "secret-pass-123",
            role="owner",
        )
        definition = valid_definition(
            workspace_id,
            collection_id,
            with_condition=True,
            template="parts-fallback",
        )
        definition.pop("workspace_id")
        definition.pop("collection_id")
        created = create_workflow(
            conn, workspace_id, collection_id, definition, created_by=owner.id
        )
        workflow_id = created["id"]

        assert (
            client.post(
                f"/dashboard/workflows/{workflow_id}/test-run",
                json={"query": "hello"},
            ).status_code
            == 401
        )
        self.login(client, viewer.email)
        viewer_run = client.post(
            f"/dashboard/workflows/{workflow_id}/test-run?lang=en",
            json={"query": "hello"},
        )
        assert viewer_run.status_code == 403
        assert "management permission" in viewer_run.json()["detail"]
        assert (
            client.get(
                f"/dashboard/workflows/{workflow_id}/versions?lang=en"
            ).status_code
            == 200
        )

        self.login(client, owner.email)
        editor = client.get(f"/dashboard/workflows/{workflow_id}?lang=en")
        data = read_editor_data(editor.text)
        assert data["versionsUrl"] == f"/dashboard/workflows/{workflow_id}/versions"
        assert data["endpoints"]["testRun"].endswith("/test-run")

        query = "رگولاتور تست ۱۲۳"
        ran = client.post(
            f"/dashboard/workflows/{workflow_id}/test-run?lang=en",
            json={"definition": definition, "trigger": {"query": query}},
        )
        assert ran.status_code == 200
        body = ran.json()
        assert body["status"] == "ok"
        assert body["workflow_id"] == workflow_id
        assert body["workflow_version"] == 1
        assert body["output"] == {"status": "ok", "text": query}
        statuses = {entry["node_id"]: entry["status"] for entry in body["trace"]}
        assert statuses == {
            "n_input": "ok",
            "n_condition": "ok",
            "n_reply_true": "ok",
            "n_reply_false": "skipped",
        }
        trace = {entry["node_id"]: entry for entry in body["trace"]}
        assert trace["n_input"]["output_bytes"] > 0
        assert "query" in trace["n_input"]["output_summary"]

        run_row = conn.execute(
            "SELECT workflow_version, status, trigger, output_json, trace_json"
            " FROM workflow_runs WHERE workflow_id = %s AND workspace_id = %s",
            (workflow_id, workspace_id),
        ).fetchone()
        assert run_row is not None
        assert run_row[0] == 1 and run_row[1] == "ok"
        assert run_row[2] == {"query": query}
        assert run_row[3] == {"status": "ok", "text": query}
        assert len(run_row[4]) == 4
        assert run_row[4][0]["output_bytes"] > 0

        event = conn.execute(
            "SELECT collection_id, payload FROM events"
            " WHERE workspace_id = %s AND event_type = 'workflow_run'",
            (workspace_id,),
        ).fetchone()
        assert event is not None
        assert event[0] == collection_id
        payload = event[1]
        assert payload["status"] == "ok"
        assert payload["node_count"] == 4
        assert payload["template"] == "parts-fallback"
        assert isinstance(payload["duration_ms"], (int, float))
        assert query not in json.dumps(payload, ensure_ascii=False)

        # Saved draft is used when no definition is submitted.
        draft = valid_definition(workspace_id, collection_id, name="Draft run")
        draft["nodes"][1]["config"]["text"] = "draft: {{ trigger.query }}"
        draft.pop("workspace_id")
        draft.pop("collection_id")
        saved = save_workflow_draft(conn, uuid.UUID(workflow_id), workspace_id, draft)
        assert saved is not None
        draft_run = client.post(
            f"/dashboard/workflows/{workflow_id}/test-run?lang=en",
            json={"query": "from draft"},
        )
        assert draft_run.status_code == 200
        assert draft_run.json()["output"]["text"] == "draft: from draft"

        # Invalid definitions are rejected before execution and leave no run/event.
        invalid = valid_definition(workspace_id, collection_id)
        invalid["nodes"] = [invalid["nodes"][0]]
        invalid["edges"] = []
        before_runs = conn.execute(
            "SELECT count(*) FROM workflow_runs WHERE workspace_id = %s",
            (workspace_id,),
        ).fetchone()[0]
        before_events = conn.execute(
            "SELECT count(*) FROM events WHERE workspace_id = %s",
            (workspace_id,),
        ).fetchone()[0]
        rejected = client.post(
            f"/dashboard/workflows/{workflow_id}/test-run?lang=en",
            json={"definition": invalid, "trigger": {"query": "x"}},
        )
        assert rejected.status_code == 400
        assert rejected.json()["ran"] is False
        codes = {issue["code"] for issue in rejected.json()["issues"]}
        assert "reply_count" in codes
        assert all(issue["message"] for issue in rejected.json()["issues"])
        persian = client.post(
            f"/dashboard/workflows/{workflow_id}/test-run?lang=fa",
            json={"definition": invalid, "trigger": {"query": "x"}},
        )
        assert persian.status_code == 400
        reply_issue = next(
            issue
            for issue in persian.json()["issues"]
            if issue["code"] == "reply_count"
        )
        assert "پاسخ" in reply_issue["message"]
        assert (
            conn.execute(
                "SELECT count(*) FROM workflow_runs WHERE workspace_id = %s",
                (workspace_id,),
            ).fetchone()[0]
            == before_runs
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM events WHERE workspace_id = %s",
                (workspace_id,),
            ).fetchone()[0]
            == before_events
        )

        assert (
            client.post(
                f"/dashboard/workflows/{workflow_id}/test-run?lang=en",
                json={"definition": definition, "trigger": {"query": "  "}},
            ).status_code
            == 400
        )
        assert (
            client.post(
                f"/dashboard/workflows/{workflow_id}/test-run",
                content=b"{broken",
                headers={"Content-Type": "application/json"},
            ).status_code
            == 400
        )

        self.login(client, other_owner.email)
        foreign = client.post(
            f"/dashboard/workflows/{workflow_id}/test-run",
            json={"query": "hello"},
        )
        assert foreign.status_code == 404

    def test_version_history_restore_and_escaping(self, client, conn):
        workspace_id, _ = self.make_workspace(conn)
        other_workspace_id, _ = self.make_workspace(conn, "other")
        collection_id = self.make_collection(conn, workspace_id)
        owner = create_user(
            conn,
            workspace_id,
            "versions@workflow-runs.example",
            "secret-pass-123",
            role="owner",
        )
        viewer = create_user(
            conn,
            workspace_id,
            "versions-viewer@workflow-runs.example",
            "secret-pass-123",
            role="viewer",
        )
        other_owner = create_user(
            conn,
            other_workspace_id,
            "versions-other@workflow-runs.example",
            "secret-pass-123",
            role="owner",
        )
        definition = valid_definition(
            workspace_id, collection_id, name="<script>alert(1)</script>"
        )
        definition.pop("workspace_id")
        definition.pop("collection_id")
        created = create_workflow(
            conn, workspace_id, collection_id, definition, created_by=owner.id
        )
        workflow_id = uuid.UUID(created["id"])

        self.login(client, owner.email)
        second = valid_definition(workspace_id, collection_id, name="Parts workflow v2")
        published = client.post(
            f"/dashboard/workflows/{workflow_id}/publish?lang=en",
            json={"definition": second},
        )
        assert published.status_code == 200
        assert published.json()["version"] == 2

        # A stored run output is escaped on the versions page.
        run = client.post(
            f"/dashboard/workflows/{workflow_id}/test-run?lang=en",
            json={
                "definition": second,
                "trigger": {"query": "<script>alert(2)</script>"},
            },
        )
        assert run.status_code == 200

        page = client.get(f"/dashboard/workflows/{workflow_id}/versions?lang=en")
        assert page.status_code == 200
        html = page.text
        assert "Version history" in html
        assert "v1" in html and "v2" in html
        assert "Recent runs" in html
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
        assert "<script>alert(2)</script>" not in html
        assert "&lt;script&gt;alert(2)&lt;/script&gt;" in html
        assert f"/dashboard/workflows/{workflow_id}/versions/1/restore" in html
        assert "Restore version 1" in html

        detail = client.get(
            f"/dashboard/workflows/{workflow_id}/versions?lang=en&version=1"
        )
        assert detail.status_code == 200
        assert "Version details" in detail.text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in detail.text
        missing = client.get(
            f"/dashboard/workflows/{workflow_id}/versions?lang=en&version=99"
        )
        assert missing.status_code == 404
        assert "Version not found" in missing.text

        draft = valid_definition(workspace_id, collection_id, name="Pending draft")
        draft.pop("workspace_id")
        draft.pop("collection_id")
        save_workflow_draft(conn, workflow_id, workspace_id, draft)
        restored = client.post(
            f"/dashboard/workflows/{workflow_id}/versions/1/restore?lang=en",
            follow_redirects=False,
        )
        assert restored.status_code == 303
        assert restored.headers["location"] == (
            f"/dashboard/workflows/{workflow_id}/versions?restored=3&from=1"
        )
        stored = get_workflow(conn, workflow_id, workspace_id)
        assert stored["current_version"] == 3
        assert stored["name"] == "<script>alert(1)</script>"
        assert (
            conn.execute(
                "SELECT draft_json FROM workflows WHERE id = %s", (workflow_id,)
            ).fetchone()[0]
            is None
        )
        versions = conn.execute(
            "SELECT version FROM workflow_versions WHERE workflow_id = %s"
            " ORDER BY version",
            (workflow_id,),
        ).fetchall()
        assert versions == [(1,), (2,), (3,)]
        notice = client.get(
            f"/dashboard/workflows/{workflow_id}/versions?lang=en&restored=3&from=1"
        )
        assert "Version 3 was created from version 1." in notice.text
        assert (
            f"/dashboard/workflows/{workflow_id}/versions/3/restore" not in notice.text
        )

        self.login(client, viewer.email)
        viewer_page = client.get(f"/dashboard/workflows/{workflow_id}/versions?lang=en")
        assert viewer_page.status_code == 200
        assert "/restore" not in viewer_page.text
        viewer_restore = client.post(
            f"/dashboard/workflows/{workflow_id}/versions/1/restore?lang=en"
        )
        assert viewer_restore.status_code == 403

        client.post("/logout", follow_redirects=False)
        anonymous = client.post(
            f"/dashboard/workflows/{workflow_id}/versions/1/restore?lang=en",
            follow_redirects=False,
        )
        assert anonymous.status_code == 303
        anonymous_page = client.get(
            f"/dashboard/workflows/{workflow_id}/versions?lang=en",
            follow_redirects=False,
        )
        assert anonymous_page.status_code == 303

        self.login(client, other_owner.email)
        assert (
            client.get(
                f"/dashboard/workflows/{workflow_id}/versions?lang=en"
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/dashboard/workflows/{workflow_id}/versions/1/restore?lang=en"
            ).status_code
            == 404
        )

    def test_public_runtime_endpoint_scopes_and_slug(self, client, conn):
        workspace_id, _ = self.make_workspace(conn)
        other_workspace_id, _ = self.make_workspace(conn, "other")
        collection_id = self.make_collection(conn, workspace_id)
        other_collection_id = self.make_collection(conn, workspace_id, "Other parts")
        foreign_collection_id = self.make_collection(conn, other_workspace_id)
        _, search_token = create_api_key(conn, workspace_id, "run-search", ["search"])
        _, write_token = create_api_key(conn, workspace_id, "run-write", ["write"])
        _, other_token = create_api_key(
            conn, other_workspace_id, "run-other", ["search"]
        )
        definition = valid_definition(
            workspace_id, collection_id, name="Parts fallback", template="parts"
        )
        definition.pop("workspace_id")
        definition.pop("collection_id")
        created = create_workflow(conn, workspace_id, collection_id, definition)
        workflow_id = created["id"]

        disabled = valid_definition(workspace_id, collection_id, name="Disabled flow")
        disabled["enabled"] = False
        disabled.pop("workspace_id")
        disabled.pop("collection_id")
        create_workflow(conn, workspace_id, collection_id, disabled)

        url = f"/collections/{collection_id}/workflows/parts-fallback/run"
        response = client.post(
            url,
            headers={"X-API-Key": search_token},
            json={"query": "hello", "variables": {"city": "Qom"}},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert body["output"] == {"status": "ok", "text": "hello"}
        assert body["workflow_id"] == workflow_id
        assert body["workflow_version"] == 1
        assert len(body["trace"]) == 2
        assert all(entry["status"] == "ok" for entry in body["trace"])

        by_id = client.post(
            f"/collections/{collection_id}/workflows/{workflow_id}/run",
            headers={"X-API-Key": search_token},
            json={"query": "by id"},
        )
        assert by_id.status_code == 200
        assert by_id.json()["output"]["text"] == "by id"

        run_row = conn.execute(
            "SELECT trigger, status FROM workflow_runs WHERE workflow_id = %s"
            " ORDER BY created_at LIMIT 1",
            (workflow_id,),
        ).fetchone()
        assert run_row[0]["query"] == "hello"
        assert run_row[0]["variables"] == {"city": "Qom"}
        assert run_row[1] == "ok"
        event = conn.execute(
            "SELECT payload FROM events WHERE workspace_id = %s"
            " AND event_type = 'workflow_run' ORDER BY created_at LIMIT 1",
            (workspace_id,),
        ).fetchone()
        assert event[0]["template"] == "parts"
        assert event[0]["node_count"] == 2
        assert "hello" not in json.dumps(event[0], ensure_ascii=False)

        assert client.post(url, json={"query": "hello"}).status_code == 401
        assert (
            client.post(
                url,
                headers={"X-API-Key": write_token},
                json={"query": "hello"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                url,
                headers={"X-API-Key": other_token},
                json={"query": "hello"},
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/collections/{foreign_collection_id}/workflows/parts-fallback/run",
                headers={"X-API-Key": search_token},
                json={"query": "hello"},
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/collections/{other_collection_id}/workflows/parts-fallback/run",
                headers={"X-API-Key": search_token},
                json={"query": "hello"},
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/collections/{collection_id}/workflows/missing/run",
                headers={"X-API-Key": search_token},
                json={"query": "hello"},
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/collections/{collection_id}/workflows/disabled-flow/run",
                headers={"X-API-Key": search_token},
                json={"query": "hello"},
            ).status_code
            == 409
        )
        assert (
            client.post(
                url, headers={"X-API-Key": search_token}, json={"query": "   "}
            ).status_code
            == 422
        )
        assert (
            client.post(
                url,
                headers={"X-API-Key": search_token},
                json={"query": "x" * 2001},
            ).status_code
            == 422
        )

    def test_retention_purges_workflow_runs(self, conn):
        workspace_id, _ = self.make_workspace(conn)
        other_workspace_id, _ = self.make_workspace(conn, "other")
        collection_id = self.make_collection(conn, workspace_id)
        definition = valid_definition(workspace_id, collection_id)
        definition.pop("workspace_id")
        definition.pop("collection_id")
        workflow_id = create_workflow(conn, workspace_id, collection_id, definition)[
            "id"
        ]

        def insert_run(wid, ws, age_days: int) -> uuid.UUID:
            row = conn.execute(
                "INSERT INTO workflow_runs"
                " (workspace_id, workflow_id, workflow_version, status,"
                "  trace_json, created_at)"
                " VALUES (%s, %s, 1, 'ok', '[]'::jsonb,"
                " now() - (%s * interval '1 day')) RETURNING id",
                (ws, wid, age_days),
            ).fetchone()
            return row[0]

        conn.execute(
            "UPDATE workspaces SET event_retention_days = 30 WHERE id = %s",
            (workspace_id,),
        )
        old_run = insert_run(workflow_id, workspace_id, 31)
        recent_run = insert_run(workflow_id, workspace_id, 2)
        other_collection_id = self.make_collection(conn, other_workspace_id)
        other_definition = valid_definition(
            other_workspace_id, other_collection_id, name="Other"
        )
        other_definition.pop("workspace_id")
        other_definition.pop("collection_id")
        other_workflow_id = create_workflow(
            conn, other_workspace_id, other_collection_id, other_definition
        )["id"]
        other_old_run = insert_run(other_workflow_id, other_workspace_id, 90)

        assert purge_expired_workflow_runs(conn, workspace_id) == 1
        remaining = conn.execute(
            "SELECT id FROM workflow_runs WHERE workspace_id = %s",
            (workspace_id,),
        ).fetchall()
        assert remaining == [(recent_run,)]
        assert conn.execute(
            "SELECT id FROM workflow_runs WHERE workspace_id = %s",
            (other_workspace_id,),
        ).fetchall() == [(other_old_run,)]
        assert old_run != recent_run
