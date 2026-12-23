import sqlite3

import pytest
from fastapi.testclient import TestClient

from ibk.app import create_app
from ibk.config import load_config
from ibk.db import connect, init_db
from ibk.services import auth as auth_service
from ibk.services.auth import AuthError, authenticate, create_workspace


PLATFORM_EMAIL = "platform@example.com"
PLATFORM_PASSWORD = "Platform-password-123!"
ADMIN_A_EMAIL = "admin-a@example.com"
ADMIN_A_PASSWORD = "Admin-a-password-123!"
ADMIN_B_EMAIL = "admin-b@example.com"
ADMIN_B_PASSWORD = "Admin-b-password-123!"
USER_A_EMAIL = "user-a@example.com"
USER_A_PASSWORD = "User-a-password-123!"
USER_B_EMAIL = "user-b@example.com"
USER_B_PASSWORD = "User-b-password-123!"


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


def seed_organizations(config):
    init_db(config.database_path, config.upload_dir)
    conn = connect(config.database_path)
    org_a = auth_service.create_organization(conn, "Org A")
    org_b = auth_service.create_organization(conn, "Org B")
    platform = auth_service.create_user(
        conn, PLATFORM_EMAIL, PLATFORM_PASSWORD, is_platform_admin=True
    )
    admin_a = auth_service.create_user(
        conn, ADMIN_A_EMAIL, ADMIN_A_PASSWORD, organization_id=org_a, is_org_admin=True
    )
    admin_b = auth_service.create_user(
        conn, ADMIN_B_EMAIL, ADMIN_B_PASSWORD, organization_id=org_b, is_org_admin=True
    )
    user_a = auth_service.create_user(
        conn, USER_A_EMAIL, USER_A_PASSWORD, organization_id=org_a
    )
    user_b = auth_service.create_user(
        conn, USER_B_EMAIL, USER_B_PASSWORD, organization_id=org_b
    )
    workspace_a = auth_service.create_workspace(conn, "Shared Books", org_a)
    workspace_b = auth_service.create_workspace(conn, "Private Books", org_b)
    return conn, {
        "org_a": org_a,
        "org_b": org_b,
        "platform": platform.id,
        "admin_a": admin_a.id,
        "admin_b": admin_b.id,
        "user_a": user_a.id,
        "user_b": user_b.id,
        "workspace_a": workspace_a,
        "workspace_b": workspace_b,
    }


def test_org_admin_creates_and_manages_own_organization(write_config, tmp_path):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    config = load_config(path)
    app = create_app(config)
    with TestClient(app) as client:
        conn, data = seed_organizations(config)
        try:
            sign_in(client, ADMIN_A_EMAIL, ADMIN_A_PASSWORD)
            page = client.get("/organization")
            assert page.status_code == 200
            assert "Org A" in page.text
            assert USER_A_EMAIL in page.text
            assert USER_B_EMAIL not in page.text

            created = client.post(
                "/organization/workspaces",
                data={"name": "New Books"},
                follow_redirects=False,
            )
            assert created.status_code == 303
            assert conn.execute(
                "SELECT organization_id FROM workspaces WHERE name = 'New Books'"
            ).fetchone()[0] == data["org_a"]

            added = client.post(
                "/organization/users",
                data={"email": "new@example.com", "password": "New-user-pass-123!"},
                follow_redirects=False,
            )
            assert added.status_code == 303
            new_user = conn.execute(
                "SELECT organization_id, is_org_admin FROM users WHERE email = 'new@example.com'"
            ).fetchone()
            assert tuple(new_user) == (data["org_a"], 0)

            assigned = client.post(
                f"/organization/workspaces/{data['workspace_a']}/members",
                data={"user_id": data["user_a"]},
                follow_redirects=False,
            )
            assert assigned.status_code == 303
            assert conn.execute(
                "SELECT 1 FROM workspace_memberships WHERE user_id = ? AND workspace_id = ?",
                (data["user_a"], data["workspace_a"]),
            ).fetchone()

            reset = client.post(
                f"/organization/users/{data['user_a']}/password",
                data={
                    "password": "Reset-user-pass-123!",
                    "confirm_password": "Reset-user-pass-123!",
                },
                follow_redirects=False,
            )
            assert reset.status_code == 303
            assert authenticate(conn, USER_A_EMAIL, "Reset-user-pass-123!")

            disabled = client.post(
                f"/organization/users/{data['user_a']}/active",
                data={"active": "false"},
                follow_redirects=False,
            )
            assert disabled.status_code == 303
            assert conn.execute(
                "SELECT active FROM users WHERE id = ?", (data["user_a"],)
            ).fetchone()[0] == 0
        finally:
            conn.close()


