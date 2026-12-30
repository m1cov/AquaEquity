"""
Build backend/app/utils/demo_fields.json from real OpenStreetMap farmland parcels.

Run once by hand (needs internet), from backend/:
    .venv/bin/python scripts/build_demo_fields.py [--cache PATH]
(--cache saves the Overpass response and reuses it on the next run.)

It asks the public Overpass API for `landuse=farmland` parcels in real farming
areas of North Macedonia, keeps the ones that look like single fields (0.4-40 ha,
4-8 corners, not too thin, away from towns), reduces each to the largest 4-corner
shape that fits inside it (the app stores 4 corners per field), and picks a few
neighbouring fields per demo farmer. Each field keeps its OSM way id, so it can be
checked at https://www.openstreetmap.org/way/<id>.

Data © OpenStreetMap contributors, ODbL 1.0.
"""
from __future__ import annotations

import itertools
import json
import math
import sys
import urllib.parse
import urllib.request
from pathlib import Path

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
USER_AGENT = "AquaField-demo-data-builder/1.0"
OUT = Path(__file__).resolve().parents[1] / "app" / "utils" / "demo_fields.json"

MK_BBOX = (40.85, 20.45, 42.37, 23.04)  # south, west, north, east

# Farming areas (south, west, north, east). Names match frontend/src/lib/regionCoords.ts.
# (Strumica Valley has almost no farmland mapped in OSM, so the lower Vardar
# valley around Gevgelija and Valandovo is used instead.)
REGIONS = {
    "Pelagonia": (41.08, 21.33, 41.25, 21.55),
    "Ovče Pole": (41.80, 21.88, 41.95, 22.10),
    "Vardar Valley": (41.10, 22.38, 41.32, 22.78),
    "Skopje Valley": (41.85, 21.40, 42.10, 21.78),
    "Kumanovo Region": (42.00, 21.52, 42.27, 21.98),
    "Bregalnica Region": (41.78, 22.12, 42.02, 22.62),
    "Polog": (41.68, 20.78, 42.12, 21.06),
}

# Farmers per region and fields per farmer (10 farmers in total).
PLAN = [
    ("Pelagonia", 4), ("Pelagonia", 3),
    ("Vardar Valley", 3), ("Vardar Valley", 2),
    # Tikveš farmland in OSM is mostly hillside vineyards, so it isn't used.
    ("Ovče Pole", 3), ("Skopje Valley", 3), ("Skopje Valley", 2),
    ("Kumanovo Region", 2), ("Bregalnica Region", 3), ("Polog", 2),
]

MIN_HA, MAX_HA = 0.4, 40.0   # Macedonian plots are small; Pelagonia's median is ~0.3 ha
MIN_SHARE_KEPT = 0.85        # the 4-corner shape must cover >= 85% of the parcel
MAX_ASPECT = 6.0             # longest / shortest side
MIN_ANGLE_DEG = 30.0         # no thin triangles
MIN_KM_FROM_SKOPJE = 9.0     # the capital's suburbs reach far
MIN_KM_FROM_CITY = 4.0
MIN_KM_FROM_TOWN = 1.5
MIN_KM_FROM_VILLAGE = 0.7    # not gardens inside a village
MAX_KM_BETWEEN_OWN_FIELDS = 6.0
M_PER_DEG_LAT = 111_320.0


CYRILLIC = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "ѓ": "gj", "е": "e", "ж": "zh", "з": "z",
    "ѕ": "dz", "и": "i", "ј": "j", "к": "k", "л": "l", "љ": "lj", "м": "m", "н": "n", "њ": "nj",
    "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "ќ": "kj", "у": "u", "ф": "f", "х": "h",
    "ц": "c", "ч": "ch", "џ": "dzh", "ш": "sh",
}


def latin(name: str) -> str:
    """Macedonian Cyrillic → Latin (simple transliteration)."""
    out = []
    for ch in name:
        low = ch.lower()
        t = CYRILLIC.get(low, ch)
        out.append(t.capitalize() if ch != low and t != ch else t)
    return "".join(out)


def overpass(query: str) -> dict:
    data = urllib.parse.urlencode({"data": query}).encode()
    req = urllib.request.Request(OVERPASS_URL, data=data, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=180) as resp:
        return json.loads(resp.read().decode())


def to_xy(lat: float, lon: float, lat0: float) -> tuple[float, float]:
    return lon * M_PER_DEG_LAT * math.cos(math.radians(lat0)), lat * M_PER_DEG_LAT


def km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat0 = (a[0] + b[0]) / 2
    ax, ay = to_xy(*a, lat0)
    bx, by = to_xy(*b, lat0)
    return math.hypot(ax - bx, ay - by) / 1000


