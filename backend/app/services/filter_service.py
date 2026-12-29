"""
Daily Kalman filter state per farm (plan 004, step B).

Rules:
- One filter step per calendar day. Asking again on the same day does nothing.
- Missed days are filled in, one step each, using that day's weather.
- Only irrigation the farmer recorded is put into the model; the recommendation
  is saved for display but never assumed applied.
- x and P are saved in the `filter_states` table, so they survive restarts.

Start of a farm's history:
- new farm: SPINUP_DAYS of history, starting from the last saved reading (or
  halfway between wilting point and field capacity) with P = P_INIT_MM2;
- gap longer than MAX_FILL_DAYS (Open-Meteo's history limit): continue from
  the last x, but with P = P_RESTART_MM2 because we don't know what happened.
"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, timedelta

import numpy as np
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.db_models import Farm, FarmReading, FilterState, IrrigationEvent
from app.services.estimation.estimator_service import estimator_service
from app.services.estimation.parameters import SoilCropParams, get_crop_params
from app.services.estimation.state_model import irrigation_control
from app.services.weather import weather_client

SPINUP_DAYS = 14
MAX_FILL_DAYS = 92
P_INIT_MM2 = 25.0
# ±30 mm: after a long gap the soil water could be almost anywhere in the root zone.
P_RESTART_MM2 = 900.0
# While filling a long gap, only ask Copernicus about the newest days, so one page
# load doesn't make dozens of satellite requests. (Step D fetches ranges properly.)
SATELLITE_LOOKBACK_DAYS = 7


def today() -> date:
    """Today's date. A function so tests can control the clock."""
    return date.today()


def fetch_weather_range(geometry: dict, start: str, end: str) -> list[dict]:
    return weather_client.fetch_weather_range(geometry, start, end)


def farm_params(farm: Farm) -> SoilCropParams:
    """Crop/soil parameters for a farm. Raises ValueError for unsupported crops."""
    soil_key = (farm.soil_type or "loam").strip().lower().replace(" ", "_")
    return get_crop_params(farm.crop_name or "tomato", soil_key)


def farm_geometry(farm: Farm) -> dict:
    """GeoJSON polygon from the farm's corners, or a square from centre + area."""
    corners = [
        farm.top_left_x, farm.top_left_y, farm.top_right_x, farm.top_right_y,
        farm.bottom_right_x, farm.bottom_right_y, farm.bottom_left_x, farm.bottom_left_y,
    ]
    if all(v is not None for v in corners):
        # Corners: X = latitude, Y = longitude; GeoJSON uses [lon, lat]
        coords = [
            [float(farm.top_left_y), float(farm.top_left_x)],
            [float(farm.top_right_y), float(farm.top_right_x)],
            [float(farm.bottom_right_y), float(farm.bottom_right_x)],
            [float(farm.bottom_left_y), float(farm.bottom_left_x)],
        ]
    else:
        lat, lon = float(farm.latitude), float(farm.longitude)
        half_side_m = math.sqrt(float(farm.size_ha) * 10_000) / 2
        d_lat = half_side_m / 111_320
        d_lon = half_side_m / (111_320 * max(0.1, math.cos(math.radians(lat))))
        coords = [
            [lon - d_lon, lat + d_lat],
            [lon + d_lon, lat + d_lat],
            [lon + d_lon, lat - d_lat],
            [lon - d_lon, lat - d_lat],
        ]
    coords.append(coords[0])
    return {"type": "Polygon", "coordinates": [coords]}


def latest_state(db: Session, farm_id: str) -> FilterState | None:
    return (
        db.query(FilterState)
        .filter(FilterState.farm_id == farm_id)
        .order_by(FilterState.date.desc())
        .first()
    )


def _initial_soil_water_mm(db: Session, farm: Farm, params: SoilCropParams) -> float:
    """Start from the last saved reading (older databases have them), else mid-range."""
    latest = (
        db.query(FarmReading)
        .filter(FarmReading.farm_id == farm.id, FarmReading.soil_moisture_pct.isnot(None))
        .order_by(FarmReading.fetched_at.desc())
        .first()
    )
    wp, fc, top = float(params.theta_wp), float(params.theta_fc), float(params.theta_max)
    if latest is None:
        return wp + 0.5 * (fc - wp)
    return wp + float(latest.soil_moisture_pct) / 100.0 * (top - wp)


