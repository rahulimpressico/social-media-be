import uuid

from fastapi import APIRouter, Depends, Request, Response
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy import select
from sqlalchemy.orm import Session as Db

from app.api.deps import audit, client_ip, current_session, current_user
from app.core.config import get_settings
from app.core.security import hash_password, verify_password
from app.db.session import get_db
from app.models import Session, User
from app.schemas import AccessTokenOut, LoginIn, PasswordChangeIn, ProfileIn, SessionOut, UserOut
from app.services import auth as svc
from app.services.errors import ApiError

limiter = Limiter(key_func=get_remote_address, enabled=get_settings().rate_limit_enabled)
router = APIRouter(prefix="/auth", tags=["auth"])
COOKIE = "refresh_token"


def _set_cookie(resp: Response, tok: str) -> None:
    s = get_settings()
    resp.set_cookie(COOKIE, tok, max_age=s.refresh_token_days * 86400, httponly=True, samesite="strict",
                    secure=s.env != "development", path="/api/v1/auth")


@router.post("/login", response_model=AccessTokenOut)
@limiter.limit("10/minute")
def login(request: Request, response: Response, body: LoginIn, db: Db = Depends(get_db)):
    access, refresh = svc.login(db, body.email, body.password, request.headers.get("user-agent", ""), client_ip(request))
    _set_cookie(response, refresh)
    return {"access_token": access}


@router.post("/refresh", response_model=AccessTokenOut)
@limiter.limit("60/minute")
def refresh(request: Request, response: Response, db: Db = Depends(get_db)):
    tok = request.cookies.get(COOKIE)
    if not tok:
        raise ApiError(401, "invalid_refresh", "Not signed in")
    access, new = svc.refresh(db, tok)
    _set_cookie(response, new)
    return {"access_token": access}


@router.post("/logout", status_code=204)
def logout(response: Response, us=Depends(current_session), db: Db = Depends(get_db)):
    svc.revoke_session(db, us[1].id)
    response.delete_cookie(COOKIE, path="/api/v1/auth")


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(current_user)):
    return user


@router.patch("/me", response_model=UserOut)
def update_me(body: ProfileIn, user: User = Depends(current_user)):
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(user, k, v)
    return user


@router.post("/me/password", status_code=204)
def change_password(body: PasswordChangeIn, us=Depends(current_session), db: Db = Depends(get_db)):
    user, sess = us
    if not verify_password(body.current_password, user.password_hash):
        raise ApiError(400, "wrong_password", "Current password is incorrect")
    user.password_hash = hash_password(body.new_password)
    for s in db.scalars(select(Session).where(Session.user_id == user.id, Session.id != sess.id, Session.revoked_at.is_(None))):
        s.revoked_at = svc.now()  # sign out everywhere else
    audit(db, "user.password_changed", user)


@router.get("/me/sessions", response_model=list[SessionOut])
def sessions(us=Depends(current_session), db: Db = Depends(get_db)):
    rows = db.scalars(select(Session).where(Session.user_id == us[0].id, Session.revoked_at.is_(None)).order_by(Session.last_used_at.desc()))
    return [SessionOut.model_validate(s).model_copy(update={"current": s.id == us[1].id}) for s in rows]


@router.delete("/me/sessions/{session_id}", status_code=204)
def revoke(session_id: uuid.UUID, user: User = Depends(current_user), db: Db = Depends(get_db)):
    s = db.get(Session, session_id)
    if not s or s.user_id != user.id:
        raise ApiError(404, "not_found", "Session not found")
    svc.revoke_session(db, s.id)
