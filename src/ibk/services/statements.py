"""Statement uploads, processing, review, finalising, and export."""

from __future__ import annotations

import csv
import io
import json
import logging
import sqlite3
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ibk.services import extraction, iif_export, transactions
from ibk.services.extraction import ExtractionError, Extractor
from ibk.services.matching import AIServices, Matcher, learn, learn_type
from ibk.services.pricing import format_cost
from ibk.services.transactions import Lists, row_problems

log = logging.getLogger(__name__)

ALLOWED_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg"}
MAX_REFERENCE_LENGTH = 60
MAX_RECORD_FIELD = 200
EDITABLE_STATUSES = ("analyzed", "reviewed", "completed", "failed")
PROCESSING_STATUSES = ("pending", "processing", "failed")
AI_REFRESH_BUDGET_SECONDS = 20.0
AI_PENDING_TEXT = "AI matching pending"


class StatementError(ValueError):
    """A user-facing problem with a statement action."""


class _Cancelled(Exception):
    pass


def _clean_reference(raw: str) -> str:
    reference = " ".join(raw.split())
    if not reference:
        raise StatementError("Enter a reference name.")
    if len(reference) > MAX_REFERENCE_LENGTH:
        raise StatementError(f"Reference name must be {MAX_REFERENCE_LENGTH} characters or fewer.")
    return reference


def create_uploads(
    conn: sqlite3.Connection,
    upload_dir: Path,
    max_bytes: int,
    client_id: int,
    account_name: str,
    reference: str,
    files: list[tuple[str, bytes]],
) -> list[int]:
    lists = transactions.load_lists(conn, client_id)
    account_kind = _account_kind(lists, account_name)
    reference = _clean_reference(reference)
    if not files:
        raise StatementError("Choose at least one file.")
    stored_dir = upload_dir / "statements"
    stored_dir.mkdir(parents=True, exist_ok=True)

    ids: list[int] = []
    for index, (file_name, data) in enumerate(files, start=1):
        suffix = Path(file_name).suffix.lower()
        if suffix not in ALLOWED_SUFFIXES:
            raise StatementError(f"{file_name}: only PDF, PNG, and JPEG files can be uploaded.")
        if not data:
            raise StatementError(f"{file_name} is empty.")
        if len(data) > max_bytes:
            raise StatementError(f"{file_name} is larger than the {max_bytes // (1024 * 1024)} MB limit.")
        name = reference if len(files) == 1 else f"{reference} ({index})"
        stored = stored_dir / f"{uuid.uuid4().hex}{suffix}"
        stored.write_bytes(data)
        cursor = conn.execute(
            "INSERT INTO statements (client_id, reference, file_name, stored_path, account_name, account_kind, status) "
            "VALUES (?, ?, ?, ?, ?, ?, 'pending')",
            (client_id, name, Path(file_name).name[:MAX_RECORD_FIELD], str(stored), account_name, account_kind),
        )
        ids.append(cursor.lastrowid)
    conn.commit()
    return ids


def _account_kind(lists: Lists, account_name: str) -> str:
    if not account_name:
        raise StatementError("Choose the account this statement belongs to.")
    if lists.usable("bank_account", account_name):
        return "bank"
    if lists.usable("credit_account", account_name):
        return "credit"
    raise StatementError("Choose an active bank or credit account from the QuickBooks lists.")


def usable_accounts(conn: sqlite3.Connection, client_id: int) -> list[tuple[str, str]]:
    lists = transactions.load_lists(conn, client_id)
    accounts = [(name, "bank") for name in lists.active_names("bank_account")]
    accounts += [(name, "credit") for name in lists.active_names("credit_account")]
    return sorted(accounts)


@dataclass
class StatementRow:
    id: int
    reference: str
    file_name: str
    account_name: str
    account_kind: str
    status: str
    error: str
    created_at: str
    analyzed_at: str
    exported_at: str
    period_end: str
    pages_done: int = 0
    pages_total: int = 0
    cost_usd: float = 0.0

    @property
    def uploaded_date(self) -> str:
        return self.created_at[:10]

    @property
    def cost_text(self) -> str:
        return format_cost(self.cost_usd) if self.cost_usd or self.pages_done else ""

    @property
    def progress_text(self) -> str:
        """Shown in the Processing table: "Page 2/5 $0.07" once pages are known."""
        if self.status != "processing":
            return ""
        if not self.pages_total:
            return "Preparing"
        return f"Page {self.pages_done}/{self.pages_total} {format_cost(self.cost_usd)}"

    @property
    def exported_date(self) -> str:
        return self.exported_at[:10]

    @property
    def export_label(self) -> str:
        moment = datetime.fromisoformat(self.created_at)
        return f"{self.file_name} - {moment:%y-%m-%d} - {self.reference}"


def _row(row: sqlite3.Row) -> StatementRow:
    return StatementRow(
        id=row["id"],
        reference=row["reference"],
        file_name=row["file_name"],
        account_name=row["account_name"],
        account_kind=row["account_kind"],
        status=row["status"],
        error=row["error"],
        created_at=row["created_at"],
        analyzed_at=row["analyzed_at"] or "",
        exported_at=row["exported_at"] or "",
        period_end=row["period_end"] or "",
        pages_done=row["pages_done"],
        pages_total=row["pages_total"],
        cost_usd=row["cost_usd"],
    )


