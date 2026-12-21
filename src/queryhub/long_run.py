"""How long a super-admin request may run.

A super-admin may raise `statement_timeout` (and `lock_timeout`) up to
`super_admin_timeout_max_sec`, 3600 s by default. Every other requester
keeps the `query_timeout_sec` limit (300 s).

Three other limits stop a running request: the worker budget
(`exec_job_budget_sec`), the runaway watchdog (`execution_runaway_sec`) and
the orphan lease (`execution_lease_sec`). A super-admin request gets the same
extra time on each of them. The statement timeout then stays the first limit
that fires, as it does for every other request.
"""
from __future__ import annotations

import logging

from . import config as cfg

log = logging.getLogger(__name__)

DEFAULT_MAX_SEC = 3600


def _base_sec() -> int:
    return cfg.get_int("query_timeout_sec", 300)


def max_sec() -> int:
    """The highest statement timeout a super-admin may set, in seconds.
    Never below `query_timeout_sec`."""
    try:
        return max(_base_sec(), cfg.get_int("super_admin_timeout_max_sec",
                                            DEFAULT_MAX_SEC))
    except Exception:  # noqa: BLE001 — a config read must not block a check
        return DEFAULT_MAX_SEC


def extra_sec(requester: str | None) -> int:
    """The extra seconds that the budget, the watchdog and the lease give to
    a request of `requester`. 0 for a requester who is not a super-admin.

    A failed read gives 0: the request then gets the normal limits."""
    if not requester:
        return 0
    try:
        from . import admins
        if not admins.is_super_admin(requester):
            return 0
        return max(0, max_sec() - _base_sec())
    except Exception:  # noqa: BLE001
        log.warning("could not read the super-admin time limit for %s",
                    requester, exc_info=True)
        return 0


class ExtraCache:
    """`extra_sec` for many rows of one sweep, with one lookup per person."""

    def __init__(self) -> None:
        self._seen: dict[str | None, int] = {}

    def __call__(self, requester: str | None) -> int:
        if requester not in self._seen:
            self._seen[requester] = extra_sec(requester)
        return self._seen[requester]
