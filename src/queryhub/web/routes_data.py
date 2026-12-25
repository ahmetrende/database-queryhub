"""Read endpoints: /connections, /saved, /history (API_CONTRACT.md).

Every route runs behind verify_session (deps.current_user) + the same
whitelist gate /sql applies. Grant filtering reuses
teams.effective_grant_for_user — the single authority the Slack bot
uses; nothing here re-implements access logic.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta, timezone

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .. import (admins, auto_approve, db, engines, errors, favorites, people, query_safety,
               replicas, role_viewer, schema_catalog, targets, teams)
from .. import audit, capped_admin, jr_dba
from .. import config as cfg
from .. import db_scope
from . import catalog_reports, deps, mapping

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api", dependencies=[Depends(deps.block_pw_gate)])

# The control-plane DB is hidden from every listing, same as Slack. The rule
# for who sees which database lives in `db_scope`, shared with the MCP tools.
_HIDDEN_DATABASES = db_scope.HIDDEN_DATABASES

# Ceiling on how many tables one database contributes to the /connections
# payload. 200 was far too low and failed silently: the biggest database in
# this fleet has ~2.7k relations, so ~2.5k of them were missing from the tree
# AND from autocomplete with nothing on screen to say so. Configurable, and
# the payload now reports when it truncated.
_DEFAULT_MAX_TABLES_PER_DB = 2000


def _max_tables_per_db() -> int:
    return max(50, cfg.get_int("web_max_tables_per_db",
                               _DEFAULT_MAX_TABLES_PER_DB))


def _alias_of(target_id: int | None) -> str | None:
    if target_id is None:
        return None
    t = targets.get(int(target_id))
    return t.alias if t else None


def _conn_state_resolver(uid: str):
    """Why a saved query or history row may not resolve to a connection.

    A tab pointing at a target the caller cannot currently reach fails the same
    way for three different reasons, and each one deserves a different screen:
    the server was retired, the grant went away, or the row is gone entirely.
    Until now all three produced a `connectionId` the sidebar simply did not
    contain — two of them a real-looking alias, the third the numeric id as a
    string — so the UI could only render a dash.

    Returns a callable so the per-request grant lookups are memoised: a long
    history page would otherwise re-resolve the same handful of targets once
    per row.
    """
    cache: dict[int, str] = {}

    def state_of(target_id) -> str:
        if target_id is None:
            return "none"
        tid = int(target_id)
        if tid in cache:
            return cache[tid]
        t = targets.get(tid)
        if t is None:
            st = "gone"                 # target row deleted
        elif not t.enabled:
            st = "retired"              # still on file, taken out of service
        elif teams.effective_grant_for_user(uid, tid) is None:
            st = "no_access"            # exists and live; the grant does not
        else:
            st = "ok"
        cache[tid] = st
        return st

    return state_of


# ---- /connections -----------------------------------------------------------

_catalog_databases = db_scope.catalog_databases
_catalog_databases_map = db_scope.catalog_databases_map
_catalog_database_stats = db_scope.catalog_database_stats


def _catalog_functions(target_id: int, database: str) -> list[dict]:
    """Routine suggestions for one database, or [] when the catalog has none.

    Never raises into the connections payload: a missing suggestion pool must not
    cost a user their whole connection list, which is what an exception here
    would do.
    """
    try:
        return [{"n": r["n"], "s": r["s"], "k": r["k"],
                 "args": r.get("args"), "ret": r.get("ret")}
                for r in schema_catalog.catalog_functions(target_id, database)]
    except Exception:                              # noqa: BLE001
        log.warning("function catalog unavailable for target %s/%s",
                    target_id, database, exc_info=True)
        return []


# Relations the browser lists. Views belong here: a view is as queryable as a
# table, so autocomplete and the tree both want it. What it is NOT is a table,
# and the ref carries `k` so the reader can be told which one it is looking at.
#
# `foreign` is listed for the same reason -- a foreign table is selected from
# like any other, and a kind left out of this tuple does not fall back to
# "table": it is dropped from the list entirely and the relation becomes
# invisible in the tree, in autocomplete and in fleet search. There are none in
# this fleet today, which is exactly why it had to be decided now rather than
# the day one appears.
_LISTED_RELKINDS = ("table", "partitioned", "view", "matview", "foreign")


def _catalog_table_refs(target_id: int, database: str) -> list[dict]:
    """Relations as {s: schema, n: name, k: kind}. The catalog has always
    recorded `schema_name` (schema_tables is UNIQUE on target+db+schema+table),
    but the API used to drop it, so the browser had to GUESS a schema —
    'public' for Postgres, 'dbo' for SQL Server. That is wrong for most of this
    fleet: only a fifth of catalogued tables live in `public`, and two
    same-named tables in different schemas collapsed into one indistinguishable
    entry.

    `k` was dropped the same way, and the tree had no way to tell a view from a
    table: it rendered every ref under "Tables" and then listed the views a
    SECOND time under "Views" once the lazy schema load answered. One real
    database read "Tables 41" for 2 tables and 39 monitoring views; 77 of the
    84 catalogued databases were mixed that way.
    """
    cap = _max_tables_per_db()
    rows = db.fetch_all(
        "SELECT schema_name, table_name, relkind FROM schema_tables "
        "WHERE target_server_id = %s AND database_name = %s "
        "  AND relkind = ANY(%s) "
        "ORDER BY schema_name, table_name LIMIT %s",
        (target_id, database, list(_LISTED_RELKINDS), cap + 1),
    )                                  # +1 so we can tell we hit the cap
    if len(rows) > cap:
        log.info("connections: %s/%s has more than %d relations — list truncated",
                 target_id, database, cap)
        rows = rows[:cap]
    return [{"s": r["schema_name"], "n": r["table_name"], "k": r["relkind"]}
            for r in rows]


def _catalog_tables(target_id: int, database: str) -> list[str]:
    """Bare table names (autocomplete still matches on these)."""
    return [r["n"] for r in _catalog_table_refs(target_id, database)]


def _catalog_functions_map(pairs: list[tuple]) -> dict[tuple, list[dict]]:
    """`_catalog_functions` for many pairs. Fails open the same way: a routine
    catalog that cannot be read costs the reader their suggestions, never their
    connection list."""
    try:
        return schema_catalog.catalog_functions_map(pairs)
    except Exception:                              # noqa: BLE001
        log.warning("function catalog unavailable for %d pair(s)", len(pairs),
                    exc_info=True)
        return {}


def _catalog_table_refs_map(pairs: list[tuple]) -> dict[tuple, list[dict]]:
    """`_catalog_table_refs` for many (target, database) pairs in one query.

    The per-database cap is applied per pair here, the same way and with the
    same +1 probe, so a database over the cap is truncated and reported
    identically to the single-pair version. Ordering matches too: the caller
    renders a tree from this and a differently-sorted tree is a different
    screen."""
    if not pairs:
        return {}
    cap = _max_tables_per_db()
    tids = sorted({int(t) for t, _ in pairs})
    dbs = sorted({d for _, d in pairs})
    wanted = {(int(t), d) for t, d in pairs}
    out: dict[tuple, list[dict]] = {}
    over: set[tuple] = set()
    for r in db.fetch_all(
            "SELECT target_server_id AS t, database_name AS d, "
            "       schema_name, table_name, relkind "
            "  FROM schema_tables "
            " WHERE target_server_id = ANY(%s) AND database_name = ANY(%s) "
            "   AND relkind = ANY(%s) "
            " ORDER BY target_server_id, database_name, schema_name, table_name",
            (tids, dbs, list(_LISTED_RELKINDS))):
        key = (r["t"], r["d"])
        if key not in wanted:
            continue                      # cross product of the two ANY lists
        bucket = out.setdefault(key, [])
        if len(bucket) >= cap:
            over.add(key)
            continue
        bucket.append({"s": r["schema_name"], "n": r["table_name"],
                       "k": r["relkind"]})
    for key in sorted(over):
        log.info("connections: %s/%s has more than %d relations — list truncated",
                 key[0], key[1], cap)
    return out


def _iso_utc(at) -> str | None:
    """A grant end as an ISO-8601 UTC string, or None."""
    if at is None:
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@router.get("/connections")
def connections(claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    uid = claims["sub"]
    is_admin = admins.is_admin(uid)
    # Admins can submit to DISABLED targets they hold a grant on (mirrors the
    # POST /queries guard), so their saved queries / history can reference a
    # disabled alias — and the UI then can't resolve the tab's connection and
    # shows "—". Surface JUST the disabled targets an admin actually uses
    # (saved + history), not every parked target in the fleet, so those tabs
    # resolve without flooding the picker. Non-admins see enabled targets only.
    used_disabled: set[int] = set()
    if is_admin:
        used_disabled = {
            r["tid"] for r in db.fetch_all(
                "SELECT DISTINCT target_server_id AS tid FROM query_favorites "
                "  WHERE slack_user_id = %s AND target_server_id IS NOT NULL "
                "UNION "
                "SELECT DISTINCT target_server_id AS tid FROM requests "
                "  WHERE requester_slack_id = %s AND target_server_id IS NOT NULL "
                "    AND status <> 'draft'",
                (uid, uid))
        }
    # Two passes, because everything below is a batched read keyed by the
    # (target, database) pairs this reader can actually see -- and that set is
    # not known until the grants have been resolved.
    #
    # It used to be one pass and one round trip per thing: 313 statements and
    # 656ms for a 50-connection reader, on the payload the app loads first and
    # cannot render anything without. Four reads now, whatever the fleet size.
    # A read replica is not a connection of its own: it serves its primary's
    # read-only requests under the primary's name (replicas.py).
    fleet = [t for t in (targets.list_all() if is_admin else targets.list_enabled())
             if (t.enabled or t.id in used_disabled)
             and getattr(t, "replica_of", None) is None]
    grants = teams.effective_grants_for_user(uid, [t.id for t in fleet])
    catalog_dbs = _catalog_databases_map([t.id for t in fleet])
    # One read of the reader's auto-approve grants; the scope match is pure and
    # runs per database below.
    auto_rows = auto_approve.active_grants(uid)
    jr_view = jr_dba.view(uid)      # one read here, not one for each database
    capped_view = capped_admin.view(uid) if is_admin and jr_view is None else None

    plan = []
    for t in fleet:
        grant = grants.get(t.id)
        if grant is None:
            continue
        dbs = db_scope.visible_databases(t, grant, catalog_dbs.get(t.id, []))
        if not dbs:
            continue
        plan.append((t, grant, dbs))

    pairs = [(t.id, d) for t, _g, dbs in plan for d in dbs]
    refs_map = _catalog_table_refs_map(pairs)
    fns_map = _catalog_functions_map(pairs)
    # The replicas a super-admin may send one query to (POST /queries runOn).
    # Nobody else is shown them: for everyone else a replica does not exist as
    # a name, only as where the primary's reads sometimes run. A super-admin is
    # an admin, so nobody else pays for the lookup.
    is_super = is_admin and admins.is_super_admin(uid)
    replica_map = (replicas.enabled_by_primary(
        [t.id for t, _g, _d in plan if _is_postgres(t)]) if is_super else {})

    out = []
    for t, grant, dbs in plan:
        db_entries = []
        auto_ro_any = False
        # The tier on each database, not the top tier of the target. Submit
        # authorizes per database (teams.effective_mode_for_database), so RW on
        # one database and RO on another must not both show RW. Computed from
        # the grant rows already read above: no query per database.
        db_modes = teams.database_modes(uid, t.id, grant, dbs)
        for d in dbs:
            # Except super-admins, nobody is shown more than RO on an Athena
            # archive, where no write runs for anybody (engines.shown_tier).
            # A database no row covers keeps the target tier, as before.
            tier = engines.shown_tier(getattr(t, "engine", None),
                                      db_modes.get(d) or grant["mode"],
                                      is_super).upper()
            # Promised only where create_request will auto-approve, asked the
            # same question (auto_approve.decision): on an Athena archive, a
            # read by an admin, the owning team's lead or a waiver holder.
            aa = auto_approve.decision(uid, "ro", t, d, rows=auto_rows,
                                       jr=jr_view, capped=capped_view) is not None
            auto_ro_any = auto_ro_any or aa
            refs = refs_map.get((t.id, d), [])
            fns = fns_map.get((t.id, d), [])
            db_entries.append({
                "id": d,
                "name": d,
                "tier": tier,
                # `tables` stays a bare-name list (autocomplete matches on
                # it, and a view is just as selectable as a table);
                # `tableRefs` carries the real schema so the tree can group by
                # it and every generated reference is properly qualified
                # instead of guessing public/dbo, plus the relation kind so a
                # view is not counted and drawn as a table.
                "tables": [r["n"] for r in refs],
                "tableRefs": refs,
                # Truthy when the list above is not the whole database, so the
                # UI can say so rather than imply the tree is complete.
                "tablesTruncated": len(refs) >= _max_tables_per_db(),
                # Callable routines, so autocomplete can offer a function at all.
                # `functions` is the bare-name pool the editor matches on;
                # `functionRefs` carries schema + kind + signature for the hover
                # and so a procedure is not offered where an expression belongs.
                # Empty for an engine with no routine scan — which is a real
                # answer, not a failure.
                "functions": [r["n"] for r in fns],
                "functionRefs": fns,
                "autoApproveRO": aa,
                # When the access to this database ends: UTC ISO string, or
                # null for permanent access and for an admin bypass.
                "grantEndsAt": _iso_utc(
                    teams.grant_end_for(grant.get("grant_rows"), d)),
            })
        entry = {
            "id": t.alias,
            "name": t.alias,
            "engine": mapping.engine_label(getattr(t, "engine", None) or "postgres"),
            "env": mapping.env_of(t.alias),
            "autoApproveRO": auto_ro_any,
            "disabled": not t.enabled,
            # Migration 217: the AI assistant may use this connection.
            "aiAllowed": bool(getattr(t, "ai_allowed", True)),
            "databases": db_entries,
        }
        # Endpoint, to everyone this loop reaches. Never a credential and never
        # a full connection string — the host and the port, which is what gets
        # pasted into a ticket, a driver config or a psql line.
        #
        # This was admin-only, on the grounds that a hostname is infrastructure
        # detail a requester does not need in order to write a query. That
        # reasoning missed the bound that was already here: THIS LOOP IS
        # GRANT-FILTERED — `effective_grant_for_user` returns None a few lines
        # up and the target is skipped — so nobody is handed the endpoint of a
        # target they cannot already query through us. Measured on the live
        # fleet: 43 enabled targets, and the median developer's payload carries
        # four of them.
        #
        # So the gate was not protecting the fleet from a requester; it was
        # withholding the address of a machine they hold standing access to,
        # and whose data they can already read. What it did protect against is
        # nothing a hostname alone enables: the credentials are per-target,
        # encrypted, and held by the bot.
        #
        # What it cost was real — design's Copy endpoint (right-click a server)
        # had nothing to copy on the account most people have, and the first
        # fallback written for it copied the ALIAS, which is worse than nothing
        # because it looks like a hostname.
        #
        # `account` and invented tags stay admin-only below: a cloud account id
        # is not an address anybody pastes anywhere, so the same argument does
        # not carry it.
        entry["host"] = getattr(t, "host", None)
        entry["port"] = getattr(t, "port", None)
        # Where it runs (migration 095). Display-only, and split the same way
        # `host` above is split, for the same reason.
        #
        # `provider` and `service` answer the question the feature exists for —
        # "did this run on the Huawei box or on AWS" — and a developer needs
        # that to read their own result. `account` and any custom key are
        # registry detail of exactly the class this endpoint already withholds:
        # a cloud account id is infrastructure identity, not a fact about the
        # query. Design asked for the whole bag for everyone on the grounds that
        # it holds no credential, which is true; this narrows it to match the
        # posture the endpoint already had rather than widening the endpoint to
        # match the bag. Noted in CODE_TO_DESIGN_BRIEF.md.
        tags = getattr(t, "tags", None) or {}
        if tags:
            entry["tags"] = tags if is_admin else {
                k: v for k, v in tags.items() if k in ("provider", "service")}
        if is_super:
            entry["replicas"] = [{"id": str(r["id"]), "name": r["alias"]}
                                 for r in replica_map.get(t.id, [])]
        out.append(entry)
    return {"connections": out}


def _is_postgres(t) -> bool:
    return (getattr(t, "engine", None) or "postgres") == "postgres"


# ---- /saved -----------------------------------------------------------------

class SavedIn(BaseModel):
    name: str | None = None
    connectionId: str | None = None
    databaseId: str | None = None
    sql: str = Field(min_length=1, max_length=100_000)
    # The default schema of the tab (PostgreSQL). The query opens on it again.
    defaultSchema: str | None = Field(default=None, max_length=63)


def _target_by_alias(alias: str | None) -> "targets.TargetServer | None":
    """Resolve an alias regardless of enabled state — callers decide
    whether a disabled target is acceptable (admins may use them, same
    as the Slack picker)."""
    if not alias:
        return None
    row = db.fetch_one("SELECT id FROM target_servers WHERE alias = %s",
                       (alias,))
    return targets.get(row["id"]) if row else None


@router.get("/saved")
def saved_list(claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    rows = db.fetch_all(
        "SELECT id, query, target_server_id, database_name, label, default_schema "
        "FROM query_favorites WHERE slack_user_id = %s "
        "ORDER BY last_used_at DESC",
        (claims["sub"],),
    )
    state_of = _conn_state_resolver(claims["sub"])
    return {"saved": [mapping.saved_entry(r, _alias_of, state_of) for r in rows]}


@router.post("/saved", status_code=201)
def saved_create(body: SavedIn, claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    t = _target_by_alias(body.connectionId)
    # A saved query binds only to a connection the caller can use (an admin
    # sees the whole fleet anyway). Any other alias is saved unbound, exactly
    # like a name that does not exist. Echoing the alias and its state for an
    # alias the caller cannot use would let anyone test which names exist.
    if t is not None and not (
            _is_admin(claims["sub"])
            or (t.enabled and teams.effective_grant_for_user(claims["sub"], t.id)
                is not None)):
        t = None
    try:
        row = favorites.add(
            principal_id=claims["sub"],
            query=body.sql.strip(),
            target_server_id=t.id if t else None,
            database_name=body.databaseId,
            label=(body.name or "").strip() or None,
            default_schema=(body.defaultSchema or "").strip() or None,
        )
    except favorites.FavoritesFull as e:
        raise deps._error(409, "saved_full", str(e))
    return mapping.saved_entry(row, _alias_of, _conn_state_resolver(claims["sub"]))


@router.delete("/saved/{saved_id}", status_code=204)
def saved_delete(saved_id: int, claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    if not favorites.delete(claims["sub"], saved_id):
        raise deps._error(404, "not_found", "No such saved query.")


# ---- /snippets (editor snippets, Devart D3 and D4) ---------------------------
#
# The person's own snippets and every shared one (snippets.py). Only the owner
# changes a snippet. The owner or an admin deletes it. Another person's
# snippet answers 404, the same as a snippet that does not exist.

class SnippetIn(BaseModel):
    key: str = Field(max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    body: str = Field(max_length=100_000)
    engine: str | None = Field(default=None, max_length=40)
    folder: str | None = Field(default=None, max_length=500)
    shared: bool = False


def _snippet_values(body: SnippetIn) -> dict:
    from .. import snippets
    try:
        return snippets.clean(key=body.key, description=body.description, body=body.body,
                              engine=body.engine, folder=body.folder, is_shared=body.shared)
    except snippets.SnippetError as e:
        raise deps._error(422, e.code, str(e))


def _snippet_out(row: dict, uid: str) -> dict:
    return mapping.snippet_entry(row, uid, {})


def _snippet_conflict(e) -> HTTPException:
    return deps._error(409, e.code, str(e))


@router.get("/snippets")
def snippets_list(claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    from .. import snippets
    uid = claims["sub"]
    rows = snippets.list_for(uid)
    names = people.display_names({r["owner_id"] for r in rows if r["owner_id"] != uid})
    return {"snippets": [mapping.snippet_entry(r, uid, names) for r in rows],
            "canDeleteShared": _is_admin(uid)}


@router.post("/snippets", status_code=201)
def snippets_create(body: SnippetIn, claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    from .. import snippets
    values = _snippet_values(body)
    try:
        row = snippets.create(claims["sub"], values)
    except snippets.SnippetError as e:
        raise _snippet_conflict(e)
    return _snippet_out(row, claims["sub"])


@router.put("/snippets/{snippet_id}")
def snippets_update(snippet_id: int, body: SnippetIn,
                    claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    from .. import snippets
    values = _snippet_values(body)
    try:
        row = snippets.update(claims["sub"], snippet_id, values)
    except snippets.SnippetError as e:
        raise _snippet_conflict(e)
    if row is None:
        raise deps._error(404, "not_found", "No such snippet of yours.")
    return _snippet_out(row, claims["sub"])


@router.delete("/snippets/{snippet_id}", status_code=204)
def snippets_delete(snippet_id: int, claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    from .. import snippets
    uid = claims["sub"]
    if not snippets.delete(uid, snippet_id, is_admin=_is_admin(uid)):
        raise deps._error(404, "not_found", "No such snippet of yours.")


# ---- /sessions (server-synced named workspaces) -----------------------------
#
# Only dest="server" sessions live server-side (web_saved_sessions, mig 064);
# dest="local" sessions stay in the browser and are never sent here. Upsert by
# (user, name). The 30-day retention job lives in cleanup_old_results.py.

class SessionIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    tabs: list[dict] = []


@router.get("/sessions")
def sessions_list(claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    rows = db.fetch_all(
        "SELECT id, name, tabs, updated_at FROM web_saved_sessions "
        "WHERE slack_user_id = %s ORDER BY updated_at DESC",
        (claims["sub"],))
    return {"sessions": [mapping.session_entry(r) for r in rows]}


@router.put("/sessions")
def sessions_upsert(body: SessionIn, claims: dict = Depends(deps.current_user)):
    return _sessions_upsert(body, claims, keep_schema=False)


@router.put("/sessions/with-schema")
def sessions_upsert_with_schema(body: SessionIn,
                                claims: dict = Depends(deps.current_user)):
    """Like PUT /sessions, and each tab also keeps its `defaultSchema`.

    A separate route, so that a client knows the server keeps the schema: an
    older server answers 404 or 405 here instead of dropping it."""
    return _sessions_upsert(body, claims, keep_schema=True)


def _tab_schema(tab: dict) -> dict:
    """The tab's default schema as a stored key, or nothing. Refuses a value
    that is not one schema name. The engine is checked at submit time."""
    from .. import core_submit
    schema = core_submit.normalize_default_schema(
        tab.get("defaultSchema") if isinstance(tab.get("defaultSchema"), str)
        else None)
    if schema is None:
        return {}
    if not query_safety.valid_default_schema(schema):
        raise deps._error(422, "validation",
                          "The default schema must be one schema name, for "
                          "example app.")
    return {"defaultSchema": schema}


def _sessions_upsert(body: SessionIn, claims: dict, *, keep_schema: bool):
    deps.require_whitelisted(claims)
    name = body.name.strip()
    if not name:
        raise deps._error(422, "validation", "Enter a session name.")
    # Normalize each tab to the stored shape; accept either client (conn/db)
    # or contract (connectionId/databaseId) keys.
    tabs = [{
        "name": (t.get("name") or "Untitled query"),
        # A saved workspace is stored, so a password in a tab is masked; the
        # tab asks for it again when it is run (core_submit refuses the mask).
        "sql": query_safety.mask_password_literals(t.get("sql") or ""),
        "connectionId": t.get("connectionId") or t.get("conn"),
        "databaseId": t.get("databaseId") or t.get("db"),
        # The client names this tab after its database, not a person. It
        # renames the tab when the tab moves to another database. The stored
        # name is only what the tab showed at save time.
        **({"autoName": True} if t.get("autoName") is True else {}),
        **(_tab_schema(t) if keep_schema else {}),
    } for t in (body.tabs or [])]
    row = db.fetch_one(
        "INSERT INTO web_saved_sessions (slack_user_id, name, tabs, updated_at) "
        "VALUES (%s, %s, %s::jsonb, NOW()) "
        "ON CONFLICT (slack_user_id, name) "
        "DO UPDATE SET tabs = EXCLUDED.tabs, updated_at = NOW() "
        "RETURNING id, name, tabs, updated_at",
        (claims["sub"], name, json.dumps(tabs)))
    return mapping.session_entry(row)


@router.delete("/sessions/{session_id}", status_code=204)
def sessions_delete(session_id: int, claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    row = db.fetch_one(
        "DELETE FROM web_saved_sessions WHERE id = %s AND slack_user_id = %s "
        "RETURNING id", (session_id, claims["sub"]))
    if row is None:
        raise deps._error(404, "not_found", "No such session.")


# ---- /history ---------------------------------------------------------------

# A search text that names one request: "123" or "#123".
_HISTORY_ID = re.compile(r"#?([0-9]{1,18})")


def _like_escape(text: str) -> str:
    """Make `%`, `_` and the backslash literal inside an ILIKE ... ESCAPE '\\'."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _day_start(d: date, tz_minutes: int = 0) -> datetime:
    """Midnight at the start of `d` on the caller's clock. `tz_minutes` is
    the caller's offset east of UTC (180 for UTC+3)."""
    return datetime(d.year, d.month, d.day,
                    tzinfo=timezone(timedelta(minutes=tz_minutes)))


