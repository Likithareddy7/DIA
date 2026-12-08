"""Extracts the values each Power Automate branch needs from a routed mail."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field

from dia.domain import FailureReason, ParsedMail, RawMail, Route
from dia.processing.fields import FieldError, require, service_id
from dia.processing.html_extract import extract_labeled_pairs, extract_text
from dia.processing.layout import column_fields, layout_changes
from dia.processing.routing import is_customer_email

# Fields each route must have before it can act. Missing values fail the mail (MISSING_FIELD).
REQUIRED_FIELDS: dict[Route, tuple[str, ...]] = {
    Route.ORDER_CONFIRMATION: (),
    Route.CUSTOMER_COMMIT_DATE: ("customer_commit_date",),
    Route.IP_CONFIG: ("wan_ip", "customer_wan_ip", "customer_gateway_ip", "customer_lan_ip"),
    Route.FOC: ("service_id", "service_location", "dispatch_by_date"),
    Route.TECHNICAL_DISPATCH: ("service_location",),
    Route.CONNECTION_NOTICE: ("service_id", "service_commencement_date"),
    Route.CUSTOMER_DELAY: (),
    Route.DEMARCATION_INFO: (),
}

# Label (normalized, see normalize_label) -> field name used everywhere else in DIA.
TABLE_LABELS: dict[str, str] = {
    "customername": "customer_name",
    "servicelocation": "service_location",
    "addresslocation": "service_location",
    "serviceid": "service_id",
    "addressid": "service_id",
    "product": "product",
    "servicecommencementdate": "service_commencement_date",
    "customercommitdate": "customer_commit_date",
    "ipversion": "ip_version",
    "wanips": "wan_ip",
    "wanipv4": "wan_ip",
    "customerwanip": "customer_wan_ip",
    "customerpeeripv4": "customer_wan_ip",
    "customergatewayip": "customer_gateway_ip",
    "lumengatewaypeeripv4": "customer_gateway_ip",
    "customerlanips": "customer_lan_ip",
    "lanipv4": "customer_lan_ip",
    "primarydnsserver": "primary_dns",
    "secondarydnssever": "secondary_dns",
    "secondarydnsserver": "secondary_dns",
    "dispatchbydate": "dispatch_by_date",
}


# IP Config values must be IP addresses or networks (several may be separated by commas or spaces).
IP_FIELDS: tuple[str, ...] = ("wan_ip", "customer_wan_ip", "customer_gateway_ip", "customer_lan_ip")


@dataclass
class PartialParse:
    """What could be read from a mail, plus what is missing or malformed. Used for human review."""

    route: Route
    order_number: str
    fields: dict[str, str] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)  # field -> label as written in the mail
    missing: list[str] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)
    ai_fields: list[str] = field(default_factory=list)  # values found by the AI scan, not by the label rules
    layout: list[str] = field(default_factory=list)  # column label case / name / position changes (layout.py)
    ai_disagree: dict[str, str] = field(default_factory=dict)  # field -> the AI's different value
    system_fields: list[str] = field(default_factory=list)  # blank in the email, filled from ServiceNow (system_fill.py)
    customer_email: bool = True  # False for internal commit-date emails (routing.is_customer_email)


def is_valid_ip_value(value: str) -> bool:
    tokens = [token for token in value.replace(",", " ").split() if token]
    if not tokens:
        return False
    try:
        for token in tokens:
            ipaddress.ip_interface(token)
    except ValueError:
        return False
    return True


def check_fields(route: Route, order_number: str, fields: dict[str, str],
                 customer_email: bool = True) -> tuple[list[str], list[str]]:
    """Return (missing, invalid) field names for a route, using the same rules as parse().

    Every column the route's template needs from the Lumen email counts, not only the required ones,
    so an email without e.g. Service location is held for a reviewer instead of sent with a blank.
    Internal commit-date emails (customer_email=False) send nothing, so only their required fields count.
    """
    values = {"order_number": order_number, **fields}
    columns = column_fields(route) if customer_email else ()
    wanted = dict.fromkeys(("order_number", *REQUIRED_FIELDS.get(route, ()), *columns))
    missing = [name for name in wanted if not values.get(name)]
    invalid = []
    if route is Route.IP_CONFIG:
        invalid = [name for name in IP_FIELDS if fields.get(name) and not is_valid_ip_value(fields[name])]
    return missing, invalid


def parse_partial(mail: RawMail, route: Route) -> PartialParse:
    """Read every known label from the mail's tables without failing on missing values."""
    labeled = extract_labeled_pairs(mail.body_html)
    fields: dict[str, str] = {}
    sources: dict[str, str] = {}
    for key, (label, value) in labeled.items():
        name = TABLE_LABELS.get(key)
        if name and name not in fields:
            fields[name] = value
            sources[name] = label
    if "service_id" in fields:
        fields["service_id"] = service_id(fields["service_id"])
    order_number = ""
    if "ordernumber" in labeled:
        sources["order_number"], order_number = labeled["ordernumber"]
    if route is Route.DEMARCATION_INFO:
        fields["demarcation_info"] = extract_text(mail.body_html or mail.body_text)[:1000]
    if route is Route.FOC:
        fields["foc_statement"] = _foc_statement(extract_text(mail.body_html or mail.body_text))
    customer_email = is_customer_email(route, mail.subject)
    missing, invalid = check_fields(route, order_number, fields, customer_email)
    # Columns in the email's order (first label per field), for the case / position check.
    found: dict[str, str] = {}
    for key, (label, _) in labeled.items():
        name = "order_number" if key == "ordernumber" else TABLE_LABELS.get(key)
        if name:
            found.setdefault(name, label)
    layout = layout_changes(route, list(found.items())) if customer_email else []
    return PartialParse(route, order_number, fields, sources, missing, invalid, layout=layout,
                        customer_email=customer_email)


