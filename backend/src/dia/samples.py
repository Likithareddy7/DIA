"""Sample inbound mails for the POC: 7 families (6 HTML templates + Salesforce fallout) x 4 variants.

Variants 1-3 have a ServiceNow order and a SharePoint row, so they should be SENT. Connection Notice follows the
four Lumen templates: variant 2 (missing service location) is held for review as PENDING, and variant 4 has a
no ServiceNow order for its Order Number (BRSPD13682), so it fails with ORDER_NOT_FOUND. Other families' variant 4 uses an
Opportunity ID that does not exist in ServiceNow, so it fails with ORDER_NOT_FOUND.
Expected totals: 20 SENT, 7 FAILED, 1 PENDING.
"""

from __future__ import annotations

import html as html_lib
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from typing import Any

from dia.config import Settings
from dia.delivery import send_smtp
from dia.integrations.json_store import JsonStore
from dia.processing.compare import DNS_FIELDS, HEADER_FIELDS, IP_CONFIG_FIELDS

SALESFORCE = "no-reply@brightspeed.com"
ORDER_SPECIALIST = "orderspecialist@lutest.com"
LUMEN_CONNECTION_SENDER = "orderspecialist@lutest.com"

CUSTOMERS = {1: "Acme Health Systems", 2: "Northwind Retail Group", 3: "Contoso Logistics", 4: "Unknown Customer LLC"}
LOCATIONS = {
    1: "100 Main St, Dallas, TX 75201",
    2: "2 Harbor Blvd, Tampa, FL 33602",
    3: "55 Lake Rd, Denver, CO 80202",
    4: "9 Missing Ave, Nowhere, NV 89001",
}
CN_CUSTOMER = "CONNECT HOLDING LLC"
# Order 13679 (variant 1) uses Contoso Logistics; the other Connection Notice samples keep CN_CUSTOMER.
CN_CUSTOMERS = {1: "Contoso Logistics", 2: CN_CUSTOMER, 3: CN_CUSTOMER, 4: CN_CUSTOMER}
# Comma-separated as "street, city, zip country" (Lumen has no state; the comparison ignores it).
CN_LOCATION = "3136 M L KING RD, Floor 1 Room TELCO, ALICEVILLE 35442 USA"
CN_SERVICE_ID = "41413259"
# Variant -> (expected status, expected reason). Variant 4 is the fallout case: its order is not seeded in ServiceNow.
CN_EXPECTED: dict[int, tuple[str, str | None]] = {
    1: ("SENT", None),
    2: ("PENDING", "SYSTEM_FILLED"),
    3: ("SENT", None),
    4: ("FAILED", "ORDER_NOT_FOUND"),
}
CN_COMMENCEMENT = {1: "12-Oct-2026", 2: "12-Oct-2026", 3: "20-Nov-2026", 4: "12-Oct-2026"}

FAMILIES = (
    "salesforce_fallout",
    "order_confirmation",
    "customer_commit_date",
    "ip_config",
    "foc",
    "technical_dispatch",
    "connection_notice",
)


@dataclass(frozen=True)
class SampleMail:
    number: int
    family: str
    variant: int
    sender: str
    subject: str
    order: str
    customer: str
    location: str
    service_id: str
    text: str
    html: str
    expected_status: str
    expected_reason: str | None

    @property
    def seeded(self) -> bool:
        return self.variant != 4

    @property
    def file_name(self) -> str:
        return f"{self.number:02d}_{self.family}_v{self.variant}.eml"


def _order(family_index: int, variant: int) -> str:
    return f"OPP-{family_index:02d}0{variant}"


def _ip_values(variant: int) -> dict[str, str]:
    """IP Config values keyed by mail field name; the same values seed the ServiceNow order."""
    return {
        "wan_ip": f"198.51.100.{variant}/30",
        "customer_wan_ip": f"198.51.100.{variant + 4}",
        "customer_gateway_ip": f"198.51.100.{variant + 5}",
        "customer_lan_ip": f"192.168.{variant}.0/24",
        "ip_version": "IPV4",
        "primary_dns": "207.177.3.27",
        "secondary_dns": "207.177.2.27",
    }


def _connection_values(customer: str) -> dict[str, str]:
    """ServiceNow values for a Connection Notice order; they match the Lumen mail."""
    return {
        "u_m_customer_name": customer,
        "u_frm_l_street_address": "3136 M L KING RD, Floor 1 Room TELCO",
        "u_frm_l_city": "ALICEVILLE",
        "u_frm_l_state_or_province": "",
        "u_frm_l_zip_or_postal_code": "35442",
        "u_frm_o_service_id": CN_SERVICE_ID,
    }


def _table(rows: list[tuple[str, str]], intro: str = "") -> str:
    body = "".join(
        f"<tr><td>{html_lib.escape(label)}</td><td>{html_lib.escape(value)}</td></tr>" for label, value in rows
    )
    intro_html = f"<p>{html_lib.escape(intro)}</p>" if intro else ""
    return f"<html><body>{intro_html}<table>{body}</table></body></html>"


def _build(family_index: int, family: str, variant: int) -> SampleMail:
    connection = family == "connection_notice"
    order = f"BRSPD{13678 + variant}" if connection else _order(family_index, variant)
    customer = CN_CUSTOMERS[variant] if connection else CUSTOMERS[variant]
    location = CN_LOCATION if connection else LOCATIONS[variant]
    service_id = CN_SERVICE_ID if connection else f"BSPD/SVC-{family_index:02d}0{variant}"
    number = (family_index - 1) * 4 + variant
    if connection:
        expected_status, expected_reason = CN_EXPECTED[variant]
    else:
        expected_status, expected_reason = ("FAILED", "ORDER_NOT_FOUND") if variant == 4 else ("SENT", None)
    common = dict(
        number=number,
        family=family,
        variant=variant,
        order=order,
        customer=customer,
        location=location,
        service_id=service_id,
        expected_status=expected_status,
        expected_reason=expected_reason,
    )

    if family == "salesforce_fallout":
        text = "\n".join(
            [
                "Salesforce opportunity update",
                order,
                "Billing Account Number",
                f"BAN-{family_index:02d}{variant}-7788",
                "Product",
                "Dedicated Internet Access",
            ]
        )
        return SampleMail(sender=SALESFORCE, subject="Salesforce Opportunity Update", text=text, html="", **common)

    if family == "order_confirmation":
        html = _table(
            [("Customer Name", customer), ("Order Number", order), ("Service Location", location)]
        )
        return SampleMail(
            sender=ORDER_SPECIALIST,
            subject=f"Order Confirmation - Brightspeed Order {order}",
            text="",
            html=html,
            **common,
        )

    if family == "customer_commit_date":
        html = _table(
            [
                ("Customer Name", customer),
                ("Order Number", order),
                ("Service Location", location),
                ("Customer Commit Date", f"12/{10 + variant:02d}/2026 09:00:00"),
            ]
        )
        return SampleMail(
            sender=ORDER_SPECIALIST,
            subject=f"[External] Customer Commit Date - Brightspeed Order {order}",
            text="",
            html=html,
            **common,
        )

    if family == "ip_config":
        ips = _ip_values(variant)
        # Lumen layout: no DNS rows, which is why DNS is read from ServiceNow for the outbound mail.
        html = _table(
            [
                ("Order number", order),
                ("Customer name", customer),
                ("Service location", location),
                ("Product", "Dedicated Internet Access"),
                ("Service ID", service_id),
                ("IP Version", ips["ip_version"]),
                ("WAN IPv4", ips["wan_ip"]),
                ("Customer peer IPv4", ips["customer_wan_ip"]),
                ("Lumen (gateway) peer IPv4", ips["customer_gateway_ip"]),
                ("LAN IPv4", ips["customer_lan_ip"]),
            ]
        )
        return SampleMail(
            sender=ORDER_SPECIALIST,
            subject=f"IP Config - Brightspeed Order {order}",
            text="",
            html=html,
            **common,
        )

    if family == "foc":
        html = _table(
            [
                ("Order Number", order),
                ("Service Location", location),
                ("Service ID", service_id),
                ("Dispatch By Date", f"12/{15 + variant:02d}/2026 17:00:00"),
            ],
            intro=(
                "Firm Order Commitment (FOC) has been reached for this order. "
                "The dispatch date is listed below."
            ),
        )
        return SampleMail(
            sender=ORDER_SPECIALIST,
            subject=f"Technician Dispatch - Brightspeed Order {order}",
            text="",
            html=html,
            **common,
        )

    if family == "technical_dispatch":
        html = _table([("Order Number", order), ("Service Location", location)])
        return SampleMail(
            sender=ORDER_SPECIALIST,
            subject=f"Technician Dispatch - Brightspeed Order {order}",
            text="",
            html=html,
            **common,
        )

    if family == "connection_notice":
        pon = order.removeprefix("BRSPD")
        subject = {
            1: f"Brightspeed Order {pon} - Connection Notice and Activation",
            2: f"[External] Connection Notice | {customer} | {order}",
            3: f"[External] Connection Notice | {customer} | {order} | {pon}",
            4: f"Brightspeed Order {pon} - Connection Notice and Activation",
        }[variant]
        rows = [
            ("Order number", order),
            ("Customer name", customer),
            ("Service location", location),
            ("Service ID", service_id),
            ("Service commencement date", CN_COMMENCEMENT[variant]),
        ]
        if variant == 2:
            # The "Missing ServiceLocation" template has no service location row, so the mail is held.
            rows = [row for row in rows if row[0] != "Service location"]
        return SampleMail(
            sender=LUMEN_CONNECTION_SENDER,
            subject=subject,
            text="",
            html=_table(rows),
            **common,
        )

    raise ValueError(f"unknown family {family}")


