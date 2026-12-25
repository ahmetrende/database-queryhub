"""The Jr DBA level (migration 240): one place that answers for it.

A Jr DBA is a permanent admin with a DDL ceiling and `role_assignment.level =
'jr_dba'`. Code that does not ask this module sees a capped admin, which is
the stricter reading. The rules:

1. On a server flagged `free_for_jr` nothing waits.
2. On every other server a read runs at once and is masked. A write waits for
   a super-admin. An emergency session is the one exception.
3. A request above RO runs with extra power only on a basis that is true WHEN
   IT RUNS: the flag, an approval by a person who is a super-admin now, or an
   open emergency session. With no basis it does not run. The basis stored on
   the request is a record, never the authority.
4. A plain approval never unmasks. Only "approve unmasked" does.
5. Waivers and the approval cache never decide for a Jr DBA.
6. The extra power exists on PostgreSQL only, and never on the control plane
   or on a super-admin-only target.
7. A power grant (migration 242) is a basis too. A super-admin gives it to one
   account with an end time. While it is open, a write, a schema change and an
   unmasked result of that account do not wait. Each such run sends a notice.
   The holder also approves the writes of other people.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

import sqlparse

from . import access, admins, db, engines, query_safety

LEVEL = "jr_dba"
ENGINE = "postgres"

BASIS_TEST = "jr dba: free server"
BASIS_READ = "jr dba: read"
BASIS_EMERGENCY = "jr dba: emergency"
BASIS_POWER = "jr dba: power grant"


# ---- who and where ----------------------------------------------------------

def is_jr(principal_id: str | None) -> bool:
    """True for a live Jr DBA role row. Read from the new model under either
    setting of `access_model_v2`: the level exists only there."""
    if not principal_id:
        return False
    rows = access.roles(principal_id)
    return (any(r.get("level") == LEVEL for r in rows)
            and not access.is_super_admin(principal_id, rows))


def is_closed(target) -> bool:
    """The control plane and a super-admin-only target. The level gives
    nothing there."""
    from . import grants
    return (access.target_is_super_admin_only(target.id)
            or target.id in grants.control_plane_target_ids())


def is_free(target) -> bool:
    """The server is flagged, now, and the level works on it."""
    if target.engine != ENGINE:
        return False
    row = db.fetch_one("SELECT free_for_jr FROM target_servers WHERE id = %s",
                       (target.id,))
    return bool(row and row["free_for_jr"]) and not is_closed(target)


# ---- the power grant --------------------------------------------------------

_POWER_COLS = "id, principal_id, principal_name, reason, granted_by, granted_at, ends_at"
POWER_ENDED = ("Not run: the power grant of this request is closed or its time "
               "is over. QueryHub did not run any of the statements. Submit the "
               "request again. A super-admin then approves it.")


class PowerOver(Exception):
    """The power grant of a request gives no power at the claim."""


def power(principal_id: str | None, at_time: datetime | None = None) -> dict | None:
    """The open power grant of this account, or None. `at_time` asks about a
    scheduled run. The level is not asked here: every caller asks it first."""
    if not principal_id:
        return None
    return db.fetch_one(
        f"SELECT {_POWER_COLS} FROM jr_power_grant "
        " WHERE principal_id = %s AND closed_at IS NULL "
        "   AND ends_at > COALESCE(%s, clock_timestamp())", (principal_id, at_time))


def hold_power(cur, principal_id: str) -> dict | None:
    """`power` in the transaction that claims a request. `FOR SHARE` makes a
    close wait until that transaction ends."""
    cur.execute(
        f"SELECT {_POWER_COLS} FROM jr_power_grant "
        " WHERE principal_id = %s AND closed_at IS NULL "
        "   AND ends_at > clock_timestamp() FOR SHARE", (principal_id,))
    return cur.fetchone()


@dataclass(frozen=True)
class View:
    """The answers above for the whole fleet, from one read. For a caller
    that asks about many targets, such as the connection list."""
    free: frozenset[int]
    closed: frozenset[int]
    power: bool = False

    def is_free(self, target) -> bool:
        return (target.engine == ENGINE and target.id in self.free
                and target.id not in self.closed)

    def is_closed(self, target) -> bool:
        return target.id in self.closed


def view(principal_id: str) -> View | None:
    """The view of a Jr DBA, or None for everybody else."""
    if not is_jr(principal_id):
        return None
    from . import grants
    rows = db.fetch_all("SELECT id, free_for_jr, super_admin_only FROM target_servers "
                        " WHERE free_for_jr OR super_admin_only")
    return View(free=frozenset(r["id"] for r in rows if r["free_for_jr"]),
                closed=frozenset(r["id"] for r in rows if r["super_admin_only"])
                | frozenset(grants.control_plane_target_ids()),
                power=power(principal_id) is not None)


# ---- what skips the wait ----------------------------------------------------

def decision(required_mode: str, target, seen: View | None = None, *,
             principal_id: str | None = None,
             at_time: datetime | None = None) -> dict | None:
    """`auto_approve.decision` for a Jr DBA: the basis, or None for "waits".

    Shaped like the archive rule's basis, so every consumer writes and shows
    it. An emergency is not here: it needs the SQL and the door, and
    `core_submit.create_request` asks for it.

    `principal_id` is the account, for its power grant. A `seen` view has the
    answer already. `at_time` asks about a scheduled run."""
    source = seen if seen is not None else _LIVE
    if source.is_closed(target):
        return None
    if source.is_free(target):
        basis = BASIS_TEST
    elif not engines.auto_approve_allowed(target):
        return None
    elif required_mode == "ro":
        basis = BASIS_READ
    elif (seen.power if seen is not None
          else power(principal_id, at_time) is not None):
        basis = BASIS_POWER
    else:
        return None
    return basis_grant(basis, required_mode, target)


def basis_grant(basis: str, required_mode: str, target) -> dict:
    return {"id": None, "basis": basis, "max_tier": required_mode,
            "target_server_id": target.id, "database_name": None,
            "starts_at": None, "expires_at": None, "reason": basis}


def stored_basis(grant: dict | None) -> str | None:
    """What `requests.jr_basis` records: `test`, `emergency`, `power`, or
    None. A read has no entry, because it would run for any admin."""
    return {BASIS_TEST: "test", BASIS_EMERGENCY: "emergency",
            BASIS_POWER: "power"}.get((grant or {}).get("basis") or "")


class _Live:
    """The same two questions, asked of the database each time."""

    @staticmethod
    def is_free(target) -> bool:
        return is_free(target)

    @staticmethod
    def is_closed(target) -> bool:
        return is_closed(target)


_LIVE = _Live()


# ---- how the SQL is read ----------------------------------------------------

def analyze(sql: str, *, engine: str, free: bool):
    """(report, unrestricted) for a Jr DBA. Submit and execution both use it.

    A plain read keeps the strict analysis that everybody gets. Work above RO
    gets the wide analysis of a super-admin, so a session kill or a DO block
    can reach an approver. A statement that only the wide analysis accepts and
    that still counts as a read is refused, because a read does not wait. On a
    free server nothing waits, so it is accepted there."""
    strict = query_safety.analyze(sql, engine=engine, unrestricted=False)
    if engine != ENGINE or (not strict.blocked and strict.main_tier == "ro"):
        return strict, False
    wide = query_safety.analyze(sql, engine=engine, unrestricted=True)
    if wide.blocked or wide.main_tier != "ro" or free:
        return wide, True
    return strict, False


# ---- the shared logins ------------------------------------------------------

LOGIN_MESSAGE = (
    "This statement changes a login that QueryHub uses. The login has the same "
    "password on many servers, so a Jr DBA cannot change it. Ask a super-admin.")

# The switch also stops a Jr DBA, so they cannot take it off.
KILL_OFF_MESSAGE = ("Refused: a Jr DBA can turn the kill switch on. Only a "
                    "super-admin can turn it off.")

_SELF_RE = re.compile(
    r"\bALTER\s+(?:ROLE|USER)\s+(?:CURRENT_USER|SESSION_USER|CURRENT_ROLE)\b",
    re.IGNORECASE)
# The words that can change a role, or that carry a body nobody can parse.
_ROLE_WORDS = frozenset({"ALTER", "CREATE", "DROP", "GRANT", "REVOKE",
                         "REASSIGN", "SECURITY", "DO", "CALL", "PREPARE", "EXECUTE"})
_OBJECT_GRANT_RE = re.compile(r"^\s*(?:GRANT|REVOKE)\b.*?\bON\b",
                              re.IGNORECASE | re.DOTALL)


def login_names(target_id: int) -> set[str]:
    """The logins that QueryHub uses on this target."""
    row = db.fetch_one("SELECT username, username_rw, username_ddl "
                       "  FROM target_servers WHERE id = %s", (target_id,)) or {}
    return {str(v).lower() for v in row.values() if v}


def touches_login(sql: str, logins: Iterable[str]) -> bool:
    """Whether a statement may change one of `logins`.

    A text rule. It stops an accident and an obvious attempt. It cannot see a
    name that a DO block builds at run time. The daily role check covers that.
    A grant on an object is ordinary work and passes."""
    names = [re.escape(n) for n in logins if n]
    named = (re.compile(rf"(?<![\w$])(?:{'|'.join(names)})(?![\w$])", re.IGNORECASE)
             if names else None)
    for part in sqlparse.split(sql or ""):
        bare = sqlparse.format(part, strip_comments=True).strip()
        word = bare.split(None, 1)[0].upper() if bare else ""
        if word not in _ROLE_WORDS:
            continue
        if _SELF_RE.search(bare):
            return True
        if word in ("GRANT", "REVOKE") and _OBJECT_GRANT_RE.match(
                re.sub(r'"[^"]*"', "q", bare)):
            continue
        if named is not None and named.search(bare):
            return True
    return False


# ---- why it may run ---------------------------------------------------------

@dataclass(frozen=True)
class Standing:
    """What one request may do when it runs. Four separate answers: a single
    "full power" flag would open things that nobody decided."""
    basis: str | None      # "test" | "power" | "approved" | "emergency" | None
    elevate: bool          # a DDL run enters the role in super_ddl_role
    unmask: bool


NONE = Standing(basis=None, elevate=False, unmask=False)


def at_run(facts: dict, target) -> Standing:
    """The standing of a Jr DBA's request, from the stored row (`run_facts`)
    and from what is true now.

    For an emergency this says only that the request belongs to one. The
    executor checks the session itself in the transaction that claims the
    request, so a session that closes in between gives no power."""
    asked = bool(facts.get("unmasked"))
    closed = is_closed(target)
    powers = target.engine == ENGINE and not closed
    if powers and is_free(target):
        return Standing("test", elevate=True, unmask=asked)
    # An approval comes before a power grant. A super-admin read this request
    # and chose the mask, so the run is not a run with no approval.
    by = facts.get("decided_by_slack_id")
    if by and admins.is_super_admin(by):
        unmasker = facts.get("unmask_approved_by")
        return Standing("approved", elevate=powers,
                        unmask=bool(asked and unmasker
                                    and admins.is_super_admin(unmasker)))
    # For a power grant too, this says only that one is open now. The
    # executor holds the row in the transaction that claims the request.
    if not closed and power(facts.get("requester_slack_id")) is not None:
        return Standing("power", elevate=powers, unmask=asked)
    if powers and facts.get("emergency_id") is not None:
        return Standing("emergency", elevate=True, unmask=False)
    return NONE


def run_facts(request_id: int) -> dict:
    """The stored facts that `at_run` reads. Read fresh: the dict that reaches
    the executor can be hours old."""
    return db.fetch_one(
        "SELECT requester_slack_id, decided_by_slack_id, emergency_id, "
        "       unmask_approved_by, unmasked, required_tier "
        "  FROM requests WHERE id = %s", (request_id,)) or {}
