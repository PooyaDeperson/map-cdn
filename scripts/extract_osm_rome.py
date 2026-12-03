#!/usr/bin/env python3
"""Build Rome tourist attractions from the Geofabrik Central Italy OpenStreetMap extract.

The PBF is downloaded once to /tmp/centro-latest.osm.pbf and reused on reruns. It is scanned locally
with pyosmium: polygons are reduced to centroids, places are kept only inside Roma's administrative
boundary and outside Vatican City, each is assigned to the rione/quartiere that contains it, and the
result is deduplicated against the baseline SQL.

Requires osmium (pyosmium) and shapely:
    python3 -m venv /tmp/osm-venv && /tmp/osm-venv/bin/pip install osmium shapely

Usage:
    /tmp/osm-venv/bin/python scripts/extract_osm_rome.py [--pbf PATH] [--baseline PATH] [--output PATH]
"""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import sys
import tempfile
import unicodedata
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

import osmium
from shapely import from_wkb, make_valid
from shapely.geometry import LineString, Polygon
from shapely.geometry import Point as ShapelyPoint
from shapely.geometry.base import BaseGeometry
from shapely.prepared import PreparedGeometry, prep

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASELINE = ROOT / "assets/data/rome/attractions_rows.sql"
DEFAULT_OUTPUT = ROOT / "assets/data/rome/osm-rome.v1.json"
DEFAULT_PBF = Path(tempfile.gettempdir()) / "centro-latest.osm.pbf"

PBF_URL = "https://download.geofabrik.de/europe/italy/centro/centro-latest.osm.pbf"
USER_AGENT = "v0-osm-rome-extractor/2.0 (Rome tourist attractions dataset)"
DOWNLOAD_TIMEOUT_SECONDS = 900
PROGRESS_EVERY_OBJECTS = 10_000_000

ROME_BBOX = (12.23, 41.65, 12.86, 42.15)  # min lon, min lat, max lon, max lat

VISIT_MINUTES = 45
RADIUS_METERS = 150
LARGE_SITE_RADIUS_METERS = 300
NEAR_MISS_METERS = 1000
FUZZY_NAME_RATIO = 0.85
TOKEN_CONTAINMENT_MIN_CHARS = 6
GRID_DEGREES = 0.02
SAMPLE_LIMIT = 20

INTEREST_ORDER = (
    "churches",
    "archaeology",
    "history",
    "art-culture",
    "parks-viewpoints",
    "hidden-gem",
    "local-life",
    "shopping",
)
LARGE_INTERESTS = {"parks-viewpoints", "local-life"}
LARGE_BASELINE_SIGHT_TYPES = {"area", "street"}

RECORD_KEYS = (
    "external_id", "source", "name", "slug", "area", "neighborhood", "category", "interest",
    "description", "image_url", "latitude", "longitude", "visit_minutes", "tags", "official_url",
    "highlight", "practical_note", "sight_type", "shape_geojson", "translations",
)
SQL_COLUMNS = [
    "id", "name", "slug", "area", "category", "description", "image_url", "latitude",
    "longitude", "visit_minutes", "created_at", "interest", "neighborhood", "tags",
    "official_url", "highlight", "practical_note", "sight_type", "shape_geojson", "translations",
]

NAME_STOPWORDS = {
    "a", "al", "alla", "d", "da", "de", "degli", "dei", "del", "della", "delle", "dello",
    "di", "e", "and", "gli", "il", "i", "la", "le", "lo", "of", "the",
}
LEADING_NAME_PREFIXES = {
    "basilica", "chiesa", "church", "san", "santa", "santi", "santo", "sant",
    "piazza", "villa", "museo", "museum", "parco", "park",
}

LODGING_TOURISM_VALUES = {"hotel", "hostel", "guest_house", "motel", "apartment", "chalet", "camp_site"}
LODGING_NAME_RE = re.compile(
    r"(?i)(\bb\s*&\s*b\b|\bhotel\b|\bhostel\b|\bostello\b|\balbergo\b|\bguest\s*house\b"
    r"|\bbed\s*(and|&)\s*breakfast\b)"
)
NOTABILITY_TAGS = ("wikidata", "wikipedia", "heritage", "historic")
NOTABLE_BUILDINGS = {"basilica", "cathedral"}
SLUG_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
TAG_CLAUSE_RE = re.compile(r'\["([^"]+)"(?:(=|~)"([^"]*)")?\]')


