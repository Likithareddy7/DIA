"""The dashboard's date range is in local days, while MailDev times are stored in UTC."""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone

import pytest

from dia.domain import MailRecord, MailStatus
from dia.storage import MailRepository


@pytest.fixture
def new_york_time():
    """Run in US Eastern time (EST, UTC-5 in December), like the demo laptop."""
    old = os.environ.get("TZ")
    os.environ["TZ"] = "America/New_York"
    time.tzset()
    yield
    if old is None:
        del os.environ["TZ"]
    else:
        os.environ["TZ"] = old
    time.tzset()


def _record(message_id: str, received_at: datetime) -> MailRecord:
    return MailRecord(message_id=message_id, subject="IP Config - Brightspeed Order OPP-0401",
                      sender="orderspecialist@lutest.com", received_at=received_at, status=MailStatus.SENT)


def test_evening_mail_in_utc_counts_on_the_local_day(tmp_path, new_york_time):
    repository = MailRepository(tmp_path / "dia.db")
    # 10:07 pm EST on 7 Dec is 03:07 UTC on 8 Dec.
    repository.save(_record("utc-evening", datetime(2026, 12, 8, 3, 7, tzinfo=timezone.utc)))
    repository.save(_record("local-morning", datetime(2026, 12, 7, 9, 0)))  # no zone: already local

    shown = {r.message_id for r in repository.list_mails_between("2026-11-08", "2026-12-07")}
    assert shown == {"utc-evening", "local-morning"}
    assert repository.overview("2026-11-08", "2026-12-07")["totals"]["received"] == 2
    assert not repository.list_mails_between("2026-12-08", "2026-12-08")
