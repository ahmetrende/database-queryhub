"""Pod teams from the People directory, kept current by a daily job.

The People API lists each pod and its members, with a role per member
(`pod_lead` or `pod_member`). QueryHub has a team per pod (`team.source =
'pod-sync'`). `scripts/sync_people_teams.py` runs this module once a day:

1. It refreshes the `pod` / `pod_detail` snapshot from the pull.
2. It plans the team changes, and it applies some of them at once:
   - a member that People lists and the team does not have: added, with
     `team_member.source = 'people'`;
   - a lead flag that People changed: set, then the lead-approver rows of the
     targets that the team owns follow (`owner_approvers`);
   - a manual row that People confirms: adopted, `source` becomes 'people'.
     Nothing else changes on it;
   - a pod that has members in QueryHub but no team yet: created.
3. Removals wait for a super-admin. A person who left a pod loses the grants
   of its team, so the run stores the list in `people_sync_hold` and sends one
   Slack card. Approve removes exactly the rows on the card.
4. A person whose Slack account is deleted has left the company. The run
   disables them at once: the requester and admin rows, and the web sessions.
   Grants, roles, memberships and history stay. Only sign-in stops.

WHAT IT DOES NOT DO, each one deliberate:

* It never creates a person. A People member with no QueryHub account is
  reported. Being in a pod is not a request for access.
* It never touches a row it does not own. It removes only `source = 'people'`
  rows. A manual row that People does not confirm stays, so a person kept in
  an old team on purpose stays there. An `idp` row belongs to the SSO sync.
* It never writes a grant. A team grant reaches a new member because of the
  membership. That is the reason a removal waits for a person.
* It never trusts a thin pull. No pods, no members, or fewer than half of the
  last snapshot's members: the run stops before it writes anything.
* It never reads a missing role as "not a lead". A member with no `pod_role`
  keeps the lead flag they have.
"""
from __future__ import annotations

import json
import logging
import urllib.parse
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import admins, audit, db, local_users, owner_approvers
from . import config as cfg
from . import slack_client

log = logging.getLogger(__name__)

SOURCE = "people"            # team_member.source of the rows this module owns
TEAM_SOURCE = "pod-sync"     # team.source of the pod teams
ACTOR = "people_sync"

MAX_DISABLE_KEY = "people_sync_max_disable"
DEFAULT_MAX_DISABLE = 3

# The daily run reads this switch first. Off: it writes nothing (migration 226).
ENABLED_KEY = "people_sync_enabled"

# The People API, from the environment of the process that calls it.
BASE_URL_ENV = "PEOPLE_APP_BASE_URL"
API_KEY_ENV = "PEOPLE_APP_API_KEY"

# A pull with fewer members than this share of the last snapshot is refused.
MIN_SHARE = 0.5

_PODS_PATH = "/api/people_api/idp/pods"
_PAGE = 100

ACTION_ADDED = "team_member_people_added"
ACTION_LEAD = "team_member_people_lead_changed"
ACTION_REMOVED = "team_member_people_removed"
ACTION_DISABLED = "people_sync_user_disabled"
ACTION_RUN = "people_sync_run"
ACTION_SKIPPED = "people_sync_skipped"
ACTION_ENABLED_SET = "people_sync_enabled_set"
ACTION_DRY_RUN = "people_sync_dry_run"
ACTION_HELD = "people_sync_removals_held"

# The audit rows that the admin panel lists as the history of the sync.
HISTORY_ACTIONS = (
    ACTION_RUN, ACTION_SKIPPED, ACTION_ENABLED_SET, ACTION_DRY_RUN, ACTION_DISABLED,
    ACTION_HELD, "people_sync_hold_approved", "people_sync_hold_rejected",
    "people_sync_leavers_disabled",
)


# ---------------------------------------------------------------------------
# The pull
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Member:
    email: str
    name: str
    lead: bool | None          # None: People gave no role


@dataclass(frozen=True)
class Pod:
    id: str
    name: str
    members: tuple[Member, ...]


def _lead_of(role: Any) -> bool | None:
    if role == "pod_lead":
        return True
    if role == "pod_member":
        return False
    return None


def parse_pod(pod: dict, items: Iterable[dict]) -> Pod:
    """One pod from the API's detail answer: the `pod` object and its items."""
    members = []
    for m in items:
        email = (m.get("work_email") or "").strip().lower()
        name = (m.get("full_name") or "").strip() or email
        members.append(Member(email, name, _lead_of(m.get("pod_role"))))
    members.sort(key=lambda m: (m.name, m.email))
    return Pod(str(pod["id"]), str(pod["name"]).strip(), tuple(members))


