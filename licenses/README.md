# Upstream license references and attribution checklist

These references help identify applicable upstream terms; they do not establish which contributor supplied an individual feature in the repository's Overture-derived JSON. The exact Overture release/extract used here has not been recorded, and its original per-feature provenance must be consulted before making feature-specific claims.

## Overture Maps

- **CDLA-Permissive-2.0** — official license and text: [cdla.dev/permissive-2-0](https://cdla.dev/permissive-2-0/). A reference note is included in [`CDLA-Permissive-2.0.md`](CDLA-Permissive-2.0.md).
- **Apache License 2.0** — official full text: [apache.org/licenses/LICENSE-2.0](https://www.apache.org/licenses/LICENSE-2.0). A reference note is included in [`Apache-2.0.md`](Apache-2.0.md). If Foursquare-contributed material is present and redistributed, review and preserve applicable license and notice/attribution requirements.
- **CC0 1.0 Universal** — official text: [creativecommons.org/publicdomain/zero/1.0](https://creativecommons.org/publicdomain/zero/1.0/). This is relevant to AllThePlaces-contributed material where confirmed.
- Overture documentation: [docs.overturemaps.org](https://docs.overturemaps.org/); project site: [overturemaps.org](https://overturemaps.org/).

### Provenance verification checklist

- [ ] Record the exact Overture release, download date, and source extract/query used to create each Rome JSON version.
- [ ] Inspect source-level contributor/license metadata for the exact extract and join it to the derived feature identifiers where available.
- [ ] Do not infer a feature's contributor from the JSON's generic `"source":"overture"` field.
- [ ] Record verified contributor and license per feature in a non-breaking companion metadata file before asserting uniform terms.
- [ ] Preserve required notices/attribution for any Apache-2.0 material; review the upstream license conditions before redistribution.
- [ ] Re-check license terms when regenerating the datasets from a different Overture release.

No claim is made here that all records in either JSON file carry one identical license. Overture's dataset-level terms do not eliminate the need to inspect upstream component metadata.

## Flag SVG source verification

Files: `assets/image/flag/cn.svg`, `de.svg`, `es.svg`, `fr.svg`, `gb.svg`, `it.svg`, `jp.svg`, and `ru.svg`.

- [ ] Identify the exact upstream repository/package and version (for example, flag-icons or Twemoji only if confirmed).
- [ ] Check the source file headers and upstream license; do not infer a license from a flag's public availability.
- [ ] Add the verified source, author, license, and required notices here.

Until verified, treat these as third-party assets with unknown exact origin/license. They are not claimed as personal or via discover original artwork.

## Proprietary category images

The 34 WebP files under `assets/image/category-rome/` are original work by Pooya Moradi Motlagh for via discover. They are All Rights Reserved and served for app/CDN delivery only. The root [`LICENSE`](../LICENSE) states the restrictions and excludes upstream/third-party materials.
