"""Tests for `tools/build_names_data.py` and the embedded `src/contacts/namedata/` table."""

from __future__ import annotations

import gzip
import importlib.util
import json
import zipfile
from pathlib import Path

import pytest

from contacts import demo, demo_showcase, identity

ROOT = Path(__file__).resolve().parents[1]
NAMEDATA_DIR = ROOT / "src" / "contacts" / "namedata"


def _load_builder():
    spec = importlib.util.spec_from_file_location("build_names_data", ROOT / "tools" / "build_names_data.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_minimal_xlsx(path: Path, sheets: list[tuple[str, list[list[str]]]]) -> None:
    """Create a tiny valid OpenXML `.xlsx` file using shared strings (pure stdlib)."""
    strings: list[str] = []
    str_idx: dict[str, int] = {}

    def s_id(val: str) -> int:
        if val not in str_idx:
            str_idx[val] = len(strings)
            strings.append(val)
        return str_idx[val]

    sheet_xmls: list[tuple[int, str, str]] = []
    for i, (title, rows) in enumerate(sheets, start=1):
        row_parts = []
        for r_idx, row in enumerate(rows, start=1):
            cells = []
            for c_idx, cell in enumerate(row):
                col = chr(65 + c_idx)
                ref = f"{col}{r_idx}"
                if cell.isdigit():
                    cells.append(f'<c r="{ref}"><v>{cell}</v></c>')
                else:
                    cells.append(f'<c r="{ref}" t="s"><v>{s_id(cell)}</v></c>')
            row_parts.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<sheetData>{"".join(row_parts)}</sheetData></worksheet>'
        )
        sheet_xmls.append((i, title, xml))

    wb_sheets = "".join(f'<sheet name="{title}" sheetId="{i}"/>' for i, title, _ in sheet_xmls)
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheets>{wb_sheets}</sheets></workbook>"
    )
    sst_items = "".join(f"<si><t>{s}</t></si>" for s in strings)
    sst_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"{sst_items}</sst>"
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/sharedStrings.xml", sst_xml)
        for i, _title, xml in sheet_xmls:
            zf.writestr(f"xl/worksheets/sheet{i}.xml", xml)


def test_shipped_namedata_is_under_2mb_valid_and_covers_all_demo_names():
    tsv_gz = NAMEDATA_DIR / "names.tsv.gz"
    meta_json = NAMEDATA_DIR / "sources.json"
    assert tsv_gz.is_file() and meta_json.is_file()

    total_bytes = sum(p.stat().st_size for p in NAMEDATA_DIR.iterdir() if p.is_file())
    assert total_bytes < 2 * 1024 * 1024, f"namedata exceeds 2 MB: {total_bytes}"

    meta = json.loads(meta_json.read_text(encoding="utf-8"))
    assert meta["format_version"] == 1
    assert meta["compressed_bytes"] == tsv_gz.stat().st_size
    assert set(meta["counts_by_country"]) == {"BR", "US", "ES", "IT", "FR", "DE", "GB"}
    assert meta["counts_by_country"]["BR"] >= 100_000
    assert all(meta["counts_by_country"][c] > 1_000 for c in meta["counts_by_country"])

    table: dict[str, dict[str, tuple[int, int]]] = {}
    raw_text = gzip.decompress(tsv_gz.read_bytes()).decode("utf-8")
    lines = raw_text.splitlines()
    assert len(lines) == meta["distinct_names"]

    prev_name = ""
    for line in lines:
        name, payload = line.split("\t")
        assert name > prev_name and name.isalpha() and name.islower() and len(name) >= 2
        prev_name = name
        by_cc: dict[str, tuple[int, int]] = {}
        for item in payload.split(","):
            cc, pm_s, mag_s = item.split(":")
            pm, mag = int(pm_s), int(mag_s)
            assert cc in meta["counts_by_country"]
            assert 0 <= pm <= 1000
            assert 0 <= mag <= 90
            by_cc[cc] = (pm, mag)
        table[name] = by_cc

    # Cross-country names: Andrea, Simone, Michele are female in BR (>=950) and male in IT (<=50);
    # Nicola is male in IT (<=50) and female in GB (>=950).
    for cross in ("andrea", "simone", "michele"):
        assert table[cross]["BR"][0] >= 950, (cross, table[cross])
        assert table[cross]["IT"][0] <= 50, (cross, table[cross])
    assert table["nicola"]["IT"][0] <= 50 and table["nicola"]["GB"][0] >= 950

    # Every synthetic given name used in demo.py and demo_showcase.py is in the table.
    demo_firsts = [w for pool in demo.FIRST.values() for w in pool] + [
        w for pool in demo_showcase.FIRST_POOL.values() for w in pool
    ]
    for first in demo_firsts:
        key = identity.norm_name(first)
        assert key in table, f"demo name {first!r} ({key!r}) missing from namedata"


