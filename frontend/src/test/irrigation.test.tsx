import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { FarmCard } from "@/components/FarmCard";
import { lastIrrigationByFarm, localDateString, needsIrrigationRecord } from "@/lib/irrigation";
import { saveAuth } from "@/lib/authStorage";
import type { EnrichedFarm } from "@/hooks/useFarmData";

// recharts' ResponsiveContainer needs ResizeObserver, which jsdom doesn't have.
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
vi.stubGlobal("ResizeObserver", ResizeObserverStub);

const FARM: EnrichedFarm = {
  id: "farm-1", user_id: "u-1", name: "South Plot", region: "Skopje", owner_name: "Ana P",
  size_ha: 2, latitude: 41.99, longitude: 21.43, water_quota_liters: 50000,
  crop_name: "tomato", soil_type: "loam",
  ndvi: 0.6, soilMoisture: 40, stress: "healthy", recommendedLiters: 0,
  windowStart: "04:00", windowEnd: "04:30", history: [], lastReadingAt: null,
};

function renderCard(props: Partial<Parameters<typeof FarmCard>[0]> = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <FarmCard farm={FARM} {...props} />
    </QueryClientProvider>,
  );
}

describe("irrigation helpers", () => {
  it("needs a record when nothing was recorded or the last record is older than 7 days", () => {
    expect(needsIrrigationRecord(null, "2026-12-29")).toBe(true);
    expect(needsIrrigationRecord("2026-12-23", "2026-12-29")).toBe(false); // 7th day back
    expect(needsIrrigationRecord("2026-12-22", "2026-12-29")).toBe(true);  // 8 days ago
    expect(needsIrrigationRecord("2026-12-29", "2026-12-29")).toBe(false);
    expect(needsIrrigationRecord("2026-12-31", "2027-01-03")).toBe(false); // across new year
  });

  it("finds the newest date per farm", () => {
    const last = lastIrrigationByFarm([
      { farm_id: "a", date: "2026-12-01" },
      { farm_id: "a", date: "2026-12-20" },
      { farm_id: "b", date: "2026-11-05" },
    ]);
    expect(last.get("a")).toBe("2026-12-20");
    expect(last.get("b")).toBe("2026-11-05");
  });
});

describe("FarmCard irrigation", () => {
  it("shows the note and button on own farms with no records", () => {
    renderCard({ canRecordIrrigation: true, lastIrrigationDate: null });
    expect(screen.getByRole("note")).toHaveTextContent("No irrigation recorded in the last 7 days");
    expect(screen.getByRole("button", { name: /record irrigation/i })).toBeInTheDocument();
  });

  it("hides the note when irrigation was recorded recently", () => {
    renderCard({ canRecordIrrigation: true, lastIrrigationDate: localDateString() });
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
  });

  it("shows neither for farms the user can't record on", () => {
    renderCard();
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /record irrigation/i })).not.toBeInTheDocument();
  });
});

describe("RecordIrrigationDialog", () => {
  const fetchMock = vi.fn();
  beforeEach(() => {
    localStorage.clear();
    saveAuth({ token: "tok", user: { id: "u-1", email: "a@b.c", username: "ana", first_name: "Ana", last_name: "P" } });
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.stubGlobal("ResizeObserver", ResizeObserverStub);
  });

  it("sends the farm, date and liters with the login token", async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({
      id: "e1", farm_id: "farm-1", date: "2026-12-29", amount_liters: 20000, amount_mm: 1,
      note: null, created_at: "2026-12-29T10:00:00", used_on_date_liters: 20000,
      quota_liters: 50000, over_quota: false,
    }), { status: 201, headers: { "Content-Type": "application/json" } }));

    renderCard({ canRecordIrrigation: true, lastIrrigationDate: null });
    fireEvent.click(screen.getByRole("button", { name: /record irrigation/i }));
    fireEvent.change(await screen.findByLabelText(/water applied/i), { target: { value: "20000" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toMatch(/\/irrigate\/$/);
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer tok");
    expect(JSON.parse(init.body)).toEqual({ farm_id: "farm-1", date: localDateString(), amount_liters: 20000 });
  });

  it("does not send when liters are missing", async () => {
    renderCard({ canRecordIrrigation: true, lastIrrigationDate: null });
    fireEvent.click(screen.getByRole("button", { name: /record irrigation/i }));
    fireEvent.click(await screen.findByRole("button", { name: "Save" }));
    expect(await screen.findByText(/enter liters above 0/i)).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
