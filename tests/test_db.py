import sqlite3

from ibk.db import connect, init_db


def test_init_db_creates_current_schema_and_is_idempotent(tmp_path):
    db = tmp_path / "ibk.db"
    init_db(db)
    init_db(db)

    conn = sqlite3.connect(db)
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert {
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
    conn.close()

    assert "tax_code" in txn_cols
    assert "tax_rate" not in txn_cols
    assert "payment_method" not in txn_cols
    assert "auto_fields" in txn_cols
    assert "default_tax_code" in item_cols
    assert "default_tax_rate" not in item_cols
    assert "default_payment_method" not in item_cols


def test_clients_name_is_unique_case_insensitive(tmp_path):
    db = tmp_path / "ibk.db"
    init_db(db)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO clients (name) VALUES ('Sample Name')")
    try:
        conn.execute("INSERT INTO clients (name) VALUES ('sample name')")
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
