import hashlib
import secrets
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from app.core.config import get_settings

_ph = PasswordHasher()


def hash_password(pw: str) -> str:
    return _ph.hash(pw)


def verify_password(pw: str, hashed: str) -> bool:
    try:
        return _ph.verify(hashed, pw)
    except VerifyMismatchError:
        return False


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(tok: str) -> str:
    """Opaque tokens (refresh, email, invite) are stored hashed; high entropy so plain sha256 is fine."""
    return hashlib.sha256(tok.encode()).hexdigest()


def create_access_token(user_id: str, session_id: str) -> str:
    s = get_settings()
    exp = datetime.now(UTC) + timedelta(minutes=s.access_token_minutes)
    return jwt.encode({"sub": user_id, "sid": session_id, "exp": exp}, s.jwt_secret, algorithm="HS256")


def decode_access_token(tok: str) -> dict:
    return jwt.decode(tok, get_settings().jwt_secret, algorithms=["HS256"])
