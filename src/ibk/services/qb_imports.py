"""Stores QuickBooks list imports: analyze an upload, review the differences, then apply or discard."""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ibk.services import qb_lists
from ibk.services.iif import IifError, parse
from ibk.services.qb_lists import KIND_LABELS, SECTIONS, Change, ListItem

MAX_REFERENCE_LENGTH = 60
SUPPORTED_QB_VERSION = 34  # QuickBooks Desktop 2024


class QbImportError(ValueError):
    """A user-facing problem with an uploaded file."""


@dataclass
class ReviewRow:
    kind_label: str
    name: str
    active: bool
    state: str
    fields: tuple[str, ...]


@dataclass
class SectionReview:
    key: str
    title: str
    total: int = 0
    active: int = 0
    archived: int = 0
    new: int = 0
    changed: int = 0
    missing: int = 0
    rows: list[ReviewRow] = field(default_factory=list)


@dataclass
class ImportReview:
    id: int
    client_id: int
    reference: str
    file_name: str
    product: str
    version: str
    warning: str | None
    sections: list[SectionReview]


def _clean_reference(raw: str) -> str:
    reference = " ".join(raw.split())
    if not reference:
        raise QbImportError("Enter a reference name for this import.")
    if len(reference) > MAX_REFERENCE_LENGTH:
        raise QbImportError(f"Reference name must be {MAX_REFERENCE_LENGTH} characters or fewer.")
    return reference


def analyze_upload(
    conn: sqlite3.Connection,
    upload_dir: Path,
    max_bytes: int,
    client_id: int,
    reference: str,
    file_name: str,
    data: bytes,
) -> int:
    reference = _clean_reference(reference)
    if not data:
        raise QbImportError("The file is empty.")
    if len(data) > max_bytes:
        raise QbImportError(f"The file is larger than the {max_bytes // (1024 * 1024)} MB limit.")
    try:
        iif = parse(data)
    except IifError as exc:
        raise QbImportError(str(exc)) from exc
    if not qb_lists.has_lists(iif):
        if iif.rows("TRNS"):
            raise QbImportError(
                "This is a transaction export. Export the lists from QuickBooks as an IIF file instead."
            )
        raise QbImportError(
            "This does not look like a QuickBooks lists export (no accounts, customers, vendors, "
            "payment methods, or tax codes were found)."
        )

    items = qb_lists.extract_items(iif)
    stored_dir = upload_dir / "quickbooks"
    stored_dir.mkdir(parents=True, exist_ok=True)
    stored_path = stored_dir / f"{uuid.uuid4().hex}.iif"
    stored_path.write_bytes(data)

    payload = [
        {"kind": item.kind, "name": item.name, "active": item.active, "detail": item.detail}
        for item in items
    ]
    conn.execute(
        "UPDATE qb_imports SET status = 'discarded' WHERE client_id = ? AND status = 'pending'",
        (client_id,),
    )
    cursor = conn.execute(
        "INSERT INTO qb_imports (client_id, reference, file_name, stored_path, product, version, payload, status) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')",
        (
            client_id,
            reference,
            file_name or "upload.iif",
            str(stored_path),
            iif.header.get("PROD", ""),
            iif.header.get("VER", ""),
            json.dumps(payload),
        ),
    )
    conn.commit()
    return cursor.lastrowid


def _load_import(conn: sqlite3.Connection, client_id: int, import_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM qb_imports WHERE id = ? AND client_id = ?", (import_id, client_id)
    ).fetchone()
    if row is None:
        raise LookupError(import_id)
    return row


def _payload_items(row: sqlite3.Row) -> list[ListItem]:
    return [
        ListItem(entry["kind"], entry["name"], bool(entry["active"]), entry["detail"])
        for entry in json.loads(row["payload"])
    ]