def _get(base_url: str, api_key: str, path: str, params: dict, timeout: int) -> dict:
    url = base_url.rstrip("/") + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url, headers={"X-API-Key": api_key, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 -- https from config
        body: dict = json.loads(resp.read())
    return body


def _paged(base_url: str, api_key: str, path: str, timeout: int) -> tuple[dict, list[dict]]:
    """Every item of a paged People answer. Returns (the first page's data, items)."""
    items: list[dict] = []
    first: dict = {}
    offset = 0
    while True:
        data = _get(base_url, api_key, path,
                    {"limit": _PAGE, "offset": offset}, timeout).get("data") or {}
        first = first or data
        page = data.get("items") or []
        items.extend(page)
        total = int(data.get("total") or 0)
        offset += len(page)
        if not page or offset >= total:
            return first, items


def fetch(base_url: str, api_key: str, timeout: int = 20) -> list[Pod]:
    """Every pod and its members, from the People API."""
    if not base_url or not api_key:
        raise ValueError("The People API URL or key is missing.")
    _, pods = _paged(base_url, api_key, _PODS_PATH, timeout)
    out = []
    for p in pods:
        data, members = _paged(base_url, api_key, f"{_PODS_PATH}/{p['id']}", timeout)
        out.append(parse_pod(data.get("pod") or p, members))
    return sorted(out, key=lambda p: p.name)


def load_json(path: Path) -> list[Pod]:
    """A saved pull: `people_pod_details.json`, keyed by pod id, each value
    `{pod, detail, members}`. A directory means that file in it."""
    if path.is_dir():
        path = path / "people_pod_details.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    return sorted((parse_pod(v["pod"], v["members"]) for v in raw.values()),
                  key=lambda p: p.name)


def check_pull(pods: list[Pod], last_people: int) -> list[str]:
    """Reasons to refuse a pull, or an empty list."""
    people = sum(len(p.members) for p in pods)
    problems = []
    if not pods:
        problems.append("People returned no pods.")
    elif people == 0:
        problems.append("People returned pods with no members.")
    elif last_people and people < last_people * MIN_SHARE:
        problems.append(f"People returned {people} members. The last snapshot had "
                        f"{last_people}. Less than half is not trusted.")
    return problems


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------

@dataclass
class State:
    """What QueryHub has now, read once per run."""
    teams: list[dict]                       # id, name, display_name, attributes
    members: dict[int, dict[int, dict]]     # team id -> principal id -> row
    people: dict[str, dict]                 # lower email -> id, name, enabled, slack_id
    ambiguous: set[str] = field(default_factory=set)
    codes: set[str] = field(default_factory=set)   # every live team.name


@dataclass
class Plan:
    new_teams: list[dict] = field(default_factory=list)    # code, display_name, pod_id
    renames: list[dict] = field(default_factory=list)      # team_id, old, new
    pod_ids: list[dict] = field(default_factory=list)      # team_id, pod_id
    adopt: list[dict] = field(default_factory=list)        # team_id, principal_id, ...
    adds: list[dict] = field(default_factory=list)         # team (id or code), principal_id, is_lead
    leads: list[dict] = field(default_factory=list)        # team_id, principal_id, is_lead
    removals: list[dict] = field(default_factory=list)     # team_id, principal_id, move_to
    unresolved: list[dict] = field(default_factory=list)   # pod, name, email
    notes: list[str] = field(default_factory=list)

    @property
    def changes(self) -> int:
        return (len(self.new_teams) + len(self.renames) + len(self.adds)
                + len(self.leads) + len(self.adopt) + len(self.pod_ids))


def team_code(name: str) -> str:
    """The code of a new pod team: the name in lower case, spaces as '-'.
    The pod-sync import used the same rule, so 'QA - CUS' is 'qa---cus'."""
    return "-".join(name.strip().lower().split(" "))


def load_state(cur) -> State:
    cur.execute(
        "SELECT id, name, display_name, attributes FROM team "
        " WHERE source = %s AND NOT is_deleted ORDER BY id", (TEAM_SOURCE,))
    teams = [dict(r) for r in cur.fetchall()]
    members: dict[int, dict[int, dict]] = {t["id"]: {} for t in teams}
    if teams:
        cur.execute(
            "SELECT team_id, principal_id, is_lead, source FROM team_member "
            " WHERE team_id = ANY(%s) AND NOT is_deleted", ([t["id"] for t in teams],))
        for r in cur.fetchall():
            members[r["team_id"]][r["principal_id"]] = dict(r)
    cur.execute(
        "SELECT p.id, lower(btrim(p.email)) AS email, p.display_name, p.enabled, "
        "       (SELECT i.external_id FROM principal_identity i "
        "         WHERE i.principal_id = p.id AND i.provider = 'slack' "
        "           AND NOT i.is_deleted LIMIT 1) AS slack_id "
        "  FROM principal p "
        " WHERE NOT p.is_deleted AND p.kind = 'person' "
        "   AND p.email IS NOT NULL AND btrim(p.email) <> ''")
    people: dict[str, dict] = {}
    ambiguous: set[str] = set()
    for r in cur.fetchall():
        if r["email"] in people:
            ambiguous.add(r["email"])
        people[r["email"]] = dict(r)
    for email in ambiguous:
        people.pop(email, None)
    cur.execute("SELECT name FROM team WHERE NOT is_deleted")
    codes = {r["name"] for r in cur.fetchall()}
    return State(teams, members, people, ambiguous, codes)


