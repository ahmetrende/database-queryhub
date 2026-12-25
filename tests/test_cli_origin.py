"""A request from the qh command says so, and nobody can turn that into more."""
import pytest

from queryhub import origins
from queryhub.web import routes_queries, sessions


@pytest.mark.parametrize("claims, origin", [
    ({"provider": "local", "client": "cli"}, "cli"),
    ({"provider": "local"}, "web"), ({"provider": "companysso"}, "web"),
    ({"provider": "idp", "client": "cli"}, "idp")])
def test_the_origin_comes_from_the_session(claims, origin):
    assert routes_queries._origin_for(claims) == origin


def test_the_token_carries_the_mark_only_for_the_command():
    who = {"slack_user_id": "local:one", "provider": "local"}
    assert "client" not in sessions.verify_access(sessions.mint_access(who, 1))
    got = sessions.verify_access(sessions.mint_access({**who, "client": "cli"}, 1))
    assert got["client"] == "cli"


def test_the_label():
    assert origins.label("cli") == "qh" and origins.CLI in origins.ORDER
