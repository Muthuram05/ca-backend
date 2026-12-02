"""The free plan, and the one place its numbers live.

  1 Instagram account · 50 active automations (paused ones don't count)
  1,500 delivered replies a month, reset on the 1st (India time)
  a notice at 80%, and replies keep flowing for a further 500, so a reel that takes off
  is never cut off mid-evening
  +500 a month to both shops for each invited shop once it sends its first real reply,
  up to +2,000, for as long as the invited shop stays connected
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Account, Activity, PlanInterest, Rule, User, utcnow

REPLIES_PER_MONTH = 1500
GRACE_REPLIES = 500  # delivered past the limit before anything stops
NOTICE_AT = 0.8
ACTIVE_AUTOMATIONS = 50
REFERRAL_BONUS = 500
REFERRAL_BONUS_MAX = 2000

# India has no daylight saving, so a fixed offset is exact and needs no tz database.
IST = timezone(timedelta(hours=5, minutes=30))


def month_window(now: datetime | None = None) -> tuple[datetime, datetime]:
    """Start of this month and of the next, as UTC instants, counted in India time."""
    local = (now or utcnow()).astimezone(IST)
    start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    nxt = (start + timedelta(days=32)).replace(day=1)
    return start.astimezone(timezone.utc), nxt.astimezone(timezone.utc)


def replies_this_month(db: Session, ig_user_id: str, now: datetime | None = None) -> int:
    start, _ = month_window(now)
    return int(
        db.scalar(
            select(func.count())
            .select_from(Activity)
            .where(Activity.ig_user_id == ig_user_id, Activity.status == "sent", Activity.created_at >= start)
        )
        or 0
    )


def _connected(db: Session, user_id: str) -> bool:
    return db.scalar(select(func.count()).select_from(Account).where(Account.user_id == user_id)) > 0


def referral_bonus(db: Session, user: User | None) -> tuple[int, int]:
    """(bonus replies a month, invited shops that count)."""
    if user is None:
        return 0, 0
    invited = db.scalar(
        select(func.count())
        .select_from(User)
        .where(
            User.referred_by == user.id,
            User.referral_qualified_at.is_not(None),
            select(Account.ig_user_id).where(Account.user_id == User.id).exists(),
        )
    ) or 0
    joined = 1 if user.referred_by and user.referral_qualified_at and _connected(db, user.referred_by) else 0
    return min(REFERRAL_BONUS_MAX, REFERRAL_BONUS * (invited + joined)), int(invited)


@dataclass
class Allowance:
    used: int
    limit: int
    hard_limit: int

    @property
    def stopped(self) -> bool:
        return self.used >= self.hard_limit


def allowance(db: Session, account: Account, now: datetime | None = None) -> Allowance:
    user = db.get(User, account.user_id) if account.user_id else None
    bonus, _ = referral_bonus(db, user)
    limit = REPLIES_PER_MONTH + bonus
    return Allowance(replies_this_month(db, account.ig_user_id, now), limit, limit + GRACE_REPLIES)


def active_automations(db: Session, ig_user_id: str) -> int:
    return int(
        db.scalar(select(func.count()).select_from(Rule).where(Rule.ig_user_id == ig_user_id, Rule.enabled)) or 0
    )


def usage(db: Session, account: Account, base_url: str, now: datetime | None = None) -> dict:
    """Everything the dashboard's plan meter, notices and invite card need."""
    user = db.get(User, account.user_id) if account.user_id else None
    bonus, invited = referral_bonus(db, user)
    limit = REPLIES_PER_MONTH + bonus
    used = replies_this_month(db, account.ig_user_id, now)
    _, resets = month_window(now)
    state = "ok"
    if used >= limit + GRACE_REPLIES:
        state = "stopped"
    elif used >= limit:
        state = "grace"
    elif used >= limit * NOTICE_AT:
        state = "notice"
    return {
        "replies_used": used,
        "replies_limit": limit,
        "replies_hard_limit": limit + GRACE_REPLIES,
        "replies_base": REPLIES_PER_MONTH,
        "state": state,
        "resets_at": resets,
        "active_automations": active_automations(db, account.ig_user_id),
        "automations_limit": ACTIVE_AUTOMATIONS,
        "referral": {
            "code": user.referral_code if user else None,
            "link": f"{base_url}/?ref={user.referral_code}" if user else None,
            "bonus": bonus,
            "bonus_max": REFERRAL_BONUS_MAX,
            "per_invite": REFERRAL_BONUS,
            "invited": invited,
        },
        "asked_for_more": bool(user and db.get(PlanInterest, user.id)),
    }


def mark_referral_qualified(db: Session, account: Account) -> None:
    """Called after a real reply is delivered: the invite this shop came from now counts."""
    if not account.user_id:
        return
    user = db.get(User, account.user_id)
    if user is not None and user.referred_by and user.referral_qualified_at is None:
        user.referral_qualified_at = utcnow()
