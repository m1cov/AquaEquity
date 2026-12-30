"""
Realistic demo data (plan 006): 10 fictional Macedonian farmers on real
OpenStreetMap farmland parcels inside North Macedonia.
"""
import math
import re
from datetime import date
from pathlib import Path

import pytest

from app.db_models import Farm, FarmReading, FilterState, IrrigationEvent, User
from app.services.estimation.parameters import get_crop_params
from app.utils import seed_demo_data as sd
from tests.conftest import register

MK_BBOX = (40.85, 20.45, 42.37, 23.04)  # south, west, north, east
CORNERS = ("top_left", "top_right", "bottom_right", "bottom_left")
REGION_COORDS_TS = Path(__file__).resolve().parents[2] / "frontend" / "src" / "lib" / "regionCoords.ts"


def _quad(f):
    return [(f[f"{c}_x"], f[f"{c}_y"]) for c in CORNERS]  # (lat, lon)


def _xy(quad):
    lat0 = sum(p[0] for p in quad) / 4
    return [(lon * 111_320 * math.cos(math.radians(lat0)), lat * 111_320) for lat, lon in quad]


def _area_ha(quad):
    xy = _xy(quad)
    s = sum(xy[i][0] * xy[(i + 1) % 4][1] - xy[(i + 1) % 4][0] * xy[i][1] for i in range(4))
    return abs(s) / 2 / 10_000


def _separated(a, b):
    """Separating axis test for two convex quads (True = they don't overlap)."""
    lat0 = (sum(p[0] for p in a) + sum(p[0] for p in b)) / 8
    to_xy = lambda q: [(lon * math.cos(math.radians(lat0)), lat) for lat, lon in q]
    pa, pb = to_xy(a), to_xy(b)
    for poly in (pa, pb):
        for i in range(4):
            (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % 4]
            nx, ny = y2 - y1, x1 - x2
            proj_a = [nx * x + ny * y for x, y in pa]
            proj_b = [nx * x + ny * y for x, y in pb]
            if max(proj_a) <= min(proj_b) + 1e-12 or max(proj_b) <= min(proj_a) + 1e-12:
                return True
    return False


ALL_FIELDS = [(farmer["region"], f) for farmer in sd.load_fields() for f in farmer["fields"]]


# ---------- the fields ----------

def test_ten_farmers_with_two_to_four_fields_each():
    farmers = sd.load_fields()
    assert len(farmers) == len(sd.FARMERS) == 10
    assert all(2 <= len(f["fields"]) <= 4 for f in farmers)


@pytest.mark.parametrize("region,field", ALL_FIELDS, ids=lambda v: str(v.get("osm_way_id")) if isinstance(v, dict) else v)
def test_each_field_is_a_valid_shape_inside_north_macedonia(region, field):
    s, w, n, e = MK_BBOX
    quad = _quad(field)
    assert all(s <= lat <= n and w <= lon <= e for lat, lon in quad)
    assert field["osm_way_id"] > 0
    # Area from the corners matches size_ha
    assert _area_ha(quad) == pytest.approx(field["size_ha"], rel=0.02)
    # Centre is the middle of the corners
    assert field["latitude"] == pytest.approx(sum(p[0] for p in quad) / 4, abs=1e-5)
    assert field["longitude"] == pytest.approx(sum(p[1] for p in quad) / 4, abs=1e-5)
    # Convex, clockwise (TL → TR → BR → BL), no thin triangles
    xy = _xy(quad)
    crosses = []
    for i in range(4):
        (x1, y1), (x2, y2), (x3, y3) = xy[i], xy[(i + 1) % 4], xy[(i + 2) % 4]
        crosses.append((x2 - x1) * (y3 - y2) - (y2 - y1) * (x3 - x2))
    assert all(c < 0 for c in crosses)
    assert 0.4 <= field["size_ha"] <= 40


def test_no_two_fields_overlap():
    quads = [_quad(f) for _, f in ALL_FIELDS]
    for i in range(len(quads)):
        for j in range(i + 1, len(quads)):
            assert _separated(quads[i], quads[j]), (ALL_FIELDS[i][1]["osm_way_id"], ALL_FIELDS[j][1]["osm_way_id"])


