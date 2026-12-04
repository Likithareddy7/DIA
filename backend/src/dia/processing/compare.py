"""Compares the values in a routed mail with the ServiceNow order before DIA sends anything.

A mail passes when no compared value differs from ServiceNow. A value that is blank in ServiceNow does not
stop it: the Lumen email's value is used (and DIA writes the IP values to ServiceNow after sending).
The other way round (blank in the email, present in ServiceNow) is filled from ServiceNow: see system_fill.py.
"""

from __future__ import annotations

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
# Service location and service ID are the ServiceNow address location and address ID (same columns),
# so they are not compared and never hold the mail.

# Not in the inbound mail, so they are read from ServiceNow and printed in the outbound Brightspeed mail only.
DNS_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("primary_dns", "Primary DNS Server", "u_m_primary_dns"),
    ("secondary_dns", "Secondary DNS Server", "u_m_secondary_dns"),
)

COMPARED_FIELDS: dict[Route, tuple[tuple[str, str, str], ...]] = {
    Route.IP_CONFIG: HEADER_FIELDS + IP_CONFIG_FIELDS,
}


def compare_with_order(route: Route, fields: Mapping[str, str], order: Mapping[str, Any]) -> list[FieldCheck]:
    """Return one check per compared field. Routes without comparison return an empty list."""
    checks: list[FieldCheck] = []
    for field, label, column in COMPARED_FIELDS.get(route, ()):
        mail_value = str(fields.get(field, "")).strip()
        servicenow_value = str(order.get(column) or "").strip()
        if not servicenow_value:
            result = CheckResult.MISSING
        elif mail_value.lower() == servicenow_value.lower():
            result = CheckResult.MATCH
        else:
            result = CheckResult.MISMATCH
        checks.append(FieldCheck(field, label, column, mail_value, servicenow_value, result))
    return checks


def not_matching(checks: Sequence[FieldCheck]) -> list[FieldCheck]:
    """The checks that stop the email: values that differ. Blank in ServiceNow stops it only when the email has
    no value either."""
    return [
        check for check in checks
        if check.result is CheckResult.MISMATCH or (check.result is CheckResult.MISSING and not check.mail_value)
    ]
