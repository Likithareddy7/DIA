"""Review rules from the Prabhu feedback round (points 1, 4 and 6).

Points 2 (auto-send) and 5 (AI-checked label changes) are Suriya's code on main; their tests are in
test_pipeline.py, test_ai_scan.py and test_dashboard_api.py.

- A lower-level email is not sent once a higher-level one went out for the order (e.g. Connection Notice).
- The dashboard counts what was not sent in two groups (pending review, fallout).
- Dashboard date ranges can be any length, so emails older than 90 days can be found.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from dia.api import create_app
from dia.config import AiSettings, ReviewSettings, load_settings
from dia.delivery import OutboxDelivery, RecordingDelivery
from dia.domain import FailureReason, MailStatus, RawMail
from dia.integrations.json_store import JsonStore
from dia.integrations.servicenow import MockServiceNow
from dia.integrations.sharepoint import MockSharePoint
from dia.pipeline import Pipeline
from dia.samples import build_catalog, seed_mock_store
from dia.storage import MailRepository
from dia.workflow import Workflow

DAY = "2026-11-23"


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
        integrations=replace(base.integrations, servicenow_mode="mock", sharepoint_mode="mock"),
        ai=AiSettings(),
        review=ReviewSettings(),
    )


@pytest.fixture
def store(settings):
    json_store = JsonStore(settings.mock_store_path)
    seed_mock_store(json_store, build_catalog())
    return json_store


@pytest.fixture
def repository(settings):
    return MailRepository(settings.database_url)


def _sample(family: str, variant: int = 1):
    return next(s for s in build_catalog() if s.family == family and s.variant == variant)


def _raw(sample, message_id: str | None = None, html: str | None = None, received_at=datetime(2026, 11, 23, 9, 0)):
    return RawMail(message_id or f"sample-{sample.number:02d}", sample.subject, sample.sender, received_at,
                   ("dia-inbox@dia.local",), body_text=sample.text, body_html=html if html is not None else sample.html)


def _rows(sample) -> list[tuple[str, str]]:
    return re.findall(r"<tr><td>(.*?)</td><td>(.*?)</td></tr>", sample.html)


def _table(rows) -> str:
    return "<table>" + "".join(f"<tr><td>{label}</td><td>{value}</td></tr>" for label, value in rows) + "</table>"


def _workflow(settings, store, repository, require_approval=False) -> Workflow:
    return Workflow(settings, servicenow=MockServiceNow(store), sharepoint=MockSharePoint(store),
                    delivery=RecordingDelivery(OutboxDelivery(settings.outbox_dir), repository),
                    require_approval=require_approval)


def _run(settings, store, repository, *mails, require_approval=False):
    Pipeline(StubSource(list(mails)), _workflow(settings, store, repository, require_approval), repository).run()


def _set_flag(store, order: str, column: str) -> None:
    rows = store.collection("sharepoint")
    row = next(r for r in rows if r["Title"] == order)
    row[column] = True
    store.save()


# --- Point 6: higher-level emails supersede lower-level ones -------------------------------------------------


def test_lower_level_email_is_not_sent_after_a_connection_notice(settings, store, repository):
    sample = _sample("ip_config")
    _set_flag(store, sample.order, "ConnNoticeEmail")
    _run(settings, store, repository, _raw(sample))

    record = repository.get_mail(f"sample-{sample.number:02d}")
    assert record.status is MailStatus.CANCELLED and record.failure_reason is FailureReason.SUPERSEDED
    assert record.failure_detail == (
        "Connection Notice already sent for this order, so the IP Config email is not needed"
    )
    assert not list(settings.outbox_dir.glob("*.json"))
    event = repository.list_events(record.message_id)[-1]
    assert (event["kind"], event["reason"]) == ("SKIPPED", "SUPERSEDED")


def test_same_level_email_is_still_sent(settings, store, repository):
    sample = _sample("ip_config")
    _set_flag(store, sample.order, "FOCEmail")  # FOC and IP Config are both "design, build & test"
    _run(settings, store, repository, _raw(sample))
    assert repository.get_mail(f"sample-{sample.number:02d}").status is MailStatus.SENT


@pytest.mark.parametrize(("sender", "subject_gap"), [
    ("orderspecialist@lutest.com", "  "),  # Order Specialist branch keeps the double space
    ("dfcasehandler@lumen.com", " "),      # DF Case Handler branch uses a single space
])
def test_connection_notice_subject_depends_on_branch(settings, store, repository, sender, subject_gap):
    sample = _sample("connection_notice")
    mail = replace(_raw(sample), sender=sender)
    _run(settings, store, repository, mail)
    subject = next(json.loads(f.read_text(encoding="utf-8"))["subject"] for f in settings.outbox_dir.glob("*.json"))
    assert subject == f"Brightspeed Order {sample.order}{subject_gap}- Connection Notice and Activation"


@pytest.mark.parametrize(("sender", "expected_wording"), [
    ("dfcasehandler@lumen.com", "Connection Notice either due to Order"),  # flow's DF fallout wording
    ("orderspecialist@lutest.com", "Automation failed due to Opportunity ID"),  # generic fallout for other branches
])
def test_missing_order_fallout_wording_depends_on_branch(settings, store, repository, sender, expected_wording):
    sample = _sample("connection_notice", 4)  # variant 4: order is not in ServiceNow, so it falls out
    _run(settings, store, repository, replace(_raw(sample), sender=sender))
    fallouts = [json.loads(f.read_text(encoding="utf-8")) for f in settings.outbox_dir.glob("*.json")]
    assert any(expected_wording in f["html_body"] for f in fallouts)


def test_delay_notice_only_adds_a_work_note(settings, store, repository):
    """Customer Delay (delay notice): ServiceNow gets a work note and nothing else; no email, no tracker update."""
    sample = _sample("connection_notice")
    order = next(r for r in store.collection("servicenow") if sample.order in r.values())
    before = dict(order)
    mail = replace(_raw(sample, "delay-1"), sender="orderspecialist@lutest.com",
                   subject=f"Customer Delay for {sample.order}")
    _run(settings, store, repository, mail)

    after = next(r for r in store.collection("servicenow") if r["sys_id"] == before["sys_id"])
    changed = {k for k in after if after.get(k) != before.get(k)}
    assert changed == {"u_work_notes"}
    assert after["u_work_notes"].startswith("Order received Connection Notice with Customer Delay on ")
    assert repository.get_mail("delay-1").status is MailStatus.SENT
    assert not list(settings.outbox_dir.glob("*.json"))  # no customer email


def test_order_confirmation_is_superseded_by_any_later_milestone(settings, store, repository):
    sample = _sample("order_confirmation")
    _set_flag(store, sample.order, "IPConfigEmail")
    _run(settings, store, repository, _raw(sample))
    record = repository.get_mail(f"sample-{sample.number:02d}")
    assert record.failure_reason is FailureReason.SUPERSEDED
    assert record.failure_detail.startswith("IP Config already sent")


def test_pending_email_is_not_sent_when_a_higher_level_went_out_meanwhile(settings, store, repository):
    sample = _sample("ip_config")
    raw = _raw(sample)
    _run(settings, store, repository, raw, require_approval=True)
    _set_flag(store, sample.order, "ConnNoticeEmail")

    client = TestClient(create_app(settings))
    assert client.post(f"/api/mails/{raw.message_id}/approve").status_code == 200
    sent = client.post(f"/api/mails/{raw.message_id}/send").json()
    assert sent["status"] == "CANCELLED" and sent["failure_reason"] == "SUPERSEDED"


def test_email_levels_come_from_the_config(settings, store, repository):
    levels = (("IP_CONFIG", 1), ("CONNECTION_NOTICE", 1))
    custom = replace(settings, review=ReviewSettings(email_levels=levels))
    sample = _sample("ip_config")
    _set_flag(store, sample.order, "ConnNoticeEmail")
    _run(custom, store, repository, _raw(sample))
    assert repository.get_mail(f"sample-{sample.number:02d}").status is MailStatus.SENT

    with pytest.raises(ValueError, match="CUSTOMER_DELAY"):
        _workflow(replace(settings, review=ReviewSettings(email_levels=(("CUSTOMER_DELAY", 1),))), store, repository)


# --- Point 1: not sent = pending review + fallout ------------------------------------------------------------


def test_overview_splits_not_sent_into_pending_review_and_fallout(settings, store, repository):
    sent = _raw(_sample("ip_config", 1))
    lan_missing = _raw(_sample("ip_config", 2), html=_table(
        [(label, value) for label, value in _rows(_sample("ip_config", 2)) if label != "LAN IPv4"]))
    rows = [(label, "203.0.113.9/30" if label == "WAN IPv4" else value) for label, value in _rows(_sample("ip_config", 3))]
    mismatch = _raw(_sample("ip_config", 3), html=_table(rows))
    fallout = _raw(_sample("ip_config", 4))
    _run(settings, store, repository, sent, lan_missing, mismatch, fallout)

    totals = TestClient(create_app(settings)).get(f"/api/overview?start_date={DAY}&end_date={DAY}").json()["totals"]
    assert totals["received"] == 4 and totals["sent"] == 1
    assert totals["not_sent"] == 3
    assert totals["review_open"] == 2  # missing value (pending) + mismatch (failed, not a fallout)
    assert totals["fallouts_open"] == 1
    assert totals["review_open"] + totals["fallouts_open"] == totals["not_sent"]



# --- Point 4: any date range can be fetched (no 90-day limit) -------------------------------------------------


def test_date_range_has_no_day_limit(settings, store, repository):
    old = datetime(2025, 3, 10, 9, 0)  # more than 90 days before the end of the range
    _run(settings, store, repository, _raw(_sample("ip_config", 1), received_at=old))

    client = TestClient(create_app(settings))
    for path in ("/api/overview", "/api/events", "/api/comparisons", "/api/mails"):
        assert client.get(f"{path}?start_date=2025-01-01&end_date=2026-11-30").status_code == 200, path
    totals = client.get("/api/overview?start_date=2025-01-01&end_date=2026-11-30").json()["totals"]
    assert totals["received"] == 1 and totals["sent"] == 1
