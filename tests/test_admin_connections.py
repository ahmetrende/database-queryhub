"""Connection CRUD in the web admin — the registry is now editable from a
browser, so the two properties that used to be guaranteed by "only an operator
with psql can do this" have to be guaranteed by code.

The first is AUTHORIZATION. Registering a target is how a database enters
QueryHub's blast radius, and rotating its credential is how someone takes it
over; both are super-admin work. A scoped "dba" admin can approve queries all
day and must still be refused here — and that is a different check from the
"not an admin at all" case the router-wide test in test_admin_routes_gated.py
already covers.

The second is that a DELETE never rewrites history. `requests` holds the record
of what ran where, and the grant tables hold live access; a target with either
is disabled instead of deleted, because the alternative is a delete that
silently cascades six people's access away or leaves an audit trail pointing at
a row that no longer exists.

Routes are called directly with fake claims — no TestClient, no DB.
"""
import inspect

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

from queryhub import crypto, targets
from queryhub.web import admin as web_admin
from queryhub.web import routes_admin as ra

SUPER = {"sub": "U000EXAMPLE", "name": "Super Admin"}
DBA = {"sub": "U000SCOPED1", "name": "Scoped Dba"}


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

class FakeCursor:
    """Records every statement and hands back a fixed RETURNING row."""

    def __init__(self, returning=None):
        self.calls = []
        self._returning = returning or {"id": 77}
        self.rowcount = 1

    def execute(self, sql, params=None):
        self.calls.append((" ".join(sql.split()), params))

    def fetchone(self):
        return self._returning

    def statements(self, needle):
        return [c for c in self.calls if needle in c[0]]


class FakeTxn:
    def __init__(self, cur):
        self.cur = cur

    def __enter__(self):
        return self.cur

    def __exit__(self, *a):
        return False


def _row(**over):
    """An admin_row() shaped dict — what every route reads a target through."""
    row = {
        "id": 42, "alias": "prod-beta", "host": "db.example.internal",
        "port": 5432, "default_database": "ledger", "enabled": True,
        "notes": None, "engine": "postgres", "secrets_provider": "local",
        "credentials": {
            "ro": {"username": "queryhub_ro", "configured": True,
                   "placeholder": False},
            "rw": {"username": None, "configured": False, "placeholder": False},
            "ddl": {"username": None, "configured": False, "placeholder": False},
        },
    }
    row.update(over)
    return row


NO_REFS = {"requests": 0, "csv_imports": 0, "user_grants": 0, "team_grants": 0,
           "auto_grants": 0, "access_requests": 0, "schema_tables": 0}


@pytest.fixture
def wire(monkeypatch):
    """Super-admin session, one registered target, no references, and a cursor
    standing in for the transaction. Tests reach into `state` to vary it."""
    state = {"row": _row(), "refs": dict(NO_REFS), "cur": FakeCursor(),
             "audit": [], "super": True,
             # Which team owns each target (migration 115). The listing joins
             # `target_team` now, so a fixture that patched only
             # `list_admin_rows` would reach for a real database — which the
             # suite forbids, correctly.
             "owners": []}

    monkeypatch.setattr(web_admin.admins, "is_admin", lambda uid: True)
    monkeypatch.setattr(web_admin.admins, "is_super_admin",
                        lambda uid: state["super"])
    monkeypatch.setattr(ra.targets, "by_alias",
                        lambda alias: (type("T", (), {"id": state["row"]["id"]})()
                                       if alias == state["row"]["alias"] else None))
    monkeypatch.setattr(ra.targets, "admin_row", lambda tid: state["row"])
    # Every registered name, as the alias rule reads it: the fixture's own row
    # plus whatever a test adds under "others".
    state["others"] = []
    monkeypatch.setattr(ra.targets, "alias_holders", lambda cur=None: {
        r["alias"].lower(): {"id": r["id"], "alias": r["alias"],
                             "engine": r["engine"], "enabled": r["enabled"]}
        for r in [state["row"], *state["others"]]})
    monkeypatch.setattr(ra.targets, "list_admin_rows", lambda: [state["row"]])
    monkeypatch.setattr(ra.targets, "reference_counts", lambda tid: state["refs"])
    monkeypatch.setattr(ra.db, "transaction", lambda: FakeTxn(state["cur"]))
    # The database owners (migration 229) are a read of their own. This
    # fixture has none, so that read answers no rows.
    monkeypatch.setattr(ra.db, "fetch_all",
                        lambda sql, params=None: [] if "target_database_team" in sql
                        else state["owners"])
    monkeypatch.setattr(ra.audit, "log_in",
                        lambda cur, rid, uid, name, action, details=None:
                        state["audit"].append((action, details)))
    from queryhub.web import routes_data
    monkeypatch.setattr(routes_data, "_catalog_databases", lambda tid: ["ledger"])
    # The listing reads the catalog for the whole fleet in one query now, so the
    # batched form needs standing in for too — `ra.db.fetch_all` above answers
    # every statement with the owners rows, and this one would read `d` off them.
    monkeypatch.setattr(routes_data, "_catalog_databases_map",
                        lambda tids: {tid: ["ledger"] for tid in tids})
    monkeypatch.setattr(routes_data, "_catalog_database_stats", lambda tids: {})
    return state


