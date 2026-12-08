"""A column exemption follows an alias and a view, the same way the masker does.

2026-12-08: an exemption for `agents.email` did nothing for a query that said
`a.email AS mail_adresi`. The masker follows the alias back to `email` and
masked the column. The exemption matched the result column NAME only, so it
never fired. Now the exemption reads the same sources as the masker: the static
resolver (aliases, casts, CTEs) and the database lineage (views).
"""
from queryhub import pii, pii_lineage
from queryhub.pii import _column_skips

AGENTS_SQL = ("SELECT a.id AS agent_id, a.name AS agent_name, a.email AS mail_adresi, "
              "r.name AS role_name FROM agents a "
              "LEFT JOIN agent_roles ar ON a.id = ar.agent_id "
              "LEFT JOIN roles r ON ar.role_id = r.id")
AGENTS_COLS = ["agent_id", "agent_name", "mail_adresi", "role_name"]


def _r(table, col, joins=False, schema=None, soft=False):
    return {"table_name": table, "column_name": col, "apply_in_joins": joins,
            "schema_name": schema, "keep_value_scan": soft}


def test_sources_let_an_aliased_column_match():
    rows = [_r("agents", "email", joins=True)]
    assert _column_skips(rows, {"agents", "roles"}, ["mail_adresi"],
                         sources=[{"email"}]) == {0}


def test_without_sources_the_alias_stays_masked():
    rows = [_r("agents", "email", joins=True)]
    assert _column_skips(rows, {"agents", "roles"}, ["mail_adresi"]) == set()


def test_every_source_must_be_exempt():
    rows = [_r("agents", "email", joins=True)]
    assert _column_skips(rows, {"agents"}, ["contact"],
                         sources=[{"email", "phone"}]) == set()
    rows.append(_r("agents", "phone", joins=True))
    assert _column_skips(rows, {"agents"}, ["contact"],
                         sources=[{"email", "phone"}]) == {0}


def test_sources_keep_the_table_rules():
    strict = [_r("agents", "email", joins=False)]
    # A join: provenance unknown for a strict row, so no exemption.
    assert _column_skips(strict, {"agents", "roles"}, ["mail_adresi"],
                         sources=[{"email"}]) == set()
    # The table is not in the query at all.
    joins = [_r("agents", "email", joins=True)]
    assert _column_skips(joins, {"users"}, ["mail_adresi"],
                         sources=[{"email"}]) == set()
    # Unparseable SQL: a table-scoped row fails closed.
    assert _column_skips(joins, None, ["mail_adresi"], sources=[{"email"}]) == set()


def test_an_empty_source_set_does_not_exempt():
    rows = [_r(None, "email")]
    assert _column_skips(rows, {"agents"}, ["total"], sources=[set()]) == set()


def test_exemption_decision_follows_the_alias_in_the_sql():
    rows = [_r("agents", "email", joins=True)]
    skip_all, skip = pii.exemption_decision(1, "db", AGENTS_SQL, AGENTS_COLS,
                                            rows=rows)
    assert (skip_all, skip) == (False, {2})


def test_exemption_decision_does_not_lift_an_unrelated_alias():
    rows = [_r("agents", "email", joins=True)]
    _, skip = pii.exemption_decision(1, "db", AGENTS_SQL, AGENTS_COLS, rows=rows)
    assert 1 not in skip and 3 not in skip


def test_exemption_decision_follows_a_view_through_lineage():
    # The view renames the column; only the database lineage knows the source.
    sql = "SELECT disp FROM v_agents"
    rows = [_r(None, "email")]
    assert pii.exemption_decision(1, "db", sql, ["disp"], rows=rows) == (False, set())
    lineage = [pii_lineage._lineage_names("customers.email")]
    assert pii.exemption_decision(1, "db", sql, ["disp"], rows=rows,
                                  lineage=lineage) == (False, {0})


def test_lineage_qualifiers_and_functions_are_not_column_names():
    names = pii_lineage._lineage_names("concat(a.email, ' ', b.phone)")
    assert {"a", "b", "email", "phone"} <= names        # masking reads all of them
    assert names.columns == {"email", "phone"}           # the exemption reads these
    assert pii_lineage._lineage_names("upper((c.email)::text)").columns == {"email"}


def test_the_live_shape_of_an_aliased_column_through_lineage():
    # EXPLAIN gives `a.email` for `a.email AS mail_adresi`.
    rows = [_r("agents", "email", joins=True)]
    lineage = [pii_lineage._lineage_names(e) for e in
               ("a.id", "a.name", "a.email", "r.name")]
    assert pii.exemption_decision(1, "db", AGENTS_SQL, AGENTS_COLS, rows=rows,
                                  lineage=lineage) == (False, {2})


def test_a_soft_row_follows_the_alias_too():
    rows = [_r("agents", "email", joins=True, soft=True)]
    assert pii.exemption_namescan(1, "db", AGENTS_SQL, AGENTS_COLS, rows=rows) == {2}
    assert pii.exemption_decision(1, "db", AGENTS_SQL, AGENTS_COLS, rows=rows) == (False, set())
