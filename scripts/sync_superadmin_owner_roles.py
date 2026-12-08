"""Find the owner roles that super-admin DDL cannot enter, and grant them.

A super-admin DDL script that runs `SET ROLE <owner>` fails when the ddl login
has no SET option on that owner. One grant per owner role fixes it:
`GRANT <owner> TO <super_ddl_role> WITH INHERIT FALSE, SET TRUE`. The rule and
the reason are in src/queryhub/owner_roles.py.

One run:

1. Reads bot_config `superadmin_owner_grant_sync` (off, report or apply).
   When it is off, the run stops at once.
2. Takes an advisory lock. When another run holds it, the run stops.
3. Reads the owner roles on every enabled Postgres primary that has a
   `super_ddl_role`. The bot's own metadata database is not read.
4. Without --commit: prints the missing roles and changes nothing.
5. With --commit and `report`: DMs the admins the missing roles.
   With --commit and `apply`: grants them, writes one audit_log row and DMs
   the admins the result. No DM goes out when nothing is missing.

Run it from the host scheduler, once a day:
    python3 scripts/sync_superadmin_owner_roles.py --commit

Print the missing roles. This writes nothing:
    python3 scripts/sync_superadmin_owner_roles.py
    python3 scripts/sync_superadmin_owner_roles.py --target <alias>
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from queryhub import db  # noqa: E402
from queryhub import owner_roles as owners  # noqa: E402

log = logging.getLogger("sync_superadmin_owner_roles")


def _dm_admins(text: str) -> None:
    """Best effort: a Slack error never fails the run."""
    try:
        from slack_sdk.web import WebClient

        from queryhub.config import ENV
        from queryhub.slack_app import notifications

        notifications.dm_admins_now(WebClient(token=ENV.slack_bot_token), text)
    except Exception:  # noqa: BLE001
        log.exception("admin DM failed (non-fatal)")


def run(*, commit: bool, alias: str | None) -> int:
    mode = owners.mode()
    if mode == "off":
        log.info("superadmin_owner_grant_sync is off: nothing to do")
        return 0
    with owners.run_lock() as held:
        if not held:
            log.info("another run holds the lock: nothing to do")
            return 0
        rows = owners.targets(alias)
        if alias and not rows:
            log.error("no enabled Postgres primary with a super role is "
                      "named %s", alias)
            return 2
        with cf.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(owners.survey, rows))
        for r in results:
            if r.error:
                log.warning("%s: cannot read: %s", r.alias, r.error)
            for name, why in sorted(r.unreadable.items()):
                log.info("%s/%s: cannot read: %s", r.alias, name, why)
            if r.missing:
                log.info("%s: missing %d: %s", r.alias, len(r.missing),
                         ", ".join(r.missing))
        missing = sum(len(r.missing) for r in results)
        log.info("%d target(s) read, %d missing owner role grant(s)",
                 len(results), missing)
        if not commit:
            log.info("no --commit: nothing was changed (mode %s)", mode)
            return 0
        applied = mode == "apply"
        if applied and missing:
            by_id = {row["id"]: row for row in rows}
            for r in results:
                if r.missing:
                    owners.grant(by_id[r.target_id], r)
            owners.write_audit(results)
            log.info("granted %d, failed %d",
                     sum(len(r.granted) for r in results),
                     sum(len(r.failed) + bool(r.error and r.missing)
                         for r in results))
        text = owners.report_text(results, applied=applied)
        if text:
            _dm_admins(text)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--commit", action="store_true",
                    help="DM the admins, and grant when the mode is apply.")
    ap.add_argument("--target", metavar="ALIAS",
                    help="Read one target only.")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    db.init_pool()
    return run(commit=args.commit, alias=args.target)


if __name__ == "__main__":
    sys.exit(main())
