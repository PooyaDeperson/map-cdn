#!/usr/bin/env python3
"""Extract tourist attractions inside Rome from Overture Places and deduplicate them.

Dependencies: duckdb (httpfs and spatial extensions) and rapidfuzz.

Usage:
    python scripts/extract_overture_rome_v6.py --baseline path/to/attractions_rows.sql
"""

from __future__ import annotations

import argparse
import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import duckdb
from rapidfuzz import fuzz

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "assets/data/rome/overture-rome.v6.json"
RELEASE = "2026-11-18.0"
PLACES = f"s3://overturemaps-us-west-2/release/{RELEASE}/theme=places/type=place/*"
DIVISIONS = f"s3://overturemaps-us-west-2/release/{RELEASE}/theme=divisions/type=division_area/*"
ROME_BBOX = (12.23, 12.86, 41.65, 42.15)
MIN_CONFIDENCE = 0.5
VISIT_MINUTES = 45

RADIUS_METERS = 150
LARGE_SITE_RADIUS_METERS = 300
NEAR_MISS_METERS = 1000
FUZZY_NAME_THRESHOLD = 85
TOKEN_OVERLAP_THRESHOLD = 95
GRID_DEGREES = 0.005
SAMPLE_LIMIT = 25

INTERESTS = (
    "churches",
    "archaeology",
    "history",
    "art-culture",
    "parks-viewpoints",
    "hidden-gem",
    "local-life",
    "shopping",
)

# Overture taxonomy.primary -> (category label, interest). Anything not listed is out of scope,
# which keeps restaurants, shops, offices, banks, clinics, and transit out of the output.
CATEGORY_MAP = {
    "roman_catholic_place_of_worship": ("Church", "churches"),
    "christian_place_of_worship": ("Church", "churches"),
    "protestant_place_of_worship": ("Church", "churches"),
    "pentecostal_place_of_worship": ("Church", "churches"),
    "baptist_place_of_worship": ("Church", "churches"),
    "anglican_or_episcopal_place_of_worship": ("Church", "churches"),
    "cathedral": ("Cathedral", "churches"),
    "monastery": ("Monastery", "churches"),
    "place_of_worship": ("Place of worship", "churches"),
    "buddhist_place_of_worship": ("Place of worship", "churches"),
    "hindu_place_of_worship": ("Place of worship", "churches"),
    "sikh_place_of_worship": ("Place of worship", "churches"),
    "muslim_place_of_worship": ("Mosque", "churches"),
    "jewish_place_of_worship": ("Synagogue", "churches"),
    "historic_site": ("Historic site", "history"),
    "monument": ("Monument", "history"),
    "memorial": ("Memorial", "history"),
    "castle": ("Castle", "history"),
    "palace": ("Palace", "history"),
    "museum": ("Museum", "art-culture"),
    "art_museum": ("Museum", "art-culture"),
    "contemporary_art_museum": ("Museum", "art-culture"),
    "modern_art_museum": ("Museum", "art-culture"),
    "history_museum": ("Museum", "art-culture"),
    "civilization_museum": ("Museum", "art-culture"),
    "science_museum": ("Museum", "art-culture"),
    "childrens_museum": ("Museum", "art-culture"),
    "art_gallery": ("Art gallery", "art-culture"),
    "library": ("Library", "art-culture"),
    "cultural_center": ("Cultural center", "art-culture"),
    "theatre_venue": ("Theatre", "art-culture"),
    "performing_arts_venue": ("Theatre", "art-culture"),
    "opera_and_ballet": ("Opera and ballet", "art-culture"),
    "bridge": ("Bridge", "art-culture"),
    "sculpture_statue": ("Sculpture", "art-culture"),
    "park": ("Park", "parks-viewpoints"),
    "national_park": ("Park", "parks-viewpoints"),
    "botanical_garden": ("Botanical garden", "parks-viewpoints"),
    "observatory": ("Observatory", "parks-viewpoints"),
    "public_fountain": ("Fountain", "hidden-gem"),
    "cemetery": ("Cemetery", "hidden-gem"),
    "public_plaza": ("Piazza", "local-life"),
    "farmers_market": ("Market", "shopping"),
    "flea_market": ("Market", "shopping"),
}

