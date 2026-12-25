"""Admin Slack-user registry.

Two tables back this module:

  - `admins`: admin rows. Permanent unless `expires_at` is set (migration
    147). After that moment the row decides nothing, as if it were disabled.
    A super-admin row never ends (the admins_super_admin_never_ends CHECK).
  - `temp_admin_grants`: time-bounded admin grants used for vacation /
    on-call deputisation. Only super-admins can issue these (a
    super-admin is a permanent admin row with all scope columns NULL
    AND enabled = TRUE).

`is_admin` / `can_approve` / `list_active` consult both tables; a user
who's in either with valid scope passes. The two tables stay separate
so the permanent admins set is immutable for audit ("who was admin on
date Y") even after temp grants expire.
"""
from __future__ import annotations

from datetime import datetime

from . import access, db, origins


# ===========================================================================
# Read paths — every caller goes through these
# ===========================================================================


def _v2() -> bool:
    """Whether authorization comes from the nine-table model.

    Imported from `teams` rather than re-reading the key here: one helper, one
    key, so the two modules cannot end up on different sides of the switch
    mid-request — which would be a request authorized by one model and approved
    by the other.
    """
    from .teams import use_v2
    return use_v2()


def list_active() -> list[dict]:
    """Every Slack user who counts as admin RIGHT NOW (permanent +
    currently-active temp). Columns: slack_user_id, name, source
    ('permanent' | 'temp'), expires_at (None for permanent). De-dup'd
    on slack_user_id with permanent rows winning.

    An `admins` row with an end (migration 147) is listed until that end, as
    'temp' -- the word the new model uses for a role with a `valid_until`."""
    if _v2():
        return access.list_admins()
    rows = db.fetch_all(
        "SELECT slack_user_id, name, "
        "       CASE WHEN expires_at IS NULL THEN 'permanent' "
        "            ELSE 'temp' END AS source, "
        "       expires_at "
        "  FROM admins "
        " WHERE enabled = TRUE "
        "   AND (expires_at IS NULL OR expires_at > NOW()) "
        "UNION ALL "
        "SELECT t.slack_user_id, "
        "       COALESCE(a.name, r.name, '(?)') AS name, "
        "       'temp'::text AS source, "
        "       t.expires_at "
        "  FROM v_active_temp_admins t "
        "  LEFT JOIN admins      a ON a.slack_user_id     = t.slack_user_id "
        "  LEFT JOIN requesters  r ON r.slack_user_id     = t.slack_user_id "
        "  WHERE NOT EXISTS ("
        "      SELECT 1 FROM admins p "
        "       WHERE p.slack_user_id = t.slack_user_id AND p.enabled = TRUE "
        "         AND (p.expires_at IS NULL OR p.expires_at > NOW())) "
        "ORDER BY name NULLS LAST"
    )
    return rows


def is_admin(principal_id: str) -> bool:
    """True iff the user has either a live admin row (enabled, not ended)
    OR at least one active temp grant. Cheap — single query against the
    union."""
    if _v2():
        return access.is_admin(principal_id)
    row = db.fetch_one(
        "SELECT 1 "
        "  FROM admins "
        " WHERE slack_user_id = %s AND enabled = TRUE "
        "   AND (expires_at IS NULL OR expires_at > NOW()) "
        "UNION ALL "
        "SELECT 1 "
        "  FROM v_active_temp_admins "
        " WHERE slack_user_id = %s "
        " LIMIT 1",
        (principal_id, principal_id),
    )
    return row is not None


def holds_approval_role(principal_id: str) -> bool:
    """True iff the user may reach the approval queue: a live admin role, or in
    the v2 model a live approver role (a pod lead). The old model has no
    approver role, so there it is `is_admin`. This is the door only. Whether
    one request is theirs to decide stays with `can_approve`."""
    if _v2():
        return access.holds_approval_role(principal_id)
    return is_admin(principal_id)


