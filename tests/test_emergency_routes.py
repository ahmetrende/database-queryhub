"""The web routes of emergency mode, and the text of each notice."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from queryhub import emergency_notices
from queryhub.web import routes_emergency as re_

JR, SUPER = "U0JRDBA001", "U0JRSUP001"
SSO = {"sub": JR, "name": "One", "provider": "companysso"}
PASSWORD = {"sub": JR, "name": "One", "provider": "local"}
PANEL = {"sub": JR, "name": "One", "provider": "idp"}
PANEL_SSO = {**PANEL, "panel_login": "sso"}
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
ROW = {"id": 5, "principal_id": JR, "principal_name": "One", "reason": "r" * 20,
       "opened_at": NOW, "ends_at": NOW + timedelta(hours=1), "extended_at": None,
       "extension_reason": None, "closed_at": None, "closed_by": None, "close_reason": None}


@pytest.fixture
def box(monkeypatch):
    b = {"jr": True, "on": True, "session": ROW, "calls": []}
    monkeypatch.setattr(re_.deps, "require_whitelisted", lambda c: None)
    monkeypatch.setattr(re_.jr_dba, "is_jr", lambda p: b["jr"])
    monkeypatch.setattr(re_.emergency, "enabled", lambda: b["on"])
    monkeypatch.setattr(re_.emergency, "current", lambda p: b["session"])
    for name in ("open_session", "extend"):
        monkeypatch.setattr(re_.emergency, name,
                            lambda *a, _n=name: b["calls"].append((_n, a)) or ROW)
    monkeypatch.setattr(re_.emergency, "close",
                        lambda *a: b["calls"].append(("close", a)) or True)
    return b


def test_what_the_page_shows(box):
    got = re_.my_emergency(claims=SSO)
    assert got["available"] and got["canOpen"] and got["session"]["id"] == "5"
    assert re_.my_emergency(claims=PASSWORD)["canOpen"] is False
    box["on"] = False
    assert re_.my_emergency(claims=SSO) == {"available": False, "canOpen": False,
                                            "session": None}
    box["jr"] = False
    assert re_.my_emergency(claims=SSO)["available"] is False


@pytest.mark.parametrize("no, yes", [(PASSWORD, SSO), (PANEL, PANEL_SSO)])
@pytest.mark.parametrize("route", [re_.open_emergency, re_.extend_emergency])
def test_only_an_sso_session_opens_or_extends(box, route, no, yes):
    assert re_.my_emergency(claims=no)["canOpen"] is False
    assert re_.my_emergency(claims=yes)["canOpen"] is True
    with pytest.raises(HTTPException) as e:
        route(re_.ReasonIn(reason="x" * 20), claims=no)
    assert (e.value.status_code, e.value.detail["code"]) == (403, "emergency_sso_only")
    assert box["calls"] == []
    assert route(re_.ReasonIn(reason="x" * 20), claims=yes)["session"]["id"] == "5"


def test_a_password_session_may_close(box):
    assert re_.close_emergency(claims=PASSWORD) == {"session": None}
    assert box["calls"] == [("close", (5, JR, "One"))]
    box["session"] = None
    with pytest.raises(HTTPException) as e:
        re_.close_emergency(claims=SSO)
    assert e.value.status_code == 409


def _event(kind, payload, request_id=None):
    return {"id": 1, "kind": kind, "principal_id": JR, "session_id": 5,
            "request_id": request_id, "payload": payload, "attempts": 0}


END = NOW.isoformat()


@pytest.mark.parametrize("kind, payload, says", [
    ("opened", {"reason": "why <!here>", "ends_at": END}, ["opened", "why &lt;!here&gt;"]),
    ("extended", {"reason": "more", "ends_at": END}, ["extended", "more"]),
    ("ending", {"ends_at": END, "can_extend": True}, ["ends at", "extend it once"]),
    ("closed", {"why": "super_admin", "by": SUPER, "requests": 3, "failed": 1, "cancelled": 0,
                "reason": "why"}, [f"<@{SUPER}> closed it", "Requests: 3. Failed: 1."]),
    ("run_started", {"target": "prod-one", "database": "d", "tier": "ddl", "statements": 2},
     ["Request `9` runs with no approval", "`prod-one` / `d`", "DDL, 2 statements",
      "emergency session `5`", "*State:* running", "in the thread"]),
    ("run_finished", {"status": "completed", "rows": 4, "started": True},
     ["Request `9` executed with no approval", "finished. Rows: 4"]),
    ("run_finished", {"status": "failed", "started": True},
     ["Request `9` failed", "failed. no such table"]),
    ("run_finished", {"status": "cancelled", "started": False},
     ["Request `9` did not run", "did not run. no such table"]),
])
def test_the_text_of_a_notice(kind, payload, says):
    text = emergency_notices.text_of(
        _event(kind, payload, 9),
        {"query": "DROP TABLE t", "error_message": "no such table", "decision_reason": None})
    for s in says:
        assert s in text


@pytest.mark.parametrize("kind, payload", [
    ("power_given", {"grant": 3, "by": SUPER, "ends_at": END, "reason": "why"}),
    ("power_closed", {"grant": 3, "why": "ended", "cancelled": 0}),
    ("opened", {"reason": "why", "ends_at": END}),
    ("extended", {"reason": "more", "ends_at": END}),
    ("ending", {"ends_at": END, "can_extend": False}),
    ("closed", {"why": "ended", "requests": 3, "failed": 1, "cancelled": 0, "reason": "why"}),
    ("run_started", {"target": "prod-one", "database": "d", "tier": "rw", "basis": "power"}),
    ("run_finished", {"status": "completed", "rows": 4, "started": True}),
])
def test_a_number_never_reads_as_a_channel_name(kind, payload):
    """Slack links `#3` in a section to a channel named 3. A private one shows
    as "Private channel" where the number was. A code span is not linked."""
    text = emergency_notices.text_of(_event(kind, payload, 9), {"query": "SELECT 1"})
    outside_code = "".join(text.split("`")[0::2])
    assert "#" not in outside_code, text


def test_the_sql_is_not_in_the_message():
    """It goes to the thread as a file, so a long or hostile text cannot
    break the message."""
    text = emergency_notices.text_of(
        _event("run_started", {"target": "p", "database": "d", "tier": "rw"}, 9),
        {"query": "SELECT 1 ``` <!channel>" + "x" * 5000})
    assert "SELECT" not in text and "<!channel>" not in text and len(text) < 500


def test_the_end_of_a_run_repeats_what_the_start_said():
    started = {"target": "prod-one", "database": "d", "tier": "rw", "statements": 1,
               "basis": "power", "unmasked": True, "why": "ticket <1>",
               "sent_to": ["U0ONE"], "posted": {"U0ONE": {"channel": "D1", "ts": "1.0"}}}
    text = emergency_notices.text_of(
        _event("run_finished", {"status": "completed", "rows": 2, "started": True,
                                "basis": "power"}, 9), {"query": "SELECT 1"}, started)
    for s in ("Request `9` executed with no approval", "`prod-one` / `d`", "RW, 1 statement",
              "*Unmasked data.*", "power grant", "ticket &lt;1&gt;",
              "finished. Rows: 2"):
        assert s in text
    assert "posted" not in text and "D1" not in text


def test_the_end_of_a_run_that_never_started_reads_the_request():
    text = emergency_notices.text_of(
        _event("run_finished", {"status": "cancelled", "started": False, "basis": "power"}, 9),
        {"query": "SELECT 1", "target_alias": "prod-one", "database_name": "d",
         "required_tier": "ddl", "justification": "why", "decision_reason": "closed"})
    for s in ("did not run. closed", "`prod-one` / `d`", "DDL", "*Reason:* why"):
        assert s in text


def test_the_warning_goes_to_the_person_only(monkeypatch):
    monkeypatch.setattr(emergency_notices, "super_admins", lambda: [SUPER])
    assert emergency_notices.receivers(_event("ending", {})) == [JR]
    assert emergency_notices.receivers(_event("opened", {})) == [SUPER]


def test_a_channel_gets_each_event_too_and_not_the_warning(monkeypatch):
    monkeypatch.setattr(emergency_notices, "super_admins", lambda: [SUPER])
    monkeypatch.setattr(emergency_notices.cfg, "get_setting",
                        lambda k, d=None: " C0EXAMPLE1 " if k == "emergency_notice_channel" else d)
    assert emergency_notices.receivers(_event("run_started", {})) == [SUPER, "C0EXAMPLE1"]
    assert emergency_notices.receivers(_event("ending", {})) == [JR]
    posts, dms = [], []
    from queryhub.slack_app import notifications
    monkeypatch.setattr(notifications, "_post", lambda client, **k: posts.append(k))
    monkeypatch.setattr(notifications, "display_overrides", lambda: {})
    monkeypatch.setattr(notifications, "dm_requester", lambda c, who, text: dms.append(who))
    emergency_notices._send(None, "C0EXAMPLE1", "hello")
    emergency_notices._send(None, SUPER, "hello")
    assert [p["channel"] for p in posts] == ["C0EXAMPLE1"] and dms == [SUPER]
    assert "hello" in str(posts[0]["blocks"])