LARGE_SITE_CATEGORIES = {"Park", "Botanical garden", "Piazza", "Castle", "Palace", "Cemetery"}
LARGE_SITE_INTERESTS = {"parks-viewpoints", "local-life"}
LARGE_BASELINE_SIGHT_TYPES = {"area", "street"}

LODGING_PATTERN = (
    "lodging|accommodation|hotel|hostel|resort|bed_and_breakfast|guest_house|motel"
    "|vacation_rental|holiday_rental|campground|rv_park|service_apartment"
)
LEGAL_ENTITY_RE = re.compile(
    r"(?i)(^|\s)(s\.?r\.?l\.?|s\.?p\.?a\.?|s\.?n\.?c\.?|s\.?a\.?s\.?|ltd\.?|llc|gmbh|inc\.?)(\s|$)"
)

LODGING_NAME_RE = re.compile(
    r"(?i)(\bb\s*&\s*b\b|\bhotel\b|\bhostel\b|\bostello\b|\balbergo\b|\baffittacamere\b|"
    r"\bguest\s*house\b|\bbed\s*(and|&)\s*breakfast\b|\bresidence\b)"
)

NAME_STOPWORDS = {
    "a", "al", "alla", "d", "da", "de", "degli", "dei", "del", "della", "delle", "dello",
    "di", "e", "and", "gli", "il", "i", "la", "le", "lo", "of", "the",
}
LEADING_NAME_PREFIXES = {
    "basilica", "chiesa", "church", "san", "santa", "santi", "santo", "sant",
    "piazza", "villa", "museo", "museum", "parco", "park",
}

SQL_COLUMNS = [
    "id", "name", "slug", "area", "category", "description", "image_url", "latitude",
    "longitude", "visit_minutes", "created_at", "interest", "neighborhood", "tags",
    "official_url", "highlight", "practical_note", "sight_type", "shape_geojson", "translations",
]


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

    @property
    def is_large(self) -> bool:
        return self.sight_type in LARGE_BASELINE_SIGHT_TYPES or self.interest in LARGE_SITE_INTERESTS


@dataclass
class Candidate:
    external_id: str
    name: str
    names_common: dict[str, str]
    confidence: float
    taxonomy_primary: str
    locality: str | None
    neighborhood: str | None
    latitude: float
    longitude: float
    category: str
    interest: str

    @property
    def is_large(self) -> bool:
        return self.category in LARGE_SITE_CATEGORIES or self.interest in LARGE_SITE_INTERESTS

    @property
    def names(self) -> frozenset[str]:
        raw = [self.name, *self.names_common.values()]
        return frozenset(n for n in (normalize_name(v) for v in raw if v) if n)


@dataclass(frozen=True)
class Match:
    left: str
    right: str
    meters: float
    kind: str


def slugify(value: str) -> str:
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", ascii_value.lower()).strip("-")


def normalize_name(value: str) -> str:
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii").lower()
    tokens = [t for t in re.findall(r"[a-z0-9]+", ascii_value) if t not in NAME_STOPWORDS]
    while tokens and tokens[0] in LEADING_NAME_PREFIXES:
        tokens.pop(0)
    return " ".join(tokens)


def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6_371_000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = phi2 - phi1
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


def match_names(left: frozenset[str], right: frozenset[str]) -> str | None:
    for a in left:
        for b in right:
            if a == b:
                return "exact"
            shorter = min(len(a), len(b))
            if shorter >= 4 and fuzz.ratio(a, b) >= FUZZY_NAME_THRESHOLD:
                return "fuzzy"
            if shorter >= 6 and fuzz.token_set_ratio(a, b) >= TOKEN_OVERLAP_THRESHOLD:
                return "token_overlap"
    return None


def radius_for(large_a: bool, large_b: bool) -> float:
    return LARGE_SITE_RADIUS_METERS if (large_a or large_b) else RADIUS_METERS


class ProximityIndex:
    """Grid index so each lookup only inspects neighbouring cells instead of every record."""

    def __init__(self) -> None:
        self._cells: defaultdict[tuple[int, int], list] = defaultdict(list)

    @staticmethod
    def _cell(lat: float, lon: float) -> tuple[int, int]:
        return math.floor(lat / GRID_DEGREES), math.floor(lon / GRID_DEGREES)

    def add(self, item) -> None:
        self._cells[self._cell(item.latitude, item.longitude)].append(item)

    def nearby(self, lat: float, lon: float):
        cx, cy = self._cell(lat, lon)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                yield from self._cells.get((cx + dx, cy + dy), ())


