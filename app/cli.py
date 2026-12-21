"""Operator commands. The Super Admin password is only ever typed at a prompt (or passed via env), never stored in code.

    python -m app.cli create-super-admin
    python -m app.cli reset-super-admin-password
    python -m app.cli ensure-admin        # non-interactive; used at deploy time (reads ADMIN_EMAIL / ADMIN_PASSWORD / ADMIN_NAME)
"""
import argparse
import getpass
import os
import sys
from datetime import UTC, datetime

from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy import select, update

from app.core.security import hash_password
from app.db.session import _init
from app.models import Session, User
from app.schemas import Name, Password


def _ask_password() -> str:
    pw = os.environ.get("ADMIN_PASSWORD") or getpass.getpass("Choose a password (min 10 chars): ")
    if not os.environ.get("ADMIN_PASSWORD") and getpass.getpass("Repeat password: ") != pw:
        sys.exit("Passwords do not match.")
    try:
        return TypeAdapter(Password).validate_python(pw)
    except ValidationError:
        sys.exit("Password must be 10 to 128 characters.")


def create(args) -> None:
    with _init()() as db:
        if db.scalar(select(User).where(User.is_super_admin.is_(True))):
            sys.exit("A Super Admin already exists. Use reset-super-admin-password to change its password.")
        email = args.email or input("Email: ")
        try:
            email = str(TypeAdapter(EmailStr).validate_python(email)).lower()
            name = TypeAdapter(Name).validate_python(args.name)
        except ValidationError as e:
            sys.exit(str(e))
        if db.scalar(select(User).where(User.email == email)):
            sys.exit("That email is already registered as a normal user.")
        db.add(User(email=email, full_name=name, password_hash=hash_password(_ask_password()), email_verified=True, is_active=True, is_super_admin=True))
        db.commit()
        print(f"Super Admin '{name}' <{email}> created.")


def ensure(args) -> None:
    """Idempotent deploy-time bootstrap for hosts with no shell (e.g. Render free tier).

    Creates the Super Admin from env vars only if none exists. It never changes an existing admin, so editing the env
    later does nothing, unless ADMIN_FORCE_RESET=true is set for one deploy to reset the admin's password."""
    email, pw = os.environ.get("ADMIN_EMAIL", "").strip(), os.environ.get("ADMIN_PASSWORD", "")
    if not email or not pw:
        print("ensure-admin: ADMIN_EMAIL / ADMIN_PASSWORD not set, skipping.")
        return
    try:
        email = str(TypeAdapter(EmailStr).validate_python(email)).lower()
        name = TypeAdapter(Name).validate_python(os.environ.get("ADMIN_NAME", "Admin"))
        TypeAdapter(Password).validate_python(pw)
    except ValidationError:
        sys.exit("ensure-admin: ADMIN_EMAIL must be a valid email and ADMIN_PASSWORD 10 to 128 characters.")
    with _init()() as db:
        admin = db.scalar(select(User).where(User.is_super_admin.is_(True)))
        if admin:
            if os.environ.get("ADMIN_FORCE_RESET", "").lower() in ("1", "true", "yes"):
                admin.password_hash, admin.failed_logins, admin.locked_until = hash_password(pw), 0, None
                db.execute(update(Session).where(Session.user_id == admin.id, Session.revoked_at.is_(None)).values(revoked_at=datetime.now(UTC)))
                db.commit()
                print("ensure-admin: Super Admin password reset. Remove ADMIN_FORCE_RESET now.")
            else:
                print("ensure-admin: a Super Admin already exists, nothing to do.")
            return
        if db.scalar(select(User).where(User.email == email)):
            sys.exit("ensure-admin: that email is already a normal user. Use a different ADMIN_EMAIL.")
        db.add(User(email=email, full_name=name, password_hash=hash_password(pw), email_verified=True, is_active=True, is_super_admin=True))
        db.commit()
        print(f"ensure-admin: Super Admin <{email}> created.")


def reset(args) -> None:
    with _init()() as db:
        u = db.scalar(select(User).where(User.is_super_admin.is_(True)))
        if not u:
            sys.exit("No Super Admin exists. Run create-super-admin first.")
        u.password_hash, u.failed_logins, u.locked_until = hash_password(_ask_password()), 0, None
        db.execute(update(Session).where(Session.user_id == u.id, Session.revoked_at.is_(None)).values(revoked_at=datetime.now(UTC)))  # sign out everywhere
        db.commit()
        print("Password updated; all sessions signed out.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(prog="app.cli")
    sub = ap.add_subparsers(required=True)
    c = sub.add_parser("create-super-admin")
    c.add_argument("--name", default="Rahul Katoch")
    c.add_argument("--email")
    c.set_defaults(fn=create)
    sub.add_parser("reset-super-admin-password").set_defaults(fn=reset)
    sub.add_parser("ensure-admin").set_defaults(fn=ensure)
    a = ap.parse_args()
    a.fn(a)
