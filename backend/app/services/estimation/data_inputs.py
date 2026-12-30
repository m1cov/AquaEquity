from __future__ import annotations

import json
import os
import time
import logging
import math
from datetime import date as Date
from datetime import timedelta
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from app.services.estimation.satellite_settings import satellite_r_mm2


STATISTICS_URL = "https://sh.dataspace.copernicus.eu/api/v1/statistics"
TOKEN_URL = "https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token"

NDMI_MIN = -0.2
NDMI_MAX = 0.6
REQUEST_TIMEOUT_SECONDS = 30
STATISTICS_TIMEOUT_SECONDS = 60

# Sentinel-2 bands B04/B08 are 10 m; B8A/B11 are 20 m (resampled).
PIXEL_SIZE_M = 10.0
METRES_PER_DEGREE_LAT = 111_320.0
# Coordinates are GeoJSON [lon, lat]; CRS84 is WGS84 in exactly that order.
# (EPSG:4326 officially means [lat, lon], which some services follow.)
CRS84 = "http://www.opengis.net/def/crs/OGC/1.3/CRS84"
# A day counts as a usable image only if at least this share of the field's
# pixels is clear (not cloud, shadow, snow or no-data).
MIN_CLEAR_FRACTION = 0.5

logger = logging.getLogger(__name__)

_TOKEN_CACHE: dict[str, Any] = {
    "access_token": None,
    "expires_at": 0.0,
}


SENTINEL2_EVALSCRIPT = """
//VERSION=3
function setup() {
  return {
    input: [{
      bands: ["B04", "B08", "B8A", "B11", "SCL", "dataMask"]
    }],
    output: [
      { id: "indices", bands: ["ndvi", "ndmi"], sampleType: "FLOAT32" },
      { id: "dataMask", bands: 1 }
    ]
  };
}

function isClearPixel(sample) {
  // Exclude no-data, saturated, cloud shadow, clouds, cirrus, and snow/ice.
  const badScl = [0, 1, 3, 8, 9, 10, 11];
  return sample.dataMask === 1 && badScl.indexOf(sample.SCL) === -1;
}

function safeIndex(a, b) {
  const denominator = a + b;
  if (Math.abs(denominator) < 0.000001) {
    return 0;
  }
  return (a - b) / denominator;
}

function evaluatePixel(sample) {
  const valid = isClearPixel(sample) ? 1 : 0;
  return {
    indices: [
      safeIndex(sample.B08, sample.B04),
      safeIndex(sample.B8A, sample.B11)
    ],
    dataMask: [valid]
  };
}
"""


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


def moisture_index_to_mm(ndmi: float | None, params: Any) -> float | None:
    """
    Convert Sentinel-2 NDMI into the EKF soil-water state units [mm].

    This is an MVP linear calibration from NDMI into the current model's
    wilting-point to field-capacity storage range.
    """
    if ndmi is None or params is None:
        return None

    alpha = (float(ndmi) - NDMI_MIN) / (NDMI_MAX - NDMI_MIN)
    alpha = _clamp(alpha, 0.0, 1.0)
    return float(params.theta_wp) + alpha * (float(params.theta_fc) - float(params.theta_wp))


def moisture_index_std_to_mm(moisture_std_index: float | None, params: Any) -> float | None:
    """Convert NDMI standard deviation into EKF soil-water state units [mm]."""
    if moisture_std_index is None or params is None:
        return None

    scale = (float(params.theta_fc) - float(params.theta_wp)) / (NDMI_MAX - NDMI_MIN)
    return abs(float(moisture_std_index)) * scale


def _weather_inputs(weather: dict | None) -> dict:
    if weather is None:
        raise ValueError("Weather input is required and must include rain_mm and et0_mm.")

    if "rain_mm" not in weather or "et0_mm" not in weather:
        raise ValueError("Weather input must include rain_mm and et0_mm.")

    rain_mm = float(weather["rain_mm"])
    et0_mm = float(weather["et0_mm"])

    if "rain_std_mm" in weather:
        rain_std_mm = float(weather["rain_std_mm"])
    elif rain_mm <= 0.1:
        rain_std_mm = 0.2
    else:
        rain_std_mm = max(1.0, 0.40 * rain_mm)

    if "et0_std_mm" in weather:
        et0_std_mm = float(weather["et0_std_mm"])
    else:
        et0_std_mm = max(0.5, 0.20 * et0_mm)

    return {
        "rain_mm": rain_mm,
        "rain_std_mm": rain_std_mm,
        "et0_mm": et0_mm,
        "et0_std_mm": et0_std_mm,
        "Q_weather": rain_std_mm**2 + et0_std_mm**2,
        "weather_source": weather.get("weather_source", "provided"),
    }


