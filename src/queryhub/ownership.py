"""Who owns a target, and who owns each database on it (migration 229).

The rules, decided by the operator on 2026-12-04:

1. The owner of a target (`target_team`) owns every database on it, new
   databases too. A target has no owner or one owner.
2. A database set to another team is an override (`target_database_team`).
   That team owns that database.
3. When the target owner changes, the overrides stay.
4. An override to the target owner's own team is refused.
5. When the target owner becomes a team that has overrides on that target,
   only those same-team overrides are deleted, in the same transaction.
   When a sync maintains one of them, the change is refused instead.
   Clearing the target owner deletes no override.
6. An override to a team with no lead: only admins approve that database.

Every function takes a cursor inside the caller's transaction and starts with
the same advisory lock as the migration-229 triggers. Two writers on one
target run one after the other. The triggers refuse a write that breaks rule
1 or rule 4, also from psql. These functions refuse it first, with a message a
person can act on.

A row with a `source` belongs to a sync. A person cannot change it here,
because the next run of that sync would undo the change.

The API (web/routes_admin.py) and the scripts share this module. After a
change, call `reconcile` for the target so the lead-approver rows follow.
"""
from __future__ import annotations

from . import db, owner_approvers

# The advisory lock class for ownership writes on one target. The triggers in
# migrations/229_database_owners.sql take pg_advisory_xact_lock(728229, target).
LOCK_CLASS = 728229

# Engines where a database is not an isolation boundary. On Athena and
# ClickHouse a two-part name (`otherdb.tbl`) reaches another database, and
# ast_safety blocks only names of three parts or more. An override there
# could be bypassed, so it is refused. The migration-229 trigger refuses it
# too. PostgreSQL opens one connection per database. SQL Server blocks USE
# and names of three parts or more.
SHARED_DATABASE_ENGINES = frozenset({"athena", "clickhouse"})

_ACTOR = ("(SELECT p.id FROM principal p "
          "   JOIN principal_identity i ON i.principal_id = p.id "
          "  WHERE i.provider = 'slack' AND i.external_id = %s "
          "    AND NOT i.is_deleted LIMIT 1)")


class OwnershipError(Exception):
    """A refused ownership change. The message is for a person."""


class NotFound(OwnershipError):
    """The target, the team or the override does not exist (HTTP 404)."""


class Conflict(OwnershipError):
    """The change breaks a rule, or a sync maintains the row (HTTP 409)."""


def lock(cur, target_id: int) -> None:
    cur.execute("SELECT pg_advisory_xact_lock(%s::int, %s::int)",
                (LOCK_CLASS, int(target_id)))


def _alias(cur, target_id: int) -> str:
    cur.execute("SELECT alias FROM target_servers WHERE id = %s", (target_id,))
    row = cur.fetchone()
    if row is None:
        raise NotFound("That connection does not exist.")
    return str(row["alias"])


def _team(cur, team_id: int) -> dict:
    cur.execute("SELECT id, name, display_name FROM team "
                " WHERE id = %s AND NOT is_deleted", (team_id,))
    row = cur.fetchone()
    if row is None:
        raise NotFound("That team does not exist.")
    return dict(row)


def _owner_rows(cur, target_id: int) -> list[dict]:
    cur.execute(
        "SELECT tt.team_id, tt.source, t.display_name "
        "  FROM target_team tt JOIN team t ON t.id = tt.team_id "
        " WHERE tt.target_id = %s ORDER BY t.display_name "
        "   FOR UPDATE OF tt", (target_id,))
    return [dict(r) for r in cur.fetchall()]


