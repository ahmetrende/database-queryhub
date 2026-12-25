"""What a request of a Jr DBA may do when it runs (executor._run).

The basis is read from the database at run time, never from the request that
reached the executor. The safety pass here is the real one. The database is a
fake: tests/test_integration_jr_dba_run.py claims real rows.
"""
import contextlib
from types import SimpleNamespace

import pytest

from queryhub import emergency, executor, jr_dba

JR, SUPER = "U0JRDBA001", "U0JRSUP001"
ADMIN_ROLE = "ops_admin"
TARGET = SimpleNamespace(id=7, alias="prod-ledger", engine="postgres",
                         host="primary.example.test", port=5432,
                         default_database="ledger", enabled=True,
                         username="ops_ddl", replica_of=None, engine_config={})
DDL = "CREATE TABLE t (i int)"
KILL = "SELECT pg_terminate_backend(42)"


class _Result:
    status, row_count, truncated, csv_path, columns, error = "ok", 0, False, None, [], None

    def __getattr__(self, name):
        return None


@pytest.fixture
def world(monkeypatch):
    """One Jr DBA, one super-admin, and `box` to say what is true at run time."""
    box = SimpleNamespace(free=False, closed=False, supers={SUPER}, jrs={JR},
                          facts={}, session={"id": 5}, power=None, power_held=None,
                          options=[], failed=[],
                          audit=[], notes=[], unmasked=[], claimed=[])
    monkeypatch.setattr(executor.query_secrets, "statement_to_run", lambda r: r["query"])
    monkeypatch.setattr(executor.targets, "get", lambda tid: TARGET)
    monkeypatch.setattr(executor.engines, "is_executable", lambda e: True)
    monkeypatch.setattr(executor.admins, "is_super_admin", lambda p: p in box.supers)
    monkeypatch.setattr(executor.admins, "is_admin", lambda p: True)
    monkeypatch.setattr(jr_dba, "is_jr", lambda p: p in box.jrs)
    monkeypatch.setattr(jr_dba, "is_free", lambda t: box.free)
    monkeypatch.setattr(jr_dba, "is_closed", lambda t: box.closed)
    monkeypatch.setattr(jr_dba, "run_facts", lambda rid: dict(box.facts))
    monkeypatch.setattr(jr_dba, "login_names", lambda tid: {"ops_ro", "ops_ddl"})
    monkeypatch.setattr(jr_dba, "power", lambda pid, at_time=None: box.power)
    monkeypatch.setattr(jr_dba, "hold_power", lambda cur, pid: box.power_held)
    monkeypatch.setattr(emergency, "hold", lambda cur, sid, pid: box.session)
    monkeypatch.setattr(emergency, "note",
                        lambda cur, kind, *a, **k: box.notes.append((kind, k)))
    monkeypatch.setattr(executor.teams, "effective_mode_for_database", lambda *a: "ddl")
    monkeypatch.setattr(executor.targets, "get_credentials",
                        lambda tid, mode: (f"ops_{mode}", "pw"))
    monkeypatch.setattr(executor.replicas, "choose",
                        lambda *a: executor.replicas.Decision(route=None))
    monkeypatch.setattr(executor.cfg, "get_int", lambda k, d=None: d)
    monkeypatch.setattr(executor.cfg, "get_setting", lambda k, d=None: d)
    monkeypatch.setattr(executor.cfg, "target_ssl_kwargs", lambda host=None: {})
    monkeypatch.setattr(executor.row_limits, "effective_caps", lambda uid: (1000, 10 ** 6))
    monkeypatch.setattr(executor, "_team_role_for", lambda *a: None)
    monkeypatch.setattr(executor, "_cancel_requested", lambda rid: False)
    monkeypatch.setattr(executor, "_build_application_name", lambda r: "queryhub-test")
    monkeypatch.setattr(executor.pg_types, "register_infinity_safe_loaders", lambda c: None)
    monkeypatch.setattr(executor, "_finalize", lambda *a, **k: None)
    monkeypatch.setattr(executor, "_fail",
                        lambda client, request, msg, **k: box.failed.append(msg))
    monkeypatch.setattr(executor.audit, "log",
                        lambda *a, **k: box.audit.append((a[3], a[4])))
    monkeypatch.setattr(executor.audit, "log_in",
                        lambda cur, rid, who, name, action, details=None:
                        box.audit.append((action, details)))

    def execute_main(*a, **k):
        box.unmasked.append(k.get("unmasked"))
        return _Result()
    monkeypatch.setattr(executor, "_execute_main_statement", execute_main)

    class TxnCur:
        rowcount = 1

        def execute(self, sql, params=None):
            if "status = 'executing'" in sql:
                box.claimed.append(params)

        def fetchone(self):
            return None

    @contextlib.contextmanager
    def txn():
        yield TxnCur()
    monkeypatch.setattr(executor.db, "transaction", txn)

    def fetch_one(sql, params=None):
        if "super_ddl_role" in sql:
            return {"super_ddl_role": ADMIN_ROLE}
        return {"status": "executing"}
    monkeypatch.setattr(executor.db, "fetch_one", fetch_one)

    @contextlib.contextmanager
    def connect(host=None, port=None, **kw):
        box.options.append(kw.get("options", ""))

        class Cur:
            def execute(self, sql, params=None):
                pass

            def fetchone(self):
                return (4242,)

        class Conn:
            def add_notice_handler(self, h):
                pass

            def cursor(self):
                return contextlib.nullcontext(Cur())

            def commit(self):
                pass
        yield Conn()
    monkeypatch.setattr(executor.psycopg, "connect", connect)
    return box


