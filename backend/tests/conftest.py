"""Test-wide settings: never deliver outbound emails to the real MailDev inbox, and test every template.

The project config sets maildev.send_outbound: true for demos. Tests load that config, so without this
wrapper an approve/send test would put customer emails into the demo inbox. conftest is imported before
the test modules, so their `from dia.config import load_settings` picks up the wrapped function.
The demo config may switch templates off (enabled_templates); tests cover all of them unless they say otherwise.
"""

from __future__ import annotations

from dataclasses import replace

import dia.config

_load_settings = dia.config.load_settings


def _load_settings_for_tests(*args, **kwargs):
    settings = _load_settings(*args, **kwargs)
    return replace(settings, maildev=replace(settings.maildev, send_outbound=False), enabled_templates=())


dia.config.load_settings = _load_settings_for_tests