# ---------------------------------------------------------------------------
# Authorization — super-admin only, on every mutation
# ---------------------------------------------------------------------------

def _mutations():
    """(name, callable) for every route that changes or probes the registry."""
    return [
        ("create", lambda: ra.admin_create_connection(
            ra.ConnectionIn(alias="alpha-svc", host="db.example.internal",
                            defaultDatabase="ledger"), claims=DBA)),
        ("update", lambda: ra.admin_update_connection(
            "prod-beta", ra.ConnectionPatch(enabled=False), claims=DBA)),
        ("delete", lambda: ra.admin_delete_connection("prod-beta", claims=DBA)),
        ("test-new", lambda: ra.admin_test_new_connection(
            ra.ConnectionTestIn(host="db.example.internal",
                                defaultDatabase="ledger",
                                username="reader", password="s3cret"),
            claims=DBA)),
        # `list` and `test-stored` take the DBA level since PLA-1592 U14, and
        # tests/test_dba_level.py refuses a scoped admin on both.
    ]


@pytest.mark.parametrize("name,call", _mutations(), ids=[n for n, _ in _mutations()])
def test_a_scoped_admin_cannot_touch_the_registry(wire, name, call):
    """An admin who is not a super-admin is refused. This is the case the
    router-wide gate test cannot see: it drives a plain non-admin, so a route
    that asked for need="review" instead of need="access" would pass there and
    hand a query approver the ability to re-point a production target."""
    wire["super"] = False
    with pytest.raises(HTTPException) as e:
        call()
    assert e.value.status_code == 403
    assert e.value.detail["code"] == "forbidden"
    assert "super-admin" in e.value.detail["message"]


def test_the_authorization_check_is_not_vacuous(wire, monkeypatch):
    """A super-admin gets through — otherwise every assertion above would hold
    for a route that is simply broken."""
    monkeypatch.setattr(ra.targets, "get_credentials",
                        lambda tid, mode: ("reader", "s3cret"))
    monkeypatch.setattr(ra, "_probe", lambda *a, **k: {"ok": True})
    assert ra.admin_connections(claims=SUPER)["connections"][0]["id"] == "prod-beta"
    assert ra.admin_test_connection("prod-beta", claims=SUPER)["ok"] is True


def test_an_unknown_connection_is_a_404_not_a_crash(wire):
    for call in (lambda: ra.admin_update_connection(
                     "nope", ra.ConnectionPatch(notes="x"), claims=SUPER),
                 lambda: ra.admin_delete_connection("nope", claims=SUPER),
                 lambda: ra.admin_test_connection("nope", claims=SUPER)):
        with pytest.raises(HTTPException) as e:
            call()
        assert e.value.status_code == 404


