#!/usr/bin/env python3
"""Precompute bicycle routes from the home base to every district store.

Routes come from BRouter (https://brouter.de), using the two Florida profiles
in tools/profiles/, which are uploaded to BRouter at build time:

    balanced  (florida-balanced) - sidewalks allowed and fairly priced
    quiet     (florida-calm)     - sidewalks and paths strongly preferred

The stock BRouter profiles are unusable here: they refuse any footway without an
explicit bicycle tag, which is ~98% of the local sidewalk network, and answer by
routing riders onto US-192. See tools/make_profiles.py.

For each route we keep the geometry, distance, climb, BRouter's own duration,
a turn-by-turn instruction list, and a breakdown of how many metres are spent
on each class of road. That last one matters here: a route that saves five
minutes by putting you on a 55 mph trunk road is not actually a better route.

Output is split so the app stays quick on a phone: data/routes-index.json holds
distances, durations and the road mix for every store (small, always loaded),
while data/routes/<store>.json holds that store's geometry and turn list and is
fetched only when the store is opened.

Routes never cut through parks, which may be closed when you ride: each route
is checked against OpenStreetMap park outlines, any path it uses inside one gets
a BRouter no-go point, and it is planned again. The points go to
data/avoid.json for the app's live re-routes. Needs the street tiles cached by
tools/build_streets.py (for "is this path beside a public road?").

Usage:
    python3 tools/build_routes.py              # all district stores
    python3 tools/build_routes.py --fresh-nogos  # rediscover the park paths to block
    python3 tools/build_routes.py --resume     # continue an interrupted run
    python3 tools/build_routes.py --refs 1607 1431
"""
import argparse
import json
import math
import pathlib
import sys
import time
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
CACHE = ROOT / "tools" / ".cache"

BROUTER = "https://brouter.de/brouter"
PROFILE_DIR = ROOT / "tools" / "profiles"

# Our own profiles, uploaded to BRouter at build time. See tools/make_profiles.py
# for why the stock ones are unusable here: they forbid untagged footways, which
# is most of the sidewalk network in Osceola County.
PROFILES = {"balanced": "florida-balanced", "quiet": "florida-calm"}

# Be a good citizen on a free public routing service.
REQUEST_DELAY_S = 1.5

# BRouter voice-hint command IDs -> (verb, short code)
COMMANDS = {
    1: ("Continue straight", "straight"),
    2: ("Turn left", "left"),
    3: ("Bear left", "slight-left"),
    4: ("Sharp left", "sharp-left"),
    5: ("Turn right", "right"),
    6: ("Bear right", "slight-right"),
    7: ("Sharp right", "sharp-right"),
    8: ("Keep left", "slight-left"),
    9: ("Keep right", "slight-right"),
    10: ("Make a U-turn", "uturn"),
    11: ("Make a U-turn", "uturn"),
    12: ("Leave the route", "straight"),
    13: ("Enter the roundabout", "roundabout"),
    14: ("Enter the roundabout", "roundabout"),
    15: ("Head toward the destination", "straight"),
}

# How each OSM highway class rides on a bike. Florida arterials are genuinely
# dangerous, so they get called out rather than silently folded into the total.
ROAD_CLASSES = {
    "cycleway": ("Bike path", "great"),
    "path": ("Path", "great"),
    "footway": ("Sidewalk", "good"),
    "pedestrian": ("Pedestrian street", "good"),
    "track": ("Track", "good"),
    "living_street": ("Living street", "great"),
    "residential": ("Residential street", "great"),
    "service": ("Service road / parking aisle", "good"),
    "unclassified": ("Minor road", "good"),
    "tertiary": ("Tertiary road", "ok"),
    "tertiary_link": ("Tertiary road", "ok"),
    "secondary": ("Secondary road", "busy"),
    "secondary_link": ("Secondary road", "busy"),
    "primary": ("Major arterial", "busy"),
    "primary_link": ("Major arterial", "busy"),
    "trunk": ("Highway (trunk)", "avoid"),
    "trunk_link": ("Highway ramp", "avoid"),
    "motorway": ("Interstate", "avoid"),
    "motorway_link": ("Interstate ramp", "avoid"),
    "steps": ("Steps", "ok"),
}


SIDEWALK_YES = {"both", "left", "right", "yes", "separate"}


