import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session as Db

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password, hash_token, new_token, verify_password
from app.models import RefreshToken, Session, User
from app.services.errors import ApiError


def now() -> datetime:
    return datetime.now(UTC)


def _aware(d: datetime) -> datetime:  # SQLite returns naive datetimes; Postgres returns aware
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def get_user_by_email(db: Db, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == email.lower()))


def _new_refresh(db: Db, session_id: uuid.UUID) -> str:
    tok = new_token()
    db.add(RefreshToken(session_id=session_id, token_hash=hash_token(tok), expires_at=now() + timedelta(days=get_settings().refresh_token_days)))
    return tok


def login(db: Db, email: str, password: str, ua: str, ip: str) -> tuple[str, str]:
    s = get_settings()
    u = get_user_by_email(db, email)
    bad = ApiError(401, "invalid_credentials", "Invalid email or password")
    if not u:
        verify_password(password, hash_password("x"))  # equalize timing
        raise bad
    if u.locked_until and _aware(u.locked_until) > now():
        raise ApiError(429, "account_locked", "Too many failed attempts. Try again later.")
    if not verify_password(password, u.password_hash):
        u.failed_logins += 1
        if u.failed_logins >= s.max_failed_logins:
            u.locked_until, u.failed_logins = now() + timedelta(minutes=s.lockout_minutes), 0
        db.commit()  # persist the counter even though we are about to raise
        raise bad
    if not u.is_active:
        raise bad
    u.failed_logins, u.locked_until = 0, None
    sess = Session(user_id=u.id, user_agent=ua[:300], ip=ip)
    db.add(sess)
    db.flush()
    return create_access_token(str(u.id), str(sess.id)), _new_refresh(db, sess.id)


def refresh(db: Db, tok: str) -> tuple[str, str]:
    rt = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_token(tok)))
    err = ApiError(401, "invalid_refresh", "Session expired")
    if not rt:
        raise err
    sess = db.get(Session, rt.session_id)
    if rt.used_at:  # reuse of a rotated token => assume theft, kill the whole session
        sess.revoked_at = sess.revoked_at or now()  # type: ignore[union-attr]
        db.commit()
        raise err
    if sess.revoked_at or _aware(rt.expires_at) < now():  # type: ignore[union-attr]
        raise err
    rt.used_at = sess.last_used_at = now()  # type: ignore[union-attr]
    return create_access_token(str(sess.user_id), str(sess.id)), _new_refresh(db, sess.id)  # type: ignore[union-attr]


def revoke_session(db: Db, session_id: uuid.UUID) -> None:
    db.execute(update(Session).where(Session.id == session_id, Session.revoked_at.is_(None)).values(revoked_at=now()))


def revoke_all_sessions(db: Db, user_id: uuid.UUID) -> None:
    db.execute(update(Session).where(Session.user_id == user_id, Session.revoked_at.is_(None)).values(revoked_at=now()))
