"""Writes QuickBooks Desktop IIF transactions for one statement."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from ibk import __version__

DATE_FORMATS = {
    "YYYY-MM-DD": "%Y-%m-%d",
    "MM/DD/YYYY": "%m/%d/%Y",
    "DD/MM/YYYY": "%d/%m/%Y",
}

AR_ACCOUNT = "Accounts Receivable"
UNDEPOSITED_ACCOUNT = "Undeposited Funds"

HEADER = (
    "!HDR\tPROD\tVER\tREL\tIIFVER\tDATE\tTIME\tACCNTNT\tACCNTNTSPLITTIME\n"
    "HDR\tIBK\t{version}\tRelease\t1\t{today}\t0\tN\t0\n"
)
TRNS_HEADER = "!TRNS\tTRNSTYPE\tDATE\tACCNT\tNAME\tAMOUNT\tMEMO\tPAYMETH\n"
PLAIN_SPL_HEADER = "!SPL\tTRNSTYPE\tDATE\tACCNT\tNAME\tAMOUNT\tMEMO\n"
CODED_SPL_HEADER = "!SPL\tTRNSTYPE\tDATE\tACCNT\tNAME\tAMOUNT\tMEMO\tSALESTAXCODE\n"


@dataclass
class ExportLine:
    """One transaction in the export, already checked and sign-correct."""

    txn_type: str  # expense, customer_payment, transfer, deposit
    txn_date: str  # YYYY-MM-DD
    account: str  # bank or credit account name (the statement account)
    amount_cents: int  # signed as stored on the statement
    description: str
    cheque_number: str
    account_kind: str = "bank"  # bank or credit
    refund: bool = False  # expense money coming back to the statement account
    vendor: str = ""
    customer: str = ""
    expense_account: str = ""
    tax_code: str = ""  # QuickBooks tax code; QuickBooks calculates the tax from it
    net_cents: int | None = None  # pre-tax expense amount on coded lines
    # Explicit tax lines for bank refunds (deposits cannot carry a tax code):
    # (account, cents, memo), all positive; they reverse the expense.
    tax_splits: list[tuple[str, int, str]] = field(default_factory=list)
    transfer_account: str = ""
    direction: str = ""


def _clean(value: str) -> str:
    return " ".join(str(value).replace("\t", " ").split())


def _iif_date(iso: str, fmt: str) -> str:
    return date.fromisoformat(iso).strftime(DATE_FORMATS[fmt])


def _money(cents: int) -> str:
    return f"{Decimal(cents) / 100:.2f}"


def _row(*values: str) -> str:
    return "\t".join(_clean(v) for v in values) + "\n"


def build(
    lines: list[ExportLine],
    date_format: str,
    new_vendors: list[str],
    new_customers: list[str],
    today: str,
) -> str:
    coded: list[str] = []
    plain: list[str] = []
    for line in lines:
        transaction, is_coded = _transaction(line, date_format)
        (coded if is_coded else plain).extend(transaction)

    out = [HEADER.format(today=today, version=__version__)]
    if new_vendors:
        out.append("!VEND\tNAME\tHIDDEN\n")
        out.extend(_row("VEND", name, "N") for name in new_vendors)
    if new_customers:
        out.append("!CUST\tNAME\tHIDDEN\n")
        out.extend(_row("CUST", name, "N") for name in new_customers)

    if coded:
        out.extend([TRNS_HEADER, CODED_SPL_HEADER, "!ENDTRNS\n"])
        out.extend(coded)
    if plain or not coded:
        out.extend([TRNS_HEADER, PLAIN_SPL_HEADER, "!ENDTRNS\n"])
        out.extend(plain)
    return "".join(out)


def _split(txn_type: str, when: str, account: str, cents: int, memo: str, code: str | None) -> str:
    fields = ["SPL", txn_type, when, account, "", _money(cents), memo]
    if code is not None:
        fields.append(code)
    return _row(*fields)


def _expense(line: ExportLine, when: str, memo: str) -> tuple[list[str], bool]:
    """A purchase or refund is a single transaction on the statement account.

    Card statement: CREDIT CARD charge, CCARD REFUND for a refund.
    Bank statement: CHEQUE charge, DEPOSIT for a refund.
    The header carries the gross amount; the expense split carries the pre-tax
    amount. A coded line carries SALESTAXCODE on the split so QuickBooks calculates
    the tax. A bank refund cannot carry a code (deposits have no tax column), so
    its tax is written as explicit lines reversing the expense.
    The vendor is the TRNS NAME; split NAMEs are left blank, because the importer
    reads a split NAME as a customer:job.
    """
    total = abs(line.amount_cents)
    net = line.net_cents if line.net_cents is not None else total
    code = line.tax_code or None

    if line.refund and line.account_kind == "bank":
        rows = [_row("TRNS", "DEPOSIT", when, line.account, line.vendor, _money(total), memo, "")]
        rows.append(_split("DEPOSIT", when, line.expense_account, -net, memo, None))
        for account, cents, tax_memo in line.tax_splits:
            rows.append(_split("DEPOSIT", when, account, -cents, tax_memo, None))
        return rows + ["ENDTRNS\n"], False

    if line.refund:
        txn_type, sign = "CCARD REFUND", 1
    elif line.account_kind == "credit":
        txn_type, sign = "CREDIT CARD", -1
    else:
        txn_type, sign = "CHEQUE", -1
    rows = [_row("TRNS", txn_type, when, line.account, line.vendor, _money(sign * total), memo, "")]
    rows.append(_split(txn_type, when, line.expense_account, -sign * net, memo, code))
    return rows + ["ENDTRNS\n"], code is not None


def _transaction(line: ExportLine, fmt: str) -> tuple[list[str], bool]:
    when = _iif_date(line.txn_date, fmt)
    memo = line.description
    if line.cheque_number:
        memo = f"{memo} (cheque {line.cheque_number})" if memo else f"cheque {line.cheque_number}"

    if line.txn_type == "expense":
        return _expense(line, when, memo)

    if line.txn_type == "customer_payment":
        amount = abs(line.amount_cents)
        return [
            _row("TRNS", "PAYMENT", when, UNDEPOSITED_ACCOUNT, line.customer, _money(amount), memo, ""),
            _row("SPL", "PAYMENT", when, AR_ACCOUNT, line.customer, _money(-amount), memo),
            "ENDTRNS\n",
        ], False

    if line.txn_type == "transfer":
        amount = abs(line.amount_cents)
        if line.direction == "sending" or (line.direction == "" and line.amount_cents < 0):
            from_account, to_account = line.account, line.transfer_account
        else:
            from_account, to_account = line.transfer_account, line.account
        return [
            _row("TRNS", "TRANSFER", when, from_account, "", _money(-amount), memo, ""),
            _row("SPL", "TRANSFER", when, to_account, "", _money(amount), memo),
            "ENDTRNS\n",
        ], False

    if line.txn_type == "deposit":
        # Deposits carry no vendor, customer, or account in IBK, so the separate
        # deposits file is a bare DEPOSIT header row with the description as memo.
        return [
            _row("TRNS", "DEPOSIT", when, line.account, "", _money(abs(line.amount_cents)), memo, ""),
            "ENDTRNS\n",
        ], False

    raise ValueError(f"Unknown transaction type: {line.txn_type}")
