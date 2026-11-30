"""Pure keyword-matching logic, kept free of I/O so it is easy to test."""

import unicodedata
from dataclasses import dataclass
from typing import Iterable, Protocol


class RuleLike(Protocol):
    enabled: bool
    media_id: str | None
    match_type: str
    applies_to: str
    keywords: list[str]
    created_at: object


def normalize(text: str | None) -> str:
    """Lowercase, drop punctuation/emoji, collapse spaces.

    Letters and combining marks are kept so keywords in Tamil, Hindi etc. work.
    """
    text = unicodedata.normalize("NFKC", text or "").casefold()
    chars = [c if unicodedata.category(c)[0] in "LMN" else " " for c in text]
    return " ".join("".join(chars).split())


def parse_keywords(value: str | Iterable[str] | None) -> list[str]:
    items = value.split(",") if isinstance(value, str) else list(value or [])
    seen: dict[str, None] = {}
    for item in items:
        kw = normalize(item)
        if kw:
            seen.setdefault(kw, None)
    return list(seen)


def rule_matches_text(rule: RuleLike, comment_text: str | None) -> bool:
    if rule.match_type == "any":
        return True
    text = normalize(comment_text)
    if not text:
        return False
    if rule.match_type == "exact":
        return text in rule.keywords
    # "contains": whole words only, so "link" matches "LINK pls!" but not "linkedin"
    padded = f" {text} "
    return any(f" {kw} " in padded for kw in rule.keywords)


def rule_applies_to(rule: RuleLike, source: str) -> bool:
    """Comments and DMs are separate inboxes, so a rule has to opt in to each.

    Rules created before DM automation existed carry no setting; they stay on comments,
    which is the only thing they were ever written for.
    """
    applies = getattr(rule, "applies_to", None) or "comments"
    return applies == "both" or applies == ("dms" if source == "dm" else "comments")


def find_matching_rule(
    rules: Iterable[RuleLike], media_id: str | None, text: str | None, source: str = "comment"
):
    """Rules pinned to this reel beat "all reels" rules; ties go to the oldest rule.

    A DM has no media, so passing media_id=None for it leaves only the unpinned rules,
    which is right: "reply to comments on this reel" cannot mean anything in an inbox.
    """
    candidates = [
        r
        for r in rules
        if r.enabled
        and rule_applies_to(r, source)
        and (r.media_id is None or r.media_id == media_id)
        and rule_matches_text(r, text)
    ]
    candidates.sort(key=lambda r: (r.media_id is None, str(r.created_at)))
    return candidates[0] if candidates else None


def render_message(template: str, username: str | None) -> str:
    return template.replace("{username}", f"@{username}" if username else "there")


@dataclass
class MatchPreview:
    rule: object | None
    dm: str | None
    public_reply: str | None


def preview(
    rules: Iterable[RuleLike],
    media_id: str | None,
    text: str,
    username: str | None,
    source: str = "comment",
) -> MatchPreview:
    rule = find_matching_rule(rules, media_id, text, source)
    if rule is None:
        return MatchPreview(None, None, None)
    reply = render_message(rule.public_reply, username) if getattr(rule, "public_reply", None) else None
    return MatchPreview(rule, render_message(rule.dm_message, username), reply)
