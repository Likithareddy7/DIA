"""Application wiring: builds the pipeline from settings. The CLI and the dashboard API both call this module."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlsplit

from dia.config import Settings
from dia.delivery import CompositeDelivery, Delivery, OutboundMail, OutboxDelivery, RecordingDelivery, SmtpDelivery
from dia.domain import FailureReason, MailRecord, MailStatus, ParsedMail, RawMail, Route
from dia.history import SERVICENOW_UPDATED, record_outcome, record_snow_updates
from dia.processing.fields import FieldError
from dia.processing.parse import check_fields
from dia.integrations.json_store import JsonStore
from dia.integrations.servicenow import LiveServiceNow, MockServiceNow, ServiceNowClient
from dia.integrations.sharepoint import LiveSharePoint, MockSharePoint, SharePointClient
from dia.pipeline import Pipeline, RunSummary, mark_review_outcome, needs_review, outbound_json, review_flags
from dia.processing.ai_extract import build_finder
from dia.samples import build_catalog, seed_mock_store
from dia.sources.maildev import MailDevSource
from dia.storage import MailRepository
from dia.workflow import ORDER_NOTES_FIELD, WORK_NOTES_FIELD, Outcome, Workflow


def _servicenow(settings: Settings, store: JsonStore) -> ServiceNowClient:
    mode = settings.integrations.servicenow_mode
    if mode == "mock":
        return MockServiceNow(store)
    if mode == "live":
        return LiveServiceNow(settings.integrations.servicenow_table_url)
    raise ValueError(f"unknown servicenow_mode: {mode}")


def _sharepoint(settings: Settings, store: JsonStore) -> SharePointClient:
    mode = settings.integrations.sharepoint_mode
    if mode == "mock":
        return MockSharePoint(store)
    if mode == "live":
        return LiveSharePoint(settings.integrations.sharepoint_site_url, settings.integrations.sharepoint_list_title)
    raise ValueError(f"unknown sharepoint_mode: {mode}")


def _delivery(settings: Settings, also_smtp: bool, repository: MailRepository | None = None) -> Delivery:
    # The outbox copy is always written. SMTP through MailDev is optional so the mails can be viewed in its UI.
    deliveries: list[Delivery] = [OutboxDelivery(settings.outbox_dir)]
    if also_smtp or settings.maildev.send_outbound:
        deliveries.append(SmtpDelivery(settings.maildev))
    delivery: Delivery = CompositeDelivery(deliveries)
    # Keep a copy of every sent mail so the dashboard can show it ("Inspect").
    return RecordingDelivery(delivery, repository) if repository is not None else delivery


def enabled_routes(settings: Settings) -> frozenset[Route] | None:
    """The templates DIA processes (config enabled_templates), or None for all of them."""
    if not settings.enabled_templates:
        return None
    unknown = [name for name in settings.enabled_templates if name not in Route.__members__]
    if unknown:
        raise ValueError(f"Unknown template in enabled_templates: {', '.join(unknown)}")
    return frozenset(Route[name] for name in settings.enabled_templates)


def _uses_mock_store(settings: Settings) -> bool:
    return settings.integrations.servicenow_mode == "mock" or settings.integrations.sharepoint_mode == "mock"


def sharepoint_rows(settings: Settings) -> list[dict[str, Any]]:
    store = JsonStore(settings.mock_store_path)
    return _sharepoint(settings, store).list_rows()


def run_pipeline(
    settings: Settings,
    *,
    reset: bool = False,
    also_smtp: bool = False,
    require_approval: bool | None = None,
) -> RunSummary:
    """Read and process new mails.

    require_approval: None (default) follows the config (review.auto_send): clean customer emails go out at once
    and only the ones that need a person wait on the dashboard. True holds every customer email; False sends.
    reset: clear DIA's database and, in mock mode, reseed the sample ServiceNow orders and SharePoint rows.
    """
    if require_approval is None:
        require_approval = not settings.review.auto_send
    repository = MailRepository(settings.database_path)
    store = JsonStore(settings.mock_store_path)
    servicenow = _servicenow(settings, store)
    sharepoint = _sharepoint(settings, store)
    if reset:
        repository.reset()
        if _uses_mock_store(settings):
            seed_mock_store(store, build_catalog())
    workflow = Workflow(
        settings,
        servicenow=servicenow,
        sharepoint=sharepoint,
        delivery=_delivery(settings, also_smtp, repository),
        require_approval=require_approval,
    )
    started = datetime.now()
    try:
        summary = Pipeline(MailDevSource(settings.maildev), workflow, repository, ai=build_finder(settings),
                           enabled_routes=enabled_routes(settings),
                           ai_clears_layout=settings.review.ai_clears_layout).run()
    except Exception as exc:
        repository.record_run(started, datetime.now(), 0, 0, str(exc) or type(exc).__name__)
        raise
    repository.record_run(
        started, datetime.now(), summary.read, summary.read - summary.skipped_already_stored, None
    )
    return summary


def _workflow(settings: Settings, repository: MailRepository) -> Workflow:
    store = JsonStore(settings.mock_store_path)
    return Workflow(
        settings,
        servicenow=_servicenow(settings, store),
        sharepoint=_sharepoint(settings, store),
        delivery=_delivery(settings, also_smtp=False, repository=repository),
        require_approval=True,
    )


def _updated(record: MailRecord, status: MailStatus, reason: FailureReason | None, detail: str | None) -> MailRecord:
    return replace(
        record,
        status=status,
        failure_reason=reason,
        failure_detail=detail,
        processed_at=None if status is MailStatus.PENDING else datetime.now(),
    )


def send_review(settings: Settings, repository: MailRepository, message_id: str) -> MailRecord:
    record = repository.get_mail(message_id)
    review = repository.get_review(message_id)
    if record is None or review is None:
        raise LookupError(f"no review data for mail {message_id}")
    payload, approved = review
    if record.status is not MailStatus.PENDING:
        raise ValueError("Only pending review mails can be sent")
    if not approved:
        raise ValueError("Approve the mail before sending")
    if not payload.get("draft"):
        raise ValueError("The mail has no prepared outbound draft")

    raw, parsed = _review_mail(payload)
    draft_payload = payload["draft"]
    if draft_payload.get("route") == Route.SALESFORCE_FALLOUT.value:
        draft_payload = {**draft_payload, "to": list(settings.fallout_recipients)}
    draft = _outbound_mail(draft_payload)
    workflow = _workflow(settings, repository)
    if not repository.claim_review(message_id):
        raise ValueError("This review is no longer available to send")
    repository.add_event(message_id, datetime.now(), "APPROVED", detail="Approved and sent from the dashboard",
                         order_number=parsed.order_number)
    try:
        outcome = workflow.handle(raw, parsed, approved=True, approved_draft=draft)
    except Exception:
        record_snow_updates(repository, message_id, workflow.take_snow_updates(), parsed.order_number)
        repository.release_review(message_id)
        raise
    record_snow_updates(repository, message_id, workflow.take_snow_updates(), parsed.order_number)
    updated = _updated(record, outcome.status, outcome.failure_reason, outcome.failure_detail)
    repository.save(updated)
    if outcome.checks:
        repository.save_checks(message_id, outcome.checks)
    record_outcome(repository, updated, datetime.now(), parsed.order_number)
    return updated


# The date column each template sets on the order form, shown next to the notes in the ServiceNow panel.
SNOW_DATE_FIELDS: dict[Route, tuple[str, str]] = {
    Route.ORDER_CONFIRMATION: ("u_m_order_confirmation_date", "Order confirmation date"),
    Route.CUSTOMER_COMMIT_DATE: ("u_m_cust_commit_date", "Customer commit date"),
    Route.IP_CONFIG: ("u_m_ip_config_date", "IP config date"),
    Route.FOC: ("u_m_foc_date", "FOC date"),
    Route.TECHNICAL_DISPATCH: ("u_m_tech_dispatch_date", "Technician dispatch date"),
    Route.CONNECTION_NOTICE: ("u_m_completion_date", "Completion date"),
}


def servicenow_record_link(table_url: str, sys_id: str) -> str:
    """Link that opens the order-form record in the ServiceNow portal."""
    parts = urlsplit(table_url)
    table = parts.path.rstrip("/").rsplit("/", 1)[-1]
    return f"{parts.scheme}://{parts.netloc}/nav_to.do?uri={quote(f'{table}.do?sys_id={sys_id}', safe='')}"


def servicenow_order(settings: Settings, repository: MailRepository, message_id: str) -> dict[str, Any]:
    """Read the mail's order back from ServiceNow (live or mock) and compare it with what DIA last wrote."""
    record = repository.get_mail(message_id)
    if record is None:
        raise LookupError(f"no mail {message_id}")
    review = repository.get_review(message_id)
    parsed = (review[0].get("parsed") or {}) if review else {}
    order_number = parsed.get("order_number") or ""
    last = repository.last_event(message_id, SERVICENOW_UPDATED)
    result: dict[str, Any] = {
        "mode": settings.integrations.servicenow_mode,
        "order_number": order_number,
        "found": False,
        "dia_update": {"at": last["at"], "note": last["detail"]} if last else None,
    }
    if not order_number:
        return result
    order = _servicenow(settings, JsonStore(settings.mock_store_path)).find_order(order_number)
    if order is None:
        return result
    route = Route(record.category) if record.category in Route._value2member_map_ else None
    shown = [(ORDER_NOTES_FIELD, "Order notes"), (WORK_NOTES_FIELD, "Work notes")]
    if route in SNOW_DATE_FIELDS:
        shown.append(SNOW_DATE_FIELDS[route])
    notes = str(order.get(ORDER_NOTES_FIELD) or "")
    result.update(
        found=True,
        sys_id=order.get("sys_id"),
        link=servicenow_record_link(settings.integrations.servicenow_table_url, order["sys_id"])
        if settings.integrations.servicenow_mode == "live" and order.get("sys_id") else None,
        updated_on=order.get("sys_updated_on"),
        updated_by=order.get("sys_updated_by"),
        fields=[{"name": name, "label": label, "value": str(order.get(name) or "")} for name, label in shown],
        note_matches=(notes.strip() == (last["detail"] or "").strip()) if last else None,
    )
    return result


