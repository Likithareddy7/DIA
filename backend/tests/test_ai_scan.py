"""AI scan: renamed labels, answers that are not in the email, model errors, reviewer edits, and the
HTTP calls made to Ollama and OpenAI-compatible servers. No real model is needed: a fake client
answers in the tests, and httpx.MockTransport stands in for the model servers."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from dia.api import create_app
from dia.config import AiSettings, load_settings
from dia.delivery import OutboxDelivery, RecordingDelivery
from dia.domain import FailureReason, MailStatus, RawMail, Route
from dia.integrations.json_store import JsonStore
from dia.integrations.servicenow import MockServiceNow
from dia.integrations.sharepoint import MockSharePoint
from dia.pipeline import Pipeline
from dia.processing.ai_extract import AiFieldFinder, GeminiClient, OllamaClient, OpenAICompatibleClient, build_finder
from dia.samples import build_catalog, seed_mock_store
from dia.storage import MailRepository
from dia.workflow import Workflow

NEW_LABEL = "Customer LAN range"


class FakeLlm:
    """Answers with a fixed JSON document and records each prompt."""

    name = "fake-model"

    def __init__(self, answer: dict | Exception) -> None:
        self.answer = answer
        self.prompts: list[str] = []

    def complete_json(self, system: str, user: str, schema: dict) -> str:
        self.prompts.append(user)
        if isinstance(self.answer, Exception):
            raise self.answer
        return json.dumps(self.answer)

    def healthy(self) -> bool:
        return True


class StubSource:
    def __init__(self, mails):
        self._mails = mails

    def fetch(self):
        yield from self._mails


@pytest.fixture
def settings(tmp_path):
    base = load_settings()
    return replace(
        base,
        database_path=tmp_path / "dia.db",
        mock_store_path=tmp_path / "mock.json",
        outbox_dir=tmp_path / "outbox",
        integrations=replace(base.integrations, servicenow_mode="mock", sharepoint_mode="mock"),
        ai=AiSettings(),
    )


@pytest.fixture
def store(settings):
    json_store = JsonStore(settings.mock_store_path)
    seed_mock_store(json_store, build_catalog())
    return json_store


@pytest.fixture
def repository(settings):
    return MailRepository(settings.database_path)


def _ip_sample():
    return next(s for s in build_catalog() if s.family == "ip_config" and s.variant == 1)


def _renamed_lan_mail() -> tuple[RawMail, str]:
    """The IP Config sample with 'LAN IPv4' renamed, so the label rules cannot find the LAN value."""
    sample = _ip_sample()
    lan = re.search(r"<td>LAN IPv4</td><td>([^<]*)</td>", sample.html).group(1)
    html = sample.html.replace("<td>LAN IPv4</td>", f"<td>{NEW_LABEL}</td>")
    raw = RawMail("renamed", sample.subject, sample.sender, datetime(2026, 11, 23, 9, 0), ("dia-inbox@dia.local",),
                  body_text=sample.text, body_html=html)
    return raw, lan


def _blank_lan_in_servicenow(store) -> None:
    """Point 7: a value blank in the email is filled from ServiceNow when ServiceNow has it. These tests are about
    a LAN value that is nowhere, so blank it in ServiceNow too."""
    order = _ip_sample().order
    for row in store.collection("servicenow"):
        if row["u_opportunityid"] == order:
            row["u_m_lan_ipv4"] = ""
    store.save()


def _run(settings, store, repository, raw, llm, require_approval=False):
    workflow = Workflow(
        settings,
        servicenow=MockServiceNow(store),
        sharepoint=MockSharePoint(store),
        delivery=RecordingDelivery(OutboxDelivery(settings.outbox_dir), repository),
        require_approval=require_approval,
    )
    finder = AiFieldFinder(llm) if llm is not None else None
    Pipeline(StubSource([raw]), workflow, repository, ai=finder).run()
    return repository.get_mail(raw.message_id)


def _answer(**fields) -> dict:
    return {"fields": {name: {"value": value, "label": label} for name, (value, label) in fields.items()}}


def test_renamed_label_is_found_by_ai_and_automatically_sent_after_validation(settings, store, repository):
    raw, lan = _renamed_lan_mail()
    llm = FakeLlm(_answer(customer_lan_ip=(lan, NEW_LABEL)))
    record = _run(settings, store, repository, raw, llm, require_approval=False)

    assert record.status is MailStatus.SENT and record.failure_reason is None
    assert list(settings.outbox_dir.glob("*.json"))
    payload, _ = repository.get_review(raw.message_id)
    assert payload["parsed"]["ai_fields"] == ["customer_lan_ip"]
    assert payload["parsed"]["sources"]["customer_lan_ip"] == NEW_LABEL
    assert lan in payload["draft"]["html_body"]  # the email that went out, shown on the dashboard
    sent = repository.list_sent_emails(raw.message_id)
    assert len(sent) == 1 and lan in repository.get_sent_email(sent[0]["id"])["html"]
    assert "customer_lan_ip" in llm.prompts[0] and NEW_LABEL in llm.prompts[0]
    ai_auto_sent = next(e for e in repository.list_events(raw.message_id) if e["kind"] == "AI_AUTO_SENT")
    assert "successful AI validation" in ai_auto_sent["detail"]
    assert "ServiceNow values matched" in ai_auto_sent["detail"]

    client = TestClient(create_app(settings))
    detail = client.get(f"/api/mails/{raw.message_id}").json()
    assert detail["status"] == "SENT" and detail["can_approve"] is False


def _normal_mail(message_id: str = "normal") -> RawMail:
    sample = _ip_sample()
    return RawMail(message_id, sample.subject, sample.sender, datetime(2026, 11, 23, 9, 0), ("dia-inbox@dia.local",),
                   body_text=sample.text, body_html=sample.html)


def _cells(sample) -> dict[str, str]:
    return dict(re.findall(r"<tr><td>(.*?)</td><td>(.*?)</td></tr>", sample.html))


@pytest.mark.parametrize("variation", ["case", "position"])
def test_ai_verified_case_or_position_variation_is_automatically_sent(settings, store, repository, variation):
    sample = _ip_sample()
    cells = _cells(sample)
    if variation == "case":
        html = sample.html.replace("<td>Order number</td>", "<td>Order Number</td>")
        answer = _answer(order_number=(cells["Order number"], "Order Number"))
    else:
        rows = re.findall(r"<tr>.*?</tr>", sample.html, re.S)
        html = re.sub(r"(?:<tr>.*?</tr>)+", lambda _: "".join(reversed(rows)), sample.html, count=1, flags=re.S)
        answer = _answer(customer_lan_ip=(cells["LAN IPv4"], "LAN IPv4"))
    raw = RawMail("layout-" + variation, sample.subject, sample.sender, datetime(2026, 11, 23, 9, 0),
                  ("dia-inbox@dia.local",), body_text=sample.text, body_html=html)

    record = _run(settings, store, repository, raw, FakeLlm(answer))

    assert record.status is MailStatus.SENT and record.failure_reason is None
    payload, _ = repository.get_review(raw.message_id)
    assert payload["parsed"]["layout"]
    assert any(e["kind"] == "AI_AUTO_SENT" for e in repository.list_events(raw.message_id))


def test_ai_scans_every_template_column_even_when_the_rules_find_everything(settings, store, repository):
    sample = _ip_sample()
    cells = _cells(sample)
    llm = FakeLlm(_answer(order_number=(cells["Order number"], "Order number"),
                          service_location=(cells["Service location"], "Service location")))
    record = _run(settings, store, repository, _normal_mail(), llm)

    assert record.status is MailStatus.SENT, "an AI that agrees with the rules does not hold the mail"
    prompt = llm.prompts[0]
    for name in ("order_number", "customer_name", "service_location", "service_id", "wan_ip", "customer_lan_ip"):
        assert f"- {name}:" in prompt


def test_ai_reading_a_different_value_holds_the_mail_and_keeps_the_rules_value(settings, store, repository):
    sample = _ip_sample()
    cells = _cells(sample)
    # The AI picks the WAN block as the LAN block: it is in the email and a valid network, but not what the rules read.
    llm = FakeLlm(_answer(customer_lan_ip=(cells["WAN IPv4"], "WAN IPv4")))
    record = _run(settings, store, repository, _normal_mail("disagree"), llm)

    assert record.status is MailStatus.PENDING and record.failure_reason is FailureReason.AI_MISMATCH
    assert record.failure_detail == "AI read a different value for: customer_lan_ip"
    payload, _ = repository.get_review("disagree")
    assert payload["parsed"]["fields"]["customer_lan_ip"] == cells["LAN IPv4"]
    assert payload["parsed"]["ai_disagree"] == {"customer_lan_ip": cells["WAN IPv4"]}
    assert not list(settings.outbox_dir.glob("*.json"))


def test_model_error_on_a_normal_mail_falls_back_to_the_rules(settings, store, repository):
    record = _run(settings, store, repository, _normal_mail("ai-down"), FakeLlm(httpx.ConnectError("refused")))
    assert record.status is MailStatus.SENT
    scans = [e for e in repository.list_events("ai-down") if e["kind"] == "AI_SCAN"]
    assert len(scans) == 1 and "not reachable" in scans[0]["detail"]


def test_value_that_is_not_in_the_email_is_thrown_away(settings, store, repository):
    raw, _ = _renamed_lan_mail()
    _blank_lan_in_servicenow(store)
    llm = FakeLlm(_answer(customer_lan_ip=("10.99.0.0/24", NEW_LABEL)))
    record = _run(settings, store, repository, raw, llm)

    assert record.status is MailStatus.PENDING and record.failure_reason is FailureReason.MISSING_FIELD
    payload, _ = repository.get_review(raw.message_id)
    assert payload["parsed"]["ai_fields"] == []
    assert payload["parsed"]["ai"]["rejected"] == {"customer_lan_ip": "value not found in the email"}


def test_value_in_the_wrong_format_is_thrown_away(settings, store, repository):
    sample = _ip_sample()
    html = re.sub(r"<td>LAN IPv4</td><td>[^<]*</td>", f"<td>{NEW_LABEL}</td><td>To be advised</td>", sample.html)
    raw = RawMail("tba", sample.subject, sample.sender, datetime(2026, 11, 23, 9, 0), ("dia-inbox@dia.local",),
                  body_text=sample.text, body_html=html)
    _blank_lan_in_servicenow(store)
    record = _run(settings, store, repository, raw, FakeLlm(_answer(customer_lan_ip=("To be advised", NEW_LABEL))))
    assert record.failure_reason is FailureReason.MISSING_FIELD
    payload, _ = repository.get_review(raw.message_id)
    assert payload["parsed"]["ai"]["rejected"] == {"customer_lan_ip": "not an IP address or network"}


def test_invented_label_is_dropped_but_the_value_is_kept(settings, store, repository):
    raw, lan = _renamed_lan_mail()
    record = _run(settings, store, repository, raw, FakeLlm(_answer(customer_lan_ip=(lan, "LAN subnet"))))
    assert record.status is MailStatus.SENT and record.failure_reason is None
    payload, _ = repository.get_review(raw.message_id)
    assert payload["parsed"]["sources"]["customer_lan_ip"] == "(label not given)"
    assert any(e["kind"] == "AI_AUTO_SENT" for e in repository.list_events(raw.message_id))


def test_model_error_leaves_the_mail_for_a_reviewer(settings, store, repository):
    raw, _ = _renamed_lan_mail()
    _blank_lan_in_servicenow(store)
    record = _run(settings, store, repository, raw, FakeLlm(httpx.ConnectError("refused")))
    assert record.status is MailStatus.PENDING and record.failure_reason is FailureReason.MISSING_FIELD
    payload, _ = repository.get_review(raw.message_id)
    assert payload["parsed"]["ai"]["error"] == "model server not reachable"
    events = repository.list_events(raw.message_id)
    assert events[0]["kind"] == "AI_SCAN" and "not reachable" in events[0]["detail"]


def test_ai_is_not_used_for_routes_that_update_servicenow_directly(settings, store, repository):
    # An internal commit-date email (no "[External]") only updates ServiceNow, so the AI does not scan it.
    sample = next(s for s in build_catalog() if s.family == "customer_commit_date")
    html = re.sub(r"<td>Customer Commit Date</td>", "<td>Committed on</td>", sample.html, flags=re.I)
    internal_subject = re.sub(r"^\[External\]\s*", "", sample.subject)
    raw = RawMail("ccd", internal_subject, sample.sender, datetime(2026, 11, 23, 9, 0), ("dia-inbox@dia.local",),
                  body_text=sample.text, body_html=html)
    llm = FakeLlm(_answer())
    record = _run(settings, store, repository, raw, llm)
    assert record.failure_reason is FailureReason.MISSING_FIELD  # the value really is missing
    assert record.failure_detail == "missing customer_commit_date"  # template columns are not asked for
    assert llm.prompts == []


def test_external_commit_date_email_is_scanned_like_the_other_customer_templates(settings, store, repository):
    sample = next(s for s in build_catalog() if s.family == "customer_commit_date")
    assert sample.subject.startswith("[External] Customer Commit Date")
    raw = RawMail("ccd-ext", sample.subject, sample.sender, datetime(2026, 11, 23, 9, 0), ("dia-inbox@dia.local",),
                  body_text=sample.text, body_html=sample.html)
    llm = FakeLlm(_answer())
    _run(settings, store, repository, raw, llm)
    assert len(llm.prompts) == 1
    assert "customer_commit_date" in llm.prompts[0] and "service_location" in llm.prompts[0]


def test_explicit_approval_requirement_still_holds_a_valid_ai_value(settings, store, repository):
    raw, lan = _renamed_lan_mail()
    _run(settings, store, repository, raw, FakeLlm(_answer(customer_lan_ip=(lan, NEW_LABEL))), require_approval=True)
    client = TestClient(create_app(settings))

    detail = client.get(f"/api/mails/{raw.message_id}").json()
    assert detail["status"] == "PENDING" and detail["failure_reason"] is None and detail["can_approve"] is True
    assert client.post(f"/api/mails/{raw.message_id}/approve").status_code == 200
    assert client.post(f"/api/mails/{raw.message_id}/send").json()["status"] == "SENT"


def test_ollama_request_and_health_check():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:3b"}]})
        seen.update(path=request.url.path, body=json.loads(request.content))
        content = json.dumps(_answer(order_number=("OPP-1", "Order No")))
        return httpx.Response(200, json={"message": {"role": "assistant", "content": content}})

    client = OllamaClient("http://ollama.test", "qwen2.5:3b", 5, transport=httpx.MockTransport(handler))
    assert client.healthy() is True
    raw = RawMail("m", "IP Config", "x@lumen.com", datetime(2026, 11, 23), ("a",), body_html="<table><tr><td>Order No</td><td>OPP-1</td></tr></table>")
    result = AiFieldFinder(client).find(raw, ["order_number"], lambda n, v: None)

    assert result.findings["order_number"].value == "OPP-1" and result.findings["order_number"].label == "Order No"
    body = seen["body"]
    assert seen["path"] == "/api/chat"
    assert body["model"] == "qwen2.5:3b" and body["stream"] is False and body["options"]["temperature"] == 0
    assert body["format"]["properties"]["fields"]["required"] == ["order_number"]
    assert "Order No: OPP-1" in body["messages"][1]["content"]


def test_ollama_health_is_false_when_the_model_is_not_pulled():
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json={"models": [{"name": "llama3.2:3b"}]}))
    assert OllamaClient("http://ollama.test", "qwen2.5:3b", 5, transport=transport).healthy() is False


def test_openai_compatible_request(monkeypatch):
    monkeypatch.setenv("DIA_AI_API_KEY", "secret-key")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(path=request.url.path, auth=request.headers.get("authorization"), body=json.loads(request.content))
        content = json.dumps(_answer(service_id=("BSPD/123", "Circuit")))
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    client = OpenAICompatibleClient("http://llm.test/v1", "gpt-x", 5, transport=httpx.MockTransport(handler))
    raw = RawMail("m", "FOC", "x@lumen.com", datetime(2026, 11, 23), ("a",), body_html="<table><tr><td>Circuit</td><td>BSPD/123</td></tr></table>")
    result = AiFieldFinder(client).find(raw, ["service_id"], lambda n, v: None)

    assert seen["path"] == "/v1/chat/completions" and seen["auth"] == "Bearer secret-key"
    assert seen["body"]["response_format"] == {"type": "json_object"}
    assert result.findings["service_id"].value == "123"  # BSPD/ prefix removed, like the label rules do


def _gemini_handler(seen):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(url=str(request.url), key=request.headers.get("x-goog-api-key"), body=json.loads(request.content))
        content = json.dumps(_answer(customer_lan_ip=("198.51.100.0/29", "Customer LAN range")))
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": content}]}, "finishReason": "STOP"}]})
    return handler


LAN_MAIL = RawMail("m", "IP Config", "x@lumen.com", datetime(2026, 11, 23), ("a",),
                   body_html="<table><tr><td>Customer LAN range</td><td>198.51.100.0/29</td></tr></table>")


def test_gemini_vertex_express_key_uses_aiplatform_endpoint_with_key_in_header():
    seen = {}
    client = GeminiClient("AQ.test-key", "gemini-2.5-flash", 5, transport=httpx.MockTransport(_gemini_handler(seen)))
    result = AiFieldFinder(client).find(LAN_MAIL, ["customer_lan_ip"], lambda n, v: None)

    assert result.findings["customer_lan_ip"].value == "198.51.100.0/29"
    assert seen["url"] == "https://aiplatform.googleapis.com/v1/publishers/google/models/gemini-2.5-flash:generateContent"
    assert seen["key"] == "AQ.test-key" and "key=" not in seen["url"]
    body = seen["body"]
    assert body["generationConfig"] == {"temperature": 0, "responseMimeType": "application/json"}
    assert "Customer LAN range: 198.51.100.0/29" in body["contents"][0]["parts"][0]["text"]


def test_gemini_ai_studio_key_uses_generativelanguage_endpoint():
    seen = {}
    client = GeminiClient("AIzaTest", "gemini-2.5-flash", 5, transport=httpx.MockTransport(_gemini_handler(seen)))
    AiFieldFinder(client).find(LAN_MAIL, ["customer_lan_ip"], lambda n, v: None)
    assert seen["url"] == "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"


def test_gemini_error_message_is_shown_without_the_key():
    def handler(request):
        return httpx.Response(400, json={"error": {"code": 400, "message": "API key not valid. Please pass a valid API key."}})

    client = GeminiClient("AQ.secret-value", "gemini-2.5-flash", 5, transport=httpx.MockTransport(handler))
    result = AiFieldFinder(client).find(LAN_MAIL, ["customer_lan_ip"], lambda n, v: None)
    assert result.error == "HTTP 400 from the model server: API key not valid. Please pass a valid API key."
    assert "secret-value" not in result.summary(lambda n: n)


def test_gemini_without_a_key_fails_clearly(monkeypatch, settings):
    for name in ("GEMINI_API_KEY", "DIA_AI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    finder = build_finder(replace(settings, ai=AiSettings(enabled=True, provider="gemini", model="gemini-2.5-flash", base_url="")))
    assert finder.healthy() is False
    result = finder.find(LAN_MAIL, ["customer_lan_ip"], lambda n, v: None)
    assert "GEMINI_API_KEY" in result.error


def test_claude_schema_is_closed_and_uses_plain_strings():
    from dia.processing.ai_extract import _schema, _strict_schema

    strict = _strict_schema(_schema(["customer_lan_ip"]))
    assert strict["additionalProperties"] is False
    fields = strict["properties"]["fields"]
    assert fields["additionalProperties"] is False
    entry = fields["properties"]["customer_lan_ip"]
    assert entry["additionalProperties"] is False
    assert entry["properties"]["value"]["type"] == "string" and entry["properties"]["label"]["type"] == "string"


def test_claude_without_a_key_fails_clearly(monkeypatch, settings):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    finder = build_finder(replace(settings, ai=AiSettings(enabled=True, provider="anthropic", model="claude-opus-5-5", base_url="")))
    raw, _ = _renamed_lan_mail()
    result = finder.find(raw, ["customer_lan_ip"], lambda name, value: None)
    assert result.error == "no Anthropic API key: set ANTHROPIC_API_KEY in the .env file"
    assert finder.healthy() is False


def test_revised_commit_date_email_only_updates_servicenow_like_the_flow(settings, store, repository):
    # Power Automate: a "Customer Commit Date" subject that does not start with "[External] Customer Commit Date"
    # sets the new date, u_s_rcrd_proc_status = 1 and a "Revised CCD update" note; no customer mail, no flag.
    sample = next(s for s in build_catalog() if s.family == "customer_commit_date")
    html = re.sub(r"(<tr>\s*<td>Customer Commit Date</td>)",
                  r"<tr><td>Original Customer Commit Date</td><td>11/30/2026 09:00:00</td></tr>\1", sample.html,
                  count=1, flags=re.I)
    subject = sample.subject.replace("[External] Customer Commit Date", "[External] Revised Customer Commit Date")
    raw = RawMail("ccd-rev", subject, sample.sender, datetime(2026, 11, 23, 9, 0), ("dia-inbox@dia.local",),
                  body_text=sample.text, body_html=html)
    _run(settings, store, repository, raw, None)

    order = next(r for r in store.collection("servicenow") if r.get("u_opportunityid") == sample.order)
    assert order["u_s_rcrd_proc_status"] == "1"
    assert order["u_m_cust_commit_date"].startswith("2026-12-1")  # the new date, not the original 11/30
    assert order["u_m_order_notes"].startswith("Revised CCD update with Commit Date of 12/1")
    assert repository.list_sent_emails(raw.message_id) == []
    flags = next((r for r in store.collection("sharepoint") if r.get("Title") == sample.order), {})
    assert not flags.get("CCDEmail")
