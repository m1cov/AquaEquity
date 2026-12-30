"""
Test setup: every test gets a fresh SQLite database in a temp folder.

Environment variables are set *before* the app is imported, because
app.db and app.security read them at import time.
"""
import os
import tempfile
from datetime import date, timedelta

import pytest

_tmp_dir = tempfile.mkdtemp(prefix="aquafield-tests-")
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp_dir}/test.db"
os.environ["JWT_SECRET"] = "test-secret-not-used-anywhere-else-0123456789"
os.environ["SEED_USERS_PASSWORD"] = "seed-test-password"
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


# ---------- shared fixtures: fake weather and a controllable clock ----------

@pytest.fixture
def weather(monkeypatch):
    """Fake Open-Meteo: same rain/ET0 every day. Change cfg in a test to vary it."""
    cfg = {"rain": 0.0, "et0": 4.0}

    def one_day(day: str) -> dict:
        return {
            "date": day[:10], "rain_mm": cfg["rain"], "et0_mm": cfg["et0"],
            "rain_std_mm": 0.2, "et0_std_mm": 0.5, "Q_weather": 0.29,
            "weather_source": "test",
        }

    def fake_one(_geometry, day):
        return one_day(day)

    def fake_range(_geometry, start, end):
        s, e = date.fromisoformat(start[:10]), date.fromisoformat(end[:10])
        return [one_day((s + timedelta(days=i)).isoformat()) for i in range((e - s).days + 1)]

    import app.services.weather.weather_client as wc
    monkeypatch.setattr(wc, "fetch_weather", fake_one)
    monkeypatch.setattr(wc, "fetch_weather_range", fake_range)
    # Modules that imported the functions by name
    for module in ("app.services.refresh_service", "app.services.filter_service", "app.routes.estimates"):
        try:
            mod = __import__(module, fromlist=["_"])
        except ImportError:
            continue
        monkeypatch.setattr(mod, "fetch_weather", fake_one, raising=False)
        monkeypatch.setattr(mod, "fetch_weather_range", fake_range, raising=False)
    return cfg


@pytest.fixture
def clock(monkeypatch):
    """Controls what the filter thinks "today" is."""
    state = {"today": date(2026, 6, 1)}
    try:
        import app.services.filter_service as fs
        monkeypatch.setattr(fs, "today", lambda: state["today"])
    except ImportError:
        pass
    return state