def test_org_admin_cannot_cross_organizations_or_manage_admins(write_config, tmp_path):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    config = load_config(path)
    app = create_app(config)
    with TestClient(app) as client:
        conn, data = seed_organizations(config)
        try:
            sign_in(client, ADMIN_A_EMAIL, ADMIN_A_PASSWORD)

            denied = client.post(
                f"/organization/workspaces/{data['workspace_b']}/members",
                data={"user_id": data["user_a"]},
                follow_redirects=False,
            )
            assert denied.status_code == 404
            assert client.post(
                f"/organization/users/{data['user_b']}/active",
                data={"active": "false"},
                follow_redirects=False,
            ).status_code == 404
            assert client.get("/admin", follow_redirects=False).status_code == 403
            assert client.post(
                "/admin/workspaces",
                data={"name": "Not Allowed", "organization_id": data["org_a"]},
                follow_redirects=False,
            ).status_code == 403

            managed = client.post(
                f"/organization/users/{data['admin_a']}/active",
                data={"active": "false"},
                follow_redirects=False,
            )
            assert managed.status_code == 400
            assert "managed by the platform administrator" in managed.text
            assert conn.execute(
                "SELECT active FROM users WHERE id = ?", (data["admin_a"],)
            ).fetchone()[0] == 1
        finally:
            conn.close()


def test_org_admin_has_bookkeeping_access_only_when_assigned(write_config, tmp_path):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    config = load_config(path)
    app = create_app(config)
    with TestClient(app) as client:
        conn, data = seed_organizations(config)
        try:
            sign_in(client, ADMIN_A_EMAIL, ADMIN_A_PASSWORD)
            home = client.get("/", follow_redirects=False)
            assert home.status_code == 303
            assert home.headers["location"] == "/organization"

            auth_service.add_member(conn, data["workspace_a"], data["admin_a"])
            assert client.get("/").status_code == 200

            auth_service.remove_member(conn, data["workspace_a"], data["admin_a"])
            home = client.get("/", follow_redirects=False)
            assert home.status_code == 303
            assert home.headers["location"] == "/organization"
        finally:
            conn.close()


def test_platform_admin_manages_organizations_and_appoints_org_admins(write_config, tmp_path):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    config = load_config(path)
    app = create_app(config)
    with TestClient(app) as client:
        conn, data = seed_organizations(config)
        try:
            sign_in(client, PLATFORM_EMAIL, PLATFORM_PASSWORD)
            page = client.get("/admin")
            assert page.status_code == 200
            assert "Org A" in page.text and "Org B" in page.text

            created = client.post(
                "/admin/organizations", data={"name": "Org C"}, follow_redirects=False
            )
            assert created.status_code == 303
            org_c = conn.execute(
                "SELECT id FROM organizations WHERE name = 'Org C'"
            ).fetchone()[0]

            created = client.post(
                "/admin/workspaces",
                data={"name": "Org C Books", "organization_id": org_c},
                follow_redirects=False,
            )
            assert created.status_code == 303
            assert conn.execute(
                "SELECT organization_id FROM workspaces WHERE name = 'Org C Books'"
            ).fetchone()[0] == org_c

            promoted = client.post(
                f"/admin/users/{data['user_a']}/role",
                data={"is_org_admin": "true"},
                follow_redirects=False,
            )
            assert promoted.status_code == 303
            assert conn.execute(
                "SELECT is_org_admin FROM users WHERE id = ?", (data["user_a"],)
            ).fetchone()[0] == 1

            demoted = client.post(
                f"/admin/users/{data['user_a']}/role",
                data={"is_org_admin": "false"},
                follow_redirects=False,
            )
            assert demoted.status_code == 303
            assert conn.execute(
                "SELECT is_org_admin FROM users WHERE id = ?", (data["user_a"],)
            ).fetchone()[0] == 0
        finally:
            conn.close()


def test_cross_organization_memberships_and_workspace_name_rules(write_config, tmp_path):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    config = load_config(path)
    conn, data = seed_organizations(config)
    try:
        with pytest.raises(AuthError, match="same organization"):
            auth_service.add_member(conn, data["workspace_a"], data["user_b"])
        with pytest.raises(sqlite3.IntegrityError, match="same organization"):
            conn.execute(
                "INSERT INTO workspace_memberships (user_id, workspace_id) VALUES (?, ?)",
                (data["user_b"], data["workspace_a"]),
            )
        conn.rollback()

        same_name_other_org = create_workspace(conn, "Shared Books", data["org_b"])
        assert same_name_other_org != data["workspace_a"]
        with pytest.raises(AuthError, match="already exists"):
            create_workspace(conn, "shared books", data["org_a"])
    finally:
        conn.close()
