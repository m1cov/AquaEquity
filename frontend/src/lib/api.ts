import type { AlertRow, Farm, FarmReading } from "@/hooks/useFarmData";
import { clearAuth, loadAuth, type AuthUser } from "@/lib/authStorage";

const API_BASE_URL =
  (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/$/, "") ??
  "http://localhost:8000";

class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

/** Turn FastAPI's `detail` (a string, or a list of validation errors) into one message. */
function detailToMessage(detail: unknown): string | null {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && detail.length > 0) {
    const first = detail[0] as { msg?: unknown; loc?: unknown };
    const field = Array.isArray(first.loc) ? first.loc[first.loc.length - 1] : null;
    if (typeof first.msg === "string") return field ? `${field}: ${first.msg}` : first.msg;
  }
  return detail != null ? JSON.stringify(detail) : null;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const url = `${API_BASE_URL}${path.startsWith("/") ? path : `/${path}`}`;
  const auth = loadAuth();
  const res = await fetch(url, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(auth ? { Authorization: `Bearer ${auth.token}` } : {}),
      ...(init?.headers ?? {}),
    },
  });

  // Token expired or invalid: log out. (A failed login has no token, so it's not affected.)
  if (res.status === 401 && auth) clearAuth();

  if (!res.ok) {
    let message = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      message = detailToMessage(body?.detail) ?? message;
    } catch {
      // ignore parse errors; fall back to status text
    }
    throw new ApiError(res.status, message);
  }

  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const api = {
  // ---------- Farms ----------
  listFarms: () => request<Farm[]>("/farms/"),
  listAllReadings: () => request<FarmReading[]>("/farms/readings/all"),
  refreshFarms: () =>
    request<{ refreshed_farms: number; new_readings: number; new_alerts: number }>(
      "/farms/refresh",
      { method: "POST" },
    ),

  /** Needs login. The server sets the owner from the token. */
  createFarm: (data: {
    name: string;
    region: string;
    size_ha: number;
    latitude: number;
    longitude: number;
    water_quota_liters: number;
    crop_name: string;
    soil_type: string;
    top_left_x?: number;
    top_left_y?: number;
    top_right_x?: number;
    top_right_y?: number;
    bottom_left_x?: number;
    bottom_left_y?: number;
    bottom_right_x?: number;
    bottom_right_y?: number;
  }) => request<Farm>("/farms/", { method: "POST", body: JSON.stringify(data) }),

  // ---------- Alerts ----------
  listAlerts: () => request<AlertRow[]>("/alerts/?limit=100"),
  sendAlert: (payload: {
    farm_id: string | null;
    message: string;
    severity?: "info" | "warning" | "critical";
    channel?: string;
  }) =>
    request<AlertRow>("/alerts/send", {
      method: "POST",
      body: JSON.stringify({
        channel: "sms",
        status: "simulated",
        ...payload,
      }),
    }),

  // ---------- Irrigation (recorded by the farmer; needs login) ----------
  recordIrrigation: (data: { farm_id: string; amount_liters: number; date?: string; note?: string }) =>
    request<IrrigationEventCreated>("/irrigate/", { method: "POST", body: JSON.stringify(data) }),
  listIrrigation: ({ farmId, days = 30 }: { farmId?: string; days?: number } = {}) => {
    const params = new URLSearchParams({ days: String(days) });
    if (farmId) params.set("farm_id", farmId);
    return request<IrrigationEvent[]>(`/irrigate/?${params.toString()}`);
  },
  deleteIrrigation: (eventId: string) =>
    request<void>(`/irrigate/events/${eventId}`, { method: "DELETE" }),

  // ---------- Estimator (EKF) ----------
  getEkfDemo: ({ days = 10, soilType = "loam" }: { days?: number; soilType?: string } = {}) => {
    const params = new URLSearchParams({ days: String(days), soil_type: soilType });
    return request<EkfDemoResponse>(`/estimates/demo?${params.toString()}`);
  },
  getLiveFarmEstimate: (farmId: string, days = 10) =>
    request<LiveFarmScenario>(`/estimates/farm/${farmId}/live?days=${days}`),
  listSoilTypes: () => request<{ soil_types: string[] }>("/estimates/soil-types/list"),
  listCrops: () => request<{ default_crop_keys: string[]; crops: EkfCrop[] }>("/estimates/crops/list"),
};