def classify(tags):
    """(label, rating) for one way, from its BRouter WayTags.

    A road mapped with a sidewalk is ridden on that sidewalk (the profiles price
    it that way), so it is labelled and coloured as one. A footway that is not
    a sidewalk or crossing is a footpath: often a park or canal trail.
    """
    hw = tags.get("highway", "unknown")
    if hw == "footway":
        if tags.get("footway") in ("sidewalk", "crossing"):
            return ("Sidewalk", "good")
        return ("Footpath", "good")
    sidewalk = {tags.get(k) for k in ("sidewalk", "sidewalk:both",
                                      "sidewalk:left", "sidewalk:right")}
    if sidewalk & SIDEWALK_YES and hw in ROAD_WITH_SIDEWALK:
        return ("Sidewalk", "good")
    return ROAD_CLASSES.get(hw, (hw.replace("_", " ").title(), "ok"))


ROAD_WITH_SIDEWALK = {
    "trunk", "trunk_link", "primary", "primary_link", "secondary", "secondary_link",
    "tertiary", "tertiary_link", "unclassified", "residential", "living_street",
}


def haversine_m(a, b):
    r = 6371008.8
    p1, p2 = math.radians(a[1]), math.radians(b[1])
    dp = p2 - p1
    dl = math.radians(b[0] - a[0])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def get_json(url, timeout=90, tries=4):
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "PublixBikeCommuter/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as fh:
                return json.load(fh)
        except Exception as exc:  # noqa: BLE001 - retry any transport failure
            last = exc
            print(f"    attempt {attempt + 1} failed: {exc}", file=sys.stderr)
            time.sleep(2 ** attempt)
    raise RuntimeError(f"request failed after {tries} tries: {last}")


def upload_profiles():
    """Register our .brf files with BRouter and return {label: profile id}."""
    ids = {}
    for label, name in PROFILES.items():
        path = PROFILE_DIR / f"{name}.brf"
        if not path.exists():
            raise SystemExit(f"missing {path}; run tools/make_profiles.py first")
        req = urllib.request.Request(
            f"{BROUTER}/profile", data=path.read_bytes(),
            headers={"User-Agent": "PublixBikeCommuter/1.0",
                     "Content-Type": "text/plain"})
        with urllib.request.urlopen(req, timeout=60) as fh:
            doc = json.load(fh)
        pid = doc.get("profileid")
        if not pid:
            raise SystemExit(f"BRouter rejected {name}: {doc}")
        ids[label] = pid
        print(f"  {label:8} {name} -> {pid}")
    return ids


def brouter(start, dest, profile, nogos=()):
    params = {
        "lonlats": f"{start[1]},{start[0]}|{dest[1]},{dest[0]}",
        "profile": profile,
        "alternativeidx": 0,
        "format": "geojson",
        "timode": 2,
    }
    if nogos:
        params["nogos"] = "|".join(f"{lon},{lat},{r}" for lon, lat, r in nogos)
    return get_json(f"{BROUTER}?{urllib.parse.urlencode(params)}")


# ------------------------------------------------------------------- parks

# Parks close, often at dusk, and their trails are not public rights of way, so
# a route that cuts through one may not exist when you ride. Every route is
# checked against OpenStreetMap's park boundaries; any path it takes inside a
# park, away from public roads (a sidewalk along a road that crosses a park is
# fine), gets a BRouter "no-go" point, and the route is planned again. The
# no-go list is saved to data/avoid.json so the app's live re-routes use it too.
PARK_FILTER = [
    '["leisure"~"^(park|nature_reserve|garden)$"]',
    '["boundary"~"^(protected_area|national_park)$"]',
    '["tourism"~"^(theme_park|zoo)$"]',
]
OFFROAD = {"footway", "path", "cycleway", "track", "bridleway", "pedestrian",
           "service", "steps"}
PUBLIC_ROADS = {"motorway", "trunk", "primary", "secondary", "tertiary", "unclassified",
                "residential", "living_street", "trunk_link", "primary_link",
                "secondary_link", "tertiary_link"}
ROAD_CLEAR_M = 30     # paths closer than this to a public road are sidepaths
NOGO_RADIUS_M = 8
OVERPASS = [
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]