def groups(conn: sqlite3.Connection, client_id: int) -> dict[str, list[StatementRow]]:
    rows = conn.execute(
        "SELECT * FROM statements WHERE client_id = ? AND archived = 0 AND status != 'cancelled' "
        "ORDER BY created_at DESC, id DESC",
        (client_id,),
    ).fetchall()
    result: dict[str, list[StatementRow]] = {"analyzed": [], "reviewed": [], "completed": [], "processing": []}
    for row in rows:
        item = _row(row)
        if item.status in PROCESSING_STATUSES:
            result["processing"].append(item)
        elif item.status in result:
            result[item.status].append(item)
    return result


def uploaded_count(conn: sqlite3.Connection, client_id: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM statements WHERE client_id = ? AND archived = 0 AND status != 'cancelled'",
        (client_id,),
    ).fetchone()[0]


def status_count(conn: sqlite3.Connection, client_id: int, status: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM statements WHERE client_id = ? AND archived = 0 AND status = ?",
        (client_id, status),
    ).fetchone()[0]


def exportable(conn: sqlite3.Connection, client_id: int) -> list[StatementRow]:
    rows = conn.execute(
        "SELECT * FROM statements WHERE client_id = ? AND archived = 0 AND status IN ('reviewed', 'completed') "
        "ORDER BY created_at DESC, id DESC",
        (client_id,),
    ).fetchall()
    return [_row(row) for row in rows]


def get(conn: sqlite3.Connection, client_id: int, statement_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM statements WHERE id = ? AND client_id = ?", (statement_id, client_id)
    ).fetchone()
    if row is None:
        raise LookupError(statement_id)
    return row


def cancel(conn: sqlite3.Connection, client_id: int, statement_id: int) -> None:
    row = get(conn, client_id, statement_id)
    if row["status"] in ("pending", "failed"):
        conn.execute("UPDATE statements SET status = 'cancelled' WHERE id = ?", (statement_id,))
    elif row["status"] == "processing":
        conn.execute("UPDATE statements SET cancel_requested = 1 WHERE id = ?", (statement_id,))
    else:
        raise StatementError("Only pending, processing, or failed statements can be cancelled.")
    conn.commit()


def retry(conn: sqlite3.Connection, client_id: int, statement_id: int) -> None:
    row = get(conn, client_id, statement_id)
    if row["status"] != "failed":
        raise StatementError("Only failed statements can be retried.")
    conn.execute(
        "UPDATE statements SET status = 'pending', error = '', cancel_requested = 0 WHERE id = ?",
        (statement_id,),
    )
    conn.commit()


def archived_rows(conn: sqlite3.Connection, client_id: int) -> list[StatementRow]:
    rows = conn.execute(
        "SELECT * FROM statements WHERE client_id = ? AND archived = 1 AND status != 'cancelled' "
        "ORDER BY created_at DESC, id DESC",
        (client_id,),
    ).fetchall()
    return [_row(row) for row in rows]


def archived_count(conn: sqlite3.Connection, client_id: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM statements WHERE client_id = ? AND archived = 1 AND status != 'cancelled'",
        (client_id,),
    ).fetchone()[0]


def restore(conn: sqlite3.Connection, client_id: int, statement_id: int) -> None:
    row = get(conn, client_id, statement_id)
    if not row["archived"]:
        raise StatementError("This statement is not archived.")
    conn.execute("UPDATE statements SET archived = 0 WHERE id = ?", (statement_id,))
    conn.commit()


def archive(conn: sqlite3.Connection, client_id: int, statement_id: int) -> None:
    row = get(conn, client_id, statement_id)
    if row["status"] in ("pending", "processing"):
        raise StatementError("Wait for processing to finish or cancel it before archiving.")
    conn.execute("UPDATE statements SET archived = 1 WHERE id = ?", (statement_id,))
    conn.commit()


def pending_ids(conn: sqlite3.Connection) -> list[int]:
    return [row[0] for row in conn.execute("SELECT id FROM statements WHERE status = 'pending' ORDER BY id")]


def recover_interrupted(conn: sqlite3.Connection) -> None:
    conn.execute(
        "UPDATE statements SET status = 'failed', error = ? WHERE status = 'processing'",
        ("Processing was interrupted. Retry to analyze it again.",),
    )
    conn.commit()


def _set_status(conn: sqlite3.Connection, statement_id: int, status: str, error: str = "") -> None:
    conn.execute("UPDATE statements SET status = ?, error = ? WHERE id = ?", (status, error, statement_id))
    conn.commit()


def _cancel_requested(conn: sqlite3.Connection, statement_id: int) -> bool:
    row = conn.execute("SELECT cancel_requested FROM statements WHERE id = ?", (statement_id,)).fetchone()
    return bool(row and row[0])


def process(
    conn: sqlite3.Connection,
    statement_id: int,
    extractor: Extractor | None,
    unavailable_reason: str,
    ai: AIServices | None = None,
) -> None:
    """Runs one statement through extraction. Called from the background worker."""
    row = conn.execute("SELECT * FROM statements WHERE id = ?", (statement_id,)).fetchone()
    if row is None or row["status"] != "pending":
        return
    if row["cancel_requested"]:
        _set_status(conn, statement_id, "cancelled")
        return
    _set_status(conn, statement_id, "processing")
    label = f"statement {statement_id} {row['reference']!r}"
    try:
        if extractor is None:
            raise ExtractionError(unavailable_reason)
        pages = extraction.prepare_pages(Path(row["stored_path"]))
        conn.execute(
            "UPDATE statements SET pages_total = ?, pages_done = 0 WHERE id = ?", (len(pages), statement_id)
        )
        conn.commit()
        merged = extraction.Extraction(None, None, [], [])
        period_hint = ""
        for number, page in enumerate(pages, start=1):
            _check_cancel(conn, statement_id)
            result = extractor.extract(
                page,
                page_number=number,
                page_count=len(pages),
                account_kind=row["account_kind"],
                period_hint=period_hint,
            )
            parsed = extraction.parse_extraction(result.data)
            merged = _merge(merged, parsed)
            if merged.period_start and merged.period_end:
                period_hint = f"{merged.period_start} to {merged.period_end}"
            _record_page(conn, statement_id, number, len(pages), result, label)
        _check_cancel(conn, statement_id)
        _store_analysis(conn, row, merged, ai)
        log.info("%s analysed: %d pages, total %s", label, len(pages), _total_cost(conn, statement_id))
    except _Cancelled:
        _set_status(conn, statement_id, "cancelled")
        log.info("%s cancelled", label)
    except ExtractionError as exc:
        _set_status(conn, statement_id, "failed", str(exc))
        log.warning("%s failed: %s", label, exc)
    except Exception:
        log.exception("%s failed", label)
        _set_status(conn, statement_id, "failed", "Unexpected error while analysing the statement. Check the log.")


