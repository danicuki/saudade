"""Developer build tool: compile public census and civil-registry first-name counts
into `src/contacts/namedata/`.

Usage (developers only; never imported or called at runtime):

    uv run --no-sync python tools/build_names_data.py
    uv run --no-sync python tools/build_names_data.py --raw-dir /path/to/raw --offline

All downloaded inputs are treated strictly as untrusted data:
- Hard byte limits on HTTP downloads and uncompressed archive members;
- XML stylesheets/workbooks checked against DTD / entity declarations before parsing;
- Raw downloads live outside the git tree (in `--raw-dir` or a temporary directory deleted on exit);
- Output files (`names.tsv.gz` and `sources.json`) are deterministic (`mtime=0`, sorted lines)
  and stay well below the 2 MB package budget.

See `docs/NAME_SOURCES.md` for full license verification, attribution, and excluded sources.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import math
import re
import shutil
import tempfile
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "src" / "contacts" / "namedata"
USER_AGENT = "saudade-names-builder/0.1 (+https://github.com)"

MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
MAX_MEMBER_BYTES = 64 * 1024 * 1024
MAX_XML_ROWS = 500_000
MAX_CSV_ROWS = 5_000_000

COUNTRIES = ("BR", "US", "ES", "IT", "FR", "DE", "GB")
MIN_NATIONAL_COUNT = 10
MIN_MUNICIPAL_COUNT = 3

SOURCE_METADATA = [
    {
        "country": "BR",
        "filename": "br_ibge.csv.gz",
        "url": "https://data.brasil.io/dataset/genero-nomes/nomes.csv.gz",
        "origin": "https://brasil.io/dataset/genero-nomes/nomes/",
        "publisher": "IBGE (Censo Demografico 2010), compiled by Alvaro Justen / Brasil.IO",
        "license": "CC-BY-SA-4.0",
        "scope": "national_census",
    },
    {
        "country": "US",
        "filename": "us_ssa_alldata.txt",
        "url": "https://raw.githubusercontent.com/hackerb9/ssa-baby-names/main/alldata.txt",
        "origin": "https://www.ssa.gov/oact/babynames/",
        "publisher": "United States Social Security Administration (1880-present, verbatim mirror)",
        "license": "CC0-1.0 (US Federal Government Public Domain, 17 U.S.C. 105)",
        "scope": "national_births",
    },
    {
        "country": "ES",
        "filename": "es_ine.xlsx",
        "url": "https://www.ine.es/daco/daco42/nombyapel/nombres_por_edad_media.xlsx",
        "origin": "https://www.ine.es/dyngs/INEbase/es/operacion.htm?c=Estadistica_C&cid=1254736177009&idp=1254734710990",
        "publisher": "Instituto Nacional de Estadistica (INE Espana, Censo anual de poblacion)",
        "license": "CC-BY-4.0 / CC-BY-SA-4.0",
        "scope": "national_residents",
    },
    {
        "country": "IT",
        "filename": "it_reggio.csv",
        "url": "https://opendata.comune.re.it/dataset/d4f17b44-9820-4ec9-8995-3c9f67b72d3c/resource/76affc9d-aa1f-4a18-8522-22c4850fe65b/download/diffusionenomistorico.csv",
        "origin": "https://opendata.comune.re.it/dataset/serie-storica-dei-nomi-dei-residenti-per-classi-di-eta-e-sesso",
        "publisher": "Comune di Reggio Emilia — Ufficio Statistica / Anagrafe (via dati.gov.it)",
        "license": "CC-BY-4.0",
        "scope": "municipal_anagrafe_residents",
    },
    {
        "country": "FR",
        "filename": "fr_insee.zip",
        "url": "https://www.insee.fr/fr/statistiques/fichier/7633685/nat2022_csv.zip",
        "origin": "https://www.insee.fr/fr/statistiques/7633685",
        "publisher": "Institut national de la statistique et des etudes economiques (INSEE — Fichier des prenoms)",
        "license": "Etalab-2.0 (Licence Ouverte / Open Licence v2.0)",
        "scope": "national_births",
    },
    {
        "country": "DE",
        "filename": "de_berlin.zip",
        "url": "https://codeload.github.com/berlin/haeufige-vornamen-berlin/zip/refs/heads/main",
        "origin": "https://github.com/berlin/haeufige-vornamen-berlin",
        "publisher": "BerlinOnline GmbH / Berliner Landesamt fuer Buerger- und Ordnungsangelegenheiten (LABO)",
        "license": "CC-BY-3.0-DE",
        "scope": "municipal_standesamt_births",
    },
    {
        "country": "DE",
        "filename": "de_koeln_2023.csv",
        "url": "https://www.offenedaten-koeln.de/sites/default/files/distribution/Vornamenstatistik_2023.csv",
        "origin": "https://www.offenedaten-koeln.de/dataset/vornamen",
        "publisher": "Stadt Koeln — Standesamt (Offene Daten Koeln)",
        "license": "DL-DE-Zero-2.0",
        "scope": "municipal_standesamt_births",
    },
    {
        "country": "GB",
        "filename": "gb_ons.xlsx",
        "url": "https://www.ons.gov.uk/file?uri=/peoplepopulationandcommunity/birthsdeathsandmarriages/livebirths/datasets/babynamesinenglandandwalesfrom1996/1996to2024/babynames1996to2024.xlsx",
        "origin": "https://www.ons.gov.uk/peoplepopulationandcommunity/birthsdeathsandmarriages/livebirths/datasets/babynamesinenglandandwalesfrom1996",
        "publisher": "Office for National Statistics (ONS — Baby names in England and Wales, 1996-2024)",
        "license": "OGL-UK-3.0",
        "scope": "national_births",
    },
]


def norm_first_name(raw: str) -> str:
    """Normalize a single given-name token to match `identity.norm_name` (expanding German ß -> ss).
    Returns empty string for multi-word compound names or tokens shorter than 2 letters."""
    text = (raw or "").strip()
    if not text or text.startswith("_"):
        return ""
    text = text.replace("ß", "ss").replace("ẞ", "ss")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    tokens = re.findall(r"[a-z]+", text)
    if len(tokens) != 1 or len(tokens[0]) < 2:
        return ""
    return tokens[0]


def _check_safe_xml_bytes(data: bytes, label: str) -> None:
    """Refuse DTDs or entity declarations in untrusted XML payloads."""
    head = data[:65536].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise ValueError(f"refusing XML with DTD/ENTITY declaration in {label}")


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


def _load_xlsx_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    raw = _read_zip_member(zf, "xl/sharedStrings.xml")
    _check_safe_xml_bytes(raw, "xl/sharedStrings.xml")
    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    root = ET.fromstring(raw)
    return ["".join(t.text or "" for t in si.findall(".//s:t", ns)) for si in root.findall(".//s:si", ns)]


def _iter_xlsx_rows(zf: zipfile.ZipFile, sst: list[str], sheet_path: str):
    raw = _read_zip_member(zf, sheet_path)
    _check_safe_xml_bytes(raw, sheet_path)
    n_rows = 0
    with io.BytesIO(raw) as bio:
        for _ev, el in ET.iterparse(bio, events=("end",)):
            if not el.tag.endswith("}row"):
                continue
            n_rows += 1
            if n_rows > MAX_XML_ROWS:
                raise ValueError(f"{sheet_path} exceeds {MAX_XML_ROWS} rows")
            vals: dict[int, str | None] = {}
            for idx, cell in enumerate(el):
                ref = cell.attrib.get("r", "")
                col = 0
                for ch in ref:
                    if ch.isalpha():
                        col = col * 26 + (ord(ch.upper()) - 64)
                col = (col - 1) if col > 0 else idx
                ctype = cell.attrib.get("t")
                v_text = next((ch.text for ch in cell if ch.tag.endswith("}v")), None)
                if ctype == "s" and v_text is not None:
                    s_idx = int(v_text)
                    if not (0 <= s_idx < len(sst)):
                        raise ValueError(f"invalid shared string index {s_idx} in {sheet_path}")
                    vals[col] = sst[s_idx]
                elif ctype == "inlineStr":
                    vals[col] = "".join(x.text or "" for x in cell.iter() if x.tag.endswith("}t"))
                else:
                    vals[col] = v_text
            el.clear()
            yield vals


def parse_br_ibge(path: Path) -> dict[str, list[int]]:
    out: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    n_rows = 0
    with gzip.open(path, "rt", encoding="utf-8") as fp:
        reader = csv.DictReader(fp)
        required = {"first_name", "frequency_female", "frequency_male"}
        if not required.issubset(set(reader.fieldnames or ())):
            raise ValueError(f"BR IBGE CSV missing columns: got {reader.fieldnames}")
        for row in reader:
            n_rows += 1
            if n_rows > MAX_CSV_ROWS:
                raise ValueError("BR IBGE CSV row cap exceeded")
            name = norm_first_name(row.get("first_name") or "")
            if not name:
                continue
            ff = int(row.get("frequency_female") or 0)
            fm = int(row.get("frequency_male") or 0)
            if ff < 0 or fm < 0:
                continue
            out[name][0] += ff
            out[name][1] += fm
    if not out:
        raise ValueError("BR IBGE dataset yielded zero valid names")
    return dict(out)


def parse_us_ssa(path: Path) -> dict[str, list[int]]:
    """Parse either `alldata.txt` (`name,sex,count,year`) or official SSA `names.zip` (`yobYYYY.txt`)."""
    out: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    n_rows = 0

    def _consume_lines(lines) -> None:
        nonlocal n_rows
        for line in lines:
            n_rows += 1
            if n_rows > MAX_CSV_ROWS:
                raise ValueError("US SSA row cap exceeded")
            parts = line.strip().split(",")
            if len(parts) not in (3, 4):
                continue
            name = norm_first_name(parts[0])
            sex = parts[1].strip().upper()
            if not name or sex not in ("F", "M") or not parts[2].strip().isdigit():
                continue
            cnt = int(parts[2].strip())
            out[name][0 if sex == "F" else 1] += cnt

    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as zf:
            for member in sorted(zf.namelist()):
                if re.fullmatch(r"(?:.*/)?yob\d{4}\.txt", member):
                    raw = _read_zip_member(zf, member)
                    _consume_lines(raw.decode("utf-8", "replace").splitlines())
    else:
        with open(path, "rt", encoding="utf-8") as fp:
            _consume_lines(fp)
    if not out:
        raise ValueError("US SSA dataset yielded zero valid names")
    return dict(out)


def parse_es_ine(path: Path) -> dict[str, list[int]]:
    out: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    with zipfile.ZipFile(path) as zf:
        sst = _load_xlsx_shared_strings(zf)
        for sheet_path, sex_idx in (("xl/worksheets/sheet1.xml", 1), ("xl/worksheets/sheet2.xml", 0)):
            if sheet_path not in zf.namelist():
                raise ValueError(f"ES INE workbook missing {sheet_path}")
            for row in _iter_xlsx_rows(zf, sst, sheet_path):
                ord_v, name_v, freq_v = row.get(0), row.get(1), row.get(2)
                if not (ord_v and str(ord_v).strip().isdigit() and name_v and freq_v):
                    continue
                name = norm_first_name(str(name_v))
                if not name:
                    continue
                cnt = int(round(float(str(freq_v))))
                if cnt > 0:
                    out[name][sex_idx] += cnt
    if not out:
        raise ValueError("ES INE dataset yielded zero valid names")
    return dict(out)


def parse_it_anagrafe(path: Path) -> dict[str, list[int]]:
    """Parse Italian municipal Anagrafe resident snapshots (`ANNO,CLASSE_ETA,SESSO,NOME,DIFFUSIONE`).
    Uses the latest snapshot year so living residents are counted once rather than multiplied by years."""
    by_year: dict[int, dict[str, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    n_rows = 0
    with open(path, "rt", encoding="utf-8-sig", errors="replace") as fp:
        reader = csv.DictReader(fp)
        required = {"ANNO", "SESSO", "NOME", "DIFFUSIONE"}
        if not required.issubset(set(reader.fieldnames or ())):
            raise ValueError(f"IT Anagrafe CSV missing columns: got {reader.fieldnames}")
        for row in reader:
            n_rows += 1
            if n_rows > MAX_CSV_ROWS:
                raise ValueError("IT Anagrafe CSV row cap exceeded")
            yr_s = (row.get("ANNO") or "").strip()
            sex = (row.get("SESSO") or "").strip().upper()
            name = norm_first_name(row.get("NOME") or "")
            cnt_s = (row.get("DIFFUSIONE") or "").strip()
            if not (yr_s.isdigit() and sex in ("F", "M") and name and cnt_s.isdigit()):
                continue
            by_year[int(yr_s)][name][0 if sex == "F" else 1] += int(cnt_s)
    if not by_year:
        raise ValueError("IT Anagrafe dataset yielded zero valid rows")
    latest = max(by_year)
    out: dict[str, list[int]] = {n: list(pair) for n, pair in by_year[latest].items()}
    for yr in sorted(by_year, reverse=True):
        for name, pair in by_year[yr].items():
            if name not in out:
                out[name] = list(pair)
    return out


def parse_fr_insee(path: Path) -> dict[str, list[int]]:
    out: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    n_rows = 0
    with zipfile.ZipFile(path) as zf:
        csv_names = [m for m in zf.namelist() if m.lower().endswith(".csv")]
        if not csv_names:
            raise ValueError("FR INSEE zip contains no CSV member")
        raw = _read_zip_member(zf, csv_names[0])
    with io.StringIO(raw.decode("utf-8-sig", "replace")) as fp:
        reader = csv.DictReader(fp, delimiter=";")
        required = {"sexe", "preusuel", "nombre"}
        if not required.issubset(set(reader.fieldnames or ())):
            raise ValueError(f"FR INSEE CSV missing columns: got {reader.fieldnames}")
        for row in reader:
            n_rows += 1
            if n_rows > MAX_CSV_ROWS:
                raise ValueError("FR INSEE row cap exceeded")
            name = norm_first_name(row.get("preusuel") or "")
            sex = (row.get("sexe") or "").strip()
            cnt_s = (row.get("nombre") or "").strip()
            if not (name and sex in ("1", "2") and cnt_s.isdigit()):
                continue
            out[name][0 if sex == "2" else 1] += int(cnt_s)
    if not out:
        raise ValueError("FR INSEE dataset yielded zero valid names")
    return dict(out)


def parse_de_standesamt(berlin_zip: Path, koeln_csv: Path | None = None) -> dict[str, list[int]]:
    """Parse German Standesamt newborn CSVs (Berlin 2012-2023 + Koeln 2023).
    Prioritizes `position == '1'` (Erstname) so traditional second names like 'Maria' on boys
    never skew first-name gender ratios, falling back to unpositioned 2012-2016 entries only
    for names absent from the positioned years."""
    strict: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    older: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    n_rows = 0
    with zipfile.ZipFile(berlin_zip) as zf:
        for member in sorted(zf.namelist()):
            if not member.lower().endswith(".csv"):
                continue
            raw = _read_zip_member(zf, member)
            with io.StringIO(raw.decode("utf-8-sig", "replace")) as fp:
                reader = csv.DictReader(fp)
                fields = set(reader.fieldnames or ())
                if not {"vorname", "anzahl", "geschlecht"}.issubset(fields):
                    continue
                has_pos = "position" in fields
                target = strict if has_pos else older
                for row in reader:
                    n_rows += 1
                    if n_rows > MAX_CSV_ROWS:
                        raise ValueError("DE Berlin row cap exceeded")
                    if has_pos and (row.get("position") or "").strip() != "1":
                        continue
                    name = norm_first_name(row.get("vorname") or "")
                    sex = (row.get("geschlecht") or "").strip().lower()
                    cnt_s = (row.get("anzahl") or "").strip()
                    if not (name and sex in ("w", "f", "m") and cnt_s.isdigit()):
                        continue
                    target[name][0 if sex in ("w", "f") else 1] += int(cnt_s)
    if koeln_csv is not None and koeln_csv.is_file():
        with open(koeln_csv, "rt", encoding="utf-8-sig", errors="replace") as fp:
            reader = csv.DictReader(fp, delimiter=";")
            has_pos = "position" in set(reader.fieldnames or ())
            for row in reader:
                n_rows += 1
                if n_rows > MAX_CSV_ROWS:
                    raise ValueError("DE Koeln row cap exceeded")
                if has_pos and (row.get("position") or "").strip() != "1":
                    continue
                name = norm_first_name(row.get("vorname") or "")
                sex = (row.get("geschlecht") or "").strip().lower()
                cnt_s = (row.get("anzahl") or "").strip()
                if not (name and sex in ("w", "f", "m") and cnt_s.isdigit()):
                    continue
                strict[name][0 if sex in ("w", "f") else 1] += int(cnt_s)
    out: dict[str, list[int]] = {n: list(pair) for n, pair in strict.items()}
    for name, pair in older.items():
        if name not in out:
            out[name] = list(pair)
    if not out:
        raise ValueError("DE Standesamt datasets yielded zero valid names")
    return out


def parse_gb_ons(path: Path) -> dict[str, list[int]]:
    out: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    with zipfile.ZipFile(path) as zf:
        sst = _load_xlsx_shared_strings(zf)
        for sheet_path, sex_idx in (("xl/worksheets/sheet4.xml", 0), ("xl/worksheets/sheet5.xml", 1)):
            if sheet_path not in zf.namelist():
                raise ValueError(f"GB ONS workbook missing {sheet_path}")
            count_cols: list[int] | None = None
            for row in _iter_xlsx_rows(zf, sst, sheet_path):
                if count_cols is None:
                    if row.get(0) == "Name":
                        count_cols = [col for col, val in row.items() if val and "Count" in str(val)]
                    continue
                name = norm_first_name(str(row.get(0) or ""))
                if not name:
                    continue
                tot = 0
                for col in count_cols:
                    val = row.get(col)
                    if val is not None and str(val).strip().isdigit():
                        tot += int(str(val).strip())
                if tot > 0:
                    out[name][sex_idx] += tot
    if not out:
        raise ValueError("GB ONS dataset yielded zero valid names")
    return dict(out)


def encode_female_permille(female: int, male: int) -> int:
    """Share of women in integer permille (0..1000), rounded toward 500 so <95% never rounds up to 950."""
    total = female + male
    if total <= 0:
        raise ValueError("total must be positive")
    share = female / total
    if share >= 0.5:
        return min(1000, int(math.floor(share * 1000 + 1e-12)))
    return max(0, int(math.ceil(share * 1000 - 1e-12)))


def encode_magnitude(total: int) -> int:
    """Order of magnitude of total count in tenths of log10 (`10` = 10, `20` = 100, `30` = 1,000)."""
    return max(0, min(90, int(round(10 * math.log10(max(1, total))))))


def compile_tables(
    counts_by_country: dict[str, dict[str, list[int]]],
    out_dir: Path,
    *,
    min_national: int = MIN_NATIONAL_COUNT,
    min_municipal: int = MIN_MUNICIPAL_COUNT,
) -> dict:
    """Write deterministic `names.tsv.gz` and `sources.json` into `out_dir`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    by_name: dict[str, list[str]] = defaultdict(list)
    kept_per_country: dict[str, int] = {}

    for country in COUNTRIES:
        table = counts_by_country.get(country) or {}
        floor = min_municipal if country in ("IT", "DE") else min_national
        kept = 0
        for name in sorted(table):
            ff, fm = table[name]
            tot = ff + fm
            if tot < floor:
                continue
            pm = encode_female_permille(ff, fm)
            mag = encode_magnitude(tot)
            by_name[name].append(f"{country}:{pm}:{mag}")
            kept += 1
        kept_per_country[country] = kept

    lines = [f"{name}\t{','.join(by_name[name])}" for name in sorted(by_name)]
    raw_bytes = ("\n".join(lines) + "\n").encode("utf-8") if lines else b""
    gz_bytes = gzip.compress(raw_bytes, compresslevel=9, mtime=0)

    tsv_gz_path = out_dir / "names.tsv.gz"
    tsv_gz_path.write_bytes(gz_bytes)

    meta = {
        "format_version": 1,
        "encoding": "name<TAB>CC:female_permille:log10_x10,...",
        "female_threshold_permille": 950,
        "male_threshold_permille": 50,
        "min_national_count": min_national,
        "min_municipal_count": min_municipal,
        "distinct_names": len(by_name),
        "compressed_bytes": len(gz_bytes),
        "counts_by_country": kept_per_country,
        "sources": SOURCE_METADATA,
    }
    (out_dir / "sources.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return meta


def download_raw(raw_dir: Path, *, offline: bool = False) -> None:
    raw_dir.mkdir(parents=True, exist_ok=True)
    for item in SOURCE_METADATA:
        dest = raw_dir / item["filename"]
        if dest.is_file():
            if dest.stat().st_size > MAX_DOWNLOAD_BYTES:
                raise ValueError(f"{dest} exceeds {MAX_DOWNLOAD_BYTES} bytes")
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
            part.replace(dest)
        finally:
            part.unlink(missing_ok=True)


def build_from_raw(raw_dir: Path, out_dir: Path) -> dict:
    counts = {
        "BR": parse_br_ibge(raw_dir / "br_ibge.csv.gz"),
        "US": parse_us_ssa(raw_dir / "us_ssa_alldata.txt"),
        "ES": parse_es_ine(raw_dir / "es_ine.xlsx"),
        "IT": parse_it_anagrafe(raw_dir / "it_reggio.csv"),
        "FR": parse_fr_insee(raw_dir / "fr_insee.zip"),
        "DE": parse_de_standesamt(raw_dir / "de_berlin.zip", raw_dir / "de_koeln_2023.csv"),
        "GB": parse_gb_ons(raw_dir / "gb_ons.xlsx"),
    }
    return compile_tables(counts, out_dir)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build embedded first-name gender table from public open data.")
    parser.add_argument("--raw-dir", type=Path, default=None,
                        help="Directory for raw downloads outside git (default: temporary directory removed on exit)")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT,
                        help="Output package directory (default: src/contacts/namedata)")
    parser.add_argument("--offline", action="store_true",
                        help="Use only existing files in --raw-dir without network access")
    args = parser.parse_args(argv)

    temp_dir: Path | None = None
    if args.raw_dir is None:
        if args.offline:
            raise SystemExit("--offline requires --raw-dir")
        temp_dir = Path(tempfile.mkdtemp(prefix="saudade-raw-names-"))
        raw_dir = temp_dir
    else:
        raw_dir = args.raw_dir.resolve()
        if ROOT in raw_dir.parents or raw_dir == ROOT:
            raise SystemExit("Refusing --raw-dir inside the git repository; keep raw downloads outside git.")

    try:
        download_raw(raw_dir, offline=args.offline)
        meta = build_from_raw(raw_dir, args.out_dir.resolve())
        kb = meta["compressed_bytes"] / 1024
        print(f"Built {meta['distinct_names']:,} names ({kb:.1f} KB) -> {args.out_dir}")
        for country, n in meta["counts_by_country"].items():
            print(f"  {country}: {n:,}")
        if meta["compressed_bytes"] >= 2 * 1024 * 1024:
            raise SystemExit(f"Package budget exceeded: {meta['compressed_bytes']} bytes >= 2 MB")
    finally:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
