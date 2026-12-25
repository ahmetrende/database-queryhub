"""A local account (`local:<name>`) has no Slack user.

Every DM to one failed with `user_not_found` and wrote a traceback, for each
admin notice. An authorization event for a team with a local member also stayed
in the outbox, so the other members could get the same message again.
"""
import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from queryhub import (
    admins,
    auto_approve_requests,
    executor,
    grant_expiry,
    grants,
    local_users,
    people_sync,
    service_writes,
    slack_client,
)
from queryhub import config as cfg
from queryhub.slack_app import access, notifications

SRC = Path(local_users.__file__).parent
PEOPLE = [{"slack_user_id": "local:alice", "name": "Alice"},
          {"slack_user_id": "U0TESTUSER1", "name": "Test"}]


class _Slack:
    """Answers like Slack: a local id is `user_not_found`."""
    def __init__(self):
        self.opened = []

    def conversations_open(self, users):
        self.opened.append(users)
        if users.startswith("local:"):
            raise RuntimeError("user_not_found")
        return {"channel": {"id": "D1"}}

    def chat_postMessage(self, **kw):
        return {"ts": "1.0", "channel": kw["channel"]}


@pytest.fixture
def slack(monkeypatch):
    client = _Slack()
    monkeypatch.setattr(cfg, "ENV", SimpleNamespace(
        slack_enabled=True, slack_bot_token="x"))
    monkeypatch.setattr(cfg, "get_setting", lambda key, default=None: default)
    monkeypatch.setattr(admins, "list_active", lambda: list(PEOPLE))
    monkeypatch.setattr(admins, "is_super_admin", lambda uid: True)
    monkeypatch.setattr(slack_client, "make", lambda **kw: client)
    monkeypatch.setattr(notifications, "_post",
                        lambda c, **kw: {"ts": "1.0", "channel": kw["channel"]})
    return client


def test_has_slack():
    assert local_users.has_slack("U0TESTUSER1")
    assert not local_users.has_slack("local:alice")
    assert not local_users.has_slack("")
    assert not local_users.has_slack(None)


def test_a_service_notice_goes_to_slack_admins_only(slack, caplog):
    notifications.dm_admins_now(slack, "back online")
    assert slack.opened == ["U0TESTUSER1"]
    assert "failed" not in caplog.text


def test_dm_requester_skips_a_local_account(slack):
    assert notifications.dm_requester(slack, "local:alice", "hi") is None
    assert slack.opened == []


@pytest.mark.parametrize("send", [
    lambda c: people_sync.send_report(c, "report"),
    lambda c: notifications.deliver_auto_approve_fyi(
        c, {"id": 1, "query": "select 1"}, "ran", quiet=False),
    lambda c: grants.notify_grantee("local:alice", "U0TESTUSER1", ["db-1"], "ro", None),
    lambda c: grants.notify_grantee_revoked("local:alice", "U0TESTUSER1", "db-1", "ro"),
    lambda c: service_writes.send_dm("local:alice", "used"),
], ids=["people-sync", "auto-approve", "granted", "revoked", "service"])
def test_no_sender_opens_a_dm_to_a_local_account(slack, send, caplog):
    send(slack)
    assert "local:alice" not in slack.opened
    assert "failed" not in caplog.text


def test_the_approval_cards_skip_a_local_admin(slack, monkeypatch):
    from queryhub import access_requests
    monkeypatch.setattr(access, "admin_dm_blocks", lambda *a, **k: [])
    monkeypatch.setattr(access_requests, "record_admin_dm", lambda *a: None)
    row = {"id": 1, "requester_slack_id": "U0TESTUSER1"}
    assert access.dm_admins(slack, row, None, PEOPLE) == "1.0"

    from queryhub.slack_app import ro_window
    monkeypatch.setattr(ro_window, "admin_dm_blocks", lambda *a: [])
    monkeypatch.setattr(auto_approve_requests, "record_admin_dm", lambda *a: None)
    assert auto_approve_requests._dm_admins(slack, row, "db-1", PEOPLE) == 1
    assert slack.opened == ["U0TESTUSER1", "U0TESTUSER1"]


def test_a_result_is_not_sent_to_a_local_requester(slack, monkeypatch):
    monkeypatch.setattr(cfg, "get_bool", lambda key, default=False: True)
    row = {"origin": "web", "requester_slack_id": "local:alice"}
    assert executor._deliver_result_to_requester(row) is False
    assert executor._deliver_result_to_requester(
        {**row, "requester_slack_id": "U0TESTUSER1"}) is True


def test_an_expiry_warning_for_a_local_account_is_closed(slack, monkeypatch):
    """Recorded with nobody told, so the sweep does not read it each minute."""
    done = []
    monkeypatch.setattr(grant_expiry, "is_enabled", lambda: True)
    monkeypatch.setattr(grant_expiry, "thresholds", lambda: [24])
    monkeypatch.setattr(grant_expiry, "due", lambda h, floor: [{"id": 7}])
    monkeypatch.setattr(grant_expiry, "recipients_for", lambda g: ["local:alice"])
    monkeypatch.setattr(grant_expiry, "_record", lambda g, h, n: done.append((g["id"], n)))
    grant_expiry.sweep(slack)
    assert done == [(7, 0)]
    assert slack.opened == []


# The first takes the id from a Slack click. `maybe_prompt` checks for the second.
_CHECKED_BEFORE = {("slack_app/handlers.py", "handle_favorite_button"),
                   ("ratings.py", "_post_prompt")}


def test_every_function_that_opens_a_dm_checks_the_account():
    """A new sender must decide what a local account gets."""
    missing = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef):
                continue
            text = ast.unparse(fn)
            if ".conversations_open(" not in text:
                continue
            if any(w in text for w in ("has_slack", "with_slack",
                                       "_deliver_result_to_requester")):
                continue
            missing.append((str(path.relative_to(SRC)), fn.name))
    assert set(missing) <= _CHECKED_BEFORE, missing
