"""PostgreSQL persistence for mails, their history, sent emails and the email audit trail (psycopg 3, no ORM).

Times are stored as TIMESTAMPTZ. A datetime without a zone is local time (datetime.now()), as DIA has always
written it; MailDev times carry their zone. Values read back are in local time, and rows returned as dicts
carry them as ISO strings (with the UTC offset), the shape the API and dashboard expect.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from dia.domain import FailureReason, FieldCheck, MailRecord, MailStatus

SCHEMA = """
CREATE TABLE IF NOT EXISTS mails (
    message_id     TEXT PRIMARY KEY,
    subject        TEXT NOT NULL,
    sender         TEXT NOT NULL,
    received_at    TIMESTAMPTZ NOT NULL,
    status         TEXT NOT NULL,
    category       TEXT,
    failure_reason TEXT,
    failure_detail TEXT,
    processed_at   TIMESTAMPTZ,
    body_text      TEXT NOT NULL DEFAULT '',
    body_html      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_mails_received_at ON mails (received_at);
CREATE INDEX IF NOT EXISTS ix_mails_status ON mails (status);

-- Lumen email value vs ServiceNow value, per field.
CREATE TABLE IF NOT EXISTS comparisons (
    id                BIGSERIAL,
    message_id        TEXT NOT NULL,
    field             TEXT NOT NULL,
    label             TEXT NOT NULL,
    servicenow_column TEXT NOT NULL,
    mail_value        TEXT NOT NULL,
    servicenow_value  TEXT NOT NULL,
    result            TEXT NOT NULL,
    PRIMARY KEY (message_id, field)
);

-- Values read from the Lumen email and the prepared Brightspeed email, for review and retry.
CREATE TABLE IF NOT EXISTS mail_reviews (
    message_id TEXT PRIMARY KEY,
    payload    JSONB NOT NULL,
    approved   BOOLEAN NOT NULL DEFAULT FALSE
);

-- History of each mail (timeline, audit log, and counts that survive a later retry or approval).
CREATE TABLE IF NOT EXISTS events (
    id           BIGSERIAL PRIMARY KEY,
    message_id   TEXT NOT NULL,
    at           TIMESTAMPTZ NOT NULL,
    kind         TEXT NOT NULL,
    reason       TEXT,
    detail       TEXT,
    order_number TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_message ON events (message_id);
CREATE INDEX IF NOT EXISTS ix_events_order ON events (order_number);
CREATE INDEX IF NOT EXISTS ix_events_at ON events (at);

-- Every mail DIA sent (customer mails and fallout alerts), so the dashboard can show exactly what went out.
CREATE TABLE IF NOT EXISTS sent_emails (
    id         BIGSERIAL PRIMARY KEY,
    message_id TEXT NOT NULL,
    at         TIMESTAMPTZ NOT NULL,
    route      TEXT NOT NULL,
    to_addrs   TEXT NOT NULL,
    bcc_addrs  TEXT NOT NULL,
    subject    TEXT NOT NULL,
    html       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_sent_message ON sent_emails (message_id);

CREATE TABLE IF NOT EXISTS runs (
    id          BIGSERIAL PRIMARY KEY,
    started_at  TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ NOT NULL,
    fetched     INTEGER NOT NULL,
    new_mails   INTEGER NOT NULL,
    error       TEXT
);

-- Email audit trail: one row each time DIA acted on a Lumen email (sent an email, updated ServiceNow or
-- SharePoint). It keeps, in one place, the Lumen email as received, the Brightspeed email as sent, the notes
-- and fields written to ServiceNow, and the SharePoint tracker update. Rows are only added, never changed.
CREATE TABLE IF NOT EXISTS email_audit (
    id                     BIGSERIAL PRIMARY KEY,
    recorded_at            TIMESTAMPTZ NOT NULL,
    message_id             TEXT NOT NULL,
    order_number           TEXT,
    template               TEXT,
    outcome                TEXT NOT NULL,
    outcome_detail         TEXT,
    triggered_by           TEXT NOT NULL,
    -- The Lumen email
    lumen_sender           TEXT NOT NULL,
    lumen_subject          TEXT NOT NULL,
    lumen_received_at      TIMESTAMPTZ NOT NULL,
    lumen_text             TEXT NOT NULL,
    lumen_html             TEXT NOT NULL,
    -- The Brightspeed (rebranded) email, when one was sent
    email_route            TEXT,
    email_from             TEXT,
    email_to               TEXT[],
    email_bcc              TEXT[],
    email_subject          TEXT,
    email_html             TEXT,
    email_sent_at          TIMESTAMPTZ,
    -- ServiceNow: the order notes and work notes written, and every field changed
    servicenow_sys_id      TEXT,
    servicenow_order_notes TEXT,
    servicenow_work_notes  TEXT,
    servicenow_fields      JSONB,
    servicenow_updated_at  TIMESTAMPTZ,
    -- SharePoint tracker: the row, the sent flag and its sent-on value
    sharepoint_row_id      TEXT,
    sharepoint_flag        TEXT,
    sharepoint_sent_on     TEXT,
    sharepoint_fields      JSONB,
    sharepoint_updated_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_audit_message ON email_audit (message_id);
CREATE INDEX IF NOT EXISTS ix_audit_order ON email_audit (order_number);
CREATE INDEX IF NOT EXISTS ix_audit_recorded ON email_audit (recorded_at);
"""

TABLES = ("mails", "comparisons", "mail_reviews", "events", "sent_emails", "runs", "email_audit")

# Event kinds. Outcome kinds are written once per processing attempt; action kinds by the dashboard.
PROBLEM_KINDS = ("FALLOUT", "PROBLEM", "NEEDS_REVIEW")

# One connection pool per database URL, shared by every MailRepository in the process.
_POOLS: dict[str, ConnectionPool] = {}
_READY: set[str] = set()
_LOCK = threading.Lock()


def _pool(url: str) -> ConnectionPool:
    with _LOCK:
        pool = _POOLS.get(url)
        if pool is None:
            pool = ConnectionPool(url, min_size=1, max_size=8, kwargs={"row_factory": dict_row}, open=True)
            _POOLS[url] = pool
        return pool


def close_pools() -> None:
    """Close every connection pool (tests, and the end of a CLI command)."""
    with _LOCK:
        for pool in _POOLS.values():
            pool.close()
        _POOLS.clear()
        _READY.clear()


def _ts(value: datetime | None) -> datetime | None:
    """A datetime for a TIMESTAMPTZ column. Without a zone it is local time."""
    if value is None:
        return None
    return value if value.tzinfo else value.astimezone()


def _iso(value: Any) -> Any:
    return value.astimezone().isoformat() if isinstance(value, datetime) else value


def _row(row: dict[str, Any] | None) -> dict[str, Any] | None:
    return {key: _iso(value) for key, value in row.items()} if row is not None else None


def _rows(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [_row(row) for row in rows]


def _day_bounds(start_date: str, end_date: str) -> tuple[datetime, datetime]:
    """[start, end) instants covering the local calendar days start_date..end_date (YYYY-MM-DD).

    The dashboard's date range is in local days, so a mail at 10 pm EST counts on that day, not the next one.
    """
    start = datetime.fromisoformat(start_date).astimezone()
    end = (datetime.fromisoformat(end_date) + timedelta(days=1)).astimezone()
    return start, end


def _count(value: Any) -> int:
    return int(value or 0)


class MailRepository:
    def __init__(self, database_url: str) -> None:
        self._url = database_url
        self._pool = _pool(database_url)
        if database_url not in _READY:
            with self._connect() as conn:
                conn.execute(SCHEMA)
            _READY.add(database_url)

    @contextmanager
    def _connect(self) -> Iterator[psycopg.Connection]:
        """A pooled connection inside one transaction (committed on success, rolled back on error)."""
        with self._pool.connection() as conn:
            yield conn

    def reset(self) -> None:
        with self._connect() as conn:
            conn.execute(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY")

    def export_tables(self) -> dict[str, list[dict[str, Any]]]:
        """Every row of every table, as JSON-ready dicts (used for the backup before a demo reset)."""
        with self._connect() as conn:
            return {table: _rows(conn.execute(f"SELECT * FROM {table}").fetchall()) for table in TABLES}

    def exists(self, message_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT 1 FROM mails WHERE message_id = %s", (message_id,)).fetchone()
            return row is not None

    def save_checks(self, message_id: str, checks: Sequence[FieldCheck]) -> None:
        if not checks:
            return
        with self._connect() as conn, conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO comparisons
                    (message_id, field, label, servicenow_column, mail_value, servicenow_value, result)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (message_id, field) DO UPDATE SET
                    label = excluded.label, servicenow_column = excluded.servicenow_column,
                    mail_value = excluded.mail_value, servicenow_value = excluded.servicenow_value,
                    result = excluded.result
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
        return self.list_comparisons_between(day, day)

    def save(self, record: MailRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO mails
                    (message_id, subject, sender, received_at, status, category,
                     failure_reason, failure_detail, processed_at, body_text, body_html)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (message_id) DO UPDATE SET
                    subject = excluded.subject, sender = excluded.sender, received_at = excluded.received_at,
                    status = excluded.status, category = excluded.category,
                    failure_reason = excluded.failure_reason, failure_detail = excluded.failure_detail,
                    processed_at = excluded.processed_at, body_text = excluded.body_text,
                    body_html = excluded.body_html
                """,
                (
                    record.message_id,
                    record.subject,
                    record.sender,
                    _ts(record.received_at),
                    record.status.value,
                    record.category,
                    record.failure_reason.value if record.failure_reason else None,
                    record.failure_detail,
                    _ts(record.processed_at),
                    record.body_text,
                    record.body_html,
                ),
            )

    def get_mail(self, message_id: str) -> MailRecord | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM mails WHERE message_id = %s", (message_id,)).fetchone()
        return self._to_record(row) if row else None

    def save_review(self, message_id: str, payload: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO mail_reviews (message_id, payload, approved)
                VALUES (%s, %s, FALSE)
                ON CONFLICT (message_id) DO UPDATE SET payload = excluded.payload, approved = FALSE
                """,
                (message_id, Jsonb(payload)),
            )

    def get_review(self, message_id: str) -> tuple[dict[str, Any], bool] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload, approved FROM mail_reviews WHERE message_id = %s", (message_id,)
            ).fetchone()
        return (row["payload"], bool(row["approved"])) if row else None

    def approve_review(self, message_id: str) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE mail_reviews SET approved = TRUE
                WHERE message_id = %s AND EXISTS (
                    SELECT 1 FROM mails WHERE mails.message_id = mail_reviews.message_id AND status = %s
                )
                """,
                (message_id, MailStatus.PENDING.value),
            )
            return cursor.rowcount == 1

    def claim_review(self, message_id: str) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE mails SET status = %s
                WHERE message_id = %s AND status = %s AND EXISTS (
                    SELECT 1 FROM mail_reviews
                    WHERE mail_reviews.message_id = mails.message_id AND approved
                )
                """,
                (MailStatus.SENDING.value, message_id, MailStatus.PENDING.value),
            )
            return cursor.rowcount == 1

    def release_review(self, message_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE mails SET status = %s WHERE message_id = %s AND status = %s",
                (MailStatus.PENDING.value, message_id, MailStatus.SENDING.value),
            )

    def reject_review(self, message_id: str, rejected_at: datetime) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE mails SET status = %s, processed_at = %s WHERE message_id = %s AND status = %s",
                (MailStatus.REJECTED.value, _ts(rejected_at), message_id, MailStatus.PENDING.value),
            )
            if cursor.rowcount:
                conn.execute("UPDATE mail_reviews SET approved = FALSE WHERE message_id = %s", (message_id,))
            return cursor.rowcount == 1

    def list_mails(
        self, day: str, status: str | None = None, category: str | None = None
    ) -> list[MailRecord]:
        return self.list_mails_between(day, day, status, category)

    def list_mails_between(
        self, start_date: str, end_date: str, status: str | None = None, category: str | None = None
    ) -> list[MailRecord]:
        clauses = ["received_at >= %s AND received_at < %s"]
        params: list[Any] = list(_day_bounds(start_date, end_date))
        if status:
            clauses.append("status = %s")
            params.append(status)
        if category:
            clauses.append("category = %s")
            params.append(category)
        query = "SELECT * FROM mails WHERE " + " AND ".join(clauses) + " ORDER BY received_at DESC"
        with self._connect() as conn:
            return [self._to_record(row) for row in conn.execute(query, params).fetchall()]

    def stats(self, day: str) -> dict[str, int]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*)                                       AS received,
                    COUNT(*) FILTER (WHERE status != %s)           AS filtered,
                    COUNT(*) FILTER (WHERE processed_at IS NOT NULL) AS processed,
                    COUNT(*) FILTER (WHERE status = %s)            AS sent,
                    COUNT(*) FILTER (WHERE status = %s)            AS failed,
                    COUNT(*) FILTER (WHERE status = %s)            AS cancelled,
                    COUNT(*) FILTER (WHERE status = %s)            AS pending,
                    COUNT(*) FILTER (WHERE status = %s)            AS rejected
                FROM mails WHERE received_at >= %s AND received_at < %s
                """,
                (
                    MailStatus.NOT_MATCHED.value,
                    MailStatus.SENT.value,
                    MailStatus.FAILED.value,
                    MailStatus.CANCELLED.value,
                    MailStatus.PENDING.value,
                    MailStatus.REJECTED.value,
                    *_day_bounds(day, day),
                ),
            ).fetchone()
        return {key: _count(value) for key, value in row.items()}

    def failure_breakdown(self, day: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT failure_reason AS reason, failure_detail AS detail, COUNT(*) AS count
                FROM mails
                WHERE status = %s AND received_at >= %s AND received_at < %s
                GROUP BY failure_reason, failure_detail
                ORDER BY count DESC, reason
                """,
                (MailStatus.FAILED.value, *_day_bounds(day, day)),
            ).fetchall()
        return _rows(rows)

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
                "INSERT INTO events (message_id, at, kind, reason, detail, order_number)"
                " VALUES (%s, %s, %s, %s, %s, %s)",
                (message_id, _ts(at), kind, reason, detail, order_number),
            )

    def last_event(self, message_id: str, kind: str) -> dict[str, Any] | None:
        """The newest event of one kind for a mail (e.g. its last ServiceNow update), or None."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, at, kind, reason, detail, order_number FROM events"
                " WHERE message_id = %s AND kind = %s ORDER BY at DESC, id DESC LIMIT 1",
                (message_id, kind),
            ).fetchone()
        return _row(row)

    def last_order_event(self, order_number: str, kind: str) -> dict[str, Any] | None:
        """The newest event of one kind for any mail about this order (e.g. the last note DIA wrote to it)."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, message_id, at, kind, reason, detail, order_number FROM events"
                " WHERE order_number = %s AND kind = %s ORDER BY at DESC, id DESC LIMIT 1",
                (order_number, kind),
            ).fetchone()
        return _row(row)

    def list_events(self, message_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, at, kind, reason, detail, order_number FROM events"
                " WHERE message_id = %s ORDER BY at, id",
                (message_id,),
            ).fetchall()
        return _rows(rows)

    def list_events_between(self, start_date: str, end_date: str, limit: int = 500) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT e.id, e.message_id, e.at, e.kind, e.reason, e.detail, e.order_number,
                       m.subject, m.category
                FROM events e LEFT JOIN mails m ON m.message_id = e.message_id
                WHERE e.at >= %s AND e.at < %s
                ORDER BY e.at DESC, e.id DESC
                LIMIT %s
                """,
                (*_day_bounds(start_date, end_date), limit),
            ).fetchall()
        return _rows(rows)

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
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (message_id, _ts(at), route, ", ".join(to), ", ".join(bcc), subject, html),
            )

    def list_sent_emails(self, message_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, message_id, at, route, to_addrs, bcc_addrs, subject FROM sent_emails
                WHERE message_id = %s ORDER BY at, id
                """,
                (message_id,),
            ).fetchall()
        return _rows(rows)

    def list_order_sent_emails(self, message_id: str, order_number: str | None) -> list[dict[str, Any]]:
        """Emails DIA sent for this mail and for every other mail about the same order, oldest first."""
        if not order_number:
            return self.list_sent_emails(message_id)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT s.id, s.message_id, s.at, s.route, s.to_addrs, s.bcc_addrs, s.subject FROM sent_emails s
                WHERE s.message_id = %s
                   OR s.message_id IN (SELECT message_id FROM events WHERE order_number = %s)
                ORDER BY s.at, s.id
                """,
                (message_id, order_number),
            ).fetchall()
        return _rows(rows)

    def get_sent_email(self, email_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM sent_emails WHERE id = %s", (email_id,)).fetchone()
        return _row(row)

    def record_run(
        self, started_at: datetime, finished_at: datetime, fetched: int, new_mails: int, error: str | None
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO runs (started_at, finished_at, fetched, new_mails, error) VALUES (%s, %s, %s, %s, %s)",
                (_ts(started_at), _ts(finished_at), fetched, new_mails, error),
            )

    def last_runs(self) -> dict[str, Any]:
        with self._connect() as conn:
            last = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
            ok = conn.execute("SELECT * FROM runs WHERE error IS NULL ORDER BY id DESC LIMIT 1").fetchone()
        return {"last": _row(last), "last_successful": _row(ok)}

    def close_mail(self, message_id: str, closed_at: datetime) -> bool:
        """Mark a failed or pending mail as handled outside DIA. Nothing is sent or updated."""
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE mails SET status = %s, processed_at = %s WHERE message_id = %s AND status IN (%s, %s)",
                (
                    MailStatus.CLOSED.value,
                    _ts(closed_at),
                    message_id,
                    MailStatus.FAILED.value,
                    MailStatus.PENDING.value,
                ),
            )
            if cursor.rowcount:
                conn.execute("UPDATE mail_reviews SET approved = FALSE WHERE message_id = %s", (message_id,))
            return cursor.rowcount == 1

    def list_comparisons_between(self, start_date: str, end_date: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT m.message_id, m.subject, m.status, m.received_at,
                       c.field, c.label, c.servicenow_column, c.mail_value, c.servicenow_value, c.result
                FROM comparisons c JOIN mails m ON m.message_id = c.message_id
                WHERE m.received_at >= %s AND m.received_at < %s
                ORDER BY m.received_at DESC, m.message_id, c.id
                """,
                _day_bounds(start_date, end_date),
            ).fetchall()
        return _rows(rows)

    def list_checks(self, message_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT field, label, servicenow_column, mail_value, servicenow_value, result
                FROM comparisons WHERE message_id = %s ORDER BY id
                """,
                (message_id,),
            ).fetchall()
        return _rows(rows)

    def overview(self, start_date: str, end_date: str) -> dict[str, Any]:
        """Totals, problem reasons and per-template counts for mails received in the date range."""
        bounds = _day_bounds(start_date, end_date)
        with self._connect() as conn:
            totals = conn.execute(
                """
                SELECT
                    COUNT(*) AS received,
                    COUNT(*) FILTER (WHERE status = 'SENT') AS sent,
                    COUNT(*) FILTER (WHERE status = 'PENDING') AS pending,
                    COUNT(*) FILTER (WHERE status = 'PENDING'
                                     AND failure_reason IN ('MISSING_FIELD', 'INVALID_FORMAT')) AS pending_fix,
                    COUNT(*) FILTER (WHERE status = 'FAILED' AND failure_reason = 'ORDER_NOT_FOUND') AS fallouts_open,
                    COUNT(*) FILTER (WHERE status = 'FAILED' AND failure_reason != 'ORDER_NOT_FOUND') AS failed_open,
                    -- Not sent, in two groups: waiting for a reviewer (pending or failed, not a fallout) and fallouts.
                    COUNT(*) FILTER (WHERE status = 'PENDING' OR (status = 'FAILED'
                                     AND COALESCE(failure_reason, '') != 'ORDER_NOT_FOUND')) AS review_open,
                    COUNT(*) FILTER (WHERE status IN ('PENDING', 'FAILED')) AS not_sent,
                    COUNT(*) FILTER (WHERE status IN ('NOT_MATCHED', 'CANCELLED')) AS skipped,
                    COUNT(*) FILTER (WHERE status = 'REJECTED') AS rejected,
                    COUNT(*) FILTER (WHERE status = 'CLOSED') AS closed
                FROM mails WHERE received_at >= %s AND received_at < %s
                """,
                bounds,
            ).fetchone()
            fallouts = conn.execute(
                """
                SELECT COUNT(DISTINCT e.message_id) AS n FROM events e JOIN mails m ON m.message_id = e.message_id
                WHERE e.kind = 'FALLOUT' AND m.received_at >= %s AND m.received_at < %s
                """,
                bounds,
            ).fetchone()["n"]
            reasons = conn.execute(
                """
                SELECT reason, COUNT(*) AS count FROM (
                    SELECT DISTINCT e.message_id, e.reason FROM events e
                    JOIN mails m ON m.message_id = e.message_id
                    WHERE e.kind = ANY(%s) AND e.reason IS NOT NULL
                      AND m.received_at >= %s AND m.received_at < %s
                ) AS problems GROUP BY reason ORDER BY count DESC, reason
                """,
                (list(PROBLEM_KINDS), *bounds),
            ).fetchall()
            templates = conn.execute(
                """
                SELECT category, COUNT(*) AS received,
                       COUNT(*) FILTER (WHERE status IN ('PENDING', 'FAILED', 'SENDING')) AS open
                FROM mails WHERE category IS NOT NULL AND received_at >= %s AND received_at < %s
                GROUP BY category
                """,
                bounds,
            ).fetchall()
            open_now = conn.execute(
                """
                SELECT COUNT(*) FILTER (WHERE status = 'PENDING') AS pending,
                       COUNT(*) FILTER (WHERE status = 'FAILED' AND failure_reason = 'ORDER_NOT_FOUND') AS fallouts,
                       COUNT(*) FILTER (WHERE status = 'FAILED' AND failure_reason != 'ORDER_NOT_FOUND') AS failed
                FROM mails
                """
            ).fetchone()
        result = {key: _count(value) for key, value in totals.items()}
        result["fallouts"] = _count(fallouts)
        return {
            "totals": result,
            "reasons": [{"reason": row["reason"], "count": _count(row["count"])} for row in reasons],
            "templates": [
                {"category": row["category"], "received": _count(row["received"]), "open": _count(row["open"])}
                for row in templates
            ],
            "open_now": {key: _count(value) for key, value in open_now.items()},
        }

    # --- email audit trail -------------------------------------------------------------------------

    def save_audit(self, entry: dict[str, Any]) -> None:
        """Add one email audit row. Keys are the email_audit columns (id is assigned)."""
        values = dict(entry)
        for key in ("servicenow_fields", "sharepoint_fields"):
            if values.get(key) is not None:
                values[key] = Jsonb(values[key])
        for key in ("recorded_at", "lumen_received_at", "email_sent_at", "servicenow_updated_at",
                    "sharepoint_updated_at"):
            values[key] = _ts(values.get(key))
        for key in ("email_to", "email_bcc"):
            if values.get(key) is not None:
                values[key] = list(values[key])
        columns = list(values)
        with self._connect() as conn:
            conn.execute(
                f"INSERT INTO email_audit ({', '.join(columns)}) VALUES ({', '.join(['%s'] * len(columns))})",
                [values[column] for column in columns],
            )

    def list_audit(
        self, message_id: str | None = None, order_number: str | None = None, limit: int = 500
    ) -> list[dict[str, Any]]:
        """Email audit rows, newest first, for one mail, one order, or all."""
        clauses, params = [], []
        if message_id:
            clauses.append("message_id = %s")
            params.append(message_id)
        if order_number:
            clauses.append("order_number = %s")
            params.append(order_number)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM email_audit {where} ORDER BY recorded_at DESC, id DESC LIMIT %s",
                (*params, limit),
            ).fetchall()
        return _rows(rows)

    @staticmethod
    def _to_record(row: dict[str, Any]) -> MailRecord:
        processed = row["processed_at"]
        return MailRecord(
            message_id=row["message_id"],
            subject=row["subject"],
            sender=row["sender"],
            received_at=row["received_at"].astimezone(),
            status=MailStatus(row["status"]),
            category=row["category"],
            failure_reason=FailureReason(row["failure_reason"]) if row["failure_reason"] else None,
            failure_detail=row["failure_detail"],
            # Written as local time without a zone; read back the same way.
            processed_at=processed.astimezone().replace(tzinfo=None) if processed else None,
            body_text=row["body_text"],
            body_html=row["body_html"],
        )