def _starting_point(
    db: Session, farm: Farm, params: SoilCropParams, until: date
) -> tuple[date, float, float] | None:
    """(last known day, x, P) to continue from, or None if already up to date."""
    last = latest_state(db, farm.id)
    if last is not None and last.date >= until:
        return None
    if last is None:
        return until - timedelta(days=SPINUP_DAYS), _initial_soil_water_mm(db, farm, params), P_INIT_MM2
    if (until - last.date).days > MAX_FILL_DAYS:
        return until - timedelta(days=MAX_FILL_DAYS), float(last.x), P_RESTART_MM2
    return last.date, float(last.x), float(last.P)


def _recorded_irrigation_mm(db: Session, farm_id: str, first: date, last: date) -> dict[date, float]:
    rows = (
        db.query(IrrigationEvent.date, func.sum(IrrigationEvent.amount_mm))
        .filter(
            IrrigationEvent.farm_id == farm_id,
            IrrigationEvent.date >= first,
            IrrigationEvent.date <= last,
        )
        .group_by(IrrigationEvent.date)
        .all()
    )
    totals: dict[date, float] = defaultdict(float)
    for day, mm in rows:
        totals[day] += float(mm or 0.0)
    return totals


def advance_farm(db: Session, farm: Farm, until: date | None = None) -> list[FilterState]:
    """
    Bring a farm's filter up to `until` (default today), one step per missing day.
    Returns the new rows (added and flushed, not committed). Empty if up to date
    or the crop isn't supported. The caller commits.
    """
    until = until or today()
    try:
        params = farm_params(farm)
    except ValueError:
        return []

    start = _starting_point(db, farm, params, until)
    if start is None:
        return []
    last_known, x0, p0 = start

    first = last_known + timedelta(days=1)
    geometry = farm_geometry(farm)
    weather_by_day = {
        w["date"]: w for w in fetch_weather_range(geometry, first.isoformat(), until.isoformat())
    }
    irrigation = _recorded_irrigation_mm(db, farm.id, first, until)

    ekf = estimator_service.create_filter(initial_soil_water_mm=x0)
    ekf.P = np.array([[p0]], dtype=float)

    new_rows: list[FilterState] = []
    day = first
    while day <= until:
        iso = day.isoformat()
        weather = weather_by_day.get(iso) or weather_client._fallback_weather()
        # Same timing as before (decided from yesterday's estimate); step F changes the rule.
        recommended = irrigation_control(float(ekf.x[0]), params)
        use_satellite = (until - day).days < SATELLITE_LOOKBACK_DAYS

        result = estimator_service.run_daily_step(
            ekf=ekf,
            params=params,
            weather=weather,
            field_geometry=geometry if use_satellite else None,
            date=iso,
            auto_irrigate=False,
            explicit_irrigation_mm=irrigation.get(day, 0.0),
        )
        ndvi = result.get("ndvi_mean")
        new_rows.append(FilterState(
            farm_id=farm.id,
            date=day,
            x_pred=result["x_pred"],
            P_pred=result["P_pred"],
            x=result["x_upd"],
            P=result["P_upd"],
            rain_mm=result["rain_mm"],
            et0_mm=result["et0_mm"],
            et0_std_mm=result.get("et0_std_mm"),
            irrigation_mm=result["irrigation_mm"],
            ndvi=float(params.default_ndvi if ndvi is None else ndvi),
            weather_source=result.get("weather_source") or weather.get("weather_source"),
            satellite_available=bool(result["satellite_available"]),
            updated=bool(result["updated"]),
            measurement_mm=result.get("measurement_mm"),
            moisture_std_mm=result.get("moisture_std_mm"),
            R=result.get("R_satellite") if result["updated"] else None,
            kalman_gain=result.get("kalman_gain"),
            innovation=result.get("innovation"),
            recommended_irrigation_mm=float(recommended),
        ))
        day += timedelta(days=1)

    db.add_all(new_rows)
    db.flush()  # raises IntegrityError if another request saved the same day first
    return new_rows
