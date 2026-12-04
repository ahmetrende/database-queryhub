#!/usr/bin/env python3
"""Record which team owns which target, from a CSV.

    team,target
    payments-be,orders-db
    payments-be,ledger-db

`team` is `team.name`; `target` is a `target_servers.alias` or its host. The
CSV is the whole interface, for the same reason `import_teams.py` uses one:
whatever knows the ownership is company-specific and stays outside this repo.

WHY THIS EXISTS. A target used to be an independent object — the link to a
team was a hostname string joined at query time, which no screen could show
and nobody could correct. `target_team` makes it a relation; this fills it.

ONE OWNER PER TARGET (migration 229). The owner team owns every database on
the target. A database that belongs to another team is an override in
`target_database_team`, set on the Connections screen. So:

* A target that gets two teams in the CSV is reported and skipped. Its live
  rows stay as they are.
* A target that already has an owner from another source, or a hand-made
  owner of another team, is reported and skipped. The trigger
  `target_team_guard` would refuse the second owner.
* Before a team becomes the owner, its own overrides on that target are
  deleted and reported. An override to the owner team says nothing, and the
  trigger refuses the owner while one exists.

IT GRANTS NOTHING. A row here says who is responsible for a database. What
anyone may read stays in `access_grant`, decided by a person.

IT ONLY OWNS ITS OWN ROWS. `--source` marks them; a link somebody made by
hand (`source IS NULL`) is never touched, which is what makes hand-linking a
target the portal has never heard of a durable thing to do.

    python3 scripts/sync_target_owners.py --csv owns.csv --source pod-sync
    python3 scripts/sync_target_owners.py --csv owns.csv --source pod-sync --apply
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from queryhub import audit, db, ownership  # noqa: E402


def read_csv(path: Path) -> tuple[list[tuple[str, str]], list[str]]:
    pairs: list[tuple[str, str]] = []
    bad: list[str] = []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        cols = {(c or "").strip().lower() for c in (reader.fieldnames or [])}
        for need in ("team", "target"):
            if need not in cols:
                raise SystemExit(f"CSV needs a '{need}' column; found: "
                                 f"{sorted(cols) or 'nothing'}")
        for n, row in enumerate(reader, start=2):
            t, g = (row.get("team") or "").strip(), (row.get("target") or "").strip()
            if not t or not g:
                bad.append(f"line {n}: team={t!r} target={g!r}")
                continue
            pairs.append((t, g))
    return pairs, bad


def plan(cur, source: str, pairs):
    """{"add", "drop", "label", "notes", "overrides"}. `overrides` maps an
    added key to the databases whose same-team override goes first."""
    notes: list[str] = []
    claimed: dict[int, set[tuple[int, int]]] = {}
    label: dict[tuple[int, int], str] = {}
    alias_of: dict[int, str] = {}
    for team_name, target in sorted(set(pairs)):
        cur.execute("SELECT id, display_name FROM team "
                    " WHERE name = %s AND NOT is_deleted", (team_name,))
        team = cur.fetchone()
        if team is None:
            notes.append(f"no team named '{team_name}' — run import_teams first")
            continue
        cur.execute("SELECT id, alias FROM target_servers "
                    " WHERE alias = %s OR lower(host) = lower(%s)", (target, target))
        tgt = cur.fetchone()
        if tgt is None:
            notes.append(f"no target '{target}' (claimed by {team_name})")
            continue
        key = (tgt["id"], team["id"])
        claimed.setdefault(tgt["id"], set()).add(key)
        alias_of[tgt["id"]] = tgt["alias"]
        label[key] = f"{tgt['alias']} → {team['display_name']}"

    # One owner per target. A target with two teams in the CSV is skipped
    # whole: no add and no drop, so its live rows stay as they are.
    skipped: set[int] = set()
    wanted: set[tuple[int, int]] = set()
    for tid, keys in claimed.items():
        if len(keys) > 1:
            skipped.add(tid)
            names = ", ".join(sorted(label[k].split(" → ", 1)[1] for k in keys))
            notes.append(f"{alias_of[tid]} has two teams in the CSV ({names}) — "
                         f"skipped. A target has one owner. Give a database to "
                         f"another team on the Connections screen.")
            continue
        wanted |= keys

    cur.execute("SELECT target_id, team_id FROM target_team WHERE source = %s",
                (source,))
    live = {(r["target_id"], r["team_id"]) for r in cur.fetchall()}
    add = sorted(wanted - live, key=lambda k: label.get(k, ""))
    drop = sorted(k for k in live - wanted if k[0] not in skipped)

    # An owner from another source, or a hand-made owner of another team,
    # would be a second owner. The trigger refuses it, so it is skipped here.
    kept_add = []
    for key in add:
        cur.execute("SELECT tt.team_id, tt.source, t.display_name "
                    "  FROM target_team tt JOIN team t ON t.id = tt.team_id "
                    " WHERE tt.target_id = %s AND tt.team_id <> %s "
                    "   AND tt.source IS DISTINCT FROM %s",
                    (key[0], key[1], source))
        other = cur.fetchone()
        if other is not None:
            origin = (f"the '{other['source']}' sync" if other["source"]
                      else "a person, by hand")
            notes.append(f"{label[key]}: {alias_of[key[0]]} already has an owner, "
                         f"{other['display_name']}, set by {origin} — skipped")
            continue
        kept_add.append(key)

    # Rule 5 of ownership.py: the owner team's own overrides on the target go
    # first, in the same transaction.
    overrides: dict[tuple[int, int], list[str]] = {}
    for key in kept_add:
        cur.execute("SELECT database_name FROM target_database_team "
                    " WHERE target_id = %s AND team_id = %s "
                    " ORDER BY database_name", key)
        dbs = [r["database_name"] for r in cur.fetchall()]
        if dbs:
            overrides[key] = dbs
            notes.append(f"{label[key]}: the override(s) {', '.join(dbs)} of "
                         f"the same team are deleted first")
    return {"add": kept_add, "drop": drop, "label": label, "notes": notes,
            "overrides": overrides}


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", required=True, type=Path)
    ap.add_argument("--source", required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--actor", default="")
    a = ap.parse_args()
    if not a.source.strip():
        raise SystemExit("--source names the rows this owns; it cannot be empty.")

    pairs, bad = read_csv(a.csv)
    for line in bad:
        print(f"  skipped {line}")

    with db.transaction() as cur:
        p = plan(cur, a.source, pairs)
        print(f"\nsource '{a.source}' — {len(set(pairs))} pair(s) in the CSV")
        for k in p["add"]:
            print(f"  +  {p['label'].get(k, k)}")
        for k in p["drop"]:
            print(f"  -  target {k[0]} no longer claimed by team {k[1]}")
        for n in p["notes"]:
            print(f"  !  {n}")
        if not (p["add"] or p["drop"]):
            print("  nothing to change")

        if not a.apply:
            print("\ndry run — nothing written. Re-run with --apply.")
            cur.connection.rollback()
            return 0

        for tid, team_id in p["drop"]:
            ownership.lock(cur, tid)
            cur.execute("DELETE FROM target_team WHERE target_id = %s "
                        "  AND team_id = %s AND source = %s",
                        (tid, team_id, a.source))
        removed = []
        for tid, team_id in p["add"]:
            ownership.lock(cur, tid)
            cur.execute("DELETE FROM target_database_team "
                        " WHERE target_id = %s AND team_id = %s "
                        "RETURNING database_name", (tid, team_id))
            removed += [f"{tid}/{r['database_name']}" for r in cur.fetchall()]
            cur.execute(
                "INSERT INTO target_team (target_id, team_id, source, created_by) "
                "VALUES (%s,%s,%s,"
                "        (SELECT p.id FROM principal p "
                "           JOIN principal_identity i ON i.principal_id = p.id "
                "          WHERE i.provider='slack' AND i.external_id = %s "
                "            AND NOT i.is_deleted LIMIT 1)) "
                "ON CONFLICT DO NOTHING", (tid, team_id, a.source, a.actor))
        audit.log_in(cur, None, a.actor or a.source, a.actor or a.source,
                     "target_owners_synced",
                     {"source": a.source, "csv": str(a.csv),
                      "added": len(p["add"]), "removed": len(p["drop"]),
                      "overridesRemoved": removed, "notes": p["notes"]})
        print("\napplied.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
