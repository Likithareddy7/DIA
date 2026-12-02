"""Turns processing outcomes into history events (timeline, audit log, and counts on the dashboard).

The mails table only holds a mail's current status. A fallout that is later retried and sent would
disappear from the counts, so every processing attempt also writes one event that is never changed.
"""

from __future__ import annotations

from datetime import datetime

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
        return "COMPLETED", None, "Workflow finished: mail sent (where the template sends one) and systems updated"
    return status.value, reason, record.failure_detail


SERVICENOW_UPDATED = "SERVICENOW_UPDATED"
# Audit trail for work the AI did instead of a person: a column label change it cleared, so no reviewer was needed.
AI_CLEARED = "AI_CLEARED"


def record_ai_cleared(
    repository: MailRepository, message_id: str, at: datetime, layout: list[str], model: str | None,
    order_number: str | None = None,
) -> None:
    by = f"AI scan ({model})" if model else "AI scan"
    detail = (f"Done by AI, no reviewer: {by} read every value the same way despite the column label change "
              f"({'; '.join(layout)}), so the email was sent automatically")
    repository.add_event(message_id, at, AI_CLEARED, "LAYOUT_CHANGED", detail, order_number)


def record_snow_updates(
    repository: MailRepository, message_id: str, updates: list[dict], order_number: str | None = None
) -> None:
    """One history event per ServiceNow update DIA made: the order note it wrote, or the fields it changed."""
    for update in updates:
        detail = update.get("note") or "Updated " + ", ".join(sorted(update.get("fields", {})))
        repository.add_event(message_id, update["at"], SERVICENOW_UPDATED, None, detail, order_number)


def record_outcome(
    repository: MailRepository, record: MailRecord, at: datetime, order_number: str | None = None
) -> None:
    kind, reason, detail = outcome_event(record)
    repository.add_event(record.message_id, at, kind, reason, detail, order_number)
