"""One daily summary of the schema catalog problems.

Before, the hourly refresh sent one DM for each connection that stopped and
one more when it recovered, each with a raw driver error. One closed network
path sent twelve DMs.

The summary has one line for each cause, splits New, Continuing and Fixed,
and goes at most once a day. These tests hold the decisions that have an
obvious wrong version.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from queryhub import schema_refresh_digest as digest

T0 = datetime(2026, 12, 25, 6, 0, tzinfo=timezone.utc)


def row(alias, *, engine="postgres", error="*: unreachable: OperationalError",
        alerted=None, recovered=None, reported=None, tid=None):
    return {"target_server_id": tid or abs(hash(alias)) % 10_000, "alias": alias,
            "engine": engine, "last_error": error, "alerted_at": alerted,
            "recovered_at": recovered, "reported_at": reported}


# ---------------------------------------------------------------------------
# the cause
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("error,label", [
    ("*: unreachable: OperationalError", "The server does not answer"),
    ("app: failed: OperationalError: connection timeout expired",
     "The server does not answer"),
    ('app: failed: OperationalError: FATAL:  password authentication failed '
     'for user "x"', "The login failed"),
    ('app: failed: OperationalError: FATAL:  database "app" does not exist',
     "The database does not exist"),
    ('app: failed: InsufficientPrivilege: permission denied for database "app"',
     "The login has no permission"),
    ("*: skipped: no RO credential", "The connection has no RO credential"),
    ("no databases enumerated", "The server lists no database"),
    ("app: failed: ValueError: boom", "Other error"),
    (None, "Other error"),
])
def test_an_error_becomes_a_short_cause(error, label):
    assert digest.cause(error) == label


def test_a_login_failure_is_not_read_as_a_network_problem():
    """The libpq text of a wrong password starts with "connection to server".
    The login cause must win."""
    error = ('app: failed: OperationalError: connection to server at "h" failed: '
             'FATAL:  password authentication failed for user "x"')
    assert digest.cause(error) == "The login failed"


# ---------------------------------------------------------------------------
# new, continuing, fixed
# ---------------------------------------------------------------------------

def test_an_open_problem_that_no_summary_showed_is_new():
    new, continuing, fixed = digest.split([row("a", alerted=T0)])
    assert [r["alias"] for r in new] == ["a"]
    assert not continuing and not fixed


def test_an_open_problem_that_a_summary_showed_continues():
    shown = row("a", alerted=T0, reported=T0 + timedelta(hours=3))
    new, continuing, fixed = digest.split([shown])
    assert [r["alias"] for r in continuing] == ["a"]
    assert not new and not fixed


def test_a_problem_that_opened_again_after_a_summary_is_new():
    again = row("a", alerted=T0 + timedelta(days=2), reported=T0)
    new, continuing, _ = digest.split([again])
    assert [r["alias"] for r in new] == ["a"] and not continuing


def test_a_recovery_shows_once():
    closed = T0 + timedelta(hours=5)
    new, continuing, fixed = digest.split([row("a", recovered=closed, reported=T0)])
    assert [r["alias"] for r in fixed] == ["a"] and not new and not continuing
    _, _, fixed = digest.split([row("a", recovered=closed,
                                    reported=closed + timedelta(hours=1))])
    assert not fixed


def test_a_healthy_connection_is_in_no_group():
    assert digest.split([row("a")]) == ([], [], [])


# ---------------------------------------------------------------------------
# the text
# ---------------------------------------------------------------------------

def test_one_cause_is_one_line():
    new = [row(f"ch-{i}", engine="clickhouse", alerted=T0) for i in range(12)]
    body = digest.text(new, [], [])
    bullets = [line for line in body.splitlines() if line.startswith("•")]
    assert len(bullets) == 1
    assert "The server does not answer" in bullets[0]
    assert "ClickHouse" in bullets[0] and "12 connections" in bullets[0]
    assert "+2" in bullets[0], "a long list of names is cut"


def test_the_text_has_no_raw_error():
    body = digest.text([row("a", alerted=T0, error="app: failed: OperationalError: "
                            "FATAL:  password authentication failed for user \"svc\"")],
                       [], [])
    assert "OperationalError" not in body and "FATAL" not in body and "svc" not in body


def test_the_three_groups_show_in_order():
    body = digest.text([row("n", alerted=T0)],
                       [row("c", alerted=T0, reported=T0)],
                       [row("f", recovered=T0)])
    assert body.index("*New (1)*") < body.index("*Continuing (1)*") < body.index("*Fixed (1):*")
    assert "`n`" in body and "`c`" in body and "`f`" in body


def test_a_day_with_only_continuing_problems_sends_nothing():
    """The admins already read about them. A DM each day for a problem that
    lasts a week is the DM that people stop reading."""
    assert digest.text([], [row("c", alerted=T0, reported=T0)], []) is None
    assert digest.text([], [], []) is None


def test_a_recovery_alone_sends_a_summary():
    body = digest.text([], [], [row("f", recovered=T0)])
    assert body.startswith(":white_check_mark:")
    assert "old snapshot" not in body


# ---------------------------------------------------------------------------
# once a day
# ---------------------------------------------------------------------------

def test_no_summary_before_the_hour():
    now = datetime(2026, 12, 25, 8, 59)
    assert digest.due(now, None, 9) is False


def test_one_summary_a_day():
    morning = datetime(2026, 12, 25, 9, 5)
    assert digest.due(morning, None, 9) is True
    assert digest.due(morning, datetime(2026, 12, 24, 9, 5), 9) is True
    assert digest.due(datetime(2026, 12, 25, 14, 0), morning, 9) is False


def _wire(monkeypatch, rows, last):
    marked = []
    monkeypatch.setattr(digest.cfg, "get_int", lambda key, default: default)
    monkeypatch.setattr(digest.display_time, "display_tz", lambda: timezone.utc)
    monkeypatch.setattr(digest, "rows", lambda: rows)
    monkeypatch.setattr(digest, "last_sent", lambda: last)
    monkeypatch.setattr(digest, "mark", lambda ids: marked.append(sorted(ids)))
    monkeypatch.setattr(digest, "due", lambda now, last_sent, hour: True)
    return marked


def test_a_sent_summary_marks_every_row_it_showed(monkeypatch):
    rows = [row("n", alerted=T0, tid=1), row("c", alerted=T0, reported=T0, tid=2),
            row("f", recovered=T0, tid=3), row("ok", tid=4)]
    marked = _wire(monkeypatch, rows, None)
    sent = []
    assert digest.send_if_due(lambda text: sent.append(text) or 2) is True
    assert len(sent) == 1
    assert marked == [[1, 2, 3]]


def test_a_summary_that_reached_nobody_marks_nothing(monkeypatch):
    """Slack is down: the next hourly run must send the same summary."""
    marked = _wire(monkeypatch, [row("n", alerted=T0, tid=1)], None)
    assert digest.send_if_due(lambda text: 0) is False
    assert marked == []


def test_nothing_to_say_sends_nothing(monkeypatch):
    marked = _wire(monkeypatch, [row("c", alerted=T0, reported=T0, tid=2)], None)
    sent = []
    assert digest.send_if_due(lambda text: sent.append(text) or 1) is False
    assert sent == [] and marked == []
