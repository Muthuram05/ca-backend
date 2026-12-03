"""Google sign-in, Instagram ownership, and the free plan's limits and referrals."""

from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest

from app.google import TOKEN_URL
from app.models import Account, Activity, PlanInterest, Rule, User
from app.plan import ACTIVE_AUTOMATIONS, month_window, usage
from app.services import handle_comment
from conftest import GOOGLE_PROFILE, IG_USER_ID, google_login, login, make_rule

OTHER = {"sub": "google-2", "email": "other@example.com", "name": "Other Shop"}


# ---------- Google sign-in ----------


def test_google_start_uses_pkce_and_state(client):
    res = client.get("/auth/google", follow_redirects=False)
    url = urlparse(res.headers["location"])
    params = parse_qs(url.query)
    assert url.netloc == "accounts.google.com"
    assert params["client_id"] == ["google-id"]
    assert params["redirect_uri"] == ["https://reeldm.test/auth/google/callback"]
    assert params["scope"] == ["openid email profile"]
    assert params["code_challenge_method"] == ["S256"]
    assert len(params["state"][0]) > 20


def test_google_sign_in_creates_a_user_without_instagram(client, google_mock, ctx):
    assert google_login(client).headers["location"] == "/"
    token_call = next(c.request for c in google_mock.calls if str(c.request.url) == TOKEN_URL)
    assert b"code_verifier=" in token_call.content

    session = client.get("/api/session").json()
    assert session["user"]["email"] == "shop@example.com"
    assert session["account"] is None
    # Analytics has to identify someone from the moment they sign in, before any
    # Instagram account exists, and must never receive the raw user id.
    analytics = session["user"]["analytics_id"]
    assert analytics and len(analytics) == 32
    assert session["user"]["id"] not in analytics
    assert client.get("/api/me").status_code == 409
    assert client.get("/api/rules").status_code == 409
    with ctx.sessions() as db:
        assert db.query(User).count() == 1


def test_signing_in_again_finds_the_same_person(client, ctx):
    google_login(client)
    client.post("/auth/logout")
    google_login(client, {**GOOGLE_PROFILE, "email": "SHOP@example.com", "name": "Renamed"})
    with ctx.sessions() as db:
        users = db.query(User).all()
        assert len(users) == 1 and users[0].name == "Renamed"


def test_google_callback_rejects_forged_state(client, google_mock):
    client.get("/auth/google", follow_redirects=False)
    res = client.get("/auth/google/callback?code=x&state=forged", follow_redirects=False)
    assert "error=" in res.headers["location"]
    assert client.get("/api/session").status_code == 401
    assert not google_mock.calls


def test_unverified_google_email_is_refused(client):
    res = google_login(client, {"sub": "g-9", "email": "x@example.com", "email_verified": False})
    assert "error=" in res.headers["location"]
    assert client.get("/api/session").status_code == 401


def test_google_not_configured_explains(client, ctx):
    object.__setattr__(ctx.settings, "google_client_id", "")
    res = client.get("/auth/google", follow_redirects=False)
    assert "isn%27t%20set%20up" in res.headers["location"] or "set up" in res.headers["location"]


# ---------- Instagram belongs to the signed-in person ----------


def test_instagram_connect_needs_a_sign_in_first(client):
    res = client.get("/auth/instagram", follow_redirects=False)
    assert "Sign in with Google first" in res.headers["location"].replace("%20", " ")


def test_connected_account_is_recorded_against_the_person(logged_in, ctx):
    session = logged_in.get("/api/session").json()
    assert session["account"]["username"] == "creator"
    with ctx.sessions() as db:
        user = db.query(User).one()
        assert db.get(Account, IG_USER_ID).user_id == user.id


