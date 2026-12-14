"""Per-client keyword lists that classify statement transactions."""

from __future__ import annotations

import sqlite3

from ibk.services.matching import normalize

LISTS = ("payment", "return", "deposit")

LIST_TITLES = {
    "payment": "Payment keywords",
    "return": "Return keywords",
    "deposit": "Deposit keywords",
}

LIST_HINTS = {
    "payment": "Credit card payments and bank transfers to a card. Matching credit card lines become Payments.",
    "return": "Refund hints. A bank credit matching these is exported as a refund (a negative bill and a deposit).",
    "deposit": "Hints for deposits. Deposits are kept in IBK but not exported to IIF.",
}

DEFAULTS = {
    "payment": ("PAYMENT", "PYMT", "THANK YOU", "MONEY ACCOUNT"),
    "return": ("RETURN", "REFUND", "REVERSAL", "REVERSED"),
    "deposit": ("DEPOSIT", "MOBILE DEPOSIT", "CHEQUE DEPOSIT"),
}


class KeywordError(ValueError):
    pass


def seed_defaults(conn: sqlite3.Connection, client_id: int) -> None:
    for list_name, words in DEFAULTS.items():
        for word in words:
            conn.execute(
                "INSERT OR IGNORE INTO statement_keywords (client_id, list_name, keyword) VALUES (?, ?, ?)",
                (client_id, list_name, word),
            )


def keywords(conn: sqlite3.Connection, client_id: int, list_name: str) -> list[tuple[int, str]]:
    rows = conn.execute(
        "SELECT id, keyword FROM statement_keywords WHERE client_id = ? AND list_name = ? ORDER BY keyword",
        (client_id, list_name),
    )
    return [(row["id"], row["keyword"]) for row in rows]


def keyword_texts(conn: sqlite3.Connection, client_id: int, list_name: str) -> list[str]:
    return [word for _, word in keywords(conn, client_id, list_name)]


def add_keyword(conn: sqlite3.Connection, client_id: int, list_name: str, raw: str) -> None:
    if list_name not in LISTS:
        raise KeywordError("Unknown keyword list.")
    word = " ".join(raw.split()).upper()
    if not word:
        raise KeywordError("Enter a keyword.")
    if len(word) > 40:
        raise KeywordError("Keywords must be 40 characters or fewer.")
    try:
        conn.execute(
            "INSERT INTO statement_keywords (client_id, list_name, keyword) VALUES (?, ?, ?)",
            (client_id, list_name, word),
        )
    except sqlite3.IntegrityError as exc:
        raise KeywordError(f'"{word}" is already in this list.') from exc
    conn.commit()


def delete_keyword(conn: sqlite3.Connection, client_id: int, keyword_id: int) -> None:
    conn.execute("DELETE FROM statement_keywords WHERE id = ? AND client_id = ?", (keyword_id, client_id))
    conn.commit()


def contains_keyword(description: str, words: list[str]) -> bool:
    text = normalize(description)
    return any(normalize(word) and normalize(word) in text for word in words)
