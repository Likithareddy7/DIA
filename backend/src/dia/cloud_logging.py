"""Log format for Google Cloud Logging.

Inside Kubernetes/GKE (KUBERNETES_SERVICE_HOST is set), on Cloud Run (K_SERVICE) or with DIA_LOG_FORMAT=json, every log line is one JSON object
with "severity", "message" and "logger", so Cloud Logging shows the right level and Cloud Monitoring can
alert on errors. Elsewhere the usual one-line text format is kept.

Only the message text is written. Do not put order numbers, email text or customer addresses in log messages
(the design document asks that no order data reaches logs).
"""

from __future__ import annotations

import json
import logging
import os

TEXT_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def use_json() -> bool:
    if os.environ.get("DIA_LOG_FORMAT", "").lower() in ("json", "text"):
        return os.environ["DIA_LOG_FORMAT"].lower() == "json"
    return bool(os.environ.get("KUBERNETES_SERVICE_HOST") or os.environ.get("K_SERVICE"))


class CloudLoggingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage()
        if record.exc_info:
            message += "\n" + self.formatException(record.exc_info)
        return json.dumps({"severity": record.levelname, "message": message, "logger": record.name},
                          ensure_ascii=False)


def configure(level: str = "INFO") -> None:
    """Set up the root logger for the command line commands."""
    if use_json():
        handler = logging.StreamHandler()
        handler.setFormatter(CloudLoggingFormatter())
        logging.basicConfig(level=level, handlers=[handler], force=True)
    else:
        logging.basicConfig(level=level, format=TEXT_FORMAT)


def uvicorn_log_config() -> dict | None:
    """Log settings for `python -m dia serve`: JSON for uvicorn and the dia loggers on GKE, else uvicorn's own."""
    if not use_json():
        return None
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"cloud": {"()": "dia.cloud_logging.CloudLoggingFormatter"}},
        "handlers": {"stdout": {"class": "logging.StreamHandler", "formatter": "cloud", "stream": "ext://sys.stdout"}},
        "loggers": {
            "uvicorn": {"handlers": ["stdout"], "level": "INFO", "propagate": False},
            "uvicorn.error": {"handlers": ["stdout"], "level": "INFO", "propagate": False},
            "uvicorn.access": {"handlers": ["stdout"], "level": "INFO", "propagate": False},
        },
        "root": {"handlers": ["stdout"], "level": "INFO"},
    }
