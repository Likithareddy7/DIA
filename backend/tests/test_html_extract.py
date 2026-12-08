"""Reading label/value rows from Lumen emails, including real Outlook layouts with nested tables."""

from __future__ import annotations

from datetime import datetime

from dia.domain import RawMail, Route
from dia.processing.html_extract import extract_pairs
from dia.processing.parse import parse_partial


def _row(label: str, value: str) -> str:
    # Outlook writes each cell as <p><b><span>label</span></b><span><o:p></o:p></span></p>.
    return (
        f'<tr><td width="40%"><p class="MsoNormal"><b><span>{label}\n</span></b><span><o:p></o:p></span></p></td>'
        f'<td width="40%"><p class="MsoNormal"><span>{value}<o:p></o:p></span></p></td></tr>'
    )


# Shaped like Lumen's real Connection Notice: the data tables sit inside cells of outer layout tables.
LUMEN_CONNECTION_NOTICE = (
    '<table class="MsoNormalTable" id="emailHeader"><tbody><tr><td><h2>Connection Notice</h2>'
    "<p>Good news, your Lumen Service has been installed and is ready for use.</p>"
    '<div align="center"><table name="Order and billing information"><tbody>'
    '<tr><td colspan="2"><p><b>Order and billing information</b></p></td></tr>'
    + _row("Order number", "OPP-0402")
    + _row("Billing account name", "Northwind Retail Group")
    + _row("Customer name", "Northwind Retail Group")
    + "</tbody></table></div>"
    '<div align="center"><table name="Service information"><tbody>'
    + _row("Product", "Dedicated Internet Access")
    + _row("Service location", "2 Harbor Blvd<br>TAMPA 33602 USA")
    + _row("Service ID", "70000402")
    + _row("Service commencement date", "05-Dec-2026")
    + "</tbody></table></div>"
    "<p>Thank You, Your Lumen Team</p></td></tr></tbody></table>"
)


def test_rows_of_tables_nested_in_a_layout_cell_are_read():
    pairs = extract_pairs(LUMEN_CONNECTION_NOTICE)
    assert pairs["ordernumber"] == "OPP-0402"
    assert pairs["customername"] == "Northwind Retail Group"
    assert pairs["servicelocation"] == "2 Harbor Blvd TAMPA 33602 USA"
    assert pairs["servicecommencementdate"] == "05-Dec-2026"
    # The outer layout row (it holds the nested tables) is not read as a label/value pair.
    assert "connectionnotice" not in pairs


def test_real_lumen_connection_notice_layout_parses_without_layout_notes():
    mail = RawMail(
        message_id="cn-1",
        subject="[External] Connection Notice | Northwind Retail Group | OPP-0402",
        sender="orderspecialist@lutest.com",
        recipients=("dia-inbox@dia.local",),
        received_at=datetime(2026, 12, 7, 9, 0),
        body_text="",
        body_html=LUMEN_CONNECTION_NOTICE,
    )
    partial = parse_partial(mail, Route.CONNECTION_NOTICE)
    assert partial.order_number == "OPP-0402"
    assert partial.missing == []
    assert partial.fields["service_id"] == "70000402"
    assert partial.layout == []  # labels and order match Lumen's real Connection Notice