def find_duplicates(item, index: ProximityIndex) -> tuple[list[Match], list[Match]]:
    """Return (duplicates, near_misses) for an item against the records in the index."""
    duplicates: list[Match] = []
    near_misses: list[Match] = []
    for other in index.nearby(item.latitude, item.longitude):
        kind = match_names(item.names, other.names)
        if kind is None:
            continue
        meters = haversine_meters(item.latitude, item.longitude, other.latitude, other.longitude)
        pair = Match(left=item.name, right=other.name, meters=meters, kind=kind)
        limit = radius_for(item.is_large, other.is_large)
        if meters <= limit:
            duplicates.append(pair)
        elif meters <= NEAR_MISS_METERS:
            near_misses.append(pair)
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
        name_variants = [row["name"], row["slug"].replace("-", " "), *translated_names]
        places.append(BaselinePlace(
            external_id=row["id"],
            name=row["name"],
            slug=row["slug"],
            latitude=float(row["latitude"]),
            longitude=float(row["longitude"]),
            interest=row["interest"],
            sight_type=row["sight_type"],
            names=frozenset(n for n in (normalize_name(v) for v in name_variants) if n),
        ))
    return places


def load_places(con: duckdb.DuckDBPyConnection) -> None:
    xmin, xmax, ymin, ymax = ROME_BBOX
    con.execute(f"""
        CREATE TEMP TABLE rome AS
        SELECT geometry FROM read_parquet('{DIVISIONS}')
        WHERE country = 'IT' AND subtype = 'locality' AND names.primary = 'Roma'
    """)
    rome_count = con.execute("SELECT count(*) FROM rome").fetchone()[0]
    if rome_count != 1:
        raise RuntimeError(f"Expected exactly one Roma locality boundary, found {rome_count}")

    con.execute(f"""
        CREATE TEMP TABLE vatican AS
        SELECT geometry FROM read_parquet('{DIVISIONS}')
        WHERE country = 'VA' AND subtype = 'country'
    """)
    con.execute(f"""
        CREATE TEMP TABLE neighborhoods AS
        SELECT names.primary AS neighborhood, geometry FROM read_parquet('{DIVISIONS}')
        WHERE country = 'IT'
          AND subtype IN ('neighborhood', 'macrohood', 'microhood')
          AND names.primary IS NOT NULL
          AND bbox.xmin <= {xmax} AND bbox.xmax >= {xmin}
          AND bbox.ymin <= {ymax} AND bbox.ymax >= {ymin}
    """)
    con.execute(f"""
        CREATE TEMP TABLE places AS
        SELECT p.id, p.names.primary AS name, p.names.common AS names_common,
               p.confidence, p.basic_category, p.taxonomy.primary AS taxonomy_primary,
               p.taxonomy.hierarchy AS taxonomy_hierarchy,
               p.addresses[1].locality AS locality, p.addresses[1].country AS address_country,
               ST_Y(p.geometry) AS latitude, ST_X(p.geometry) AS longitude,
               p.geometry AS geom
        FROM read_parquet('{PLACES}') AS p
        WHERE p.bbox.xmin BETWEEN {xmin} AND {xmax}
          AND p.bbox.ymin BETWEEN {ymin} AND {ymax}
          AND p.geometry IS NOT NULL
          AND p.names.primary IS NOT NULL
          AND (p.operating_status IS NULL OR p.operating_status = 'open')
          AND p.confidence >= {MIN_CONFIDENCE}
          AND EXISTS (SELECT 1 FROM rome r WHERE ST_Intersects(p.geometry, r.geometry))
    """)


def category_values_sql() -> str:
    return ",\n".join(
        f"('{key}', '{label.replace(chr(39), chr(39) * 2)}', '{interest}')"
        for key, (label, interest) in sorted(CATEGORY_MAP.items())
    )