def is_super_admin(principal_id: str) -> bool:
    """A super-admin is a permanent admin row with all three scope
    columns NULL — they can approve anything AND grant temp admins to
    others. Temp grants can NOT make someone a super-admin (their own
    scope columns mirror the same shape, and the grant code path
    requires the issuer to be permanent + unrestricted).

    A super-admin row never ends: the admins_super_admin_never_ends CHECK
    (migration 147) refuses an `expires_at` on a row with every scope
    column NULL, as access.is_super_admin refuses a role with a valid_until."""
    if _v2():
        return access.is_super_admin(principal_id)
    row = db.fetch_one(
        "SELECT 1 FROM admins "
        " WHERE slack_user_id = %s "
        "   AND enabled       = TRUE "
        "   AND max_tier         IS NULL "
        "   AND scope_team_ids   IS NULL "
        "   AND scope_target_ids IS NULL",
        (principal_id,),
    )
    return row is not None


def is_dba(principal_id: str) -> bool:
    """The DBA level: a PERMANENT (no end date) and UNSCOPED (all teams, all
    targets) admin row. A tier ceiling is allowed, so a super-admin passes
    too. A temporary admin, a scoped admin and an approver do not pass.

    In the legacy model a temporary admin is a `temp_admin_grants` row, which
    this never reads. Since migration 147 an `admins` row can have an end
    (`expires_at`) too. Such a row is temporary, so it does not pass either,
    as `access.is_dba` refuses a role with a `valid_until`. A scope column
    that is NULL means every team or every target. An EMPTY array means none,
    so `IS NULL` is the test and `{}` fails closed."""
    if _v2():
        return access.is_dba(principal_id)
    row = db.fetch_one(
        "SELECT 1 FROM admins "
        " WHERE slack_user_id = %s "
        "   AND enabled       = TRUE "
        "   AND expires_at       IS NULL "
        "   AND scope_team_ids   IS NULL "
        "   AND scope_target_ids IS NULL",
        (principal_id,),
    )
    return row is not None


# ---------- mutation helpers (raw SQL also works, see OPERATIONS) ----------


def add(principal_id: str, name: str | None, added_by: str | None) -> None:
    db.execute(
        "INSERT INTO admins (slack_user_id, name, added_by) VALUES (%s, %s, %s) "
        "ON CONFLICT (slack_user_id) DO UPDATE "
        "SET enabled = TRUE, name = EXCLUDED.name",
        (principal_id, name, added_by),
    )


def disable(principal_id: str) -> None:
    db.execute(
        "UPDATE admins SET enabled = FALSE WHERE slack_user_id = %s",
        (principal_id,),
    )


# ===========================================================================
# Scope-based approval check
# ===========================================================================
#
# A request is approvable by `admin_slack_id` iff EITHER:
#   - their permanent `admins` row admits the request, OR
#   - any of their active temp grants admits it.
#
# Each candidate row carries the same shape (max_tier + scope_team_ids
# + scope_target_ids). NULL on a column = wildcard.

_TIER_RANK = {"ro": 0, "rw": 1, "ddl": 2}


def _candidate_scope_rows(admin_slack_id: str) -> list[dict]:
    """Every "admin-like" row this user has right now — permanent
    + active temp. Each row carries the three scope columns; the
    `source` column distinguishes them in audit / debug output. An
    `admins` row whose end has passed (migration 147) is not a candidate."""
    return db.fetch_all(
        "SELECT scope_team_ids, scope_target_ids, max_tier, "
        "       'permanent' AS source, NULL::integer AS grant_id "
        "  FROM admins "
        " WHERE slack_user_id = %s AND enabled = TRUE "
        "   AND (expires_at IS NULL OR expires_at > NOW()) "
        "UNION ALL "
        "SELECT scope_team_ids, scope_target_ids, max_tier, "
        "       'temp' AS source, grant_id "
        "  FROM v_active_temp_admins "
        " WHERE slack_user_id = %s",
        (admin_slack_id, admin_slack_id),
    )


