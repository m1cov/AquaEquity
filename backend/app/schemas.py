"""
Pydantic schemas — the stable API contract between FastAPI and the React frontend.

These shapes match what src/hooks/useFarmData.ts expects. Do not change field
names without also updating the frontend.
"""
from __future__ import annotations

from datetime import date as Date, datetime, timedelta
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class FarmBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    region: str
    owner_name: str
    size_ha: float
    latitude: float
    longitude: float
    water_quota_liters: float = 100000
    crop_name: str = "tomato"
    soil_type: str = "loam"
    top_left_x: Optional[float] = None
    top_left_y: Optional[float] = None
    top_right_x: Optional[float] = None
    top_right_y: Optional[float] = None
    bottom_left_x: Optional[float] = None
    bottom_left_y: Optional[float] = None
    bottom_right_x: Optional[float] = None
    bottom_right_y: Optional[float] = None


class FarmCreate(FarmBase):
    # Filled in by the server from the logged-in user; ignored if sent.
    owner_name: Optional[str] = None


class FarmRead(FarmBase):
    id: str
    user_id: Optional[str] = None
    created_at: datetime


class FarmReadingRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    farm_id: str
    ndvi: Optional[float] = None
    soil_moisture_pct: Optional[float] = None
    recommended_water_liters: Optional[float] = None
    recommended_window_start: Optional[str] = None
    recommended_window_end: Optional[str] = None
    stress_level: Optional[str] = None
    fetched_at: datetime


class AlertCreate(BaseModel):
    farm_id: Optional[str] = None
    message: str
    severity: str = "info"
    channel: str = "dashboard"
    status: str = "simulated"


class AlertRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    farm_id: Optional[str] = None
    message: str
    severity: str
    channel: str
    status: str
    created_at: datetime


class IrrigationEventCreate(BaseModel):
    farm_id: str
    amount_liters: float = Field(..., gt=0, le=100_000_000, description="Liters applied")
    date: Optional[Date] = Field(default=None, description="Day it was applied; default today")
    note: Optional[str] = Field(default=None, max_length=500)

    @field_validator("date")
    @classmethod
    def _not_in_future(cls, v: Optional[Date]) -> Optional[Date]:
        # One day of slack: the farmer's "today" can be ahead of the server's (UTC).
        if v is not None and v > Date.today() + timedelta(days=1):
            raise ValueError("Irrigation can't be recorded for a future date.")
        return v

    @field_validator("note", mode="before")
    @classmethod
    def _blank_note_is_none(cls, v):
        if isinstance(v, str):
            v = v.strip()
            return v or None
        return v


class IrrigationEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    farm_id: str
    date: Date
    amount_liters: float
    amount_mm: float
    note: Optional[str] = None
    created_at: datetime


class IrrigationEventCreated(IrrigationEventRead):
    used_on_date_liters: float
    quota_liters: float
    over_quota: bool


class RefreshResponse(BaseModel):
    refreshed_farms: int
    new_readings: int
    new_alerts: int


# ---------- Auth ----------

# Simple shape check; real proof of ownership would need an email confirmation.
EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class RegisterRequest(BaseModel):
    first_name: str = Field(..., min_length=1, max_length=80)
    last_name: str = Field(..., min_length=1, max_length=80)
    email: str = Field(..., max_length=255, pattern=EMAIL_PATTERN)
    username: str = Field(..., min_length=1, max_length=80)
    password: str = Field(..., min_length=6)
    phone_number: str = Field(default="", max_length=30)

    @field_validator("first_name", "last_name", "username", "phone_number", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("email", mode="before")
    @classmethod
    def _normalize_email(cls, v):
        return v.strip().lower() if isinstance(v, str) else v

    @field_validator("password")
    @classmethod
    def _password_fits_bcrypt(cls, v: str) -> str:
        if len(v.encode("utf-8")) > 72:
            raise ValueError("Password is too long (max 72 bytes).")
        return v


class LoginRequest(BaseModel):
    email: str = Field(..., max_length=255)
    password: str = Field(..., min_length=1, max_length=200)

    @field_validator("email", mode="before")
    @classmethod
    def _normalize_email(cls, v):
        return v.strip().lower() if isinstance(v, str) else v


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    email: str
    username: str
    first_name: str
    last_name: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserRead
