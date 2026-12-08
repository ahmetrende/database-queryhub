"""Owner roles that super-admin DDL cannot enter, and the sync that grants them.

Measured on the fleet: a super-admin DDL script that runs `SET ROLE <owner>`
failed, because PostgreSQL checks the SESSION user (the ddl login), and the
login had no SET chain to the owner. The fix is one grant per owner role:
GRANT <owner> TO <super_ddl_role> WITH INHERIT FALSE, SET TRUE.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

from queryhub import executor as ex
from queryhub import owner_roles as owners

SUPER = "queryhub_superadmin"


def _row(role, *, superuser=False, can_set=False, system_role=False):
    return {"role": role, "superuser": superuser, "can_set": can_set,
            "system_role": system_role}


# --- pure helpers -------------------------------------------------------------

def test_missing_roles_keeps_only_roles_the_login_cannot_set():
    rows = [_row("auth_appuser"),
            _row("ahmet"),
            _row("root", can_set=True),
            _row("rdsAdmin", superuser=True, system_role=True),
            _row("pg_database_owner", system_role=True),
            _row("postgres_su", superuser=True)]
    assert owners.missing_roles(rows) == {"auth_appuser", "ahmet"}


@pytest.mark.parametrize("message, role", [
    ('permission denied to set role "auth_appuser"', "auth_appuser"),
    ('ERROR: Permission denied to set role "Odd ""Name"""', 'Odd "Name"'),
    ('permission denied for table users', None),
    ('must be owner of table t', None),
    ("", None),
])
def test_set_role_denied_reads_the_role_name(message, role):
    assert owners.set_role_denied(message) == role


def test_grant_statement_quotes_both_names():
    s = owners.grant_statement('we"ird', SUPER).as_string(None)
    assert s == ('GRANT "we""ird" TO "queryhub_superadmin" '
                 'WITH INHERIT FALSE, SET TRUE')


@pytest.mark.parametrize("raw, expected", [
    ("off", "off"), ("report", "report"), (" APPLY ", "apply"),
    ("yes", "report"), ("", "report"), (None, "report"),
])
def test_mode_unknown_value_counts_as_report(monkeypatch, raw, expected):
    monkeypatch.setattr(owners.cfg, "get_setting", lambda k, d=None: raw)
    assert owners.mode() == expected


def test_report_text_lists_missing_roles():
    results = [owners.TargetResult(1, "a", missing=["x", "y"]),
               owners.TargetResult(2, "b")]
    text = owners.report_text(results, applied=False)
    assert "2 on 1 connection(s)" in text
    assert "`a`: x, y" in text
    assert "`b`" not in text


def test_report_text_is_none_when_nothing_is_missing():
    results = [owners.TargetResult(1, "a"),
               owners.TargetResult(2, "b", error="OperationalError: down")]
    assert owners.report_text(results, applied=False) is None
    assert owners.report_text(results, applied=True) is None


def test_report_text_after_apply_names_grants_and_failures():
    results = [owners.TargetResult(1, "a", missing=["x"], granted=["x"]),
               owners.TargetResult(2, "b", missing=["y"],
                                   failed={"y": "InsufficientPrivilege: no"}),
               owners.TargetResult(3, "c", missing=["z"], error="boom")]
    text = owners.report_text(results, applied=True)
    assert "1 granted on 1 connection(s)" in text
    assert "`b` y: InsufficientPrivilege: no" in text
    assert "`c`: boom" in text


def test_targets_never_include_the_control_plane(monkeypatch):
    monkeypatch.setattr(owners.db, "fetch_all", lambda *a, **k: [
        {"id": 1, "alias": "control"}, {"id": 5, "alias": "app"}])
    import queryhub.grants as grants
    monkeypatch.setattr(grants, "control_plane_target_ids", lambda: {1})
    assert [r["alias"] for r in owners.targets()] == ["app"]
    assert owners.targets("control") == []


# --- grant(): savepoint per role ----------------------------------------------

class _Cur:
    def __init__(self, log, refuse, not_settable):
        self.log, self.refuse, self.not_settable = log, refuse, not_settable
        self._last = None

    def execute(self, stmt, params=None):
        text = stmt if isinstance(stmt, str) else stmt.as_string(None)
        self.log.append(text)
        for role in self.refuse:
            if text.startswith(f'GRANT "{role}"'):
                raise RuntimeError("refused")
        if "pg_has_role" in text:
            self._last = (params[0] not in self.not_settable,)

    def fetchone(self):
        return self._last


class _Conn:
    def __init__(self, cur):
        self.cur, self.committed = cur, False

    def cursor(self):
        return self.cur

    def commit(self):
        self.committed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _grant(monkeypatch, missing, refuse=(), not_settable=()):
    log: list[str] = []
    conn = _Conn(_Cur(log, set(refuse), set(not_settable)))
    monkeypatch.setattr(owners, "_connect", lambda *a, **k: conn)
    res = owners.TargetResult(7, "t", missing=list(missing))
    owners.grant({"super_ddl_role": SUPER, "default_database": "app"}, res)
    return res, log, conn


def test_grant_enters_the_super_role_and_checks_each_grant(monkeypatch):
    res, log, conn = _grant(monkeypatch, ["a", "b"])
    assert res.granted == ["a", "b"] and not res.failed
    assert conn.committed
    assert 'SET LOCAL ROLE "queryhub_superadmin"' in log
    assert log.index('SET LOCAL ROLE "queryhub_superadmin"') < log.index(
        'GRANT "a" TO "queryhub_superadmin" WITH INHERIT FALSE, SET TRUE')
    assert sum("pg_has_role(session_user" in s for s in log) == 2