def request_tier(request: dict) -> str:
    """The engine-aware required tier (ro/rw/ddl) for a request.

    Public because the NEW model has to answer this the same way. It read
    `required_tier` off the request dict directly, with no fallback, while
    claiming in its own docstring to behave 'exactly as the old check
    does' -- so a caller passing a row without that column got a silent
    wrong answer instead of an error. Two implementations of one
    security-relevant rule is what produced that, so there is now one.

    Prefer the value persisted at submit — it was classified with the
    target's engine and cannot be tampered with by the client. Otherwise
    derive it, but resolve the engine first (from the request row, else by
    looking up its target) so a non-Postgres query is never classified
    with the Postgres parser. That mis-classification is the SEC-ENG bug:
    the approval scope check used to call required_mode() with no engine,
    so a T-SQL statement the Postgres parser reads as read-only could be
    admitted below its true tier."""
    persisted = (request.get("required_tier") or "").strip().lower()
    if persisted in _TIER_RANK:
        return persisted
    from . import query_safety  # lazy to avoid cycle
    engine = request.get("engine")
    if not engine:
        tid = request.get("target_server_id")
        if tid is not None:
            from . import targets  # lazy to avoid cycle
            t = targets.get(int(tid))
            engine = t.engine if t else None
    return query_safety.required_mode(request.get("query") or "",
                                      engine=(engine or "postgres"))


def _scope_admits_legacy(scope: dict, request: dict) -> bool:
    """True iff one (scope_team_ids, scope_target_ids, max_tier) row
    admits the request. Identical semantics as the original admins
    check — just factored out so both permanent and temp rows can
    use it."""
    # max_tier
    if scope["max_tier"]:
        tier = request_tier(request)
        # Fail closed on BOTH sides: a ceiling this code cannot read is not a
        # licence to approve anything. See access.can_approve and migration
        # 116. `admins.max_tier` has always had a CHECK, so this half is
        # defence in depth rather than a live hole.
        ceiling = _TIER_RANK.get(scope["max_tier"])
        if ceiling is None or _TIER_RANK.get(tier, 99) > ceiling:
            return False

    # target scope. NULL means "every target" (a deliberate wildcard); an EMPTY
    # array means "no target", and must admit nothing. Testing truthiness
    # collapsed those two into the wildcard, so a scope written as `{}` — which
    # is what a typo in the documented `ARRAY[...]` recipe produces — silently
    # granted fleet-wide approval rights instead of none.
    if scope["scope_target_ids"] is not None:
        allowed_targets = scope["scope_target_ids"]
        tid = request.get("target_server_id")
        if not allowed_targets or tid is None or tid not in allowed_targets:
            return False

    # team scope — same NULL-vs-empty distinction.
    if scope["scope_team_ids"] is not None:
        allowed_teams = scope["scope_team_ids"]
        if not allowed_teams:
            return False
        requester = request.get("requester_slack_id")
        if not requester:
            return False
        teams_rows = db.fetch_all(
            "SELECT team_id FROM team_members WHERE slack_user_id = %s",
            (requester,),
        )
        requester_team_ids = {r["team_id"] for r in teams_rows}
        if not requester_team_ids.intersection(scope["scope_team_ids"]):
            return False

    return True


def own_mcp_write(principal_id: str, request: dict) -> bool:
    """Whether this request is a RW or DDL write that this person sent through
    the MCP door.

    The door sends every such write to a person (`human_only` in core_submit).
    The person who asked Claude for the write does not count, and an admin is
    no exception: a second person reads what the model wrote (operator
    decision, 2026-11-03). The other channels keep the admin exemption in
    `access.can_approve`.

    Some callers pass a row without `origin`. Then this function reads the
    stored origin, so a short row cannot skip this rule.
    """
    if not principal_id or request.get("requester_slack_id") != principal_id:
        return False
    if request_tier(request) == "ro":
        return False
    if "origin" in request:
        origin = request["origin"]
    elif request.get("id") is not None:
        row = db.fetch_one("SELECT origin FROM requests WHERE id = %s",
                           (request["id"],))
        origin = row["origin"] if row else None
    else:
        # Not a query request: an access request or a window request. These
        # never come from the MCP door.
        return False
    return origins.normalize(origin) == origins.MCP


