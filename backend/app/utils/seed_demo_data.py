"""
Realistic demo data: 10 farmers in North Macedonia with real fields.

Run by hand from backend/ (safe to run twice):
    .venv/bin/python -m app.utils.seed_demo_data            # add what's missing
    .venv/bin/python -m app.utils.seed_demo_data --reset    # delete demo data first
    .venv/bin/python -m app.utils.seed_demo_data --no-history   # skip weather/filter history

- Fields are real OpenStreetMap farmland parcels (app/utils/demo_fields.json,
  built by scripts/build_demo_fields.py). Data © OpenStreetMap contributors, ODbL.
- People are fictional, with common Macedonian names. Emails use the reserved
  example domain, so they can't reach anyone.
- All 10 accounts share the password in SEED_USERS_PASSWORD (backend/.env). If it's
  empty the accounts exist but nobody can log in. It's never printed or stored here.
- Irrigation records follow typical 2026-season practice per crop.
- Filter history, readings and alerts come from the real pipeline with real
  Open-Meteo weather for the last HISTORY_DAYS days (nothing made up).
"""
from __future__ import annotations

import argparse
import json
import os
import random
from datetime import date, datetime, time, timedelta
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.orm import Session

from app.db import SessionLocal, init_db
from app.db_models import Alert, Farm, FarmReading, FilterState, IrrigationEvent, User
from app.security import UNUSABLE_PASSWORD, hash_password, verify_password

load_dotenv()

FIELDS_FILE = Path(__file__).with_name("demo_fields.json")
EMAIL_DOMAIN = "aquafield.example"
HISTORY_DAYS = 60
READING_DAYS = 30
SEASON_YEAR = 2026
QUOTA_MM_PER_DAY = 5.0  # daily allocation as water depth over the field

# One farmer per entry in demo_fields.json, in the same order.
FARMERS = [
    {"first_name": "Goran", "last_name": "Trajkovski"},
    {"first_name": "Marija", "last_name": "Stojanovska"},
    {"first_name": "Dragan", "last_name": "Nikolovski"},
    {"first_name": "Elena", "last_name": "Petrovska"},
    {"first_name": "Zoran", "last_name": "Dimitrievski"},
    {"first_name": "Biljana", "last_name": "Angelovska"},
    {"first_name": "Nikola", "last_name": "Jovanovski"},
    {"first_name": "Snežana", "last_name": "Ristovska"},
    {"first_name": "Aleksandar", "last_name": "Georgievski"},
    {"first_name": "Vesna", "last_name": "Kostadinovska"},
]

# Typical crops (that the model supports) and soil per region.
REGION_FARMING = {
    "Pelagonia": (["wheat", "maize"], "clay_loam"),
    "Ovče Pole": (["wheat", "wheat", "maize"], "clay_loam"),
    "Vardar Valley": (["tomato", "tomato", "maize"], "loam"),
    "Skopje Valley": (["tomato", "maize"], "loam"),
    "Kumanovo Region": (["wheat", "maize"], "loam"),
    "Bregalnica Region": (["maize", "maize", "wheat"], "loam"),
    "Polog": (["maize", "wheat"], "loam"),
}

# Season irrigation practice: (first day, last day, days between, mm per event, method)
IRRIGATION_PRACTICE = {
    "tomato": ((5, 20), (9, 10), (2, 3), (5.0, 9.0), "drip"),
    "maize": ((6, 15), (8, 31), (6, 9), (22.0, 32.0), "sprinkler"),
    "wheat": ((4, 10), (5, 25), (25, 35), (25.0, 35.0), "sprinkler, spring top-up"),
}

_PHONE_DIGITS = "0123456789"


def _ascii(name: str) -> str:
    return (
        name.lower()
        .replace("š", "s").replace("ž", "z").replace("č", "c")
        .replace("ć", "c").replace("ѓ", "gj").replace("ќ", "kj")
    )


def farmer_accounts() -> list[dict]:
    accounts = []
    for i, f in enumerate(FARMERS, start=1):
        username = f"{_ascii(f['first_name'])}.{_ascii(f['last_name'])}"
        accounts.append({
            **f,
            "username": username,
            "email": f"{username}@{EMAIL_DOMAIN}",
            # Placeholder numbers; SMS sending in the app is only simulated.
            "phone_number": f"+389 70 000 {100 + i}",
        })
    return accounts


def load_fields() -> list[dict]:
    return json.loads(FIELDS_FILE.read_text())["farmers"]


def _password_hash() -> str:
    password = os.getenv("SEED_USERS_PASSWORD") or ""
    return hash_password(password) if password else UNUSABLE_PASSWORD


def _sync_password(user: User) -> None:
    password = os.getenv("SEED_USERS_PASSWORD") or ""
    if password and not verify_password(password, user.password_hash):
        user.password_hash = hash_password(password)
    elif not password:
        user.password_hash = UNUSABLE_PASSWORD


def _field_names(fields: list[dict]) -> list[str]:
    counts: dict[str, int] = {}
    for f in fields:
        counts[f["near_village"]] = counts.get(f["near_village"], 0) + 1
    seen: dict[str, int] = {}
    names = []
    for f in fields:
        village = f["near_village"] or "Field"
        if counts[f["near_village"]] > 1:
            seen[village] = seen.get(village, 0) + 1
            names.append(f"{village} {seen[village]}")
        else:
            names.append(village)
    return names


