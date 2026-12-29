"""
Refresh service.

Replaces what used to be Supabase's `refresh-farm-data` edge function.
For each farm it:
  1. Brings the farm's Kalman filter up to today, one step per missing day
     (see filter_service). Refreshing again on the same day does nothing.
  2. If a new day was added, converts today's soil-water estimate into the %
     units the frontend uses and saves a new FarmReading.
  3. Creates alerts where appropriate (at most once per farm per day).
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db_models import Alert, Farm, FarmReading, FilterState
from app.schemas import RefreshResponse
from app.services.alert_service import evaluate_and_create_alerts
from app.services.filter_service import advance_farm, farm_params
from app.services.estimation.state_model import stress_level


def _stress_to_frontend(level: str) -> str:
    """
    EKF returns one of: low, moderate, high, critical.
    Frontend uses: healthy, moderate, stressed.
    """
    mapping = {
        "low": "healthy",
        "moderate": "moderate",
        "high": "stressed",
        "critical": "stressed",
    }
    return mapping.get(level, "moderate")


def _soil_water_mm_to_pct(soil_water_mm: float, params) -> float:
    """
    Convert EKF soil-water [mm in root zone] to a % display value the frontend
    expects. We map the wilting-point/field-capacity range to 0-100%.
    """
    span = float(params.theta_max) - float(params.theta_wp)
    if span <= 0:
        return 0.0
    pct = (soil_water_mm - float(params.theta_wp)) / span * 100.0
    return max(0.0, min(100.0, pct))


def _recommended_window(liters: float) -> tuple[str, str]:
    """Mirror the frontend's recommendedWindow() logic for consistency."""
    flow_l_per_h = 8000.0
    hours = max(0.5, min(4.0, liters / flow_l_per_h)) if liters > 0 else 0.0
    start_h = 4.0
    end_h = start_h + hours

    def fmt(h: float) -> str:
        hh = int(h)
        mm = int(round((h - hh) * 60))
        return f"{hh:02d}:{mm:02d}"

    return fmt(start_h), fmt(end_h)


def _liters_for_recommendation(rec_irrigation_mm: float, farm: Farm) -> float:
    """1 mm over 1 m² == 1 L. Multiply by farm area."""
    area_m2 = float(farm.size_ha) * 10000
    return rec_irrigation_mm * area_m2


def _reading_from_state(farm: Farm, state: FilterState, params) -> FarmReading:
    soil_pct = _soil_water_mm_to_pct(float(state.x), params)
    rec_liters = _liters_for_recommendation(float(state.recommended_irrigation_mm), farm)
    win_start, win_end = _recommended_window(rec_liters)
    return FarmReading(
        farm_id=farm.id,
        ndvi=round(float(state.ndvi if state.ndvi is not None else params.default_ndvi), 3),
        soil_moisture_pct=round(soil_pct, 2),
        recommended_water_liters=round(rec_liters, 2),
        recommended_window_start=win_start,
        recommended_window_end=win_end,
        stress_level=_stress_to_frontend(stress_level(float(state.x), params)),
    )


def refresh_one_farm(db: Session, farm: Farm) -> tuple[Optional[FarmReading], list[Alert]]:
    """
    Bring one farm up to date. Returns (reading, new_alerts); reading is None
    when today was already done or the crop isn't supported. Caller commits.
    """
    new_states = advance_farm(db, farm)
    if not new_states:
        return None, []

    params = farm_params(farm)
    reading = _reading_from_state(farm, new_states[-1], params)
    db.add(reading)
    db.flush()
    return reading, evaluate_and_create_alerts(db, farm, reading)


def refresh_all_farms(db: Session) -> RefreshResponse:
    farms = db.query(Farm).all()
    new_readings = 0
    new_alerts = 0
    for farm in farms:
        try:
            reading, alerts = refresh_one_farm(db, farm)
            db.commit()  # per farm, so one problem doesn't undo the others
        except IntegrityError:
            # Another request (e.g. a second browser tab) saved today first.
            db.rollback()
            continue
        if reading is not None:
            new_readings += 1
        new_alerts += len(alerts)

    return RefreshResponse(
        refreshed_farms=len(farms),
        new_readings=new_readings,
        new_alerts=new_alerts,
    )
