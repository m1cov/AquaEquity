"""
SQLAlchemy ORM models.

Field names match the React frontend's expectations from src/hooks/useFarmData.ts:
- User: id, first_name, last_name, email, username, password_hash, phone_number
- Farm: id, user_id, name, region, owner_name (display label), size_ha, latitude,
        longitude, water_quota_liters
- FarmReading: id, farm_id, ndvi, soil_moisture_pct, recommended_water_liters,
               recommended_window_start, recommended_window_end, stress_level, fetched_at
- Alert: id, farm_id, message, severity, channel, status, created_at

NOTE: Once the user provides their own MySQL schema, swap these models to
match. The Pydantic schemas in app/schemas.py act as the API contract and
should remain stable — only this file needs to change.
"""
from __future__ import annotations

import uuid
import datetime as dt
from datetime import datetime

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def _new_uuid() -> str:
    return str(uuid.uuid4())


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    first_name: Mapped[str] = mapped_column(String(80), nullable=False)
    last_name: Mapped[str] = mapped_column(String(80), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    username: Mapped[str] = mapped_column(String(80), nullable=False, unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    phone_number: Mapped[str] = mapped_column(String(30), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )

    farms: Mapped[list["Farm"]] = relationship("Farm", back_populates="user")


class Farm(Base):
    __tablename__ = "farms"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    region: Mapped[str] = mapped_column(String(120), nullable=False)
    owner_name: Mapped[str] = mapped_column(String(120), nullable=False)
    size_ha: Mapped[float] = mapped_column(Numeric(10, 2), nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    water_quota_liters: Mapped[float] = mapped_column(
        Numeric(14, 2), nullable=False, default=100000
    )
    crop_name: Mapped[str] = mapped_column(String(40), nullable=False, default="tomato")
    soil_type: Mapped[str] = mapped_column(String(40), nullable=False, default="loam")
    top_left_x: Mapped[float | None] = mapped_column(Float, nullable=True)
    top_left_y: Mapped[float | None] = mapped_column(Float, nullable=True)
    top_right_x: Mapped[float | None] = mapped_column(Float, nullable=True)
    top_right_y: Mapped[float | None] = mapped_column(Float, nullable=True)
    bottom_left_x: Mapped[float | None] = mapped_column(Float, nullable=True)
    bottom_left_y: Mapped[float | None] = mapped_column(Float, nullable=True)
    bottom_right_x: Mapped[float | None] = mapped_column(Float, nullable=True)
    bottom_right_y: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )

    user: Mapped["User | None"] = relationship("User", back_populates="farms")
    readings: Mapped[list["FarmReading"]] = relationship(
        "FarmReading",
        back_populates="farm",
        cascade="all, delete-orphan",
        order_by="FarmReading.fetched_at.desc()",
    )
    alerts: Mapped[list["Alert"]] = relationship(
        "Alert",
        back_populates="farm",
        cascade="all, delete-orphan",
    )
    irrigation_events: Mapped[list["IrrigationEvent"]] = relationship(
        "IrrigationEvent",
        back_populates="farm",
        cascade="all, delete-orphan",
    )


class FarmReading(Base):
    __tablename__ = "farm_readings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    farm_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("farms.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ndvi: Mapped[float | None] = mapped_column(Numeric(5, 3), nullable=True)
    soil_moisture_pct: Mapped[float | None] = mapped_column(Numeric(5, 2), nullable=True)
    recommended_water_liters: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
    recommended_window_start: Mapped[str | None] = mapped_column(String(8), nullable=True)
    recommended_window_end: Mapped[str | None] = mapped_column(String(8), nullable=True)
    stress_level: Mapped[str | None] = mapped_column(String(20), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False, index=True
    )

    farm: Mapped["Farm"] = relationship("Farm", back_populates="readings")


class Alert(Base):
    __tablename__ = "alerts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    farm_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("farms.id", ondelete="CASCADE"), nullable=True, index=True
    )
    message: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False, default="info")
    channel: Mapped[str] = mapped_column(String(20), nullable=False, default="dashboard")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="simulated")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False, index=True
    )

    farm: Mapped["Farm | None"] = relationship("Farm", back_populates="alerts")


class IrrigationEvent(Base):
    """Water the farmer really applied (recorded by hand)."""

    __tablename__ = "irrigation_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    farm_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("farms.id", ondelete="CASCADE"), nullable=False, index=True
    )
    date: Mapped[dt.date] = mapped_column(Date, nullable=False, index=True)
    amount_liters: Mapped[float] = mapped_column(Float, nullable=False)
    # Depth over the whole farm: liters / area in m² (1 L on 1 m² = 1 mm).
    amount_mm: Mapped[float] = mapped_column(Float, nullable=False)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )

    farm: Mapped["Farm"] = relationship("Farm", back_populates="irrigation_events")


class FilterState(Base):
    """
    The Kalman filter's result for one farm on one calendar day.

    Exactly one row per farm per day: refreshing again on the same day does
    nothing, missed days are filled in, and the state (x, P) survives restarts.
    Water quantities are mm in the root zone; P values are mm².
    """

    __tablename__ = "filter_states"
    __table_args__ = (UniqueConstraint("farm_id", "date", name="uq_filter_states_farm_date"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    farm_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("farms.id", ondelete="CASCADE"), nullable=False, index=True
    )
    date: Mapped[dt.date] = mapped_column(Date, nullable=False)

    # Prediction (after the day's weather and irrigation) and final estimate
    x_pred: Mapped[float] = mapped_column(Float, nullable=False)
    P_pred: Mapped[float] = mapped_column(Float, nullable=False)
    x: Mapped[float] = mapped_column(Float, nullable=False)
    P: Mapped[float] = mapped_column(Float, nullable=False)

    # Inputs used that day
    rain_mm: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    et0_mm: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    et0_std_mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    irrigation_mm: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)  # recorded only
    ndvi: Mapped[float | None] = mapped_column(Float, nullable=True)
    weather_source: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # Satellite update (if an image was used)
    satellite_available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    updated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    measurement_mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    moisture_std_mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    R: Mapped[float | None] = mapped_column(Float, nullable=True)
    kalman_gain: Mapped[float | None] = mapped_column(Float, nullable=True)
    innovation: Mapped[float | None] = mapped_column(Float, nullable=True)

    # What the current rule recommended for that day (not assumed applied)
    recommended_irrigation_mm: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)

    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False
    )
