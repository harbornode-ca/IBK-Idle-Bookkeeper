import sqlite3

import pytest
from fastapi.testclient import TestClient

from ibk.app import create_app
from ibk.config import load_config
from ibk.db import connect
from ibk.routers.auth import _safe_next
from ibk.services.auth import authenticate
from ibk.services import auth as auth_service
from ibk.services.clients import create_client


ADMIN_EMAIL = "platform@example.com"
ADMIN_PASSWORD = "Platform-password-123!"
USER_EMAIL = "member@example.com"
USER_PASSWORD = "Workspace-password-123!"


def sign_in(client: TestClient, email: str, password: str) -> None:
    page = client.get("/login")
    assert page.status_code == 200
    response = client.post(
        "/login",
        data={
            "email": email,
            "password": password,
            "csrf_token": client.cookies["ibk_login_csrf"],
            "next": "/",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    client.headers["X-CSRF-Token"] = client.cookies["ibk_csrf"]


def seed_accounts(config, *, second_workspace=True):
    conn = connect(config.database_path)
    organization_id = auth_service.create_organization(conn, "Shared Organization")
    admin = auth_service.create_user(
        conn, ADMIN_EMAIL, ADMIN_PASSWORD, is_platform_admin=True
    )
    member = auth_service.create_user(
        conn, USER_EMAIL, USER_PASSWORD, organization_id=organization_id
    )
    workspace_id = auth_service.create_workspace(conn, "Shared Books", organization_id)
    auth_service.add_member(conn, workspace_id, member.id)
    client = create_client(conn, "Visible Client", workspace_id)
    hidden_workspace_id = None
    if second_workspace:
        hidden_workspace_id = auth_service.create_workspace(conn, "Private Books", organization_id)
        create_client(conn, "Hidden Client", hidden_workspace_id)
    return conn, admin, member, workspace_id, client, hidden_workspace_id


def test_admin_can_manage_accounts_but_cannot_access_bookkeeping_data(write_config, tmp_path):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    config = load_config(path)
    app = create_app(config)
    with TestClient(app) as admin_client, TestClient(app) as member_client:
        conn, admin, member, workspace_id, client, _ = seed_accounts(config)
        try:
            sign_in(admin_client, ADMIN_EMAIL, ADMIN_PASSWORD)
            sign_in(member_client, USER_EMAIL, USER_PASSWORD)

            admin_page = admin_client.get("/admin")
            assert admin_page.status_code == 200
            assert "Shared Books" in admin_page.text
            assert "member@example.com" in admin_page.text
            assert "Visible Client" not in admin_page.text
            assert "Hidden Client" not in admin_page.text
            assert admin_client.get(f"/clients/{client.id}").status_code == 403
            admin_home = admin_client.get("/", follow_redirects=False)
            assert admin_home.status_code == 303
            assert admin_home.headers["location"] == "/admin"

            member_page = member_client.get("/")
            assert member_page.status_code == 200
            assert "Visible Client" in member_page.text
            assert "Hidden Client" not in member_page.text
            assert member_client.get("/admin").status_code == 403
            assert member_client.get(f"/clients/{client.id}").status_code == 200
        finally:
            conn.close()


def test_workspace_access_is_required_for_every_client_route(write_config, tmp_path):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    config = load_config(path)
    app = create_app(config)
    with TestClient(app) as member_client:
        conn, _, member, _, _, hidden_workspace_id = seed_accounts(config)
        try:
            sign_in(member_client, USER_EMAIL, USER_PASSWORD)
            hidden = conn.execute(
                "SELECT id FROM clients WHERE workspace_id = ?", (hidden_workspace_id,)
            ).fetchone()["id"]
            assert member_client.get(f"/clients/{hidden}").status_code == 404
            assert member_client.get(f"/clients/{hidden}/statements").status_code == 404
            assert member_client.post(
                f"/clients/{hidden}/statements/upload",
                data={"account": "Chequing", "reference": "Not allowed"},
            ).status_code == 404

            # Revoking membership immediately removes access without relying on logout.
            workspace_id = conn.execute(
                "SELECT workspace_id FROM workspace_memberships WHERE user_id = "
                "(SELECT id FROM users WHERE email = ?)",
                (USER_EMAIL,),
            ).fetchone()["workspace_id"]
            auth_service.remove_member(conn, workspace_id, member.id)
            home = member_client.get("/", follow_redirects=False)
            assert home.status_code == 303
            assert home.headers["location"] == "/no-workspace"
        finally:
            conn.close()


def test_admin_cannot_be_assigned_to_workspace_and_csrf_is_required(write_config, tmp_path):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    config = load_config(path)
    app = create_app(config)
    with TestClient(app) as client:
        conn, admin, _, workspace_id, _, _ = seed_accounts(config, second_workspace=False)
        try:
            sign_in(client, ADMIN_EMAIL, ADMIN_PASSWORD)
            with pytest.raises(sqlite3.IntegrityError, match="platform admins"):
                conn.execute(
                    "INSERT INTO workspace_memberships (user_id, workspace_id) VALUES (?, ?)",
                    (admin.id, workspace_id),
                )
            conn.rollback()

            denied = client.post(
                "/admin/workspaces",
                data={"name": "Forged"},
                headers={"X-CSRF-Token": "not-the-session-token"},
            )
            assert denied.status_code == 403
            assert conn.execute(
                "SELECT 1 FROM workspaces WHERE name = 'Forged'"
            ).fetchone() is None
        finally:
            conn.close()


def test_admin_must_change_temporary_password_before_using_the_app(write_config, tmp_path):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    config = load_config(path)
    app = create_app(config)
    temporary = "Temporary-password-123!"
    new_password = "Permanent-password-123!"
    with TestClient(app) as client:
        conn = connect(config.database_path)
        try:
            admin = auth_service.create_user(
                conn,
                ADMIN_EMAIL,
                temporary,
                is_platform_admin=True,
                must_change_password=True,
            )
        finally:
            conn.close()

        sign_in(client, ADMIN_EMAIL, temporary)
        blocked = client.get("/admin", follow_redirects=False)
        assert blocked.status_code == 303
        assert blocked.headers["location"] == "/account/password"
        assert client.get("/", follow_redirects=False).headers["location"] == "/account/password"

        page = client.get("/account/password")
        assert page.status_code == 200
        assert "temporary password must be changed" in page.text

        action = client.post(
            "/admin/workspaces",
            data={"name": "Blocked Workspace"},
            follow_redirects=False,
        )
        assert action.status_code == 303
        assert action.headers["location"] == "/account/password"

        changed = client.post(
            "/account/password",
            data={
                "current_password": temporary,
                "new_password": new_password,
                "confirm_password": new_password,
            },
            follow_redirects=False,
        )
        assert changed.status_code == 303
        assert changed.headers["location"] == "/login?password_changed=1"

        conn = connect(config.database_path)
        try:
            assert conn.execute(
                "SELECT 1 FROM workspaces WHERE name = 'Blocked Workspace'"
            ).fetchone() is None
            assert authenticate(conn, ADMIN_EMAIL, temporary) is None
            user = authenticate(conn, ADMIN_EMAIL, new_password)
            assert user is not None
            assert not user.must_change_password
        finally:
            conn.close()

        sign_in(client, ADMIN_EMAIL, new_password)
        assert client.get("/admin").status_code == 200
        assert admin.id


def test_login_next_rejects_external_and_backslash_redirects():
    assert _safe_next("https://evil.example/") == "/"
    assert _safe_next("//evil.example/") == "/"
    assert _safe_next("/\\evil.example/") == "/"
    assert _safe_next("/clients/3?tab=statements") == "/clients/3?tab=statements"