def signed_area_m2(pts: list[tuple[float, float]]) -> float:
    """Shoelace on [lat, lon] points; negative = clockwise with north up."""
    lat0 = sum(p[0] for p in pts) / len(pts)
    xy = [to_xy(lat, lon, lat0) for lat, lon in pts]
    s = 0.0
    for i in range(len(xy)):
        x1, y1 = xy[i]
        x2, y2 = xy[(i + 1) % len(xy)]
        s += x1 * y2 - x2 * y1
    return s / 2


def is_convex(pts: list[tuple[float, float]]) -> bool:
    lat0 = sum(p[0] for p in pts) / len(pts)
    xy = [to_xy(lat, lon, lat0) for lat, lon in pts]
    signs = set()
    for i in range(4):
        (x1, y1), (x2, y2), (x3, y3) = xy[i], xy[(i + 1) % 4], xy[(i + 2) % 4]
        cross = (x2 - x1) * (y3 - y2) - (y2 - y1) * (x3 - x2)
        signs.add(cross > 0)
    return len(signs) == 1


def min_angle_deg(pts: list[tuple[float, float]]) -> float:
    lat0 = sum(p[0] for p in pts) / len(pts)
    xy = [to_xy(lat, lon, lat0) for lat, lon in pts]
    angles = []
    for i in range(4):
        (ax, ay), (bx, by), (cx, cy) = xy[i - 1], xy[i], xy[(i + 1) % 4]
        v1, v2 = (ax - bx, ay - by), (cx - bx, cy - by)
        cos = (v1[0] * v2[0] + v1[1] * v2[1]) / (math.hypot(*v1) * math.hypot(*v2))
        angles.append(math.degrees(math.acos(max(-1.0, min(1.0, cos)))))
    return min(angles)


def aspect(pts: list[tuple[float, float]]) -> float:
    sides = [km(pts[i], pts[(i + 1) % 4]) for i in range(4)]
    return max(sides) / max(min(sides), 1e-9)