# ---------------------------------------------------------------------------
# DELETE — never rewrite history, never silently drop access
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("ref,count", [
    ("requests", 3),          # query history
    ("csv_imports", 1),       # import history
    ("user_grants", 1),       # live per-user access
    ("team_grants", 2),       # live team access
    ("auto_grants", 1),       # live auto-approve window
])
def test_delete_is_refused_and_the_target_is_disabled_instead(
        wire, monkeypatch, ref, count):
    deleted = []
    monkeypatch.setattr(ra.targets, "delete_in",
                        lambda cur, tid: deleted.append(tid))
    updates = []
    monkeypatch.setattr(ra.targets, "update_in",
                        lambda cur, tid, changes: updates.append(changes) or [])
    wire["refs"][ref] = count

    out = ra.admin_delete_connection("prod-beta", claims=SUPER)

    assert out["deleted"] is False and out["disabled"] is True
    assert deleted == [], "a referenced target must not be deleted"
    assert updates == [{"enabled": False}], "...but it must be disabled"
    # The operator has to be told which reference blocked them, or "it was
    # disabled instead" is an unexplained refusal.
    assert ref.replace("_", " ") in out["reason"]
    assert str(count) in out["reason"]
    action, details = wire["audit"][-1]
    assert action == "connection_updated"
    assert details["references"] == {ref: count}


def test_delete_removes_a_connection_nothing_points_at(wire, monkeypatch):
    deleted = []
    monkeypatch.setattr(ra.targets, "delete_in",
                        lambda cur, tid: deleted.append(tid))
    out = ra.admin_delete_connection("prod-beta", claims=SUPER)
    assert out["deleted"] is True and out["disabled"] is False
    assert deleted == [42]
    assert wire["audit"][-1][0] == "connection_deleted"


def test_a_catalog_snapshot_and_old_access_requests_do_not_block_a_delete(
        wire, monkeypatch):
    """schema_tables is a cache of the target's own catalog and access_requests
    null out by design, so neither is history worth keeping the row for. Only
    the five blocking kinds above should refuse."""
    deleted = []
    monkeypatch.setattr(ra.targets, "delete_in",
                        lambda cur, tid: deleted.append(tid))
    wire["refs"].update({"schema_tables": 900, "access_requests": 4})
    assert ra.admin_delete_connection("prod-beta", claims=SUPER)["deleted"] is True
    assert deleted == [42]


def test_delete_drops_the_catalog_before_the_target(wire):
    """schema_tables and schema_functions hold restricting foreign keys, so the
    real delete_in has to clear both first or the statement errors on any target
    that was ever snapshotted -- the routine catalog was missed when it arrived."""
    cur = FakeCursor()
    targets.delete_in(cur, 42)
    order = [sql for sql, _ in cur.calls]
    assert "DELETE FROM schema_tables" in order[0]
    assert "DELETE FROM schema_functions" in order[1]
    assert "DELETE FROM target_servers" in order[2]


# ---------------------------------------------------------------------------
# CREATE — disabled, and never a plaintext password
# ---------------------------------------------------------------------------

@pytest.fixture
def keyring(tmp_path, monkeypatch):
    """A real Fernet key, so the encryption assertions test encryption rather
    than a stubbed-out stand-in for it."""
    path = tmp_path / "master.key"
    path.write_bytes(Fernet.generate_key() + b"\n")
    path.chmod(0o600)
    monkeypatch.setenv("MASTER_KEY_PATH", str(path))
    crypto.reset_cache()
    yield
    crypto.reset_cache()


def test_create_in_has_no_way_to_ask_for_an_enabled_target():
    """Structural, not behavioural: the policy is that a new target starts
    disabled, and the strongest form of that is a function with no parameter
    for the other answer. A future caller cannot pass enabled=True by mistake
    because there is nothing to pass."""
    assert "enabled" not in inspect.signature(targets.create_in).parameters


def test_create_writes_enabled_false(keyring):
    cur = FakeCursor()
    targets.create_in(cur, alias="alpha-svc", host="db.example.internal",
                      port=5432, default_database="ledger")
    sql, params = cur.calls[0]
    assert "INSERT INTO target_servers" in sql
    assert "enabled" in sql and "FALSE" in sql
    assert True not in params


