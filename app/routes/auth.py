import logging
import secrets
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from ..deps import get_ctx
from sqlalchemy import select

from ..google import GoogleError, pkce_pair
from ..models import Account
from ..instagram import InstagramError
from ..security import parse_signed_request
from ..services import AppContext, ConnectRefused, connect_account, delete_account_data, sign_in_with_google

log = logging.getLogger("reeldm")
router = APIRouter(prefix="/auth")


def _home(**params: str) -> RedirectResponse:
    query = "&".join(f"{k}={quote(v)}" for k, v in params.items())
    return RedirectResponse(f"/?{query}" if query else "/", status_code=303)


# ---------- Step 1: sign in with Google ----------


def _site(ctx: AppContext, **params: str) -> RedirectResponse:
    """Back to the marketing site's sign-in page."""
    query = "&".join(f"{k}={quote(v)}" for k, v in params.items())
    return RedirectResponse(f"{ctx.settings.site_url}/sign-in" + (f"?{query}" if query else ""), status_code=303)


@router.get("/google")
def google_login(
    request: Request, ref: str | None = None, source: str | None = None, ctx: AppContext = Depends(get_ctx)
):
    from_site = source == "site" and bool(ctx.settings.site_url)
    if not ctx.google.configured:
        error = "Google sign-in isn't set up on this server yet."
        return _site(ctx, error=error) if from_site else _home(error=error)
    request.session["google_from_site"] = from_site
    state = secrets.token_urlsafe(24)
    verifier, challenge = pkce_pair()
    request.session["google_state"] = state
    request.session["google_verifier"] = verifier
    if ref:
        request.session["ref"] = ref.strip().upper()[:16]
    return RedirectResponse(ctx.google.authorize_url(state, challenge), status_code=303)


@router.get("/google/callback")
def google_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    ctx: AppContext = Depends(get_ctx),
):
    expected_state = request.session.pop("google_state", None)
    verifier = request.session.pop("google_verifier", None)
    ref = request.session.pop("ref", None)
    from_site = bool(request.session.pop("google_from_site", False)) and bool(ctx.settings.site_url)

    def fail(message: str) -> RedirectResponse:
        return _site(ctx, error=message) if from_site else _home(error=message)

    if error:
        return fail("Google sign-in was cancelled.")
    if not code or not state or not expected_state or not verifier or not secrets.compare_digest(state, expected_state):
        return fail("Sign-in expired, please try again.")
    try:
        profile = ctx.google.fetch_profile(code, verifier)
        user = sign_in_with_google(ctx, profile, referral_code=ref)
    except GoogleError as exc:
        log.warning("Google sign-in failed: %s", exc)
        return fail("Google sign-in failed. Please try again.")
    except ConnectRefused as exc:
        return fail(str(exc))

    request.session.clear()
    request.session["user_id"] = user.id
    # Instagram already connected: straight to the dashboard. Otherwise the next step,
    # on whichever page they started from.
    with ctx.sessions() as db:
        connected = db.scalar(select(Account.ig_user_id).where(Account.user_id == user.id).limit(1))
    if connected or not from_site:
        return _home()
    return _site(ctx, step="connect")


# ---------- Step 2: connect Instagram to that person ----------


@router.get("/instagram")
def login(request: Request, ctx: AppContext = Depends(get_ctx)):
    if not request.session.get("user_id"):
        return _home(error="Sign in with Google first, then connect Instagram.")
    state = secrets.token_urlsafe(24)
    request.session["oauth_state"] = state
    return RedirectResponse(ctx.ig.authorize_url(state), status_code=303)


@router.get("/instagram/callback")
def callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error_description: str | None = None,
    ctx: AppContext = Depends(get_ctx),
):
    if error_description:
        return _home(error=f"Instagram login was cancelled: {error_description}")
    expected_state = request.session.pop("oauth_state", None)
    user_id = request.session.get("user_id")
    if not user_id:
        return _home(error="Sign in with Google first, then connect Instagram.")
    if not code or not state or not expected_state or not secrets.compare_digest(state, expected_state):
        return _home(error="Login expired, please try again.")

    try:
        # Instagram appends "#_" to the code
        account = connect_account(ctx, code.removesuffix("#_"), user_id)
    except ConnectRefused as exc:
        return _home(error=str(exc))
    except (InstagramError, KeyError) as exc:
        # get_profile reports every discovery probe it tried, which names the business and
        # system-user ids. That belongs in the logs, not in a stranger's address bar.
        log.warning("Instagram login failed: %s", exc)
        return _home(error="Instagram login failed. Check that you picked a Business or Creator account, then try again.")

    if not account.webhook_subscribed:
        return _home(warning=f"Logged in, but comment events could not be enabled: {account.webhook_error}")
    return _home()


@router.post("/logout", status_code=204)
def logout(request: Request):
    request.session.clear()
    return Response(status_code=204)


# ---------- Callbacks Meta requires for App Review ----------


def _user_from_signed_request(ctx: AppContext, signed_request: str) -> str:
    data = parse_signed_request(ctx.settings.ig_app_secret, signed_request)
    if not data or not data.get("user_id"):
        raise HTTPException(status_code=400, detail="Invalid signed_request")
    return str(data["user_id"])


@router.post("/instagram/deauthorize")
def deauthorize(signed_request: str = Form(...), ctx: AppContext = Depends(get_ctx)):
    """Meta calls this when a user removes the app from their Instagram settings."""
    delete_account_data(ctx, _user_from_signed_request(ctx, signed_request))
    return {"success": True}


@router.post("/instagram/data-deletion")
def data_deletion(signed_request: str = Form(...), ctx: AppContext = Depends(get_ctx)):
    """Meta calls this when a user asks for their data to be deleted."""
    user_id = _user_from_signed_request(ctx, signed_request)
    delete_account_data(ctx, user_id)
    code = secrets.token_hex(8)
    return {"url": f"{ctx.settings.base_url}/deletion?code={code}", "confirmation_code": code}
