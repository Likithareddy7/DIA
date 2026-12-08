"""The columns each Lumen email is expected to carry, as Lumen writes them and in Lumen's order.

Used to detect missing columns and track label/order variations on customer-template emails
(see parse.parse_partial and Pipeline._ai_scan). Label case and column positions do not block
automation when the values pass normal field, ServiceNow, and duplicate checks. Edit EXPECTED_COLUMNS
when Lumen's standard layout changes.
"""

from __future__ import annotations

from dia.domain import Route
from dia.processing.html_extract import normalize_label

# Route -> ((field name, label exactly as Lumen writes it), ...) in Lumen's order.
# Only columns whose value goes into the Brightspeed email (or the ServiceNow lookup) are listed.
EXPECTED_COLUMNS: dict[Route, tuple[tuple[str, str], ...]] = {
    Route.ORDER_CONFIRMATION: (
        ("customer_name", "Customer Name"),
        ("order_number", "Order Number"),
        ("service_location", "Service Location"),
    ),
    Route.IP_CONFIG: (
        ("order_number", "Order number"),
        ("customer_name", "Customer name"),
        ("service_location", "Service location"),
        ("service_id", "Service ID"),
        ("wan_ip", "WAN IPv4"),
        ("customer_wan_ip", "Customer peer IPv4"),
        ("customer_gateway_ip", "Lumen (gateway) peer IPv4"),
        ("customer_lan_ip", "LAN IPv4"),
    ),
    Route.FOC: (
        ("order_number", "Order Number"),
        ("service_location", "Service Location"),
        ("service_id", "Service ID"),
        ("dispatch_by_date", "Dispatch By Date"),
    ),
    Route.TECHNICAL_DISPATCH: (
        ("order_number", "Order Number"),
        ("service_location", "Service Location"),
    ),
    # As in Lumen's real "Customer commit date set" email ("Order and billing information" / "Service information").
    Route.CUSTOMER_COMMIT_DATE: (
        ("order_number", "Order number"),
        ("customer_name", "Customer name"),
        ("service_location", "Service location"),
        ("customer_commit_date", "Customer commit date"),
    ),
    # As in Lumen's real Connection Notice email ("Order and billing information" / "Service information").
    Route.CONNECTION_NOTICE: (
        ("order_number", "Order number"),
        ("customer_name", "Customer name"),
        ("service_location", "Service location"),
        ("service_id", "Service ID"),
        ("service_commencement_date", "Service commencement date"),
    ),
}


def column_fields(route: Route) -> tuple[str, ...]:
    """Field names the route's template needs from the Lumen email, order number included."""
    return tuple(name for name, _ in EXPECTED_COLUMNS.get(route, ()))


def layout_changes(route: Route, found: list[tuple[str, str]]) -> list[str]:
    """Differences between the email's columns and the expected layout.

    `found` is [(field name, label as written in the email), ...] in the email's order, one entry per field.
    Returns readable issues such as 'Case: “Order Number” (expected “Order number”)'.
    """
    expected = dict(EXPECTED_COLUMNS.get(route, ()))
    if not expected:
        return []
    found = [(name, label) for name, label in found if name in expected]
    issues: list[str] = []
    for name, label in found:
        want = expected[name]
        if label == want:
            continue
        kind = "Case" if normalize_label(label) == normalize_label(want) else "Renamed"
        issues.append(f"{kind}: “{label}” (expected “{want}”)")

    in_email = [name for name, _ in found]
    in_expected_order = [name for name in expected if name in in_email]
    if in_email != in_expected_order:
        written = dict(found)
        issues.append(
            "Position: " + ", ".join(written[n] for n in in_email)
            + " (expected " + ", ".join(expected[n] for n in in_expected_order) + ")"
        )
    return issues
