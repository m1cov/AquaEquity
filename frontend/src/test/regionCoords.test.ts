import { describe, expect, it } from "vitest";
import { REGION_COORDS, regionCoord } from "@/lib/regionCoords";

describe("region coordinates", () => {
  it("are all inside North Macedonia", () => {
    for (const { lat, lon } of Object.values(REGION_COORDS)) {
      expect(lat).toBeGreaterThan(40.85);
      expect(lat).toBeLessThan(42.37);
      expect(lon).toBeGreaterThan(20.45);
      expect(lon).toBeLessThan(23.04);
    }
  });

  it("puts the Vardar Valley at the Gevgelija–Valandovo plain, not at Tikveš", () => {
    const vardar = regionCoord("Vardar Valley");
    expect(vardar.lat).toBeCloseTo(41.22, 1);
    expect(vardar).not.toEqual(regionCoord("Tikveš"));
  });
});
