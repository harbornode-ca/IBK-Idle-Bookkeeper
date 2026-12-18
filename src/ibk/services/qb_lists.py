"""Maps QuickBooks IIF list records to IBK list items and compares them with stored items."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ibk.services.iif import IifFile

LIST_TAGS = ("ACCNT", "CUST", "VEND", "PAYMETH", "SALESTAXCODE")

# Sections in the order the import and settings pages show them.
SECTIONS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("accounts", "Accounts", ("bank_account", "credit_account")),
    ("customers", "Customers", ("customer",)),
    ("expense_accounts", "Expense Accounts", ("expense_account",)),
    ("payment_methods", "Payment Methods", ("payment_method",)),
    ("tax_codes", "Tax Codes", ("tax_code", "tax_rate")),
    ("vendors", "Vendors", ("vendor",)),
)

KIND_LABELS = {
    "bank_account": "Bank account",
    "credit_account": "Credit account",
    "expense_account": "Expense account",
    "customer": "Customer",
    "vendor": "Vendor",
    "payment_method": "Payment method",
    "tax_code": "Tax code",
    "tax_rate": "Tax rate",
}

DETAIL_LABELS = {
    "qb_type": "Type",
    "account_number": "Number",
    "description": "Description",
    "company": "Company",
    "email": "Email",
    "terms": "Terms",
    "tax_code": "Tax code",
    "vendor_type": "Vendor type",
    "taxable": "Taxable",
    "rate": "Rate",
    "side": "Applies to",
    "agency": "Tax agency",
    "account": "Account",
}

ACCOUNT_KINDS = {"BANK": "bank_account", "CCARD": "credit_account", "EXP": "expense_account"}


@dataclass(frozen=True)
class ListItem:
    kind: str
    name: str
    active: bool
    detail: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Change:
    kind: str
    name: str
    state: str  # "new", "changed", "unchanged", "missing"
    active: bool
    fields: tuple[str, ...] = ()


def has_lists(iif: IifFile) -> bool:
    return any(iif.rows(tag) for tag in LIST_TAGS)


def qb_version_number(version: str) -> int | None:
    match = re.search(r"(\d+)", version)
    return int(match.group(1)) if match else None


def extract_items(iif: IifFile) -> list[ListItem]:
    """QuickBooks marks inactive list entries with HIDDEN=Y. Those are kept as archived."""
    items: dict[tuple[str, str], ListItem] = {}

    def add(kind: str, record: dict[str, str], detail: dict[str, str]) -> None:
        name = record.get("NAME", "").strip()
        key = (kind, name)
        if name and key not in items:
            items[key] = ListItem(kind, name, record.get("HIDDEN", "") != "Y", detail)

    for record in iif.rows("ACCNT"):
        kind = ACCOUNT_KINDS.get(record.get("ACCNTTYPE", ""))
        if kind is None:
            continue
        detail = {"account_number": record.get("ACCNUM", ""), "description": record.get("DESC", "")}
        if kind != "expense_account":
            detail["qb_type"] = record["ACCNTTYPE"]
        add(kind, record, detail)

    for record in iif.rows("CUST"):
        add("customer", record, {
            "company": record.get("COMPANYNAME", ""),
            "email": record.get("EMAIL", ""),
            "terms": record.get("TERMS", ""),
            "tax_code": record.get("SALESTAXCODE", ""),
        })

    for record in iif.rows("VEND"):
        add("vendor", record, {
            "company": record.get("COMPANYNAME", ""),
            "email": record.get("EMAIL", ""),
            "terms": record.get("TERMS", ""),
            "vendor_type": record.get("VTYPE", ""),
        })

    for record in iif.rows("PAYMETH"):
        add("payment_method", record, {})

    for record in iif.rows("SALESTAXCODE"):
        record = {**record, "NAME": record.get("CODE", "")}
        add("tax_code", record, {"description": record.get("DESC", ""), "taxable": record.get("TAXABLE", "")})

    for record in iif.rows("INVITEM"):
        rate = record.get("PRICE", "")
        if record.get("INVITEMTYPE") != "COMPTAX" or not rate.endswith("%"):
            continue
        name = record.get("NAME", "")
        if "On Sales" in name:
            side = "Sales"
        elif "On Purchase" in name or "ITC" in name or "*" in name:
            side = "Purchase"
        else:
            continue
        add("tax_rate", record, {
            "rate": rate.rstrip("%"),
            "side": side,
            "agency": record.get("TAXVEND", ""),
            "account": record.get("ACCNT", ""),
        })

    return list(items.values())


def compare(new_items: list[ListItem], stored: list[ListItem]) -> list[Change]:
    stored_by_key = {(item.kind, item.name): item for item in stored}
    new_keys = {(item.kind, item.name) for item in new_items}
    changes: list[Change] = []

    for item in new_items:
        old = stored_by_key.get((item.kind, item.name))
        if old is None:
            changes.append(Change(item.kind, item.name, "new", item.active))
            continue
        fields = _field_changes(old, item)
        changes.append(Change(item.kind, item.name, "changed" if fields else "unchanged", item.active, fields))

    for item in stored:
        if (item.kind, item.name) not in new_keys:
            changes.append(Change(item.kind, item.name, "missing", item.active))

    return changes


def _field_changes(old: ListItem, new: ListItem) -> tuple[str, ...]:
    fields = []
    if old.active != new.active:
        fields.append(f"Status: {_status(old.active)} → {_status(new.active)}")
    for key in sorted(set(old.detail) | set(new.detail)):
        before, after = old.detail.get(key, ""), new.detail.get(key, "")
        if before != after:
            label = DETAIL_LABELS.get(key, key)
            fields.append(f"{label}: {before or '(blank)'} → {after or '(blank)'}")
    return tuple(fields)


def _status(active: bool) -> str:
    return "Active" if active else "Archived"
