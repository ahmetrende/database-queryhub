"""Team leads approve the requests sent to the databases their team owns.

THE RULE: the lead approves requests TO their team's databases, whoever sends
them, up to a ceiling (default RO). The team owns the data, so its lead is the
one who knows what a query against it means.

Three tables that a person can see and edit hold the answer:

* `target_team` says which team owns a target. That team owns every database
  on the target, new databases too.
* `target_database_team` (migration 229) says which databases belong to
  another team. This is an override.
* `team_member.is_lead` says who speaks for a team.

This module turns them into approver rows in `role_assignment`, for any
requester:

* The lead of the target owner gets one row for the whole target. Its
  `excluded_databases` lists every override database on the target, so that
  lead does not approve them. An override whose team has no lead is excluded
  too: only admins approve that database. It never falls back to the owner.
* The lead of an override team gets one row per database
  (`scope_database_name`).

A wanted key is (lead principal, None, target, database or None). The middle
slot is the team scope, and it is None because the row admits any requester.
With no overrides, every key has database None and no exclusions, which is
the shape the rows had before migration 229.

`scripts/sync_team_approvers.py` runs it for the whole fleet. The Connections
screen runs it for one target (`ownership.reconcile`), right after an owner
change, so the change takes effect at once.

WHAT IT DOES NOT DO, each one deliberate:

* It never grants access. An approver role decides other people's requests.
  It reaches no database.
* It never touches a row it does not own. It updates or revokes only the rows
  that carry its `source`. It also skips a key that a row from another source
  already holds: `role_assignment_live_uq` allows one live row per key, so an
  insert there would fail the whole transaction.
* It never invents a lead. It reports and skips a team with no `is_lead`
  member, or a lead with no QueryHub account.
* It never widens the tier. `max_tier` is a ceiling.
"""
from __future__ import annotations

# The source that the approver rows carry. The screen and the script must own
# the SAME rows. A screen that wrote under another name could not revoke the
# script's row when an owner goes, and the unique index would refuse the
# screen's row while the script's row is live.
SOURCE = "pod-sync"
MAX_TIER = "ro"
TIERS = ("ro", "rw", "ddl")


def _leads(cur, cache: dict, team_id: int, team_name: str, notes: list[str],
           owns_what: str) -> list[dict]:
    """The enabled leads of one team. A team with no lead, and a disabled
    lead, are noted once and skipped."""
    if team_id not in cache:
        cur.execute(
            "SELECT m.principal_id, p.display_name, p.enabled "
            "  FROM team_member m JOIN principal p ON p.id = m.principal_id "
            " WHERE m.team_id = %s AND m.is_lead "
            "   AND NOT m.is_deleted AND NOT p.is_deleted", (team_id,))
        cache[team_id] = cur.fetchall()
    rows = cache[team_id]
    if not rows:
        note = f"'{team_name}' owns {owns_what} but has no lead in QueryHub — skipped"
        if note not in notes:
            notes.append(note)
    out = []
    for lead in rows:
        if not lead["enabled"]:
            note = (f"'{team_name}' lead {lead['display_name']} is "
                    f"disabled — skipped")
            if note not in notes:
                notes.append(note)
            continue
        out.append(lead)
    return out


