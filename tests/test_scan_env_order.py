"""The scan gates load one connection source, and the denylist file wins.

Three scripts read the denylist from the bot DB: the commit-msg hook, the
pre-push hook and the maintainer's pull request gate. Each can take the
connection from the denylist credentials file (a read-only DB role) or from
the maintainer's env file. With the denylist file present, a script must not
load the maintainer's file too: that file opens the bot's own environment,
which the scan does not need.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COMMIT_MSG = ROOT / "scripts" / "hooks" / "commit-msg"
ALL_GATES = [
    COMMIT_MSG,
    ROOT / "scripts" / "hooks" / "pre-push",
    ROOT / "scripts" / "check_pr.sh",
]
# The published tree holds only the commit-msg hook. The scanner and the two
# other gates are operator-only. Check each gate that this tree holds.
GATES = [gate for gate in ALL_GATES if gate.exists()]
MAINTAINER_ENV = "/etc/queryhub/" + "env"


def test_the_commit_msg_hook_is_always_checked():
    assert COMMIT_MSG in GATES

BLOCK = re.compile(
    r'^set -a\n'
    r'if \[ -r "\$CONTRIB_ENV" \]; then\n'
    r'(?P<denylist>.*?)'
    r'^elif \[ -r ' + re.escape(MAINTAINER_ENV) + r' \]; then\n'
    r'(?P<maintainer>.*?)'
    r'^fi\n'
    r'set \+a\n',
    re.S | re.M)


def _code(text: str) -> str:
    """The script with its comment lines taken out."""
    return "\n".join(line for line in text.splitlines()
                     if not line.lstrip().startswith("#")) + "\n"


@pytest.mark.parametrize("gate", GATES, ids=lambda p: p.name)
def test_the_denylist_file_is_the_first_choice(gate):
    block = BLOCK.search(_code(gate.read_text(encoding="utf-8")))
    assert block, f"{gate.name} must choose one connection source with if / elif"
    assert '. "$CONTRIB_ENV"' in block["denylist"]
    assert "SECRETS_ENC_PATH=/nonexistent/" in block["denylist"]
    assert MAINTAINER_ENV not in block["denylist"]
    assert f". {MAINTAINER_ENV}" in block["maintainer"]


@pytest.mark.parametrize("gate", GATES, ids=lambda p: p.name)
def test_the_maintainer_file_is_loaded_in_one_place_only(gate):
    code = _code(gate.read_text(encoding="utf-8"))
    assert code.count(f". {MAINTAINER_ENV}") == 1
    assert code.count(MAINTAINER_ENV) == 2  # the test and the load, both in the elif branch


@pytest.mark.parametrize("gate", GATES, ids=lambda p: p.name)
def test_the_file_path_can_be_set(gate):
    code = gate.read_text(encoding="utf-8")
    assert ('CONTRIB_ENV="${QH_DENYLIST_ENV:-${XDG_CONFIG_HOME:-$HOME/.config}'
            '/queryhub/denylist.env}"') in code
