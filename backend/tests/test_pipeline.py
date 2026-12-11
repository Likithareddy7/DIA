"""End-to-end pipeline tests using the real workflow, mock integrations, and outbox delivery."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from dia.config import AiSettings, load_settings
from dia.delivery import OutboxDelivery
from dia.domain import FailureReason, MailRecord, MailStatus, RawMail, Route
from dia.integrations.json_store import JsonStore
from dia.integrations.servicenow import MockServiceNow, ServiceNowAuthError
from dia.integrations.sharepoint import MockSharePoint
from dia.api import create_app
from dia.pipeline import Pipeline
from dia.processing.routing import classify
from dia.processing.parse import parse
from dia.samples import build_catalog, build_lumen_order_confirmation_sample, seed_mock_store
from dia.service import edit_fields, run_pipeline, send_review
from dia.storage import MailRepository
from dia.workflow import Workflow, ORDER_NOTE_LABELS, order_note, used_lumen_value


class StubSource:
    def __init__(self, mails: list[RawMail]) -> None:
        self._mails = mails

    def fetch(self):
        yield from self._mails


DIA_MAILBOX = ("dia-inbox@dia.local",)


def _raw(sample) -> RawMail:
    return RawMail(
        message_id=f"sample-{sample.number:02d}",
        subject=sample.subject,
        sender=sample.sender,
        recipients=DIA_MAILBOX,
        received_at=datetime(2026, 11, 23, 9, 0),
        body_text=sample.text,
        body_html=sample.html,
    )


def _record_by_id(repository: MailRepository, message_id: str):
    matches = [r for r in repository.list_mails("2026-11-23") if r.message_id == message_id]
    assert len(matches) == 1, message_id
    return matches[0]


@pytest.fixture
def settings(tmp_path):
    base = load_settings()
    # Tests never call live systems, whatever the local config file says.
    return replace(
        base,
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
def pipeline_parts(settings, store):
    catalog = build_catalog()
    workflow = Workflow(
        settings,
        servicenow=MockServiceNow(store),
        sharepoint=MockSharePoint(store),
        delivery=OutboxDelivery(settings.outbox_dir),
        clock=lambda: datetime(2026, 11, 23, 10, 0),
    )
    repository = MailRepository(settings.database_url)
    return catalog, workflow, repository, settings


def test_pipeline_matches_expected_outcome_for_every_sample(pipeline_parts):
    catalog, workflow, repository, _ = pipeline_parts
    summary = Pipeline(StubSource([_raw(s) for s in catalog]), workflow, repository).run()

    assert summary.read == 28
    assert summary.by_status == {"SENT": 20, "FAILED": 7, "PENDING": 1}
    for sample in catalog:
        record = _record_by_id(repository, f"sample-{sample.number:02d}")
        assert record.status.value == sample.expected_status, sample.file_name
        expected_reason = sample.expected_reason
        actual_reason = record.failure_reason.value if record.failure_reason else None
        assert actual_reason == expected_reason, sample.file_name


def test_rerun_skips_already_stored_mails(pipeline_parts):
    catalog, workflow, repository, _ = pipeline_parts
    mails = [_raw(s) for s in catalog]
    Pipeline(StubSource(mails), workflow, repository).run()
    summary = Pipeline(StubSource(mails), workflow, repository).run()

    assert summary.skipped_already_stored == 28
    assert summary.by_status == {}


def test_order_notes_are_mirrored_to_work_notes(pipeline_parts, store):
    catalog, workflow, repository, _ = pipeline_parts
    Pipeline(StubSource([_raw(s) for s in catalog]), workflow, repository).run()

    noted = [r for r in store.collection("servicenow") if r.get("u_m_order_notes")]
    assert noted
    for row in noted:
        if " sent to the customer" in row["u_m_order_notes"]:
            assert "notification sent to the Customer" in row["u_work_notes"]
        else:
            assert row["u_work_notes"] == row["u_m_order_notes"]


def test_reset_does_not_clear_records_when_live_credentials_are_missing(settings, monkeypatch):
    monkeypatch.setenv("DIA_SNOW_USER", "")
    monkeypatch.setenv("DIA_SNOW_PASSWORD", "")
    settings = replace(
        settings,
        integrations=replace(
            settings.integrations,
            servicenow_mode="live",
            sharepoint_mode="mock",
        ),
    )
    repository = MailRepository(settings.database_url)
    repository.save(
        MailRecord(
            message_id="keep-me",
            subject="Existing record",
            sender="sender@example.com",
            received_at=datetime(2026, 11, 23, 9, 0),
            status=MailStatus.SENT,
        )
    )

    with pytest.raises(RuntimeError, match="DIA_SNOW_USER and DIA_SNOW_PASSWORD"):
        run_pipeline(settings, reset=True)

    assert repository.get_mail("keep-me") is not None


class RejectingServiceNow:
    def find_order(self, opportunity_id):
        raise ServiceNowAuthError("ServiceNow returned HTTP 401.")

    def patch(self, sys_id, fields):
        raise AssertionError("no patch after a rejected login")


def test_auth_failure_stops_run_and_stores_no_mail(pipeline_parts, settings, store):
    catalog, _, repository, _ = pipeline_parts
    workflow = Workflow(
        settings,
        servicenow=RejectingServiceNow(),
        sharepoint=MockSharePoint(store),
        delivery=OutboxDelivery(settings.outbox_dir),
        clock=lambda: datetime(2026, 11, 23, 10, 0),
    )
    mails = [_raw(s) for s in catalog]
    with pytest.raises(ServiceNowAuthError):
        Pipeline(StubSource(mails), workflow, repository).run()

    assert repository.list_mails("2026-11-23") == []


def _ip_config_sample(catalog):
    return next(s for s in catalog if s.family == "ip_config" and s.variant == 1)


def _set_servicenow_value(store: JsonStore, order: str, column: str, value: str) -> None:
    row = next(r for r in store.collection("servicenow") if r["u_opportunityid"] == order)
    row[column] = value
    store.save()


def _order_confirmation_sample(catalog, store):
    sample = build_lumen_order_confirmation_sample(number=29)
    seed_mock_store(store, [*catalog, sample])
    return sample


def test_order_confirmation_compares_service_now_and_renders_service_now_values(pipeline_parts, store):
    catalog, workflow, repository, settings = pipeline_parts
    sample = _order_confirmation_sample(catalog, store)

    Pipeline(StubSource([_raw(sample)]), workflow, repository).run()

    message_id = f"sample-{sample.number:02d}"
    record = _record_by_id(repository, message_id)
    assert record.status is MailStatus.SENT
    checks = {check["field"]: check for check in repository.list_checks(message_id)}
    assert checks["customer_name"]["result"] == "MATCH"
    assert checks["service_location"]["result"] == "MATCH"
    detail = TestClient(create_app(settings)).get(f"/api/mails/{message_id}").json()
    assert detail["draft"]["subject"] == "Brightspeed Order 13679 - Confirmation"
    assert detail["draft"]["to"] == ["customer@acmetest.com"]
    assert detail["draft"]["bcc"] == ["internal-bcc@brightspeedtest.com", "salesrep@brightspeedtest.com"]
    assert "CONNECT HOLDING LLC" in detail["sent_html"]
    assert "M L KING RD, Floor 1 Room TELCO, ALICEVILLE, 35442" in detail["sent_html"]
    assert "35442 USA" not in detail["sent_html"]

    order = next(row for row in store.collection("servicenow") if row["u_opportunityid"] == sample.order)
    assert order["u_m_order_confirmation_date"]
    assert order["u_s_rcrd_proc_status"] == "1"
    tracking = next(row for row in store.collection("sharepoint") if row["Title"] == sample.order)
    assert tracking["OrderConfirmationEmail"] is True and tracking["OCEmailSentOn"]


def test_order_confirmation_mismatch_blocks_customer_send_and_writeback(pipeline_parts, store):
    catalog, workflow, repository, settings = pipeline_parts
    sample = _order_confirmation_sample(catalog, store)
    _set_servicenow_value(store, sample.order, "u_frm_o_customer_name", "WRONG CUSTOMER LLC")
    _set_servicenow_value(store, sample.order, "u_frm_l_zip_or_postal_code", "99999")

    Pipeline(StubSource([_raw(sample)]), workflow, repository).run()

    message_id = f"sample-{sample.number:02d}"
    record = _record_by_id(repository, message_id)
    assert record.status is MailStatus.FAILED
    assert record.failure_reason is FailureReason.FIELD_MISMATCH
    checks = {check["field"]: check for check in repository.list_checks(message_id)}
    assert checks["customer_name"]["result"] == "MISMATCH"
    assert checks["service_location"]["result"] == "MISMATCH"
    assert list(settings.outbox_dir.glob("*.json")) == []
    order = next(row for row in store.collection("servicenow") if row["u_opportunityid"] == sample.order)
    assert not order.get("u_m_order_confirmation_date")
    assert not order.get("u_s_rcrd_proc_status")
    tracking = next(row for row in store.collection("sharepoint") if row["Title"] == sample.order)
    assert tracking["OrderConfirmationEmail"] is False
    assert not tracking.get("OCEmailSentOn")


def test_order_confirmation_requires_service_now_values_even_when_email_has_them(pipeline_parts, store):
    catalog, workflow, repository, settings = pipeline_parts
    sample = _order_confirmation_sample(catalog, store)
    for column in (
        "u_frm_o_customer_name",
        "u_m_customer_name",
        "u_frm_l_street_address",
        "u_frm_l_city",
        "u_frm_l_zip_or_postal_code",
    ):
        _set_servicenow_value(store, sample.order, column, "")

    Pipeline(StubSource([_raw(sample)]), workflow, repository).run()

    record = _record_by_id(repository, f"sample-{sample.number:02d}")
    assert record.status is MailStatus.FAILED
    assert record.failure_reason is FailureReason.MISSING_FIELD
    assert list(settings.outbox_dir.glob("*.json")) == []


def test_ip_config_mismatch_blocks_send_and_saves_comparison(pipeline_parts, store):
    catalog, workflow, repository, settings = pipeline_parts
    sample = _ip_config_sample(catalog)
    _set_servicenow_value(store, sample.order, "u_m_wan_ipv4", "203.0.113.1/30")

    Pipeline(StubSource([_raw(sample)]), workflow, repository).run()

    record = _record_by_id(repository, f"sample-{sample.number:02d}")
    assert record.status.value == "FAILED"
    assert record.failure_reason.value == "FIELD_MISMATCH"
    assert list(settings.outbox_dir.glob("*.json")) == []
    comparison = repository.list_comparisons("2026-11-23")
    wan = next(row for row in comparison if row["field"] == "wan_ip")
    assert wan["result"] == "MISMATCH"
    assert wan["servicenow_value"] == "203.0.113.1/30"


def test_ip_config_outbound_mail_uses_hardcoded_dns(pipeline_parts, store):
    catalog, workflow, repository, settings = pipeline_parts
    sample = _ip_config_sample(catalog)

    Pipeline(StubSource([_raw(sample)]), workflow, repository).run()

    outbound = [p.read_text(encoding="utf-8") for p in settings.outbox_dir.glob("*.json") if sample.order in p.read_text(encoding="utf-8")]
    assert len(outbound) == 1
    assert "205.171.3.26" in outbound[0] and "205.171.2.26" in outbound[0]
    assert "207.177.3.27" not in outbound[0]
    assert "OS_ON_" not in outbound[0]


def test_ip_config_creates_missing_sharepoint_row(pipeline_parts, store):
    catalog, workflow, repository, _ = pipeline_parts
    sample = _ip_config_sample(catalog)
    rows = store.collection("sharepoint")
    rows[:] = [row for row in rows if row.get("Title") != sample.order]

    Pipeline(StubSource([_raw(sample)]), workflow, repository).run()

    record = _record_by_id(repository, f"sample-{sample.number:02d}")
    assert record.status is MailStatus.SENT
    created = [row for row in store.collection("sharepoint") if row.get("Title") == sample.order]
    assert len(created) == 1 and created[0]["IPConfigEmail"] is True


def test_ip_config_blank_servicenow_value_uses_the_lumen_value(pipeline_parts, store):
    """Point 7: blank in ServiceNow, present in the Lumen email -> the Lumen value is used and the email is sent."""
    catalog, workflow, repository, settings = pipeline_parts
    sample = _ip_config_sample(catalog)
    _set_servicenow_value(store, sample.order, "u_m_lan_ipv4", "")
    _set_servicenow_value(store, sample.order, "u_m_customer_name", "")
    lan = _ip_rows(sample)["LAN IPv4"]

    Pipeline(StubSource([_raw(sample)]), workflow, repository).run()

    message_id = f"sample-{sample.number:02d}"
    record = _record_by_id(repository, message_id)
    assert record.status is MailStatus.SENT and record.failure_reason is None
    checks = {check["field"]: check for check in repository.list_checks(message_id)}
    assert checks["customer_lan_ip"]["result"] == "MISSING" and checks["customer_lan_ip"]["mail_value"] == lan
    assert checks["customer_name"]["result"] == "MISSING"
    sent = [p.read_text(encoding="utf-8") for p in settings.outbox_dir.glob("*.json")]
    assert len(sent) == 1 and lan in sent[0]
    order = next(r for r in store.collection("servicenow") if r["u_opportunityid"] == sample.order)
    assert order["u_m_lan_ipv4"] == lan  # written to ServiceNow after sending, as before


def test_automatically_sent_email_keeps_the_brightspeed_email_for_the_dashboard(pipeline_parts):
    """Point 2: a clean email is sent without a person, and the dashboard still shows the Brightspeed email."""
    catalog, workflow, repository, settings = pipeline_parts
    sample = _ip_config_sample(catalog)
    Pipeline(StubSource([_raw(sample)]), workflow, repository).run()

    message_id = f"sample-{sample.number:02d}"
    detail = TestClient(create_app(settings)).get(f"/api/mails/{message_id}").json()
    assert detail["status"] == "SENT"
    assert detail["draft"]["to"] == [f"customer.{sample.order.lower()}@example.com"]
    assert detail["sent_html"] == detail["draft"]["html"] and "205.171.3.26" in detail["sent_html"]
    outbox = [p.read_text(encoding="utf-8") for p in settings.outbox_dir.glob("*.json")]
    assert len(outbox) == 1 and detail["draft"]["subject"] in outbox[0]


def test_missing_customer_email_still_shows_the_brightspeed_email(pipeline_parts, store):
    """Point 2: no customer email in ServiceNow, so nothing is sent, but the Brightspeed email can be previewed.
    Once ServiceNow has the email, Retry sends it to that address."""
    catalog, workflow, repository, settings = pipeline_parts
    sample = _ip_config_sample(catalog)
    _set_servicenow_value(store, sample.order, "u_contactemail", "")

    Pipeline(StubSource([_raw(sample)]), workflow, repository).run()

    message_id = f"sample-{sample.number:02d}"
    record = _record_by_id(repository, message_id)
    assert record.status is MailStatus.FAILED and record.failure_reason is FailureReason.MISSING_FIELD
    assert record.failure_detail == "No customer notification email in ServiceNow"
    assert list(settings.outbox_dir.glob("*.json")) == []
    client = TestClient(create_app(settings))
    detail = client.get(f"/api/mails/{message_id}").json()
    assert detail["draft"]["to"] == [] and detail["draft"]["subject"] == f"Brightspeed Order {sample.order} - IP Configuration"
    assert "205.171.3.26" in detail["draft"]["html"] and sample.customer in detail["draft"]["html"]
    assert detail["can_approve"] is False and detail["can_retry"] is True

    _set_servicenow_value(store, sample.order, "u_contactemail", "customer@example.com")
    assert client.post(f"/api/mails/{message_id}/retry").json()["status"] == "SENT"
    sent = repository.list_sent_emails(message_id)
    assert len(sent) == 1 and "customer@example.com" in str(sent[0])
    assert client.get(f"/api/mails/{message_id}").json()["draft"]["to"] == ["customer@example.com"]


def test_outbox_holds_one_mail_per_outbound_message(pipeline_parts):
    catalog, workflow, repository, settings = pipeline_parts
    Pipeline(StubSource([_raw(s) for s in catalog]), workflow, repository).run()

    # Salesforce updates patch ServiceNow only; every other SENT mail sends one reply,
    # and every ORDER_NOT_FOUND failure sends one fallout mail.
    replies = [s for s in catalog if s.expected_status == "SENT" and s.family != "salesforce_fallout"]
    fallouts = [s for s in catalog if s.expected_reason == "ORDER_NOT_FOUND"]
    written = list(settings.outbox_dir.glob("*.json"))
    assert len(written) == len(replies) + len(fallouts)


def test_dashboard_review_requires_approval_before_send(pipeline_parts, store):
    catalog, _, repository, settings = pipeline_parts
    sample = next(s for s in catalog if s.family == "order_confirmation" and s.variant == 1)
    workflow = Workflow(
        settings,
        servicenow=MockServiceNow(store),
        sharepoint=MockSharePoint(store),
        delivery=OutboxDelivery(settings.outbox_dir),
        clock=lambda: datetime(2026, 11, 23, 10, 0),
        require_approval=True,
    )
    Pipeline(StubSource([_raw(sample)]), workflow, repository).run()

    message_id = f"sample-{sample.number:02d}"
    pending = _record_by_id(repository, message_id)
    assert pending.status.value == "PENDING"
    assert repository.get_review(message_id)[1] is False
    assert list(settings.outbox_dir.glob("*.json")) == []

    mock_settings = replace(
        settings,
        integrations=replace(
            settings.integrations,
            servicenow_mode="mock",
            sharepoint_mode="mock",
        ),
    )
    client = TestClient(create_app(mock_settings))
    assert client.post(f"/api/mails/{message_id}/send").status_code == 409
    assert client.post(f"/api/mails/{message_id}/approve").status_code == 200
    sent = client.post(f"/api/mails/{message_id}/send")
    assert sent.status_code == 200
    assert sent.json()["status"] == "SENT"
    assert len(list(settings.outbox_dir.glob("*.json"))) == 1
    assert client.post(f"/api/mails/{message_id}/send").status_code == 409


def test_order_notes_fit_servicenow_limit_and_mark_system_sends():
    for route in ORDER_NOTE_LABELS:
        normal = order_note(route, by_system=False)
        system = order_note(route, by_system=True)
        assert len(system) <= 40, system
        assert normal.endswith(" sent to the customer")
        assert system.endswith(" sent to the customer by system")


def test_blank_servicenow_value_filled_from_lumen_counts_as_system_sent():
    filled = SimpleNamespace(mail_value="198.51.100.70", servicenow_value="")
    agreed = SimpleNamespace(mail_value="198.51.100.70", servicenow_value="198.51.100.70")
    assert used_lumen_value([agreed, filled])
    assert not used_lumen_value([agreed])


def test_send_logs_the_servicenow_update_and_the_panel_reads_it_back(pipeline_parts, store):
    catalog, _, repository, settings = pipeline_parts
    sample = next(s for s in catalog if s.family == "order_confirmation" and s.variant == 1)
    workflow = Workflow(settings, servicenow=MockServiceNow(store), sharepoint=MockSharePoint(store),
                        delivery=OutboxDelivery(settings.outbox_dir), require_approval=True)
    Pipeline(StubSource([_raw(sample)]), workflow, repository).run()
    message_id = f"sample-{sample.number:02d}"

    mock_settings = replace(settings, integrations=replace(settings.integrations, servicenow_mode="mock",
                                                           sharepoint_mode="mock"))
    client = TestClient(create_app(mock_settings))
    before = client.get(f"/api/mails/{message_id}/servicenow").json()
    assert before["found"] is True and before["dia_update"] is None and before["note_matches"] is None
    assert client.get(f"/api/mails/{message_id}").json()["servicenow_updated_at"] is None

    assert client.post(f"/api/mails/{message_id}/approve").status_code == 200
    assert client.post(f"/api/mails/{message_id}/send").json()["status"] == "SENT"

    events = [e for e in repository.list_events(message_id) if e["kind"] == "SERVICENOW_UPDATED"]
    assert len(events) == 1
    assert events[0]["detail"] == "Ord Conf sent to the customer"
    after = client.get(f"/api/mails/{message_id}/servicenow").json()
    assert after["dia_update"]["note"] == events[0]["detail"]
    assert after["note_matches"] is True
    fields = {f["name"]: f["value"] for f in after["fields"]}
    assert fields["u_m_order_notes"] == events[0]["detail"] == "Ord Conf sent to the customer"
    assert fields["u_work_notes"].startswith("Order Confirmation notification sent to the Customer on ")
    assert fields["u_m_order_confirmation_date"]
    assert after["link"] is None  # mock mode: no portal to link to
    assert client.get(f"/api/mails/{message_id}").json()["servicenow_updated_at"] == events[0]["at"]


def test_auto_sent_mail_says_sent_by_system_in_notes_and_table(pipeline_parts, store):
    """No reviewer approved it, so ServiceNow's order and work notes and the Sent table say the system sent it."""
    from dia.history import SYSTEM_SENT

    catalog, workflow, repository, _ = pipeline_parts
    sample = next(s for s in catalog if s.family == "order_confirmation" and s.variant == 1)
    Pipeline(StubSource([_raw(sample)]), workflow, repository).run()

    record = _record_by_id(repository, f"sample-{sample.number:02d}")
    assert record.status is MailStatus.SENT
    assert record.failure_detail == SYSTEM_SENT == "System has sent and updated"
    row = next(r for r in store.collection("servicenow") if r["u_opportunityid"] == sample.order)
    assert row["u_m_order_notes"] == "Ord Conf sent to the customer by system"
    assert row["u_work_notes"].startswith("Order Confirmation notification sent to the Customer by system on ")


