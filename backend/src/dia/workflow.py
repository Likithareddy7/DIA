"""Power Automate branch logic: what DIA does once a mail is routed and its values are parsed.

The order of steps follows the exported flow: look up the order, check the SharePoint flag,
send the mail, update ServiceNow, then set the SharePoint flag.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from dia.config import Settings
from dia.delivery import Delivery, OutboundMail
from dia.domain import CheckResult, FailureReason, FieldCheck, MailStatus, ParsedMail, RawMail, Route
from dia.history import SYSTEM_SENT
from dia.integrations.servicenow import ServiceNowClient
from dia.integrations.sharepoint import SharePointClient
from dia.processing.compare import IP_CONFIG_FIELDS, compare_with_order, not_matching
from dia.processing.fields import FieldError, format_for_display, parse_datetime
from dia.processing.html_extract import extract_text
from dia.processing.routing import EXTERNAL_CCD_PREFIX
from dia.processing.system_fill import site_address, system_value
from dia.rendering import TEMPLATE_BY_ROUTE, render

FALLOUT_TEMPLATE = "AutomationFallout_Salesforce.html"
# Flow's DF Case Handler Connection Notice fallout (Power Automate "Fallout_Notification_-_Default_Case_Connection_Notice").
DF_CONNECTION_NOTICE_FALLOUT_TEMPLATE = "AutomationFallout_ConnectionNotice.html"
FALLOUT_SUBJECT = "Automation Fallout - No record found for {order} in  Service Now DIA Order List"

# Route -> (SharePoint flag column, SharePoint sent-on column). Flag set means "already sent".
FLAGS: dict[Route, tuple[str, str]] = {
    Route.ORDER_CONFIRMATION: ("OrderConfirmationEmail", "OCEmailSentOn"),
    Route.CUSTOMER_COMMIT_DATE: ("CCDEmail", "CCDEmailSentOn"),
    Route.IP_CONFIG: ("IPConfigEmail", "IPConfigEmailSentOn"),
    Route.FOC: ("FOCEmail", "FOCEmailSentOn"),
    Route.TECHNICAL_DISPATCH: ("TechnicianDispatchEmail", "TDEmailSentOn"),
    Route.CONNECTION_NOTICE: ("ConnNoticeEmail", "ConnNoticeEmailSentOn"),
}

# Email levels per order, from the milestones in the templates: order received (1), design, build & test (2),
# order activated (3). Once a higher-level email was sent for an order, a lower-level one is not needed.
# Overridden by the config (review.email_levels).
DEFAULT_EMAIL_LEVELS: dict[Route, int] = {
    Route.ORDER_CONFIRMATION: 1,
    Route.CUSTOMER_COMMIT_DATE: 2,
    Route.IP_CONFIG: 2,
    Route.FOC: 2,
    Route.TECHNICAL_DISPATCH: 2,
    Route.CONNECTION_NOTICE: 3,
}

EMAIL_NAMES: dict[Route, str] = {
    Route.ORDER_CONFIRMATION: "Order Confirmation",
    Route.CUSTOMER_COMMIT_DATE: "Customer Commit Date",
    Route.IP_CONFIG: "IP Config",
    Route.FOC: "FOC",
    Route.TECHNICAL_DISPATCH: "Technician Dispatch",
    Route.CONNECTION_NOTICE: "Connection Notice",
}


def email_levels(settings: Settings) -> dict[Route, int]:
    """Route -> level from the config, or the defaults. Unknown or non-customer templates are an error."""
    configured = settings.review.email_levels
    if not configured:
        return dict(DEFAULT_EMAIL_LEVELS)
    unknown = [name for name, _ in configured if name not in Route.__members__ or Route[name] not in FLAGS]
    if unknown:
        raise ValueError(f"Unknown customer email in review.email_levels: {', '.join(unknown)}")
    return {Route[name]: level for name, level in configured}


SUBJECTS: dict[Route, str] = {
    Route.ORDER_CONFIRMATION: "Brightspeed Order {order} - Confirmation",
    Route.CUSTOMER_COMMIT_DATE: "Brightspeed Order {order} - Commit Date ",
    Route.IP_CONFIG: "Brightspeed Order {order} - IP Configuration",
    Route.FOC: "Brightspeed Order {order} - FOC Date & Dispatch Notice",
    Route.TECHNICAL_DISPATCH: "Brightspeed Order {order} - Dispatch ",
    Route.CONNECTION_NOTICE: "Brightspeed Order {order}  - Connection Notice and Activation",
}
# Flow's DF Case Handler and Care Response CN branches use a single space before the dash.
CONNECTION_NOTICE_DF_SUBJECT = "Brightspeed Order {order} - Connection Notice and Activation"
ORDER_SPECIALIST_SENDER = "orderspecialist@lutest.com"

CUSTOMER_EMAIL_FIELD = "u_contactemail"
SALES_CONTACT_FIELD = "u_brspsalescontactemail"
ORDER_NOTES_FIELD = "u_m_order_notes"
WORK_NOTES_FIELD = "u_work_notes"
# ServiceNow cuts Order notes at 40 characters, so each note is a short label plus "sent to the customer".
# The label is at most 9 characters, so the "... by system" form still fits in 40.
ORDER_NOTE_LABELS: dict[Route, str] = {
    Route.ORDER_CONFIRMATION: "Ord Conf",
    Route.CUSTOMER_COMMIT_DATE: "CCD",
    Route.IP_CONFIG: "IP Config",
    Route.FOC: "FOC",
    Route.TECHNICAL_DISPATCH: "Tech Disp",
    Route.CONNECTION_NOTICE: "Ord Compl",
}


def order_note(route: Route, by_system: bool) -> str:
    suffix = " sent to the customer by system" if by_system else " sent to the customer"
    return ORDER_NOTE_LABELS[route] + suffix


def work_note_sent(by_system: bool) -> str:
    """Work notes wording: "... notification sent to the Customer by system on ..." when DIA sent it on its own."""
    return "sent to the Customer by system" if by_system else "sent to the Customer"


def used_lumen_value(checks: Iterable[FieldCheck]) -> bool:
    """True when a value blank in ServiceNow was filled from the Lumen email (see processing/compare.py)."""
    return any(check.mail_value and not check.servicenow_value for check in checks)
CARE_RESPONSE_SENDER = "careresponserouting@lumen.com"
# Brightspeed DNS resolvers that every IP Config mail advertises (not read from ServiceNow).
IP_CONFIG_PRIMARY_DNS = "205.171.3.26"
IP_CONFIG_SECONDARY_DNS = "205.171.2.26"
IP_CONFIG_IP_VERSION = "IPV4"


@dataclass(frozen=True)
class Outcome:
    status: MailStatus
    failure_reason: FailureReason | None = None
    failure_detail: str | None = None
    checks: tuple[FieldCheck, ...] = ()
    draft: OutboundMail | None = None


@dataclass
class WorkflowActions:
    """What one workflow run did outside DIA: emails sent, ServiceNow updates, SharePoint tracker updates."""

    emails: list[dict[str, Any]] = field(default_factory=list)       # {"at", "mail": OutboundMail}
    servicenow: list[dict[str, Any]] = field(default_factory=list)   # {"at", "sys_id", "fields", "note"}
    sharepoint: list[dict[str, Any]] = field(default_factory=list)   # {"at", "row_id", "fields", "created"}

    def __bool__(self) -> bool:
        return bool(self.emails or self.servicenow or self.sharepoint)


def _ok() -> Outcome:
    return Outcome(MailStatus.SENT)


def _failed(reason: FailureReason, detail: str) -> Outcome:
    return Outcome(MailStatus.FAILED, reason, detail)


def _not_matched(checks: list[FieldCheck], *, require_servicenow: bool = False) -> Outcome:
    """The mail values do not match ServiceNow, so nothing is sent. Blank ServiceNow values count as missing."""
    mismatched = not_matching(checks, require_servicenow=require_servicenow)
    reason = (
        FailureReason.MISSING_FIELD
        if any(check.result is CheckResult.MISSING for check in mismatched)
        else FailureReason.FIELD_MISMATCH
    )
    detail = "; ".join(
        f"{check.label}: mail '{check.mail_value}', ServiceNow '{check.servicenow_value or 'empty'}'"
        for check in mismatched
    )
    return Outcome(MailStatus.FAILED, reason, detail, tuple(checks))


def _snow(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S")


def _is_set(value: Any) -> bool:
    return value in (True, 1) or str(value).strip().lower() in ("true", "1", "yes")


class Workflow:
    def __init__(
        self,
        settings: Settings,
        servicenow: ServiceNowClient,
        sharepoint: SharePointClient,
        delivery: Delivery,
        clock: Callable[[], datetime] = datetime.now,
        require_approval: bool = False,
    ) -> None:
        self._settings = settings
        self._snow = servicenow
        self._sp = sharepoint
        self._delivery = delivery
        self._clock = clock
        self._require_approval = require_approval
        self._levels = email_levels(settings)
        # What the workflow did since the last take_actions(), so callers can log and audit it per mail.
        self._actions = WorkflowActions()

    def find_order(self, order_number: str) -> dict[str, Any] | None:
        """The ServiceNow order for an order number (None when there is none). Pass it to handle(order=...)."""
        return self._snow.find_order(order_number)

    def take_actions(self) -> WorkflowActions:
        """Return what the workflow did since the last call (emails sent, ServiceNow and SharePoint updates)."""
        actions, self._actions = self._actions, WorkflowActions()
        return actions

    def _send(self, outbound: OutboundMail) -> None:
        self._delivery.send(outbound)
        self._actions.emails.append({"at": self._clock(), "mail": outbound})

    def _sp_update(self, row: dict[str, Any], fields: dict[str, Any]) -> None:
        self._sp.update_row(row["ID"], fields)
        self._actions.sharepoint.append({"at": self._clock(), "row_id": row["ID"], "fields": dict(fields),
                                         "created": False})

    def _sp_row(self, order_number: str) -> dict[str, Any]:
        """The order's tracking row; created (Title = order number) when it does not exist yet, as the flow does."""
        row = self._sp.find_row(order_number)
        if row is None:
            row = self._sp.create_row(order_number)
            self._actions.sharepoint.append({"at": self._clock(), "row_id": row["ID"],
                                             "fields": {"Title": order_number}, "created": True})
        return row

    def handle(
        self,
        raw: RawMail,
        parsed: ParsedMail,
        *,
        approved: bool = False,
        approved_draft: OutboundMail | None = None,
        notify_fallout: bool = True,
        hold_for_review: bool = False,
        order: dict[str, Any] | None = None,
    ) -> Outcome:
        """notify_fallout=False (used by a dashboard retry) records ORDER_NOT_FOUND without alerting again.
        hold_for_review=True stops before sending even when approval is not required (used for unresolved AI
        disagreements and values the system filled from ServiceNow).
        order: the ServiceNow order when the caller already looked it up (find_order); otherwise it is looked up."""
        if parsed.route is Route.SALESFORCE_FALLOUT:
            return self._salesforce(raw, parsed, approved, approved_draft, notify_fallout)
        if order is None:
            order = self._snow.find_order(parsed.order_number)
        if order is None:
            df_connection_notice = (
                parsed.route is Route.CONNECTION_NOTICE
                and raw.sender.strip().lower() not in (ORDER_SPECIALIST_SENDER, CARE_RESPONSE_SENDER)
            )
            return self._fallout(raw, parsed.order_number, notify_fallout, df_connection_notice)
        if parsed.route is Route.CUSTOMER_DELAY:
            return self._customer_delay(parsed, order)
        if parsed.route is Route.DEMARCATION_INFO:
            return self._demarcation(parsed, order)
        return self._customer_mail(raw, parsed, order, approved, approved_draft, hold_for_review)

    # Salesforce BAN/product update, and the fallout mail when no order exists.
    def _salesforce(
        self,
        raw: RawMail,
        parsed: ParsedMail,
        approved: bool,
        approved_draft: OutboundMail | None,
        notify_fallout: bool = True,
    ) -> Outcome:
        order = self._snow.find_order(parsed.order_number)
        if order is None:
            return self._fallout(raw, parsed.order_number, notify_fallout)
        ban = parsed.fields["ban"]
        now = self._clock()
        self._patch(
            order,
            {
                "u_m_billing_account_number": ban,
                "u_m_product_id": parsed.fields["product"],
                "u_m_order_notes": f"Ensemble BAN {ban} updated on {format_for_display(now)}",
                "u_s_rcrd_proc_status": "1",
            },
        )
        return _ok()

    def _fallout(self, raw: RawMail, order_number: str, notify: bool = True, df_connection_notice: bool = False) -> Outcome:
        """No ServiceNow order: alert the internal fallout recipients at once (no customer is involved,
        so this alert does not wait for dashboard approval), then mark the mail ORDER_NOT_FOUND.
        df_connection_notice=True uses the flow's DF Case Handler Connection Notice wording."""
        failed = _failed(FailureReason.ORDER_NOT_FOUND, f"No ServiceNow record for {order_number}")
        if not notify:
            return failed
        now = self._clock()
        body = raw.body_text or extract_text(raw.body_html)
        if df_connection_notice:
            html = render(
                DF_CONNECTION_NOTICE_FALLOUT_TEMPLATE,
                {
                    "DFCN_ON_Order_Number": order_number,
                    "variables('EmailSubject')": raw.subject,
                    "variables('EmailFrom')": raw.sender,
                    "triggerOutputs()?['body/body']": body,
                    "workflow()": raw.message_id,
                },
            )
        else:
            html = render(
                FALLOUT_TEMPLATE,
                {
                    "Final_Opportunity_ID": order_number,
                    "triggerOutputs()?['body/subject']": raw.subject,
                    "triggerOutputs()?['body/body']": body,
                    "workflow()": raw.message_id,
                    "COPYRIGHTS": str(self._settings.copyright_year),
                },
            )
        outbound = OutboundMail(
            route=Route.SALESFORCE_FALLOUT.value,
            order_number=order_number,
            from_address=self._settings.from_address,
            to=self._settings.fallout_recipients,
            bcc=(),
            subject=FALLOUT_SUBJECT.format(order=order_number),
            html_body=html,
            created_at=now,
            source_message_id=raw.message_id,
        )
        try:
            self._send(outbound)
        except Exception as exc:  # noqa: BLE001 - any delivery failure is reported on the record
            return _failed(FailureReason.SEND_ERROR, f"Fallout mail not delivered: {exc}")
        return failed

    def _customer_delay(self, parsed: ParsedMail, order: dict[str, Any]) -> Outcome:
        """Delay notice: only a work note is added in ServiceNow (team decision). The order status and the
        order notes stay as they are, no customer email is sent and the SharePoint tracker is not touched."""
        now = self._clock()
        self._patch(
            order,
            {WORK_NOTES_FIELD: f"Order received Connection Notice with Customer Delay on {format_for_display(now)}"},
        )
        return _ok()

    def _demarcation(self, parsed: ParsedMail, order: dict[str, Any]) -> Outcome:
        info = parsed.fields["demarcation_info"]
        now = self._clock()
        row = self._sp.find_row(parsed.order_number)
        if row is None:
            return _failed(FailureReason.STORE_ERROR, "No SharePoint row for this order")
        self._patch(
            order,
            {
                "u_m_demarc_info": info,
                "u_s_rcrd_proc_status": "1",
                "u_m_order_notes": f"Demarcation details {info} added on {format_for_display(now)}",
            },
        )
        try:
            self._sp_update(row, {"DemarcInfo": True})
        except Exception as exc:  # noqa: BLE001
            return _failed(FailureReason.STORE_ERROR, f"SharePoint update failed: {exc}")
        return _ok()

    def _customer_mail(
        self,
        raw: RawMail,
        parsed: ParsedMail,
        order: dict[str, Any],
        approved: bool,
        approved_draft: OutboundMail | None,
        hold_for_review: bool = False,
    ) -> Outcome:
        route = parsed.route
        order_number = parsed.order_number
        now = self._clock()
        external_ccd = route is Route.CUSTOMER_COMMIT_DATE and raw.subject.strip().lower().startswith(EXTERNAL_CCD_PREFIX)
        care_response = raw.sender.strip().lower() == CARE_RESPONSE_SENDER
        subject_template = SUBJECTS[route]
        if route is Route.CONNECTION_NOTICE and ORDER_SPECIALIST_SENDER not in raw.sender.strip().lower():
            subject_template = CONNECTION_NOTICE_DF_SUBJECT

        # Revised (and other non-"[External] Customer Commit Date") commit-date mails only update ServiceNow:
        # no customer mail and no SharePoint flag. Same fields and note as the Power Automate flow's else branch.
        if route is Route.CUSTOMER_COMMIT_DATE and not external_ccd:
            ccd = self._date(parsed, "customer_commit_date")
            self._patch(order, {
                "u_s_rcrd_proc_status": "1",
                "u_m_cust_commit_date": _snow(ccd),
                "u_m_order_notes": f"Revised CCD update with Commit Date of {format_for_display(ccd)} on {format_for_display(now)}",
            })
            return _ok()

        flag, sent_on = FLAGS[route]
        # Flow: find the order's tracking row, or create it (Title = order number) when it does not exist yet.
        row = self._sp_row(order_number)
        if _is_set(row.get(flag)):
            return Outcome(MailStatus.CANCELLED)
        higher = self._superseded_by(route, row)
        if higher is not None:
            return Outcome(
                MailStatus.CANCELLED,
                FailureReason.SUPERSEDED,
                f"{EMAIL_NAMES[higher]} already sent for this order, so the {EMAIL_NAMES[route]} email is not needed",
            )

        checks = compare_with_order(route, parsed.fields, order)
        require_servicenow = route is Route.ORDER_CONFIRMATION
        if not_matching(checks, require_servicenow=require_servicenow):
            return _not_matched(checks, require_servicenow=require_servicenow)

        context = self._context(route, parsed, raw, order)
        html = render(TEMPLATE_BY_ROUTE[route], context)

        if route is Route.TECHNICAL_DISPATCH and care_response:
            to = self._settings.internal_recipients
            bcc: tuple[str, ...] = ()
        else:
            customer = str(order.get(CUSTOMER_EMAIL_FIELD) or "").strip()
            sales = str(order.get(SALES_CONTACT_FIELD) or "").strip()
            internal_bcc = (
                self._settings.order_confirmation_bcc
                if route is Route.ORDER_CONFIRMATION
                else self._settings.email_bcc
            )
            bcc = internal_bcc + ((sales,) if sales else ())
            if not customer:
                # Not sent, but keep the Brightspeed email (no To address) so the dashboard can preview it.
                preview = OutboundMail(
                    route=route.value,
                    order_number=order_number,
                    from_address=self._settings.from_address,
                    to=(),
                    bcc=bcc,
                    subject=subject_template.format(order=order_number),
                    html_body=html,
                    created_at=now,
                    source_message_id=raw.message_id,
                )
                return Outcome(MailStatus.FAILED, FailureReason.MISSING_FIELD,
                               "No customer notification email in ServiceNow", draft=preview)
            to = (customer,)

        outbound = approved_draft or OutboundMail(
            route=route.value,
            order_number=order_number,
            from_address=self._settings.from_address,
            to=to,
            bcc=bcc,
            subject=subject_template.format(order=order_number),
            html_body=html,
            created_at=now,
            source_message_id=raw.message_id,
        )
        if (self._require_approval or hold_for_review) and not approved:
            return Outcome(MailStatus.PENDING, checks=tuple(checks), draft=outbound)
        try:
            self._send(outbound)
        except Exception as exc:  # noqa: BLE001
            return _failed(FailureReason.SEND_ERROR, f"Mail not delivered: {exc}")

        # "By system": DIA sent it on its own (no reviewer approved it), or it used values the system filled in.
        by_system = not approved or bool(parsed.system_fields) or used_lumen_value(checks)
        try:
            self._patch(order, self._snow_fields(route, parsed, now, care_response, by_system))
        except Exception as exc:  # noqa: BLE001
            return _failed(FailureReason.STORE_ERROR, f"Mail sent but ServiceNow update failed: {exc}")
        try:
            self._sp_update(row, {flag: True, sent_on: now.isoformat()})
        except Exception as exc:  # noqa: BLE001
            return _failed(FailureReason.STORE_ERROR, f"Mail sent but SharePoint flag not set: {exc}")
        # Keep the email that went out, so the dashboard shows it (also when it was sent automatically).
        return Outcome(MailStatus.SENT, checks=tuple(checks), draft=outbound,
                       failure_detail=SYSTEM_SENT if by_system else None)

    def _superseded_by(self, route: Route, row: dict[str, Any]) -> Route | None:
        """The highest-level email already sent for the order that is above this route's level, or None."""
        level = self._levels.get(route)
        if level is None:
            return None
        sent = [
            other for other, other_level in self._levels.items()
            if other_level > level and _is_set(row.get(FLAGS[other][0]))
        ]
        return max(sent, key=lambda other: self._levels[other]) if sent else None

    def _context(self, route: Route, parsed: ParsedMail, raw: RawMail, order: dict[str, Any]) -> dict[str, str]:
        f = parsed.fields
        common = {
            "GET_OPPORTUNITY_ID": parsed.order_number,
            "GET_CUSTOMER_NAME": f.get("customer_name", ""),
            "COPYRIGHTS": str(self._settings.copyright_year),
        }
        if route is Route.ORDER_CONFIRMATION:
            return common | {
                "GET_CUSTOMER_NAME": system_value("customer_name", order),
                "GET_SITE_ADDRESS": site_address(order),
            }
        if route is Route.CUSTOMER_COMMIT_DATE:
            return common | {"ON_Service_Location": f.get("service_location", ""), "ON_CCD": f["customer_commit_date"]}
        if route is Route.IP_CONFIG:
            return common | {
                "OS_ON_ServiceLocation": f.get("service_location", ""),
                "OS_ON_ServiceID": f.get("service_id", ""),
                "OS_ON_IPConfig_WAN_IP": f["wan_ip"],
                "OS_ON_IPConfig_Customer_WAN_IP": f["customer_wan_ip"],
                "OS_ON_IPConfig_Customer_Gateway_IP": f["customer_gateway_ip"],
                "OS_ON_IPConfig_Customer_LAN_IP": f["customer_lan_ip"],
                "OS_ON_IPConfig_Primary_DNS": IP_CONFIG_PRIMARY_DNS,
                "OS_ON_IPConfig_Secondary_DNS": IP_CONFIG_SECONDARY_DNS,
            }
        if route is Route.FOC:
            return common | {
                "ON_FOC_Statement": f.get("foc_statement", ""),
                "OS_ON_FOC_ServiceLocation": f["service_location"],
                "OS_ON_FOC_ServiceID": f["service_id"],
                "OS_ON_FOC_DispatchByDate": f["dispatch_by_date"],
            }
        if route is Route.TECHNICAL_DISPATCH:
            return common | {"OS_ON_TD_ServiceLocation": f["service_location"]}
        if route is Route.CONNECTION_NOTICE:
            return common | {
                "CN_ServiceLocation_": f.get("service_location", ""),
                "CN_ServiceID_": f["service_id"],
                "CN_ServiceCommencementDate_": f["service_commencement_date"],
            }
        raise ValueError(f"no template context for {route}")

    def _snow_fields(self, route: Route, parsed: ParsedMail, now: datetime, care_response: bool,
                     by_system: bool) -> dict[str, str]:
        f = parsed.fields
        if route is Route.ORDER_CONFIRMATION:
            return {
                "u_m_order_confirmation_date": _snow(now),
                "u_m_order_notes": order_note(route, by_system),
                WORK_NOTES_FIELD: f"Order Confirmation notification {work_note_sent(by_system)} on {format_for_display(now)}",
                "u_s_rcrd_proc_status": "1",
            }
        if route is Route.CUSTOMER_COMMIT_DATE:
            ccd = self._date(parsed, "customer_commit_date")
            return {
                "u_m_cust_commit_date": _snow(ccd),
                "u_m_order_notes": order_note(route, by_system),
                WORK_NOTES_FIELD: (
                    f"CCD notification {work_note_sent(by_system)} with Commit Date of {format_for_display(ccd)} "
                    f"on {format_for_display(now)}"
                ),
            }
        if route is Route.IP_CONFIG:
            ips = {column: f.get(field, "") for field, _, column in IP_CONFIG_FIELDS}
            return ips | {
                "u_m_ip_version": IP_CONFIG_IP_VERSION,
                "u_m_ip_config_date": _snow(now),
                "u_m_order_notes": order_note(route, by_system),
                WORK_NOTES_FIELD: (
                    f"IP Configuration notification {work_note_sent(by_system)} on {format_for_display(now)} with "
                    f"WAN IPs {f.get('wan_ip', '')}, Customer WAN IP {f.get('customer_wan_ip', '')}, "
                    f"Customer Gateway IP {f.get('customer_gateway_ip', '')}, "
                    f"Customer LAN IPs {f.get('customer_lan_ip', '')}"
                ),
            }
        if route is Route.FOC:
            foc = self._date(parsed, "dispatch_by_date")
            return {
                "u_m_foc_date": _snow(foc),
                "u_m_order_notes": order_note(route, by_system),
                WORK_NOTES_FIELD: (
                    f"FOC notification {work_note_sent(by_system)} with FOC Date of {format_for_display(foc)}, "
                    f"sent on {format_for_display(now)}"
                ),
            }
        if route is Route.TECHNICAL_DISPATCH:
            if care_response:
                note = "Automation update for Technician Date from Customer Care Reporting notification"
                return {"u_m_tech_dispatch_date": _snow(now), "u_m_order_notes": note}
            return {
                "u_m_tech_dispatch_date": _snow(now),
                "u_m_order_notes": order_note(route, by_system),
                WORK_NOTES_FIELD: f"Technician Dispatch notification {work_note_sent(by_system)} on {format_for_display(now)}",
            }
        if route is Route.CONNECTION_NOTICE:
            commencement = self._date(parsed, "service_commencement_date")
            return {
                "u_m_completion_date": _snow(commencement),
                "u_m_order_notes": order_note(route, by_system),
                WORK_NOTES_FIELD: f"Order Completion notification {work_note_sent(by_system)} on {format_for_display(now)}",
                "u_s_rcrd_proc_status": "1",
            }
        raise ValueError(f"no ServiceNow fields for {route}")

    @staticmethod
    def _date(parsed: ParsedMail, name: str) -> datetime:
        return parse_datetime(parsed.fields[name], name)

    def _patch(self, order: dict[str, Any], fields: dict[str, str]) -> None:
        if ORDER_NOTES_FIELD in fields and WORK_NOTES_FIELD not in fields:
            fields = fields | {WORK_NOTES_FIELD: fields[ORDER_NOTES_FIELD]}
        self._snow.patch(order["sys_id"], fields)
        self._actions.servicenow.append({
            "at": self._clock(),
            "sys_id": order["sys_id"],
            "fields": dict(fields),
            "note": fields.get(ORDER_NOTES_FIELD) or fields.get(WORK_NOTES_FIELD, ""),
        })
