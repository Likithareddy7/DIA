"""Demo rounds: an empty queue gets one new Lumen email per template, and each one reaches its intended outcome."""

from __future__ import annotations

import json

from dataclasses import replace
from datetime import datetime

import pytest

from dia.config import AiSettings, load_settings
from dia.delivery import OutboxDelivery
from dia.demo_round import ROUND_ROUTES, SCENARIOS, queue_demo_round
from dia.domain import FailureReason, MailStatus, RawMail
from dia.html_mail import _build_message
from dia.integrations.json_store import JsonStore
from dia.integrations.servicenow import MockServiceNow
from dia.integrations.sharepoint import MockSharePoint
from dia.pipeline import Pipeline
from dia.service import enabled_routes
from dia.storage import MailRepository
from dia.workflow import Workflow

EXPECTED = {
    "sent": (MailStatus.SENT, None),
    "system_filled": (MailStatus.PENDING, FailureReason.SYSTEM_FILLED),
    "fallout": (MailStatus.FAILED, FailureReason.ORDER_NOT_FOUND),
}


class StubSource:
    def __init__(self, mails):
        self._mails = mails

    def fetch(self):
        yield from self._mails


@pytest.fixture
def settings(tmp_path):
    base = load_settings()
    return replace(
        base,
        mock_store_path=tmp_path / "mock.json",
        outbox_dir=tmp_path / "outbox",
        html_mail_dir=tmp_path / "queue",
        integrations=replace(base.integrations, servicenow_mode="mock", sharepoint_mode="mock"),
        ai=AiSettings(),
    )


def _raw(path, n: int) -> RawMail:
    message = _build_message(path, "from@example.com", "dia-inbox@dia.local")
    html = message.get_body(("html",)).get_content()
    return RawMail(f"demo-{n}", str(message["Subject"]), str(message["From"]), datetime(2026, 12, 9, 9, n),
                   ("dia-inbox@dia.local",), body_text="", body_html=html)


def test_each_round_brings_one_email_per_template_with_rotating_outcomes(settings):
    store = JsonStore(settings.mock_store_path)
    servicenow = MockServiceNow(store)
    repository = MailRepository(settings.database_url)
    workflow = Workflow(settings, servicenow=servicenow, sharepoint=MockSharePoint(store),
                        delivery=OutboxDelivery(settings.outbox_dir))
    routes = enabled_routes(settings)
    queue, state = settings.html_mail_dir, settings.html_mail_dir / "demo_rounds.json"
    templates = [r for r in ROUND_ROUTES if routes is None or r in routes]
    orders: set[str] = set()

    for round_no in range(3):
        files = queue_demo_round(queue, state, servicenow, routes)
        assert len(files) == len(templates) + 1  # plus the duplicate of one sent email
        assert queue_demo_round(queue, state, servicenow, routes) == []  # not while the queue still has mail
        mails = [_raw(path, round_no * 10 + i) for i, path in enumerate(files)]
        Pipeline(StubSource(mails), workflow, repository).run()
        for i, (route, mail) in enumerate(zip(templates, mails[:-1])):
            record = repository.get_mail(mail.message_id)
            scenario = SCENARIOS[(round_no + i) % len(SCENARIOS)]
            assert record.category == route.value, mail.subject
            assert (record.status, record.failure_reason) == EXPECTED[scenario], (route, scenario, record.failure_detail)
            order = mail.subject.rsplit(" ", 1)[-1]
            assert order not in orders  # every email has its own order number
            orders.add(order)
        duplicate = repository.get_mail(mails[-1].message_id)
        assert duplicate.status is MailStatus.CANCELLED and duplicate.failure_reason is None  # skipped: already sent
        assert "duplicate" in files[-1].name
        for path in files:  # Run now archives the files it sends
            path.unlink()


def test_reset_demo_starts_from_nothing_and_keeps_a_backup(settings, tmp_path):
    from dia.demo_round import reset_demo

    settings = replace(settings, maildev=replace(settings.maildev, api_url="http://127.0.0.1:9"))  # MailDev not running
    store = JsonStore(settings.mock_store_path)
    store.collection("sharepoint").append({"Title": "OPP-1001", "IPConfigEmail": True, "IPConfigEmailSentOn": "x"})
    store.save()
    repository = MailRepository(settings.database_url)
    queue_demo_round(settings.html_mail_dir, settings.html_mail_dir / "demo_rounds.json", MockServiceNow(store), None)
    mail = _raw(sorted(settings.html_mail_dir.glob("*.html"))[0], 1)
    Pipeline(StubSource([mail]), Workflow(settings, servicenow=MockServiceNow(store), sharepoint=MockSharePoint(store),
                                          delivery=OutboxDelivery(settings.outbox_dir)), repository).run()
    assert repository.get_mail(mail.message_id) is not None

    lines = reset_demo(settings)

    assert repository.get_mail(mail.message_id) is None
    row = next(r for r in JsonStore(settings.mock_store_path).collection("sharepoint") if r["Title"] == "OPP-1001")
    assert row["IPConfigEmail"] is False and "IPConfigEmailSentOn" not in row
    assert list(settings.html_mail_dir.glob("*.html")) == []
    backup = next((tmp_path / "backups").glob("before-reset-*"))
    assert "mails" in json.loads((backup / "database.json").read_text()) and list((backup / "mail_queue").glob("*.html"))
    assert any("MailDev inbox not emptied" in line for line in lines)
    assert (settings.html_mail_dir / "demo_rounds.json").exists()  # order numbers keep counting up