def query_candidates(con: duckdb.DuckDBPyConnection) -> tuple[list[tuple], int, int]:
    raw_count = con.execute("SELECT count(*) FROM places").fetchone()[0]
    lodging_count = con.execute(f"""
        SELECT count(*) FROM places
        WHERE regexp_matches(lower(coalesce(taxonomy_primary, '') || ' '
              || coalesce(array_to_string(taxonomy_hierarchy, ' '), '') || ' '
              || coalesce(basic_category, '')), '{LODGING_PATTERN}')
    """).fetchone()[0]
    rows = con.execute(f"""
        WITH category_map(taxonomy_primary, category, interest) AS (
            VALUES {category_values_sql()}
        )
        SELECT pl.id, pl.name, pl.names_common, pl.confidence, pl.taxonomy_primary,
               pl.locality, pl.latitude, pl.longitude, cm.category, cm.interest,
               (
                   SELECT n.neighborhood FROM neighborhoods n
                   WHERE ST_Within(pl.geom, n.geometry)
                   ORDER BY length(n.neighborhood), n.neighborhood
                   LIMIT 1
               ) AS neighborhood,
               EXISTS (SELECT 1 FROM vatican v WHERE ST_Intersects(pl.geom, v.geometry)) AS in_vatican,
               pl.address_country
        FROM places pl
        JOIN category_map cm ON cm.taxonomy_primary = pl.taxonomy_primary
        ORDER BY pl.name, pl.id
    """).fetchall()
    return rows, raw_count, lodging_count


def build_candidates(rows: list[tuple], audit: Counter, category_hits: Counter) -> list[Candidate]:
    candidates: list[Candidate] = []
    for (
        external_id, name, names_common, confidence, taxonomy_primary, locality,
        latitude, longitude, category, interest, neighborhood, in_vatican, address_country,
    ) in rows:
        category_hits[taxonomy_primary] += 1
        if in_vatican or address_country == "VA":
            audit["excluded_vatican"] += 1
            continue
        if LEGAL_ENTITY_RE.search(name):
            audit["excluded_legal_entity_name"] += 1
            continue
        if LODGING_NAME_RE.search(name):
            audit["excluded_lodging_name"] += 1
            continue
        candidates.append(Candidate(
            external_id=external_id,
            name=name,
            names_common=dict(names_common or {}),
            confidence=confidence,
            taxonomy_primary=taxonomy_primary,
            locality=locality,
            neighborhood=neighborhood,
            latitude=latitude,
            longitude=longitude,
            category=category,
            interest=interest,
        ))
    return candidates


def to_record(c: Candidate) -> dict:
    return {
        "external_id": f"overture:{c.external_id}",
        "source": "overture",
        "name": c.name,
        "slug": slugify(c.name),
        "area": c.neighborhood or c.locality,
        "neighborhood": c.neighborhood,
        "category": c.category,
        "interest": c.interest,
        "description": "",
        "image_url": None,
        "latitude": c.latitude,
        "longitude": c.longitude,
        "visit_minutes": VISIT_MINUTES,
        "tags": [c.interest, slugify(c.taxonomy_primary)],
        "official_url": None,
        "highlight": None,
        "practical_note": None,
        "sight_type": "place",
        "shape_geojson": None,
        "translations": {},
    }


def deduplicate(
    candidates: list[Candidate], baseline: list[BaselinePlace], audit: Counter
) -> tuple[list[Candidate], list[Match]]:
    baseline_ids = {b.external_id for b in baseline}
    baseline_slugs = {b.slug for b in baseline}
    baseline_index = ProximityIndex()
    for b in baseline:
        baseline_index.add(b)

    kept_index = ProximityIndex()
    kept: list[Candidate] = []
    samples: dict[str, list[Match]] = defaultdict(list)
    near_misses: list[Match] = []

    ordered = sorted(candidates, key=lambda c: (-c.confidence, c.name.lower(), c.external_id))
    for c in ordered:
        if c.external_id in baseline_ids or slugify(c.name) in baseline_slugs:
            audit["rejected_exact_id_or_slug"] += 1
            continue

        dupes, misses = find_duplicates(c, baseline_index)
        near_misses.extend(misses)
        if dupes:
            best = min(dupes, key=lambda m: m.meters)
            audit[f"rejected_name_and_proximity_vs_baseline:{best.kind}"] += 1
            if len(samples["baseline"]) < SAMPLE_LIMIT:
                samples["baseline"].append(best)
            continue

        dupes, misses = find_duplicates(c, kept_index)
        near_misses.extend(misses)
        if dupes:
            best = min(dupes, key=lambda m: m.meters)
            audit[f"rejected_name_and_proximity_vs_candidate:{best.kind}"] += 1
            if len(samples["candidate"]) < SAMPLE_LIMIT:
                samples["candidate"].append(best)
            continue

        kept.append(c)
        kept_index.add(c)

    audit["kept"] = len(kept)
    return kept, [m for group in samples.values() for m in group] + near_misses[:SAMPLE_LIMIT]


