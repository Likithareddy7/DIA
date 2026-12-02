"""Live SharePoint adapter checked against a local fake REST endpoint (no real tenant needed)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import unquote

import pytest

from dia.integrations.sharepoint import LiveSharePoint


@pytest.fixture
def fake_sharepoint(monkeypatch):
    calls: list[dict] = []
    rows = [{"Id": 7, "Title": "OPP-1", "IPConfigEmailSentOn": None}]

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, body: dict | None = None) -> None:
            payload = json.dumps(body or {}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):  # noqa: N802 - http.server naming
            calls.append({"method": "GET", "path": self.path, "auth": self.headers.get("Authorization")})
            self._reply({"value": rows})

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", 0))
            calls.append(
                {
                    "method": self.headers.get("X-HTTP-Method"),
                    "path": self.path,
                    "body": json.loads(self.rfile.read(length)),
                }
            )
            self._reply()

        def log_message(self, *args):  # keep test output quiet
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("SP_ACCESS_TOKEN", "test-token")
    yield f"http://127.0.0.1:{server.server_port}", calls
    server.shutdown()


def test_live_sharepoint_finds_row_and_merges_flag(fake_sharepoint):
    site_url, calls = fake_sharepoint
    client = LiveSharePoint(site_url, "DIA Orders AI Testing")

    row = client.find_row("OPP-1")
    client.update_row(7, {"IPConfigEmailSentOn": "2026-11-23T10:00:00"})

    assert row is not None and row["ID"] == 7
    get_call = calls[0]
    assert get_call["auth"] == "Bearer test-token"
    assert "Title eq 'OPP-1'" in unquote(get_call["path"])
    assert "DIA%20Orders%20AI%20Testing" in get_call["path"]
    assert calls[1]["method"] == "MERGE"
    assert calls[1]["path"].endswith("/items(7)")
    assert calls[1]["body"] == {"IPConfigEmailSentOn": "2026-11-23T10:00:00"}


def test_live_sharepoint_returns_none_when_no_row(fake_sharepoint, monkeypatch):
    site_url, _ = fake_sharepoint
    client = LiveSharePoint(site_url, "DIA Orders AI Testing")
    monkeypatch.setattr(client, "_request", lambda *args, **kwargs: {"value": []})
    assert client.find_row("OPP-404") is None




#added this text for pull check 
