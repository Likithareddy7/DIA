"""Dashboard flows: fallout -> fix -> retry, fixing a missing field, history, overview and closing a mail."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from dia.api import create_app
from dia.config import AiSettings, load_settings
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
    def __init__(self, mails: list[RawMail]) -> None:
        self._mails = mails

    def fetch(self):
        yield from self._mails


@pytest.fixture
def settings(tmp_path):
    base = load_settings()
    return replace(
        base,
        database_path=tmp_path / "dia.db",
        mock_store_path=tmp_path / "mock.json",
        outbox_dir=tmp_path / "outbox",
        integrations=replace(base.integrations, servicenow_mode="mock", sharepoint_mode="mock"),
        ai=AiSettings(),  # off: tests that need the AI pass a fake model
    )


@pytest.fixture
def store(settings):
    json_store = JsonStore(settings.mock_store_path)
    seed_mock_store(json_store, build_catalog())
    return json_store


@pytest.fixture
def repository(settings):
    return MailRepository(settings.database_path)


@pytest.fixture
def client(settings):
    return TestClient(create_app(settings))


def _run(settings, store, repository, *mails: RawMail) -> None:
    workflow = Workflow(
        settings,
        servicenow=MockServiceNow(store),
        sharepoint=MockSharePoint(store),
        delivery=RecordingDelivery(OutboxDelivery(settings.outbox_dir), repository),
        require_approval=True,
    )
    Pipeline(StubSource(list(mails)), workflow, repository).run()


def _raw(sample, **changes) -> RawMail:
    raw = RawMail(
        message_id=f"sample-{sample.number:02d}",
        subject=sample.subject,
        sender=sample.sender,
        recipients=("dia-inbox@dia.local",),
        received_at=datetime(2026, 11, 23, 9, 0),
        body_text=sample.text,
        body_html=sample.html,
    )
    return replace(raw, **changes)


def _sample(family: str, variant: int):
    return next(s for s in build_catalog() if s.family == family and s.variant == variant)


def _drop_row(html: str, label: str) -> str:
    return re.sub(rf"<tr><td>{re.escape(label)}</td><td>[^<]*</td></tr>", "", html)


def _add_servicenow_order(store: JsonStore, copy_of: str, order: str) -> None:
    """The IT fix in the fallout scenario: the order form now has the right Lumen order id."""
    rows = store.collection("servicenow")
    template = next(r for r in rows if r["u_opportunityid"] == copy_of)
    rows.append({**template, "sys_id": f"fixed-{order}", "u_opportunityid": order})
    store.save()


def test_fallout_fix_and_retry_sends_automatically_without_a_second_alert(settings, store, repository, client):
    sample = _sample("order_confirmation", 4)
    raw = _raw(sample)
    _run(settings, store, repository, raw)

    detail = client.get(f"/api/mails/{raw.message_id}").json()
    assert detail["status"] == "FAILED" and detail["failure_reason"] == "ORDER_NOT_FOUND"
    assert [e["kind"] for e in detail["events"]] == ["EMAIL_SENT", "FALLOUT"]
    assert len(detail["sent_emails"]) == 1
    alert = client.get(f"/api/sent-emails/{detail['sent_emails'][0]['id']}").json()
    assert sample.order in alert["subject"] and "<" in alert["html"]

    # Retry before the order form is fixed: still not found, and no second alert.
    still = client.post(f"/api/mails/{raw.message_id}/retry").json()
    assert still["failure_reason"] == "ORDER_NOT_FOUND"
    assert len(client.get(f"/api/mails/{raw.message_id}").json()["sent_emails"]) == 1

    _add_servicenow_order(store, _sample("order_confirmation", 1).order, sample.order)
    fixed_order = next(row for row in store.collection("servicenow") if row["u_opportunityid"] == sample.order)
    fixed_order.update(
        {
            "u_frm_o_customer_name": sample.customer,
            "u_frm_l_street_address": "9 Missing Ave",
            "u_frm_l_city": "Nowhere",
            "u_frm_l_state_or_province": "NV",
            "u_frm_l_zip_or_postal_code": "89001",
        }
    )
    store.save()
    assert client.post(f"/api/mails/{raw.message_id}/notes", json={"text": "Order id corrected by IT"}).status_code == 200
    retried = client.post(f"/api/mails/{raw.message_id}/retry").json()
    assert retried["status"] == "SENT", (retried["failure_reason"], retried["failure_detail"])
    final = client.get(f"/api/mails/{raw.message_id}").json()
    assert [e["route"] for e in final["sent_emails"]] == ["SALESFORCE_FALLOUT", "ORDER_CONFIRMATION"]
    kinds = [e["kind"] for e in final["events"]]
    assert kinds[:2] == ["EMAIL_SENT", "FALLOUT"]
    assert {"RETRY", "NOTE", "COMPLETED"} <= set(kinds)

    # The fallout still counts in the month even though the mail was sent in the end.
    overview = client.get(f"/api/overview?start_date={DAY}&end_date={DAY}").json()
    assert overview["totals"]["fallouts"] == 1
    assert overview["totals"]["fallouts_open"] == 0
    assert overview["totals"]["sent"] == 1


def test_missing_column_waits_for_a_reviewer_then_sends_when_fixed(settings, store, repository, client):
    sample = _sample("ip_config", 1)
    raw = _raw(sample, body_html=_drop_row(sample.html, "Service Location"))
    _run(settings, store, repository, raw)

    # Service location is not required for IP Config, so this mail is still ready to approve.
    assert client.get(f"/api/mails/{raw.message_id}").json()["can_approve"] is True

    sample = _sample("ip_config", 2)
    raw = _raw(sample, body_html=_drop_row(sample.html, "LAN IPv4"))
    # Point 7: ServiceNow would fill a LAN value it has, so this order has none there either.
    for row in store.collection("servicenow"):
        if row["u_opportunityid"] == sample.order:
            row["u_m_lan_ipv4"] = ""
    store.save()
    _run(settings, store, repository, raw)

    detail = client.get(f"/api/mails/{raw.message_id}").json()
    assert detail["status"] == "PENDING" and detail["needs_fix"] is True
    assert detail["failure_reason"] == "MISSING_FIELD"
    assert detail["parsed"]["missing"] == ["customer_lan_ip"]
    assert detail["parsed"]["sources"]["wan_ip"] == "WAN IPv4"
    assert detail["draft"] is None
    assert client.post(f"/api/mails/{raw.message_id}/approve").status_code == 409
    assert client.post(f"/api/mails/{raw.message_id}/fields", json={"values": {"wan_ip": "1.1.1.1"}}).status_code == 409

    bad = client.post(f"/api/mails/{raw.message_id}/fields", json={"values": {"customer_lan_ip": "not an ip"}}).json()
    assert bad["status"] == "PENDING" and bad["failure_reason"] == "INVALID_FORMAT"

    lan = "192.168.2.0/24"  # the value the sample seeds in ServiceNow
    fixed = client.post(f"/api/mails/{raw.message_id}/fields", json={"values": {"customer_lan_ip": lan}}).json()
    assert fixed["status"] == "SENT"
    detail = client.get(f"/api/mails/{raw.message_id}").json()
    assert detail["parsed"]["sources"]["customer_lan_ip"] == "Entered by reviewer"
    sent = client.get(f"/api/sent-emails/{detail['sent_emails'][0]['id']}").json()
    assert lan in sent["html"]

    reasons = {r["reason"]: r["count"] for r in client.get(f"/api/overview?start_date={DAY}&end_date={DAY}").json()["reasons"]}
    assert reasons["MISSING_FIELD"] == 1 and reasons["INVALID_FORMAT"] == 1


def test_invalid_ip_value_is_held_for_review(settings, store, repository, client):
    sample = _sample("ip_config", 3)
    html = re.sub(r"(<td>WAN IPv4</td><td>)[^<]*", r"\1to be advised", sample.html)
    raw = _raw(sample, body_html=html)
    _run(settings, store, repository, raw)

    detail = client.get(f"/api/mails/{raw.message_id}").json()
    assert detail["failure_reason"] == FailureReason.INVALID_FORMAT.value
    assert detail["parsed"]["invalid"] == ["wan_ip"]


def test_overview_defaults_to_last_30_days_and_lists_templates(settings, store, repository, client):
    catalog = build_catalog()
    today = datetime.now().replace(hour=9, minute=0, second=0, microsecond=0)
    mails = [_raw(s, received_at=today) for s in catalog if s.family in ("ip_config", "order_confirmation")]
    mails.append(RawMail("newsletter", "Weekly news", "news@example.com", today, ("dia-inbox@dia.local",), body_text="hi"))
    _run(settings, store, repository, *mails)

    data = client.get("/api/overview").json()
    assert data["end_date"] == today.date().isoformat()
    totals = data["totals"]
    assert totals["received"] == 9
    assert totals["skipped"] == 1
    assert totals["fallouts"] == 2 and totals["fallouts_open"] == 2
    assert totals["pending"] == 6
    assert {t["category"]: t["received"] for t in data["templates"]} == {"IP_CONFIG": 4, "ORDER_CONFIRMATION": 4}
    assert data["open_now"] == {"pending": 6, "fallouts": 2, "failed": 0}
    assert data["system"]["servicenow"]["mode"] == "mock"
    assert client.get("/api/overview?start_date=2026-11-01").status_code == 422
    assert len(client.get("/api/events").json()) >= 9


def test_close_needs_a_note_and_records_it(settings, store, repository, client):
    sample = _sample("foc", 4)
    raw = _raw(sample)
    _run(settings, store, repository, raw)

    assert client.post(f"/api/mails/{raw.message_id}/close", json={"text": " "}).status_code == 409
    closed = client.post(f"/api/mails/{raw.message_id}/close", json={"text": "Handled by phone with Lumen"}).json()
    assert closed["status"] == MailStatus.CLOSED.value
    events = client.get(f"/api/mails/{raw.message_id}").json()["events"]
    assert events[-1]["kind"] == "CLOSED" and "phone" in events[-1]["detail"]
    assert client.post(f"/api/mails/{raw.message_id}/retry").status_code == 409


def test_templates_endpoint_lists_every_outbound_template(client):
    names = {t["name"] for t in client.get("/api/templates").json()}
    assert "IP-Config.html" in names and "OrderConfirmation.html" in names
