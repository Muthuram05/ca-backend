"""Test fixtures.

Tests run against PostgreSQL when TEST_DATABASE_URL is set (CI does this), otherwise SQLite.
    TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/reeldm_test pytest
"""

import os
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app.config import Settings, normalize_database_url
from app.google import TOKEN_URL, USERINFO_URL, GoogleClient
from app.instagram import InstagramClient
from app.main import create_app
from app.models import Base

GRAPH = "https://graph.facebook.com/v23.0"
GOOGLE_PROFILE = {"sub": "google-1", "email": "shop@example.com", "email_verified": True, "name": "Shop Owner"}
IG_USER_ID = "17841400000000001"
APP_SCOPED_ID = "9876543210"


@pytest.fixture
def database_url(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        return f"sqlite:///{tmp_path / 'test.db'}"
    url = normalize_database_url(url)
    engine = create_engine(url)
    Base.metadata.drop_all(engine)  # fresh tables for every test
    engine.dispose()
    return url


@pytest.fixture
def settings(database_url, tmp_path):
    return Settings(
        base_url="https://reeldm.test",
        ig_app_id="app-id",
        ig_app_secret="app-secret",
        ig_config_id="config-id",
        webhook_verify_token="verify-me",
        session_secret="session-secret",
        token_encryption_key=Fernet.generate_key().decode(),
        database_url=database_url,
        frontend_dist=tmp_path / "no-frontend",
        google_client_id="google-id",
        google_client_secret="google-secret",
    )


@pytest.fixture
def ig_mock():
    """Fake Instagram API. Unmocked calls fail the test. Only the Instagram client uses it,
    so the TestClient's own requests to the app are unaffected."""
    return respx.MockRouter(assert_all_called=False, assert_all_mocked=True)


@pytest.fixture
def google_mock():
    """Fake Google. Each test signs in as GOOGLE_PROFILE unless it sets its own."""
    router = respx.MockRouter(assert_all_called=False, assert_all_mocked=True)
    router.post(TOKEN_URL).respond(json={"access_token": "g-token", "id_token": "x", "token_type": "Bearer"})
    router.get(USERINFO_URL, name="userinfo").respond(json=GOOGLE_PROFILE)
    return router


@pytest.fixture
def app(settings, ig_mock, google_mock):
    ig = InstagramClient(settings, http=httpx.Client(transport=httpx.MockTransport(ig_mock.handler)))
    google = GoogleClient(settings, http=httpx.Client(transport=httpx.MockTransport(google_mock.handler)))
    app = create_app(settings, ig=ig, google=google, run_background_jobs=False)
    app.state.google_mock = google_mock
    return app


@pytest.fixture
def client(app):
    with TestClient(app, base_url="https://reeldm.test") as c:
        yield c


@pytest.fixture
def ctx(app):
    return app.state.ctx


def mock_login(ig_mock, *, token="long-token", user_id=IG_USER_ID, username="creator", subscribe_ok=True):
    # Both the code exchange and the long-lived exchange hit the same endpoint,
    # distinguished by grant_type; respx replays the first matching route.
    ig_mock.get(f"{GRAPH}/oauth/access_token").respond(
        json={"access_token": token, "token_type": "bearer", "expires_in": 5184000}
    )
    # The account is granted directly as a business asset.
    ig_mock.get(f"{GRAPH}/me/assigned_instagram_accounts").respond(
        json={
            "data": [
                {
                    "id": user_id,
                    "username": username,
                    "name": "Creator Name",
                    "profile_picture_url": "https://cdn.test/pic.jpg",
                }
            ]
        }
    )
    if subscribe_ok:
        ig_mock.post(f"{GRAPH}/{user_id}/subscribed_apps").respond(json={"success": True})
    else:
        ig_mock.post(f"{GRAPH}/{user_id}/subscribed_apps").respond(
            400, json={"error": {"message": "Missing permission", "code": 10}}
        )


def google_login(client, profile: dict | None = None, ref: str | None = None):
    """Signs in with (fake) Google. Pass a profile to sign in as someone else."""
    if profile is not None:
        client.app.state.google_mock.routes["userinfo"].respond(json={"email_verified": True, **profile})
    start = client.get("/auth/google" + (f"?ref={ref}" if ref else ""), follow_redirects=False)
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    return client.get(f"/auth/google/callback?code=g-code&state={state}", follow_redirects=False)


def login(client, ig_mock, google: bool = True, **kwargs):
    """Signs in with Google (unless already signed in), then connects Instagram."""
    if google and client.get("/api/session").status_code == 401:
        assert google_login(client).headers["location"] == "/"
    mock_login(ig_mock, **kwargs)
    start = client.get("/auth/instagram", follow_redirects=False)
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    return client.get(f"/auth/instagram/callback?code=the-code%23_&state={state}", follow_redirects=False)


@pytest.fixture
def logged_in(client, ig_mock):
    res = login(client, ig_mock)
    assert res.status_code == 303
    return client


def make_rule(client, **fields):
    body = {"keywords": "link", "dm_message": "Hi {username}! https://example.com/guide", **fields}
    res = client.post("/api/rules", json=body)
    assert res.status_code == 201, res.text
    return res.json()
