"""The audit log's column filters and sorts, on a real PostgreSQL.

The hermetic tests in `test_audit_standard_table.py` hold what the server builds.
Only a database shows that each predicate and each ORDER BY runs, and that
each one keeps the rows it says.

Every row carries a marker that is new on each run, so a used database gives
the same answers as a fresh one. The audit log is append-only, so its rows
stay behind, and the requests stay too because the audit rows point at them.
Run this only against a scratch database.
"""
from __future__ import annotations

import os
import uuid

import pytest

from queryhub import audit, db
from queryhub.web import routes_admin as ra

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("QH_RUN_INTEGRATION"),
                       reason="set QH_RUN_INTEGRATION=1 (with a reachable control DB) to run"),
]

MAIN, OTHER = "it-ast-main", "it-ast-other"
SUPER_ID, ALPHA, BRAVO = "U0ASTSUP01", "U0ASTALP01", "U0ASTBRV01"
PEOPLE = {SUPER_ID: "IT AST Super", ALPHA: "IT AST Alpha", BRAVO: "IT AST Bravo"}
SUPER = {"sub": SUPER_ID, "name": "IT AST Super"}
PROBE = "it_ast_probe_done"


def _target(alias):
    return (db.fetch_one("SELECT id FROM target_servers WHERE alias = %s", (alias,)) or
            db.insert_returning(
                "INSERT INTO target_servers (alias, host, default_database, username, "
                "  password_encrypted, engine, enabled) "
                "VALUES (%s, 'ast.example.internal', 'app', 'unused', 'unused', "
                "        'postgres', TRUE) RETURNING id", (alias,)))["id"]


def _request(tid, who, mark, db_name="app"):
    rid = db.insert_returning(
        "INSERT INTO requests (requester_slack_id, requester_name, target_server_id, "
        "  database_name, query, status, origin, required_tier, engine) "
        "VALUES (%s, %s, %s, %s, %s, 'completed', 'web', 'ro', 'postgres') RETURNING id",
        (who, "snapshot." + who.lower(), tid, db_name, f"select '{mark}'"))["id"]
    with db.transaction() as cur:
        audit.log_in(cur, rid, SUPER_ID, PEOPLE[SUPER_ID], "approved", {})
    return rid


@pytest.fixture
def world(monkeypatch):
    """Three requests, each with one audit row, and two rows with no request."""
    monkeypatch.setattr(ra, "_slack_profile", lambda uid: {})
    with db.transaction() as cur:
        for sid, name in PEOPLE.items():
            cur.execute("INSERT INTO requesters (slack_user_id, name, enabled) "
                        "VALUES (%s, %s, TRUE) ON CONFLICT (slack_user_id) DO NOTHING",
                        (sid, name))
        cur.execute("INSERT INTO admins (slack_user_id, name) VALUES (%s, %s) "
                    "ON CONFLICT (slack_user_id) DO NOTHING", (SUPER_ID, PEOPLE[SUPER_ID]))
    mark = "it_ast_" + uuid.uuid4().hex[:10]
    main, other = _target(MAIN), _target(OTHER)
    reqs = {
        "alpha_main": _request(main, ALPHA, mark),
        "bravo_main": _request(main, BRAVO, mark),
        "alpha_other": _request(other, ALPHA, mark, db_name="ledger"),
    }
    with db.transaction() as cur:
        # A machine row and a job row, with no request, found by the marker
        # in the payload. One payload holds a literal `%`.
        audit.log_in(cur, None, "AUTO", None, PROBE, {"m": mark})
        audit.log_in(cur, None, None, None, PROBE, {"m": mark, "pct": "50%"})
    return {"mark": mark, "reqs": reqs}


def _search(world, **kw):
    cols = {"details": world["mark"], **kw.pop("cols", {})}
    return ra.admin_audit_search(ra.AuditSearchIn(cols=cols, limit=200, **kw),
                                 claims=SUPER)


def _ids(out):
    return [r["id"] for r in out["rows"]]


def _who(row):
    req = row["request"]
    if req and req["requester"]:
        return req["requester"]
    return row["actor"]["name"] or row["actor"]["handle"]


def test_the_marker_scopes_the_list_to_this_run(world):
    out = _search(world)
    assert len(out["rows"]) == 5
    assert out["matched"] == out["total"] == 5


def test_the_target_filter_reads_connection_and_database(world):
    out = _search(world, cols={"target": OTHER + "/led"})
    assert [r["request"]["id"] for r in out["rows"]] == [world["reqs"]["alpha_other"]]
    assert out["matched"] == 1