def fetch_parks(bbox):
    """Park outlines as {name, segs, bbox}; even-odd over all ring segments."""
    cache = CACHE / ("parks3_%.2f_%.2f_%.2f_%.2f.json" % bbox)
    if cache.exists():
        return json.load(open(cache))
    bb = "%f,%f,%f,%f" % bbox
    parts = "".join(f"way{f}({bb});relation{f}({bb});" for f in PARK_FILTER)
    body = urllib.parse.urlencode(
        {"data": f"[out:json][timeout:180];({parts});out geom;"}).encode()
    raw = None
    for attempt in range(4):
        for endpoint in OVERPASS:
            try:
                req = urllib.request.Request(
                    endpoint, data=body, headers={"User-Agent": "PublixBikeCommuter/1.0"})
                with urllib.request.urlopen(req, timeout=240) as fh:
                    raw = json.load(fh)
                break
            except Exception as exc:  # noqa: BLE001 - try the next mirror
                print(f"    parks from {endpoint.split('/')[2]}: {exc}", file=sys.stderr)
        if raw:
            break
        time.sleep(10 * (attempt + 1))
    if raw is None:
        raise SystemExit("could not fetch park outlines from Overpass; re-run later")
    parks = []
    for el in raw.get("elements", []):
        rings = []
        if el["type"] == "way" and el.get("geometry"):
            rings.append(el["geometry"])
        for mem in el.get("members", []):
            if mem.get("type") == "way" and mem.get("geometry"):
                rings.append(mem["geometry"])
        segs = []
        for ring in rings:
            pts = [(p["lon"], p["lat"]) for p in ring]
            segs += [(a[0], a[1], b[0], b[1]) for a, b in zip(pts, pts[1:])]
        if not segs:
            continue
        xs = [c for sg in segs for c in (sg[0], sg[2])]
        ys = [c for sg in segs for c in (sg[1], sg[3])]
        tags = el.get("tags", {})
        parks.append({"name": tags.get("name"),
                      "kind": (tags["tourism"] if tags.get("tourism") in ("theme_park", "zoo")
                               else tags.get("leisure") or tags.get("boundary")),
                      "bbox": [min(xs), min(ys), max(xs), max(ys)], "segs": segs})
    cache.write_text(json.dumps(parks))
    return parks


def in_park(parks, lon, lat):
    for park in parks:
        x0, y0, x1, y1 = park["bbox"]
        if not (x0 <= lon <= x1 and y0 <= lat <= y1):
            continue
        inside = False
        for ax, ay, bx, by in park["segs"]:
            if (ay > lat) != (by > lat):
                if lon < ax + (lat - ay) * (bx - ax) / (by - ay):
                    inside = not inside
        if inside:
            return park
    return None


class PublicRoads:
    """Public road geometry from the street-name tiles (build_streets.py)."""

    CELL = 0.002

    def __init__(self):
        self.cells = {}
        for f in sorted(CACHE.glob("streets_*.json")):
            for way in json.load(open(f)):
                if way.get("hw") not in PUBLIC_ROADS:
                    continue
                pts = way["geom"]
                for a, b in zip(pts, pts[1:]):
                    for key in {(math.floor(a[0] / self.CELL), math.floor(a[1] / self.CELL)),
                                (math.floor(b[0] / self.CELL), math.floor(b[1] / self.CELL))}:
                        self.cells.setdefault(key, []).append((a, b))
        if not self.cells:
            raise SystemExit("no street tiles cached; run tools/build_streets.py first")

    def near(self, lon, lat, max_m):
        cx, cy = math.floor(lon / self.CELL), math.floor(lat / self.CELL)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for a, b in self.cells.get((cx + dx, cy + dy), ()):
                    if RoadIndex._point_seg_m((lon, lat), a, b) < max_m:
                        return True
        return False


# Planned routes are checked and re-planned above, but the app also re-routes
# live from wherever the rider is, and a park the planned routes never touched
# can still look like a shortcut from there. So every path inside a sizeable
# park near home and near a route is blocked outright as well, nearest home
# first, up to a cap that keeps each live request a sensible size (BRouter
# takes 500+ points; 450 leaves room for the route-found ones).
BLOCK_RADIUS_KM = 15        # bike-commuting range from home
BLOCK_MIN_PARK_M = 300      # smaller parks are not useful shortcuts
BLOCK_SPACING_M = 100       # a no-go point every this far along a park path
BLOCK_CAP = 450
PATH_TILE = 0.05


def fetch_paths_tile(box):
    """Off-road ways in one tile, cached like the street tiles."""
    cache = CACHE / ("paths_%.2f_%.2f_%.2f_%.2f.json" % box)
    if cache.exists():
        return json.load(open(cache))
    hw = "|".join(sorted(OFFROAD))
    body = urllib.parse.urlencode({"data": (
        "[out:json][timeout:120];"
        f'way["highway"~"^({hw})$"]({box[0]},{box[1]},{box[2]},{box[3]});out tags geom;')}).encode()
    for attempt in range(4):
        for endpoint in OVERPASS:
            try:
                req = urllib.request.Request(
                    endpoint, data=body, headers={"User-Agent": "PublixBikeCommuter/1.0"})
                with urllib.request.urlopen(req, timeout=150) as fh:
                    raw = json.load(fh)
                ways = [[(p["lon"], p["lat"]) for p in el["geometry"]]
                        for el in raw.get("elements", []) if el.get("geometry")]
                cache.write_text(json.dumps(ways))
                return ways
            except Exception as exc:  # noqa: BLE001 - try the next mirror
                print(f"    paths from {endpoint.split('/')[2]}: {exc}", file=sys.stderr)
                time.sleep(2)
        time.sleep(8 * (attempt + 1))
    raise SystemExit("could not fetch park paths from Overpass; re-run later")


