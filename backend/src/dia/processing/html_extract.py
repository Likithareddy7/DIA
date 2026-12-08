"""Extracts label/value pairs from the two-column tables used by the DIA mail templates."""

from __future__ import annotations

import re
from html import unescape
from html.parser import HTMLParser

_NON_ALNUM = re.compile(r"[^a-z0-9]")
_SPACES = re.compile(r"\s+")


def normalize_label(label: str) -> str:
    """'Customer WAN  IP', 'WAN IP&#39;s' and 'WAN IP's' all become 'customerwanip' or 'wanips'."""
    return _NON_ALNUM.sub("", unescape(label).lower())


def _clean(text: str) -> str:
    return _SPACES.sub(" ", unescape(text)).strip()


class _TableRowParser(HTMLParser):
    """Collects the cells of every leaf row (a row that contains no nested table).

    Cells are tracked per row, so rows of a table nested inside another table's cell are read too. Real Lumen
    emails (Outlook HTML) put their label/value tables inside an outer layout table.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._open_rows: list[dict] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            for row in self._open_rows:
                row["nested"] = True
        elif tag == "tr":
            self._open_rows.append({"cells": [], "nested": False, "depth": 0, "text": []})
        elif tag in ("td", "th") and self._open_rows:
            row = self._open_rows[-1]
            row["depth"] += 1
            if row["depth"] == 1:
                row["text"] = []
        elif tag == "br":
            self.handle_data(" ")  # "street<br>city" reads as "street city", not "streetcity"

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._open_rows and self._open_rows[-1]["depth"]:
            row = self._open_rows[-1]
            row["depth"] -= 1
            if row["depth"] == 0:
                row["cells"].append(_clean("".join(row["text"])))
        elif tag == "tr" and self._open_rows:
            row = self._open_rows.pop()
            if not row["nested"]:
                self.rows.append(row["cells"])

    def handle_data(self, data: str) -> None:
        if self._open_rows and self._open_rows[-1]["depth"] == 1:
            self._open_rows[-1]["text"].append(data)


def extract_labeled_pairs(html: str) -> dict[str, tuple[str, str]]:
    """Return {normalized_label: (label as written, value)} for every two-cell (label, value) row."""
    parser = _TableRowParser()
    parser.feed(html)
    parser.close()
    pairs: dict[str, tuple[str, str]] = {}
    for cells in parser.rows:
        if len(cells) == 2 and cells[0]:
            key = normalize_label(cells[0])
            # First occurrence wins: the header rows of the templates repeat no labels, but the
            # first match is the one that the Power Automate xpath expressions also return.
            pairs.setdefault(key, (cells[0], cells[1]))
    return pairs


def extract_pairs(html: str) -> dict[str, str]:
    """Return {normalized_label: value} for every two-cell (label, value) row in the HTML."""
    return {key: value for key, (_, value) in extract_labeled_pairs(html).items()}


def extract_text(text: str) -> str:
    """Plain-text body with tags removed, for keyword checks such as 'Firm Order Commitment'."""
    return _clean(re.sub(r"<[^>]+>", " ", text))
