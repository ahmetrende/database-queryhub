"""The Slack request card is short: who and what, where and how large, then
the SQL and the decision.

The card does not show the host name, the plan node, the byte size or the raw
planner cost. A request from another door names the door. A Slack request
names its result file.
"""
from datetime import datetime, timezone

import pytest

from queryhub import executor, pre_flight, targets
from queryhub.slack_app import notifications

REQUESTER = "U0EXAMPLE001"
APPROVER = "U0EXAMPLE002"


def _target(tags=None):
    return targets.TargetServer(
        id=7, alias="example-pg", host="pg.internal.example.test", port=5432,
        default_database="ledger", username="ro", enabled=True, notes=None,
        engine="postgres", engine_config={}, tags=tags or {})


def _request(**over):
    request = {"id": 41, "requester_slack_id": REQUESTER, "database_name": "ledger",
               "query": "SELECT 1", "origin": "idp", "result_format": "csv",
               "wants_result": True,
               "risk_summary": ":bar_chart: Sort · ~1 rows (~68 B) · size `XS` (cost 2)"}
    request.update(over)
    return request


def _texts(blocks):
    out = []
    for b in blocks:
        if b["type"] == "section":
            out.append(b["text"]["text"])
        elif b["type"] == "context":
            out.extend(e["text"] for e in b["elements"])
    return out


def _card(request=None, target=None, **kw):
    return _texts(notifications._request_blocks(
        request or _request(), target or _target(), **kw))


# ---- the two lines at the top ----------------------------------------------

def test_line_one_is_tier_request_and_requester():
    assert _card()[0] == f":large_green_circle: *RO*  ·  request `41`  ·  <@{REQUESTER}>"


def test_line_two_is_place_door_and_size():
    assert _card()[1] == "`example-pg` / `ledger`  ·  from IdP  ·  ~1 row, size `XS`"


def test_no_number_follows_a_hash_sign():
    """Slack reads `#3` in a text as a channel link."""
    assert "#" not in "\n".join(_card(_request(query="UPDATE t SET a = 1 WHERE id = 2")))


def test_the_card_drops_the_host_the_plan_node_and_the_cost():
    text = "\n".join(_card())
    for gone in ("pg.internal.example.test", "endpoint", "Sort", "68 B", "cost 2",
                 "SQL request", "via "):
        assert gone not in text


def test_the_schema_and_the_cloud_stay_on_line_two():
    line = _card(_request(default_schema="app"),
                 _target({"provider": "Huawei", "service": "RDS", "account": "acct-1"}))[1]
    assert line.startswith("`example-pg` / `ledger` / `app`  ·  Huawei RDS  ·  from IdP")
    assert "acct-1" not in line


@pytest.mark.parametrize("origin, words", [
    ("web", "from Web"),
    ("idp", "from IdP"),
    ("cli", "from qh"),
    ("mcp", "from MCP, written by Claude"),
    ("slack", "result: CSV file"),
])
def test_each_door_has_its_words(origin, words):
    bits = _card(_request(origin=origin))[1].split("  ·  ")
    assert bits[1] == words
    assert sum(1 for b in bits if b.startswith("result:")) == (origin == "slack")


def test_a_slack_request_names_its_file():
    assert "result: Excel file" in _card(_request(origin="slack", result_format="xlsx"))[1]
    assert "result: no file" in _card(_request(origin="slack", wants_result=False))[1]


def test_another_door_names_slack_only_when_a_file_goes_there():
    line = _card(_request(origin="web", result_to_slack=True))[1]
    assert "from Web  ·  result: CSV file in Slack" in line


def test_the_ai_mark_and_the_schedule_stay():
    at = datetime(2026, 12, 6, 16, 56, tzinfo=timezone.utc)
    line = _card(_request(ai_assisted=True, scheduled_for=at))[1]
    assert "written with the AI assistant" in line
    assert "scheduled: *<!date^" in line


