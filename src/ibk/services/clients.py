from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from ibk.services import keywords

MAX_NAME_LENGTH = 120


class ClientError(ValueError):
    """A user-facing problem with client input."""


class ClientNotFound(LookupError):
    pass


@dataclass(frozen=True)
class Client:
    id: int
    name: str
    status: str

    @property
    def is_archived(self) -> bool:
        return self.status == "archived"


def clean_name(raw: str) -> str:
    name = " ".join(raw.split())
    if not name:
        raise ClientError("Enter a client name.")
    if len(name) > MAX_NAME_LENGTH:
        raise ClientError(f"Client name must be {MAX_NAME_LENGTH} characters or fewer.")
    return name


def _row_to_client(row: sqlite3.Row) -> Client:
    return Client(id=row["id"], name=row["name"], status=row["status"])


def get_client(conn: sqlite3.Connection, client_id: int) -> Client:
    row = conn.execute(
        "SELECT id, name, status FROM clients WHERE id = ?", (client_id,)
    ).fetchone()
    if row is None:
        raise ClientNotFound(client_id)
    return _row_to_client(row)


def list_clients(conn: sqlite3.Connection, include_archived: bool) -> list[Client]:
    sql = "SELECT id, name, status FROM clients"
    if not include_archived:
        sql += " WHERE status = 'active'"
    sql += " ORDER BY name COLLATE NOCASE"
    return [_row_to_client(row) for row in conn.execute(sql)]


def archived_count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM clients WHERE status = 'archived'").fetchone()[0]


def _duplicate_error(name: str) -> ClientError:
    return ClientError(f'A client named "{name}" already exists.')


def create_client(conn: sqlite3.Connection, raw_name: str) -> Client:
    name = clean_name(raw_name)
    try:
        cursor = conn.execute("INSERT INTO clients (name) VALUES (?)", (name,))
    except sqlite3.IntegrityError as exc:
        raise _duplicate_error(name) from exc
    client_id = cursor.lastrowid
    keywords.seed_defaults(conn, client_id)
    conn.commit()
    return get_client(conn, client_id)


def rename_client(conn: sqlite3.Connection, client_id: int, raw_name: str) -> Client:
    get_client(conn, client_id)
    name = clean_name(raw_name)
    try:
        conn.execute(
            "UPDATE clients SET name = ?, updated_at = datetime('now') WHERE id = ?",
            (name, client_id),
        )
    except sqlite3.IntegrityError as exc:
        raise _duplicate_error(name) from exc
    conn.commit()
    return get_client(conn, client_id)


def set_status(conn: sqlite3.Connection, client_id: int, status: str) -> Client:
    if status not in ("active", "archived"):
        raise ValueError(f"Unknown client status: {status}")
    get_client(conn, client_id)
    conn.execute(
        "UPDATE clients SET status = ?, updated_at = datetime('now') WHERE id = ?",
        (status, client_id),
    )
    conn.commit()
    return get_client(conn, client_id)
