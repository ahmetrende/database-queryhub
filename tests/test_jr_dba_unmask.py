"""The result without masking that a Jr DBA asks for: who approves it, and
which session reads it.

A plain approve runs the request masked. "Approve unmasked" is a separate
decision that only a super-admin can make. The rows open only in a session
that the person opened. A `qh` session with a password is not such a session.
A panel request is one only when the panel says that the person drives it.
"""
import pytest
from fastapi import HTTPException

from queryhub import core_decide, executor
from queryhub.slack_app import notifications
from queryhub.web import mapping, routes_admin, routes_queries

JR, SUPER, CAPPED = "U0JRDBA001", "U0JRSUP001", "U0JRCAP001"
SSO = {"sub": JR, "name": "One", "provider": "companysso"}
PASSWORD = {"sub": JR, "name": "One", "provider": "local"}
QH_PASSWORD = {**PASSWORD, "client": "cli"}
PANEL = {"sub": JR, "name": "One", "provider": "idp"}
PANEL_SSO = {**PANEL, "panel_login": "sso"}


class _Cur:
    def __init__(self, asked):
        self.asked, self.sql = asked, []

    def execute(self, sql, params=None):
        self.sql.append((" ".join(sql.split()), params))

    def fetchone(self):
        return {"id": 7, "requester_slack_id": JR, "bundle_id": None,
                "status": "approved", "unmasked": self.asked}


@pytest.fixture
def decide(monkeypatch):
    """Call `decide` on a pending request. Returns (cursor, audit details)."""
    def run(by, *, asked=True, decision="approve", **kw):
        cur, audit = _Cur(asked), []

        class Txn:
            def __enter__(self):
                return cur

            def __exit__(self, *a):
                return False
        monkeypatch.setattr(core_decide, "is_fleet_item", lambda rid: False)
        monkeypatch.setattr(core_decide, "require_kill_switch_off", lambda: None)
        monkeypatch.setattr(core_decide.idp_outbox, "write_request_decided", lambda *a: None)
        monkeypatch.setattr(core_decide.admins, "is_super_admin", lambda p: p == SUPER)
        monkeypatch.setattr(core_decide.db, "transaction", Txn)
        monkeypatch.setattr(core_decide.db, "fetch_one",
                            lambda *a: {"scheduled_for": None, "unmasked": asked})
        monkeypatch.setattr(core_decide.audit, "log_in",
                            lambda c, rid, who, name, action, details=None:
                            audit.append(details))
        core_decide.decide(7, decision, by_id=by, by_name="x", reason="because", **kw)
        return cur, audit
    return run


def test_approve_unmasked_records_the_super_admin(decide):
    cur, audit = decide(SUPER, unmask=True)
    sql, params = cur.sql[0]
    assert "unmask_approved_by = %s" in sql and params.count(SUPER) == 2
    assert audit[0]["unmasked"] is True


def test_a_plain_approve_leaves_the_mask_on_and_says_so(decide):
    cur, audit = decide(SUPER)
    assert not any("unmask_approved_by" in s for s, _ in cur.sql)
    assert audit[0]["unmasked"] is False


def test_the_audit_row_of_an_ordinary_approve_does_not_change(decide):
    _, audit = decide(SUPER, asked=False)
    assert "unmasked" not in audit[0]


@pytest.mark.parametrize("by, asked, decision", [
    (CAPPED, True, "approve"), (SUPER, False, "approve"), (SUPER, True, "reject")])
def test_approve_unmasked_is_refused(decide, by, asked, decision):
    """Not a super-admin, nobody asked, or not an approve."""
    with pytest.raises(core_decide.UnmaskRefused):
        decide(by, asked=asked, decision=decision, unmask=True)


def test_a_batch_or_bundle_decision_cannot_unmask():
    import inspect
    assert "unmask" not in inspect.signature(core_decide.decide_bundle).parameters
    assert "unmasked" not in routes_admin.BatchIn.model_fields


@pytest.mark.parametrize("sent", [False, True])
def test_the_decision_route_passes_the_choice(monkeypatch, sent):
    seen = {}
    monkeypatch.setattr(routes_admin.admin, "require_admin", lambda *a, **k: SUPER)
    monkeypatch.setattr(routes_admin.db, "fetch_one", lambda *a: {"id": 7})
    monkeypatch.setattr(routes_admin, "_slack_client", lambda: None)
    monkeypatch.setattr(core_decide, "apply_effects", lambda *a: None)
    monkeypatch.setattr(core_decide, "decide", lambda *a, **k: seen.update(k)
                        or core_decide.Outcome({"id": 7, "status": "approved"}, "approve", False))
    routes_admin.admin_decision(7, routes_admin.DecisionIn(decision="approve", unmasked=sent),
                                claims={"sub": SUPER})
    assert seen["unmask"] is sent


def test_a_refused_choice_is_a_403(monkeypatch):
    monkeypatch.setattr(routes_admin.admin, "require_admin", lambda *a, **k: CAPPED)
    monkeypatch.setattr(routes_admin.db, "fetch_one", lambda *a: {"id": 7})

    def refuse(*a, **k):
        raise core_decide.UnmaskRefused()
    monkeypatch.setattr(core_decide, "decide", refuse)
    with pytest.raises(HTTPException) as e:
        routes_admin.admin_decision(
            7, routes_admin.DecisionIn(decision="approve", unmasked=True), claims={"sub": CAPPED})
    assert e.value.status_code == 403


# ---- what the approver sees -------------------------------------------------

