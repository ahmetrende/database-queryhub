"""A ClickHouse two-part name must not read a database nobody checked."""
from queryhub.ast_safety import foreign_databases


def test_other_database_is_found():
    assert foreign_databases("SELECT * FROM audit.events", "shop",
                             engine="clickhouse") == {"audit"}


def test_own_database_prefix_is_fine():
    assert foreign_databases("SELECT * FROM shop.orders", "shop",
                             engine="clickhouse") == set()


def test_bare_table_is_fine():
    assert foreign_databases("SELECT count() FROM orders", "shop",
                             engine="clickhouse") == set()


def test_metadata_databases_are_fine():
    sql = ("SELECT name FROM system.tables WHERE database = 'x' UNION ALL "
           "SELECT table_name FROM information_schema.tables")
    assert foreign_databases(sql, "shop", engine="clickhouse") == set()


def test_join_and_subquery_are_searched():
    sql = ("SELECT o.id FROM orders o JOIN ticker.prices p ON p.id = o.id "
           "WHERE o.id IN (SELECT id FROM klines.candles)")
    assert foreign_databases(sql, "shop",
                             engine="clickhouse") == {"ticker", "klines"}


def test_case_of_own_database_is_ignored():
    assert foreign_databases("SELECT 1 FROM Shop.t", "shop",
                             engine="clickhouse") == set()


def test_postgres_two_part_name_is_a_schema():
    assert foreign_databases("SELECT * FROM public.users", "app",
                             engine="postgres") == set()


def test_unparsable_query_returns_nothing():
    assert foreign_databases("SELECT FROM WHERE ((", "shop",
                             engine="clickhouse") == set()
