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
    workspace_id: int
    workspace_name: str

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
    return Client(
        id=row["id"],
        name=row["name"],
        status=row["status"],
        workspace_id=row["workspace_id"],
        workspace_name=row["workspace_name"],
    )


def get_client(conn: sqlite3.Connection, client_id: int) -> Client:
    row = conn.execute(
        "SELECT c.id, c.name, c.status, c.workspace_id, w.name AS workspace_name "
        "FROM clients c JOIN workspaces w ON w.id = c.workspace_id WHERE c.id = ?",
        (client_id,),
    ).fetchone()
    if row is None:
        raise ClientNotFound(client_id)
    return _row_to_client(row)


def list_clients(
    conn: sqlite3.Connection,
    include_archived: bool,
    workspace_ids: list[int] | None = None,
) -> list[Client]:
    clauses = []
    params: list[object] = []
    if not include_archived:
        clauses.append("c.status = 'active'")
    if workspace_ids is not None:
        if not workspace_ids:
            return []
        clauses.append(f"c.workspace_id IN ({','.join('?' for _ in workspace_ids)})")
        params.extend(workspace_ids)
    sql = (
        "SELECT c.id, c.name, c.status, c.workspace_id, w.name AS workspace_name "
        "FROM clients c JOIN workspaces w ON w.id = c.workspace_id"
    )
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY w.name COLLATE NOCASE, c.name COLLATE NOCASE"
    return [_row_to_client(row) for row in conn.execute(sql, params)]


def archived_count(conn: sqlite3.Connection, workspace_ids: list[int] | None = None) -> int:
    sql = "SELECT COUNT(*) FROM clients WHERE status = 'archived'"
    params: list[object] = []
    if workspace_ids is not None:
        if not workspace_ids:
            return 0
        sql += f" AND workspace_id IN ({','.join('?' for _ in workspace_ids)})"
        params.extend(workspace_ids)
    return conn.execute(sql, params).fetchone()[0]


def _duplicate_error(name: str) -> ClientError:
    return ClientError(f'A client named "{name}" already exists.')


def create_client(conn: sqlite3.Connection, raw_name: str, workspace_id: int | None = None) -> Client:
    name = clean_name(raw_name)
    if workspace_id is None:
        workspaces = conn.execute("SELECT id FROM workspaces ORDER BY id").fetchall()
        if len(workspaces) != 1:
            raise ClientError("Choose a workspace for this client.")
        workspace_id = workspaces[0][0]
    try:
        cursor = conn.execute(
            "INSERT INTO clients (workspace_id, name) VALUES (?, ?)",
            (workspace_id, name),
        )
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
