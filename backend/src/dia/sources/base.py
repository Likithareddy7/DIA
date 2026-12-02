"""Mail source contract. Sources only read mail; they never move, delete or change it."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Protocol

from dia.domain import RawMail


class MailSource(Protocol):
    name: str

    def fetch(self) -> Iterator[RawMail]:
        """Yield raw mails from the source, newest first."""
        ...
