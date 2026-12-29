"""
Extended Kalman Filter (EKF) routes.

These power the Estimator page on the frontend.
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.db_models import Farm, FilterState
from app.services.estimation.crop_parameters import DEFAULT_CROPS, list_crop_parameters
from app.services.estimation.estimator_service import estimator_service
from app.services.estimation.parameters import DEFAULT_SOIL_TYPES, get_crop_params
from app.services.estimation.state_model import relative_available_water, stress_level
from app.services.estimation.water_savings import estimate_water_savings
from app.services.estimation.satellite_settings import satellite_info
from app.services.filter_service import advance_farm, farm_params, latest_state
from app.services.weather.weather_client import fetch_weather

router = APIRouter()


class EstimateRunRequest(BaseModel):
    crop_name: str = "tomato"
    soil_type: str = "loam"
    initial_soil_water_mm: float = 110.0
    date: Optional[str] = None
    field_geometry: Optional[dict[str, Any]] = None
    rain_mm: Optional[float] = None
    et0_mm: Optional[float] = None
    inputs: Optional[dict[str, Any]] = None


class WaterSavingsRequest(BaseModel):
    crop_name: str = "tomato"
    field_area_m2: float
    smart_irrigation_mm_month: float
    baseline_mode: str = "typical"


@router.get("/demo")
def get_ekf_demo(
    days: int = Query(default=10, ge=1, le=60),
    soil_type: str = Query(default="loam"),
):
    """EKF demo for the supported crops — runs a deterministic scenario."""
    try:
        return estimator_service.run_all_crop_demo(days=days, soil_type=soil_type)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/demo/{crop_name}")
def get_ekf_demo_for_crop(
    crop_name: str,
    days: int = Query(default=10, ge=1, le=60),
    soil_type: str = Query(default="loam"),
):
    try:
        return estimator_service.run_demo_for_crop(crop_name, soil_type=soil_type, days=days)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/soil-types/list")
def get_soil_types():
    return {"soil_types": DEFAULT_SOIL_TYPES}


@router.get("/crops/list")
def get_supported_crops():
    return {
        "default_crop_keys": DEFAULT_CROPS,
        "crops": list_crop_parameters(),
    }


def _own_or_public_farm(db: Session, farm_id: str) -> Farm:
    farm = db.query(Farm).filter(Farm.id == farm_id).first()
    if not farm:
        raise HTTPException(status_code=404, detail="Farm not found")
    return farm


def _bring_up_to_date(db: Session, farm: Farm) -> None:
    """Fill the farm's filter up to today (no-op if done). Ignores a parallel save."""
    try:
        advance_farm(db, farm)
        db.commit()
    except IntegrityError:
        db.rollback()


def _history_row(index: int, state: FilterState, params) -> dict:
    theta = float(state.x)
    return {
        "day": index + 1,
        "date": state.date.isoformat(),
        "crop": params.crop_name,
        "display_name": params.display_name,
        "soil_type": params.soil_type,
        "rain_mm": round(state.rain_mm, 2),
        "ndvi": round(float(state.ndvi if state.ndvi is not None else params.default_ndvi), 2),
        "et0_mm": round(state.et0_mm, 2),
        "et0_std_mm": None if state.et0_std_mm is None else round(state.et0_std_mm, 2),
        # Recorded irrigation only (what really happened)
        "irrigation_mm": round(state.irrigation_mm, 2),
        "recommended_irrigation_mm": round(state.recommended_irrigation_mm, 2),
        "x_pred_mm": round(state.x_pred, 2),
        "P_pred": round(state.P_pred, 2),
        "measurement_mm": None if state.measurement_mm is None else round(state.measurement_mm, 2),
        "moisture_std_mm": None if state.moisture_std_mm is None else round(state.moisture_std_mm, 2),
        "satellite_available": state.satellite_available,
        "updated": state.updated,
        "soil_water_estimate_mm": round(theta, 2),
        "uncertainty": round(state.P, 2),
        "relative_available_water": round(relative_available_water(theta, params), 3),
        "stress_level": stress_level(theta, params),
        "kalman_gain": None if state.kalman_gain is None else round(state.kalman_gain, 3),
        "innovation": None if state.innovation is None else round(state.innovation, 2),
        "weather_source": state.weather_source or "open-meteo",
    }