def _match(pods: list[Pod], teams: list[dict]) -> tuple[dict[str, dict], list[dict]]:
    """Pod id -> team. A team carries the People pod id after its first run;
    before that, the display name decides. Returns (matched, teams with no pod)."""
    by_pod_id = {}
    for t in teams:
        pid = (t.get("attributes") or {}).get("people_pod_id")
        if pid:
            by_pod_id[str(pid)] = t
    by_name = {t["display_name"]: t for t in teams}
    matched: dict[str, dict] = {}
    used: set[int] = set()
    for pod in pods:
        team = by_pod_id.get(pod.id)
        if team is None:
            cand = by_name.get(pod.name)
            if cand is not None and not (cand.get("attributes") or {}).get("people_pod_id"):
                team = cand
        if team is not None and team["id"] not in used:
            matched[pod.id] = team
            used.add(team["id"])
    return matched, [t for t in teams if t["id"] not in used]


def plan(pods: list[Pod], state: State) -> Plan:
    """What to change. Pure: it reads only its arguments."""
    p = Plan()
    matched, orphans = _match(pods, state.teams)
    by_pid = {r["id"]: r for r in state.people.values()}

    # Who People puts where, among the people QueryHub knows.
    want: dict[str, dict[int, bool | None]] = {}       # pod id -> principal -> lead
    pod_names_of: dict[int, list[str]] = {}            # principal -> pod names
    for pod in pods:
        want[pod.id] = {}
        for m in pod.members:
            person = state.people.get(m.email) if m.email else None
            if person is None:
                why = ("two accounts share this address" if m.email in state.ambiguous
                       else "no QueryHub account")
                p.unresolved.append({"pod": pod.name, "name": m.name,
                                     "email": m.email, "why": why})
                continue
            pid = person["id"]
            seen = want[pod.id]
            seen[pid] = _merge_lead(seen[pid], m.lead) if pid in seen else m.lead
            if pod.name not in pod_names_of.get(pid, []):
                pod_names_of.setdefault(pid, []).append(pod.name)

    def person_label(pid: int) -> dict:
        r = by_pid.get(pid)
        if r is None:
            return {"person": str(pid), "slack_id": None, "enabled": True}
        return {"person": r["display_name"], "slack_id": r["slack_id"],
                "enabled": r["enabled"]}

    for pod in pods:
        team = matched.get(pod.id)
        wanted = want[pod.id]
        if team is None:
            if not wanted:
                continue                  # nobody here belongs to it: no team yet
            code = team_code(pod.name)
            if code in state.codes:
                p.notes.append(f"pod '{pod.name}' needs a team, but the code '{code}' "
                               "is taken by another team. Skipped.")
                continue
            p.new_teams.append({"code": code, "display_name": pod.name, "pod_id": pod.id})
            for pid, lead in sorted(wanted.items()):
                p.adds.append({"team": code, "team_name": pod.name, "principal_id": pid,
                               "is_lead": bool(lead), **person_label(pid)})
            continue

        tid = team["id"]
        if not (team.get("attributes") or {}).get("people_pod_id"):
            p.pod_ids.append({"team_id": tid, "pod_id": pod.id})
        if team["display_name"] != pod.name:
            p.renames.append({"team_id": tid, "old": team["display_name"], "new": pod.name})
        have = state.members.get(tid, {})
        for pid, lead in sorted(wanted.items()):
            row = have.get(pid)
            base = {"team_id": tid, "team_name": pod.name, "principal_id": pid,
                    **person_label(pid)}
            if row is None:
                p.adds.append({**base, "team": tid, "is_lead": bool(lead)})
                continue
            if row["source"] == "idp":
                continue                  # the SSO sync's row: not ours to edit
            if row["source"] == "manual":
                p.adopt.append(base)
            if lead is not None and bool(row["is_lead"]) != lead:
                p.leads.append({**base, "is_lead": lead})
        for pid, row in sorted(have.items()):
            if row["source"] != SOURCE or pid in wanted:
                continue
            _removal(p, tid, pod.name, pid, row, person_label(pid), pod_names_of)

    for team in orphans:
        rows = state.members.get(team["id"], {})
        ours = {pid: r for pid, r in rows.items() if r["source"] == SOURCE}
        p.notes.append(f"team '{team['display_name']}' has no pod in People. "
                       f"{len(ours)} of its {len(rows)} member(s) came from People "
                       "and wait for approval to go.")
        for pid, row in sorted(ours.items()):
            _removal(p, team["id"], team["display_name"], pid, row,
                     person_label(pid), pod_names_of)
    return p