def test_someone_else_cannot_take_a_connected_instagram(logged_in, ig_mock, ctx):
    logged_in.post("/auth/logout")
    google_login(logged_in, OTHER)
    ig_mock.routes.clear()
    res = login(logged_in, ig_mock)
    location = res.headers["location"].replace("%20", " ")
    assert "already connected to another stilltyping sign-in" in location
    assert "sh•" in res.headers["location"] or "sh%E2%80%A2" in res.headers["location"]
    assert logged_in.get("/api/session").json()["account"] is None
    with ctx.sessions() as db:
        owner = db.scalar(__import__("sqlalchemy").select(User).where(User.email == "shop@example.com"))
        assert db.get(Account, IG_USER_ID).user_id == owner.id


def test_free_plan_connects_one_instagram(logged_in, ig_mock):
    ig_mock.routes.clear()
    res = login(logged_in, ig_mock, user_id="17841400000000002", username="second_shop")
    assert "free plan connects one Instagram account" in res.headers["location"].replace("%20", " ")
    assert logged_in.get("/api/me").json()["username"] == "creator"


def test_an_unclaimed_account_is_claimed_with_its_automations(client, ig_mock, ctx):
    # An account connected before Google sign-in existed has no owner
    login(client, ig_mock)
    make_rule(client)
    with ctx.sessions() as db:
        db.get(Account, IG_USER_ID).user_id = None
        db.commit()
    client.post("/auth/logout")
    google_login(client, OTHER)
    ig_mock.routes.clear()
    login(client, ig_mock)
    assert len(client.get("/api/rules").json()) == 1


def test_disconnect_keeps_the_sign_in(logged_in, ctx):
    make_rule(logged_in)
    assert logged_in.delete("/api/instagram").status_code == 204
    assert logged_in.get("/api/session").json()["account"] is None
    with ctx.sessions() as db:
        assert db.query(Rule).count() == 0
        assert db.query(User).count() == 1


def test_delete_account_removes_the_person_too(logged_in, ctx):
    make_rule(logged_in)
    assert logged_in.delete("/api/account").status_code == 204
    assert logged_in.get("/api/session").status_code == 401
    with ctx.sessions() as db:
        assert db.query(User).count() == 0
        assert db.query(Account).count() == 0


# ---------- the plan: automations ----------


def test_fifty_automations_run_at_once(logged_in):
    assert ACTIVE_AUTOMATIONS == 50
    rules = [make_rule(logged_in, keywords=f"k{i}") for i in range(ACTIVE_AUTOMATIONS)]
    one_more = logged_in.post("/api/rules", json={"keywords": "k-extra", "dm_message": "hi"})
    assert one_more.status_code == 409
    assert "support@stilltyping.in" in one_more.json()["detail"]

    # Paused ones don't count
    paused = logged_in.post("/api/rules", json={"keywords": "k-paused", "dm_message": "hi", "enabled": False})
    assert paused.status_code == 201
    assert logged_in.patch(f"/api/rules/{paused.json()['id']}", json={"enabled": True}).status_code == 409
    logged_in.patch(f"/api/rules/{rules[0]['id']}", json={"enabled": False})
    assert logged_in.patch(f"/api/rules/{paused.json()['id']}", json={"enabled": True}).status_code == 200
    # Re-enabling via a full edit is checked the same way
    again = logged_in.put(f"/api/rules/{rules[0]['id']}", json={"keywords": "k0", "dm_message": "hi", "enabled": True})
    assert again.status_code == 409
    assert logged_in.get("/api/me").json()["plan"]["active_automations"] == ACTIVE_AUTOMATIONS


# ---------- the plan: replies ----------


def seed_sent(ctx, count, when=None):
    with ctx.sessions() as db:
        db.add_all(
            Activity(ig_user_id=IG_USER_ID, comment_id=f"seed{i}", status="sent", created_at=when or datetime.now(timezone.utc))
            for i in range(count)
        )
        db.commit()


def test_month_resets_on_the_first_in_india_time():
    # 31 Dec 19:00 UTC is already 1 Jan 00:30 in India
    start, nxt = month_window(datetime(2026, 12, 31, 19, 0, tzinfo=timezone.utc))
    assert start == datetime(2026, 12, 31, 18, 30, tzinfo=timezone.utc)
    assert nxt == datetime(2027, 1, 31, 18, 30, tzinfo=timezone.utc)