@router.get("/farm/{farm_id}/live")
def get_farm_live_estimate(
    farm_id: str,
    days: int = Query(default=10, ge=1, le=60),
    db: Session = Depends(get_db),
):
    """
    The farm's saved daily filter history (last N days), brought up to today
    first. Real Open-Meteo weather, recorded irrigation, and Sentinel-2 data
    when Copernicus credentials are set. Same shape as the demo endpoint.
    """
    farm = _own_or_public_farm(db, farm_id)
    try:
        params = farm_params(farm)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    _bring_up_to_date(db, farm)
    states = (
        db.query(FilterState)
        .filter(FilterState.farm_id == farm.id)
        .order_by(FilterState.date.desc())
        .limit(days)
        .all()
    )[::-1]
    history = [_history_row(i, s, params) for i, s in enumerate(states)]

    irrigation_trigger_mm = (
        params.theta_fc - params.depletion_fraction_p * (params.theta_fc - params.theta_wp)
    )
    return {
        "farm_id": farm.id,
        "farm_name": farm.name,
        "crop": params.crop_name,
        "display_name": params.display_name,
        "soil_type": params.soil_type,
        "days": len(history),
        # Only recorded irrigation enters the model now.
        "auto_irrigate": False,
        "parameters": {
            "theta_fc_mm": round(params.theta_fc, 2),
            "theta_wp_mm": round(params.theta_wp, 2),
            "theta_max_mm": round(params.theta_max, 2),
            "irrigation_trigger_mm": round(irrigation_trigger_mm, 2),
            "max_irrigation_mm_day": round(params.max_irrigation_mm_day, 2),
        },
        "crop_parameters": {
            "kc_initial": round(params.kc_initial, 2),
            "kc_mid": round(params.kc_mid, 2),
            "kc_late": round(params.kc_late, 2),
            "depletion_fraction_p": round(params.depletion_fraction_p, 2),
            "root_depth_m": round(params.root_depth_m, 2),
            "default_ndvi": round(params.default_ndvi, 2),
            "notes": params.notes,
            "source_url": params.source_url,
        },
        "history": history,
        "final": history[-1] if history else None,
        "satellite": satellite_info(),
    }


@router.get("/{farm_id}")
def get_live_estimate(farm_id: str, db: Session = Depends(get_db)):
    """Latest saved filter state for a farm (brought up to today first)."""
    farm = _own_or_public_farm(db, farm_id)
    _bring_up_to_date(db, farm)
    state = latest_state(db, farm.id)
    if state is None:
        raise HTTPException(status_code=400, detail="No estimate for this farm (unsupported crop?)")
    return {
        "farm_id": farm.id,
        "date": state.date.isoformat(),
        "soil_water_estimate_mm": round(float(state.x), 2),
        "uncertainty": round(float(state.P), 2),
    }


@router.post("/run")
def run_real_estimate(payload: EstimateRunRequest):
    try:
        params = get_crop_params(payload.crop_name, payload.soil_type)
        ekf = estimator_service.create_filter(
            initial_soil_water_mm=payload.initial_soil_water_mm
        )

        if payload.inputs is not None:
            return estimator_service.run_daily_step(
                ekf=ekf,
                params=params,
                inputs=payload.inputs,
            )

        if payload.date is None or payload.field_geometry is None:
            raise HTTPException(
                status_code=400,
                detail="Either provide inputs, or provide date and field_geometry.",
            )

        if payload.rain_mm is not None and payload.et0_mm is not None:
            weather = {"rain_mm": payload.rain_mm, "et0_mm": payload.et0_mm}
        else:
            weather = fetch_weather(payload.field_geometry, payload.date)

        return estimator_service.run_daily_step(
            ekf=ekf,
            params=params,
            field_geometry=payload.field_geometry,
            date=payload.date,
            weather=weather,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(
            status_code=400, detail=f"Missing estimator input: {exc.args[0]}"
        ) from exc


@router.post("/water-savings")
def calculate_water_savings(payload: WaterSavingsRequest):
    try:
        return estimate_water_savings(
            crop_name=payload.crop_name,
            field_area_m2=payload.field_area_m2,
            smart_irrigation_mm_month=payload.smart_irrigation_mm_month,
            baseline_mode=payload.baseline_mode,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
