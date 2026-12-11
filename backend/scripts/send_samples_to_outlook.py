# DISABLED: classic Outlook / pywin32 path is commented out.
# The POC now uses MailDev (open-source mail server). See README.md and
# `python -m dia send-samples` in backend\.
#
# """Sends the sample mails through classic Outlook, then moves them to Inbox/DIA.
#
# Run on the Windows machine that has classic Outlook and the DIA folder created under Inbox:
#
#     python scripts\\send_samples_to_outlook.py --to your.name@yourcompany.com
# """
#
# from __future__ import annotations
#
# import argparse
# import sys
# import time
# from pathlib import Path
#
# from dia.sources.folder import parse_mail_file
# from dia.sources.outlook import OL_FOLDER_INBOX, _open_folder
#
# SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "sample_emails"
# OL_MAIL_ITEM = 0
# ARRIVAL_TIMEOUT_SECONDS = 120
#
#
# def send_all(app, recipient: str) -> list[str]:
#     subjects = []
#     for path in sorted(SAMPLES.glob("*.txt")):
#         sample = parse_mail_file(path)
#         mail = app.CreateItem(OL_MAIL_ITEM)
#         mail.To = recipient
#         mail.Subject = sample.subject
#         mail.Body = sample.body.strip() + "\n"
#         mail.Send()
#         subjects.append(sample.subject)
#         print(f"sent: {path.name}")
#     return subjects
#
#
# def move_arrived(namespace, subjects: list[str], target_path: str) -> None:
#     inbox = namespace.GetDefaultFolder(OL_FOLDER_INBOX)
#     target = _open_folder(inbox.Parent, target_path)
#     pending = list(subjects)
#     deadline = time.time() + ARRIVAL_TIMEOUT_SECONDS
#     while pending and time.time() < deadline:
#         for item in list(inbox.Items):
#             if item.Subject in pending:
#                 item.Move(target)
#                 pending.remove(item.Subject)
#                 print(f"moved to {target_path}: {item.Subject}")
#         if pending:
#             time.sleep(5)
#     if pending:
#         print(f"not yet arrived (move them manually): {pending}")
#
#
# def main() -> int:
#     parser = argparse.ArgumentParser(description="Send DIA sample mails via Outlook")
#     parser.add_argument("--to", required=True, help="Recipient address (use your own for a test)")
#     parser.add_argument("--target", default="Inbox/DIA", help="Outlook folder path to move mails into")
#     args = parser.parse_args()
#
#     import pythoncom
#     import win32com.client
#
#     pythoncom.CoInitialize()
#     try:
#         app = win32com.client.Dispatch("Outlook.Application")
#         namespace = app.GetNamespace("MAPI")
#         subjects = send_all(app, args.to)
#         move_arrived(namespace, subjects, args.target)
#     finally:
#         pythoncom.CoUninitialize()
#     return 0
#
#
# if __name__ == "__main__":
#     sys.exit(main())
