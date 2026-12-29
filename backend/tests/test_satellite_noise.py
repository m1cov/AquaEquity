"""
Satellite measurement error R (plan 004, step C).

NDMI is an indirect, uncalibrated sign of root-zone water. With R as low as
4 mm² (±2 mm) one image pulled the estimate almost all the way to NDMI.
Now the minimum R is a setting (default 400 mm², ±20 mm), the NDMI spread
across the field's pixels is no longer used as the error, and the API marks
satellite values as uncalibrated.
"""
import numpy as np
import pytest

from app.services.estimation.estimator_service import estimator_service
from app.services.estimation.parameters import get_crop_params
from tests.conftest import FARM_BODY, auth_header, register

PARAMS = get_crop_params("tomato", "loam")
WEATHER = {"rain_mm": 0.0, "et0_mm": 4.0, "rain_std_mm": 0.2, "et0_std_mm": 0.5}


def _step_with_image(z_mm: float, moisture_std_mm: float | None = None, x0=110.0, p0=25.0):
    """One filter day starting at x0 ± sqrt(p0), with a satellite reading z_mm."""
    ekf = estimator_service.create_filter(initial_soil_water_mm=x0)
    ekf.P = np.array([[p0]])
    satellite = {"z_meas": z_mm, "ndvi": 0.7}
    if moisture_std_mm is not None:
        satellite["moisture_std_mm"] = moisture_std_mm
    return estimator_service.run_daily_step(
        ekf=ekf, params=PARAMS, weather=dict(WEATHER), satellite=satellite,
        auto_irrigate=False,
    )


@pytest.fixture(autouse=True)
def _no_r_override(monkeypatch):
    monkeypatch.delenv("SATELLITE_R_MIN_MM2", raising=False)


# ---------- the problem (failed on the old code) ----------

def test_default_satellite_error_is_400_mm2():
    """Before: R was max(pixel spread², 4), so 4 mm² when the field looked uniform."""
    result = _step_with_image(z_mm=60.0)
    assert result["R_satellite"] == 400.0


def test_one_image_does_not_pull_the_estimate_to_ndmi():
    """Before: gain ≈ 0.9, the estimate jumped ~90% of the way to the NDMI value."""
    result = _step_with_image(z_mm=60.0)
    jump = result["x_upd"] - result["x_pred"]
    gap = 60.0 - result["x_pred"]
    assert result["kalman_gain"] < 0.2
    assert abs(jump) < 0.2 * abs(gap)


def test_pixel_spread_is_not_used_as_the_error():
    """Spread of NDMI across the field is about the field, not the sensor."""
    uniform = _step_with_image(z_mm=60.0, moisture_std_mm=1.0)
    patchy = _step_with_image(z_mm=60.0, moisture_std_mm=40.0)
    assert uniform["R_satellite"] == patchy["R_satellite"] == 400.0


# ---------- the setting ----------

def test_minimum_r_comes_from_the_setting(monkeypatch):
    monkeypatch.setenv("SATELLITE_R_MIN_MM2", "900")
    assert _step_with_image(z_mm=60.0)["R_satellite"] == 900.0


@pytest.mark.parametrize("bad", ["abc", "-5", "0", ""])
def test_bad_setting_falls_back_to_default(monkeypatch, bad):
    monkeypatch.setenv("SATELLITE_R_MIN_MM2", bad)
    assert _step_with_image(z_mm=60.0)["R_satellite"] == 400.0


def test_explicit_r_is_kept_only_if_larger_than_the_minimum():
    def run(r):
        ekf = estimator_service.create_filter(initial_soil_water_mm=110.0)
        inputs = {
            "rain_mm": 0.0, "rain_std_mm": 0.2, "et0_mm": 4.0, "et0_std_mm": 0.5,
            "Q_weather": 0.29, "satellite_available": True, "ndvi_mean": 0.7, "ndvi_std": None,
            "moisture_mean_mm": 60.0, "moisture_std_mm": None, "R_satellite": r,
        }
        return estimator_service.run_daily_step(ekf=ekf, params=PARAMS, inputs=inputs, auto_irrigate=False)

    assert run(1000.0)["R_satellite"] == 1000.0
    assert run(10.0)["R_satellite"] == 400.0


def test_sentinel_inputs_use_the_setting_not_pixel_spread(monkeypatch):
    """The real Copernicus path (with a faked response)."""
    import app.services.estimation.data_inputs as di

    monkeypatch.setattr(di, "_get_access_token", lambda: "token")
    fake = {"data": [{"interval": {"from": "2026-06-01T00:00:00Z", "to": "2026-06-02T00:00:00Z"},
                      "outputs": {"indices": {"bands": {
        "ndvi": {"stats": {"mean": 0.6, "stDev": 0.05, "sampleCount": 100, "noDataCount": 0}},
        "ndmi": {"stats": {"mean": 0.2, "stDev": 0.001, "sampleCount": 100, "noDataCount": 0}},
    }}}}]}
    monkeypatch.setattr(di, "_post_statistics", lambda payload, token: fake)
    geometry = {"type": "Polygon", "coordinates": [[[21.4, 41.9], [21.41, 41.9], [21.41, 41.91], [21.4, 41.9]]]}

    inputs = di.get_estimator_inputs(geometry, "2026-06-01", weather=dict(WEATHER), params=PARAMS)
    assert inputs["satellite_available"] is True
    assert inputs["R_satellite"] == 400.0


# ---------- marked as uncalibrated ----------

def test_demo_marks_satellite_as_uncalibrated(client):
    scenario = client.get("/estimates/demo/tomato?days=3").json()
    assert scenario["satellite"]["calibrated"] is False
    assert scenario["satellite"]["r_min_mm2"] == 400.0
    assert "uncalibrated" in scenario["satellite"]["note"].lower()


def test_live_view_marks_satellite_as_uncalibrated(client, weather, clock):
    token = register(client).json()["access_token"]
    farm_id = client.post("/farms/", json=FARM_BODY, headers=auth_header(token)).json()["id"]
    live = client.get(f"/estimates/farm/{farm_id}/live?days=3").json()
    assert live["satellite"]["calibrated"] is False
    assert live["satellite"]["r_min_mm2"] == 400.0