def test_every_password_is_encrypted_on_the_way_in(keyring):
    cur = FakeCursor()
    targets.create_in(
        cur, alias="alpha-svc", host="db.example.internal", port=5432,
        default_database="ledger",
        credentials={"ro": ("reader", "ro-plaintext"),
                     "rw": ("writer", "rw-plaintext"),
                     "ddl": ("owner", "ddl-plaintext")})
    _, params = cur.calls[0]
    for secret in ("ro-plaintext", "rw-plaintext", "ddl-plaintext"):
        assert secret not in params, f"{secret} reached the INSERT in the clear"
        assert any(isinstance(p, str) and _decrypts_to(p, secret) for p in params), \
            f"{secret} was not stored as ciphertext at all"


def _decrypts_to(candidate: str, plaintext: str) -> bool:
    try:
        return crypto.decrypt(candidate) == plaintext
    except Exception:
        return False


def test_a_target_created_without_credentials_gets_the_sentinel(keyring):
    """The RO columns are NOT NULL, so "no credentials yet" needs a
    representation — and it has to be the one the executor and the schema
    snapshot already recognise, not a second spelling of the same idea."""
    cur = FakeCursor()
    targets.create_in(cur, alias="alpha-svc", host="db.example.internal",
                      port=5432, default_database="ledger")
    _, params = cur.calls[0]
    assert targets.DEFAULT_RO_USERNAME in params
    assert any(isinstance(p, str) and _decrypts_to(p, targets.SENTINEL_PASSWORD)
               for p in params)


def test_the_create_response_carries_no_password(wire):
    out = ra.admin_create_connection(
        ra.ConnectionIn(alias="alpha-svc", host="db.example.internal",
                        defaultDatabase="ledger",
                        credentials={"ro": {"username": "reader",
                                            "password": "s3cret"}}),
        claims=SUPER)
    assert "s3cret" not in repr(out)
    assert set(out["credentials"]["ro"]) == {"username", "configured",
                                             "placeholder"}


def test_the_audit_row_for_a_create_names_tiers_not_credentials(wire):
    ra.admin_create_connection(
        ra.ConnectionIn(alias="alpha-svc", host="db.example.internal",
                        defaultDatabase="ledger",
                        credentials={"ro": {"username": "reader",
                                            "password": "s3cret"}}),
        claims=SUPER)
    action, details = wire["audit"][-1]
    assert action == "connection_created"
    assert details["credentials"] == ["ro"]
    assert details["enabled"] is False
    assert "s3cret" not in repr(details) and "reader" not in repr(details)


def test_the_port_defaults_to_the_engine_default(wire, monkeypatch):
    seen = {}
    monkeypatch.setattr(ra.targets, "create_in",
                        lambda cur, **kw: seen.update(kw) or 77)
    ra.admin_create_connection(
        ra.ConnectionIn(alias="alpha-svc", host="db.example.internal",
                        defaultDatabase="ledger", engine="mssql"), claims=SUPER)
    assert seen["port"] == 1433


def test_a_duplicate_alias_is_a_conflict(wire):
    with pytest.raises(HTTPException) as e:
        ra.admin_create_connection(
            ra.ConnectionIn(alias="prod-beta", host="db.example.internal",
                            defaultDatabase="ledger"), claims=SUPER)
    assert e.value.status_code == 409


def test_a_disabled_connections_name_goes_to_the_new_one(wire):
    """The name is free when only a disabled connection holds it: that one
    takes its engine's suffix, in the same transaction, and says so in the log."""
    wire["row"] = _row(enabled=False)
    out = ra.admin_create_connection(
        ra.ConnectionIn(alias="prod-beta", host="ch.example.internal",
                        defaultDatabase="ledger", engine="clickhouse"), claims=SUPER)
    moved = wire["cur"].statements("UPDATE target_servers SET alias")
    assert moved and moved[0][1] == ("prod-beta-pg", 42, "prod-beta")
    first_insert = next(i for i, c in enumerate(wire["cur"].calls)
                        if c[0].startswith("INSERT INTO target_servers"))
    assert wire["cur"].calls.index(moved[0]) < first_insert
    assert ("connection_renamed", {"target_id": 42, "from": "prod-beta", "to": "prod-beta-pg",
            "why": "disabled, and its name went to the connection now called 'prod-beta'"}) in wire["audit"]
    assert out["displaced"] == {"from": "prod-beta", "to": "prod-beta-pg"}


