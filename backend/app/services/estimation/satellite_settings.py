"""
How much the filter trusts a Sentinel-2 soil-water reading (plan 004, step C).

The reading comes from NDMI through a fixed linear map (see data_inputs.
moisture_index_to_mm). NDMI is an indirect sign of root-zone water and the map
is NOT calibrated against field measurements, so the measurement error R must
stay large until it is.

R_min is set with SATELLITE_R_MIN_MM2 (mm²). Default 400 mm² = ±20 mm.
The spread of NDMI across the field's pixels is not a sensor error and is not
used for R.
"""
from __future__ import annotations

import logging
import math
import os

logger = logging.getLogger(__name__)

DEFAULT_SATELLITE_R_MIN_MM2 = 400.0
SATELLITE_CALIBRATED = False
SATELLITE_NOTE = (
    "Satellite soil water is estimated from NDMI with an uncalibrated linear conversion. "
    "It is a rough hint, trusted only to about ±{std:.0f} mm."
)


def satellite_r_min_mm2() -> float:
    """Minimum satellite measurement error (mm²) from the setting, or the default."""
    raw = os.getenv("SATELLITE_R_MIN_MM2", "").strip()
    if not raw:
        return DEFAULT_SATELLITE_R_MIN_MM2
    try:
        value = float(raw)
    except ValueError:
        value = float("nan")
    if not math.isfinite(value) or value <= 0:
        logger.warning("Ignoring invalid SATELLITE_R_MIN_MM2=%r; using %s", raw, DEFAULT_SATELLITE_R_MIN_MM2)
        return DEFAULT_SATELLITE_R_MIN_MM2
    return value


def satellite_r_mm2(explicit_r_mm2: float | None = None) -> float:
    """R to use for one reading: an explicitly given R if larger, never below the minimum."""
    r_min = satellite_r_min_mm2()
    if explicit_r_mm2 is None:
        return r_min
    return max(float(explicit_r_mm2), r_min)


def satellite_info() -> dict:
    """What the API tells the frontend about satellite values."""
    r_min = satellite_r_min_mm2()
    return {
        "calibrated": SATELLITE_CALIBRATED,
        "r_min_mm2": r_min,
        "std_mm": round(math.sqrt(r_min), 1),
        "note": SATELLITE_NOTE.format(std=math.sqrt(r_min)),
    }
