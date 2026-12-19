"""A super-admin's script with VACUUM runs in autocommit (no live DB).

Operator decision, 2026-12-19: a super-admin runs a script as in a desktop
client. PostgreSQL refuses some statements in a transaction block, for
example VACUUM and CREATE INDEX CONCURRENTLY. A script that holds one of them
used to go to the DBA team. A super-admin's script now runs in autocommit, one
statement at a time. QueryHub asks first, and a failure message says which
statements already committed. Anyone else's script goes to the DBA team, as
before.
"""
from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest

from queryhub import executor
from queryhub import query_safety as qs


def _stmt(text, kind="ddl"):
    return SimpleNamespace(rewritten=text, kind=kind)


VACUUM = _stmt("VACUUM ANALYZE t")
UPDATE = _stmt("UPDATE t SET a = 1 WHERE id = 1", "rw")
SET = _stmt("SET LOCAL maintenance_work_mem = '1GB'", "set")


# --- how a request runs ---------------------------------------------------------

@pytest.mark.parametrize("main,prelude,unrestricted,mode", [
    ([VACUUM], [], False, "autocommit"),
    ([VACUUM], [], True, "autocommit"),
    ([UPDATE, UPDATE], [], True, "transaction"),
    ([UPDATE], [SET], True, "transaction"),
    ([UPDATE, VACUUM], [], True, "script"),
    ([VACUUM], [SET], True, "script"),
    ([UPDATE, VACUUM], [], False, "escalate"),
    ([VACUUM], [SET], False, "escalate"),
])
def test_the_run_mode(main, prelude, unrestricted, mode):
    assert executor._txn_mode(main, prelude, unrestricted) == mode


def test_a_comment_does_not_count():
    note = _stmt("SELECT 1 -- VACUUM later", "ro")
    assert executor._txn_mode([note, note], [], True) == "transaction"


@pytest.mark.parametrize("before,after", [
    ("SET LOCAL maintenance_work_mem = '1GB'", "SET maintenance_work_mem = '1GB'"),
    ("SET LOCAL ROLE app_owner", "SET ROLE app_owner"),
    ("set local TIME ZONE 'UTC'", "SET TIME ZONE 'UTC'"),
    ("SET search_path = app", "SET search_path = app"),
])
def test_a_prelude_set_becomes_a_session_set(before, after):
    """SET LOCAL does nothing in autocommit."""
    assert executor._session_set(before) == after


# --- the question at submit time ------------------------------------------------

SCRIPT = "UPDATE t SET a = 1 WHERE id = 1; VACUUM ANALYZE t"


def test_a_super_admin_is_asked_first():
    r = qs.analyze(SCRIPT, unrestricted=True)
    assert not r.blocked, r.blockers
    assert qs._SCRIPT_AUTOCOMMIT_COST in r.confirmations


@pytest.mark.parametrize("sql", [
    "VACUUM ANALYZE t",
    "SET maintenance_work_mem = '1GB'; VACUUM ANALYZE t",
    "UPDATE t SET a = 1 WHERE id = 1; SELECT 1",
])
def test_no_question_when_nothing_can_stay_half_done(sql):
    r = qs.analyze(sql, unrestricted=True)
    assert qs._SCRIPT_AUTOCOMMIT_COST not in r.confirmations


def test_everyone_else_gets_no_question():
    """Their script goes to the DBA team, so there is nothing to confirm."""
    assert qs._SCRIPT_AUTOCOMMIT_COST not in qs.analyze(SCRIPT).confirmations


# --- the failure message --------------------------------------------------------

@pytest.mark.parametrize("progress,text", [
    (None, ""),
    ((0, 3), ""),
    ((1, 3), "Statement 1 of 3 ran and stays committed: this script ran in "
             "autocommit. Statement 2 failed. "),
    ((2, 3), "Statements 1-2 of 3 ran and stay committed: this script ran in "
             "autocommit. Statement 3 failed. "),
])
def test_the_note_says_what_committed(progress, text):
    request = {"id": 5} if progress is None else {"id": 5, "_script_progress": progress}
    assert executor._script_note(request) == text


class _Cur:
    rowcount = 1

    def __init__(self, seen):
        self.seen = seen

    def execute(self, sql, params=None):
        self.seen.append(params)

    def fetchone(self):
        return None


@pytest.fixture
def fail_env(monkeypatch):
    seen: list = []

    @contextlib.contextmanager
    def txn():
        yield _Cur(seen)

    monkeypatch.setattr(executor.db, "transaction", txn)
    monkeypatch.setattr(executor.audit, "log_in", lambda *a, **k: None)
    monkeypatch.setattr(executor.notifications, "update_all_admin_messages",
                        lambda *a, **k: None)
    monkeypatch.setattr(executor, "_deliver_result_to_requester", lambda r: False)
    monkeypatch.setattr(executor, "_notify_admins_escalation", lambda *a, **k: None,
                        raising=False)
    return seen


def test_a_failed_script_names_what_committed(fail_env):
    executor._fail(None, {"id": 5, "_script_progress": (2, 3)}, "boom")
    message = fail_env[0][0]
    assert message.startswith("Statements 1-2 of 3 ran and stay committed")
    assert message.endswith("boom")


def test_any_other_failure_keeps_its_message(fail_env):
    executor._fail(None, {"id": 5}, "boom")
    assert fail_env[0][0] == "boom"