def can_retry(record: MailRecord | None, has_review: bool) -> bool:
    """Retry re-runs the workflow from the ServiceNow lookup and stops at approval again.

    Safe when nothing reached the customer or the other systems: ORDER_NOT_FOUND (only the internal alert
    went out, and a retry does not repeat it), FIELD_MISMATCH and INVALID_FORMAT. STORE_ERROR and
    SEND_ERROR may have partly completed, so they stay blocked.
    """
    if record is None or not has_review or record.status is not MailStatus.FAILED:
        return False
    if record.failure_reason is FailureReason.ORDER_NOT_FOUND:
        return True
    if record.failure_reason in (FailureReason.STORE_ERROR, FailureReason.SEND_ERROR):
        return False
    return record.category in {route.value for route in _review_routes()}


def retry_review(settings: Settings, repository: MailRepository, message_id: str) -> MailRecord:
    record = repository.get_mail(message_id)
    review = repository.get_review(message_id)
    if record is None or record.status is not MailStatus.FAILED:
        raise ValueError("Only failed mails can be retried")
    if review is None:
        raise ValueError("The mail has no parsed data to retry")
    if not can_retry(record, True):
        raise ValueError("This failure may have partially completed external actions and cannot be retried safely")

    payload, _ = review
    raw, parsed = _review_mail(payload)
    repository.add_event(message_id, datetime.now(), "RETRY", detail="Retry started from the dashboard",
                         order_number=parsed.order_number)
    flags = review_flags(payload["parsed"])
    outcome = _handle_for_review(_workflow(settings, repository), raw, parsed, payload, repository=repository, notify_fallout=False,
                                 hold_for_review=needs_review(flags))
    outcome = mark_review_outcome(outcome, flags)
    updated = _updated(record, outcome.status, outcome.failure_reason, outcome.failure_detail)
    repository.save(updated)
    if outcome.checks:
        repository.save_checks(message_id, outcome.checks)
    payload["draft"] = outbound_json(outcome.draft)
    repository.save_review(message_id, payload)
    record_outcome(repository, updated, datetime.now(), parsed.order_number)
    return updated