export { ApiError, API_BASE_URL };

// ---------- Auth (FastAPI: users table + JWT login tokens) ----------
export interface TokenResponse {
  access_token: string;
  token_type: "bearer";
  user: AuthUser;
}

export const authApi = {
  login: (email: string, password: string) =>
    request<TokenResponse>("/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),

  register: (data: {
    first_name: string;
    last_name: string;
    email: string;
    username: string;
    password: string;
    phone_number: string;
  }) => request<TokenResponse>("/auth/register", { method: "POST", body: JSON.stringify(data) }),

  me: () => request<AuthUser>("/auth/me"),
};

// ---------- Types for irrigation ----------
export interface IrrigationEvent {
  id: string;
  farm_id: string;
  /** YYYY-MM-DD */
  date: string;
  amount_liters: number;
  amount_mm: number;
  note: string | null;
  created_at: string;
}

export interface IrrigationEventCreated extends IrrigationEvent {
  used_on_date_liters: number;
  quota_liters: number;
  over_quota: boolean;
}

// ---------- Types for EKF demo ----------
export interface EkfDayRow {
  day: number;
  crop: string;
  display_name: string;
  soil_type: string;
  rain_mm: number;
  ndvi: number;
  et0_mm: number;
  et0_std_mm: number;
  /** Live mode: irrigation the farmer recorded. Demo: the simulated irrigation. */
  irrigation_mm: number;
  /** Live mode only: what the rule recommended that day (not assumed applied). */
  recommended_irrigation_mm?: number;
  x_pred_mm: number;
  P_pred: number;
  measurement_mm: number | null;
  moisture_std_mm: number | null;
  satellite_available: boolean;
  updated: boolean;
  soil_water_estimate_mm: number;
  uncertainty: number;
  relative_available_water: number;
  stress_level: "low" | "moderate" | "high" | "critical";
  kalman_gain: number | null;
  innovation: number | null;
  /** ISO date string — present only in live mode */
  date?: string;
  /** "open-meteo" | "fallback" — present only in live mode */
  weather_source?: string;
}

/** How far satellite soil-water values can be trusted (they're not calibrated yet). */
export interface SatelliteInfo {
  calibrated: boolean;
  r_min_mm2: number;
  std_mm: number;
  note: string;
}

export interface EkfScenario {
  /** Present on responses from the current backend. */
  satellite?: SatelliteInfo;
  crop: string;
  display_name: string;
  soil_type: string;
  days: number;
  auto_irrigate: boolean;
  parameters: {
    theta_fc_mm: number;
    theta_wp_mm: number;
    theta_max_mm: number;
    irrigation_trigger_mm: number;
    max_irrigation_mm_day: number;
  };
  crop_parameters: {
    kc_initial: number;
    kc_mid: number;
    kc_late: number;
    depletion_fraction_p: number;
    root_depth_m: number;
    default_ndvi: number;
    notes: string;
    source_url: string;
  };
  history: EkfDayRow[];
  final: EkfDayRow | null;
}

export interface EkfDemoResponse {
  title: string;
  unit_note: string;
  weather_assumption: string;
  method_note: string;
  available_crops: EkfCrop[];
  available_soil_types: string[];
  measurement_days: number[];
  satellite?: SatelliteInfo;
  scenarios: EkfScenario[];
}

export interface LiveFarmScenario extends EkfScenario {
  farm_id: string;
  farm_name: string;
}

export interface EkfCrop {
  key: string;
  display_name: string;
  kc_initial: number;
  kc_mid: number;
  kc_late: number;
  depletion_fraction_p: number;
  root_depth_m: number;
  default_ndvi: number;
  notes: string;
  source_url: string;
}