# ---- the justification ------------------------------------------------------

def test_the_justification_is_one_why_line():
    lines = _card(_request(justification="fix the typo\n\nin   the name"))
    assert lines[2] == "*Why:* fix the typo in the name"


def test_the_justification_cannot_write_markup():
    lines = _card(_request(justification="ok <@U0ADMIN2> *approved*"))
    assert lines[2] == "*Why:* ok &lt;@U0ADMIN2&gt; *approved*"


# ---- the warning of a write -------------------------------------------------

@pytest.mark.parametrize("sql, kind, check", [
    ("UPDATE t SET a = 1 WHERE id = 2", "changes rows", "Check the WHERE clause"),
    ("DELETE FROM t WHERE id = 2", "changes rows", "Check the WHERE clause"),
    ("INSERT INTO t VALUES (1)", "writes new rows", "Check the row values"),
    ("TRUNCATE t", "removes all rows of a table", "Check the table name"),
    ("DROP TABLE t", "drops an object", "Check the object name"),
])
def test_a_write_gets_one_short_warning(sql, kind, check):
    lines = _card(_request(query=sql, risk_summary=None))
    warn = [x for x in lines if x.startswith(":warning: *This query")]
    assert len(warn) == 1
    assert f"*This query {kind}.*" in warn[0] and check in warn[0]
    assert warn[0].endswith("The bot cannot undo the change.")
    assert "\n" not in warn[0]


def test_a_read_gets_no_warning():
    assert not [x for x in _card() if ":warning:" in x]


# ---- the estimate -----------------------------------------------------------

@pytest.mark.parametrize("stored, short", [
    (":bar_chart: Sort · ~1 rows (~68 B) · size `XS` (cost 2)", "~1 row, size `XS`"),
    (":bar_chart: Index Scan · ~12 rows (~2 KB) · size `S` (cost 140)", "~12 rows, size `S`"),
    (":bar_chart: Seq Scan · ~1.2K rows (~96 KB) · size `M` (cost 1.4K)",
     "~1.2K rows, size `M`"),
    (":warning: Seq scan on `transactions` (~5.2M rows, ~340 MB) · size `L` (cost 98.1K)",
     ":warning: Seq scan on `transactions`, ~5.2M rows, size `L`"),
    (":warning: ~2.0M rows (~1.1 GB) · size `XL` (cost 2.3M)",
     ":warning: ~2.0M rows, size `XL`"),
    (":pencil2: Estimate: ~3 rows affected (Update)", "~3 rows affected"),
    (":pencil2: Estimate: ~1 rows affected (Delete)", "~1 row affected"),
])
def test_a_stored_hint_has_a_short_form(stored, short):
    assert pre_flight.risk_summary_short(stored) == short


def test_the_short_form_matches_what_the_module_writes():
    """The patterns read the text of `risk_summary_text`. This fails when
    that text changes and the patterns do not."""
    plan = [{"Plan": {"Node Type": "Sort", "Total Cost": 2.1, "Plan Rows": 1,
                      "Plan Width": 68}}]
    stored = pre_flight.risk_summary_text(plan)
    assert pre_flight.risk_summary_short(stored) == "~1 row, size `XS`"
    write = pre_flight._write_estimate_text("update", [{"Plan": {
        "Node Type": "ModifyTable", "Plan Rows": 0, "Total Cost": 8.0,
        "Plans": [{"Node Type": "Index Scan", "Plan Rows": 3, "Total Cost": 8.0}]}}])
    assert pre_flight.risk_summary_short(write) == "~3 rows affected"


def test_a_hint_with_no_short_form_shows_in_full():
    assert pre_flight.risk_summary_short(None) is None
    assert pre_flight.risk_summary_short("Scans at most ~2 GB (2026-11).") is None
    lines = _card(_request(risk_summary="Scans at most ~2 GB (2026-11)."))
    assert lines[1] == "`example-pg` / `ledger`  ·  from IdP"
    assert "Scans at most ~2 GB (2026-11)." in lines


