"""Delivery layer: how an outbound DIA mail leaves the system.

Every sender implements the same `Delivery` protocol, so the workflow never knows where a mail goes.
- OutboxDelivery writes a formatted JSON file (plus the HTML body) to the outbox folder. Used by the POC.
- SmtpDelivery sends a real mail through the SMTP server (MailDev here). Used for end-to-end testing.
- A real SFMC or Outlook sender plugs in later by implementing `send`.
"""

from __future__ import annotations

import json
import smtplib
from dataclasses import asdict, dataclass
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from dia.config import MailDevSettings

if TYPE_CHECKING:
    from dia.storage import MailRepository


@dataclass(frozen=True)
class OutboundMail:
    route: str
    order_number: str
    from_address: str
    to: tuple[str, ...]
    bcc: tuple[str, ...]
    subject: str
    html_body: str
    created_at: datetime
    # The inbound mail this outbound mail answers. Lets the dashboard show what was sent for each entry.
    source_message_id: str = ""


class Delivery(Protocol):
    def send(self, mail: OutboundMail) -> None:
        """Deliver the mail or raise an exception. Callers turn exceptions into SEND_ERROR."""
        ...


class OutboxDelivery:
    def __init__(self, outbox_dir: Path) -> None:
        self._dir = outbox_dir
        self._dir.mkdir(parents=True, exist_ok=True)

    def send(self, mail: OutboundMail) -> None:
        stamp = mail.created_at.strftime("%Y%m%d_%H%M%S_%f")
        base = self._dir / f"{stamp}_{mail.route}_{mail.order_number}"
        payload = asdict(mail) | {"created_at": mail.created_at.isoformat()}
        base.with_suffix(".json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
        base.with_suffix(".html").write_text(mail.html_body, encoding="utf-8")


class SmtpDelivery:
    def __init__(self, settings: MailDevSettings, timeout: int = 15) -> None:
        self._settings = settings
        self._timeout = timeout

    def send(self, mail: OutboundMail) -> None:
        send_smtp(self._settings, to_message(mail), mail.to + mail.bcc)


class CompositeDelivery:
    """Sends through several deliveries in order, e.g. outbox copy plus SMTP."""

    def __init__(self, deliveries: list[Delivery]) -> None:
        self._deliveries = deliveries

    def send(self, mail: OutboundMail) -> None:
        for delivery in self._deliveries:
            delivery.send(mail)


class RecordingDelivery:
    """Delivers through another delivery, then keeps a copy (recipients, subject, HTML) for the dashboard."""

    def __init__(self, inner: Delivery, repository: "MailRepository", clock=datetime.now) -> None:
        self._inner = inner
        self._repo = repository
        self._clock = clock

    def send(self, mail: OutboundMail) -> None:
        self._inner.send(mail)
        if not mail.source_message_id:
            return
        now = self._clock()
        self._repo.save_sent_email(
            mail.source_message_id, now, mail.route, mail.to, mail.bcc, mail.subject, mail.html_body
        )
        self._repo.add_event(
            mail.source_message_id,
            now,
            "EMAIL_SENT",
            detail=f"{mail.subject} · to {mail.to[0] if mail.to else '—'}"
            + (f" and {len(mail.to) - 1} more" if len(mail.to) > 1 else ""),
            order_number=mail.order_number,
        )


def to_message(mail: OutboundMail) -> EmailMessage:
    message = EmailMessage()
    message["From"] = mail.from_address
    message["To"] = ", ".join(mail.to)
    message["Subject"] = mail.subject
    message.set_content("This message is HTML. Please view it in an HTML-capable client.")
    message.add_alternative(mail.html_body, subtype="html")
    return message


def send_smtp(settings: MailDevSettings, message: EmailMessage, recipients: tuple[str, ...]) -> None:
    """Send one message over plain SMTP. MailDev needs no authentication."""
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
        smtp.send_message(message, to_addrs=list(recipients))
