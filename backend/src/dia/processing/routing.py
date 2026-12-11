"""Power Automate routing: the gate and the sender switch, applied to a raw mail.

The rules follow the exported flow (definition.json): first the gate decides whether a mail
enters the flow at all, then the switch on sender picks the branch (route).
"""

from __future__ import annotations

from dia.domain import RawMail, Route

ORDER_SPECIALIST = "orderspecialist@lutest.com"
CARE_RESPONSE_ROUTING = "careresponserouting@lumen.com"
SALESFORCE_SENDER = "no-reply@brightspeed.com"
LUMEN_DOMAIN = "lumen.com"

GATE_SUBJECT_KEYWORDS = (
    "technician dispatch",
    "customer commit date",
    "confirmation",
    "ip config",
    "bps",
    "lumen connection notice",
)


EXTERNAL_CCD_PREFIX = "[external] customer commit date"


def is_customer_email(route: Route, subject: str) -> bool:
    """False for internal / revised commit-date emails: they only update ServiceNow, so the customer
    template's columns, the layout check and the AI scan do not apply to them."""
    if route is not Route.CUSTOMER_COMMIT_DATE:
        return True
    return subject.strip().lower().startswith(EXTERNAL_CCD_PREFIX)


def _passes_gate(subject: str, sender: str) -> bool:
    from_order_or_crr = ORDER_SPECIALIST in sender or CARE_RESPONSE_ROUTING in sender
    if from_order_or_crr and (
        any(keyword in subject for keyword in GATE_SUBJECT_KEYWORDS)
        or subject.startswith("[external] revised customer commit date")
        or subject.startswith("revised customer commit date")
    ):
        return True
    if "connection notice" in subject:  # flow: default branch takes any other sender
        return True
    if subject.startswith("[external] demarcation info") and LUMEN_DOMAIN in sender:
        return True
    if SALESFORCE_SENDER in sender:
        return True
    return ORDER_SPECIALIST in sender and "customer delay" in subject


def _route_order_specialist(subject: str, body: str) -> Route | None:
    if "customer delay" in subject:
        return Route.CUSTOMER_DELAY
    # Flow rule: a body that quotes an "Order ID" is not an order-number mail, so it is not routed.
    if "order id" in body or "order number" not in body:
        return None
    if "confirmation" in subject:
        return Route.ORDER_CONFIRMATION
    if "customer commit date" in subject:
        return Route.CUSTOMER_COMMIT_DATE
    if "ip config" in subject:
        return Route.IP_CONFIG
    if "technician dispatch" in subject:
        return Route.FOC if "firm order commitment" in body else Route.TECHNICAL_DISPATCH
    if "connection notice" in subject:
        return Route.CONNECTION_NOTICE
    return None


def _route_care_response(subject: str, body: str) -> Route | None:
    if subject.startswith("connection notice"):
        return Route.CONNECTION_NOTICE
    if "order number" in body:
        return Route.TECHNICAL_DISPATCH
    return None


def _route_default(subject: str) -> Route | None:
    if "connection notice" in subject:
        return Route.CONNECTION_NOTICE
    if "demarcation info" in subject:
        return Route.DEMARCATION_INFO
    return None


def classify(mail: RawMail) -> Route | None:
    """Return the Power Automate branch for the mail, or None if the flow would not act on it."""
    subject = mail.subject.strip().lower()
    sender = mail.sender.strip().lower()
    body = (mail.body_html or mail.body_text).lower()

    if not _passes_gate(subject, sender):
        return None
    if SALESFORCE_SENDER in sender:
        return Route.SALESFORCE_FALLOUT
    if ORDER_SPECIALIST in sender:
        return _route_order_specialist(subject, body)
    if CARE_RESPONSE_ROUTING in sender:
        return _route_care_response(subject, body)
    return _route_default(subject)
