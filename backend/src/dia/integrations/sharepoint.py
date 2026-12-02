"""SharePoint list access for the DIA tracking flags (sent-on dates and DemarcInfo).

Mock mode uses a JSON-backed store. Live mode uses the SharePoint REST API of the site, with the same
protocol. The access token comes from the SP_ACCESS_TOKEN environment variable, never from the config file.
"""

from __future__ import annotations

import json
import os
from typing import Any, Protocol
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from dia.integrations.json_store import JsonStore

TOKEN_ENV_VAR = "SP_ACCESS_TOKEN"

# Columns of the DIA tracking list that the dashboard shows. Each *SentOn column is set with its flag.
TRACKED_COLUMNS: tuple[str, ...] = (
    "Title",
    "OrderConfirmationEmail",
    "OCEmailSentOn",
    "CCDEmail",
    "CCDEmailSentOn",
    "IPConfigEmail",
    "IPConfigEmailSentOn",
    "FOCEmail",
    "FOCEmailSentOn",
    "TechnicianDispatchEmail",
    "TDEmailSentOn",
    "ConnNoticeEmail",
    "ConnNoticeEmailSentOn",
    "DemarcInfo",
    "DemarcInfoAddedOn",
)


class SharePointClient(Protocol):
    def list_rows(self) -> list[dict[str, Any]]:
        """Return the list rows used by the dashboard."""
        ...

    def find_row(self, order_number: str) -> dict[str, Any] | None:
        """Return the newest row whose Title equals the order number, or None."""
        ...

    def create_row(self, order_number: str) -> dict[str, Any]:
        """Add a tracking row for the order (Title = order number, flags unset) and return it with its ID."""
        ...

    def update_row(self, row_id: int, fields: dict[str, Any]) -> None:
        ...


class MockSharePoint:
    def __init__(self, store: JsonStore) -> None:
        self._store = store

    def find_row(self, order_number: str) -> dict[str, Any] | None:
        matches = [row for row in self._store.collection("sharepoint") if row.get("Title") == order_number]
        if not matches:
            return None
        return dict(max(matches, key=lambda row: row["ID"]))

    def create_row(self, order_number: str) -> dict[str, Any]:
        rows = self._store.collection("sharepoint")
        row = {"ID": max((int(r["ID"]) for r in rows), default=0) + 1, "Title": order_number}
        row |= {column: None for column in TRACKED_COLUMNS if column != "Title"}
        rows.append(row)
        self._store.save()
        return dict(row)

    def list_rows(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self._store.collection("sharepoint")]

    def update_row(self, row_id: int, fields: dict[str, Any]) -> None:
        for row in self._store.collection("sharepoint"):
            if row.get("ID") == row_id:
                row.update(fields)
                self._store.save()
                return
        raise LookupError(f"no SharePoint row with ID {row_id}")


class LiveSharePoint:
    """SharePoint REST client for one list. Needs SP_ACCESS_TOKEN (bearer token) in the environment."""

    def __init__(self, site_url: str, list_title: str, timeout: int = 30) -> None:
        token = os.environ.get(TOKEN_ENV_VAR)
        if not token:
            raise RuntimeError(f"Set {TOKEN_ENV_VAR} to use the live SharePoint adapter")
        self._items_url = f"{site_url.rstrip('/')}/_api/web/lists/getbytitle('{quote(list_title)}')/items"
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json;odata=nometadata",
        }
        self._timeout = timeout

    def find_row(self, order_number: str) -> dict[str, Any] | None:
        escaped = order_number.replace("'", "''")
        params = {"$filter": f"Title eq '{escaped}'", "$orderby": "Id desc", "$top": "1"}
        url = f"{self._items_url}?{urlencode(params, quote_via=quote)}"
        rows = self._request("GET", url).get("value", [])
        if not rows:
            return None
        row = rows[0]
        # Same shape as the mock store: the row id is exposed as "ID".
        return {**row, "ID": row["Id"]}

    def create_row(self, order_number: str) -> dict[str, Any]:
        created = self._request("POST", self._items_url, {"Title": order_number})
        return {**created, "ID": created["Id"]}

    def list_rows(self) -> list[dict[str, Any]]:
        selected = ",".join(("Id", *TRACKED_COLUMNS))
        params = {"$select": selected, "$top": "1000"}
        url = f"{self._items_url}?{urlencode(params, quote_via=quote)}"
        rows = self._request("GET", url).get("value", [])
        return [{**row, "ID": row.get("Id")} for row in rows]

    def update_row(self, row_id: int, fields: dict[str, Any]) -> None:
        # SharePoint REST uses MERGE to change only the given columns.
        self._request(
            "POST",
            f"{self._items_url}({row_id})",
            fields,
            extra_headers={"X-HTTP-Method": "MERGE", "IF-MATCH": "*"},
        )

    def _request(
        self,
        method: str,
        url: str,
        body: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        headers = {**self._headers, **(extra_headers or {})}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json;odata=nometadata"
        request = Request(url, data=data, headers=headers, method=method)
        with urlopen(request, timeout=self._timeout) as response:  # noqa: S310 - configured SharePoint host
            payload = response.read().decode()
        return json.loads(payload) if payload else {}

