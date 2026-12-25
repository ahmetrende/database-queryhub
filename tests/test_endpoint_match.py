"""Matching a typed server name to a connection on the admin card, and the
database choice on the request form.

A requester types the server name while the request-access list is off. The
admin card shows the exact match, or up to five similar connections, or a way
to ask the requester. The cloud of a connection is parsed from its host, so a
new cloud works with no code change.
"""
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from queryhub import endpoint_match as em
from queryhub import grants, targets
from queryhub.slack_app import access
from queryhub.web import routes_admin as ra
from queryhub.web import routes_queries
from queryhub.web.routes_requests import check_database_choice

HW = "internal.tr-west-1.postgresql.rds.myhuaweicloud.com"
AWS = "abcdefghijkl.eu-central-1.rds.amazonaws.com"


# ---- provider_of: parsed from the host, labels are data ---------------------

def test_known_suffix_gets_its_label():
    assert em.provider_of("userdb." + HW)["label"] == "Huawei"
    assert em.provider_of("orders." + AWS)["label"] == "AWS"


def test_unknown_suffix_shows_the_parsed_domain():
    prov = em.provider_of("db1.postgres.example-cloud.net")
    assert prov == {"key": "postgres.example-cloud.net",
                    "label": "postgres.example-cloud.net",
                    "domain": "postgres.example-cloud.net"}


def test_bare_name_and_ip_have_no_provider():
    assert em.provider_of("billingsvc") is None
    assert em.provider_of("192.0.2.10") is None
    assert em.provider_of(None) is None


def test_a_new_label_row_needs_no_code(monkeypatch):
    monkeypatch.setattr(em, "PROVIDER_LABELS",
                        em.PROVIDER_LABELS + (("example-cloud.net", "Example"),))
    assert em.provider_of("db1.postgres.example-cloud.net")["label"] == "Example"


def test_cloud_provider_reads_the_same_table():
    assert targets.cloud_provider("x." + HW) == "Huawei"
    assert targets.cloud_provider("db1.postgres.example-cloud.net") == ""


def test_clean_host_drops_scheme_port_and_path():
    assert em.clean_host(" Postgres://u@UserDB." + HW + ":5432/app ") == "userdb." + HW


# ---- requested_server: the typed text ---------------------------------------

def test_typed_server_from_the_dedupe_key():
    row = {"attempted_query": "web-endpoint-request:prefsdb." + HW + "|RO|prefs"}
    assert em.requested_server(row) == "prefsdb." + HW


def test_typed_server_from_the_reason_prefix():
    row = {"attempted_query": None, "reason": "[server: auditsvc] [requested tier: RO] x"}
    assert em.requested_server(row) == "auditsvc"


def test_picked_connection_has_no_typed_server():
    assert em.requested_server({"attempted_query": "SELECT 1", "reason": "x"}) is None


# ---- match(): exact, similar, cloud rule -------------------------------------

FLEET = [
    {"id": 47, "alias": "billingsvc", "host": "billingsvc." + AWS, "enabled": True},
    {"id": 194, "alias": "prefs-hw-a1", "host": "prefsdb." + HW,
     "enabled": False},
    {"id": 60, "alias": "orders", "host": "orders." + AWS, "enabled": True},
    {"id": 61, "alias": "orders-hw", "host": "orders." + HW, "enabled": True},
    {"id": 70, "alias": "mailersvc", "host": "mailersvc." + AWS, "enabled": True},
]


@pytest.fixture
def fleet(monkeypatch):
    def fake_rows(first, text, exclude):
        def score(r):
            if r["alias"] == first or r["host"].split(".")[0] == first:
                return 1.0
            return 0.5 if first[:6] == r["alias"][:6] else 0.05
        return sorted(({**r, "score": score(r)} for r in FLEET if r["id"] not in exclude),
                      key=lambda r: -r["score"])
    monkeypatch.setattr(em, "_rows", fake_rows)
    monkeypatch.setattr(grants, "control_plane_target_ids", lambda: set())
    from queryhub import db_scope
    monkeypatch.setattr(db_scope, "catalog_databases",
                        lambda tid: ["prefs"] if tid == 194 else [])


