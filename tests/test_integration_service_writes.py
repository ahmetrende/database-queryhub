"""The SQL of the service door's writes, against a real database (migration 228).

test_service_writes.py proves the order of checks on a fake DB. What it cannot
show is that the statements mean what the routes assume:

  * migration 228 made `service_idempotency` with its checks, and seeded the
    two settings.
  * the answer store keeps one row for each service and key, refuses a second
    one, and removes rows older than 7 days.
  * the rate limit counts only the audit rows that one service wrote.
  * `grants.grant_in`, `extend_user_grant_in` and `revoke_in` write the rows
    that the routes read back.
  * the rule lookups and the PATCH and DELETE statements work on a legacy rule
    and on an `access_grant` rule. The migration-109 copy of a legacy rule is
    not a rule of its own.

Every row is keyed to names and ids that no real person, target or service
has, and only those rows are removed. The audit log is append-only, so its
rows stay behind.
"""
import os
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from starlette.requests import Request

from queryhub import audit, db, grants, service_writes
from queryhub.service_keys import ServicePrincipal
from queryhub.web import routes_service

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("QH_RUN_INTEGRATION"),
                       reason="set QH_RUN_INTEGRATION=1 (with a reachable control DB) to run"),
]

TARGET = "it-svc-writes-target"
USER = "U0ITSVCW01"
OTHER = "U0ITSVCW02"
APPROVER = "U0ITSVCW99"
IDS = [USER, OTHER]
SVC = "it-svc-writes"
ACTOR = f"svc:{SVC}"
REF = "https://chat.example.test/archives/C1/p1"


def _at(days: float) -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=days)


def _wipe():
    with db.transaction() as cur:
        cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        cur.execute("SELECT id FROM target_servers WHERE alias = %s", (TARGET,))
        tids = [r["id"] for r in cur.fetchall()]
        cur.execute("DELETE FROM service_idempotency WHERE service_name = %s", (SVC,))
        cur.execute("DELETE FROM auto_approve_grants WHERE slack_user_id = ANY(%s)", (IDS,))
        cur.execute("DELETE FROM user_target_grants WHERE slack_user_id = ANY(%s)", (IDS,))
        cur.execute("SELECT principal_id FROM principal_identity "
                    " WHERE provider = 'slack' AND external_id = ANY(%s)", (IDS,))
        pids = [r["principal_id"] for r in cur.fetchall()]
        cur.execute("DELETE FROM access_grant WHERE principal_id = ANY(%s) "
                    "   OR target_id = ANY(%s)", (pids, tids))
        for sql in ("DELETE FROM role_assignment WHERE principal_id = ANY(%s)",
                    "DELETE FROM team_member WHERE principal_id = ANY(%s)",
                    "DELETE FROM principal_setting WHERE principal_id = ANY(%s)",
                    "DELETE FROM principal_identity WHERE principal_id = ANY(%s)",
                    "DELETE FROM principal WHERE id = ANY(%s)"):
            cur.execute(sql, (pids,))
        cur.execute("DELETE FROM requesters WHERE slack_user_id = ANY(%s)", (IDS,))
        cur.execute("DELETE FROM auth_event_outbox WHERE slack_user_id = ANY(%s)", (IDS,))
        cur.execute("DELETE FROM target_servers WHERE alias = %s", (TARGET,))


@pytest.fixture
def world():
    _wipe()
    with db.transaction() as cur:
        cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
        cur.execute("INSERT INTO target_servers (alias, host, default_database, username, "
                    "  password_encrypted, enabled) "
                    "VALUES (%s, 'it.example.internal', 'd', 'unused', 'unused', FALSE) "
                    "RETURNING id", (TARGET,))
        target = cur.fetchone()["id"]
    yield {"target": target}
    _wipe()


def _call(method: str = "PATCH") -> routes_service._Call:
    request = Request({"type": "http", "method": method, "path": "/it",
                       "headers": [], "query_string": b""})
    svc = ServicePrincipal(1, SVC, "0a0b0c0d", frozenset({"access:write"}))
    return routes_service._Call(svc=svc, request=request, mode="on", dry=False,
                                key="it-key-1")


@pytest.fixture
def people_pass(monkeypatch):
    """The person checks have their own unit tests. Here they pass, so that
    each test reaches the SQL."""
    monkeypatch.setattr(service_writes, "check_on_behalf_of", lambda obo, s, **kw: None)
    monkeypatch.setattr(service_writes, "person_name", lambda pid: "IT Approver")
    monkeypatch.setattr(service_writes, "check_approver", lambda obo, **kw: None)