def stored_items(conn: sqlite3.Connection, client_id: int) -> list[ListItem]:
    rows = conn.execute(
        "SELECT kind, name, active, detail FROM qb_list_items WHERE client_id = ?", (client_id,)
    )
    return [
        ListItem(row["kind"], row["name"], bool(row["active"]), json.loads(row["detail"]))
        for row in rows
    ]


def pending_import_id(conn: sqlite3.Connection, client_id: int) -> int | None:
    row = conn.execute(
        "SELECT id FROM qb_imports WHERE client_id = ? AND status = 'pending'", (client_id,)
    ).fetchone()
    return row["id"] if row else None


def latest_applied_date(conn: sqlite3.Connection, client_id: int) -> str | None:
    row = conn.execute(
        "SELECT MAX(applied_at) AS applied FROM qb_imports WHERE client_id = ? AND status = 'applied'",
        (client_id,),
    ).fetchone()
    if row["applied"] is None:
        return None
    moment = datetime.fromisoformat(row["applied"])
    return f"{moment:%b} {moment.day}, {moment.year}"


def review(conn: sqlite3.Connection, client_id: int, import_id: int) -> ImportReview:
    row = _load_import(conn, client_id, import_id)
    new_items = _payload_items(row)
    changes = qb_lists.compare(new_items, stored_items(conn, client_id))

    sections = []
    for key, title, kinds in SECTIONS:
        section = SectionReview(key=key, title=title)
        for change in changes:
            if change.kind not in kinds:
                continue
            _count(section, change)
            section.rows.append(
                ReviewRow(
                    KIND_LABELS.get(change.kind, change.kind),
                    change.name,
                    change.active,
                    change.state,
                    change.fields,
                )
            )
        section.rows.sort(key=lambda r: (r.state == "missing", r.name.lower()))
        sections.append(section)

    return ImportReview(
        id=row["id"],
        client_id=client_id,
        reference=row["reference"],
        file_name=row["file_name"],
        product=row["product"],
        version=row["version"],
        warning=_version_warning(row["version"], row["product"]),
        sections=sections,
    )


def _count(section: SectionReview, change: Change) -> None:
    if change.state == "missing":
        section.missing += 1
        return
    section.total += 1
    if change.active:
        section.active += 1
    else:
        section.archived += 1
    if change.state == "new":
        section.new += 1
    elif change.state == "changed":
        section.changed += 1


def _version_warning(version: str, product: str) -> str | None:
    number = qb_lists.qb_version_number(version)
    if number == SUPPORTED_QB_VERSION:
        return None
    shown = f"{product} {version}".strip() or "an unknown product"
    return (
        f"This file was exported from {shown}. IBK is built for QuickBooks Desktop 2024 "
        f"(version {SUPPORTED_QB_VERSION}). Check the differences carefully before applying."
    )


def apply_import(conn: sqlite3.Connection, client_id: int, import_id: int) -> None:
    row = _load_import(conn, client_id, import_id)
    if row["status"] != "pending":
        raise QbImportError("This import has already been applied or discarded.")
    for item in _payload_items(row):
        conn.execute(
            "INSERT INTO qb_list_items (client_id, kind, name, active, detail, source_import_id, imported_at) "
            "VALUES (?, ?, ?, ?, ?, ?, datetime('now')) "
            "ON CONFLICT (client_id, kind, name) DO UPDATE SET "
            "active = excluded.active, detail = excluded.detail, "
            "source_import_id = excluded.source_import_id, updated_at = datetime('now')",
            (client_id, item.kind, item.name, int(item.active), json.dumps(item.detail), import_id),
        )
    conn.execute(
        "UPDATE qb_imports SET status = 'applied', applied_at = datetime('now') WHERE id = ?",
        (import_id,),
    )
    conn.commit()


def discard_import(conn: sqlite3.Connection, client_id: int, import_id: int) -> None:
    row = _load_import(conn, client_id, import_id)
    if row["status"] == "pending":
        conn.execute("UPDATE qb_imports SET status = 'discarded' WHERE id = ?", (import_id,))
        conn.commit()
