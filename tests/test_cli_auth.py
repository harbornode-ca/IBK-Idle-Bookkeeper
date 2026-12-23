import re

import pytest

from ibk.cli import main
from ibk.config import load_config
from ibk.db import connect
from ibk.services.auth import authenticate


@pytest.fixture(autouse=True)
def clear_admin_env(monkeypatch):
    monkeypatch.delenv("IBK_ADMIN_EMAIL", raising=False)


@pytest.fixture
def no_server(monkeypatch):
    calls = []
    monkeypatch.setattr("ibk.cli.uvicorn.run", lambda *args, **kwargs: calls.append((args, kwargs)))
    return calls


def _config_path(write_config, tmp_path):
    return write_config(f'[general]\ndatabase-dir = "{tmp_path / "data"}"\n')


def _printed_password(output: str) -> str:
    match = re.search(r"Temporary password: (\S+)", output)
    assert match, output
    return match.group(1)


def test_cli_flag_bootstraps_admin_with_temporary_password(write_config, tmp_path, capsys, no_server):
    config_path = _config_path(write_config, tmp_path)
    assert main(["--config", str(config_path), "--admin-email", "admin@example.com"]) == 0
    assert len(no_server) == 1
    password = _printed_password(capsys.readouterr().out)

    config = load_config(config_path)
    conn = connect(config.database_path)
    try:
        user = authenticate(conn, "ADMIN@example.com", password)
        assert user is not None
        assert user.is_platform_admin
        assert user.must_change_password
    finally:
        conn.close()


def test_cli_refuses_admin_email_after_bootstrap(write_config, tmp_path, capsys, no_server):
    config_path = _config_path(write_config, tmp_path)
    assert main(["--config", str(config_path), "--admin-email", "admin@example.com"]) == 0
    capsys.readouterr()

    assert main(["--config", str(config_path), "--admin-email", "other@example.com"]) == 2
    captured = capsys.readouterr()
    assert "already exists" in captured.err
    assert len(no_server) == 1


def test_cli_bootstraps_from_environment_and_ignores_it_afterward(
    write_config, tmp_path, monkeypatch, capsys, no_server
):
    config_path = _config_path(write_config, tmp_path)
    monkeypatch.setenv("IBK_ADMIN_EMAIL", "admin@example.com")
    assert main(["--config", str(config_path)]) == 0
    password = _printed_password(capsys.readouterr().out)
    assert len(no_server) == 1

    config = load_config(config_path)
    conn = connect(config.database_path)
    try:
        assert authenticate(conn, "admin@example.com", password)
    finally:
        conn.close()

    assert main(["--config", str(config_path)]) == 0
    assert "ignoring IBK_ADMIN_EMAIL" in capsys.readouterr().out
    assert len(no_server) == 2


def test_cli_flag_takes_precedence_over_environment(write_config, tmp_path, monkeypatch, capsys, no_server):
    config_path = _config_path(write_config, tmp_path)
    monkeypatch.setenv("IBK_ADMIN_EMAIL", "env@example.com")
    assert main(["--config", str(config_path), "--admin-email", "flag@example.com"]) == 0
    capsys.readouterr()

    config = load_config(config_path)
    conn = connect(config.database_path)
    try:
        assert conn.execute("SELECT email FROM users WHERE is_platform_admin = 1").fetchone()[0] == "flag@example.com"
    finally:
        conn.close()


def test_cli_rejects_invalid_admin_email(write_config, tmp_path, capsys, no_server):
    config_path = _config_path(write_config, tmp_path)
    assert main(["--config", str(config_path), "--admin-email", "not-an-email"]) == 2
    assert "valid email" in capsys.readouterr().err
    assert no_server == []


def test_cli_resets_password_and_clears_forced_change(write_config, tmp_path, monkeypatch, capsys, no_server):
    config_path = _config_path(write_config, tmp_path)
    assert main(["--config", str(config_path), "--admin-email", "admin@example.com"]) == 0
    capsys.readouterr()

    prompts = iter(["Reset-admin-password-123!", "Reset-admin-password-123!"])
    monkeypatch.setattr("getpass.getpass", lambda _prompt: next(prompts))
    assert main(["--config", str(config_path), "reset-password", "admin@example.com"]) == 0
    assert "Updated password" in capsys.readouterr().out

    config = load_config(config_path)
    conn = connect(config.database_path)
    try:
        user = authenticate(conn, "admin@example.com", "Reset-admin-password-123!")
        assert user is not None
        assert not user.must_change_password
    finally:
        conn.close()