def test_servicenow_record_link_opens_the_portal_record():
    from dia.service import servicenow_record_link

    link = servicenow_record_link("https://dev1.service-now.com/api/now/table/u_orders", "abc123")
    assert link == "https://dev1.service-now.com/nav_to.do?uri=u_orders.do%3Fsys_id%3Dabc123"


def test_dashboard_can_reject_pending_mail(pipeline_parts, store):
    catalog, _, repository, settings = pipeline_parts
    sample = next(s for s in catalog if s.family == "order_confirmation" and s.variant == 1)
    workflow = Workflow(
        settings,
        servicenow=MockServiceNow(store),
        sharepoint=MockSharePoint(store),
        delivery=OutboxDelivery(settings.outbox_dir),
        require_approval=True,
    )
    Pipeline(StubSource([_raw(sample)]), workflow, repository).run()

    message_id = f"sample-{sample.number:02d}"
    assert repository.reject_review(message_id, datetime(2026, 11, 23, 10, 0))
    assert _record_by_id(repository, message_id).status.value == "REJECTED"


def test_dashboard_mails_support_inclusive_date_ranges(settings):
    repository = MailRepository(settings.database_url)
    for message_id, received_at in (
        ("before", datetime(2026, 10, 24, 23, 59)),
        ("from", datetime(2026, 10, 25, 0, 0)),
        ("to", datetime(2026, 11, 25, 23, 59)),
        ("after", datetime(2026, 11, 26, 0, 0)),
    ):
        repository.save(MailRecord(
            message_id=message_id,
            subject=message_id,
            sender="sender@example.com",
            received_at=received_at,
            status=MailStatus.SENT,
        ))

    client = TestClient(create_app(settings))
    response = client.get("/api/mails?start_date=2026-10-25&end_date=2026-11-25")

    assert response.status_code == 200
    assert {mail["message_id"] for mail in response.json()} == {"from", "to"}
    assert client.get("/api/mails?start_date=2026-10-25").status_code == 422
    assert client.get("/api/mails?start_date=2026-11-25&end_date=2026-10-25").status_code == 422


