"""A masked column that a statement stores under another name (masked_copy.py)."""
import pytest

from queryhub import masked_copy, pii

KEEPS = [
    "CREATE TABLE b AS SELECT * FROM users",
    "CREATE TABLE b AS SELECT id, full_name FROM users",
    "CREATE TABLE b AS SELECT u.id AS x, u.full_name FROM users u WHERE u.full_name LIKE 'A%'",
    "CREATE TABLE b AS SELECT count(*) AS n FROM users",
    "CREATE TABLE b (id int, full_name text)",
    "CREATE VIEW v AS SELECT id, full_name FROM users",
    "SELECT id, full_name INTO b FROM users",
    "INSERT INTO b (id, full_name) SELECT id, full_name FROM users",
    "INSERT INTO b (id, note) VALUES (1, 'text')",
    "INSERT INTO b (id, note) VALUES (1, 'x') ON CONFLICT (id) DO UPDATE SET note = EXCLUDED.note",
    "UPDATE users SET full_name = lower(full_name) WHERE id = 1",
    "UPDATE users SET status = 'x' WHERE full_name = 'A'",
    "MERGE INTO b USING users u ON b.id = u.id WHEN MATCHED THEN UPDATE SET full_name = u.full_name",
    "ALTER TABLE users ADD COLUMN full_name text",
    "ALTER TABLE users ALTER COLUMN full_name TYPE varchar(200) USING full_name::varchar",
    "ALTER TABLE users RENAME TO people",
    "ALTER TABLE users RENAME COLUMN state TO status",
    "CREATE INDEX i ON users (lower(full_name))",
    "SELECT full_name AS n FROM users",
    "DELETE FROM users WHERE full_name = 'A'",
]
HIDES = [
    "CREATE TABLE b AS SELECT full_name AS n FROM users",
    "CREATE TABLE b AS SELECT n FROM (SELECT full_name AS n FROM users) q",
    "CREATE TABLE b AS SELECT n FROM (SELECT full_name FROM users) q(n)",
    "CREATE TABLE b AS WITH q(n) AS (SELECT full_name FROM users) SELECT n FROM q",
    "CREATE TABLE b AS SELECT x.b FROM users AS x(a, b, c)",
    "CREATE TABLE b AS SELECT status AS a FROM t UNION ALL SELECT full_name FROM users",
    "CREATE TABLE b AS SELECT status FROM t UNION ALL SELECT * FROM users",
    "CREATE TABLE b AS SELECT u AS n FROM users u",
    "CREATE TABLE b AS SELECT to_jsonb(u) AS n FROM users u",
    "CREATE TABLE b AS SELECT to_jsonb(u.*) AS n FROM users u",
    "CREATE TABLE b AS SELECT (u).full_name AS n FROM users u",
    'CREATE TABLE b AS SELECT "full_name" AS n FROM users',
    "CREATE TABLE b AS SELECT upper(full_name) FROM users",
    "CREATE TABLE b AS SELECT (SELECT full_name FROM users LIMIT 1) AS n",
    "CREATE TABLE b (n) AS SELECT full_name FROM users",
    "CREATE TABLE b (full_name text, n text GENERATED ALWAYS AS (full_name) STORED)",
    "CREATE VIEW v AS SELECT full_name AS n FROM users",
    "CREATE VIEW v (n) AS SELECT full_name FROM users",
    "CREATE MATERIALIZED VIEW v AS SELECT string_agg(full_name, ',') AS n FROM users",
    "SELECT full_name AS n INTO b FROM users",
    "INSERT INTO b (note) SELECT full_name FROM users",
    "INSERT INTO b SELECT full_name FROM users",
    "INSERT INTO b TABLE users",
    "INSERT INTO b (note) VALUES ((SELECT full_name FROM users LIMIT 1))",
    "INSERT INTO b (note) SELECT 'a' UNION SELECT full_name FROM users",
    "INSERT INTO b (id, note) VALUES (1, 'x') ON CONFLICT (id) DO UPDATE SET note = EXCLUDED.full_name",
    "UPDATE users SET note = full_name",
    "UPDATE b SET note = u.full_name FROM users u WHERE u.id = b.id",
    "UPDATE b SET (note, x) = (SELECT full_name, 1 FROM users LIMIT 1)",
    "MERGE INTO b USING users u ON b.id = u.id WHEN MATCHED THEN UPDATE SET note = u.full_name",
    "MERGE INTO b USING users u ON b.id = u.id WHEN NOT MATCHED THEN INSERT (note) VALUES (u.full_name)",
    "ALTER TABLE users RENAME COLUMN full_name TO n",
    "ALTER TABLE users RENAME full_name TO n",
    "ALTER TABLE users ADD COLUMN n text GENERATED ALWAYS AS (full_name) STORED",
    "ALTER TABLE users ALTER COLUMN note TYPE text USING full_name",
]


@pytest.fixture(autouse=True)
def rules(monkeypatch):
    monkeypatch.setattr(pii, "is_enabled", lambda: True)
    monkeypatch.setattr(pii, "column_pii_map", lambda names, *a, **k: {
        i: "name" for i, n in enumerate(names) if n.lower() == "full_name"})


def _copies(sql, views=frozenset()):
    return masked_copy.copies_masked(sql, sql.split()[0], views)


@pytest.mark.parametrize("sql", KEEPS)
def test_a_copy_that_keeps_the_name_passes(sql):
    assert _copies(sql) is False


@pytest.mark.parametrize("sql", HIDES)
def test_a_copy_that_hides_the_name_is_found(sql):
    assert _copies(sql) is True


def test_a_copy_out_of_a_view_counts():
    """The view can have renamed the column, and its text is not here."""
    views = frozenset({"v"})
    assert _copies("CREATE TABLE b AS SELECT n FROM v", views) is True
    assert _copies("INSERT INTO b (n) SELECT n FROM app.V", views) is True
    assert _copies("SELECT n FROM v", views) is False
    assert _copies("CREATE OR REPLACE VIEW v AS SELECT id FROM users", views) is False
    assert _copies("UPDATE t SET a = 1 WHERE id = 2", views) is False


def test_the_table_form_of_a_copy_never_hides_a_name():
    """`AS TABLE users` is `AS SELECT * FROM users`: each name stays, so the mask
    stays. A newer sqlglot reads it so, and an older one does not read it and
    counts it. A view can hide a name, so both count it there."""
    assert _copies("CREATE TABLE b AS TABLE v", frozenset({"v"})) is True
    assert _copies("CREATE TABLE b (n) AS TABLE users") is True


def test_what_cannot_be_read_counts():
    assert _copies("UPDATE t SET (((") is True


def test_with_masking_off_there_is_nothing_to_hide(monkeypatch):
    monkeypatch.setattr(pii, "is_enabled", lambda: False)
    assert _copies(HIDES[0]) is False