def own_write_needs_another(principal_id: str, request: dict) -> bool:
    """Whether this request is this person's own RW or DDL write, and this
    person is not a super-admin.

    Only a super-admin approves their own write. An admin with a tier ceiling,
    or with an end date, sends their own write to another admin, so a second
    person reads it (operator decision, 2026-11-12). Their own read-only
    requests stay self-approvable. A super-admin has no ceiling and no end
    date, and nobody above them can review their work, so the exemption stays
    for them only.
    """
    if not principal_id or request.get("requester_slack_id") != principal_id:
        return False
    if request_tier(request) == "ro":
        return False
    return not is_super_admin(principal_id)


def flagged_target_needs_super_admin(principal_id: str, request: dict) -> bool:
    """Whether this request is on a super-admin-only target (migration 141)
    and this person is not a super-admin.

    The flag already stops an admin's own access there: only a grant that
    names the target counts. It did not stop an admin from APPROVING somebody
    else's request on it, so a query on the control plane could run with no
    super-admin reading it. Only a super-admin approves there now (operator
    decision, 2026-11-12). A waiver that names the target still skips the
    wait, because no approver is asked then.

    The flag is read first. A target without it costs no role read.
    """
    tid = request.get("target_server_id")
    if tid is None or not access.target_is_super_admin_only(int(tid)):
        return False
    return not is_super_admin(principal_id)


def jr_dba_refuses(principal_id: str, request: dict) -> bool:
    """The two approval rules of the Jr DBA level (jr_dba.py).

    - Only a super-admin approves for a Jr DBA. This holds for every tier and
      for every kind of approval that asks `can_approve`: a query, a batch, a
      CSV import, a window and the service door. A Jr DBA with two accounts
      cannot approve one with the other.
    - A Jr DBA approves only a masked read of another person. With an open
      power grant (migration 242) a Jr DBA approves a write and a schema
      change too, as a plain admin does.
    """
    from . import jr_dba  # lazy to avoid cycle
    if (jr_dba.is_jr(request.get("requester_slack_id"))
            and not is_super_admin(principal_id)):
        return True
    if not jr_dba.is_jr(principal_id):
        return False
    return request_tier(request) != "ro" and jr_dba.power(principal_id) is None


def jr_dba_gives_only_read(principal_id: str, tier: str | None) -> bool:
    """Whether this person is a Jr DBA and `tier` is above RO.

    For the paths that GIVE access: an access request in Slack and the service
    door. A power grant lets a Jr DBA approve a write query of another person.
    It never lets a Jr DBA give write access (operator decision, 2026-12-25)."""
    from . import jr_dba  # lazy to avoid cycle
    return (tier or "ro").lower() != "ro" and jr_dba.is_jr(principal_id)


def unmasked_needs_super_admin(principal_id: str, request: dict) -> bool:
    """Whether this request asks for unmasked data and this person is not a
    super-admin.

    Only a super-admin can take the mask off, so only a super-admin decides
    such a request (operator decision, 2026-12-25). Some callers pass a row
    without `unmasked`. Then this function reads the stored value, so a short
    row cannot skip the rule."""
    if "unmasked" in request:
        asked = request["unmasked"]
    elif request.get("id") is not None and "query" in request:
        row = db.fetch_one("SELECT unmasked FROM requests WHERE id = %s",
                           (request["id"],))
        asked = (row or {}).get("unmasked")
    else:
        return False        # not a query request
    return bool(asked) and not is_super_admin(principal_id)


