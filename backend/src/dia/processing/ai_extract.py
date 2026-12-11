"""AI scan: finds values the label rules missed, for example when Lumen renames a column.

How it is used (see Pipeline._process):
1. The route (template) is chosen by the Power Automate rules in routing.py, and the label rules in
   parse.py read the columns they know.
2. The AI then scans every customer-template email for every column that template needs. The model gets
   the email's table rows and text, and a short description of each wanted value. It must answer with
   JSON: for each value, the value copied from the email and the label it was under.
3. The answer is never trusted as is. A value is kept only if it appears in the email word for word
   (spacing and case aside) and passes the same format checks as the rules (e.g. IP addresses).
4. A value only the AI found fills the template. If it passes format and ServiceNow checks, the mail
   can be sent automatically. A value where the AI and the rules disagree keeps the rules' value and
   holds the mail for review (AI_MISMATCH).

Providers: Google Gemini (API key), a local model through Ollama, or any server with the OpenAI
chat-completions API. With Ollama the email never leaves the machine; with Gemini the email text is
sent to Google.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Protocol

import httpx

from dia.domain import RawMail, Route
from dia.processing.fields import service_id
from dia.processing.html_extract import extract_labeled_pairs, extract_text
from dia.processing.layout import column_fields

log = logging.getLogger(__name__)

# Customer-email routes for which DIA uses AI to find and validate template values.
# Routes that update ServiceNow directly (customer delay, demarcation, Salesforce) are intentionally
# rule-based and never use the AI. Internal commit-date emails are skipped too (routing.is_customer_email).
AI_ROUTES: frozenset[Route] = frozenset(
    {Route.ORDER_CONFIRMATION, Route.CUSTOMER_COMMIT_DATE, Route.IP_CONFIG, Route.FOC, Route.TECHNICAL_DISPATCH,
     Route.CONNECTION_NOTICE}
)

# Values each customer template needs from the Lumen email, order number included (see layout.py).
# The AI scans every customer-template email for all of them.
TEMPLATE_FIELDS: dict[Route, tuple[str, ...]] = {route: column_fields(route) for route in AI_ROUTES}

# What each value means, in the words Lumen tends to use. Goes into the prompt.
FIELD_HINTS: dict[str, str] = {
    "order_number": "Lumen order number (labels like 'Order number', 'Order No', 'Order #'; not a 'Service Order Number')",
    "customer_name": "customer / company name",
    "service_location": "service address or site location (street, city, state, zip)",
    "service_id": "service ID or circuit ID",
    "wan_ip": "WAN IPv4 block, usually a network with /30 or similar (labels like 'WAN IPv4', 'WAN IPs')",
    "customer_wan_ip": "customer side WAN / peer IPv4 address (labels like 'Customer peer IPv4', 'Customer WAN IP')",
    "customer_gateway_ip": "Lumen / gateway peer IPv4 address (labels like 'Lumen (gateway) peer IPv4', 'Gateway IP')",
    "customer_lan_ip": "customer LAN IPv4 block (labels like 'LAN IPv4', 'Customer LAN IPs')",
    "dispatch_by_date": "dispatch-by date",
    "service_commencement_date": "service commencement / start date",
}

SYSTEM_PROMPT = (
    "You read order notification emails from the telecom carrier Lumen and copy values out of them. "
    "Copy each value exactly as it is written in the email; never invent, combine, reformat or guess. "
    "For each value also give the label it appears under in the email, exactly as written. "
    "If a value is not in the email, use null for both. Answer with JSON only."
)


class LlmClient(Protocol):
    name: str

    def complete_json(self, system: str, user: str, schema: dict) -> str:
        """Return the model's answer: a JSON document as text."""

    def healthy(self) -> bool:
        """True when the model server answers and has the model."""


@dataclass
class AiFinding:
    value: str
    label: str | None


@dataclass
class AiResult:
    model: str
    findings: dict[str, AiFinding] = field(default_factory=dict)
    rejected: dict[str, str] = field(default_factory=dict)  # field -> why the answer was thrown away
    error: str | None = None
    seconds: float = 0.0

    def summary(self, label_of) -> str:
        if self.error:
            return f"Could not run ({self.model}): {self.error}"
        parts = [
            f"{label_of(name)} under “{f.label}”" if f.label else f"{label_of(name)} (label not given)"
            for name, f in self.findings.items()
        ]
        found = "Found " + "; ".join(parts) if parts else "Found nothing"
        if self.rejected:
            found += ". Ignored: " + "; ".join(f"{label_of(n)} ({why})" for n, why in self.rejected.items())
        return f"{found} · {self.model}, {self.seconds:.1f}s"


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