def test_dashboard_mail_detail_returns_received_email_content(pipeline_parts, store):
    catalog, _, repository, settings = pipeline_parts
    sample = next(s for s in catalog if s.family == "order_confirmation" and s.variant == 1)
    raw = _raw(sample)
    workflow = Workflow(
        settings,
        servicenow=MockServiceNow(store),
        sharepoint=MockSharePoint(store),
        delivery=OutboxDelivery(settings.outbox_dir),
        require_approval=True,
    )
    Pipeline(StubSource([raw]), workflow, repository).run()

    response = TestClient(create_app(settings)).get(f"/api/mails/{raw.message_id}")

    assert response.status_code == 200
    assert response.json()["received_html"] == raw.body_html
    assert response.json()["received_text"] == raw.body_text


def test_fallout_alert_goes_out_at_once_and_mail_fails_with_order_not_found(pipeline_parts, store):
    catalog, _, repository, settings = pipeline_parts
    sample = next(s for s in catalog if s.expected_reason == "ORDER_NOT_FOUND")
    raw = _raw(sample)
    workflow = Workflow(
        settings,
        servicenow=MockServiceNow(store),
        sharepoint=MockSharePoint(store),
        delivery=OutboxDelivery(settings.outbox_dir),
        require_approval=True,
    )
    Pipeline(StubSource([raw]), workflow, repository).run()

    # The alert only goes to the internal fallout recipients, so it does not wait for approval.
    record = repository.get_mail(raw.message_id)
    assert record.status is MailStatus.FAILED
    assert record.failure_reason is FailureReason.ORDER_NOT_FOUND
    mail = TestClient(create_app(settings)).get("/api/mails?day=2026-11-23").json()[0]
    assert mail["message_id"] == raw.message_id
    assert mail["is_fallout"] is True
    assert mail["can_retry"] is True
    sent = [p.read_text(encoding="utf-8") for p in settings.outbox_dir.glob("*.json") if sample.order in p.read_text(encoding="utf-8")]
    assert len(sent) == 1
    assert all(address in sent[0] for address in settings.fallout_recipients)


