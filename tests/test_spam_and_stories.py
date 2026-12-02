"""Story automations and spam control."""

import json
from datetime import timedelta

from app.matcher import contains_blocked_word
from app.models import Activity, utcnow

from conftest import make_rule
from test_webhook import activity, dm_payload, dm_route, payload, post_event, sender_route  # noqa: F401 (fixtures)


def story_reply(mid="s1", text="price?", sender="999"):
    data = dm_payload(mid=mid, text=text, sender=sender)
    data["entry"][0]["messaging"][0]["message"]["reply_to"] = {"story": {"id": "st1", "url": "https://cdn/x"}}
    return data


def story_mention(mid="sm1", sender="999"):
    data = dm_payload(mid=mid, text="", sender=sender)
    message = data["entry"][0]["messaging"][0]["message"]
    del message["text"]
    message["attachments"] = [{"type": "story_mention", "payload": {"url": "https://cdn/y"}}]
    return data


def sent_texts(dm_route):
    return [json.loads(c.request.content)["message"]["text"] for c in dm_route.calls]


# ---------- Stories ----------


def test_a_story_reply_goes_to_the_story_automation(logged_in, ctx, dm_route, sender_route):
    make_rule(logged_in, keywords="price", applies_to="dms", dm_message="DM rule")
    make_rule(logged_in, keywords="price", applies_to="story_replies", dm_message="Story rule")
    post_event(logged_in, story_reply())
    assert sent_texts(dm_route) == ["Story rule"]
    [entry] = activity(ctx)
    assert (entry.source, entry.status) == ("story", "sent")


def test_a_story_reply_falls_back_to_dm_automations(logged_in, dm_route, sender_route):
    """Before story automations, a story reply was answered as a DM. That still happens."""
    make_rule(logged_in, keywords="price", applies_to="dms", dm_message="DM rule")
    post_event(logged_in, story_reply())
    assert sent_texts(dm_route) == ["DM rule"]


def test_a_plain_dm_is_not_a_story_reply(logged_in, dm_route, sender_route):
    make_rule(logged_in, keywords="price", applies_to="story_replies")
    post_event(logged_in, dm_payload())
    assert dm_route.call_count == 0


def test_a_story_mention_is_answered(logged_in, ctx, dm_route, sender_route):
    rule = make_rule(logged_in, keywords="ignored", applies_to="story_mentions", dm_message="Thanks for the shoutout!")
    # A mention has no words, so the automation answers every mention
    assert (rule["match_type"], rule["keywords"], rule["name"]) == ("any", [], "Story mentions")
    post_event(logged_in, story_mention())
    assert sent_texts(dm_route) == ["Thanks for the shoutout!"]
    [entry] = activity(ctx)
    assert (entry.source, entry.comment_text) == ("mention", "Mentioned you in their story")


def test_a_mention_needs_a_mention_automation(logged_in, dm_route, sender_route):
    make_rule(logged_in, match_type="any", keywords="", applies_to="dms")
    post_event(logged_in, story_mention())
    assert dm_route.call_count == 0


def test_story_automations_cannot_be_pinned_or_reply_publicly(logged_in):
    res = logged_in.post(
        "/api/rules", json={"keywords": "hi", "dm_message": "x", "applies_to": "story_replies", "media_id": "reel1"}
    )
    assert res.status_code == 422
    res = logged_in.post(
        "/api/rules", json={"keywords": "hi", "dm_message": "x", "applies_to": "story_replies", "public_reply": "yo"}
    )
    assert res.status_code == 422


# ---------- Spam control ----------


def test_once_per_person_is_the_default(logged_in, ctx, dm_route):
    rule = make_rule(logged_in)
    assert rule["once_per_person"] is True
    post_event(logged_in, payload(comment_id="c1"))
    post_event(logged_in, payload(comment_id="c2"))  # same person comments "link" again
    post_event(logged_in, payload(comment_id="c3", from_id="555", username="other"))
    assert dm_route.call_count == 2
    statuses = [(a.username, a.status, a.error) for a in activity(ctx)]
    assert statuses[1] == ("fan", "skipped", "Already sent this automation to them once")


