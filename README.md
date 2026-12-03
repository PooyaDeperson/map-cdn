# via discover — Rome CDN assets

This public repository serves static assets for **via discover** through GitHub Pages. Existing asset URLs live under `/assets/...`; the paths below are unchanged.

## Repository contents

| Path | Contents | Rights and provenance |
| --- | --- | --- |
| `assets/data/rome/osm-rome.v1.json` | Rome place data derived from OpenStreetMap | © OpenStreetMap contributors; available under the Open Database License (ODbL). See [OpenStreetMap data](#openstreetmap-data). |
| `assets/data/rome/hospitality/osm-rome-hospitality.v1.json` | Named Rome-area lodging records derived from OpenStreetMap | © OpenStreetMap contributors; available under the ODbL. Source and extraction details are in the adjacent metadata file. |
| `assets/data/rome/overture-rome.v1.json` | Curated/filtered Rome place data derived from Overture Maps Foundation | Governed by applicable upstream data terms, not the proprietary asset terms. See [Overture data](#overture-maps-data) and [license references](licenses/README.md). |
| `assets/data/rome/overture-rome.v2.json` | Curated/filtered Rome place data derived from Overture Maps Foundation | Same upstream-license caveat as v1; feature-level contributor/license provenance is not embedded in these files. |
| `assets/data/rome/overture-rome.v3.json` | More strictly curated Rome attractions, deduplicated against the SQL reference supplied for that revision | Same upstream-license caveat as v1; v1, v2, and the supplied SQL source were left unchanged. |
| `assets/data/rome/overture-rome.v4.json` | Additive expansion of v3 with 2,299 distinct Overture POIs, filtered to the Roma locality and Vatican City and deduplicated against the supplied SQL reference | Derived from Overture release `2026-11-18.0`; see the provenance sidecar for query, filtering, and per-feature contributor/license metadata. |
| `assets/data/rome/overture-rome.v4.provenance.json` | Release/query details and source provenance for the 2,299 records added in v4 | Preserves Overture feature-level source, contributor, and license fields when present. The copied v3 records retain their original provenance state. |
| `assets/image/category-rome/*.webp` | 34 original category images | Created by Pooya Moradi Motlagh for via discover; All Rights Reserved. Hosted for app/CDN delivery only. |
| `assets/image/flag/{cn,de,es,fr,gb,it,jp,ru}.svg` | Eight country flag SVGs | Publicly available third-party assets; exact originating pack and license are not yet recorded and must be verified. No ownership claim is made. |
| `index.html` | Static asset index page | Original repository file, subject to the repository-specific terms in [`LICENSE`](LICENSE), except for third-party or upstream material. |
| `LICENSE` | Rights statement and exceptions | Separates original/proprietary material from data and third-party assets. |
| `licenses/` | Official upstream license references and attribution checklist | See [`licenses/README.md`](licenses/README.md). |

## OpenStreetMap data

[`osm-rome.v1.json`](assets/data/rome/osm-rome.v1.json) contains data derived from OpenStreetMap. **© [OpenStreetMap contributors](https://www.openstreetmap.org/copyright)**. The data is available under the [Open Data Commons Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/); it is not subject to the proprietary terms for original repository assets.

When using or redistributing this data, credit OpenStreetMap and its contributors and make clear that the data is available under the ODbL. Distributing a modified or derived database may trigger the ODbL's share-alike and other obligations. Follow the [OSMF attribution guidelines](https://osmfoundation.org/wiki/Licence/Attribution_Guidelines) for the way the data is used, and review the license for the full conditions. The source extract and download date are not documented in the original attractions dataset.

The lodging dataset can be regenerated with `node scripts/extract-osm-rome-hospitality.mjs`. It requires Python with `osmium` and `shapely` installed, and accepts `--pbf PATH`, `--output PATH`, and `--overpass URL`. Without a local PBF it queries Overpass. Neighborhoods use the attractions extractor's polygon rules where available, then fall back to the nearest mean coordinate of attractions in each existing neighborhood; those approximate fallback centers are not official boundaries.

## Overture Maps data

The four JSON datasets are derived from Overture Maps Foundation data and filtered/transformed for via discover. Overture Places commonly uses **Community Data License Agreement — Permissive 2.0 (CDLA-Permissive-2.0)**. Overture may incorporate data from upstream contributors with different terms, including **Foursquare (Apache-2.0)** and **AllThePlaces (CC0-1.0)**. The applicable terms can vary by feature and upstream source.

Version 4 contains the unchanged 93 records from v3 plus 2,299 additions from Overture release `2026-11-18.0`, downloaded with the official `overturemaps` CLI. The additions are limited to the Overture Roma locality boundary and Vatican City enclave, filtered to visitor-facing cultural, historic, religious, and public-space categories, then deduplicated against the supplied SQL reference and v3. Per-feature source/contributor/license information for v4 additions is in [`overture-rome.v4.provenance.json`](assets/data/rome/overture-rome.v4.provenance.json).

The v1-v3 records do not preserve upstream contributor/license metadata per feature, and v4's copied v3 rows remain unchanged. Therefore this repository does **not** assert that every record has the same upstream license. Review the feature-level metadata and applicable upstream terms before redistribution; do not treat the generic `source` field as proof of the underlying contributor or license.

Official license references and a verification checklist are in [`licenses/`](licenses/README.md). When redistributing derived Overture data, review the relevant release terms and preserve any required notices/attribution, including applicable Apache-2.0 notices.

## Original assets and third-party flags

The 34 category WebP images in `assets/image/category-rome/` are original assets by Pooya Moradi Motlagh for via discover. They are All Rights Reserved and are publicly hosted solely for app/CDN delivery. No permission is granted for third-party scraping, hotlinking, redistribution, or commercial reuse without explicit written permission.

The eight SVGs in `assets/image/flag/` are publicly available third-party flag assets, not original work by the repository author. Their exact upstream pack and license remain to be verified; do not assume public availability means unrestricted reuse. See the checklist in [`licenses/README.md`](licenses/README.md).

## License overview

[`LICENSE`](LICENSE) applies to original repository material only, with explicit exceptions for OpenStreetMap- and Overture-derived data and third-party flag SVGs. It does not replace or override upstream licenses. See [`licenses/`](licenses/README.md) for official license texts/references.