def test_address_labels_and_reversed_row_order_are_read_but_held_for_review(pipeline_parts):
    catalog, workflow, repository, _ = pipeline_parts
    sample = _ip_config_sample(catalog)
    rows = re.findall(r"<tr>.*?</tr>", sample.html, re.S)
    html = re.sub(
        r"(?:<tr>.*?</tr>)+",
        lambda _: "".join(reversed(rows)),
        sample.html.replace("Service Location", "Address Location").replace("Service ID", "Address ID"),
        count=1,
        flags=re.S,
    )
    raw = replace(_raw(sample), body_html=html, body_text="")

    parsed = parse(raw, Route.IP_CONFIG)
    original = parse(_raw(sample), Route.IP_CONFIG)
    assert parsed.fields["service_location"] == sample.location
    assert parsed.fields["service_id"] == original.fields["service_id"]

    Pipeline(StubSource([raw]), workflow, repository).run()
    record = repository.get_mail(raw.message_id)
    assert record.status is MailStatus.SENT
    assert record.failure_reason is None


def test_known_alternative_label_is_read_and_automatically_sent(pipeline_parts):
    catalog, workflow, repository, settings = pipeline_parts
    sample = _ip_config_sample(catalog)
    rows = [("Address ID" if label == "Service ID" else label, value) for label, value in _ip_rows(sample).items()]
    raw = _ip_mail(sample, rows, "address-id")
    Pipeline(StubSource([raw]), workflow, repository).run()
    record = repository.get_mail("address-id")
    assert record.status is MailStatus.SENT
    assert record.failure_reason is None
    payload, _ = repository.get_review(raw.message_id)
    assert sample.location in payload["draft"]["html_body"]  # the email that went out, shown on the dashboard
    sent_files = list(settings.outbox_dir.glob("*.json"))
    assert len(sent_files) == 1 and sample.location in sent_files[0].read_text(encoding="utf-8")