def park_path_blocks(parks, roads, home, route_dir):
    """No-go points along every path inside sizeable parks near home and routes."""
    cell = 0.005
    cells = set()
    for f in route_dir.glob("*.json"):
        for route in json.load(open(f)).values():
            for seg in route.get("segments", []):
                for lon, lat in seg["coords"]:
                    cells.add((math.floor(lon / cell), math.floor(lat / cell)))
    near_route = {(x + dx, y + dy) for x, y in cells for dx in (-1, 0, 1) for dy in (-1, 0, 1)}
    hlat, hlon = home
    dlat = BLOCK_RADIUS_KM / 110.54
    dlon = BLOCK_RADIUS_KM / (111.32 * math.cos(math.radians(hlat)))
    chosen = []
    for park in parks:
        x0, y0, x1, y1 = park["bbox"]
        if haversine_m((x0, y0), (x1, y1)) < BLOCK_MIN_PARK_M:
            continue
        # Theme parks and zoos are gated campuses whose paths are private
        # anyway (and planned routes are still checked against them); spend
        # the budget on parks with public trails that close at night.
        if park.get("kind") in ("theme_park", "zoo"):
            continue
        if x1 < hlon - dlon or x0 > hlon + dlon or y1 < hlat - dlat or y0 > hlat + dlat:
            continue
        if any((math.floor(a / cell), math.floor(b / cell)) in near_route
               for a, b, _, _ in park["segs"]):
            chosen.append(park)
    print(f"  {len(chosen)} sizeable parks within {BLOCK_RADIUS_KM} km of home and near a route")

    lo_lat = math.floor((hlat - dlat) / PATH_TILE) * PATH_TILE
    lo_lon = math.floor((hlon - dlon) / PATH_TILE) * PATH_TILE
    points, seen = [], set()
    lat = lo_lat
    while lat < hlat + dlat:
        lon = lo_lon
        while lon < hlon + dlon:
            box = (round(lat, 2), round(lon, 2), round(lat + PATH_TILE, 2), round(lon + PATH_TILE, 2))
            if any(not (p["bbox"][2] < box[1] or p["bbox"][0] > box[3] or
                        p["bbox"][3] < box[0] or p["bbox"][1] > box[2]) for p in chosen):
                for way in fetch_paths_tile(box):
                    last = None
                    for k in range(len(way)):
                        a = way[k]
                        b = way[k + 1] if k + 1 < len(way) else a
                        n = max(1, int(haversine_m(a, b) // 20))
                        for j in range(n):
                            q = (a[0] + (b[0] - a[0]) * j / n, a[1] + (b[1] - a[1]) * j / n)
                            if last is not None and haversine_m(last, q) < BLOCK_SPACING_M:
                                continue
                            park = in_park(chosen, *q)
                            if not park or roads.near(q[0], q[1], ROAD_CLEAR_M):
                                continue
                            key = (round(q[0], 4), round(q[1], 4))
                            if key in seen:
                                continue
                            seen.add(key)
                            last = q
                            points.append((haversine_m((hlon, hlat), q), q, park["name"] or "a park"))
            lon += PATH_TILE
        lat += PATH_TILE
    points.sort()
    if len(points) > BLOCK_CAP:
        print(f"  {len(points)} park-path points; keeping the {BLOCK_CAP} nearest home "
              f"(out to {points[BLOCK_CAP - 1][0] / 1000:.1f} km)")
        points = points[:BLOCK_CAP]
    return [((round(q[0], 6), round(q[1], 6), NOGO_RADIUS_M), name) for _, q, name in points]


def park_trail_nogos(props, coords, parks, roads):
    """No-go points for each stretch of the route on a path inside a park."""
    msgs = props.get("messages") or []
    if len(msgs) < 2:
        return []
    header = msgs[0]
    i_lon, i_lat = header.index("Longitude"), header.index("Latitude")
    i_tags = header.index("WayTags")
    found, pos, run = [], 0, []

    def close_run():
        if run:
            lon, lat, park = run[len(run) // 2]
            found.append(((round(lon, 6), round(lat, 6), NOGO_RADIUS_M), park))
            run.clear()

    for row in msgs[1:]:
        try:
            lon, lat = int(row[i_lon]) / 1e6, int(row[i_lat]) / 1e6
        except (TypeError, ValueError):
            continue
        end = None
        for j in range(pos + 1, min(pos + 400, len(coords))):
            if abs(coords[j][0] - lon) < 2e-6 and abs(coords[j][1] - lat) < 2e-6:
                end = j
                break
        if end is None:
            continue
        tags = dict(kv.split("=", 1) for kv in row[i_tags].split() if "=" in kv)
        if tags.get("highway") in OFFROAD:
            # Test points along this way segment, densified so a long straight
            # trail between two nodes is still caught.
            for j in range(pos, end):
                (x0, y0), (x1, y1) = coords[j], coords[j + 1]
                n = max(1, int(haversine_m(coords[j], coords[j + 1]) // 20))
                for k in range(n):
                    x, y = x0 + (x1 - x0) * k / n, y0 + (y1 - y0) * k / n
                    park = in_park(parks, x, y)
                    if park and not roads.near(x, y, ROAD_CLEAR_M):
                        run.append((x, y, park["name"] or "a park"))
                    else:
                        close_run()
        else:
            close_run()
        pos = end
    close_run()
    return found


# ---------------------------------------------------------------- road names

def fetch_road_names(bbox, tile=0.15, fetch=False):
    """Named road geometry, so turns can be described by street.

    Overpass is regularly too busy to serve a box this size, and street names
    enrich the directions rather than being the point of them, so nothing is
    looked up unless --fetch-names is passed: by default we use whatever is
    already cached. A turn with no name still routes and still says "Turn
    left"; it just does not say onto what.
    """
    CACHE.mkdir(parents=True, exist_ok=True)
    roads = []
    legacy = CACHE / "roads.json"
    if legacy.exists():
        roads.extend(json.load(open(legacy)))
    # The street tiles tools/build_streets.py caches carry the same shape.
    for f in sorted(CACHE.glob("streets_*.json")):
        try:
            roads.extend(w for w in json.load(open(f)) if w.get("name"))
        except Exception:  # noqa: BLE001 - ignore a half-written cache file
            continue
    for f in sorted(CACHE.glob("roads_*.json")):
        try:
            roads.extend(json.load(open(f)))
        except Exception:  # noqa: BLE001 - ignore a half-written cache file
            continue
    if not fetch:
        print(f"  using {len(roads)} cached named roads"
              f" (pass --fetch-names to look up more)")
        return roads

    min_lat, min_lon, max_lat, max_lon = bbox
    tiles = []
    lat = min_lat
    while lat < max_lat:
        lon = min_lon
        while lon < max_lon:
            tiles.append((lat, lon, min(lat + tile, max_lat), min(lon + tile, max_lon)))
            lon += tile
        lat += tile
    print(f"  street names over {len(tiles)} tiles")
    for n, box in enumerate(tiles, 1):
        got = fetch_road_tile(box, n, len(tiles))
        roads.extend(got)
    print(f"  {len(roads)} named road segments")
    return roads


def fetch_road_tile(bbox, n, total):
    key = "roads_%.3f_%.3f_%.3f_%.3f.json" % bbox
    cached = CACHE / key
    if cached.exists():
        return json.load(open(cached))

    query = (
        "[out:json][timeout:120];"
        'way["highway"]["name"](%f,%f,%f,%f);' % bbox + "out geom;"
    )
    body = urllib.parse.urlencode({"data": query}).encode()
    endpoints = [
        "https://overpass.private.coffee/api/interpreter",
        "https://overpass-api.de/api/interpreter",
    ]
    for endpoint in endpoints:
        for attempt in range(3):
            try:
                req = urllib.request.Request(
                    endpoint, data=body,
                    headers={"User-Agent": "PublixBikeCommuter/1.0"})
                with urllib.request.urlopen(req, timeout=180) as fh:
                    raw = json.load(fh)
                roads = [
                    {"name": el["tags"]["name"],
                     "geom": [(p["lon"], p["lat"]) for p in el["geometry"]]}
                    for el in raw.get("elements", [])
                    if el.get("geometry") and el.get("tags", {}).get("name")
                ]
                cached.write_text(json.dumps(roads))
                print(f"    tile {n}/{total}: {len(roads)} roads")
                return roads
            except Exception:  # noqa: BLE001 - retry, then give the tile up
                time.sleep(1.5 * (attempt + 1))
    print(f"    tile {n}/{total}: unavailable, names skipped here",
          file=sys.stderr)
    return []


class RoadIndex:
    """Coarse grid index for 'what street is this point on?' lookups."""

    CELL = 0.01  # ~1.1 km

    def __init__(self, roads):
        self.cells = {}
        for road in roads:
            pts = road["geom"]
            for i in range(len(pts) - 1):
                seg = (pts[i], pts[i + 1], road["name"])
                for key in self._keys(pts[i], pts[i + 1]):
                    self.cells.setdefault(key, []).append(seg)

    def _keys(self, a, b):
        x0, x1 = sorted((a[0], b[0]))
        y0, y1 = sorted((a[1], b[1]))
        keys = set()
        xi = math.floor(x0 / self.CELL)
        while xi <= math.floor(x1 / self.CELL):
            yi = math.floor(y0 / self.CELL)
            while yi <= math.floor(y1 / self.CELL):
                keys.add((xi, yi))
                yi += 1
            xi += 1
        return keys

    def nearest_name(self, pt, max_m=30.0):
        key = (math.floor(pt[0] / self.CELL), math.floor(pt[1] / self.CELL))
        best, best_d = None, max_m
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for a, b, name in self.cells.get((key[0] + dx, key[1] + dy), ()):
                    d = self._point_seg_m(pt, a, b)
                    if d < best_d:
                        best, best_d = name, d
        return best

    @staticmethod
    def _point_seg_m(p, a, b):
        # Work in local metres so the projection maths stays simple.
        scale_x = 111320.0 * math.cos(math.radians(p[1]))
        scale_y = 110540.0
        px, py = 0.0, 0.0
        ax = (a[0] - p[0]) * scale_x
        ay = (a[1] - p[1]) * scale_y
        bx = (b[0] - p[0]) * scale_x
        by = (b[1] - p[1]) * scale_y
        dx, dy = bx - ax, by - ay
        if dx == 0 and dy == 0:
            return math.hypot(ax, ay)
        t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
        return math.hypot(ax + t * dx, ay + t * dy)


# ------------------------------------------------------------------ assembly

def road_breakdown(props):
    """Metres ridden per road class, from BRouter's per-segment way tags."""
    msgs = props.get("messages") or []
    if len(msgs) < 2:
        return []
    header = msgs[0]
    i_dist, i_tags = header.index("Distance"), header.index("WayTags")
    totals = {}
    for row in msgs[1:]:
        tags = dict(
            kv.split("=", 1) for kv in row[i_tags].split() if "=" in kv)
        label, rating = classify(tags)
        entry = totals.setdefault(label, {"label": label, "rating": rating, "m": 0})
        entry["m"] += int(row[i_dist])
        if tags.get("cycleway", "").endswith(("lane", "track")):
            entry["bike_lane_m"] = entry.get("bike_lane_m", 0) + int(row[i_dist])
    return sorted(totals.values(), key=lambda e: -e["m"])


def segment_runs(props, coords):
    """Split the track into consecutive runs sharing one road rating.

    BRouter reports one message per way segment, each carrying that segment's
    end node and its OSM tags. Walking those against the track geometry lets us
    colour the drawn route by how the road actually rides, rather than painting
    the whole line one colour and hiding a mile of trunk highway inside it.
    """
    msgs = props.get("messages") or []
    if len(msgs) < 2:
        return [{"rating": "ok", "label": "Route", "coords": coords}]
    header = msgs[0]
    i_lon, i_lat = header.index("Longitude"), header.index("Latitude")
    i_tags = header.index("WayTags")

    runs, cur, pos = [], 0, 0
    for row in msgs[1:]:
        try:
            lon = int(row[i_lon]) / 1e6
            lat = int(row[i_lat]) / 1e6
        except (TypeError, ValueError):
            continue
        # Find this segment's end node in the track, scanning forward only.
        end = None
        for j in range(pos + 1, min(pos + 400, len(coords))):
            if abs(coords[j][0] - lon) < 2e-6 and abs(coords[j][1] - lat) < 2e-6:
                end = j
                break
        if end is None:
            continue
        tags = dict(kv.split("=", 1) for kv in row[i_tags].split() if "=" in kv)
        label, rating = classify(tags)
        # Split runs by type, not just colour, so the app can tell a sidewalk
        # from a service road when it names turns.
        if runs and runs[-1]["rating"] == rating and runs[-1]["label"] == label:
            runs[-1]["end"] = end
        else:
            runs.append({"rating": rating, "label": label, "start": pos, "end": end})
        pos = end
    if not runs:
        return [{"rating": "ok", "label": "Route", "coords": coords}]
    if runs[-1]["end"] < len(coords) - 1:
        runs[-1]["end"] = len(coords) - 1

    out = []
    for run in runs:
        # Overlap by one point so the drawn line has no gaps at colour changes.
        pts = coords[run["start"]:run["end"] + 1]
        if len(pts) < 2:
            continue
        out.append({"rating": run["rating"], "label": run["label"],
                    "coords": simplify(pts)})
    return out


def cumulative(coords):
    out = [0.0]
    for i in range(1, len(coords)):
        out.append(out[-1] + haversine_m(coords[i - 1], coords[i]))
    return out


def directions(props, coords, index, dest_name):
    hints = props.get("voicehints") or []
    cum = cumulative(coords)
    times = props.get("times") or []
    steps = []
    prev_m = 0.0
    for hint in hints:
        idx, cmd = int(hint[0]), int(hint[1])
        if idx >= len(coords):
            continue
        verb, code = COMMANDS.get(cmd, ("Continue", "straight"))
        here = cum[idx]
        street = index.nearest_name((coords[idx][0], coords[idx][1])) if index else None
        steps.append({
            "verb": verb,
            "icon": code,
            "street": street,
            "at_m": round(here),
            "from_prev_m": round(here - prev_m),
            "at_s": round(times[idx]) if idx < len(times) else None,
            "lat": round(coords[idx][1], 6),
            "lon": round(coords[idx][0], 6),
        })
        prev_m = here
    steps.append({
        "verb": f"Arrive at {dest_name}",
        "icon": "arrive",
        "street": None,
        "at_m": round(cum[-1]),
        "from_prev_m": round(cum[-1] - prev_m),
        "at_s": round(times[-1]) if times else None,
        "lat": round(coords[-1][1], 6),
        "lon": round(coords[-1][0], 6),
    })
    return steps


def simplify(coords, tol_deg=0.00002):
    """Drop near-collinear points; keeps routes.json a sane size for mobile."""
    if len(coords) < 3:
        return coords
    out = [coords[0]]
    for pt in coords[1:-1]:
        a, b = out[-1], pt
        if abs(a[0] - b[0]) > tol_deg or abs(a[1] - b[1]) > tol_deg:
            out.append(pt)
    out.append(coords[-1])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refs", nargs="*", help="only these store numbers")
    ap.add_argument("--limit", type=int, help="only the N nearest stores")
    ap.add_argument("--resume", action="store_true",
                    help="skip stores whose route file already exists")
    ap.add_argument("--park-blocks-only", action="store_true",
                    help="only recompute the park-path blocks in data/avoid.json, "
                         "from the routes already built")
    ap.add_argument("--fresh-nogos", action="store_true",
                    help="ignore data/avoid.json and find the park paths to block again")
    ap.add_argument("--fetch-names", action="store_true",
                    help="look up new street names from Overpass (slow, flaky)")
    args = ap.parse_args()

    stores_doc = json.load(open(ROOT / "data" / "stores.json"))
    start = (stores_doc["start"]["lat"], stores_doc["start"]["lon"])
    targets = [s for s in stores_doc["stores"] if s["district"]]
    if args.refs:
        targets = [s for s in targets if s["ref"] in args.refs]
    if args.limit:
        targets = targets[:args.limit]
    if not targets:
        raise SystemExit("no stores matched")

    print("registering routing profiles with BRouter...")
    profile_ids = upload_profiles()

    lats = [start[0]] + [s["lat"] for s in targets]
    lons = [start[1]] + [s["lon"] for s in targets]
    pad = 0.05
    bbox = (min(lats) - pad, min(lons) - pad, max(lats) + pad, max(lons) + pad)
    print("loading street names for turn directions...")
    index = RoadIndex(fetch_road_names(bbox, fetch=args.fetch_names))

    out_dir = ROOT / "data" / "routes"
    out_dir.mkdir(parents=True, exist_ok=True)

    print("loading park outlines and public roads...")
    parks = fetch_parks(tuple(round(v, 2) for v in bbox))
    roads = PublicRoads()
    print(f"  {len(parks)} parks")
    avoid_path = ROOT / "data" / "avoid.json"
    nogos = []
    if avoid_path.exists() and not args.fresh_nogos:
        prev = json.load(open(avoid_path))
        nogos = [tuple(n) for n in prev.get("found", prev["nogos"])]
    nogo_parks = {}
    if args.park_blocks_only:
        write_avoid(avoid_path, nogos, set(), parks, roads, start, out_dir)
        return

    def plan(store):
        """Route one store with both profiles; return (detail, park no-gos hit)."""
        detail, hits = {}, []
        for label, _name in PROFILES.items():
            doc = brouter(start, (store["lat"], store["lon"]), profile_ids[label], nogos)
            feat = doc["features"][0]
            props = feat["properties"]
            coords = [(round(c[0], 6), round(c[1], 6))
                      for c in feat["geometry"]["coordinates"]]
            hits += park_trail_nogos(props, coords, parks, roads)
            dist_m = int(props["track-length"])
            dur_s = int(props["total-time"])
            detail[label] = {
                "profile": _name,
                "distance_m": dist_m,
                "duration_s": dur_s,
                "ascend_m": int(props.get("filtered ascend") or 0),
                "implied_kmh": round(dist_m / 1000 / (dur_s / 3600), 1) if dur_s else None,
                "roads": road_breakdown(props),
                "steps": directions(props, coords, index,
                                    store["name"] or "the store"),
                "segments": segment_runs(props, coords),
            }
            pts = sum(len(s["coords"]) for s in detail[label]["segments"])
            print(f"      {label:8} {dist_m/1000:6.2f} km  {dur_s//60:3}m{dur_s%60:02}s"
                  f"  ({len(detail[label]['segments'])} runs, {pts} pts)"
                  + (f"  through {', '.join(sorted({p for _, p in hits}))}" if hits else ""))
            time.sleep(REQUEST_DELAY_S)
        return detail, hits

    summary = {}
    pending = []
    for store in targets:
        key = store["ref"] or store["osm"].replace("/", "_")
        dest_file = out_dir / f"{key}.json"
        if args.resume and dest_file.exists():
            detail = json.load(open(dest_file))
            summary[key] = {p: strip_detail(detail[p]) for p in PROFILES}
            print(f"#{key} — cached")
        else:
            pending.append(store)

    for rnd in range(1, 8):
        if not pending:
            break
        if rnd > 1:
            print(f"\nround {rnd}: re-planning {len(pending)} stores around "
                  f"{len(nogos)} blocked park paths")
        again = []
        for n, store in enumerate(pending, 1):
            key = store["ref"] or store["osm"].replace("/", "_")
            print(f"[{n}/{len(pending)}] #{key} {store['branch'] or store['street']}")
            detail, hits = plan(store)
            (out_dir / f"{key}.json").write_text(
                json.dumps(detail, separators=(",", ":")) + "\n")
            summary[key] = {p: strip_detail(detail[p]) for p in PROFILES}
            fresh = [(ng, park) for ng, park in hits if ng not in nogos]
            for ng, park in fresh:
                nogos.append(ng)
                nogo_parks[ng] = park
            if hits:
                again.append(store)
        pending = again
        avoid_path.write_text(json.dumps({
            "note": "BRouter no-go points on paths inside parks, which may be closed "
                    "when you ride. Built by tools/build_routes.py; the app sends "
                    "these with every live route request.",
            "nogos": [list(n) for n in nogos],
        }, separators=(",", ":")) + "\n")
    write_avoid(avoid_path, nogos, set(nogo_parks.values()), parks, roads, start, out_dir)
    if pending:
        print(f"\nWARNING: {len(pending)} stores still route through a park: "
              + ", ".join(s["ref"] for s in pending), file=sys.stderr)
    print(f"{len(nogos)} park paths blocked"
          + (": " + ", ".join(sorted(set(nogo_parks.values()))) if nogo_parks else ""))

    idx = {
        "start": stores_doc["start"],
        "profiles": PROFILES,
        "generated": time.strftime("%Y-%m-%d"),
        "attribution": "Routing by BRouter on OpenStreetMap data (ODbL)",
        "routes": summary,
    }
    idx_path = ROOT / "data" / "routes-index.json"
    idx_path.write_text(json.dumps(idx, separators=(",", ":")) + "\n")

    detail_bytes = sum(f.stat().st_size for f in out_dir.glob("*.json"))
    print(f"\nwrote {idx_path.relative_to(ROOT)} "
          f"({idx_path.stat().st_size / 1024:.0f} KB, {len(summary)} stores)")
    print(f"wrote {out_dir.relative_to(ROOT)}/ "
          f"({detail_bytes / 1024 / 1024:.1f} MB across {len(summary)} files)")


def write_avoid(path, found, found_parks, parks, roads, home, route_dir):
    """data/avoid.json: the route-found no-go points plus the park-path blocks."""
    print("blocking paths inside parks near home, for live re-routes...")
    blocks = park_path_blocks(parks, roads, home, route_dir)
    found = [list(n) for n in found]
    blocked = [list(n) for n, _ in blocks]
    path.write_text(json.dumps({
        "note": "BRouter no-go points on paths inside parks, which may be closed when "
                "you ride: 'found' are paths planned routes tried, 'blocked' every path "
                "in sizeable parks near home. Built by tools/build_routes.py; the app "
                "sends 'nogos' (both) with every live route request.",
        "found": found,
        "blocked": blocked,
        "parks": sorted({name for _, name in blocks} | set(found_parks)),
        "nogos": found + [n for n in blocked if n not in found],
    }, separators=(",", ":")) + "\n")
    print(f"  {len(blocks)} park-path points blocked")


def strip_detail(route):
    """The list view needs times and the road mix, not geometry or turns."""
    return {k: route[k] for k in
            ("profile", "distance_m", "duration_s", "ascend_m",
             "implied_kmh", "roads")}


if __name__ == "__main__":
    main()
