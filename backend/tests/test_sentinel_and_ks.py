"""
Plan 004, step D.

Problem 7: the Sentinel-2 request used resx/resy = 10 with latitude/longitude
coordinates, i.e. 10-degree pixels, so no usable data ever came back. It also
asked only for one day, and an image that arrived a day late was never used.

Problem 8: crop stress (Ks) started right below field capacity. FAO-56 keeps
Ks = 1 until the fraction p of available water is used.
"""
import math
from datetime import date, timedelta

import pytest

import app.services.estimation.data_inputs as di
from app.services.estimation.parameters import get_crop_params
from app.services.estimation.state_model import actual_evapotranspiration, water_stress_coefficient
from tests.conftest import FARM_BODY, auth_header, register

PARAMS = get_crop_params("tomato", "loam")   # fc 145, wp 65, p 0.45
TAW = PARAMS.theta_fc - PARAMS.theta_wp       # 80 mm
LAT = 41.99
GEOMETRY = {"type": "Polygon", "coordinates": [[
    [21.400, LAT], [21.404, LAT], [21.404, LAT + 0.003], [21.400, LAT + 0.003], [21.400, LAT],
]]}


# ---------- problem 7: the request ----------

def test_request_asks_for_10_metre_pixels():
    """Before: resx = resy = 10 in a degree-based CRS = 10° (~800 km) pixels."""
    agg = di._statistics_payload(GEOMETRY, "2026-06-01")["aggregation"]
    lat_mid = LAT + 0.0015
    metres_x = agg["resx"] * 111_320 * math.cos(math.radians(lat_mid))
    metres_y = agg["resy"] * 111_320
    assert metres_x == pytest.approx(10, abs=0.5)
    assert metres_y == pytest.approx(10, abs=0.5)


def test_request_uses_lon_lat_coordinate_order():
    """GeoJSON is [lon, lat]; CRS84 says so explicitly (EPSG:4326 can mean lat, lon)."""
    crs = di._statistics_payload(GEOMETRY, "2026-06-01")["input"]["bounds"]["properties"]["crs"]
    assert crs == "http://www.opengis.net/def/crs/OGC/1.3/CRS84"


def test_request_covers_a_date_range_per_day():
    agg = di._statistics_payload(GEOMETRY, "2026-06-01", "2026-06-10")["aggregation"]
    assert agg["timeRange"] == {"from": "2026-06-01T00:00:00Z", "to": "2026-06-11T00:00:00Z"}
    assert agg["aggregationInterval"] == {"of": "P1D"}


def _interval(day: str, ndvi: float, ndmi: float, samples=100, no_data=0) -> dict:
    stats = lambda mean: {"mean": mean, "stDev": 0.02, "sampleCount": samples, "noDataCount": no_data}
    return {
        "interval": {"from": f"{day}T00:00:00Z", "to": f"{day}T23:59:59Z"},
        "outputs": {"indices": {"bands": {"ndvi": {"stats": stats(ndvi)}, "ndmi": {"stats": stats(ndmi)}}}},
    }


def test_range_response_gives_clear_images_with_their_dates(monkeypatch):
    monkeypatch.setattr(di, "_get_access_token", lambda: "token")
    response = {"data": [
        _interval("2026-06-02", 0.60, 0.20),
        _interval("2026-06-05", 0.40, 0.00, no_data=80),   # 80% cloud/no data: skipped
        _interval("2026-06-07", 0.65, 0.30),
    ]}
    monkeypatch.setattr(di, "_post_statistics", lambda payload, token: response)

    readings = di.fetch_satellite_range(GEOMETRY, "2026-06-01", "2026-06-10", PARAMS)
    assert sorted(readings) == [date(2026, 6, 2), date(2026, 6, 7)]
    assert readings[date(2026, 6, 7)]["ndvi_mean"] == 0.65
    # NDMI 0.30 → wilting point + (0.30+0.2)/0.8 of the range
    assert readings[date(2026, 6, 7)]["moisture_mean_mm"] == pytest.approx(65 + 0.625 * 80)


def test_failed_request_gives_no_images(monkeypatch):
    from urllib.error import URLError
    monkeypatch.setattr(di, "_get_access_token", lambda: "token")

    def boom(payload, token):
        raise URLError("down")

    monkeypatch.setattr(di, "_post_statistics", boom)
    assert di.fetch_satellite_range(GEOMETRY, "2026-06-01", "2026-06-10", PARAMS) == {}


# ---------- problem 7: images used on their own date ----------

@pytest.fixture
def satellite(monkeypatch):
    """Fake Copernicus: images on the dates in `images` ({date: moisture_mm})."""
    images: dict = {}

    def fake_range(_geometry, start, end, _params):
        s, e = date.fromisoformat(str(start)[:10]), date.fromisoformat(str(end)[:10])
        return {
            d: {"ndvi_mean": 0.7, "ndvi_std": 0.02, "moisture_mean_mm": mm, "moisture_std_mm": 2.0,
                "valid_pixel_count": 100}
            for d, mm in images.items() if s <= d <= e
        }

    import app.services.filter_service as fs
    monkeypatch.setattr(fs, "fetch_satellite_range", fake_range, raising=False)
    return images


def _farm(client):
    token = register(client).json()["access_token"]
    return token, client.post("/farms/", json=FARM_BODY, headers=auth_header(token)).json()["id"]