def _ip_rows(sample) -> dict[str, str]:
    return dict(re.findall(r"<tr><td>(.*?)</td><td>(.*?)</td></tr>", sample.html))


def _ip_mail(sample, rows: list[tuple[str, str]], message_id: str) -> RawMail:
    html = "<table>" + "".join(f"<tr><td>{label}</td><td>{value}</td></tr>" for label, value in rows) + "</table>"
    return replace(_raw(sample), message_id=message_id, body_html=html, body_text="")


def test_standard_layout_is_not_flagged(pipeline_parts):
    catalog, workflow, repository, _ = pipeline_parts
    sample = _ip_config_sample(catalog)
    raw = _raw(sample)
    Pipeline(StubSource([raw]), workflow, repository).run()
    record = repository.get_mail(raw.message_id)
    assert record.status is MailStatus.SENT and record.failure_reason is None


def test_label_case_change_is_automatically_sent_after_field_validation(pipeline_parts):
    catalog, workflow, repository, _ = pipeline_parts
    sample = _ip_config_sample(catalog)
    rows = [("Order Number" if label == "Order number" else label, value) for label, value in _ip_rows(sample).items()]
    raw = _ip_mail(sample, rows, "case-change")
    Pipeline(StubSource([raw]), workflow, repository).run()
    record = repository.get_mail("case-change")
    assert record.status is MailStatus.SENT and record.failure_reason is None