def _pending(**over):
    return {"id": 7, "requester_slack_id": JR, "requester_name": "One",
            "target_server_id": 1, "database_name": "d", "status": "pending",
            "query": "SELECT 1", "required_tier": "ro", "origin": "web", **over}


def test_the_queue_item_says_what_was_asked(monkeypatch):
    monkeypatch.setattr(mapping, "pii_preview", lambda sql: {"columns": []})
    monkeypatch.setattr(mapping.pending_expiry, "expires_at", lambda *a: None)

    def item(**over):
        return mapping.queue_item(_pending(**over), lambda t: "prod-one")
    assert item(unmasked=True)["unmaskAsked"] is True
    assert item()["unmaskAsked"] is False
    # A strict read of a DO block is blocked and counts as RO. The stored tier
    # is the one that runs.
    assert item(query="DO $$ BEGIN PERFORM 1; END $$", required_tier="ddl")["tier"] == "DDL"
    assert "unmasked" in routes_admin._QUEUE_COLS and "required_tier" in routes_admin._QUEUE_COLS


def _card(**over):
    from types import SimpleNamespace
    target = SimpleNamespace(alias="prod-one", host="h.example.test", port=5432, tags={})
    return str(notifications._request_blocks(_pending(**over), target))


def test_the_slack_card_says_that_its_button_masks():
    assert "unmasked data" in _card(unmasked=True)
    assert "unmasked data" not in _card()


def test_the_slack_card_shows_the_stored_tier():
    card = _card(query="DO $$ BEGIN PERFORM 1; END $$", required_tier="ddl")
    assert "*DDL*" in card and "*RO*" not in card


# ---- who reads the rows -----------------------------------------------------

@pytest.fixture
def ran(monkeypatch, tmp_path):
    p = tmp_path / "r.csv"
    p.write_text("a\n1\n")
    monkeypatch.setattr(routes_queries.deps, "require_whitelisted", lambda c: None)
    monkeypatch.setattr(routes_queries, "_ran_unmasked", lambda rid: True)
    monkeypatch.setattr(routes_queries.admins, "is_super_admin", lambda p: p == SUPER)
    monkeypatch.setattr(routes_queries.audit_mod, "log", lambda *a, **k: None)
    monkeypatch.setattr(routes_queries.cfg, "get_int", lambda k, d=None: d)
    monkeypatch.setattr(routes_queries, "_masked_pii_cols", lambda *a: [])
    monkeypatch.setattr(routes_queries.db, "fetch_all", lambda *a: [
        {"id": 7, "status": "completed", "unmasked": True}])
    monkeypatch.setattr(
        routes_queries.db, "fetch_one",
        lambda *a: {"id": 7, "status": "completed", "csv_file_path": str(p), "row_count": 1,
                    "query": "SELECT 1", "kind": "batch", "unmasked": True})


READERS = [
    lambda c: routes_queries.query_result(7, claims=c),
    lambda c: routes_queries.query_rows(7, claims=c),
    lambda c: routes_queries.query_result_csv(7, None, 0, claims=c),
    lambda c: routes_queries.query_result_json(7, None, claims=c),
    lambda c: routes_queries.query_result_markdown(7, None, claims=c),
    lambda c: routes_queries.query_result_sql(7, None, claims=c),
    lambda c: routes_queries.query_result_tsv(7, None, claims=c),
    lambda c: routes_queries.query_result_xlsx(7, None, claims=c),
]


@pytest.mark.parametrize("claims", [QH_PASSWORD, PANEL])
@pytest.mark.parametrize("read", READERS)
def test_a_session_that_the_person_did_not_open_gets_no_unmasked_row(ran, read, claims):
    with pytest.raises(HTTPException) as e:
        read(claims)
    assert e.value.status_code == 403
    assert e.value.detail["code"] == "unmasked_own_session"


@pytest.mark.parametrize("claims", [SSO, PASSWORD, PANEL_SSO, {**SSO, "client": "cli"}])
@pytest.mark.parametrize("read", READERS)
def test_a_session_of_the_person_reads_them(ran, read, claims):
    assert read(claims) is not None


def test_a_super_admin_reads_them_in_any_session(ran):
    assert routes_queries.query_rows(7, claims={"sub": SUPER, "provider": "local"})["rows"]


def test_a_masked_result_opens_in_any_session(ran, monkeypatch):
    monkeypatch.setattr(routes_queries, "_ran_unmasked", lambda rid: False)
    assert routes_queries.query_rows(7, claims=PANEL)["rows"] == [{"a": "1"}]


def test_the_combined_table_of_a_bundle_has_the_same_rule(ran):
    with pytest.raises(HTTPException) as e:
        routes_queries.bundle_results(3, claims=PANEL)
    assert e.value.detail["code"] == "unmasked_own_session"
    with pytest.raises(HTTPException) as e:
        routes_queries.bundle_results_file(3, "csv", claims=PANEL)
    assert e.value.detail["code"] == "unmasked_own_session"


def test_every_route_that_opens_a_stored_result_asks_the_rule():
    """A new format cannot skip it: the file helper needs the claims."""
    import inspect
    assert "claims" in inspect.signature(routes_queries._result_file).parameters


@pytest.mark.parametrize("origin, chosen", [("web", True), ("slack", False)])
def test_an_unmasked_result_of_a_jr_dba_never_goes_to_slack(monkeypatch, origin, chosen):
    monkeypatch.setattr(executor.cfg, "ENV", type("E", (), {"slack_enabled": True})())
    req = {"id": 7, "origin": origin, "result_to_slack": chosen}
    assert executor._deliver_result_to_requester(req) is True
    assert executor._deliver_result_to_requester({**req, "_web_only": True}) is False
