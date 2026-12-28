"""Tests for the workflow editor, validation API, drafts and publish (P9.5)."""

from __future__ import annotations

import copy
import json
import os
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab.auth import DEFAULT_ROLES, create_user
from behyaab.db import apply_migrations, get_db
from behyaab.main import create_app
from behyaab.workflow_editor import (
    localize_issues,
    render_workflow_editor_page,
    render_workflows_list,
    validate_for_workspace,
)
from behyaab.workflows import (
    WorkflowIssue,
    collect_validation_issues,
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
    name: str = "Store search",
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
                "config": {"format": "auto"},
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
        "ui": {
            "positions": {
                "n_input": {"x": 10, "y": 20},
                "n_reply": {"x": 300, "y": 120},
            },
            "zoom": 1.25,
        },
        "metadata": {},
    }


def editor_data(html: str) -> dict:
    marker = '<script type="application/json" id="workflow-editor-data">'
    start = html.index(marker) + len(marker)
    end = html.index("</script>", start)
    return json.loads(html[start:end])


def test_default_roles_grant_workflow_permissions():
    for role in ("owner", "admin"):
        assert "manage_workflows" in DEFAULT_ROLES[role]
        assert "view_workflows" in DEFAULT_ROLES[role]
    assert "view_workflows" in DEFAULT_ROLES["viewer"]
    assert "manage_workflows" not in DEFAULT_ROLES["viewer"]


def test_localize_issues_and_page_rendering_escape_user_content():
    fa = localize_issues(
        [WorkflowIssue("edges", "cycle", "workflow graph contains a cycle")],
        "fa",
    )
    en = localize_issues(
        [WorkflowIssue("edges", "cycle", "workflow graph contains a cycle")],
        "en",
    )
    assert fa[0]["path"] == "edges" and fa[0]["code"] == "cycle"
    assert "حلقه" in fa[0]["message"]
    assert en[0]["message"] == "workflow graph contains a cycle"

    user = SimpleNamespace(
        workspace_name="<b>Workspace</b>",
        can=lambda permission: permission in {"view_workflows", "manage_workflows"},
    )
    workflow = {
        "id": str(uuid.uuid4()),
        "collection_id": str(uuid.uuid4()),
        "name": "<script>alert(1)</script>",
        "current_version": 2,
        "enabled": True,
        "updated_at": datetime(2026, 1, 2, 3, 4, tzinfo=UTC),
    }
    listing = render_workflows_list(
        user,
        [workflow],
        [(uuid.UUID(workflow["collection_id"]), "<i>Parts</i>")],
        lang="en",
    )
    assert "<script>alert(1)</script>" not in listing
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in listing
    assert "<i>Parts</i>" not in listing
    assert "&lt;i&gt;Parts&lt;/i&gt;" in listing

    payload = valid_definition(
        uuid.UUID("11111111-1111-1111-1111-111111111111"),
        uuid.UUID("22222222-2222-2222-2222-222222222222"),
    )
    payload["name"] = "</script><script>alert(2)</script>"
    page = render_workflow_editor_page(
        user,
        workflow,
        payload,
        has_draft=True,
        lang="fa",
    )
    assert "</script><script>alert(2)</script>" not in page
    assert "\\u003c/script\\u003e" in page
    assert "/static/workflows/editor.js" in page
    assert "/static/workflows/editor.css" in page
    data = editor_data(page)
    assert data["hasDraft"] is True
    assert data["canManage"] is True
    assert data["definition"]["ui"]["zoom"] == 1.25


def test_editor_bundle_assets_are_served():
    client = TestClient(create_app())
    js = client.get("/static/workflows/editor.js")
    css = client.get("/static/workflows/editor.css")
    assert js.status_code == 200
    assert css.status_code == 200
    assert len(js.content) > 100_000
    assert ".wf-shell" in css.text
    assert "react-flow" in css.text


