from datetime import datetime, timedelta, timezone

import jwt

from app.db_models import User
from app.security import JWT_ALGORITHM, JWT_SECRET
from tests.conftest import auth_header, register


def test_register_returns_token_and_user(client):
    res = register(client)
    assert res.status_code == 201
    data = res.json()
    assert data["access_token"]
    assert data["token_type"] == "bearer"
    assert data["user"]["email"] == "ana@example.com"
    assert data["user"]["username"] == "ana"
    assert "password" not in data["user"] and "password_hash" not in data["user"]


def test_password_is_stored_hashed(client, db):
    register(client)
    user = db.query(User).filter(User.email == "ana@example.com").one()
    assert user.password_hash != "secret123"
    assert user.password_hash.startswith("$2")  # bcrypt


def test_email_is_normalized(client):
    res = register(client, email="  Ana@Example.COM ")
    assert res.json()["user"]["email"] == "ana@example.com"
    assert client.post("/auth/login", json={"email": "ANA@example.com", "password": "secret123"}).status_code == 200


def test_duplicate_email_is_rejected(client):
    register(client)
    res = register(client, username="other")
    assert res.status_code == 409
    assert "email" in res.json()["detail"]


def test_duplicate_username_is_rejected_case_insensitive(client):
    register(client)
    res = register(client, email="other@example.com", username="ANA")
    assert res.status_code == 409
    assert "username" in res.json()["detail"]


def test_register_validates_input(client):
    assert register(client, email="not-an-email").status_code == 422
    assert register(client, password="123").status_code == 422
    assert register(client, password="x" * 73).status_code == 422
    assert register(client, first_name="   ").status_code == 422


def test_login_success(client):
    register(client)
    res = client.post("/auth/login", json={"email": "ana@example.com", "password": "secret123"})
    assert res.status_code == 200
    assert res.json()["user"]["username"] == "ana"


def test_login_wrong_password_and_unknown_email_look_the_same(client):
    register(client)
    wrong = client.post("/auth/login", json={"email": "ana@example.com", "password": "nope"})
    unknown = client.post("/auth/login", json={"email": "ghost@example.com", "password": "nope"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def test_me_with_token(client):
    token = register(client).json()["access_token"]
    res = client.get("/auth/me", headers=auth_header(token))
    assert res.status_code == 200
    assert res.json()["email"] == "ana@example.com"


def test_me_without_token(client):
    assert client.get("/auth/me").status_code == 401


def test_me_with_bad_tokens(client):
    user_id = register(client).json()["user"]["id"]
    assert client.get("/auth/me", headers=auth_header("garbage")).status_code == 401

    forged = jwt.encode({"sub": user_id}, "a-different-secret-that-is-long-enough-0123", algorithm=JWT_ALGORITHM)
    assert client.get("/auth/me", headers=auth_header(forged)).status_code == 401

    past = datetime.now(timezone.utc) - timedelta(days=1)
    expired = jwt.encode({"sub": user_id, "exp": past}, JWT_SECRET, algorithm=JWT_ALGORITHM)
    assert client.get("/auth/me", headers=auth_header(expired)).status_code == 401

    ghost = jwt.encode(
        {"sub": "no-such-user", "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
        JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )
    assert client.get("/auth/me", headers=auth_header(ghost)).status_code == 401