def _merge_lead(a: bool | None, b: bool | None) -> bool | None:
    """One person listed twice in one pod: a lead row wins, and a known role
    beats a missing one."""
    if a is True or b is True:
        return True
    if a is False or b is False:
        return False
    return None


def _removal(p: Plan, tid: int, team_name: str, pid: int, row: dict,
             who: dict, pod_names_of: dict[int, list[str]]) -> None:
    if not who["enabled"]:
        # A disabled person keeps their memberships, like their grants.
        p.notes.append(f"{who['person']} is not in '{team_name}' in People, but is "
                       "disabled. The membership stays.")
        return
    p.removals.append({"team_id": tid, "team": team_name, "principal_id": pid,
                       "person": who["person"], "slack_id": who["slack_id"],
                       "was_lead": bool(row["is_lead"]),
                       "move_to": sorted(pod_names_of.get(pid, []))})


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------

def last_snapshot_people(cur) -> int:
    cur.execute("SELECT count(*) AS n FROM pod_detail")
    row = cur.fetchone()
    return int(row["n"]) if row else 0


def refresh_snapshot(cur, pods: list[Pod]) -> dict:
    """Replace `pod` / `pod_detail` with the pull. The fields that come from
    other sources (slug, org, product, board, open work) are carried over from
    the row of the pod with the same name. Lead fields come from People; where
    People gives no role, the old value stays."""
    cur.execute("SELECT * FROM pod")
    old = {r["name"]: r for r in cur.fetchall()}
    cur.execute("SELECT pod_name, lower(email) AS email, lead_status FROM pod_detail")
    old_status = {(r["pod_name"], r["email"] or ""): r["lead_status"] for r in cur.fetchall()}
    cur.execute("DELETE FROM pod_detail")
    cur.execute("DELETE FROM pod")
    rows = 0
    for pod in pods:
        o = old.get(pod.name) or {}
        leads = [m.name for m in pod.members if m.lead]
        known = any(m.lead is not None for m in pod.members)
        lead_name = ", ".join(sorted(leads)) if known else o.get("lead_name")
        cur.execute(
            "INSERT INTO pod (slug, name, org, product, kanban_board, plan_boards, "
            "                 open_work, member_count, lead_name) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (o.get("slug"), pod.name, o.get("org"), o.get("product"),
             o.get("kanban_board"), o.get("plan_boards"), o.get("open_work"),
             len(pod.members), lead_name or None))
        for m in pod.members:
            if m.lead is None:
                status = old_status.get((pod.name, m.email), "unknown")
            else:
                status = "yes" if m.lead else "no"
            cur.execute(
                "INSERT INTO pod_detail (pod_name, pod_slug, person_name, email, lead_status) "
                "VALUES (%s,%s,%s,%s,%s)",
                (pod.name, o.get("slug"), m.name, m.email or None, status))
            rows += 1
    return {"pods_before": len(old), "pods_after": len(pods), "people_after": rows}


def apply(cur, p: Plan, actor: str = ACTOR) -> dict:
    """Write the parts of the plan that need no approval, with one audit row
    per access change. Returns the teams whose lead changed and what the
    lead-approver rows did."""
    team_ids: dict[str | int, int] = {}
    for t in p.new_teams:
        cur.execute(
            "INSERT INTO team (name, display_name, source, external_id, attributes) "
            "VALUES (%s,%s,%s,%s,%s::jsonb) RETURNING id",
            (t["code"], t["display_name"], TEAM_SOURCE, t["code"],
             json.dumps({"people_pod_id": t["pod_id"]})))
        team_ids[t["code"]] = cur.fetchone()["id"]
    for r in p.pod_ids:
        cur.execute("UPDATE team SET attributes = attributes || %s::jsonb, "
                    "       updated_at = now() WHERE id = %s",
                    (json.dumps({"people_pod_id": r["pod_id"]}), r["team_id"]))
    for r in p.renames:
        cur.execute("UPDATE team SET display_name = %s, updated_at = now() "
                    " WHERE id = %s", (r["new"], r["team_id"]))
    for r in p.adopt:
        cur.execute("UPDATE team_member SET source = %s, updated_at = now() "
                    " WHERE team_id = %s AND principal_id = %s "
                    "   AND source = 'manual' AND NOT is_deleted",
                    (SOURCE, r["team_id"], r["principal_id"]))
    lead_teams: set[int] = set()
    gained: set[int] = set()
    lost: set[int] = set()
    for r in p.adds:
        tid = team_ids.get(r["team"], r["team"])
        # `team_member_uq` is partial. The conflict target repeats its predicate.
        cur.execute(
            "INSERT INTO team_member (team_id, principal_id, is_lead, source) "
            "VALUES (%s,%s,%s,%s) "
            "ON CONFLICT (team_id, principal_id) WHERE NOT is_deleted DO NOTHING "
            "RETURNING id", (tid, r["principal_id"], r["is_lead"], SOURCE))
        if cur.fetchone() is None:
            continue
        if r["is_lead"]:
            lead_teams.add(int(tid))
            gained.add(r["principal_id"])
        audit.log_in(cur, None, actor, actor, ACTION_ADDED,
                     {"team_id": tid, "team": r["team_name"], "principal_id": r["principal_id"],
                      "person": r["person"], "is_lead": r["is_lead"]})
    for r in p.leads:
        cur.execute("UPDATE team_member SET is_lead = %s, updated_at = now() "
                    " WHERE team_id = %s AND principal_id = %s AND NOT is_deleted",
                    (r["is_lead"], r["team_id"], r["principal_id"]))
        lead_teams.add(int(r["team_id"]))
        (gained if r["is_lead"] else lost).add(r["principal_id"])
        audit.log_in(cur, None, actor, actor, ACTION_LEAD,
                     {"team_id": r["team_id"], "team": r["team_name"],
                      "principal_id": r["principal_id"], "person": r["person"],
                      "is_lead": r["is_lead"]})
    approvers = sync_lead_approvers(cur, lead_teams, gained, lost, "")
    return {"lead_teams": sorted(lead_teams), "approvers": approvers}