def test_a_rename_onto_a_disabled_connections_name_moves_it_aside(wire):
    wire["others"] = [_row(id=18, alias="prod-gamma", enabled=False, engine="mssql")]
    ra.admin_update_connection("prod-beta", ra.ConnectionPatch(alias="prod-gamma"),
                               claims=SUPER)
    moved = wire["cur"].statements("UPDATE target_servers SET alias = %s WHERE id = %s AND alias")
    assert moved and moved[0][1] == ("prod-gamma-mssql", 18, "prod-gamma")
    action, details = wire["audit"][-1]
    assert action == "connection_updated" and details["renamed_to"] == "prod-gamma"
    assert details["displaced"] == {"from": "prod-gamma", "to": "prod-gamma-mssql"}


def test_a_rename_onto_an_enabled_connections_name_is_refused(wire):
    wire["others"] = [_row(id=18, alias="prod-gamma", enabled=True)]
    with pytest.raises(HTTPException) as e:
        ra.admin_update_connection("prod-beta", ra.ConnectionPatch(alias="prod-gamma"),
                                   claims=SUPER)
    assert e.value.status_code == 409
    assert wire["cur"].calls == []


def test_a_rename_that_only_changes_case_is_not_a_clash_with_itself(wire):
    ra.admin_update_connection("prod-beta", ra.ConnectionPatch(alias="Prod-Beta"),
                               claims=SUPER)
    assert not wire["cur"].statements("AND NOT enabled")


@pytest.mark.parametrize("field,value", [
    ("alias", "not an alias"),
    ("alias", "-leading-dash"),
    ("alias", ""),
    # The reason host validation exists: the SQL Server path interpolates the
    # host into an ODBC connection string, where `;` starts a new keyword.
    ("host", "db.example.internal;Trusted_Connection=yes"),
    ("host", "db.example.internal:5432"),
    ("host", "has space"),
    ("defaultDatabase", "two words"),
    ("defaultDatabase", ""),
])
def test_malformed_identifiers_are_refused(wire, field, value):
    body = {"alias": "alpha-svc", "host": "db.example.internal",
            "defaultDatabase": "ledger", field: value}
    with pytest.raises(HTTPException) as e:
        ra.admin_create_connection(ra.ConnectionIn(**body), claims=SUPER)
    assert e.value.status_code == 400


def test_only_engines_the_bot_can_run_may_be_registered(wire):
    """An engine without an execution path would fail closed at submit time
    with nothing on this screen to explain why, so it cannot be registered.
    (ClickHouse was that example until it was wired, 2026-09-23.)"""
    with pytest.raises(HTTPException) as e:
        ra.admin_create_connection(
            ra.ConnectionIn(alias="alpha-svc", host="db.example.internal",
                            defaultDatabase="ledger", engine="oracle"),
            claims=SUPER)
    assert e.value.status_code == 400


# ---------------------------------------------------------------------------
# PATCH — enable guard, credential rotation, honest audit
# ---------------------------------------------------------------------------

def test_a_target_with_placeholder_credentials_cannot_be_enabled(wire):
    wire["row"] = _row(enabled=False)
    wire["row"]["credentials"]["ro"] = {"username": "queryhub_ro",
                                        "configured": True, "placeholder": True}
    with pytest.raises(HTTPException) as e:
        ra.admin_update_connection("prod-beta", ra.ConnectionPatch(enabled=True),
                                   claims=SUPER)
    assert e.value.status_code == 409
    assert "read-only credentials" in e.value.detail["message"]


def test_enabling_works_when_the_same_request_supplies_the_password(
        wire, monkeypatch):
    """Otherwise the only way to enable a freshly-imported target would be two
    round trips, and the form would have to guess which order works."""
    wire["row"] = _row(enabled=False)
    wire["row"]["credentials"]["ro"] = {"username": "queryhub_ro",
                                        "configured": True, "placeholder": True}
    written = []
    monkeypatch.setattr(ra.targets, "update_in",
                        lambda cur, tid, changes: written.append(changes) or list(changes))
    monkeypatch.setattr(ra.targets, "set_credentials_in",
                        lambda cur, tid, mode, username, password: None)
    ra.admin_update_connection(
        "prod-beta",
        ra.ConnectionPatch(enabled=True,
                           credentials={"ro": {"password": "real-one"}}),
        claims=SUPER)
    assert written == [{"enabled": True}]


