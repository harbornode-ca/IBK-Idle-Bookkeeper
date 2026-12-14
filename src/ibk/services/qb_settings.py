"""QuickBooks list maintenance from Settings: counts, archive and activate, and adding items."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from ibk.services.qb_lists import KIND_LABELS, SECTIONS

ADDABLE = {
    "accounts": ("bank_account", "credit_account"),
    "customers": ("customer",),
    "expense_accounts": ("expense_account",),
    "payment_methods": ("payment_method",),
    "tax_codes": ("tax_code",),
    "vendors": ("vendor",),
}

SECTION_TITLES = {key: title for key, title, _ in SECTIONS}
SECTION_KINDS = {key: kinds for key, _, kinds in SECTIONS}
SECTION_KEYS = tuple(SECTION_KINDS)


class SettingsError(ValueError):
    pass


@dataclass
class SectionSummary:
    key: str
    title: str
    total: int
    active: int
    archived: int


@dataclass
class SettingsItem:
    id: int
    kind: str
    kind_label: str
    name: str
    active: bool
    imported_at: str
    default_expense_account: str = ""
    default_tax_code: str = ""


def _placeholders(count: int) -> str:
    return ", ".join("?" for _ in range(count))


def summary(conn: sqlite3.Connection, client_id: int) -> list[SectionSummary]:
    result = []
    for key, title, kinds in SECTIONS:
        row = conn.execute(
            "SELECT COUNT(*) AS total, COALESCE(SUM(active), 0) AS active FROM qb_list_items "
            f"WHERE client_id = ? AND kind IN ({_placeholders(len(kinds))})",
            (client_id, *kinds),
        ).fetchone()
        result.append(SectionSummary(key, title, row["total"], row["active"], row["total"] - row["active"]))
    return result


def items(conn: sqlite3.Connection, client_id: int, section: str) -> list[SettingsItem]:
    kinds = SECTION_KINDS[section]
    rows = conn.execute(
        f"SELECT id, kind, name, active, imported_at, default_expense_account, "
        f"default_tax_code FROM qb_list_items "
        f"WHERE client_id = ? AND kind IN ({_placeholders(len(kinds))}) ORDER BY kind, name COLLATE NOCASE",
        (client_id, *kinds),
    ).fetchall()
    return [
        SettingsItem(
            row["id"],
            row["kind"],
            KIND_LABELS.get(row["kind"], row["kind"]),
            row["name"],
            bool(row["active"]),
            (row["imported_at"] or "")[:10],
            row["default_expense_account"] or "",
            row["default_tax_code"] or "",
        )
        for row in rows
    ]


def add_item(conn: sqlite3.Connection, client_id: int, section: str, name: str, extra: str = "") -> None:
    if section not in ADDABLE:
        raise SettingsError("Items cannot be added to this list.")
    cleaned = " ".join(name.split())
    if not cleaned:
        raise SettingsError("Enter a name.")
    if len(cleaned) > 120:
        raise SettingsError("Names must be 120 characters or fewer.")

    kind = ADDABLE[section][0]
    detail: dict[str, str] = {}
    if section == "accounts":
        if extra not in ("bank", "credit"):
            raise SettingsError("Choose whether the account is a bank or credit account.")
        kind = "bank_account" if extra == "bank" else "credit_account"
        detail = {"qb_type": "BANK" if extra == "bank" else "CCARD"}
    elif section == "tax_codes":
        cleaned = cleaned.upper()
        if len(cleaned) > 10:
            raise SettingsError("Tax codes must be 10 characters or fewer.")
        detail = {"description": extra}

    try:
        conn.execute(
            "INSERT INTO qb_list_items (client_id, kind, name, active, detail, imported_at) "
            "VALUES (?, ?, ?, 1, ?, datetime('now'))",
            (client_id, kind, cleaned, json.dumps(detail)),
        )
    except sqlite3.IntegrityError as exc:
        raise SettingsError(f'“{cleaned}” is already in this list.') from exc
    conn.commit()


def set_active(conn: sqlite3.Connection, client_id: int, item_id: int, active: bool) -> None:
    cursor = conn.execute(
        "UPDATE qb_list_items SET active = ?, updated_at = datetime('now') WHERE id = ? AND client_id = ?",
        (int(active), item_id, client_id),
    )
    if cursor.rowcount == 0:
        raise LookupError(item_id)
    conn.commit()


def set_vendor_defaults(
    conn: sqlite3.Connection,
    client_id: int,
    item_id: int,
    expense_account: str,
    tax_code: str,
) -> None:
    """Sets (or clears, with blank values) a vendor's default expense account and tax code."""

    from ibk.services.transactions import load_lists

    row = conn.execute(
        "SELECT kind FROM qb_list_items WHERE id = ? AND client_id = ?", (item_id, client_id)
    ).fetchone()
    if row is None:
        raise LookupError(item_id)
    if row["kind"] != "vendor":
        raise SettingsError("Defaults can only be set for vendors.")
    lists = load_lists(conn, client_id)
    values = {
        "expense_account": expense_account.strip(),
        "tax_code": tax_code.strip(),
    }
    labels = {
        "expense_account": "Default expense account",
        "tax_code": "Default tax code",
    }
    for kind, value in values.items():
        if value and lists.entry(kind, value) is None:
            raise SettingsError(f"“{value}” is not in the {labels[kind].lower()} list.")
    conn.execute(
        "UPDATE qb_list_items SET default_expense_account = ?, "
        "default_tax_code = ?, updated_at = datetime('now') WHERE id = ? AND client_id = ?",
        (values["expense_account"], values["tax_code"], item_id, client_id),
    )
    conn.commit()


