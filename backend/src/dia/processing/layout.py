"""The columns each Lumen email is expected to carry, as Lumen writes them and in Lumen's order.

Used for three checks on every customer-template email (see parse.parse_partial and Pipeline._ai_scan):
1. Missing column: a column the Brightspeed template needs is not in the email -> held for review.
2. Label change: a column is there, but its label differs in case ("Order Number" for "Order number")
   or is a known alternative ("Address ID" for "Service ID") -> held for review.
3. Position change: the columns are there, but in a different order -> held for review.

The values are still read wherever they are; these checks only make sure a person looks at the email
before anything is sent. Edit EXPECTED_COLUMNS when Lumen's standard layout changes.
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
    Route.CONNECTION_NOTICE: (
        ("customer_name", "Customer Name"),
        ("order_number", "Order Number"),
        ("service_location", "Service Location"),
        ("service_id", "Service ID"),
        ("service_commencement_date", "Service Commencement Date"),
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