def set_target_owner(cur, target_id: int, team_id: int | None,
                     actor_slack_id: str) -> dict:
    """Set the one owner of a target, or clear it with `team_id` None.

    Refused when a sync maintains an owner row of the target. Hand-made rows
    are replaced, which also cleans a hand-made target that has two owners.
    Overrides of the new owner's team on this target are deleted first (rule
    5). Refused when a sync maintains one of those overrides. Clearing the
    owner deletes no override.

    Returns {"changed", "before": [team names], "team": name or None,
    "teamId", "overridesRemoved": [database names]}.
    """
    lock(cur, target_id)
    alias = _alias(cur, target_id)
    team = _team(cur, team_id) if team_id is not None else None
    current = _owner_rows(cur, target_id)
    synced = [r for r in current if r["source"]]
    if synced:
        raise Conflict(f"The '{synced[0]['source']}' sync maintains the owner "
                       f"of {alias}. Change the list of that sync.")
    before = [r["display_name"] for r in current]
    out = {"changed": False, "before": before,
           "team": team["display_name"] if team else None,
           "teamId": team["id"] if team else None, "overridesRemoved": []}
    if [r["team_id"] for r in current] == ([team["id"]] if team else []):
        return out

    if team is not None:
        # Rule 5 deletes the same-team overrides. A person never changes the
        # rows of a sync, so a synced one refuses the whole change.
        cur.execute("SELECT database_name, source FROM target_database_team "
                    " WHERE target_id = %s AND team_id = %s AND source IS NOT NULL "
                    " ORDER BY database_name FOR UPDATE",
                    (target_id, team["id"]))
        synced_db = cur.fetchone()
        if synced_db is not None:
            raise Conflict(
                f"The '{synced_db['source']}' sync gives "
                f"{synced_db['database_name']} on {alias} to "
                f"{team['display_name']}. Change the list of that sync first.")
        cur.execute("DELETE FROM target_database_team "
                    " WHERE target_id = %s AND team_id = %s AND source IS NULL "
                    "RETURNING database_name", (target_id, team["id"]))
        out["overridesRemoved"] = sorted(r["database_name"] for r in cur.fetchall())
    cur.execute("DELETE FROM target_team WHERE target_id = %s AND source IS NULL",
                (target_id,))
    if team is not None:
        cur.execute(
            "INSERT INTO target_team (target_id, team_id, source, created_by) "
            f"VALUES (%s, %s, NULL, {_ACTOR})",
            (target_id, team["id"], actor_slack_id or ""))
    out["changed"] = True
    return out


def add_target_owner(cur, target_id: int, team_id: int,
                     actor_slack_id: str) -> dict:
    """The legacy POST: set the owner only when the target has none.

    Refused with Conflict when the target already has an owner. Otherwise the
    same as `set_target_owner`."""
    lock(cur, target_id)
    alias = _alias(cur, target_id)
    _team(cur, team_id)
    current = _owner_rows(cur, target_id)
    if current:
        raise Conflict(f"{alias} already has an owner, "
                       f"{current[0]['display_name']}. A connection has one "
                       "owner team.")
    return set_target_owner(cur, target_id, team_id, actor_slack_id)


def set_database_owner(cur, target_id: int, database: str, team_id: int,
                       actor_slack_id: str) -> dict:
    """Give one database of a target to another team (an override).

    Refused when the team is an owner of the target (rule 4), and when a sync
    maintains the current override. The caller checks that the database is in
    the target's catalog.

    Returns {"changed", "before": team name or None, "team", "teamId"}.
    """
    database = (database or "").strip()
    if not database:
        raise NotFound("Name a database.")
    lock(cur, target_id)
    alias = _alias(cur, target_id)
    cur.execute("SELECT engine FROM target_servers WHERE id = %s", (target_id,))
    engine = str((cur.fetchone() or {}).get("engine") or "").lower()
    if engine in SHARED_DATABASE_ENGINES:
        raise Conflict(f"{alias} runs on {engine}. A query there can read every "
                       "database, so a database cannot have its own owner team. "
                       "Set the connection owner instead.")
    team = _team(cur, team_id)
    cur.execute("SELECT 1 FROM target_team WHERE target_id = %s AND team_id = %s",
                (target_id, team["id"]))
    if cur.fetchone() is not None:
        raise Conflict(f"{database} already belongs to the owner of {alias}, "
                       f"{team['display_name']}.")
    cur.execute(
        "SELECT d.team_id, d.source, t.display_name "
        "  FROM target_database_team d JOIN team t ON t.id = d.team_id "
        " WHERE d.target_id = %s AND d.database_name = %s "
        "   FOR UPDATE OF d", (target_id, database))
    existing = cur.fetchone()
    if existing is not None and existing["source"]:
        raise Conflict(f"The '{existing['source']}' sync maintains the owner of "
                       f"{database} on {alias}. Change the list of that sync.")
    out = {"changed": False,
           "before": existing["display_name"] if existing else None,
           "team": team["display_name"], "teamId": team["id"]}
    if existing is not None and existing["team_id"] == team["id"]:
        return out
    cur.execute(
        "INSERT INTO target_database_team "
        "  (target_id, database_name, team_id, source, created_by) "
        f"VALUES (%s, %s, %s, NULL, {_ACTOR}) "
        "ON CONFLICT (target_id, database_name) DO UPDATE "
        "   SET team_id = EXCLUDED.team_id, source = NULL, "
        "       created_by = EXCLUDED.created_by, created_at = now() "
        " WHERE target_database_team.source IS NULL",
        (target_id, database, team["id"], actor_slack_id or ""))
    out["changed"] = True
    return out


