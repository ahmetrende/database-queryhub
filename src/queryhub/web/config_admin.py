"""Fleet-wide configuration surface for the web admin.

The System configuration screen reads and writes the REAL `bot_config` table —
no mock. Every key here is a live setting the bot and/or web app reads at
runtime. Types are explicit: value-based guessing is unreliable (e.g.
`cost_other_monthly_usd = 0` is an integer, not a boolean). Any bot_config key
not listed still surfaces under "Other" as free text, so the screen stays
comprehensive as new keys are added. Writes are type-coerced (preserving each
bool key's existing true/false vocabulary so a direct string compare elsewhere
in the code never breaks) and audited per save. Most keys are runtime-effective;
`log_level` is read once at process start (noted in its row).
"""
from __future__ import annotations

import os
from zoneinfo import available_timezones

from .. import config as cfg
from .. import admin_changes, db, service_sql, service_writes

# Every valid IANA timezone name, computed once. Used to validate the
# `web_display_timezone` value on save; the UI offers these as a dropdown so
# nobody has to remember/type an exact zone name.
_TZSET = available_timezones()

# key -> control type: "bool" (toggle), "int" (number), "str" (text).
_TYPES = {
    # bool
    "allow_explain_analyze": "bool", "ast_safety_enabled": "bool",
    "auto_approve_rw_requests": "bool",
    "batch_enabled": "bool", "connection_health_enabled": "bool",
    "csv_import_enabled": "bool",
    "fingerprint_cache_enabled": "bool", "grant_reaper_enabled": "bool",
    "approval_cache_canonical": "bool",
    "kill_switch": "bool", "mssql_trust_server_cert": "bool",
    "pending_expiry_enabled": "bool", "pii_masking_enabled": "bool",
    "pre_flight_explain": "bool", "query_plan_logging": "bool",
    "rating_enabled": "bool", "require_justification": "bool",
    "security_override_ttl_enabled": "bool", "web_auth_slack_enabled": "bool",
    "web_cookie_secure": "bool",
    "ai_enabled": "bool", "ai_user_model_choice": "bool",
    "sql_audit_comment": "bool", "slack_own_ui_super_admin_only": "bool",
    "people_sync_enabled": "bool", "service_door_enabled": "bool",
    # int
    "access_grant_default_days": "int", "auto_approve_max_days": "int",
    "batch_max_items": "int", "connection_health_interval_sec": "int",
    "connection_health_timeout_sec": "int", "cost_avoided_replicas": "int",
    "cost_dba_hourly_usd": "int", "cost_dba_minutes_per_request": "int",
    "cost_other_monthly_usd": "int", "cost_per_replica_monthly_usd": "int",
    "csv_size_mb": "int", "execution_lease_sec": "int",
    "fingerprint_cache_ttl_days": "int", "grant_idle_revoke_days": "int",
    "import_csv_ttl_hours": "int", "import_max_mb": "int",
    "import_max_rows": "int", "import_timeout_sec": "int",
    "max_open_requests_per_user": "int", "max_rows": "int",
    "max_schedule_days": "int", "min_query_length": "int",
    "pending_expiry_hours": "int", "query_timeout_sec": "int",
    "results_ttl_hours": "int", "risk_high_cost": "int",
    "risk_seq_scan_rows": "int", "ro_burst_threshold": "int",
    "ro_burst_window_min": "int", "ro_window_minutes": "int",
    "security_override_ttl_minutes": "int",
    "ai_max_calls_per_hour": "int", "ai_timeout_sec": "int",
    "ai_schema_max_tables": "int", "people_sync_max_disable": "int",
    "service_write_max_per_hour": "int", "service_dm_max_per_hour": "int",
    "service_sql_max_per_hour": "int",
    "super_admin_timeout_max_sec": "int",
    # str
    "auto_approve_feed_channel": "str", "bot_display_icon": "str",
    "bot_display_name": "str", "kill_switch_message": "str", "log_level": "str",
    # `off`, `shadow` (default) or `on`: the column-footprint approval cache.
    "approval_cache_footprint": "str",
    # A comma list of engine ids. Empty is a real value (check every engine),
    # so it must stay free text and never be guessed as anything else.
    "connection_health_exclude_engines": "str",
    "report_start_date": "str", "report_timezone": "str",
    "set_allowed_params": "str", "target_alias_allow_patterns": "str",
    "target_host_allow_patterns": "str", "target_ssl_mode": "str",
    "target_ssl_rootcert": "str", "target_ssl_verify_hosts": "str",
    "target_ssl_verify_exempt_hosts": "str", "target_require_auth": "str",
    "web_base_url": "str",
    "web_repo_slug": "str",
    # `hide` (default) or `show`: whether the Add person picker lists Slack
    # people whose email is outside `web_allowed_email_domain`.
    "people_directory_other_domains": "str",
    # Slack user ids that can use /sql while slack_own_ui_super_admin_only is on.
    "slack_own_ui_allowed_users": "str",
    # The AI assistant. Its own admin form (GET/PUT /api/admin/ai) checks the
    # provider and the model together. This screen shows the same keys.
    "ai_default_provider": "str", "ai_default_model": "str",
    "ai_effort": "str", "ai_instructions": "str",
    # `off` (default), `shadow`, `staging` or `on`: the writes of the service
    # door. Its value looks like a bool, so it must not be guessed as one.
    "service_access_write": "str",
    # `off` (default), `try` or `on`: SQL through the service door. Then the
    # addresses that can send it.
    "service_sql_mode": "str", "service_sql_allowed_sources": "str",
    # An ISO 8601 time with an offset, or empty. Checked on save in `_coerce`.
    "web_employment_outage_until": "str",
    # tz — a validated IANA timezone name, rendered as a searchable dropdown.
    "web_display_timezone": "tz",
}

