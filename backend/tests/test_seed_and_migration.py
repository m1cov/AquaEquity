from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from app.db import Base, engine, init_db
from app.db_models import Farm, User
from app.main import app
from app.utils.seed import DEMO_EMAIL, DEMO_USERNAME, SEED_FARMS


def test_demo_user_owns_seed_farms(client, db):
    demo = db.query(User).filter(User.username == DEMO_USERNAME).one()
    farms = db.query(Farm).all()
    assert len(farms) == len(SEED_FARMS)
    assert all(f.user_id == demo.id for f in farms)


def test_demo_user_can_log_in_with_env_password(client):
    res = client.post("/auth/login", json={"email": DEMO_EMAIL, "password": "demo-test-password"})
    assert res.status_code == 200


def test_demo_user_locked_without_env_password(client, monkeypatch):
    monkeypatch.delenv("DEMO_USER_PASSWORD")
    with TestClient(app):  # restart: re-runs seeding without the password
        pass
    res = client.post("/auth/login", json={"email": DEMO_EMAIL, "password": "demo-test-password"})
    assert res.status_code == 401


def test_old_database_gets_user_id_column(db):
    """A farms table from before this change (no user_id) is migrated on startup."""
    db.close()
    Base.metadata.drop_all(bind=engine)
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE farms ("
            " id VARCHAR(36) PRIMARY KEY, name VARCHAR(120) NOT NULL,"
            " region VARCHAR(120) NOT NULL, owner_name VARCHAR(120) NOT NULL,"
            " size_ha NUMERIC(10,2) NOT NULL, latitude FLOAT NOT NULL,"
            " longitude FLOAT NOT NULL, water_quota_liters NUMERIC(14,2) NOT NULL,"
            " crop_name VARCHAR(40) NOT NULL, soil_type VARCHAR(40) NOT NULL,"
            " created_at DATETIME NOT NULL)"
        ))
        conn.execute(text(
            "INSERT INTO farms VALUES ('old-1', 'Old Farm', 'Polog', 'javauser', 3,"
            " 41.9, 21.0, 1000, 'wheat', 'loam', '2026-01-01 00:00:00')"
        ))

    init_db()

    insp = inspect(engine)
    assert "user_id" in {c["name"] for c in insp.get_columns("farms")}
    assert "ix_farms_user_id" in {ix["name"] for ix in insp.get_indexes("farms")}
    assert "users" in insp.get_table_names()

    # Full startup: the old farm is handed to the demo user, and nothing is re-seeded.
    with TestClient(app) as c:
        farms = c.get("/farms/").json()
    assert [f["name"] for f in farms] == ["Old Farm"]
    assert farms[0]["user_id"] is not None

    init_db()  # running it again must be harmless