def _merge(total: extraction.Extraction, page: extraction.Extraction) -> extraction.Extraction:
    return extraction.Extraction(
        period_start=total.period_start or page.period_start,
        period_end=total.period_end or page.period_end,
        transactions=[*total.transactions, *page.transactions],
        warnings=[*total.warnings, *page.warnings],
    )


def _record_page(
    conn: sqlite3.Connection,
    statement_id: int,
    number: int,
    total: int,
    result: extraction.ExtractionResult,
    label: str,
) -> None:
    conn.execute(
        "UPDATE statements SET pages_done = ?, prompt_tokens = prompt_tokens + ?, "
        "completion_tokens = completion_tokens + ?, cost_usd = cost_usd + ? WHERE id = ?",
        (number, result.prompt_tokens, result.completion_tokens, result.cost_usd, statement_id),
    )
    conn.commit()
    usage = conn.execute(
        "SELECT prompt_tokens, completion_tokens, cost_usd FROM statements WHERE id = ?", (statement_id,)
    ).fetchone()
    log.info(
        "%s page %d/%d %s (%d in, %d out tokens this page)",
        label,
        number,
        total,
        format_cost(usage["cost_usd"]),
        result.prompt_tokens,
        result.completion_tokens,
    )


def _total_cost(conn: sqlite3.Connection, statement_id: int) -> str:
    return format_cost(conn.execute("SELECT cost_usd FROM statements WHERE id = ?", (statement_id,)).fetchone()[0])


def _check_cancel(conn: sqlite3.Connection, statement_id: int) -> None:
    if _cancel_requested(conn, statement_id):
        raise _Cancelled()


def _store_analysis(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    result: extraction.Extraction,
    ai: AIServices | None = None,
) -> None:
    client_id = row["client_id"]
    account_kind = row["account_kind"]
    lists = transactions.load_lists(conn, client_id)
    keyword_sets = transactions.keyword_lists(conn, client_id)
    names = _match_names(lists)
    statement_id = row["id"]
    matcher = Matcher(conn, client_id, ai, statement_id=statement_id)
    conn.execute("DELETE FROM statement_transactions WHERE statement_id = ?", (statement_id,))
    for position, item in enumerate(result.transactions, start=1):
        classification = transactions.classify(account_kind, item.amount_cents, item.description, keyword_sets)
        text = transactions.match_text(item.description, item.notes, item.cheque_number)
        txn_type = _matching_type(
            matcher, text, classification.txn_type, account_kind, item.amount_cents, names, "",
            cheque_number=item.cheque_number,
        ) or classification.txn_type
        direction = transactions.direction_for(account_kind, txn_type, item.amount_cents)
        fields = _blank_fields()
        note = ""
        auto: dict[str, bool] = {"txn_type": True}
        if txn_type in ("expense", "customer_payment"):
            found, notes = transactions.suggest_fields(
                conn, client_id, lists, txn_type, text, matcher, cheque_number=item.cheque_number
            )
            fields.update(found)
            auto.update({key: True for key in found})
            if txn_type == "expense":
                fills = _vendor_default_fills(lists, fields.get("vendor", ""), lambda key: not fields.get(key))
                for key, label in _VENDOR_DEFAULT_LABELS:
                    if key not in fills:
                        continue
                    fields[key] = fills[key]
                    auto[key] = True
                    replacement = f"{label}: vendor default"
                    if key == "tax_code":
                        notes.append(replacement)
                    else:
                        notes[1] = replacement
            note = "; ".join(notes)
        flags = item.flags + classification.flags
        conn.execute(
            "INSERT INTO statement_transactions (statement_id, position, txn_date, description, amount_cents, "
            "cheque_number, notes, txn_type, direction, vendor, customer, expense_account, tax_code, "
            "match_note, flags, auto_fields) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                statement_id, position, item.txn_date, item.description, item.amount_cents,
                item.cheque_number, item.notes, txn_type, direction,
                fields["vendor"], fields["customer"], fields["expense_account"],
                fields["tax_code"], note, json.dumps(flags), json.dumps(auto),
            ),
        )
    conn.execute(
        "UPDATE statements SET status = 'analyzed', error = '', analyzed_at = datetime('now'), "
        "period_start = ?, period_end = ? WHERE id = ?",
        (result.period_start, result.period_end, statement_id),
    )
    conn.commit()


def _blank_fields() -> dict[str, str]:
    return {"vendor": "", "customer": "", "expense_account": "", "tax_code": "", "transfer_account": ""}


def _match_names(lists: Lists) -> dict[str, list[str]]:
    return {kind: lists.active_names(kind) for kind in ("vendor", "customer", "expense_account")}