def _run(query=DDL, tier="ddl", who=JR, **over):
    executor._run({"id": 1, "query": query, "target_server_id": 7,
                   "database_name": "ledger", "wants_result": False,
                   "result_format": "csv", "requester_slack_id": who,
                   "requester_name": "someone", "engine": "postgres",
                   "required_tier": tier, **over}, None)


def _facts(tier="ddl", by=None, **over):
    return {"requester_slack_id": JR, "decided_by_slack_id": by, "emergency_id": None,
            "unmask_approved_by": None, "unmasked": False,
            "required_tier": tier, **over}


def _started(box):
    return next(d for a, d in box.audit if a == "execution_started")


# ---- a basis, or nothing ----------------------------------------------------

@pytest.mark.parametrize("query, tier", [
    (DDL, "ddl"), ("UPDATE t SET i = 1 WHERE i = 2", "rw")])
def test_with_no_basis_a_write_does_not_run(world, query, tier):
    """The row says approved. Nothing that is true now supports it: the flag
    was cleared, or the approver is not a super-admin any more."""
    world.facts = _facts(tier, by="U0JRCAP001")
    _run(query, tier, jr_basis="test")
    assert world.options == [] and world.claimed == []
    assert len(world.failed) == 1 and "super-admin" in world.failed[0]


def test_an_approved_ddl_runs_with_the_admin_role(world):
    world.facts = _facts(by=SUPER)
    _run()
    assert world.failed == [] and f"-c role={ADMIN_ROLE}" in world.options[0]
    started = _started(world)
    assert started["jr_basis"] == "approved" and started["elevated"] is True


def test_the_approver_must_be_a_super_admin_now(world):
    world.facts = _facts(by=SUPER)
    world.supers = set()
    _run()
    assert world.options == [] and world.failed


def test_a_free_server_needs_no_approval(world):
    world.free = True
    world.facts = _facts(by="AUTO")
    _run()
    assert world.failed == [] and f"-c role={ADMIN_ROLE}" in world.options[0]
    assert _started(world)["jr_basis"] == "test"


def test_a_write_below_ddl_does_not_enter_the_role(world):
    world.facts = _facts("rw", by=SUPER)
    _run("UPDATE t SET i = 1 WHERE i = 2", "rw")
    assert world.failed == [] and "role=" not in world.options[0]
    assert "elevated" not in _started(world)


def test_a_read_needs_no_basis_and_no_role(world):
    world.facts = _facts("ro", by="AUTO")
    _run("SELECT 1", "ro")
    assert world.failed == [] and "role=" not in world.options[0]
    assert "read_only=on" in world.options[0]
    assert world.unmasked == [False]


# ---- the text that runs -----------------------------------------------------

def test_an_approved_session_kill_runs(world):
    world.facts = _facts("rw", by=SUPER)
    executor_tier = jr_dba.analyze(KILL, engine="postgres", free=False)[0].main_tier
    world.facts["required_tier"] = executor_tier
    _run(KILL, executor_tier)
    assert world.failed == [] and world.options


def test_a_request_never_runs_above_the_tier_the_approver_saw(world):
    world.facts = _facts("rw", by=SUPER)
    _run(DDL, "rw")
    assert world.options == [] and "RW" in world.failed[0]


