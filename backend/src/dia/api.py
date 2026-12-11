"""Dashboard REST API. The React dashboard reads these endpoints; it never touches the database directly."""

from __future__ import annotations

import os
import socket
import time
from datetime import date, datetime, timedelta
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from dia.config import Settings, load_settings
from dia.domain import FailureReason, MailRecord, MailStatus, Route
from dia.demo_round import queue_demo_round
from dia.html_mail import send_html_files
from dia.integrations.json_store import JsonStore
from dia.integrations.sharepoint import TRACKED_COLUMNS
from dia.processing.ai_extract import build_finder
from dia.rendering import TEMPLATE_BY_ROUTE, template_source
from dia.service import (
    _servicenow,
    can_retry,
    close_mail,
    edit_fields,
    retry_review,
    run_pipeline,
    send_review,
    enabled_routes,
    servicenow_order,
    sharepoint_rows,
)
from dia.history import SERVICENOW_UPDATED
from dia.integrations.servicenow import ServiceNowAuthError
from dia.storage import MailRepository

DAY_PATTERN = r"^\d{4}-\d{2}-\d{2}$"
DASHBOARD_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]


def dashboard_origins() -> list[str]:
    """Addresses the dashboard may call the API from: the local Vite server, plus the deployed dashboard's
    address(es) in DIA_FRONTEND_ORIGIN (comma-separated, e.g. https://dia.example.com). Only needed when the
    dashboard calls the backend on another address; through the nginx /api proxy it is the same address."""
    extra = [o.strip().rstrip("/") for o in os.environ.get("DIA_FRONTEND_ORIGIN", "").split(",") if o.strip()]
    return DASHBOARD_ORIGINS + extra


def _today() -> str:
    return date.today().isoformat()


def _month_ago() -> str:
    return (date.today() - timedelta(days=29)).isoformat()


def _range(start_date: str | None, end_date: str | None) -> tuple[str, str]:
    """Default range is the last 30 days (today included)."""
    if (start_date is None) != (end_date is None):
        raise HTTPException(status_code=422, detail="Both start_date and end_date are required")
    start, end = (start_date, end_date) if start_date and end_date else (_month_ago(), _today())
    if start > end:
        raise HTTPException(status_code=422, detail="start_date must be on or before end_date")
    return start, end


def _reachable(url: str, timeout: float = 0.5) -> bool:
    parsed = urlparse(url)
    try:
        with socket.create_connection((parsed.hostname or "127.0.0.1", parsed.port or 80), timeout=timeout):
            return True
    except OSError:
        return False


class FieldValues(BaseModel):
    values: dict[str, str]


class Note(BaseModel):
    text: str