def _looks_like_taught_refund(
    matcher: Matcher,
    text: str,
    names: dict[str, list[str]],
    txn_type: str,
    amount_cents: int | None,
    customer: str,
    account_kind: str,
) -> bool:
    """Whether a money-in bank row was already taught as an expense refund on another row.

    A bank credit is a Customer Payment unless a return keyword was in the description.
    When the user turns one into a vendor refund and saves it, the near-identical rows
    should follow on the next match. Only learned (or similar) vendor and expense-account
    rules count, and a customer value or match keeps the row a customer payment.
    """
    if account_kind != "bank" or txn_type != "customer_payment":
        return False
    if amount_cents is None or amount_cents <= 0 or customer:
        return False
    vendor = matcher.match_without_ai("vendor", text, names["vendor"])
    expense = matcher.match_without_ai("expense_account", text, names["expense_account"])
    if vendor is None or expense is None:
        return False
    if vendor.source not in ("learned", "similar") or expense.source not in ("learned", "similar"):
        return False
    return matcher.match_without_ai("customer", text, names["customer"]) is None


def _matching_type(
    matcher: Matcher,
    text: str,
    classified: str,
    account_kind: str,
    amount_cents: int | None,
    names: dict[str, list[str]],
    customer: str,
    cheque_number: str = "",
    exclude_id: int | None = None,
    type_auto: bool = True,
) -> str | None:
    """The type history suggests for this row, or None to keep the classified type.

    History is, in order: the type rule learned for the description, the type confirmed
    for the same cheque number on this account, and the type implied by learned field
    rules. A row whose type was set by hand only follows the taught-refund heuristic.
    """
    if type_auto:
        learned = matcher.learned_type(text)
        if learned is not None and transactions.fits_type(account_kind, learned, amount_cents):
            return learned
        cheque = matcher.cheque_type(cheque_number, exclude_id)
        if cheque is not None and transactions.fits_type(account_kind, cheque, amount_cents):
            return cheque
        history = _history_type(matcher, text, names)
        if history is not None and transactions.fits_type(account_kind, history, amount_cents):
            return history
    if _looks_like_taught_refund(matcher, text, names, classified, amount_cents, customer, account_kind):
        return "expense"
    return None


def _history_type(matcher: Matcher, text: str, names: dict[str, list[str]]) -> str | None:
    """A type implied by learned field rules: a customer match, or a vendor with an expense account."""
    if matcher.match_without_ai("customer", text, names["customer"]) is not None:
        return "customer_payment"
    vendor = matcher.match_without_ai("vendor", text, names["vendor"])
    expense = matcher.match_without_ai("expense_account", text, names["expense_account"])
    if vendor is not None and expense is not None and {vendor.source, expense.source} <= {"learned", "similar"}:
        return "expense"
    return None


# ---- Review -----------------------------------------------------------------


@dataclass
class ReviewRow:
    id: int
    position: int
    txn_date: str
    description: str
    amount: str
    cheque_number: str
    notes: str
    txn_type: str
    type_label: str
    direction: str
    vendor: str
    customer: str
    expense_account: str
    tax_code: str
    transfer_account: str
    match_note: str
    confirmed: bool
    flags: list[str]
    problems: list[str]
    auto_fields: dict


@dataclass
class ReviewPage:
    statement: sqlite3.Row
    account_kind: str
    rows: list[ReviewRow]
    lists: Lists
    type_options: list[tuple[str, str]]
    tax_codes: list[str]
    ai_pending_count: int = 0


def _amount_text(cents: int | None) -> str:
    return "" if cents is None else f"{cents / 100:.2f}"


def _parse_amount(raw: str) -> int | None:
    raw = raw.replace(",", "").replace("$", "").strip()
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise StatementError(f"“{raw}” is not an amount.") from exc
    return int((value * 100).quantize(Decimal("1")))


def review_page(conn: sqlite3.Connection, client_id: int, statement_id: int) -> ReviewPage:
    statement = get(conn, client_id, statement_id)
    lists = transactions.load_lists(conn, client_id)
    rows = conn.execute(
        "SELECT * FROM statement_transactions WHERE statement_id = ? ORDER BY txn_date, position", (statement_id,)
    ).fetchall()
    review_rows = []
    for row in rows:
        problems = row_problems(dict(row), statement["account_kind"], statement["account_name"], lists, for_export=False)
        review_rows.append(_review_row(row, statement["account_kind"], problems))
    return ReviewPage(
        statement=statement,
        account_kind=statement["account_kind"],
        rows=review_rows,
        lists=lists,
        type_options=transactions.type_options(statement["account_kind"]),
        tax_codes=lists.active_tax_codes(),
        ai_pending_count=sum(1 for r in review_rows if AI_PENDING_TEXT in r.match_note),
    )


def _review_row(row: sqlite3.Row, account_kind: str, problems: list[str]) -> ReviewRow:
    flags = json.loads(row["flags"] or "[]")
    if transactions.is_refund(account_kind, row["txn_type"], row["amount_cents"]):
        flags.append("Refund: exported as a negative bill")
    return ReviewRow(
        id=row["id"],
        position=row["position"],
        txn_date=row["txn_date"],
        description=row["description"],
        amount=_amount_text(row["amount_cents"]),
        cheque_number=row["cheque_number"],
        notes=row["notes"],
        txn_type=row["txn_type"],
        type_label=transactions.type_label(row["txn_type"], account_kind),
        direction=row["direction"],
        vendor=row["vendor"],
        customer=row["customer"],
        expense_account=row["expense_account"],
        tax_code=row["tax_code"],
        transfer_account=row["transfer_account"],
        match_note=row["match_note"],
        confirmed=bool(row["confirmed"]),
        flags=flags,
        problems=problems,
        # txn_type marks a type the app may still change; it is not a filled-in value to show.
        auto_fields={
            key: value
            for key, value in json.loads(row["auto_fields"] or "{}").items()
            if key != "txn_type"
        },
    )


