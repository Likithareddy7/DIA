"""Compares the values in a routed mail with the ServiceNow order before DIA sends anything.

A mail passes when no compared value differs from ServiceNow. A value that is blank in ServiceNow does not
stop it: the Lumen email's value is used (and DIA writes the IP values to ServiceNow after sending).
The other way round (blank in the email, present in ServiceNow) is filled from ServiceNow: see system_fill.py.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from dia.domain import CheckResult, FieldCheck, Route

# (mail field, label shown in the dashboard, ServiceNow column). The ServiceNow update uses the same columns.
# The Lumen IP Config mail carries these five IP fields plus the header below. Lumen has no DNS rows.
IP_CONFIG_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("ip_version", "IP Version", "u_m_ip_version"),
    ("wan_ip", "WAN IPs", "u_m_wan_ipv4"),
    ("customer_wan_ip", "Customer WAN IP", "u_m_cust_peer_ipv4"),
    ("customer_gateway_ip", "Customer Gateway IP", "u_lumen_peer_ipv4"),
    ("customer_lan_ip", "Customer LAN IPs", "u_m_lan_ipv4"),
)

HEADER_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("customer_name", "Customer Name", "u_m_customer_name"),
    ("product", "Product", "u_m_product_id"),
)
# Service location and service ID are not compared for IP Config (its ServiceNow columns hold the IP values).
# Connection Notice compares them below.
# Not in the inbound mail, so they are read from ServiceNow and printed in the outbound Brightspeed mail only.
DNS_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("primary_dns", "Primary DNS Server", "u_m_primary_dns"),
    ("secondary_dns", "Secondary DNS Server", "u_m_secondary_dns"),
)

# The Lumen Connection Notice carries the customer name and service ID. Its service location is compared as
# one address built from the ServiceNow street, city and zip columns (the Power Automate flow's u_frm_l_* fields).
CONNECTION_NOTICE_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("customer_name", "Customer Name", "u_m_customer_name"),
    ("service_id", "Service ID", "u_frm_o_service_id"),
)
SERVICE_LOCATION_COLUMNS: tuple[str, ...] = (
    "u_frm_l_street_address",
    "u_frm_l_city",
    "u_frm_l_zip_or_postal_code",
)
SERVICE_LOCATION_LABEL = "Service Location"

COMPARED_FIELDS: dict[Route, tuple[tuple[str, str, str], ...]] = {
    Route.ORDER_CONFIRMATION: (("customer_name", "Customer Name", "u_frm_o_customer_name"),),
    Route.IP_CONFIG: HEADER_FIELDS + IP_CONFIG_FIELDS,
    Route.CONNECTION_NOTICE: CONNECTION_NOTICE_FIELDS,
}


def compare_with_order(route: Route, fields: Mapping[str, str], order: Mapping[str, Any]) -> list[FieldCheck]:
    """Return one check per compared field. Routes without comparison return an empty list."""
    checks: list[FieldCheck] = []
    for field, label, column in COMPARED_FIELDS.get(route, ()):
        mail_value = str(fields.get(field, "")).strip()
        if route is Route.ORDER_CONFIRMATION and field == "customer_name":
            servicenow_value = str(order.get(column) or "").strip()
            if not servicenow_value:
                column = "u_m_customer_name"
                servicenow_value = str(order.get(column) or "").strip()
        else:
            servicenow_value = str(order.get(column) or "").strip()
        if not servicenow_value:
            result = CheckResult.MISSING
        elif mail_value.lower() == servicenow_value.lower():
            result = CheckResult.MATCH
        else:
            result = CheckResult.MISMATCH
        checks.append(FieldCheck(field, label, column, mail_value, servicenow_value, result))
    if route in (Route.ORDER_CONFIRMATION, Route.CONNECTION_NOTICE):
        checks.append(_service_location_check(fields, order))
    return checks


def _service_location_check(fields: Mapping[str, str], order: Mapping[str, Any]) -> FieldCheck:
    mail_value = str(fields.get("service_location", "")).strip()
    state = str(order.get("u_frm_l_state_or_province") or "").strip()
    if state:
        mail_value = re.sub(rf"(?<!\w){re.escape(state)}(?!\w)", " ", mail_value, flags=re.IGNORECASE)
    servicenow_value = " ".join(
        str(order.get(column) or "").strip() for column in SERVICE_LOCATION_COLUMNS
    ).strip()
    if not servicenow_value:
        result = CheckResult.MISSING
    elif normalize_address(mail_value) == normalize_address(servicenow_value):
        result = CheckResult.MATCH
    else:
        result = CheckResult.MISMATCH
    columns = ", ".join(SERVICE_LOCATION_COLUMNS)
    return FieldCheck("service_location", SERVICE_LOCATION_LABEL, columns, mail_value, servicenow_value, result)


def normalize_address(value: str) -> str:
    """Lowercase, drop punctuation and line breaks, and drop a trailing country: the Lumen address has no state
    and ServiceNow has no country, so both compare on street, city and zip."""
    words = re.sub(r"[^a-z0-9]+", " ", value.lower()).split()
    if words[-1:] == ["usa"]:
        words = words[:-1]
    return " ".join(words)


def not_matching(checks: Sequence[FieldCheck], *, require_servicenow: bool = False) -> list[FieldCheck]:
    """The checks that stop the email: values that differ. Blank in ServiceNow stops it only when the email has
    no value either, except when the route requires the value to come from ServiceNow."""
    return [
        check for check in checks
        if check.result is CheckResult.MISMATCH
        or (check.result is CheckResult.MISSING and (not check.mail_value or require_servicenow))
    ]
