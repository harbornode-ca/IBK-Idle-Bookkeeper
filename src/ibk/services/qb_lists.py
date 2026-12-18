"""Maps QuickBooks IIF list records to IBK list items and compares them with stored items."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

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
    "members": "Tax items",
    "purchase_tax_item": "Purchase tax item",
}

ACCOUNT_KINDS = {"BANK": "bank_account", "CCARD": "credit_account", "EXP": "expense_account"}


def _tax_side(record: dict[str, str]) -> str | None:
    """Sales/purchase side of a COMPTAX item, from its description as well as its name."""

    text = f"{record.get('NAME', '')} {record.get('DESC', '')}".lower()
    if text.startswith("summary"):
        return None  # QuickBooks' hidden summary items are not usable tax rates.
    if (
        "on purchase" in text
        or "purchases" in text
        or "input tax credit" in text
        or "itc" in text
        or "*" in text
    ):
        return "Purchase"
    if "on sales" in text or " on sale" in text:
        return "Sales"
    return None


def _tax_groups(iif: IifFile) -> list[dict]:
    """Rebuild STAX ... ENDTAX blocks from the IIF's file order."""

    groups: list[dict] = []
    current: dict | None = None
    for tag, record in iif.ordered:
        if tag == "ENDTAX":
            if current is not None:
                groups.append(current)
                current = None
            continue
        if tag != "INVITEM":
            continue
        if record.get("INVITEMTYPE") == "STAX":
            if current is not None:
                groups.append(current)
            current = {
                "name": record.get("NAME", "").strip(),
                "desc": record.get("DESC", ""),
                "active": record.get("HIDDEN", "") != "Y",
                "members": [],
            }
        elif current is not None and record.get("INVITEMTYPE") == "COMPTAX":
            name = record.get("NAME", "").strip()
            if name and name not in current["members"]:
                current["members"].append(name)
    if current is not None:
        groups.append(current)
    return groups


def _group_side(group: dict) -> str:
    text = f"{group.get('name', '')} {group.get('desc', '')}".lower()
    if "purchase" in text:
        return "Purchase"
    if "sale" in text:
        return "Sales"
    return ""


def _tax_prefixes(text: str) -> set[str]:
    lower = text.lower()
    return {prefix for prefix in ("GST", "HST", "PST") if prefix.lower() in lower}


def _code_kinds(code: str, description: str) -> list[str]:
    """Tax components a code stands for; ZERO marks a zero-rated code."""

    text = description.lower()
    if code in (".", "E") or "exempt" in text or "not used" in text:
        return []
    if code == "Z" or "zero" in text:
        return ["ZERO"]
    if "standard" in text or code == "S":
        return ["GST", "PST"]
    if "hst" in text or code == "H":
        return ["HST"]
    if "gst" in text or code == "G":
        return ["GST"]
    if "pst" in text or code == "P":
        return ["PST"]
    return []


def _purchase_tax_item(code: str, description: str, groups: list[dict], rates: dict[str, dict]) -> str:
    """Pick the purchase tax item (COMPTAX or STAX group) used by a sales tax code."""

    kinds = _code_kinds(code, description)
    if not kinds:
        return ""
    zero = kinds == ["ZERO"]

    def rate_of(name: str) -> Decimal | None:
        detail = rates.get(name)
        if detail is None or detail.get("side") != "Purchase":
            return None
        try:
            return Decimal(detail.get("rate", ""))
        except InvalidOperation:
            return None

    group_matches: list[tuple[int, str]] = []
    for group in groups:
        members = [(name, rate_of(name)) for name in group.get("members", [])]
        members = [(name, rate) for name, rate in members if rate is not None]
        if not members or group.get("side") != "Purchase":
            continue
        prefixes = set().union(*(_tax_prefixes(name) for name, _ in members))
        all_zero = all(rate == 0 for _, rate in members)
        if zero:
            if not all_zero or not prefixes:
                continue
            score = 0
        else:
            if all_zero or prefixes != set(kinds):
                continue
            score = 0
        group_matches.append((score, group["name"]))
    if group_matches:
        return min(group_matches)[1]

    item_matches: list[tuple[int, str]] = []
    for name in rates:
        rate = rate_of(name)
        if rate is None:
            continue
        prefixes = _tax_prefixes(name)
        if zero:
            if rate != 0 or not prefixes:
                continue
            score = 0
        else:
            if rate <= 0 or not set(kinds).issubset(prefixes):
                continue
            score = 0 if prefixes == set(kinds) else 1
        item_matches.append((score, name))
    return min(item_matches)[1] if item_matches else ""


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

    rates: dict[str, dict] = {}
    for record in iif.rows("INVITEM"):
        rate = record.get("PRICE", "")
        if record.get("INVITEMTYPE") != "COMPTAX" or not rate.endswith("%"):
            continue
        side = _tax_side(record)
        if side is None:
            continue
        name = record.get("NAME", "").strip()
        if not name:
            continue
        detail = {
            "rate": rate.rstrip("%"),
            "side": side,
            "agency": record.get("TAXVEND", ""),
            "account": record.get("ACCNT", ""),
        }
        rates[name] = detail
        add("tax_rate", record, detail)

    groups: list[dict] = []
    for group in _tax_groups(iif):
        group["side"] = _group_side(group)
        total = Decimal(0)
        found = False
        for member in group["members"]:
            detail = rates.get(member)
            if detail is None or detail.get("side") != group["side"]:
                continue
            try:
                total += Decimal(detail["rate"])
                found = True
            except InvalidOperation:
                continue
        if not found or not group["name"]:
            continue
        group["rate"] = str(total)
        detail = {
            "rate": group["rate"],
            "side": group["side"],
            "members": group["members"],
            "account": "",
        }
        add("tax_rate", {"NAME": group["name"], "HIDDEN": "N" if group["active"] else "Y"}, detail)
        groups.append(group)

    for record in iif.rows("SALESTAXCODE"):
        code = record.get("CODE", "").strip()
        description = record.get("DESC", "")
        record = {**record, "NAME": code}
        add("tax_code", record, {
            "description": description,
            "taxable": record.get("TAXABLE", ""),
            "purchase_tax_item": _purchase_tax_item(code, description, groups, rates),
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
            fields.append(f"{label}: {_display(before)} → {_display(after)}")
    return tuple(fields)


def _display(value) -> str:
    if isinstance(value, (list, tuple)):
        return ", ".join(str(item) for item in value) or "(blank)"
    return str(value) or "(blank)"


def _status(active: bool) -> str:
    return "Active" if active else "Archived"
