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
NO_MATCH_OPTION = "No matching option"
KIND_LABELS = {
    "vendor": "vendor",
    "customer": "customer",
    "expense_account": "expense account",
}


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
    source: str  # learned, name, ai
    score: float | None = None  # percent, shown for learned and ai matches
    matched: str = ""  # the stored text the match came from


def learn(conn: sqlite3.Connection, client_id: int, kind: str, description: str, target: str) -> None:
    pattern = normalize(description)
    if len(pattern) < MIN_PATTERN_LENGTH or not target:
        return
    conn.execute(
        "INSERT INTO match_rules (client_id, kind, pattern, target) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (client_id, kind, pattern) DO UPDATE SET target = excluded.target, "
        "updated_at = datetime('now')",
        (client_id, kind, pattern, target),
    )


class Matcher:
    def __init__(
        self,
        conn: sqlite3.Connection,
        client_id: int,
        ai: AIServices | None = None,
        deadline: float | None = None,
    ):
        self.conn = conn
        self.client_id = client_id
        self.ai = ai
        self.deadline = deadline

    def suggest(self, kind: str, description: str, names: list[str]) -> Suggestion | None:
        text = normalize(description)
        if not text:
            return None
        learned = self._learned(kind, text, names)
        if learned is not None:
            return learned
        for name in sorted(names, key=len, reverse=True):
            normalized = normalize(name)
            if len(normalized) >= MIN_NAME_LENGTH and normalized in text:
                return Suggestion(name, "name", None, normalized)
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

    def _learned(self, kind: str, text: str, names: list[str]) -> Suggestion | None:
        best: tuple[int, str, str] | None = None
        for row in self.conn.execute(
            "SELECT pattern, target FROM match_rules WHERE client_id = ? AND kind = ?", (self.client_id, kind)
        ):
            if row["pattern"] in text and (best is None or len(row["pattern"]) > best[0]):
                best = (len(row["pattern"]), row["target"], row["pattern"])
        if best is None or best[1] not in names:
            return None
        return Suggestion(best[1], "learned", 100.0, best[2])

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