def sync_lead_approvers(cur, team_ids: Iterable[int], gained: set[int],
                        lost: set[int], actor: str) -> dict:
    """Make the lead-approver rows of the targets these teams own follow the
    lead flags that just changed. A new lead gets the rows. A person who lost
    the flag loses them, unless another owning team still names them lead.
    Every other difference on the same target is reported and left alone,
    because a person decides it.

    A team owns a target (`target_team`) or single databases on a target
    (`target_database_team`, migration 229). Both kinds of target are read,
    so a new lead of an override team gets the rows for those databases."""
    ids = sorted(set(team_ids))
    out: dict[str, list[str]] = {"added": [], "revoked": [], "left": []}
    if not ids:
        return out
    cur.execute("SELECT target_id FROM target_team WHERE team_id = ANY(%s) "
                " UNION "
                "SELECT target_id FROM target_database_team WHERE team_id = ANY(%s) "
                " ORDER BY target_id", (ids, ids))
    targets = [r["target_id"] for r in cur.fetchall()]
    tier = owner_approvers.ceiling(cur)
    for target_id in targets:
        full = owner_approvers.plan(cur, owner_approvers.SOURCE, tier, target_id=target_id)
        add = [k for k in full["add"] if k[0] in gained]
        drop = [k for k in full["drop"] if k[0] in lost]
        left = [k for k in full["add"] + full["drop"] + full["retier"]
                if k not in add and k not in drop]
        owner_approvers.apply(cur, owner_approvers.SOURCE,
                              {**full, "add": add, "drop": drop, "retier": []}, tier, actor)
        out["added"] += owner_approvers.names(cur, add)
        out["revoked"] += owner_approvers.names(cur, drop)
        out["left"] += [f"{n} @ target {target_id}"
                        for n in owner_approvers.names(cur, left)]
    return out


# ---------------------------------------------------------------------------
# Leavers
# ---------------------------------------------------------------------------

def max_disable() -> int:
    try:
        n = cfg.get_int(MAX_DISABLE_KEY, DEFAULT_MAX_DISABLE)
    except (TypeError, ValueError):
        return DEFAULT_MAX_DISABLE
    return n if n >= 0 else DEFAULT_MAX_DISABLE


def slack_state(client, slack_id: str) -> str:
    """'active', 'deleted', or 'unknown'. Only `deleted: true` is proof that a
    person left. A missing or hidden account, a timeout or a rate limit proves
    nothing, so each of them is 'unknown'."""
    try:
        info = client.users_info(user=slack_id)
    except Exception as e:  # noqa: BLE001 -- nothing about the person
        try:
            code = e.response.get("error")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            code = None
        log.warning("users.info for %s failed: %s", slack_id, code or type(e).__name__)
        return "unknown"
    user = info.get("user") or {}
    return "deleted" if user.get("deleted") else "active"


def enabled_people(cur) -> list[dict]:
    """Every enabled person with a Slack identity: who the leaver check asks about."""
    cur.execute(
        "SELECT p.id, p.display_name, i.external_id AS slack_id "
        "  FROM principal p "
        "  JOIN principal_identity i ON i.principal_id = p.id "
        "   AND i.provider = 'slack' AND NOT i.is_deleted "
        " WHERE p.enabled AND NOT p.is_deleted AND p.kind = 'person' "
        " ORDER BY p.display_name")
    return [dict(r) for r in cur.fetchall()]


def find_leavers(people: list[dict], client) -> tuple[list[dict], list[dict]]:
    """(deleted, unknown) among `people`, asking Slack about each one."""
    deleted, unknown = [], []
    for person in people:
        state = slack_state(client, person["slack_id"])
        if state == "deleted":
            deleted.append(person)
        elif state == "unknown":
            unknown.append(person)
    return deleted, unknown