def _empty_inputs(weather: dict) -> dict:
    return {
        "satellite_available": False,
        "ndvi_mean": None,
        "ndvi_std": None,
        "moisture_mean_mm": None,
        "moisture_std_mm": None,
        "valid_pixel_count": 0,
        "R_satellite": None,
        **weather,
    }


def _geometry_from_field(field_geometry: dict) -> dict:
    if field_geometry.get("type") == "Feature" and isinstance(field_geometry.get("geometry"), dict):
        return field_geometry["geometry"]
    return field_geometry


def _get_access_token() -> str | None:
    # Support both naming conventions for the Copernicus credentials.
    client_id = os.getenv("SENTINEL_CLIENT_ID") or os.getenv("COPERNICUS_CLIENT_ID")
    client_secret = (
        os.getenv("SENTINEL_CLIENT_SECRET") or os.getenv("COPERNICUS_CLIENT_SECRET")
    )
    if not client_id or not client_secret:
        return None

    now = time.time()
    cached_token = _TOKEN_CACHE.get("access_token")
    if cached_token and now < float(_TOKEN_CACHE.get("expires_at", 0.0)):
        return str(cached_token)

    body = urlencode({
        "grant_type": "client_credentials",
        "client_id": client_id,
        "client_secret": client_secret,
    }).encode("utf-8")
    request = Request(
        TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )

    with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
        payload = json.loads(response.read().decode("utf-8"))

    access_token = payload.get("access_token")
    if not access_token:
        return None

    expires_in = int(payload.get("expires_in", 3600))
    _TOKEN_CACHE["access_token"] = access_token
    _TOKEN_CACHE["expires_at"] = now + max(expires_in - 60, 60)
    return str(access_token)


def _centroid_latitude(field_geometry: dict) -> float:
    ring = _geometry_from_field(field_geometry)["coordinates"][0]
    points = ring[:-1] if len(ring) > 1 and ring[0] == ring[-1] else ring
    return sum(float(p[1]) for p in points) / len(points)


def _resolution_degrees(field_geometry: dict, metres: float = PIXEL_SIZE_M) -> tuple[float, float]:
    """Pixel size in degrees (CRS84 units) that equals `metres` on the ground."""
    lat = _centroid_latitude(field_geometry)
    resy = metres / METRES_PER_DEGREE_LAT
    resx = metres / (METRES_PER_DEGREE_LAT * max(0.1, math.cos(math.radians(lat))))
    return resx, resy


def _day(value) -> Date:
    return value if isinstance(value, Date) else Date.fromisoformat(str(value)[:10])


def _statistics_payload(field_geometry: dict, start_date, end_date=None) -> dict:
    """Statistical API request: one NDVI/NDMI result per day from start to end (inclusive)."""
    start = _day(start_date)
    end = _day(end_date) if end_date is not None else start
    time_range = {
        "from": f"{start.isoformat()}T00:00:00Z",
        "to": f"{(end + timedelta(days=1)).isoformat()}T00:00:00Z",
    }
    resx, resy = _resolution_degrees(field_geometry)
    return {
        "input": {
            "bounds": {
                "geometry": _geometry_from_field(field_geometry),
                "properties": {"crs": CRS84},
            },
            "data": [
                {
                    "type": "sentinel-2-l2a",
                    "dataFilter": {"timeRange": time_range, "mosaickingOrder": "leastCC"},
                },
            ],
        },
        "aggregation": {
            "timeRange": time_range,
            "aggregationInterval": {"of": "P1D"},
            "evalscript": SENTINEL2_EVALSCRIPT,
            "resx": resx,
            "resy": resy,
        },
    }


def _post_statistics(payload: dict, token: str) -> dict:
    body = json.dumps(payload).encode("utf-8")
    request = Request(
        STATISTICS_URL,
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )

    with urlopen(request, timeout=STATISTICS_TIMEOUT_SECONDS) as response:
        return json.loads(response.read().decode("utf-8"))