def test_single_exact_name_is_green(fleet):
    out = em.match("billingsvc")
    assert out["exact"]["id"] == 47
    assert out["exact"]["provider"] == "AWS"
    assert out["candidates"] == []


def test_full_host_matches_a_disabled_connection(fleet):
    out = em.match("prefsdb." + HW)
    assert out["exact"]["id"] == 194
    assert out["exact"]["enabled"] is False


def test_same_name_on_two_clouds_is_never_green(fleet):
    out = em.match("orders")
    assert out["exact"] is None
    assert {c["id"] for c in out["candidates"]} == {60, 61}
    assert {c["provider"] for c in out["candidates"]} == {"AWS", "Huawei"}


def test_full_host_filters_similar_to_its_cloud(fleet):
    out = em.match("orderz." + HW)
    assert out["exact"] is None
    assert all(c["provider"] == "Huawei" for c in out["candidates"])


def test_similar_names_without_exact(fleet):
    out = em.match("billingsv")
    assert out["exact"] is None
    assert out["candidates"][0]["id"] == 47


def test_empty_text_matches_nothing(fleet):
    assert em.match("  ") == {"exact": None, "candidates": []}


# ---- the database choice on the form -----------------------------------------

def test_database_is_required():
    with pytest.raises(HTTPException) as e:
        check_database_choice("", False)
    assert e.value.status_code == 400


def test_all_databases_stores_null():
    assert check_database_choice(None, True) is None


def test_all_databases_and_a_name_is_refused():
    with pytest.raises(HTTPException):
        check_database_choice("ledger", True)


@pytest.mark.parametrize("word", ["all", "T\u00fcm\u00fc", "*", "hepsi"])
def test_an_all_word_is_not_a_database(word):
    with pytest.raises(HTTPException):
        check_database_choice(word, False)


def test_a_name_passes_without_a_lookup():
    assert check_database_choice(" ledger ", False) == "ledger"


def _slack_state(db_value, ticked):
    return {"values": {
        access.B_TARGET: {access.A_TARGET: {"value": "orders"}},
        access.B_DATABASE: {access.A_DATABASE: {"value": db_value}},
        access.B_ALL_DBS: {access.A_ALL_DBS: {"selected_options":
                                              [{"value": "all"}] if ticked else []}},
        access.B_QUERY: {access.A_QUERY: {"value": None}},
        access.B_REASON: {access.A_REASON: {"value": "need a look"}},
    }}


def test_slack_modal_needs_a_database_or_all():
    assert access.database_choice_error(
        access.parse_modal_submission(_slack_state("", False))) is not None
    assert access.database_choice_error(
        access.parse_modal_submission(_slack_state("", True))) is None
    assert access.database_choice_error(
        access.parse_modal_submission(_slack_state("ledger", False))) is None
    assert access.database_choice_error(
        access.parse_modal_submission(_slack_state("ledger", True))) is not None


def test_slack_modal_has_the_all_databases_box():
    blocks = access.build_request_modal(listed=False)["blocks"]
    assert any(b.get("block_id") == access.B_ALL_DBS for b in blocks)


def test_old_modal_without_the_box_still_parses():
    state = _slack_state("ledger", False)
    del state["values"][access.B_ALL_DBS]
    assert access.parse_modal_submission(state)["all_databases"] is False


# ---- the admin routes ---------------------------------------------------------

CLAIMS = {"sub": "U0ADMINAAAA", "name": "Admin One"}
TYPED = {
    "id": 28, "requester_slack_id": "U0REQUESTER", "requester_name": "dev.one",
    "target_server_id": None, "database_name": "prefs", "requested_tier": "ro",
    "attempted_query": "web-endpoint-request:prefsdb." + HW + "|RO|prefs",
    "reason": "[server: prefsdb." + HW + "] [requested tier: RO] need it",
    "status": "pending", "created_at": None,
}


