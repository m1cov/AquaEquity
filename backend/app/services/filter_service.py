"""
Daily Kalman filter state per farm (plan 004, step B).

Rules:
- One filter step per calendar day. Asking again on the same day does nothing.
- Missed days are filled in, one step each, using that day's weather.
- Only irrigation the farmer recorded is put into the model; the recommendation
  is saved for display but never assumed applied.
- x and P are saved in the `filter_states` table, so they survive restarts.
- On each new day the last REWIND_DAYS are calculated again, so satellite images
  that arrive late and irrigation recorded late are used on their real date.
- Satellite images come from one request for the whole range and are applied
  on the day they were taken.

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
from app.services.estimation import data_inputs
from app.services.estimation.estimator_service import estimator_service
from app.services.estimation.parameters import SoilCropParams, get_crop_params
from app.services.estimation.state_model import irrigation_control
from app.services.weather import weather_client

SPINUP_DAYS = 14
MAX_FILL_DAYS = 92
P_INIT_MM2 = 25.0
# ±30 mm: after a long gap the soil water could be almost anywhere in the root zone.
P_RESTART_MM2 = 900.0
# Sentinel-2 data can appear a day or more after the pass, and farmers often record
# irrigation a few days late. These days are calculated again on each new day.
REWIND_DAYS = 5


def today() -> date:
    """Today's date. A function so tests can control the clock."""
    return date.today()


def fetch_weather_range(geometry: dict, start: str, end: str) -> list[dict]:
    return weather_client.fetch_weather_range(geometry, start, end)


def fetch_satellite_range(geometry: dict, start: date, end: date, params: SoilCropParams) -> dict:
    return data_inputs.fetch_satellite_range(geometry, start, end, params)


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
    db: Session, farm: Farm, params: SoilCropParams, until: date, spinup_days: int = SPINUP_DAYS
) -> tuple[date, float, float] | None:
    """(last known day, x, P) to continue from, or None if already up to date."""
    last = latest_state(db, farm.id)
    if last is not None and last.date >= until:
        return None
    if last is None:
        return until - timedelta(days=spinup_days), _initial_soil_water_mm(db, farm, params), P_INIT_MM2
    if (until - last.date).days > MAX_FILL_DAYS:
        return until - timedelta(days=MAX_FILL_DAYS), float(last.x), P_RESTART_MM2
    # Recalculate the last REWIND_DAYS too (late images / late irrigation records).
    anchor = (
        db.query(FilterState)
        .filter(FilterState.farm_id == farm.id, FilterState.date <= last.date - timedelta(days=REWIND_DAYS))
        .order_by(FilterState.date.desc())
        .first()
    )
    if anchor is None:
        return last.date, float(last.x), float(last.P)
    return anchor.date, float(anchor.x), float(anchor.P)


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


def _last_ndvi(db: Session, farm_id: str, before: date, params: SoilCropParams) -> float:
    """NDVI from the newest saved satellite image before `before`, else the crop default."""
    row = (
        db.query(FilterState.ndvi)
        .filter(
            FilterState.farm_id == farm_id,
            FilterState.date < before,
            FilterState.satellite_available.is_(True),
            FilterState.ndvi.isnot(None),
        )
        .order_by(FilterState.date.desc())
        .first()
    )
    return float(row[0]) if row else float(params.default_ndvi)


def advance_farm(
    db: Session, farm: Farm, until: date | None = None, spinup_days: int = SPINUP_DAYS
) -> list[FilterState]:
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

    spinup_days = max(1, min(int(spinup_days), MAX_FILL_DAYS))
    start = _starting_point(db, farm, params, until, spinup_days)
    if start is None:
        return []
    last_known, x0, p0 = start

    first = last_known + timedelta(days=1)
    # Days being recalculated are replaced, so there is still one row per day.
    db.query(FilterState).filter(
        FilterState.farm_id == farm.id, FilterState.date >= first
    ).delete(synchronize_session=False)
    db.flush()

    geometry = farm_geometry(farm)
    weather_by_day = {
        w["date"]: w for w in fetch_weather_range(geometry, first.isoformat(), until.isoformat())
    }
    images = fetch_satellite_range(geometry, first, until, params)
    irrigation = _recorded_irrigation_mm(db, farm.id, first, until)
    # NDVI between images: keep the last one seen (crop cover changes slowly).
    ndvi = _last_ndvi(db, farm.id, first, params)

    ekf = estimator_service.create_filter(initial_soil_water_mm=x0)
    ekf.P = np.array([[p0]], dtype=float)

    new_rows: list[FilterState] = []
    day = first
    while day <= until:
        iso = day.isoformat()
        weather = weather_by_day.get(iso) or weather_client._fallback_weather()
        # Same timing as before (decided from yesterday's estimate); step F changes the rule.
        recommended = irrigation_control(float(ekf.x[0]), params)

        image = images.get(day)
        if image is not None:
            ndvi = image["ndvi_mean"]
            satellite = {
                "ndvi": ndvi,
                "z_meas": image["moisture_mean_mm"],
                "moisture_std_mm": image.get("moisture_std_mm"),
            }
        else:
            satellite = {"ndvi": ndvi}

        result = estimator_service.run_daily_step(
            ekf=ekf,
            params=params,
            weather=weather,
            satellite=satellite,
            auto_irrigate=False,
            explicit_irrigation_mm=irrigation.get(day, 0.0),
        )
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
            ndvi=float(ndvi),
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
