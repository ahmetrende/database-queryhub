"""Where a request came from, and how to say it.

`requests.origin` is plain text with a `'slack'` default and no CHECK, so a new
surface can start writing its own value the day it exists. The write was never
the problem. Every READ of it was a two-way branch — `web`, or else Slack — in
four places: the admin DM, the audit feed, and the queue chip twice. A third
surface would therefore have been shown to admins as *Slack*, on the one field
whose entire job is to say which door the request came through.

So the vocabulary lives here, in one place, and an unknown value renders as
itself rather than as one of the two we happened to write first.

`IDP` is declared before anything writes it on purpose: the IdP path (PLA-479)
goes through the same `/api/*` endpoints as the web UI, which means it inherits
`origin='web'` unless it says otherwise. Naming the value here is what stops
two sides inventing two spellings of it.
"""
from __future__ import annotations

SLACK = "slack"
WEB = "web"
IDP = "idp"
# A program came through the MCP door rather than a person through a UI.
# Declared here for the same reason IDP is: the value has one spelling,
# and the surfaces that show an admin which door was used learn it in one
# place instead of four.
MCP = "mcp"
# The `qh` command (cli/qh.py). A person signs in and a program can write the
# SQL. The command shows the plan first and sends a write only with a code.
CLI = "cli"

# Display names, for the surfaces that show a human which door was used.
_LABELS = {SLACK: "Slack", WEB: "Web", IDP: "IdP", MCP: "MCP", CLI: "qh"}

# Where the requester reads the result of a request from each door. Slack is
# not here: only a Slack request gets a result file in Slack, and its requester
# picks the file type.
_RESULT_PLACES = {WEB: "in QueryHub", IDP: "in the IdP panel",
                  MCP: "in the MCP client", CLI: "in the terminal"}

#: The doors this module knows, in the order a list of channels shows them.
#: A value that is not here comes after these, by name.
ORDER = (SLACK, WEB, IDP, MCP, CLI)


def normalize(origin: str | None) -> str:
    """The stored value, lowercased and stripped. Empty falls back to the
    column's own default rather than to an empty string."""
    return (origin or SLACK).strip().lower() or SLACK


def label(origin: str | None) -> str:
    """A name to show. An origin nobody has taught this module about renders as
    itself — visibly unfamiliar, which is the honest answer — never as Slack."""
    key = normalize(origin)
    return _LABELS.get(key, key)


def result_place(origin: str | None) -> str | None:
    """Where the result of a request from this door shows, as words for a card.

    None for a Slack request: its result is a file in Slack, and the card names
    the file type. A door that this module does not know gets no file in Slack
    either, so the card says that and does not name a file type."""
    key = normalize(origin)
    if key == SLACK:
        return None
    return _RESULT_PLACES.get(key, "not in Slack")


def is_slack(origin: str | None) -> bool:
    """Whether Slack is this request's OWN channel.

    Asked by result delivery, which used to test `!= "web"`. That reads the same
    for today's two values and stops being true the moment a third exists: an
    IdP-origin request would have had its result DM'd into Slack, a surface its
    requester may not be using at all — and, after PLA-479's phase 3, may not
    have."""
    return normalize(origin) == SLACK
