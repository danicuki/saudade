"""Developer build tool: compile public GeoNames and Natural Earth datasets into
`src/contacts/placedata/`.

Usage (developers only; never imported or called at runtime):

    uv run --no-sync python tools/build_places_data.py
    uv run --no-sync python tools/build_places_data.py --raw-dir ~/.cache/saudade-places-raw --offline

All downloaded inputs are treated strictly as untrusted data:
- Hard byte limits on HTTP downloads and uncompressed archive members;
- Row caps, column count checks, finite coordinate bounds, and ISO code checks;
- Raw downloads live outside the git tree (`~/.cache/saudade-places-raw/` by default);
- Output files (`cities.tsv.gz`, `countries.json`, `world_110m.json`, `sources.json`) are
  deterministic (`mtime=0`, sorted keys/lines) and stay under 2 MB combined.

See `docs/PLACE_SOURCES.md` for full license verification and attribution.
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import re
import unicodedata
import urllib.request
import zipfile
from collections import defaultdict
from pathlib import Path

import phonenumbers
from phonenumbers import geocoder

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "src" / "contacts" / "placedata"
DEFAULT_RAW = Path.home() / ".cache" / "saudade-places-raw"
USER_AGENT = "saudade-places-builder/0.1 (+https://github.com)"

MAX_DOWNLOAD_BYTES = 16 * 1024 * 1024
MAX_MEMBER_BYTES = 32 * 1024 * 1024
MAX_ROWS = 200_000
BUDGET_BYTES = 3 * 1024 * 1024

EXCLUDED_FEATURE_CODES = frozenset({"PPLX", "PPLQ", "PPLW", "PPLH"})

SOURCE_METADATA = [
    {
        "id": "geonames_cities15000",
        "filename": "cities15000.zip",
        "url": "https://download.geonames.org/export/dump/cities15000.zip",
        "origin": "https://www.geonames.org/",
        "publisher": "GeoNames",
        "license": "CC-BY-4.0",
        "attribution": "Contains information from GeoNames (https://www.geonames.org/), licensed under CC BY 4.0.",
    },
    {
        "id": "geonames_admin1",
        "filename": "admin1CodesASCII.txt",
        "url": "https://download.geonames.org/export/dump/admin1CodesASCII.txt",
        "origin": "https://www.geonames.org/",
        "publisher": "GeoNames",
        "license": "CC-BY-4.0",
        "attribution": "Contains first-level administrative division names from GeoNames (CC BY 4.0).",
    },
    {
        "id": "geonames_countries",
        "filename": "countryInfo.txt",
        "url": "https://download.geonames.org/export/dump/countryInfo.txt",
        "origin": "https://www.geonames.org/",
        "publisher": "GeoNames",
        "license": "CC-BY-4.0",
        "attribution": "Contains country metadata from GeoNames (CC BY 4.0); localized country names via Unicode CLDR / libphonenumber (Apache-2.0).",
    },
    {
        "id": "natural_earth_110m_countries",
        "filename": "ne_110m_admin_0_countries.geojson",
        "url": "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_110m_admin_0_countries.geojson",
        "origin": "https://www.naturalearthdata.com/downloads/110m-cultural-vectors/",
        "publisher": "Natural Earth",
        "license": "Public Domain (CC0-1.0)",
        "attribution": "Made with Natural Earth (1:110m Admin 0 Countries, public domain).",
    },
]

# GeoNames uses numeric admin1 codes for several major countries where people routinely write
# standard 2- or 3-letter postal / ISO 3166-2 codes ("SP", "RJ", "MG", "ON", "BC", "NSW").
POSTAL_ADMIN1: dict[str, dict[str, tuple[str, str]]] = {
    "BR": {
        "01": ("AC", "Acre"),
        "02": ("AL", "Alagoas"),
        "03": ("AP", "Amapá"),
        "04": ("AM", "Amazonas"),
        "05": ("BA", "Bahia"),
        "06": ("CE", "Ceará"),
        "07": ("DF", "Distrito Federal"),
        "08": ("ES", "Espírito Santo"),
        "11": ("MS", "Mato Grosso do Sul"),
        "13": ("MA", "Maranhão"),
        "14": ("MT", "Mato Grosso"),
        "15": ("MG", "Minas Gerais"),
        "16": ("PA", "Pará"),
        "17": ("PB", "Paraíba"),
        "18": ("PR", "Paraná"),
        "20": ("PI", "Piauí"),
        "21": ("RJ", "Rio de Janeiro"),
        "22": ("RN", "Rio Grande do Norte"),
        "23": ("RS", "Rio Grande do Sul"),
        "24": ("RO", "Rondônia"),
        "25": ("RR", "Roraima"),
        "26": ("SC", "Santa Catarina"),
        "27": ("SP", "São Paulo"),
        "28": ("SE", "Sergipe"),
        "29": ("GO", "Goiás"),
        "30": ("PE", "Pernambuco"),
        "31": ("TO", "Tocantins"),
    },
    "CA": {
        "01": ("AB", "Alberta"),
        "02": ("BC", "British Columbia"),
        "03": ("MB", "Manitoba"),
        "04": ("NB", "New Brunswick"),
        "05": ("NL", "Newfoundland and Labrador"),
        "07": ("NS", "Nova Scotia"),
        "08": ("ON", "Ontario"),
        "09": ("PE", "Prince Edward Island"),
        "10": ("QC", "Quebec"),
        "11": ("SK", "Saskatchewan"),
        "12": ("YT", "Yukon"),
        "13": ("NT", "Northwest Territories"),
        "14": ("NU", "Nunavut"),
    },
    "AU": {
        "01": ("ACT", "Australian Capital Territory"),
        "02": ("NSW", "New South Wales"),
        "03": ("NT", "Northern Territory"),
        "04": ("QLD", "Queensland"),
        "05": ("SA", "South Australia"),
        "06": ("TAS", "Tasmania"),
        "07": ("VIC", "Victoria"),
        "08": ("WA", "Western Australia"),
    },
}

# Common informal country abbreviations and exonyms across PT/EN/ES/IT/FR/DE.
EXTRA_COUNTRY_ALIASES: dict[str, tuple[str, ...]] = {
    "US": ("usa", "eua", "u s a", "u s", "estados unidos da america", "united states of america", "america"),
    "GB": ("uk", "u k", "great britain", "gra bretanha", "britain", "england", "inglaterra", "scotland", "escocia", "wales", "pais de gales", "northern ireland"),
    "AE": ("uae", "eau", "emirados arabes", "emirados arabes unidos", "united arab emirates"),
    "NL": ("holanda", "paises baixos", "netherlands", "the netherlands", "holland", "nederland"),
    "CH": ("suica", "switzerland", "schweiz", "suisse", "svizzera", "suiza"),
    "DE": ("alemanha", "germany", "deutschland", "alemania", "germania", "allemagne"),
    "CZ": ("republica tcheca", "chequia", "tchequia", "czechia", "czech republic"),
    "KR": ("coreia do sul", "south korea", "republic of korea", "korea"),
    "ZA": ("africa do sul", "south africa", "rsa"),
    "NZ": ("nova zelandia", "new zealand", "aotearoa"),
    "RU": ("russia", "federacao russa"),
}

# Portuguese and English display names for major cities where exonyms are expected in the UI.
CITY_DISPLAY_NAMES: dict[str, dict[str, str]] = {
    "PT:Lisbon": {"pt": "Lisboa", "en": "Lisbon"},
    "GB:London": {"pt": "Londres", "en": "London"},
    "GB:Edinburgh": {"pt": "Edimburgo", "en": "Edinburgh"},
    "US:New York City": {"pt": "Nova York", "en": "New York"},
    "IT:Milan": {"pt": "Milão", "en": "Milan"},
    "IT:Rome": {"pt": "Roma", "en": "Rome"},
    "IT:Turin": {"pt": "Turim", "en": "Turin"},
    "IT:Florence": {"pt": "Florença", "en": "Florence"},
    "IT:Venice": {"pt": "Veneza", "en": "Venice"},
    "IT:Naples": {"pt": "Nápoles", "en": "Naples"},
    "IT:Genoa": {"pt": "Gênova", "en": "Genoa"},
    "ES:Sevilla": {"pt": "Sevilha", "en": "Seville"},
    "DE:Munich": {"pt": "Munique", "en": "Munich"},
    "DE:Berlin": {"pt": "Berlim", "en": "Berlin"},
    "DE:Cologne": {"pt": "Colônia", "en": "Cologne"},
    "DE:Frankfurt am Main": {"pt": "Frankfurt", "en": "Frankfurt"},
    "AT:Vienna": {"pt": "Viena", "en": "Vienna"},
    "CH:Zurich": {"pt": "Zurique", "en": "Zurich"},
    "CH:Geneva": {"pt": "Genebra", "en": "Geneva"},
    "BE:Brussels": {"pt": "Bruxelas", "en": "Brussels"},
    "NL:Amsterdam": {"pt": "Amsterdã", "en": "Amsterdam"},
    "NL:The Hague": {"pt": "Haia", "en": "The Hague"},
    "DK:Copenhagen": {"pt": "Copenhague", "en": "Copenhagen"},
    "SE:Stockholm": {"pt": "Estocolmo", "en": "Stockholm"},
    "CZ:Prague": {"pt": "Praga", "en": "Prague"},
    "PL:Warsaw": {"pt": "Varsóvia", "en": "Warsaw"},
    "GR:Athens": {"pt": "Atenas", "en": "Athens"},
    "RU:Moscow": {"pt": "Moscou", "en": "Moscow"},
    "JP:Tokyo": {"pt": "Tóquio", "en": "Tokyo"},
    "CN:Beijing": {"pt": "Pequim", "en": "Beijing"},
    "MX:Mexico City": {"pt": "Cidade do México", "en": "Mexico City"},
    "PA:Panama": {"pt": "Cidade do Panamá", "en": "Panama City"},
    "ZA:Cape Town": {"pt": "Cidade do Cabo", "en": "Cape Town"},
}

_LATIN_ALT_RE = re.compile(r"^[A-Za-zÀ-ÖØ-öø-ÿĀ-žḀ-ỿ' .\-]+$")


def norm_place_token(raw: str) -> str:
    """Accent-free, lowercase alphanumeric phrase used to index cities, regions, and countries."""
    text = (raw or "").strip()
    if not text:
        return ""
    for src, dst in (("ß", "ss"), ("ẞ", "ss"), ("ø", "o"), ("Ø", "o"), ("ł", "l"), ("Ł", "l"), ("đ", "d"), ("Đ", "d"), ("æ", "ae"), ("Æ", "ae"), ("œ", "oe"), ("Œ", "oe")):
        text = text.replace(src, dst)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return " ".join(re.findall(r"[a-z0-9]+", text))


def _read_zip_member(zf: zipfile.ZipFile, name: str, max_bytes: int = MAX_MEMBER_BYTES) -> bytes:
    info = zf.getinfo(name)
    if info.file_size > max_bytes:
        raise ValueError(f"zip member {name} exceeds {max_bytes} bytes ({info.file_size})")
    out = bytearray()
    with zf.open(info) as fp:
        while True:
            chunk = fp.read(262_144)
            if not chunk:
                break
            out.extend(chunk)
            if len(out) > max_bytes:
                raise ValueError(f"zip member {name} exceeded {max_bytes} bytes while reading")
    return bytes(out)


def download_raw(raw_dir: Path, *, offline: bool = False) -> None:
    raw_dir.mkdir(parents=True, exist_ok=True)
    for item in SOURCE_METADATA:
        dest = raw_dir / item["filename"]
        if dest.is_file():
            sz = dest.stat().st_size
            if sz <= 0 or sz > MAX_DOWNLOAD_BYTES:
                raise ValueError(f"{dest} has invalid size {sz} (limit {MAX_DOWNLOAD_BYTES})")
            continue
        if offline:
            raise FileNotFoundError(f"missing cached file in --offline mode: {dest}")
        req = urllib.request.Request(item["url"], headers={"User-Agent": USER_AGENT})
        part = dest.with_suffix(dest.suffix + ".part")
        total = 0
        try:
            with urllib.request.urlopen(req, timeout=90) as resp, open(part, "wb") as out:
                while True:
                    chunk = resp.read(262_144)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_DOWNLOAD_BYTES:
                        raise ValueError(f"{item['filename']} exceeds {MAX_DOWNLOAD_BYTES} bytes")
                    out.write(chunk)
            if total == 0:
                raise ValueError(f"empty download for {item['filename']}")
            part.replace(dest)
        finally:
            part.unlink(missing_ok=True)


def _polygon_ring_area_and_centroid(ring: list[list[float]]) -> tuple[float, float, float]:
    """Planar signed area and centroid of a `[lon, lat]` polygon ring."""
    n = len(ring)
    if n < 4:
        return 0.0, 0.0, 0.0
    area2 = 0.0
    cx = 0.0
    cy = 0.0
    for i in range(n - 1):
        x0, y0 = ring[i]
        x1, y1 = ring[i + 1]
        cross = x0 * y1 - x1 * y0
        area2 += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    if abs(area2) < 1e-9:
        avg_x = sum(p[0] for p in ring) / n
        avg_y = sum(p[1] for p in ring) / n
        return 0.0, avg_x, avg_y
    area = 0.5 * area2
    return abs(area), cx / (3.0 * area2), cy / (3.0 * area2)


def parse_world_geojson(path: Path) -> tuple[list[dict], dict[str, tuple[float, float]]]:
    """Validate and quantize Natural Earth 1:110m countries GeoJSON -> `(shapes, {iso2: (lat, lon)})`."""
    size = path.stat().st_size
    if size <= 10_000 or size > MAX_DOWNLOAD_BYTES:
        raise ValueError(f"unexpected Natural Earth GeoJSON size: {size}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("type") != "FeatureCollection":
        raise ValueError("Natural Earth file is not a GeoJSON FeatureCollection")
    features = data.get("features")
    if not isinstance(features, list) or not (100 <= len(features) <= 300):
        raise ValueError(f"unexpected feature count in Natural Earth GeoJSON: {len(features) if isinstance(features, list) else 'invalid'}")

    by_id: dict[str, list[list[list[list[float]]]]] = defaultdict(list)
    best_ring_for_id: dict[str, tuple[float, float, float]] = {}

    for feat in features:
        if not isinstance(feat, dict):
            continue
        props = feat.get("properties") or {}
        geom = feat.get("geometry") or {}
        gtype = geom.get("type")
        coords = geom.get("coordinates")
        if gtype not in ("Polygon", "MultiPolygon") or not isinstance(coords, list):
            continue

        iso = str(props.get("ISO_A2") or "").strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", iso):
            iso_eh = str(props.get("ISO_A2_EH") or "").strip().upper()
            iso = iso_eh if re.fullmatch(r"[A-Z]{2}", iso_eh) else ""
        if not iso:
            adm3 = str(props.get("ADM0_A3") or "").strip().upper()
            iso = adm3 if re.fullmatch(r"[A-Z]{3}", adm3) else "UNK"

        polys = [coords] if gtype == "Polygon" else coords
        for poly in polys:
            if not isinstance(poly, list) or not poly:
                continue
            qrings: list[list[list[float]]] = []
            for r_idx, ring in enumerate(poly):
                if not isinstance(ring, list) or len(ring) < 4:
                    continue
                pts: list[list[float]] = []
                prev: list[float] | None = None
                for pt in ring:
                    if not isinstance(pt, (list, tuple)) or len(pt) < 2:
                        continue
                    lon_v = float(pt[0])
                    lat_v = float(pt[1])
                    if not (math.isfinite(lon_v) and math.isfinite(lat_v)):
                        raise ValueError(f"non-finite coordinate in {iso}")
                    if not (-180.5 <= lon_v <= 180.5 and -90.5 <= lat_v <= 90.5):
                        raise ValueError(f"out-of-bounds coordinate in {iso}: {(lon_v, lat_v)}")
                    qpt = [round(max(-180.0, min(180.0, lon_v)), 2), round(max(-90.0, min(90.0, lat_v)), 2)]
                    if qpt != prev:
                        pts.append(qpt)
                        prev = qpt
                if len(pts) >= 4:
                    if pts[0] != pts[-1]:
                        pts.append(list(pts[0]))
                    if len(pts) >= 4:
                        qrings.append(pts)
                        if r_idx == 0 and len(iso) == 2:
                            area, clon, clat = _polygon_ring_area_and_centroid(pts)
                            cur_best = best_ring_for_id.get(iso)
                            if cur_best is None or area > cur_best[0]:
                                best_ring_for_id[iso] = (area, round(clat, 3), round(clon, 3))
            if qrings:
                by_id[iso].append(qrings)

    if len(by_id) < 150:
        raise ValueError(f"too few countries parsed from Natural Earth: {len(by_id)}")
    for must_have in ("BR", "PT", "US", "GB", "FR", "NO", "DE", "IT", "ES", "JP", "AU"):
        if must_have not in by_id:
            raise ValueError(f"Natural Earth output is missing {must_have}")

    shapes = [{"id": iso, "p": by_id[iso]} for iso in sorted(by_id)]
    centroids = {iso: (lat, lon) for iso, (_a, lat, lon) in best_ring_for_id.items()}
    return shapes, centroids


def parse_countries(path: Path, shape_centroids: dict[str, tuple[float, float]]) -> dict[str, dict]:
    """Parse GeoNames `countryInfo.txt` and enrich with PT/EN/ES/IT/FR/DE localized names."""
    size = path.stat().st_size
    if size <= 5_000 or size > MAX_DOWNLOAD_BYTES:
        raise ValueError(f"unexpected countryInfo.txt size: {size}")
    countries: dict[str, dict] = {}
    n_rows = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        n_rows += 1
        if n_rows > 500:
            raise ValueError("countryInfo.txt row cap exceeded")
        cols = line.split("\t")
        if len(cols) < 16:
            continue
        iso2 = cols[0].strip().upper()
        iso3 = cols[1].strip().upper()
        en_raw = cols[4].strip()
        capital = cols[5].strip()
        pop = int(cols[7].strip() or 0) if cols[7].strip().lstrip("-").isdigit() else 0
        continent = cols[8].strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", iso2) or not en_raw:
            continue

        en_name = geocoder._region_display_name(iso2, "en", "", "") or en_raw
        pt_name = geocoder._region_display_name(iso2, "pt", "", "") or en_name
        if iso2 == "NL" and pt_name == "Holanda":
            pt_name = "Países Baixos"

        aliases: set[str] = set()
        for candidate in (en_raw, en_name, pt_name, iso3):
            nt = norm_place_token(candidate)
            if len(nt) >= 3:
                aliases.add(nt)
        for lang in ("es", "it", "fr", "de"):
            loc = geocoder._region_display_name(iso2, lang, "", "")
            nt = norm_place_token(loc)
            if len(nt) >= 3:
                aliases.add(nt)
        for extra in EXTRA_COUNTRY_ALIASES.get(iso2, ()):
            nt = norm_place_token(extra)
            if len(nt) >= 2:
                aliases.add(nt)

        lat, lon = shape_centroids.get(iso2, (0.0, 0.0))
        countries[iso2] = {
            "pt": pt_name,
            "en": en_name,
            "continent": continent,
            "pop": max(0, pop),
            "capital": capital,
            "lat": lat,
            "lon": lon,
            "aliases": sorted(aliases),
        }

    if len(countries) < 230:
        raise ValueError(f"too few countries in countryInfo.txt: {len(countries)}")
    return countries


def parse_admin1(path: Path) -> dict[str, dict[str, dict]]:
    """Parse GeoNames `admin1CodesASCII.txt` -> `{country_iso2: {raw_adm1_code: {code, name, aliases}}}`."""
    size = path.stat().st_size
    if size <= 10_000 or size > MAX_DOWNLOAD_BYTES:
        raise ValueError(f"unexpected admin1CodesASCII.txt size: {size}")
    regions: dict[str, dict[str, dict]] = defaultdict(dict)
    n_rows = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        n_rows += 1
        if n_rows > MAX_ROWS:
            raise ValueError("admin1CodesASCII.txt row cap exceeded")
        cols = line.split("\t")
        if len(cols) < 3 or "." not in cols[0]:
            continue
        cc, adm1 = cols[0].split(".", 1)
        cc = cc.strip().upper()
        adm1 = adm1.strip()
        name = cols[1].strip()
        ascii_name = cols[2].strip()
        if not (re.fullmatch(r"[A-Z]{2}", cc) and adm1 and name):
            continue

        postal_map = POSTAL_ADMIN1.get(cc)
        if postal_map and adm1 in postal_map:
            disp_code, disp_name = postal_map[adm1]
        else:
            disp_code = adm1 if re.fullmatch(r"[A-Z]{2,3}", adm1) else ""
            disp_name = name

        aliases: set[str] = set()
        for raw_n in (name, ascii_name, disp_name):
            nt = norm_place_token(raw_n)
            if len(nt) >= 2:
                aliases.add(nt)
        if disp_code:
            aliases.add(disp_code.lower())

        regions[cc][adm1] = {
            "code": disp_code,
            "name": disp_name,
            "aliases": sorted(aliases),
        }
    if len(regions) < 150:
        raise ValueError(f"too few countries in admin1CodesASCII.txt: {len(regions)}")
    return dict(regions)


def parse_cities(
    zip_path: Path,
    countries: dict[str, dict],
    regions: dict[str, dict[str, dict]],
) -> tuple[list[str], int]:
    """Parse GeoNames `cities15000.zip` -> `(sorted_tsv_lines, kept_count)`.
    Also fills missing country centroids from capital (`PPLC`) or largest city coordinates."""
    size = zip_path.stat().st_size
    if size <= 100_000 or size > MAX_DOWNLOAD_BYTES:
        raise ValueError(f"unexpected cities15000.zip size: {size}")
    with zipfile.ZipFile(zip_path) as zf:
        if "cities15000.txt" not in zf.namelist():
            raise ValueError("cities15000.zip missing cities15000.txt")
        raw = _read_zip_member(zf, "cities15000.txt").decode("utf-8")

    # Deduplicate same `(cc, reg_code_or_adm1, canonical_name)` keeping largest population.
    best_by_key: dict[tuple[str, str, str], tuple] = {}
    capital_coords: dict[str, tuple[int, float, float]] = {}
    top_city_coords: dict[str, tuple[int, float, float]] = {}

    n_rows = 0
    for line in raw.splitlines():
        if not line.strip():
            continue
        n_rows += 1
        if n_rows > MAX_ROWS:
            raise ValueError("cities15000.txt row cap exceeded")
        cols = line.split("\t")
        if len(cols) < 15:
            raise ValueError(f"malformed cities15000.txt row {n_rows}: {len(cols)} cols")
        name = cols[1].strip()
        asciiname = cols[2].strip()
        alts = cols[3]
        lat = float(cols[4])
        lon = float(cols[5])
        fclass = cols[6].strip()
        fcode = cols[7].strip()
        cc = cols[8].strip().upper()
        adm1 = cols[10].strip()
        pop = int(cols[14].strip() or 0)

        if fclass != "P" or fcode in EXCLUDED_FEATURE_CODES:
            continue
        if cc not in countries or not name:
            continue
        if not (math.isfinite(lat) and math.isfinite(lon) and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            raise ValueError(f"invalid coordinates in cities15000.txt: {(name, cc, lat, lon)}")

        reg_info = (regions.get(cc) or {}).get(adm1)
        reg_label = (reg_info["code"] or reg_info["name"]) if reg_info else ""

        base_n = norm_place_token(name)
        if not base_n:
            continue
        seen = {base_n}
        cands: list[str] = []
        asc_n = norm_place_token(asciiname)
        if asc_n and asc_n not in seen:
            seen.add(asc_n)
            cands.append(asc_n)

        # Include display exonyms in search aliases as well
        disp_entry = CITY_DISPLAY_NAMES.get(f"{cc}:{name}")
        if disp_entry:
            for dval in disp_entry.values():
                dn = norm_place_token(dval)
                if dn and dn not in seen:
                    seen.add(dn)
                    cands.append(dn)

        if pop >= 30_000 or fcode in ("PPLC", "PPLA", "PPLA2"):
            raw_alts: list[str] = []
            for a in alts.split(","):
                a = a.strip()
                if not a or len(a) < 3 or len(a) > 32:
                    continue
                if a.isupper() and len(a) <= 4:
                    continue
                if not _LATIN_ALT_RE.match(a):
                    continue
                na = norm_place_token(a)
                if not na or len(na) < 3 or na in seen or len(na.split()) > 4:
                    continue
                seen.add(na)
                raw_alts.append(na)
            cap = 80 if (pop >= 250_000 or fcode == "PPLC") else 25
            raw_alts.sort(key=lambda x: (len(x.split()), len(x), x))
            cands.extend(raw_alts[:cap])

        is_cap = 2 if fcode == "PPLC" else (1 if fcode == "PPLA" else 0)
        if fcode == "PPLC":
            prev_cap = capital_coords.get(cc)
            if prev_cap is None or pop > prev_cap[0]:
                capital_coords[cc] = (pop, round(lat, 3), round(lon, 3))
        prev_top = top_city_coords.get(cc)
        if prev_top is None or pop > prev_top[0]:
            top_city_coords[cc] = (pop, round(lat, 3), round(lon, 3))

        dedup_key = (cc, reg_label, base_n)
        prev = best_by_key.get(dedup_key)
        entry = (cc, reg_label, name, round(lat, 4), round(lon, 4), max(0, pop), is_cap, cands)
        if prev is None or (entry[6], entry[5]) > (prev[6], prev[5]):
            if prev is not None:
                merged_alts = list(dict.fromkeys([*cands, *prev[7]]))
                entry = (*entry[:7], merged_alts)
            best_by_key[dedup_key] = entry
        else:
            merged_alts = list(dict.fromkeys([*prev[7], *cands]))
            best_by_key[dedup_key] = (*prev[:7], merged_alts)

    for cc, info in countries.items():
        if info["lat"] == 0.0 and info["lon"] == 0.0:
            fallback = capital_coords.get(cc) or top_city_coords.get(cc)
            if fallback is not None:
                info["lat"], info["lon"] = fallback[1], fallback[2]

    sorted_entries = sorted(best_by_key.values(), key=lambda e: (e[0], -e[5], e[2]))
    lines = [
        f"{cc}\t{reg}\t{name}\t{lat:.4f}\t{lon:.4f}\t{pop}\t{is_cap}\t{','.join(alts)}"
        for cc, reg, name, lat, lon, pop, is_cap, alts in sorted_entries
    ]
    if len(lines) < 20_000:
        raise ValueError(f"too few cities after filtering cities15000.txt: {len(lines)}")
    return lines, len(lines)


def build_from_raw(raw_dir: Path, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    shapes, centroids = parse_world_geojson(raw_dir / "ne_110m_admin_0_countries.geojson")
    countries = parse_countries(raw_dir / "countryInfo.txt", centroids)
    regions = parse_admin1(raw_dir / "admin1CodesASCII.txt")
    city_lines, n_cities = parse_cities(raw_dir / "cities15000.zip", countries, regions)

    # Compact regions table per country (deduplicating identical display names/codes)
    compact_regions: dict[str, list[dict]] = {}
    for cc in sorted(regions):
        if cc not in countries:
            continue
        seen_reg: dict[str, dict] = {}
        for _adm, rinfo in sorted(regions[cc].items()):
            key = rinfo["code"] or norm_place_token(rinfo["name"])
            if not key:
                continue
            if key in seen_reg:
                merged = sorted(set(seen_reg[key]["aliases"]) | set(rinfo["aliases"]))
                seen_reg[key]["aliases"] = merged
            else:
                seen_reg[key] = {
                    "code": rinfo["code"],
                    "name": rinfo["name"],
                    "aliases": rinfo["aliases"],
                }
        if seen_reg:
            compact_regions[cc] = list(seen_reg.values())

    cities_bytes = ("\n".join(city_lines) + "\n").encode("utf-8")
    cities_gz = gzip.compress(cities_bytes, compresslevel=9, mtime=0)
    (out_dir / "cities.tsv.gz").write_bytes(cities_gz)

    countries_payload = {
        "format_version": 1,
        "countries": {cc: countries[cc] for cc in sorted(countries)},
        "regions": compact_regions,
        "city_display": {k: CITY_DISPLAY_NAMES[k] for k in sorted(CITY_DISPLAY_NAMES)},
    }
    countries_bytes = (json.dumps(countries_payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    (out_dir / "countries.json").write_bytes(countries_bytes)

    world_payload = {
        "format_version": 1,
        "countries": shapes,
    }
    world_bytes = (json.dumps(world_payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    (out_dir / "world_110m.json").write_bytes(world_bytes)

    total_bytes = len(cities_gz) + len(countries_bytes) + len(world_bytes)
    meta = {
        "format_version": 1,
        "encoding": "CC<TAB>REGION<TAB>NAME<TAB>LAT<TAB>LON<TAB>POP<TAB>CAP_RANK<TAB>ALT1,ALT2,...",
        "cities_count": n_cities,
        "countries_count": len(countries),
        "world_shapes_count": len(shapes),
        "bytes": {
            "cities.tsv.gz": len(cities_gz),
            "countries.json": len(countries_bytes),
            "world_110m.json": len(world_bytes),
            "total": total_bytes,
        },
        "sources": SOURCE_METADATA,
    }
    (out_dir / "sources.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return meta


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build embedded place and world-outline datasets from public open data.")
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW,
                        help="Directory for raw downloads outside git (default: ~/.cache/saudade-places-raw)")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT,
                        help="Output package directory (default: src/contacts/placedata)")
    parser.add_argument("--offline", action="store_true",
                        help="Use only existing files in --raw-dir without network access")
    args = parser.parse_args(argv)

    raw_dir = args.raw_dir.expanduser().resolve()
    if ROOT in raw_dir.parents or raw_dir == ROOT:
        raise SystemExit("Refusing --raw-dir inside the git repository; keep raw downloads outside git.")

    download_raw(raw_dir, offline=args.offline)
    meta = build_from_raw(raw_dir, args.out_dir.resolve())
    tot_kb = meta["bytes"]["total"] / 1024
    print(
        f"Built {meta['cities_count']:,} cities, {meta['countries_count']} countries, "
        f"{meta['world_shapes_count']} shapes ({tot_kb:.1f} KB total) -> {args.out_dir}"
    )
    for fname, b in meta["bytes"].items():
        if fname != "total":
            print(f"  {fname:20s}: {b / 1024:7.1f} KB")
    if meta["bytes"]["total"] > BUDGET_BYTES:
        raise SystemExit(f"Package budget exceeded: {meta['bytes']['total']} bytes > {BUDGET_BYTES}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
