"""Reads QuickBooks IIF files. Pure parsing: no database or file access."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field


class IifError(ValueError):
    """The file is not a usable QuickBooks IIF file."""


@dataclass
class IifFile:
    header: dict[str, str] = field(default_factory=dict)
    records: dict[str, list[dict[str, str]]] = field(default_factory=dict)
    # File order matters for blocks such as STAX ... ENDTAX, whose records
    # share the INVITEM tag with ordinary items.
    ordered: list[tuple[str, dict[str, str]]] = field(default_factory=list)

    def rows(self, tag: str) -> list[dict[str, str]]:
        return self.records.get(tag, [])


def decode(data: bytes) -> str:
    """QuickBooks writes Windows-1252 text unless the file is UTF-8."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def parse(data: bytes) -> IifFile:
    text = decode(data)
    result = IifFile()
    headers: dict[str, list[str]] = {}

    for row in csv.reader(io.StringIO(text), delimiter="\t", quotechar='"'):
        if not row or not row[0].strip():
            continue
        tag = row[0].strip()
        if tag.startswith("!"):
            headers[tag[1:]] = [column.strip() for column in row[1:]]
            continue
        if tag == "HDR":
            record = dict(zip(headers.get("HDR", []), row[1:]))
            result.header = record
            result.ordered.append((tag, record))
            continue
        columns = headers.get(tag)
        if columns is None:
            # QuickBooks omits !ENDTAX even though the row marks the end of a
            # sales-tax group. Keep structural rows like this in file order.
            if tag != "ENDTAX":
                continue
            record = {}
        else:
            record = {name: value for name, value in zip(columns, row[1:]) if name}
        result.records.setdefault(tag, []).append(record)
        result.ordered.append((tag, record))

    return result
