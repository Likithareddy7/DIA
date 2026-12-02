"""Runs the full DIA pipeline: read mails, route, parse, act, and record every outcome."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from dia.delivery import OutboundMail
from dia.domain import FailureReason, FieldCheck, MailRecord, MailStatus, ParsedMail, RawMail, Route
from dia.integrations.servicenow import ServiceNowAuthError
from dia.history import record_ai_cleared, record_outcome, record_snow_updates
from dia.processing.fields import FieldError
from dia.processing.ai_extract import AI_ROUTES, TEMPLATE_FIELDS, AiFieldFinder, AiResult
from dia.processing.layout import column_fields
from dia.processing.parse import PartialParse, check_fields, check_value, parse, parse_partial, to_parsed
from dia.processing.system_fill import SYSTEM_FILLABLE, fill_from_order
from dia.processing.routing import classify
from dia.sources.base import MailSource
from dia.storage import MailRepository
from dia.workflow import Outcome, Workflow

log = logging.getLogger(__name__)


@dataclass
class RunSummary:
    read: int = 0
    skipped_already_stored: int = 0
    ignored_other_templates: int = 0  # template switched off (settings.enabled_templates); not stored
    by_status: dict[str, int] = field(default_factory=dict)

    def count(self, status: MailStatus) -> None:
        self.by_status[status.value] = self.by_status.get(status.value, 0) + 1


class Pipeline:
    def __init__(
        self,
        source: MailSource,
        workflow: Workflow,
        repository: MailRepository,
        clock=datetime.now,
        ai: AiFieldFinder | None = None,
        enabled_routes: frozenset[Route] | None = None,
        ai_clears_layout: bool = True,
    ) -> None:
        self._source = source
        self._workflow = workflow
        self._repo = repository
        self._clock = clock
        self._ai = ai
        self._enabled = enabled_routes  # None = every template
        # A case / position label change the AI scan confirmed needs no reviewer (config review.ai_clears_layout).
        self._ai_clears_layout = ai_clears_layout

    def run(self) -> RunSummary:
        summary = RunSummary()
        for raw in self._source.fetch():
            summary.read += 1
            if self._repo.exists(raw.message_id):
                summary.skipped_already_stored += 1
                continue
            if self._enabled is not None:
                route = classify(raw)
                if route is not None and route not in self._enabled:
                    summary.ignored_other_templates += 1
                    continue
            self._workflow.take_snow_updates()  # start clean for this mail
            record, checks, review_payload = self._process(raw)
            snow_updates = self._workflow.take_snow_updates()
            self._repo.save(record)
            if checks:
                self._repo.save_checks(record.message_id, checks)
            if review_payload is not None:
                self._repo.save_review(record.message_id, review_payload)
            parsed_data = (review_payload or {}).get("parsed", {})
            order_number = parsed_data.get("order_number") or None
            if parsed_data.get("ai"):
                self._repo.add_event(record.message_id, self._clock(), "AI_SCAN",
                                     detail=parsed_data["ai"]["summary"], order_number=order_number)
            record_snow_updates(self._repo, record.message_id, snow_updates, order_number)
            if parsed_data.get("ai_cleared_layout") and record.status is MailStatus.SENT:
                record_ai_cleared(self._repo, record.message_id, self._clock(), parsed_data.get("layout") or [],
                                  (parsed_data.get("ai") or {}).get("model"), order_number)
            record_outcome(self._repo, record, self._clock(), order_number)
            summary.count(record.status)
        log.info("pipeline finished: %s", summary)
        return summary

    def _process(
        self, raw: RawMail
    ) -> tuple[MailRecord, tuple[FieldCheck, ...], dict[str, Any] | None]:
        route = classify(raw)
        base = dict(
            message_id=raw.message_id,
            subject=raw.subject,
            sender=raw.sender,
            received_at=raw.received_at,
            category=route.value if route else None,
            body_text=raw.body_text,
            body_html=raw.body_html,
        )
        if route is None:
            return MailRecord(status=MailStatus.NOT_MATCHED, **base), (), None

        now = self._clock()
        parsed = None
        partial: PartialParse | None = None
        ai_result: AiResult | None = None
        order: dict[str, Any] | None = None
        flags = review_flags(None)
        try:
            if route is Route.SALESFORCE_FALLOUT:
                parsed = parse(raw, route)
            else:
                partial = parse_partial(raw, route)
                ai_result = self._ai_scan(raw, route, partial)
                order = self._system_fill(route, partial)
                parsed = to_parsed(partial)
            # Values only the AI found, AI/rule disagreements, label renames and values the system filled from
            # ServiceNow wait for a reviewer, even with auto-send. A case / position label change waits too,
            # unless the AI scan read every value the same way (then it is sent and logged as cleared by AI).
            flags = review_flags(partial, ai_result, self._ai_clears_layout)
            outcome: Outcome = self._workflow.handle(raw, parsed, hold_for_review=needs_review(flags), order=order)
            outcome = mark_review_outcome(outcome, flags)
        except FieldError as exc:
            if partial is not None:
                # A value is missing or malformed: hold the mail for a reviewer to fill it in.
                for name in exc.fields:
                    if name not in partial.missing and name not in partial.invalid:
                        partial.invalid.append(name)
                outcome = Outcome(MailStatus.PENDING, exc.reason, exc.detail)
            else:
                outcome = Outcome(MailStatus.FAILED, exc.reason, exc.detail)
        except ServiceNowAuthError:
            # Not a property of the mail: stop without saving, so the mail is retried on the next run.
            raise
        except Exception as exc:  # noqa: BLE001 - one bad mail must not stop the batch
            log.exception("unexpected error for mail %s", raw.message_id)
            outcome = Outcome(MailStatus.FAILED, FailureReason.STORE_ERROR, f"Unexpected error: {exc}")
        record = MailRecord(
            status=outcome.status,
            failure_reason=outcome.failure_reason,
            failure_detail=outcome.failure_detail,
            processed_at=now if outcome.status is not MailStatus.PENDING else None,
            **base,
        )
        review_payload = None
        if parsed is not None or partial is not None:
            review_payload = {
                "raw": {
                    "message_id": raw.message_id,
                    "subject": raw.subject,
                    "sender": raw.sender,
                    "received_at": raw.received_at.isoformat(),
                    "recipients": list(raw.recipients),
                    "body_text": raw.body_text,
                    "body_html": raw.body_html,
                },
                "parsed": parsed_payload(parsed, partial, ai_result, ai_cleared=flags["ai_cleared"]),
                "draft": outbound_json(outcome.draft),
            }
        return record, outcome.checks, review_payload

    def _ai_scan(self, raw: RawMail, route: Route, partial: PartialParse) -> AiResult | None:
        """Scan every customer-template email for every column its template needs.

        A value the rules missed is filled from the AI (ai_fields). A value both found, but differently,
        keeps the rules' value and is recorded in ai_disagree for a reviewer.
        """
        if self._ai is None or route not in AI_ROUTES:
            return None
        wanted = list(dict.fromkeys([*TEMPLATE_FIELDS.get(route, ()), *partial.missing]))
        result = self._ai.find(raw, wanted, check_value)
        for name, finding in result.findings.items():
            current = partial.order_number if name == "order_number" else partial.fields.get(name, "")
            if current:
                if _same(current, finding.value):
                    continue
                partial.ai_disagree[name] = finding.value
                continue
            if name == "order_number":
                partial.order_number = finding.value
            else:
                partial.fields[name] = finding.value
            partial.sources[name] = finding.label or "(label not given)"
            partial.ai_fields.append(name)
        partial.missing, partial.invalid = check_fields(route, partial.order_number, partial.fields)
        return result

    def _system_fill(self, route: Route, partial: PartialParse) -> dict[str, Any] | None:
        """Fill values that are blank in the email from the ServiceNow order (the system does it, not the AI or
        a reviewer; see system_fill.py). Runs after the AI scan, so a value the email has under another label
        is still read from the email. Returns the order when it was looked up, so it is not read twice."""
        if not partial.order_number or not any(name in SYSTEM_FILLABLE for name in partial.missing):
            return None
        order = self._workflow.find_order(partial.order_number)
        if order is None:
            return None  # no order: the mail waits for a fix, as before
        partial.system_fields = fill_from_order(partial.fields, partial.sources, partial.missing, order)
        if partial.system_fields:
            partial.missing, partial.invalid = check_fields(route, partial.order_number, partial.fields)
        return order


def _same(a: str, b: str) -> bool:
    return " ".join(a.split()).lower() == " ".join(b.split()).lower()


# Layout issues (layout.py) that the AI scan may clear: label case and column position. Renamed labels wait.
AI_CLEARABLE_LAYOUT = ("Case:", "Position:")


def ai_confirms_layout(partial: PartialParse, ai: AiResult | None) -> bool:
    """True when the layout change is only label case / column position and the AI scan read every column of
    the email with the same value as the label rules (nothing missing, nothing only the AI found)."""
    if not partial.layout or not all(issue.startswith(AI_CLEARABLE_LAYOUT) for issue in partial.layout):
        return False
    if ai is None or ai.error or partial.missing or partial.invalid or partial.ai_fields or partial.ai_disagree:
        return False
    if partial.system_fields:
        return False
    for name in column_fields(partial.route):
        current = partial.order_number if name == "order_number" else partial.fields.get(name, "")
        finding = ai.findings.get(name)
        if not current or finding is None or not _same(current, finding.value):
            return False
    return True


def review_flags(
    source: PartialParse | dict[str, Any] | None, ai: AiResult | None = None, ai_clears_layout: bool = False
) -> dict[str, Any]:
    """What makes a mail need a reviewer besides missing values: from a PartialParse or a stored payload."""
    if source is None:
        return {"ai_fields": [], "ai_disagree": {}, "layout": [], "ai_cleared": False, "system_fields": []}
    if isinstance(source, PartialParse):
        return {"ai_fields": list(source.ai_fields), "ai_disagree": dict(source.ai_disagree),
                "layout": list(source.layout),
                "ai_cleared": ai_clears_layout and ai_confirms_layout(source, ai),
                "system_fields": list(source.system_fields)}
    return {"ai_fields": list(source.get("ai_fields") or []), "ai_disagree": dict(source.get("ai_disagree") or {}),
            "layout": list(source.get("layout") or []), "ai_cleared": bool(source.get("ai_cleared_layout")),
            "system_fields": list(source.get("system_fields") or [])}


def needs_review(flags: dict[str, Any]) -> bool:
    layout_open = bool(flags["layout"]) and not flags.get("ai_cleared")
    return bool(flags["ai_fields"] or flags["ai_disagree"] or layout_open or flags.get("system_fields"))


def mark_review_outcome(outcome: Outcome, flags: dict[str, Any]) -> Outcome:
    """Name why a mail that is otherwise ready for approval is held.

    Order: values only the AI found (LABEL_CHANGED), then AI/rule disagreements (AI_MISMATCH), then
    changed column labels or positions the AI did not clear (LAYOUT_CHANGED), then values the system filled
    from ServiceNow (SYSTEM_FILLED: approve only). Missing values are reported before all of these.
    """
    if not (outcome.status is MailStatus.PENDING and outcome.draft is not None and outcome.failure_reason is None):
        return outcome
    if flags["ai_fields"]:
        return replace(outcome, failure_reason=FailureReason.LABEL_CHANGED,
                       failure_detail="Found by AI, check before approving: " + ", ".join(flags["ai_fields"]))
    if flags["ai_disagree"]:
        return replace(outcome, failure_reason=FailureReason.AI_MISMATCH,
                       failure_detail="AI read a different value for: " + ", ".join(flags["ai_disagree"]))
    if flags["layout"] and not flags.get("ai_cleared"):
        return replace(outcome, failure_reason=FailureReason.LAYOUT_CHANGED,
                       failure_detail="Column label change: " + "; ".join(flags["layout"]))
    if flags.get("system_fields"):
        return replace(outcome, failure_reason=FailureReason.SYSTEM_FILLED,
                       failure_detail="Blank in the email, filled from ServiceNow: " + ", ".join(flags["system_fields"]))
    return outcome


def parsed_payload(
    parsed: ParsedMail | None, partial: PartialParse | None, ai: AiResult | None = None, ai_cleared: bool = False
) -> dict[str, Any]:
    """The review payload's "parsed" section: values, where each came from, and what still needs a fix."""
    if partial is not None:
        return {
            "route": partial.route.value,
            "order_number": parsed.order_number if parsed is not None else partial.order_number,
            "fields": parsed.fields if parsed is not None else partial.fields,
            "sources": partial.sources,
            "missing": partial.missing,
            "invalid": partial.invalid,
            "ai_fields": partial.ai_fields,
            "ai_disagree": partial.ai_disagree,
            "layout": partial.layout,
            "system_fields": partial.system_fields,
            "ai_cleared_layout": ai_cleared,
            "ai": None if ai is None else {
                "model": ai.model,
                "error": ai.error,
                "rejected": ai.rejected,
                "summary": ai.summary(lambda name: name),
            },
        }
    assert parsed is not None
    return {
        "route": parsed.route.value,
        "order_number": parsed.order_number,
        "fields": parsed.fields,
        "sources": {},
        "missing": [],
        "invalid": [],
    }


def outbound_json(mail: OutboundMail | None) -> dict[str, Any] | None:
    if mail is None:
        return None
    return {
        "route": mail.route,
        "order_number": mail.order_number,
        "from_address": mail.from_address,
        "to": list(mail.to),
        "bcc": list(mail.bcc),
        "subject": mail.subject,
        "html_body": mail.html_body,
        "created_at": mail.created_at.isoformat(),
        "source_message_id": mail.source_message_id,
    }
