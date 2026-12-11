"""Demo rounds: keep Run now bringing in Lumen emails after the first batch.

When the mail queue is empty, Run now queues a new round: one Lumen email for each enabled customer template,
each with a new order number. Outcomes rotate from round to round, so every round shows a mix:

    sent           the order is created in ServiceNow with matching values, so DIA sends the email
    system_filled  the email has no service location; DIA fills it from the new ServiceNow order (approve only)
    fallout        no ServiceNow order, so the fallout alert goes out

Each round also ends with a second copy of one email it sent, which DIA skips as already sent.

All names, addresses and numbers are invented demo values. The layouts come from demo_templates/.
Turned on by app.demo_rounds in config/dia_config.yaml.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from dia.domain import Route
from dia.integrations.servicenow import OPPORTUNITY_FIELD, ServiceNowClient

TEMPLATE_DIR = Path(__file__).parent / "demo_templates"
SENDER = "orderspecialist@lutest.com"

ROUND_ROUTES: tuple[Route, ...] = (
    Route.IP_CONFIG,
    Route.CONNECTION_NOTICE,
    Route.CUSTOMER_COMMIT_DATE,
    Route.ORDER_CONFIRMATION,
)
SCENARIOS = ("sent", "system_filled", "fallout")
FIRST_ORDER = 1001

CUSTOMERS = (
    "Fourth Coffee", "Alpine Ski House", "Wingtip Toys", "Coho Winery", "Lucerne Publishing", "Trey Research",
    "Wide World Importers", "Humongous Insurance", "Blue Yonder Airlines", "Relecloud", "VanArsdel Ltd",
    "Southridge Video", "First Up Consultants", "Bellows College", "Tailwind Traders", "Graphic Design Institute",
)
# (street, city, state, zip)
ADDRESSES = (
    ("18 Willow Ln", "Omaha", "NE", "68102"), ("402 Market St", "Tulsa", "OK", "74103"),
    ("9 Granite Way", "Boise", "ID", "83702"), ("77 Harbor Rd", "Mobile", "AL", "36602"),
    ("250 Elm St", "Madison", "WI", "53703"), ("63 Ridge Ave", "Reno", "NV", "89501"),
    ("15 Canal St", "Albany", "NY", "12207"), ("830 Pine Ct", "Fresno", "CA", "93721"),
    ("41 Orchard Dr", "Spokane", "WA", "99201"), ("5 Mill Pond Rd", "Lansing", "MI", "48933"),
    ("120 Bay View Ave", "Norfolk", "VA", "23510"),
)

TEMPLATE_FILES: dict[Route, tuple[str, str]] = {  # (with service location, without it)
    Route.IP_CONFIG: ("ip_config.html", "ip_config_no_location.html"),
    Route.CONNECTION_NOTICE: ("connection_notice.html", "connection_notice_no_location.html"),
    Route.CUSTOMER_COMMIT_DATE: ("commit_date.html", "commit_date_no_location.html"),
}
FILE_SLUGS = {
    Route.IP_CONFIG: "ip-config",
    Route.CONNECTION_NOTICE: "connection-notice",
    Route.CUSTOMER_COMMIT_DATE: "commit-date",
    Route.ORDER_CONFIRMATION: "order-confirmation",
}


def queue_has_mail(folder: Path) -> bool:
    return folder.is_dir() and any(p.is_file() and p.suffix.lower() == ".html" for p in folder.iterdir())


def queue_demo_round(
    folder: Path, state_path: Path, servicenow: ServiceNowClient, routes: frozenset[Route] | None
) -> list[Path]:
    """Write one new Lumen email per enabled template, plus one duplicate, into the (empty) queue folder."""
    if queue_has_mail(folder):
        return []
    folder.mkdir(parents=True, exist_ok=True)
    state = _load_state(state_path)
    round_no, number = state["round"], state["next_order"]
    written: list[Path] = []
    duplicate: tuple[Route, dict[str, str]] | None = None
    for index, route in enumerate(r for r in ROUND_ROUTES if routes is None or r in routes):
        scenario = SCENARIOS[(round_no + index) % len(SCENARIOS)]
        while servicenow.find_order(f"OPP-{number}") is not None:  # never reuse an existing order number
            number += 1
        values = _values(number)
        number += 1
        if scenario != "fallout":
            servicenow.create_order(_order_fields(values))
        subject, body = _email(route, values, with_location=scenario != "system_filled")
        path = folder / f"r{round_no + 1:03d}-{index + 1}-{FILE_SLUGS[route]}-{values['order']}.html"
        path.write_text(_page(subject, body) if route is Route.ORDER_CONFIRMATION else body, encoding="utf-8")
        written.append(path)
        if scenario == "sent" and duplicate is None:
            duplicate = (route, values)
    if duplicate is not None:
        # Lumen sending the same email twice: queued last, so DIA has sent the first copy and skips this one.
        route, values = duplicate
        subject, body = _email(route, values, with_location=True)
        path = folder / f"r{round_no + 1:03d}-9-duplicate-{FILE_SLUGS[route]}-{values['order']}.html"
        path.write_text(_page(subject, body) if route is Route.ORDER_CONFIRMATION else body, encoding="utf-8")
        written.append(path)
    _save_state(state_path, {"round": round_no + 1, "next_order": number})
    return written


def _values(number: int) -> dict[str, str]:
    street, city, state, zip_code = ADDRESSES[number % len(ADDRESSES)]
    return {
        "number": str(number),
        "order": f"OPP-{number}",
        "customer": CUSTOMERS[number % len(CUSTOMERS)],
        "street": street,
        "city": city,
        "state": state,
        "zip": zip_code,
        "service_id": f"7100{number}",
        "ban": f"91000{number}",
        "custno": f"3-DEMO{number}",
        "pon": f"PON-{number}",
    }


def _order_fields(v: dict[str, str]) -> dict[str, str]:
    """The ServiceNow order the email is checked against: same customer and address, dummy contacts."""
    return {
        OPPORTUNITY_FIELD: v["order"],
        "u_m_customer_name": v["customer"],
        "u_frm_l_street_address": v["street"],
        "u_frm_l_city": v["city"],
        "u_frm_l_zip_or_postal_code": v["zip"],
        "u_m_service_location": f"{v['street']}, {v['city']}, {v['state']} {v['zip']}",
        "u_contactemail": f"customer.{v['order'].lower()}@example.com",
        "u_brspdsalescontactemail": "sales.contact@example.com",
    }


def _email(route: Route, v: dict[str, str], with_location: bool) -> tuple[str, str]:
    """(subject, html). Order Confirmation returns only the body; the others are complete pages with metadata."""
    if route is Route.ORDER_CONFIRMATION:
        rows = [("Customer Name", v["customer"]), ("Order Number", v["order"])]
        if with_location:
            rows.append(("Service Location", f"{v['street']} {v['city'].upper()} {v['zip']} USA"))
        rows += [("Customer Number", v["custno"]), ("Customer PON", v["pon"]), ("Product", "Dedicated Internet Access"),
                 ("Service ID", v["service_id"])]
        table = "".join(f"<tr><td>{html.escape(a)}</td><td>{html.escape(b)}</td></tr>" for a, b in rows)
        body = f"<p>Your Lumen order has been confirmed.</p><table>{table}</table>"
        return f"[External] Order Confirmation | {v['customer']} | {v['order']}", body
    name = TEMPLATE_FILES[route][0 if with_location else 1]
    page = (TEMPLATE_DIR / name).read_text(encoding="utf-8")
    replacements = {
        "@@ORDER@@": v["order"],
        "@@CUSTOMER@@": html.escape(v["customer"]),
        "@@STREET@@": html.escape(v["street"]),
        "@@CITY_ZIP@@": f"{v['city'].upper()} {v['zip']} USA",
        "@@LOCATION_LINE@@": f"{v['street']}, {v['city']}, {v['state']} {v['zip']}",
        "@@SERVICE_ID@@": v["service_id"],
        "@@SERVICE_ID_IP@@": f"BSPD/SVC-{v['number']}",
        "@@BAN@@": v["ban"],
        "@@CUSTNO@@": v["custno"],
        "@@PON@@": v["pon"],
    }
    for token, value in replacements.items():
        page = page.replace(token, value)
    return "", page


def _page(subject: str, body: str) -> str:
    return (
        f'<!DOCTYPE html><html><head><meta name="dia-sender" content="{SENDER}">'
        f'<meta name="dia-subject" content="{html.escape(subject)}"></head><body>{body}</body></html>\n'
    )


def _load_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {"round": int(data.get("round", 0)), "next_order": int(data.get("next_order", FIRST_ORDER))}
    except (OSError, ValueError):
        return {"round": 0, "next_order": FIRST_ORDER}


def _save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def reset_demo(settings: Any) -> list[str]:
    """Start a demo from nothing: empty dashboard, empty MailDev inbox, no queued emails, no "already sent" flags.

    A copy of every database table (JSON), the mock store and any queued emails goes to data/backups/before-reset-<time> first.
    ServiceNow orders are left alone: every round uses new order numbers, so old orders do not get in the way.
    Returns what was done, one line per step.
    """
    import shutil
    from datetime import datetime
    from urllib.request import Request, urlopen

    from dia.integrations.json_store import JsonStore
    from dia.storage import MailRepository

    done: list[str] = []
    backup = settings.mock_store_path.parent / "backups" / f"before-reset-{datetime.now():%Y%m%d-%H%M%S}"
    backup.mkdir(parents=True, exist_ok=True)
    repository = MailRepository(settings.database_url)
    (backup / "database.json").write_text(json.dumps(repository.export_tables(), indent=1), encoding="utf-8")
    if settings.mock_store_path.exists():
        shutil.copy2(settings.mock_store_path, backup / settings.mock_store_path.name)
    done.append(f"Backup: {backup} (every database table in database.json)")

    repository.reset()
    done.append("Database cleared (emails, history, sent emails, runs, email audit trail)")

    if settings.integrations.sharepoint_mode == "mock":
        store = JsonStore(settings.mock_store_path)
        for row in store.collection("sharepoint"):
            for key in list(row):
                if key.endswith("Email") or key == "DemarcInfo":
                    row[key] = False
                elif key.endswith("SentOn"):
                    del row[key]
        store.save()
        done.append("SharePoint (mock) \"already sent\" flags cleared")
    else:
        done.append("SharePoint is live: its flags were not changed")

    queued = [p for p in settings.html_mail_dir.glob("*.html") if p.is_file()] if settings.html_mail_dir.is_dir() else []
    if queued:
        (backup / "mail_queue").mkdir(exist_ok=True)
        for path in queued:
            shutil.move(str(path), backup / "mail_queue" / path.name)
    done.append(f"Mail queue emptied ({len(queued)} queued email(s) moved to the backup)")

    try:
        request = Request(settings.maildev.api_url.rstrip("/") + "/api/email/all", method="DELETE")
        with urlopen(request, timeout=10):  # noqa: S310 - local MailDev
            pass
        done.append("MailDev inbox emptied")
    except OSError as exc:
        done.append(f"MailDev inbox not emptied (is MailDev running?): {exc}")
    return done
