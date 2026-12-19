"""The "read-only engine" mark of the effective-access screen.

ClickHouse refuses writes, except from a super-admin (PR 546). The row of a
super-admin must not carry the mark there. Athena stays read-only for all.
"""
from queryhub.web.routes_admin import _read_only_for


def _never():
    raise AssertionError("the super-admin lookup must not run here")


def test_clickhouse_is_read_only_for_a_normal_user():
    assert _read_only_for("clickhouse", lambda: False) is True


def test_clickhouse_is_not_read_only_for_a_super_admin():
    assert _read_only_for("clickhouse", lambda: True) is False


def test_athena_stays_read_only_for_a_super_admin():
    assert _read_only_for("athena", lambda: True) is True


def test_postgres_skips_the_lookup():
    assert _read_only_for("postgres", _never) is False
