"""
Test setup: every test gets a fresh SQLite database in a temp folder.

Environment variables are set *before* the app is imported, because
app.db and app.security read them at import time.
"""
import os
import tempfile

import pytest

_tmp_dir = tempfile.mkdtemp(prefix="aquafield-tests-")
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp_dir}/test.db"
os.environ["JWT_SECRET"] = "test-secret-not-used-anywhere-else-0123456789"
os.environ["DEMO_USER_PASSWORD"] = "demo-test-password"
# Never call Copernicus from tests, even if backend/.env has real credentials.
# (load_dotenv doesn't override variables that are already set, even if empty.)
for _key in ("SENTINEL_CLIENT_ID", "SENTINEL_CLIENT_SECRET", "COPERNICUS_CLIENT_ID", "COPERNICUS_CLIENT_SECRET"):
    os.environ[_key] = ""

from fastapi.testclient import TestClient  # noqa: E402

from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture
def client():
    Base.metadata.drop_all(bind=engine)
    # Entering the client runs the startup hook: create tables + seed.
    with TestClient(app) as c:
        yield c


@pytest.fixture
def db():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def register(client, **overrides):
    body = {
        "first_name": "Ana",
        "last_name": "Petrova",
        "email": "ana@example.com",
        "username": "ana",
        "password": "secret123",
        "phone_number": "+38970000000",
    }
    body.update(overrides)
    return client.post("/auth/register", json=body)


def auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


FARM_BODY = {
    "name": "Test Plot",
    "region": "Skopje",
    "size_ha": 2.0,
    "latitude": 41.99,
    "longitude": 21.43,
    "water_quota_liters": 50000,
    "crop_name": "tomato",
    "soil_type": "loam",
}