@pytest.mark.parametrize("free", [True, False])
def test_a_shared_login_is_never_changed(world, free):
    world.free = free
    world.facts = _facts(by=SUPER)
    _run("ALTER ROLE ops_ddl PASSWORD 'x'")
    assert world.options == [] and world.failed == [jr_dba.LOGIN_MESSAGE]


# ---- masking ----------------------------------------------------------------

def test_a_plain_approval_runs_masked(world):
    world.facts = _facts("ro", by=SUPER, unmasked=True)
    _run("SELECT 1", "ro", unmasked=True)
    assert world.unmasked == [False]
    assert not any(a == "result_unmasked" for a, _ in world.audit)


def test_only_approve_unmasked_removes_the_mask(world):
    world.facts = _facts("ro", by=SUPER, unmasked=True, unmask_approved_by=SUPER)
    _run("SELECT 1", "ro", unmasked=True)
    assert world.unmasked == [True]
    details = next(d for a, d in world.audit if a == "result_unmasked")
    assert details["approved_by"] == SUPER


# ---- emergency --------------------------------------------------------------

def test_an_open_emergency_runs_and_writes_its_notice_in_the_claim(world):
    world.facts = _facts(by="AUTO", emergency_id=5)
    _run(emergency_id=5)
    assert world.failed == [] and f"-c role={ADMIN_ROLE}" in world.options[0]
    assert _started(world)["jr_basis"] == "emergency"
    assert [k for k, _ in world.notes] == ["run_started"]


def test_a_closed_emergency_stops_the_request_at_the_claim(world):
    world.facts = _facts(by="AUTO", emergency_id=5)
    world.session = None
    _run(emergency_id=5)
    assert world.options == [] and world.claimed == [] and world.notes == []
    assert "emergency" in world.failed[0].lower()


# ---- a power grant ----------------------------------------------------------

GRANT = {"id": 3, "principal_id": JR}


def test_a_power_grant_runs_a_ddl_and_writes_its_notice_in_the_claim(world):
    world.power = world.power_held = GRANT
    world.facts = _facts(by="AUTO")
    _run(jr_basis="power", justification="the index is missing")
    assert world.failed == [] and f"-c role={ADMIN_ROLE}" in world.options[0]
    assert _started(world)["jr_basis"] == "power"
    (kind, sent), = world.notes
    assert kind == "run_started" and sent["session_id"] is None
    assert sent["payload"]["basis"] == "power" and sent["payload"]["unmasked"] is False
    assert sent["payload"]["why"] == "the index is missing"


def test_a_power_grant_removes_the_mask_and_says_so(world):
    world.power = world.power_held = GRANT
    world.facts = _facts("ro", by="AUTO", unmasked=True)
    _run("SELECT 1", "ro", unmasked=True)
    assert world.unmasked == [True]
    details = next(d for a, d in world.audit if a == "result_unmasked")
    assert "power grant" in details["reason"]
    assert world.notes[0][1]["payload"]["unmasked"] is True


def test_a_masked_read_on_a_power_grant_sends_no_notice(world):
    world.power = GRANT          # nothing holds the row: a read needs no basis
    world.facts = _facts("ro", by="AUTO")
    _run("SELECT 1", "ro")
    assert world.failed == [] and world.notes == [] and world.unmasked == [False]


def test_a_power_grant_that_closed_stops_the_request_at_the_claim(world):
    world.power = GRANT
    world.facts = _facts(by="AUTO")
    _run(jr_basis="power")
    assert world.options == [] and world.claimed == [] and world.notes == []
    assert world.failed == [jr_dba.POWER_ENDED]


def test_a_power_grant_gives_nothing_on_a_closed_target(world):
    world.power = world.power_held = GRANT
    world.closed = True
    world.facts = _facts(by="AUTO")
    _run(jr_basis="power")
    assert world.options == [] and "super-admin" in world.failed[0]


# ---- a person who lost the level --------------------------------------------

def test_a_row_with_a_jr_basis_does_not_run_for_a_plain_admin(world):
    """The level is gone and the admin row is still there. The row was
    approved on the level, so it does not run on what is left."""
    world.jrs = set()
    world.facts = _facts(by="AUTO")
    _run(jr_basis="test")
    assert world.options == [] and world.failed


def test_other_people_are_not_asked(world, monkeypatch):
    def boom(rid):
        raise AssertionError("read for a person with no level")
    monkeypatch.setattr(jr_dba, "run_facts", boom)
    _run("SELECT 1", "ro", who="U0JRDEV001")
    assert world.failed == []
