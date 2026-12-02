from __future__ import annotations

from urllib.parse import unquote

from dia.integrations.sharepoint import LiveSharePoint


def test_live_sharepoint_lists_dashboard_rows(monkeypatch):
    monkeypatch.setenv("SP_ACCESS_TOKEN", "test-token")
    client = LiveSharePoint("https://sharepoint.example/site", "DIA Orders")
    calls = []

    def request(method, url, body=None, extra_headers=None):
        calls.append((method, url))
        return {"value": [{"Id": 7, "Title": "OPP-1", "IPConfigEmailSentOn": None}]}

    monkeypatch.setattr(client, "_request", request)

    rows = client.list_rows()

    assert rows == [{"Id": 7, "Title": "OPP-1", "IPConfigEmailSentOn": None, "ID": 7}]
    assert calls[0][0] == "GET"
    assert "$select=Id,Title,OrderConfirmationEmail" in unquote(calls[0][1])
    assert "$top=1000" in unquote(calls[0][1])
