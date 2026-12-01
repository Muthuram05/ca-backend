"""Sign in with Google (OpenID Connect, authorization-code flow with PKCE).

Google is only the front door: it tells us who the person is (a stable `sub` and a
verified email). Instagram is connected afterwards, to that person's account.
"""

import base64
import hashlib
import secrets
from urllib.parse import urlencode

import httpx

from .config import Settings

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"


class GoogleError(Exception):
    pass


def pkce_pair() -> tuple[str, str]:
    """A PKCE verifier and its S256 challenge."""
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


class GoogleClient:
    def __init__(self, settings: Settings, http: httpx.Client | None = None):
        self.settings = settings
        self.http = http or httpx.Client(timeout=15)

    @property
    def configured(self) -> bool:
        return bool(self.settings.google_client_id and self.settings.google_client_secret)

    def authorize_url(self, state: str, code_challenge: str) -> str:
        return AUTHORIZE_URL + "?" + urlencode(
            {
                "client_id": self.settings.google_client_id,
                "redirect_uri": self.settings.google_redirect_uri,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
                # Always show the account chooser: shops often share a laptop
                "prompt": "select_account",
            }
        )

    def fetch_profile(self, code: str, code_verifier: str) -> dict:
        """Exchanges the code and returns {sub, email, name, picture} for a verified email.

        The userinfo response comes straight from Google over TLS with the token we just
        received, so there is no ID token signature to check here.
        """
        try:
            token = self.http.post(
                TOKEN_URL,
                data={
                    "code": code,
                    "client_id": self.settings.google_client_id,
                    "client_secret": self.settings.google_client_secret,
                    "redirect_uri": self.settings.google_redirect_uri,
                    "grant_type": "authorization_code",
                    "code_verifier": code_verifier,
                },
            )
            if token.status_code != 200:
                raise GoogleError(f"Token exchange failed ({token.status_code}): {token.text[:300]}")
            access_token = token.json()["access_token"]
            info = self.http.get(USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"})
            if info.status_code != 200:
                raise GoogleError(f"Userinfo failed ({info.status_code}): {info.text[:300]}")
            profile = info.json()
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise GoogleError(str(exc)) from exc

        if not profile.get("sub") or not profile.get("email"):
            raise GoogleError("Google did not return an account id and email")
        if profile.get("email_verified") is False:
            raise GoogleError("This Google account's email address is not verified")
        return {
            "sub": str(profile["sub"]),
            "email": str(profile["email"]).strip().lower(),
            "name": profile.get("name"),
            "picture": profile.get("picture"),
        }