def resolve(cur, target_id: int | None = None):
    """(wanted, label, notes) from the model, for one target or for all.

    `wanted` maps each key (lead principal, None, target, database or None)
    to the sorted tuple of databases that the row excludes. Only a
    whole-target row has exclusions.
    """
    notes: list[str] = []
    wanted: dict[tuple, tuple[str, ...]] = {}
    label: dict[tuple, str] = {}

    sql = ("SELECT tt.target_id, tt.team_id, ts.alias, t.display_name AS team_name "
           "  FROM target_team tt "
           "  JOIN team t ON t.id = tt.team_id AND NOT t.is_deleted "
           "  JOIN target_servers ts ON ts.id = tt.target_id AND ts.enabled ")
    args: list = []
    if target_id is not None:
        sql += " WHERE tt.target_id = %s "
        args.append(target_id)
    cur.execute(sql + " ORDER BY t.display_name, ts.alias", args)
    owned = cur.fetchall()

    # Every override database, whatever its team. An override says the
    # database is NOT the target owner's, so the owner's lead never gets it,
    # also when the override team has no lead or is deleted.
    sql = ("SELECT d.target_id, d.database_name "
           "  FROM target_database_team d ")
    args = []
    if target_id is not None:
        sql += " WHERE d.target_id = %s "
        args.append(target_id)
    cur.execute(sql, args)
    excluded: dict[int, set[str]] = {}
    for r in cur.fetchall():
        excluded.setdefault(r["target_id"], set()).add(r["database_name"])

    sql = ("SELECT d.target_id, d.database_name, d.team_id, ts.alias, "
           "       t.display_name AS team_name "
           "  FROM target_database_team d "
           "  JOIN team t ON t.id = d.team_id AND NOT t.is_deleted "
           "  JOIN target_servers ts ON ts.id = d.target_id AND ts.enabled ")
    args = []
    if target_id is not None:
        sql += " WHERE d.target_id = %s "
        args.append(target_id)
    cur.execute(sql + " ORDER BY t.display_name, ts.alias, d.database_name", args)
    overrides = cur.fetchall()

    if not owned and not overrides and target_id is None:
        notes.append("no team owns any enabled target — fill target_team first")

    cache: dict[int, list[dict]] = {}
    for row in owned:
        except_dbs = tuple(sorted(excluded.get(row["target_id"], ())))
        for lead in _leads(cur, cache, row["team_id"], row["team_name"], notes,
                           "targets"):
            # No team in the key: the row admits any requester. Two teams
            # owning one target under the same lead are therefore one row.
            key = (lead["principal_id"], None, row["target_id"], None)
            wanted[key] = except_dbs
            text = (f"{lead['display_name']} ({row['team_name']})"
                    f" @ {row['alias']}, any requester")
            if except_dbs:
                text += ", except " + ", ".join(except_dbs)
            label.setdefault(key, text)

    for row in overrides:
        leads = _leads(cur, cache, row["team_id"], row["team_name"], notes,
                       "databases")
        if not leads:
            note = (f"{row['alias']} / {row['database_name']}: only admins "
                    f"approve, because '{row['team_name']}' has no enabled lead")
            if note not in notes:
                notes.append(note)
        for lead in leads:
            key = (lead["principal_id"], None, row["target_id"],
                   row["database_name"])
            wanted[key] = ()
            label.setdefault(key, f"{lead['display_name']} ({row['team_name']})"
                                  f" @ {row['alias']} / {row['database_name']},"
                                  f" any requester")
    return wanted, label, notes


def ceiling(cur, source: str = SOURCE) -> str:
    """The ceiling that the live rows of `source` carry, or MAX_TIER.

    The script takes `--max-tier`. The screen has no such flag, so it follows
    the last fleet run. Otherwise one owner change could re-tier a target's
    lead to a ceiling that the rest of the fleet does not have.
    """
    cur.execute("SELECT max_tier, count(*) AS n FROM role_assignment "
                " WHERE source = %s AND role = 'approver' "
                "   AND revoked_at IS NULL AND NOT is_deleted "
                " GROUP BY max_tier ORDER BY n DESC, max_tier LIMIT 1", (source,))
    row = cur.fetchone()
    return row["max_tier"] if row and row["max_tier"] in TIERS else MAX_TIER


def _held_elsewhere(cur, source: str, keys) -> set:
    """The keys among `keys` that a live approver row from another source
    already holds. The unique index would refuse a second row for them."""
    if not keys:
        return set()
    cur.execute(
        "SELECT principal_id, scope_target_id, scope_database_name "
        "  FROM role_assignment ra "
        " WHERE role = 'approver' AND scope_team_id IS NULL "
        "   AND revoked_at IS NULL AND NOT is_deleted "
        "   AND source IS DISTINCT FROM %s "
        "   AND EXISTS (SELECT 1 FROM unnest(%s::bigint[], %s::bigint[], %s::text[]) "
        "                 AS k(pid, tid, dbn) "
        "                WHERE k.pid = ra.principal_id "
        "                  AND k.tid = ra.scope_target_id "
        "                  AND k.dbn IS NOT DISTINCT FROM ra.scope_database_name)",
        (source, [k[0] for k in keys], [k[2] for k in keys],
         [k[3] for k in keys]))
    held = {(r["principal_id"], r["scope_target_id"], r["scope_database_name"])
            for r in cur.fetchall()}
    return {k for k in keys if (k[0], k[2], k[3]) in held}


def _live_excluded(row) -> tuple[str, ...]:
    return tuple(sorted(row["excluded_databases"] or ()))


