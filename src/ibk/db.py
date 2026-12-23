from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def init_db(path: Path) -> None:
    """Create or upgrade the database schema."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as conn:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(statement_transactions)")}
        if "confirmed" not in columns:
            conn.execute(
                "ALTER TABLE statement_transactions ADD COLUMN confirmed INTEGER NOT NULL DEFAULT 0 "
                "CHECK (confirmed IN (0, 1))"
            )
            # Rows in already reviewed/exported statements were implicitly confirmed by
            # the previous review workflow; preserve that state during the upgrade.
            conn.execute(
                "UPDATE statement_transactions SET confirmed = 1 WHERE statement_id IN "
                "(SELECT id FROM statements WHERE status IN ('reviewed', 'completed'))"
            )
        conn.commit()
