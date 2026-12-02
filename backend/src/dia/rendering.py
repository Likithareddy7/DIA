"""Renders the Power Automate HTML templates (@{outputs('KEY')} placeholders) with DIA values."""

from __future__ import annotations

import html
import re
from functools import lru_cache
from importlib import resources

from dia.domain import Route

TEMPLATE_BY_ROUTE: dict[Route, str] = {
    Route.SALESFORCE_FALLOUT: "AutomationFallout_Salesforce.html",
    Route.ORDER_CONFIRMATION: "OrderConfirmation.html",
    Route.CUSTOMER_COMMIT_DATE: "CustomerCommitDate.html",
    Route.IP_CONFIG: "IP-Config.html",
    Route.FOC: "FOC.html",
    Route.TECHNICAL_DISPATCH: "TechnicalDispatch.html",
    Route.CONNECTION_NOTICE: "ConnectionNotice.html",
}

_PLACEHOLDER = re.compile(r"@\{([^}]+)\}")
_OUTPUT_KEY = re.compile(r"^outputs\('([^']+)'\)$")
# The source templates contain UTF-8 bytes that were read as cp1252/latin-1 (mojibake).
_MOJIBAKE_FIXES = {"Â©": "©", "â€™": "'", "â€“": "-", "â€”": "-"}


@lru_cache(maxsize=None)
def _load(template_name: str) -> str:
    raw = resources.files("dia.templates").joinpath(template_name).read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("iso-8859-1")
    for bad, good in _MOJIBAKE_FIXES.items():
        text = text.replace(bad, good)
    return text


def _lookup(expression: str, context: dict[str, str]) -> str:
    match = _OUTPUT_KEY.match(expression)
    key = match.group(1) if match else expression
    if key not in context:
        raise KeyError(f"template placeholder {expression!r} has no value")
    return html.escape(context[key], quote=False)


def render(template_name: str, context: dict[str, str]) -> str:
    """Replace every placeholder. Missing keys raise KeyError, so a bad mapping never sends a mail."""
    return _PLACEHOLDER.sub(lambda m: _lookup(m.group(1), context), _load(template_name))


def template_source(template_name: str) -> str:
    """The template as stored, placeholders unfilled (for the dashboard's template viewer)."""
    return _load(template_name)


def template_names() -> list[str]:
    return sorted(TEMPLATE_BY_ROUTE.values())