def plan(cur, source: str, max_tier: str, target_id: int | None = None):
    """What to add, revoke and recreate so the live rows match the model.

    With `target_id`, only that target's rows are read and planned. Nothing
    else in the fleet changes, even when other targets have drifted.

    `retier` holds the keys whose live row must be revoked and written again:
    the ceiling changed, or the excluded databases changed. A role row is
    immutable, so both are a revoke-and-recreate. `wanted` maps each key to
    its excluded databases, for `apply`.
    """
    wanted, label, notes = resolve(cur, target_id)
    sql = ("SELECT id, principal_id, scope_team_id, scope_target_id, "
           "       scope_database_name, excluded_databases, max_tier "
           "  FROM role_assignment "
           " WHERE source = %s AND role = 'approver' "
           "   AND revoked_at IS NULL AND NOT is_deleted")
    args: list = [source]
    if target_id is not None:
        sql += " AND scope_target_id = %s"
        args.append(target_id)
    cur.execute(sql, args)
    live = {(r["principal_id"], r["scope_team_id"], r["scope_target_id"],
             r["scope_database_name"]): r
            for r in cur.fetchall()}

    add = sorted(set(wanted) - set(live), key=lambda k: label.get(k, ""))
    held = _held_elsewhere(cur, source, add)
    for key in add:
        if key in held:
            notes.append(f"{label.get(key, key)} — already an approver through "
                         f"a row from another source, left as it is")
    add = [k for k in add if k not in held]
    drop = sorted(set(live) - set(wanted), key=lambda k: tuple(
        "" if x is None else str(x) for x in k))
    # A ceiling or an exclusion list that no longer matches is a
    # revoke-and-recreate, because a role is immutable and
    # `role_assignment_live_uq` would refuse the pair anyway.
    retier = sorted((k for k in set(wanted) & set(live)
                     if live[k]["max_tier"] != max_tier
                     or _live_excluded(live[k]) != wanted[k]),
                    key=lambda k: label.get(k, ""))
    return {"add": add, "drop": drop, "retier": retier,
            "live": live, "label": label, "notes": notes, "wanted": wanted}


def apply(cur, source: str, p, max_tier: str, actor: str) -> None:
    """Write the plan. `actor` is the Slack id of whoever asked, or empty."""
    for key in p["drop"] + p["retier"]:
        cur.execute("UPDATE role_assignment SET revoked_at = NOW(), "
                    "       revoked_by = (SELECT p.id FROM principal p "
                    "         JOIN principal_identity i ON i.principal_id = p.id "
                    "        WHERE i.provider = 'slack' AND i.external_id = %s "
                    "          AND NOT i.is_deleted LIMIT 1) "
                    " WHERE id = %s", (actor, p["live"][key]["id"]))
    for key in p["add"] + p["retier"]:
        pid, team_id, target_id, database = key
        excluded = list(p["wanted"].get(key, ()))
        cur.execute(
            "INSERT INTO role_assignment "
            "  (principal_id, role, scope_team_id, all_teams, scope_target_id, "
            "   all_targets, all_databases, scope_database_name, "
            "   excluded_databases, max_tier, any_tier, reason, source, created_by) "
            "VALUES (%s,'approver',%s,%s,%s,FALSE,%s,%s,%s::text[],%s,FALSE,%s,%s,"
            "        (SELECT p.id FROM principal p "
            "           JOIN principal_identity i ON i.principal_id = p.id "
            "          WHERE i.provider='slack' AND i.external_id = %s "
            "            AND NOT i.is_deleted LIMIT 1))",
            (pid, team_id, team_id is None, target_id, database is None,
             database, excluded, max_tier,
             f"team lead, synced from {source}", source, actor))


def names(cur, keys) -> list[str]:
    """Display names for the principals in `keys`, in key order."""
    pids = [k[0] for k in keys]
    if not pids:
        return []
    cur.execute("SELECT id, display_name FROM principal WHERE id = ANY(%s)",
                (pids,))
    by_id = {r["id"]: r["display_name"] for r in cur.fetchall()}
    return [by_id.get(pid, str(pid)) for pid in pids]


def scope_text(database: str | None, excluded) -> str:
    """How a screen or a script names the database scope of a key: '' for the
    whole target, ' / db' for one database, ', except a, b' for exclusions."""
    if database:
        return f" / {database}"
    if excluded:
        return ", except " + ", ".join(sorted(excluded))
    return ""