class AiFieldFinder:
    def __init__(self, client: LlmClient, max_email_chars: int = 6000) -> None:
        self._client = client
        self._max_chars = max_email_chars

    @property
    def model(self) -> str:
        return self._client.name

    def healthy(self) -> bool:
        return self._client.healthy()

    def find(self, mail: RawMail, wanted: list[str], check) -> AiResult:
        """Ask the model for the wanted fields. `check(name, value)` returns an error text or None."""
        started = time.monotonic()
        result = AiResult(model=self._client.name)
        rows = extract_labeled_pairs(mail.body_html) if mail.body_html else {}
        email_text = extract_text(mail.body_html) if mail.body_html else mail.body_text
        haystack = _norm(" ".join([email_text, *(f"{label} {value}" for label, value in rows.values())]))
        try:
            answer = self._client.complete_json(SYSTEM_PROMPT, self._prompt(mail, rows, email_text, wanted), _schema(wanted))
            data = json.loads(answer)
        except Exception as exc:  # noqa: BLE001 - any model or network problem: the mail just stays in review
            log.warning("AI scan failed for %s: %s", mail.message_id, exc)
            result.error = _short_error(exc)
            result.seconds = time.monotonic() - started
            return result

        values = data.get("fields", data) if isinstance(data, dict) else {}
        for name in wanted:
            item = values.get(name) if isinstance(values, dict) else None
            if not isinstance(item, dict) or not item.get("value"):
                continue
            value = " ".join(str(item["value"]).split())
            label = " ".join(str(item.get("label") or "").split()) or None
            if _norm(value) not in haystack:
                result.rejected[name] = "value not found in the email"
                continue
            if label and _norm(label) not in haystack:
                label = None  # keep the value (it is in the email) but do not show an invented label
            if name == "service_id":
                value = service_id(value)
            problem = check(name, value)
            if problem:
                result.rejected[name] = problem
                continue
            result.findings[name] = AiFinding(value, label)
        result.seconds = time.monotonic() - started
        return result

    def _prompt(self, mail: RawMail, rows: dict[str, tuple[str, str]], email_text: str, wanted: list[str]) -> str:
        table = "\n".join(f"- {label}: {value}" for label, value in rows.values()) or "(no tables)"
        wanted_lines = "\n".join(f"- {name}: {FIELD_HINTS.get(name, name.replace('_', ' '))}" for name in wanted)
        text = email_text[: self._max_chars]
        return (
            f"Email subject: {mail.subject}\n\n"
            f"Label/value rows found in the email's tables:\n{table}\n\n"
            f"Full email text:\n{text}\n\n"
            f"Find these values:\n{wanted_lines}\n\n"
            'Answer as {"fields": {"<name>": {"value": "...", "label": "..."}}} with one entry per name above.'
        )


def _schema(wanted: list[str]) -> dict:
    entry = {
        "type": "object",
        "properties": {"value": {"type": ["string", "null"]}, "label": {"type": ["string", "null"]}},
        "required": ["value", "label"],
    }
    return {
        "type": "object",
        "properties": {"fields": {"type": "object", "properties": {n: entry for n in wanted}, "required": wanted}},
        "required": ["fields"],
    }


def _short_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        try:
            message = exc.response.json().get("error", {}).get("message", "")
        except Exception:  # noqa: BLE001
            message = ""
        return f"HTTP {exc.response.status_code} from the model server" + (f": {message[:160]}" if message else "")
    try:
        import anthropic
    except ImportError:  # pragma: no cover - only the anthropic provider needs the package
        anthropic = None
    if anthropic is not None:
        if isinstance(exc, anthropic.APIStatusError):
            body = exc.body if isinstance(exc.body, dict) else {}
            message = (body.get("error") or {}).get("message", "") if isinstance(body.get("error"), dict) else ""
            return f"HTTP {exc.status_code} from Claude" + (f": {message[:160]}" if message else "")
        if isinstance(exc, anthropic.APITimeoutError):
            return "model did not answer in time"
        if isinstance(exc, anthropic.APIConnectionError):
            return "model server not reachable"
    if isinstance(exc, httpx.ConnectError):
        return "model server not reachable"
    if isinstance(exc, httpx.TimeoutException):
        return "model did not answer in time"
    if isinstance(exc, json.JSONDecodeError):
        return "model answer was not valid JSON"
    return str(exc)[:200] or type(exc).__name__


class OllamaClient:
    """Local models through Ollama (https://ollama.com). `ollama pull <model>` first."""

    def __init__(self, base_url: str, model: str, timeout: float, transport: httpx.BaseTransport | None = None) -> None:
        self.name = model
        self._http = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout, transport=transport)

    def complete_json(self, system: str, user: str, schema: dict) -> str:
        response = self._http.post(
            "/api/chat",
            json={
                "model": self.name,
                "stream": False,
                "format": schema,
                "options": {"temperature": 0},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            },
        )
        response.raise_for_status()
        return response.json()["message"]["content"]

    def healthy(self) -> bool:
        try:
            response = self._http.get("/api/tags", timeout=1.0)
            names = {m.get("name", "") for m in response.json().get("models", [])}
        except Exception:  # noqa: BLE001
            return False
        return any(n == self.name or n.split(":")[0] == self.name or n == f"{self.name}:latest" for n in names)