def _salesforce_fields(mail: RawMail) -> tuple[str, dict[str, str]]:
    """Salesforce mails are plain text: line 2 is the Opportunity ID, 4 the BAN and 6 the product."""
    source = mail.body_text or extract_text(mail.body_html)
    lines = [line.strip() for line in source.splitlines() if line.strip()]
    if len(lines) < 6:
        raise FieldError(FailureReason.MISSING_FIELD, "Salesforce body needs Opportunity ID, BAN and Product")
    return lines[1], {"ban": lines[3], "product": lines[5]}


def _foc_statement(text: str) -> str:
    """The sentence that mentions Firm Order Commitment, used as the FOC body line."""
    for sentence in text.replace("\n", " ").split("."):
        if "firm order commitment" in sentence.lower():
            return sentence.strip() + "."
    return ""


def parse(mail: RawMail, route: Route) -> ParsedMail:
    """Extract the order number and route-specific fields, or raise FieldError."""
    if route is Route.SALESFORCE_FALLOUT:
        order_number, fields = _salesforce_fields(mail)
        require({"order_number": order_number, **fields}, "order_number", "ban", "product")
        return ParsedMail(route, order_number, fields)

    return to_parsed(parse_partial(mail, route))


def check_value(name: str, value: str) -> str | None:
    """Format check for one value (used on AI answers): an error text, or None when it is fine."""
    if name in IP_FIELDS and not is_valid_ip_value(value):
        return "not an IP address or network"
    return None


def to_parsed(partial: PartialParse) -> ParsedMail:
    """The parsed mail, or a FieldError naming what is still missing or malformed."""
    if partial.missing:
        raise FieldError(FailureReason.MISSING_FIELD, f"missing {', '.join(partial.missing)}", tuple(partial.missing))
    if partial.invalid:
        raise FieldError(
            FailureReason.INVALID_FORMAT,
            f"not a valid IP address or network: {', '.join(partial.invalid)}",
            tuple(partial.invalid),
        )
    return ParsedMail(partial.route, partial.order_number, partial.fields, tuple(partial.system_fields))
