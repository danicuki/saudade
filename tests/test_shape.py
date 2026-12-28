"""Tests for `contacts.shape`: read-only shape extraction, closed-set validation (`check`),
salted in-memory collision filter (`build_avoid`), byte-level leak scanner (`leaks`), and
counts-only CLI extraction."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from contacts import circles, db, demo, paths, settings, shape


@pytest.fixture()
def isolated_paths():
    orig_root, orig_real, orig_demo = paths.ROOT, paths.REAL_ROOT, paths.DEMO_MODE
    snap_attrs = {k: getattr(paths, k) for k in (
        "ROOT", "REAL_ROOT", "DEMO_MODE", "DEMO_DIR", "DATA", "SOURCES", "TAKEOUT", "MBOX", "DB", "DEMO_DB", "CONFIG",
    )}
    snap_db = (db.DATA, db.DB, db.SOURCES)
    yield
    paths.activate_root(orig_root, demo=orig_demo, real_root=orig_real)
    for k, v in snap_attrs.items():
        setattr(paths, k, v)
    db.DATA, db.DB, db.SOURCES = snap_db
    settings._PATH_CACHE.clear()


def _build_small_synthetic_db(folder: Path, n_people: int = 80) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    paths.activate_root(folder, demo=False)
    db_path = folder / "data" / "contacts.db"
    demo.generate(db_path, n_people=n_people, quiet=True)
    con = db.connect()
    try:
        circles.build(con, name_with_model=False)
    finally:
        con.close()
    return db_path


def test_extract_reads_readonly_coarsens_months_and_leaves_db_byte_identical(tmp_path, isolated_paths):
    db_path = _build_small_synthetic_db(tmp_path / "src", n_people=80)

    # Checkpoint WAL first only to have a single file hash, then open a concurrent live connection
    # while `db.read_only` extracts the shape to prove concurrent WAL read-only safety.
    con_ckpt = db.connect()
    con_ckpt.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con_ckpt.close()
    sha_before = hashlib.sha256(db_path.read_bytes()).hexdigest()

    live_web_con = db.connect(web=True)
    ro_con = db.read_only(db_path)
    try:
        # Confirm ro_con truly refuses writes
        with pytest.raises(Exception):
            ro_con.execute("CREATE TABLE should_fail (x INT)")

        extracted = shape.extract(ro_con, max_people=45, config_path=tmp_path / "src" / "data" / "config.json")
    finally:
        ro_con.close()
        live_web_con.close()

    sha_after = hashlib.sha256(db_path.read_bytes()).hexdigest()
    assert sha_before == sha_after

    # Round-trip through JSON and `shape.check`
    raw_json = json.dumps(extracted, ensure_ascii=False)
    reloaded = shape.check(json.loads(raw_json))
    assert reloaded["version"] == 1
    assert reloaded["owner"]["lang"] == "pt"
    assert reloaded["owner"]["region"] == "BR"
    assert reloaded["totals"]["people"] >= 60
    assert reloaded["totals"]["people_with_contact"] >= 30
    # Cap of 45 detailed `pessoa` rows applied, remainder captured in `rest`
    det_pessoas = [p for p in reloaded["people"] if p["kind"] == "pessoa"]
    assert len(det_pessoas) == 45
    assert reloaded["rest"]["people"] == reloaded["totals"]["people"] - 45

    # Every person date is coarsened to the 1st of the month (`YYYY-MM-01`), never an exact day
    for p in reloaded["people"]:
        for mk in ("first_month", "last_month"):
            if mk in p:
                assert p[mk].endswith("-01"), p[mk]
    for o in reloaded["orgs"]:
        for mk in ("first_month", "last_month"):
            if mk in o:
                assert o[mk].endswith("-01"), o[mk]


def test_extract_refuses_database_with_fewer_than_30_people_with_contact(tmp_path, isolated_paths):
    folder = tmp_path / "tiny"
    folder.mkdir(parents=True)
    paths.activate_root(folder, demo=False)
    con = db.connect()
    try:
        con.executescript(db.PEOPLE_SCHEMA)
        for idx in range(12):
            con.execute(
                "INSERT INTO people(id, uid, name, is_me, n_in_personal, n_out, kind) VALUES (?, ?, ?, 0, 2, 2, 'pessoa')",
                (idx + 1, f"p{idx}", f"{demo.FIRST['pt'][idx]} {demo.LAST['pt'][idx]}"),
            )
        con.commit()
    finally:
        con.close()

    ro = db.read_only(folder / "data" / "contacts.db")
    try:
        with pytest.raises(shape.ShapeTooSmallError) as exc_info:
            shape.extract(ro)
        assert exc_info.value.n_people == 12
        assert exc_info.value.minimum == 30
    finally:
        ro.close()


def test_check_rejects_free_text_unknown_keys_bad_codes_floats_and_out_of_bounds(tmp_path, isolated_paths):
    db_path = _build_small_synthetic_db(tmp_path / "valid", n_people=70)
    ro = db.read_only(db_path)
    try:
        base = shape.extract(ro)
    finally:
        ro.close()

    # Baseline passes
    assert shape.check(copy.deepcopy(base)) == base

    # 1. A person name injected into a list
    bad1 = copy.deepcopy(base)
    bad1["people"][0]["cards"].append("Ana Silva")
    with pytest.raises(shape.ShapeError):
        shape.check(bad1)

    # 2. An email address in a new field (or as a dict key)
    bad2 = copy.deepcopy(base)
    bad2["owner"]["addr"] = "ana.silva@mail.example"
    with pytest.raises(shape.ShapeError):
        shape.check(bad2)

    bad2b = copy.deepcopy(base)
    bad2b["ana.silva@mail.example"] = 1
    with pytest.raises(shape.ShapeError):
        shape.check(bad2b)

    # 3. A string that looks like a code, but is outside the closed sets
    for field_mut in (
        lambda d: d["owner"].__setitem__("lang", "pt_BR"),
        lambda d: d["people"][0].__setitem__("kind", "amigo_secreto"),
        lambda d: d["people"][0]["roles"].append({"role": "chefe", "when": "hoje"}),
        lambda d: d["groups"][0].__setitem__("source", "icq_v2") if d["groups"] else d["owner"].__setitem__("region", "ZZ"),
    ):
        bad3 = copy.deepcopy(base)
        field_mut(bad3)
        with pytest.raises(shape.ShapeError):
            shape.check(bad3)

    # 4. Floats, None, negative integers, huge integers, invalid calendar date, out-of-range positional index
    for bad_mut in (
        lambda d: d["people"][0].__setitem__("today", 42.5),
        lambda d: d["people"][0].__setitem__("today", 101),
        lambda d: d["people"][0].__setitem__("first_month", None),
        lambda d: d["totals"].__setitem__("messages", -1),
        lambda d: d["totals"].__setitem__("messages", shape.MAX_INT + 1),
        lambda d: d["people"][0].__setitem__("first_month", "2024-02-30"),
        lambda d: d["people"][0]["orgs"].append(99999),
    ):
        bad4 = copy.deepcopy(base)
        bad_mut(bad4)
        with pytest.raises(shape.ShapeError):
            shape.check(bad4)


def test_build_avoid_keeps_no_plaintext_and_matches_names_handles_phones_and_sentences(tmp_path, isolated_paths):
    db_path = _build_small_synthetic_db(tmp_path / "avoid-src", n_people=70)
    cfg_path = tmp_path / "avoid-src" / "data" / "config.json"
    cfg_path.write_text(json.dumps({
        "me": ["alex.secret@prado.example"],
        "ollama_host": "http://192.168.50.9:11434",
        "online": {"gravatar_api_key": "KEY-TEST-SECRET-7788"},
    }), encoding="utf-8")

    con = db.connect()
    try:
        first_name, first_phone = con.execute(
            "SELECT p.name, i.value FROM people p"
            " JOIN person_identities pi ON pi.person_id = p.id"
            " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'phone'"
            " WHERE p.is_me = 0 AND p.kind = 'pessoa' AND p.name LIKE '% %' LIMIT 1"
        ).fetchone()
        con.execute(
            "INSERT INTO messages(gm_msgid, gm_thrid, message_id, ts, subject, body, body_new, body_kind)"
            " VALUES ('gm-secret', 'th-secret', '<sec@mail.example>', 1700000000,"
            " 'Assunto exclusivo marcador 9911223344', 'Frase longa exclusiva com mais de vinte e cinco letras 887766.',"
            " 'Frase longa exclusiva com mais de vinte e cinco letras 887766.', 'plain')"
        )
        con.commit()
    finally:
        con.close()

    ro = db.read_only(db_path)
    try:
        avoid = shape.build_avoid(ro, config_path=cfg_path)
    finally:
        ro.close()

    # Closure holds only `salt` (bytes) and `digests` (set of 16-byte hashes), zero strings!
    for cell in (avoid.__closure__ or ()):
        val = cell.cell_contents
        if isinstance(val, set):
            assert val and all(isinstance(x, bytes) and len(x) == 16 for x in val)
        elif not callable(val):
            assert isinstance(val, bytes)

    assert avoid(first_name) is True
    assert avoid(first_name.upper()) is True
    # A 3-word name containing `first_name` as contiguous pair is also caught
    assert avoid(f"{first_name} Prado") is True
    assert avoid(first_phone) is True
    assert avoid("alex.secret@prado.example") is True
    assert avoid("http://192.168.50.9:11434") is True
    assert avoid("KEY-TEST-SECRET-7788") is True
    assert avoid("Assunto exclusivo marcador 9911223344") is True
    assert avoid("Frase longa exclusiva com mais de vinte e cinco letras 887766") is True
    assert avoid("completely.unused.token.4242@other.example") is False


def test_leaks_scans_all_files_and_ignores_single_common_words(tmp_path, isolated_paths):
    db_path = _build_small_synthetic_db(tmp_path / "leak-src", n_people=70)
    cfg_path = tmp_path / "leak-src" / "data" / "config.json"
    cfg_path.write_text(json.dumps({
        "me": ["owner.mark.01@prado.example"],
        "web_hosts": ["box-mark-01.ts.net"],
        "ollama_host": "http://10.88.77.66:11434",
        "online": {"gravatar_api_key": "API-KEY-MARK-9001"},
    }), encoding="utf-8")

    con = db.connect()
    try:
        sample_person, sample_email = con.execute(
            "SELECT p.name, i.value FROM people p"
            " JOIN person_identities pi ON pi.person_id = p.id"
            " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"
            " WHERE p.is_me = 0 AND p.kind = 'pessoa' AND p.name LIKE '% %' LIMIT 1"
        ).fetchone()
        # Add a single common word group title ("Viagem") and a unique handle ("user_mark_5544")
        con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', 'g-common', 'Viagem', 1)")
        con.execute("INSERT INTO identities(kind, value) VALUES ('twitter', 'user_mark_5544')")
        con.commit()
    finally:
        con.close()

    clean_folder = tmp_path / "clean-out"
    (clean_folder / "data" / "fotos").mkdir(parents=True)
    # Single common phrases ("Bom dia!", "viagem") must NOT trigger a leak!
    (clean_folder / "data" / "notes.txt").write_text("Bom dia! Como foi a viagem de domingo?\n", encoding="utf-8")
    (clean_folder / "shape.json").write_text('{"version": 1}\n', encoding="utf-8")

    ro = db.read_only(db_path)
    try:
        assert shape.leaks(ro, clean_folder, config_path=cfg_path) == 0

        # Plant leaks across different file types (binary PNG metadata, -wal, memoria.db, config.json)
        (clean_folder / "data" / "contacts.db-wal").write_bytes(b"\x00\xff" + sample_email.encode("utf-8") + b"\x00")
        (clean_folder / "data" / "memoria.db").write_bytes(b"header " + sample_person.upper().encode("utf-8") + b" end")
        (clean_folder / "data" / "fotos" / "a.png").write_bytes(b"\x89PNG\r\n user_mark_5544 \x00")
        (clean_folder / "data" / "config.json").write_text('{"k": "API-KEY-MARK-9001", "h": "10.88.77.66:11434"}', encoding="utf-8")

        n_found = shape.leaks(ro, clean_folder, config_path=cfg_path)
        assert n_found >= 5
    finally:
        ro.close()


def test_cli_prints_aggregate_counts_only(tmp_path, isolated_paths):
    db_path = _build_small_synthetic_db(tmp_path / "cli-src", n_people=70)
    con = db.connect()
    try:
        names = [r[0] for r in con.execute("SELECT name FROM people WHERE name IS NOT NULL AND name != ''")]
        emails = [r[0] for r in con.execute("SELECT email FROM addresses")]
    finally:
        con.close()

    out_json = tmp_path / "out" / "shape.json"
    env = dict(os.environ)
    env["CONTACTS_NO_REAL_OLLAMA"] = "1"
    res = subprocess.run(
        [sys.executable, "-m", "contacts.shape", "--db", str(db_path), "--out", str(out_json)],
        capture_output=True, text=True, check=True, env=env,
    )
    stdout = res.stdout.strip()
    assert "Formato extraído e conferido em" in stdout
    assert out_json.is_file()
    shape.check(json.loads(out_json.read_text(encoding="utf-8")))

    # Zero names or email addresses printed to stdout or written to shape.json!
    shape_raw = out_json.read_text(encoding="utf-8")
    for nm in names:
        if " " in nm:
            assert nm not in stdout and nm not in shape_raw
    for em in emails:
        assert em not in stdout and em not in shape_raw
