"""Comment moderation: hide or delete spam comments, never answer them, undo a hide."""

import pytest

from app.moderation import ModerationSettings, has_link_or_phone, judge

from conftest import GRAPH, IG_USER_ID, make_rule
from test_webhook import activity, payload, post_event, reply_route  # noqa: F401


def settings(**kw):
    base = dict(words=[], action="hide", links=False, mention_spam=False, repeats=False, blocked_users=False, blocked_usernames=[])
    base.update(kw)
    return ModerationSettings(**base)


# ---------- What counts ----------


@pytest.mark.parametrize(
    "text",
    ["check my bio bit.ly/abc", "visit myshop.com", "mystore.in/sale", "wa.me/919876543210", "https://x.co", "WhatsApp +91 98765 43210"],
)
def test_links_and_phone_numbers(text):
    assert has_link_or_phone(text)


@pytest.mark.parametrize("text", ["Is it available.In blue?", "price 499", "size 32 34 36", "order no 12345", "😍😍😍"])
def test_ordinary_comments_are_not_links(text):
    assert not has_link_or_phone(text)


def test_judge_order_and_reasons():
    assert judge(settings(), "free money bit.ly/x", "a", False) is None  # all off
    assert judge(settings(words=["free money"]), "FREE money!!", "a", False).reason == "Contains “free money”"
    # same matching as keywords: endings in the South Indian languages
    assert judge(settings(words=["ஃப்ரீ"]), "ஃப்ரீயா கிடைக்கும்", "a", False)
    assert judge(settings(links=True), "dm me at bit.ly/x", "a", False).reason == "Has a link"
    assert judge(settings(mention_spam=True), "@a @b look", "a", False) is None
    assert judge(settings(mention_spam=True), "@a @b @c look", "a", False).reason == "Tags 3 accounts"
    assert judge(settings(repeats=True), "nice", "a", True).reason == "Same comment again from the same person"
    assert judge(settings(repeats=True), "🔥🔥", "a", True) is None  # emoji-only repeats are just fans
    blocked = settings(blocked_users=True, blocked_usernames=["bot_1"])
    assert judge(blocked, "hi", "@Bot_1", False).reason == "@bot_1 is on your blocked list"
    assert judge(blocked, "hi", "someone", False) is None
    assert judge(settings(words=["x"], action="delete"), "x", "a", False).action == "delete"


# ---------- End to end through the webhook ----------


@pytest.fixture
def hide_route(ig_mock):
    return ig_mock.post(f"{GRAPH}/c1").respond(json={"success": True})


def save(client, **body):
    res = client.put("/api/account/safety", json=body)
    assert res.status_code == 200, res.text
    return res.json()["safety"]


def test_a_spam_comment_is_hidden_and_never_answered(logged_in, ctx, ig_mock, hide_route):
    make_rule(logged_in, keywords="link", dm_message="Here you go")
    private = ig_mock.post(f"{GRAPH}/{IG_USER_ID}/messages")
    save(logged_in, moderation_words="free money", hide_links=True)

    post_event(logged_in, payload(text="link? free money at bit.ly/x"))

    assert hide_route.called and hide_route.calls[0].request.url.params["hide"] == "true"
    assert not private.called
    [entry] = activity(ctx)
    assert (entry.status, entry.error) == ("hidden", "Contains “free money”")
    assert logged_in.get("/api/me").json()["stats"]["moderated_7d"] == 1


def test_delete_instead_of_hide(logged_in, ctx, ig_mock):
    route = ig_mock.delete(f"{GRAPH}/c1").respond(json={"success": True})
    save(logged_in, moderation_words="scam", moderation_action="delete")
    post_event(logged_in, payload(text="scam"))
    assert route.called
    assert activity(ctx)[0].status == "deleted"


def test_nothing_happens_when_moderation_is_off(logged_in, ctx, ig_mock):
    route = ig_mock.post(f"{GRAPH}/c1")
    post_event(logged_in, payload(text="bit.ly/x free money"))
    assert not route.called
    assert all(a.status not in ("hidden", "deleted") for a in activity(ctx))


def test_the_same_comment_twice_is_hidden_the_second_time(logged_in, ctx, ig_mock):
    first = ig_mock.post(f"{GRAPH}/c1")
    second = ig_mock.post(f"{GRAPH}/c2").respond(json={"success": True})
    save(logged_in, hide_repeats=True)
    post_event(logged_in, payload(comment_id="c1", text="Follow me pls"))
    post_event(logged_in, payload(comment_id="c2", text="follow me PLS!!"))
    post_event(logged_in, payload(comment_id="c1", text="Follow me pls"))  # a redelivery is not a repeat
    assert not first.called and second.called
    assert [a.status for a in activity(ctx) if a.status == "hidden"] == ["hidden"]


def test_blocked_accounts_comments_get_hidden(logged_in, ctx, hide_route):
    save(logged_in, blocked_users="@spam.bot", hide_blocked_users=True)
    post_event(logged_in, payload(text="hello", username="spam.bot"))
    assert hide_route.called


def test_unhide_from_activity(logged_in, ctx, ig_mock, hide_route):
    save(logged_in, hide_links=True)
    post_event(logged_in, payload(text="bit.ly/x"))
    [entry] = activity(ctx)
    res = logged_in.post(f"/api/activity/{entry.id}/unhide")
    assert res.status_code == 200 and res.json()["status"] == "unhidden"
    assert hide_route.calls[-1].request.url.params["hide"] == "false"
    assert logged_in.post(f"/api/activity/{entry.id}/unhide").status_code == 404  # only once


def test_failure_to_hide_is_logged(logged_in, ctx, ig_mock):
    ig_mock.post(f"{GRAPH}/c1").respond(400, json={"error": {"message": "Unsupported"}})
    save(logged_in, moderation_words="scam")
    post_event(logged_in, payload(text="scam"))
    [entry] = activity(ctx)
    assert entry.status == "failed" and "Could not hide" in entry.error


def test_settings_round_trip_and_validation(logged_in):
    got = save(logged_in, moderation_words="free money, ஃப்ரீ", moderation_action="delete", hide_mention_spam=True)
    assert got["moderation_words"] == ["free money", "ஃப்ரீ"]
    assert got["moderation_action"] == "delete" and got["hide_mention_spam"] is True
    assert got["hide_links"] is False
    assert logged_in.put("/api/account/safety", json={"moderation_action": "ban"}).status_code == 422
