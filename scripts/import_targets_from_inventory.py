"""Sync target_servers with `inventory.v_all_databases`.

Two-way reconciliation, idempotent, safe to run hourly via cron / job
runner:

  1. ADD — endpoints in inventory but not in target_servers get
     INSERTed DISABLED, with the sentinel password. Enabling one is a
     deliberate act: fill real credentials first.

  2. SWEEP — target_servers rows whose host is NO LONGER in inventory
     get UPDATEd to enabled=FALSE, BUT ONLY for unprovisioned
     placeholders this script created (still carrying the sentinel
     password). Manually-curated targets with real credentials are
     never auto-disabled — they may intentionally live outside
     inventory (e.g. clusters in an AWS account the inventory
     collector can't reach). Never DELETEd (request history + FK
     integrity preserved). Rows already disabled are left alone, so
     manual disables (e.g. the read-replica fence) are respected and
     not re-enabled.

  3. NO RE-ENABLE — when a previously-removed endpoint reappears in
     inventory, the row stays at enabled=FALSE. Bringing a target
     back is a deliberate decision the DBA makes with an explicit
     UPDATE.

Safety: if inventory returns zero endpoints (e.g. transient query
failure), the sweep step is skipped entirely to avoid mass-disabling
everything.

Naming convention:
    alias = the instance's name in the inventory (v_server.db_instance_identifier),
            else the first dotted segment of the endpoint
        e.g. acme-prod-orders.<aws-id>.<region>.rds.amazonaws.com
             → acme-prod-orders
        A Huawei endpoint starts with the instance ID, so the inventory name
        is the only readable one.
    A name already in use is settled by targets.claim_alias().

For each new row:
    host             = full endpoint
    port             = 5432
    default_database = first non-'postgres' database_name on that endpoint
                       (fallback 'postgres' if only 'postgres' exists)
    username         = 'queryhub_ro'   (matches deploy/grant_readonly.sql)
    password_encrypted = encrypt('PASSWORD_NOT_SET')   sentinel
    enabled          = FALSE
    notes            = 'auto-imported from inventory.v_all_databases — fill creds.'
    tags             = {provider, service: RDS} from v_server.cloud_provider,
                       for the providers the UI knows (aws, huawei)

A target already here with NO provider tag gets one the same way (step 1b),
so an import from before the importer wrote tags heals on the next run. A
provider or service someone set is never overwritten.

A read replica (`v_server.is_read_replica`) is linked to its primary
(step 1c, `target_servers.replica_of`): it leaves every picker, and serves the
primary's read-only requests when it is enabled and healthy (replicas.py).

Usage:
    set -a; source /etc/queryhub/env; set +a
    .venv/bin/python scripts/import_targets_from_inventory.py
"""
from __future__ import annotations

import json
import logging
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import psycopg  # noqa: E402

from queryhub import db  # noqa: E402
from queryhub import target_policy  # noqa: E402
from queryhub import targets  # noqa: E402
from queryhub.config import ENV  # noqa: E402
from queryhub.crypto import decrypt, encrypt  # noqa: E402

log = logging.getLogger("import-targets")

SENTINEL_PASSWORD = "PASSWORD_NOT_SET"
DEFAULT_USERNAME = "queryhub_ro"


def _existing_hosts() -> set[str]:
    rows = db.fetch_all("SELECT host FROM target_servers")
    return {r["host"] for r in rows}


def _inventory_endpoints() -> list[tuple[str, list[str]]]:
    """Return [(endpoint, [database_name, ...sorted, postgres last]), ...]."""
    with psycopg.connect(
        host=ENV.bot_db_host,
        port=ENV.bot_db_port,
        dbname="inventory",
        user=ENV.bot_db_user,
        password=ENV.bot_db_password,
        connect_timeout=10,
        application_name="queryhub:bulk-import",
        **ENV.bot_db_ssl_kwargs(),
    ) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT endpoint, database_name FROM v_all_databases "
            "ORDER BY endpoint, "
            "         (database_name = 'postgres') ASC, "  # non-postgres first
            "         database_name"
        )
        from collections import defaultdict
        grouped: dict[str, list[str]] = defaultdict(list)
        for endpoint, db_name in cur.fetchall():
            grouped[endpoint].append(db_name)
        return list(grouped.items())


