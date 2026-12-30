"""
One Kalman filter step per calendar day (plan 004, step B).

Problems this guards against:
- every page load (refresh) counted as a new day, so P grew with clicks;
- the filter assumed its own recommendation was applied;
- P lived only in memory and reset after a restart;
- missed days were skipped instead of filled in.

Weather is faked (no network) and "today" is controlled by the `clock` fixture
(both in conftest.py).
"""
from datetime import timedelta

import pytest

from app.db_models import FarmReading
from tests.conftest import FARM_BODY, auth_header, register


def _setup_farm(client):
    token = register(client).json()["access_token"]
    farm = client.post("/farms/", json=FARM_BODY, headers=auth_header(token)).json()
    return token, farm["id"]


def _readings(client, farm_id):
    return client.get(f"/farms/{farm_id}/readings").json()


def _states(db, farm_id):
    from app.db_models import FilterState
    db.expire_all()
    return db.query(FilterState).filter_by(farm_id=farm_id).order_by(FilterState.date).all()


# ---------- the problems (these failed on the old code) ----------

def test_refreshing_twice_on_the_same_day_is_one_step(client, weather, clock):
    """Before: each page load ran a new day, so soil water dropped and P grew per click."""
    _, farm_id = _setup_farm(client)
    client.post("/farms/refresh")
    first = _readings(client, farm_id)
    client.post("/farms/refresh")
    second = _readings(client, farm_id)

    assert len(second) == len(first) == 1
    assert second[0]["soil_moisture_pct"] == first[0]["soil_moisture_pct"]


def test_recommended_water_is_not_counted_as_applied(client, db, weather, clock):
    """Before: a dry field 'got' the recommended water in the model without anyone irrigating."""
    weather["et0"] = 0.0  # no water use, so soil water only changes by irrigation
    _, farm_id = _setup_farm(client)
    db.add(FarmReading(farm_id=farm_id, soil_moisture_pct=5.0))  # very dry start
    db.commit()

    client.post("/farms/refresh")
    latest = _readings(client, farm_id)[0]

    assert latest["recommended_water_liters"] > 0       # it still recommends water
    assert latest["soil_moisture_pct"] == pytest.approx(5.0, abs=0.5)  # but didn't count it


# ---------- the new behaviour ----------

def test_new_farm_starts_with_14_days_of_history(client, db, weather, clock):
    _, farm_id = _setup_farm(client)
    client.post("/farms/refresh")
    states = _states(db, farm_id)
    assert len(states) == 14
    assert states[-1].date == clock["today"]
    assert [s.date for s in states] == [clock["today"] - timedelta(days=13 - i) for i in range(14)]


def test_state_is_saved_and_continues_the_next_day(client, db, weather, clock):
    """P comes from the database, so it survives restarts and keeps growing per day, not per click."""
    _, farm_id = _setup_farm(client)
    client.post("/farms/refresh")
    day1 = _states(db, farm_id)[-1]
    day1_x, day1_P = day1.x, day1.P  # the row itself is recalculated on the next day

    clock["today"] += timedelta(days=1)
    client.post("/farms/refresh")
    client.post("/farms/refresh")  # second click the same day: no extra step
    states = _states(db, farm_id)

    assert len(states) == 15
    day2 = states[-1]
    assert day2.date == clock["today"]
    assert day2.P_pred > day1_P          # grew from the saved P (no satellite update)
    assert day2.x_pred < day1_x          # ET0 = 4 mm/day used water
    assert states[-2].x == pytest.approx(day1_x)  # recalculating day 1 gave the same result