def _history_filter(q: str | None, since: date | None,
                    until: date | None, tz_minutes: int = 0) -> tuple[str, list]:
    """The extra WHERE text and its parameters for a history search.

    No filter gives an empty string, so the SQL is the old SQL exactly. Values
    always go in as parameters, never into the SQL text. The days are days on
    the caller's clock (`tz_minutes`), so "From 10 Nov" in UTC+3 starts at
    21:00 UTC on 9 Nov.
    """
    parts: list[str] = []
    params: list = []
    text = (q or "").strip()
    if text:
        like = "%" + _like_escape(text) + "%"
        cond = "query ILIKE %s ESCAPE '\\' OR database_name ILIKE %s ESCAPE '\\'"
        params += [like, like]
        m = _HISTORY_ID.fullmatch(text)
        if m:
            cond += " OR id = %s"
            params.append(int(m.group(1)))
        parts.append("(" + cond + ")")
    if since:
        parts.append("created_at >= %s")
        params.append(_day_start(since, tz_minutes))
    if until:
        # The whole end day counts: up to the start of the next day.
        parts.append("created_at < %s")
        params.append(_day_start(until + timedelta(days=1), tz_minutes))
    return "".join(" AND " + p for p in parts), params


@router.get("/history")
def history(limit: int = 50,
            q: str | None = Query(None, max_length=200),
            since: date | None = None,
            until: date | None = None,
            tz: int = Query(0, ge=-840, le=840),
            claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    limit = max(1, min(int(limit), 200))
    if since and until and until < since:
        raise deps._error(400, "bad_request", "The end date is before the start date.")
    extra_sql, extra_params = _history_filter(q, since, until, tz)
    rows = db.fetch_all(
        "SELECT id, query, target_server_id, database_name, status, "
        "       row_count, created_at, decided_by_slack_id, decided_by_name, "
        # What the approver label reads to tell a super-admin's own approval.
        "       requester_slack_id, "
        # The tier the submit stored: re-reading the query text misreads a script.
        "       required_tier, "
        # What `ranOn` reads, as the status poll does.
        # completed_at: what `durationMs` reads, with executed_at.
        "       executed_at, completed_at, executed_target_id, executed_tier, engine, "
        "       origin, requester_seen_at, ai_assisted, default_schema, "
        # The batch or fleet run of the request, so History can open all of it.
        "       bundle_id "
        # status <> 'draft': a reserved id from an open tab is not history.
        "FROM requests WHERE requester_slack_id = %s AND status <> 'draft'"
        + extra_sql + " ORDER BY id DESC LIMIT %s",
        (claims["sub"], *extra_params, limit),
    )
    state_of = _conn_state_resolver(claims["sub"])
    # One lookup for the page. `decided_by_name` is a snapshot like every other
    # person field, so the approver column showed a login for anybody whose
    # profile had no display name when they decided.
    name_of = people.namer([r.get("decided_by_name") or r.get("decided_by_slack_id")
                            for r in rows])
    # Each alias once per page: both the entry and `ranOn` name the connection.
    aliases: dict = {}

    def alias_of(tid):
        if tid not in aliases:
            aliases[tid] = _alias_of(tid)
        return aliases[tid]
    audits = _ran_on_audits([r["id"] for r in rows if r.get("executed_at")])
    closings = _outcome_audits([r["id"] for r in rows
                                if r["status"] in mapping.OUTCOME_NEEDS_AUDIT])
    return {"history": [
        # The same builder as GET /queries/:id, so a row and its status poll
        # can never disagree about where the query ran.
        {**mapping.history_entry(r, alias_of, state_of, name_of,
                                 lambda rid: closings.get(rid, ())),
         "ranOn": mapping.ran_on(r, audits.get(r["id"], []), alias_of)}
        for r in rows]}


def _outcome_audits(request_ids: list[int]) -> dict[int, set[str]]:
    """The audit actions that `mapping.request_outcome` reads, for a page of
    requests in one read: {request id: {action}}. Only a cancelled request
    needs them, and a page with none asks nothing."""
    if not request_ids:
        return {}
    out: dict[int, set[str]] = {}
    for r in db.fetch_all(
            "SELECT request_id, action FROM audit_log "
            " WHERE request_id = ANY(%s) AND action = ANY(%s)",
            (list(request_ids), list(mapping.OUTCOME_ACTIONS))):
        out.setdefault(r["request_id"], set()).add(r["action"])
    return out


def _ran_on_audits(request_ids: list[int]) -> dict[int, list[dict]]:
    """The audit rows `mapping.ran_on` reads, for a page of requests in one
    read: {request id: [{action, details}]}, oldest first like the status
    poll's. A request that never ran needs none and is not asked about."""
    if not request_ids:
        return {}
    out: dict[int, list[dict]] = {}
    for r in db.fetch_all(
            "SELECT request_id, action, details FROM audit_log "
            " WHERE request_id = ANY(%s) "
            "   AND action IN ('execution_started', 'execution_run_on_forced') "
            " ORDER BY id", (list(request_ids),)):
        out.setdefault(r["request_id"], []).append(r)
    return out


# ---- schema tree + fleet search (v2 new features) ---------------------------

_SEARCH_MAX = 60


def _granted_db(uid: str, alias: str, dbname: str):
    """Resolve (target, grant) if the user may see `dbname` on `alias`, else
    (None, None). Same authority as /connections."""
    t = _target_by_alias(alias)
    if t is None or (not t.enabled and not _is_admin(uid)):
        return None, None
    grant = teams.effective_grant_for_user(uid, t.id)
    if grant is None:
        return None, None
    if not db_scope.grant_covers(grant, dbname):
        return None, None
    return t, grant


def _is_admin(uid: str) -> bool:
    from .. import admins
    return admins.is_admin(uid)


@router.get("/connections/{conn}/databases/{dbname}/schema")
def db_schema(conn: str, dbname: str, claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    from .. import pii
    t, _grant = _granted_db(claims["sub"], conn, dbname)
    if t is None:
        raise deps._error(404, "not_found",
                          "Refused: the database is unknown, or you have no grant for it.")

    # Read the stamp BEFORE the tables: when a snapshot lands between the two
    # reads, the browser holds the older stamp and reloads at its next check.
    # In the other order it would hold the newer stamp with the older tables.
    stamp = schema_catalog.catalog_stamp(t.id, dbname)
    trows = db.fetch_all(
        "SELECT id, schema_name, table_name, relkind, row_estimate, indexes, "
        "       foreign_keys, comment, partition_count, partition_key "
        "FROM schema_tables WHERE target_server_id = %s AND database_name = %s "
        "ORDER BY schema_name, table_name", (t.id, dbname))
    # SQL Server keeps no partition count in schema_tables. Its partitions are
    # counted from schema_partitions (migration 232). PostgreSQL has the count.
    part_n: dict = {}
    if (getattr(t, "engine", None) or "").strip().lower() == "mssql":
        try:
            part_n = schema_catalog.partition_counts(t.id, dbname)
        except Exception:                          # noqa: BLE001
            log.warning("partition counts unavailable for %s/%s", t.id, dbname,
                        exc_info=True)
    crows = db.fetch_all(
        "SELECT c.table_id, c.column_name, c.data_type, c.not_null, c.is_pk, "
        "       c.comment "
        "FROM schema_columns c JOIN schema_tables st ON st.id = c.table_id "
        "WHERE st.target_server_id = %s AND st.database_name = %s "
        "ORDER BY c.table_id, c.ordinal", (t.id, dbname))
    cols_by_table: dict[int, list[dict]] = {}
    for c in crows:
        cols_by_table.setdefault(c["table_id"], []).append(c)

    # One PII lookup for the whole response, not one per column.
    #
    # This asked `pii.column_pii_map([name])` inside the per-column loop, and
    # that helper reloads the pattern catalog from the bot DB on every call --
    # its docstring says "called once per result", which is true of the
    # executor and was not true here. The largest catalogued database has just
    # over 40,000 columns, so one /schema request issued that many identical
    # SELECTs.
    #
    # Batching is behaviour-identical because the old call passed the column
    # NAME and nothing else: no table, no SQL, no lineage. Name-level
    # granularity is what it already had, so the set of flagged names is the
    # same set, computed once.
    all_names = sorted({c["column_name"] for c in crows})
    pii_names = {all_names[i] for i in pii.column_pii_map(all_names)} \
        if all_names else set()

    tables, views = [], []
    for tr in trows:
        fks = mapping.fk_map(tr.get("foreign_keys"))
        fk_groups = mapping.fk_groups(tr.get("foreign_keys"))
        columns = []
        for c in cols_by_table.get(tr["id"], []):
            name = c["column_name"]
            entry = {"name": name, "type": c["data_type"],
                     "nullable": not c["not_null"], "pk": bool(c["is_pk"]),
                     "pii": name in pii_names}
            if name in fks:
                entry["fk"] = fks[name]
            if name in fk_groups:
                entry["fkCols"] = fk_groups[name]
            # A comment goes out only when there is one: most columns have
            # none, and the payload of a large database stays small.
            if c.get("comment"):
                entry["comment"] = c["comment"]
            columns.append(entry)
        if tr["relkind"] in ("view", "matview"):
            # Views carry their columns too now: the editor built its column
            # list from `tables` only, so a view's columns never reached
            # autocomplete.
            rel = {"name": tr["table_name"], "schema": tr["schema_name"],
                   "columns": columns}
            views.append(rel)
        else:
            rel = {
                "name": tr["table_name"],
                "schema": tr["schema_name"],
                "approxRows": tr.get("row_estimate"),
                "columns": columns,
                "indexes": [mapping.parse_index(i) for i in (tr.get("indexes") or [])],
            }
            # Sent only for a partitioned table, like `comment`. The children
            # stay out of `tables`. GET .../objects lists them.
            pcount = tr.get("partition_count") or part_n.get(
                (tr["schema_name"], tr["table_name"]))
            if pcount:
                rel["partitionCount"] = pcount
                if tr.get("partition_key"):
                    rel["partitionKey"] = tr["partition_key"]
            tables.append(rel)
        if tr.get("comment"):
            rel["comment"] = tr["comment"]
    return {"tables": tables, "views": views, **stamp}


@router.get("/connections/{conn}/databases/{dbname}/schema/stamp")
def db_schema_stamp(conn: str, dbname: str, claims: dict = Depends(deps.current_user)):
    """{snapshotAt, sig} of one database's catalog, the same values /schema
    gives. A browser asks every five minutes and reloads /schema only when
    `sig` changed. One aggregate query on the bot DB. It never asks the target."""
    deps.require_whitelisted(claims)
    t, _grant = _granted_db(claims["sub"], conn, dbname)
    if t is None:
        raise deps._error(404, "not_found",
                          "Refused: the database is unknown, or you have no grant for it.")
    return schema_catalog.catalog_stamp(t.id, dbname)


# ---- tree objects: partitions, sequences, triggers, types (migration 232) ----
#
# A separate lazy route, not a field of GET /connections. /connections carries
# every database a reader can see (hundreds for an admin) and the app cannot
# draw anything before it arrives, so each new list there would grow the first
# load for databases nobody opens. This route answers for ONE database, when the
# browser opens it, beside /schema. It reads the bot DB only and never the
# target. Each list has a cap, and `truncated` names the lists that it cut.
# The grant check is the one /schema uses.

OBJECTS_CAP = 2000
PARTITIONS_CAP = 5000


@router.get("/connections/{conn}/databases/{dbname}/objects")
def db_objects(conn: str, dbname: str, claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    t, _grant = _granted_db(claims["sub"], conn, dbname)
    if t is None:
        raise deps._error(404, "not_found",
                          "Refused: the database is unknown, or you have no grant for it.")
    spec = engines.spec(getattr(t, "engine", None))
    out = schema_catalog.catalog_objects(t.id, dbname, cap=OBJECTS_CAP,
                                         partition_cap=PARTITIONS_CAP)
    # What this engine scans at all, so the tree can tell "none" from
    # "not supported". The folders are hidden in both cases.
    out["supported"] = {"partitions": bool(spec.partitions_sql),
                        "sequences": bool(spec.sequences_sql),
                        "triggers": bool(spec.triggers_sql),
                        "types": bool(spec.types_sql)}
    return out


# ---- standard reports from the catalog snapshot ------------------------------
#
# Largest tables, indexes and a per-schema summary (row 9.6). They read the
# hourly snapshot in the bot DB and never the target. The grant check is the
# one /schema uses: a caller who can open the database in the tree can read
# its reports. catalog_reports.py holds the rules and the shapes.

@router.get("/connections/{conn}/databases/{dbname}/reports/{name}")
def db_report(conn: str, dbname: str, name: str,
              claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    t, _grant = _granted_db(claims["sub"], conn, dbname)
    if t is None:
        raise deps._error(404, "not_found",
                          "Refused: the database is unknown, or you have no grant for it.")
    if name not in catalog_reports.REPORTS:
        raise deps._error(404, "not_found",
                          "No such report. Use " + ", ".join(catalog_reports.REPORTS) + ".")
    stamp = schema_catalog.catalog_stamp(t.id, dbname)
    return catalog_reports.load(t.id, dbname, name,
                                engine=getattr(t, "engine", None) or "postgres",
                                snapshot_at=stamp.get("snapshotAt"))


# ---- columns of one relation, read live -------------------------------------
#
# The editor expands `SELECT *` into the columns of the relation in FROM. The
# schema catalog answers first, but it cannot know every relation: partitions
# are folded into their parent on purpose, and a table created since the hourly
# snapshot is not in it yet. With nothing better the editor used to insert
# EVERY column in the database. Now it asks here.
#
# This reads the target's own catalog for that one relation: a fixed,
# parameterised metadata query (no user SQL reaches the server), over a
# short-lived connection with the RO login, the way the roles list does. Only
# column names and types come back, which is what the snapshot already shows
# for every other relation in a database the caller is granted.
#
# PostgreSQL: `to_regclass` resolves the name like the query itself will
# (quoting, schema, search_path) and returns NULL rather than raising when
# there is no such relation. The connection is READ ONLY.
#
# SQL Server, ClickHouse and Athena: the name is split into its parts here
# (see _name_parts) and the read always names the granted database itself. A
# name qualified with ANOTHER database (`otherdb.dbo.t`, `otherdb.t`) gets the
# same 404 as a missing table, so no name from a database without a grant
# comes back.

_LIVE_COLUMNS_SQL = (
    "SELECT a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod) "
    "FROM pg_catalog.pg_attribute a "
    "WHERE a.attrelid = pg_catalog.to_regclass(%s) "
    "  AND a.attnum > 0 AND NOT a.attisdropped "
    "ORDER BY a.attnum")
_LIVE_COLUMNS_NAME_MAX = 300


@router.get("/connections/{conn}/databases/{dbname}/columns")
def table_columns(conn: str, dbname: str, table: str = "",
                  claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    name = (table or "").strip()
    if not name or len(name) > _LIVE_COLUMNS_NAME_MAX:
        raise deps._error(422, "invalid", "Enter a table name.")
    t, _grant = _granted_db(claims["sub"], conn, dbname)
    if t is None:
        raise deps._error(404, "not_found",
                          "Refused: the database is unknown, or you have no grant for it.")
    if not _is_postgres(t):
        rows = _other_live_columns(t, conn, dbname, name)
        if not rows:
            raise deps._error(404, "not_found", "No such table.")
        return {"table": name, "columns": [{"name": n, "type": ty} for n, ty in rows]}
    user, password, why = _ro_login(t)
    if why:
        raise _no_read_login()
    try:
        with psycopg.connect(
            host=t.host, port=t.port, dbname=dbname,
            user=user, password=password, connect_timeout=3,
            **cfg.target_ssl_kwargs(t.host), application_name="queryhub:web-columns",
            options="-c statement_timeout=3000",
        ) as cn, cn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(_LIVE_COLUMNS_SQL, (name,))
            rows = cur.fetchall()
    except psycopg.Error as e:
        log.info("columns: live lookup of %r in %s/%s failed: %s",
                 name, conn, dbname, type(e).__name__)
        raise deps._error(503, "server_error", errors.scrub(e))
    if not rows:
        raise deps._error(404, "not_found", "No such table.")
    return {"table": name, "columns": [{"name": n, "type": ty} for n, ty in rows]}


def _no_read_login():
    return deps._error(503, "server_error",
                       "This connection has no read credential. "
                       "Ask an admin to configure one.")


# One part of a dotted name: "x", [x] or `x` (a doubled closing quote inside
# stands for one), or a bare word. A part can have blanks around it.
_NAME_PART_RE = re.compile(
    r'\s*(?:"((?:[^"]|"")*)"|\[((?:[^\]]|\]\])*)\]|`((?:[^`]|``)*)`|([^\s."\[\]`]+))\s*')


def _name_parts(name: str) -> list[str] | None:
    """`dbo.[Order Lines]` -> ["dbo", "Order Lines"]: the parts of a dotted
    relation name, unquoted. None when the name does not parse or a part is
    empty (`db..t`)."""
    parts, pos = [], 0
    while True:
        m = _NAME_PART_RE.match(name, pos)
        if not m:
            return None
        dq, br, bt, bare = m.groups()
        part = (dq.replace('""', '"') if dq is not None
                else br.replace("]]", "]") if br is not None
                else bt.replace("``", "`") if bt is not None else bare)
        if not part:
            return None
        parts.append(part)
        pos = m.end()
        if pos == len(name):
            return parts
        if name[pos] != ".":
            return None
        pos += 1


def _other_live_columns(t, conn: str, dbname: str, name: str) -> list[tuple[str, str]]:
    """Columns of `name` in `dbname` on a SQL Server, ClickHouse or Athena
    target: [(column, type)], or [] when this database has no such relation
    or the name points at another database."""
    engine = (getattr(t, "engine", None) or "").strip().lower()
    if engine not in ("mssql", "clickhouse", "athena"):
        raise deps._error(422, "unsupported",
                          "QueryHub cannot read columns live on this engine.")
    parts = _name_parts(name)
    if not parts:
        return []
    try:
        if engine == "athena":
            from .. import athena_exec
            acfg = athena_exec.config_of(t)
            # Athena folds every name to lower case, quoted or not.
            low = [p.lower() for p in parts]
            if (len(low) > 3
                    or (len(low) == 3 and low[0] != acfg["catalog"].lower())
                    or (len(low) >= 2 and low[-2] != dbname.lower())):
                return []
            return athena_exec.live_columns(acfg, dbname, low[-1])
        if engine == "mssql":
            # db.schema.table, schema.table or table. SQL Server compares
            # database names without case on a default server collation.
            if len(parts) > 3 or (len(parts) == 3
                                  and parts[0].casefold() != dbname.casefold()):
                return []
            schema = parts[-2] if len(parts) >= 2 else None
        else:
            # ClickHouse: db.table or table, and names keep their case.
            if len(parts) > 2 or (len(parts) == 2 and parts[0] != dbname):
                return []
            schema = None
        user, password, why = _ro_login(t)
        if why:
            raise _no_read_login()
        if engine == "mssql":
            from .. import mssql_exec
            return mssql_exec.live_columns(t.host, t.port, dbname, user, password,
                                           schema, parts[-1])
        from .. import clickhouse_exec
        return clickhouse_exec.live_columns(t.host, t.port, dbname, user, password,
                                            parts[-1])
    except HTTPException:
        raise
    except Exception as e:                          # noqa: BLE001
        # The driver's own text can name a host, a login or a role ARN, so
        # the caller gets a fixed sentence and the log keeps the type.
        log.info("columns: live lookup of %r in %s/%s (%s) failed: %s",
                 name, conn, dbname, engine, type(e).__name__)
        raise deps._error(503, "server_error",
                          "The server did not answer the column lookup.")


# ---- object DDL (Devart B5, 2026-11-12) -------------------------------------
#
# The CREATE script of one table, view, function or procedure, read live with
# the read login of the target, for a person who holds a grant on the
# database. Each read writes an audit row (`object_ddl_read`). A name that
# points at another database gets the same 404 as a missing object.

_DDL_NAME_MAX = 300


@router.get("/connections/{conn}/databases/{dbname}/ddl")
def object_ddl(conn: str, dbname: str, name: str = "",
               claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    raw = (name or "").strip()
    if not raw or len(raw) > _DDL_NAME_MAX:
        raise deps._error(422, "invalid", "Enter an object name.")
    t, _grant = _granted_db(claims["sub"], conn, dbname)
    if t is None:
        raise deps._error(404, "not_found",
                          "Refused: the database is unknown, or you have no grant for it.")
    got = _read_object_ddl(t, conn, dbname, raw)
    if got is None:
        raise deps._error(404, "not_found", "No such object.")
    kind, script, built = got
    if script is None:
        # SQL Server: the login sees the object but cannot read its text.
        raise deps._error(403, "forbidden",
                          f"QueryHub cannot read the text of this {kind}. "
                          "The read login needs VIEW DEFINITION on it.")
    from .. import audit
    audit.log(None, claims["sub"], claims.get("name"), "object_ddl_read",
              {"target_id": t.id, "database": dbname, "object": raw, "kind": kind})
    return {"name": raw, "kind": kind, "ddl": script, "built": built}


def _read_object_ddl(t, conn: str, dbname: str, raw: str):
    """(kind, script, built) of `raw` in `dbname`, or None. Every engine."""
    engine = (getattr(t, "engine", None) or "postgres").strip().lower()
    try:
        if engine == "postgres":
            from .. import pg_ddl
            parts = pg_ddl.name_parts(raw)
            if not parts or len(parts) > 2:
                return None
            user, password, why = _ro_login(t)
            if why:
                raise _no_read_login()
            with psycopg.connect(
                host=t.host, port=t.port, dbname=dbname,
                user=user, password=password, connect_timeout=3,
                **cfg.target_ssl_kwargs(t.host), application_name="queryhub:web-ddl",
                options="-c statement_timeout=5000",
            ) as cn, cn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                return pg_ddl.object_ddl(cur, parts[0] if len(parts) == 2 else None, parts[-1])
        parts = _name_parts(raw)
        if not parts:
            return None
        if engine == "athena":
            from .. import athena_exec
            acfg = athena_exec.config_of(t)
            low = [p.lower() for p in parts]
            if (len(low) > 3
                    or (len(low) == 3 and low[0] != acfg["catalog"].lower())
                    or (len(low) >= 2 and low[-2] != dbname.lower())):
                return None
            return athena_exec.object_ddl(acfg, dbname, low[-1])
        if engine == "mssql":
            if len(parts) > 3 or (len(parts) == 3
                                  and parts[0].casefold() != dbname.casefold()):
                return None
        elif engine == "clickhouse":
            if len(parts) > 2 or (len(parts) == 2 and parts[0] != dbname):
                return None
        else:
            raise deps._error(422, "unsupported",
                              "QueryHub cannot read object scripts on this engine.")
        user, password, why = _ro_login(t)
        if why:
            raise _no_read_login()
        if engine == "mssql":
            from .. import mssql_exec
            return mssql_exec.object_ddl(t.host, t.port, dbname, user, password,
                                         parts[-2] if len(parts) >= 2 else None, parts[-1])
        from .. import clickhouse_exec
        return clickhouse_exec.object_ddl(t.host, t.port, dbname, user, password, parts[-1])
    except HTTPException:
        raise
    except Exception as e:                          # noqa: BLE001
        # The driver's own text can name a host or a login, so the caller
        # gets a fixed sentence and the log keeps the type.
        log.info("ddl: read of %r in %s/%s (%s) failed: %s",
                 raw, conn, dbname, engine, type(e).__name__)
        raise deps._error(503, "server_error",
                          "The server did not answer the script request.")


# ---- server roles (SUPER-ONLY, live) ----------------------------------------
#
# Exposes a target's principals, role memberships and object privileges. This
# is sensitive, so it is super-admin only, ENFORCED here (the client's isSuper
# flag is a UI hint, never authority). Roles are not in the schema-catalog
# snapshot, so role_viewer reads the engine catalog live with the RO login
# (passwords are never read: pg_roles redacts rolpassword).
#
# Without `detail` the answer is the tree's Roles folder: `roles` only, one
# small query. With `detail` it adds memberships and privileges of
# `database` (default: the connection's default database) for the "Roles and
# grants" page. Each read writes one audit row, so a reader can see who looked.
# The engine check comes first: an engine without this view gets 501, not a
# connection error.

@router.get("/connections/{conn}/roles")
def connection_roles(conn: str, database: str | None = None, detail: bool = False,
                     claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    if not admins.is_super_admin(claims["sub"]):
        raise deps._error(403, "forbidden", "Refused: you need super-admin access.")
    t = _target_by_alias(conn)
    if t is None:
        raise deps._error(404, "not_found", f"Unknown connection '{conn}'.")
    if role_viewer.engine_of(t) not in role_viewer.ENGINES:
        raise deps._error(501, "unsupported", role_viewer.UNSUPPORTED)
    dbname = (database or "").strip() or t.default_database
    if not dbname:
        raise deps._error(400, "bad_request", "Pick a database.")
    try:
        out = role_viewer.fetch(t, dbname, detail=bool(detail))
    except ValueError:
        raise deps._error(501, "unsupported", role_viewer.UNSUPPORTED)
    except LookupError:
        raise deps._error(503, "server_error",
                          "This connection has no read credential. "
                          "Ask an admin to configure one.")
    except Exception as e:                          # noqa: BLE001
        # The driver's own text can name a host or a login: scrub it.
        log.info("roles: read of %s/%s failed: %s", conn, dbname, type(e).__name__)
        raise deps._error(503, "server_error", errors.scrub(str(e)))

    with db.transaction() as cur:
        audit.log_in(cur, None, claims["sub"], claims.get("name"), "target_roles_viewed",
                     {"target_id": t.id, "database": dbname, "detail": bool(detail),
                      "principals": len(out["principals"]),
                      "memberships": len(out["memberships"]),
                      "privileges": len(out["privileges"])})
    if not detail:
        return {"roles": out["roles"]}
    return out


# ---- read replicas of a connection (SUPER-ONLY, cached health) ---------------
#
# What the "run on" picker offers a super-admin, with the health automatic
# routing would see: the same per-process check (replicas.health, trusted for
# `replica_health_ttl_seconds`), measured with the primary's read-only login as
# routing measures it. `healthy` answers "would Auto use it right now"; a
# replica that is not healthy can still be chosen -- a chosen replica only has
# to answer and be in recovery -- and `reason` says what Auto holds against it.

@router.get("/connections/{conn}/replicas")
def connection_replicas(conn: str, claims: dict = Depends(deps.current_user)):
    deps.require_whitelisted(claims)
    if not admins.is_super_admin(claims["sub"]):
        raise deps._error(403, "forbidden", "Refused: you need super-admin access.")
    t = _target_by_alias(conn)
    # A replica is not a connection of its own, so its alias is not one here.
    if t is None or getattr(t, "replica_of", None) is not None:
        raise deps._error(404, "not_found", f"Unknown connection '{conn}'.")
    rows = replicas.replicas_of(t.id) if _is_postgres(t) else []
    if not rows:
        return {"replicas": []}
    user, password, why = _ro_login(t)
    out = []
    for r in rows:
        # Never raises: an unreachable replica is an answer, not an error.
        # (`health` already turns any connection failure into one; the guard
        # is for whatever else a check can trip over, a config read included.)
        if why:
            h = replicas.Health(False, None, why)
        else:
            try:
                h = replicas.health(t, r, user, password)
            except Exception as e:                  # noqa: BLE001
                log.warning("replicas: health check of %s raised", r["alias"],
                            exc_info=True)
                h = replicas.Health(False, None,
                                    f"could not be checked ({type(e).__name__})")
        out.append({"id": str(r["id"]), "name": r["alias"], "healthy": bool(h.ok),
                    "lagSeconds": None if h.lag_s is None else round(h.lag_s, 1),
                    "reason": None if h.ok else (h.reason or "not healthy")})
    return {"replicas": out}


def _ro_login(t) -> tuple[str, str, str | None]:
    """(user, password, None), or ("", "", why) when the primary has no usable
    read-only login -- which is the one replica routing would use."""
    try:
        user, password = targets.get_credentials(t.id, "ro")
    except Exception:                               # noqa: BLE001
        log.warning("replicas: no read-only login for target %s", t.id,
                    exc_info=True)
        return "", "", "the primary's read-only login is not configured"
    if password == targets.SENTINEL_PASSWORD:
        return "", "", "the primary's read-only login is not configured"
    return user, password, None


@router.get("/search")
def search(q: str = "", claims: dict = Depends(deps.current_user)):
    """Fleet-wide findcol: match db / table / column names across targets
    the caller is granted (schema-catalog backed)."""
    deps.require_whitelisted(claims)
    term = (q or "").strip()
    if len(term) < 2:
        return {"results": []}
    uid = claims["sub"]
    like = f"%{term}%"
    rows = db.fetch_all(
        "SELECT DISTINCT st.target_server_id, st.database_name, st.table_name, "
        "       c.column_name "
        "FROM schema_tables st "
        "LEFT JOIN schema_columns c ON c.table_id = st.id AND c.column_name ILIKE %s "
        "WHERE st.table_name ILIKE %s OR st.database_name ILIKE %s "
        "   OR c.column_name ILIKE %s "
        "ORDER BY st.database_name, st.table_name LIMIT 400",
        (like, like, like, like))
    # Scope to granted (target, db) and shape results; cap output.
    grant_cache: dict[tuple, object] = {}
    results, seen = [], set()
    for r in rows:
        t = targets.get(r["target_server_id"])
        if t is None:
            continue
        key = (t.id, r["database_name"])
        if key not in grant_cache:
            gt, _ = _granted_db(uid, t.alias, r["database_name"])
            grant_cache[key] = gt
        if grant_cache[key] is None:
            continue
        col = r.get("column_name")
        if col and term.lower() in col.lower():
            k = ("column", t.alias, r["database_name"], r["table_name"], col)
            kind, extra = "column", {"table": r["table_name"], "column": col}
        elif term.lower() in (r["table_name"] or "").lower():
            k = ("table", t.alias, r["database_name"], r["table_name"], None)
            kind, extra = "table", {"table": r["table_name"]}
        elif term.lower() in (r["database_name"] or "").lower():
            k = ("db", t.alias, r["database_name"], None, None)
            kind, extra = "db", {}
        else:
            continue
        if k in seen:
            continue
        seen.add(k)
        results.append({"kind": kind, "connectionId": t.alias,
                        "databaseId": r["database_name"], **extra})
        if len(results) >= _SEARCH_MAX:
            break
    return {"results": results}