def test_moved_column_is_automatically_sent_after_field_validation(pipeline_parts):
    catalog, workflow, repository, _ = pipeline_parts
    sample = _ip_config_sample(catalog)
    rows = list(_ip_rows(sample).items())
    location = next(row for row in rows if row[0] == "Service location")
    rows.remove(location)
    raw = _ip_mail(sample, [location, *rows], "moved")  # Service location first, before Order number
    Pipeline(StubSource([raw]), workflow, repository).run()
    record = repository.get_mail("moved")
    assert record.status is MailStatus.SENT and record.failure_reason is None


def test_blank_service_location_is_filled_by_the_system_and_only_waits_for_approval(pipeline_parts):
    catalog, workflow, repository, _ = pipeline_parts
    sample = _ip_config_sample(catalog)
    rows = [(label, "" if label == "Service location" else value) for label, value in _ip_rows(sample).items()]
    raw = _ip_mail(sample, rows, "blank-location")
    Pipeline(StubSource([raw]), workflow, repository).run()
    record = repository.get_mail("blank-location")
    # Filled from the ServiceNow order (street, city, state zip), not by the AI or a reviewer: approve only.
    assert record.status is MailStatus.PENDING and record.failure_reason is FailureReason.SYSTEM_FILLED
    assert record.failure_detail == "Empty in the email, filled from ServiceNow: service_location"
    payload, _ = repository.get_review("blank-location")
    parsed = payload["parsed"]
    assert parsed["missing"] == [] and parsed["system_fields"] == ["service_location"]
    assert parsed["fields"]["service_location"] == sample.location
    assert parsed["sources"]["service_location"] == "ServiceNow order (filled by system)"
    assert sample.location in payload["draft"]["html_body"]
    with pytest.raises(ValueError):  # nothing for a reviewer to type: the value came from the system
        edit_fields(_settings_of(pipeline_parts), repository, "blank-location", {"service_location": "typed by hand"})