def _transaction_row(conn: sqlite3.Connection, statement_id: int, txn_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM statement_transactions WHERE id = ? AND statement_id = ?", (txn_id, statement_id)
    ).fetchone()
    if row is None:
        raise LookupError(txn_id)
    return row


def _ensure_editable(statement: sqlite3.Row) -> None:
    if statement["status"] not in EDITABLE_STATUSES:
        raise StatementError("This statement is still being analysed.")


def save_transaction(
    conn: sqlite3.Connection,
    client_id: int,
    statement_id: int,
    txn_id: int,
    form: dict[str, str],
) -> ReviewRow:
    """Saves one edited row and learns from it. No AI matching runs here."""
    statement = get(conn, client_id, statement_id)
    _ensure_editable(statement)
    current = _transaction_row(conn, statement_id, txn_id)
    account_kind = statement["account_kind"]
    lists = transactions.load_lists(conn, client_id)

    txn_type = form.get("txn_type") or current["txn_type"]
    if txn_type not in transactions.ALLOWED_TYPES[account_kind]:
        raise StatementError("That type is not allowed on this account.")
    txn_date = form.get("txn_date", "").strip()
    if txn_date:
        try:
            date.fromisoformat(txn_date)
        except ValueError as exc:
            raise StatementError("Enter the date as YYYY-MM-DD.") from exc
    description = " ".join(form.get("description", "").split())[:MAX_RECORD_FIELD]
    amount_cents = _parse_amount(form.get("amount", ""))

    fields = _blank_fields()
    if txn_type == "expense":
        fields["vendor"] = _choose(lists, "vendor", form.get("vendor", ""))
        fields["expense_account"] = _choose(lists, "expense_account", form.get("expense_account", ""))
        fields["tax_code"] = _choose(lists, "tax_code", form.get("tax_code", ""))
    elif txn_type == "customer_payment":
        fields["customer"] = _choose(lists, "customer", form.get("customer", ""))
    elif txn_type == "transfer":
        fields["transfer_account"] = form.get("transfer_account", "").strip()
        if fields["transfer_account"]:
            _choose_account(lists, fields["transfer_account"])

    direction = ""
    if txn_type == "transfer":
        direction = "receiving" if account_kind == "credit" else form.get("direction", "")
        if direction not in ("sending", "receiving", ""):
            raise StatementError("Choose sending or receiving.")

    conn.execute(
        "UPDATE statement_transactions SET txn_date = ?, description = ?, amount_cents = ?, txn_type = ?, "
        "direction = ?, vendor = ?, customer = ?, expense_account = ?, tax_code = ?, "
        "transfer_account = ?, auto_fields = '{}', confirmed = 0 WHERE id = ?",
        (
            txn_date, description, amount_cents, txn_type, direction,
            fields["vendor"], fields["customer"], fields["expense_account"],
            fields["tax_code"], fields["transfer_account"], txn_id,
        ),
    )
    learned_text = transactions.match_text(description, current["notes"], current["cheque_number"])
    _learn_from(conn, client_id, txn_type, learned_text, fields)
    learn_type(conn, client_id, learned_text, txn_type)
    conn.commit()
    saved = _transaction_row(conn, statement_id, txn_id)
    problems = row_problems(dict(saved), account_kind, statement["account_name"], lists, for_export=False)
    return _review_row(saved, account_kind, problems)


def update_transaction(
    conn: sqlite3.Connection,
    client_id: int,
    statement_id: int,
    txn_id: int,
    form: dict[str, str],
    ai: AIServices | None = None,
) -> ReviewRow:
    """Saves one row, then refreshes matching for the statement."""
    save_transaction(conn, client_id, statement_id, txn_id, form)
    refresh_suggestions(conn, client_id, statement_id, ai)
    statement = get(conn, client_id, statement_id)
    lists = transactions.load_lists(conn, client_id)
    saved = _transaction_row(conn, statement_id, txn_id)
    problems = row_problems(dict(saved), statement["account_kind"], statement["account_name"], lists, for_export=False)
    return _review_row(saved, statement["account_kind"], problems)


def save_transactions(
    conn: sqlite3.Connection,
    client_id: int,
    statement_id: int,
    rows: list[dict],
) -> dict[int, str]:
    """Saves edited rows from the review page. Returns per-row errors by transaction id."""
    get(conn, client_id, statement_id)
    errors: dict[int, str] = {}
    for data in rows:
        try:
            txn_id = int(data.get("id"))
        except (TypeError, ValueError):
            continue
        form = {
            key: str(data.get(key, ""))
            for key in (
                "txn_type", "txn_date", "amount", "description", "vendor", "customer",
                "expense_account", "tax_code", "transfer_account", "direction",
            )
        }
        try:
            save_transaction(conn, client_id, statement_id, txn_id, form)
        except StatementError as exc:
            conn.rollback()
            errors[txn_id] = str(exc)
        except LookupError:
            conn.rollback()
            errors[txn_id] = "Transaction not found."
    return errors


