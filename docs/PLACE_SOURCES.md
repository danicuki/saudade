# Embedded Place and World-Outline Datasets: Sources and Licenses

Saudade ships a compact, offline geographical dataset under `src/contacts/placedata/`
(`cities.tsv.gz`, `countries.json`, `world_110m.json`, and `sources.json`, ~1.5 MB combined)
used by `src/contacts/places.py` and the **Places** (`#/places`) screen to resolve free-text
locations and draw the world map locally on the user's computer, with zero runtime network
requests and no external map tile servers.

`tools/build_places_data.py` is a developer-only build script that downloads and validates the
raw public files outside the git repository (`~/.cache/saudade-places-raw/`) and compiles
`src/contacts/placedata/` deterministically.

---

## Included Sources and Attribution

### 1. Cities, First-Level Regions, and Country Metadata — GeoNames
- **Publisher:** GeoNames (<https://www.geonames.org/>)
- **Datasets used:**
  - `cities15000.zip` — populated places with population > 15,000 or capitals (sub-city sections `PPLX` and historical/abandoned settlements `PPLH`/`PPLQ`/`PPLW` excluded), storing country code, first-level administrative region, canonical name, coordinates (`lat`, `lon`), population, capital rank, and Latin-script alternate names/exonyms;
  - `admin1CodesASCII.txt` — first-level administrative divisions (states, provinces, regions), paired with standard ISO 3166-2 / postal abbreviations;
  - `countryInfo.txt` — ISO 3166-1 alpha-2/alpha-3 country codes, capitals, continents, and national population counts.
- **Download URLs:**
  - <https://download.geonames.org/export/dump/cities15000.zip>
  - <https://download.geonames.org/export/dump/admin1CodesASCII.txt>
  - <https://download.geonames.org/export/dump/countryInfo.txt>
- **License:** **Creative Commons Attribution 4.0 International (CC BY 4.0)** (<https://creativecommons.org/licenses/by/4.0/>).
- **Attribution:** *Contains geographical data from GeoNames (<https://www.geonames.org/>), licensed under CC BY 4.0.*

### 2. Low-Resolution Country Outlines (1:110m) — Natural Earth
- **Publisher:** Natural Earth (<https://www.naturalearthdata.com/>)
- **Dataset used:** *1:110m Cultural Vectors — Admin 0 Countries* (`ne_110m_admin_0_countries`), quantized to 0.01° coordinates for offline map rendering.
- **Origin page:** <https://www.naturalearthdata.com/downloads/110m-cultural-vectors/>
- **License:** **Public Domain (CC0 1.0 Universal)** (<https://www.naturalearthdata.com/about/terms-of-use/>).
- **Attribution:** *Made with Natural Earth.*

### 3. Localized Country Names and Offline Phone Prefix Geocoding — Unicode CLDR / `libphonenumber`
- **Publisher:** The Libphonenumber Authors / Unicode Common Locale Data Repository (via the `phonenumbers` Python library already used by Saudade).
- **Usage:** Localized country display names (`pt`, `en`) and search aliases (`es`, `it`, `fr`, `de`) compiled into `countries.json`, plus offline phone-number country and area-code descriptions (`phonenumbers.geocoder`).
- **License:** **Apache License 2.0** / **Unicode License v3**.

---

## Data License Note for `src/contacts/placedata/`

While Saudade's source code is licensed under `AGPL-3.0-or-later` (`LICENSE`), the compiled
geographical files in `src/contacts/placedata/`:
- `cities.tsv.gz` and `countries.json` incorporate **GeoNames (CC BY 4.0)** and **CLDR / libphonenumber (Apache-2.0)** data and carry the attribution above (also displayed in the footer of the **Places** screen);
- `world_110m.json` is derived from **Natural Earth (Public Domain)**.
