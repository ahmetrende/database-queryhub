"""The DM route of the service door: `POST /api/service/v1/dm`.

A key sends only to its own recipients, an hourly limit holds, the audit row
comes before the send, and no audit row holds the text. No database and no
Slack: both are fakes.
"""
import hashlib
import logging
from contextlib import contextmanager

import pytest
from starlette.testclient import TestClient

from queryhub import config as cfg
from queryhub import db, service_keys, slack_client
from queryhub.web import app as web_app
from queryhub.web import routes_service

KEY = "qhs_1a2b3c4d_" + "A" * 43
AUTH = {"Authorization": f"Bearer {KEY}"}
URL = "/api/service/v1/dm"
ONE = "U0TESTAAA1"
TWO = "U0TESTBBB2"
OTHER = "U0TESTCCC3"
TEXT = "The nightly job ended. Link: https://example.invalid/once/abc"


class _Env:
    """The real environment config, with Slack on."""

    slack_enabled = True
    slack_bot_token = "test-token"

    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.fixture
def world(monkeypatch):
    logging.disable(logging.CRITICAL)
    state = {"scopes": ["dm:send"], "recipients": [ONE], "sent_count": 0,
             "events": [], "audit": [], "posted": [], "fail": None}

    def fetch_one(sql, params=None):
        assert "FROM service_principal" in sql, sql[:80]
        return {"id": 7, "name": "host-notify", "key_prefix": "1a2b3c4d",
                "key_sha256": hashlib.sha256(KEY.encode()).hexdigest(),
                "scopes": state["scopes"],
                "dm_recipients": state["recipients"], "stale": False}

    class Cur:
        def execute(self, sql, params=None):
            state["events"].append(sql.split()[1])

        def fetchone(self):
            return {"n": state["sent_count"]}

    @contextmanager
    def transaction():
        yield Cur()
        state["events"].append("commit")

    def record(actor, name, action, details):
        state["audit"].append((actor, name, action, details))
        state["events"].append(action)

    class Client:
        def conversations_open(self, users):
            state["events"].append("open")
            if state["fail"]:
                raise state["fail"]
            return {"channel": {"id": f"D-{users}"}}

        def chat_postMessage(self, **kw):
            state["events"].append("post")
            state["posted"].append(kw)

    monkeypatch.setattr(db, "init_pool", lambda: None)
    from queryhub.slack_app import notifications
    monkeypatch.setattr(notifications, "announce_restart", lambda *a, **k: None)
    monkeypatch.setattr(service_keys.db, "fetch_one", fetch_one)
    monkeypatch.setattr(routes_service.db, "transaction", transaction)
    monkeypatch.setattr(routes_service.audit, "log_in",
                        lambda cur, rid, actor, name, action, details:
                        record(actor, name, action, details))
    monkeypatch.setattr(routes_service.audit, "log",
                        lambda rid, actor, name, action, details:
                        record(actor, name, action, details))
    real = cfg.get_setting
    monkeypatch.setattr(cfg, "get_setting",
                        lambda k, d=None: "on" if k == "service_door_enabled"
                        else real(k, d))
    real_int = cfg.get_int
    monkeypatch.setattr(cfg, "get_int",
                        lambda k, *a, **kw: 30 if k == "service_dm_max_per_hour"
                        else real_int(k, *a, **kw))
    monkeypatch.setattr(slack_client, "make", lambda **kw: Client())
    with TestClient(web_app.create_app()) as c:
        # `create_app` reads the real profile. The route reads it at call time.
        monkeypatch.setattr(cfg, "ENV", _Env(cfg.ENV))
        state["client"] = c
        yield state
    logging.disable(logging.NOTSET)


def _post(world, body, headers=AUTH):
    return world["client"].post(URL, json=body, headers=headers)


def _code(r):
    return (r.json().get("error") or {}).get("code")


