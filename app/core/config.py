import os
from functools import lru_cache
from urllib.parse import urlparse

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    env: str = "development"
    database_url: str = "postgresql+psycopg://smm:smm@localhost:5432/smm"

    @field_validator("database_url")
    @classmethod
    def _driver(cls, v: str) -> str:
        """Hosts (Render, Heroku...) hand out postgres:// or postgresql:// URLs; SQLAlchemy needs the psycopg driver named."""
        for prefix in ("postgres://", "postgresql://"):
            if v.startswith(prefix):
                return "postgresql+psycopg://" + v[len(prefix):]
        return v

    @model_validator(mode="after")
    def _db_must_be_set_on_render(self):
        """On Render a localhost database can never work: it means DATABASE_URL was never set. Say so instead of a 100-line connection traceback."""
        if os.environ.get("RENDER") and urlparse(self.database_url).hostname in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("DATABASE_URL is not set on this Render service. Add it under Environment (use the Postgres database's Internal Database URL).")
        return self

    jwt_secret: str  # required: no default so a missing secret fails loudly
    encryption_key: str  # Fernet key; encrypts OAuth tokens at rest
    media_dir: str = "./media"
    media_backend: str = "db"  # db = file bytes in the database (survives redeploys); disk = MEDIA_DIR (needs a persistent volume)
    access_token_minutes: int = 15
    refresh_token_days: int = 30
    cors_origins: list[str] = ["http://localhost:5173"]
    frontend_url: str = "http://localhost:5173"
    rate_limit_enabled: bool = True
    max_failed_logins: int = 5
    lockout_minutes: int = 15
    anthropic_api_key: str = ""
    ai_model: str = "claude-sonnet-5-5"
    # Optional server-wide keys for the free providers (a workspace can also bring its own in Settings)
    gemini_api_key: str = ""
    groq_api_key: str = ""
    openrouter_api_key: str = ""
    youtube_api_key: str = ""
    purge_old_calendars: bool = True  # delete a calendar once its last date is in an earlier month
    news_country: str = "IN"  # region for "live trends" headlines (Google News)
    news_lang: str = "en"



@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
