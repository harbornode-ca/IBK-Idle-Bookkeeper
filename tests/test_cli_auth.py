from ibk.cli import main
from ibk.config import load_config
from ibk.db import connect
from ibk.services.auth import authenticate


def test_cli_bootstraps_and_resets_platform_admin(write_config, tmp_path, monkeypatch, capsys):
    config_path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    prompts = iter(
        [
            "first-admin-password-123",
            "first-admin-password-123",
            "reset-admin-password-123",
            "reset-admin-password-123",
        ]
    )
    monkeypatch.setattr("getpass.getpass", lambda _prompt: next(prompts))

    assert main(["--config", str(config_path), "create-admin", "admin@example.com"]) == 0
    assert "Created platform administrator" in capsys.readouterr().out

    config = load_config(config_path)
    conn = connect(config.database_path)
    try:
        assert authenticate(conn, "ADMIN@example.com", "first-admin-password-123")
    finally:
        conn.close()

    assert main(["--config", str(config_path), "reset-password", "admin@example.com"]) == 0
    assert "Updated password" in capsys.readouterr().out
    conn = connect(config.database_path)
    try:
        assert authenticate(conn, "admin@example.com", "reset-admin-password-123")
        assert authenticate(conn, "admin@example.com", "first-admin-password-123") is None
    finally:
        conn.close()


def test_cli_refuses_to_create_a_second_platform_admin(write_config, tmp_path, monkeypatch):
    config_path = write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')
    prompts = iter(["initial-admin-password-123", "initial-admin-password-123"])
    monkeypatch.setattr("getpass.getpass", lambda _prompt: next(prompts))
    assert main(["--config", str(config_path), "create-admin", "admin@example.com"]) == 0
    assert main(["--config", str(config_path), "create-admin", "other@example.com"]) == 2
