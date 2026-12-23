"""Classifies statement transactions and checks them before they are saved or exported."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from ibk.services.keywords import contains_keyword, keyword_texts
from ibk.services.matching import AIBudgetExceeded, Matcher, Suggestion

TYPES = ("expense", "customer_payment", "deposit", "transfer")

ALLOWED_TYPES = {
    "bank": ("expense", "customer_payment", "deposit", "transfer"),
    "credit": ("expense", "transfer"),
}

TYPE_LABELS = {
    "expense": "Expense",
    "customer_payment": "Customer Payment",
    "deposit": "Deposit",
    "transfer": "Transfer/Payment",
}

# Fields each type owns. Changing a row's type clears the fields the new type does not use.
TYPE_FIELDS = {
    "expense": ("vendor", "expense_account", "tax_code"),
    "customer_payment": ("customer",),
    "deposit": (),
    "transfer": ("transfer_account", "direction"),
}
MATCHED_FIELDS = ("vendor", "customer", "expense_account", "tax_code", "transfer_account")

ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def type_label(txn_type: str, account_kind: str) -> str:
    if txn_type == "transfer" and account_kind == "credit":
        return "Payment"
    return TYPE_LABELS.get(txn_type, txn_type)


def type_options(account_kind: str) -> list[tuple[str, str]]:
    return [(t, type_label(t, account_kind)) for t in ALLOWED_TYPES[account_kind]]


@dataclass
class Classification:
    txn_type: str
    direction: str
    flags: list[str] = field(default_factory=list)


def classify(account_kind: str, amount_cents: int | None, description: str, lists: dict[str, list[str]]) -> Classification:
    flags: list[str] = []
    if amount_cents is None:
        flags.append("Amount is missing")
    is_payment = contains_keyword(description, lists["payment"])
    is_return = contains_keyword(description, lists["return"])
    is_deposit = contains_keyword(description, lists["deposit"])
    negative = amount_cents is not None and amount_cents < 0

    if account_kind == "bank":
        if is_payment and negative:
            txn_type = "transfer"
        elif negative:
            txn_type = "expense"
        elif is_deposit:
            txn_type = "deposit"
        else:
            txn_type = "customer_payment"
        if is_return and txn_type != "transfer":
            if negative:
                flags.append("Check: a purchase that mentions a return")
            else:
                txn_type = "expense"
    else:
        if is_payment and negative:
            txn_type = "transfer"
        else:
            txn_type = "expense"

    return Classification(txn_type, direction_for(account_kind, txn_type, amount_cents), flags)


def direction_for(account_kind: str, txn_type: str, amount_cents: int | None) -> str:
    """The direction a transfer needs from the account kind and amount sign; empty for other types."""
    if txn_type != "transfer":
        return ""
    if account_kind == "credit":
        return "receiving"
    return "sending" if amount_cents is not None and amount_cents < 0 else "receiving"


def fits_type(account_kind: str, txn_type: str, amount_cents: int | None) -> bool:
    """Whether a type is allowed on the account and fits the amount's sign."""
    if txn_type not in ALLOWED_TYPES[account_kind]:
        return False
    direction = direction_for(account_kind, txn_type, amount_cents)
    return sign_problem(account_kind, txn_type, direction, amount_cents) is None


def is_refund(account_kind: str, txn_type: str, amount_cents: int | None) -> bool:
    """An expense that moves money back to the statement account: money in on a bank, a credit on a card."""
    if txn_type != "expense" or amount_cents is None:
        return False
    if account_kind == "bank":
        return amount_cents > 0
    return amount_cents < 0