def test_the_audit_entry_lists_only_fields_that_really_changed(wire, monkeypatch):
    """The form posts the whole record on every save. Without a comparison
    against the stored row, every edit would claim host, port and database
    changed — and the one edit that mattered would be impossible to find."""
    monkeypatch.setattr(ra.targets, "update_in",
                        lambda cur, tid, changes: list(changes))
    ra.admin_update_connection(
        "prod-beta",
        ra.ConnectionPatch(alias="prod-beta", host="db.example.internal",
                           port=5432, defaultDatabase="ledger",
                           notes="owned by the payments pod"),
        claims=SUPER)
    action, details = wire["audit"][-1]
    assert action == "connection_updated"
    assert details["changed"] == ["notes"]


def test_a_blank_password_box_does_not_wipe_a_stored_credential(wire, monkeypatch):
    """The edit form renders empty password boxes because the server never
    sends passwords back. Treating empty as "set it to nothing" would destroy a
    working credential the moment somebody fixed a typo in the host."""
    rotated = []
    monkeypatch.setattr(ra.targets, "set_credentials_in",
                        lambda cur, tid, mode, username, password:
                        rotated.append((mode, username, password)))
    monkeypatch.setattr(ra.targets, "update_in", lambda cur, tid, changes: [])
    ra.admin_update_connection(
        "prod-beta",
        ra.ConnectionPatch(credentials={"ro": {"username": "queryhub_ro",
                                               "password": ""},
                                        "rw": {"username": "", "password": ""}}),
        claims=SUPER)
    assert rotated == [("ro", "queryhub_ro", None)]


def test_set_credentials_encrypts_and_touches_only_the_named_tier(keyring):
    cur = FakeCursor()
    targets.set_credentials_in(cur, 42, "ddl", username="owner",
                               password="ddl-plaintext")
    sql, params = cur.calls[0]
    assert "username_ddl" in sql and "password_ddl_encrypted" in sql
    assert "password_encrypted =" not in sql and "password_rw_encrypted" not in sql
    assert "ddl-plaintext" not in params
    assert any(isinstance(p, str) and _decrypts_to(p, "ddl-plaintext")
               for p in params)


def test_set_credentials_rejects_an_unknown_tier():
    with pytest.raises(ValueError):
        targets.set_credentials_in(FakeCursor(), 42, "root", password="x")


def test_update_in_ignores_anything_outside_the_column_whitelist():
    """The column name is interpolated into the UPDATE, so the whitelist is the
    only thing standing between a request body and arbitrary SQL."""
    cur = FakeCursor()
    written = targets.update_in(cur, 42, {"host": "db.example.internal",
                                          "password_encrypted": "nope",
                                          "id = 1; DROP TABLE requests --": "x"})
    assert written == ["host"]
    sql, params = cur.calls[0]
    assert sql == ("UPDATE target_servers SET host = %s, updated_at = NOW() "
                   "WHERE id = %s")
    assert params == ("db.example.internal", 42)


# ---------------------------------------------------------------------------
# Connection test — an unreachable target is an answer, not an error
# ---------------------------------------------------------------------------

def test_a_failed_probe_is_reported_without_the_connection_detail(monkeypatch):
    """A libpq failure must not echo the DSN it was handed back to the browser.

    errors.scrub covers the shapes it knows — the `for user "..."` trailer,
    managed-cloud hostnames, private IPv4 — and a target on a private domain is
    none of them, so the probe redacts the host it dialled by value. (The
    private-IP branch of scrub is not asserted here: check_repo_clean.py
    refuses a literal RFC1918 address in a tracked file, and smuggling one past
    the scanner to test it would be worse than leaving it to scrub's own
    pattern.)
    """
    import psycopg

    def _boom(**kw):
        raise psycopg.OperationalError(
            'connection to server at "db.example.internal", port 5432 failed: '
            'FATAL: password authentication failed for user "queryhub_ro"')
    monkeypatch.setattr(psycopg, "connect", _boom)
    out = ra._probe("postgres", "db.example.internal", 5432, "ledger",
                    "queryhub_ro", "wrong")
    assert out["ok"] is False
    assert "db.example.internal" not in out["error"]
    assert "queryhub_ro" not in out["error"]
    # ...and it still says something useful, or the admin learns nothing.
    assert "authentication failed" in out["error"]