def _mail_json(
    record: MailRecord,
    repository: MailRepository,
    fallout_recipients: tuple[str, ...],
) -> dict[str, object]:
    review = repository.get_review(record.message_id)
    review_payload = review[0] if review else {}
    draft = review_payload.get("draft") or {}
    parsed = review_payload.get("parsed") or {}
    return {
        "message_id": record.message_id,
        "subject": record.subject,
        "sender": record.sender,
        "received_at": record.received_at.isoformat(),
        "status": record.status.value,
        "category": record.category,
        "failure_reason": record.failure_reason.value if record.failure_reason else None,
        "failure_detail": record.failure_detail,
        "processed_at": record.processed_at.isoformat() if record.processed_at else None,
        "order_number": parsed.get("order_number"),
        "approved": review[1] if review else False,
        "draft_subject": draft.get("subject"),
        "draft_html": draft.get("html_body"),
        "draft_to": ", ".join(
            fallout_recipients if draft.get("route") == Route.SALESFORCE_FALLOUT.value else draft.get("to", [])
        ),
        "is_fallout": record.failure_reason is FailureReason.ORDER_NOT_FOUND
        or draft.get("route") == Route.SALESFORCE_FALLOUT.value,
        "sent_html": draft.get("html_body") if (
            record.status is MailStatus.SENT
            or (record.status is MailStatus.FAILED and record.failure_reason is FailureReason.ORDER_NOT_FOUND)
        ) else None,
        "can_retry": can_retry(record, review is not None),
        "needs_fix": record.status is MailStatus.PENDING
        and record.failure_reason in (FailureReason.MISSING_FIELD, FailureReason.INVALID_FORMAT),
        "ai_check": record.status is MailStatus.PENDING
        and record.failure_reason in (FailureReason.LABEL_CHANGED, FailureReason.AI_MISMATCH),
        "layout_changes": parsed.get("layout") or [],
        "ai_disagree": parsed.get("ai_disagree") or {},
        # Blank in the Lumen email, filled from the ServiceNow order by DIA: the reviewer only approves.
        "system_fields": parsed.get("system_fields") or [],
        "has_draft": bool(draft),
        "can_approve": record.status is MailStatus.PENDING and bool(draft),
        "servicenow_updated_at": (repository.last_event(record.message_id, SERVICENOW_UPDATED) or {}).get("at"),
    }


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    repository = MailRepository(settings.database_url)
    enabled = enabled_routes(settings)  # None = every template
    app = FastAPI(title="DIA dashboard API", version="0.2.0")
    app.add_middleware(CORSMiddleware, allow_origins=dashboard_origins(), allow_methods=["*"], allow_headers=["*"])

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/config")
    def config() -> dict[str, object]:
        return {
            "source": "maildev",
            "dia_mailbox": settings.maildev.dia_folder_address,
            "servicenow_mode": settings.integrations.servicenow_mode,
            "sharepoint_mode": settings.integrations.sharepoint_mode,
            "review_required": False,
            "categories": [route.value for route in Route if enabled is None or route in enabled],
            "statuses": [status.value for status in MailStatus],
        }

    @app.get("/api/stats")
    def stats(day: str = Query(default_factory=_today, pattern=DAY_PATTERN)) -> dict[str, object]:
        return {"day": day, **repository.stats(day)}

    @app.get("/api/failures")
    def failures(day: str = Query(default_factory=_today, pattern=DAY_PATTERN)) -> list[dict[str, object]]:
        return repository.failure_breakdown(day)

    @app.get("/api/mails")
    def mails(
        day: str = Query(default_factory=_today, pattern=DAY_PATTERN),
        start_date: str | None = Query(default=None, pattern=DAY_PATTERN),
        end_date: str | None = Query(default=None, pattern=DAY_PATTERN),
        status: MailStatus | None = None,
        category: Route | None = None,
    ) -> list[dict[str, object]]:
        if (start_date is None) != (end_date is None):
            raise HTTPException(status_code=422, detail="Both start_date and end_date are required")
        if start_date and end_date:
            if start_date > end_date:
                raise HTTPException(status_code=422, detail="start_date must be on or before end_date")
            records = repository.list_mails_between(
                start_date,
                end_date,
                status=status.value if status else None,
                category=category.value if category else None,
            )
        else:
            records = repository.list_mails(
                day,
                status=status.value if status else None,
                category=category.value if category else None,
            )
        return [_mail_json(record, repository, settings.fallout_recipients) for record in records]

    @app.get("/api/mails/{message_id}")
    def mail_detail(message_id: str) -> dict[str, object]:
        record = repository.get_mail(message_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Mail not found")
        payload = _mail_json(record, repository, settings.fallout_recipients)
        payload["received_text"] = record.body_text
        payload["received_html"] = record.body_html
        review = repository.get_review(message_id)
        review_payload = review[0] if review else {}
        draft = review_payload.get("draft") or {}
        payload["parsed"] = review_payload.get("parsed")
        payload["draft"] = {
            "from": draft.get("from_address"),
            "to": draft.get("to", []),
            "bcc": draft.get("bcc", []),
            "subject": draft.get("subject"),
            "html": draft.get("html_body"),
        } if draft else None
        payload["checks"] = repository.list_checks(message_id)
        payload["events"] = repository.list_events(message_id)
        # Every email sent for this order, also those sent from other Lumen emails about it (e.g. IP Config and
        # Commit Date for one order), so the order's whole customer history is in one place.
        payload["sent_emails"] = repository.list_order_sent_emails(
            message_id, (payload["parsed"] or {}).get("order_number")
        )
        payload["can_close"] = record.status in (MailStatus.FAILED, MailStatus.PENDING)
        return payload

    @app.get("/api/mails/{message_id}/servicenow")
    def mail_servicenow(message_id: str) -> dict[str, object]:
        """The mail's order as it is in ServiceNow right now, and the last note DIA wrote to it."""
        try:
            return servicenow_order(settings, repository, message_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="Mail not found") from exc
        except ServiceNowAuthError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except OSError as exc:  # network errors and HTTP errors from the Table API
            raise HTTPException(status_code=502, detail=f"Could not read the order from ServiceNow: {exc}") from exc

    @app.get("/api/comparisons")
    def comparisons(
        day: str = Query(default_factory=_today, pattern=DAY_PATTERN),
        start_date: str | None = Query(default=None, pattern=DAY_PATTERN),
        end_date: str | None = Query(default=None, pattern=DAY_PATTERN),
    ) -> list[dict[str, str]]:
        if start_date or end_date:
            return repository.list_comparisons_between(*_range(start_date, end_date))
        return repository.list_comparisons(day)

    finder = build_finder(settings)
    ai_cache: dict[str, object] = {"at": 0.0, "value": None}

    def ai_status() -> dict[str, object]:
        """Whether the AI scan is on and its model server answers (checked at most every 30 seconds)."""
        if finder is None:
            return {"enabled": False}
        now = time.monotonic()
        if ai_cache["value"] is None or now - float(ai_cache["at"]) > 30:
            ai_cache["value"] = finder.healthy()
            ai_cache["at"] = now
        return {
            "enabled": True,
            "provider": settings.ai.provider,
            "model": finder.model,
            "reachable": ai_cache["value"],
            # gemini: only checks that a key is set (a real check costs a request; use `python -m dia ai-check`).
            # vertex: "server" means Google credentials and a project were found.
            "check": "key" if settings.ai.provider in ("gemini", "anthropic") else "server",
        }

    @app.get("/api/overview")
    def overview(
        start_date: str | None = Query(default=None, pattern=DAY_PATTERN),
        end_date: str | None = Query(default=None, pattern=DAY_PATTERN),
    ) -> dict[str, object]:
        """Everything the dashboard's overview page shows for a date range (default: last 30 days)."""
        start, end = _range(start_date, end_date)
        data = repository.overview(start, end)
        runs = repository.last_runs()
        return {
            "start_date": start,
            "end_date": end,
            **data,
            "system": {
                "mailbox": {"reachable": _reachable(settings.maildev.api_url), "address": settings.maildev.dia_folder_address},
                "servicenow": {"mode": settings.integrations.servicenow_mode},
                "sharepoint": {"mode": settings.integrations.sharepoint_mode},
                "ai": ai_status(),
                "last_run": runs["last"],
                "last_successful_run": runs["last_successful"],
            },
        }

    @app.get("/api/events")
    def events(
        start_date: str | None = Query(default=None, pattern=DAY_PATTERN),
        end_date: str | None = Query(default=None, pattern=DAY_PATTERN),
    ) -> list[dict[str, object]]:
        return repository.list_events_between(*_range(start_date, end_date))

    @app.get("/api/email-audit")
    def email_audit(
        message_id: str | None = Query(default=None, max_length=500),
        order_number: str | None = Query(default=None, max_length=100),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> list[dict[str, object]]:
        """Email audit trail, newest first: per action, the Lumen email, the Brightspeed email, the ServiceNow
        notes and fields, and the SharePoint tracker update (filter by mail or order number)."""
        return repository.list_audit(message_id=message_id, order_number=order_number, limit=limit)

    @app.get("/api/sent-emails/{email_id}")
    def sent_email(email_id: int) -> dict[str, object]:
        email = repository.get_sent_email(email_id)
        if email is None:
            raise HTTPException(status_code=404, detail="Sent email not found")
        return email

    @app.get("/api/templates")
    def templates() -> list[dict[str, str]]:
        """The approved outbound templates, as stored (placeholders not filled)."""
        # The fallout alert (SALESFORCE_FALLOUT template) stays: it goes out when an order is not in ServiceNow.
        return [
            {"route": route.value, "name": name, "html": template_source(name)}
            for route, name in TEMPLATE_BY_ROUTE.items()
            if enabled is None or route in enabled or route is Route.SALESFORCE_FALLOUT
        ]

    @app.get("/api/sharepoint")
    def sharepoint() -> dict[str, object]:
        """Return dashboard tracking rows from the configured SharePoint adapter."""
        mode = settings.integrations.sharepoint_mode
        rows = [
            {key: row.get(key) for key in ("ID", *TRACKED_COLUMNS)}
            for row in sharepoint_rows(settings)
        ]
        return {
            "mode": mode,
            "list": settings.integrations.sharepoint_list_title,
            "columns": list(TRACKED_COLUMNS),
            "rows": rows,
        }

    @app.post("/api/pipeline/run")
    def run() -> dict[str, object]:
        """Run now: deliver new Lumen emails waiting in data/mail_queue to the inbox, then fetch and process.

        Emails that pass every check are sent at once; the others wait in the review queue."""
        settings.html_mail_dir.mkdir(parents=True, exist_ok=True)
        if settings.demo_rounds:
            # Demo: once the queued emails are used up, each Run now brings a new round (one per template).
            servicenow = _servicenow(settings, JsonStore(settings.mock_store_path))
            queue_demo_round(settings.html_mail_dir, settings.html_mail_dir / "demo_rounds.json", servicenow,
                             enabled_routes(settings))
        try:
            delivered = send_html_files(settings, settings.html_mail_dir)
        except OSError as exc:
            raise HTTPException(status_code=503, detail=f"Could not deliver queued emails to MailDev: {exc}") from exc
        summary = run_pipeline(settings)
        by_status = {status.value: summary.by_status.get(status.value, 0) for status in MailStatus}
        return {"delivered": len(delivered), "fetched": summary.read, "duplicates": summary.skipped_already_stored,
                "ignored": summary.ignored_other_templates, "by_status": by_status}

    @app.post("/api/mails/{message_id}/approve")
    def approve(message_id: str) -> dict[str, str]:
        if repository.get_mail(message_id) is None:
            raise HTTPException(status_code=404, detail="Mail not found")
        review = repository.get_review(message_id)
        if review is None or not review[0].get("draft"):
            raise HTTPException(status_code=409, detail="There is no prepared email to approve yet")
        if not repository.approve_review(message_id):
            raise HTTPException(status_code=409, detail="Only pending review mails can be approved")
        return {"status": "approved"}

    @app.post("/api/mails/{message_id}/send")
    def send(message_id: str) -> dict[str, object]:
        try:
            record = send_review(settings, repository, message_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _mail_json(record, repository, settings.fallout_recipients)

    @app.post("/api/mails/{message_id}/retry")
    def retry(message_id: str) -> dict[str, object]:
        try:
            record = retry_review(settings, repository, message_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _mail_json(record, repository, settings.fallout_recipients)

    @app.post("/api/mails/{message_id}/reject")
    def reject(message_id: str) -> dict[str, str]:
        if repository.get_mail(message_id) is None:
            raise HTTPException(status_code=404, detail="Mail not found")
        if not repository.reject_review(message_id, datetime.now()):
            raise HTTPException(status_code=409, detail="Only pending review mails can be rejected")
        repository.add_event(message_id, datetime.now(), "REJECTED", detail="Rejected from the dashboard")
        return {"status": "rejected"}

    @app.post("/api/mails/{message_id}/fields")
    def fields(message_id: str, body: FieldValues) -> dict[str, object]:
        try:
            record = edit_fields(settings, repository, message_id, body.values)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _mail_json(record, repository, settings.fallout_recipients)

    @app.post("/api/mails/{message_id}/notes")
    def notes(message_id: str, body: Note) -> dict[str, str]:
        if repository.get_mail(message_id) is None:
            raise HTTPException(status_code=404, detail="Mail not found")
        text = body.text.strip()
        if not text:
            raise HTTPException(status_code=422, detail="The note is empty")
        repository.add_event(message_id, datetime.now(), "NOTE", detail=text[:2000])
        return {"status": "saved"}

    @app.post("/api/mails/{message_id}/close")
    def close(message_id: str, body: Note) -> dict[str, object]:
        try:
            record = close_mail(repository, message_id, body.text)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _mail_json(record, repository, settings.fallout_recipients)

    return app