class OpenAICompatibleClient:
    """Any server with the OpenAI chat-completions API (LM Studio, vLLM, Azure OpenAI, OpenAI, Ollama /v1).
    The key, if one is needed, comes from the DIA_AI_API_KEY environment variable."""

    def __init__(self, base_url: str, model: str, timeout: float, transport: httpx.BaseTransport | None = None) -> None:
        self.name = model
        key = os.environ.get("DIA_AI_API_KEY", "")
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        self._http = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout, headers=headers, transport=transport)

    def complete_json(self, system: str, user: str, schema: dict) -> str:
        response = self._http.post(
            "/chat/completions",
            json={
                "model": self.name,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system + " JSON schema: " + json.dumps(schema)},
                    {"role": "user", "content": user},
                ],
            },
        )
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"]

    def healthy(self) -> bool:
        try:
            return self._http.get("/models", timeout=1.0).status_code == 200
        except Exception:  # noqa: BLE001
            return False


GEMINI_KEY_VARS = ("GEMINI_API_KEY", "DIA_AI_API_KEY")
VERTEX_EXPRESS_URL = "https://aiplatform.googleapis.com/v1/publishers/google/models"
AI_STUDIO_URL = "https://generativelanguage.googleapis.com/v1beta/models"


def gemini_key() -> str:
    return next((os.environ[v].strip() for v in GEMINI_KEY_VARS if os.environ.get(v, "").strip()), "")