@dataclass(frozen=True)
class QueryGroup:
    name: str
    interest: str
    selectors: tuple[str, ...]
    notable_only: bool = False


# Tag selectors in Overpass-style syntax. Each one matches a node, way, or relation carrying a name.
QUERY_GROUPS = (
    QueryGroup(
        "churches", "churches",
        (
            'nwr["amenity"="place_of_worship"]["name"]',
            'nwr["building"~"^(church|basilica|cathedral|chapel)$"]["name"]',
        ),
        notable_only=True,
    ),
    QueryGroup(
        "archaeology", "archaeology",
        ('nwr["historic"~"^(archaeological_site|ruins|aqueduct|city_gate|citywalls|tomb|catacombs)$"]["name"]',),
    ),
    QueryGroup(
        "history", "history",
        ('nwr["historic"~"^(monument|memorial|castle|fort|palace|tower|wayside_shrine)$"]["name"]',),
    ),
    QueryGroup(
        "art-culture-museums", "art-culture",
        ('nwr["tourism"~"^(museum|gallery|artwork)$"]["name"]',),
    ),
    QueryGroup(
        "art-culture-venues", "art-culture",
        ('nwr["amenity"~"^(theatre|arts_centre|library)$"]["name"]',),
        notable_only=True,
    ),
    QueryGroup(
        "parks-viewpoints", "parks-viewpoints",
        ('nwr["tourism"="viewpoint"]["name"]', 'nwr["leisure"~"^(park|garden)$"]["name"]'),
    ),
    QueryGroup(
        "hidden-gem", "hidden-gem",
        (
            'nwr["historic"~"^(cloister|crypt|well)$"]["name"]',
            'nwr["man_made"~"^(courtyard|obelisk)$"]["name"]',
            'nwr["amenity"="fountain"]["name"]',
        ),
    ),
    QueryGroup("local-life", "local-life", ('nwr["place"="square"]["name"]',)),
    QueryGroup("shopping", "shopping", ('nwr["amenity"="marketplace"]["name"]',)),
)

REGION_KIND_PRIORITY = {"quarter": 0, "suburb": 1}

CATEGORY_LABELS: dict[str, dict[str, str]] = {
    "historic": {
        "archaeological_site": "Archaeological site",
        "ruins": "Ruins",
        "aqueduct": "Aqueduct",
        "city_gate": "City gate",
        "citywalls": "City walls",
        "tomb": "Tomb",
        "catacombs": "Catacombs",
        "monument": "Monument",
        "memorial": "Memorial",
        "castle": "Castle",
        "fort": "Fort",
        "palace": "Palace",
        "tower": "Tower",
        "wayside_shrine": "Wayside shrine",
        "cloister": "Cloister",
        "crypt": "Crypt",
        "well": "Well",
    },
    "tourism": {"museum": "Museum", "gallery": "Art gallery", "artwork": "Artwork", "viewpoint": "Viewpoint"},
    "amenity": {
        "theatre": "Theatre",
        "arts_centre": "Arts centre",
        "library": "Library",
        "fountain": "Fountain",
        "marketplace": "Market",
    },
    "leisure": {"park": "Park", "garden": "Garden"},
    "man_made": {"courtyard": "Courtyard", "obelisk": "Obelisk"},
    "place": {"square": "Piazza"},
}

LonLat = tuple[float, float]


@dataclass(frozen=True)
class BaselinePlace:
    external_id: str
    name: str
    slug: str
    latitude: float
    longitude: float
    interest: str
    sight_type: str
    names: frozenset[str]


@dataclass(frozen=True)
class Candidate:
    element_type: str
    element_id: int
    tags: dict[str, str]
    longitude: float
    latitude: float
    groups: tuple[QueryGroup, ...]


@dataclass
class OsmPlace:
    element_type: str
    element_id: int
    name: str
    tags: dict[str, str]
    latitude: float
    longitude: float
    interest: str
    category: str

    @property
    def external_id(self) -> str:
        return f"osm:{self.element_type}/{self.element_id}"


@dataclass(frozen=True)
class Item:
    label: str
    latitude: float
    longitude: float
    names: frozenset[str]
    is_large: bool


