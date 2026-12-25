#!/usr/bin/env python3
"""qh: run SQL through QueryHub from a terminal.

A read runs at once. A write is never sent without a yes. qh shows the server,
the database, the tier and the SQL first. In a terminal it then asks, and sends
when the person types `yes`. Run by a program, it prints a code and sends
nothing: a second call with `--confirm CODE` sends exactly that text. The rules
of QueryHub stay: who may do what, the approval, the masking and the audit log.

It needs Python 3.9 or later and nothing else. The state is in ~/.config/qh,
readable by you only: the session, the server certificate and the plans that
wait for a code. qh never takes a password from an argument, a file or a
variable, because another person or a program could read it there.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import secrets
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookies import SimpleCookie
from pathlib import Path

URL = os.environ.get("QH_URL", "https://localhost:8080").rstrip("/")
HOME = Path(os.environ.get("QH_HOME", str(Path.home() / ".config" / "qh")))
PLAN_SECONDS = 3600
WAIT_SECONDS = 120
SHOWN_ROWS = 50
CELL = 60

# Exit codes, for a program that calls qh.
OK, FAILED, USAGE, NEEDS_CONFIRM, WAITS, SIGN_IN = 0, 1, 2, 3, 4, 5

ENDED = {"done", "failed", "rejected"}


class Stop(Exception):
    def __init__(self, message: str, code: int = FAILED):
        super().__init__(message)
        self.code = code


class Refused(Exception):
    """An error answer of the server."""

    def __init__(self, status: int, detail: dict):
        super().__init__(detail.get("message") or f"HTTP {status}")
        self.status, self.detail = status, detail
        self.code = detail.get("code")


# ---- files that only the person can read ------------------------------------

def _write(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _session_file() -> Path:
    return HOME / "session.json"


def _cert_file() -> Path:
    return HOME / "server.pem"


# ---- the server -------------------------------------------------------------

def _context() -> ssl.SSLContext | None:
    """Trust the one certificate that was saved at the first sign-in."""
    if not URL.startswith("https:"):
        return None
    if not _cert_file().is_file():
        raise Stop("Sign in first: qh login", SIGN_IN)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False      # the certificate itself is pinned
    ctx.load_verify_locations(cafile=str(_cert_file()))
    ctx.verify_flags |= getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
    return ctx


def _check_url() -> None:
    """The cookie and the password go to one server, and never in clear text."""
    at = urllib.parse.urlsplit(URL)
    if at.scheme != "https" and not (at.scheme == "http" and at.hostname == "127.0.0.1"):
        raise Stop(f"Refused: {URL} is not an https address.", USAGE)
    known = _read(_session_file()).get("url")
    if known and known != URL:
        raise Stop(f"Refused: you are signed in at {known}, and QH_URL is {URL}. "
                   "Run qh logout first, with the old address.", USAGE)


def _call(method: str, path: str, body: dict | None = None, *, refresh: bool = True) -> dict:
    _check_url()
    state = _read(_session_file())
    cookies = state.get("cookies") or {}
    names = ["qh_session"] + (["qh_refresh"] if path.startswith("/auth/") else [])
    req = urllib.request.Request(
        URL + "/api" + path, method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "qh/1"})
    sent = "; ".join(f"{n}={cookies[n]}" for n in names if cookies.get(n))
    if sent:
        req.add_header("Cookie", sent)
    try:
        with urllib.request.urlopen(req, context=_context(), timeout=60) as resp:
            fresh = SimpleCookie()
            for line in resp.headers.get_all("Set-Cookie") or []:
                fresh.load(line)
            if fresh:
                cookies.update({k: v.value for k, v in fresh.items()})
                _write(_session_file(), json.dumps({**state, "url": URL, "cookies": cookies}))
            raw = resp.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        try:
            got = json.loads(e.read())
            detail = got.get("error") or got.get("detail") or {}
        except ValueError:
            detail = {}
        if not isinstance(detail, dict):
            detail = {"message": str(detail)}
        if e.code == 401 and refresh and not path.startswith("/auth/"):
            if not cookies.get("qh_refresh"):
                raise Stop("Sign in first: qh login", SIGN_IN) from None
            try:
                _call("POST", "/auth/refresh", {}, refresh=False)
            except Refused as again:
                raise Stop(f"{again} Sign in again: qh login", SIGN_IN) from None
            return _call(method, path, body, refresh=False)
        raise Refused(e.code, detail) from None
    except ssl.SSLError as e:
        raise Stop("The certificate of the server is not the saved one. Do not sign in. "
                   f"Ask the DBA team. If they changed it, delete {_cert_file()}. "
                   f"({e})") from None
    except urllib.error.URLError as e:
        if isinstance(e.reason, ssl.SSLError):
            raise Stop("The certificate of the server is not the saved one. Do not sign in. "
                       "Ask the DBA team. If they changed it, delete "
                       f"{_cert_file()}.") from None
        raise Stop(f"QueryHub does not answer at {URL}: {e.reason}") from None


def _pin_certificate() -> None:
    if not URL.startswith("https:") or _cert_file().is_file():
        return
    at = urllib.parse.urlsplit(URL)
    try:
        pem = ssl.get_server_certificate((at.hostname or "localhost", at.port or 443))
    except OSError as e:
        raise Stop(f"QueryHub does not answer at {URL}: {e}") from None
    mark = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()
    print(f"First sign-in at {URL}.\nCertificate SHA-256: {mark}")
    if input("Is this the QueryHub server? Type yes: ").strip().lower() != "yes":
        raise Stop("Not signed in.")
    _write(_cert_file(), pem)


# ---- commands ---------------------------------------------------------------

def login(a) -> int:
    if not sys.stdin.isatty():
        raise Stop("A person signs in, in a terminal: qh login", SIGN_IN)
    _check_url()
    _pin_certificate()
    user = a.user or input("QueryHub username: ").strip()
    try:
        _call("POST", "/auth/local/login",
              {"username": user, "password": getpass.getpass("Password: "), "client": "cli"},
              refresh=False)
    except Refused as e:
        raise Stop(str(e), SIGN_IN) from None
    _write(_session_file(), json.dumps({**_read(_session_file()), "user": user}))
    return whoami(a)


def logout(a) -> int:
    try:
        _call("POST", "/auth/signout", {}, refresh=False)
    except (Refused, Stop):
        pass
    _session_file().unlink(missing_ok=True)
    print("Signed out.")
    return OK


def _level(me: dict) -> str:
    admin = me.get("admin") or {}
    if admin.get("level") == "jr_dba":
        return "Jr DBA"
    return {"super": "super-admin", "dba": "admin"}.get(admin.get("role"), "developer")


def whoami(a) -> int:
    me = _call("GET", "/me")
    print(f"{me['user']['name']} ({me['user']['slackId']}), {_level(me)}")
    if me["user"].get("mustChangePassword"):
        print("Change your password on the QueryHub page first.")
    return OK


def _connections() -> list[dict]:
    got = _call("GET", "/connections")
    return got if isinstance(got, list) else got.get("connections") or []


def targets(a) -> int:
    for c in _connections():
        name = str(c.get("id") or c.get("name"))
        if a.find and a.find.lower() not in name.lower():
            continue
        dbs = [str(d.get("id") or d.get("name")) for d in c.get("databases") or []]
        print(f"{name}  [{c.get('engine') or 'postgres'}]  {', '.join(dbs)}")
    return OK


def _plain(text: str) -> str:
    """The text with each control character shown as `?`, so that a hidden
    character cannot change what the terminal shows. New lines and tabs stay."""
    return "".join(ch if ch.isprintable() or ch in "\n\t" else "?" for ch in text)


def _cell(v) -> str:
    text = "NULL" if v is None else str(v).replace("\n", "\\n").replace("\t", " ")
    text = _plain(text)
    return text if len(text) <= CELL else text[:CELL - 3] + "..."


def _table(cols: list[str], rows: list[dict]) -> None:
    grid = [[_cell(r.get(c)) for c in cols] for r in rows]
    wide = [max([len(c)] + [len(g[i]) for g in grid]) for i, c in enumerate(cols)]
    print(" | ".join(c.ljust(w) for c, w in zip(cols, wide)))
    print("-+-".join("-" * w for w in wide))
    for g in grid:
        print(" | ".join(v.ljust(w) for v, w in zip(g, wide)))


def rows(a) -> int:
    got = _call("GET", f"/queries/{a.id}/rows?offset={a.offset}&limit={a.limit}"
                       f"&statement={a.statement}")
    if a.json:
        print(json.dumps(got, ensure_ascii=False))
        return OK
    _table(got["cols"], got["rows"])
    n = len(got["rows"])
    print(f"Rows {a.offset + 1 if n else 0} to {a.offset + n}.")
    return OK


def _print_result(rid: str) -> None:
    got = _call("GET", f"/queries/{rid}/result")
    if got.get("kind") != "table":
        print(got.get("message") or "Done.")
        return
    _table(got["cols"], got["rows"][:SHOWN_ROWS])
    total = got.get("total") or len(got["rows"])
    if total > SHOWN_ROWS:
        print(f"{SHOWN_ROWS} of {total} rows. More: qh rows {rid} --offset {SHOWN_ROWS}")
    if (got.get("statementCount") or 1) > 1:
        print(f"Table 1 of {got['statementCount']}. Next: qh rows {rid} --statement 2")
    if got.get("piiCols"):
        print(f"Masked columns: {', '.join(got['piiCols'])}")


def _report(st: dict) -> int:
    """Print one request and return the exit code."""
    rid, state = st["id"], st["status"]
    outcome = st.get("outcome")
    print(f"Request #{rid}: {outcome or state}")
    if state == "done":
        try:
            _print_result(rid)
        except Refused as e:
            print(e)
        return OK
    if state in ENDED:
        for m in st.get("messages") or []:
            if m.get("text"):
                print(f"  {m['text']}")
        return FAILED
    if state == "pending":
        print(f"It waits for an approval. Look again: qh status {rid}")
        return WAITS
    print(f"It has not finished. Look again: qh status {rid}")
    return WAITS


def _follow(rid: str, seconds: int) -> int:
    end, pause = time.monotonic() + seconds, 0.4
    while True:
        st = _call("GET", f"/queries/{rid}")
        if (st["status"] in ENDED or st["status"] == "pending" or st.get("awaitingDba")
                or time.monotonic() >= end):
            return _report(st)
        time.sleep(pause)
        pause = min(pause * 1.5, 3)


def status(a) -> int:
    return _follow(a.id, a.wait)


def cancel(a) -> int:
    _call("POST", f"/queries/{a.id}/cancel", {})
    print(f"Request #{a.id}: cancel sent.")
    return status(argparse.Namespace(id=a.id, wait=10))


def emergency(a) -> int:
    got = _call("GET", "/emergency")
    s = got.get("session")
    if s:
        print(f"Emergency session #{s['id']} is open until {s['endsAt']}.\n"
              f"Reason: {s['reason']}")
    else:
        print("No emergency session is open.")
    print("It opens on the QueryHub page only, and it does not cover requests from qh.")
    return OK


# ---- run --------------------------------------------------------------------

def _sql_of(a) -> str:
    if a.file and a.sql:
        raise Stop("Give the SQL or --file, not both.", USAGE)
    if a.file:
        text = Path(a.file).read_text(encoding="utf-8")
    elif a.sql == "-":
        text = sys.stdin.read()
    else:
        text = a.sql or ""
    if not text.strip():
        raise Stop("No SQL. Give it as text, with --file FILE, or - for standard input.", USAGE)
    return text


def _plan_file(code: str) -> Path:
    if not code.isalnum():
        raise Stop("This is not a code of qh.", USAGE)
    return HOME / "plans" / f"{code}.json"


def _save_plan(plan: dict) -> str:
    folder = HOME / "plans"
    for old in folder.glob("*.json") if folder.is_dir() else []:
        if time.time() - _read(old).get("at", 0) > PLAN_SECONDS:
            old.unlink(missing_ok=True)
    code = secrets.token_hex(3)
    _write(_plan_file(code), json.dumps({**plan, "at": time.time(), "url": URL,
                                         "user": _read(_session_file()).get("user")}))
    return code


def _at_a_terminal() -> bool:
    """A person types here. A program that runs qh has no terminal."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def _show_plan(plan: dict, says: dict, reasons: list[str], wait: int = 0) -> int:
    asks = _at_a_terminal()
    run = ("runs at once" if says.get("willAutoApprove") else "waits for a super-admin")
    print("NOT SENT. This request changes something. Read it first.\n")
    print(f"  Server:    {plan['connectionId']}"
          + ("  (free test server)" if says.get("freeServer") else ""))
    print(f"  Database:  {plan['databaseId'] or says.get('database') or 'default'}")
    print(f"  Tier:      {says.get('tier')}, {says.get('statements')} statement(s)")
    print(f"  After you send it: {run}")
    if plan.get("justification"):
        print(f"  Reason:    {plan['justification']}")
    for w in list(says.get("warnings") or []) + reasons:
        print(f"  Warning:   {w}")
    shown = _plain(plan["sql"].replace("\r\n", "\n"))
    print("\n" + shown.rstrip() + "\n")
    if "?" in shown and shown.count("?") != plan["sql"].count("?"):
        print("  Warning:   the SQL has control characters, shown as ?. Read it with care.\n")
    if asks:
        # The person reads the text and answers here. No code is saved, so no
        # program can send this text later.
        if input("Send exactly this text? Type yes: ").strip().lower() != "yes":
            print("Not sent.")
            return NEEDS_CONFIRM
        return _send(plan, wait)
    print("To send exactly this text, within one hour:\n"
          f"  qh run --confirm {_save_plan(plan)}")
    return NEEDS_CONFIRM