def _states(db, farm_id):
    from app.db_models import FilterState
    db.expire_all()
    return {s.date: s for s in db.query(FilterState).filter_by(farm_id=farm_id).all()}


def test_image_is_used_on_its_own_date(client, db, weather, clock, satellite):
    image_day = clock["today"] - timedelta(days=3)
    satellite[image_day] = 90.0
    _, farm_id = _farm(client)
    client.post("/farms/refresh")

    states = _states(db, farm_id)
    assert states[image_day].updated is True
    assert states[image_day].measurement_mm == 90.0
    assert [d for d, s in states.items() if s.updated] == [image_day]


def test_image_that_arrives_late_is_still_used(client, db, weather, clock, satellite):
    """Sentinel-2 data appears with a delay; yesterday's image shows up today."""
    _, farm_id = _farm(client)
    client.post("/farms/refresh")
    day1 = clock["today"]
    assert _states(db, farm_id)[day1].updated is False   # no image yet

    satellite[day1] = 90.0                                # now available
    clock["today"] += timedelta(days=1)
    client.post("/farms/refresh")

    states = _states(db, farm_id)
    assert states[day1].updated is True
    assert len(states) == 15                              # still one row per day


def test_irrigation_recorded_late_is_still_used(client, db, weather, clock, satellite):
    """A farmer records yesterday's irrigation today."""
    token, farm_id = _farm(client)
    client.post("/farms/refresh")
    day1 = clock["today"]

    clock["today"] += timedelta(days=1)
    client.post(
        "/irrigate/",
        json={"farm_id": farm_id, "amount_liters": 100_000, "date": day1.isoformat()},
        headers=auth_header(token),
    )  # 5 mm on 2 ha
    client.post("/farms/refresh")
    assert _states(db, farm_id)[day1].irrigation_mm == pytest.approx(5.0)


# ---------- problem 8: FAO-56 stress ----------

def test_no_stress_just_below_field_capacity():
    """Before: Ks = (θ - wp) / (fc - wp), so 0.99 at 1 mm below field capacity."""
    assert water_stress_coefficient(PARAMS.theta_fc - 1, PARAMS) == 1.0


def test_no_stress_until_p_of_available_water_is_used():
    p = PARAMS.depletion_fraction_p
    assert water_stress_coefficient(PARAMS.theta_fc - p * TAW, PARAMS) == pytest.approx(1.0)
    assert water_stress_coefficient(PARAMS.theta_fc - p * TAW - 1, PARAMS) < 1.0


def test_stress_falls_linearly_to_zero_at_wilting_point():
    p = PARAMS.depletion_fraction_p
    trigger = PARAMS.theta_fc - p * TAW
    midway = (trigger + PARAMS.theta_wp) / 2
    assert water_stress_coefficient(midway, PARAMS) == pytest.approx(0.5)
    assert water_stress_coefficient(PARAMS.theta_wp, PARAMS) == 0.0
    assert water_stress_coefficient(PARAMS.theta_wp - 5, PARAMS) == 0.0


def test_crop_uses_full_water_while_unstressed():
    theta = PARAMS.theta_fc - 0.3 * TAW   # 30% used, p = 45%
    et0, ndvi = 5.0, 0.72
    from app.services.estimation.state_model import kc_from_ndvi
    assert actual_evapotranspiration(et0, ndvi, theta, PARAMS) == pytest.approx(et0 * kc_from_ndvi(ndvi, PARAMS))


def test_statistics_endpoint_asks_for_10_metre_pixels(client, monkeypatch):
    """Same bug in /sentinel/statistics: resx/resy = 10 with CRS84 = 10° pixels."""
    import app.routes.sentinel as sentinel_route
    sent = {}

    class FakeResponse:
        status_code = 200
        def json(self):
            return {"data": []}

    def fake_post(url, json=None, headers=None, timeout=None):
        sent["body"] = json
        return FakeResponse()

    monkeypatch.setattr(sentinel_route.requests, "post", fake_post)
    res = client.post("/sentinel/statistics", json={
        "access_token": "t",
        "bbox": {"minLon": 21.40, "minLat": 41.99, "maxLon": 21.41, "maxLat": 42.00},
        "date_from": "2026-06-01", "date_to": "2026-06-10",
    })
    assert res.status_code == 200
    agg = sent["body"]["aggregation"]
    assert agg["resx"] * 111_320 * math.cos(math.radians(41.995)) == pytest.approx(10, abs=0.5)
    assert agg["resy"] * 111_320 == pytest.approx(10, abs=0.5)


def test_rejected_login_gives_no_images_instead_of_crashing(monkeypatch):
    """Copernicus refused the login (HTTP 401): continue without satellite data."""
    from io import BytesIO
    from urllib.error import HTTPError

    def refuse():
        raise HTTPError("https://identity.example/token", 401, "Unauthorized", {}, BytesIO(b"{}"))

    monkeypatch.setattr(di, "_get_access_token", refuse)
    assert di.fetch_satellite_range(GEOMETRY, "2026-06-01", "2026-06-10", PARAMS) == {}


def test_refresh_still_works_when_copernicus_login_fails(client, db, weather, clock, monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError

    def refuse():
        raise HTTPError("https://identity.example/token", 401, "Unauthorized", {}, BytesIO(b"{}"))

    monkeypatch.setattr(di, "_get_access_token", refuse)
    _, farm_id = _farm(client)
    res = client.post("/farms/refresh")
    assert res.status_code == 200
    assert len(_states(db, farm_id)) == 14
