"""Turns processing outcomes into history events (timeline, audit log, and counts on the dashboard).

The mails table only holds a mail's current status. A fallout that is later retried and sent would
disappear from the counts, so every processing attempt also writes one event that is never changed.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from dia.domain import FailureReason, MailRecord, MailStatus
from dia.storage import MailRepository


def outcome_event(record: MailRecord) -> tuple[str, str | None, str | None]:
    """Return (kind, reason, detail) describing the record's current outcome."""
    reason = record.failure_reason.value if record.failure_reason else None
    status = record.status
    if status is MailStatus.NOT_MATCHED:
        return "SKIPPED", "NOT_DIA", "Did not match a DIA sender and subject rule"
    if status is MailStatus.CANCELLED:
        if record.failure_reason is FailureReason.SUPERSEDED:
            return "SKIPPED", reason, record.failure_detail
        return "SKIPPED", "ALREADY_SENT", "Already sent for this order (SharePoint flag is set)"
    if status is MailStatus.PENDING:
        if reason:
            return "NEEDS_REVIEW", reason, record.failure_detail
        return "READY_FOR_APPROVAL", None, "Brightspeed email prepared; waiting for approval"
    if status is MailStatus.FAILED:
        kind = "FALLOUT" if record.failure_reason is FailureReason.ORDER_NOT_FOUND else "PROBLEM"
        return kind, reason, record.failure_detail
    if status is MailStatus.SENT:
        if record.failure_detail == SYSTEM_SENT:
            return "COMPLETED", None, "Workflow finished: system has sent and updated"
        return "COMPLETED", None, "Workflow finished: mail sent (where the template sends one) and systems updated"
    return status.value, reason, record.failure_detail


# Detail stored on a SENT mail that DIA sent on its own or with values it filled (shown in the Sent table).
SYSTEM_SENT = "System has sent and updated"


SERVICENOW_UPDATED = "SERVICENOW_UPDATED"


SHAREPOINT_UPDATED = "SHAREPOINT_UPDATED"

# Who started the run that acted on a mail (email_audit.triggered_by).
TRIGGER_AUTOMATIC = "Automatic"
TRIGGER_APPROVED = "Approved on Dashboard"
TRIGGER_RETRY = "Retried from Dashboard"
TRIGGER_EDITED = "Values Entered on Dashboard"

# ServiceNow columns DIA writes notes to (the same names as in workflow.py; imported there from here would
# create an import cycle, so they are repeated).
ORDER_NOTES_COLUMN = "u_m_order_notes"
WORK_NOTES_COLUMN = "u_work_notes"


def record_actions(
    repository: MailRepository,
    record: MailRecord,
    actions: Any,
    order_number: str | None,
    triggered_by: str,
    at: datetime | None = None,
) -> None:
    """Log what one workflow run did for a mail: one history event per ServiceNow and SharePoint update, and
    one email audit row (Lumen email, Brightspeed email, notes, SharePoint tracker) when it did anything.

    actions is a workflow.WorkflowActions. Call it after the mail's new status is saved."""
    for update in actions.servicenow:
        detail = update.get("note") or "Updated " + ", ".join(sorted(update.get("fields", {})))
        repository.add_event(record.message_id, update["at"], SERVICENOW_UPDATED, None, detail, order_number)
    for update in actions.sharepoint:
        if update.get("created"):
            detail = f"Tracker row {update['row_id']} created for the order"
        else:
            detail = "Set " + ", ".join(f"{key} = {value}" for key, value in update["fields"].items())
        repository.add_event(record.message_id, update["at"], SHAREPOINT_UPDATED, None, detail, order_number)
    if actions:
        repository.save_audit(audit_entry(record, actions, order_number, triggered_by, at or datetime.now()))


def audit_entry(
    record: MailRecord, actions: Any, order_number: str | None, triggered_by: str, at: datetime
) -> dict[str, Any]:
    """The email_audit row for one workflow run (see storage.SCHEMA)."""
    entry: dict[str, Any] = {
        "recorded_at": at,
        "message_id": record.message_id,
        "order_number": order_number,
        "template": record.category,
        "outcome": record.status.value,
        "outcome_detail": record.failure_detail,
        "triggered_by": triggered_by,
        "lumen_sender": record.sender,
        "lumen_subject": record.subject,
        "lumen_received_at": record.received_at,
        "lumen_text": record.body_text,
        "lumen_html": record.body_html,
    }
    if actions.emails:
        sent = actions.emails[-1]
        mail = sent["mail"]
        entry.update(
            email_route=mail.route,
            email_from=mail.from_address,
            email_to=list(mail.to),
            email_bcc=list(mail.bcc),
            email_subject=mail.subject,
            email_html=mail.html_body,
            email_sent_at=sent["at"],
        )
    if actions.servicenow:
        fields: dict[str, Any] = {}
        for update in actions.servicenow:
            fields.update(update["fields"])
        entry.update(
            servicenow_sys_id=actions.servicenow[-1]["sys_id"],
            servicenow_order_notes=fields.get(ORDER_NOTES_COLUMN),
            servicenow_work_notes=fields.get(WORK_NOTES_COLUMN),
            servicenow_fields=fields,
            servicenow_updated_at=actions.servicenow[-1]["at"],
        )
    if actions.sharepoint:
        fields = {}
        for update in actions.sharepoint:
            fields.update(update["fields"])
        flag = next((key for key, value in fields.items() if value is True), None)
        sent_on = next((str(value) for key, value in fields.items() if key.endswith("SentOn")), None)
        entry.update(
            sharepoint_row_id=str(actions.sharepoint[-1]["row_id"]),
            sharepoint_flag=flag,
            sharepoint_sent_on=sent_on,
            sharepoint_fields=fields,
            sharepoint_updated_at=actions.sharepoint[-1]["at"],
        )
    return entry


def record_outcome(
    repository: MailRepository, record: MailRecord, at: datetime, order_number: str | None = None
) -> None:
    kind, reason, detail = outcome_event(record)
    repository.add_event(record.message_id, at, kind, reason, detail, order_number)