def can_approve(admin_slack_id: str, request: dict) -> bool:
    """True iff the admin has at least one candidate row (permanent or
    temp) that admits this request. Out-of-scope candidates don't
    veto — only the absence of any in-scope candidate does.

    Five exceptions come first, in both models: nobody approves their own
    write from the MCP door (`own_mcp_write`), only a super-admin approves
    their own write from any other door (`own_write_needs_another`), only a
    super-admin approves on a super-admin-only target
    (`flagged_target_needs_super_admin`), only a super-admin decides on
    unmasked data (`unmasked_needs_super_admin`), and the Jr DBA rules
    (`jr_dba_refuses`)."""
    if not request:
        return False
    if own_mcp_write(admin_slack_id, request):
        return False
    if own_write_needs_another(admin_slack_id, request):
        return False
    if flagged_target_needs_super_admin(admin_slack_id, request):
        return False
    if unmasked_needs_super_admin(admin_slack_id, request):
        return False
    if jr_dba_refuses(admin_slack_id, request):
        return False
    if _v2():
        return access.can_approve(admin_slack_id, request)
    candidates = _candidate_scope_rows(admin_slack_id)
    if not candidates:
        return False
    return any(_scope_admits_legacy(c, request) for c in candidates)


def has_approval_authority(slack_id: str) -> bool:
    """True if this person can approve SOMETHING, anywhere, at any tier.

    Used only to pick between two refusals. "This is outside your scope"
    reads as nonsense to somebody who has no scope at all, and "you are not
    an authorized admin" reads as a bug to a pod lead who approves for their
    own team every day -- which is how the real one was reported.
    """
    if is_admin(slack_id):
        return True
    if not _v2():
        # The legacy model has no approver who is not an admin, so there is
        # no third state to describe.
        return False
    return any(r["role"] in ("admin", "approver")
               for r in access.roles(slack_id))


# The old private name. Three test modules and the SEC-ENG
# reasoning reference it; an alias costs nothing and renaming
# them would obscure that history.
_request_tier = request_tier


def notify_list(request: dict) -> list[dict]:
    """Everyone who should be DM'd about ONE pending request.

    `list_active()` answers "who administers QueryHub", and four callers mean
    exactly that — the Admin scopes screen, the IdP drift report, service
    notices, CSV-import approvals (gated on `is_admin`, so a scoped approver
    could not act on one anyway). Widening it would have put approvers into
    the panel's drift report as admins the IdP does not know about.

    This answers a different question, and it is the one the request fan-out
    asks. Under the new model a `role_assignment` can say "approves for this
    team, up to RW" — the person the whole scoped-approver feature exists for
    — and `list_active()` filters `role = 'admin'`, so that person was never
    in the list and never learned a request they could approve was waiting.

    Two rules, and the difference between them is deliberate:

      * an ADMIN is listed for every request. Out-of-scope ones arrive
        view-only, which is transparency: an administrator seeing traffic
        they cannot approve is the point.
      * a scoped APPROVER is listed only when the request is in their scope.
        They are not an administrator, and a pod lead who was DM'd every
        request on the fleet would mute the bot within a day — at which
        point the ones they CAN approve are lost too.

    Takes the request so the scope test happens once, here, rather than in
    each consumer: `dispatch_and_notify` hands the same list to the Slack
    fan-out and to the notification_outbox row, and those two must never
    name different people.
    """
    people = list_active()
    if not _v2():
        return people
    seen = {p["slack_user_id"] for p in people}
    for r in _live_approvers():
        uid = r["slack_user_id"]
        if uid in seen:
            continue
        if can_approve(uid, request):
            people.append(r)
            seen.add(uid)
    return people


