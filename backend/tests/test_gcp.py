"""Google Cloud pieces: the Vertex AI provider, the deployment overrides for the AI model, the JSON log format
for Cloud Logging, and the folder layout (config, .env and data inside the backend folder).

No Google account or network is needed: fake credentials and httpx.MockTransport stand in for Google."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

import httpx
import pytest
import yaml

from dia import cloud_logging, config, env
from dia.config import load_settings
from dia.domain import RawMail
from dia.processing.ai_extract import AiFieldFinder, VertexClient, build_finder

BACKEND = Path(__file__).resolve().parents[1]

LAN_MAIL = RawMail("m", "IP Config", "x@lumen.com", datetime(2026, 11, 23), ("a",),
                   body_html="<table><tr><td>Customer LAN range</td><td>198.51.100.0/29</td></tr></table>")


class FakeCredentials:
    """Stands in for google.auth credentials: the first use refreshes the token."""

    def __init__(self) -> None:
        self.token = None
        self.refreshed = 0

    @property
    def valid(self) -> bool:
        return self.token is not None

    def refresh(self, request) -> None:
        self.refreshed += 1
        self.token = "ya29.test-token"


def _vertex_handler(seen):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(url=str(request.url), auth=request.headers.get("authorization"),
                    key=request.headers.get("x-goog-api-key"), body=json.loads(request.content))
        answer = {"fields": {"customer_lan_ip": {"value": "198.51.100.0/29", "label": "Customer LAN range"}}}
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(answer)}]},
                                                         "finishReason": "STOP"}]})
    return handler


def test_vertex_calls_the_project_endpoint_with_the_service_account_token():
    seen = {}
    credentials = FakeCredentials()
    client = VertexClient("gemini-2.5-flash", 5, project="dia-test", location="us-central1",
                          credentials=credentials, auth_request=object(), transport=httpx.MockTransport(_vertex_handler(seen)))
    result = AiFieldFinder(client).find(LAN_MAIL, ["customer_lan_ip"], lambda n, v: None)

    assert result.findings["customer_lan_ip"].value == "198.51.100.0/29"
    assert seen["url"] == ("https://us-central1-aiplatform.googleapis.com/v1/projects/dia-test/locations/us-central1"
                           "/publishers/google/models/gemini-2.5-flash:generateContent")
    assert seen["auth"] == "Bearer ya29.test-token" and seen["key"] is None
    assert seen["body"]["generationConfig"] == {"temperature": 0, "responseMimeType": "application/json"}
    assert credentials.refreshed == 1


def test_vertex_global_location_uses_the_global_host():
    seen = {}
    client = VertexClient("gemini-2.5-flash", 5, project="dia-test", location="global",
                          credentials=FakeCredentials(), auth_request=object(), transport=httpx.MockTransport(_vertex_handler(seen)))
    AiFieldFinder(client).find(LAN_MAIL, ["customer_lan_ip"], lambda n, v: None)
    assert seen["url"].startswith("https://aiplatform.googleapis.com/v1/projects/dia-test/locations/global/")


def test_vertex_reuses_a_valid_token():
    seen = {}
    credentials = FakeCredentials()
    client = VertexClient("gemini-2.5-flash", 5, project="dia-test", credentials=credentials,
                          auth_request=object(), transport=httpx.MockTransport(_vertex_handler(seen)))
    finder = AiFieldFinder(client)
    finder.find(LAN_MAIL, ["customer_lan_ip"], lambda n, v: None)
    finder.find(LAN_MAIL, ["customer_lan_ip"], lambda n, v: None)
    assert credentials.refreshed == 1


def test_vertex_without_a_project_is_not_ready(monkeypatch):
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    client = VertexClient("gemini-2.5-flash", 5, credentials=FakeCredentials())
    assert client.healthy() is False
    result = AiFieldFinder(client).find(LAN_MAIL, ["customer_lan_ip"], lambda n, v: None)
    assert "GOOGLE_CLOUD_PROJECT" in result.error


def test_deployment_settings_switch_the_ai_to_vertex(monkeypatch):
    monkeypatch.setenv("DIA_AI_PROVIDER", "vertex")
    monkeypatch.setenv("DIA_AI_MODEL", "gemini-2.5-flash")
    settings = load_settings()
    assert (settings.ai.provider, settings.ai.model, settings.ai.base_url) == ("vertex", "gemini-2.5-flash", "")
    finder = build_finder(settings)
    assert isinstance(finder._client, VertexClient)


def test_without_overrides_the_config_file_decides(monkeypatch):
    monkeypatch.delenv("DIA_AI_PROVIDER", raising=False)
    monkeypatch.delenv("DIA_AI_MODEL", raising=False)
    raw = yaml.safe_load((BACKEND / "config" / "dia_config.yaml").read_text(encoding="utf-8"))
    settings = load_settings()
    assert (settings.ai.provider, settings.ai.model) == (raw["ai"]["provider"], raw["ai"]["model"])


def test_logs_are_json_lines_with_severity_on_gke(monkeypatch):
    monkeypatch.delenv("DIA_LOG_FORMAT", raising=False)
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.0.0.1")  # set in every Kubernetes pod
    assert cloud_logging.use_json()
    record = logging.LogRecord("dia.workflow", logging.WARNING, __file__, 1, "ServiceNow slow: %s ms", (950,), None)
    line = json.loads(cloud_logging.CloudLoggingFormatter().format(record))
    assert line == {"severity": "WARNING", "message": "ServiceNow slow: 950 ms", "logger": "dia.workflow"}
    log_config = cloud_logging.uvicorn_log_config()
    assert log_config["loggers"]["uvicorn.access"]["handlers"] == ["stdout"]


def test_logs_stay_plain_text_on_a_laptop(monkeypatch):
    for name in ("K_SERVICE", "KUBERNETES_SERVICE_HOST", "DIA_LOG_FORMAT"):
        monkeypatch.delenv(name, raising=False)
    assert cloud_logging.use_json() is False
    assert cloud_logging.uvicorn_log_config() is None


def test_log_format_setting_wins(monkeypatch):
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.0.0.1")
    monkeypatch.setenv("DIA_LOG_FORMAT", "text")
    assert cloud_logging.use_json() is False
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST")
    monkeypatch.setenv("DIA_LOG_FORMAT", "json")
    assert cloud_logging.use_json() is True


def test_config_env_and_data_live_in_the_backend_folder():
    assert config.PROJECT_ROOT == BACKEND
    assert config.DEFAULT_CONFIG_PATH == BACKEND / "config" / "dia_config.yaml"
    assert config.DEFAULT_CONFIG_PATH.is_file()
    assert env.ENV_FILE == BACKEND / ".env"
    raw = yaml.safe_load(config.DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    assert load_settings().outbox_dir == BACKEND / raw["app"]["outbox_dir"]


def _k8s(name: str) -> list[dict]:
    return [doc for doc in yaml.safe_load_all((BACKEND / "k8s" / name).read_text(encoding="utf-8")) if doc]


def test_kubernetes_files_are_valid_and_listed():
    kinds = {(doc["kind"], doc["metadata"]["name"]) for name in ("config.yaml", "deployment.yaml", "service.yaml",
                                                                  "cronjob.yaml", "secret.example.yaml")
             for doc in _k8s(name)}
    assert kinds == {("ConfigMap", "dia-backend-config"), ("ServiceAccount", "dia-backend"),
                     ("Deployment", "dia-backend"), ("Service", "dia-backend"), ("CronJob", "dia-run"),
                     ("Secret", "dia-backend-secrets")}
    # The example Secret is never applied by kustomize.
    assert set(_k8s("kustomization.yaml")[0]["resources"]) == {"config.yaml", "deployment.yaml", "service.yaml",
                                                               "cronjob.yaml"}


def test_kubernetes_wiring_matches_the_app():
    """The CronJob calls the run endpoint on the Service; the pod reads the settings and keys the app expects."""
    deployment = _k8s("deployment.yaml")[0]["spec"]["template"]["spec"]
    container = deployment["containers"][0]
    assert container["readinessProbe"]["httpGet"]["path"] == "/api/health"
    assert {ref.get("configMapRef", ref.get("secretRef"))["name"] for ref in container["envFrom"]} == {
        "dia-backend-config", "dia-backend-secrets"}
    assert deployment["serviceAccountName"] == "dia-backend"
    assert container["volumeMounts"][0]["mountPath"] == "/app/data"
    job = _k8s("cronjob.yaml")[0]["spec"]
    assert job["concurrencyPolicy"] == "Forbid"
    assert job["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["args"][-1] == \
        "http://dia-backend/api/pipeline/run"
    secret_keys = set(_k8s("secret.example.yaml")[0]["stringData"])
    assert secret_keys == {"DIA_DATABASE_URL", "DIA_SNOW_USER", "DIA_SNOW_PASSWORD", "SP_ACCESS_TOKEN"}
    config_map = _k8s("config.yaml")[0]["data"]
    assert config_map["DIA_AI_PROVIDER"] == "vertex"



def test_deployed_dashboard_address_may_call_the_api(monkeypatch):
    from dia.api import DASHBOARD_ORIGINS, dashboard_origins

    monkeypatch.delenv("DIA_FRONTEND_ORIGIN", raising=False)
    assert dashboard_origins() == DASHBOARD_ORIGINS
    monkeypatch.setenv("DIA_FRONTEND_ORIGIN", "https://dia.example.test/, https://review.example.test")
    assert dashboard_origins()[-2:] == ["https://dia.example.test", "https://review.example.test"]


def test_cors_allows_only_known_dashboard_addresses(monkeypatch):
    from fastapi.testclient import TestClient

    from dia.api import create_app

    monkeypatch.setenv("DIA_FRONTEND_ORIGIN", "https://dia.example.test")
    client = TestClient(create_app(load_settings()))  # conftest points the database at a throwaway schema
    allowed = client.get("/api/health", headers={"Origin": "https://dia.example.test"})
    other = client.get("/api/health", headers={"Origin": "https://elsewhere.example.test"})
    assert allowed.headers.get("access-control-allow-origin") == "https://dia.example.test"
    assert "access-control-allow-origin" not in other.headers
