"""After a DDL request, the tree shows the change without a manual Refresh.

Every DDL-tier request re-reads its own database (tables, views, columns,
functions). A CREATE / DROP / RENAME DATABASE also re-reads the database list.
A ClickHouse DDL that names another database re-reads that database too.
"""
from types import SimpleNamespace

import pytest

from queryhub import schema_catalog as sc


@pytest.mark.parametrize("sql", [
    "CREATE DATABASE probe",
    "drop database if exists probe",
    "SELECT 1; CREATE DATABASE IF NOT EXISTS probe",
    "RENAME DATABASE a TO b",
    "ALTER DATABASE a RENAME TO b",
    "ALTER DATABASE [a] MODIFY NAME = b",
    "DETACH DATABASE probe",
])
def test_database_ddl_is_recognised(sql):
    assert sc.changes_databases(sql)


@pytest.mark.parametrize("sql", [
    None, "", "CREATE TABLE t (a int)", "DROP TABLE t", "CREATE VIEW v AS SELECT 1",
    "-- CREATE DATABASE x\nSELECT 1", "SELECT 'DROP DATABASE x'",
    "ALTER TABLE t ADD COLUMN c int", "CREATE FUNCTION f() RETURNS int AS 'select 1'",
])
def test_other_statements_are_not(sql):
    assert not sc.changes_databases(sql)


@pytest.fixture()
def calls(monkeypatch):
    state = {"live": ["pnl2", "fresh"], "held": ["pnl2", "old"], "snaps": [],
             "pruned": [], "target": SimpleNamespace(id=216, enabled=True,
                                                     replica_of=None,
                                                     engine="clickhouse")}
    monkeypatch.setattr(sc.cfg, "get_bool", lambda key, default: default)
    from queryhub import targets
    monkeypatch.setattr(targets, "get", lambda tid: state["target"])
    monkeypatch.setattr(sc, "_ro_password", lambda tid: "pw")
    monkeypatch.setattr(sc, "list_target_databases", lambda t, pw: state["live"])
    monkeypatch.setattr(sc, "list_snapshot_databases", lambda tid: state["held"])
    monkeypatch.setattr(sc, "prune_databases",
                        lambda t, gone: state["pruned"].append(gone))

    def snap(target, password, database):
        state["snaps"].append(database)
        return 0, 0
    monkeypatch.setattr(sc, "snapshot_database", snap)
    sc._refreshing.clear()
    yield state
    sc._refreshing.clear()


def inline(fn, name):
    fn()


def test_create_database_adds_it_and_prunes_the_gone(calls):
    sc.refresh_after_ddl(1, "ddl", 216, "pnl2", start=inline,
                         query="CREATE DATABASE fresh")
    assert calls["pruned"] == [["old"]]
    assert calls["snaps"] == ["fresh", "pnl2"]


def test_dropping_the_requests_own_database_skips_its_snapshot(calls):
    calls["live"] = ["fresh"]
    calls["held"] = ["fresh", "pnl2", "probe"]
    sc.refresh_after_ddl(1, "ddl", 216, "pnl2", start=inline,
                         query="DROP DATABASE pnl2")
    assert calls["pruned"] == [["pnl2", "probe"]]
    assert calls["snaps"] == []


def test_a_table_ddl_reads_only_its_own_database(calls):
    sc.refresh_after_ddl(1, "ddl", 216, "pnl2", start=inline,
                         query="CREATE TABLE t (a UInt8) ENGINE = Memory")
    assert calls["pruned"] == []
    assert calls["snaps"] == ["pnl2"]


def test_a_clickhouse_ddl_on_another_database_reads_that_one_too(calls):
    sc.refresh_after_ddl(1, "ddl", 216, "pnl2", start=inline,
                         query="CREATE TABLE fresh.t (a UInt8) ENGINE = Memory")
    assert calls["snaps"] == ["fresh", "pnl2"]


def test_another_engine_does_not_read_a_two_part_name_as_a_database(calls):
    calls["target"] = SimpleNamespace(id=7, enabled=True, replica_of=None,
                                      engine="postgres")
    sc.refresh_after_ddl(1, "ddl", 7, "shop", start=inline,
                         query="CREATE TABLE app.t (a int)")
    assert calls["snaps"] == ["shop"]
