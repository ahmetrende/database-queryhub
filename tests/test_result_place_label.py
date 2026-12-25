"""The "result:" words on a Slack card say where the result goes.

Only a Slack request gets a result file in Slack. A web, IdP, MCP or qh request
stores `result_format = 'csv'` too, and the card must not call that a CSV file.
"""
import pytest

from queryhub import origins
from queryhub.slack_app import notifications


def _label(**over):
    request = {"wants_result": True, "result_format": "csv", "origin": "slack"}
    request.update(over)
    return notifications._fmt_result_format(request)


def test_a_slack_request_names_the_file_type():
    assert _label() == "CSV file"
    assert _label(result_format="xlsx") == "Excel file"
    assert _label(wants_result=False) == "no file"
    assert _label(origin=None) == "CSV file"


@pytest.mark.parametrize("origin, words", [
    (origins.WEB, "in QueryHub"),
    (origins.IDP, "in the IdP panel"),
    (origins.MCP, "in the MCP client"),
    (origins.CLI, "in the terminal"),
    ("a-new-door", "not in Slack"),
])
def test_another_door_names_the_place_and_never_a_file(origin, words):
    assert _label(origin=origin) == words
    assert "CSV" not in _label(origin=origin, wants_result=False)


def test_every_known_door_but_slack_has_a_place():
    for door in origins.ORDER:
        assert (origins.result_place(door) is None) == (door == origins.SLACK)


def test_a_request_that_asks_for_slack_too_names_both(monkeypatch):
    assert _label(origin=origins.WEB, result_to_slack=True) == "in QueryHub and a CSV file in Slack"
    monkeypatch.setattr(notifications.cfg, "get_bool",
                        lambda key, default=False: key == "web_result_to_slack")
    assert _label(origin=origins.IDP) == "in the IdP panel and a CSV file in Slack"
    assert _label(origin=origins.IDP, result_format="xlsx") == (
        "in the IdP panel and an Excel file in Slack")
    assert _label() == "CSV file"
