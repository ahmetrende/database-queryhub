"""The gate of the service door: `require_service(scope)`.

Each route on `/api/service/v1` uses this dependency, and no route there uses
`deps.current_user`. So a session cookie or a portal assertion never opens a
service route, and a service key never opens an `/api/admin` route: there the
key is read as a session token, the token check fails and the answer is 401.

The gate makes its checks in this order. The first check that fails sets the
answer:

1. A request that carries an identity assertion gets 401. The door does not
   accept a person, so the assertion is not judged, and its single-use id is
   not spent.
2. The key is missing, wrong, disabled or revoked: 401 `unauthenticated`.
3. `service_door_enabled` is not `on`: 403 `service_door_closed`.
4. The key does not hold the scope of the route: 403 `scope_missing`.

The door key is read on each call, so a change needs no restart. An unset or
unknown value reads as off.
"""
from __future__ import annotations

import logging
from collections.abc import Callable

from fastapi import Request

from .. import config as cfg
from .. import service_keys
from . import deps

log = logging.getLogger(__name__)

#: The bot_config key that opens the door. Absent means off.
DOOR_KEY = "service_door_enabled"

# The attribute that each gate function carries. tests/test_service_routes_gated
# reads it to prove that every route on the router has a gate.
SCOPE_ATTR = "__service_scope__"


def door_open() -> bool:
    """True only when `service_door_enabled` is `on`. A typo reads as off."""
    val = (cfg.get_setting("service_door_enabled", "off") or "off").strip().lower()
    return val in {"on", "true", "1", "yes"}


def _bearer(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth[:7].lower() != "bearer ":
        return None
    return auth[7:].strip() or None


def require_service(scope: str) -> Callable[[Request], service_keys.ServicePrincipal]:
    """A FastAPI dependency that admits a service key with `scope`."""
    if scope not in service_keys.SCOPES:
        raise ValueError(f"unknown scope {scope!r}")

    def gate(request: Request) -> service_keys.ServicePrincipal:
        if request.headers.get(deps.ASSERTION_HEADER):
            raise deps._error(401, "unauthenticated",
                              "Refused: the service door does not accept an "
                              "identity assertion. Send a service key.")
        principal = service_keys.authenticate(_bearer(request))
        if principal is None:
            raise deps._error(401, "unauthenticated",
                              "Refused: the service key is missing or not valid.")
        if not door_open():
            raise deps._error(403, "service_door_closed",
                              "Refused: the service door is closed. An operator "
                              "sets service_door_enabled to on.")
        if scope not in principal.scopes:
            raise deps._error(403, "scope_missing",
                              f"Refused: the service key does not have the "
                              f"{scope} scope.")
        request.state.service_principal = principal
        return principal

    setattr(gate, SCOPE_ATTR, scope)
    gate.__name__ = f"require_service_{scope.replace(':', '_')}"
    return gate
