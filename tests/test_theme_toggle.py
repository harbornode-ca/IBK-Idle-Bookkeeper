from fastapi.testclient import TestClient

from conftest import prepare_authenticated_client
from ibk.app import create_app
from ibk.config import load_config


def test_theme_toggle_and_early_theme_script_on_login_and_signed_in_pages(write_config, tmp_path):
    path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    app = create_app(load_config(path))
    with TestClient(app) as client:
        login = client.get("/login")
        assert login.status_code == 200
        assert 'data-theme-toggle' in login.text
        assert 'class="icon-button theme-toggle"' in login.text
        assert 'ibk-theme' in login.text
        assert 'prefers-color-scheme: dark' in login.text
        assert 'root.dataset.themePreference' in login.text
        assert login.text.index('prefers-color-scheme: dark') < login.text.index('css/app.css')

        prepare_authenticated_client(client, path)
        home = client.get("/")
        assert home.status_code == 200
        assert 'data-theme-toggle' in home.text
        assert 'class="icon-button theme-toggle"' in home.text
        assert home.text.index('data-theme-toggle') < home.text.index('action="/logout"')
