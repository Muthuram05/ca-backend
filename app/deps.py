from collections.abc import Iterator

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Account, User
from .services import AppContext


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx


def get_db(ctx: AppContext = Depends(get_ctx)) -> Iterator[Session]:
    with ctx.sessions() as db:
        yield db


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    user_id = request.session.get("user_id")
    user = db.get(User, user_id) if user_id else None
    if user is None:
        request.session.clear()
        raise HTTPException(status_code=401, detail="Not logged in")
    return user


def user_account(db: Session, user: User) -> Account | None:
    return db.scalar(select(Account).where(Account.user_id == user.id).order_by(Account.connected_at))


def current_account(db: Session = Depends(get_db), user: User = Depends(current_user)) -> Account:
    """The Instagram account the signed-in person manages. 409 until they connect one."""
    account = user_account(db, user)
    if account is None:
        raise HTTPException(status_code=409, detail="Connect your Instagram account first")
    return account