def test_comment_floods_are_capped_per_hour(logged_in, dm_route):
    make_rule(logged_in, once_per_person=False)
    for i in range(5):
        post_event(logged_in, payload(comment_id=f"c{i}"))
    assert dm_route.call_count == 3


def test_skipped_replies_do_not_use_the_monthly_allowance(logged_in, dm_route):
    make_rule(logged_in)
    post_event(logged_in, payload(comment_id="c1"))
    post_event(logged_in, payload(comment_id="c2"))
    assert logged_in.get("/api/me").json()["plan"]["replies_used"] == 1


MODERATION_OFF = {
    "moderation_words": [],
    "moderation_action": "hide",
    "hide_links": False,
    "hide_mention_spam": False,
    "hide_repeats": False,
    "hide_blocked_users": False,
}


def test_safety_settings_round_trip(logged_in):
    assert logged_in.get("/api/me").json()["safety"] == {
        "reply_cooldown_minutes": 0,
        "blocked_words": [],
        "blocked_users": [],
        **MODERATION_OFF,
    }
    res = logged_in.put(
        "/api/account/safety",
        json={"reply_cooldown_minutes": 60, "blocked_words": "Scam, free money ,scam", "blocked_users": "@Spammer.1\nbot_two"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["safety"] == {
        "reply_cooldown_minutes": 60,
        "blocked_words": ["scam", "free money"],
        "blocked_users": ["spammer.1", "bot_two"],
        **MODERATION_OFF,
    }
    assert logged_in.put("/api/account/safety", json={"reply_cooldown_minutes": 7}).status_code == 422
    assert logged_in.put("/api/account/safety", json={"blocked_users": "not a name!"}).status_code == 422


def test_saving_part_of_the_settings_keeps_the_rest(logged_in):
    logged_in.put("/api/account/safety", json={"hide_links": True, "blocked_words": "scam"})
    got = logged_in.put("/api/account/safety", json={"reply_cooldown_minutes": 10}).json()["safety"]
    assert got["hide_links"] is True and got["blocked_words"] == ["scam"] and got["reply_cooldown_minutes"] == 10


def test_blocked_words_and_users_are_skipped(logged_in, ctx, dm_route):
    make_rule(logged_in, once_per_person=False)
    logged_in.put("/api/account/safety", json={"blocked_words": "free money", "blocked_users": "@Spammer"})
    post_event(logged_in, payload(comment_id="c1", text="link for FREE money!!"))
    post_event(logged_in, payload(comment_id="c2", from_id="777", username="spammer"))
    post_event(logged_in, payload(comment_id="c3", from_id="888", username="real_fan"))
    assert dm_route.call_count == 1
    reasons = [a.error for a in activity(ctx) if a.status == "skipped"]
    assert reasons == ["Contains a blocked word: free money", "@spammer is on your blocked list"]


def test_cooldown_spans_every_automation(logged_in, ctx, dm_route, sender_route):
    make_rule(logged_in, keywords="link")
    make_rule(logged_in, keywords="price", applies_to="dms")
    logged_in.put("/api/account/safety", json={"reply_cooldown_minutes": 60})
    post_event(logged_in, payload())  # comment from 999
    post_event(logged_in, dm_payload())  # then a DM from the same person
    assert dm_route.call_count == 1
    assert activity(ctx)[-1].error == "Replied to them in the last hour"

    # Once the cooldown has passed they are answered again
    with ctx.sessions() as db:
        for row in db.query(Activity).all():
            row.created_at = utcnow() - timedelta(hours=2)
        db.commit()
    post_event(logged_in, dm_payload(mid="m2"))
    assert dm_route.call_count == 2


def test_blocked_word_matching_uses_whole_words():
    assert contains_blocked_word("Get FREE money now!", ["free money"]) == "free money"
    assert contains_blocked_word("freemoney", ["free money"]) is None
    assert contains_blocked_word("scammer", ["scam"]) is None
