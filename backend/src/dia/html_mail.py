"""Send manually queued HTML files to the DIA mailbox on MailDev."""

from __future__ import annotations

from datetime import datetime
from email.message import EmailMessage
from email.utils import format_datetime
from html.parser import HTMLParser
from pathlib import Path

from dia.config import Settings
from dia.delivery import send_smtp


class _MailMetadataParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.sender: str | None = None
        self.subject: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "meta":
            return
        metadata = {name.lower(): value for name, value in attrs}
        name = (metadata.get("name") or "").lower()
        content = metadata.get("content")
        if not content:
            return
        if name == "dia-sender":
            self.sender = content.strip()
        elif name == "dia-subject":
            self.subject = content.strip()


def send_html_files(settings: Settings, folder: Path) -> list[Path]:
    """Send queued HTML files in name order and archive each successful send."""
    if not folder.exists():
        raise FileNotFoundError(f"HTML mail folder does not exist: {folder}")
    if not folder.is_dir():
        raise NotADirectoryError(f"HTML mail path is not a folder: {folder}")

    files = sorted(
        (path for path in folder.iterdir() if path.is_file() and path.suffix.lower() == ".html"),
        key=lambda path: path.name.casefold(),
    )
    if not files:
        return []

    archive = folder / "sent"
    archive.mkdir(exist_ok=True)
    sent: list[Path] = []
    for path in files:
        message = _build_message(path, settings.from_address, settings.maildev.dia_folder_address)
        send_smtp(settings.maildev, message, (settings.maildev.dia_folder_address,))
        path.replace(_archive_destination(archive, path))
        sent.append(path)
    return sent


def _build_message(path: Path, from_address: str, recipient: str) -> EmailMessage:
    html_body = path.read_text(encoding="utf-8")
    metadata = _MailMetadataParser()
    metadata.feed(html_body)
    metadata.close()

    message = EmailMessage()
    message["From"] = metadata.sender or from_address
    message["To"] = recipient
    message["Subject"] = metadata.subject or path.stem
    message["Date"] = format_datetime(datetime.now().astimezone())
    message.set_content("This message is HTML. Please view it in an HTML-capable client.")
    message.add_alternative(html_body, subtype="html")
    return message


def _archive_destination(archive: Path, path: Path) -> Path:
    destination = archive / path.name
    suffix = 1
    while destination.exists():
        destination = archive / f"{path.stem} ({suffix}){path.suffix}"
        suffix += 1
    return destination