# ---- migration 228 --------------------------------------------------------------

def test_migration_228_seeded_the_settings():
    rows = {r["key"]: r["value"] for r in db.fetch_all(
        "SELECT key, value FROM bot_config WHERE key = ANY(%s)",
        (["service_access_write", "service_write_max_per_hour"],))}
    assert set(rows) == {"service_access_write", "service_write_max_per_hour"}
    assert rows["service_access_write"] in service_writes.MODES
    assert 1 <= int(rows["service_write_max_per_hour"]) <= 1000


def test_the_answer_store_keeps_one_row_for_each_key(world):
    digest = "a" * 64
    with db.transaction() as cur:
        service_writes.lock_in(cur, SVC, "k-1")
        assert service_writes.stored_in(cur, SVC, "k-1") is None
        service_writes.store_in(cur, SVC, "k-1", digest, 201, {"id": "5"})
    kept = service_writes.stored(SVC, "k-1")
    assert kept == {"body_sha256": digest, "status": 201, "response": {"id": "5"}}
    with db.transaction() as cur:
        service_writes.store_in(cur, SVC, "k-2", digest, 204, None)
    assert service_writes.stored(SVC, "k-2")["response"] is None
    with pytest.raises(psycopg.errors.UniqueViolation):
        with db.transaction() as cur:
            service_writes.store_in(cur, SVC, "k-1", digest, 201, None)


@pytest.mark.parametrize("key,digest,status", [
    ("k-3", "a" * 64, 409),
    ("k-3", "not-a-hash", 200),
    ("x" * 129, "a" * 64, 200),
])
def test_the_answer_store_refuses_a_bad_row(world, key, digest, status):
    with pytest.raises(psycopg.errors.CheckViolation):
        with db.transaction() as cur:
            service_writes.store_in(cur, SVC, key, digest, status, None)


def test_old_answers_go_when_a_new_one_is_kept(world):
    db.execute("INSERT INTO service_idempotency (service_name, idem_key, body_sha256, "
               "  status, created_at) VALUES (%s, 'old', %s, 200, NOW() - interval '8 days')",
               (SVC, "b" * 64))
    db.execute("INSERT INTO service_idempotency (service_name, idem_key, body_sha256, "
               "  status, created_at) VALUES (%s, 'young', %s, 200, NOW() - interval '6 days')",
               (SVC, "b" * 64))
    with db.transaction() as cur:
        service_writes.store_in(cur, SVC, "new", "c" * 64, 200, {})
    assert service_writes.stored(SVC, "old") is None
    assert service_writes.stored(SVC, "young") is not None


def test_the_rate_limit_counts_only_this_service(world):
    before = service_writes.writes_last_hour(ACTOR)
    audit.log(None, ACTOR, "it", "service_write_refused", {"it": True})
    audit.log(None, ACTOR, "it", "service_write_planned", {"it": True})
    audit.log(None, ACTOR, "it", "effective_access_viewed", {"it": True})
    audit.log(None, "svc:it-svc-other", "it", "service_write_refused", {"it": True})
    assert service_writes.writes_last_hour(ACTOR) == before + 2


# ---- grants ---------------------------------------------------------------------

