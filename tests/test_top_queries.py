"""Top queries from pg_stat_statements (gap C1, PostgreSQL part), server side.

Nothing here reaches a database. The connection and cursor are fakes that
answer each statement with fixed rows.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from queryhub import pii, targets
from queryhub import top_queries as tq
from queryhub.web import admin as web_admin
from queryhub.web import routes_admin as ra

SUPER = {"sub": "U000EXAMPLE", "name": "Super Admin"}
DBA = {"sub": "U000SCOPED1", "name": "Scoped Dba"}
T0 = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
NEW_COLS = ("total_exec_time", "mean_exec_time", "max_exec_time")
OLD_COLS = ("total_time", "mean_time", "max_time")
ROW_COLS = ["queryid", "calls", "total_ms", "mean_ms", "max_ms", "rows",
            "shared_blks_hit", "shared_blks_read", "temp_blks_written",
            "query", "query_len"]


def _target(engine: str = "postgres") -> targets.TargetServer:
    return targets.TargetServer(
        id=42, alias="prod-beta", host="db.example.internal", port=5432,
        default_database="ledger", username="reader", enabled=True, notes=None,
        engine=engine, engine_config={}, ai_allowed=True, mcp_allowed=True)


def _stmt(qid="9223372036854775807", query="SELECT * FROM t WHERE id = $1",
          hit=90, read=10, qlen=None):
    return (qid, 1200, 3456.789, 2.881, 640.5, 1200, hit, read, 0, query,
            qlen if qlen is not None else len(query or ""))


class FakeCursor:
    """Answers by statement. A main read is any statement on
    pg_stat_statements other than the info view."""

    def __init__(self, version=160002, ext="1.10", rows=(), fail=None,
                 reset=T0):
        self.version, self.ext, self.rows = version, ext, list(rows)
        self.fail, self.reset = fail, reset
        self.sql: list[str] = []
        self.params: list = []
        self.description: list[tuple] | None = None
        self._rows: list[tuple] = []

    def _set(self, cols, rows):
        self.description = [(c,) for c in cols]
        self._rows = rows

    def execute(self, sql, params=None):
        self.sql.append(sql)
        self.params.append(params)
        if sql == tq.VERSION_SQL:
            self._set(["version_num"], [(self.version,)])
        elif sql == tq.EXTENSION_SQL:
            self._set(["extversion"], [(self.ext,)] if self.ext else [])
        elif sql == tq.STATS_RESET_SQL:
            self._set(["stats_reset"], [(self.reset,)])
        elif "FROM pg_stat_statements" in sql:
            if self.fail is not None:
                raise self.fail
            self._set(ROW_COLS, self.rows)
        else:
            raise AssertionError("unexpected statement: " + sql)

    def fetchall(self):
        return list(self._rows)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeConn:
    def __init__(self, cur):
        self.cur = cur
        self.rolled_back = False

    def cursor(self):
        return self.cur

    def rollback(self):
        self.rolled_back = True

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def masking_off(monkeypatch):
    monkeypatch.setattr(tq.sv.pii, "is_enabled", lambda: False)


@pytest.fixture
def wired(monkeypatch):
    st: dict = {"cur": FakeCursor(), "conn": None, "login": None}
    monkeypatch.setattr(tq.targets, "get_credentials",
                        lambda tid, mode: ("reader_ro", "pw") if mode == "ro"
                        else pytest.fail("top queries must use the RO login"))

    def _conn(target, user, password, database, timeout_sec=None):
        st["login"] = (user, database, timeout_sec)
        st["conn"] = FakeConn(st["cur"])
        return st["conn"]

    monkeypatch.setattr(tq.sv, "_connect_pg", _conn)
    return st


def _main_sql(cur: FakeCursor) -> str:
    found = [s for s in cur.sql if "FROM pg_stat_statements " in s]
    assert len(found) == 1
    return found[0]


# ---------------------------------------------------------------------------
# Version and column choice
# ---------------------------------------------------------------------------

def test_extension_1_8_and_later_reads_the_exec_time_columns(wired, masking_off):
    wired["cur"] = FakeCursor(version=160002, ext="1.10", rows=[_stmt()])
    out = tq.read_top_queries(_target(), "ledger", "mean", 10)
    sql = _main_sql(wired["cur"])
    assert all(c in sql for c in NEW_COLS)
    assert not any(c + " " in sql for c in OLD_COLS)
    assert "ORDER BY mean_exec_time DESC" in sql
    assert out["extensionVersion"] == "1.10" and out["serverVersionNum"] == 160002


def test_an_old_extension_on_a_new_server_keeps_the_old_columns(wired, masking_off):
    # PostgreSQL 13 with the extension never updated still has total_time.
    wired["cur"] = FakeCursor(version=130011, ext="1.7", rows=[_stmt()])
    tq.read_top_queries(_target(), "ledger", "total", 10)
    sql = _main_sql(wired["cur"])
    assert all(c in sql for c in OLD_COLS)
    assert "exec_time" not in sql
    assert "ORDER BY total_time DESC" in sql


def test_an_unparsable_extension_version_falls_back_to_the_server_version():
    assert tq.time_columns(130000, "dev") == NEW_COLS
    assert tq.time_columns(120015, "dev") == OLD_COLS
    assert tq.time_columns(None, None) == OLD_COLS


def test_stats_reset_is_read_on_pg14_with_extension_1_9(wired, masking_off):
    wired["cur"] = FakeCursor(version=140010, ext="1.9", rows=[_stmt()])
    out = tq.read_top_queries(_target(), "ledger")
    assert out["statsReset"] == T0.isoformat()


def test_stats_reset_is_not_read_before_pg14(wired, masking_off):
    wired["cur"] = FakeCursor(version=130011, ext="1.8", rows=[_stmt()])
    out = tq.read_top_queries(_target(), "ledger")
    assert tq.STATS_RESET_SQL not in wired["cur"].sql
    assert out["statsReset"] is None


# ---------------------------------------------------------------------------
# Missing or not loaded
# ---------------------------------------------------------------------------

def test_a_missing_extension_gives_a_message_and_creates_nothing(wired, masking_off):
    wired["cur"] = FakeCursor(ext=None)
    out = tq.read_top_queries(_target(), "billing")
    assert out["installed"] is False and out["rows"] == []
    assert out["notes"] == ["pg_stat_statements is not installed in billing."]
    assert not any("FROM pg_stat_statements" in s for s in wired["cur"].sql)
    assert not any("CREATE" in s.upper() for s in wired["cur"].sql)
    assert wired["conn"].rolled_back


def test_an_extension_that_is_not_preloaded_gives_a_message(wired, masking_off):
    wired["cur"] = FakeCursor(fail=RuntimeError(
        "pg_stat_statements must be loaded via shared_preload_libraries"))
    out = tq.read_top_queries(_target(), "ledger")
    assert out["installed"] is True and out["rows"] == []
    assert out["notes"] == [tq.NOTE_NOT_LOADED.format(db="ledger")]


def test_another_read_error_is_raised(wired, masking_off):
    wired["cur"] = FakeCursor(fail=RuntimeError("canceling statement due to statement timeout"))
    with pytest.raises(RuntimeError, match="statement timeout"):
        tq.read_top_queries(_target(), "ledger")


# ---------------------------------------------------------------------------
# Limit, login, normalization
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("asked, sent", [(5000, 200), (0, 1), (-3, 1),
                                         ("abc", 50), (None, 50), (75, 75)])
def test_the_limit_is_capped_and_bound(wired, masking_off, asked, sent):
    out = tq.read_top_queries(_target(), "ledger", "calls", asked)
    i = wired["cur"].sql.index(_main_sql(wired["cur"]))
    assert wired["cur"].params[i] == (sent,)
    assert out["limit"] == sent


def test_the_read_uses_the_ro_login_and_a_5_second_timeout(wired, masking_off):
    tq.read_top_queries(_target(), "ledger")
    assert wired["login"] == ("reader_ro", "ledger", 5)


def test_rows_are_normalized(wired, masking_off):
    long_text = "SELECT " + "x, " * 900 + "1"
    wired["cur"] = FakeCursor(rows=[
        _stmt(hit=90, read=10),
        _stmt(qid="17", hit=0, read=0, query=long_text[:tq.QUERY_CHARS],
              qlen=len(long_text)),
    ])
    out = tq.read_top_queries(_target(), "ledger")
    a, b = out["rows"]
    # A 64-bit query id stays exact as text. A JS number would round it.
    assert a["queryid"] == "9223372036854775807"
    assert a["calls"] == 1200 and a["totalMs"] == 3456.789 and a["maxMs"] == 640.5
    assert a["hitPct"] == 90.0 and a["queryTruncated"] is False
    assert b["hitPct"] is None and b["queryTruncated"] is True
    assert out["notes"] == []


def test_an_unknown_order_is_refused_before_connecting(wired):
    with pytest.raises(ValueError, match="Unknown order"):
        tq.read_top_queries(_target(), "ledger", "total; DROP TABLE t")
    assert wired["conn"] is None


@pytest.mark.parametrize("engine", ["mssql", "clickhouse"])
def test_another_engine_is_not_supported(wired, engine):
    with pytest.raises(tq.NotSupported, match="PostgreSQL only"):
        tq.read_top_queries(_target(engine), "ledger")
    assert wired["conn"] is None


# ---------------------------------------------------------------------------
# Masking
# ---------------------------------------------------------------------------

def _email_detectors():
    pack = next(iter(pii.REGION_PACKS.values()))
    found = [d for d in pack if d.name == "email"]
    assert found, "the detector pack has no email detector"
    return found


def test_an_email_in_the_text_is_masked(wired, monkeypatch):
    monkeypatch.setattr(tq.sv.pii, "is_enabled", lambda: True)
    monkeypatch.setattr(pii, "active_detectors", _email_detectors)
    wired["cur"] = FakeCursor(rows=[_stmt(
        query="SELECT * FROM users WHERE email = 'alice@example.com'")])
    out = tq.read_top_queries(_target(), "ledger")
    q = out["rows"][0]["query"]
    assert q is not None and "alice@example.com" not in q
    assert q.startswith("SELECT * FROM users WHERE email = ")


def test_a_masking_error_hides_the_text(wired, monkeypatch):
    monkeypatch.setattr(tq.sv.pii, "is_enabled", lambda: True)

    def _boom(value, found, _depth=0):
        raise RuntimeError("detector failed")

    monkeypatch.setattr(tq.sv.pii, "mask_value", _boom)
    wired["cur"] = FakeCursor(rows=[_stmt(query="SELECT 'alice@example.com'")])
    r = tq.read_top_queries(_target(), "ledger")["rows"][0]
    assert r["query"] is None and r["queryHidden"] is True


def test_insufficient_privilege_hides_the_text_with_one_note(wired, masking_off):
    wired["cur"] = FakeCursor(rows=[_stmt(query="<insufficient privilege>"),
                                    _stmt(query="<insufficient privilege>")])
    out = tq.read_top_queries(_target(), "ledger")
    assert [r["queryHidden"] for r in out["rows"]] == [True, True]
    assert out["notes"] == [tq.sv.NOTE_PG_NO_STATS]


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------

class FakeTxn:
    def __enter__(self):
        return object()

    def __exit__(self, *a):
        return False


@pytest.fixture
def route(monkeypatch):
    st: dict = {"super": True, "audit": [], "calls": [], "error": None,
                "engine": "postgres"}
    real = tq.read_top_queries
    monkeypatch.setattr(web_admin.admins, "is_admin", lambda uid: True)
    monkeypatch.setattr(web_admin.admins, "is_super_admin", lambda uid: st["super"])
    monkeypatch.setattr(ra.admins, "is_super_admin", lambda uid: st["super"])
    monkeypatch.setattr(ra.targets, "by_alias",
                        lambda alias: type("T", (), {"id": 42})()
                        if alias == "prod-beta" else None)
    monkeypatch.setattr(ra.targets, "admin_row",
                        lambda tid: {"id": 42, "alias": "prod-beta"})
    monkeypatch.setattr(ra.targets, "get", lambda tid: _target(st["engine"]))

    def _read(target, database, order, limit):
        st["calls"].append((database, order, limit))
        if target.engine != "postgres":
            return real(target, database, order, limit)
        if st["error"] is not None:
            raise st["error"]
        return {"engine": "postgres", "database": database, "orderBy": order,
                "limit": limit, "installed": True, "rows": [{}, {}, {}],
                "notes": [], "statsReset": None}

    monkeypatch.setattr(ra.top_queries, "read_top_queries", _read)
    monkeypatch.setattr(ra.db, "transaction", lambda: FakeTxn())
    monkeypatch.setattr(ra.audit, "log_in",
                        lambda cur, rid, uid, name, action, details=None:
                        st["audit"].append((uid, action, details)))
    return st


def test_the_top_queries_route_is_a_get():
    methods = {m for r in ra.router.routes
               if getattr(r, "path", "") == "/api/admin/connections/{conn}/top-queries"
               for m in getattr(r, "methods", set())}
    assert "GET" in methods and "POST" not in methods


def test_a_super_admin_reads_top_queries_and_it_is_audited(route):
    out = ra.admin_connection_top_queries("prod-beta", None, "mean", 20, claims=SUPER)
    assert route["calls"] == [("ledger", "mean", 20)]
    assert len(out["rows"]) == 3
    assert route["audit"] == [(SUPER["sub"], "top_queries_viewed",
                               {"target_id": 42, "database": "ledger",
                                "order": "mean", "limit": 20,
                                "installed": True, "rows": 3})]


def test_a_non_super_admin_gets_403_and_nothing_is_read(route):
    route["super"] = False
    with pytest.raises(HTTPException) as e:
        ra.admin_connection_top_queries("prod-beta", None, "total", 50, claims=DBA)
    assert e.value.status_code == 403
    assert route["calls"] == [] and route["audit"] == []


def test_sql_server_gets_501(route):
    route["engine"] = "mssql"
    with pytest.raises(HTTPException) as e:
        ra.admin_connection_top_queries("prod-beta", None, "total", 50, claims=SUPER)
    assert e.value.status_code == 501
    assert e.value.detail["code"] == "not_supported"
    assert route["audit"] == []


def test_a_bad_order_is_400(route):
    route["error"] = ValueError("Unknown order.")
    with pytest.raises(HTTPException) as e:
        ra.admin_connection_top_queries("prod-beta", None, "x", 50, claims=SUPER)
    assert e.value.status_code == 400
    assert route["audit"] == []


def test_an_unreachable_target_is_502(route, masking_off):
    route["error"] = OSError("connection refused")
    with pytest.raises(HTTPException) as e:
        ra.admin_connection_top_queries("prod-beta", None, "total", 50, claims=SUPER)
    assert e.value.status_code == 502
    assert route["audit"] == []