def edit_fields(
    settings: Settings, repository: MailRepository, message_id: str, values: dict[str, str]
) -> MailRecord:
    """Fill in or correct values a reviewer was asked to fix, then rebuild the Brightspeed email.

    Only values of a mail that is waiting for a fix can change. Nothing is sent: a mail whose values are
    complete goes back to PENDING with a fresh draft and still needs approval.
    """
    record = repository.get_mail(message_id)
    review = repository.get_review(message_id)
    if record is None or review is None:
        raise LookupError(f"no review data for mail {message_id}")
    if record.status is not MailStatus.PENDING or record.failure_reason is None:
        raise ValueError("Only mails waiting for a field fix or an AI check can be edited")
    payload, _ = review
    parsed_data = payload["parsed"]
    ai_fields = list(parsed_data.get("ai_fields", []))
    ai_disagree = dict(parsed_data.get("ai_disagree") or {})
    editable = (set(parsed_data.get("missing", [])) | set(parsed_data.get("invalid", [])) | set(ai_fields)
                | set(ai_disagree))
    cleaned = {name: " ".join(str(value).split()) for name, value in values.items()}
    unknown = sorted(set(cleaned) - editable)
    if unknown:
        raise ValueError(f"These values cannot be edited here: {', '.join(unknown)}")
    empty = sorted(name for name, value in cleaned.items() if not value)
    if empty:
        raise ValueError(f"Enter a value for: {', '.join(empty)}")

    fields = dict(parsed_data.get("fields", {}))
    order_number = parsed_data.get("order_number", "")
    for name, value in cleaned.items():
        if name == "order_number":
            order_number = value
        else:
            fields[name] = value
    route = Route(parsed_data["route"])
    sources = dict(parsed_data.get("sources", {}))
    for name in cleaned:
        sources[name] = "Entered by reviewer"
    ai_fields = [name for name in ai_fields if name not in cleaned]  # a reviewer's value replaces the AI's
    ai_disagree = {name: value for name, value in ai_disagree.items() if name not in cleaned}
    missing, invalid = check_fields(route, order_number, fields)
    parsed_data.update(order_number=order_number, fields=fields, sources=sources, missing=missing, invalid=invalid,
                       ai_fields=ai_fields, ai_disagree=ai_disagree)
    repository.add_event(message_id, datetime.now(), "FIELDS_EDITED",
                         detail="Reviewer entered: " + ", ".join(sorted(cleaned)), order_number=order_number or None)

    if missing or invalid:
        reason = FailureReason.MISSING_FIELD if missing else FailureReason.INVALID_FORMAT
        detail = f"missing {', '.join(missing)}" if missing else f"not valid: {', '.join(invalid)}"
        updated = _updated(record, MailStatus.PENDING, reason, detail)
        payload["draft"] = None
    else:
        raw, parsed = _review_mail(payload)
        flags = review_flags(parsed_data)
        outcome = _handle_for_review(_workflow(settings, repository), raw, parsed, payload, repository=repository,
                                     hold_for_review=needs_review(flags))
        outcome = mark_review_outcome(outcome, flags)
        updated = _updated(record, outcome.status, outcome.failure_reason, outcome.failure_detail)
        if outcome.checks:
            repository.save_checks(message_id, outcome.checks)
        payload["draft"] = outbound_json(outcome.draft)
    repository.save(updated)
    repository.save_review(message_id, payload)
    record_outcome(repository, updated, datetime.now(), order_number or None)
    return updated


