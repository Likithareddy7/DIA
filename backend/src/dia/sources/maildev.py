"""Reads DIA mails from MailDev through its REST API (GET /api/email), using only the standard library."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any
from urllib.request import urlopen

from dia.config import MailDevSettings
from dia.domain import RawMail


class MailDevSource:
    """The 'DIA folder': mails whose To-list contains the DIA mailbox address."""

    name = "maildev"

    def __init__(self, settings: MailDevSettings, timeout: int = 15) -> None:
        self._settings = settings
        self._timeout = timeout

    def fetch(self) -> Iterator[RawMail]:
        listed = [entry for entry in self._get_json("/api/email") if self._in_dia_folder(entry)]
        for entry in sorted(listed, key=lambda item: item.get("time") or ""):
            # Opening a mail through its detail endpoint is what sets MailDev's read flag to true.
            item = self._get_json(f"/api/email/{entry['id']}")
            yield RawMail(
                message_id=str(item.get("id", "")),
                subject=item.get("subject") or "",
                sender=_first_address(item.get("from")),
                received_at=_timestamp(item.get("time")),
                recipients=tuple(_addresses(item.get("to"))),
                body_text=item.get("text") or "",
                body_html=item.get("html") or "",
            )

    def _in_dia_folder(self, entry: dict[str, Any]) -> bool:
        return self._settings.dia_folder_address in _addresses(entry.get("to"))

    def _get_json(self, path: str) -> Any:
        url = f"{self._settings.api_url}{path}"
        with urlopen(url, timeout=self._timeout) as response:  # noqa: S310 - local MailDev
            return json.loads(response.read().decode("utf-8"))


def _addresses(entries: Any) -> list[str]:
    if not entries:
        return []
    return [str(entry.get("address", "")).lower() for entry in entries if entry.get("address")]


def _first_address(entries: Any) -> str:
    addresses = _addresses(entries)
    return addresses[0] if addresses else ""


def _timestamp(value: Any) -> datetime:
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            pass
    return datetime.now(timezone.utc)
