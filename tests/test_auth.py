"""Tests for dashboard login, sessions and workspace roles (P6.1)."""

from __future__ import annotations

import os
import uuid
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

from behyaab import auth as auth_module
from behyaab.auth import (
    COOKIE_NAME,
    DEFAULT_ROLES,
    authenticate,
    create_session,
    create_user,
    hash_password,
    list_users,
    resolve_session,
    revoke_session,
    verify_password,
)
from behyaab.db import apply_migrations, get_db
from behyaab.main import create_app

TEST_DB_URL = os.environ.get("BEHYAAB_TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(
    not TEST_DB_URL, reason="BEHYAAB_TEST_DATABASE_URL is not set"
)


def test_password_hash_and_verify():
    first = hash_password("correct horse battery")
    second = hash_password("correct horse battery")
    assert first != second
    assert first.startswith("scrypt$")
    assert verify_password("correct horse battery", first) is True
    assert verify_password("wrong password", first) is False
    assert verify_password("x" * 2000, first) is False
    assert verify_password("correct horse battery", "not-a-hash") is False
    assert set(DEFAULT_ROLES) == {"owner", "admin", "viewer"}


@requires_db
class TestDashboardAuth:
    @pytest.fixture(scope="class", autouse=True)
    @staticmethod
    def migrated_db():
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            apply_migrations(conn)

    @pytest.fixture(autouse=True)
    def cleanup(self):
        yield
        with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
            conn.execute("DELETE FROM workspaces WHERE name LIKE 'auth-test-%'")

    @pytest.fixture()
    def conn(self):
        with psycopg.connect(TEST_DB_URL, autocommit=True) as connection:
            yield connection

    @pytest.fixture()
    def workspace(self, conn):
        row = conn.execute(
            "INSERT INTO workspaces (name)"
            " VALUES ('auth-test-' || gen_random_uuid()::text)"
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

    def test_login_logout_and_permission_pages(self, client, conn, workspace):
        workspace_id, workspace_name = workspace
        owner = create_user(
            conn,
            workspace_id,
            " Owner@Auth-Test.Example ",
            "secret-pass-123",
            name="مالک آزمایشی",
            role="owner",
        )
        admin = create_user(
            conn,
            workspace_id,
            "admin@auth-test.example",
            "secret-pass-123",
            role="admin",
        )
        assert owner.email == "owner@auth-test.example"
        assert owner.can("manage_users") is True
        assert admin.can("manage_users") is False

        redirect = client.get("/dashboard", follow_redirects=False)
        assert redirect.status_code == 303
        assert redirect.headers["location"] == "/login?next=/dashboard"

        login_page = client.get("/login")
        assert login_page.status_code == 200
        assert "ورود به داشبورد بهیاب" in login_page.text
        assert 'dir="rtl"' in login_page.text
        assert login_page.headers["cache-control"] == "no-store"

        wrong = client.post(
            "/login",
            data={"email": owner.email, "password": "wrong-password"},
            follow_redirects=False,
        )
        assert wrong.status_code == 401
        assert "ایمیل یا گذرواژه نادرست است." in wrong.text
        assert COOKIE_NAME not in wrong.cookies

        success = client.post(
            "/login",
            data={"email": "OWNER@auth-test.example", "password": "secret-pass-123"},
            follow_redirects=False,
        )
        assert success.status_code == 303
        assert success.headers["location"] == "/dashboard"
        cookie = success.headers["set-cookie"]
        assert "HttpOnly" in cookie
        assert "SameSite=lax" in cookie

        dashboard = client.get("/dashboard")
        assert dashboard.status_code == 200
        body = dashboard.text
        assert "داشبورد بهیاب" in body
        assert workspace_name in body
        assert "مالک آزمایشی" in body
        assert "owner@auth-test.example" in body
        assert "مالک" in body
        assert "مدیریت کاربران" in body
        assert 'href="/dashboard/users"' in body
        assert "secret-pass-123" not in body
        assert "scrypt$" not in body
        assert dashboard.headers["cache-control"] == "no-store"

        users_page = client.get("/dashboard/users")
        assert users_page.status_code == 200
        assert "کاربران فضای کاری" in users_page.text
        assert "admin@auth-test.example" in users_page.text
        assert "بیننده" not in users_page.text or "مدیر" in users_page.text
        assert "scrypt$" not in users_page.text

        already = client.get("/login", follow_redirects=False)
        assert already.status_code == 303
        assert already.headers["location"] == "/dashboard"

        logout = client.post("/logout", follow_redirects=False)
        assert logout.status_code == 303
        assert logout.headers["location"] == "/login"
        assert "behyaab_session=" in logout.headers["set-cookie"]
        assert client.get("/dashboard", follow_redirects=False).status_code == 303
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM dashboard_sessions s"
                " JOIN dashboard_users u ON u.id = s.user_id"
                " WHERE u.workspace_id = %s",
                (workspace_id,),
            ).fetchone()[0]
            == 0
        )

    def test_permissions_enforced_for_admin_and_viewer(self, client, conn, workspace):
        workspace_id, _ = workspace
        create_user(
            conn,
            workspace_id,
            "admin2@auth-test.example",
            "secret-pass-123",
            role="admin",
        )
        viewer = create_user(
            conn,
            workspace_id,
            "viewer@auth-test.example",
            "secret-pass-123",
            role="viewer",
        )
        assert set(viewer.permissions) == {
            "view_dashboard",
            "view_collections",
            "view_workflows",
            "view_usage",
        }
        assert viewer.can("manage_collections") is False

        login = client.post(
            "/login",
            data={"email": "admin2@auth-test.example", "password": "secret-pass-123"},
            follow_redirects=False,
        )
        assert login.status_code == 303
        dashboard = client.get("/dashboard")
        assert dashboard.status_code == 200
        assert 'href="/dashboard/users"' not in dashboard.text
        assert "مدیر" in dashboard.text
        forbidden = client.get("/dashboard/users")
        assert forbidden.status_code == 403
        assert "دسترسی غیرمجاز" in forbidden.text

        client.post("/logout", follow_redirects=False)
        client.post(
            "/login",
            data={"email": viewer.email, "password": "secret-pass-123"},
            follow_redirects=False,
        )
        assert client.get("/dashboard").status_code == 200
        assert client.get("/dashboard/users").status_code == 403

    def test_session_expiry_inactive_user_and_revocation(self, conn, workspace):
        workspace_id, _ = workspace
        user = create_user(
            conn,
            workspace_id,
            "session@auth-test.example",
            "secret-pass-123",
            role="viewer",
        )
        assert authenticate(conn, "session@auth-test.example", "wrong") is None
        assert (
            authenticate(conn, "missing@auth-test.example", "secret-pass-123") is None
        )
        loaded = authenticate(conn, "session@auth-test.example", "secret-pass-123")
        assert loaded is not None and loaded.id == user.id

        expired = create_session(conn, user.id)
        conn.execute(
            "UPDATE dashboard_sessions SET expires_at = now() - interval '1 minute'"
            " WHERE user_id = %s",
            (user.id,),
        )
        assert resolve_session(conn, expired) is None

        token = create_session(conn, user.id)
        assert resolve_session(conn, token) == user
        assert resolve_session(conn, "bhs_not-a-real-token") is None
        assert resolve_session(conn, None) is None

        conn.execute(
            "UPDATE dashboard_users SET active = false WHERE id = %s", (user.id,)
        )
        assert resolve_session(conn, token) is None
        assert (
            authenticate(conn, "session@auth-test.example", "secret-pass-123") is None
        )
        conn.execute(
            "UPDATE dashboard_users SET active = true WHERE id = %s", (user.id,)
        )
        assert resolve_session(conn, token) == user

        revoke_session(conn, token)
        assert resolve_session(conn, token) is None

    def test_user_validation_and_listing(self, conn, workspace):
        workspace_id, workspace_name = workspace
        owner = create_user(
            conn,
            workspace_id,
            "validate@auth-test.example",
            "secret-pass-123",
            role="owner",
        )
        with pytest.raises(ValueError, match="email already registered"):
            create_user(
                conn,
                workspace_id,
                "VALIDATE@auth-test.example",
                "secret-pass-123",
            )
        with pytest.raises(ValueError, match="unknown role"):
            create_user(
                conn,
                workspace_id,
                "other@auth-test.example",
                "secret-pass-123",
                role="superuser",
            )
        with pytest.raises(ValueError, match="at least 8"):
            create_user(conn, workspace_id, "short@auth-test.example", "short")
        with pytest.raises(ValueError, match="invalid email"):
            create_user(conn, workspace_id, "not-an-email", "secret-pass-123")
        with pytest.raises(LookupError):
            create_user(
                conn,
                uuid.uuid4(),
                "orphan@auth-test.example",
                "secret-pass-123",
            )
        users = list_users(conn, workspace_id)
        assert [item.email for item in users] == [owner.email]
        assert users[0].workspace_name == workspace_name

    def test_safe_next_target_and_secure_cookie(
        self, client, conn, workspace, monkeypatch
    ):
        workspace_id, _ = workspace
        create_user(
            conn,
            workspace_id,
            "next@auth-test.example",
            "secret-pass-123",
            role="owner",
        )
        evil = client.post(
            "/login",
            data={
                "email": "next@auth-test.example",
                "password": "secret-pass-123",
                "next": "//evil.example/phish",
            },
            follow_redirects=False,
        )
        assert evil.status_code == 303
        assert evil.headers["location"] == "/dashboard"

        monkeypatch.setattr(
            auth_module,
            "settings",
            SimpleNamespace(session_cookie_secure=True),
        )
        secure = client.post(
            "/login",
            data={
                "email": "next@auth-test.example",
                "password": "secret-pass-123",
                "next": "/dashboard?tab=usage",
            },
            follow_redirects=False,
        )
        assert secure.status_code == 303
        assert secure.headers["location"] == "/dashboard?tab=usage"
        assert "Secure" in secure.headers["set-cookie"]

    def test_cli_create_user(self, conn, workspace, monkeypatch, capsys):
        workspace_id, _ = workspace
        monkeypatch.setattr(
            auth_module,
            "settings",
            SimpleNamespace(database_url=TEST_DB_URL),
        )
        assert (
            auth_module.main(
                [
                    "create-user",
                    "--workspace-id",
                    str(workspace_id),
                    "--email",
                    "cli@auth-test.example",
                    "--password",
                    "secret-pass-123",
                    "--name",
                    "CLI",
                    "--role",
                    "admin",
                ]
            )
            == 0
        )
        assert (
            "created dashboard user cli@auth-test.example (admin)"
            in capsys.readouterr().out
        )
        users = list_users(conn, workspace_id)
        assert len(users) == 1
        assert users[0].name == "CLI"