# ordered groups: (id, title, [keys]). Keys not in any group fall to "Other".
_GROUPS = [
    ("web", "Web app", [
        "web_auth_slack_enabled", "web_base_url", "web_cookie_secure",
        "web_display_timezone", "web_repo_slug",
        "people_directory_other_domains", "web_employment_outage_until"]),
    ("approval", "Approval & review", [
        "require_justification", "pending_expiry_enabled", "pending_expiry_hours",
        "max_open_requests_per_user", "min_query_length", "max_schedule_days"]),
    ("grants", "Grants & RO windows", [
        "grant_idle_revoke_days", "grant_reaper_enabled",
        "security_override_ttl_enabled", "security_override_ttl_minutes",
        "ro_burst_threshold", "ro_burst_window_min", "ro_window_minutes",
        "auto_approve_rw_requests", "auto_approve_max_days",
        "access_grant_default_days",
        "fingerprint_cache_enabled", "fingerprint_cache_ttl_days",
        "approval_cache_canonical", "approval_cache_footprint"]),
    ("execution", "Query execution", [
        "query_timeout_sec", "super_admin_timeout_max_sec",
        "execution_lease_sec", "max_rows",
        "batch_enabled", "batch_max_items", "sql_audit_comment"]),
    ("safety", "Safety & pre-flight", [
        "ast_safety_enabled", "pre_flight_explain", "allow_explain_analyze",
        "query_plan_logging", "risk_high_cost", "risk_seq_scan_rows",
        "set_allowed_params"]),
    ("pii", "Data protection (PII)", ["pii_masking_enabled"]),
    ("ai", "AI assistant", [
        "ai_enabled", "ai_default_provider", "ai_default_model",
        "ai_user_model_choice", "ai_effort", "ai_instructions",
        "ai_max_calls_per_hour", "ai_timeout_sec", "ai_schema_max_tables"]),
    ("targets", "Targets & fleet policy", [
        "target_alias_allow_patterns", "target_host_allow_patterns",
        "target_ssl_mode", "target_ssl_rootcert", "target_ssl_verify_hosts",
        "target_ssl_verify_exempt_hosts", "target_require_auth",
        "mssql_trust_server_cert"]),
    ("health", "Connection health", [
        "connection_health_enabled", "connection_health_interval_sec",
        "connection_health_timeout_sec", "connection_health_exclude_engines"]),
    ("csv", "CSV import", [
        "csv_import_enabled", "csv_size_mb", "import_max_mb", "import_max_rows",
        "import_timeout_sec", "import_csv_ttl_hours"]),
    ("slack", "Slack & notifications", [
        "slack_own_ui_super_admin_only", "slack_own_ui_allowed_users",
        "auto_approve_feed_channel", "kill_switch", "kill_switch_message",
        "bot_display_name", "bot_display_icon", "rating_enabled"]),
    ("cost", "Cost model (metrics)", [
        "cost_dba_minutes_per_request", "cost_dba_hourly_usd",
        "cost_avoided_replicas", "cost_per_replica_monthly_usd",
        "cost_other_monthly_usd"]),
    ("reports", "Reports & metrics", ["report_start_date", "report_timezone"]),
    ("retention", "Retention", ["results_ttl_hours"]),
    # Admin > People sync has the same switch and shows the runs.
    ("people", "People sync", ["people_sync_enabled", "people_sync_max_disable"]),
    # The service door /api/service/v1 (docs/AUTH.md section 10).
    ("service", "Service door", ["service_door_enabled", "service_access_write",
                                 "service_write_max_per_hour",
                                 "service_dm_max_per_hour", "service_sql_mode",
                                 "service_sql_allowed_sources",
                                 "service_sql_max_per_hour"]),
    ("system", "System", ["log_level"]),
]

