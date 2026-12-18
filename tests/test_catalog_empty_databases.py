"""A database with no table shows in the tree (migration 233).

The catalog listed a target's databases from schema_tables alone, so an empty
database never showed, not even after a Refresh. A snapshot now writes one
schema_databases row per database, and the readers take the union.
"""
from contextlib import contextmanager
from types import SimpleNamespace

from queryhub import auto_approve, clickhouse_exec, db_scope
from queryhub import schema_catalog as sc


class _Cur:
    def __init__(self):
        self.sql = []
        self.rowcount = 0

    def execute(self, sql, args=None):
        self.sql.append((" ".join(sql.split()), args))

    def fetchall(self):
        return []

    def fetchone(self):
        return None


def test_a_snapshot_of_an_empty_database_records_the_database(monkeypatch):
    cur = _Cur()

    @contextmanager
    def tx():
        yield cur

    monkeypatch.setattr(sc.db, "transaction", tx)
    monkeypatch.setattr(clickhouse_exec, "catalog_snapshot", lambda *a, **k: ([], []))
    monkeypatch.setattr(sc, "_routines", lambda *a: [])
    monkeypatch.setattr(sc, "_object_scans", lambda *a: {})
    target = SimpleNamespace(id=216, engine="clickhouse", host="h", port=9440,
                             username="u")
    assert sc.snapshot_database(target, "p", "probe") == (0, 0)
    inserts = [(s, a) for s, a in cur.sql if s.startswith("INSERT INTO schema_databases")]
    assert inserts and inserts[0][1] == (216, "probe")


def test_the_database_list_reads_both_tables(monkeypatch):
    seen = []

    def fetch_all(sql, args=None):
        seen.append(" ".join(sql.split()))
        return [{"database_name": "empty_db"}, {"database_name": "ledger"}]

    monkeypatch.setattr(db_scope.db, "fetch_all", fetch_all)
    assert db_scope.catalog_databases(1) == ["empty_db", "ledger"]
    assert "schema_databases" in seen[0] and "schema_tables" in seen[0]


def test_the_database_map_reads_both_tables(monkeypatch):
    seen = []

    def fetch_all(sql, args=None):
        seen.append(" ".join(sql.split()))
        return [{"t": 1, "d": "empty_db"}]

    monkeypatch.setattr(db_scope.db, "fetch_all", fetch_all)
    assert db_scope.catalog_databases_map([1]) == {1: ["empty_db"]}
    assert "schema_databases" in seen[0]


def test_a_scope_check_knows_an_empty_database(monkeypatch):
    seen = []

    def fetch_one(sql, args=None):
        seen.append(" ".join(sql.split()))
        return {"hit": 1, "total": 2}

    monkeypatch.setattr(auto_approve.db, "fetch_one", fetch_one)
    auto_approve.validate_scope(7, "empty_db")
    assert "schema_databases" in seen[0]


def test_a_pruned_database_loses_its_database_row(monkeypatch):
    cur = _Cur()

    @contextmanager
    def tx():
        yield cur

    monkeypatch.setattr(sc.db, "transaction", tx)
    monkeypatch.setattr(sc.audit, "log_in", lambda *a, **k: None)
    sc.prune_databases(SimpleNamespace(id=216, alias="ch"), ["probe"])
    assert any(s.startswith("DELETE FROM schema_databases") for s, _ in cur.sql)


def test_clickhouse_is_prunable():
    assert "clickhouse" in sc.PRUNABLE_ENGINES
    assert "athena" not in sc.PRUNABLE_ENGINES