def build_catalog() -> list[SampleMail]:
    return [
        _build(index, family, variant)
        for index, family in enumerate(FAMILIES, start=1)
        for variant in range(1, 5)
    ]


def build_lumen_order_confirmation_sample(number: int = 5) -> SampleMail:
    """Build the attached Lumen Order Confirmation example for MailDev and focused tests."""
    order = "13679"
    customer = "CONNECT HOLDING LLC"
    location = "M L KING RD, Floor 1 Room TELCO ALICEVILLE 35442 USA"
    html = _table(
        [
            ("Order number", order),
            ("Customer name", customer),
            ("Customer number", "3-ZR8RESTBVJRJWP"),
            ("Customer PON", order),
            ("Billing account name", customer),
            ("Billing account number", "0205323433585"),
            ("Service location", location),
            ("Product", "Dedicated Internet Access"),
            ("Service ID", "41413259"),
            ("Service order number", "BRSPD13679/41413259"),
        ]
    )
    return SampleMail(
        number=number,
        family="order_confirmation",
        variant=1,
        sender=ORDER_SPECIALIST,
        subject="[External] Order Confirmation | CONNECT HOLDING LLC | BRSPD13679",
        order=order,
        customer=customer,
        location=location,
        service_id="41413259",
        text="",
        html=html,
        expected_status="SENT",
        expected_reason=None,
    )


def _address_columns(location: str) -> dict[str, str]:
    """'100 Main St, Dallas, TX 75201' -> the order form's street, city, state and zip columns."""
    street, city, region = (part.strip() for part in location.split(",", 2))
    state, _, zip_code = region.partition(" ")
    return {
        "u_frm_l_street_address": street,
        "u_frm_l_city": city,
        "u_frm_l_state_or_province": state,
        "u_frm_l_zip_or_postal_code": zip_code,
    }