@pytest.fixture
def routes(monkeypatch, fleet):
    calls = SimpleNamespace(matched=[], audit=[], dms=[])
    monkeypatch.setattr(ra.admin, "require_admin", lambda claims, need, **kw: claims["sub"])
    monkeypatch.setattr(ra.admins, "is_super_admin", lambda uid: True)
    monkeypatch.setattr(ra, "_alias_of", lambda tid: None)
    monkeypatch.setattr(ra.access_requests, "get",
                        lambda rid: dict(TYPED) if rid == 28 else None)

    def fake_set_match(rid, tid, uid, name):
        calls.matched.append((rid, tid, uid))
        return dict(TYPED, target_server_id=tid)
    monkeypatch.setattr(ra.access_requests, "set_match", fake_set_match)
    by_id = {r["id"]: SimpleNamespace(id=r["id"], alias=r["alias"], host=r["host"],
                                      enabled=r["enabled"], replica_of=None)
             for r in FLEET}
    by_id[96] = SimpleNamespace(id=96, alias="replica", host="r." + AWS,
                                enabled=True, replica_of=47)
    monkeypatch.setattr(ra.targets, "get", lambda tid: by_id.get(tid))

    @contextmanager
    def fake_txn():
        yield object()
    monkeypatch.setattr(ra.db, "transaction", fake_txn)
    monkeypatch.setattr(ra.audit, "log_in",
                        lambda cur, rid, aid, aname, action, details=None:
                        calls.audit.append((action, details)))
    monkeypatch.setattr(routes_queries, "_bot_client", lambda: "CLIENT")
    from queryhub.slack_app import notifications
    monkeypatch.setattr(notifications, "dm_requester",
                        lambda client, uid, text: calls.dms.append((uid, text)))
    return calls


def test_match_saves_the_pick(routes):
    entry = ra.admin_match_endpoint(28, ra.EndpointMatchIn(targetId=194), CLAIMS)
    assert routes.matched == [(28, 194, "U0ADMINAAAA")]
    assert entry["match"]["saved"]["id"] == 194
    assert entry["match"]["exact"]["id"] == 194
    assert entry["match"]["exact"]["hasDatabase"] is True


def test_match_refuses_a_replica(routes):
    with pytest.raises(HTTPException) as e:
        ra.admin_match_endpoint(28, ra.EndpointMatchIn(targetId=96), CLAIMS)
    assert e.value.status_code == 400
    assert routes.matched == []


def test_match_refuses_a_picked_request(routes, monkeypatch):
    monkeypatch.setattr(ra.access_requests, "get",
                        lambda rid: dict(TYPED, attempted_query=None, target_server_id=47))
    with pytest.raises(HTTPException) as e:
        ra.admin_match_endpoint(28, ra.EndpointMatchIn(targetId=60), CLAIMS)
    assert e.value.status_code == 409


def test_ask_dms_the_requester_and_keeps_the_request_open(routes):
    entry = ra.admin_ask_endpoint(28, ra.EndpointAskIn(message="Which cloud?"), CLAIMS)
    assert routes.dms[0][0] == "U0REQUESTER"
    assert "Which cloud?" in routes.dms[0][1]
    assert "stays open" in routes.dms[0][1]
    assert routes.audit == [("endpoint_request_asked",
                             {"access_request_id": 28, "message": "Which cloud?"})]
    assert entry["status"] == "submitted"
    assert entry["askedAt"]


def test_ask_without_slack_records_nothing(routes, monkeypatch):
    monkeypatch.setattr(routes_queries, "_bot_client", lambda: None)
    with pytest.raises(HTTPException) as e:
        ra.admin_ask_endpoint(28, ra.EndpointAskIn(), CLAIMS)
    assert e.value.status_code == 503
    assert routes.audit == []