# ---- the decision line ------------------------------------------------------

def test_a_short_decision_is_small_text_and_a_long_one_is_not():
    short = notifications._status_block(":white_check_mark: *Approved* by <@U1>")
    assert short["type"] == "context"
    assert notifications._status_block("x" * 301)["type"] == "section"
    assert notifications._status_block("line one\nline two")["type"] == "section"


def test_the_decided_card_ends_with_the_decision_and_has_no_buttons():
    line = ":white_check_mark: *Approved* by <@U1>, 20:07 TR  ·  executed: 1 row, 113 ms"
    blocks = notifications._resolved_blocks(_request(), _target(), line)
    assert _texts(blocks)[-1] == line
    assert not [b for b in blocks if b["type"] == "actions"]


def test_the_decision_line_says_executed(monkeypatch):
    monkeypatch.setattr(executor, "_fmt_approve_ts", lambda r: ", 20:07 TR")
    line = executor._decided_line({"decided_by_slack_id": APPROVER},
                                  ":white_check_mark:", "executed: 1 row, 113 ms")
    assert line == (f":white_check_mark: *Approved* by <@{APPROVER}>, 20:07 TR"
                    f"  ·  executed: 1 row, 113 ms")


def test_no_result_line_says_ran():
    import inspect
    source = inspect.getsource(executor)
    assert '"ran: ' not in source and " — ran " not in source


# ---- the buttons ------------------------------------------------------------

def test_the_buttons_keep_their_action_ids():
    blocks = notifications._request_blocks(_request(), _target())
    actions = [b for b in blocks if b["type"] == "actions"]
    assert [e["action_id"] for e in actions[0]["elements"]] == [
        notifications.ACTION_APPROVE, notifications.ACTION_REJECT,
        notifications.ACTION_REQUEST_CHANGES]
    assert actions[0]["block_id"] == "req_41"


# ---- the card of the requester ---------------------------------------------

def _requester_card(monkeypatch, **kw):
    monkeypatch.setattr(notifications.targets, "get", lambda tid: _target())
    request = _request(origin="slack", target_server_id=7)
    return _texts(notifications.requester_card_blocks(request, **kw))


def test_the_requester_card_has_the_same_two_lines(monkeypatch):
    lines = _requester_card(monkeypatch, status_emoji=":white_check_mark:",
                            status_text="Executed", outcome="1 row, 113 ms")
    assert lines[0] == (":white_check_mark: *Executed*  ·  request `41`  ·  "
                        ":large_green_circle: *RO*")
    assert lines[1] == "`example-pg` / `ledger`  ·  result: CSV file  ·  1 row, 113 ms"
    assert lines[2] == "```\nSELECT 1\n```"


def test_the_result_message_is_the_same_two_lines_as_text(monkeypatch):
    monkeypatch.setattr(notifications.targets, "get", lambda tid: _target())
    request = _request(origin="slack", target_server_id=7)
    text = notifications.requester_result_md(request, "1 row, 113 ms")
    assert text.split("\n")[:2] == [
        ":white_check_mark: *Executed*  ·  request `41`  ·  :large_green_circle: *RO*",
        "`example-pg` / `ledger`  ·  result: CSV file  ·  1 row, 113 ms"]
    assert text.endswith("```\nSELECT 1\n```")
    assert "```" not in notifications.requester_result_md(
        request, "query plan", with_query=False)


def test_the_result_message_hides_a_password(monkeypatch):
    """The file upload does not go through `_post`, which masks a password."""
    monkeypatch.setattr(notifications.targets, "get", lambda tid: _target())
    request = _request(origin="slack", target_server_id=7, required_tier="ddl",
                       query="ALTER ROLE app PASSWORD 'not-a-real-secret-1'")
    assert "not-a-real-secret-1" not in notifications.requester_result_md(request, "done")
