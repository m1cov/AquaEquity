import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { ScenarioCard } from "@/pages/Estimator";
import type { EkfDayRow, EkfScenario } from "@/lib/api";

class ResizeObserverStub { observe() {} unobserve() {} disconnect() {} }
vi.stubGlobal("ResizeObserver", ResizeObserverStub);

const row = (day: number, irrigation: number): EkfDayRow => ({
  day, date: `2026-06-0${day}`, crop: "tomato", display_name: "Tomato", soil_type: "loam",
  rain_mm: 0, ndvi: 0.7, et0_mm: 4, et0_std_mm: 0.8, irrigation_mm: irrigation,
  recommended_irrigation_mm: 12, x_pred_mm: 100, P_pred: 30, measurement_mm: null,
  moisture_std_mm: null, satellite_available: false, updated: false,
  soil_water_estimate_mm: 100, uncertainty: 30, relative_available_water: 0.5,
  stress_level: "moderate", kalman_gain: null, innovation: null, weather_source: "open-meteo",
});

const scenario: EkfScenario = {
  crop: "tomato", display_name: "Tomato", soil_type: "loam", days: 2, auto_irrigate: false,
  parameters: { theta_fc_mm: 145, theta_wp_mm: 65, theta_max_mm: 190, irrigation_trigger_mm: 109, max_irrigation_mm_day: 18 },
  crop_parameters: { kc_initial: 0.6, kc_mid: 1.15, kc_late: 0.8, depletion_fraction_p: 0.45, root_depth_m: 1, default_ndvi: 0.72, notes: "", source_url: "" },
  history: [row(1, 0), row(2, 5)],
  final: row(2, 5),
};

describe("Estimator live view", () => {
  it("labels irrigation as recorded and sums only recorded water", () => {
    render(<ScenarioCard scenario={scenario} farmName="South Plot" />);
    expect(screen.getByText("Recorded irrigation")).toBeInTheDocument();
    expect(screen.getByText("5.00 mm")).toBeInTheDocument(); // not the 24 mm recommended
    expect(screen.getByRole("columnheader", { name: "Recorded" })).toBeInTheDocument();
  });

  it("keeps the demo labels", () => {
    render(<ScenarioCard scenario={scenario} />);
    expect(screen.getByText("Total irrigation")).toBeInTheDocument();
  });
});

describe("Estimator satellite note", () => {
  const withSatellite: EkfScenario = {
    ...scenario,
    satellite: {
      calibrated: false, r_min_mm2: 400, std_mm: 20,
      note: "Satellite soil water is estimated from NDMI with an uncalibrated linear conversion. It is a rough hint, trusted only to about ±20 mm.",
    },
  };

  it("marks satellite values as uncalibrated", () => {
    render(<ScenarioCard scenario={withSatellite} farmName="South Plot" />);
    expect(screen.getByText("Satellite: uncalibrated (±20 mm)")).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Sat. z*" })).toBeInTheDocument();
    expect(screen.getByText(/uncalibrated linear conversion/)).toBeInTheDocument();
  });

  it("shows no note when the backend doesn't send satellite info", () => {
    render(<ScenarioCard scenario={scenario} farmName="South Plot" />);
    expect(screen.queryByText(/uncalibrated/)).not.toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Sat. z" })).toBeInTheDocument();
  });
});
