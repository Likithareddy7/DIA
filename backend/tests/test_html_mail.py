from __future__ import annotations

from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

import pytest

from dia.config import load_settings
from dia.domain import RawMail, Route
from dia.html_mail import send_html_files
from dia.processing.parse import parse
from dia.processing.routing import classify


def test_send_html_files_sends_in_sorted_order_and_archives(tmp_path, monkeypatch):
    settings = load_settings()
    folder = tmp_path / "queue"
    folder.mkdir()
    (folder / "zebra.html").write_text("<p>Zebra</p>", encoding="utf-8")
    (folder / "Alpha.HTML").write_text("<p>Alpha</p>", encoding="utf-8")
    (folder / "ignore.txt").write_text("not HTML", encoding="utf-8")
    (folder / "nested").mkdir()
    (folder / "nested" / "nested.html").write_text("<p>Nested</p>", encoding="utf-8")
    delivered: list[EmailMessage] = []

    def fake_send_smtp(maildev, message, recipients):
        assert maildev == settings.maildev
        assert recipients == (settings.maildev.dia_folder_address,)
        delivered.append(message)

    monkeypatch.setattr("dia.html_mail.send_smtp", fake_send_smtp)

    sent = send_html_files(settings, folder)

    assert [path.name for path in sent] == ["Alpha.HTML", "zebra.html"]
    assert [message["Subject"] for message in delivered] == ["Alpha", "zebra"]
    assert delivered[0]["From"] == settings.from_address
    assert delivered[0]["To"] == settings.maildev.dia_folder_address
    assert delivered[0].get_body(("html",)).get_content().strip() == "<p>Alpha</p>"
    assert sorted(path.name for path in (folder / "sent").iterdir()) == ["Alpha.HTML", "zebra.html"]
    assert send_html_files(settings, folder) == []
    assert len(delivered) == 2


def test_html_mail_metadata_makes_ip_config_template_routable(tmp_path, monkeypatch):
    settings = load_settings()
    folder = tmp_path / "queue"
    folder.mkdir()
    (folder / "ip_config.html").write_text(
        """<!DOCTYPE html>
<html><head>
<meta name="dia-sender" content="orderspecialist@lutest.com">
<meta name="dia-subject" content="IP Config - Brightspeed Order BRSPD12345">
</head><body><table>
<tr><td>Order Number</td><td>BRSPD12345</td></tr>
<tr><td>Customer name</td><td>Acme</td></tr>
<tr><td>Service location</td><td>1 Main St</td></tr>
<tr><td>Service ID</td><td>SVC-1</td></tr>
<tr><td>WAN IPv4</td><td>203.0.113.1/30</td></tr>
<tr><td>LAN IPv4</td><td>192.0.2.0/29</td></tr>
<tr><td>Customer Peer IPv4</td><td>203.0.113.2/30</td></tr>
<tr><td>Lumen (Gateway) Peer IPv4</td><td>203.0.113.3/30</td></tr>
</table></body></html>""",
        encoding="utf-8",
    )
    delivered: list[EmailMessage] = []
    monkeypatch.setattr("dia.html_mail.send_smtp", lambda _settings, message, _recipients: delivered.append(message))

    send_html_files(settings, folder)

    message = delivered[0]
    raw = RawMail(
        message_id="test-ip-config",
        subject=message["Subject"],
        sender=message["From"],
        recipients=(settings.maildev.dia_folder_address,),
        received_at=datetime(2026, 11, 26),
        body_text="",
        body_html=message.get_body(("html",)).get_content(),
    )
    route = classify(raw)
    assert route is Route.IP_CONFIG
    parsed = parse(raw, route)
    assert parsed.order_number == "BRSPD12345"
    assert {"wan_ip", "customer_wan_ip", "customer_gateway_ip", "customer_lan_ip"} <= parsed.fields.keys()


def test_send_html_files_keeps_failed_file_queued(tmp_path, monkeypatch):
    settings = load_settings()
    folder = tmp_path / "queue"
    folder.mkdir()
    queued = folder / "mail.html"
    queued.write_text("<p>Mail</p>", encoding="utf-8")

    def fail_send(*args):
        raise OSError("SMTP unavailable")

    monkeypatch.setattr("dia.html_mail.send_smtp", fail_send)

    with pytest.raises(OSError, match="SMTP unavailable"):
        send_html_files(settings, folder)

    assert queued.exists()
    assert not (folder / "sent" / "mail.html").exists()


def test_send_html_files_requires_a_folder(tmp_path):
    settings = load_settings()

    with pytest.raises(FileNotFoundError, match="does not exist"):
        send_html_files(settings, tmp_path / "missing")

    file_path = tmp_path / "not-a-folder"
    file_path.write_text("", encoding="utf-8")
    with pytest.raises(NotADirectoryError, match="not a folder"):
        send_html_files(settings, file_path)
