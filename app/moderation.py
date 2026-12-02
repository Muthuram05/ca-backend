"""Comment moderation: which comments to hide or delete, and why. Pure, so easy to test.

Instagram lets an app hide or delete comments on the account's own posts (the
instagram_manage_comments permission this app already holds). It can't block,
restrict or report anyone, so those aren't offered.
"""

import hashlib
import re
from dataclasses import dataclass

from .matcher import clean_username, contains_blocked_word, normalize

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
class ModerationSettings:
    words: list[str]
    action: str  # "hide" or "delete"
    links: bool
    mention_spam: bool
    repeats: bool
    blocked_users: bool
    blocked_usernames: list[str]


@dataclass
class Verdict:
    action: str  # "hide" or "delete"
    reason: str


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


def judge(settings: ModerationSettings, text: str, username: str | None, is_repeat: bool) -> Verdict | None:
    """The first reason to act on this comment, if any, in the order people expect."""
    action = settings.action if settings.action in ("hide", "delete") else "hide"
    if settings.blocked_users and username and clean_username(username) in {
        clean_username(u) for u in settings.blocked_usernames
    }:
        return Verdict(action, f"@{clean_username(username)} is on your blocked list")
    word = contains_blocked_word(text, settings.words)
    if word:
        return Verdict(action, f"Contains “{word}”")
    if settings.links:
        found = has_link_or_phone(text)
        if found:
            return Verdict(action, found)
    if settings.mention_spam and mention_count(text) >= MENTION_SPAM_AT:
        return Verdict(action, f"Tags {mention_count(text)} accounts")
    if settings.repeats and is_repeat and normalize(text):
        return Verdict(action, "Same comment again from the same person")
    return None


def settings_of(account) -> ModerationSettings:
    return ModerationSettings(
        words=list(account.moderation_words or []),
        action=account.moderation_action or "hide",
        links=bool(account.hide_links),
        mention_spam=bool(account.hide_mention_spam),
        repeats=bool(account.hide_repeats),
        blocked_users=bool(account.hide_blocked_users),
        blocked_usernames=list(account.blocked_users or []),
    )


def is_on(settings: ModerationSettings) -> bool:
    return bool(settings.words or settings.links or settings.mention_spam or settings.repeats or settings.blocked_users)
