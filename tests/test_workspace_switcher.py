from fastapi.testclient import TestClient

from ibk.app import create_app
from ibk.config import load_config
from ibk.db import connect, init_db
from ibk.services import auth as auth_service
from ibk.services.clients import create_client


PLATFORM_EMAIL = "platform@example.com"
PLATFORM_PASSWORD = "Platform-password-123!"
USER_EMAIL = "user@example.com"
USER_PASSWORD = "Workspace-password-123!"
ONE_EMAIL = "one@example.com"
ONE_PASSWORD = "One-workspace-123!"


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


def seed_switcher(config):
    init_db(config.database_path, config.upload_dir)
    conn = connect(config.database_path)
    organization_id = auth_service.create_organization(conn, "Acme Books")
    other_organization_id = auth_service.create_organization(conn, "Other Org")
    platform = auth_service.create_user(
        conn, PLATFORM_EMAIL, PLATFORM_PASSWORD, is_platform_admin=True
    )
    user = auth_service.create_user(
        conn, USER_EMAIL, USER_PASSWORD, organization_id=organization_id
    )
    one_user = auth_service.create_user(
        conn, ONE_EMAIL, ONE_PASSWORD, organization_id=organization_id
    )
    books_a = auth_service.create_workspace(conn, "Books A", organization_id)
    books_b = auth_service.create_workspace(conn, "Books B", organization_id)
    hidden = auth_service.create_workspace(conn, "Hidden Books", organization_id)
    foreign = auth_service.create_workspace(conn, "Foreign Books", other_organization_id)
    auth_service.add_member(conn, books_a, user.id)
    auth_service.add_member(conn, books_b, user.id)
    auth_service.add_member(conn, books_a, one_user.id)
    client_a = create_client(conn, "Client A", books_a)
    client_b = create_client(conn, "Client B", books_b)
    create_client(conn, "Hidden Client", hidden)
    return conn, {
        "platform": platform.id,
        "user": user.id,
        "one_user": one_user.id,
        "books_a": books_a,
        "books_b": books_b,
        "hidden": hidden,
        "foreign": foreign,
        "client_a": client_a.id,
        "client_b": client_b.id,
    }


def test_header_shows_org_name_and_switcher_only_for_multiple_workspaces(write_config, tmp_path):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    config = load_config(path)
    app = create_app(config)
    conn, data = seed_switcher(config)
    try:
        with TestClient(app) as client:
            sign_in(client, USER_EMAIL, USER_PASSWORD)
            page = client.get("/")
            assert page.status_code == 200
            assert "Acme Books" in page.text
            assert 'class="organization-label"' in page.text
            assert 'hx-get="/workspaces/picker"' in page.text
            assert "Change workspace" in page.text
            assert "Books A" in page.text and "Books B" in page.text

        with TestClient(app) as client:
            sign_in(client, ONE_EMAIL, ONE_PASSWORD)
            page = client.get("/")
            assert "Acme Books" in page.text
            assert 'hx-get="/workspaces/picker"' not in page.text

        with TestClient(app) as client:
            sign_in(client, PLATFORM_EMAIL, PLATFORM_PASSWORD)
            page = client.get("/admin")
            assert page.status_code == 200
            assert '<span class="organization-label"></span>' in page.text
            assert 'hx-get="/workspaces/picker"' not in page.text
            assert client.get("/workspaces/picker").status_code == 403
    finally:
        conn.close()


def test_picker_and_selection_scope_home_and_new_client(write_config, tmp_path):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    config = load_config(path)
    app = create_app(config)
    with TestClient(app) as client:
        conn, data = seed_switcher(config)
        try:
            sign_in(client, USER_EMAIL, USER_PASSWORD)

            picker = client.get("/workspaces/picker")
            assert picker.status_code == 200
            assert "All workspaces" in picker.text
            assert "Books A" in picker.text and "Books B" in picker.text
            assert "Hidden Books" not in picker.text
            assert "Foreign Books" not in picker.text

            selected = client.post(
                "/workspaces/select",
                data={"workspace_id": str(data["books_a"])},
                follow_redirects=False,
            )
            assert selected.status_code == 303
            assert selected.headers["location"] == "/"
            assert client.cookies["ibk_workspace"] == str(data["books_a"])

            home = client.get("/")
            assert "Client A" in home.text
            assert "Client B" not in home.text
            assert "Hidden Client" not in home.text

            table = client.get("/clients/table")
            assert "Client A" in table.text
            assert "Client B" not in table.text

            form = client.get("/clients/new")
            assert f'<option value="{data["books_a"]}" selected>Books A</option>' in form.text

            created = client.post(
                "/clients",
                data={"name": "Defaulted Client"},
                follow_redirects=False,
            )
            assert created.status_code == 200
            assert conn.execute(
                "SELECT workspace_id FROM clients WHERE name = 'Defaulted Client'"
            ).fetchone()[0] == data["books_a"]

            cleared = client.post(
                "/workspaces/select",
                data={"workspace_id": "all"},
                follow_redirects=False,
            )
            assert cleared.status_code == 303
            assert "ibk_workspace" not in client.cookies
            home = client.get("/")
            assert "Client A" in home.text and "Client B" in home.text
            assert "Hidden Client" not in home.text
        finally:
            conn.close()


def test_selection_rejects_foreign_or_unknown_workspaces(write_config, tmp_path):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    config = load_config(path)
    app = create_app(config)
    with TestClient(app) as client:
        conn, data = seed_switcher(config)
        try:
            sign_in(client, USER_EMAIL, USER_PASSWORD)
            for workspace_id in (data["hidden"], data["foreign"], "bogus"):
                response = client.post(
                    "/workspaces/select",
                    data={"workspace_id": str(workspace_id)},
                    follow_redirects=False,
                )
                assert response.status_code == 404
                assert "ibk_workspace" not in client.cookies
        finally:
            conn.close()


def test_stale_cookie_falls_back_to_all_and_logout_clears_selection(write_config, tmp_path):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    config = load_config(path)
    app = create_app(config)
    with TestClient(app) as client:
        conn, data = seed_switcher(config)
        try:
            sign_in(client, USER_EMAIL, USER_PASSWORD)
            client.cookies.set("ibk_workspace", str(data["hidden"]))
            home = client.get("/")
            assert "Client A" in home.text and "Client B" in home.text
            assert "Hidden Client" not in home.text

            client.cookies.set("ibk_workspace", str(data["books_a"]))
            logout = client.post("/logout", follow_redirects=False)
            assert logout.status_code == 303
            assert any(
                header.startswith("ibk_workspace=")
                for header in logout.headers.get_list("set-cookie")
            )
        finally:
            conn.close()