def test_missed_days_are_filled_in_with_recorded_irrigation(client, db, weather, clock):
    token, farm_id = _setup_farm(client)
    client.post("/farms/refresh")
    start = clock["today"]

    # Farmer irrigates 2 days later, but nobody opens the app for 5 days.
    irrigation_day = start + timedelta(days=2)
    client.post(
        "/irrigate/",
        json={"farm_id": farm_id, "amount_liters": 200_000, "date": irrigation_day.isoformat()},
        headers=auth_header(token),
    )  # 200 000 L on 2 ha = 10 mm
    clock["today"] = start + timedelta(days=5)
    client.post("/farms/refresh")

    new = [s for s in _states(db, farm_id) if s.date > start]
    assert [s.date for s in new] == [start + timedelta(days=i) for i in range(1, 6)]
    by_day = {s.date: s.irrigation_mm for s in new}
    assert by_day[irrigation_day] == pytest.approx(10.0)
    assert sum(by_day.values()) == pytest.approx(10.0)  # only recorded water, only that day


def test_recorded_irrigation_raises_soil_water(client, db, weather, clock):
    weather["et0"] = 0.0
    token, farm_id = _setup_farm(client)
    client.post("/farms/refresh")
    before = _states(db, farm_id)[-1].x

    clock["today"] += timedelta(days=1)
    client.post(
        "/irrigate/",
        json={"farm_id": farm_id, "amount_liters": 100_000, "date": clock["today"].isoformat()},
        headers=auth_header(token),
    )  # 5 mm
    client.post("/farms/refresh")
    after = _states(db, farm_id)[-1].x
    assert after - before == pytest.approx(5.0, abs=0.01)


def test_long_gap_restarts_with_large_uncertainty(client, db, weather, clock):
    from app.services.filter_service import MAX_FILL_DAYS, P_RESTART_MM2

    _, farm_id = _setup_farm(client)
    client.post("/farms/refresh")
    start = clock["today"]
    clock["today"] = start + timedelta(days=MAX_FILL_DAYS + 30)
    client.post("/farms/refresh")

    new = [s for s in _states(db, farm_id) if s.date > start]
    assert len(new) == MAX_FILL_DAYS
    assert new[0].date == clock["today"] - timedelta(days=MAX_FILL_DAYS - 1)
    # Started from P_RESTART; one prediction step scales it by F² (a bit below 1,
    # because wetter soil loses water faster) and adds Q. Far above the normal ~25-100.
    assert new[0].P_pred >= 0.8 * P_RESTART_MM2
    old_last = [s for s in _states(db, farm_id) if s.date <= start][-1]
    assert new[0].P_pred > 5 * old_last.P


def test_one_row_per_farm_per_day_is_enforced(client, db, weather, clock):
    from sqlalchemy.exc import IntegrityError
    from app.db_models import FilterState

    _, farm_id = _setup_farm(client)
    client.post("/farms/refresh")
    existing = _states(db, farm_id)[-1]
    db.add(FilterState(farm_id=farm_id, date=existing.date, x=1.0, P=1.0, x_pred=1.0, P_pred=1.0))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_live_estimate_reads_saved_history(client, db, weather, clock):
    _, farm_id = _setup_farm(client)
    res = client.get(f"/estimates/farm/{farm_id}/live?days=5").json()
    states = _states(db, farm_id)

    assert len(states) == 14                       # brought up to date, not recomputed
    assert [h["date"] for h in res["history"]] == [s.date.isoformat() for s in states[-5:]]
    assert res["final"]["soil_water_estimate_mm"] == pytest.approx(states[-1].x, abs=0.01)
    assert res["final"]["uncertainty"] == pytest.approx(states[-1].P, abs=0.01)
    assert all(h["irrigation_mm"] == 0 for h in res["history"])  # nothing recorded

    client.get(f"/estimates/farm/{farm_id}/live?days=5")
    assert len(_states(db, farm_id)) == 14         # asking again adds nothing


def test_snapshot_endpoint_uses_saved_state(client, db, weather, clock):
    _, farm_id = _setup_farm(client)
    client.post("/farms/refresh")
    latest = _states(db, farm_id)[-1]
    snap = client.get(f"/estimates/{farm_id}").json()
    assert snap["soil_water_estimate_mm"] == pytest.approx(latest.x, abs=0.01)
    assert snap["uncertainty"] == pytest.approx(latest.P, abs=0.01)
    assert snap["date"] == latest.date.isoformat()