def test_a_probe_failure_still_drops_libpq_keyword_fragments(monkeypatch):
    """The other shape the same error takes: `host=... user=...`, which carries
    the endpoint and the role in one line."""
    import psycopg

    def _boom(**kw):
        raise psycopg.OperationalError(
            "could not connect: host=db.example.internal port=5432 "
            "user=queryhub_ro dbname=ledger")
    monkeypatch.setattr(psycopg, "connect", _boom)
    out = ra._probe("postgres", "db.example.internal", 5432, "ledger",
                    "queryhub_ro", "wrong")
    assert "db.example.internal" not in out["error"]
    assert "queryhub_ro" not in out["error"]


def test_the_probe_timeout_stays_short_enough_to_answer_a_request():
    """The probe runs synchronously inside the request and an unreachable host
    fails by timeout, so this constant IS the worst-case response time."""
    assert 0 < ra._PROBE_TIMEOUT_SEC <= 8


def test_testing_an_unprovisioned_target_never_dials_out(wire, monkeypatch):
    monkeypatch.setattr(ra.targets, "get_credentials",
                        lambda tid, mode: ("queryhub_ro",
                                           targets.SENTINEL_PASSWORD))
    monkeypatch.setattr(ra, "_probe", lambda *a, **k: pytest.fail(
        "probed a target whose password is the not-provisioned sentinel"))
    out = ra.admin_test_connection("prod-beta", claims=SUPER)
    assert out["ok"] is False
    assert "no stored read-only credentials" in out["error"]


def test_the_stored_probe_resolves_credentials_through_the_secrets_provider(
        wire, monkeypatch):
    """Reading the columns directly would make this button pass or fail for
    reasons unrelated to whether the executor could actually connect — targets
    can source their credentials from an external store."""
    seen = {}

    def _creds(tid, mode):
        seen["target_id"], seen["mode"] = tid, mode
        return ("reader", "from-the-vault")
    monkeypatch.setattr(ra.targets, "get_credentials", _creds)
    monkeypatch.setattr(ra, "_probe",
                        lambda *a, **k: {"ok": True, "args": a})
    out = ra.admin_test_connection("prod-beta", claims=SUPER)
    assert seen["mode"] == "ro"
    assert out["args"] == ("postgres", "db.example.internal", 5432, "ledger",
                           "reader", "from-the-vault")


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------

def test_the_list_includes_disabled_targets(wire):
    """A new connection starts disabled, so a list that hid disabled rows would
    hide the row the admin just created."""
    wire["row"] = _row(enabled=False)
    entry = ra.admin_connections(claims=SUPER)["connections"][0]
    assert entry["enabled"] is False


def test_a_listed_connection_exposes_no_ciphertext(wire):
    entry = ra.admin_connections(claims=SUPER)["connections"][0]
    assert "password" not in repr(entry).lower()
    # The raw engine id travels alongside the display label so the edit form
    # can round-trip a value the CHECK constraint accepts.
    assert entry["engineId"] == "postgres" and entry["engine"] == "PostgreSQL"


def test_the_listing_says_which_team_owns_each_target(wire):
    """A target was an independent object: the only link to a team was a
    hostname string joined at query time, so this screen could not answer
    "whose database is this" — the question an admin brings to it before
    deciding anything else.

    Many-to-many, because six production databases are shared between two
    teams, and `syncedFrom` because a synced link is not the reader's to
    correct here while a hand-made one is."""
    wire["owners"] = [
        {"target_id": wire["row"]["id"], "id": 7, "name": "payments-be",
         "display_name": "Payments BE", "source": "pod-sync",
         "leads": ["Ada Lead"]},
        {"target_id": wire["row"]["id"], "id": 8, "name": "identity-be",
         "display_name": "Identity BE", "source": None, "leads": []},
    ]
    entry = ra.admin_connections(claims=SUPER)["connections"][0]
    assert [o["displayName"] for o in entry["owners"]] == ["Payments BE", "Identity BE"]
    assert [o["syncedFrom"] for o in entry["owners"]] == ["pod-sync", None]