@pytest.mark.parametrize("sent,state", [(0, "ok"), (1199, "ok"), (1200, "notice"), (1500, "grace"), (2000, "stopped")])
def test_meter_states(logged_in, ctx, sent, state):
    seed_sent(ctx, sent)
    plan = logged_in.get("/api/me").json()["plan"]
    assert plan["replies_used"] == sent
    assert plan["replies_limit"] == 1500
    assert plan["replies_hard_limit"] == 2000
    assert plan["state"] == state


def test_only_this_months_delivered_replies_count(logged_in, ctx):
    seed_sent(ctx, 3, when=datetime.now(timezone.utc) - timedelta(days=40))
    with ctx.sessions() as db:
        db.add(Activity(ig_user_id=IG_USER_ID, comment_id="f", status="failed"))
        db.commit()
    assert logged_in.get("/api/me").json()["plan"]["replies_used"] == 0


def comment_event(cid, text="link"):
    return {"id": cid, "text": text, "from": {"id": "fan", "username": "fan"}, "media": {"id": "reel1"}}


def test_replies_keep_going_through_the_grace_then_stop(logged_in, ig_mock, ctx):
    from conftest import GRAPH

    make_rule(logged_in)
    sent = ig_mock.post(f"{GRAPH}/{IG_USER_ID}/messages").respond(json={"message_id": "m"})
    seed_sent(ctx, 1999)
    handle_comment(ctx, IG_USER_ID, comment_event("past-limit"))  # reply 2,000: still sent
    assert sent.call_count == 1
    handle_comment(ctx, IG_USER_ID, comment_event("over"))  # now stopped
    assert sent.call_count == 1
    assert logged_in.get("/api/me").json()["plan"]["state"] == "stopped"


def test_need_more_replies_is_saved_once(logged_in, ctx):
    seed_sent(ctx, 1500)
    assert logged_in.get("/api/me").json()["plan"]["asked_for_more"] is False
    body = {"replies_wanted": "5000", "note": "Diwali sale"}
    assert logged_in.post("/api/plan/interest", json=body).status_code == 204
    assert logged_in.post("/api/plan/interest", json={"replies_wanted": "more"}).status_code == 204
    with ctx.sessions() as db:
        rows = db.query(PlanInterest).all()
        assert len(rows) == 1 and rows[0].replies_wanted == "more" and rows[0].replies_used == 1500
    assert logged_in.get("/api/me").json()["plan"]["asked_for_more"] is True
    assert logged_in.post("/api/plan/interest", json={"replies_wanted": "lots"}).status_code == 422


# ---------- referrals ----------


def test_invite_bonus_needs_a_real_reply_and_a_connected_shop(logged_in, ig_mock, ctx):
    from conftest import GRAPH

    inviter = logged_in.get("/api/me").json()["plan"]["referral"]
    assert inviter["link"] == f"https://reeldm.test/?ref={inviter['code']}"
    assert inviter["bonus"] == 0

    # A second shop arrives on the invite link and connects its own Instagram
    from fastapi.testclient import TestClient

    with TestClient(logged_in.app, base_url="https://reeldm.test") as friend:
        google_login(friend, OTHER, ref=inviter["code"])
        ig_mock.routes.clear()
        login(friend, ig_mock, user_id="17841400000000002", username="friend_shop")
        make_rule(friend)
        assert friend.get("/api/me").json()["plan"]["referral"]["bonus"] == 0  # no real reply yet

        ig_mock.post(f"{GRAPH}/17841400000000002/messages").respond(json={"message_id": "m"})
        handle_comment(ctx, "17841400000000002", comment_event("first-real"))
        assert friend.get("/api/me").json()["plan"]["replies_limit"] == 2000
        assert logged_in.get("/api/me").json()["plan"]["replies_limit"] == 2000
        assert logged_in.get("/api/me").json()["plan"]["referral"]["invited"] == 1

        # The bonus lasts while the invited shop stays connected
        assert friend.delete("/api/instagram").status_code == 204
    assert logged_in.get("/api/me").json()["plan"]["replies_limit"] == 1500