def seed_mock_store(store: JsonStore, catalog: list[SampleMail]) -> None:
    """Create the ServiceNow orders and SharePoint rows that variants 1-3 depend on."""
    servicenow: list[dict[str, Any]] = []
    sharepoint: list[dict[str, Any]] = []
    flags = {
        "OrderConfirmationEmail": False,
        "CCDEmail": False,
        "IPConfigEmail": False,
        "FOCEmail": False,
        "TechnicianDispatchEmail": False,
        "ConnNoticeEmail": False,
        "DemarcInfo": False,
    }
    for sample in catalog:
        if not sample.seeded:
            continue
        order_record = {
            "sys_id": f"SYS-{sample.order}",
            "u_opportunityid": sample.order,
            "u_contactemail": (
                "customer@acmetest.com"
                if sample.family == "order_confirmation" and sample.order == "13679"
                else f"customer.{sample.order.lower()}@example.com"
            ),
            "u_brspsalescontactemail": (
                "salesrep@brightspeedtest.com"
                if sample.family == "order_confirmation" and sample.order == "13679"
                else "sales.contact@example.com"
            ),
            "u_m_order_notes": "",
            # Order-form site address and service ID: DIA fills a blank Service location / Service ID from these.
            **(
                {
                    "u_frm_l_street_address": "M L KING RD, Floor 1 Room TELCO",
                    "u_frm_l_city": "ALICEVILLE",
                    "u_frm_l_state_or_province": "",
                    "u_frm_l_zip_or_postal_code": "35442",
                }
                if sample.family == "order_confirmation" and sample.order == "13679"
                else _address_columns(sample.location)
            ),
            "u_ln_serviceid": sample.service_id.removeprefix("BSPD/"),
            "u_frm_o_customer_name": sample.customer,
        }
        if sample.family == "ip_config":
            # Pre-populated so IP Config mails match ServiceNow; a changed value fails the comparison.
            ips = _ip_values(sample.variant)
            header_values = {
                "customer_name": sample.customer,
                "service_location": sample.location,
                "product": "Dedicated Internet Access",
                "service_id": sample.service_id.removeprefix("BSPD/"),
            }
            order_record |= {column: header_values[field] for field, _, column in HEADER_FIELDS}
            order_record |= {column: ips[field] for field, _, column in IP_CONFIG_FIELDS}
            order_record |= {column: ips[field] for field, _, column in DNS_FIELDS}
        if sample.family == "connection_notice":
            order_record |= _connection_values(sample.customer)
        servicenow.append(order_record)
        sharepoint.append({"ID": len(sharepoint) + 1, "Title": sample.order, **flags})
    store.replace_all({"servicenow": servicenow, "sharepoint": sharepoint})


def build_message(sample: SampleMail, to: str) -> EmailMessage:
    message = EmailMessage()
    message["From"] = sample.sender
    message["To"] = to
    message["Subject"] = sample.subject
    message["Date"] = format_datetime(datetime.now(timezone.utc))
    if sample.html:
        message.set_content(sample.text or "This sample mail is HTML.")
        message.add_alternative(sample.html, subtype="html")
    else:
        message.set_content(sample.text)
    return message


def write_eml_files(directory: Path, catalog: list[SampleMail], to: str) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for sample in catalog:
        path = directory / sample.file_name
        path.write_bytes(build_message(sample, to).as_bytes())
        paths.append(path)
    return paths


def write_html_files(directory: Path, catalog: list[SampleMail]) -> list[Path]:
    """Write HTML samples that `send-html` can deliver; sender and subject go in meta tags it reads."""
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for sample in catalog:
        if not sample.html:
            continue
        head = (
            f'<meta name="dia-sender" content="{html_lib.escape(sample.sender, quote=True)}">'
            f'<meta name="dia-subject" content="{html_lib.escape(sample.subject, quote=True)}">'
        )
        document = sample.html.replace("<html><body>", f"<html><head>{head}</head><body>", 1)
        path = directory / f"{sample.number:02d}_{sample.family}_v{sample.variant}.html"
        path.write_text(document, encoding="utf-8")
        paths.append(path)
    return paths


def send_samples(settings: Settings, catalog: list[SampleMail]) -> int:
    """Send every sample to the DIA mailbox on MailDev through SMTP. Returns the number sent."""
    to = settings.maildev.dia_folder_address
    for sample in catalog:
        send_smtp(settings.maildev, build_message(sample, to), (to,))
    return len(catalog)
