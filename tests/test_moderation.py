"""Spam filters: automations that hide or delete comments, per reel, and never answer them."""

from types import SimpleNamespace

import pytest

from app.models import Account, Rule
from app.moderation import catch_reason, find_filter, has_link_or_phone
from app.services import move_account_moderation_to_filters

from conftest import GRAPH, IG_USER_ID, make_rule
from test_webhook import activity, payload, post_event  # noqa: F401


def f(keywords=(), catches=(), action="hide", media_id=None, created_at="2026-01-01", enabled=True, name="f"):
    return SimpleNamespace(
        keywords=list(keywords), catches=list(catches), action=action, media_id=media_id,
        created_at=created_at, enabled=enabled, name=name,
    )


def make_filter(client, **fields):
    body = {"action": "hide", "keywords": "", "catches": [], **fields}
    res = client.post("/api/rules", json=body)
    assert res.status_code == 201, res.text
    return res.json()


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


def test_what_a_filter_catches():
    assert catch_reason(f(), "free money bit.ly/x", "a", False, []) is None  # catches nothing
    assert catch_reason(f(["free money"]), "FREE money!!", "a", False, []) == "Contains “free money”"
    # matched like keywords: endings in the South Indian languages
    assert catch_reason(f(["ஃப்ரீ"]), "ஃப்ரீயா கிடைக்கும்", "a", False, [])
    assert catch_reason(f(catches=["links"]), "dm me at bit.ly/x", "a", False, []) == "Has a link"
    assert catch_reason(f(catches=["mentions"]), "@a @b look", "a", False, []) is None
    assert catch_reason(f(catches=["mentions"]), "@a @b @c look", "a", False, []) == "Tags 3 accounts"
    assert catch_reason(f(catches=["repeats"]), "nice", "a", True, []) == "Same comment again from the same person"
    assert catch_reason(f(catches=["repeats"]), "🔥🔥", "a", True, []) is None  # emoji-only repeats are just fans
    assert catch_reason(f(catches=["blocked"]), "hi", "@Bot_1", False, ["bot_1"]) == "@bot_1 is on your blocked list"
    assert catch_reason(f(catches=["blocked"]), "hi", "someone", False, ["bot_1"]) is None


def test_the_filter_on_this_reel_wins_then_the_oldest():
    everywhere = f(["scam"], action="hide", created_at="2026-01-01", name="everywhere")
    on_reel = f(["scam"], action="delete", media_id="reel1", created_at="2026-02-01", name="reel")
    newer = f(["scam"], created_at="2026-03-01", name="newer")
    assert find_filter([everywhere, on_reel, newer], "reel1", "scam", "a", False, []).rule is on_reel
    assert find_filter([everywhere, on_reel, newer], "reel1", "scam", "a", False, []).action == "delete"
    assert find_filter([newer, everywhere, on_reel], "reel2", "scam", "a", False, []).rule is everywhere
    # a pinned filter that doesn't catch it leaves it to the next one
    links_only = f(catches=["links"], media_id="reel1")
    assert find_filter([links_only, everywhere], "reel1", "scam", "a", False, []).rule is everywhere
    assert find_filter([f(["scam"], enabled=False)], None, "scam", "a", False, []) is None


# ---------- Saving a filter ----------


def test_a_filter_needs_something_to_catch_and_no_dm(logged_in):
    bad = logged_in.post("/api/rules", json={"action": "hide"})
    assert bad.status_code == 422 and "pick something to catch" in bad.text
    saved = make_filter(logged_in, keywords="Scam, fake", catches=["links", "links"], applies_to="dms", dm_message="x", public_reply="y")
    assert saved["action"] == "hide" and saved["catches"] == ["links"]
    assert saved["applies_to"] == "comments" and saved["dm_message"] == "" and saved["public_reply"] is None
    assert saved["name"] == "Hide: scam, fake, links"
    assert logged_in.post("/api/rules", json={"action": "hide", "catches": ["ban"]}).status_code == 422
    # a reply automation still needs its DM
    assert logged_in.post("/api/rules", json={"keywords": "link"}).status_code == 422


def test_filters_count_towards_automations_switched_on(logged_in):
    make_filter(logged_in, catches=["links"])
    assert logged_in.get("/api/me").json()["plan"]["active_automations"] == 1


# ---------- End to end through the webhook ----------


@pytest.fixture
def hide_route(ig_mock):
    return ig_mock.post(f"{GRAPH}/c1").respond(json={"success": True})


