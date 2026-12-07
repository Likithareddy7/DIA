"""Core domain types shared by every layer: mails, routes, statuses and failure reasons."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class MailStatus(str, Enum):
    PENDING = "PENDING"  # Awaiting a reviewer: ready to approve, or (with a failure_reason) needs a field fixed first.
    SENDING = "SENDING"  # A reviewer-approved email is being delivered.
    SENT = "SENT"  # Power Automate branch completed: mail sent and systems updated.
    FAILED = "FAILED"  # Branch started but could not finish (see failure_reason).
    CANCELLED = "CANCELLED"  # Routed, but skipped because the flag says it was already done.
    NOT_MATCHED = "NOT_MATCHED"  # Did not pass the Power Automate gate; never entered the flow.
    REJECTED = "REJECTED"  # A reviewer rejected a pending customer mail.
    CLOSED = "CLOSED"  # A reviewer marked a failed or pending mail as handled outside DIA.


class FailureReason(str, Enum):
    ORDER_NOT_FOUND = "ORDER_NOT_FOUND"  # ServiceNow lookup returned no record (flow SPL0001).
    MISSING_FIELD = "MISSING_FIELD"  # A required value is absent from the mail (or from ServiceNow, when compared).
    INVALID_FORMAT = "INVALID_FORMAT"  # A value is present but cannot be parsed (e.g. a date).
    FIELD_MISMATCH = "FIELD_MISMATCH"  # A mail value differs from the ServiceNow value; nothing was sent.
    SEND_ERROR = "SEND_ERROR"  # The outbound mail could not be delivered.
    STORE_ERROR = "STORE_ERROR"  # ServiceNow or SharePoint update failed.
    LABEL_CHANGED = "LABEL_CHANGED"  # Legacy review reason for AI-found values in existing records.
    LAYOUT_CHANGED = "LAYOUT_CHANGED"  # Legacy review reason for layout variations in existing records.
    AI_MISMATCH = "AI_MISMATCH"  # The AI scan read a different value than the label rules; a reviewer decides.
    # A value was blank in the Lumen email and DIA filled it from the ServiceNow order; a reviewer only approves.
    SYSTEM_FILLED = "SYSTEM_FILLED"
    # Not sent (CANCELLED): a higher-level email (e.g. Connection Notice) was already sent for the order.
    SUPERSEDED = "SUPERSEDED"


class Route(str, Enum):
    """Power Automate branches, one per kind of mail the flow handles."""

    SALESFORCE_FALLOUT = "SALESFORCE_FALLOUT"
    ORDER_CONFIRMATION = "ORDER_CONFIRMATION"
    CUSTOMER_COMMIT_DATE = "CUSTOMER_COMMIT_DATE"
    IP_CONFIG = "IP_CONFIG"
    FOC = "FOC"
    TECHNICAL_DISPATCH = "TECHNICAL_DISPATCH"
    CONNECTION_NOTICE = "CONNECTION_NOTICE"
    CUSTOMER_DELAY = "CUSTOMER_DELAY"
    DEMARCATION_INFO = "DEMARCATION_INFO"


class CheckResult(str, Enum):
    MATCH = "MATCH"
    MISMATCH = "MISMATCH"
    MISSING = "MISSING"  # ServiceNow has no value to compare against.


@dataclass(frozen=True)
class FieldCheck:
    """One value from the mail compared with the ServiceNow value of the same order."""

    field: str
    label: str
    servicenow_column: str
    mail_value: str
    servicenow_value: str
    result: CheckResult


@dataclass(frozen=True)
class RawMail:
    """A mail as read from the mailbox, before any DIA logic runs."""

    message_id: str
    subject: str
    sender: str
    received_at: datetime
    recipients: tuple[str, ...]
    body_text: str = ""
    body_html: str = ""


@dataclass(frozen=True)
class ParsedMail:
    """A mail that passed routing and whose values were extracted."""

    route: Route
    order_number: str
    fields: dict[str, str] = field(default_factory=dict)
    # Fields that were blank in the email and filled by DIA from ServiceNow (see system_fill.py).
    system_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class MailRecord:
    """One row of the dashboard: the outcome of processing a single mail."""

    message_id: str
    subject: str
    sender: str
    received_at: datetime
    status: MailStatus
    category: str | None = None
    failure_reason: FailureReason | None = None
    failure_detail: str | None = None
    processed_at: datetime | None = None
    body_text: str = ""
    body_html: str = ""