def _band_stats(interval: dict, band_name: str) -> dict | None:
    outputs = interval.get("outputs") or {}
    indices_output = outputs.get("indices") or outputs.get("default") or {}
    band = (indices_output.get("bands") or {}).get(band_name) or {}
    stats = band.get("stats")
    if not stats:
        return None
    sample_count = int(stats.get("sampleCount") or 0)
    no_data_count = int(stats.get("noDataCount") or 0)
    return {
        "mean": stats.get("mean"),
        "std": stats.get("stDev"),
        "sample_count": sample_count,
        "valid_pixel_count": max(sample_count - no_data_count, 0),
    }


def _reading_from_interval(interval: dict, params: Any) -> tuple[Date, dict] | None:
    """One day's usable image, or None if cloudy / no data."""
    day_str = ((interval.get("interval") or {}).get("from") or "")[:10]
    ndvi, ndmi = _band_stats(interval, "ndvi"), _band_stats(interval, "ndmi")
    if not day_str or not ndvi or not ndmi:
        return None
    if ndvi["mean"] is None or ndmi["mean"] is None:
        return None
    samples = max(ndvi["sample_count"], ndmi["sample_count"], 1)
    valid = min(ndvi["valid_pixel_count"], ndmi["valid_pixel_count"])
    if valid <= 0 or valid / samples < MIN_CLEAR_FRACTION:
        return None
    return Date.fromisoformat(day_str), {
        "ndvi_mean": float(ndvi["mean"]),
        "ndvi_std": None if ndvi["std"] is None else float(ndvi["std"]),
        "moisture_mean_mm": moisture_index_to_mm(float(ndmi["mean"]), params),
        # Spread of NDMI across the field's pixels: kept for display only. It describes
        # how patchy the field is, not how wrong the reading is, so it is not R.
        "moisture_std_mm": moisture_index_std_to_mm(ndmi["std"], params),
        "valid_pixel_count": valid,
        "clear_fraction": round(valid / samples, 3),
    }


def fetch_satellite_range(field_geometry: dict, start_date, end_date, params: Any) -> dict[Date, dict]:
    """
    Usable Sentinel-2 images for a field between two dates (inclusive), keyed by
    the date each image was taken. One request for the whole range. Returns {}
    without credentials or when the request fails.
    """
    try:
        token = _get_access_token()
        if not token:
            return {}
        response = _post_statistics(_statistics_payload(field_geometry, start_date, end_date), token)
    except HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:300] if hasattr(exc, "read") else ""
        logger.warning("Sentinel statistics request failed: HTTP %s %s", exc.code, body)
        return {}
    except (URLError, TimeoutError, ValueError, OSError, json.JSONDecodeError) as exc:
        logger.warning("Sentinel statistics request failed: %s", exc)
        return {}

    readings: dict[Date, dict] = {}
    for interval in response.get("data") or []:
        parsed = _reading_from_interval(interval, params)
        if parsed is not None:
            readings[parsed[0]] = parsed[1]
    return readings


def _satellite_inputs(field_geometry: dict, date: str, params: Any) -> dict | None:
    """The image taken on exactly this date, if there is a usable one."""
    reading = fetch_satellite_range(field_geometry, date, date, params).get(_day(date))
    if reading is None:
        return None
    return {
        "satellite_available": True,
        "ndvi_mean": reading["ndvi_mean"],
        "ndvi_std": reading["ndvi_std"],
        "moisture_mean_mm": reading["moisture_mean_mm"],
        "moisture_std_mm": reading["moisture_std_mm"],
        "valid_pixel_count": reading["valid_pixel_count"],
        "R_satellite": satellite_r_mm2(),
    }


def get_estimator_inputs(
    field_geometry: dict | None,
    date: str,
    weather: dict | None = None,
    params: Any = None,
) -> dict:
    """
    Build one EKF-ready input packet from weather and Sentinel-2 statistics.

    Weather values are in mm/day. Satellite NDMI is converted into the model's
    root-zone storage units [mm] when crop/soil params are provided.
    """
    weather_values = _weather_inputs(weather)
    inputs = _empty_inputs(weather_values)

    if not field_geometry:
        return inputs

    try:
        satellite_values = _satellite_inputs(field_geometry, date, params)
    except (HTTPError, URLError, TimeoutError, ValueError, OSError, json.JSONDecodeError):
        satellite_values = None

    if satellite_values is not None:
        inputs.update(satellite_values)

    return inputs
