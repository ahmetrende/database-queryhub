"""Password masking: the shared cases and the recursive walker.

The cases in tests/fixtures/password_mask_cases.json also run against the
JavaScript port (QueryHubWeb/app/test/password-mask.test.mjs). Both ports must
give the same answer.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from queryhub import query_safety as qs

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "password_mask_cases.json").read_text("utf-8"))


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_shared_cases(case: dict[str, str]) -> None:
    assert qs.mask_password_literals(case["input"]) == case["expected"]


def test_walker_masks_nested_string_values() -> None:
    data = {
        "tabs": [{"id": "t1", "sql": "ALTER ROLE a PASSWORD 'Secret1'"},
                 {"id": "t2", "sql": "SELECT 1"}],
        "meta": {"note": ["CREATE LOGIN b WITH PASSWORD = N'p2'"]},
    }
    out = qs.mask_password_literals_in(data)
    assert out["tabs"][0]["sql"] == "ALTER ROLE a PASSWORD '***REDACTED***'"
    assert out["tabs"][1]["sql"] == "SELECT 1"
    assert out["meta"]["note"] == ["CREATE LOGIN b WITH PASSWORD = '***REDACTED***'"]
    assert "Secret1" not in json.dumps(out) and "p2" not in json.dumps(out)


def test_walker_leaves_keys_alone() -> None:
    key = "PASSWORD 'k'"
    assert qs.mask_password_literals_in({key: "x"}) == {key: "x"}


def test_walker_leaves_non_strings_alone() -> None:
    data: dict[str, Any] = {"n": 5, "f": 1.5, "b": True, "z": None, "l": [1, None, False]}
    assert qs.mask_password_literals_in(data) == data


def test_walker_does_not_change_its_input() -> None:
    data = {"sql": "ALTER ROLE a PASSWORD 'x'"}
    qs.mask_password_literals_in(data)
    assert data == {"sql": "ALTER ROLE a PASSWORD 'x'"}
