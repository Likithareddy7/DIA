"""Loads and validates the YAML configuration into typed settings."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from dia.env import load_env_file

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "dia_config.yaml"
CONFIG_ENV_VAR = "DIA_CONFIG"


@dataclass(frozen=True)
class MailDevSettings:
    smtp_host: str
    smtp_port: int
    api_url: str
    # MailDev has no folders. The "DIA folder" is the mailbox address that DIA mails are
    # addressed to. Only mails whose To-list contains this address are read.
    dia_folder_address: str
    # Also deliver DIA's outbound emails through MailDev SMTP, so they show in the MailDev inbox (demo).
    send_outbound: bool = False


@dataclass(frozen=True)
class IntegrationSettings:
    # "mock" uses the JSON store; "live" calls the real endpoint (needs credentials and access).
    servicenow_mode: str
    servicenow_table_url: str
    sharepoint_mode: str
    sharepoint_site_url: str
    sharepoint_list_title: str


@dataclass(frozen=True)
class AiSettings:
    # AI scan for values the label rules miss (see processing/ai_extract.py). Off when enabled is false.
    enabled: bool = False
    provider: str = "ollama"  # "gemini", "ollama" or "openai_compatible"
    base_url: str = "http://127.0.0.1:11434"
    model: str = "qwen2.5:3b"
    timeout_seconds: float = 60.0
    max_email_chars: int = 6000


@dataclass(frozen=True)
class ReviewSettings:
    """Which customer emails go out without a reviewer (config section `review`)."""

    # A clean email (every value read from the Lumen email, order found in ServiceNow, values match, not already
    # sent) is sent at once. false = every customer email waits for approval on the dashboard.
    auto_send: bool = True
    # A column label case / position change that the AI scan confirmed (it read the same values, nothing is
    # missing) is sent without a reviewer and logged as done by AI. false = such emails wait for approval.
    ai_clears_layout: bool = True
    # (route name, level) pairs. Once a higher-level email went out for an order, lower-level emails are not sent.
    # Empty = the default levels in workflow.DEFAULT_EMAIL_LEVELS.
    email_levels: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True)
class Settings:
    database_path: Path
    outbox_dir: Path
    html_mail_dir: Path
    mock_store_path: Path
    log_level: str
    maildev: MailDevSettings
    from_address: str
    fallout_recipients: tuple[str, ...]
    email_bcc: tuple[str, ...]
    internal_recipients: tuple[str, ...]
    copyright_year: int
    integrations: IntegrationSettings
    ai: AiSettings = AiSettings()
    # Templates (route names, e.g. "IP_CONFIG") DIA processes. Empty = all. Other Lumen emails are ignored.
    enabled_templates: tuple[str, ...] = ()
    review: ReviewSettings = ReviewSettings()


def _resolve(path_value: str) -> Path:
    path = Path(path_value)
    return path if path.is_absolute() else PROJECT_ROOT / path


def _parse(raw: dict[str, Any]) -> Settings:
    app = raw["app"]
    maildev = raw["maildev"]
    notifications = raw["notifications"]
    integrations = raw["integrations"]
    ai = raw.get("ai") or {}
    review = raw.get("review") or {}
    return Settings(
        database_path=_resolve(app["database_path"]),
        outbox_dir=_resolve(app["outbox_dir"]),
        html_mail_dir=_resolve(app.get("html_mail_dir", "data/mail_queue")),
        mock_store_path=_resolve(app["mock_store_path"]),
        log_level=app.get("log_level", "INFO"),
        maildev=MailDevSettings(
            smtp_host=maildev["smtp_host"],
            smtp_port=int(maildev["smtp_port"]),
            api_url=maildev["api_url"].rstrip("/"),
            dia_folder_address=maildev["dia_folder_address"].lower(),
            send_outbound=bool(maildev.get("send_outbound", False)),
        ),
        from_address=notifications["from_address"],
        fallout_recipients=tuple(notifications["fallout_recipients"]),
        email_bcc=tuple(notifications["email_bcc"]),
        internal_recipients=tuple(notifications["internal_recipients"]),
        copyright_year=int(notifications["copyright_year"]),
        integrations=IntegrationSettings(
            servicenow_mode=integrations["servicenow_mode"],
            servicenow_table_url=integrations["servicenow_table_url"],
            sharepoint_mode=integrations["sharepoint_mode"],
            sharepoint_site_url=integrations.get("sharepoint_site_url", ""),
            sharepoint_list_title=integrations.get("sharepoint_list_title", ""),
        ),
        ai=AiSettings(
            enabled=bool(ai.get("enabled", False)),
            provider=str(ai.get("provider", "ollama")),
            base_url=str(ai.get("base_url") or ("" if ai.get("provider") in ("gemini", "anthropic") else AiSettings.base_url)),
            model=str(ai.get("model", AiSettings.model)),
            timeout_seconds=float(ai.get("timeout_seconds", 60)),
            max_email_chars=int(ai.get("max_email_chars", 6000)),
        ),
        enabled_templates=tuple(str(name).strip().upper() for name in (raw.get("enabled_templates") or ())),
        review=ReviewSettings(
            auto_send=bool(review.get("auto_send", True)),
            ai_clears_layout=bool(review.get("ai_clears_layout", True)),
            email_levels=tuple(
                (str(name).strip().upper(), int(level)) for name, level in (review.get("email_levels") or {}).items()
            ),
        ),
    )


def load_settings(config_path: str | Path | None = None) -> Settings:
    """Load settings from the given path, the DIA_CONFIG env var, or the default file."""
    load_env_file()
    path = Path(config_path or os.environ.get(CONFIG_ENV_VAR) or DEFAULT_CONFIG_PATH)
    with path.open(encoding="utf-8") as handle:
        raw = yaml.safe_load(handle)
    return _parse(raw)
