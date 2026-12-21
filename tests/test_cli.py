import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.cli as cli
from app.core.config import Settings
from app.core.security import verify_password
from app.db.session import Base
from app.models import User


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    S = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(cli, "_init", lambda: S)
    for k in ("ADMIN_EMAIL", "ADMIN_PASSWORD", "ADMIN_NAME", "ADMIN_FORCE_RESET"):
        monkeypatch.delenv(k, raising=False)
    with S() as s:
        yield s


def admins(db):
    db.expire_all()
    return db.scalars(select(User).where(User.is_super_admin.is_(True))).all()


def test_creates_super_admin_from_env_and_is_idempotent(db, monkeypatch, capsys):
    monkeypatch.setenv("ADMIN_EMAIL", "Boss@Example.com")
    monkeypatch.setenv("ADMIN_PASSWORD", "first-password-123")
    monkeypatch.setenv("ADMIN_NAME", "The Boss")
    cli.ensure(None)
    (a,) = admins(db)
    assert a.email == "boss@example.com" and a.full_name == "The Boss" and a.email_verified and verify_password("first-password-123", a.password_hash)
    monkeypatch.setenv("ADMIN_PASSWORD", "changed-password-456")  # editing the env later must NOT silently change the admin
    cli.ensure(None)
    (a,) = admins(db)
    assert verify_password("first-password-123", a.password_hash) and "already exists" in capsys.readouterr().out


def test_force_reset_is_explicit_opt_in(db, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAIL", "boss@example.com")
    monkeypatch.setenv("ADMIN_PASSWORD", "first-password-123")
    cli.ensure(None)
    monkeypatch.setenv("ADMIN_PASSWORD", "changed-password-456")
    monkeypatch.setenv("ADMIN_FORCE_RESET", "true")
    cli.ensure(None)
    (a,) = admins(db)
    assert verify_password("changed-password-456", a.password_hash)


def test_skips_when_not_configured_and_rejects_weak_input(db, monkeypatch):
    cli.ensure(None)
    assert admins(db) == []
    monkeypatch.setenv("ADMIN_EMAIL", "boss@example.com")
    monkeypatch.setenv("ADMIN_PASSWORD", "short")
    with pytest.raises(SystemExit):
        cli.ensure(None)
    monkeypatch.setenv("ADMIN_EMAIL", "not-an-email")
    monkeypatch.setenv("ADMIN_PASSWORD", "long-enough-password")
    with pytest.raises(SystemExit):
        cli.ensure(None)
    assert admins(db) == []


@pytest.mark.parametrize("given,expected", [
    ("postgres://u:p@h:5432/d", "postgresql+psycopg://u:p@h:5432/d"),
    ("postgresql://u:p@h/d", "postgresql+psycopg://u:p@h/d"),
    ("postgresql+psycopg://u:p@h/d", "postgresql+psycopg://u:p@h/d"),
    ("sqlite://", "sqlite://"),
])
def test_database_url_is_normalised_for_hosted_postgres(given, expected):
    assert Settings(database_url=given, jwt_secret="x" * 32, encryption_key="k").database_url == expected
