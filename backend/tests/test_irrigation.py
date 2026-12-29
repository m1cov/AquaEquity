"""
Recording real irrigation (plan 004, step A).

The Kalman filter must learn from water that was really applied, not from
what it recommended. These tests check that farmers can record irrigation,
that it's saved per farm, and that usage/quota use the recorded amounts.
"""
from datetime import date, timedelta

from app.db_models import FarmReading
from tests.conftest import FARM_BODY, auth_header, register


def _farm(client, token, size_ha=1.0, quota=50_000):
    body = {**FARM_BODY, "size_ha": size_ha, "water_quota_liters": quota}
    return client.post("/farms/", json=body, headers=auth_header(token)).json()["id"]


def _record(client, token, farm_id, liters, day=None, note=None):
    body = {"farm_id": farm_id, "amount_liters": liters}
    if day is not None:
        body["date"] = day.isoformat()
    if note is not None:
        body["note"] = note
    return client.post("/irrigate/", json=body, headers=auth_header(token))


def test_recorded_irrigation_is_saved_and_listed(client):
    token = register(client).json()["access_token"]
    farm_id = _farm(client, token)

    res = _record(client, token, farm_id, 20_000, note="drip line A")
    assert res.status_code == 201
    event = res.json()
    assert event["farm_id"] == farm_id
    assert event["amount_liters"] == 20_000
    assert event["date"] == date.today().isoformat()
    assert event["note"] == "drip line A"

    listed = client.get(f"/irrigate/?farm_id={farm_id}", headers=auth_header(token)).json()
    assert [e["id"] for e in listed] == [event["id"]]


def test_liters_are_converted_to_mm_from_farm_area(client):
    token = register(client).json()["access_token"]
    farm_id = _farm(client, token, size_ha=2.0)  # 20 000 m²
    event = _record(client, token, farm_id, 100_000).json()
    assert event["amount_mm"] == 5.0  # 100 000 L / 20 000 m² = 5 mm


def test_usage_counts_recorded_irrigation_not_recommendations(client, db):
    """Before: 'used today' was the sum of the filter's recommendations."""
    token = register(client).json()["access_token"]
    farm_id = _farm(client, token)
    db.add(FarmReading(farm_id=farm_id, recommended_water_liters=40_000))
    db.commit()

    _record(client, token, farm_id, 1_500)
    _record(client, token, farm_id, 500, day=date.today() - timedelta(days=1))  # not today

    usage = {u["farm_id"]: u for u in client.get("/irrigate/usage").json()}
    assert usage[farm_id]["used_today_liters"] == 1_500


def test_over_quota_is_still_saved_but_flagged(client):
    """Recording what really happened must never be refused."""
    token = register(client).json()["access_token"]
    farm_id = _farm(client, token, quota=1_000)
    res = _record(client, token, farm_id, 5_000)
    assert res.status_code == 201
    assert res.json()["over_quota"] is True


def test_recording_requires_login_and_own_farm(client):
    ana = register(client).json()["access_token"]
    bob = register(client, email="bob@example.com", username="bob").json()["access_token"]
    farm_id = _farm(client, ana)

    no_login = client.post("/irrigate/", json={"farm_id": farm_id, "amount_liters": 100})
    assert no_login.status_code == 401
    assert _record(client, bob, farm_id, 100).status_code == 404
    assert client.get(f"/irrigate/?farm_id={farm_id}", headers=auth_header(bob)).json() == []


def test_invalid_amounts_and_dates_are_rejected(client):
    token = register(client).json()["access_token"]
    farm_id = _farm(client, token)
    assert _record(client, token, farm_id, 0).status_code == 422
    assert _record(client, token, farm_id, -5).status_code == 422
    # 1 day ahead is allowed (timezones); 2 days ahead is the future.
    assert _record(client, token, farm_id, 100, day=date.today() + timedelta(days=1)).status_code == 201
    assert _record(client, token, farm_id, 100, day=date.today() + timedelta(days=2)).status_code == 422


def test_list_only_shows_own_farms_and_recent_days(client):
    ana = register(client).json()["access_token"]
    bob = register(client, email="bob@example.com", username="bob").json()["access_token"]
    ana_farm = _farm(client, ana)
    bob_farm = _farm(client, bob)
    _record(client, ana, ana_farm, 100)
    _record(client, ana, ana_farm, 200, day=date.today() - timedelta(days=40))
    _record(client, bob, bob_farm, 300)

    recent = client.get("/irrigate/?days=30", headers=auth_header(ana)).json()
    assert [e["amount_liters"] for e in recent] == [100]
    everything = client.get("/irrigate/?days=60", headers=auth_header(ana)).json()
    assert sorted(e["amount_liters"] for e in everything) == [100, 200]


def test_delete_own_record_only(client):
    ana = register(client).json()["access_token"]
    bob = register(client, email="bob@example.com", username="bob").json()["access_token"]
    farm_id = _farm(client, ana)
    event_id = _record(client, ana, farm_id, 100).json()["id"]

    assert client.delete(f"/irrigate/events/{event_id}", headers=auth_header(bob)).status_code == 404
    assert client.delete(f"/irrigate/events/{event_id}", headers=auth_header(ana)).status_code == 204
    assert client.get(f"/irrigate/?farm_id={farm_id}", headers=auth_header(ana)).json() == []