def set_transactions_confirmed(
    conn: sqlite3.Connection,
    client_id: int,
    statement_id: int,
    txn_ids: list[int],
    confirmed: bool,
) -> None:
    """Set confirmation state for transactions belonging to an editable statement."""
    statement = get(conn, client_id, statement_id)
    _ensure_editable(statement)
    for txn_id in txn_ids:
        _transaction_row(conn, statement_id, txn_id)
    if txn_ids:
        placeholders = ",".join("?" for _ in txn_ids)
        conn.execute(
            f"UPDATE statement_transactions SET confirmed = ? WHERE statement_id = ? AND id IN ({placeholders})",
            (int(confirmed), statement_id, *txn_ids),
        )
        conn.commit()


def all_transactions_confirmed(conn: sqlite3.Connection, statement_id: int) -> bool:
    row = conn.execute(
        "SELECT COUNT(*) AS total, "
        "SUM(CASE WHEN confirmed = 0 THEN 1 ELSE 0 END) AS pending "
        "FROM statement_transactions WHERE statement_id = ?",
        (statement_id,),
    ).fetchone()
    return row["total"] > 0 and row["pending"] == 0


def _choose(lists: Lists, kind: str, value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    if lists.entry(kind, value) is None:
        raise StatementError(f"“{value}” is not in the lists.")
    return value


def _choose_account(lists: Lists, name: str) -> None:
    if lists.entry("bank_account", name) is None and lists.entry("credit_account", name) is None:
        raise StatementError(f"“{name}” is not a bank or credit account in the lists.")


def _learn_from(conn: sqlite3.Connection, client_id: int, txn_type: str, description: str, fields: dict[str, str]) -> None:
    if txn_type == "expense":
        learn(conn, client_id, "vendor", description, fields["vendor"])
        learn(conn, client_id, "expense_account", description, fields["expense_account"])
    elif txn_type == "customer_payment":
        learn(conn, client_id, "customer", description, fields["customer"])


_VENDOR_DEFAULT_LABELS = (
    ("expense_account", "Expense account"),
    ("tax_code", "Tax code"),
)


def _vendor_default_fills(lists, vendor: str, can_fill) -> dict[str, str]:
    """Vendor defaults for fields where can_fill(field) is true, keyed by transaction field."""

    if not vendor:
        return {}
    return {key: value for key, value in lists.vendor_defaults(vendor).items() if can_fill(key)}


def _plan_keys(txn_type: str) -> list[str]:
    if txn_type == "expense":
        return ["vendor", "expense_account"]
    if txn_type == "customer_payment":
        return ["customer"]
    return []


def refresh_suggestions(
    conn: sqlite3.Connection,
    client_id: int,
    statement_id: int,
    ai: AIServices | None = None,
    budget_seconds: float = AI_REFRESH_BUDGET_SECONDS,
) -> None:
    """Re-runs matching for this statement's rows within a total AI time budget.

    A field is replaced only when it is empty or was filled automatically before. A value the user set
    by hand is kept, and its note says so. A row whose type is still automatic follows a learned type
    rule (and a money-in bank row taught as an expense refund switches to Expense), so its vendor,
    customer, or account can match. Each row is committed separately, so no database write lock is
    held while an AI call is in flight. Cached AI answers do not consume the budget.
    """
    statement = get(conn, client_id, statement_id)
    account_kind = statement["account_kind"]
    lists = transactions.load_lists(conn, client_id)
    names = _match_names(lists)
    keyword_sets = transactions.keyword_lists(conn, client_id)
    deadline = time.monotonic() + budget_seconds if ai is not None and ai.decider is not None else None
    matcher = Matcher(conn, client_id, ai, deadline=deadline, statement_id=statement_id)
    rows = conn.execute(
        "SELECT * FROM statement_transactions WHERE statement_id = ? AND confirmed = 0 ORDER BY position",
        (statement_id,),
    ).fetchall()
    for row in rows:
        data = dict(row)
        text = transactions.match_text(data["description"], data["notes"], data["cheque_number"])
        auto = json.loads(data["auto_fields"] or "{}")
        new_auto = dict(auto)
        updates: dict[str, str] = {}
        notes: list[str] = []

        classified = transactions.classify(account_kind, data["amount_cents"], data["description"], keyword_sets)
        # Older rows have no txn_type marker; a type still equal to the classification is untouched.
        type_auto = "txn_type" in auto or data["txn_type"] == classified.txn_type
        target = _matching_type(
            matcher, text, classified.txn_type, account_kind, data["amount_cents"], names, data["customer"],
            cheque_number=data["cheque_number"], exclude_id=data["id"], type_auto=type_auto,
        )
        retyped = target is not None and target != data["txn_type"]
        if retyped:
            for key in transactions.MATCHED_FIELDS:
                if key in new_auto and key not in transactions.TYPE_FIELDS[target]:
                    updates[key] = ""
                    new_auto.pop(key)
            direction = transactions.direction_for(account_kind, target, data["amount_cents"])
            updates["txn_type"], updates["direction"] = target, direction
            data["txn_type"], data["direction"] = target, direction
            new_auto["txn_type"] = True

        keys = _plan_keys(data["txn_type"])
        if keys:
            found, notes = transactions.suggest_fields(
                conn, client_id, lists, data["txn_type"], text, matcher,
                cheque_number=data["cheque_number"], exclude_id=data["id"],
            )
            for index, (key, label_note) in enumerate(zip(keys, notes)):
                current = data[key]
                if key in found and (not current or key in auto):
                    updates[key] = found[key]
                    new_auto[key] = True
                elif current and key not in auto:
                    notes[index] = f"{label_note.split(':')[0]}: set by you"
            if data["txn_type"] == "expense":
                effective = {key: updates.get(key, data[key]) for key in ("vendor", "expense_account", "tax_code")}
                fills = _vendor_default_fills(
                    lists,
                    effective["vendor"],
                    lambda key: key not in updates and (not effective.get(key) or key in auto),
                )
                for key, label in _VENDOR_DEFAULT_LABELS:
                    if key not in fills:
                        continue
                    updates[key] = fills[key]
                    new_auto[key] = True
                    effective[key] = fills[key]
                    replacement = f"{label}: vendor default"
                    if key == "tax_code":
                        notes.append(replacement)
                    elif effective.get(key) == fills[key] and (not data[key] or key in auto):
                        notes[1] = replacement
        if updates:
            assignments = ", ".join(f"{key} = ?" for key in updates)
            conn.execute(
                f"UPDATE statement_transactions SET {assignments}, auto_fields = ? WHERE id = ?",
                (*updates.values(), json.dumps(new_auto), data["id"]),
            )
        else:
            conn.execute(
                "UPDATE statement_transactions SET auto_fields = ? WHERE id = ?",
                (json.dumps(new_auto), data["id"]),
            )
        if keys or retyped:
            conn.execute(
                "UPDATE statement_transactions SET match_note = ? WHERE id = ?",
                ("; ".join(notes), data["id"]),
            )
        conn.commit()


def finalize(conn: sqlite3.Connection, client_id: int, statement_id: int, mark_reviewed: bool) -> list[tuple[int, list[str]]]:
    """Returns (position, problems) for rows that block finalising. Marks reviewed only when clean."""
    statement = get(conn, client_id, statement_id)
    _ensure_editable(statement)
    problems = statement_problems(conn, client_id, statement_id, for_export=False)
    if mark_reviewed and not problems and statement["status"] != "completed":
        conn.execute("UPDATE statements SET status = 'reviewed' WHERE id = ?", (statement_id,))
        conn.commit()
    return problems


def statement_problems(
    conn: sqlite3.Connection, client_id: int, statement_id: int, *, for_export: bool
) -> list[tuple[int, list[str]]]:
    statement = get(conn, client_id, statement_id)
    lists = transactions.load_lists(conn, client_id)
    result = []
    rows = conn.execute(
        "SELECT * FROM statement_transactions WHERE statement_id = ? ORDER BY txn_date, position", (statement_id,)
    ).fetchall()
    for row in rows:
        found = row_problems(dict(row), statement["account_kind"], statement["account_name"], lists, for_export=for_export)
        if found:
            result.append((row["position"], found))
    return result


# ---- Export -----------------------------------------------------------------


def export_problems(conn: sqlite3.Connection, client_id: int, statement_id: int) -> list[str]:
    statement = get(conn, client_id, statement_id)
    if statement["status"] not in ("reviewed", "completed"):
        return ["Finalise the statement on the review page before exporting."]
    messages = []
    unconfirmed = conn.execute(
        "SELECT COUNT(*) FROM statement_transactions WHERE statement_id = ? AND confirmed = 0",
        (statement_id,),
    ).fetchone()[0]
    if unconfirmed:
        messages.append("Confirm every transaction on the review page before exporting.")
    for position, problems in statement_problems(conn, client_id, statement_id, for_export=True):
        for problem in problems:
            messages.append(f"Row {position}: {problem}")
    return messages


def _export_rows(conn: sqlite3.Connection, statement_id: int, *, deposits: bool = False) -> list[sqlite3.Row]:
    """Rows for an export file, in statement order. Deposits go in their own file."""
    condition = "txn_type = 'deposit'" if deposits else "txn_type != 'deposit'"
    return conn.execute(
        f"SELECT * FROM statement_transactions WHERE statement_id = ? AND {condition} "
        "ORDER BY txn_date, position",
        (statement_id,),
    ).fetchall()


def export_iif(conn: sqlite3.Connection, client_id: int, statement_id: int, today: str) -> str:
    problems = export_problems(conn, client_id, statement_id)
    if problems:
        raise StatementError("The statement cannot be exported yet.")
    client = conn.execute("SELECT iif_date_format FROM clients WHERE id = ?", (client_id,)).fetchone()
    statement = get(conn, client_id, statement_id)
    lists = transactions.load_lists(conn, client_id)
    rows = _export_rows(conn, statement_id)

    lines: list[iif_export.ExportLine] = []
    new_vendors: list[str] = []
    new_customers: list[str] = []
    for row in rows:
        txn_type = row["txn_type"]
        vendor = row["vendor"]
        customer = row["customer"]
        if txn_type == "expense":
            entry = lists.entry("vendor", vendor)
            if entry and not entry.imported and entry.active and vendor not in new_vendors and _unexported(conn, client_id, "vendor", vendor):
                new_vendors.append(vendor)
        if txn_type == "customer_payment":
            entry = lists.entry("customer", customer)
            if entry and not entry.imported and entry.active and customer not in new_customers and _unexported(conn, client_id, "customer", customer):
                new_customers.append(customer)
        lines.append(_export_line(row, statement, lists))

    text = iif_export.build(lines, client["iif_date_format"], new_vendors, new_customers, today)
    _mark_exported(conn, client_id, statement_id, new_vendors, new_customers)
    return text


def export_deposits_iif(conn: sqlite3.Connection, client_id: int, statement_id: int, today: str) -> str:
    """Deposits-only IIF file. Gated like the main export, but a download only:
    it does not mark the statement completed or any list item exported."""
    problems = export_problems(conn, client_id, statement_id)
    if problems:
        raise StatementError("The statement cannot be exported yet.")
    client = conn.execute("SELECT iif_date_format FROM clients WHERE id = ?", (client_id,)).fetchone()
    statement = get(conn, client_id, statement_id)
    lists = transactions.load_lists(conn, client_id)
    lines = [
        _export_line(row, statement, lists)
        for row in _export_rows(conn, statement_id, deposits=True)
    ]
    return iif_export.build(lines, client["iif_date_format"], [], [], today)


def _money(cents: int) -> str:
    return f"{Decimal(cents) / 100:.2f}"


def _rows_to_csv(rows: list[sqlite3.Row]) -> str:
    """Date, Description, Debit, Credit, Balance. Balance is the running total
    of signed amounts from zero (statements store no opening balance)."""
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["Date", "Description", "Debit", "Credit", "Balance"])
    balance_cents = 0
    for row in rows:
        amount = row["amount_cents"]
        debit = credit = ""
        if amount is not None:
            balance_cents += amount
            if amount < 0:
                debit = _money(-amount)
            elif amount > 0:
                credit = _money(amount)
        writer.writerow([row["txn_date"], row["description"], debit, credit, _money(balance_cents)])
    return output.getvalue()


