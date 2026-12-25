"""The qh command (cli/qh.py) against a small fake server.

What must hold: a write is never sent without its code, the code sends exactly
the text that was shown, once, and no password comes from a program.
"""
import importlib.util
import json
import os
import stat
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "qh_cli", Path(__file__).resolve().parents[1] / "cli" / "qh.py")
qh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qh)

WRITE = "UPDATE t SET a = 1 WHERE id = 2"


@pytest.fixture
def server(tmp_path, monkeypatch):
    box = {"calls": [], "answers": {}, "cookies": []}

    class H(BaseHTTPRequestHandler):
        def _go(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"null")
            path = self.path.removeprefix("/api")
            box["calls"].append((self.command, path, body))
            box["cookies"].append(self.headers.get("Cookie"))
            answer = box["answers"].get(f"{self.command} {path.split('?')[0]}", (200, {}))
            if isinstance(answer, list):
                answer = answer.pop(0) if len(answer) > 1 else answer[0]
            status, out = answer
            self.send_response(status)
            if path.startswith("/auth/"):
                self.send_header("Set-Cookie", "qh_session=s2; Path=/; HttpOnly")
                self.send_header("Set-Cookie", "qh_refresh=r2; Path=/api/auth; HttpOnly")
            self.end_headers()
            self.wfile.write(json.dumps(out).encode())
        do_GET = do_POST = _go

        def log_message(self, *a):
            pass
    http = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    monkeypatch.setattr(qh, "URL", f"http://127.0.0.1:{http.server_port}")
    monkeypatch.setattr(qh, "HOME", tmp_path / "qh")
    qh._write(qh._session_file(), json.dumps({"cookies": {"qh_session": "s1",
                                                          "qh_refresh": "r1"}}))
    box["answers"].update({
        "POST /classify": (200, {"tier": "RW", "statements": 1, "willAutoApprove": False,
                                 "requiresJustification": True, "warnings": []}),
        "POST /queries": (201, {"id": "9", "status": "pending"}),
        "GET /queries/9": (200, {"id": "9", "status": "pending"}),
        "GET /queries/9/result": (200, {"kind": "table", "cols": ["a", "b"], "total": 1,
                                        "rows": [{"a": "1", "b": None}], "piiCols": ["b"]}),
    })
    yield box
    http.shutdown()


def _sent(box):
    return [b for m, p, b in box["calls"] if (m, p) == ("POST", "/queries")]


def _code(out):
    return out.rsplit("--confirm ", 1)[1].split()[0]


def test_a_read_runs_at_once_and_prints_the_rows(server, capsys):
    server["answers"]["POST /classify"] = (200, {"tier": "RO"})
    server["answers"]["GET /queries/9"] = (200, {"id": "9", "status": "done"})
    assert qh.main(["run", "prod-one/ledger", "SELECT 1"]) == qh.OK
    assert _sent(server) == [{"connectionId": "prod-one", "databaseId": "ledger",
                              "sql": "SELECT 1", "justification": None, "confirmed": False}]
    out = capsys.readouterr().out
    assert "a | b" in out and "1 | NULL" in out and "Masked columns: b" in out


def test_a_write_is_shown_and_not_sent(server, capsys):
    assert qh.main(["run", "prod-one/ledger", WRITE, "-r", "fix"]) == qh.NEEDS_CONFIRM
    out = capsys.readouterr().out
    assert _sent(server) == []
    for s in ("NOT SENT", "prod-one", "ledger", "RW", WRITE, "waits for a super-admin"):
        assert s in out


def test_the_code_sends_the_shown_text_once(server, capsys):
    qh.main(["run", "prod-one/ledger", WRITE, "-r", "fix"])
    code = _code(capsys.readouterr().out)
    assert qh.main(["run", "--confirm", code]) == qh.WAITS
    assert _sent(server)[0]["sql"] == WRITE and _sent(server)[0]["justification"] == "fix"
    assert qh.main(["run", "--confirm", code]) == qh.USAGE
    assert len(_sent(server)) == 1


