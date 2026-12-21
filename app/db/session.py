from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


_engine = None
_Session: sessionmaker[Session] | None = None


def _init():
    global _engine, _Session
    if _engine is None:
        _engine = create_engine(get_settings().database_url, pool_pre_ping=True)
        _Session = sessionmaker(_engine, expire_on_commit=False)
    return _Session


def get_db() -> Iterator[Session]:
    """One transaction per request: commit on success, rollback on error."""
    with _init()() as db:
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