def test_builder_compiles_synthetic_sources_safely_and_closes_files(tmp_path):
    builder = _load_builder()
    raw_dir = tmp_path / "raw"
    out_dir = tmp_path / "out"
    raw_dir.mkdir()

    # 1. Synthetic BR
    with gzip.open(raw_dir / "br_ibge.csv.gz", "wt", encoding="utf-8") as fp:
        fp.write("alternative_names,classification,first_name,frequency_female,frequency_male,frequency_total,frequency_group,group_name,ratio\n")
        fp.write(",F,ANA,50000,100,50100,50100,ANA,0.998\n")
        fp.write(",F,ANDREA,20000,100,20100,20100,ANDREA,0.995\n")
        fp.write(",M,ARIEL,480,520,1000,1000,ARIEL,0.52\n")
        fp.write(",F,RAREBORDER,949,51,1000,1000,RAREBORDER,0.949\n")

    # 2. Synthetic US
    (raw_dir / "us_ssa_alldata.txt").write_text(
        "Emily,F,15000,2010\nJames,M,18000,2010\nTaylor,F,600,2010\nTaylor,M,400,2010\n",
        encoding="utf-8",
    )

    # 3. Synthetic ES
    _make_minimal_xlsx(
        raw_dir / "es_ine.xlsx",
        [
            ("Hombres", [["Orden", "Nombre", "Frecuencia"], ["1", "CARLOS", "10000"], ["2", "JOSE MARIA", "5000"]]),
            ("Mujeres", [["Orden", "Nombre", "Frecuencia"], ["1", "CARMEN", "12000"], ["2", "MARIA CARMEN", "9000"]]),
        ],
    )

    # 4. Synthetic IT (two snapshot years: must use latest year 2020 without summing 2019 + 2020)
    (raw_dir / "it_reggio.csv").write_text(
        "ANNO,CLASSE_ETA,SESSO,NOME,DIFFUSIONE\n"
        "2019,20-29,M,ANDREA,95\n"
        "2020,20-29,M,ANDREA,100\n"
        "2020,20-29,F,ANDREA,1\n"
        "2020,20-29,F,GIULIA,80\n",
        encoding="utf-8",
    )

    # 5. Synthetic FR
    with zipfile.ZipFile(raw_dir / "fr_insee.zip", "w") as zf:
        zf.writestr(
            "nat2022.csv",
            "sexe;preusuel;annais;nombre\n1;_PRENOMS_RARES;2020;500\n1;PIERRE;2020;4000\n2;CLAIRE;2020;3500\n",
        )

    # 6. Synthetic DE (Maria male at position=2 must be ignored!)
    with zipfile.ZipFile(raw_dir / "de_berlin.zip", "w") as zf:
        zf.writestr(
            "data/2023/mitte.csv",
            "vorname,anzahl,geschlecht,position\nMaria,90,w,1\nMaria,40,m,2\nLukas,85,m,1\n",
        )
    (raw_dir / "de_koeln_2023.csv").write_text(
        "anzahl;vorname;geschlecht;position\n10;Maria;w;1\n15;Maria;m;2\n12;Jan;m;1\n",
        encoding="utf-8",
    )

    # 7. Synthetic GB (5 sheets: Cover, Contents, Notes, Table_1 girls, Table_2 boys)
    _make_minimal_xlsx(
        raw_dir / "gb_ons.xlsx",
        [
            ("Cover", [["Cover"]]),
            ("Contents", [["Contents"]]),
            ("Notes", [["Notes"]]),
            ("Table_1", [["Title"], ["Name", "2024 Rank", "2024 Count"], ["Olivia", "1", "3000"]]),
            ("Table_2", [["Title"], ["Name", "2024 Rank", "2024 Count"], ["Arthur", "1", "2800"]]),
        ],
    )

    meta = builder.build_from_raw(raw_dir, out_dir)
    assert meta["distinct_names"] >= 10
    lines = dict(
        line.split("\t")
        for line in gzip.decompress((out_dir / "names.tsv.gz").read_bytes()).decode("utf-8").splitlines()
    )
    # Compound names ("jose maria", "maria carmen") and "_PRENOMS_RARES" are excluded
    assert "jose maria" not in lines and "prenoms rares" not in lines
    # 94.9% female (949 / 1000) never rounds up to 950 permille
    assert builder.encode_female_permille(9496, 504) == 949
    assert builder.encode_female_permille(504, 9496) == 51
    # DE Maria ignored position=2 male rows -> 1000 permille female
    assert lines["maria"] == "DE:1000:20"
    # IT Andrea used 2020 snapshot (1 / 101 -> ceil(9.9) = 10 permille female, mag 20)
    assert lines["andrea"].endswith("IT:10:20")

    # Rejects XML carrying DTD / ENTITY declarations
    bad_xlsx = tmp_path / "bad.xlsx"
    with zipfile.ZipFile(bad_xlsx, "w") as zf:
        zf.writestr("xl/sharedStrings.xml", '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "x">]><sst/>')
        zf.writestr("xl/worksheets/sheet1.xml", "<worksheet/>")
    with pytest.raises(ValueError, match="DTD/ENTITY"):
        builder.parse_es_ine(bad_xlsx)

    # All zip/gzip handles were closed cleanly: removing raw_dir succeeds (Windows-safe)
    for child in raw_dir.iterdir():
        child.unlink()
    raw_dir.rmdir()
