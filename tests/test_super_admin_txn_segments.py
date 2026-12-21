"""A super-admin's PostgreSQL script with BEGIN, COMMIT or ROLLBACK in the
middle (operator, 2026-12-20). It runs in autocommit, and each block commits
or rolls back as the script says."""
import pytest

from queryhub import executor, query_safety


def _super(sql: str) -> query_safety.SafetyReport:
    return query_safety.analyze(sql, engine="postgres", unrestricted=True)


@pytest.mark.parametrize("sql,segments,mains", [
    ("BEGIN; UPDATE t SET a = 1 WHERE id = 1; COMMIT; "
     "BEGIN; UPDATE t SET a = 2 WHERE id = 2; ROLLBACK;",
     [(0, "BEGIN"), (1, "COMMIT"), (1, "BEGIN"), (2, "ROLLBACK")], 2),
    ("BEGIN; UPDATE t SET a = 1 WHERE id = 1; COMMIT; UPDATE t SET a = 2 WHERE id = 1;",
     [(0, "BEGIN"), (1, "COMMIT")], 2),
    ("UPDATE t SET a = 1 WHERE id = 1; START TRANSACTION; "
     "LOCK TABLE t IN SHARE MODE; SELECT count(*) FROM t; END;",
     [(1, "START TRANSACTION"), (3, "END")], 3),
    ("VACUUM t; BEGIN; DELETE FROM t WHERE id = 3; COMMIT;",
     [(1, "BEGIN"), (2, "COMMIT")], 2),
])
def test_blocks_are_kept_in_their_place(sql, segments, mains):
    rep = _super(sql)
    assert not rep.blocked, rep.blockers
    assert rep.txn_segments == segments
    assert rep.txn_wrapper == ""
    assert len([s for s in rep.statements if s.kind != "set"]) == mains
    assert any("COMMIT or ROLLBACK in the middle" in c for c in rep.confirmations)


def test_one_wrapper_keeps_the_old_path():
    rep = _super("BEGIN; UPDATE t SET a = 1 WHERE id = 1; COMMIT;")
    assert rep.txn_wrapper == "commit" and rep.txn_segments == []


@pytest.mark.parametrize("sql,needle", [
    ("BEGIN; UPDATE t SET a = 1 WHERE id = 1; BEGIN; COMMIT; COMMIT;", "inside an open"),
    ("UPDATE t SET a = 1 WHERE id = 1; BEGIN; UPDATE t SET a = 2 WHERE id = 2;",
     "open transaction"),
    ("BEGIN; UPDATE t SET a = 1 WHERE id = 1; COMMIT; BEGIN; VACUUM t; COMMIT;",
     "Move it out of the block"),
    ("BEGIN; UPDATE t SET a = 1 WHERE id = 1; COMMIT; LOCK TABLE t;", "between BEGIN"),
    ("BEGIN; UPDATE t SET a = 1 WHERE id = 1; COMMIT; SET work_mem = '64MB'; "
     "SELECT 1;", "SET statements must come BEFORE"),
])
def test_refusals(sql, needle):
    rep = _super(sql)
    assert rep.blocked
    assert any(needle in b for b in rep.blockers), rep.blockers


def test_begin_with_options_is_refused():
    # sqlparse reads `BEGIN <options>` as the start of a block. The request is
    # refused, never run in a shape nobody checked.
    assert _super("SELECT 1; BEGIN ISOLATION LEVEL SERIALIZABLE; SELECT 2; COMMIT;").blocked


def test_everyone_else_is_still_refused():
    rep = query_safety.analyze(
        "BEGIN; UPDATE t SET a = 1 WHERE id = 1; COMMIT; SELECT 1;",
        engine="postgres", unrestricted=False)
    assert rep.blocked and rep.txn_segments == []


def test_the_run_mode():
    assert executor._txn_mode([object(), object()], [], True, segmented=True) == "segments"


class _Cur:
    def __init__(self):
        self.sent = []

    def execute(self, sql):
        self.sent.append(sql)


def test_segments_count_what_committed():
    # BEGIN; s1; COMMIT; BEGIN; s2; ROLLBACK; s3
    seg = executor._Segments([(0, "BEGIN"), (1, "COMMIT"), (1, "BEGIN"),
                              (2, "ROLLBACK")], 3)
    cur = _Cur()
    seg.run_until(cur, 0, "/*t*/ ")
    assert seg.in_block
    seg.ran_one()
    seg.run_until(cur, 1, "/*t*/ ")
    assert seg.committed == 1 and seg.in_block
    seg.ran_one()
    seg.run_until(cur, 2, "/*t*/ ")
    assert seg.committed == 1 and not seg.in_block
    seg.ran_one()
    seg.run_until(cur, 3, "/*t*/ ")
    assert seg.committed == 2
    assert cur.sent == ["/*t*/ BEGIN", "/*t*/ COMMIT", "/*t*/ BEGIN", "/*t*/ ROLLBACK"]


def test_the_failure_note_names_the_lost_block():
    note = executor._script_note({"_script_progress": (1, 3), "_script_failed_at": 3,
                                  "_script_in_block": True})
    assert note.startswith("1 of 3 statements stay committed. Statement 3 failed.")
    assert "rolled back" in note