def overlaps(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> bool:
    """Separating axis test for two convex quads. OSM neighbours sometimes overlap a little."""
    lat0 = (sum(p[0] for p in a) + sum(p[0] for p in b)) / 8
    xy = lambda q: [to_xy(lat, lon, lat0) for lat, lon in q]
    pa, pb = xy(a), xy(b)
    for poly in (pa, pb):
        for i in range(4):
            (x1, y1), (x2, y2) = poly[i], poly[(i + 1) % 4]
            nx, ny = y2 - y1, x1 - x2
            proj_a = [nx * x + ny * y for x, y in pa]
            proj_b = [nx * x + ny * y for x, y in pb]
            if max(proj_a) <= min(proj_b) or max(proj_b) <= min(proj_a):
                return False
    return True


def largest_inner_quad(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """The 4 parcel corners (in order) that enclose the most area; lies inside a convex parcel."""
    return max(
        ([pts[i] for i in combo] for combo in itertools.combinations(range(len(pts)), 4)),
        key=lambda q: abs(signed_area_m2(q)),
    )


def corners(pts: list[tuple[float, float]]) -> dict:
    """Clockwise, starting at the north-west-most corner: TL, TR, BR, BL (X = lat, Y = lon)."""
    if signed_area_m2(pts) > 0:
        pts = pts[::-1]
    start = max(range(4), key=lambda i: pts[i][0] - pts[i][1])
    tl, tr, br, bl = (pts[(start + k) % 4] for k in range(4))
    r = lambda v: round(v, 7)
    return {
        "top_left_x": r(tl[0]), "top_left_y": r(tl[1]),
        "top_right_x": r(tr[0]), "top_right_y": r(tr[1]),
        "bottom_right_x": r(br[0]), "bottom_right_y": r(br[1]),
        "bottom_left_x": r(bl[0]), "bottom_left_y": r(bl[1]),
    }


def main() -> int:
    # Only inside North Macedonia's border (the region boxes cross into Greece,
    # Serbia and Kosovo).
    parcels_q = "".join(
        f'way["landuse"="farmland"](area.mk)({s},{w},{n},{e});' for s, w, n, e in REGIONS.values()
    )
    query = (
        "[out:json][timeout:170];"
        'area["ISO3166-1"="MK"]["admin_level"="2"]->.mk;'
        f"({parcels_q})->.fields;"
        'node["place"~"^(city|town|village)$"](area.mk)->.places;'
        ".fields out geom;.places out;"
    )
    cache = Path(sys.argv[sys.argv.index("--cache") + 1]) if "--cache" in sys.argv else None
    if cache and cache.exists():
        data = json.loads(cache.read_text())
    else:
        print("Querying Overpass...", file=sys.stderr)
        data = overpass(query)
        if cache:
            cache.write_text(json.dumps(data))

    cities, towns, villages = [], [], []
    candidates = []
    for el in data["elements"]:
        if el["type"] == "node":
            p = (el["lat"], el["lon"])
            tags = el.get("tags", {})
            name = tags.get("name:en") or tags.get("name:mk-Latn") or latin(tags.get("name", ""))
            kind = el["tags"]["place"]
            (cities if kind == "city" else towns if kind == "town" else villages).append((p, name))
        elif el["type"] == "way" and 5 <= len(el.get("geometry", [])) <= 9:
            g = el["geometry"]
            if (g[0]["lat"], g[0]["lon"]) != (g[-1]["lat"], g[-1]["lon"]):
                continue
            parcel = [(q["lat"], q["lon"]) for q in g[:-1]]
            parcel_ha = abs(signed_area_m2(parcel)) / 10_000
            if not (MIN_HA <= parcel_ha <= MAX_HA):
                continue
            pts = largest_inner_quad(parcel)
            ha = abs(signed_area_m2(pts)) / 10_000
            if (ha / parcel_ha < MIN_SHARE_KEPT or not is_convex(pts)
                    or aspect(pts) > MAX_ASPECT or min_angle_deg(pts) < MIN_ANGLE_DEG):
                continue
            centre = (sum(p[0] for p in pts) / 4, sum(p[1] for p in pts) / 4)
            candidates.append({"osm_way_id": el["id"], "pts": pts, "ha": ha, "centre": centre})

    def far_from_towns(c):
        return (
            all(km(c, p) >= (MIN_KM_FROM_SKOPJE if n == "Skopje" else MIN_KM_FROM_CITY) for p, n in cities)
            and all(km(c, p) >= MIN_KM_FROM_TOWN for p, _ in towns)
            and all(km(c, p) >= MIN_KM_FROM_VILLAGE for p, _ in villages)
        )

    def region_of(c):
        for name, (s, w, n, e) in REGIONS.items():
            if s <= c[0] <= n and w <= c[1] <= e:
                return name
        return None

    def nearest_village(c):
        return min(villages, key=lambda v: km(c, v[0]))[1] if villages else ""

    by_region: dict[str, list] = {r: [] for r in REGIONS}
    for c in candidates:
        r = region_of(c["centre"])
        if r and far_from_towns(c["centre"]):
            by_region[r].append(c)
    for r, items in by_region.items():
        print(f"  {r}: {len(items)} candidate parcels", file=sys.stderr)

    used: set[int] = set()
    chosen: list[list[tuple[float, float]]] = []
    farmers = []
    for region, count in PLAN:
        pool = [
            c for c in by_region[region]
            if c["osm_way_id"] not in used and not any(overlaps(c["pts"], q) for q in chosen)
        ]
        # Start from the parcel with the most close neighbours, then take its nearest ones.
        best = None
        for seed in sorted(pool, key=lambda c: -c["ha"]):
            near = sorted(
                (c for c in pool if c is not seed and km(seed["centre"], c["centre"]) <= MAX_KM_BETWEEN_OWN_FIELDS),
                key=lambda c: km(seed["centre"], c["centre"]),
            )
            group = [seed]
            for c in near:
                if len(group) == count:
                    break
                if not any(overlaps(c["pts"], g["pts"]) for g in group):
                    group.append(c)
            if len(group) == count:
                best = group
                break
        if best is None:
            print(f"Not enough parcels in {region}", file=sys.stderr)
            return 1
        for c in best:
            used.add(c["osm_way_id"])
            chosen.append(c["pts"])
        farmers.append({
            "region": region,
            "fields": [
                {
                    "osm_way_id": c["osm_way_id"],
                    "size_ha": round(c["ha"], 2),
                    "latitude": round(c["centre"][0], 6),
                    "longitude": round(c["centre"][1], 6),
                    "near_village": nearest_village(c["centre"]),
                    **corners(c["pts"]),
                }
                for c in best
            ],
        })

    OUT.write_text(json.dumps({
        "source": "OpenStreetMap landuse=farmland parcels via Overpass API",
        "license": "Data © OpenStreetMap contributors, ODbL 1.0 (https://www.openstreetmap.org/copyright)",
        "farmers": farmers,
    }, ensure_ascii=False, indent=2) + "\n")
    total = sum(len(f["fields"]) for f in farmers)
    print(f"Wrote {total} fields for {len(farmers)} farmers to {OUT}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