def close_mail(repository: MailRepository, message_id: str, note: str) -> MailRecord:
    record = repository.get_mail(message_id)
    if record is None:
        raise LookupError(f"no mail {message_id}")
    note = note.strip()
    if not note:
        raise ValueError("Add a note that says how this mail was handled")
    if not repository.close_mail(message_id, datetime.now()):
        raise ValueError("Only failed or pending mails can be closed")
    repository.add_event(message_id, datetime.now(), "CLOSED", detail=note)
    return repository.get_mail(message_id)


def _handle_for_review(
    workflow: Workflow, raw: RawMail, parsed: ParsedMail, payload: dict[str, Any],
    repository: MailRepository | None = None, **kwargs: Any
) -> Outcome:
    """Run the workflow; a value it cannot use (e.g. a bad date) puts the mail back in review.

    With a repository, every ServiceNow update the run made is logged in the mail's history.
    """
    try:
        return workflow.handle(raw, parsed, **kwargs)
    except FieldError as exc:
        invalid = payload["parsed"].setdefault("invalid", [])
        for name in exc.fields:
            if name not in invalid:
                invalid.append(name)
        return Outcome(MailStatus.PENDING, exc.reason, exc.detail)
    finally:
        if repository is not None:
            record_snow_updates(repository, raw.message_id, workflow.take_snow_updates(), parsed.order_number)


def _review_routes() -> tuple[Route, ...]:
    return (
        Route.ORDER_CONFIRMATION,
        Route.CUSTOMER_COMMIT_DATE,
        Route.IP_CONFIG,
        Route.FOC,
        Route.TECHNICAL_DISPATCH,
        Route.CONNECTION_NOTICE,
    )


def _review_mail(payload: dict[str, Any]) -> tuple[RawMail, ParsedMail]:
    raw_data = payload["raw"]
    parsed_data = payload["parsed"]
    raw = RawMail(
        message_id=raw_data["message_id"],
        subject=raw_data["subject"],
        sender=raw_data["sender"],
        received_at=datetime.fromisoformat(raw_data["received_at"]),
        recipients=tuple(raw_data["recipients"]),
        body_text=raw_data["body_text"],
        body_html=raw_data["body_html"],
    )
    parsed = ParsedMail(
        route=Route(parsed_data["route"]),
        order_number=parsed_data["order_number"],
        fields=parsed_data["fields"],
    )
    return raw, parsed


def _outbound_mail(payload: dict[str, Any]) -> OutboundMail:
    return OutboundMail(
        route=payload["route"],
        order_number=payload["order_number"],
        from_address=payload["from_address"],
        to=tuple(payload["to"]),
        bcc=tuple(payload["bcc"]),
        subject=payload["subject"],
        html_body=payload["html_body"],
        created_at=datetime.fromisoformat(payload["created_at"]),
        source_message_id=payload.get("source_message_id", ""),
    )