def notify_list_bundle(items: list[dict]) -> list[dict]:
    """Everyone who should be DM'd about one pending BATCH.

    Admins, as for a single request. A scoped approver is listed when they can
    approve EVERY item on its own. A pod captain's role reaches RO on their
    own pod's servers, so for them that means a batch that is all RO and all
    in their pod (the operator's rule, 2026-09-24). Such a batch arrives with
    a button on each item, and the bulk Approve all clears the whole of it.
    One item outside their scope, a write or another pod's server, keeps the
    batch with the admins, who see every batch anyway.

    Each item must carry what `can_approve` reads, `requester_slack_id`
    included: `notifications._bundle_scope_item` builds that row.
    """
    people = list_active()
    if not _v2() or not items:
        return people
    seen = {p["slack_user_id"] for p in people}
    for r in _live_approvers():
        uid = r["slack_user_id"]
        if uid in seen:
            continue
        if all(can_approve(uid, it) for it in items):
            people.append(r)
            seen.add(uid)
    return people


def _live_approvers() -> list[dict]:
    """Every live `approver` role holder, in `list_active`'s row shape."""
    return db.fetch_all(
        "SELECT DISTINCT ON (i.external_id) "
        "       i.external_id AS slack_user_id, p.display_name AS name, "
        "       CASE WHEN ra.valid_until IS NULL THEN 'permanent' "
        "            ELSE 'temp' END AS source, "
        "       ra.valid_until AS expires_at "
        "  FROM role_assignment ra "
        "  JOIN principal p ON p.id = ra.principal_id AND NOT p.is_deleted "
        "  JOIN principal_identity i ON i.principal_id = p.id "
        "   AND NOT i.is_deleted AND i.provider = 'slack' "
        " WHERE ra.role = 'approver' AND p.enabled "
        "   AND NOT ra.is_deleted AND ra.revoked_at IS NULL "
        "   AND (ra.valid_until IS NULL OR ra.valid_until > NOW()) "
        " ORDER BY i.external_id, (ra.valid_until IS NOT NULL), ra.valid_until")


def get(principal_id: str) -> dict | None:
    """The admin row's profile fields, for a person who may have no
    `requesters` row: `requesters.get`'s shape, from `admins`."""
    return db.fetch_one(
        "SELECT slack_user_id, email, name, enabled "
        "FROM admins WHERE slack_user_id = %s", (principal_id,))


def by_email(email: str) -> dict | None:
    """Find an admin by address, for an external SSO login to land on.

    Admins are not always requesters — a DBA who only ever approves has no
    `requesters` row — so an email lookup that consulted only that table
    would refuse exactly the people who run this thing. Same strictness as
    `requesters.by_email`: normalised comparison, and two rows sharing an
    address resolve to nothing rather than to a guess.
    """
    e = (email or "").strip().lower()
    if not e:
        return None
    rows = db.fetch_all(
        "SELECT slack_user_id, name, email, enabled "
        "  FROM admins WHERE lower(btrim(email)) = %s",
        (e,),
    )
    if len(rows) != 1:
        return None
    return rows[0]


def get_scope(admin_slack_id: str) -> dict | None:
    """Permanent admins row + any active temp grants for one user.
    Useful for audit snapshots and `/sql whoami`. Returns None when
    the user has no admin presence at all."""
    # `ended` (migration 147): the row's end has passed. The row is still
    # returned, as a disabled one is, so a caller that folds scopes must skip
    # it (web/admin.admin_block does).
    perm = db.fetch_one(
        "SELECT slack_user_id, name, email, enabled, "
        "       scope_team_ids, scope_target_ids, max_tier, expires_at, "
        "       (expires_at IS NOT NULL AND expires_at <= NOW()) AS ended "
        "  FROM admins WHERE slack_user_id = %s",
        (admin_slack_id,),
    )
    temps = db.fetch_all(
        "SELECT grant_id, max_tier, scope_team_ids, scope_target_ids, "
        "       starts_at, expires_at, reason, granted_by "
        "  FROM v_active_temp_admins WHERE slack_user_id = %s",
        (admin_slack_id,),
    )
    if perm is None and not temps:
        return None
    return {"permanent": perm, "temp_grants": temps}


# ===========================================================================
# Temp admin grants — only super-admins can issue
# ===========================================================================