def test_missing_column_waits_for_a_fix_when_servicenow_has_no_value_either(pipeline_parts, store):
    catalog, workflow, repository, _ = pipeline_parts
    sample = _ip_config_sample(catalog)
    _set_servicenow_value(store, sample.order, "u_frm_l_street_address", "")
    rows = [(label, value) for label, value in _ip_rows(sample).items() if label != "Service location"]
    raw = _ip_mail(sample, rows, "no-location")
    Pipeline(StubSource([raw]), workflow, repository).run()
    record = repository.get_mail("no-location")
    assert record.status is MailStatus.PENDING and record.failure_reason is FailureReason.MISSING_FIELD
    assert record.failure_detail == "missing service_location"
    payload, _ = repository.get_review("no-location")
    assert payload["parsed"]["missing"] == ["service_location"]
    assert payload["parsed"]["system_fields"] == []
    assert payload["parsed"]["fields"]["service_id"] and payload["parsed"]["order_number"]


def test_blank_ip_value_is_filled_from_servicenow_when_it_has_one(pipeline_parts):
    """Point 7: blank in the Lumen email, present in ServiceNow -> filled from ServiceNow (IP values too)."""
    catalog, workflow, repository, _ = pipeline_parts
    sample = _ip_config_sample(catalog)
    lan = _ip_rows(sample)["LAN IPv4"]
    rows = [(label, value) for label, value in _ip_rows(sample).items() if label != "LAN IPv4"]
    raw = _ip_mail(sample, rows, "no-lan")
    Pipeline(StubSource([raw]), workflow, repository).run()
    record = repository.get_mail("no-lan")
    assert record.status is MailStatus.PENDING and record.failure_reason is FailureReason.SYSTEM_FILLED
    payload, _ = repository.get_review("no-lan")
    assert payload["parsed"]["system_fields"] == ["customer_lan_ip"]
    assert payload["parsed"]["fields"]["customer_lan_ip"] == lan
    assert lan in payload["draft"]["html_body"]


def test_blank_ip_value_waits_for_a_fix_when_servicenow_has_none_either(pipeline_parts, store):
    catalog, workflow, repository, _ = pipeline_parts
    sample = _ip_config_sample(catalog)
    _set_servicenow_value(store, sample.order, "u_m_lan_ipv4", "")
    rows = [(label, value) for label, value in _ip_rows(sample).items() if label != "LAN IPv4"]
    raw = _ip_mail(sample, rows, "no-lan")
    Pipeline(StubSource([raw]), workflow, repository).run()
    record = repository.get_mail("no-lan")
    assert record.failure_reason is FailureReason.MISSING_FIELD
    assert record.failure_detail == "missing customer_lan_ip"


def _settings_of(pipeline_parts):
    return pipeline_parts[3]


def test_dashboard_retry_sends_automatically_after_servicenow_is_corrected(pipeline_parts, store):
    catalog, _, repository, settings = pipeline_parts
    sample = _ip_config_sample(catalog)
    parsed = parse(_raw(sample), Route.IP_CONFIG)
    _set_servicenow_value(store, sample.order, "u_m_wan_ipv4", "203.0.113.1/30")
    workflow = Workflow(
        settings,
        servicenow=MockServiceNow(store),
        sharepoint=MockSharePoint(store),
        delivery=OutboxDelivery(settings.outbox_dir),
        require_approval=True,
    )
    Pipeline(StubSource([_raw(sample)]), workflow, repository).run()
    message_id = f"sample-{sample.number:02d}"
    assert _record_by_id(repository, message_id).failure_reason.value == "FIELD_MISMATCH"

    _set_servicenow_value(store, sample.order, "u_m_wan_ipv4", parsed.fields["wan_ip"])
    mock_settings = replace(
        settings,
        integrations=replace(
            settings.integrations,
            servicenow_mode="mock",
            sharepoint_mode="mock",
        ),
    )
    response = TestClient(create_app(mock_settings)).post(f"/api/mails/{message_id}/retry")

    assert response.status_code == 200
    assert response.json()["status"] == "SENT"
    assert len(repository.list_sent_emails(message_id)) == 1


@pytest.mark.parametrize(
    ("sender", "subject", "expected"),
    [
        ("no-reply@brightspeed.com", "Salesforce Opportunity Update", Route.SALESFORCE_FALLOUT),
        ("orderspecialist@lutest.com", "Customer Delay for OPP-0101", Route.CUSTOMER_DELAY),
        ("orderspecialist@lutest.com", "Newsletter", None),
        ("orderspecialist@lumen.com", "Customer Delay for OPP-0101", None),
        ("someone@example.com", "Customer Delay for OPP-0101", None),
    ],
)
def test_routing_follows_gate_and_sender(sender, subject, expected):
    raw = RawMail(
        message_id="m", subject=subject, sender=sender, recipients=DIA_MAILBOX, received_at=datetime(2026, 1, 1)
    )
    assert classify(raw) == expected