def test_a_caught_comment_is_hidden_and_never_answered(logged_in, ctx, ig_mock, hide_route):
    make_rule(logged_in, keywords="link", dm_message="Here you go")
    private = ig_mock.post(f"{GRAPH}/{IG_USER_ID}/messages")
    spam = make_filter(logged_in, keywords="free money", catches=["links"], name="Spam")

    post_event(logged_in, payload(text="link? free money at bit.ly/x"))

    assert hide_route.called and hide_route.calls[0].request.url.params["hide"] == "true"
    assert not private.called
    [entry] = activity(ctx)
    assert (entry.status, entry.error, entry.rule_name) == ("hidden", "Contains “free money”", "Spam")
    assert logged_in.get("/api/me").json()["stats"]["moderated_7d"] == 1
    assert next(r for r in logged_in.get("/api/rules").json() if r["id"] == spam["id"])["sent_count"] == 1


def test_hide_on_one_reel_delete_on_another(logged_in, ctx, ig_mock):
    hide = ig_mock.post(f"{GRAPH}/c1").respond(json={"success": True})
    delete = ig_mock.delete(f"{GRAPH}/c2").respond(json={"success": True})
    make_filter(logged_in, keywords="scam", action="hide", media_id="reel1")
    make_filter(logged_in, keywords="scam", action="delete", media_id="reel2")
    post_event(logged_in, payload(comment_id="c1", text="scam", media_id="reel1"))
    post_event(logged_in, payload(comment_id="c2", text="scam", media_id="reel2"))
    post_event(logged_in, payload(comment_id="c3", text="scam", media_id="reel3"))  # no filter there
    assert hide.called and delete.called
    assert [a.status for a in activity(ctx)] == ["hidden", "deleted"]


def test_a_paused_filter_does_nothing(logged_in, ctx, ig_mock):
    route = ig_mock.post(f"{GRAPH}/c1")
    make_filter(logged_in, keywords="scam", enabled=False)
    post_event(logged_in, payload(text="scam"))
    assert not route.called


def test_the_same_comment_twice_is_hidden_the_second_time(logged_in, ctx, ig_mock):
    first = ig_mock.post(f"{GRAPH}/c1")
    second = ig_mock.post(f"{GRAPH}/c2").respond(json={"success": True})
    make_filter(logged_in, catches=["repeats"])
    post_event(logged_in, payload(comment_id="c1", text="Follow me pls"))
    post_event(logged_in, payload(comment_id="c2", text="follow me PLS!!"))
    post_event(logged_in, payload(comment_id="c1", text="Follow me pls"))  # a redelivery is not a repeat
    assert not first.called and second.called


def test_blocked_accounts_comments_get_hidden(logged_in, ctx, hide_route):
    logged_in.put("/api/account/safety", json={"blocked_users": "@spam.bot"})
    make_filter(logged_in, catches=["blocked"])
    post_event(logged_in, payload(text="hello", username="spam.bot"))
    assert hide_route.called


def test_unhide_from_activity(logged_in, ctx, ig_mock, hide_route):
    make_filter(logged_in, catches=["links"])
    post_event(logged_in, payload(text="bit.ly/x"))
    [entry] = activity(ctx)
    res = logged_in.post(f"/api/activity/{entry.id}/unhide")
    assert res.status_code == 200 and res.json()["status"] == "unhidden"
    assert hide_route.calls[-1].request.url.params["hide"] == "false"
    assert logged_in.post(f"/api/activity/{entry.id}/unhide").status_code == 404  # only once


def test_failure_to_hide_is_logged(logged_in, ctx, ig_mock):
    ig_mock.post(f"{GRAPH}/c1").respond(400, json={"error": {"message": "Unsupported"}})
    make_filter(logged_in, keywords="scam")
    post_event(logged_in, payload(text="scam"))
    [entry] = activity(ctx)
    assert entry.status == "failed" and "Could not hide" in entry.error


# ---------- The first release's account-wide settings become a filter ----------


def test_account_wide_moderation_becomes_a_filter(logged_in, ctx):
    with ctx.sessions() as db:
        account = db.get(Account, IG_USER_ID)
        account.moderation_words = ["scam"]
        account.moderation_action = "delete"
        account.hide_links = True
        db.commit()

    assert move_account_moderation_to_filters(ctx) == 1
    assert move_account_moderation_to_filters(ctx) == 0  # only once

    with ctx.sessions() as db:
        [rule] = db.query(Rule).all()
        assert (rule.action, rule.keywords, rule.catches, rule.media_id) == ("delete", ["scam"], ["links"], None)
        assert rule.name == "Delete: scam, links" and rule.enabled
        account = db.get(Account, IG_USER_ID)
        assert account.moderation_words == [] and account.hide_links is False
