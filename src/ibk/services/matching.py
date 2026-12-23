"""Matches statement descriptions to vendors, customers, and accounts.

Order: learned rule, name in the description, then the configured AI method.
The AI method is a decision-model choice by default; chat choice is the alternative.
Every automatic match carries a score (percent). Learned rules and name matches are exact by rule.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import time
import unicodedata
from dataclasses import dataclass

from ibk.services.decisions import Choice, Chooser
from ibk.services.ai_errors import AIServiceError

log = logging.getLogger("ibk.matching")

MIN_PATTERN_LENGTH = 3
MIN_NAME_LENGTH = 4
MIN_SHARED_TOKENS = 3
MIN_SHARED_TOKENS_SHORT = 2
MIN_SHARED_LETTERS = 6
NO_MATCH_OPTION = "No matching option"
TYPE_TARGETS = ("expense", "customer_payment", "deposit", "transfer")
KIND_LABELS = {
    "vendor": "vendor",
    "customer": "customer",
    "expense_account": "expense account",
}
# Words that describe the transaction itself or its place, not the merchant. A learned
# pattern made only of these (a bare "CHQ", say) would match every cheque, so it is not
# learned; they also do not count towards a fuzzy prefix match.
GENERIC_TOKENS = frozenset({
    "A", "ACCOUNT", "AN", "AND", "AT", "CARD", "CHECK", "CHEQUE", "CHQ", "CREDIT",
    "DEBIT", "DEPOSIT", "E", "ETRANSFER", "FOR", "IN", "INTERAC", "MASTERCARD",
    "MONEY", "OF", "ON", "PAYMENT", "POS", "PURCHASE", "PYMT", "REFUND", "RETURN",
    "REVERSAL", "REVERSED", "THANK", "THE", "TO", "TRANSFER", "VISA", "WITHDRAWAL", "YOU",
})
CHEQUE_COLUMNS = {"vendor": "vendor", "customer": "customer", "expense_account": "expense_account"}


class AIBudgetExceeded(Exception):
    """The per-request AI time budget ran out before this field could be matched."""


def normalize(text: str) -> str:
    """Upper case, unaccented letters and single spaces only, so reference numbers do not block matches."""
    folded = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    letters = re.sub(r"[^A-Za-z]+", " ", re.sub(r"['’]", "", folded))
    return " ".join(letters.upper().split())


@dataclass(frozen=True)
class AIServices:
    decider: Chooser | None
    threshold: float  # percent, 1..100
    method: str = "decision"  # decision (default), chat, or none


@dataclass(frozen=True)
class Suggestion:
    target: str
    source: str  # learned, similar, cheque, name, ai
    score: float | None = None  # percent, shown for learned, similar, and ai matches
    matched: str = ""  # the stored text the match came from


def learn(conn: sqlite3.Connection, client_id: int, kind: str, description: str, target: str) -> None:
    pattern = normalize(description)
    if len(pattern) < MIN_PATTERN_LENGTH or not target or not _specific(pattern):
        return
    conn.execute(
        "INSERT INTO match_rules (client_id, kind, pattern, target) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (client_id, kind, pattern) DO UPDATE SET target = excluded.target, "
        "updated_at = datetime('now')",
        (client_id, kind, pattern, target),
    )


def learn_type(conn: sqlite3.Connection, client_id: int, description: str, target: str) -> None:
    """Remembers the transaction type confirmed for a description.

    Banking filler alone is enough when it is a longer phrase ("PAYMENT THANK YOU"), but
    a short one ("CHQ CHEQUE", "VISA PAYMENT") would retype too many rows, so it is not learned.
    """
    pattern = normalize(description)
    if len(pattern) < MIN_PATTERN_LENGTH or target not in TYPE_TARGETS:
        return
    if not _specific(pattern) and len(pattern.split()) < 3:
        return
    conn.execute(
        "INSERT INTO match_type_rules (client_id, pattern, target) VALUES (?, ?, ?) "
        "ON CONFLICT (client_id, pattern) DO UPDATE SET target = excluded.target, "
        "updated_at = datetime('now')",
        (client_id, pattern, target),
    )


def _specific(pattern: str) -> bool:
    """True when the pattern holds a word that is more than banking filler."""
    return any(len(token) >= MIN_PATTERN_LENGTH and token not in GENERIC_TOKENS for token in pattern.split())


def _shared_prefix(pattern: str, text: str) -> int:
    shared = 0
    for left, right in zip(pattern.split(), text.split()):
        if left != right:
            break
        shared += 1
    return shared


def _strong_prefix(pattern: str, shared: int) -> bool:
    """Whether a shared leading run identifies the same merchant as the pattern.

    Reference codes and store numbers are stripped of digits by normalize(), leaving
    short letter fragments that differ between rows of the same merchant. Three shared
    leading words are enough; two count when together they are six or more meaningful
    letters ("TIM HORTONS", but not "THE HOME").
    """
    if shared >= MIN_SHARED_TOKENS:
        return True
    if shared < MIN_SHARED_TOKENS_SHORT:
        return False
    tokens = pattern.split()[:shared]
    return sum(len(token) for token in tokens if token not in GENERIC_TOKENS) >= MIN_SHARED_LETTERS


def _best_rule(rows, text: str) -> tuple[str, str, float, str] | None:
    """Best (target, pattern, score, source) for a text among (pattern, target) rows."""
    best: tuple[tuple[int, int, int], str, str, float, str] | None = None
    for row in rows:
        target, pattern = row["target"], row["pattern"]
        if pattern in text:
            score, rank, source = 100.0, (2, len(pattern), 0), "learned"
        else:
            shared = _shared_prefix(pattern, text)
            if not _strong_prefix(pattern, shared):
                continue
            score = min(90.0, 60.0 + 10.0 * shared)
            rank, source = (1, shared, -len(pattern)), "similar"
        if best is None or rank > best[0]:
            best = (rank, target, pattern, score, source)
    if best is None:
        return None
    return best[1], best[2], best[3], best[4]


class Matcher:
    def __init__(
        self,
        conn: sqlite3.Connection,
        client_id: int,
        ai: AIServices | None = None,
        deadline: float | None = None,
        statement_id: int | None = None,
    ):
        self.conn = conn
        self.client_id = client_id
        self.ai = ai
        self.deadline = deadline
        self.statement_id = statement_id

    def suggest(
        self,
        kind: str,
        description: str,
        names: list[str],
        cheque_number: str = "",
        exclude_id: int | None = None,
    ) -> Suggestion | None:
        text = normalize(description)
        if not text:
            return None
        found = self.match_without_ai(kind, description, names)
        if found is not None:
            return found
        cheque = self._cheque_match(kind, cheque_number, names, exclude_id)
        if cheque is not None:
            return cheque
        if self.ai is None or not names:
            return None
        try:
            if self.ai.decider is not None:
                return self._decide(kind, description, names)
        except AIBudgetExceeded:
            raise
        except AIServiceError as exc:
            log.warning("Matching for %r skipped: %s", description, exc)
        return None

    def match_without_ai(self, kind: str, description: str, names: list[str]) -> Suggestion | None:
        """Learned rules, then an active name in the text. Never calls the AI."""
        text = normalize(description)
        if not text:
            return None
        learned = self._learned(kind, text, names)
        if learned is not None:
            return learned
        name = self._name_match(text, names)
        if name is not None:
            return Suggestion(name, "name", None, normalize(name))
        return None

    def _name_match(self, text: str, names: list[str]) -> str | None:
        for name in sorted(names, key=len, reverse=True):
            normalized = normalize(name)
            if len(normalized) >= MIN_NAME_LENGTH and normalized in text:
                return name
        return None

    def _cheque_match(
        self,
        kind: str,
        cheque_number: str,
        names: list[str],
        exclude_id: int | None,
    ) -> Suggestion | None:
        """Reuse the fields already confirmed for the same cheque number on this account.

        Cheque numbers are digits, which normalize() drops, so they cannot be part of a
        learned pattern. An exact lookup keeps "CHQ 2211" from inheriting another cheque's
        vendor while still letting a row follow its own cheque across statements.
        """
        column = CHEQUE_COLUMNS.get(kind)
        if column is None:
            return None
        for row in self._cheque_history(column, cheque_number, exclude_id):
            value = (row[column] or "").strip()
            if value in names:
                return Suggestion(value, "cheque", 100.0, f"CHQ {cheque_number.strip()}")
        return None

    def cheque_type(self, cheque_number: str, exclude_id: int | None = None) -> str | None:
        """The type confirmed for the same cheque number on this account, if any.

        Only rows whose type was set by hand count; an automatic type is just the
        keyword classification and following it would make two rows chase each other.
        """
        for row in self._cheque_history("txn_type, auto_fields", cheque_number, exclude_id):
            if row["txn_type"] and "txn_type" not in json.loads(row["auto_fields"] or "{}"):
                return row["txn_type"]
        return None

    def _cheque_history(self, columns: str, cheque_number: str, exclude_id: int | None) -> list[sqlite3.Row]:
        """Rows with the given columns for the same cheque number on this account, newest first."""
        cheque = (cheque_number or "").strip()
        if not cheque or self.statement_id is None:
            return []
        return self.conn.execute(
            f"SELECT {columns} FROM statement_transactions st "
            "JOIN statements s ON s.id = st.statement_id "
            "WHERE s.client_id = ? AND st.cheque_number = ? AND st.id != ? "
            "AND s.account_name = (SELECT account_name FROM statements WHERE id = ?) "
            "ORDER BY st.id DESC",
            (self.client_id, cheque, exclude_id or 0, self.statement_id),
        ).fetchall()

    def learned_type(self, description: str) -> str | None:
        """The transaction type last confirmed for this description, if any."""
        text = normalize(description)
        if not text:
            return None
        found = _best_rule(
            self.conn.execute("SELECT pattern, target FROM match_type_rules WHERE client_id = ?", (self.client_id,)),
            text,
        )
        return found[0] if found is not None else None

    def _learned(self, kind: str, text: str, names: list[str]) -> Suggestion | None:
        rows = [
            row
            for row in self.conn.execute(
                "SELECT pattern, target FROM match_rules WHERE client_id = ? AND kind = ?", (self.client_id, kind)
            )
            if row["target"] in names  # an archived or removed target must not hide a rule that still works
        ]
        found = _best_rule(rows, text)
        if found is None:
            return None
        target, pattern, score, source = found
        return Suggestion(target, source, score, pattern)

    def _decide(self, kind: str, description: str, names: list[str]) -> Suggestion | None:
        examples = [
            f"{row['pattern']} -> {row['target']}"
            for row in self.conn.execute(
                "SELECT pattern, target FROM match_rules WHERE client_id = ? AND kind = ? "
                "ORDER BY updated_at DESC LIMIT 10",
                (self.client_id, kind),
            )
        ]
        label = KIND_LABELS.get(kind, kind.replace("_", " "))
        state = f"Bank or card description: {description}"
        if examples:
            state += "\nPrevious confirmed matches:\n" + "\n".join(examples)
        cache_key = self._cache_key(kind, description, names, examples)
        choice = self._cached_choice(cache_key)
        if choice is None:
            if self.deadline is not None and time.monotonic() >= self.deadline:
                raise AIBudgetExceeded
            choice = self.ai.decider.choose(
                state,
                f"Which {label} does this bank or card description most likely refer to? "
                f"Choose '{NO_MATCH_OPTION}' if none of the options fits.",
                [*names, NO_MATCH_OPTION],
            )
            self._store_choice(cache_key, choice)
        if choice.name not in names or choice.confidence * 100 < self.ai.threshold:
            return None
        return Suggestion(choice.name, "ai", round(choice.confidence * 100, 1))

    def _cache_key(self, kind: str, description: str, names: list[str], examples: list[str]) -> str:
        decider = self.ai.decider if self.ai else None
        payload = {
            "kind": kind,
            "description": normalize(description),
            "names": names,
            "examples": examples,
            "method": self.ai.method if self.ai else "",
            "model": getattr(decider, "model", ""),
            "url": getattr(decider, "url", ""),
        }
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def _cached_choice(self, cache_key: str) -> Choice | None:
        row = self.conn.execute(
            "SELECT choice_name, confidence, cost_usd FROM ai_match_cache WHERE client_id = ? AND cache_key = ?",
            (self.client_id, cache_key),
        ).fetchone()
        if row is None:
            return None
        return Choice(row["choice_name"], float(row["confidence"]), float(row["cost_usd"]))

    def _store_choice(self, cache_key: str, choice: Choice) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO ai_match_cache (client_id, cache_key, choice_name, confidence, cost_usd) "
            "VALUES (?, ?, ?, ?, ?)",
            (self.client_id, cache_key, choice.name, choice.confidence, choice.cost_usd),
        )
        # Commit now so the cache write does not hold a database lock during later AI calls.
        self.conn.commit()