def disable(cur, leavers: list[dict], actor: str = ACTOR) -> int:
    """Disable each leaver. The caller suppresses the auth DMs: the person
    can no longer read them. Returns how many web sessions ended."""
    from .web import sessions
    ended = 0
    for person in leavers:
        sid = person["slack_id"]
        cur.execute("UPDATE requesters SET enabled = FALSE WHERE slack_user_id = %s", (sid,))
        cur.execute("UPDATE admins SET enabled = FALSE WHERE slack_user_id = %s", (sid,))
        # The mirror sets principal.enabled from the rows above. A person with
        # no legacy row has only this one.
        cur.execute("UPDATE principal SET enabled = FALSE, updated_at = now() "
                    " WHERE id = %s AND enabled", (person["id"],))
        n = sessions.revoke_user_in(cur, sid, "people_sync: Slack account deleted")
        ended += n
        audit.log_in(cur, None, actor, actor, ACTION_DISABLED,
                     {"principal_id": person["id"], "slack_id": sid,
                      "person": person["display_name"], "web_sessions_ended": n,
                      "why": "Slack account deleted"})
    return ended


# ---------------------------------------------------------------------------
# Removals wait for a super-admin
# ---------------------------------------------------------------------------

class HoldDecisionRefused(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.message, self.status = message, status


def removal_key(removals: list[dict]) -> list[str]:
    return sorted(f"{r['team_id']}:{r['principal_id']}" for r in removals)


def hold(removals: list[dict]) -> tuple[int, bool]:
    """Record a removal list. Returns (hold id, new). The same list as an open
    or rejected hold is that hold: no second card. A different list replaces
    the open one."""
    key = removal_key(removals)
    with db.transaction() as cur:
        cur.execute(
            "SELECT id FROM people_sync_hold "
            " WHERE status IN ('pending', 'rejected') AND key = %s::text[] "
            " ORDER BY id DESC LIMIT 1", (key,))
        row = cur.fetchone()
        if row is not None:
            cur.execute("UPDATE people_sync_hold SET last_held_at = NOW() WHERE id = %s",
                        (row["id"],))
            return int(row["id"]), False
        cur.execute("UPDATE people_sync_hold SET status = 'superseded' "
                    " WHERE status = 'pending'")
        cur.execute("INSERT INTO people_sync_hold (removals, key) VALUES (%s::jsonb, %s) "
                    "RETURNING id",
                    (json.dumps(sorted(removals, key=lambda r: (r["team"], r["person"]))), key))
        hid = int(cur.fetchone()["id"])
        audit.log_in(cur, None, ACTOR, ACTOR, ACTION_HELD,
                     {"hold_id": hid, "removals": len(removals)})
    return hid, True


def get_hold(hold_id: int) -> dict | None:
    return db.fetch_one(
        "SELECT id, removals, key, status, cards, decided_by_slack_id, decided_at, "
        "       applied_at, applied_count "
        "  FROM people_sync_hold WHERE id = %s", (hold_id,))


def decide(hold_id: int, *, approve: bool, actor_id: str, actor_name: str | None) -> dict:
    """Approve or reject a held removal list. Only a super-admin may.

    Approve removes the rows on the card in the same transaction: each one
    only while it is still live and still carries `source = 'people'`. A lead
    who goes also stops approving for the team's targets."""
    if not admins.is_super_admin(actor_id):
        raise HoldDecisionRefused("Super-admin access required.", 403)
    status = "approved" if approve else "rejected"
    with db.transaction() as cur:
        cur.execute(
            "UPDATE people_sync_hold SET status = %s, decided_by_slack_id = %s, "
            "       decided_by_name = %s, decided_at = NOW() "
            " WHERE id = %s AND status = 'pending' "
            "RETURNING id, removals, cards, status", (status, actor_id, actor_name, hold_id))
        row = cur.fetchone()
        if row is not None:
            row = dict(row)
            applied = 0
            if approve:
                applied = _remove(cur, row["removals"], actor_id, actor_name)
                cur.execute("UPDATE people_sync_hold SET applied_at = NOW(), "
                            "       applied_count = %s WHERE id = %s", (applied, hold_id))
            row["applied_count"] = applied
            audit.log_in(cur, None, actor_id, actor_name, f"people_sync_hold_{status}",
                         {"hold_id": hold_id, "removals": len(row["removals"]),
                          "applied": applied})
    if row is None:
        current = get_hold(hold_id)
        if current is None:
            raise HoldDecisionRefused("No such request.", 404)
        raise HoldDecisionRefused(f"Already {current['status']}.")
    return row


def _remove(cur, removals: list[dict], actor_id: str, actor_name: str | None) -> int:
    done = 0
    lead_teams: set[int] = set()
    leads: set[int] = set()
    for r in removals:
        cur.execute(
            "UPDATE team_member SET is_deleted = TRUE, deleted_at = now(), "
            "       updated_at = now() "
            " WHERE team_id = %s AND principal_id = %s AND source = %s "
            "   AND NOT is_deleted RETURNING is_lead",
            (r["team_id"], r["principal_id"], SOURCE))
        gone = cur.fetchone()
        if gone is None:
            continue
        done += 1
        if gone["is_lead"]:
            lead_teams.add(int(r["team_id"]))
            leads.add(int(r["principal_id"]))
        audit.log_in(cur, None, actor_id, actor_name, ACTION_REMOVED,
                     {"team_id": r["team_id"], "team": r["team"],
                      "principal_id": r["principal_id"], "person": r["person"],
                      "move_to": r.get("move_to") or []})
    # A lead who left the team stops approving for its targets.
    sync_lead_approvers(cur, lead_teams, set(), leads, actor_id)
    return done


# ---------------------------------------------------------------------------
# Slack
# ---------------------------------------------------------------------------

def client():
    """A Slack client, or None when Slack is not configured."""
    if not cfg.ENV.slack_enabled:
        return None
    from slack_sdk.http_retry.builtin_handlers import RateLimitErrorRetryHandler
    c = slack_client.make(token=cfg.ENV.slack_bot_token, timeout=10)
    c.retry_handlers.append(RateLimitErrorRetryHandler(max_retry_count=3))
    return c


def super_admins() -> list[str]:
    return [a["slack_user_id"] for a in admins.list_active()
            if admins.is_super_admin(a["slack_user_id"])]


def send_card(slack, hold_id: int) -> int:
    """DM every super-admin the approve / reject card. Returns how many got it."""
    row = get_hold(hold_id)
    if slack is None or row is None:
        return 0
    from .slack_app import notifications, people_sync_card
    blocks, text = people_sync_card.blocks(row), people_sync_card.fallback(row)
    cards = []
    for uid in filter(local_users.has_slack, super_admins()):
        try:
            channel = slack.conversations_open(users=uid)["channel"]["id"]
            posted = notifications._post(slack, channel=channel, text=text, blocks=blocks)
            cards.append({"user": uid, "channel": channel, "ts": posted["ts"]})
        except Exception:
            log.exception("people sync hold %s: card to %s failed", hold_id, uid)
    db.execute("UPDATE people_sync_hold SET cards = cards || %s::jsonb WHERE id = %s",
               (json.dumps(cards), hold_id))
    return len(cards)


def send_report(slack, text: str) -> int:
    """DM every super-admin a plain report. Returns how many got it."""
    if slack is None:
        return 0
    from .slack_app import notifications
    sent = 0
    for uid in filter(local_users.has_slack, super_admins()):
        try:
            channel = slack.conversations_open(users=uid)["channel"]["id"]
            notifications._post(slack, channel=channel, text=text)
            sent += 1
        except Exception:
            log.exception("people sync report to %s failed", uid)
    return sent


def close_cards(slack, cards: list[dict], text: str,
                skip: tuple[str, str] | None = None) -> int:
    """Replace the buttons of each card with one status line. `skip` is a
    (channel, ts) pair that the caller already closed. Best effort: a card that
    cannot be edited does not undo a decision that is already recorded.
    Returns how many cards changed."""
    if slack is None:
        return 0
    from .slack_app import notifications
    done = 0
    for card in cards or []:
        where = (card.get("channel"), card.get("ts"))
        if skip is not None and where == skip:
            continue
        try:
            notifications._update(
                slack, channel=where[0], ts=where[1], text=text,
                blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": text}}])
            done += 1
        except Exception:
            log.exception("people sync card %s: update failed", where)
    return done


# ---------------------------------------------------------------------------
# The admin panel (web): state, history and a dry run
# ---------------------------------------------------------------------------

def enabled() -> bool:
    """The switch of the daily run. A missing key means on."""
    return cfg.get_bool(ENABLED_KEY, True)


def api_config() -> tuple[str, str]:
    """(base URL, key) of the People API from this process's environment."""
    import os
    return os.environ.get(BASE_URL_ENV, "").strip(), os.environ.get(API_KEY_ENV, "").strip()


def _iso(ts) -> str | None:
    return ts.isoformat() if ts is not None else None


def _details(row: dict) -> dict:
    d = row.get("details")
    if isinstance(d, str):
        try:
            d = json.loads(d)
        except ValueError:
            d = {}
    return d if isinstance(d, dict) else {}


def _last_run(row: dict | None) -> dict | None:
    if row is None:
        return None
    d = _details(row)
    return {"at": _iso(row["created_at"]), "origin": d.get("origin"),
            "pods": d.get("pods_after"), "people": d.get("people_after"),
            "teamsAdded": d.get("teams_added", 0), "membersAdded": d.get("members_added", 0),
            "leadChanges": d.get("lead_changes", 0), "adopted": d.get("adopted", 0),
            "removalsWaiting": d.get("removals_waiting", 0),
            "unresolved": d.get("unresolved", 0), "notes": d.get("notes") or []}


def _hold_view(row: dict | None) -> dict | None:
    if row is None:
        return None
    removals = row["removals"]
    if isinstance(removals, str):
        removals = json.loads(removals)
    cards = row.get("cards") or []
    if isinstance(cards, str):
        cards = json.loads(cards)
    return {"id": int(row["id"]), "firstHeldAt": _iso(row.get("first_held_at")),
            "lastHeldAt": _iso(row.get("last_held_at")), "cards": len(cards),
            "removals": [{"teamId": r.get("team_id"), "team": r.get("team"),
                          "personId": r.get("principal_id"), "person": r.get("person"),
                          "slackId": r.get("slack_id"), "wasLead": bool(r.get("was_lead")),
                          "moveTo": r.get("move_to") or []} for r in removals]}


def status(history: int = 15) -> dict:
    """What the admin panel shows: the switch, the last run, the removal list
    that waits for a super-admin, and the latest sync rows of the audit log.
    It reads only QueryHub's own database."""
    run = db.fetch_one(
        "SELECT created_at, details FROM audit_log WHERE action = %s "
        " ORDER BY id DESC LIMIT 1", (ACTION_RUN,))
    switch = db.fetch_one(
        "SELECT actor_slack_id, actor_name, created_at FROM audit_log "
        " WHERE action = %s ORDER BY id DESC LIMIT 1", (ACTION_ENABLED_SET,))
    pending = db.fetch_one(
        "SELECT id, removals, cards, first_held_at, last_held_at "
        "  FROM people_sync_hold WHERE status = 'pending' ORDER BY id DESC LIMIT 1")
    rows = db.fetch_all(
        "SELECT id, actor_slack_id, actor_name, action, details, created_at "
        "  FROM audit_log WHERE action = ANY(%s) ORDER BY id DESC LIMIT %s",
        (list(HISTORY_ACTIONS), history))
    base_url, key = api_config()
    return {
        "enabled": enabled(),
        "switchedBy": (switch["actor_name"] or switch["actor_slack_id"]) if switch else None,
        "switchedAt": _iso(switch["created_at"]) if switch else None,
        "configured": bool(base_url and key),
        "maxDisable": max_disable(),
        "lastRun": _last_run(run),
        "hold": _hold_view(pending),
        "history": [{"id": int(r["id"]), "at": _iso(r["created_at"]), "action": r["action"],
                     "actor": r["actor_name"] or r["actor_slack_id"],
                     "details": _details(r)} for r in rows],
    }


def dry_run(pods: list[Pod], slack) -> dict:
    """What the daily run would do with this pull, written nowhere.

    The same steps as the script: the pull check, the plan and the Slack
    leaver check. `slack` None skips the leaver check."""
    with db.transaction() as cur:
        problems = check_pull(pods, last_snapshot_people(cur))
        state = load_state(cur) if not problems else None
        people = enabled_people(cur) if not problems else []
    out: dict[str, Any] = {
        "pods": len(pods), "people": sum(len(p.members) for p in pods),
        "teams": len(state.teams) if state else 0, "refused": problems,
        "newTeams": [], "renames": [], "adds": [], "leads": [], "removals": [],
        "adopted": 0, "podIds": 0, "notes": [], "unresolved": [],
        "slack": {"checked": False, "asked": 0, "deleted": [], "unknown": 0},
        "maxDisable": max_disable(), "disableRefused": False,
    }
    if problems or state is None:
        return out
    p = plan(pods, state)
    out.update({
        "newTeams": [{"name": t["display_name"], "code": t["code"]} for t in p.new_teams],
        "renames": [{"old": r["old"], "new": r["new"]} for r in p.renames],
        "adds": [{"person": r["person"], "team": r["team_name"], "lead": bool(r["is_lead"])}
                 for r in p.adds],
        "leads": [{"person": r["person"], "team": r["team_name"], "lead": bool(r["is_lead"])}
                  for r in p.leads],
        "removals": [{"person": r["person"], "team": r["team"], "wasLead": r["was_lead"],
                      "moveTo": r["move_to"]} for r in p.removals],
        "adopted": len(p.adopt), "podIds": len(p.pod_ids), "notes": list(p.notes),
        "unresolved": [{"pod": u["pod"], "name": u["name"], "email": u["email"],
                        "why": u["why"]} for u in p.unresolved],
    })
    if slack is not None:
        deleted, unknown = find_leavers(people, slack)
        out["slack"] = {"checked": True, "asked": len(people),
                        "deleted": [d["display_name"] for d in deleted],
                        "unknown": len(unknown)}
        out["disableRefused"] = len(deleted) > out["maxDisable"]
    return out