_TRUTHY = {"1", "true", "yes", "on"}


def _kind(key: str, value) -> str:
    if key in _TYPES:
        return _TYPES[key]
    s = (str(value) if value is not None else "").strip().lower()
    if s in {"on", "off", "true", "false", "yes", "no"}:
        return "bool"
    try:
        int(s)
        return "int"
    except ValueError:
        return "str"


def _label(key: str) -> str:
    return key.replace("_", " ").strip().capitalize()


def build_config(for_super: bool = True) -> dict:
    """Read bot_config and shape it into typed, grouped items for the screen.

    For a Jr DBA (`for_super=False`) the value of a token, a password or a key
    is hidden. `locked` marks a setting that the person cannot ask to change."""
    rows = db.fetch_all(
        "SELECT key, value, description, updated_at FROM bot_config ORDER BY key")
    if not for_super:
        rows = [{**r, "value": admin_changes.HIDDEN}
                if r["value"] and admin_changes.is_secret_setting(r["key"]) else r
                for r in rows]
    by_key = {r["key"]: r for r in rows}
    used: set[str] = set()

    def item(key: str):
        r = by_key.get(key)
        if not r:
            return None
        used.add(key)
        return {
            "key": key, "label": _label(key), "value": r["value"],
            "type": _kind(key, r["value"]), "description": r["description"] or "",
            "updatedAt": r["updated_at"].isoformat() if r["updated_at"] else None,
            **({} if for_super or admin_changes.requestable_setting(key, _TYPES)
               else {"locked": True}),
        }

    groups = []
    for gid, title, keys in _GROUPS:
        items = [it for it in (item(k) for k in keys) if it]
        if items:
            groups.append({"id": gid, "title": title, "items": items})
    other = [it for it in (item(r["key"]) for r in rows if r["key"] not in used) if it]
    if other:
        groups.append({"id": "other", "title": "Other", "items": other})

    values = {r["key"]: r["value"] for r in rows}
    return {"groups": groups, "values": values}


# Int keys where a non-positive value would DISABLE a safety limit (a 0/blank
# timeout means "no timeout", a 0 lease means "reconcile immediately"), so they
# must be >= 1. Other ints are merely required to be non-negative.
_MUST_BE_POSITIVE = frozenset({
    "query_timeout_sec", "execution_lease_sec", "import_timeout_sec",
    "max_rows", "import_max_rows", "min_query_length",
    "max_open_requests_per_user",
    # 0 would mean "wait for ever" to a driver, and "check on every run" for
    # the interval: the spacing that keeps an idle service asleep.
    "connection_health_timeout_sec", "connection_health_interval_sec",
})


