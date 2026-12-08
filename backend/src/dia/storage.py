"""SQLite persistence for mail metadata and dashboard aggregations (stdlib sqlite3, no ORM)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from dia.domain import FailureReason, FieldCheck, MailRecord, MailStatus

SCHEMA = """
CREATE TABLE IF NOT EXISTS mails (
    message_id     TEXT PRIMARY KEY,
    subject        TEXT NOT NULL,
    sender         TEXT NOT NULL,
    received_at    TEXT NOT NULL,
    status         TEXT NOT NULL,
    category       TEXT,
    failure_reason TEXT,
    failure_detail TEXT,
    processed_at   TEXT,
    body_text      TEXT NOT NULL DEFAULT '',
    body_html      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_mails_received_at ON mails (received_at);
CREATE TABLE IF NOT EXISTS comparisons (
    message_id        TEXT NOT NULL,
    field             TEXT NOT NULL,
    label             TEXT NOT NULL,
    servicenow_column TEXT NOT NULL,
    mail_value        TEXT NOT NULL,
    servicenow_value  TEXT NOT NULL,
    result            TEXT NOT NULL,
    PRIMARY KEY (message_id, field)
);
CREATE TABLE IF NOT EXISTS mail_reviews (
    message_id TEXT PRIMARY KEY,
    payload    TEXT NOT NULL,
    approved   INTEGER NOT NULL DEFAULT 0
);
-- History of each mail (timeline, audit log, and counts that survive a later retry or approval).
CREATE TABLE IF NOT EXISTS events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id   TEXT NOT NULL,
    at           TEXT NOT NULL,
    kind         TEXT NOT NULL,
    reason       TEXT,
    detail       TEXT,
    order_number TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_message ON events (message_id);
-- Every mail DIA sent (customer mails and fallout alerts), so the dashboard can show exactly what went out.
CREATE TABLE IF NOT EXISTS sent_emails (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id TEXT NOT NULL,
    at         TEXT NOT NULL,
    route      TEXT NOT NULL,
    to_addrs   TEXT NOT NULL,
    bcc_addrs  TEXT NOT NULL,
    subject    TEXT NOT NULL,
    html       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_sent_message ON sent_emails (message_id);
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    fetched     INTEGER NOT NULL,
    new_mails   INTEGER NOT NULL,
    error       TEXT
);
"""

# Event kinds. Outcome kinds are written once per processing attempt; action kinds by the dashboard.
PROBLEM_KINDS = ("FALLOUT", "PROBLEM", "NEEDS_REVIEW")


def _local_day(column: str) -> str:
    """SQL for the local calendar day a mail arrived. MailDev times are stored in UTC ("...+00:00"); the
    dashboard's date range is in local days, so a mail at 10 pm EST counts on that day, not the next one.
    Times stored without a zone are already local and are used as written."""
    return (f"(CASE WHEN {column} GLOB '????-??-??T*[+-][0-9][0-9]:[0-9][0-9]' "
            f"THEN date({column}, 'localtime') ELSE substr({column}, 1, 10) END)")


class MailRepository:
    def __init__(self, database_path: Path) -> None:
        self._path = database_path
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(mails)")}
            if "body_text" not in columns:
                conn.execute("ALTER TABLE mails ADD COLUMN body_text TEXT NOT NULL DEFAULT ''")
            if "body_html" not in columns:
                conn.execute("ALTER TABLE mails ADD COLUMN body_html TEXT NOT NULL DEFAULT ''")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def reset(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM comparisons")
            conn.execute("DELETE FROM events")
            conn.execute("DELETE FROM sent_emails")
            conn.execute("DELETE FROM runs")
            conn.execute("DELETE FROM mail_reviews")
            conn.execute("DELETE FROM mails")

    def exists(self, message_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT 1 FROM mails WHERE message_id = ?", (message_id,)).fetchone()
            return row is not None

    def save_checks(self, message_id: str, checks: Sequence[FieldCheck]) -> None:
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO comparisons
                    (message_id, field, label, servicenow_column, mail_value, servicenow_value, result)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        message_id,
                        check.field,
                        check.label,
                        check.servicenow_column,
                        check.mail_value,
                        check.servicenow_value,
                        check.result.value,
                    )
                    for check in checks
                ],
            )

    def list_comparisons(self, day: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT m.message_id, m.subject, m.status, m.received_at,
                       c.field, c.label, c.servicenow_column, c.mail_value, c.servicenow_value, c.result
                FROM comparisons c JOIN mails m ON m.message_id = c.message_id
                WHERE m.received_at LIKE ?
                ORDER BY m.received_at DESC, m.message_id, c.rowid
                """,
                (f"{day}%",),
            ).fetchall()
        return [dict(row) for row in rows]

    def save(self, record: MailRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO mails
                    (message_id, subject, sender, received_at, status, category,
                     failure_reason, failure_detail, processed_at, body_text, body_html)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.message_id,
                    record.subject,
                    record.sender,
                    record.received_at.isoformat(),
                    record.status.value,
                    record.category,
                    record.failure_reason.value if record.failure_reason else None,
                    record.failure_detail,
                    record.processed_at.isoformat() if record.processed_at else None,
                    record.body_text,
                    record.body_html,
                ),
            )

    def get_mail(self, message_id: str) -> MailRecord | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM mails WHERE message_id = ?", (message_id,)).fetchone()
        return self._to_record(row) if row else None

    def save_review(self, message_id: str, payload: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO mail_reviews (message_id, payload, approved)
                VALUES (?, ?, 0)
                ON CONFLICT(message_id) DO UPDATE SET payload = excluded.payload, approved = 0
                """,
                (message_id, json.dumps(payload)),
            )

    def get_review(self, message_id: str) -> tuple[dict[str, Any], bool] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload, approved FROM mail_reviews WHERE message_id = ?", (message_id,)
            ).fetchone()
        return (json.loads(row["payload"]), bool(row["approved"])) if row else None

    def approve_review(self, message_id: str) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE mail_reviews SET approved = 1
                WHERE message_id = ? AND EXISTS (
                    SELECT 1 FROM mails WHERE mails.message_id = mail_reviews.message_id AND status = ?
                )
                """,
                (message_id, MailStatus.PENDING.value),
            )
        return cursor.rowcount == 1

    def claim_review(self, message_id: str) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE mails SET status = ?
                WHERE message_id = ? AND status = ? AND EXISTS (
                    SELECT 1 FROM mail_reviews
                    WHERE mail_reviews.message_id = mails.message_id AND approved = 1
                )
                """,
                (MailStatus.SENDING.value, message_id, MailStatus.PENDING.value),
            )
        return cursor.rowcount == 1

    def release_review(self, message_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE mails SET status = ? WHERE message_id = ? AND status = ?",
                (MailStatus.PENDING.value, message_id, MailStatus.SENDING.value),
            )

    def reject_review(self, message_id: str, rejected_at: datetime) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE mails SET status = ?, processed_at = ?
                WHERE message_id = ? AND status = ?
                """,
                (
                    MailStatus.REJECTED.value,
                    rejected_at.isoformat(),
                    message_id,
                    MailStatus.PENDING.value,
                ),
            )
            if cursor.rowcount:
                conn.execute("UPDATE mail_reviews SET approved = 0 WHERE message_id = ?", (message_id,))
        return cursor.rowcount == 1

    def list_mails(
        self, day: str, status: str | None = None, category: str | None = None
    ) -> list[MailRecord]:
        clauses = ["received_at LIKE ?"]
        params: list[Any] = [f"{day}%"]
        if status:
            clauses.append("status = ?")
            params.append(status)
        if category:
            clauses.append("category = ?")
            params.append(category)
        query = (
            "SELECT * FROM mails WHERE " + " AND ".join(clauses) + " ORDER BY received_at DESC"
        )
        with self._connect() as conn:
            return [self._to_record(row) for row in conn.execute(query, params)]

    def list_mails_between(
        self, start_date: str, end_date: str, status: str | None = None, category: str | None = None
    ) -> list[MailRecord]:
        clauses = [_local_day("received_at") + " BETWEEN ? AND ?"]
        params: list[Any] = [start_date, end_date]
        if status:
            clauses.append("status = ?")
            params.append(status)
        if category:
            clauses.append("category = ?")
            params.append(category)
        query = "SELECT * FROM mails WHERE " + " AND ".join(clauses) + " ORDER BY received_at DESC"
        with self._connect() as conn:
            return [self._to_record(row) for row in conn.execute(query, params)]

    def stats(self, day: str) -> dict[str, int]:
        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT
                    COUNT(*)                                                  AS received,
                    SUM(CASE WHEN status != ? THEN 1 ELSE 0 END)              AS filtered,
                    SUM(CASE WHEN processed_at IS NOT NULL THEN 1 ELSE 0 END) AS processed,
                    SUM(CASE WHEN status = ? THEN 1 ELSE 0 END)               AS sent,
                    SUM(CASE WHEN status = ? THEN 1 ELSE 0 END)               AS failed,
                    SUM(CASE WHEN status = ? THEN 1 ELSE 0 END)               AS cancelled,
                    SUM(CASE WHEN status = ? THEN 1 ELSE 0 END)               AS pending,
                    SUM(CASE WHEN status = ? THEN 1 ELSE 0 END)               AS rejected
                FROM mails WHERE received_at LIKE ?
                """,
                (
                    MailStatus.NOT_MATCHED.value,
                    MailStatus.SENT.value,
                    MailStatus.FAILED.value,
                    MailStatus.CANCELLED.value,
                    MailStatus.PENDING.value,
                    MailStatus.REJECTED.value,
                    f"{day}%",
                ),
            ).fetchone()
        return {key: int(row[key] or 0) for key in row.keys()}

    def failure_breakdown(self, day: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT failure_reason AS reason, failure_detail AS detail, COUNT(*) AS count
                FROM mails
                WHERE status = ? AND received_at LIKE ?
                GROUP BY failure_reason, failure_detail
                ORDER BY count DESC, reason
                """,
                (MailStatus.FAILED.value, f"{day}%"),
            ).fetchall()
        return [dict(row) for row in rows]


    # --- history: events, sent mails, runs -------------------------------------------------------

    def add_event(
        self,
        message_id: str,
        at: datetime,
        kind: str,
        reason: str | None = None,
        detail: str | None = None,
        order_number: str | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO events (message_id, at, kind, reason, detail, order_number) VALUES (?, ?, ?, ?, ?, ?)",
                (message_id, at.isoformat(), kind, reason, detail, order_number),
            )

    def last_event(self, message_id: str, kind: str) -> dict[str, Any] | None:
        """The newest event of one kind for a mail (e.g. its last ServiceNow update), or None."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, at, kind, reason, detail, order_number FROM events"
                " WHERE message_id = ? AND kind = ? ORDER BY at DESC, id DESC LIMIT 1",
                (message_id, kind),
            ).fetchone()
        return dict(row) if row else None

    def last_order_event(self, order_number: str, kind: str) -> dict[str, Any] | None:
        """The newest event of one kind for any mail about this order (e.g. the last note DIA wrote to it)."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, message_id, at, kind, reason, detail, order_number FROM events"
                " WHERE order_number = ? AND kind = ? ORDER BY at DESC, id DESC LIMIT 1",
                (order_number, kind),
            ).fetchone()
        return dict(row) if row else None

    def list_events(self, message_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, at, kind, reason, detail, order_number FROM events WHERE message_id = ? ORDER BY at, id",
                (message_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_events_between(self, start_date: str, end_date: str, limit: int = 500) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT e.id, e.message_id, e.at, e.kind, e.reason, e.detail, e.order_number,
                       m.subject, m.category
                FROM events e LEFT JOIN mails m ON m.message_id = e.message_id
                WHERE substr(e.at, 1, 10) BETWEEN ? AND ?
                ORDER BY e.at DESC, e.id DESC
                LIMIT ?
                """,
                (start_date, end_date, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def save_sent_email(
        self,
        message_id: str,
        at: datetime,
        route: str,
        to: Sequence[str],
        bcc: Sequence[str],
        subject: str,
        html: str,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sent_emails (message_id, at, route, to_addrs, bcc_addrs, subject, html)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (message_id, at.isoformat(), route, ", ".join(to), ", ".join(bcc), subject, html),
            )

    def list_sent_emails(self, message_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, message_id, at, route, to_addrs, bcc_addrs, subject FROM sent_emails
                WHERE message_id = ? ORDER BY at, id
                """,
                (message_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_order_sent_emails(self, message_id: str, order_number: str | None) -> list[dict[str, Any]]:
        """Emails DIA sent for this mail and for every other mail about the same order, oldest first."""
        if not order_number:
            return self.list_sent_emails(message_id)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT s.id, s.message_id, s.at, s.route, s.to_addrs, s.bcc_addrs, s.subject FROM sent_emails s
                WHERE s.message_id = ?
                   OR s.message_id IN (SELECT message_id FROM events WHERE order_number = ?)
                ORDER BY s.at, s.id
                """,
                (message_id, order_number),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_sent_email(self, email_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM sent_emails WHERE id = ?", (email_id,)).fetchone()
        return dict(row) if row else None

    def record_run(
        self, started_at: datetime, finished_at: datetime, fetched: int, new_mails: int, error: str | None
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO runs (started_at, finished_at, fetched, new_mails, error) VALUES (?, ?, ?, ?, ?)",
                (started_at.isoformat(), finished_at.isoformat(), fetched, new_mails, error),
            )

    def last_runs(self) -> dict[str, Any]:
        with self._connect() as conn:
            last = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
            ok = conn.execute("SELECT * FROM runs WHERE error IS NULL ORDER BY id DESC LIMIT 1").fetchone()
        return {"last": dict(last) if last else None, "last_successful": dict(ok) if ok else None}

    def close_mail(self, message_id: str, closed_at: datetime) -> bool:
        """Mark a failed or pending mail as handled outside DIA. Nothing is sent or updated."""
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE mails SET status = ?, processed_at = ? WHERE message_id = ? AND status IN (?, ?)",
                (
                    MailStatus.CLOSED.value,
                    closed_at.isoformat(),
                    message_id,
                    MailStatus.FAILED.value,
                    MailStatus.PENDING.value,
                ),
            )
            if cursor.rowcount:
                conn.execute("UPDATE mail_reviews SET approved = 0 WHERE message_id = ?", (message_id,))
        return cursor.rowcount == 1

    def list_comparisons_between(self, start_date: str, end_date: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT m.message_id, m.subject, m.status, m.received_at,
                       c.field, c.label, c.servicenow_column, c.mail_value, c.servicenow_value, c.result
                FROM comparisons c JOIN mails m ON m.message_id = c.message_id
                WHERE {_local_day('m.received_at')} BETWEEN ? AND ?
                ORDER BY m.received_at DESC, m.message_id, c.rowid
                """,
                (start_date, end_date),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_checks(self, message_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT field, label, servicenow_column, mail_value, servicenow_value, result
                FROM comparisons WHERE message_id = ? ORDER BY rowid
                """,
                (message_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def overview(self, start_date: str, end_date: str) -> dict[str, Any]:
        """Totals, problem reasons and per-template counts for mails received in the date range."""
        in_range = _local_day("received_at") + " BETWEEN ? AND ?"
        with self._connect() as conn:
            totals = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS received,
                    SUM(status = 'SENT') AS sent,
                    SUM(status = 'PENDING') AS pending,
                    SUM(status = 'PENDING' AND failure_reason IN ('MISSING_FIELD', 'INVALID_FORMAT')) AS pending_fix,
                    SUM(status = 'FAILED' AND failure_reason = 'ORDER_NOT_FOUND') AS fallouts_open,
                    SUM(status = 'FAILED' AND failure_reason != 'ORDER_NOT_FOUND') AS failed_open,
                    -- Not sent, in two groups: waiting for a reviewer (pending or failed, not a fallout) and fallouts.
                    SUM(status = 'PENDING' OR (status = 'FAILED' AND COALESCE(failure_reason, '') != 'ORDER_NOT_FOUND'))
                        AS review_open,
                    SUM(status IN ('PENDING', 'FAILED')) AS not_sent,
                    SUM(status IN ('NOT_MATCHED', 'CANCELLED')) AS skipped,
                    SUM(status = 'REJECTED') AS rejected,
                    SUM(status = 'CLOSED') AS closed
                FROM mails WHERE {in_range}
                """,
                (start_date, end_date),
            ).fetchone()
            fallouts = conn.execute(
                f"""
                SELECT COUNT(DISTINCT e.message_id) FROM events e JOIN mails m ON m.message_id = e.message_id
                WHERE e.kind = 'FALLOUT' AND {_local_day('m.received_at')} BETWEEN ? AND ?
                """,
                (start_date, end_date),
            ).fetchone()[0]
            reasons = conn.execute(
                f"""
                SELECT reason, COUNT(*) AS count FROM (
                    SELECT DISTINCT e.message_id, e.reason FROM events e
                    JOIN mails m ON m.message_id = e.message_id
                    WHERE e.kind IN ({",".join("?" * len(PROBLEM_KINDS))}) AND e.reason IS NOT NULL
                      AND {_local_day('m.received_at')} BETWEEN ? AND ?
                ) GROUP BY reason ORDER BY count DESC, reason
                """,
                (*PROBLEM_KINDS, start_date, end_date),
            ).fetchall()
            templates = conn.execute(
                f"""
                SELECT category, COUNT(*) AS received,
                       SUM(status IN ('PENDING', 'FAILED', 'SENDING')) AS open
                FROM mails WHERE category IS NOT NULL AND {in_range}
                GROUP BY category
                """,
                (start_date, end_date),
            ).fetchall()
            open_now = conn.execute(
                """
                SELECT SUM(status = 'PENDING') AS pending,
                       SUM(status = 'FAILED' AND failure_reason = 'ORDER_NOT_FOUND') AS fallouts,
                       SUM(status = 'FAILED' AND failure_reason != 'ORDER_NOT_FOUND') AS failed
                FROM mails
                """
            ).fetchone()
        result = {key: int(totals[key] or 0) for key in totals.keys()}
        result["fallouts"] = int(fallouts or 0)
        return {
            "totals": result,
            "reasons": [dict(row) for row in reasons],
            "templates": [{**dict(row), "open": int(row["open"] or 0)} for row in templates],
            "open_now": {key: int(open_now[key] or 0) for key in open_now.keys()},
        }

    @staticmethod
    def _to_record(row: sqlite3.Row) -> MailRecord:
        return MailRecord(
            message_id=row["message_id"],
            subject=row["subject"],
            sender=row["sender"],
            received_at=datetime.fromisoformat(row["received_at"]),
            status=MailStatus(row["status"]),
            category=row["category"],
            failure_reason=FailureReason(row["failure_reason"]) if row["failure_reason"] else None,
            failure_detail=row["failure_detail"],
            processed_at=datetime.fromisoformat(row["processed_at"]) if row["processed_at"] else None,
            body_text=row["body_text"],
            body_html=row["body_html"],
        )