@requires_db
class TestWorkflowEditor:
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
                "DELETE FROM workspaces WHERE name LIKE 'workflow-editor-test-%'"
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
        name = f"workflow-editor-test-{suffix}-{uuid.uuid4()}"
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

    def test_permissions_create_and_workspace_isolation(self, client, conn):
        workspace_id, _ = self.make_workspace(conn)
        other_workspace_id, _ = self.make_workspace(conn, "other")
        collection_id = self.make_collection(conn, workspace_id)
        other_collection_id = self.make_collection(conn, other_workspace_id)
        owner = create_user(
            conn,
            workspace_id,
            "owner@workflow-editor.example",
            "secret-pass-123",
            role="owner",
        )
        admin = create_user(
            conn,
            workspace_id,
            "admin@workflow-editor.example",
            "secret-pass-123",
            role="admin",
        )
        viewer = create_user(
            conn,
            workspace_id,
            "viewer@workflow-editor.example",
            "secret-pass-123",
            role="viewer",
        )
        other_owner = create_user(
            conn,
            other_workspace_id,
            "other@workflow-editor.example",
            "secret-pass-123",
            role="owner",
        )
        assert owner.can("manage_workflows") is True
        assert admin.can("manage_workflows") is True
        assert viewer.can("view_workflows") is True
        assert viewer.can("manage_workflows") is False
        assert other_owner.can("manage_workflows") is True

        anonymous = client.get("/dashboard/workflows", follow_redirects=False)
        assert anonymous.status_code == 303
        assert client.post("/dashboard/workflows/validate", json={}).status_code == 401

        self.login(client, viewer.email)
        dashboard = client.get("/dashboard?lang=en")
        assert 'href="/dashboard/workflows"' in dashboard.text
        listing = client.get("/dashboard/workflows?lang=en")
        assert listing.status_code == 200
        assert "Workflows" in listing.text
        assert "New workflow" not in listing.text
        assert client.get(f"/dashboard/workflows/{uuid.uuid4()}").status_code == 404
        assert (
            client.post(
                "/dashboard/workflows",
                data={"name": "Nope", "collection_id": str(collection_id)},
            ).status_code
            == 403
        )
        validate = client.post(
            "/dashboard/workflows/validate",
            json={"definition": valid_definition(workspace_id, collection_id)},
        )
        assert validate.status_code == 200
        assert validate.json() == {"valid": True, "issues": []}

        self.login(client, admin.email)
        create = client.post(
            "/dashboard/workflows?lang=en",
            data={"name": "Store search", "collection_id": str(collection_id)},
            follow_redirects=False,
        )
        assert create.status_code == 303
        location = create.headers["location"]
        workflow_id = location.rsplit("/", 1)[1]
        assert uuid.UUID(workflow_id)
        stored = get_workflow(conn, uuid.UUID(workflow_id), workspace_id)
        assert stored is not None and stored["name"] == "Store search"
        assert stored["current_version"] == 1
        assert stored["definition"]["ui"]["positions"]

        duplicate = client.post(
            "/dashboard/workflows?lang=en",
            data={"name": "Store search", "collection_id": str(collection_id)},
        )
        assert duplicate.status_code == 400
        assert "already exists" in duplicate.text
        foreign_collection_create = client.post(
            "/dashboard/workflows?lang=en",
            data={"name": "Foreign", "collection_id": str(other_collection_id)},
        )
        assert foreign_collection_create.status_code == 400
        assert "not found in this workspace" in foreign_collection_create.text
        editor = client.get(f"{location}?lang=en")
        assert editor.status_code == 200
        assert "Workflow editor" in editor.text
        assert editor_data(editor.text)["canManage"] is True

        self.login(client, other_owner.email)
        foreign_editor = client.get(f"/dashboard/workflows/{workflow_id}?lang=en")
        assert foreign_editor.status_code == 404
        assert "Workflow not found" in foreign_editor.text
        assert (
            client.post(
                f"/dashboard/workflows/{workflow_id}/draft", json={}
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/dashboard/workflows/{workflow_id}/publish", json={}
            ).status_code
            == 404
        )
        foreign_definition = valid_definition(other_workspace_id, collection_id)
        issues = client.post(
            "/dashboard/workflows/validate?lang=en",
            json={"definition": foreign_definition},
        ).json()
        assert issues["valid"] is False
        assert any(
            issue["path"] == "collection_id" and issue["code"] == "ownership"
            for issue in issues["issues"]
        )

    def test_validation_endpoint_localized_and_shared(self, client, conn):
        workspace_id, _ = self.make_workspace(conn)
        collection_id = self.make_collection(conn, workspace_id)
        create_user(
            conn,
            workspace_id,
            "validate@workflow-editor.example",
            "secret-pass-123",
            role="owner",
        )
        self.login(client, "validate@workflow-editor.example")
        bad = valid_definition(workspace_id, collection_id)
        bad["nodes"] = [bad["nodes"][0]]
        bad["edges"] = []
        bad["nodes"][0]["config"] = {"unexpected": True}

        english = client.post(
            "/dashboard/workflows/validate?lang=en",
            json={"definition": bad},
        )
        assert english.status_code == 200
        english_body = english.json()
        assert english_body["valid"] is False
        issues = english_body["issues"]
        assert all(set(issue) == {"path", "code", "message"} for issue in issues)
        codes = {issue["code"] for issue in issues}
        assert "reply_count" in codes
        assert "unknown_config_key" in codes
        assert all(issue["message"] for issue in issues)

        expected = validate_for_workspace(conn, workspace_id, bad)
        assert [(i.path, i.code) for i in expected] == [
            (i["path"], i["code"]) for i in issues
        ]
        direct = collect_validation_issues(
            bad,
            expected_workspace_id=workspace_id,
            expected_collection_id=collection_id,
        )
        assert {(i.path, i.code) for i in direct}.issubset(
            {(i["path"], i["code"]) for i in issues}
        )

        persian = client.post(
            "/dashboard/workflows/validate?lang=fa",
            json={"definition": bad},
        ).json()
        reply_issue = next(
            issue for issue in persian["issues"] if issue["code"] == "reply_count"
        )
        assert "پاسخ" in reply_issue["message"]
        assert reply_issue["path"] == "nodes"

        assert (
            client.post(
                "/dashboard/workflows/validate",
                content=b"{not json",
                headers={"Content-Type": "application/json"},
            ).status_code
            == 400
        )
        too_big = b'{"definition": "' + b"x" * (300 * 1024) + b'"}'
        assert (
            client.post(
                "/dashboard/workflows/validate",
                content=too_big,
                headers={"Content-Type": "application/json"},
            ).status_code
            == 400
        )
        non_object = client.post(
            "/dashboard/workflows/validate?lang=en",
            json={"definition": ["not", "an", "object"]},
        ).json()
        assert non_object["valid"] is False
        assert non_object["issues"][0]["path"] == ""
        assert "object" in non_object["issues"][0]["message"]

    def test_draft_publish_versions_ui_and_escaping(self, client, conn):
        workspace_id, _ = self.make_workspace(conn)
        collection_id = self.make_collection(conn, workspace_id)
        other_collection_id = self.make_collection(conn, workspace_id, "Other")
        create_user(
            conn,
            workspace_id,
            "publish@workflow-editor.example",
            "secret-pass-123",
            role="owner",
        )
        definition = valid_definition(workspace_id, collection_id)
        definition.pop("workspace_id")
        definition.pop("collection_id")
        created = create_workflow(
            conn, workspace_id, collection_id, definition, created_by=None
        )
        workflow_id = uuid.UUID(created["id"])

        self.login(client, "publish@workflow-editor.example")
        page = client.get(f"/dashboard/workflows/{workflow_id}?lang=en")
        assert page.status_code == 200
        initial_data = editor_data(page.text)
        assert initial_data["publishedVersion"] == 1
        assert initial_data["definition"]["ui"]["zoom"] == 1.25
        assert initial_data["definition"]["ui"]["positions"]["n_reply"] == {
            "x": 300,
            "y": 120,
        }

        draft = valid_definition(workspace_id, collection_id, name="Draft name")
        draft["id"] = str(uuid.uuid4())
        draft["workspace_id"] = str(uuid.uuid4())
        draft["collection_id"] = str(other_collection_id)
        draft["version"] = 99
        draft["name"] = "</script><script>alert(1)</script>"
        draft["nodes"] = [draft["nodes"][0]]
        draft["edges"] = []
        draft["ui"] = {
            "positions": {"n_input": {"x": 55, "y": 66}},
            "zoom": 0.8,
        }
        saved = client.post(
            f"/dashboard/workflows/{workflow_id}/draft?lang=en",
            json={"definition": draft},
        )
        assert saved.status_code == 200
        saved_body = saved.json()
        assert saved_body["saved"] is True
        assert saved_body["valid"] is False
        assert saved_body["version"] == 1
        assert any(issue["code"] == "reply_count" for issue in saved_body["issues"])
        stored_draft = conn.execute(
            "SELECT draft_json FROM workflows WHERE id = %s", (workflow_id,)
        ).fetchone()[0]
        assert stored_draft["id"] == str(workflow_id)
        assert stored_draft["workspace_id"] == str(workspace_id)
        assert stored_draft["collection_id"] == str(collection_id)
        assert stored_draft["version"] == 1
        assert stored_draft["ui"] == {
            "positions": {"n_input": {"x": 55, "y": 66}},
            "zoom": 0.8,
        }
        assert stored_draft["name"] == "</script><script>alert(1)</script>"
        assert conn.execute(
            "SELECT current_version, definition_json->'nodes' FROM workflows"
            " WHERE id = %s",
            (workflow_id,),
        ).fetchone() == (1, created["definition"]["nodes"])

        draft_page = client.get(f"/dashboard/workflows/{workflow_id}?lang=en")
        assert draft_page.status_code == 200
        assert "</script><script>alert(1)</script>" not in draft_page.text
        assert "\\u003c/script\\u003e" in draft_page.text
        draft_data = editor_data(draft_page.text)
        assert draft_data["hasDraft"] is True
        assert draft_data["definition"]["ui"]["zoom"] == 0.8

        invalid_publish = client.post(
            f"/dashboard/workflows/{workflow_id}/publish?lang=en",
            json={},
        )
        assert invalid_publish.status_code == 400
        assert invalid_publish.json()["published"] is False
        assert any(
            issue["code"] == "reply_count" for issue in invalid_publish.json()["issues"]
        )
        assert get_workflow(conn, workflow_id, workspace_id)["current_version"] == 1
        assert (
            conn.execute(
                "SELECT count(*) FROM workflow_versions WHERE workflow_id = %s",
                (workflow_id,),
            ).fetchone()[0]
            == 1
        )

        publish_def = valid_definition(
            workspace_id, collection_id, name="Published workflow"
        )
        publish_def["ui"] = {
            "positions": {
                "n_input": {"x": 77, "y": 88},
                "n_reply": {"x": 400, "y": 180},
            },
            "zoom": 1.5,
        }
        publish_def["description"] = "Edited in the visual editor"
        published = client.post(
            f"/dashboard/workflows/{workflow_id}/publish?lang=en",
            json={"definition": publish_def},
        )
        assert published.status_code == 200
        body = published.json()
        assert body["published"] is True
        assert body["version"] == 2
        assert body["definition"]["version"] == 2
        assert body["definition"]["name"] == "Published workflow"
        assert body["definition"]["ui"] == publish_def["ui"]
        stored = get_workflow(conn, workflow_id, workspace_id)
        assert stored["current_version"] == 2
        assert stored["name"] == "Published workflow"
        assert stored["definition"]["ui"]["zoom"] == 1.5
        assert (
            conn.execute(
                "SELECT draft_json FROM workflows WHERE id = %s", (workflow_id,)
            ).fetchone()[0]
            is None
        )
        versions = conn.execute(
            "SELECT version, definition_json->>'name' FROM workflow_versions"
            " WHERE workflow_id = %s ORDER BY version",
            (workflow_id,),
        ).fetchall()
        assert versions == [(1, "Store search"), (2, "Published workflow")]

        other = copy.deepcopy(definition)
        other["name"] = "Other workflow"
        create_workflow(conn, workspace_id, other_collection_id, other)
        conflict = client.post(
            f"/dashboard/workflows/{workflow_id}/publish?lang=en",
            json={"definition": dict(publish_def, name="Other workflow")},
        )
        assert conflict.status_code == 400
        assert "already exists" in conflict.json()["detail"]
        assert get_workflow(conn, workflow_id, workspace_id)["current_version"] == 2

    def test_draft_helpers_and_viewer_read_only(self, client, conn):
        workspace_id, _ = self.make_workspace(conn)
        collection_id = self.make_collection(conn, workspace_id)
        viewer = create_user(
            conn,
            workspace_id,
            "readonly@workflow-editor.example",
            "secret-pass-123",
            role="viewer",
        )
        definition = valid_definition(workspace_id, collection_id)
        definition.pop("workspace_id")
        definition.pop("collection_id")
        created = create_workflow(
            conn, workspace_id, collection_id, definition, created_by=viewer.id
        )
        workflow_id = uuid.UUID(created["id"])
        assert (
            save_workflow_draft(
                conn, workflow_id, uuid.uuid4(), {"name": "Wrong workspace"}
            )
            is None
        )
        self.login(client, viewer.email)
        page = client.get(f"/dashboard/workflows/{workflow_id}?lang=en")
        assert page.status_code == 200
        data = editor_data(page.text)
        assert data["canManage"] is False
        assert (
            client.post(
                f"/dashboard/workflows/{workflow_id}/draft?lang=en",
                json={"definition": definition},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/dashboard/workflows/{workflow_id}/publish?lang=en",
                json={"definition": definition},
            ).status_code
            == 403
        )