class NotASuperAdmin(Exception):
    """Raised by grant_temp_admin / revoke_temp_admin when the issuer
    isn't a super-admin (permanent admin with all scope cols NULL)."""


def grant_temp_admin(
    *,
    granted_by: str,
    principal_id: str,
    expires_at: datetime | None,
    max_tier: str | None = None,
    scope_team_ids: list[int] | None = None,
    scope_target_ids: list[int] | None = None,
    starts_at: datetime | None = None,
    reason: str | None = None,
) -> int:
    """Issue a temp admin grant. The issuer MUST be a super-admin —
    we re-check here even though admin management is normally raw
    SQL, so any code path that calls this helper enforces the rule.

    Returns the new grant id."""
    if not is_super_admin(granted_by):
        raise NotASuperAdmin(
            f"{granted_by} is not a super-admin (permanent admin row "
            f"with all scope columns NULL is required to issue temp grants)"
        )
    if max_tier is not None and max_tier not in _TIER_RANK:
        raise ValueError(f"max_tier must be ro / rw / ddl, got {max_tier!r}")
    row = db.fetch_one(
        "INSERT INTO temp_admin_grants "
        "  (slack_user_id, max_tier, scope_team_ids, scope_target_ids, "
        "   starts_at, expires_at, reason, granted_by) "
        "VALUES (%s, %s, %s, %s, COALESCE(%s, NOW()), %s, %s, %s) "
        "RETURNING id",
        (principal_id, max_tier, scope_team_ids, scope_target_ids,
         starts_at, expires_at, reason, granted_by),
    )
    if row is None:
        raise RuntimeError("INSERT temp_admin_grants RETURNING produced no row")
    return row["id"]


def revoke_temp_admin(*, granted_by: str, grant_id: int) -> bool:
    """Set `revoked_at = NOW()` on a temp grant. Same super-admin
    check as grant_temp_admin. Returns True if a row was updated.
    Idempotent — re-revoking is a no-op."""
    if not is_super_admin(granted_by):
        raise NotASuperAdmin(
            f"{granted_by} is not a super-admin; can't revoke temp admin"
        )
    row = db.fetch_one(
        "UPDATE temp_admin_grants "
        "   SET revoked_at = NOW() "
        " WHERE id = %s AND revoked_at IS NULL "
        "RETURNING id",
        (grant_id,),
    )
    return row is not None


def list_temp_grants(principal_id: str | None = None,
                     include_expired: bool = False) -> list[dict]:
    """All temp grants, optionally filtered by user. include_expired
    pulls revoked/expired rows too (for audit). Default returns only
    currently-active grants."""
    if include_expired:
        if principal_id:
            return db.fetch_all(
                "SELECT id, slack_user_id, max_tier, scope_team_ids, "
                "       scope_target_ids, starts_at, expires_at, "
                "       reason, granted_by, granted_at, revoked_at "
                "  FROM temp_admin_grants WHERE slack_user_id = %s "
                " ORDER BY granted_at DESC",
                (principal_id,),
            )
        return db.fetch_all(
            "SELECT id, slack_user_id, max_tier, scope_team_ids, "
            "       scope_target_ids, starts_at, expires_at, "
            "       reason, granted_by, granted_at, revoked_at "
            "  FROM temp_admin_grants ORDER BY granted_at DESC"
        )
    if principal_id:
        return db.fetch_all(
            "SELECT grant_id AS id, slack_user_id, max_tier, "
            "       scope_team_ids, scope_target_ids, starts_at, "
            "       expires_at, reason, granted_by "
            "  FROM v_active_temp_admins WHERE slack_user_id = %s "
            " ORDER BY expires_at NULLS LAST",
            (principal_id,),
        )
    return db.fetch_all(
        "SELECT grant_id AS id, slack_user_id, max_tier, "
        "       scope_team_ids, scope_target_ids, starts_at, "
        "       expires_at, reason, granted_by "
        "  FROM v_active_temp_admins ORDER BY expires_at NULLS LAST"
    )