def test_regions_are_known_to_the_model_and_the_map():
    map_regions = set(re.findall(r'^\s+"([^"]+)":\s*\{\s*lat', REGION_COORDS_TS.read_text(), re.M))
    for farmer in sd.load_fields():
        assert farmer["region"] in sd.REGION_FARMING
        assert farmer["region"] in map_regions


def test_crops_and_soils_are_supported_by_the_model():
    for crops, soil in sd.REGION_FARMING.values():
        for crop in crops:
            get_crop_params(crop, soil)  # raises if unsupported


# ---------- the people ----------

def test_accounts_use_the_example_domain_and_ascii_usernames():
    accounts = sd.farmer_accounts()
    assert len({a["email"] for a in accounts}) == 10
    for a in accounts:
        assert a["email"].endswith("@aquafield.example")
        assert re.fullmatch(r"[a-z]+\.[a-z]+", a["username"])
        assert a["phone_number"].startswith("+389 ")


# ---------- seeding ----------

def _seed(db, clock, **kw):
    return sd.seed_demo_data(db, today=clock["today"], **kw)


def test_seed_creates_farmers_fields_and_irrigation(client, db, weather, clock):
    summary = _seed(db, clock, with_history=False)
    assert summary["users_created"] == 10
    assert summary["farms_created"] == len(ALL_FIELDS)

    users = db.query(User).all()
    assert len(users) == 10
    for u in users:
        assert 2 <= len(u.farms) <= 4
        assert len({f.region for f in u.farms}) == 1        # one region per farmer
        for farm in u.farms:
            assert farm.owner_name == f"{u.first_name} {u.last_name}"
            assert float(farm.water_quota_liters) > 0
            get_crop_params(farm.crop_name, farm.soil_type)

    events = db.query(IrrigationEvent).all()
    assert events
    for e in events:
        assert e.date.year == 2026 and 4 <= e.date.month <= 9
        assert 4.0 <= e.amount_mm <= 36.0
        assert e.farm.user_id == e.created_by


def test_seeding_twice_adds_nothing(client, db, weather, clock):
    _seed(db, clock, with_history=False)
    counts = (db.query(User).count(), db.query(Farm).count(), db.query(IrrigationEvent).count())
    summary = _seed(db, clock, with_history=False)
    assert summary["users_created"] == summary["farms_created"] == 0
    assert (db.query(User).count(), db.query(Farm).count(), db.query(IrrigationEvent).count()) == counts


def test_seed_builds_history_with_the_real_pipeline(client, db, weather, clock):
    summary = _seed(db, clock)
    farm = db.query(Farm).first()
    states = db.query(FilterState).filter_by(farm_id=farm.id).order_by(FilterState.date).all()
    readings = db.query(FarmReading).filter_by(farm_id=farm.id).all()
    assert len(states) == sd.HISTORY_DAYS
    assert states[-1].date == clock["today"]
    assert len(readings) == sd.READING_DAYS
    assert summary["filter_days"] == sd.HISTORY_DAYS * len(ALL_FIELDS)
    # The farm list now shows these readings.
    listed = client.get(f"/farms/{farm.id}/readings").json()
    assert len(listed) == sd.READING_DAYS


def test_farmers_can_log_in_with_the_shared_password(client, db, weather, clock):
    _seed(db, clock, with_history=False)
    email = sd.farmer_accounts()[0]["email"]
    ok = client.post("/auth/login", json={"email": email, "password": "seed-test-password"})
    assert ok.status_code == 200
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {ok.json()['access_token']}"}).json()
    assert me["username"] == "goran.trajkovski"


def test_without_the_password_setting_nobody_can_log_in(client, db, weather, clock, monkeypatch):
    monkeypatch.delenv("SEED_USERS_PASSWORD")
    _seed(db, clock, with_history=False)
    email = sd.farmer_accounts()[0]["email"]
    assert client.post("/auth/login", json={"email": email, "password": ""}).status_code in (401, 422)
    assert client.post("/auth/login", json={"email": email, "password": "seed-test-password"}).status_code == 401


def test_reset_deletes_only_demo_data(client, db, weather, clock):
    register(client)  # a normal user
    _seed(db, clock)
    assert sd.reset_demo_data(db) == 10
    db.expire_all()
    assert [u.email for u in db.query(User).all()] == ["ana@example.com"]
    assert db.query(Farm).count() == 0
    assert db.query(FilterState).count() == db.query(FarmReading).count() == db.query(IrrigationEvent).count() == 0
