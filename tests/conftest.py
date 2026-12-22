import os

os.environ.update(JWT_SECRET="test-secret-test-secret-test-secret", RATE_LIMIT_ENABLED="false", DATABASE_URL="sqlite://", ENCRYPTION_KEY="kpjj_PJCnukaUBbKVinBCgk_f_Kh2qxOIRnVDMpX_-o=", MEDIA_DIR="/tmp/smm-test-media", MAX_FAILED_LOGINS="3", PURGE_OLD_CALENDARS="false", ANTHROPIC_API_KEY="", GEMINI_API_KEY="", GROQ_API_KEY="", OPENROUTER_API_KEY="")

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.security import hash_password
from app.db.session import Base, get_db
from app.main import app
from app.models import User, WorkspaceMember


@pytest.fixture
def client():
    url = os.environ.get("TEST_DATABASE_URL", "sqlite://")  # point at Postgres to run the suite against the real dialect
    engine = create_engine(url, poolclass=StaticPool, **({"connect_args": {"check_same_thread": False}} if url.startswith("sqlite") else {}))
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    Session = sessionmaker(engine, expire_on_commit=False)

    def override():
        with Session() as db:
            try:
                yield db
                db.commit()
            except Exception:
                db.rollback()
                raise

    app.dependency_overrides[get_db] = override
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
    engine.dispose()


PW = "correct-horse-battery"


def make_user(email: str, name: str, password: str = PW) -> None:
    """Accounts are created by an admin (no self-registration), so tests insert them directly."""
    db = next(app.dependency_overrides[get_db]())
    db.add(User(email=email, full_name=name, password_hash=hash_password(password), email_verified=True))
    db.commit()
    db.close()


def signup(client, email="a@x.com", name="Ann") -> dict:
    """Creates the user and logs in; returns auth headers."""
    make_user(email, name)
    r = client.post("/api/v1/auth/login", json={"email": email, "password": PW})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def setup_ws(client, email="a@x.com"):
    h = signup(client, email)
    ws = client.post("/api/v1/workspaces", headers=h, json={"name": "Acme"}).json()
    return h, ws["id"]


def invite_member(client, h, wid, email, role):
    """Creates a second user and adds them to the workspace with the given role; returns their auth headers."""
    c = TestClient(app)
    h2 = signup(c, email, email.split("@")[0])
    db = next(app.dependency_overrides[get_db]())
    uid = db.query(User).filter(User.email == email).one().id
    db.add(WorkspaceMember(workspace_id=uuid.UUID(str(wid)), user_id=uid, role=role))
    db.commit()
    db.close()
    return h2
