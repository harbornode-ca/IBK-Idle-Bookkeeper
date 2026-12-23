import sqlite3
import zipfile

import pytest

from ibk.db import IncompatibleDatabaseError, connect, init_db


def test_init_db_creates_current_schema_and_is_idempotent(tmp_path):
    db = tmp_path / "ibk.db"
    init_db(db)
    init_db(db)

    conn = sqlite3.connect(db)
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert {
        "app_meta",
        "users",
        "workspaces",
        "workspace_memberships",
        "auth_sessions",
        "admin_audit_log",
        "clients",
        "qb_imports",
        "qb_list_items",
        "statement_keywords",
        "match_rules",
        "statements",
        "statement_transactions",
        "ai_match_cache",
    } <= tables
    assert "schema_migrations" not in tables
    assert "text_embeddings" not in tables


def test_schema_contains_only_current_columns(tmp_path):
    db = tmp_path / "ibk.db"
    init_db(db)

    conn = sqlite3.connect(db)
    txn_cols = {row[1] for row in conn.execute("PRAGMA table_info(statement_transactions)")}
    item_cols = {row[1] for row in conn.execute("PRAGMA table_info(qb_list_items)")}
    user_cols = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    version = conn.execute(
        "SELECT value FROM app_meta WHERE key = 'schema_version'"
    ).fetchone()[0]
    conn.close()

    assert version == "3"
    assert "must_change_password" in user_cols
    assert "tax_code" in txn_cols
    assert "tax_rate" not in txn_cols
    assert "payment_method" not in txn_cols
    assert "auto_fields" in txn_cols
    assert "confirmed" in txn_cols
    assert "default_tax_code" in item_cols
    assert "default_tax_rate" not in item_cols
    assert "default_payment_method" not in item_cols


def test_init_db_upgrades_v2_database_in_place(tmp_path):
    db = tmp_path / "ibk.db"
    init_db(db)
    conn = sqlite3.connect(db)
    conn.execute("ALTER TABLE users DROP COLUMN must_change_password")
    conn.execute("UPDATE app_meta SET value = '2' WHERE key = 'schema_version'")
    conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('user@example.com', 'hash')"
    )
    conn.commit()
    conn.close()

    init_db(db)

    conn = sqlite3.connect(db)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
        version = conn.execute(
            "SELECT value FROM app_meta WHERE key = 'schema_version'"
        ).fetchone()[0]
        user = conn.execute(
            "SELECT email, must_change_password FROM users WHERE email = 'user@example.com'"
        ).fetchone()
    finally:
        conn.close()
    assert "must_change_password" in columns
    assert version == "3"
    assert user == ("user@example.com", 0)


def test_init_db_archives_and_rejects_old_database_without_migrating(tmp_path):
    db = tmp_path / "old.db"
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    (uploads / "statement.pdf").write_bytes(b"old statement")
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE clients (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
    conn.execute("INSERT INTO clients (name) VALUES ('Old Client')")
    conn.commit()
    conn.close()

    with pytest.raises(IncompatibleDatabaseError, match="existing data is not migrated"):
        init_db(db, uploads)
    with pytest.raises(IncompatibleDatabaseError, match="existing data is not migrated"):
        init_db(db, uploads)

    conn = sqlite3.connect(db)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(clients)")}
    client_name = conn.execute("SELECT name FROM clients").fetchone()[0]
    conn.close()
    assert "workspace_id" not in columns
    assert client_name == "Old Client"

    archives = list((tmp_path / "backups").glob("ibk-pre-workspaces-*.zip"))
    assert len(archives) == 1
    with zipfile.ZipFile(archives[0]) as archive:
        assert "database/ibk.db" in archive.namelist()
        assert "uploads/statement.pdf" in archive.namelist()
        assert b"old statement" == archive.read("uploads/statement.pdf")
        snapshot = tmp_path / "snapshot.db"
        snapshot.write_bytes(archive.read("database/ibk.db"))
        with sqlite3.connect(snapshot) as backup_conn:
            assert backup_conn.execute("SELECT name FROM clients").fetchone()[0] == "Old Client"


def test_clients_name_is_unique_case_insensitive(tmp_path):
    db = tmp_path / "ibk.db"
    init_db(db)
    conn = sqlite3.connect(db)
    workspace_id = conn.execute("INSERT INTO workspaces (name) VALUES ('Workspace')").lastrowid
    conn.execute("INSERT INTO clients (workspace_id, name) VALUES (?, 'Sample Name')", (workspace_id,))
    try:
        conn.execute("INSERT INTO clients (workspace_id, name) VALUES (?, 'sample name')", (workspace_id,))
        raised = False
    except sqlite3.IntegrityError:
        raised = True
    finally:
        conn.close()
    assert raised


def test_connect_uses_wal_and_long_busy_timeout(tmp_path):
    db = tmp_path / "wal.db"
    init_db(db)
    conn = connect(db)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] >= 30000
    finally:
        conn.close()
