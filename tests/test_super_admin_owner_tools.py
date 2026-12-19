"""A super-admin can move ownership, act as an owner role and drop a
replication slot. Everyone else is still refused."""
from queryhub import query_safety as qs


def _run(sql, unrestricted):
    return qs.analyze(sql, engine="postgres", unrestricted=unrestricted)


def test_reassign_owned_passes_for_a_super_admin_at_ddl():
    r = _run("REASSIGN OWNED BY app_x, \"Old Role\" TO app_owner", True)
    assert r.blockers == []
    assert r.main_tier == "ddl"


def test_reassign_owned_stays_refused_for_everyone_else():
    assert _run("REASSIGN OWNED BY app_x TO app_owner", False).blockers


def test_reassign_parse_form_does_not_hide_a_blocked_function():
    r = _run("REASSIGN OWNED BY a TO b; SELECT pg_read_file('x')", True)
    assert any("pg_read_file" in b for b in r.blockers)


def test_reassign_with_extra_text_is_not_rewritten():
    # Only role names match the parse form. Anything else is parsed as typed.
    r = _run("REASSIGN OWNED BY a TO b CASCADE", True)
    assert r.blockers


def test_slot_drop_asks_first_and_runs_at_ddl_for_a_super_admin():
    r = _run("SELECT pg_drop_replication_slot('slot_x')", True)
    assert r.blockers == []
    assert r.main_tier == "ddl"
    assert any("pg_drop_replication_slot" in c for c in r.confirmations)


def test_slot_drop_stays_refused_for_everyone_else():
    r = _run("SELECT pg_drop_replication_slot('slot_x')", False)
    assert any("pg_drop_replication_slot" in b for b in r.blockers)


def test_set_role_becomes_set_local_and_raises_the_tier():
    r = _run("SET ROLE app_owner; SELECT 1", True)
    assert r.blockers == []
    assert r.main_tier == "ddl"
    sets = [s for s in r.statements if s.kind == "set"]
    assert [s.rewritten for s in sets] == ["SET LOCAL ROLE app_owner"]


def test_set_role_accepts_only_a_role_name():
    assert _run("SET ROLE app_owner, other; SELECT 1", True).blockers


def test_set_role_stays_refused_for_everyone_else():
    assert _run("SET ROLE app_owner; SELECT 1", False).blockers