def test_each_owner_names_its_leads_and_a_team_without_a_lead_names_none(wire):
    """The row says whose approval an owner brings. A team with no enabled
    lead answers an empty list, never a missing key."""
    wire["owners"] = [
        {"target_id": wire["row"]["id"], "id": 7, "name": "payments-be",
         "display_name": "Payments BE", "source": None,
         "leads": ["Ada Lead", "Bo Lead"]},
        {"target_id": wire["row"]["id"], "id": 8, "name": "identity-be",
         "display_name": "Identity BE", "source": None, "leads": None},
    ]
    entry = ra.admin_connections(claims=SUPER)["connections"][0]
    assert [o["leads"] for o in entry["owners"]] == [["Ada Lead", "Bo Lead"], []]


def test_a_target_nobody_owns_says_so_with_an_empty_list(wire):
    """Twenty of the enabled fleet. An absent key would make the screen guess
    between "no owner" and "the server did not tell me"."""
    wire["owners"] = []
    entry = ra.admin_connections(claims=SUPER)["connections"][0]
    assert entry["owners"] == []


# ---------------------------------------------------------------------------
# A deleted target (migration 139): listed for the record, never enabled
# ---------------------------------------------------------------------------

def _deleted_row():
    from datetime import datetime, timezone
    return _row(enabled=False,
                deleted_at=datetime(2026, 7, 14, 9, 30, tzinfo=timezone.utc),
                deleted_reason="inventory reports the instance deleted")


def test_a_deleted_target_cannot_be_enabled_and_says_why(wire):
    """The admin screen used to offer Enable on a target whose instance was
    gone, because nothing told a deleted row from one waiting for credentials."""
    wire["row"] = _deleted_row()
    with pytest.raises(HTTPException) as e:
        ra.admin_update_connection("prod-beta", ra.ConnectionPatch(enabled=True),
                                   claims=SUPER)
    assert e.value.status_code == 409
    assert e.value.detail["code"] == "deleted"
    assert "no longer exists" in e.value.detail["message"]
    assert wire["cur"].calls == [] and wire["audit"] == []


def test_supplying_a_password_does_not_get_a_deleted_target_enabled(wire):
    """The placeholder rule lets a request that brings the password enable the
    target in one go. The deleted rule has no such way round it."""
    wire["row"] = _deleted_row()
    with pytest.raises(HTTPException) as e:
        ra.admin_update_connection(
            "prod-beta",
            ra.ConnectionPatch(enabled=True, credentials={
                "ro": ra.CredentialIn(username="queryhub_ro", password="pw")}),
            claims=SUPER)
    assert e.value.detail["code"] == "deleted"


def test_a_bulk_enable_that_names_a_deleted_target_writes_nothing(wire):
    wire["row"] = _deleted_row()
    with pytest.raises(HTTPException) as e:
        ra.admin_bulk_update_connections(
            ra.BulkConnectionsIn(connections=["prod-beta"], enabled=True), claims=SUPER)
    assert e.value.status_code == 409
    refused = e.value.detail["refused"]
    assert refused[0]["connection"] == "prod-beta"
    assert "no longer exists" in refused[0]["reason"]
    assert wire["cur"].calls == []


def test_the_listing_says_a_target_is_deleted_and_when(wire):
    wire["row"] = _deleted_row()
    out = ra._connection_entry(wire["row"], ["ledger"])
    assert out["deleted"] is True
    assert out["deletedAt"].startswith("2026-07-14")
    assert out["deletedReason"] == "inventory reports the instance deleted"
    alive = ra._connection_entry(_row(), ["ledger"])
    assert alive["deleted"] is False and alive["deletedAt"] is None