def test_the_who_filter_reads_the_roster_name_of_the_requester(world):
    out = _search(world, cols={"who": "ast bravo"})
    assert [r["request"]["id"] for r in out["rows"]] == [world["reqs"]["bravo_main"]]


def test_the_who_filter_names_the_machines(world):
    auto = _search(world, cols={"who": "auto-app"})
    assert [r["actor"]["handle"] for r in auto["rows"]] == ["AUTO"]
    job = _search(world, cols={"who": "SYSTEM"})
    assert [r["actor"]["handle"] for r in job["rows"]] == ["system"]


def test_the_request_filter_takes_the_number_the_row_shows(world):
    rid = world["reqs"]["bravo_main"]
    out = _search(world, cols={"request": f"#{rid}"})
    assert [r["request"]["id"] for r in out["rows"]] == [rid]


def test_the_action_filter_takes_the_label_the_row_shows(world):
    out = _search(world, cols={"action": "probe done"})
    assert {r["action"] for r in out["rows"]} == {PROBE}
    assert len(out["rows"]) == 2


def test_a_typed_percent_sign_matches_only_itself(world):
    """Unescaped, `%` would match every row."""
    assert _search(world, cols={"who": "%"})["rows"] == []
    # The marker owns the details box, so the literal `%` is checked on the
    # payload with the search term instead.
    out = ra.admin_audit_search(
        ra.AuditSearchIn(q=world["mark"], cols={"details": "50%"}, limit=200), claims=SUPER)
    assert len(out["rows"]) == 1


def test_picked_actions_narrow_the_list_and_keep_their_list(world):
    out = _search(world, actions=[PROBE])
    assert {r["action"] for r in out["rows"]} == {PROBE}
    assert out["matched"] == 2 and out["total"] == 5
    facets = {a["action"]: a["n"] for a in out["facets"]["actions"]}
    assert facets == {"approved": 3, PROBE: 2}


@pytest.mark.parametrize("key", sorted(ra._AUDIT_SORTS))
@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_every_sort_runs_and_keeps_every_row(world, key, direction):
    out = _search(world, sort=key, dir=direction)
    assert sorted(_ids(out)) == sorted(_ids(_search(world)))
    assert out["sort"] == {"key": key, "dir": direction}


def test_the_request_sort_puts_rows_without_a_request_last(world):
    for direction in ("asc", "desc"):
        rows = _search(world, sort="request", dir=direction)["rows"]
        nums = [r["request"]["id"] for r in rows if r["request"]]
        assert nums == sorted(nums, reverse=direction == "desc")
        assert [r["request"] for r in rows[3:]] == [None, None]


def test_the_who_sort_follows_the_name_the_row_shows(world):
    names = [_who(r).lower() for r in _search(world, sort="who", dir="asc")["rows"]]
    assert names == sorted(names)


def test_the_target_sort_follows_the_target_the_row_shows(world):
    rows = _search(world, sort="target", dir="asc")["rows"]
    targets = [r["target"] for r in rows]
    assert targets[:3] == sorted(targets[:3])
    assert targets[3:] == [None, None]


def test_the_time_sort_pages_by_cursor_in_both_directions(world):
    for direction in ("asc", "desc"):
        whole = _ids(_search(world, sort="time", dir=direction))
        assert whole == sorted(whole, reverse=direction == "desc")
        first = ra.admin_audit_search(ra.AuditSearchIn(
            cols={"details": world["mark"]}, sort="time", dir=direction, limit=2),
            claims=SUPER)
        assert first["nextOffset"] is None and first["cursor"] == whole[1]
        rest = ra.admin_audit_search(ra.AuditSearchIn(
            cols={"details": world["mark"]}, sort="time", dir=direction, limit=200,
            cursor=first["cursor"]), claims=SUPER)
        assert _ids(first) + _ids(rest) == whole


def test_another_sort_pages_by_offset_without_a_gap(world):
    whole = _ids(_search(world, sort="who", dir="asc"))
    seen, offset = [], 0
    while offset is not None:
        page = ra.admin_audit_search(ra.AuditSearchIn(
            cols={"details": world["mark"]}, sort="who", dir="asc", limit=2,
            offset=offset), claims=SUPER)
        assert page["cursor"] is None
        seen += _ids(page)
        offset = page["nextOffset"]
    assert seen == whole
