"""Slack is not a dependency of QueryHub.

On 2026-12-23 the host lost its route to Slack. One web submit then took 4 to
14 minutes, because each Slack message waited for the full client timeout.
The bot waited in its start for longer than the systemd watchdog allows, and
systemd killed it 18 times.

Now every Slack Web API client comes from `slack_client.make`. It asks one
short TCP probe first and raises at once while Slack is not reachable. The bot
starts without Slack and connects when Slack answers.

No network: the probe and the SDK call are faked.
"""
import inspect
import pathlib
import urllib.error

import pytest

from queryhub import slack_client as sc

SRC = pathlib.Path(sc.__file__).parent


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    sc.reset()
    for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.delenv(k, raising=False)
    yield
    sc.reset()


def probes(monkeypatch, answer):
    """Fake the TCP probe. Returns the list of probed (host, port)."""
    seen = []

    def fake(host, port):
        seen.append((host, port))
        return answer() if callable(answer) else answer
    monkeypatch.setattr(sc, "_probe", fake)
    return seen


def sent(monkeypatch, result=None, error=None):
    """Fake the SDK's own api_call. Returns the list of sent methods."""
    from slack_sdk import WebClient
    calls = []

    def fake(self, api_method, **kw):
        calls.append(api_method)
        if error is not None:
            raise error
        return result if result is not None else {"ok": True}
    monkeypatch.setattr(WebClient, "api_call", fake)
    return calls


# --- the client ---------------------------------------------------------------

def test_a_call_is_not_sent_while_slack_is_not_reachable(monkeypatch):
    probes(monkeypatch, False)
    calls = sent(monkeypatch)
    client = sc.make(token="xoxb-example")
    with pytest.raises(sc.SlackUnreachable) as e:
        client.chat_postMessage(channel="C0EXAMPLE", text="hello")
    assert "chat.postMessage was not sent" in str(e.value)
    assert calls == []


def test_one_probe_answers_for_every_client_in_the_process(monkeypatch):
    """A web submit sends several messages. They must not each wait."""
    seen = probes(monkeypatch, False)
    sent(monkeypatch)
    for _ in range(5):
        with pytest.raises(sc.SlackUnreachable):
            sc.make(token="xoxb-example").chat_postMessage(channel="C0EXAMPLE", text="x")
    assert seen == [("slack.com", 443)]


def test_a_reachable_slack_gets_the_call(monkeypatch):
    seen = probes(monkeypatch, True)
    calls = sent(monkeypatch)
    client = sc.make(token="xoxb-example")
    assert client.auth_test() == {"ok": True}
    client.users_info(user="U0EXAMPLE001")
    assert calls == ["auth.test", "users.info"]
    assert len(seen) == 1, "the answer is kept for a short time"


def test_a_transport_error_marks_slack_down_for_the_next_call(monkeypatch):
    seen = probes(monkeypatch, True)
    calls = sent(monkeypatch, error=urllib.error.URLError("timed out"))
    client = sc.make(token="xoxb-example")
    with pytest.raises(urllib.error.URLError):
        client.auth_test()
    with pytest.raises(sc.SlackUnreachable):
        client.auth_test()
    assert calls == ["auth.test"], "the second call was not sent"
    assert len(seen) == 1


def test_the_answer_expires_and_slack_is_asked_again(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(sc.time, "monotonic", lambda: now[0])
    state = [False]
    seen = probes(monkeypatch, lambda: state[0])
    calls = sent(monkeypatch)
    client = sc.make(token="xoxb-example")
    with pytest.raises(sc.SlackUnreachable):
        client.auth_test()
    state[0] = True
    now[0] += sc.DOWN_TTL_SEC - 1
    with pytest.raises(sc.SlackUnreachable):
        client.auth_test()
    now[0] += 2
    client.auth_test()
    assert calls == ["auth.test"]
    assert len(seen) == 2


def test_an_api_error_is_not_an_outage(monkeypatch):
    """Slack answered. The breaker stays closed."""
    from slack_sdk.errors import SlackApiError
    probes(monkeypatch, True)
    sent(monkeypatch, error=SlackApiError("no", {"error": "channel_not_found"}))
    client = sc.make(token="xoxb-example")
    for _ in range(2):
        with pytest.raises(SlackApiError):
            client.chat_postMessage(channel="C0EXAMPLE", text="x")
    assert sc.reachable() is True


def test_a_proxy_skips_the_direct_probe(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    seen = probes(monkeypatch, False)
    calls = sent(monkeypatch)
    sc.make(token="xoxb-example").auth_test()
    assert seen == [] and calls == ["auth.test"]


def test_the_probe_is_short_and_the_call_timeout_is_not_cut():
    """A result upload needs the long timeout. Only the probe is short."""
    assert sc.PROBE_TIMEOUT_SEC <= 5
    assert sc.make(token="xoxb-example").timeout == 30
    assert sc.make(token="xoxb-example", timeout=10).timeout == 10


def test_every_client_in_the_package_comes_from_the_factory():
    """A plain WebClient(...) brings the long wait back."""
    bad = []
    for p in SRC.rglob("*.py"):
        if p.name == "slack_client.py":
            continue
        for n, line in enumerate(p.read_text().splitlines(), 1):
            if "WebClient(" in line and not line.lstrip().startswith("#"):
                bad.append(f"{p.relative_to(SRC)}:{n}")
    assert bad == []


# --- the bot start ------------------------------------------------------------

def test_the_bot_does_not_ask_slack_before_it_starts():
    from queryhub import main
    src = inspect.getsource(main.main)
    assert "token_verification_enabled=False" in src
    assert "App(client=slack_client.make(" in src
    assert "= App(token=" not in src
    # The token check runs only when Slack answers.
    assert src.index("if slack_client.reachable():") < src.index("app.client.auth_test()")


def test_a_failed_connect_does_not_end_the_bot(caplog):
    from queryhub import main

    class Handler:
        def __init__(self):
            self.tries = 0

        def connect(self):
            self.tries += 1
            raise sc.SlackUnreachable("Slack is not reachable")

    h = Handler()
    with caplog.at_level("WARNING", logger="queryhub"):
        assert main._connect(h, app=None, first=True) is False
        assert main._connect(h, app=None, first=False) is False
    assert h.tries == 2
    warned = [r for r in caplog.records if "runs without Slack" in r.getMessage()]
    assert len(warned) == 1, "an outage does not fill the journal"


def test_a_connect_that_works_says_so_and_tells_the_admins(monkeypatch, caplog):
    from queryhub import main
    told = []
    monkeypatch.setattr(main.notifications, "announce_restart",
                        lambda client, service: told.append(service))

    class Handler:
        def connect(self):
            return None

    class App:
        client = object()

    with caplog.at_level("INFO", logger="queryhub"):
        assert main._connect(Handler(), App(), first=False) is True
    assert any("Bolt app is running" in r.getMessage() for r in caplog.records)
    assert len(told) == 1


def test_the_main_loop_tries_the_connect_again():
    from queryhub import main
    src = inspect.getsource(main.main)
    assert "if not connected and time.monotonic() >= next_try:" in src
    assert "SLACK_CONNECT_RETRY_SEC" in src