# Int keys with a closed range, as (lowest, highest). A value outside it is
# refused, and a refused value is an error on the save, not a skipped key
# (`apply_config`). `auto_approve_max_days` is the longest an auto-approve rule
# made in the app may last. Blank, 0, a negative number and a number above 365
# are all refused: the limit must not be switchable into "no limit" from here.
# `access_grant_default_days` is how long a grant lasts when an access-request
# approval gives it no other end. The same range, for the same reason: 0 or a
# blank must not turn the default into "no end".
_RANGES = {
    "auto_approve_max_days": (1, 365),
    "access_grant_default_days": (1, 365),
    # The same bounds as ai.settings() clamps to.
    "ai_max_calls_per_hour": (1, 1000),
    "ai_timeout_sec": (10, 600),
    "ai_schema_max_tables": (0, 300),
    # The same bounds as service_writes.max_per_hour() reads.
    "service_write_max_per_hour": service_writes.MAX_PER_HOUR_RANGE,
    "service_dm_max_per_hour": (1, 1000),
    "service_sql_max_per_hour": service_sql.MAX_PER_HOUR_RANGE,
}


def _coerce(raw, kind: str, current: str | None, key: str | None = None) -> str | None:
    """Normalize an incoming value to what bot_config should store. Bools keep
    the key's existing true/false vocabulary so a `== 'true'` check elsewhere
    never breaks. Ints must parse and pass a range check (no negatives; the
    safety-limit keys must be positive; a key in `_RANGES` must sit in its
    range). Strings pass through (empty allowed)."""
    s = "" if raw is None else str(raw).strip()
    if kind == "bool":
        truthy = s.lower() in _TRUTHY
        cur_l = (current or "").strip().lower()
        if cur_l in {"true", "false"}:
            return "true" if truthy else "false"
        if cur_l in {"1", "0"}:
            return "1" if truthy else "0"
        return "on" if truthy else "off"
    if kind == "int":
        try:
            n = int(float(s))
        except (ValueError, TypeError, OverflowError):
            return None
        if n < 0:
            return None  # config values are never negative
        if n == 0 and key in _MUST_BE_POSITIVE:
            return None  # 0 here would disable a safety limit
        if key in _RANGES and not _RANGES[key][0] <= n <= _RANGES[key][1]:
            return None
        return str(n)
    if kind == "tz":
        # Only a real IANA zone can be saved — a bad value would break the
        # client's Intl.DateTimeFormat. Reject (None = skip) anything else.
        return s if s in _TZSET else None
    if key == "target_ssl_mode":
        # libpq refuses any other word, and this one reaches every connection.
        return s if s in _SSLMODES else None
    if key == "target_require_auth":
        # The stored form is the form libpq reads. apply_config() refuses a
        # value libpq does not know, and says why.
        return cfg.clean_require_auth(s)
    if key == "approval_cache_footprint":
        s = s.lower()
        return s if s in {"off", "shadow", "on"} else None
    if key == "service_access_write":
        s = s.lower()
        return s if s in service_writes.MODES else None
    if key == "service_sql_mode":
        s = s.lower()
        return s if s in service_sql.MODES else None
    if key == "web_employment_outage_until":
        # Empty ends the outage. Any other value must be a time that
        # `deps.outage_pass` uses: with an offset, ahead, and not too far ahead.
        from . import deps
        if s and not deps.outage_until_usable(deps.parse_outage_until(s)):
            return None
        return s
    return s


_SSLMODES = frozenset({"disable", "allow", "prefer", "require", "verify-ca",
                       "verify-full"})
_TLS_KEYS = frozenset({"target_ssl_mode", "target_ssl_rootcert",
                       "target_ssl_verify_hosts"})