def test_an_existing_person_cannot_be_invited_and_bonus_is_capped(logged_in, ctx):
    code = logged_in.get("/api/me").json()["plan"]["referral"]["code"]
    logged_in.post("/auth/logout")
    google_login(logged_in, ref=code)  # signing in again on your own link
    with ctx.sessions() as db:
        assert db.query(User).one().referred_by is None

    me = db_user = None
    with ctx.sessions() as db:
        me = db.query(User).one()
        for i in range(6):
            friend = User(email=f"f{i}@x.test", google_sub=f"f{i}", referred_by=me.id,
                          referral_qualified_at=datetime.now(timezone.utc))
            db.add(friend)
            db.flush()
            db.add(Account(ig_user_id=f"9{i}", username=f"f{i}", access_token_encrypted="x",
                           token_expires_at=datetime.now(timezone.utc), user_id=friend.id))
        db.commit()
        db_user = db.get(Account, IG_USER_ID)
        plan = usage(db, db_user, "https://reeldm.test")
    assert plan["referral"]["bonus"] == 2000
    assert plan["replies_limit"] == 3500


# ---------- starting from the marketing site ----------


@pytest.fixture
def site_client(settings, ig_mock, google_mock):
    """The app with the marketing site configured, as SITE_URL does in production."""
    import dataclasses

    import httpx
    from fastapi.testclient import TestClient

    from app.google import GoogleClient
    from app.instagram import InstagramClient
    from app.main import create_app

    s = dataclasses.replace(settings, site_urls=("https://site.test", "https://www.site.test"))
    ig = InstagramClient(s, http=httpx.Client(transport=httpx.MockTransport(ig_mock.handler)))
    google = GoogleClient(s, http=httpx.Client(transport=httpx.MockTransport(google_mock.handler)))
    app = create_app(s, ig=ig, google=google, run_background_jobs=False)
    app.state.google_mock = google_mock
    with TestClient(app, base_url="https://reeldm.test") as c:
        yield c


def site_google_login(client):
    start = client.get("/auth/google?source=site", follow_redirects=False)
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    return client.get(f"/auth/google/callback?code=g-code&state={state}", follow_redirects=False)


def test_from_the_site_a_new_person_returns_there_to_connect(site_client):
    res = site_google_login(site_client)
    assert res.headers["location"] == "https://site.test/sign-in?step=connect"


def test_from_the_site_a_connected_person_goes_to_the_dashboard(site_client, ig_mock):
    login(site_client, ig_mock)
    site_client.post("/auth/logout")
    assert site_google_login(site_client).headers["location"] == "/"


def test_from_the_app_sign_in_stays_on_the_app(site_client):
    assert google_login(site_client).headers["location"] == "/"


def test_site_errors_go_back_to_the_site(site_client):
    site_client.get("/auth/google?source=site", follow_redirects=False)
    res = site_client.get("/auth/google/callback?code=x&state=forged", follow_redirects=False)
    assert res.headers["location"].startswith("https://site.test/sign-in?error=")


def test_only_the_site_may_read_the_session(site_client):
    site_google_login(site_client)
    ok = site_client.get("/api/session", headers={"Origin": "https://site.test"})
    assert ok.headers["access-control-allow-origin"] == "https://site.test"
    assert ok.headers["access-control-allow-credentials"] == "true"
    other = site_client.get("/api/session", headers={"Origin": "https://evil.test"})
    assert "access-control-allow-origin" not in other.headers


def test_without_a_site_there_is_no_cors(client):
    res = client.get("/api/session", headers={"Origin": "https://site.test"})
    assert "access-control-allow-origin" not in res.headers