def verify_output(records: list[dict], baseline: list[BaselinePlace]) -> None:
    if any(r["interest"] not in INTERESTS for r in records):
        raise AssertionError("Output contains an interest outside the 8 baseline values")
    if any(re.search(LODGING_PATTERN, " ".join(r["tags"]) + " " + r["category"].lower()) for r in records):
        raise AssertionError("Output contains lodging records")
    if any(LODGING_NAME_RE.search(r["name"]) for r in records):
        raise AssertionError("Output contains a lodging-named record")
    if len({r["external_id"] for r in records}) != len(records):
        raise AssertionError("Duplicate external_id in output")

    baseline_index = ProximityIndex()
    for b in baseline:
        baseline_index.add(b)
    for r in records:
        probe = Candidate(
            external_id=r["external_id"], name=r["name"], names_common={},
            confidence=1.0, taxonomy_primary="", locality=None, neighborhood=None,
            latitude=r["latitude"], longitude=r["longitude"], category=r["category"], interest=r["interest"],
        )
        dupes, _ = find_duplicates(probe, baseline_index)
        if dupes:
            raise AssertionError(f"Output record duplicates baseline: {r['name']} vs {dupes[0].right}")


def print_samples(title: str, matches: list[Match]) -> None:
    if not matches:
        return
    print(f"\nSample {title}:")
    for m in matches[:SAMPLE_LIMIT]:
        print(f"  {m.kind:<14} {m.meters:7.1f} m  {m.left!r} <-> {m.right!r}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--baseline", type=Path, required=True, help="Path to attractions_rows.sql")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    baseline = load_baseline(args.baseline)
    print(f"Baseline records parsed: {len(baseline)}")

    existing_ids: set[str] = set()
    if args.output.exists():
        existing_ids = {r["external_id"] for r in json.loads(args.output.read_text(encoding="utf-8"))}

    con = duckdb.connect()
    try:
        con.execute("INSTALL httpfs; LOAD httpfs; INSTALL spatial; LOAD spatial;")
        con.execute("SET s3_region='us-west-2';")
        con.execute("SET s3_access_key_id=''; SET s3_secret_access_key='';")
        load_places(con)
        rows, raw_count, lodging_count = query_candidates(con)
    finally:
        con.close()

    audit: Counter = Counter()
    category_hits: Counter = Counter()
    audit["raw_places_in_rome"] = raw_count
    audit["excluded_lodging"] = lodging_count
    candidates = build_candidates(rows, audit, category_hits)
    audit["in_scope_before_dedup"] = len(candidates)
    audit["excluded_non_tourist_taxonomy"] = raw_count - lodging_count - len(rows)

    kept, samples = deduplicate(candidates, baseline, audit)
    records = sorted(
        (to_record(c) for c in kept),
        key=lambda r: (r["interest"], r["name"], r["external_id"]),
    )
    verify_output(records, baseline)

    new_ids = {r["external_id"] for r in records}
    in_scope_ids = {f"overture:{c.external_id}" for c in candidates}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("\n== Extraction and deduplication audit ==")
    for key in sorted(audit):
        print(f"{key}: {audit[key]}")
    print("\nRows per taxonomy key that matched a mapping (pre-dedup):")
    for key in sorted(CATEGORY_MAP):
        print(f"  {key}: {category_hits.get(key, 0)}")
    print(f"\nWritten: {len(records)} records to {args.output}")
    print("By interest:", dict(Counter(r["interest"] for r in records)))
    print("Slug collisions within output:", sum(c > 1 for c in Counter(r["slug"] for r in records).values()))
    print(
        "Previous v6 external_ids: retained",
        len(existing_ids & new_ids),
        "dropped",
        len(existing_ids - new_ids),
        "(of dropped, still in-scope before dedup:", len((existing_ids - new_ids) & in_scope_ids), ")",
        "new", len(new_ids - existing_ids),
    )
    print_samples("deduplication pairs", samples)

    for interest in INTERESTS:
        sample_names = [r["name"] for r in records if r["interest"] == interest][:5]
        print(f"\n{interest}: {sum(r['interest'] == interest for r in records)} records, e.g. {sample_names}")


if __name__ == "__main__":
    main()