def _inventory_servers() -> list[dict]:
    """Instance-level rows from inventory.v_server, INCLUDING soft-deleted
    ones. v_all_databases filters `is_deleted = false`, so a deleted
    instance simply vanishes from it — indistinguishable from an instance
    the collector can't reach. v_server keeps the explicit deletion
    signal (is_deleted / deleted_at), which is what the authoritative
    sweep below consumes."""
    with psycopg.connect(
        host=ENV.bot_db_host,
        port=ENV.bot_db_port,
        dbname="inventory",
        user=ENV.bot_db_user,
        password=ENV.bot_db_password,
        connect_timeout=10,
        application_name="queryhub:bulk-import",
        **ENV.bot_db_ssl_kwargs(),
    ) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT db_instance_identifier, endpoint, is_deleted, deleted_at, "
            "       cloud_provider, engine, is_read_replica, replica_source "
            "FROM v_server"
        )
        cols = [d.name for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


# The providers the connection screen has controls for. A cloud_provider the
# inventory reports that is not one of these (e.g. a ClickHouse cluster) stays
# untagged: an honest gap is better than a guess the screen would then trust.
_KNOWN_PROVIDERS = {"aws", "huawei"}


def provider_tags(cloud_provider: str | None) -> dict:
    """The tag bag an inventory endpoint implies: every inventory row is a
    managed database instance, which the fleet labels `RDS` on both clouds."""
    cp = (cloud_provider or "").strip().lower()
    return {"provider": cp, "service": "RDS"} if cp in _KNOWN_PROVIDERS else {}


def provider_by_endpoint(servers: list[dict]) -> dict[str, str]:
    """endpoint -> cloud_provider. An endpoint can appear on more than one
    v_server row (an identifier reused, an instance deleted and recreated), so
    a live row always wins. A deleted instance still labels its own endpoint
    when nothing live holds it: where a server ran stays true after it is gone,
    endpoint names are specific to one cloud, and the registry keeps the row
    (disabled) either way -- 4 of the 11 untagged targets were exactly that."""
    out: dict[str, str] = {}
    for deleted_pass in (False, True):
        for s in servers:
            if bool(s.get("is_deleted")) != deleted_pass:
                continue
            if s.get("endpoint") and s.get("cloud_provider"):
                out.setdefault(s["endpoint"], s["cloud_provider"])
    return out


def plan_provider_fills(targets: list[dict],
                        by_endpoint: dict[str, str]) -> list[tuple[int, dict]]:
    """(target id, keys to ADD) for targets whose bag lacks provider/service.

    Only absent keys are proposed. Every target imported before this script
    wrote tags arrived with none -- 11 of them on 2026-09-23, 5 on Huawei --
    and the connection screen filed each under "Untagged".
    """
    plan = []
    for t in targets:
        want = provider_tags(by_endpoint.get(t["host"]))
        if not want:
            continue
        have = t.get("tags") or {}
        if have.get("provider"):
            continue
        patch = {k: v for k, v in want.items() if not have.get(k)}
        if patch:
            plan.append((t["id"], patch))
    return plan


def plan_authoritative_disables(servers: list[dict],
                                targets: list[dict]) -> list[dict]:
    """Enabled targets that inventory says are GONE — not merely absent.

    Two authoritative signals (pure function; unit-tested):

      A. deleted: the target's host matches a v_server row with
         is_deleted = true. The collector saw AWS delete the instance.
      B. replaced: the target's host is unknown to v_server entirely,
         but the instance identifier derived from the host (first dotted
         segment) is alive in v_server at a DIFFERENT endpoint of the
         SAME engine family. The identifier was re-used, so the old
         endpoint is dead.

         A live row of another engine proves nothing. The inventory keys
         its rows on the identifier alone, across clouds, so a ClickHouse
         service with the same name as a live RDS instance replaces the
         RDS row. The RDS endpoint then vanishes from v_server while the
         instance is still up. An engine with no family never matches.

    Plain absence from inventory stays untouched — the collector may
    simply not reach that account. Returns [{id, alias, host, reason,
    detail}, ...]; the caller applies + audits + notifies.
    """
    by_endpoint = _endpoint_index(servers)
    live_by_identifier: dict[str, dict] = {}
    for s in servers:
        if not s.get("is_deleted") and s.get("endpoint"):
            live_by_identifier.setdefault(s["db_instance_identifier"], s)

    plans: list[dict] = []
    for t in targets:
        row = by_endpoint.get(t["host"])
        if row is not None:
            if row.get("is_deleted"):
                plans.append({
                    "id": t["id"], "alias": t["alias"], "host": t["host"],
                    "reason": "inventory reports the instance deleted",
                    "detail": f"deleted_at={row.get('deleted_at')}",
                })
            continue  # endpoint known and alive → nothing to do
        identifier = t["host"].split(".", 1)[0]
        live = live_by_identifier.get(identifier)
        if (live is not None and live["endpoint"] != t["host"]
                and _same_engine(t, live)):
            plans.append({
                "id": t["id"], "alias": t["alias"], "host": t["host"],
                "reason": "instance identifier now lives at a different endpoint",
                "detail": f"now at {live['endpoint']}",
            })
    return plans


# v_server engine -> target_servers.engine. An engine not listed here has
# no family, and rule B never fires for it.
_ENGINE_FAMILY = {
    "postgres": "postgres",
    "aurora-postgresql": "postgres",
    "sqlserver": "mssql",
    "clickhouse": "clickhouse",
}


def _same_engine(target: dict, server: dict) -> bool:
    """True when the v_server row and the target run the same engine."""
    family = _ENGINE_FAMILY.get((server.get("engine") or "").lower())
    return family is not None and family == (target.get("engine") or "").lower()


def _endpoint_index(servers: list[dict]) -> dict[str, dict]:
    """endpoint -> its v_server row, with a LIVE row winning over a deleted one.

    An instance deleted and recreated under the same identifier gets the same
    endpoint back, and v_server then holds both rows (measured 2026-09-30:
    three endpoints, two of them enabled targets). A plain dict comprehension
    kept whichever row came last, and v_server has no ORDER BY, so a live
    target was one row order away from being disabled as deleted.
    """
    out: dict[str, dict] = {}
    for s in servers:
        ep = s.get("endpoint")
        if not ep:
            continue
        seen = out.get(ep)
        if seen is None or (seen.get("is_deleted") and not s.get("is_deleted")):
            out[ep] = s
    return out


def plan_deletion_marks(servers: list[dict],
                        targets: list[dict]) -> tuple[list[dict], list[dict]]:
    """(marks, clears) for `target_servers.deleted_at` (migration 139).

    marks: targets not yet marked whose instance is gone by the same two
    signals as `plan_authoritative_disables`, enabled or not. Each carries
    `deleted_at` (v_server's own, for a reported deletion; None means "now")
    and the `reason` the admin screen shows.

    clears: marked targets whose endpoint is live in v_server again, because
    the instance was recreated under the same name. Clearing does not enable.

    `targets` rows need id, alias, host, engine and deleted_at. A target with no host
    (an Athena archive) is not an instance and is skipped.
    """
    by_endpoint = _endpoint_index(servers)
    hosted = [t for t in targets if t.get("host")]
    marks = []
    for p in plan_authoritative_disables(
            servers, [t for t in hosted if t.get("deleted_at") is None]):
        row = by_endpoint.get(p["host"])
        reported = row is not None and row.get("is_deleted")
        marks.append({**p,
                      "deleted_at": row.get("deleted_at") if reported else None,
                      "reason": p["reason"] if reported
                      else f"{p['reason']} ({p['detail']})"})
    clears = [{"id": t["id"], "alias": t["alias"], "host": t["host"]}
              for t in hosted
              if t.get("deleted_at") is not None
              and (row := by_endpoint.get(t["host"])) is not None
              and not row.get("is_deleted")]
    return marks, clears


# What an alias may be (the admin form's rule): 1-63 characters, letters,
# digits, dot, dash or underscore, starting alphanumeric.
_ALIAS_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")


def name_for_endpoint(endpoint: str, servers: list[dict]) -> str:
    """The name a new target is imported under: the instance's own name from
    the inventory (`v_server.db_instance_identifier`), else the endpoint's
    first label.

    On AWS the two are the same word. On Huawei they are not: the hostname
    starts with the instance ID (`<32 hex>in03.internal....`), so importing by
    hostname named 19 targets like that while the readable name
    (`<system>-<service>-huawei-<6 hex>`) sat in the inventory unused."""
    for s in servers:
        if s.get("endpoint") == endpoint and not s.get("is_deleted"):
            ident = (s.get("db_instance_identifier") or "").strip()
            if _ALIAS_OK.fullmatch(ident):
                return ident
    return endpoint.split(".", 1)[0]


def plan_replica_links(servers: list[dict], rows: list[dict]) -> list[tuple[int, int | None]]:
    """(target id, primary target id or None) for every Postgres target whose
    read-replica link should change.

    The inventory is the authority on what replicates what (`v_server.
    replica_source` names the primary's identifier), for the hosts it lists. A
    target it does not list keeps whatever link it has, so a replica somebody
    linked by hand stays linked. None unlinks: the inventory no longer calls
    that host a replica -- promoted, or the primary is not registered here.
    """
    live = {s["endpoint"]: s for s in servers
            if not s.get("is_deleted") and s.get("endpoint")}
    endpoint_of = {s["db_instance_identifier"]: s["endpoint"] for s in live.values()}
    by_host = {r["host"]: r for r in rows}
    out = []
    for r in rows:
        if (r.get("engine") or "postgres") != "postgres":
            continue
        s = live.get(r["host"])
        if s is None:
            continue
        want = None
        if s.get("is_read_replica") and s.get("replica_source"):
            primary = by_host.get(endpoint_of.get(s["replica_source"]))
            if primary is not None and primary["id"] != r["id"]:
                want = primary["id"]
        if want != r.get("replica_of"):
            out.append((r["id"], want))
    return out


# ClickHouse Cloud services are listed in v_server (engine = 'clickhouse') but
# not in v_all_databases, which is Postgres's catalog, so step 1 never sees them.
# They are imported by their own step, only when asked (--clickhouse): an alias
# is permanent once people use it, so the first import is a deliberate act.
CLICKHOUSE_PORT = 9440          # native protocol over TLS; v_server says 8443 (HTTPS)
CLICKHOUSE_TAGS = {"provider": "aws", "service": "ClickHouse Cloud"}


def plan_clickhouse_imports(servers: list[dict], existing_hosts: set[str],
                            holders: dict[str, dict]) -> list[dict]:
    """New ClickHouse services to add, as {alias, host, identifier, displaced}.

    The alias is the service's own name, which is what people call it. A name
    already in use is settled by targets.claim_alias(): held by a DISABLED
    target -- a service that moved from RDS to ClickHouse Cloud, whose old row
    stays for its history -- that row takes its engine's suffix and the
    service gets the plain name; held by an enabled one, the service takes
    `-ch`. `holders` is targets.alias_holders(), and is updated as it goes.
    Soft-deleted services are skipped: v_server does not filter them."""
    out = []
    for s in sorted(servers, key=lambda r: r.get("db_instance_identifier") or ""):
        if (s.get("engine") or "").lower() != "clickhouse" or s.get("is_deleted"):
            continue
        host = s.get("endpoint")
        name = (s.get("db_instance_identifier") or "").strip()
        if not host or not name or host in existing_hosts:
            continue
        claim = targets.claim_alias(name, "clickhouse", holders, yield_to_live=True)
        targets.note_claim(holders, claim, engine="clickhouse")
        out.append({"alias": claim.alias, "host": host, "identifier": name,
                    "displaced": claim.displaced})
    return out


def _import_clickhouse(servers: list[dict], sentinel_ct: str, *,
                       dry_run: bool) -> int:
    holders = targets.alias_holders()
    plan = plan_clickhouse_imports(
        servers, {h["host"] for h in db.fetch_all("SELECT host FROM target_servers")},
        holders)
    for p in plan:
        log.info("%s clickhouse %s -> %s:%d%s", "would add" if dry_run else "added",
                 p["alias"], p["host"], CLICKHOUSE_PORT,
                 f" (renaming disabled {p['displaced'][1]} -> {p['displaced'][2]})"
                 if p["displaced"] else "")
    if dry_run or not plan:
        return len(plan)
    with db.transaction() as cur:
        for p in plan:
            targets.displace_in(cur, targets.AliasClaim(p["alias"], p["displaced"]))
            cur.execute(
                "INSERT INTO target_servers "
                "(alias, host, port, default_database, username, "
                " password_encrypted, enabled, notes, tags, engine) "
                "VALUES (%s, %s, %s, 'default', %s, %s, FALSE, %s, %s::jsonb, 'clickhouse')",
                (p["alias"], p["host"], CLICKHOUSE_PORT, DEFAULT_USERNAME, sentinel_ct,
                 f"auto-imported from inventory (ClickHouse Cloud service "
                 f"{p['identifier']}) — fill creds.", json.dumps(CLICKHOUSE_TAGS)))
        cur.execute(
            "INSERT INTO audit_log (actor_slack_id, actor_name, action, details) "
            "VALUES ('inventory-sync', 'inventory sync', 'targets_imported', %s::jsonb)",
            (json.dumps({"engine": "clickhouse", "targets": plan}),))
    return len(plan)


def _clickhouse_only(*, dry_run: bool) -> int:
    """The ClickHouse step on its own -- the first import, or its preview."""
    added = _import_clickhouse(_inventory_servers(), encrypt(SENTINEL_PASSWORD),
                               dry_run=dry_run)
    log.info("done: clickhouse %s=%d", "planned" if dry_run else "added", added)
    return 0


def _notify_admins_disabled(plans: list[dict]) -> None:
    """DM every active admin about auto-disabled targets. Best-effort:
    a Slack hiccup must not fail the sync run (the disable itself is
    already committed + audited)."""
    try:
        from slack_sdk.web import WebClient

        from queryhub import admins

        client = WebClient(token=ENV.slack_bot_token)
        lines = "\n".join(
            f"• `{p['alias']}` — {p['reason']} ({p['detail']})"
            for p in plans
        )
        text = (
            f":broom: *Inventory sweep disabled {len(plans)} target(s)* "
            f"whose instance inventory explicitly reports gone:\n{lines}\n"
            f"_Grants and request history are preserved; re-enable with an "
            f"explicit UPDATE if this is wrong._"
        )
        for admin in admins.list_active():
            opened = client.conversations_open(users=admin["slack_user_id"])
            client.chat_postMessage(channel=opened["channel"]["id"], text=text)
    except Exception:
        log.exception("admin DM for auto-disabled targets failed (non-fatal)")


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--clickhouse", action="store_true",
                        help="also import the ClickHouse Cloud services in v_server")
    parser.add_argument("--clickhouse-only", action="store_true",
                        help="only the ClickHouse step (with --dry-run: a preview)")
    parser.add_argument("--dry-run", action="store_true",
                        help="with --clickhouse-only: print what would be added")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    db.init_pool()

    if args.clickhouse_only:
        return _clickhouse_only(dry_run=args.dry_run)

    existing = _existing_hosts()
    log.info("target_servers already has %d hosts", len(existing))

    endpoints = _inventory_endpoints()
    log.info("inventory has %d distinct endpoints", len(endpoints))

    # Hard safety: zero endpoints almost certainly means the inventory
    # query failed (or the view is empty for an unrelated reason).
    # Refuse to sweep — a mass-disable would be very hard to undo.
    if not endpoints:
        log.error("inventory returned zero endpoints — aborting (refusing to "
                  "sweep and risk mass-disabling target_servers)")
        return 1

    # Read once and shared: step 1 labels new rows from it, step 1b heals old
    # ones, step 3 sweeps with it. A failure here costs the labels and the
    # sweep, never the import.
    try:
        servers = _inventory_servers()
    except Exception:
        log.exception("v_server read failed — importing without provider tags")
        servers = []
    by_endpoint = provider_by_endpoint(servers)

    sentinel_ct = encrypt(SENTINEL_PASSWORD)
    inserted = skipped = 0

    # ---- 1. ADD: insert new endpoints ----
    inventory_hosts: set[str] = set()
    holders = targets.alias_holders()
    for endpoint, db_names in endpoints:
        inventory_hosts.add(endpoint)
        if endpoint in existing:
            skipped += 1
            continue
        # The instance's inventory name (see name_for_endpoint). A name in use
        # is settled by targets.claim_alias() the same way for every importer.
        claim = targets.claim_alias(name_for_endpoint(endpoint, servers), "postgres",
                                    holders, yield_to_live=True)
        alias = claim.alias
        non_pg = [d for d in db_names if d != "postgres"]
        default_db = non_pg[0] if non_pg else "postgres"
        # New endpoints are always imported DISABLED (with a sentinel
        # password). Enabling one is a deliberate act — fill real creds,
        # then enable (a provisioning step or a cloud migration). This keeps
        # unprovisioned sentinels out of the picker even when a broad
        # host-allow policy (e.g. *.myhuaweicloud.com) would "want" them.
        with db.transaction() as cur:
            targets.displace_in(cur, claim)
            cur.execute(
                "INSERT INTO target_servers "
                "(alias, host, port, default_database, username, "
                " password_encrypted, enabled, notes, tags) "
                "VALUES (%s, %s, %s, %s, %s, %s, FALSE, %s, %s::jsonb)",
                (
                    alias,
                    endpoint,
                    5432,
                    default_db,
                    DEFAULT_USERNAME,
                    sentinel_ct,
                    "auto-imported from inventory.v_all_databases — fill creds.",
                    json.dumps(provider_tags(by_endpoint.get(endpoint))),
                ),
            )
            if claim.displaced:
                cur.execute(
                    "INSERT INTO audit_log (actor_slack_id, actor_name, action, details) "
                    "VALUES ('inventory-sync', 'inventory sync', 'connection_renamed', %s::jsonb)",
                    (json.dumps({"target_id": claim.displaced[0],
                                 "from": claim.displaced[1], "to": claim.displaced[2],
                                 "why": f"disabled; its name went to the new import {endpoint}"}),))
        targets.note_claim(holders, claim, engine="postgres")
        log.info("added %s -> %s (default db=%s)%s", alias, endpoint, default_db,
                 f" (renamed disabled {claim.displaced[1]} -> {claim.displaced[2]})"
                 if claim.displaced else "")
        inserted += 1

    # ---- 1a. ADD ClickHouse services (opt-in, see plan_clickhouse_imports) ----
    if args.clickhouse and servers:
        inserted += _import_clickhouse(servers, sentinel_ct, dry_run=False)
    # Their hosts are inventory hosts too: the placeholder sweep below must not
    # read "not in v_all_databases" as "gone".
    inventory_hosts.update(s["endpoint"] for s in servers
                           if (s.get("engine") or "").lower() == "clickhouse"
                           and not s.get("is_deleted") and s.get("endpoint"))

    # ---- 1c. LINK read replicas to their primaries (see replicas.py) ----
    # A linked replica leaves every picker and serves its primary's read-only
    # requests when it is enabled and healthy. Linking changes no enabled flag.
    links = plan_replica_links(servers, db.fetch_all(
        "SELECT id, alias, host, replica_of, COALESCE(engine, 'postgres') AS engine "
        "  FROM target_servers")) if servers else []
    if links:
        with db.transaction() as cur:
            for tid, primary in links:
                cur.execute("UPDATE target_servers SET replica_of = %s WHERE id = %s",
                            (primary, tid))
            cur.execute(
                "INSERT INTO audit_log (actor_slack_id, actor_name, action, details) "
                "VALUES ('inventory-sync', 'inventory sync', 'replicas_linked', %s::jsonb)",
                (json.dumps({"links": [{"target_id": t, "replica_of": p}
                                       for t, p in links]}),))
        for tid, primary in links:
            log.info("target %s is %s", tid,
                     f"a read replica of {primary}" if primary else "no longer a replica")

    # ---- 1b. LABEL: give an untagged target the provider inventory reports ----
    # Merged, never replaced, and only the keys that are absent: a provider a
    # person set is theirs. One audit row per run that changed anything.
    fills = plan_provider_fills(
        db.fetch_all("SELECT id, alias, host, COALESCE(tags, '{}'::jsonb) AS tags "
                     "FROM target_servers"), by_endpoint)
    for tid, patch in fills:
        db.execute("UPDATE target_servers SET tags = COALESCE(tags, '{}'::jsonb) "
                   "|| %s::jsonb WHERE id = %s AND NOT (COALESCE(tags, '{}'::jsonb) ? 'provider')",
                   (json.dumps(patch), tid))
        log.info("labelled target %s with %s", tid, patch)
    if fills:
        db.execute(
            "INSERT INTO audit_log (actor_slack_id, actor_name, action, details) "
            "VALUES ('inventory-sync', 'inventory sync', 'target_tags_filled', %s::jsonb)",
            (json.dumps({"targets": [{"id": t, "added": p} for t, p in fills]}),))

    # ---- 2. SWEEP: disable stale auto-imported placeholders ----
    # Only touches enabled=TRUE rows so manual disables (e.g. the
    # read-replica fence) are preserved. No DELETE — request history
    # and FK references must stay intact.
    #
    # A row is swept only when BOTH hold:
    #   (a) its host is no longer in inventory, AND
    #   (b) it still carries the sentinel password — i.e. it is an
    #       unprovisioned placeholder THIS script created and nobody
    #       has filled real credentials for.
    # Targets with real credentials are deliberately set up by a human
    # and may live outside inventory (e.g. an AWS account the inventory
    # collector cannot reach), so they are never auto-disabled.
    stale = db.fetch_all(
        "SELECT id, alias, host, password_encrypted "
        "FROM target_servers WHERE enabled = TRUE"
    )
    disabled = 0
    for r in stale:
        if r["host"] in inventory_hosts:
            continue
        try:
            is_placeholder = decrypt(r["password_encrypted"]) == SENTINEL_PASSWORD
        except Exception:
            # Undecryptable password -> not a sentinel we created; leave it.
            is_placeholder = False
        if not is_placeholder:
            log.info("keeping %s (host=%s) — not in inventory but has real "
                     "credentials (manually curated, not a placeholder)",
                     r["alias"], r["host"])
            continue
        db.execute(
            "UPDATE target_servers SET enabled = FALSE WHERE id = %s",
            (r["id"],),
        )
        log.info("disabled %s (host=%s) — unprovisioned placeholder no "
                 "longer in inventory", r["alias"], r["host"])
        disabled += 1

    # ---- 3. AUTHORITATIVE DISABLE: inventory explicitly says gone ----
    # Unlike step 2 this also covers targets with REAL credentials,
    # because the signal is not "absent from inventory" (collector blind
    # spot, hands off) but v_server explicitly reporting the instance
    # deleted / its identifier re-used at another endpoint. Same safety
    # rails: enabled-only, no DELETE, no re-enable, audited, admins DMed.
    auto_disabled = 0
    if not servers:
        log.warning("v_server returned zero rows — skipping the "
                    "authoritative sweep this run")
    else:
        enabled_targets = db.fetch_all(
            "SELECT id, alias, host, engine FROM target_servers "
            "WHERE enabled = TRUE"
        )
        plans = plan_authoritative_disables(servers, enabled_targets)
        for p in plans:
            db.execute(
                "UPDATE target_servers "
                "SET enabled = FALSE, updated_at = NOW(), "
                "    notes = COALESCE(notes, '') || %s "
                "WHERE id = %s AND enabled = TRUE",
                (f" | auto-disabled by inventory sweep: {p['reason']}.",
                 p["id"]),
            )
            db.execute(
                "INSERT INTO audit_log (actor_slack_id, actor_name, action, "
                " details) "
                "VALUES ('inventory-sync', 'inventory sweep', "
                "        'target_disabled', %s::jsonb)",
                (json.dumps(p),),
            )
            log.info("auto-disabled %s (host=%s) — %s (%s)",
                     p["alias"], p["host"], p["reason"], p["detail"])
            auto_disabled += 1
        if plans:
            _notify_admins_disabled(plans)

    # ---- 3b. MARK DELETED: every target whose instance is gone ----
    # Step 3 only ever looked at enabled targets, so an instance deleted while
    # its target was already disabled stayed a plain disabled row that the
    # admin screen offered to enable. The mark is what keeps it from being
    # enabled (a CHECK, migration 139) and what moves it to the bottom of the
    # list. It is cleared, never enabled, if the endpoint comes back to life.
    marked = cleared = 0
    if servers:
        marks, clears = plan_deletion_marks(servers, db.fetch_all(
            "SELECT id, alias, host, engine, deleted_at FROM target_servers"))
        if marks or clears:
            with db.transaction() as cur:
                marked = sum(targets.mark_deleted_in(cur, m["id"], reason=m["reason"],
                                                     deleted_at=m["deleted_at"])
                             for m in marks)
                cleared = sum(targets.clear_deleted_in(cur, c["id"]) for c in clears)
                cur.execute(
                    "INSERT INTO audit_log (actor_slack_id, actor_name, action, details) "
                    "VALUES ('inventory-sync', 'inventory sync', 'targets_marked_deleted', "
                    "        %s::jsonb)",
                    (json.dumps({"marked": [{"id": m["id"], "alias": m["alias"],
                                             "reason": m["reason"],
                                             "deleted_at": m["deleted_at"]} for m in marks],
                                 "cleared": clears}, default=str),))
            for m in marks:
                log.info("marked %s deleted — %s", m["alias"], m["reason"])
            for c in clears:
                log.info("cleared the deleted mark on %s — its endpoint is live again",
                         c["alias"])

    # ---- 4. ALIAS POLICY: disable enabled targets the operator's glob
    # policy (bot_config.target_alias_allow/deny_patterns) doesn't want.
    # Opt-in: no-op unless a pattern is configured. Never enables.
    policy_disabled = target_policy.enforce(commit=True)
    for v in policy_disabled:
        log.info("policy-disabled %s (alias not wanted)", v["alias"])

    log.info("done: inserted=%d disabled=%d auto_disabled=%d marked_deleted=%d "
             "cleared_deleted=%d policy_disabled=%d skipped=%d",
             inserted, disabled, auto_disabled, marked, cleared,
             len(policy_disabled), skipped)
    return 0


if __name__ == "__main__":
    sys.exit(main())