def _tls_settings_hold(pending: dict) -> str | None:
    """Refuse a TLS change that would fail connections on the next query.

    A verifying mode, or a host on the verify list, checks certificates against
    `target_ssl_rootcert`. Without that file libpq looks for one in the service
    user's home and, finding none, refuses every connection it was asked to
    verify. The file is looked up on this host, where both services run."""
    mode = (pending.get("target_ssl_mode") or "require").strip()
    hosts = (pending.get("target_ssl_verify_hosts") or "").strip()
    if mode not in ("verify-ca", "verify-full") and not hosts:
        return None
    path = (pending.get("target_ssl_rootcert") or "").strip()
    if not path:
        return ("target_ssl_rootcert must name a CA file. Without one, "
                "QueryHub cannot verify certificates.")
    if not (os.path.isfile(path) and os.access(path, os.R_OK)):
        return f"target_ssl_rootcert: {path} is not a readable file on this host."
    return None


def _lease_covers_timeout(pending: dict) -> str | None:
    """Reject a change that would let the orphan reconciler kill live queries.

    `execution_lease_sec` is how long an 'executing' row may sit before it is
    treated as orphaned; `query_timeout_sec` is how long a query may actually
    run. If the lease drops to or below the timeout, a perfectly healthy
    long-running query gets reconciled to 'failed' underneath itself — and the
    two keys are edited independently, so nothing connected them. Requires the
    lease to exceed the timeout with room for result streaming."""
    try:
        lease = int(pending.get("execution_lease_sec"))
        timeout = int(pending.get("query_timeout_sec"))
    except (TypeError, ValueError):
        return None
    if lease <= timeout:
        return (f"execution_lease_sec ({lease}) must be greater than "
                f"query_timeout_sec ({timeout}). Otherwise the orphan "
                "reconciler fails queries that are still running.")
    if lease < timeout + 30:
        return (f"execution_lease_sec ({lease}) leaves no margin over "
                f"query_timeout_sec ({timeout}). Set the lease at least 30s "
                "above the timeout. Result streaming and delivery need that time.")
    return None


def apply_config(changes: dict, cur) -> list[dict]:
    """Write the changed keys inside the caller's transaction cursor. Only keys
    that already exist in bot_config are editable (never inject new keys).
    Returns the list of {key, from, to} actually changed, for the audit row.

    Raises ValueError when a change would break a cross-key invariant."""
    cur.execute("SELECT key, value FROM bot_config")
    current = {r["key"]: r["value"] for r in cur.fetchall()}

    # Validate cross-key invariants against the POST-change state, so it holds
    # whether one key or both are being edited in this request.
    post = dict(current)
    for k, raw in (changes or {}).items():
        if k in current:
            v = _coerce(raw, _kind(k, current[k]), current[k], key=k)
            if v is not None:
                post[k] = v
            elif k in _RANGES:
                # A refused value of a ranged key is said, not skipped: a save
                # that quietly keeps the old limit reads as a save that worked.
                lo, hi = _RANGES[k]
                raise ValueError(f"{k} must be a whole number from {lo} to {hi}.")
    problem = _lease_covers_timeout(post)
    if not problem and _TLS_KEYS & set(changes or {}):
        problem = _tls_settings_hold(post)
    if not problem and "target_require_auth" in (changes or {}):
        # A value libpq cannot read stops every PostgreSQL target. So the
        # save is refused with the reason, not skipped.
        problem = cfg.require_auth_problem(post.get("target_require_auth"))
    if not problem and "service_sql_allowed_sources" in (changes or {}):
        problem = service_sql.sources_problem(post.get("service_sql_allowed_sources"))
    if problem:
        raise ValueError(problem)

    applied: list[dict] = []
    for key, raw in (changes or {}).items():
        if key not in current:
            continue
        val = _coerce(raw, _kind(key, current[key]), current[key], key=key)
        if val is None or val == current[key]:
            continue
        cur.execute(
            "UPDATE bot_config SET value = %s, updated_at = NOW() WHERE key = %s",
            (val, key))
        applied.append({"key": key, "from": current[key], "to": val})
    return applied
