"""A super-admin may run one request for up to `super_admin_timeout_max_sec`.

The statement timeout and the three limits that stop a running request (worker
budget, runaway watchdog, orphan lease) must move together. Otherwise one of
them stops a long VACUUM FULL before its own statement timeout does.
"""
import pytest

from queryhub import cancellation, executor, long_run, query_safety
from queryhub import exec_worker as ew

SUPER = "U0SUPER0001"
OTHER = "U0OTHER0001"


@pytest.fixture
def config(monkeypatch):
    vals = {"query_timeout_sec": 300, "super_admin_timeout_max_sec": 3600,
            "execution_runaway_sec": 420, "execution_lease_sec": 900,
            "exec_job_budget_sec": 600}
    monkeypatch.setattr(long_run.cfg, "get_int", lambda k, d=None: vals.get(k, d))
    monkeypatch.setattr("queryhub.admins.is_super_admin",
                        lambda pid: pid == SUPER)
    return vals


# ---- long_run ---------------------------------------------------------------

def test_a_super_admin_gets_the_extra_time(config):
    assert long_run.max_sec() == 3600
    assert long_run.extra_sec(SUPER) == 3300
    assert long_run.extra_sec(OTHER) == 0
    assert long_run.extra_sec(None) == 0


def test_the_max_never_drops_below_the_normal_timeout(config):
    config["super_admin_timeout_max_sec"] = 60
    assert long_run.max_sec() == 300
    assert long_run.extra_sec(SUPER) == 0


def test_a_failed_lookup_gives_the_normal_limits(config, monkeypatch):
    def boom(pid):
        raise RuntimeError("control DB down")
    monkeypatch.setattr("queryhub.admins.is_super_admin", boom)
    assert long_run.extra_sec(SUPER) == 0


def test_the_cache_asks_once_per_person(config, monkeypatch):
    calls = []
    monkeypatch.setattr("queryhub.admins.is_super_admin",
                        lambda pid: calls.append(pid) or pid == SUPER)
    cache = long_run.ExtraCache()
    assert [cache(SUPER), cache(SUPER), cache(OTHER)] == [3300, 3300, 0]
    assert calls == [SUPER, OTHER]


# ---- SET statement_timeout --------------------------------------------------

@pytest.mark.parametrize("value", ["'40min'", "'1h'", "3600000"])
def test_a_super_admin_may_set_up_to_the_max(config, value):
    ok, rewritten, err = query_safety._validate_set(
        f"SET statement_timeout = {value}", {"statement_timeout"}, unrestricted=True)
    assert ok, err
    assert rewritten.upper().startswith("SET LOCAL")


def test_a_super_admin_may_not_pass_the_max(config):
    ok, _, err = query_safety._validate_set(
        "SET statement_timeout = '61min'", {"statement_timeout"}, unrestricted=True)
    assert not ok and "3600000 ms" in err


def test_a_super_admin_may_not_remove_the_limit(config):
    ok, _, err = query_safety._validate_set(
        "SET statement_timeout = 0", {"statement_timeout"}, unrestricted=True)
    assert not ok and "DISABLE" in err


def test_everyone_else_keeps_ten_minutes(config):
    ok, _, err = query_safety._validate_set(
        "SET statement_timeout = '40min'", {"statement_timeout"})
    assert not ok and "600000 ms" in err


# ---- worker budget ----------------------------------------------------------

def test_the_worker_budget_grows_for_a_super_admin(config, monkeypatch):
    seen = {}

    class Proc:
        pid = 1

        def wait(self, timeout=None):
            seen["timeout"] = timeout
            return 0
    monkeypatch.setattr(ew, "budget_sec", lambda: 600)
    monkeypatch.setattr(ew, "_spawn", lambda r: Proc())
    ew.run({"id": 1, "requester_slack_id": SUPER}, None)
    assert seen["timeout"] == 600 + 3300
    ew.run({"id": 2, "requester_slack_id": OTHER}, None)
    assert seen["timeout"] == 600


# ---- runaway watchdog -------------------------------------------------------

def _watchdog(monkeypatch, rows):
    stopped = []
    monkeypatch.setattr(cancellation.db, "fetch_all", lambda sql, params=None: rows)
    monkeypatch.setattr(cancellation.cfg, "get_int",
                        lambda k, d=None: 420 if k == "execution_runaway_sec" else d)
    monkeypatch.setattr(cancellation, "request_cancel", lambda *a: None)
    monkeypatch.setattr(cancellation, "stop_backend", lambda rid: "terminated")
    monkeypatch.setattr(cancellation, "_fail_request",
                        lambda rid, *a: stopped.append(rid) or True)
    return stopped


def test_the_watchdog_waits_longer_for_a_super_admin(config, monkeypatch):
    stopped = _watchdog(monkeypatch, [
        {"id": 1, "requester_slack_id": SUPER, "age_sec": 1800},   # still inside
        {"id": 2, "requester_slack_id": SUPER, "age_sec": 3800},   # past 3720
        {"id": 3, "requester_slack_id": OTHER, "age_sec": 500},    # past 420
    ])
    assert cancellation.sweep_runaways() == 2
    assert stopped == [2, 3]


# ---- orphan lease -----------------------------------------------------------

def test_the_lease_grows_for_a_started_super_admin_request(config, monkeypatch):
    leases = {}

    class Cur:
        rowcount = 0

        def execute(self, sql, params):
            leases[params[1]] = params[2]

    class Tx:
        def __enter__(self):
            return Cur()

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(executor.cfg, "get_int",
                        lambda k, d=None: 900 if k == "execution_lease_sec" else d)
    monkeypatch.setattr(executor.db, "fetch_all", lambda sql, params=None: [
        {"id": 1, "requester_slack_id": SUPER, "not_started": False},
        {"id": 2, "requester_slack_id": SUPER, "not_started": True},
        {"id": 3, "requester_slack_id": OTHER, "not_started": False},
    ])
    monkeypatch.setattr(executor.db, "transaction", lambda: Tx())
    executor.reconcile_orphaned_executing()
    assert leases == {1: 900 + 3300, 2: 900, 3: 900}
