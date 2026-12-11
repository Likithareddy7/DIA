"""Test-wide settings: never deliver outbound emails to the real MailDev inbox, test every template, and give
every test its own empty PostgreSQL schema.

The project config sets maildev.send_outbound: true for demos. Tests load that config, so without this
wrapper an approve/send test would put customer emails into the demo inbox. conftest is imported before
the test modules, so their `from dia.config import load_settings` picks up the wrapped function.
The demo config may switch templates off (enabled_templates); tests cover all of them unless they say otherwise.

Database: tests use the dia_test database (DIA_TEST_DATABASE_URL overrides it), never the app's database.
Each test gets a new schema, dropped afterwards, and load_settings() points database_url at it.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import replace
from urllib.parse import quote

import psycopg
import pytest

import dia.config
from dia.storage import close_pools

TEST_DATABASE_URL = os.environ.get("DIA_TEST_DATABASE_URL", "postgresql://dia:dia@localhost:5432/dia_test")

_load_settings = dia.config.load_settings
_current_url: str | None = None


def _load_settings_for_tests(*args, **kwargs):
    settings = _load_settings(*args, **kwargs)
    settings = replace(settings, maildev=replace(settings.maildev, send_outbound=False), enabled_templates=())
    return replace(settings, database_url=_current_url) if _current_url else settings


dia.config.load_settings = _load_settings_for_tests


@pytest.fixture(autouse=True)
def database_url():
    """A database URL whose search_path is a fresh, empty schema (dropped after the test)."""
    global _current_url
    schema = f"test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
    separator = "&" if "?" in TEST_DATABASE_URL else "?"
    _current_url = f"{TEST_DATABASE_URL}{separator}options={quote(f'-csearch_path={schema}')}"
    try:
        yield _current_url
    finally:
        _current_url = None
        close_pools()
        with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as conn:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")
