"""Fills values that are blank in the Lumen email from the ServiceNow order (done by the system, not the AI or a person).

Example: the Service location row is empty. The DIA order form has the site address, so DIA takes it from
there, the same way the Power Automate flow builds GET_SITE_ADDRESS. The mail then waits for a reviewer
to approve it (SYSTEM_FILLED); the reviewer does not type the value.

Every template value that has a ServiceNow column is filled this way, the IP values included. When
ServiceNow does not have the value either (or has no column for it, e.g. dates), the mail still waits
for a fix. The other way round (blank in ServiceNow, present in the email) the email's value is used:
see compare.py.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from dia.processing.compare import HEADER_FIELDS, IP_CONFIG_FIELDS
from dia.processing.fields import service_id

# Field -> ServiceNow columns. One column: the first non-blank candidate is used. Address: the parts are joined.
ADDRESS_COLUMNS: tuple[str, ...] = (
    "u_frm_l_street_address",
    "u_frm_l_city",
    "u_frm_l_state_or_province",
    "u_frm_l_zip_or_postal_code",
)
SYSTEM_SOURCES: dict[str, tuple[str, ...]] = {
    "customer_name": ("u_frm_o_customer_name", "u_m_customer_name"),
    "service_id": ("u_ln_serviceid",),
    # The columns DIA compares (and writes after sending): product, IP version and the IP Config values.
    **{field: (column,) for field, _, column in HEADER_FIELDS + IP_CONFIG_FIELDS if field != "customer_name"},
}
SYSTEM_FILLABLE: frozenset[str] = frozenset({"service_location", *SYSTEM_SOURCES})
SYSTEM_SOURCE_LABEL = "ServiceNow order (filled by system)"


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def site_address(order: Mapping[str, Any]) -> str:
    """'street, city, state zip' from the order form, or '' when the street is blank."""
    street, city, state, zip_code = (_text(order.get(column)) for column in ADDRESS_COLUMNS)
    if not street:
        return ""
    region = " ".join(part for part in (state, zip_code) if part)
    return ", ".join(part for part in (street, city, region) if part)


def system_value(name: str, order: Mapping[str, Any]) -> str:
    """The ServiceNow value for a template field, or '' when the order form has none."""
    if name == "service_location":
        return site_address(order)
    for column in SYSTEM_SOURCES.get(name, ()):
        value = _text(order.get(column))
        if value:
            return service_id(value) if name == "service_id" else value
    return ""


def fill_from_order(fields: dict[str, str], sources: dict[str, str], missing: list[str],
                    order: Mapping[str, Any]) -> list[str]:
    """Fill the missing, system-fillable fields from the order in place. Returns the names it filled."""
    filled = []
    for name in missing:
        if name not in SYSTEM_FILLABLE:
            continue
        value = system_value(name, order)
        if value:
            fields[name] = value
            sources[name] = SYSTEM_SOURCE_LABEL
            filled.append(name)
    return filled