def test_a_refused_grant_rolls_back_alone(monkeypatch):
    res, log, conn = _grant(monkeypatch, ["a", "b", "c"], refuse={"b"})
    assert res.granted == ["a", "c"]
    assert set(res.failed) == {"b"}
    assert log.count("ROLLBACK TO SAVEPOINT owner_grant") == 1
    assert conn.committed


def test_a_grant_that_gives_no_set_is_rolled_back(monkeypatch):
    res, log, _ = _grant(monkeypatch, ["a", "b"], not_settable={"a"})
    assert res.granted == ["b"]
    assert "did not give SET" in res.failed["a"]


def test_a_connection_error_grants_nothing(monkeypatch):
    def boom(*a, **k):
        raise OSError("no route")
    monkeypatch.setattr(owners, "_connect", boom)
    res = owners.TargetResult(7, "t", missing=["a"])
    owners.grant({"super_ddl_role": SUPER}, res)
    assert res.granted == [] and "no route" in res.error


# --- executor: the DBA-manual reason names the role ---------------------------

ERR = 'permission denied to set role "auth_appuser"'
REQUEST = {"requester_slack_id": "U_SUPER", "target_server_id": 38,
           "query": "SET LOCAL ROLE auth_appuser; GRANT CREATE ON SCHEMA public TO x"}


@pytest.fixture
def super_admin(monkeypatch):
    monkeypatch.setattr(ex.admins, "is_super_admin", lambda uid: uid == "U_SUPER")
    monkeypatch.setattr(ex.db, "fetch_one",
                        lambda *a, **k: {"super_ddl_role": SUPER})


def test_elevated_set_role_failure_names_role_and_script(super_admin):
    said = ex._ddl_privilege_reason(Exception(ERR), REQUEST, SUPER)
    assert 'cannot enter the role "auth_appuser"' in said
    assert owners.SCRIPT in said


def test_a_plain_ddl_run_keeps_the_scrubbed_error(super_admin):
    plain = {**REQUEST, "requester_slack_id": "U_PLAIN"}
    said = ex._ddl_privilege_reason(Exception(ERR), plain, "team_role")
    assert owners.SCRIPT not in said
    assert ex._ddl_privilege_reason(Exception(ERR), REQUEST, None) \
        == ex.errors.scrub(Exception(ERR), query=REQUEST["query"])


def test_another_privilege_error_keeps_the_scrubbed_error(super_admin):
    e = Exception("must be owner of table users")
    assert ex._ddl_privilege_reason(e, REQUEST, SUPER) \
        == ex.errors.scrub(e, query=REQUEST["query"])


# --- the script ---------------------------------------------------------------

def _script():
    path = Path(__file__).resolve().parent.parent / "scripts" / \
        "sync_superadmin_owner_roles.py"
    spec = importlib.util.spec_from_file_location("sync_owner_roles", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["sync_owner_roles"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def script(monkeypatch):
    mod = _script()
    calls = {"dm": [], "grant": [], "audit": 0}
    import contextlib

    @contextlib.contextmanager
    def lock():
        yield True
    monkeypatch.setattr(owners, "run_lock", lock)
    monkeypatch.setattr(owners, "targets", lambda alias=None: [
        {"id": 5, "alias": "app", "super_ddl_role": SUPER}])
    monkeypatch.setattr(owners, "survey", lambda row: owners.TargetResult(
        row["id"], row["alias"], missing=["auth_appuser"]))

    def grant(row, res):
        calls["grant"].append(row["alias"])
        res.granted = list(res.missing)
    monkeypatch.setattr(owners, "grant", grant)

    def audit_(results):
        calls["audit"] += 1
        return True
    monkeypatch.setattr(owners, "write_audit", audit_)
    monkeypatch.setattr(mod, "_dm_admins", lambda text: calls["dm"].append(text))
    return mod, calls


def _mode(monkeypatch, value):
    monkeypatch.setattr(owners, "mode", lambda: value)


def test_off_does_nothing(script, monkeypatch):
    mod, calls = script
    _mode(monkeypatch, "off")
    assert mod.run(commit=True, alias=None) == 0
    assert calls == {"dm": [], "grant": [], "audit": 0}


def test_without_commit_nothing_changes_and_nobody_is_told(script, monkeypatch):
    mod, calls = script
    _mode(monkeypatch, "apply")
    assert mod.run(commit=False, alias=None) == 0
    assert calls == {"dm": [], "grant": [], "audit": 0}


def test_report_mode_dms_the_list_and_grants_nothing(script, monkeypatch):
    mod, calls = script
    _mode(monkeypatch, "report")
    assert mod.run(commit=True, alias=None) == 0
    assert calls["grant"] == [] and calls["audit"] == 0
    assert "`app`: auth_appuser" in calls["dm"][0]


def test_apply_mode_grants_audits_and_dms_the_result(script, monkeypatch):
    mod, calls = script
    _mode(monkeypatch, "apply")
    assert mod.run(commit=True, alias=None) == 0
    assert calls["grant"] == ["app"] and calls["audit"] == 1
    assert "1 granted on 1 connection(s)" in calls["dm"][0]


def test_an_unknown_target_alias_exits_2(script, monkeypatch):
    mod, _ = script
    _mode(monkeypatch, "report")
    monkeypatch.setattr(owners, "targets", lambda alias=None: [])
    assert mod.run(commit=False, alias="nope") == 2