def test_a_code_with_other_sql_is_refused(server, capsys):
    qh.main(["run", "prod-one", WRITE, "-r", "fix"])
    code = _code(capsys.readouterr().out)
    assert qh.main(["run", "prod-one", "DROP TABLE t", "--confirm", code]) == qh.USAGE
    assert _sent(server) == []


@pytest.mark.parametrize("change", [{"at": 0}, {"url": "https://other"}, {"user": "two"}])
def test_an_old_code_or_one_of_another_server_is_refused(server, capsys, change):
    qh.main(["run", "prod-one", WRITE, "-r", "fix"])
    code = _code(capsys.readouterr().out)
    plan = qh._read(qh._plan_file(code))
    qh._write(qh._plan_file(code), json.dumps({**plan, **change}))
    assert qh.main(["run", "--confirm", code]) == qh.USAGE
    assert _sent(server) == []


def test_a_code_cannot_name_a_path(server):
    assert qh.main(["run", "--confirm", "../../x"]) == qh.USAGE


def test_the_question_of_the_server_needs_a_second_code(server, capsys):
    server["answers"]["POST /queries"] = [
        (409, {"error": {"code": "confirmation_required", "message": "m",
                          "reasons": ["This deletes every row."]}}),
        (201, {"id": "9", "status": "pending"})]
    qh.main(["run", "prod-one", "DELETE FROM t", "-r", "fix"])
    first = _code(capsys.readouterr().out)
    assert qh.main(["run", "--confirm", first]) == qh.NEEDS_CONFIRM
    out = capsys.readouterr().out
    assert "This deletes every row." in out and _code(out) != first
    qh.main(["run", "--confirm", _code(out)])
    assert [b["confirmed"] for b in _sent(server)] == [False, True]


def test_a_reason_is_asked_before_the_plan(server, capsys):
    assert qh.main(["run", "prod-one", WRITE]) == qh.USAGE
    assert "--reason" in capsys.readouterr().err


@pytest.mark.parametrize("says", [{"tier": "RW", "blocked": True, "blockers": ["No COPY."]},
                                  {"tier": "DDL", "tierExceedsGrant": True}])
def test_a_refused_statement_is_not_planned(server, says):
    server["answers"]["POST /classify"] = (200, says)
    assert qh.main(["run", "prod-one", WRITE, "-r", "x"]) == qh.FAILED
    assert not (qh.HOME / "plans").exists()


def test_an_ended_session_refreshes_and_goes_on(server, capsys):
    server["answers"]["GET /me"] = [
        (401, {"error": {"code": "unauthenticated", "message": "ended"}}),
        (200, {"user": {"name": "One", "slackId": "local:one"},
               "admin": {"role": "dba", "level": "jr_dba"}})]
    assert qh.main(["whoami"]) == qh.OK
    assert "Jr DBA" in capsys.readouterr().out
    assert [p for _, p, _ in server["calls"]] == ["/me", "/auth/refresh", "/me"]
    # The refresh token goes to the sign-in routes only.
    assert server["cookies"] == ["qh_session=s1", "qh_session=s1; qh_refresh=r1",
                                 "qh_session=s2"]


def test_no_program_signs_in(server, monkeypatch):
    monkeypatch.setattr("sys.stdin", open(os.devnull))
    assert qh.main(["login", "one"]) == qh.SIGN_IN
    assert server["calls"] == []
    source = Path(qh.__file__).read_text()
    assert "QH_PASSWORD" not in source and '"--password"' not in source


