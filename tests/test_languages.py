"""The six languages: spelling variants, and endings glued onto words."""

import pytest

from app.matcher import contains_blocked_word, normalize, phrase_in, rule_matches_text


class R:
    def __init__(self, keywords, match_type="contains"):
        self.keywords = keywords
        self.match_type = match_type
        self.applies_to = "comments"


def matches(keyword: str, text: str, match_type: str = "contains") -> bool:
    return rule_matches_text(R([normalize(keyword)], match_type), text)


@pytest.mark.parametrize(
    "keyword, text",
    [
        # Tamil endings: accusative, dative, a question glued on
        ("விலை", "விலையை சொல்லுங்க"),
        ("விலை", "விலைக்கு எவ்வளவு"),
        ("விலை", "விலைஎன்ன?"),
        # Malayalam
        ("വില", "വിലയെത്ര?"),
        ("വില", "ഇതിന്റെ വിലയെന്താ"),
        # Kannada
        ("ಬೆಲೆ", "ಬೆಲೆಗೆ ಎಷ್ಟು"),
        # Telugu plural
        ("ధర", "ధరలు ఎంత"),
        # A phrase: every word may take an ending
        ("விலை என்ன", "விலையை என்னங்க"),
        # Spelling variants that look the same to the person typing
        ("कीमत", "क़ीमत क्या है"),  # with and without the nukta
        ("क़ीमत", "कीमत बताओ"),
        ("कहां", "कहाँ मिलेगा"),  # chandrabindu typed as anusvara
        ("എന്റെ", "എന്‍റെ ഓർഡർ"),  # zero-width joiner inside the word
        ("ഓർഡർ", "ഓര്‍ഡര്‍ ചെയ്യാം"),  # atomic chillu vs old-style chillu
        ("ലിങ്ക്", "ലിങ്ക്‌ വേണം"),  # zero-width non-joiner
    ],
)
def test_matches_how_people_actually_type(keyword, text):
    assert matches(keyword, text)


@pytest.mark.parametrize(
    "keyword, text",
    [
        # A vowel sign after the keyword changes its last syllable: another word
        ("വില", "വിലാസം അയക്കൂ"),  # price vs address
        ("ధర", "ధరించండి"),  # price vs "wear it"
        # Hindi doesn't glue endings on, so no prefix matching there
        ("दाम", "दामाद"),
        # English stays whole-word
        ("link", "linkedin profile"),
        # One-letter keywords never swallow longer words
        ("ல", "லிங்க்"),
    ],
)
def test_does_not_match_other_words(keyword, text):
    assert not matches(keyword, text)


def test_exact_stays_exact():
    assert matches("விலை", "விலை!", "exact")
    assert not matches("விலை", "விலையை", "exact")


def test_keywords_saved_before_folding_still_match():
    # Saved before the nukta was folded: still matches without re-saving.
    # (A joiner saved back then became a space, which can't be told apart from a real
    # one; re-saving that automation fixes it.)
    assert rule_matches_text(R(["क़ीमत"]), "कीमत")


def test_blocked_words_use_the_same_rules():
    assert contains_blocked_word("ഫ്രീ ഓഫറുകൾ ഇവിടെ", ["ഫ്രീ"]) == "ഫ്രീ"
    assert contains_blocked_word("free money", ["free money"]) == "free money"


def test_phrase_in_needs_words_in_order():
    assert phrase_in("how much is it", "how much")
    assert not phrase_in("much how", "how much")