@dataclass(frozen=True)
class Match:
    left: str
    right: str
    meters: float
    kind: str


@dataclass(frozen=True, eq=False)
class Region:
    name: str
    kind: str
    geometry: BaseGeometry
    prepared: PreparedGeometry

    @classmethod
    def build(cls, name: str, kind: str, geometry: BaseGeometry) -> Region:
        return cls(name, kind, geometry, prep(geometry))

    def contains(self, lon: float, lat: float) -> bool:
        return self.prepared.covers(ShapelyPoint(lon, lat))


@dataclass
class ScanResult:
    candidates: list[Candidate] = field(default_factory=list)
    regions: list[Region] = field(default_factory=list)
    vatican: list[Region] = field(default_factory=list)
    rome_areas: list[Region] = field(default_factory=list)


class ProximityIndex:
    """Grid index so each lookup inspects only neighbouring cells instead of every record."""

    def __init__(self) -> None:
        self._cells: defaultdict[tuple[int, int], list[Item]] = defaultdict(list)

    @staticmethod
    def _cell(lat: float, lon: float) -> tuple[int, int]:
        return math.floor(lat / GRID_DEGREES), math.floor(lon / GRID_DEGREES)

    def add(self, item: Item) -> None:
        self._cells[self._cell(item.latitude, item.longitude)].append(item)

    def nearby(self, item: Item) -> Iterable[Item]:
        cx, cy = self._cell(item.latitude, item.longitude)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                yield from self._cells.get((cx + dx, cy + dy), ())