def test_no_key_gets_401(world):
    r = _post(world, {"text": TEXT}, headers={})
    assert r.status_code == 401 and _code(r) == "unauthenticated", r.text


def test_a_key_without_the_scope_gets_403(world):
    world["scopes"] = ["access:read", "access:write"]
    r = _post(world, {"text": TEXT})
    assert r.status_code == 403 and _code(r) == "scope_missing", r.text
    assert world["posted"] == []


@pytest.mark.parametrize("body", [
    {"text": TEXT, "channel": "x"},
    {},
    {"text": "   "},
    {"text": "x" * 3001},
    {"text": 5},
    {"text": TEXT, "to": 5},
    {"text": TEXT, "username": ""},
    {"text": TEXT, "username": "x" * 41},
    {"text": TEXT, "username": "a\nb"},
    {"text": TEXT, "iconEmoji": "bell"},
    {"text": TEXT, "iconEmoji": ":Bell:"},
    ["text"],
])
def test_a_bad_body_gets_400_and_no_audit_row(world, body):
    r = _post(world, body)
    assert r.status_code == 400 and _code(r) == "bad_request", r.text
    assert world["audit"] == [] and world["posted"] == []


def test_a_body_that_is_not_json_gets_400(world):
    r = world["client"].post(URL, content=b"{", headers=AUTH)
    assert r.status_code == 400 and _code(r) == "bad_request", r.text


def test_a_text_of_3000_characters_is_sent(world):
    assert _post(world, {"text": "x" * 3000}).status_code == 200


def test_to_is_required_with_two_recipients(world):
    world["recipients"] = [ONE, TWO]
    r = _post(world, {"text": TEXT})
    assert r.status_code == 400 and _code(r) == "bad_request", r.text
    r = _post(world, {"text": TEXT, "to": TWO})
    assert r.status_code == 200 and r.json()["to"] == TWO, r.text


def test_one_recipient_is_the_default(world):
    r = _post(world, {"text": TEXT})
    assert r.status_code == 200, r.text
    assert r.json() == {"sent": True, "to": ONE, "remainingThisHour": 29}


def test_another_recipient_gets_403_and_an_audit_row(world):
    r = _post(world, {"text": TEXT, "to": OTHER})
    assert r.status_code == 403 and _code(r) == "recipient_not_allowed", r.text
    [(actor, name, action, details)] = world["audit"]
    assert (actor, name) == ("svc:host-notify", "host-notify (service)")
    assert action == "service_dm_refused"
    assert details["code"] == "recipient_not_allowed" and details["to"] == OTHER
    assert world["posted"] == []


def test_the_limit_gets_429_and_no_slack_call(world):
    world["sent_count"] = 30
    r = _post(world, {"text": TEXT})
    assert r.status_code == 429 and _code(r) == "rate_limited", r.text
    assert r.headers["retry-after"] == "3600"
    assert "open" not in world["events"]
    assert [a[2] for a in world["audit"]] == ["service_dm_refused"]


def test_the_audit_row_commits_before_the_slack_call(world):
    assert _post(world, {"text": TEXT}).status_code == 200
    events = world["events"]
    assert events.index("service_dm") < events.index("commit") < events.index("open")


def test_the_fields_reach_slack(world):
    r = _post(world, {"text": f"  {TEXT}  ", "username": "Night job",
                      "iconEmoji": ":bell:"})
    assert r.status_code == 200, r.text
    assert world["posted"] == [{"channel": f"D-{ONE}", "text": TEXT,
                                "unfurl_links": False, "username": "Night job",
                                "icon_emoji": ":bell:"}]


def test_no_optional_field_reaches_slack_when_absent(world):
    assert _post(world, {"text": TEXT}).status_code == 200
    assert set(world["posted"][0]) == {"channel", "text", "unfurl_links"}


