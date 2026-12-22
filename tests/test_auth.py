from tests.conftest import PW, make_user, signup

A = "/api/v1/auth"


def test_login_and_logout(client):
    h = signup(client)
    assert client.get(f"{A}/me", headers=h).json()["email"] == "a@x.com"
    assert client.post(f"{A}/logout", headers=h).status_code == 204
    assert client.get(f"{A}/me", headers=h).status_code == 401  # access token dies with the session


def test_self_service_email_flows_are_gone(client):
    """No email sending: users are created by the admin, passwords are reset by the admin."""
    for path in ("register", "verify-email", "forgot-password", "reset-password"):
        assert client.post(f"{A}/{path}", json={"email": "x@x.com", "password": PW, "full_name": "X", "token": "t"}).status_code in (404, 405), path


def test_wrong_password_and_unknown_user_look_identical(client):
    make_user("a@x.com", "A")
    bad = client.post(f"{A}/login", json={"email": "a@x.com", "password": "wrong-wrong-wrong"})
    none = client.post(f"{A}/login", json={"email": "nobody@x.com", "password": "wrong-wrong-wrong"})
    assert bad.status_code == none.status_code == 401 and bad.json() == none.json()


def test_refresh_rotation_and_reuse_detection(client):
    signup(client)
    old = client.cookies.get("refresh_token")
    assert client.post(f"{A}/refresh").status_code == 200
    assert client.cookies.get("refresh_token") != old
    new_h = {"Authorization": f"Bearer {client.post(f'{A}/refresh').json()['access_token']}"}
    client.cookies.clear()  # attacker replays a rotated token, sent explicitly so jar behaviour can't mask the result
    assert client.post(f"{A}/refresh", headers={"Cookie": f"refresh_token={old}"}).status_code == 401
    assert client.get(f"{A}/me", headers=new_h).status_code == 401  # whole session revoked


def test_lockout_after_failed_attempts(client):
    signup(client)
    for _ in range(3):
        assert client.post(f"{A}/login", json={"email": "a@x.com", "password": "wrong-wrong-wrong"}).status_code == 401
    r = client.post(f"{A}/login", json={"email": "a@x.com", "password": PW})
    assert r.status_code == 429 and r.json()["error"]["code"] == "account_locked"


def test_change_password_and_sessions(client):
    h = signup(client)
    assert client.post(f"{A}/me/password", headers=h, json={"current_password": "nope", "new_password": "brand-new-password"}).status_code == 400
    assert client.post(f"{A}/me/password", headers=h, json={"current_password": PW, "new_password": "brand-new-password"}).status_code == 204
    s = client.get(f"{A}/me/sessions", headers=h).json()
    assert len(s) == 1 and s[0]["current"]


def test_render_without_database_url_fails_with_a_clear_message(monkeypatch):
    import pytest
    from pydantic import ValidationError
    from app.core.config import Settings

    base = dict(jwt_secret="x" * 32, encryption_key="y")
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.delenv("DATABASE_URL", raising=False)  # the test suite itself sets one
    with pytest.raises(ValidationError, match="DATABASE_URL is not set"):
        Settings(_env_file=None, **base)
    ok = Settings(_env_file=None, database_url="postgres://u:p@dpg-abc.render.com/db", **base)
    assert ok.database_url == "postgresql+psycopg://u:p@dpg-abc.render.com/db"  # Render's URL scheme is accepted
    monkeypatch.delenv("RENDER")
    assert "localhost" in Settings(_env_file=None, **base).database_url  # local dev keeps its default