_DEFAULT_COLUMNS = {
    "expense_account": "default_expense_account",
    "tax_code": "default_tax_code",
}
_DEFAULT_LABELS = {
    "expense_account": "default expense account",
    "tax_code": "default tax code",
}


def set_vendor_default_if_blank(
    conn: sqlite3.Connection,
    client_id: int,
    vendor_name: str,
    field: str,
    value: str,
) -> tuple[bool, dict[str, str]]:
    """Sets one vendor default only if that field is still blank. Returns (applied, current defaults).

    Used by the review page's "save as default?" prompt, so a stale page can never overwrite a default
    that has since been set in Settings.
    """

    from ibk.services.transactions import load_lists

    if field not in _DEFAULT_COLUMNS:
        raise SettingsError("Unknown default field.")
    cleaned = value.strip()
    if not cleaned:
        raise SettingsError("Choose a value to save as the default.")
    row = conn.execute(
        "SELECT id, default_expense_account, default_tax_code FROM qb_list_items "
        "WHERE client_id = ? AND kind = 'vendor' AND name = ?",
        (client_id, vendor_name),
    ).fetchone()
    if row is None:
        raise LookupError(vendor_name)
    current = {
        "expense_account": row["default_expense_account"] or "",
        "tax_code": row["default_tax_code"] or "",
    }
    if current[field]:
        return False, current
    if load_lists(conn, client_id).entry(field, cleaned) is None:
        raise SettingsError(f"“{cleaned}” is not in the {_DEFAULT_LABELS[field]} list.")
    column = _DEFAULT_COLUMNS[field]
    cursor = conn.execute(
        f"UPDATE qb_list_items SET {column} = ?, updated_at = datetime('now') "
        f"WHERE id = ? AND {column} = ''",
        (cleaned, row["id"]),
    )
    conn.commit()
    if cursor.rowcount == 0:
        return False, current
    current[field] = cleaned
    return True, current


def section_of(conn: sqlite3.Connection, client_id: int, item_id: int) -> str:
    row = conn.execute(
        "SELECT kind FROM qb_list_items WHERE id = ? AND client_id = ?", (item_id, client_id)
    ).fetchone()
    if row is None:
        raise LookupError(item_id)
    for key, kinds in SECTION_KINDS.items():
        if row["kind"] in kinds:
            return key
    raise LookupError(item_id)
