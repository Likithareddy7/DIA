"""Command line entry point: python -m dia <command>."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import truststore

# Company networks re-sign HTTPS traffic with a corporate root certificate. Windows trusts it,
# Python's bundled certificate list does not, so use the Windows certificate store.
truststore.inject_into_ssl()

from dia import cloud_logging
from dia.config import CONFIG_ENV_VAR, load_settings
from dia.html_mail import send_html_files
from dia.integrations.servicenow import ServiceNowAuthError
from dia.samples import (
    SampleMail,
    build_catalog,
    build_lumen_order_confirmation_sample,
    send_samples,
    write_eml_files,
    write_html_files,
)
from dia.domain import Route
from dia.demo_round import reset_demo
from dia.service import enabled_routes, run_pipeline


def _sample_catalog(routes: frozenset[Route] | None) -> list[SampleMail]:
    catalog = build_catalog()
    if routes is None or Route.ORDER_CONFIRMATION in routes:
        lumen_sample = build_lumen_order_confirmation_sample()
        catalog = [
            lumen_sample if sample.family == "order_confirmation" and sample.variant == 1 else sample
            for sample in catalog
        ]
    return [sample for sample in catalog if routes is None or Route(sample.family.upper()) in routes]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m dia", description="DIA email processing POC")
    parser.add_argument("--config", help="path to dia_config.yaml (default: config/dia_config.yaml)")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="read new mails from the DIA mailbox on MailDev and process them")
    run.add_argument("--reset", action="store_true", help="clear DIA's database and reseed the mock data first")
    run.add_argument("--smtp", action="store_true", help="send through MailDev SMTP and bypass review")
    run.add_argument("--auto-send", action="store_true",
                     help="(legacy; eligible outbound mails are sent automatically by default)")

    commands.add_parser("send-samples", help="send sample mails for enabled templates to the DIA mailbox on MailDev")

    send_html = commands.add_parser("send-html", help="send queued .html files to the DIA mailbox on MailDev")
    send_html.add_argument("--folder", help="folder containing HTML files (default: configured data/mail_queue)")

    write = commands.add_parser("write-samples", help="write the 28 sample mails as .eml files")
    write.add_argument("--out", help="output folder (default: data/samples)")

    write_html = commands.add_parser("write-html", help="write the Connection Notice samples as .html files for send-html")
    write_html.add_argument("--folder", help="output folder (default: configured data/mail_queue)")

    commands.add_parser("reset-demo", help="start a demo from nothing: clear the dashboard, MailDev, the queue and sent flags")

    commands.add_parser("ai-check", help="send one small test email to the configured AI model and show what it found")

    serve = commands.add_parser("serve", help="start the dashboard API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "serve":
        return _serve(args.host, args.port, args.config)

    settings = load_settings(args.config)
    cloud_logging.configure(settings.log_level)

    if args.command == "run":
        try:
            summary = run_pipeline(
                settings,
                reset=args.reset,
                also_smtp=args.smtp,
                require_approval=False,
            )
        except ServiceNowAuthError as exc:
            print(f"Run stopped, no mails were recorded: {exc}", file=sys.stderr)
            return 1
        print(f"read={summary.read} duplicates={summary.skipped_already_stored} "
              f"ignored_other_templates={summary.ignored_other_templates} by_status={summary.by_status}")
    elif args.command == "send-samples":
        routes = enabled_routes(settings)
        sent = send_samples(settings, _sample_catalog(routes))
        print(f"sent {sent} sample mails to {settings.maildev.dia_folder_address} via MailDev SMTP")
    elif args.command == "send-html":
        folder = Path(args.folder) if args.folder else settings.html_mail_dir
        if args.folder and not folder.is_absolute():
            folder = Path.cwd() / folder
        sent = send_html_files(settings, folder)
        if sent:
            print(f"sent {len(sent)} HTML mails to {settings.maildev.dia_folder_address}; archived in {folder / 'sent'}")
        else:
            print(f"no HTML files to send in {folder}")
    elif args.command == "reset-demo":
        for line in reset_demo(settings):
            print(line)
        print("Ready: refresh the dashboard, then click Run now to bring in a new round of Lumen emails.")
    elif args.command == "ai-check":
        return _ai_check(settings)
    elif args.command == "write-samples":
        out = Path(args.out) if args.out else settings.outbox_dir.parent / "samples"
        paths = write_eml_files(out, _sample_catalog(None), settings.maildev.dia_folder_address)
        print(f"wrote {len(paths)} .eml files to {out}")
    elif args.command == "write-html":
        out = Path(args.folder) if args.folder else settings.html_mail_dir
        if args.folder and not out.is_absolute():
            out = Path.cwd() / out
        paths = write_html_files(out, [s for s in build_catalog() if s.family == "connection_notice"])
        print(f"wrote {len(paths)} HTML files to {out}")
    return 0


def _ai_check(settings) -> int:
    """One real request: an email whose LAN label was renamed. Shows whether the model finds it."""
    from datetime import datetime

    from dia.domain import RawMail
    from dia.processing.ai_extract import build_finder
    from dia.processing.parse import check_value

    finder = build_finder(settings)
    if finder is None:
        print("The AI scan is off (ai.enabled is false in the config).")
        return 1
    html = (
        "<table><tr><td>Order number</td><td>TEST-001</td></tr>"
        "<tr><td>WAN IPv4</td><td>203.0.113.0/30</td></tr>"
        "<tr><td>Customer LAN range</td><td>198.51.100.0/29</td></tr></table>"
    )
    mail = RawMail("ai-check", "IP Config - test", "orderspecialist@lumen.com", datetime.now(), ("dia",), body_html=html)
    print(f"Asking {settings.ai.provider} / {finder.model} ...")
    result = finder.find(mail, ["customer_lan_ip"], check_value)
    if result.error:
        print(f"FAILED: {result.error}")
        return 1
    finding = result.findings.get("customer_lan_ip")
    if finding is None:
        print(f"The model answered but did not find the value. {result.summary(lambda n: n)}")
        return 1
    print(f"OK in {result.seconds:.1f}s: found {finding.value} under \"{finding.label}\" (expected 198.51.100.0/29 under \"Customer LAN range\")")
    return 0


def _serve(host: str, port: int, config: str | None) -> int:
    import uvicorn

    if config:
        os.environ[CONFIG_ENV_VAR] = config
    log_config = cloud_logging.uvicorn_log_config()  # JSON lines for Cloud Logging on Cloud Run
    uvicorn.run("dia.api:create_app", factory=True, host=host, port=port,
                **({"log_config": log_config} if log_config else {}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
