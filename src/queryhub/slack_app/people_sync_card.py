"""The card a super-admin gets when the People sync wants to remove members.

Blocks and wording only. The decision and the removal are
`people_sync.decide`. The Bolt registrations are in `handlers.py`.
"""
from __future__ import annotations

import re

ACTION_APPROVE = "act_people_sync_approve"
ACTION_REJECT = "act_people_sync_reject"

# Lines on one card. Slack refuses a section longer than 3000 characters.
_SHOWN = 20


def _line(r: dict) -> str:
    who = f"<@{r['slack_id']}>" if r.get("slack_id") else r["person"]
    lead = " (lead)" if r.get("was_lead") else ""
    moved = r.get("move_to") or []
    if moved:
        return f"• {who}{lead}: {r['team']} → {', '.join(moved)}"
    return f"• {who}{lead}: leaves {r['team']}"


def _lines(removals: list[dict]) -> str:
    shown = "\n".join(_line(r) for r in removals[:_SHOWN])
    more = len(removals) - _SHOWN
    return shown + (f"\n…and {more} more" if more > 0 else "")


def fallback(hold: dict) -> str:
    n = len(hold["removals"])
    return f"The People sync wants to remove {n} team memberships. Do you approve?"


def blocks(hold: dict) -> list[dict]:
    """The approve / reject card. Button values carry the hold id."""
    n = len(hold["removals"])
    return [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f":busts_in_silhouette: *The People sync wants to remove {n} "
                    "team memberships*\n"
                    "People no longer lists these people in these pods. A person who "
                    "leaves a team loses the grants of that team. QueryHub did not "
                    "change anything yet.\n*Do you approve?*"
                ),
            },
        },
        {"type": "section", "text": {"type": "mrkdwn", "text": _lines(hold["removals"])}},
        {
            "type": "context",
            "elements": [{
                "type": "mrkdwn",
                "text": ("*Approve* removes these memberships now. An arrow shows the "
                         "new pod: the person is already a member there. "
                         "*Reject* keeps them until the list changes."),
            }],
        },
        {
            "type": "actions",
            "block_id": f"people_sync_actions_{hold['id']}",
            "elements": [
                {
                    "type": "button", "style": "primary",
                    "action_id": ACTION_APPROVE,
                    "text": {"type": "plain_text", "text": "Approve"},
                    "value": str(hold["id"]),
                },
                {
                    "type": "button", "style": "danger",
                    "action_id": ACTION_REJECT,
                    "text": {"type": "plain_text", "text": "Reject"},
                    "value": str(hold["id"]),
                },
            ],
        },
    ]


def _who(actor_id: str, actor_name: str | None) -> str:
    """A Slack mention for a Slack id. A local account has no mention, so its
    name goes in as text."""
    if re.match(r"^[UW][A-Z0-9]{8,}$", actor_id or ""):
        return f"<@{actor_id}>"
    return actor_name or actor_id


def decided_text(hold: dict, *, approved: bool, actor_id: str,
                 actor_name: str | None = None, via: str | None = None) -> str:
    """What replaces the buttons once someone has decided. `via` names the
    place of a decision made outside Slack, for example "the web app"."""
    n = len(hold["removals"])
    who = _who(actor_id, actor_name) + (f" in {via}" if via else "")
    if approved:
        done = hold.get("applied_count", n)
        text = (f":white_check_mark: *Approved* by {who}. QueryHub removed "
                f"{done} of {n} memberships.")
        if done < n:
            text += " The others had changed already."
        return text
    return (f":no_entry: *Rejected* by {who}. These {n} memberships stay "
            "until the list changes.")


def already_text(status: str) -> str:
    return f":information_source: This request is already *{status}*."