def _send(plan: dict, wait: int) -> int:
    body = {k: plan.get(k) for k in ("connectionId", "databaseId", "sql", "justification")}
    body["confirmed"] = bool(plan.get("confirmed"))
    try:
        got = _call("POST", "/queries", body)
    except Refused as e:
        if e.code != "confirmation_required":
            raise
        says = _classify(plan)
        return _show_plan({**plan, "confirmed": True}, says,
                          e.detail.get("reasons") or [str(e)], wait)
    if got.get("note"):
        print(got["note"])
    return _follow(got["id"], wait)


def _classify(plan: dict) -> dict:
    return _call("POST", "/classify", {k: plan.get(k) for k in
                                       ("connectionId", "databaseId", "sql")})


def run(a) -> int:
    if a.confirm:
        if a.target or a.sql or a.file:
            raise Stop("--confirm sends the saved text. Give the code and nothing else.", USAGE)
        path = _plan_file(a.confirm)
        plan = _read(path)
        if (not plan or plan.get("url") != URL or time.time() - plan["at"] > PLAN_SECONDS
                or plan.get("user") != _read(_session_file()).get("user")):
            raise Stop("No plan has this code, or its hour ended. Run the SQL again to get "
                       "a new code.", USAGE)
        path.unlink(missing_ok=True)      # one code, one send
        return _send(plan, a.wait)
    if not a.target:
        raise Stop("Which server? qh run SERVER/DATABASE \"SQL\"", USAGE)
    server, _, database = a.target.partition("/")
    plan = {"connectionId": server, "databaseId": database or None, "sql": _sql_of(a),
            "justification": a.reason}
    says = _classify(plan)
    if says.get("blocked"):
        raise Stop("Refused: " + " ".join(says.get("blockers") or ["blocked"]))
    if says.get("tierExceedsGrant"):
        raise Stop(f"Refused: you have no {says.get('tier')} access to {a.target}.")
    if says.get("tier") == "RO":
        return _send(plan, a.wait)
    if (not says.get("willAutoApprove") and says.get("requiresJustification")
            and not (a.reason or "").strip()):
        raise Stop("A person must approve this. Say why with --reason \"...\".", USAGE)
    return _show_plan(plan, says, [], a.wait)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="qh", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)

    def add(name, fn, text):
        c = sub.add_parser(name, help=text)
        c.set_defaults(fn=fn)
        return c
    c = add("login", login, "sign in (a person, in a terminal)")
    c.add_argument("user", nargs="?")
    add("logout", logout, "sign out and delete the session")
    add("whoami", whoami, "who is signed in")
    c = add("targets", targets, "the servers and databases that you can use")
    c.add_argument("find", nargs="?")
    c = add("run", run, "run SQL. A write needs a yes, or a second call with --confirm")
    c.add_argument("target", nargs="?", help="SERVER or SERVER/DATABASE")
    c.add_argument("sql", nargs="?", help="the SQL, or - for standard input")
    c.add_argument("--file", "-f")
    c.add_argument("--reason", "-r", help="why. The approver reads it")
    c.add_argument("--confirm", metavar="CODE")
    c.add_argument("--wait", type=int, default=WAIT_SECONDS, metavar="SECONDS")
    c = add("status", status, "one request")
    c.add_argument("id")
    c.add_argument("--wait", type=int, default=0, metavar="SECONDS")
    c = add("rows", rows, "more rows of a result")
    c.add_argument("id")
    c.add_argument("--offset", type=int, default=0)
    c.add_argument("--limit", type=int, default=200)
    c.add_argument("--statement", type=int, default=1)
    c.add_argument("--json", action="store_true")
    c = add("cancel", cancel, "stop or withdraw a request")
    c.add_argument("id")
    add("emergency", emergency, "show the emergency session")
    a = p.parse_args(argv)
    try:
        return a.fn(a)
    except Stop as e:
        print(e, file=sys.stderr)
        return e.code
    except Refused as e:
        print(e, file=sys.stderr)
        return SIGN_IN if e.status == 401 else FAILED
    except KeyboardInterrupt:
        print("Stopped. A request that was sent goes on.", file=sys.stderr)
        return FAILED


if __name__ == "__main__":
    sys.exit(main())