class GeminiClient:
    """Google Gemini with an API key, read from GEMINI_API_KEY in the .env file (never from the config file).

    Two kinds of key work: Vertex AI express mode keys (they start with "AQ.") use aiplatform.googleapis.com,
    Google AI Studio keys (they start with "AIza") use generativelanguage.googleapis.com. The endpoint is
    chosen from the key unless ai.base_url is set. The key goes in a header, so it never appears in URLs or logs.
    """

    def __init__(self, api_key: str, model: str, timeout: float, base_url: str = "",
                 transport: httpx.BaseTransport | None = None) -> None:
        self.name = model
        self._key = api_key
        url = base_url or (AI_STUDIO_URL if api_key.startswith("AIza") else VERTEX_EXPRESS_URL)
        self._http = httpx.Client(base_url=url.rstrip("/"), timeout=timeout,
                                  headers={"x-goog-api-key": api_key}, transport=transport)

    def complete_json(self, system: str, user: str, schema: dict) -> str:
        if not self._key:
            raise RuntimeError("no Gemini API key: set GEMINI_API_KEY in the .env file")
        return self._generate(system, user, schema)

    def _generate(self, system: str, user: str, schema: dict, headers: dict[str, str] | None = None) -> str:
        response = self._http.post(
            f"/{self.name}:generateContent",
            json={
                "systemInstruction": {"parts": [{"text": system + " JSON schema: " + json.dumps(schema)}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
            },
            headers=headers,
        )
        response.raise_for_status()
        candidate = (response.json().get("candidates") or [{}])[0]
        parts = candidate.get("content", {}).get("parts", [])
        text = "".join(part.get("text", "") for part in parts)
        if not text:
            raise RuntimeError(f"Gemini returned no text (finish reason: {candidate.get('finishReason', 'unknown')})")
        return text

    def healthy(self) -> bool:
        # Checking for real would cost a request; the key is checked on first use and by `python -m dia ai-check`.
        return bool(self._key)


VERTEX_SCOPE = "https://www.googleapis.com/auth/cloud-platform"


class VertexClient(GeminiClient):
    """Gemini on Vertex AI in the team's Google Cloud project, signed in with Google credentials (no API key).

    On GKE the credentials are the pod's Google service account through Workload Identity (it needs the
    Vertex AI User role); on a
    laptop they come from `gcloud auth application-default login`. The project comes from GOOGLE_CLOUD_PROJECT
    or the credentials, the region from GOOGLE_CLOUD_LOCATION (default us-central1, or "global").
    Needs the optional packages: pip install -e ".[gcp]".
    """

    def __init__(self, model: str, timeout: float, base_url: str = "", project: str = "", location: str = "",
                 credentials=None, auth_request=None, transport: httpx.BaseTransport | None = None) -> None:
        self.name = model
        self._credentials = credentials
        self._auth_request = auth_request  # what google-auth uses to refresh the token
        self._project = project or os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip()
        self._location = location or os.environ.get("GOOGLE_CLOUD_LOCATION", "").strip() or "us-central1"
        self._base_url = base_url
        self._timeout = timeout
        self._transport = transport
        self._http = None

    def _connect(self) -> None:
        if self._credentials is None:
            import google.auth  # optional dependency, see the class docstring

            self._credentials, found_project = google.auth.default(scopes=[VERTEX_SCOPE])
            self._project = self._project or found_project or ""
        if not self._project:
            raise RuntimeError("no Google Cloud project: set GOOGLE_CLOUD_PROJECT")
        if self._http is None:
            host = "aiplatform.googleapis.com" if self._location == "global" else f"{self._location}-aiplatform.googleapis.com"
            url = self._base_url or (
                f"https://{host}/v1/projects/{self._project}/locations/{self._location}/publishers/google/models"
            )
            self._http = httpx.Client(base_url=url.rstrip("/"), timeout=self._timeout, transport=self._transport)

    def _token(self) -> str:
        if not self._credentials.valid:
            if self._auth_request is None:
                from google.auth.transport.requests import Request

                self._auth_request = Request()
            self._credentials.refresh(self._auth_request)
        return self._credentials.token

    def complete_json(self, system: str, user: str, schema: dict) -> str:
        self._connect()
        return self._generate(system, user, schema, headers={"Authorization": f"Bearer {self._token()}"})

    def healthy(self) -> bool:
        # Ready when Google credentials and a project are found; a real check costs a request (`python -m dia ai-check`).
        try:
            self._connect()
        except Exception:  # noqa: BLE001
            return False
        return True


def _strict_schema(schema: dict) -> dict:
    """The generic schema in the form Claude's structured outputs expect: every object closed
    (additionalProperties false) and plain strings instead of string-or-null (an empty string means "not found")."""
    if not isinstance(schema, dict):
        return schema
    out = {key: _strict_schema(value) if isinstance(value, dict) else value for key, value in schema.items()}
    if out.get("type") == ["string", "null"]:
        out["type"] = "string"
    if "properties" in out:
        out["properties"] = {name: _strict_schema(value) for name, value in out["properties"].items()}
        out["additionalProperties"] = False
    return out


class AnthropicClient:
    """Claude through the official Anthropic SDK. The key comes from ANTHROPIC_API_KEY in the .env file.

    The answer is constrained to the JSON schema with structured outputs (output_config.format), so it is
    always valid JSON. Effort is low: copying values out of one short email needs little reasoning.
    A refusal on the main model is retried on a fallback model by the API (server-side fallbacks).
    """

    def __init__(self, model: str, timeout: float, base_url: str = "") -> None:
        import anthropic  # imported here so the other providers work without the package

        self.name = model
        self._anthropic = anthropic
        self._key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        self._client = anthropic.Anthropic(timeout=timeout, max_retries=2, **({"base_url": base_url} if base_url else {}))

    def complete_json(self, system: str, user: str, schema: dict) -> str:
        if not self._key:
            raise RuntimeError("no Anthropic API key: set ANTHROPIC_API_KEY in the .env file")
        response = self._client.beta.messages.create(
            model=self.name,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=system + " If a value is not in the email, use an empty string for both value and label.",
            messages=[{"role": "user", "content": user}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": _strict_schema(schema)}},
        )
        if response.stop_reason == "refusal":
            raise RuntimeError("Claude declined to answer for this email")
        if response.stop_reason == "max_tokens":
            raise RuntimeError("Claude's answer was cut off (max_tokens)")
        text = next((block.text for block in response.content if block.type == "text"), "")
        if not text:
            raise RuntimeError(f"Claude returned no text (stop reason: {response.stop_reason})")
        return text

    def healthy(self) -> bool:
        # A real check costs a request; the key is checked on first use and by `python -m dia ai-check`.
        return bool(self._key)


def build_finder(settings) -> AiFieldFinder | None:
    """The configured AI scan, or None when it is switched off."""
    ai = settings.ai
    if not ai.enabled:
        return None
    if ai.provider == "anthropic":
        client: LlmClient = AnthropicClient(ai.model, ai.timeout_seconds, ai.base_url)
    elif ai.provider == "gemini":
        client = GeminiClient(gemini_key(), ai.model, ai.timeout_seconds, ai.base_url)
    elif ai.provider == "vertex":
        client = VertexClient(ai.model, ai.timeout_seconds, ai.base_url)
    elif ai.provider == "ollama":
        client = OllamaClient(ai.base_url, ai.model, ai.timeout_seconds)
    elif ai.provider == "openai_compatible":
        client = OpenAICompatibleClient(ai.base_url, ai.model, ai.timeout_seconds)
    else:
        raise ValueError(
            f"Unknown ai.provider {ai.provider!r}; use 'anthropic', 'gemini', 'vertex', 'ollama' or 'openai_compatible'"
        )
    return AiFieldFinder(client, ai.max_email_chars)