def season_irrigation(crop: str, size_ha: float, seed: int) -> list[tuple[date, float, str]]:
    """(date, liters, note) for the 2026 season, typical for the crop. Deterministic per field."""
    (m1, d1), (m2, d2), (gap_lo, gap_hi), (mm_lo, mm_hi), method = IRRIGATION_PRACTICE[crop]
    rng = random.Random(seed)
    area_m2 = size_ha * 10_000
    day = date(SEASON_YEAR, m1, d1) + timedelta(days=rng.randint(0, 3))
    end = date(SEASON_YEAR, m2, d2)
    events = []
    while day <= end:
        if rng.random() > 0.1:  # sometimes skipped (rain, broken pump, ...)
            mm = rng.uniform(mm_lo, mm_hi)
            events.append((day, round(mm * area_m2, -1), method))
        day += timedelta(days=rng.randint(gap_lo, gap_hi))
    return events


def reset_demo_data(db: Session) -> int:
    """Delete demo users and everything on their farms. Returns users deleted."""
    user_ids = [u.id for u in db.query(User.id).filter(User.email.like(f"%@{EMAIL_DOMAIN}"))]
    farm_ids = [f.id for f in db.query(Farm.id).filter(Farm.user_id.in_(user_ids))]
    # Explicit deletes, children first: SQLite doesn't enforce ON DELETE CASCADE by default.
    if farm_ids:
        for model in (FilterState, FarmReading, Alert, IrrigationEvent):
            db.query(model).filter(model.farm_id.in_(farm_ids)).delete(synchronize_session=False)
        db.query(Farm).filter(Farm.id.in_(farm_ids)).delete(synchronize_session=False)
    if user_ids:
        db.query(IrrigationEvent).filter(IrrigationEvent.created_by.in_(user_ids)).update(
            {IrrigationEvent.created_by: None}, synchronize_session=False
        )
        db.query(User).filter(User.id.in_(user_ids)).delete(synchronize_session=False)
    db.commit()
    db.expire_all()
    return len(user_ids)


def _build_history(db: Session, farm: Farm, today: date) -> tuple[int, int]:
    """Filter history (real pipeline + weather), daily readings for the last READING_DAYS, alerts today."""
    from app.services.alert_service import evaluate_and_create_alerts
    from app.services.filter_service import advance_farm, farm_params
    from app.services.refresh_service import _reading_from_state

    states = advance_farm(db, farm, until=today, spinup_days=HISTORY_DAYS)
    if not states:
        return 0, 0
    params = farm_params(farm)
    last_reading = None
    for state in states[-READING_DAYS:]:
        reading = _reading_from_state(farm, state, params)
        reading.fetched_at = datetime.combine(state.date, time(6, 0))
        db.add(reading)
        last_reading = reading
    db.flush()
    alerts = evaluate_and_create_alerts(db, farm, last_reading) if last_reading else []
    return len(states), len(alerts)


def seed_demo_data(db: Session, with_history: bool = True, today: date | None = None) -> dict:
    today = today or date.today()
    summary = {"users_created": 0, "farms_created": 0, "irrigation_events": 0, "filter_days": 0, "alerts": 0}
    fields_per_farmer = load_fields()
    if len(fields_per_farmer) != len(FARMERS):
        raise ValueError("demo_fields.json must have one entry per farmer")

    for account, farmer_fields in zip(farmer_accounts(), fields_per_farmer):
        user = db.query(User).filter(User.email == account["email"]).first()
        if user is None:
            user = User(
                first_name=account["first_name"], last_name=account["last_name"],
                email=account["email"], username=account["username"],
                phone_number=account["phone_number"], password_hash=_password_hash(),
            )
            db.add(user)
            db.flush()
            summary["users_created"] += 1
        else:
            _sync_password(user)
        if user.farms:  # already seeded
            continue

        region = farmer_fields["region"]
        crops, soil = REGION_FARMING[region]
        fields = farmer_fields["fields"]
        for i, (f, name) in enumerate(zip(fields, _field_names(fields))):
            crop = crops[i % len(crops)]
            farm = Farm(
                user_id=user.id,
                name=name,
                region=region,
                owner_name=f"{user.first_name} {user.last_name}",
                size_ha=f["size_ha"],
                latitude=f["latitude"],
                longitude=f["longitude"],
                water_quota_liters=round(f["size_ha"] * 10_000 * QUOTA_MM_PER_DAY, -3),
                crop_name=crop,
                soil_type=soil,
                **{k: f[k] for k in (
                    "top_left_x", "top_left_y", "top_right_x", "top_right_y",
                    "bottom_right_x", "bottom_right_y", "bottom_left_x", "bottom_left_y",
                )},
            )
            db.add(farm)
            db.flush()
            summary["farms_created"] += 1

            area_m2 = f["size_ha"] * 10_000
            for day, liters, note in season_irrigation(crop, f["size_ha"], seed=f["osm_way_id"]):
                db.add(IrrigationEvent(
                    farm_id=farm.id, date=day, amount_liters=liters,
                    amount_mm=round(liters / area_m2, 3), note=note, created_by=user.id,
                    created_at=datetime.combine(day, time(7, 0)),
                ))
                summary["irrigation_events"] += 1

            if with_history:
                days, alerts = _build_history(db, farm, today)
                summary["filter_days"] += days
                summary["alerts"] += alerts
        db.commit()

    db.commit()
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Add realistic demo farmers and fields.")
    parser.add_argument("--reset", action="store_true", help="delete demo data first")
    parser.add_argument("--no-history", action="store_true", help="skip weather/filter history")
    args = parser.parse_args()

    init_db()
    db = SessionLocal()
    try:
        if args.reset:
            print(f"Deleted {reset_demo_data(db)} demo users and their data.")
        summary = seed_demo_data(db, with_history=not args.no_history)
        print("Demo data:", ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in summary.items()))
        if not os.getenv("SEED_USERS_PASSWORD"):
            print("SEED_USERS_PASSWORD is empty: the demo accounts can't log in.")
    finally:
        db.close()


if __name__ == "__main__":
    main()