def remove_database_owner(cur, target_id: int, database: str,
                          actor_slack_id: str) -> dict:
    """Give a database back to the target owner. Hand-made overrides only.

    Returns {"team": the team that owned it, "teamId"}."""
    lock(cur, target_id)
    alias = _alias(cur, target_id)
    cur.execute(
        "SELECT d.team_id, d.source, t.display_name "
        "  FROM target_database_team d JOIN team t ON t.id = d.team_id "
        " WHERE d.target_id = %s AND d.database_name = %s "
        "   FOR UPDATE OF d", (target_id, database))
    existing = cur.fetchone()
    if existing is None:
        raise NotFound(f"{database} on {alias} has no owner of its own.")
    if existing["source"]:
        raise Conflict(f"The '{existing['source']}' sync maintains the owner of "
                       f"{database} on {alias}. Change the list of that sync.")
    cur.execute("DELETE FROM target_database_team "
                " WHERE target_id = %s AND database_name = %s AND source IS NULL",
                (target_id, database))
    return {"team": existing["display_name"], "teamId": existing["team_id"]}


def warnings(cur, target_id: int) -> list[str]:
    """One line per owner or override team of this target with no enabled
    lead. Only admins approve there (rule 6).

    One line too per live hand-made approver row that covers the whole
    target with no exclusions, when the target has overrides. Such a row
    still admits the override databases. The reconcile does not touch it,
    because a row from another source holds that key."""
    cur.execute(
        "SELECT o.database_name, t.display_name, ts.alias, "
        "       EXISTS (SELECT 1 FROM team_member m "
        "                 JOIN principal p ON p.id = m.principal_id "
        "                WHERE m.team_id = t.id AND m.is_lead "
        "                  AND NOT m.is_deleted AND NOT p.is_deleted "
        "                  AND p.enabled) AS has_lead "
        "  FROM (SELECT team_id, NULL::text AS database_name FROM target_team "
        "         WHERE target_id = %s "
        "        UNION ALL "
        "        SELECT team_id, database_name FROM target_database_team "
        "         WHERE target_id = %s) o "
        "  JOIN team t ON t.id = o.team_id "
        "  JOIN target_servers ts ON ts.id = %s "
        " ORDER BY o.database_name NULLS FIRST, t.display_name",
        (target_id, target_id, target_id))
    out = []
    for r in cur.fetchall():
        if r["has_lead"]:
            continue
        what = r["database_name"] or r["alias"]
        out.append(f"{r['display_name']} has no lead in QueryHub. Only admins "
                   f"approve requests to {what}.")

    cur.execute(
        "SELECT p.display_name, ts.alias "
        "  FROM role_assignment ra "
        "  JOIN principal p ON p.id = ra.principal_id "
        "  JOIN target_servers ts ON ts.id = ra.scope_target_id "
        " WHERE ra.scope_target_id = %s AND ra.role = 'approver' "
        "   AND ra.revoked_at IS NULL AND NOT ra.is_deleted "
        "   AND (ra.valid_until IS NULL OR ra.valid_until > now()) "
        "   AND ra.source IS DISTINCT FROM %s "
        "   AND ra.all_databases AND cardinality(ra.excluded_databases) = 0 "
        "   AND EXISTS (SELECT 1 FROM target_database_team d "
        "                WHERE d.target_id = ra.scope_target_id) "
        " ORDER BY p.display_name",
        (target_id, owner_approvers.SOURCE))
    for r in cur.fetchall():
        line = (f"{r['display_name']} approves every database on {r['alias']} "
                "through a role made on the Roles screen. The database owners "
                "do not apply to that role.")
        if line not in out:
            out.append(line)
    return out


def reconcile(cur, target_id: int, actor_slack_id: str) -> dict:
    """Run the lead-approver reconcile for one target, at the fleet's ceiling.

    Returns approversAdded / approversRevoked / approversChanged (names),
    maxTier, notes and warnings."""
    source = owner_approvers.SOURCE
    tier = owner_approvers.ceiling(cur, source)
    p = owner_approvers.plan(cur, source, tier, target_id=target_id)
    owner_approvers.apply(cur, source, p, tier, actor_slack_id or "")
    return {"approversAdded": owner_approvers.names(cur, p["add"]),
            "approversRevoked": owner_approvers.names(cur, p["drop"]),
            "approversChanged": owner_approvers.names(cur, p["retier"]),
            "maxTier": tier.upper(), "notes": p["notes"],
            "warnings": warnings(cur, target_id)}


def database_owners(cur, target_ids: list[int] | None = None) -> dict[int, list[dict]]:
    """The overrides per target, sorted by database, in the API shape:
    {"database", "team": {"id", "name", "displayName", "leads"},
    "syncedFrom"}. `leads` names the enabled leads only."""
    sql = ("SELECT d.target_id, d.database_name, d.source, "
           "       t.id, t.name, t.display_name, "
           "       COALESCE(array_agg(p.display_name ORDER BY p.display_name) "
           "                FILTER (WHERE p.id IS NOT NULL), '{}') AS leads "
           "  FROM target_database_team d "
           "  JOIN team t ON t.id = d.team_id "
           "  LEFT JOIN team_member m ON m.team_id = t.id AND m.is_lead "
           "        AND NOT m.is_deleted "
           "  LEFT JOIN principal p ON p.id = m.principal_id "
           "        AND p.enabled AND NOT p.is_deleted ")
    args: list = []
    if target_ids is not None:
        sql += " WHERE d.target_id = ANY(%s) "
        args.append([int(t) for t in target_ids])
    sql += (" GROUP BY d.target_id, d.database_name, d.source, t.id, t.name, "
            "          t.display_name "
            " ORDER BY d.target_id, d.database_name")
    cur.execute(sql, args)
    out: dict[int, list[dict]] = {}
    for r in cur.fetchall():
        out.setdefault(r["target_id"], []).append({
            "database": r["database_name"],
            "team": {"id": r["id"], "name": r["name"],
                     "displayName": r["display_name"],
                     "leads": list(r["leads"] or [])},
            "syncedFrom": r["source"]})
    return out


def owner_names() -> dict[int, dict]:
    """Who owns each target, for a reader that needs only the team names:
    {target_id: {"owner": team or None, "databases": [{"database", "team"}]}}.

    A team is {"name", "displayName"}. No lead and no member is in the answer.
    A target with no owner and no override is not in the map. A target that
    still has two hand-made owners (from before migration 229) gives None: a
    reader must not pick one of them."""
    out: dict[int, dict] = {}
    owners: dict[int, list[dict]] = {}
    for r in db.fetch_all(
            "SELECT o.target_id, o.database_name, t.name, t.display_name "
            "  FROM (SELECT target_id, team_id, NULL::text AS database_name "
            "          FROM target_team "
            "        UNION ALL "
            "        SELECT target_id, team_id, database_name "
            "          FROM target_database_team) o "
            "  JOIN team t ON t.id = o.team_id AND NOT t.is_deleted "
            " ORDER BY o.target_id, o.database_name NULLS FIRST"):
        entry = out.setdefault(r["target_id"], {"owner": None, "databases": []})
        team = {"name": r["name"], "displayName": r["display_name"]}
        if r["database_name"] is None:
            owners.setdefault(r["target_id"], []).append(team)
        else:
            entry["databases"].append({"database": r["database_name"], "team": team})
    for target_id, teams in owners.items():
        if len(teams) == 1:
            out[target_id]["owner"] = teams[0]
    return out
