"""ServiceNow order-form table access: find an order by Opportunity ID and PATCH it.

Live mode uses the ServiceNow Table API (the same endpoint the Power Automate flow calls).
Credentials come from environment variables (DIA_SNOW_USER, DIA_SNOW_PASSWORD), never from the config file.
"""

from __future__ import annotations

import base64
import json
import os
from typing import Any, Protocol
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from dia.integrations.json_store import JsonStore

OPPORTUNITY_FIELD = "u_opportunityid"


class ServiceNowAuthError(RuntimeError):
    """ServiceNow rejected the credentials (HTTP 401/403). Every mail would fail the same way, so the run stops."""


class ServiceNowClient(Protocol):
    def find_order(self, opportunity_id: str) -> dict[str, Any] | None:
        """Return the order-form record for the Opportunity ID, or None (flow: SPL0001)."""
        ...

    def patch(self, sys_id: str, fields: dict[str, str]) -> None:
        ...

    def create_order(self, fields: dict[str, str]) -> dict[str, Any]:
        """Insert an order-form record (used only by the demo rounds) and return it with its sys_id."""
        ...


class MockServiceNow:
    def __init__(self, store: JsonStore) -> None:
        self._store = store

    def find_order(self, opportunity_id: str) -> dict[str, Any] | None:
        for record in self._store.collection("servicenow"):
            if record.get(OPPORTUNITY_FIELD) == opportunity_id:
                return dict(record)
        return None

    def patch(self, sys_id: str, fields: dict[str, str]) -> None:
        for record in self._store.collection("servicenow"):
            if record.get("sys_id") == sys_id:
                record.update(fields)
                self._store.save()
                return
        raise LookupError(f"no ServiceNow record with sys_id {sys_id}")

    def create_order(self, fields: dict[str, str]) -> dict[str, Any]:
        record = {"sys_id": f"SYS-{fields[OPPORTUNITY_FIELD]}", **fields}
        self._store.collection("servicenow").append(record)
        self._store.save()
        return dict(record)


class LiveServiceNow:
    """REST client for the ServiceNow Table API. Needs DIA_SNOW_USER and DIA_SNOW_PASSWORD in the environment."""

    def __init__(self, table_url: str, timeout: int = 30) -> None:
        user = os.environ.get("DIA_SNOW_USER")
        password = os.environ.get("DIA_SNOW_PASSWORD")
        if not user or not password:
            raise RuntimeError("Set DIA_SNOW_USER and DIA_SNOW_PASSWORD to use the live ServiceNow adapter")
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        self._url = table_url.rstrip("/")
        self._headers = {
            "Authorization": f"Basic {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        self._timeout = timeout

    def _call(self, method: str, url: str, body: dict[str, Any] | None = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        request = Request(url, data=data, headers=self._headers, method=method)
        try:
            with urlopen(request, timeout=self._timeout) as response:  # noqa: S310 - configured HTTPS host
                return json.loads(response.read().decode() or "{}")
        except HTTPError as exc:
            if exc.code in (401, 403):
                raise ServiceNowAuthError(
                    f"ServiceNow returned HTTP {exc.code}. Check DIA_SNOW_USER and DIA_SNOW_PASSWORD in .env "
                    "and that the user can use the REST Table API."
                ) from None
            raise

    def find_order(self, opportunity_id: str) -> dict[str, Any] | None:
        query = quote(f"{OPPORTUNITY_FIELD}={opportunity_id}")
        result = self._call("GET", f"{self._url}?sysparm_query={query}").get("result", [])
        # An unknown column in sysparm_query is ignored by ServiceNow, so the first row of the table can come back.
        return next((row for row in result if row.get(OPPORTUNITY_FIELD) == opportunity_id), None)

    def patch(self, sys_id: str, fields: dict[str, str]) -> None:
        self._call("PATCH", f"{self._url}/{sys_id}", fields)

    def create_order(self, fields: dict[str, str]) -> dict[str, Any]:
        return self._call("POST", self._url, fields).get("result", {})
