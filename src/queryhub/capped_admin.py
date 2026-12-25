"""The admin with a DDL ceiling: one place that answers for it.

This is a permanent, fleet-wide admin role with `max_tier = 'ddl'` and no
level. A super-admin and a Jr DBA (jr_dba.py) are not this role. A temporary
admin and an admin with a lower ceiling are not this role either, and nothing
here changes for them. The rules (operator decision, 2026-12-25):

1. A read does not wait. It is masked.
2. A write (RW) does not wait on a server with the `free_for_jr` flag. A
   schema change waits for another admin there too, because it runs with no
   elevated role.
3. Everywhere else a write and a schema change wait for another admin
   (`admins.own_write_needs_another`).
4. The person may ask for unmasked data. Only a super-admin approves such a
   request, and only "approve unmasked data" takes the mask off.
5. The Roles page is closed.

Rules 1 and 2 give nothing on the control plane, on a super-admin-only server
and on a server that turns auto-approve off. A waiver still counts, as for any
other person.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import access, db, engines

LEVEL = "capped"        # what `GET /me` says; no row stores it
BASIS_READ = "admin: read"
BASIS_TEST = "admin: test server"


def is_capped(principal_id: str | None) -> bool:
    """True for a live admin role with a DDL ceiling and no level."""
    if not principal_id:
        return False
    rows = access.roles(principal_id)
    if (not access.is_dba(principal_id, rows)
            or access.is_super_admin(principal_id, rows)):
        return False
    admin_rows = [r for r in rows if r["role"] == "admin"]
    return (not any(r.get("level") for r in admin_rows)
            and any(r["max_tier"] == "ddl" and r["valid_until"] is None
                    for r in admin_rows))


@dataclass(frozen=True)
class View:
    """The server flags for the whole fleet, from one read. For a caller that
    asks about many targets, such as the connection list."""
    test: frozenset[int]
    closed: frozenset[int]


def view(principal_id: str) -> View | None:
    """The view of this role, or None for everybody else."""
    if not is_capped(principal_id):
        return None
    from . import grants
    rows = db.fetch_all("SELECT id, free_for_jr, super_admin_only FROM target_servers "
                        " WHERE free_for_jr OR super_admin_only")
    return View(test=frozenset(r["id"] for r in rows if r["free_for_jr"]),
                closed=frozenset(r["id"] for r in rows if r["super_admin_only"])
                | frozenset(grants.control_plane_target_ids()))


def decision(required_mode: str, target, seen: View) -> dict | None:
    """The basis that skips the wait, or None. Shaped like the archive rule's
    basis, so every consumer writes and shows it."""
    if target.id in seen.closed or not engines.auto_approve_allowed(target):
        return None
    if required_mode == "ro":
        basis = BASIS_READ
    elif required_mode == "rw" and target.id in seen.test:
        basis = BASIS_TEST
    else:
        return None
    return {"id": None, "basis": basis, "max_tier": required_mode,
            "target_server_id": target.id, "database_name": None,
            "starts_at": None, "expires_at": None, "reason": basis}


def may_unmask(facts: dict) -> bool:
    """Whether this stored request (`jr_dba.run_facts`) runs unmasked, asked
    when it runs. The requester still has the role, and the person who chose
    "approve unmasked data" is still a super-admin."""
    from . import admins
    by = facts.get("unmask_approved_by")
    return bool(facts.get("unmasked") and by and admins.is_super_admin(by)
                and is_capped(facts.get("requester_slack_id")))