def test_a_grant_is_written_moved_and_revoked(world):
    tid = world["target"]
    end = _at(10)
    with db.transaction() as cur:
        row, whitelisted = grants.grant_in(
            cur, granter_id=APPROVER, granter_name="IT Approver", grantee_id=USER,
            grantee_profile={}, target_id=tid, mode="ro", databases=["orders"],
            reason="it", expires_at=end, audit_actor_id=ACTOR,
            audit_actor_name="It-svc-writes (for IT Approver)",
            audit_extra={"request_ref": REF})
    assert whitelisted is True and row["allowed_databases"] == ["orders"]
    got = db.fetch_one("SELECT granted_by FROM user_target_grants "
                       " WHERE slack_user_id = %s AND target_server_id = %s", (USER, tid))
    assert got["granted_by"] == APPROVER
    last = db.fetch_one("SELECT actor_slack_id, details FROM audit_log "
                        " WHERE action = 'access_granted' AND details->>'grantee' = %s "
                        " ORDER BY id DESC LIMIT 1", (USER,))
    assert last["actor_slack_id"] == ACTOR
    assert last["details"]["request_ref"] == REF

    live = routes_service._live_grant(USER, tid)
    assert live["mode"] == "ro" and live["ended"] is False

    new_end = _at(20)
    with db.transaction() as cur:
        old = grants.extend_user_grant_in(cur, grantee_id=USER, target_id=tid,
                                          new_end=new_end)
    assert abs((old - end).total_seconds()) < 1
    assert abs((routes_service._live_grant(USER, tid)["expires_at"]
                - new_end).total_seconds()) < 1

    # An ended grant: OTHER's, written as a person writes it with SQL. Its
    # window starts before it ends, as the migration-109 copy needs.
    db.execute("INSERT INTO user_target_grants (slack_user_id, target_server_id, "
               "  mode, granted_at, expires_at) "
               "VALUES (%s, %s, 'ro', NOW() - interval '2 hours', "
               "        NOW() - interval '1 hour')", (OTHER, tid))
    assert routes_service._live_grant(OTHER, tid)["ended"] is True
    with pytest.raises(grants.GrantEnded):
        with db.transaction() as cur:
            grants.extend_user_grant_in(cur, grantee_id=OTHER, target_id=tid,
                                        new_end=new_end)

    with db.transaction() as cur:
        gone = grants.revoke_in(cur, actor_id=ACTOR, actor_name="it",
                                grantee_id=USER, target_id=tid, reason="it",
                                audit_extra={"request_ref": REF})
    assert gone["mode"] == "ro"
    assert routes_service._live_grant(USER, tid) is None
    with db.transaction() as cur:
        assert grants.revoke_in(cur, actor_id=ACTOR, actor_name="it",
                                grantee_id=USER, target_id=tid) is None
    with pytest.raises(LookupError):
        with db.transaction() as cur:
            grants.extend_user_grant_in(cur, grantee_id=USER, target_id=tid,
                                        new_end=new_end)


def test_grant_in_refuses_the_control_plane(world, monkeypatch):
    monkeypatch.setattr(grants, "control_plane_target_ids", lambda: {world["target"]})
    with pytest.raises(PermissionError):
        with db.transaction() as cur:
            grants.grant_in(cur, granter_id=APPROVER, granter_name=None,
                            grantee_id=USER, grantee_profile={},
                            target_id=world["target"], mode="ro", databases=None,
                            reason=None, expires_at=_at(1))
    assert routes_service._live_grant(USER, world["target"]) is None


def test_the_target_lookup_reads_both_ways(world):
    by_alias = routes_service._target_row(alias=TARGET)
    by_id = routes_service._target_row(target_id=world["target"])
    assert by_alias == by_id
    assert by_alias["replica_of"] is None and by_alias["deleted_at"] is None


# ---- auto-approve rules -----------------------------------------------------------

def _legacy_rule(tid, user=USER, db_name="orders", days=3):
    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO auto_approve_grants (slack_user_id, max_tier, "
            "  target_server_id, database_name, expires_at, reason, granted_by) "
            "VALUES (%s, 'ro', %s, %s, %s, 'it', %s) RETURNING id",
            (user, tid, db_name, _at(days), APPROVER))
        return cur.fetchone()["id"]


def _mirror_of(legacy_id):
    """The migration-109 copy of USER's legacy rule on `orders`. `legacy_id`
    names the rule for the reader. USER has one such rule in each test."""
    return db.fetch_one(
        "SELECT g.id, g.valid_until, g.revoked_at FROM access_grant g "
        "  JOIN principal_identity i ON i.principal_id = g.principal_id "
        " WHERE i.external_id = %s AND g.auto_approve AND g.mirrored_from IS NOT NULL "
        "   AND g.database_name = %s ORDER BY g.id DESC LIMIT 1", (USER, "orders"))


def _native_rule(tid):
    """A person's rule written into access_grant directly, for OTHER. The
    legacy rule on another database makes the principal row."""
    _legacy_rule(tid, user=OTHER, db_name="seed")
    pid = db.fetch_one("SELECT principal_id FROM principal_identity "
                       " WHERE provider = 'slack' AND external_id = %s", (OTHER,))
    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO access_grant (principal_id, team_id, target_id, all_targets, "
            "  database_name, all_databases, tier, auto_approve, merge_with_team, "
            "  valid_until, reason) "
            "VALUES (%s, NULL, %s, FALSE, 'orders', FALSE, 'ro', TRUE, FALSE, %s, 'it') "
            "RETURNING id", (pid["principal_id"], tid, _at(3)))
        return cur.fetchone()["id"]


