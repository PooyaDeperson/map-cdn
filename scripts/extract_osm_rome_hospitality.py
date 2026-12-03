#!/usr/bin/env python3
"""Extract named Rome-area overnight accommodation from OSM.

Install the same Python dependencies as extract_osm_rome.py: osmium and shapely.
Run node scripts/extract-osm-rome-hospitality.mjs [--pbf PATH] [--output PATH].
If the PBF is absent, Overpass is queried instead. The companion metadata file
records attribution, query, source timestamp, and limitations.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import unicodedata
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

import osmium
from shapely.geometry import GeometryCollection, LineString, Point, Polygon
from shapely.ops import polygonize, unary_union

import extract_osm_rome as existing

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'assets/data/rome/hospitality/osm-rome-hospitality.v1.json'
BASELINE = ROOT / 'assets/data/rome/osm-rome.v1.json'
BBOX = (12.2, 41.6, 12.9, 42.15)
OVERPASS_BBOX = '41.6,12.2,42.15,12.9'
ENDPOINT = 'https://overpass.kumi.systems/api/interpreter'
TOURISM = {'hotel', 'guest_house', 'bed_and_breakfast', 'hostel', 'apartment', 'motel', 'resort', 'chalet', 'camp_site', 'caravan_site', 'alpine_hut', 'wilderness_hut'}
STAY_TYPES = ('hotel', 'bed_and_breakfast', 'guest_house', 'hostel', 'apartment', 'motel', 'resort', 'chalet', 'camp_site', 'caravan_site', 'monastery_stay', 'hut')
NAME_KEYS = ('name:en', 'name', 'name:it', 'official_name', 'brand')
QUERY = f'''[out:json][timeout:300];
(
  nwr["tourism"~"^({'|'.join(sorted(TOURISM))})$"]({OVERPASS_BBOX});
  nwr["amenity"="love_hotel"]({OVERPASS_BBOX});
  nwr["amenity"="monastery"]({OVERPASS_BBOX});
  nwr["historic"="monastery"]({OVERPASS_BBOX});
  nwr["building"="hotel"]({OVERPASS_BBOX});
  relation["place"~"^(quarter|suburb)$"]({OVERPASS_BBOX});
  way["place"~"^(quarter|suburb)$"]({OVERPASS_BBOX});
  relation["boundary"="administrative"]["admin_level"="8"]["name"="Roma"]({OVERPASS_BBOX});
);
out geom;'''


def clean(value):
    return str(value).strip() if value is not None else ''


def classify(tags):
    if any(key.startswith(('disused:tourism', 'abandoned:tourism', 'was:tourism', 'removed:tourism', 'demolished:')) for key in tags):
        return None
    if tags.get('shelter_type') in {'picnic_shelter', 'public_transport', 'weather_shelter'}:
        return None
    if not any(clean(tags.get(key)) for key in NAME_KEYS):
        return None
    tourism = clean(tags.get('tourism'))
    monastery = tags.get('amenity') == 'monastery' or tags.get('historic') == 'monastery'
    if monastery and any(clean(tags.get(key)) for key in ('tourism', 'guest_house', 'beds', 'rooms')):
        return 'monastery_stay', tourism or 'monastery'
    if tourism in TOURISM:
        if tourism == 'guest_house' and (tags.get('guest_house') == 'bed_and_breakfast' or tags.get('bed_and_breakfast') == 'yes'):
            return 'bed_and_breakfast', tourism
        if tourism in {'alpine_hut', 'wilderness_hut'}:
            return 'hut', tourism
        return tourism, tourism
    if tags.get('amenity') == 'love_hotel':
        return 'hotel', 'love_hotel'
    if tags.get('building') == 'hotel' and clean(tags.get('name')) and not tags.get('office') and not any(k.startswith(('disused:', 'abandoned:', 'was:')) for k in tags):
        return 'hotel', 'hotel'
    return None


def line_geometry(coords):
    points = [(p['lon'], p['lat']) for p in coords if 'lon' in p and 'lat' in p]
    if len(points) == 1:
        return Point(points[0])
    if len(points) >= 4 and points[0] == points[-1]:
        poly = Polygon(points)
        return poly if poly.is_valid else poly.buffer(0)
    return LineString(points) if len(points) >= 2 else None


def element_geometry(element):
    if element['type'] == 'node':
        return Point(element['lon'], element['lat']) if 'lon' in element and 'lat' in element else None
    if element['type'] == 'way':
        return line_geometry(element.get('geometry', []))
    members = element.get('members', [])
    lines, inner, rest = [], [], []
    for member in members:
        if member['type'] == 'node' and 'lon' in member and 'lat' in member:
            rest.append(Point(member['lon'], member['lat']))
        elif member.get('geometry'):
            coords = [(p['lon'], p['lat']) for p in member['geometry'] if 'lon' in p and 'lat' in p]
            if len(coords) >= 2:
                line = LineString(coords)
                (inner if member.get('role') == 'inner' else lines).append(line)
    try:
        outer_polys = list(polygonize(unary_union(lines))) if lines else []
        inner_polys = list(polygonize(unary_union(inner))) if inner else []
        if outer_polys:
            geom = unary_union(outer_polys)
            if inner_polys:
                geom = geom.difference(unary_union(inner_polys))
            return geom
        parts = lines + inner + rest
        return unary_union(parts) if parts else None
    except Exception:
        return GeometryCollection(lines + inner + rest) if lines or inner or rest else None


def inside(lon, lat):
    return BBOX[0] <= lon <= BBOX[2] and BBOX[1] <= lat <= BBOX[3]


def fetch_overpass(endpoint):
    url = endpoint + '?' + urllib.parse.urlencode({'data': QUERY})
    request = urllib.request.Request(url, headers={'User-Agent': 'via-discover-osm-hospitality/1.0'})
    with urllib.request.urlopen(request, timeout=360) as response:
        data = json.load(response)
    if 'elements' not in data or 'remark' in data:
        raise RuntimeError(f"Incomplete Overpass response: {data.get('remark', 'missing elements')}")
    return data['elements'], data.get('osm3s', {}).get('timestamp_osm_base')


def read_pbf(path):
    # Build area geometries with the same pyosmium polygon assembly as the attractions extractor.
    # A second pass resolves non-area relations and their members, without retaining all PBF ways.
    wanted_nodes, wanted_ways, relations = set(), set(), []
    processor = osmium.FileProcessor(str(path), osmium.osm.RELATION)
    for obj in processor:
        if classify(dict(obj.tags)):
            members = [(m.type, m.ref, m.role) for m in obj.members]
            relations.append((obj.id, dict(obj.tags), members))
            wanted_nodes.update(ref for typ, ref, _ in members if typ == 'n')
            wanted_ways.update(ref for typ, ref, _ in members if typ == 'w')
    nodes, ways, elements = {}, {}, []
    processor = osmium.FileProcessor(str(path), osmium.osm.NODE | osmium.osm.WAY | osmium.osm.RELATION)
    factory = osmium.geom.WKBFactory()
    named = osmium.filter.KeyFilter(*NAME_KEYS).enable_for(osmium.osm.NODE | osmium.osm.WAY)
    for obj in processor.with_areas(osmium.filter.KeyFilter('name')).with_filter(named):
        if isinstance(obj, osmium.osm.Area):
            tags = dict(obj.tags)
            is_region = tags.get('place') in {'quarter', 'suburb'} or existing.is_rome_boundary(tags)
            if is_region:
                try:
                    geom = existing.area_geometry(obj, factory)
                    elements.append({'type': 'area', 'id': obj.orig_id(), 'tags': tags, '_geometry': geom})
                except RuntimeError:
                    pass
        elif isinstance(obj, osmium.osm.Node):
            tags = dict(obj.tags)
            if obj.location.valid() and classify(tags) and inside(obj.location.lon, obj.location.lat):
                elements.append({'type': 'node', 'id': obj.id, 'tags': tags, '_geometry': Point(obj.location.lon, obj.location.lat)})
        elif isinstance(obj, osmium.osm.Way):
            tags = dict(obj.tags)
            if not classify(tags):
                continue
            coords = [{'lon': n.location.lon, 'lat': n.location.lat} for n in obj.nodes if n.location.valid()]
            geom = line_geometry(coords)
            if geom is not None and not geom.is_empty and inside(geom.centroid.x, geom.centroid.y):
                elements.append({'type': 'way', 'id': obj.id, 'tags': tags, '_geometry': geom})
    member_filter = osmium.filter.IdFilter(wanted_nodes | wanted_ways)
    processor = osmium.FileProcessor(str(path), osmium.osm.NODE | osmium.osm.WAY)
    for obj in processor.with_locations().with_filter(member_filter):
        if isinstance(obj, osmium.osm.Node) and obj.id in wanted_nodes and obj.location.valid():
            nodes[obj.id] = Point(obj.location.lon, obj.location.lat)
        elif isinstance(obj, osmium.osm.Way) and obj.id in wanted_ways:
            coords = [{'lon': n.location.lon, 'lat': n.location.lat} for n in obj.nodes if n.location.valid()]
            geom = line_geometry(coords)
            if geom is not None and not geom.is_empty:
                ways[obj.id] = geom
    for ident, tags, members in relations:
        parts = [nodes.get(ref) if typ == 'n' else ways.get(ref) if typ == 'w' else None for typ, ref, _ in members]
        parts = [p for p in parts if p is not None and not p.is_empty]
        if parts:
            geom = unary_union(parts)
            if inside(geom.centroid.x, geom.centroid.y):
                elements.append({'type': 'relation', 'id': ident, 'tags': tags, '_geometry': geom})
    return elements


def normalize(value):
    value = unicodedata.normalize('NFKD', value).encode('ascii', 'ignore').decode().casefold()
    return ' '.join(re.findall(r'[a-z0-9]+', value))


def names(tags):
    return {normalize(clean(tags.get(k))) for k in NAME_KEYS if clean(tags.get(k))} - {''}


def deduplicate(candidates):
    # Prefer more complete source objects; never merge two same-type properties.
    candidates.sort(key=lambda c: (-len([v for v in c['tags'].values() if clean(v)]), c['type'] == 'node', c['type'], c['id']))
    cells = defaultdict(list)
    kept = []
    for c in candidates:
        point = c['geometry'].centroid
        cell = (math.floor(point.y / 0.001), math.floor(point.x / 0.001))
        duplicate = False
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                for other in cells[(cell[0] + dy, cell[1] + dx)]:
                    if c['type'] == other['type'] or 'node' not in {c['type'], other['type']}:
                        continue
                    q = other['geometry'].centroid
                    if names(c['tags']) & names(other['tags']) and existing.haversine_meters(point.y, point.x, q.y, q.x) <= 60:
                        duplicate = True
                        break
                if duplicate:
                    break
            if duplicate:
                break
        if not duplicate:
            kept.append(c)
            cells[cell].append(c)
    return kept


def make_record(c, region):
    tags = c['tags']
    p = c['geometry'].centroid
    kind, raw = classify(tags)
    result = {'id': f"osm:{c['type']}/{c['id']}", 'name': next(clean(tags.get(k)) for k in NAME_KEYS if clean(tags.get(k))), 'stayType': kind, 'rawTourism': raw, 'neighborhood': region, 'lat': round(p.y, 6), 'lng': round(p.x, 6)}
    for key, tag in [('name_en', 'name:en'), ('name_it', 'name:it')]:
        if clean(tags.get(tag)):
            result[key] = clean(tags[tag])
    stars = clean(tags.get('stars'))
    if re.fullmatch(r'[1-5](?:\.0+)?', stars):
        result['stars'] = int(float(stars))
    street = ' '.join(filter(None, (clean(tags.get('addr:street')), clean(tags.get('addr:housenumber')))))
    address = ', '.join(filter(None, (street, clean(tags.get('addr:postcode')))))
    if address:
        result['address'] = address
    for field, keys in {'website': ('website', 'contact:website'), 'phone': ('phone', 'contact:phone'), 'rooms': ('rooms',), 'beds': ('beds',), 'wheelchair': ('wheelchair',), 'internetAccess': ('internet_access',), 'wikipedia': ('wikipedia',), 'wikidata': ('wikidata',)}.items():
        value = next((clean(tags.get(k)) for k in keys if clean(tags.get(k))), '')
        if value:
            result[field] = int(value) if field in {'rooms', 'beds'} and value.isdigit() else value
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pbf', type=Path, default=existing.DEFAULT_PBF)
    parser.add_argument('--output', type=Path, default=OUTPUT)
    parser.add_argument('--overpass', default=ENDPOINT)
    args = parser.parse_args()
    baseline = json.loads(BASELINE.read_text(encoding='utf-8'))
    centers = defaultdict(list)
    for row in baseline:
        if row.get('neighborhood'):
            centers[row['neighborhood']].append((row['longitude'], row['latitude']))
    centers = {name: (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)) for name, pts in centers.items()}
    if args.pbf.exists() and args.pbf.stat().st_size:
        print(f'Reading local PBF: {args.pbf}', file=sys.stderr)
        reader = osmium.io.Reader(str(args.pbf), osmium.osm.NOTHING)
        timestamp = reader.header().get('osmosis_replication_timestamp') or None
        reader.close()
        elements, source = read_pbf(args.pbf), 'Geofabrik Central Italy PBF'
    else:
        print(f'PBF unavailable; querying {args.overpass}', file=sys.stderr)
        elements, timestamp = fetch_overpass(args.overpass)
        source = args.overpass
    regions, rome, candidates = [], [], []
    for element in elements:
        tags = element.get('tags', {})
        is_region = tags.get('place') in {'quarter', 'suburb'} and tags.get('name') in centers
        is_rome = existing.is_rome_boundary(tags)
        classification = classify(tags)
        if not (is_region or is_rome or classification):
            continue
        geom = element.get('_geometry') or element_geometry(element)
        if geom is None or geom.is_empty:
            continue
        if is_rome and geom.geom_type in {'Polygon', 'MultiPolygon'}:
            rome.append(existing.Region.build('Roma', 'comune', geom))
        if is_region and geom.geom_type in {'Polygon', 'MultiPolygon'}:
            regions.append(existing.Region.build(tags['name'], tags['place'], geom))
        if classification and element['type'] in {'node', 'way', 'relation'} and inside(geom.centroid.x, geom.centroid.y):
            candidates.append({'type': element['type'], 'id': element['id'], 'tags': tags, 'geometry': geom})
    if not regions or not rome:
        raise RuntimeError('Rome boundary or neighborhood polygons unavailable; refusing incomplete extraction')
    selected = existing.select_regions(regions, max(rome, key=lambda r: r.geometry.area))
    kept = deduplicate(candidates)
    records = []
    fallback_count = 0
    for item in kept:
        point = item['geometry'].centroid
        region = existing.find_region(selected, point.x, point.y)
        if region:
            neighborhood = region.name
        else:
            fallback_count += 1
            neighborhood = min(centers, key=lambda name: existing.haversine_meters(point.y, point.x, centers[name][1], centers[name][0]))
        records.append(make_record(item, neighborhood))
    records.sort(key=lambda r: (r['name'].casefold(), r['id']))
    if not records:
        raise RuntimeError('No records found; refusing to write an empty dataset')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(records, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    meta = {'source': source, 'osm_base_timestamp': timestamp, 'copyright': '© OpenStreetMap contributors', 'attribution_url': 'https://www.openstreetmap.org/copyright', 'license': 'ODbL-1.0', 'license_url': 'https://opendatacommons.org/licenses/odbl/1-0/', 'bbox': list(BBOX), 'neighborhood_method': 'Attractions extractor polygon containment with quarter priority; fallback to nearest mean coordinate of existing attractions for each of its 106 neighborhood labels.', 'fallback_count': fallback_count, 'overpass_query': QUERY if source == args.overpass else None}
    args.output.with_suffix('.metadata.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'output': str(args.output.resolve()), 'count': len(records), 'byStayType': {t: sum(r['stayType'] == t for r in records) for t in STAY_TYPES}, 'topNeighborhoods': Counter(r['neighborhood'] for r in records).most_common(15), 'candidates': len(candidates), 'fallbackNeighborhoods': fallback_count}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
