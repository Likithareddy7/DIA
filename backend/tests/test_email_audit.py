"""Email audit trail: each time DIA acts on a Lumen email, one email_audit row keeps the Lumen email, the
Brightspeed email, the ServiceNow notes and fields, and the SharePoint tracker update together."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import pytest

from dia.config import AiSettings, load_settings
from dia.delivery import OutboxDelivery
from dia.domain import FailureReason, MailStatus, RawMail, Route
from dia.history import TRIGGER_APPROVED, TRIGGER_AUTOMATIC
from dia.integrations.json_store import JsonStore
from dia.integrations.servicenow import MockServiceNow
from dia.integrations.sharepoint import MockSharePoint
from dia.pipeline import Pipeline
from dia.samples import build_catalog, seed_mock_store
from dia.service import send_review
from dia.storage import MailRepository
from dia.workflow import FLAGS, Workflow


class StubSource:
    def __init__(self, mails: list[RawMail]) -> None:
        self._mails = mails

    def fetch(self):
        yield from self._mails


def _raw(sample) -> RawMail:
    return RawMail(
        message_id=f"sample-{sample.number:02d}",
        subject=sample.subject,
        sender=sample.sender,
        recipients=("dia-inbox@dia.local",),
        received_at=datetime(2026, 11, 23, 9, 0),
        body_text=sample.text,
        body_html=sample.html,
    )


@pytest.fixture
def settings(tmp_path):
    base = load_settings()
    return replace(
        base,
        mock_store_path=tmp_path / "mock.json",
        outbox_dir=tmp_path / "outbox",
        integrations=replace(base.integrations, servicenow_mode="mock", sharepoint_mode="mock"),
        ai=AiSettings(),
    )


@pytest.fixture
def processed(settings):
    store = JsonStore(settings.mock_store_path)
    catalog = build_catalog()
    seed_mock_store(store, catalog)
    workflow = Workflow(settings, servicenow=MockServiceNow(store), sharepoint=MockSharePoint(store),
                        delivery=OutboxDelivery(settings.outbox_dir), clock=lambda: datetime(2026, 11, 23, 10, 0))
    repository = MailRepository(settings.database_url)
    raws = {raw.message_id: raw for raw in (_raw(sample) for sample in catalog)}
    Pipeline(StubSource(list(raws.values())), workflow, repository).run()
    return repository, raws, store


def test_customer_email_sent_automatically_has_one_complete_audit_row(processed):
    repository, raws, store = processed
    sent = [r for r in repository.list_mails("2026-11-23", status=MailStatus.SENT.value)
            if r.category in {route.value for route in FLAGS}]
    assert sent
    for record in sent:
        rows = repository.list_audit(message_id=record.message_id)
        assert len(rows) == 1, record.message_id
        row = rows[0]
        raw = raws[record.message_id]
        # The Lumen email, exactly as received
        assert (row["lumen_sender"], row["lumen_subject"], row["lumen_html"]) == (raw.sender, raw.subject, raw.body_html)
        assert row["outcome"] == "SENT" and row["triggered_by"] == TRIGGER_AUTOMATIC
        assert row["template"] == record.category
        # The Brightspeed email that went out
        if row["email_route"] is not None:
            assert row["email_route"] == record.category
            assert row["email_html"] and row["email_subject"] and row["email_to"]
            assert row["email_sent_at"]
        # ServiceNow notes and fields as written
        order = next(o for o in store.collection("servicenow") if o["sys_id"] == row["servicenow_sys_id"])
        assert row["servicenow_order_notes"] == order["u_m_order_notes"]
        assert row["servicenow_work_notes"] == order["u_work_notes"]
        assert row["servicenow_fields"]["u_m_order_notes"] == order["u_m_order_notes"]
        # SharePoint tracker: the sent flag and its sent-on value
        if row["email_route"] is not None:
            flag, sent_on = FLAGS[Route(record.category)]
            assert row["sharepoint_flag"] == flag
            assert row["sharepoint_sent_on"] and row["sharepoint_fields"][sent_on] == row["sharepoint_sent_on"]


def test_fallout_alert_is_audited_and_pending_review_is_not(processed):
    repository, _, _ = processed
    fallouts = [r for r in repository.list_mails("2026-11-23", status=MailStatus.FAILED.value)
                if r.failure_reason is FailureReason.ORDER_NOT_FOUND]
    assert fallouts
    for record in fallouts:
        rows = repository.list_audit(message_id=record.message_id)
        assert len(rows) == 1
        assert rows[0]["outcome"] == "FAILED"
        assert rows[0]["email_route"] == Route.SALESFORCE_FALLOUT.value
        assert rows[0]["servicenow_sys_id"] is None and rows[0]["sharepoint_flag"] is None

    for record in repository.list_mails("2026-11-23", status=MailStatus.PENDING.value):
        assert repository.list_audit(message_id=record.message_id) == []  # nothing sent or updated yet


def test_approving_a_review_adds_an_audit_row_and_sharepoint_history(settings, processed):
    repository, _, _ = processed
    pending = [r for r in repository.list_mails("2026-11-23", status=MailStatus.PENDING.value)
               if repository.get_review(r.message_id)[0].get("draft")]
    assert pending
    message_id = pending[0].message_id
    assert repository.approve_review(message_id)

    send_review(settings, repository, message_id)

    rows = repository.list_audit(message_id=message_id)
    assert len(rows) == 1 and rows[0]["triggered_by"] == TRIGGER_APPROVED and rows[0]["outcome"] == "SENT"
    assert rows[0]["email_html"] and rows[0]["sharepoint_flag"]
    kinds = [event["kind"] for event in repository.list_events(message_id)]
    assert "SHAREPOINT_UPDATED" in kinds and "SERVICENOW_UPDATED" in kinds
    assert repository.list_audit(order_number=rows[0]["order_number"])  # also found by order number