def _all_rows(conn: sqlite3.Connection, statement_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM statement_transactions WHERE statement_id = ? ORDER BY txn_date, position",
        (statement_id,),
    ).fetchall()


def statement_csv(conn: sqlite3.Connection, client_id: int, statement_id: int) -> str:
    """Every transaction on the statement, available as soon as it is analyzed."""
    get(conn, client_id, statement_id)
    return _rows_to_csv(_all_rows(conn, statement_id))


def _exportable_csv(conn: sqlite3.Connection, client_id: int, statement_id: int, *, deposits: bool) -> str:
    problems = export_problems(conn, client_id, statement_id)
    if problems:
        raise StatementError("The statement cannot be exported yet.")
    return _rows_to_csv(_export_rows(conn, statement_id, deposits=deposits))


def export_iif_csv(conn: sqlite3.Connection, client_id: int, statement_id: int) -> str:
    """CSV twin of the main IIF export (same rows, same gating, download only)."""
    return _exportable_csv(conn, client_id, statement_id, deposits=False)


def export_deposits_csv(conn: sqlite3.Connection, client_id: int, statement_id: int) -> str:
    """CSV twin of the deposits IIF export (same rows, same gating, download only)."""
    return _exportable_csv(conn, client_id, statement_id, deposits=True)


