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


# Characters that change how a word is typed but not which word it is, in the six
# languages. Without this the same word, typed on two keyboards, would not match.
_SAME_WORD = str.maketrans({
    "\u200c": None,  # zero-width non-joiner: shapes Malayalam/Hindi letters, splits nothing
    "\u200d": None,  # zero-width joiner: old-style Malayalam chillu letters (ന് + ZWJ)
    "\u00ad": None,  # soft hyphen
    "\u093c": None,  # Devanagari nukta: क़ीमत and कीमत are one word to the people typing it
    "\u0901": "\u0902",  # chandrabindu ँ is often typed as anusvara ं: कहाँ / कहां
    # Malayalam atomic chillu letters, written the old way (consonant + virama)
    "\u0d7a": "\u0d23\u0d4d",
    "\u0d7b": "\u0d28\u0d4d",
    "\u0d7c": "\u0d30\u0d4d",
    "\u0d7d": "\u0d32\u0d4d",
    "\u0d7e": "\u0d33\u0d4d",
    "\u0d7f": "\u0d15\u0d4d",
})


def normalize(text: str | None) -> str:
    """Lowercase, drop punctuation/emoji, collapse spaces, and fold spelling variants.

    Letters and combining marks are kept so keywords in Tamil, Hindi etc. work; invisible
    joiners, the nukta and similar variants are folded so one word always looks the same.
    """
    text = unicodedata.normalize("NFKC", text or "").translate(_SAME_WORD).casefold()
    chars = [c if unicodedata.category(c)[0] in "LMN" else " " for c in text]
    return " ".join("".join(chars).split())


# Tamil, Telugu, Kannada and Malayalam glue endings onto a word: விலை (price) is also
# விலையை, விலைக்கு, விலைஎன்ன. In these scripts a keyword also matches a word that
# starts with it, as long as the next letter starts a new syllable. If a vowel sign
# follows instead, the keyword's last syllable has changed and it is another word:
# വില (price) must not catch വിലാസം (address).
_ENDINGS_SCRIPTS = ((0x0B80, 0x0BFF), (0x0C00, 0x0C7F), (0x0C80, 0x0CFF), (0x0D00, 0x0D7F))


def _takes_endings(word: str) -> bool:
    if not word or not any(lo <= ord(word[-1]) <= hi for lo, hi in _ENDINGS_SCRIPTS):
        return False
    # At least two letters, so a one-syllable keyword can't swallow half the language
    return sum(1 for c in word if unicodedata.category(c) == "Lo") >= 2


def word_matches(word: str, keyword: str) -> bool:
    if word == keyword:
        return True
    return (
        word.startswith(keyword)
        and _takes_endings(keyword)
        and unicodedata.category(word[len(keyword)])[0] != "M"
    )


def phrase_in(text: str, phrase: str) -> bool:
    """Is the (normalized) phrase in the (normalized) text, as whole words?"""
    words, keys = text.split(), phrase.split()
    if not keys:
        return False
    return any(
        all(word_matches(words[i + j], keys[j]) for j in range(len(keys)))
        for i in range(len(words) - len(keys) + 1)
    )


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
    # Normalized again here, so keywords saved before a normalizing rule existed still match
    keywords = [normalize(kw) for kw in rule.keywords]
    if rule.match_type == "exact":
        return text in keywords
    # "contains": whole words only, so "link" matches "LINK pls!" but not "linkedin"
    return any(phrase_in(text, kw) for kw in keywords)


# Where an event came from, and which automations listen there. Activity.source holds
# these, so they stay within 8 characters.
#   comment: a comment on a reel or post     dm: a direct message
#   story:   a reply to one of your stories  mention: someone mentioned you in their story
LISTENERS = {
    "comment": ("comments", "both"),
    "dm": ("dms", "both"),
    "story": ("story_replies",),
    "mention": ("story_mentions",),
}


def rule_applies_to(rule: RuleLike, source: str) -> bool:
    """Each inbox is separate, so a rule has to opt in to it.

    Rules created before DM automation existed carry no setting; they stay on comments,
    which is the only thing they were ever written for.
    """
    applies = getattr(rule, "applies_to", None) or "comments"
    return applies in LISTENERS.get(source, ())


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
        # spam filters remove comments; they never answer one
        and (getattr(r, "action", None) or "reply") == "reply"
        and rule_applies_to(r, source)
        and (r.media_id is None or r.media_id == media_id)
        and rule_matches_text(r, text)
    ]
    candidates.sort(key=lambda r: (r.media_id is None, str(r.created_at)))
    return candidates[0] if candidates else None


def contains_blocked_word(text: str | None, blocked_words: Iterable[str]) -> str | None:
    """The first blocked word or phrase in the text (whole words, same normalising as keywords)."""
    normalized = normalize(text)
    for word in blocked_words or []:
        word = normalize(word)
        if word and phrase_in(normalized, word):
            return word
    return None


def clean_username(value: str | None) -> str:
    return (value or "").strip().lstrip("@").casefold()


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
