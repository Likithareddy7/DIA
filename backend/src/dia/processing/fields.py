"""Normalises raw mail values (dates, service IDs) into the forms ServiceNow and SharePoint expect."""

from __future__ import annotations

from datetime import datetime

from dia.domain import FailureReason

DATE_FORMATS = (
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %I:%M:%S %p",
    "%m/%d/%Y %I:%M %p",
    "%m/%d/%Y %H:%M",
    "%m/%d/%Y",
    "%d-%b-%Y",
)
SERVICE_ID_PREFIX = "BSPD/"


class FieldError(ValueError):
    """Raised when a value is missing or malformed. Carries the failure reason for the dashboard."""

    def __init__(self, reason: FailureReason, detail: str, fields: tuple[str, ...] = ()) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail
        self.fields = fields


def require(fields: dict[str, str], *names: str) -> None:
    missing = [name for name in names if not fields.get(name)]
    if missing:
        raise FieldError(FailureReason.MISSING_FIELD, f"missing {', '.join(missing)}", tuple(missing))


def parse_datetime(value: str, name: str) -> datetime:
    """Parse the date formats seen in the templates, e.g. '09/18/2026 10:00 AM'."""
    text = " ".join(value.split())
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise FieldError(FailureReason.INVALID_FORMAT, f"{name} is not a date: {value!r}", (name,))


def service_id(value: str) -> str:
    """Strip the 'BSPD/' prefix that the templates print in front of the service ID."""
    text = value.strip()
    return text[len(SERVICE_ID_PREFIX):] if text.upper().startswith(SERVICE_ID_PREFIX) else text


def format_for_display(value: datetime) -> str:
    return value.strftime("%m/%d/%Y %I:%M %p")