def _unexported(conn: sqlite3.Connection, client_id: int, kind: str, name: str) -> bool:
    row = conn.execute(
        "SELECT exported_at FROM qb_list_items WHERE client_id = ? AND kind = ? AND name = ?",
        (client_id, kind, name),
    ).fetchone()
    return row is not None and row["exported_at"] is None


def _export_line(row: sqlite3.Row, statement: sqlite3.Row, lists: Lists) -> iif_export.ExportLine:
    total = abs(row["amount_cents"] or 0)
    refund = transactions.is_refund(statement["account_kind"], row["txn_type"], row["amount_cents"])
    code = row["tax_code"] or ""
    net_cents = None
    tax_splits: list[tuple[str, int, str]] = []
    if code and row["txn_type"] == "expense":
        if refund and statement["account_kind"] == "bank":
            # Deposits cannot carry a tax code, so the tax is written as explicit lines.
            tax_splits = lists.tax_code_tax_splits(code, total) or []
            net_cents = total - sum(cents for _, cents, _ in tax_splits)
            code = ""
        else:
            net_cents = lists.tax_code_net_cents(code, total)
    return iif_export.ExportLine(
        txn_type=row["txn_type"],
        txn_date=row["txn_date"],
        account=statement["account_name"],
        amount_cents=row["amount_cents"],
        description=row["description"],
        cheque_number=row["cheque_number"],
        account_kind=statement["account_kind"],
        refund=refund,
        vendor=row["vendor"],
        customer=row["customer"],
        expense_account=row["expense_account"],
        tax_code=code,
        net_cents=net_cents,
        tax_splits=tax_splits,
        transfer_account=row["transfer_account"],
        direction=row["direction"],
    )


def _mark_exported(conn: sqlite3.Connection, client_id: int, statement_id: int, vendors: list[str], customers: list[str]) -> None:
    for kind, names in (("vendor", vendors), ("customer", customers)):
        for name in names:
            conn.execute(
                "UPDATE qb_list_items SET exported_at = datetime('now') WHERE client_id = ? AND kind = ? AND name = ?",
                (client_id, kind, name),
            )
    conn.execute(
        "UPDATE statements SET status = 'completed', exported_at = datetime('now') WHERE id = ?",
        (statement_id,),
    )
    conn.commit()


def _filename_base(statement: sqlite3.Row) -> str:
    moment = datetime.fromisoformat(statement["created_at"])
    raw = f"{statement['reference']} - {moment:%y-%m-%d}"
    safe = "".join(ch for ch in raw if ch.isalnum() or ch in " -_().").strip()
    return safe or "statement"


def export_filename(statement: sqlite3.Row) -> str:
    return f"{_filename_base(statement)}.iif"


def export_deposits_filename(statement: sqlite3.Row) -> str:
    return f"{_filename_base(statement)} - deposits.iif"


def statement_csv_filename(statement: sqlite3.Row) -> str:
    return f"{_filename_base(statement)} - statement.csv"


def export_csv_filename(statement: sqlite3.Row) -> str:
    return f"{_filename_base(statement)} - iif.csv"


def export_deposits_csv_filename(statement: sqlite3.Row) -> str:
    return f"{_filename_base(statement)} - deposits.csv"


def date_format(conn: sqlite3.Connection, client_id: int) -> str:
    return conn.execute("SELECT iif_date_format FROM clients WHERE id = ?", (client_id,)).fetchone()[0]