def test_the_rule_lookup_finds_a_legacy_rule_and_not_its_copy(world):
    tid = world["target"]
    lid = _legacy_rule(tid)
    rule = routes_service._auto_rule(str(lid))
    assert rule["subject"] == USER and rule["target_id"] == tid
    assert rule["kind"] == "legacy" and rule["tier"] == "ro"
    assert rule["database_name"] == "orders" and rule["ended"] is False
    copy = _mirror_of(lid)
    assert copy is not None
    with pytest.raises(service_writes.Refused) as e:
        routes_service._auto_rule(f"ag:{copy['id']}")
    assert e.value.status == 404


def test_the_rule_lookup_finds_a_native_rule(world):
    aid = _native_rule(world["target"])
    rule = routes_service._auto_rule(f"ag:{aid}")
    assert rule["subject"] == OTHER and rule["kind"] == "ag"
    assert rule["target_id"] == world["target"] and rule["ended"] is False


def _run_write(op):
    with db.transaction() as cur:
        return op.write(cur)


def test_patch_and_delete_a_legacy_rule(world, people_pass):
    tid = world["target"]
    lid = _legacy_rule(tid)
    new_end = _at(9)
    body = {"onBehalfOf": APPROVER, "requestRef": REF, "reason": "it",
            "expiresAt": new_end.isoformat()}
    op = routes_service._build_auto_patch(_call(), body, str(lid))
    _run_write(op)
    row = db.fetch_one("SELECT expires_at FROM auto_approve_grants WHERE id = %s", (lid,))
    assert abs((row["expires_at"] - new_end).total_seconds()) < 1
    copy = _mirror_of(lid)
    assert abs((copy["valid_until"] - new_end).total_seconds()) < 1
    last = db.fetch_one("SELECT actor_slack_id, details FROM audit_log "
                        " WHERE action = 'auto_approve_expiry_changed' "
                        "   AND details->>'grant_id' = %s ORDER BY id DESC LIMIT 1",
                        (str(lid),))
    assert last["actor_slack_id"] == ACTOR
    assert last["details"]["idempotency_key"] == "it-key-1"

    body = {"onBehalfOf": APPROVER, "requestRef": REF, "reason": "it"}
    _run_write(routes_service._build_auto_delete(_call("DELETE"), body, str(lid)))
    assert db.fetch_one("SELECT 1 AS x FROM auto_approve_grants WHERE id = %s",
                        (lid,)) is None
    assert _mirror_of(lid)["revoked_at"] is not None
    with pytest.raises(service_writes.Refused) as e:
        routes_service._build_auto_delete(_call("DELETE"), body, str(lid))
    assert e.value.status == 404


def test_patch_and_delete_a_native_rule(world, people_pass):
    aid = _native_rule(world["target"])
    new_end = _at(9)
    body = {"onBehalfOf": APPROVER, "requestRef": REF, "reason": "it",
            "expiresAt": new_end.isoformat()}
    _run_write(routes_service._build_auto_patch(_call(), body, f"ag:{aid}"))
    row = db.fetch_one("SELECT valid_until, revoked_at FROM access_grant WHERE id = %s",
                       (aid,))
    assert abs((row["valid_until"] - new_end).total_seconds()) < 1
    body = {"onBehalfOf": APPROVER, "requestRef": REF, "reason": "it"}
    _run_write(routes_service._build_auto_delete(_call("DELETE"), body, f"ag:{aid}"))
    row = db.fetch_one("SELECT revoked_at FROM access_grant WHERE id = %s", (aid,))
    assert row["revoked_at"] is not None
    with pytest.raises(service_writes.Refused) as e:
        routes_service._auto_rule(f"ag:{aid}")
    assert e.value.status == 404


def test_patch_of_a_rule_that_ended_writes_nothing(world, people_pass):
    tid = world["target"]
    lid = _legacy_rule(tid)
    op = routes_service._build_auto_patch(
        _call(), {"onBehalfOf": APPROVER, "requestRef": REF, "reason": "it",
                  "expiresAt": _at(9).isoformat()}, str(lid))
    db.execute("UPDATE auto_approve_grants SET starts_at = NOW() - interval '2 minutes', "
               "       expires_at = NOW() - interval '1 minute' WHERE id = %s", (lid,))
    with pytest.raises(service_writes.Refused) as e:
        _run_write(op)
    assert e.value.code == "rule_ended"
    row = db.fetch_one("SELECT expires_at FROM auto_approve_grants WHERE id = %s", (lid,))
    assert row["expires_at"] < datetime.now(timezone.utc)
