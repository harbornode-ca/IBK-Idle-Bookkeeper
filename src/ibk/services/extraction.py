"""Reads statement files (PDF or image) and asks an OpenAI-compatible vision model for transactions, one page at a time."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Protocol

import httpx
import pymupdf

from ibk.services.pricing import cost_for

MAX_PAGES = 30
MAX_TEXT_CHARS = 60_000
RENDER_DPI = 150
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}

SYSTEM_PROMPT = """You read bank and credit card statements for a bookkeeper.
Return only one JSON object. No prose, no code fences.

Schema:
{
  "account_last4": string or null,
  "currency": "CAD" or other ISO code,
  "period_start": "YYYY-MM-DD" or null,
  "period_end": "YYYY-MM-DD" or null,
  "transactions": [
    {
      "date": "YYYY-MM-DD",
      "year_inferred": true or false,
      "description": string,
      "amount": number,
      "cheque_number": string or null,
      "notes": string or null
    }
  ],
  "warnings": [string]
}

Rules:
- You are given one page of a statement. Return only the transactions on that page.
- One entry per transaction line. Skip balances, totals, and headers.
- Amount sign: for a bank account, money out (debits, withdrawals, payments made) is negative and money in (credits, deposits) is positive. For a credit card, purchases and charges are positive and payments and credits are negative.
- Dates must be YYYY-MM-DD. If the statement does not print the year, use the year from the statement period and set year_inferred to true.
- Use handwritten notes on the statement (for example a year or a transaction note) when they clarify a line.
- Cheque lines: put the cheque number in cheque_number. If a cheque image or a handwritten note names the payee or purpose, put it in notes.
- Do not guess amounts. If a value is unreadable, add a warning and leave it out.
"""


class ExtractionError(Exception):
    """A user-facing problem while reading or analysing a statement."""


@dataclass(frozen=True)
class Page:
    mime: str
    data: bytes
    text: str


@dataclass(frozen=True)
class ExtractionResult:
    """What one AI request returned, with the tokens and cost it used."""

    data: dict
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0


class Extractor(Protocol):
    def extract(
        self,
        page: Page,
        *,
        page_number: int,
        page_count: int,
        account_kind: str,
        period_hint: str,
    ) -> ExtractionResult: ...


def prepare_pages(path: Path) -> list[Page]:
    """One Page per PDF page (image and text layer), or the single image."""
    suffix = path.suffix.lower()
    if suffix in IMAGE_TYPES:
        return [Page(IMAGE_TYPES[suffix], path.read_bytes(), "")]
    if suffix != ".pdf":
        raise ExtractionError("Only PDF, PNG, and JPEG statements are supported.")
    try:
        document = pymupdf.open(path)
    except Exception as exc:
        raise ExtractionError("The PDF could not be opened.") from exc
    try:
        if document.page_count == 0:
            raise ExtractionError("The PDF has no pages.")
        if document.page_count > MAX_PAGES:
            raise ExtractionError(f"The PDF has more than {MAX_PAGES} pages. Split it and upload the parts.")
        return [
            Page("image/png", page.get_pixmap(dpi=RENDER_DPI).tobytes("png"), page.get_text()[:MAX_TEXT_CHARS])
            for page in document
        ]
    finally:
        document.close()


def parse_json_object(content: str) -> dict:
    text = content.strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ExtractionError("The AI response was not valid JSON.")
    try:
        value = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ExtractionError("The AI response was not valid JSON.") from exc
    if not isinstance(value, dict):
        raise ExtractionError("The AI response was not a JSON object.")
    return value


def _count(value) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


class OpenAICompatibleExtractor:
    """Calls POST {endpoint}/chat/completions with one page image as a data URL.

    Cost is the provider's reported cost when it sends one, otherwise the tokens priced at
    the per-million rates from config.toml.
    """

    def __init__(
        self,
        endpoint: str,
        api_key: str,
        model: str,
        input_price_per_million: float = 0.0,
        output_price_per_million: float = 0.0,
        transport: httpx.BaseTransport | None = None,
    ):
        self.url = endpoint.rstrip("/") + "/chat/completions"
        self.model = model
        self.input_price_per_million = input_price_per_million
        self.output_price_per_million = output_price_per_million
        self.client = httpx.Client(
            timeout=180,
            transport=transport,
            headers={"Authorization": f"Bearer {api_key}"},
        )

    def extract(
        self,
        page: Page,
        *,
        page_number: int,
        page_count: int,
        account_kind: str,
        period_hint: str,
    ) -> ExtractionResult:
        account = "a bank account" if account_kind == "bank" else "a credit card"
        prompt = f"This is page {page_number} of {page_count} of a statement for {account}. Extract every transaction on this page."
        if period_hint:
            prompt += f"\nStatement period: {period_hint}."
        if page.text:
            prompt += "\n\nText layer of this page (may be incomplete):\n" + page.text
        encoded = base64.b64encode(page.data).decode("ascii")
        content = [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:{page.mime};base64,{encoded}"}},
        ]
        body = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": content},
            ],
        }
        try:
            response = self.client.post(self.url, json=body)
        except httpx.HTTPError as exc:
            raise ExtractionError(f"The AI service could not be reached ({exc.__class__.__name__}).") from exc
        if response.status_code >= 400:
            raise ExtractionError(f"The AI service returned HTTP {response.status_code}.")
        try:
            payload = response.json()
            message = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ExtractionError("The AI service returned an unexpected response.") from exc

        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
        prompt_tokens = _count(usage.get("prompt_tokens"))
        completion_tokens = _count(usage.get("completion_tokens"))
        reported = usage.get("cost")
        if isinstance(reported, (int, float)) and not isinstance(reported, bool):
            cost = float(reported)
        else:
            cost = cost_for(prompt_tokens, completion_tokens, self.input_price_per_million, self.output_price_per_million)
        return ExtractionResult(parse_json_object(message or ""), prompt_tokens, completion_tokens, cost)


@dataclass
class ExtractedTransaction:
    txn_date: str
    description: str
    amount_cents: int | None
    cheque_number: str
    notes: str
    flags: list[str] = field(default_factory=list)


@dataclass
class Extraction:
    period_start: str | None
    period_end: str | None
    transactions: list[ExtractedTransaction]
    warnings: list[str]


def _iso_or_none(value) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return None


def _amount_cents(value) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = value.replace(",", "").replace("$", "").strip()
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return int((amount * 100).quantize(Decimal("1")))


def parse_extraction(data: dict) -> Extraction:
    rows = data.get("transactions")
    if not isinstance(rows, list):
        raise ExtractionError("The AI response had no transactions list.")
    period_start = _iso_or_none(data.get("period_start"))
    period_end = _iso_or_none(data.get("period_end"))

    transactions: list[ExtractedTransaction] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        flags: list[str] = []
        txn_date = _iso_or_none(item.get("date")) or ""
        if not txn_date:
            flags.append("Date needs review")
        elif item.get("year_inferred"):
            flags.append("Year inferred from statement period")
        description = " ".join(str(item.get("description") or "").split())
        if not description:
            flags.append("Description is missing")
        amount = _amount_cents(item.get("amount"))
        transactions.append(
            ExtractedTransaction(
                txn_date=txn_date,
                description=description,
                amount_cents=amount,
                cheque_number=str(item.get("cheque_number") or "").strip(),
                notes=str(item.get("notes") or "").strip(),
                flags=flags,
            )
        )

    warnings = [str(w) for w in data.get("warnings") or [] if str(w).strip()]
    return Extraction(period_start, period_end, transactions, warnings)
