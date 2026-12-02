#!/usr/bin/env python3
"""Extract cultural and visitor-facing Overture Places strictly inside Rome."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "assets/data/rome/overture-rome.v6.json"
RELEASE = "2026-11-18.0"
PLACES = f"s3://overturemaps-us-west-2/release/{RELEASE}/theme=places/type=place/*"
DIVISIONS = f"s3://overturemaps-us-west-2/release/{RELEASE}/theme=divisions/type=division_area/*"
ROME_DIVISION_ID = "6fe9e7a3-65c4-4a9c-9aa2-3dddad62e1ab"

# Keep the visitor-facing cultural, historic, religious, and public-space scope
# used by the preceding Rome extraction. Labels and interest buckets are fixed mappings.
CATEGORY_MAP = {
    "anglican_or_episcopal_place_of_worship": ("Church", "churches"),
    "aquarium": ("Aquarium", "culture"),
    "art_museum": ("Museum", "art"),
    "baptist_place_of_worship": ("Church", "churches"),
    "botanical_garden": ("Botanical garden", "nature"),
    "bridge": ("Bridge", "history"),
    "buddhist_place_of_worship": ("Place of worship", "churches"),
    "castle": ("Castle", "history"),
    "childrens_museum": ("Museum", "culture"),
    "christian_place_of_worship": ("Church", "churches"),
    "civilization_museum": ("Museum", "history"),
    "contemporary_art_museum": ("Museum", "art"),
    "hindu_place_of_worship": ("Place of worship", "churches"),
    "historic_site": ("Historic site", "history"),
    "history_museum": ("Museum", "history"),
    "jewish_place_of_worship": ("Synagogue", "churches"),
    "modern_art_museum": ("Museum", "art"),
    "monastery": ("Monastery", "churches"),
    "monument": ("Monument", "history"),
    "museum": ("Museum", "culture"),
    "muslim_place_of_worship": ("Mosque", "churches"),
    "national_park": ("Park", "nature"),
    "opera_and_ballet": ("Opera and ballet", "culture"),
    "palace": ("Palace", "history"),
    "park": ("Park", "nature"),
    "pentecostal_place_of_worship": ("Church", "churches"),
    "place_of_worship": ("Place of worship", "churches"),
    "protestant_place_of_worship": ("Church", "churches"),
    "public_fountain": ("Fountain", "culture"),
    "public_plaza": ("Piazza", "culture"),
    "roman_catholic_place_of_worship": ("Church", "churches"),
    "science_museum": ("Museum", "culture"),
    "sikh_place_of_worship": ("Place of worship", "churches"),
    "zoo": ("Zoo", "nature"),
}


def slugify(value: str) -> str:
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", ascii_value.lower()).strip("-")


def main() -> None:
    con = duckdb.connect()
    con.execute("INSTALL httpfs; LOAD httpfs; INSTALL spatial; LOAD spatial;")
    con.execute("SET s3_region='us-west-2';")
    con.execute("SET s3_access_key_id=''; SET s3_secret_access_key='';")

    category_sql = ",\n".join(
        f"('{key}', '{label.replace(chr(39), chr(39) * 2)}', '{interest}')"
        for key, (label, interest) in sorted(CATEGORY_MAP.items())
    )
    query = f"""
        WITH category_map(taxonomy_primary, category, interest) AS (
            VALUES {category_sql}
        ),
        rome AS (
            SELECT geometry
            FROM read_parquet('{DIVISIONS}')
            WHERE division_id = '{ROME_DIVISION_ID}'
              AND country = 'IT'
              AND subtype IN ('locality', 'county')
              AND names.primary IN ('Roma', 'Rome')
        ),
        neighborhoods AS (
            SELECT names.primary AS neighborhood, geometry
            FROM read_parquet('{DIVISIONS}')
            WHERE country = 'IT'
              AND subtype IN ('neighborhood', 'macrohood', 'microhood')
              AND names.primary IS NOT NULL
              AND bbox.xmin <= 12.86 AND bbox.xmax >= 12.23
              AND bbox.ymin <= 42.15 AND bbox.ymax >= 41.65
        ),
        places AS (
            SELECT p.*,
                   ST_Y(p.geometry) AS latitude,
                   ST_X(p.geometry) AS longitude,
                   p.geometry AS point_geom
            FROM read_parquet('{PLACES}') AS p
            WHERE p.geometry IS NOT NULL
              AND ST_X(p.geometry) BETWEEN 12.23 AND 12.86
              AND ST_Y(p.geometry) BETWEEN 41.65 AND 42.15
              AND p.operating_status = 'open'
              AND p.confidence > 0.7
              AND p.names.primary IS NOT NULL
        ),
        matched AS (
            SELECT p.*, cm.category, cm.interest,
                   (
                     SELECT n.neighborhood
                     FROM neighborhoods n
                     WHERE ST_Within(p.point_geom, n.geometry)
                     ORDER BY length(n.neighborhood), n.neighborhood
                     LIMIT 1
                   ) AS neighborhood
            FROM places p
            CROSS JOIN category_map cm
            WHERE p.taxonomy.primary = cm.taxonomy_primary
              AND EXISTS (
                  SELECT 1 FROM rome r
                  WHERE ST_Within(p.point_geom, r.geometry)
              )
        )
        SELECT id, names.primary AS name, latitude, longitude,
               COALESCE(neighborhood, addresses[1].locality) AS area,
               neighborhood, category, interest, taxonomy.primary AS taxonomy_primary
        FROM matched
        ORDER BY name, id
    """

    try:
        result = con.execute(query).fetchall()
        records = []
        for (
            external_id, name, latitude, longitude, area, neighborhood,
            category, interest, taxonomy_primary,
        ) in result:
            records.append({
                "external_id": f"overture:{external_id}",
                "source": "overture",
                "name": name,
                "slug": slugify(name),
                "area": area,
                "neighborhood": neighborhood,
                "category": category,
                "interest": interest,
                "description": "",
                "image_url": None,
                "latitude": latitude,
                "longitude": longitude,
                "visit_minutes": 45,
                "tags": [interest, slugify(taxonomy_primary)],
                "official_url": None,
                "highlight": None,
                "practical_note": None,
                "sight_type": "place",
                "shape_geojson": None,
                "translations": {},
            })
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.write_text(json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote {len(records):,} records to {OUTPUT}")
    finally:
        con.close()


if __name__ == "__main__":
    main()