def test_the_audit_row_holds_the_hash_and_not_the_text(world):
    assert _post(world, {"text": TEXT}).status_code == 200
    [(_, _, action, details)] = world["audit"]
    assert action == "service_dm"
    assert details["text_sha256"] == hashlib.sha256(TEXT.encode()).hexdigest()
    assert details["text_chars"] == len(TEXT)
    assert details["via"] == "host-notify" and details["to"] == ONE
    assert TEXT not in str(details) and "example.invalid" not in str(details)


def test_slack_that_does_not_answer_gets_503(world):
    world["fail"] = slack_client.SlackUnreachable("no route")
    r = _post(world, {"text": TEXT})
    assert r.status_code == 503 and _code(r) == "slack_unavailable", r.text
    assert [a[2] for a in world["audit"]] == ["service_dm", "service_dm_failed"]
    assert world["audit"][1][3]["error"] == "SlackUnreachable"
    assert TEXT not in str(world["audit"])


def test_a_slack_api_error_gets_502(world):
    errors = pytest.importorskip("slack_sdk.errors")
    world["fail"] = errors.SlackApiError(
        "refused", {"ok": False, "error": "channel_not_found"})
    r = _post(world, {"text": TEXT})
    assert r.status_code == 502 and _code(r) == "slack_refused", r.text
    assert "channel_not_found" in r.json()["error"]["message"]
    assert world["audit"][-1][2] == "service_dm_failed"
    assert world["audit"][-1][3]["error"] == "channel_not_found"


def test_slack_off_gets_503_and_no_audit_row(world, monkeypatch):
    env = _Env(cfg.ENV)
    env.slack_enabled = False
    monkeypatch.setattr(cfg, "ENV", env)
    r = _post(world, {"text": TEXT})
    assert r.status_code == 503 and _code(r) == "slack_unavailable", r.text
    assert world["audit"] == [] and world["posted"] == []


# ---- the keys -------------------------------------------------------------

def test_dm_send_is_a_scope():
    assert service_keys.check_scopes(["dm:send", "access:read"]) == [
        "access:read", "dm:send"]


@pytest.mark.parametrize("scopes,recipients,err", [
    (["dm:send"], None, "at least one DM recipient"),
    (["dm:send"], ["", " "], "at least one DM recipient"),
    (["dm:send"], [f"U0TEST{i:04d}" for i in range(11)], "at most 10"),
    (["dm:send"], ["someone"], "Not a Slack user id"),
    (["dm:send"], [ONE, ONE], "once"),
    (["access:read"], [ONE], "only with"),
])
def test_bad_recipients_are_refused_before_the_db(monkeypatch, scopes,
                                                  recipients, err):
    monkeypatch.setattr(service_keys.db, "transaction",
                        lambda: pytest.fail("opened a transaction"))
    with pytest.raises(ValueError, match=err):
        service_keys.create_key("host-notify", scopes, "U0TESTADM1",
                                dm_recipients=recipients)


def test_create_stores_the_recipients_in_order(monkeypatch):
    seen, audit_rows = [], []

    class Cur:
        _next = None

        def execute(self, sql, params=None):
            if "count(*)" in sql:
                self._next = {"n": 0}
            elif sql.startswith("INSERT"):
                seen.append(params)
                self._next = {"id": 1, "name": params[0], "key_prefix": params[1],
                              "scopes": params[3], "dm_recipients": params[5]}
            else:
                self._next = None

        def fetchone(self):
            return self._next

    @contextmanager
    def transaction():
        yield Cur()

    monkeypatch.setattr(service_keys.db, "transaction", transaction)
    monkeypatch.setattr(service_keys.audit, "log_in",
                        lambda c, rid, actor, name, action, details:
                        audit_rows.append(details))
    _, row = service_keys.create_key("host-notify", ["dm:send"], "U0TESTADM1",
                                     dm_recipients=[TWO, ONE])
    assert row["dm_recipients"] == [TWO, ONE]
    assert seen[0][5] == [TWO, ONE]
    assert audit_rows[0]["dm_recipients"] == [TWO, ONE]
