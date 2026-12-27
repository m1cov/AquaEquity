"""
Password hashing, login tokens and the "current user" dependency.

- Passwords are hashed with bcrypt (salted, slow on purpose).
- Login tokens are JWTs signed with HS256 using JWT_SECRET from the environment.
- `get_current_user` is a FastAPI dependency: add it to any route that needs login.
"""
from __future__ import annotations

import logging
import os
import secrets
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from dotenv import load_dotenv
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.db import get_db
from app.db_models import User

load_dotenv()

logger = logging.getLogger(__name__)

JWT_ALGORITHM = "HS256"
TOKEN_LIFETIME = timedelta(days=7)
# bcrypt only looks at the first 72 bytes of a password; longer ones are rejected.
MAX_PASSWORD_BYTES = 72

_secret = os.getenv("JWT_SECRET")
if not _secret:
    logger.warning(
        "JWT_SECRET is not set. Using a random secret: all users will be "
        "logged out when the server restarts. Set JWT_SECRET in backend/.env."
    )
    _secret = secrets.token_urlsafe(48)
JWT_SECRET: str = _secret

# A stored hash that can never match, used for accounts nobody may log in to.
UNUSABLE_PASSWORD = "!"


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str | None) -> bool:
    if not password_hash or password_hash == UNUSABLE_PASSWORD:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        # Malformed hash or over-long password
        return False


def create_access_token(user_id: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": user_id, "iat": now, "exp": now + TOKEN_LIFETIME}
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def _decode_user_id(token: str) -> str | None:
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.PyJWTError:
        return None
    sub = payload.get("sub")
    return sub if isinstance(sub, str) else None


_bearer = HTTPBearer(auto_error=False)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> User:
    """Return the logged-in user, or raise 401."""
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not logged in or session expired.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise unauthorized
    user_id = _decode_user_id(credentials.credentials)
    if user_id is None:
        raise unauthorized
    user = db.get(User, user_id)
    if user is None:
        raise unauthorized
    return user