def ensure_pbf(path: Path) -> Path:
    if path.exists() and path.stat().st_size > 0:
        print(f"[pbf] using cached {path} ({path.stat().st_size / 1e6:.0f} MB)", file=sys.stderr)
        return path
    print(f"[pbf] downloading {PBF_URL}", file=sys.stderr)
    partial = path.with_name(path.name + ".part")
    request = urllib.request.Request(PBF_URL, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response, partial.open("wb") as out:
        shutil.copyfileobj(response, out, length=1024 * 1024)
    partial.replace(path)
    print(f"[pbf] saved {path} ({path.stat().st_size / 1e6:.0f} MB)", file=sys.stderr)
    return path


def tag_predicate(selector: str) -> Callable[[Mapping[str, str]], bool]:
    checks: list[Callable[[Mapping[str, str]], bool]] = []
    for key, operator, value in TAG_CLAUSE_RE.findall(selector):
        if operator == "":
            checks.append(lambda tags, k=key: k in tags)
        elif operator == "=":
            checks.append(lambda tags, k=key, v=value: tags.get(k) == v)
        else:
            pattern = re.compile(value)
            checks.append(lambda tags, k=key, p=pattern: p.fullmatch(tags.get(k, "")) is not None)
    if not checks:
        raise ValueError(f"Selector has no tag clauses: {selector}")
    return lambda tags: all(check(tags) for check in checks)


GROUP_PREDICATES = tuple(
    (group, tuple(tag_predicate(selector) for selector in group.selectors)) for group in QUERY_GROUPS
)


def matching_groups(tags: Mapping[str, str]) -> tuple[QueryGroup, ...]:
    return tuple(
        group for group, predicates in GROUP_PREDICATES if any(predicate(tags) for predicate in predicates)
    )


def within_rome_bbox(lon: float, lat: float) -> bool:
    min_lon, min_lat, max_lon, max_lat = ROME_BBOX
    return min_lon <= lon <= max_lon and min_lat <= lat <= max_lat


def is_rome_boundary(tags: Mapping[str, str]) -> bool:
    return tags.get("boundary") == "administrative" and tags.get("admin_level") == "8" and tags.get("name") == "Roma"


def is_vatican_boundary(tags: Mapping[str, str]) -> bool:
    return tags.get("boundary") == "administrative" and (
        tags.get("ISO3166-1") == "VA" or tags.get("name") == "Civitas Vaticana"
    )


def centroid_of(points: Sequence[LonLat], closed: bool) -> LonLat:
    if len(points) == 1:
        return points[0]
    shape = Polygon(points) if closed and len(points) >= 4 else LineString(points)
    centroid = shape.centroid
    if not centroid.is_empty:
        return centroid.x, centroid.y
    return (
        sum(lon for lon, _ in points) / len(points),
        sum(lat for _, lat in points) / len(points),
    )


def area_geometry(area: osmium.osm.Area, factory: osmium.geom.WKBFactory) -> BaseGeometry:
    wkb = factory.create_multipolygon(area)
    raw = bytes.fromhex(wkb) if isinstance(wkb, str) else wkb
    return make_valid(from_wkb(raw))


def handle_area(area: osmium.osm.Area, factory: osmium.geom.WKBFactory, result: ScanResult, audit: Counter) -> None:
    tags = dict(area.tags)
    region_kind = tags.get("place") if tags.get("place") in REGION_KIND_PRIORITY else None
    is_rome = is_rome_boundary(tags)
    is_vatican = is_vatican_boundary(tags)
    groups = matching_groups(tags)
    if not (is_rome or region_kind or is_vatican or groups):
        return

    try:
        geometry = area_geometry(area, factory)
    except RuntimeError as error:
        audit["area_geometry_error"] += 1
        print(f"[scan] relation {area.orig_id()}: {error}", file=sys.stderr)
        return
    if geometry.is_empty:
        audit["area_without_geometry"] += 1
        return

    name = tags.get("name", "")
    if is_rome:
        result.rome_areas.append(Region.build(name, "comune", geometry))
    if region_kind:
        result.regions.append(Region.build(name, region_kind, geometry))
        audit[f"region:{region_kind}"] += 1
    if is_vatican:
        result.vatican.append(Region.build("Vatican City", "country", geometry))
    if groups:
        lon, lat = geometry.centroid.x, geometry.centroid.y
        if within_rome_bbox(lon, lat):
            result.candidates.append(Candidate("relation", area.orig_id(), tags, lon, lat, groups))


def scan_pbf(path: Path, audit: Counter) -> ScanResult:
    """Single pass over the extract: named POI nodes/ways, plus area-assembled relations for boundaries."""
    factory = osmium.geom.WKBFactory()
    result = ScanResult()
    processor = osmium.FileProcessor(str(path), osmium.osm.NODE | osmium.osm.WAY | osmium.osm.RELATION)
    scanned = 0
    for obj in processor.with_areas(osmium.filter.KeyFilter("name")):
        scanned += 1
        if scanned % PROGRESS_EVERY_OBJECTS == 0:
            print(f"[scan] {scanned:,} objects read", file=sys.stderr)

        if isinstance(obj, osmium.osm.Area):
            # Closed ways also arrive as areas; they are handled as ways below, so only relations count here.
            if not obj.from_way():
                handle_area(obj, factory, result, audit)
        elif isinstance(obj, osmium.osm.Node):
            if "name" not in obj.tags or not obj.location.valid():
                continue
            tags = dict(obj.tags)
            groups = matching_groups(tags)
            lon, lat = obj.location.lon, obj.location.lat
            if groups and within_rome_bbox(lon, lat):
                result.candidates.append(Candidate("node", obj.id, tags, lon, lat, groups))
        elif isinstance(obj, osmium.osm.Way):
            if "name" not in obj.tags:
                continue
            tags = dict(obj.tags)
            groups = matching_groups(tags)
            if not groups:
                continue
            points = [(n.location.lon, n.location.lat) for n in obj.nodes if n.location.valid()]
            if not points:
                audit["way_without_coordinates"] += 1
                continue
            lon, lat = centroid_of(points, closed=obj.is_closed())
            if within_rome_bbox(lon, lat):
                result.candidates.append(Candidate("way", obj.id, tags, lon, lat, groups))

    audit["objects_scanned"] = scanned
    return result


def select_rome_boundary(areas: Sequence[Region], audit: Counter) -> Region:
    if not areas:
        raise RuntimeError("Roma (admin_level=8) boundary was not found in the extract")
    audit["rome_boundary_candidates"] = len(areas)
    return max(areas, key=lambda region: region.geometry.area)


def select_regions(regions: Sequence[Region], rome: Region) -> list[Region]:
    """Keep rioni/quartieri whose representative point lies inside Roma."""
    kept = []
    for region in regions:
        point = region.geometry.representative_point()
        if rome.contains(point.x, point.y):
            kept.append(region)
    return kept


def find_region(regions: Sequence[Region], lon: float, lat: float) -> Region | None:
    hits = [region for region in regions if region.contains(lon, lat)]
    if not hits:
        return None
    return min(hits, key=lambda r: (REGION_KIND_PRIORITY.get(r.kind, 9), r.geometry.area))


def slugify(value: str) -> str:
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", ascii_value.lower()).strip("-")


def normalize_name(value: str) -> str:
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii").lower()
    tokens = [t for t in re.findall(r"[a-z0-9]+", ascii_value) if t not in NAME_STOPWORDS]
    while tokens and tokens[0] in LEADING_NAME_PREFIXES:
        tokens.pop(0)
    return " ".join(tokens)


def names_for(values: Iterable[str | None]) -> frozenset[str]:
    return frozenset(n for n in (normalize_name(v) for v in values if v) if n)


def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6_371_000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = phi2 - phi1
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


def token_containment(a: str, b: str) -> bool:
    tokens_a, tokens_b = set(a.split()), set(b.split())
    return bool(tokens_a) and bool(tokens_b) and (tokens_a <= tokens_b or tokens_b <= tokens_a)


def match_names(left: frozenset[str], right: frozenset[str]) -> str | None:
    for a in left:
        for b in right:
            if a == b:
                return "exact"
            shorter = min(len(a), len(b))
            if shorter >= 4 and SequenceMatcher(None, a, b).ratio() >= FUZZY_NAME_RATIO:
                return "fuzzy"
            if shorter >= TOKEN_CONTAINMENT_MIN_CHARS and token_containment(a, b):
                return "token_overlap"
    return None


def find_duplicates(item: Item, index: ProximityIndex) -> tuple[list[Match], list[Match]]:
    duplicates: list[Match] = []
    near_misses: list[Match] = []
    for other in index.nearby(item):
        kind = match_names(item.names, other.names)
        if kind is None:
            continue
        meters = haversine_meters(item.latitude, item.longitude, other.latitude, other.longitude)
        match = Match(left=item.label, right=other.label, meters=meters, kind=kind)
        limit = LARGE_SITE_RADIUS_METERS if (item.is_large or other.is_large) else RADIUS_METERS
        if meters <= limit:
            duplicates.append(match)
        elif meters <= NEAR_MISS_METERS:
            near_misses.append(match)
    return duplicates, near_misses


def split_top_level(text: str) -> list[str]:
    parts, buf, depth, in_quote, i = [], [], 0, False, 0
    while i < len(text):
        ch = text[i]
        if in_quote:
            buf.append(ch)
            if ch == "'":
                if i + 1 < len(text) and text[i + 1] == "'":
                    buf.append("'")
                    i += 1
                else:
                    in_quote = False
        elif ch == "'":
            in_quote = True
            buf.append(ch)
        elif ch in "([{":
            depth += 1
            buf.append(ch)
        elif ch in ")]}":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    if "".join(buf).strip():
        parts.append("".join(buf))
    return parts


def parse_sql_literal(token: str):
    token = token.strip()
    if token.lower() == "null":
        return None
    if token.startswith("'") and token.endswith("'"):
        return token[1:-1].replace("''", "'")
    if token.upper().startswith("ARRAY["):
        inner = token[len("ARRAY["):-1]
        return [parse_sql_literal(p) for p in split_top_level(inner)] if inner.strip() else []
    if re.fullmatch(r"-?\d+", token):
        return int(token)
    if re.fullmatch(r"-?\d+\.\d+(e-?\d+)?", token, re.IGNORECASE):
        return float(token)
    raise ValueError(f"Unsupported SQL literal: {token[:80]!r}")


def parse_baseline_inserts(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    header = re.search(r"INSERT INTO\s+[\w.]+\s*\(([^)]*)\)\s*VALUES\s*", text, re.IGNORECASE)
    if header is None:
        raise ValueError(f"No INSERT ... VALUES statement found in {path}")
    columns = [c.strip() for c in header.group(1).split(",")]
    if columns != SQL_COLUMNS:
        raise ValueError(f"Unexpected baseline columns: {columns}")

    body = text[header.end():].strip().rstrip(";")
    rows: list[dict] = []
    depth, in_quote, start, i = 0, False, None, 0
    while i < len(body):
        ch = body[i]
        if in_quote:
            if ch == "'":
                if i + 1 < len(body) and body[i + 1] == "'":
                    i += 1
                else:
                    in_quote = False
        elif ch == "'":
            in_quote = True
        elif ch == "(":
            if depth == 0:
                start = i + 1
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                values = [parse_sql_literal(v) for v in split_top_level(body[start:i])]
                if len(values) != len(SQL_COLUMNS):
                    raise ValueError(f"Baseline row has {len(values)} values, expected {len(SQL_COLUMNS)}")
                rows.append(dict(zip(SQL_COLUMNS, values)))
        i += 1
    return rows


def load_baseline(path: Path) -> list[BaselinePlace]:
    places = []
    for row in parse_baseline_inserts(path):
        translations = json.loads(row["translations"]) if row["translations"] else {}
        translated_names = [
            t["name"] for t in translations.values() if isinstance(t, dict) and t.get("name")
        ]
        places.append(BaselinePlace(
            external_id=row["id"],
            name=row["name"],
            slug=row["slug"],
            latitude=float(row["latitude"]),
            longitude=float(row["longitude"]),
            interest=row["interest"],
            sight_type=row["sight_type"],
            names=names_for([row["name"], row["slug"].replace("-", " "), *translated_names]),
        ))
    return places


def is_lodging(tags: dict[str, str], name: str) -> bool:
    return tags.get("tourism") in LODGING_TOURISM_VALUES or bool(LODGING_NAME_RE.search(name))


def is_notable(tags: dict[str, str]) -> bool:
    return any(key in tags for key in NOTABILITY_TAGS) or tags.get("building") in NOTABLE_BUILDINGS


def worship_label(tags: dict[str, str], name: str) -> str:
    lowered = name.lower()
    if tags.get("building") == "basilica" or "basilica" in lowered:
        return "Basilica"
    if tags.get("building") == "cathedral" or any(w in lowered for w in ("cathedral", "cattedrale", "duomo")):
        return "Cathedral"
    if tags.get("building") == "chapel":
        return "Chapel"
    if tags.get("religion") == "jewish":
        return "Synagogue"
    if tags.get("religion") == "muslim":
        return "Mosque"
    return "Church"


def category_label(tags: dict[str, str], name: str) -> str:
    if tags.get("amenity") == "place_of_worship" or tags.get("building") in {"church", "basilica", "cathedral", "chapel"}:
        return worship_label(tags, name)
    for key, labels in CATEGORY_LABELS.items():
        if tags.get(key) in labels:
            return labels[tags[key]]
    return "Attraction"


def to_osm_place(
    candidate: Candidate, group: QueryGroup, rome: Region, vatican: Sequence[Region]
) -> tuple[OsmPlace | None, str]:
    tags = candidate.tags
    name = (tags.get("name") or "").strip()
    if not name:
        return None, "no_name"
    lat, lon = candidate.latitude, candidate.longitude
    if not rome.contains(lon, lat):
        return None, "outside_rome"
    if any(region.contains(lon, lat) for region in vatican):
        return None, "vatican"
    if tags.get("access") in {"private", "no"}:
        return None, "private_access"
    if is_lodging(tags, name):
        return None, "lodging"
    if group.notable_only and not is_notable(tags):
        return None, "not_notable"
    primary_name = (tags.get("name:en") or name).strip()
    return OsmPlace(
        element_type=candidate.element_type,
        element_id=candidate.element_id,
        name=primary_name,
        tags=tags,
        latitude=lat,
        longitude=lon,
        interest=group.interest,
        category=category_label(tags, name),
    ), ""


def collect_places(
    candidates: Sequence[Candidate], rome: Region, vatican: Sequence[Region], audit: Counter
) -> list[OsmPlace]:
    accepted: list[OsmPlace] = []
    seen: set[tuple[str, int]] = set()
    for candidate in sorted(candidates, key=lambda c: (c.element_type, c.element_id)):
        key = (candidate.element_type, candidate.element_id)
        for group in candidate.groups:
            audit[f"candidates:{group.name}"] += 1
        for group in candidate.groups:
            if key in seen:
                audit["skipped_seen_in_earlier_group"] += 1
                break
            place, reason = to_osm_place(candidate, group, rome, vatican)
            if place is None:
                audit[f"excluded:{reason}"] += 1
                continue
            seen.add(key)
            accepted.append(place)
            break
    print(f"[collect] {len(accepted)} places accepted from {len(candidates)} candidates", file=sys.stderr)
    return accepted


def osm_item(place: OsmPlace) -> Item:
    return Item(
        label=place.external_id,
        latitude=place.latitude,
        longitude=place.longitude,
        names=names_for([place.tags.get("name"), place.tags.get("name:en"), place.tags.get("name:it")]),
        is_large=place.interest in LARGE_INTERESTS or place.element_type != "node",
    )


def baseline_item(row: BaselinePlace) -> Item:
    return Item(
        label=f"baseline:{row.external_id} {row.name}",
        latitude=row.latitude,
        longitude=row.longitude,
        names=row.names,
        is_large=row.sight_type in LARGE_BASELINE_SIGHT_TYPES or row.interest in LARGE_INTERESTS,
    )


def richness_key(place: OsmPlace) -> tuple:
    return (
        "wikidata" not in place.tags,
        "wikipedia" not in place.tags,
        place.element_type == "node",
        -len(place.tags),
        place.name.lower(),
        place.external_id,
    )


def deduplicate(
    places: Sequence[OsmPlace], baseline: Sequence[BaselinePlace], audit: Counter
) -> list[OsmPlace]:
    baseline_index = ProximityIndex()
    for row in baseline:
        baseline_index.add(baseline_item(row))

    kept_index = ProximityIndex()
    kept: list[OsmPlace] = []
    baseline_samples: list[str] = []
    internal_samples: list[str] = []

    for place in sorted(places, key=richness_key):
        item = osm_item(place)

        duplicates, near_misses = find_duplicates(item, baseline_index)
        audit["near_miss_vs_baseline"] += len(near_misses)
        if duplicates:
            best = min(duplicates, key=lambda m: m.meters)
            audit[f"rejected_duplicate_of_baseline:{best.kind}"] += 1
            if len(baseline_samples) < SAMPLE_LIMIT:
                baseline_samples.append(f"{place.name} ~ {best.right} ({best.meters:.0f} m, {best.kind})")
            continue

        duplicates, near_misses = find_duplicates(item, kept_index)
        audit["near_miss_vs_osm"] += len(near_misses)
        if duplicates:
            best = min(duplicates, key=lambda m: m.meters)
            audit[f"rejected_duplicate_within_osm:{best.kind}"] += 1
            if len(internal_samples) < SAMPLE_LIMIT:
                internal_samples.append(f"{place.name} ~ {best.right} ({best.meters:.0f} m, {best.kind})")
            continue

        kept.append(place)
        kept_index.add(item)

    print("[dedup] sample baseline matches:", file=sys.stderr)
    for line in baseline_samples:
        print(f"  - {line}", file=sys.stderr)
    print("[dedup] sample OSM-internal matches:", file=sys.stderr)
    for line in internal_samples:
        print(f"  - {line}", file=sys.stderr)
    return kept


def official_url_for(tags: dict[str, str], element_type: str, element_id: int) -> str:
    for key in ("contact:website", "website"):
        value = (tags.get(key) or "").strip()
        if not value:
            continue
        if "://" not in value:
            value = f"https://{value}"
        parsed = urllib.parse.urlparse(value)
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            return value
    return f"https://www.openstreetmap.org/{element_type}/{element_id}"


def to_record(place: OsmPlace, slug: str, neighborhood: str | None) -> dict:
    tags = place.tags
    translations: dict[str, dict[str, str]] = {"it": {"name": tags.get("name:it") or tags["name"]}}
    if tags.get("name:en"):
        translations["en"] = {"name": tags["name:en"]}
    return {
        "external_id": place.external_id,
        "source": "osm",
        "name": place.name,
        "slug": slug,
        "area": neighborhood,
        "neighborhood": neighborhood,
        "category": place.category,
        "interest": place.interest,
        "description": "",
        "image_url": None,
        "latitude": round(place.latitude, 7),
        "longitude": round(place.longitude, 7),
        "visit_minutes": VISIT_MINUTES,
        "tags": [place.interest, slugify(place.category)],
        "official_url": official_url_for(tags, place.element_type, place.element_id),
        "highlight": None,
        "practical_note": None,
        "sight_type": "place",
        "shape_geojson": None,
        "translations": translations,
    }


def build_records(
    places: Sequence[OsmPlace],
    regions: Sequence[Region],
    taken_slugs: set[str],
    audit: Counter,
) -> list[dict]:
    ordered = sorted(
        places,
        key=lambda p: (INTEREST_ORDER.index(p.interest), p.name.lower(), p.external_id),
    )
    taken = set(taken_slugs)
    records = []
    for place in ordered:
        region = find_region(regions, place.longitude, place.latitude)
        if region is None:
            audit["no_neighborhood"] += 1
        base_slug = slugify(place.name) or f"osm-{place.element_type}-{place.element_id}"
        slug = base_slug
        if slug in taken:
            slug = f"{base_slug}-{place.element_type}-{place.element_id}"
            audit["slug_suffixed"] += 1
        taken.add(slug)
        records.append(to_record(place, slug, region.name if region else None))
    return records


def validate_records(records: Sequence[dict], rome: Region, vatican: Sequence[Region]) -> list[str]:
    errors: list[str] = []
    seen_ids: set[str] = set()
    seen_slugs: set[str] = set()
    for record in records:
        label = record.get("external_id", "?")
        if tuple(record.keys()) != RECORD_KEYS:
            errors.append(f"{label}: keys do not match schema")
        if record["source"] != "osm" or not record["name"]:
            errors.append(f"{label}: missing source or name")
        if not SLUG_RE.fullmatch(record["slug"]):
            errors.append(f"{label}: invalid slug {record['slug']!r}")
        if record["interest"] not in INTEREST_ORDER:
            errors.append(f"{label}: unknown interest {record['interest']!r}")
        if record["tags"] != [record["interest"], slugify(record["category"])]:
            errors.append(f"{label}: tags do not match interest and category")
        lon, lat = record["longitude"], record["latitude"]
        if not within_rome_bbox(lon, lat):
            errors.append(f"{label}: coordinates outside Rome bounds")
        if not rome.contains(lon, lat):
            errors.append(f"{label}: located outside Roma boundary")
        if any(region.contains(lon, lat) for region in vatican):
            errors.append(f"{label}: located inside Vatican City")
        if not set(record["translations"]) <= {"it", "en"}:
            errors.append(f"{label}: unexpected translation languages")
        if record["external_id"] in seen_ids:
            errors.append(f"{label}: duplicate external_id")
        if record["slug"] in seen_slugs:
            errors.append(f"{label}: duplicate slug {record['slug']!r}")
        seen_ids.add(record["external_id"])
        seen_slugs.add(record["slug"])
    return errors


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pbf", type=Path, default=DEFAULT_PBF, help="Geofabrik Central Italy PBF (downloaded if missing)")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE, help="attractions_rows.sql to dedupe against")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="JSON file to write")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    audit: Counter = Counter()

    baseline = load_baseline(args.baseline)
    print(f"[baseline] {len(baseline)} rows from {args.baseline.name}", file=sys.stderr)

    pbf = ensure_pbf(args.pbf)
    scan = scan_pbf(pbf, audit)
    rome = select_rome_boundary(scan.rome_areas, audit)
    if not scan.vatican:
        raise RuntimeError("Vatican City boundary was not found; cannot exclude it")
    regions = select_regions(scan.regions, rome)
    audit["region_kept"] = len(regions)
    if audit["region:quarter"] == 0:
        raise RuntimeError("No rione (place=quarter) boundaries were found inside Roma")
    print(
        f"[regions] {audit['region:quarter']} rioni, {audit['region:suburb']} quartieri/zone, "
        f"{len(regions)} kept inside Roma, Vatican polygons: {len(scan.vatican)}",
        file=sys.stderr,
    )

    places = collect_places(scan.candidates, rome, scan.vatican, audit)
    kept = deduplicate(places, baseline, audit)
    records = build_records(kept, regions, {row.slug for row in baseline}, audit)

    errors = validate_records(records, rome, scan.vatican)
    if errors:
        print("Validation failed:", file=sys.stderr)
        for error in errors[:50]:
            print(f"  - {error}", file=sys.stderr)
        return 1

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    by_interest = Counter(record["interest"] for record in records)
    summary = {
        "output": str(args.output.relative_to(ROOT)) if args.output.is_relative_to(ROOT) else str(args.output),
        "records": len(records),
        "by_interest": {interest: by_interest.get(interest, 0) for interest in INTEREST_ORDER},
        "audit": dict(sorted(audit.items())),
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