def sign_problem(account_kind: str, txn_type: str, direction: str, amount_cents: int | None) -> str | None:
    if amount_cents is None:
        return "Amount is missing."
    if amount_cents == 0:
        return "Amount cannot be zero."
    positive = amount_cents > 0
    if txn_type == "expense":
        return None  # either sign is valid: a refund is an expense with the reverse sign
    if txn_type in ("customer_payment", "deposit"):
        if not positive:
            return "Money received must be positive."
    elif txn_type == "transfer":
        if account_kind == "credit":
            if positive:
                return "A payment to a credit card must be negative."
        elif direction == "sending" and positive:
            return "A transfer that is sending must be negative."
        elif direction == "receiving" and not positive:
            return "A transfer that is receiving must be positive."
        elif direction not in ("sending", "receiving"):
            return "Choose whether this transfer is sending or receiving."
    return None


@dataclass(frozen=True)
class ListEntry:
    active: bool
    imported: bool
    detail: dict
    default_expense_account: str = ""
    default_tax_code: str = ""


class Lists:
    """Per-client QuickBooks lists keyed by kind and name."""

    def __init__(self, rows: list[sqlite3.Row]):
        self.entries: dict[str, dict[str, ListEntry]] = {}
        for row in rows:
            keys = row.keys()
            entry = ListEntry(
                bool(row["active"]),
                row["source_import_id"] is not None,
                _detail(row["detail"]),
                (row["default_expense_account"] or "") if "default_expense_account" in keys else "",
                (row["default_tax_code"] or "") if "default_tax_code" in keys else "",
            )
            self.entries.setdefault(row["kind"], {})[row["name"]] = entry

    def active_names(self, kind: str) -> list[str]:
        return sorted(name for name, e in self.entries.get(kind, {}).items() if e.active)

    def entry(self, kind: str, name: str) -> ListEntry | None:
        return self.entries.get(kind, {}).get(name)

    def usable(self, kind: str, name: str) -> bool:
        entry = self.entry(kind, name)
        return entry is not None and entry.active

    def active_tax_rates(self) -> list[str]:
        return sorted(
            name
            for name, e in self.entries.get("tax_rate", {}).items()
            if e.active and e.detail.get("side") == "Purchase"
        )

    def active_tax_codes(self) -> list[str]:
        """1-letter QuickBooks tax codes (kind tax_code), excluding "." (<Not Used>)."""

        return sorted(
            name
            for name, e in self.entries.get("tax_code", {}).items()
            if e.active and name != "."
        )

    def _purchase_component(self, prefix: str, *, nonzero: bool) -> tuple[str, str] | None:
        """The standard purchase component for a tax prefix, e.g. ("GST On Purchase 5.0%", "5.0")."""

        candidates: list[tuple[str, Decimal]] = []
        for name, entry in self.entries.get("tax_rate", {}).items():
            if not entry.active or entry.detail.get("side") != "Purchase" or not name.startswith(prefix):
                continue
            try:
                rate = Decimal(entry.detail.get("rate", ""))
            except InvalidOperation:
                continue
            if (rate != 0) == nonzero:
                candidates.append((name, rate))
        if not candidates:
            return None
        # Standard rate: the nonzero component (largest if several); otherwise the zero one.
        candidates.sort(key=lambda item: item[1], reverse=True)
        name, rate = candidates[0]
        return name, format(rate.normalize(), "f")

    def _code_prefixes(self, code: str) -> list[str] | None:
        """Tax prefixes a code stands for ([] for none, "ZERO" for zero rated), or None if its meaning is unknown.

        Meanings follow the SALESTAXCODE descriptions QuickBooks imports, with the
        code letter as fallback: G = GST only, P = PST only, H = HST only,
        S = Standard (GST+PST), Z = Zero Rated, E / "." = no tax.
        """

        entry = self.entry("tax_code", code)
        if entry is None or not entry.active:
            return None
        description = entry.detail.get("description", "").lower()
        if code == "." or code == "E" or "exempt" in description or "not used" in description:
            return []
        if code == "Z" or "zero" in description:
            return ["ZERO"]
        if "gst only" in description or code == "G":
            return ["GST"]
        if "pst only" in description or code == "P":
            return ["PST"]
        if "hst" in description or code == "H":
            return ["HST"]
        if "standard" in description or code == "S":
            return ["GST", "PST"]
        return None

    def _component(self, name: str) -> tuple[str, str] | None:
        """A named, active purchase tax item as (name, rate percent)."""

        entry = self.entry("tax_rate", name)
        if entry is None or not entry.active or entry.detail.get("side") != "Purchase":
            return None
        try:
            rate = Decimal(entry.detail.get("rate", ""))
        except InvalidOperation:
            return None
        return name, format(rate.normalize(), "f")

    def _mapped_item_name(self, code: str) -> str:
        entry = self.entry("tax_code", code)
        return (entry.detail.get("purchase_tax_item") or "").strip() if entry else ""

    def _mapped_components(self, code: str) -> list[tuple[str, str]] | None:
        """Components from the purchase tax item mapped to a code, if one was imported."""

        name = self._mapped_item_name(code)
        if not name:
            return None
        item = self.entry("tax_rate", name)
        if item is None or not item.active:
            return None
        members = item.detail.get("members")
        if members:
            names = members if isinstance(members, (list, tuple)) else str(members).split(",")
            components = []
            for member in names:
                component = self._component(str(member).strip())
                if component is None:
                    return None
                components.append(component)
            return components
        component = self._component(name)
        return [component] if component else None

    def tax_code_components(self, code: str) -> list[tuple[str, str]] | None:
        """Purchase components (name, rate percent) a tax code stands for, or None if unresolvable."""

        if self._mapped_item_name(code):
            return self._mapped_components(code)

        prefixes = self._code_prefixes(code)
        if prefixes is None:
            return None
        if prefixes == ["ZERO"]:
            return [
                comp
                for prefix in ("GST", "HST", "PST")
                if (comp := self._purchase_component(prefix, nonzero=False)) is not None
            ]
        components = []
        for prefix in prefixes:
            component = self._purchase_component(prefix, nonzero=True)
            if component is None:
                return None
            components.append(component)
        return components

    def tax_code_problem(self, code: str) -> str:
        """Why a tax code has no purchase rate, naming the purchase item that is missing."""

        entry = self.entry("tax_code", code)
        mapped_name = (entry.detail.get("purchase_tax_item") or "").strip() if entry else ""
        if mapped_name:
            item = self.entry("tax_rate", mapped_name)
            if item is None:
                return f"Tax code “{code}” has no purchase tax item “{mapped_name}” in the tax rate list."
            if not item.active:
                return f"Tax code “{code}” uses archived purchase tax item “{mapped_name}”."
            members = item.detail.get("members")
            if members:
                names = members if isinstance(members, (list, tuple)) else str(members).split(",")
                missing = [str(name).strip() for name in names if self._component(str(name).strip()) is None]
                if missing:
                    joined = " and ".join(f"“{name}”" for name in missing)
                    return f"Tax code “{code}” is missing purchase tax items {joined}."
            elif self._component(mapped_name) is None:
                return f"Tax code “{code}” has no active purchase tax item “{mapped_name}”."

        prefixes = self._code_prefixes(code)
        if prefixes is None:
            return f"Tax code “{code}” has no known purchase tax rate (its meaning is not recognised)."
        if prefixes == ["ZERO"]:
            return f"Tax code “{code}” has no known purchase tax rate (no active GST, HST or PST On Purchase item at 0%)."
        missing = [p for p in prefixes if self._purchase_component(p, nonzero=True) is None]
        items = " and ".join(f"{p} purchase tax item above 0%" for p in missing)
        return f"Tax code “{code}” has no known purchase tax rate (no active {items} in the tax rate list)."

    def tax_code_percent(self, code: str) -> str | None:
        """Combined purchase tax percent for a code ("13" for S/GST+PST), or None if unresolvable."""

        components = self.tax_code_components(code)
        if components is None:
            return None
        total = sum((Decimal(rate) for _, rate in components), Decimal(0))
        return format(total.normalize(), "f")

    def tax_code_split_account(self, component_name: str) -> str:
        """Account an explicit tax line posts to: the component's QuickBooks account, or PST Payable for PST.

        Used only where a tax code cannot be carried (bank refunds). PST is tracked
        in PST Payable, matching how QuickBooks posts calculated PST for this company.
        """

        entry = self.entry("tax_rate", component_name)
        account = entry.detail.get("account", "") if entry else ""
        if account:
            return account
        if component_name.startswith("PST"):
            return "PST Payable"
        return ""

    def tax_code_net_cents(self, code: str, total_cents: int) -> int | None:
        """Pre-tax amount for a tax-inclusive total, so QuickBooks can add the code's tax back."""

        percent = self.tax_code_percent(code)
        if percent is None:
            return None
        rate = Decimal(percent) / 100
        return int((Decimal(total_cents) / (Decimal(1) + rate)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    def tax_code_tax_splits(self, code: str, total_cents: int) -> list[tuple[str, int, str]] | None:
        """Explicit tax lines for a code on a tax-inclusive total: (account, cents, component name).

        Used only for bank refunds, which cannot carry a tax code.

        Returns None if the code is unresolvable or a nonzero component has no
        split account. Each component is rounded to the nearest cent on the
        exact pre-tax base; the expense line takes the remainder at export, so
        the splits always add back to the statement total.
        """

        components = self.tax_code_components(code)
        if components is None:
            return None
        combined = sum((Decimal(rate) for _, rate in components), Decimal(0))
        base_exact = Decimal(total_cents) / (Decimal(1) + combined / 100)
        splits: list[tuple[str, int, str]] = []
        for name, rate_text in components:
            rate = Decimal(rate_text)
            if rate == 0:
                continue
            account = self.tax_code_split_account(name)
            if not account:
                return None
            cents = int((base_exact * rate / 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            if cents:
                splits.append((account, cents, name))
        return splits

    def vendor_defaults(self, vendor: str) -> dict[str, str]:
        """A vendor's usable defaults, keyed by transaction field. Archived targets are skipped."""

        entry = self.entry("vendor", vendor)
        if entry is None:
            return {}
        result: dict[str, str] = {}
        if entry.default_expense_account and self.usable("expense_account", entry.default_expense_account):
            result["expense_account"] = entry.default_expense_account
        if entry.default_tax_code and entry.default_tax_code in self.active_tax_codes():
            result["tax_code"] = entry.default_tax_code
        return result


def _detail(raw: str) -> dict:
    return json.loads(raw) if raw else {}


def load_lists(conn: sqlite3.Connection, client_id: int) -> Lists:
    rows = conn.execute(
        "SELECT kind, name, active, detail, source_import_id, default_expense_account, "
        "default_tax_code FROM qb_list_items WHERE client_id = ?",
        (client_id,),
    ).fetchall()
    return Lists(rows)


def keyword_lists(conn: sqlite3.Connection, client_id: int) -> dict[str, list[str]]:
    return {name: keyword_texts(conn, client_id, name) for name in ("payment", "return", "deposit")}


def describe_match(label: str, found: Suggestion | None) -> str:
    if found is None:
        return f"{label}: no match"
    if found.source == "learned":
        return f"{label}: learned ({found.score:.0f}%)"
    if found.source == "similar":
        return f"{label}: similar description ({found.score:.0f}%)"
    if found.source == "cheque":
        return f"{label}: same cheque number"
    if found.source == "ai":
        return f"{label}: AI choice, {found.score:.0f}%"
    return f"{label}: name in description"


def match_text(description: str, notes: str = "", cheque_number: str = "") -> str:
    """The text matching reads: the statement description plus what was read from a cheque.

    A cheque line often carries only its number, while the payee and purpose are
    handwritten on the cheque image and stored in notes. Joining them here lets the
    name, learned, and AI matchers see that information.
    """
    parts = [description]
    if notes:
        parts.append(notes)
    if cheque_number:
        parts.append(f"CHEQUE {cheque_number}")
    return " ".join(part for part in parts if part)


def suggest_fields(
    conn: sqlite3.Connection,
    client_id: int,
    lists: Lists,
    txn_type: str,
    description: str,
    matcher: Matcher | None = None,
    cheque_number: str = "",
    exclude_id: int | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Returns the suggested values and the match note for a row."""
    matcher = matcher or Matcher(conn, client_id)
    values: dict[str, str] = {}
    notes: list[str] = []
    if txn_type == "expense":
        plan = [("vendor", "Vendor"), ("expense_account", "Expense account")]
    elif txn_type == "customer_payment":
        plan = [("customer", "Customer")]
    else:
        plan = []
    for kind, label in plan:
        try:
            found = matcher.suggest(kind, description, lists.active_names(kind), cheque_number, exclude_id)
        except AIBudgetExceeded:
            notes.append(f"{label}: AI matching pending")
            continue
        if found is not None:
            values[kind] = found.target
        notes.append(describe_match(label, found))
    return values, notes


def row_problems(
    row: dict,
    account_kind: str,
    account_name: str,
    lists: Lists,
    *,
    for_export: bool,
) -> list[str]:
    problems: list[str] = []
    txn_date = row["txn_date"] or ""
    if not ISO_DATE.match(txn_date):
        problems.append("Date is missing or invalid.")
    else:
        try:
            date.fromisoformat(txn_date)
        except ValueError:
            problems.append("Date is missing or invalid.")

    txn_type = row["txn_type"]
    if txn_type not in ALLOWED_TYPES[account_kind]:
        problems.append(f"{type_label(txn_type, account_kind)} is not allowed on this account.")
        return problems

    amount = row["amount_cents"]
    sign = sign_problem(account_kind, txn_type, row["direction"], amount)
    if sign:
        problems.append(sign)

    def must_use(kind: str, value: str, label: str) -> None:
        if not value:
            problems.append(f"{label} is required.")
            return
        entry = lists.entry(kind, value)
        if entry is None:
            problems.append(f"{label} “{value}” is not in the lists.")
        elif not entry.active:
            problems.append(f"{label} “{value}” is archived. Activate it in Settings or choose another.")
        elif for_export and kind not in ("vendor", "customer") and not entry.imported:
            problems.append(f"{label} “{value}” must be imported from QuickBooks before export.")

    if txn_type == "expense":
        must_use("vendor", row["vendor"], "Vendor")
        must_use("expense_account", row["expense_account"], "Expense account")
        if row["tax_code"]:
            # The row stores the 1-letter QuickBooks tax code. QuickBooks calculates
            # the tax from it at import (see iif_export).
            entry = lists.entry("tax_code", row["tax_code"])
            if entry is None or not entry.active:
                problems.append(f"Tax code “{row['tax_code']}” is not an active tax code.")
            elif for_export and not entry.imported:
                problems.append(f"Tax code “{row['tax_code']}” must be imported from QuickBooks before export.")
            elif for_export and lists.tax_code_percent(row["tax_code"]) is None:
                problems.append(lists.tax_code_problem(row["tax_code"]))
    elif txn_type == "customer_payment":
        must_use("customer", row["customer"], "Customer")
    elif txn_type == "transfer":
        other = row["transfer_account"]
        if not other:
            problems.append("Transfer account is required.")
        elif other == account_name:
            problems.append("Transfer account must be different from this statement's account.")
        else:
            entry = lists.entry("bank_account", other) or lists.entry("credit_account", other)
            if entry is None:
                problems.append(f"Transfer account “{other}” is not in the lists.")
            elif not entry.active:
                problems.append(f"Transfer account “{other}” is archived.")
            elif for_export and not entry.imported:
                problems.append(f"Transfer account “{other}” must be imported from QuickBooks before export.")
    return problems
