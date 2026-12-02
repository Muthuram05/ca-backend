"""Spam filters: automations that hide or delete comments instead of answering them.

A filter is a Rule with action "hide" or "delete". It listens on comments only, on one
reel or on all of them, and catches a comment by its words (matched like keywords) or by
what's in it: links or phone numbers, tagging 3+ accounts, the same comment again, or an
account on the blocked list. Like reply automations, a filter pinned to this reel beats an
"all reels" one, then the oldest wins.

Instagram lets an app hide or delete comments on the account's own posts (the
instagram_manage_comments permission this app already holds). It can't block, restrict
or report anyone, so those aren't offered.
"""

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Iterable

from .matcher import clean_username, contains_blocked_word, normalize

ACTIONS = ("hide", "delete")
CATCHES = ("links", "mentions", "repeats", "blocked")
CATCH_LABEL = {"links": "links", "mentions": "tag spam", "repeats": "repeats", "blocked": "blocked accounts"}

# Links people paste to pull followers off your post: full URLs, bare domains, short
# links and chat invites.
_LINK = re.compile(
    r"(https?://|www\.|\b(?:wa|t)\.me/|\bbit\.ly/"
    # bare domains with an unambiguous ending...
    r"|\b[a-z0-9-]{2,}\.(?:com|net|org|io|ly|link|shop|store|xyz|info|site|online|club)\b"
    # ...and endings that are also words ("available.in blue") only with a path after
    r"|\b[a-z0-9-]{2,}\.(?:in|co|me|app|live|top)/)",
    re.IGNORECASE,
)
# Ten or more digits, spaces and dashes allowed between them: "+91 98765 43210"
_PHONE = re.compile(r"\+?\d(?:[\s-]?\d){9,}")
_MENTION = re.compile(r"@[\w.]+")
MENTION_SPAM_AT = 3  # tagging three or more accounts in one comment


@dataclass
class Verdict:
    action: str  # "hide" or "delete"
    reason: str
    rule: Any = None


def is_filter(rule) -> bool:
    return (getattr(rule, "action", None) or "reply") in ACTIONS


def has_link_or_phone(text: str) -> str | None:
    if _LINK.search(text or ""):
        return "Has a link"
    if _PHONE.search(text or ""):
        return "Has a phone number"
    return None


def mention_count(text: str) -> int:
    return len(_MENTION.findall(text or ""))


def repeat_key(text: str) -> str:
    """What makes two comments "the same": their words, ignoring case, punctuation and emoji."""
    return hashlib.sha1(normalize(text).encode()).hexdigest()


def catch_reason(rule, text: str, username: str | None, is_repeat: bool, blocked_usernames: Iterable[str]) -> str | None:
    """Why this filter catches this comment, or None."""
    catches = set(getattr(rule, "catches", None) or [])
    if "blocked" in catches and username and clean_username(username) in {clean_username(u) for u in blocked_usernames}:
        return f"@{clean_username(username)} is on your blocked list"
    word = contains_blocked_word(text, rule.keywords or [])
    if word:
        return f"Contains “{word}”"
    if "links" in catches:
        found = has_link_or_phone(text)
        if found:
            return found
    if "mentions" in catches and mention_count(text) >= MENTION_SPAM_AT:
        return f"Tags {mention_count(text)} accounts"
    if "repeats" in catches and is_repeat and normalize(text):
        return "Same comment again from the same person"
    return None


def find_filter(
    rules: Iterable,
    media_id: str | None,
    text: str,
    username: str | None,
    is_repeat: bool,
    blocked_usernames: Iterable[str],
) -> Verdict | None:
    """The filter that acts on this comment: pinned to this reel first, then the oldest."""
    candidates = [r for r in rules if r.enabled and is_filter(r) and (r.media_id is None or r.media_id == media_id)]
    candidates.sort(key=lambda r: (r.media_id is None, str(r.created_at)))
    blocked = list(blocked_usernames or [])
    for rule in candidates:
        reason = catch_reason(rule, text, username, is_repeat, blocked)
        if reason:
            return Verdict(rule.action, reason, rule)
    return None


def filter_name(action: str, keywords: list[str], catches: list[str]) -> str:
    """ "Hide: scam, links" - what a filter does, for when it isn't given a name."""
    what = [*keywords, *(CATCH_LABEL[c] for c in catches)]
    return f"{'Delete' if action == 'delete' else 'Hide'}: {', '.join(what)}"[:80]


# ---------- moving the account-wide settings of the first release into a filter ----------


def legacy_filter(account) -> dict | None:
    """The account-wide moderation settings (before filters were automations), as a filter."""
    catches = [
        c
        for c, on in (
            ("links", account.hide_links),
            ("mentions", account.hide_mention_spam),
            ("repeats", account.hide_repeats),
            ("blocked", account.hide_blocked_users),
        )
        if on
    ]
    words = list(account.moderation_words or [])
    if not words and not catches:
        return None
    action = account.moderation_action if account.moderation_action in ACTIONS else "hide"
    return {"action": action, "keywords": words, "catches": catches, "name": filter_name(action, words, catches)}
