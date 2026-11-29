# via discover — Rome CDN assets

This public repository serves static assets for **via discover** through GitHub Pages. Existing asset URLs live under `/assets/...`; the paths below are unchanged.

## Repository contents

| Path | Contents | Rights and provenance |
| --- | --- | --- |
| `assets/data/rome/overture-rome.v1.json` | Curated/filtered Rome place data derived from Overture Maps Foundation | Governed by applicable upstream data terms, not the proprietary asset terms. See [Overture data](#overture-maps-data) and [license references](licenses/README.md). |
| `assets/data/rome/overture-rome.v2.json` | Curated/filtered Rome place data derived from Overture Maps Foundation | Same upstream-license caveat as v1; feature-level contributor/license provenance is not embedded in these files. |
| `assets/data/rome/overture-rome.v3.json` | More strictly curated Rome attractions, deduplicated against the SQL reference supplied for this revision | Same upstream-license caveat as v1; v1, v2, and the supplied SQL source were left unchanged. |
| `assets/image/category-rome/*.webp` | 34 original category images | Created by Pooya Moradi Motlagh for via discover; All Rights Reserved. Hosted for app/CDN delivery only. |
| `assets/image/flag/{cn,de,es,fr,gb,it,jp,ru}.svg` | Eight country flag SVGs | Publicly available third-party assets; exact originating pack and license are not yet recorded and must be verified. No ownership claim is made. |
| `index.html` | Static asset index page | Original repository file, subject to the repository-specific terms in [`LICENSE`](LICENSE), except for third-party or upstream material. |
| `LICENSE` | Rights statement and exceptions | Separates original/proprietary material from data and third-party assets. |
| `licenses/` | Official upstream license references and attribution checklist | See [`licenses/README.md`](licenses/README.md). |

## Overture Maps data

The three JSON datasets are derived from Overture Maps Foundation data and filtered/transformed for via discover. Overture Places commonly uses **Community Data License Agreement — Permissive 2.0 (CDLA-Permissive-2.0)**. Overture may incorporate data from upstream contributors with different terms, including **Foursquare (Apache-2.0)** and **AllThePlaces (CC0-1.0)**. The applicable terms can vary by feature and upstream source.

The current JSON records identify their source as `overture`, but do not preserve the upstream contributor or license per feature. Therefore this repository does **not** assert that every record has the same upstream license. To establish feature-level provenance, inspect and retain the relevant source/contributor/license metadata from the exact Overture release or extract used. The release/extract used for these files is currently undocumented. Do not treat the generic `source` field as proof of the underlying contributor or license.

Official license references and a verification checklist are in [`licenses/`](licenses/README.md). When redistributing derived Overture data, review the relevant release terms and preserve any required notices/attribution, including applicable Apache-2.0 notices.

## Original assets and third-party flags

The 34 category WebP images in `assets/image/category-rome/` are original assets by Pooya Moradi Motlagh for via discover. They are All Rights Reserved and are publicly hosted solely for app/CDN delivery. No permission is granted for third-party scraping, hotlinking, redistribution, or commercial reuse without explicit written permission.

The eight SVGs in `assets/image/flag/` are publicly available third-party flag assets, not original work by the repository author. Their exact upstream pack and license remain to be verified; do not assume public availability means unrestricted reuse. See the checklist in [`licenses/README.md`](licenses/README.md).

## License overview

[`LICENSE`](LICENSE) applies to original repository material only, with explicit exceptions for Overture-derived data and third-party flag SVGs. It does not replace or override upstream licenses. See [`licenses/`](licenses/README.md) for official license texts/references.