def test_switched_off_templates_are_ignored_and_not_stored(pipeline_parts):
    catalog, workflow, repository, _ = pipeline_parts
    ip = _ip_config_sample(catalog)
    foc = next(s for s in catalog if s.family == "foc" and s.variant == 1)
    summary = Pipeline(StubSource([_raw(ip), _raw(foc)]), workflow, repository,
                       enabled_routes=frozenset({Route.IP_CONFIG})).run()
    assert summary.ignored_other_templates == 1
    assert repository.get_mail(_raw(ip).message_id) is not None
    assert repository.get_mail(_raw(foc).message_id) is None


def test_enabled_templates_setting_limits_api_and_rejects_unknown_names(settings):
    from dia.service import enabled_routes

    ip_only = replace(settings, enabled_templates=("IP_CONFIG",))
    assert enabled_routes(ip_only) == frozenset({Route.IP_CONFIG})
    assert enabled_routes(replace(settings, enabled_templates=())) is None
    with pytest.raises(ValueError):
        enabled_routes(replace(settings, enabled_templates=("IP_CONFG",)))
    client = TestClient(create_app(ip_only))
    assert client.get("/api/config").json()["categories"] == ["IP_CONFIG"]
    assert {t["route"] for t in client.get("/api/templates").json()} == {"IP_CONFIG", "SALESFORCE_FALLOUT"}


def test_panel_explains_when_a_later_email_for_the_order_replaced_the_note(pipeline_parts):
    _, _, repository, settings = pipeline_parts
    order = "OPP-0901"
    first, second = "ip-mail", "ccd-mail"
    for message_id, note, at in ((first, "IP Config sent to the customer by system", "2026-12-07T22:28:13"),
                                 (second, "CCD sent to the customer by system", "2026-12-07T22:28:16")):
        repository.add_event(message_id, datetime.fromisoformat(at), "SERVICENOW_UPDATED", None, note, order)
    from dia.service import _later_note

    last = repository.last_event(first, "SERVICENOW_UPDATED")
    later = _later_note(repository, first, order, last, "CCD sent to the customer by system")
    assert later["message_id"] == second and later["note"] == "CCD sent to the customer by system"
    # Notes changed by someone else (not by a later DIA email): no explanation, the warning stays.
    assert _later_note(repository, first, order, last, "edited by hand") is None
    # The newest email's own panel is not "replaced".
    assert _later_note(repository, second, order, repository.last_event(second, "SERVICENOW_UPDATED"),
                       "CCD sent to the customer by system") is None


def test_sent_emails_for_an_order_include_those_sent_from_other_lumen_emails(pipeline_parts):
    _, _, repository, _ = pipeline_parts
    order = "OPP-0902"
    at = datetime(2026, 12, 7, 22, 28)
    for message_id, route in (("ip-0902", "IP_CONFIG"), ("ccd-0902", "CUSTOMER_COMMIT_DATE")):
        repository.add_event(message_id, at, "SERVICENOW_UPDATED", None, f"{route} note", order)
        repository.save_sent_email(message_id, at, route, ["noc@example.com"], [], f"{route} subject", "<p>x</p>")
    repository.add_event("other-order", at, "SERVICENOW_UPDATED", None, "note", "OPP-0903")

    for message_id in ("ip-0902", "ccd-0902"):
        sent = repository.list_order_sent_emails(message_id, order)
        assert [(e["message_id"], e["route"]) for e in sent] == [
            ("ip-0902", "IP_CONFIG"), ("ccd-0902", "CUSTOMER_COMMIT_DATE")]
    assert [e["message_id"] for e in repository.list_order_sent_emails("ip-0902", None)] == ["ip-0902"]


def test_customer_delay_only_updates_servicenow_like_the_flow(pipeline_parts, store):
    # Power Automate (UPDATE_CUSTOMER_DELAY_in_SNOW): u_s_rcrd_proc_status = 1, the customer order status and an
    # order note. No customer email and no SharePoint flag.
    catalog, workflow, repository, _ = pipeline_parts
    sample = next(s for s in catalog if s.family == "connection_notice")
    raw = RawMail("delay-1", f"Customer Delay for {sample.order}", "orderspecialist@lutest.com", datetime(2026, 11, 23, 9, 0),
                  DIA_MAILBOX, body_text=sample.text, body_html=sample.html)
    Pipeline(StubSource([raw]), workflow, repository).run()

    assert repository.get_mail("delay-1").status is MailStatus.SENT
    order = next(r for r in store.collection("servicenow") if r.get("u_opportunityid") == sample.order)
    assert order["u_s_rcrd_proc_status"] == "1"
    assert order["u_s_customer_order_status"] == "Completed - Customer Delay"
    assert order["u_m_order_notes"].startswith("Order received Connection Notice with Customer Delay on ")
    assert order["u_work_notes"] == order["u_m_order_notes"]
    assert repository.list_sent_emails("delay-1") == []
    flags = next((r for r in store.collection("sharepoint") if r.get("Title") == sample.order), {})
    assert not flags.get("ConnNoticeEmail")
