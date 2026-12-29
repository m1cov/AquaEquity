"""
Irrigation route — water the farmer really applied.

The Kalman filter must learn from recorded irrigation, not from its own
recommendations, so these records are the source of truth for usage.

Endpoints:
- POST   /irrigate/              record irrigation for one of your farms (login)
- GET    /irrigate/              your recorded irrigation, newest first (login)
                                 ?farm_id=... one farm, ?days=30 how far back
- DELETE /irrigate/events/{id}   remove a wrong record (login, your farm)
- GET    /irrigate/usage         per-farm liters recorded today (public)
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.db import get_db
from app.db_models import Farm, IrrigationEvent, User
from app.schemas import IrrigationEventCreate, IrrigationEventCreated, IrrigationEventRead
from app.security import get_current_user

router = APIRouter()


def _own_farm(db: Session, farm_id: str, user: User) -> Farm:
    farm = db.get(Farm, farm_id)
    if farm is None or farm.user_id != user.id:
        raise HTTPException(status_code=404, detail="Farm not found")
    return farm


def liters_on(db: Session, farm_id: str, day: date) -> float:
    """Total liters recorded for a farm on one day."""
    total = (
        db.query(func.coalesce(func.sum(IrrigationEvent.amount_liters), 0.0))
        .filter(IrrigationEvent.farm_id == farm_id, IrrigationEvent.date == day)
        .scalar()
    )
    return float(total or 0.0)


@router.post("/", response_model=IrrigationEventCreated, status_code=status.HTTP_201_CREATED)
def record_irrigation(
    payload: IrrigationEventCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    farm = _own_farm(db, payload.farm_id, user)
    area_m2 = float(farm.size_ha) * 10_000
    if area_m2 <= 0:
        raise HTTPException(status_code=400, detail="Farm has no area; can't convert to mm.")

    day = payload.date or date.today()
    event = IrrigationEvent(
        farm_id=farm.id,
        date=day,
        amount_liters=payload.amount_liters,
        amount_mm=round(payload.amount_liters / area_m2, 3),
        note=payload.note,
        created_by=user.id,
    )
    db.add(event)
    db.commit()
    db.refresh(event)

    # Real water use is always saved; going over the quota is reported, not refused.
    used = liters_on(db, farm.id, day)
    quota = float(farm.water_quota_liters)
    return IrrigationEventCreated(
        **IrrigationEventRead.model_validate(event).model_dump(),
        used_on_date_liters=used,
        quota_liters=quota,
        over_quota=used > quota,
    )


@router.get("/", response_model=List[IrrigationEventRead])
def list_irrigation(
    farm_id: Optional[str] = None,
    days: int = Query(default=30, ge=1, le=366),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    since = date.today() - timedelta(days=days - 1)
    query = (
        db.query(IrrigationEvent)
        .join(Farm, IrrigationEvent.farm_id == Farm.id)
        .filter(Farm.user_id == user.id, IrrigationEvent.date >= since)
    )
    if farm_id is not None:
        query = query.filter(IrrigationEvent.farm_id == farm_id)
    return query.order_by(IrrigationEvent.date.desc(), IrrigationEvent.created_at.desc()).all()


@router.delete("/events/{event_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_irrigation(
    event_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    event = db.get(IrrigationEvent, event_id)
    if event is None or event.farm.user_id != user.id:
        raise HTTPException(status_code=404, detail="Irrigation record not found")
    db.delete(event)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/usage")
def usage_summary(db: Session = Depends(get_db)):
    """Liters recorded today per farm, against each farm's quota."""
    today = date.today()
    return [
        {
            "farm_id": f.id,
            "name": f.name,
            "quota_liters": float(f.water_quota_liters),
            "used_today_liters": liters_on(db, f.id, today),
        }
        for f in db.query(Farm).all()
    ]
