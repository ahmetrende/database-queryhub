"""Match a typed server name to a connection, for the admin side of an
access request.

With the request-access list off, a requester types the server name, and
QueryHub never looks it up for them: a lookup would tell them which names
exist. The admin card does the lookup instead. This module gives the card:

1. The exact match, when exactly one connection has that name. The card
   shows it in green, or in yellow when the connection is disabled.
2. Up to five similar connections (pg_trgm), when there is no single exact
   match. The admin picks one, and the pick is saved at once.

The cloud of a connection comes from its host, never from a fixed list of
clouds. `provider_of()` takes the domain after the first label of the host.
A known domain suffix gets a short label from `PROVIDER_LABELS`, which is
data. An unknown suffix shows the domain as it is, so a new cloud works with
no code change.
"""
from __future__ import annotations

import ipaddress

from . import db

#: Short labels for known host suffixes. Data, not branching code: add a row
#: for a new cloud. A host that matches no row shows its parsed domain.
PROVIDER_LABELS: tuple[tuple[str, str], ...] = (
    ("amazonaws.com", "AWS"),
    ("myhuaweicloud.com", "Huawei"),
    ("clickhouse.cloud", "ClickHouse Cloud"),
)

#: How many similar connections the card shows.
MAX_CANDIDATES = 5

#: A similar connection must score at least this much (pg_trgm similarity,
#: 0 to 1). Below it the names share almost nothing.
MIN_SCORE = 0.2

#: Text that means "every database". The form has an "All databases" option
#: for that, so these words in the database field are refused.
ALL_DATABASE_WORDS = frozenset({"*", "all", "all databases", "t\u00fcm\u00fc", "tumu",
                                "hepsi", "t\u00fcm", "tum"})


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def clean_host(text: str | None) -> str:
    """The typed server, lower case, with no scheme, user, path or port."""
    value = (text or "").strip().lower()
    if "://" in value:
        value = value.split("://", 1)[1]
    value = value.split("/", 1)[0]
    if "@" in value:
        value = value.rsplit("@", 1)[1]
    if value.count(":") == 1:                 # host:port, not an IPv6 address
        value = value.split(":", 1)[0]
    return value.strip(".")


def split_host(text: str | None) -> tuple[str, str | None]:
    """(first label, domain after it). The domain is None for a bare name or
    an IP address."""
    value = clean_host(text)
    if not value or _is_ip(value) or "." not in value:
        return value, None
    first, rest = value.split(".", 1)
    return first, rest or None


def provider_of(host: str | None) -> dict | None:
    """Where a host runs: {"key", "label", "domain"}, or None for a bare name
    or an IP address.

    `domain` is the part after the first label. `label` is the short name
    from `PROVIDER_LABELS`, or the domain itself when no row matches. `key`
    groups hosts of the same cloud: the label for a known suffix, the domain
    otherwise."""
    _, domain = split_host(host)
    if not domain:
        return None
    for suffix, label in PROVIDER_LABELS:
        if domain == suffix or domain.endswith("." + suffix):
            return {"key": label, "label": label, "domain": domain}
    return {"key": domain, "label": domain, "domain": domain}


def requested_server(row: dict) -> str | None:
    """The server text the requester typed, or None when the request named a
    connection. Read from the dedupe key first (its shape is fixed, see
    `access_requests.FREE_TEXT_MARK`), then from the `[server: X]` prefix of
    the reason."""
    from .access_requests import FREE_TEXT_MARK
    key = row.get("attempted_query") or ""
    if key.startswith(FREE_TEXT_MARK):
        body = key[len(FREE_TEXT_MARK):]
        parts = body.rsplit("|", 2)
        server = parts[0] if len(parts) == 3 else body
        return server.strip() or None
    reason = row.get("reason") or ""
    if reason.startswith("[server: "):
        end = reason.find("]")
        if end > 0:
            return reason[len("[server: "):end].strip() or None
    return None


def _rows(first: str, text: str, exclude: set[int]) -> list[dict]:
    """Primary connections ranked by name similarity to the typed text."""
    return db.fetch_all(
        "SELECT id, alias, host, enabled, "
        "       GREATEST(similarity(lower(alias), %s), "
        "                similarity(lower(alias), %s), "
        "                similarity(lower(split_part(host, '.', 1)), %s)"
        "       ) AS score "
        "  FROM target_servers "
        " WHERE deleted_at IS NULL AND replica_of IS NULL "
        "   AND NOT (id = ANY(%s)) "
        " ORDER BY score DESC, enabled DESC, alias "
        " LIMIT 50",
        (first, text, first, list(exclude)),
    )


def _entry(row: dict, score: float, database: str | None) -> dict:
    prov = provider_of(row.get("host"))
    out = {
        "id": int(row["id"]),
        "alias": row["alias"],
        "host": row.get("host"),
        "provider": prov["label"] if prov else None,
        "enabled": bool(row.get("enabled")),
        "score": round(float(score), 2),
        "hasDatabase": None,
    }
    if database:
        from .db_scope import catalog_databases
        known = catalog_databases(int(row["id"]))
        if known:
            out["hasDatabase"] = database in known
    return out


def match(text: str | None, database: str | None = None) -> dict:
    """The exact match and the similar connections for a typed server.

    {"exact": entry | None, "candidates": [entry, ...]}

    The rules:

    1. A typed host with a domain matches a connection with the same full
       host. With no such host, similar connections come only from the same
       cloud: the same name can exist on two clouds.
    2. A bare name matches a connection whose alias, or the first label of
       whose host, is the same name.
    3. `exact` is set only when exactly one connection matches. Two or more
       go to `candidates`, each with its cloud, and none is green.
    """
    from . import grants
    host = clean_host(text)
    if not host:
        return {"exact": None, "candidates": []}
    first, domain = split_host(host)
    rows = _rows(first, host, grants.control_plane_target_ids())

    if domain:
        exact = [r for r in rows if clean_host(r.get("host")) == host]
        want = (provider_of(host) or {}).get("key")
        pool = [r for r in rows
                if (provider_of(r.get("host")) or {}).get("key") == want]
    else:
        exact = [r for r in rows
                 if (r["alias"] or "").lower() == host
                 or split_host(r.get("host"))[0] == host]
        pool = rows

    if len(exact) == 1:
        return {"exact": _entry(exact[0], 1.0, database), "candidates": []}
    exact_ids = {int(r["id"]) for r in exact}
    out = [_entry(r, 1.0, database) for r in exact]
    for r in pool:
        if len(out) >= MAX_CANDIDATES:
            break
        if int(r["id"]) in exact_ids or float(r["score"] or 0) < MIN_SCORE:
            continue
        out.append(_entry(r, float(r["score"]), database))
    return {"exact": None, "candidates": out}