def test_a_person_signs_in_as_the_command(server, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", type("T", (), {"isatty": lambda s: True})())
    monkeypatch.setattr(qh.getpass, "getpass", lambda *a: "pw")
    server["answers"]["GET /me"] = (200, {"user": {"name": "One", "slackId": "local:one"}})
    assert qh.main(["login", "one"]) == qh.OK
    assert server["calls"][0] == ("POST", "/auth/local/login",
                                  {"username": "one", "password": "pw", "client": "cli"})


def test_the_state_is_readable_by_the_person_only(server, capsys):
    qh.main(["run", "prod-one", WRITE, "-r", "fix"])
    code = _code(capsys.readouterr().out)
    for f in (qh._session_file(), qh._plan_file(code)):
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
        assert stat.S_IMODE(f.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize("url", ["http://other-host", "ftp://127.0.0.1", "https://other-host"])
def test_the_session_goes_to_its_own_server_only(server, monkeypatch, capsys, url):
    state = qh._read(qh._session_file())
    qh._write(qh._session_file(), json.dumps({**state, "url": qh.URL}))
    monkeypatch.setattr(qh, "URL", url)
    assert qh.main(["whoami"]) == qh.USAGE
    assert server["calls"] == []


def test_the_plan_shows_a_hidden_character(server, capsys):
    qh.main(["run", "prod-one", "UPDATE t SET a = 1 --\x1b[2K\r", "-r", "fix"])
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\r" not in out and "control characters" in out


def test_a_cell_cannot_drive_the_terminal():
    assert qh._cell("a\x1b[2Jb\nc") == "a?[2Jb\\nc"


# ---- a person at a terminal -------------------------------------------------

@pytest.fixture
def terminal(monkeypatch):
    """qh runs in a terminal. `typed` holds what the person types next."""
    typed, asked = [], []

    def ask(prompt=""):
        asked.append(prompt)
        return typed.pop(0)
    monkeypatch.setattr(qh, "_at_a_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", ask)
    return typed, asked


def test_at_a_terminal_a_yes_sends_the_shown_text(server, capsys, terminal):
    typed, asked = terminal
    typed.append(" YES ")
    assert qh.main(["run", "prod-one/ledger", WRITE, "-r", "fix"]) == qh.WAITS
    out = capsys.readouterr().out
    assert WRITE in out and "NOT SENT" in out and "--confirm" not in out
    assert len(asked) == 1 and _sent(server)[0]["sql"] == WRITE
    assert not list((qh.HOME / "plans").glob("*.json"))    # no code for a program


@pytest.mark.parametrize("answer", ["", "y", "no", "yes please"])
def test_at_a_terminal_only_yes_sends(server, capsys, terminal, answer):
    terminal[0].append(answer)
    assert qh.main(["run", "prod-one/ledger", WRITE, "-r", "fix"]) == qh.NEEDS_CONFIRM
    assert _sent(server) == [] and "Not sent." in capsys.readouterr().out


def test_at_a_terminal_a_read_asks_nothing(server, capsys, terminal):
    server["answers"]["POST /classify"] = (200, {"tier": "RO"})
    server["answers"]["GET /queries/9"] = (200, {"id": "9", "status": "done"})
    assert qh.main(["run", "prod-one/ledger", "SELECT 1"]) == qh.OK
    assert terminal[1] == []


def test_at_a_terminal_the_question_of_the_server_asks_again(server, capsys, terminal):
    server["answers"]["POST /queries"] = [
        (409, {"error": {"code": "confirmation_required", "message": "m",
                          "reasons": ["This deletes every row."]}}),
        (201, {"id": "9", "status": "pending"})]
    terminal[0].extend(["yes", "yes"])
    assert qh.main(["run", "prod-one", "DELETE FROM t", "-r", "fix"]) == qh.WAITS
    assert "This deletes every row." in capsys.readouterr().out
    assert len(terminal[1]) == 2
    assert [b["confirmed"] for b in _sent(server)] == [False, True]


def test_a_program_has_no_terminal(monkeypatch):
    monkeypatch.setattr("sys.stdin", type("T", (), {"isatty": lambda s: False})())
    assert qh._at_a_terminal() is False
