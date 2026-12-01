#!/usr/bin/env python3
"""Keep the pod teams in line with the People directory. Run it once a day.

Without --apply it writes nothing. It prints what it would do.

    python3 scripts/sync_people_teams.py
    python3 scripts/sync_people_teams.py --apply

It reads the People API from two environment variables:

    PEOPLE_APP_BASE_URL   the API root
    PEOPLE_APP_API_KEY    sent as the X-API-Key header

`--from-json DIR` reads a saved pull (`people_pod_details.json`) instead, for
a dry run without the key. The rules are in `queryhub.people_sync`:

1. Adds and lead changes apply at once. A lead change also moves the
   lead-approver rows of the targets that the team owns.
2. Removals wait. Every super-admin gets one Slack card per new list.
3. A person whose Slack account is deleted is disabled at once. Grants and
   history stay. More than `people_sync_max_disable` (default 3) in one run
   disables nobody.
4. `people_sync_enabled` off (Admin > People sync): --apply writes nothing
   but one `people_sync_skipped` audit row. A dry run still works.

Exit codes: 0 done, 2 the pull was refused (nothing written).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from queryhub import audit, db  # noqa: E402
from queryhub import people_sync as ps  # noqa: E402


def _print_plan(p: ps.Plan) -> None:
    for t in p.new_teams:
        print(f"  + team   {t['display_name']}  (code {t['code']})")
    for r in p.renames:
        print(f"  ~ team   {r['old']} → {r['new']}")
    for r in p.adds:
        lead = "  (lead)" if r["is_lead"] else ""
        print(f"  + member {r['person']} → {r['team_name']}{lead}")
    for r in p.leads:
        verb = "becomes lead of" if r["is_lead"] else "is no longer lead of"
        print(f"  ~ lead   {r['person']} {verb} {r['team_name']}")
    for r in p.removals:
        where = f", now in {', '.join(r['move_to'])}" if r["move_to"] else ""
        print(f"  - member {r['person']} ← {r['team']}{where}  (waits for approval)")
    if p.adopt:
        print(f"  = {len(p.adopt)} manual membership(s) that People confirms "
              "become People rows. Nothing else changes on them.")
    if p.pod_ids:
        print(f"  = {len(p.pod_ids)} team(s) get the People pod id, to follow a rename.")
    for n in p.notes:
        print(f"  ! {n}")
    if p.unresolved:
        print(f"\n  {len(p.unresolved)} People member(s) have no QueryHub account. "
              "Nothing is created for them:")
        for u in p.unresolved:
            print(f"    {u['pod']}: {u['name']} <{u['email'] or 'no e-mail'}> ({u['why']})")


def _report(p: ps.Plan, result: dict, disabled: list[dict], held: list[dict],
            unknown: int, refused_disable: bool) -> str:
    lines = [":busts_in_silhouette: *People sync*"]
    if p.new_teams:
        lines.append(f"New teams: {', '.join(t['display_name'] for t in p.new_teams)}")
    for r in p.adds:
        lead = " as lead" if r["is_lead"] else ""
        lines.append(f"Added {r['person']} to {r['team_name']}{lead}")
    for r in p.leads:
        verb = "is now lead of" if r["is_lead"] else "is no longer lead of"
        lines.append(f"{r['person']} {verb} {r['team_name']}")
    appr = result.get("approvers") or {}
    if appr.get("added"):
        lines.append(f"New lead approvers: {', '.join(sorted(set(appr['added'])))}")
    if appr.get("revoked"):
        lines.append(f"Lead approvers removed: {', '.join(sorted(set(appr['revoked'])))}")
    for d in disabled:
        lines.append(f":no_entry: Disabled {d['display_name']}: the Slack account is "
                     "deleted. Grants and history stay.")
    if refused_disable:
        lines.append(f":warning: {len(held)} people have a deleted Slack account. That is "
                     f"more than the limit of {ps.max_disable()}, so nobody was disabled: "
                     + ", ".join(h["display_name"] for h in held))
    if unknown:
        lines.append(f"Slack did not answer for {unknown} people. They were not checked.")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="without it, nothing is written")
    ap.add_argument("--from-json", type=Path,
                    help="read a saved pull instead of calling the People API")
    ap.add_argument("--no-slack", action="store_true",
                    help="skip the leaver check, the card and the report")
    a = ap.parse_args()

    if not ps.enabled():
        if a.apply:
            # Off in the admin panel: no pull, no write, one audit row.
            with db.transaction() as cur:
                audit.log_in(cur, None, ps.ACTOR, ps.ACTOR, ps.ACTION_SKIPPED,
                             {"why": f"{ps.ENABLED_KEY} is off"})
            print(f"People sync is off ({ps.ENABLED_KEY}). Nothing written.")
            return 0
        print(f"People sync is off ({ps.ENABLED_KEY}). The daily run writes nothing. "
              "This dry run continues.")

    if a.from_json:
        pods = ps.load_json(a.from_json)
        origin = str(a.from_json)
    else:
        pods = ps.fetch(*ps.api_config())
        origin = "people-api"
    slack = None if a.no_slack else ps.client()

    with db.transaction() as cur:
        problems = ps.check_pull(pods, ps.last_snapshot_people(cur))
        if problems:
            for msg in problems:
                print(f"REFUSED: {msg}")
            if a.apply:
                ps.send_report(slack, ":warning: *People sync* refused the pull and "
                                      "changed nothing. " + " ".join(problems))
            return 2
        state = ps.load_state(cur)
        p = ps.plan(pods, state)
        people = ps.enabled_people(cur)

    print(f"\n{len(pods)} pods, {sum(len(x.members) for x in pods)} members in People "
          f"({origin}); {len(state.teams)} pod teams here")
    _print_plan(p)
    if not (p.changes or p.removals):
        print("  teams: nothing to change")

    deleted: list[dict] = []
    unknown: list[dict] = []
    if slack is not None:
        deleted, unknown = ps.find_leavers(people, slack)
        print(f"\nSlack: {len(people)} enabled people asked, {len(deleted)} deleted, "
              f"{len(unknown)} no answer")
        for d in deleted:
            print(f"  - disable {d['display_name']} ({d['slack_id']})")
    refuse_disable = len(deleted) > ps.max_disable()
    if refuse_disable:
        print(f"  ! more than {ps.max_disable()}: nobody is disabled, the report names them")

    if not a.apply:
        print("\ndry run — nothing written. Re-run with --apply.")
        return 0

    with db.transaction() as cur:
        snap = ps.refresh_snapshot(cur, pods)
        result = ps.apply(cur, p)
        audit.log_in(cur, None, ps.ACTOR, ps.ACTOR, ps.ACTION_RUN, {
            "origin": origin, **snap,
            "teams_added": len(p.new_teams), "members_added": len(p.adds),
            "lead_changes": len(p.leads), "adopted": len(p.adopt),
            "removals_waiting": len(p.removals), "unresolved": len(p.unresolved),
            "approvers": result["approvers"], "notes": p.notes})

    disabled: list[dict] = []
    if deleted and not refuse_disable:
        with db.transaction() as cur:
            # The person can no longer read a DM. The report names them instead.
            cur.execute("SET LOCAL app.auth_dm_suppress = 'on'")
            ps.disable(cur, deleted)
        disabled = deleted

    if p.removals:
        hold_id, new = ps.hold(p.removals)
        held = ps.get_hold(hold_id) or {}
        # A list held by a run without Slack has no card yet: send it now.
        unsent = held.get("status") == "pending" and not held.get("cards")
        if new or unsent:
            sent = ps.send_card(slack, hold_id)
            print(f"\nremovals held as #{hold_id}, card sent to {sent}")
        else:
            print(f"\nremovals held as #{hold_id}: same list as before, no new card")

    if p.new_teams or p.adds or p.leads or disabled or refuse_disable:
        ps.send_report(slack, _report(p, result, disabled, deleted, len(unknown),
                                      refuse_disable))
    print("\napplied.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
