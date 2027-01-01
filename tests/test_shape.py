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


def test_extract_takes_the_archive_language_not_the_one_in_preferences(tmp_path, isolated_paths):
    """A person who writes in one language and set another in Preferences gets invented people
    and texts in the language of the conversations."""
    db_path = _build_small_synthetic_db(tmp_path / "lang-src", n_people=60)
    cfg_path = tmp_path / "lang-src" / "data" / "config.json"
    cfg_path.write_text(json.dumps({"language": "en", "default_region": "BR"}), encoding="utf-8")

    ro_con = db.read_only(db_path)
    try:
        talked = [r[0] for r in ro_con.execute(
            "SELECT lang FROM person_language GROUP BY lang ORDER BY COUNT(*) DESC, lang"
        )]
        assert talked and talked[0] == "pt"            # the fixed example base talks in Portuguese
        assert shape.extract(ro_con, config_path=cfg_path)["owner"]["lang"] == "pt"
        # A caller that names the language is obeyed.
        assert shape.extract(ro_con, config_path=cfg_path, owner_lang="en")["owner"]["lang"] == "en"
    finally:
        ro_con.close()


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
    # Single common phrases ("Bom dia!", "viagem") and superstring emails ("mari" + sample_email) must NOT trigger a leak!
    (clean_folder / "data" / "notes.txt").write_text(
        f"Bom dia! Como foi a viagem de domingo? <mari{sample_email}>\n",
        encoding="utf-8",
    )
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


def test_leaks_sees_a_value_copied_into_a_table_next_to_other_text(tmp_path, isolated_paths):
    """Columns of a row are stored side by side with nothing between them, so a name or an
    address next to another text column has no edge in the file's bytes. The check also reads
    every table value, where it has."""
    import sqlite3

    db_path = _build_small_synthetic_db(tmp_path / "glue-src", n_people=70)
    con = db.connect()
    try:
        name, email = con.execute(
            "SELECT p.name, i.value FROM people p"
            " JOIN person_identities pi ON pi.person_id = p.id"
            " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"
            " WHERE p.is_me = 0 AND p.kind = 'pessoa' AND p.name LIKE '% %' LIMIT 1"
        ).fetchone()
        phone = con.execute("SELECT value FROM identities WHERE kind = 'phone' LIMIT 1").fetchone()[0]
        con.execute("INSERT INTO identities(kind, value) VALUES ('twitter', 'lima')")     # a handle that is also a common word
        con.commit()
    finally:
        con.close()

    schema = """
        CREATE TABLE identities (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, value TEXT NOT NULL, UNIQUE(kind, value));
        CREATE TABLE people (id INTEGER PRIMARY KEY, uid TEXT, name TEXT, kind TEXT);
        CREATE TABLE cards (id INTEGER PRIMARY KEY, source TEXT, name TEXT, nickname TEXT, org TEXT);
    """
    copies = {
        "address": ("INSERT INTO identities(kind, value) VALUES ('email', ?)", (email,)),
        "name": ("INSERT INTO people(uid, name, kind) VALUES ('p1a2b3', ?, 'pessoa')", (name,)),
        "card": ("INSERT INTO cards(source, name, nickname, org) VALUES ('agenda', ?, 'apelido', 'empresa')", (name,)),
        "phone": ("INSERT INTO identities(kind, value) VALUES ('whatsapp', ?)", ("aaa:" + phone.lstrip("+"),)),
    }
    ro = db.read_only(db_path)
    try:
        for label, (sql, args) in copies.items():
            out = tmp_path / f"glue-{label}"
            (out / "data").mkdir(parents=True)
            gen = sqlite3.connect(out / "data" / "contacts.db")
            gen.executescript(schema)
            gen.execute(sql, args)
            gen.commit()
            gen.close()
            assert shape.leaks(ro, out) > 0, label

        # An invented address at a domain that happens to be someone's handle is not that handle.
        out = tmp_path / "glue-domain"
        (out / "data").mkdir(parents=True)
        gen = sqlite3.connect(out / "data" / "contacts.db")
        gen.executescript(schema)
        gen.execute("INSERT INTO identities(kind, value) VALUES ('email', 'contato@lima.example')")
        gen.commit()
        gen.close()
        assert shape.leaks(ro, out) == 0
    finally:
        ro.close()


def test_common_single_words_cover_the_words_the_program_itself_writes(isolated_paths, monkeypatch):
    """A status code, a column name or a word of a fixed sentence is in any base this program
    writes, so alone it never counts; a made-up word and a name of two words always do."""
    for word in ("status", "relation", "ativo", "Consultoria", "atendimento", "docsize"):
        assert shape._is_single_common_word(word), word
    assert not shape._is_single_common_word("zurpelvanx")
    assert not shape._is_single_common_word("ana lima")
    assert not shape._is_single_common_word("ana_lima")

    # Only the code is read: a value the running program holds (it may come from the owner's
    # archive) never becomes "a word of the program".
    monkeypatch.setattr(shape, "_VOCABULARY", None)
    monkeypatch.setattr(settings, "_test_runtime_table", {"k": ["Zurpelvanx", "Quorvindel Brastom"]}, raising=False)
    monkeypatch.setattr(demo, "FIRST", {"pt": ["Zurpelvanx"], "en": ["Zurpelvanx"]})
    assert not shape._is_single_common_word("zurpelvanx")
    assert b"quorvindel brastom" not in shape._program_text()
    assert shape._is_single_common_word("status")


def _generated_db(folder: Path, statements: list[tuple[str, tuple]]) -> Path:
    import sqlite3

    (folder / "data").mkdir(parents=True)
    gen = sqlite3.connect(folder / "data" / "contacts.db")
    gen.executescript("""
        CREATE TABLE cards (id INTEGER PRIMARY KEY, source TEXT, name TEXT, nickname TEXT, org TEXT);
        CREATE TABLE numbers (id INTEGER PRIMARY KEY, packed BLOB);
        CREATE VIRTUAL TABLE words_fts USING fts5(body);
    """)
    for sql, args in statements:
        gen.execute(sql, args)
    gen.commit()
    gen.close()
    return folder


def test_leaks_tells_text_from_bytes_that_only_spell_a_word(tmp_path, isolated_paths):
    """Among numbers and packed bytes, a few of them now and then spell a short word; that is
    no copy of anything. A single word counts where there is text, and a full name or an
    address counts everywhere."""
    db_path = _build_small_synthetic_db(tmp_path / "bytes-src", n_people=70)
    con = db.connect()
    try:
        con.execute("INSERT INTO cards(origin, source, name, nickname) VALUES ('agenda', 'contatos.vcf', 'Quorvindel Brastom', 'Zurpel')")
        con.execute("INSERT INTO identities(kind, value) VALUES ('twitter', 'vostrami')")
        con.commit()
    finally:
        con.close()

    ro = db.read_only(db_path)
    try:
        # bytes of a number that happen to spell the nickname, and "@" + a word, among packed bytes
        packed = _generated_db(tmp_path / "bytes-packed", [
            ("INSERT INTO numbers(packed) VALUES (?)", (b"\x00\x01zurpel\x02\x40vostrami\x03",)),
        ])
        assert shape.leaks(ro, packed) == 0

        # the same word as text is a find
        as_text = _generated_db(tmp_path / "bytes-text", [
            ("INSERT INTO cards(source, name, nickname, org) VALUES ('agenda', 'Outra Pessoa', 'Zurpel', 'empresa')", ()),
        ])
        assert shape.leaks(ro, as_text) > 0
        handle = _generated_db(tmp_path / "bytes-handle", [
            ("INSERT INTO words_fts(body) VALUES (?)", ("escreve para @vostrami hoje",)),
        ])
        assert shape.leaks(ro, handle) > 0

        # a full name is a find even inside packed bytes
        name_in_bytes = _generated_db(tmp_path / "bytes-name", [
            ("INSERT INTO numbers(packed) VALUES (?)", (b"\x00\x01Quorvindel Brastom\x02",)),
        ])
        assert shape.leaks(ro, name_in_bytes) > 0
    finally:
        ro.close()


def test_leaks_does_not_take_a_code_for_a_phone_or_a_signed_word_for_a_name(tmp_path, isolated_paths):
    """A row of digits inside a code of letters and digits is no phone number, and a contact
    saved as an everyday word with a sign ("Status!") does not make that word a find."""
    db_path = _build_small_synthetic_db(tmp_path / "code-src", n_people=70)
    con = db.connect()
    try:
        con.execute("INSERT INTO identities(kind, value) VALUES ('phone', '+551120132017')")
        con.execute("INSERT INTO people(uid, name, kind) VALUES ('p-sign', 'Status!', 'pessoa')")
        con.execute("INSERT INTO people(uid, name, kind) VALUES ('p-sign-2', 'Quorvina!!', 'pessoa')")
        con.execute("INSERT INTO people(uid, name, kind) VALUES ('p-digits', '77 12 34 56', 'pessoa')")
        con.execute("INSERT INTO people(uid, name, kind) VALUES ('p-sign-3', '* Brazimo **', 'pessoa')")
        con.execute("INSERT INTO people(uid, name, kind) VALUES ('p-sign-4', '~ Status ~~', 'pessoa')")
        con.commit()
    finally:
        con.close()

    ro = db.read_only(db_path)
    try:
        clean = _generated_db(tmp_path / "code-clean", [
            ("INSERT INTO cards(source, name, nickname, org) VALUES ('agenda', 'Outra Pessoa', 'ab1120132017cd', 'Status! Tudo certo.')", ()),
        ])
        assert shape.leaks(ro, clean) == 0
        found = _generated_db(tmp_path / "code-found", [
            ("INSERT INTO cards(source, name, nickname, org) VALUES ('agenda', 'Outra Pessoa', 'tel:1120132017', 'empresa')", ()),
        ])
        assert shape.leaks(ro, found) > 0
        # An unusual one-word name is that word, with or without its signs; a name written
        # with digits alone is still looked for as it is written.
        for number, value in enumerate((
            "ontem a Quorvina chegou cedo", "anotado: 77 12 34 56",
            "o Brazimo ligou", "salvo como * Brazimo ** na agenda", "salvo como ~ Status ~~ na agenda",
        )):
            planted = _generated_db(tmp_path / f"code-name-{number}", [
                ("INSERT INTO cards(source, name, nickname, org) VALUES ('agenda', 'Outra Pessoa', 'apelido', ?)", (value,)),
            ])
            assert shape.leaks(ro, planted) > 0, value
    finally:
        ro.close()


def test_leaks_ignores_what_the_program_and_sqlite_write_for_everybody(tmp_path, isolated_paths):
    """A card that happens to be called like a piece of the program's own text (a column of a
    search index, two words of a table definition) is not found "copied" in every base."""
    db_path = _build_small_synthetic_db(tmp_path / "own-src", n_people=70)
    con = db.connect()
    try:
        con.execute("INSERT INTO cards(origin, source, name, nickname, org) VALUES ('agenda', 'contatos.vcf', 'Primary Key', 'Segid', 'Docsize')")
        con.commit()
    finally:
        con.close()

    ro = db.read_only(db_path)
    try:
        out = _generated_db(tmp_path / "own-out", [
            ("INSERT INTO words_fts(body) VALUES (?)", ("uma frase qualquer de exemplo",)),
        ])
        assert shape.leaks(ro, out) == 0
    finally:
        ro.close()


def test_avoid_refuses_a_source_name_or_sentence_inside_a_longer_text(tmp_path, isolated_paths):
    """The generator asks before writing; the answer has to be "no" for every text the final
    check would then find: a whole name or handle inside a sentence, a long sentence inside a
    longer line."""
    db_path = _build_small_synthetic_db(tmp_path / "inside-src", n_people=70)
    con = db.connect()
    try:
        con.execute("INSERT INTO cards(origin, source, name, nickname) VALUES ('agenda', 'contatos.vcf', 'Quorvindel Brastom', 'Zurpel')")
        con.execute("INSERT INTO identities(kind, value) VALUES ('twitter', 'vostrami')")
        con.execute("INSERT INTO identities(kind, value) VALUES ('twitter', 'zuvo')")      # too short to count without its "@"
        con.execute("INSERT INTO people(uid, name, kind) VALUES ('p-one-word', 'Brastomil', 'pessoa')")
        con.execute("INSERT INTO people(uid, name, kind) VALUES ('p-a-year', '2019', 'pessoa')")
        con.execute("INSERT INTO people(uid, name, kind) VALUES ('p-long', 'Zarbo Quimel Brastomar', 'pessoa')")
        con.execute("INSERT INTO people(uid, name, kind) VALUES ('p-sign', 'Fernanda!', 'pessoa')")
        con.execute("INSERT INTO identities(kind, value) VALUES ('phone', '+551120132017')")
        con.execute(
            "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', 't-in', 'Conversa', 0)"
        )
        thread = con.execute("SELECT id FROM chat_threads WHERE ext_id = 't-in'").fetchone()[0]
        con.execute(
            "INSERT INTO chat_messages(thread_id, ts, from_me, kind, text) VALUES (?, 1700000000, 0, 'text', ?)",
            (thread, "Vamos combinar a trilha do morro azul no sábado cedo"),
        )
        con.commit()
    finally:
        con.close()

    ro = db.read_only(db_path)
    try:
        avoid = shape.build_avoid(ro)
    finally:
        ro.close()
    assert avoid("Reunião com Quorvindel Brastom amanhã")
    assert avoid("o Zurpel avisou que chega tarde")
    assert avoid("fala com @vostrami sobre isso")
    assert avoid("Oi! Vamos combinar a trilha do morro azul no sábado cedo, pode ser?")
    assert avoid("pergunta para @zuvo depois")
    assert not avoid("contato@zuvo.example")               # a domain, not the handle
    assert avoid("quem lembra do Brastomil?")              # a person known by one word
    assert not avoid("Nos falamos desde 2019, mais em 2021.")   # a contact "named" by a year is no name
    # Two words of a longer real name are refused in a candidate name, never inside a sentence;
    # the digits of separate numbers are never read as one phone number.
    assert avoid("Zarbo Quimel")
    assert not avoid("Ontem o texto falava de zarbo quimel e de outras palavras soltas, nada mais.")
    assert not avoid("Histórico iniciado em 2013, mais intenso em 2013 e até 2017.")
    assert avoid("liga no 2013-2017 depois")
    assert not avoid("Reunião com a equipe amanhã cedo, pode ser?")


def test_leaks_fails_when_a_generated_file_cannot_be_read(tmp_path, isolated_paths, monkeypatch):
    """A file the check cannot read is an error, never "nothing found"."""
    db_path = _build_small_synthetic_db(tmp_path / "leak-src", n_people=70)
    folder = tmp_path / "locked-out"
    (folder / "data").mkdir(parents=True)
    locked = folder / "data" / "contacts.db-wal"
    locked.write_bytes(b"anything")
    (folder / "shape.json").write_text('{"version": 1}\n', encoding="utf-8")

    real_open = open

    def refusing_open(path, *args, **kwargs):
        if Path(path) == locked:
            raise PermissionError("locked")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(shape, "open", refusing_open, raising=False)

    ro = db.read_only(db_path)
    try:
        with pytest.raises(OSError):
            shape.leaks(ro, folder)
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


@pytest.mark.parametrize("lang", ["pt", "en"])
def test_generate_from_shape_avoids_all_generator_pool_collisions_and_passes_zero_leaks(tmp_path, isolated_paths, lang):
    """Decision A stress test: build a 'real' archive using the generator's own showcase pools
    (so its names, companies, groups, stories, campaigns, and dialogues are the exact most likely
    choices of the generator!), extract shape + salted `avoid`, close `source_con`, generate the
    disguised base, and verify zero collisions and `shape.leaks == 0`."""
    from contacts import memoria, relations

    src_root = tmp_path / f"real-{lang}"
    src_root.mkdir(parents=True)
    paths.activate_root(src_root, demo=False)
    relations._READY.clear()
    src_db = src_root / "data" / "contacts.db"
    demo.generate(src_db, n_people=140, showcase=True, quiet=True, lang=lang)
    src_cfg = src_root / "data" / "config.json"

    ro = db.read_only(src_db)
    try:
        src_people_names = {
            r[0].lower() for r in ro.execute("SELECT name FROM people WHERE name IS NOT NULL AND name != ''")
        }
        src_emails = {r[0].lower() for r in ro.execute("SELECT email FROM addresses")}
        src_phones = {r[0] for r in ro.execute("SELECT value FROM identities WHERE kind = 'phone'")}
        src_groups = {
            r[0].lower() for r in ro.execute("SELECT title FROM chat_threads WHERE is_group = 1 AND title IS NOT NULL")
        }
        extracted = shape.extract(ro, config_path=src_cfg)
        avoid = shape.build_avoid(ro, config_path=src_cfg)
    finally:
        ro.close()

    # Write and re-read shape.json, checking it
    disg_root = tmp_path / f"disg-{lang}"
    (disg_root / "data").mkdir(parents=True)
    shape_file = disg_root / "shape.json"
    shape_file.write_text(json.dumps(extracted, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    checked = shape.check(json.loads(shape_file.read_text(encoding="utf-8")))

    paths.activate_root(disg_root, demo=True, real_root=src_root)
    relations._READY.clear()
    stats = demo.generate_from_shape(
        disg_root / "data" / "contacts.db",
        checked,
        seed=19,
        avoid=avoid,
        quiet=True,
    )
    assert stats["scaled"] is None
    assert stats["lang"] == lang
    assert stats["people"] >= 100

    # Verify generated DB has circles, companies, stories, roles, FTS5 search index, and ZERO colliding names/emails/phones/groups
    con_d = db.connect()
    try:
        disg_names = {
            r[0].lower() for r in con_d.execute("SELECT name FROM people WHERE name IS NOT NULL AND name != ''")
        }
        disg_emails = {r[0].lower() for r in con_d.execute("SELECT email FROM addresses")}
        disg_phones = {r[0] for r in con_d.execute("SELECT value FROM identities WHERE kind = 'phone'")}
        disg_groups = {
            r[0].lower() for r in con_d.execute("SELECT title FROM chat_threads WHERE is_group = 1 AND title IS NOT NULL")
        }
        assert disg_names.isdisjoint(src_people_names)
        assert disg_emails.isdisjoint(src_emails)
        assert disg_phones.isdisjoint(src_phones)
        assert disg_groups.isdisjoint(src_groups)
        assert con_d.execute("SELECT COUNT(*) FROM circles").fetchone()[0] >= 4
        assert con_d.execute("SELECT COUNT(*) FROM people WHERE kind = 'organizacao'").fetchone()[0] >= 5
        assert con_d.execute("SELECT COUNT(*) FROM person_story").fetchone()[0] >= 20
        assert memoria.status()["indexed"] is True
    finally:
        con_d.close()

    # Re-open source DB read-only and run full byte-level leak check over the entire disguised folder!
    ro_check = db.read_only(src_db)
    try:
        assert shape.leaks(ro_check, disg_root, config_path=src_cfg) == 0
    finally:
        ro_check.close()


def test_generate_from_shape_scales_volumes_and_refuses_adulterated_shape(tmp_path, isolated_paths):
    src_db = _build_small_synthetic_db(tmp_path / "scale-src", n_people=110)
    ro = db.read_only(src_db)
    try:
        shaped = shape.extract(ro, max_people=60)
    finally:
        ro.close()

    # Adulterated shape is refused before touching disk
    bad = copy.deepcopy(shaped)
    bad["people"][0]["cards"].append("Ana Silva")
    never_db = tmp_path / "never" / "data" / "contacts.db"
    with pytest.raises(shape.ShapeError):
        demo.generate_from_shape(never_db, bad)
    assert not never_db.exists()

    # Cap both people (max_people=50 < orig_people) and messages (max_messages=1200 < orig_messages)
    out_root = tmp_path / "scaled-out"
    paths.activate_root(out_root, demo=True, real_root=tmp_path)
    stats = demo.generate_from_shape(
        out_root / "data" / "contacts.db",
        shaped,
        seed=11,
        max_people=50,
        max_messages=1200,
        quiet=True,
    )
    assert stats["scaled"] is not None
    orig_p, kept_p = stats["scaled"]["people"]
    orig_m, kept_m = stats["scaled"]["messages"]
    assert orig_p > 50 and kept_p <= 55
    assert orig_m > 1200 and kept_m <= 1300


def test_generate_from_shape_reserve_succeeds_when_avoid_rejects_all_common_stems(tmp_path, isolated_paths):
    """When `avoid` rejects every pool name, company stem, group stem, and desk local-part,
    the multi-stem + syllable reserve still finishes quickly with zero collisions."""
    from contacts import demo_showcase, relations

    src_db = _build_small_synthetic_db(tmp_path / "stem-src", n_people=75)
    ro = db.read_only(src_db)
    try:
        shaped = shape.extract(ro, max_people=55)
    finally:
        ro.close()

    banned_words: set[str] = set()
    for pool in (
        demo_showcase.FIRST_POOL["pt"],
        demo_showcase.LAST_POOL["pt"],
        demo.FIRST["pt"],
        demo.LAST["pt"],
        demo.FIRST["it"],
        demo.LAST["it"],
    ):
        for w in pool:
            banned_words.add(shape._strip_accents(w).lower())
    for stem in (
        "consultoria", "consulting", "editora", "clinica", "instituto", "estudio",
        "contabilidade", "imobiliaria", "livraria", "banco", "seguradora", "operadora",
        "contato", "contact", "atendimento", "secretaria", "agendamento", "projetos",
        "fiscal", "escritorio", "locacao", "pedidos", "suporte", "reservas", "apolices",
        "noreply", "docs", "turma", "laboratorio", "oficina", "condominio", "seminario",
        "comunidade", "clube", "familia", "colegio", "volei", "lista", "listas",
        "mail.example", "correio.example", "caixa.example", "postal.example",
    ):
        banned_words.add(stem)

    def strict_avoid(candidate: str) -> bool:
        norm = shape._strip_accents(candidate).lower().strip()
        if norm in banned_words:
            return True
        if "@" in norm and " " not in norm:
            loc, _, dom = norm.partition("@")
            if loc in banned_words or dom in banned_words:
                return True
        tokens = [t_w for t_w in shape._words_only(candidate).split() if t_w]
        return any(t_w in banned_words for t_w in tokens)

    out_root = tmp_path / "reserve-out"
    paths.activate_root(out_root, demo=True, real_root=tmp_path)
    relations._READY.clear()
    stats = demo.generate_from_shape(
        out_root / "data" / "contacts.db",
        shaped,
        seed=23,
        avoid=strict_avoid,
        max_people=55,
        max_messages=1500,
        quiet=True,
    )
    assert stats["people"] >= 30

    con_d = db.connect()
    try:
        for (nm,) in con_d.execute("SELECT name FROM people WHERE name IS NOT NULL AND name != ''"):
            assert not strict_avoid(nm), nm
        for (em,) in con_d.execute("SELECT email FROM addresses"):
            assert not strict_avoid(em), em
        for (gt,) in con_d.execute("SELECT title FROM chat_threads WHERE is_group = 1 AND title IS NOT NULL"):
            assert not strict_avoid(gt), gt
    finally:
        con_d.close()


def test_generate_from_shape_stops_with_clear_kind_error_when_avoid_rejects_everything(tmp_path, isolated_paths):
    """When `avoid` rejects every candidate, the generator stops immediately with a clear
    `ShapeExhaustedError` naming only the value kind, never spinning or leaking a candidate."""
    src_db = _build_small_synthetic_db(tmp_path / "exh-src", n_people=65)
    ro = db.read_only(src_db)
    try:
        shaped = shape.extract(ro, max_people=40)
    finally:
        ro.close()

    out_root = tmp_path / "exh-out"
    paths.activate_root(out_root, demo=True, real_root=tmp_path)

    # 1. Reject everything -> stops at person name
    with pytest.raises(shape.ShapeExhaustedError) as exc_all:
        demo.generate_from_shape(out_root / "data" / "contacts.db", shaped, avoid=lambda _s: True, quiet=True)
    assert exc_all.value.kind == "person"
    assert "pessoa" in str(exc_all.value)
    assert "@" not in str(exc_all.value)

    # 2. Reject every email address -> stops at email address
    with pytest.raises(shape.ShapeExhaustedError) as exc_mail:
        demo.generate_from_shape(
            out_root / "data" / "contacts.db",
            shaped,
            avoid=lambda s: "@" in s or s.endswith(".example"),
            quiet=True,
        )
    assert exc_mail.value.kind == "email"
    assert "e-mail" in str(exc_mail.value)
    assert "@" not in str(exc_mail.value) and ".example" not in str(exc_mail.value)

    # 3. Reject every phone number -> stops at phone
    with pytest.raises(shape.ShapeExhaustedError) as exc_ph:
        demo.generate_from_shape(
            out_root / "data" / "contacts.db",
            shaped,
            avoid=lambda s: s.startswith("+") and sum(c.isdigit() for c in s) >= 8,
            quiet=True,
        )
    assert exc_ph.value.kind == "phone"
    assert "telefone" in str(exc_ph.value)
    assert "+" not in str(exc_ph.value)


def test_a_one_word_name_that_ends_in_a_combining_mark_is_looked_for_whole(tmp_path, isolated_paths):
    """In many alphabets a word ends in a mark that is written over or after its last letter
    (a vowel sign, an accent typed apart). The mark is part of the word, not a sign stuck to
    it: a person known by one such word is still found where the name stands."""
    assert shape._without_edge_signs("(ज़ारबो)") == "ज़ारबो"
    assert shape._without_edge_signs("*Quorvine\u0301*") == "Quorvine\u0301"
    assert shape._without_edge_signs("«Zurpel!»") == "Zurpel"

    src_db = _build_small_synthetic_db(tmp_path / "mark-src", n_people=70)
    con = db.connect()
    try:
        db.add_card(con, "agenda", "mark.vcf", [("email", "zarbo.marca@mail.example", "", "")], name="ज़ारबो")
        db.add_card(con, "agenda", "mark.vcf", [("email", "quorvine.marca@mail.example", "", "")], name="Quorvine\u0301")
        con.commit()
    finally:
        con.close()

    ro = db.read_only(src_db)
    try:
        for n, written in enumerate(("ज़ारबो", "oi, ज़ारबो!", "Quorvine\u0301")):
            gen = _generated_db(tmp_path / f"mark-gen-{n}", [
                ("INSERT INTO cards(source, name, nickname, org) VALUES ('agenda', 'Outra Pessoa', ?, 'depois')", (written,)),
            ])
            assert shape.leaks(ro, gen) > 0, n
        clean = _generated_db(tmp_path / "mark-clean", [
            ("INSERT INTO cards(source, name, nickname, org) VALUES ('agenda', 'Outra Pessoa', 'apelido', 'depois')", ()),
        ])
        assert shape.leaks(ro, clean) == 0
    finally:
        ro.close()


def test_a_name_next_to_a_sign_outside_ascii_is_found(tmp_path, isolated_paths):
    """A word ends at an ellipsis, a curly quote, a dash, a no-break space or an emoji just as
    it ends at a comma. A name of the source written next to one of them is found, and a name
    decorated with signs is found where it is written whole; a longer word that only starts
    with the name is another word."""
    fold = shape._fold_utf8_lower
    assert fold("“Zurpel”…".encode()) == b"   zurpel      "
    assert fold("Sr.\u00a0Zurpel".encode()) == b"sr.  zurpel"
    assert fold("Zurpelão ÀÉ".encode()) == "zurpelão àé".encode()
    assert fold("ज़ारबो".encode()) == "ज़ारबो".encode()
    # The length never changes, in text or among bytes that are not text.
    for raw in ("— Zurpel ✨".encode(), "名前、です。".encode(), "a\u200cb × ÷".encode(), b"\x00\xff\xc2 raw \xe2\x80"):
        assert len(fold(raw)) == len(raw)

    src_db = _build_small_synthetic_db(tmp_path / "sign-src", n_people=70)
    con = db.connect()
    try:
        db.add_card(con, "agenda", "sign.vcf", [("email", "zurpel.sinal@mail.example", "", "")], name="Zurpel")
        db.add_card(con, "agenda", "sign.vcf", [("email", "quorvina.sinal@mail.example", "", "")], name="Quorvina Zarbel")
        db.add_card(con, "agenda", "sign.vcf", [("email", "enfeite.sinal@mail.example", "", "")], name="Z!ur♦Pe!l∀")
        db.add_card(con, "agenda", "sign.vcf", [("email", "curto.sinal@mail.example", "", "")], name="Pessoa Curta", nickname="✨ Qzv ✨✨")
        con.commit()
    finally:
        con.close()

    ro = db.read_only(src_db)
    try:
        found = (
            "“Zurpel” respondeu", "Zurpel… até amanhã", "— Zurpel —", "oi Zurpel✨", "¿Zurpel?",
            "Sra.\u00a0Quorvina Zarbel…", "«Quorvina Zarbel»", "é o Z!ur♦Pe!l∀ de sempre",
            # Three letters are too few to look for alone, but not with the signs around them.
            "✨ Qzv ✨✨", "oi ✨ Qzv ✨✨ tudo bem",
        )
        for n, written in enumerate(found):
            gen = _generated_db(tmp_path / f"sign-gen-{n}", [
                ("INSERT INTO cards(source, name, nickname, org) VALUES ('agenda', 'Outra Pessoa', ?, 'depois')", (written,)),
            ])
            assert shape.leaks(ro, gen) > 0, n
        for n, written in enumerate(("Zurpelão chegou", "o Zurpelé…", "Quorvinazarbel", "tudo certo… até já — abraço", "o qzv de sempre")):
            gen = _generated_db(tmp_path / f"sign-clean-{n}", [
                ("INSERT INTO cards(source, name, nickname, org) VALUES ('agenda', 'Outra Pessoa', ?, 'depois')", (written,)),
            ])
            assert shape.leaks(ro, gen) == 0, n
    finally:
        ro.close()


def test_a_row_of_numbers_is_no_sentence_and_no_phone(tmp_path, isolated_paths):
    """Any base holds rows of short numbers (years, ids in a list). A message of the source
    that is only such a row, or a "phone" field that holds one, is not looked for; a phone
    number as it is written still is, and two numbers in one field count one by one."""
    assert list(shape._iter_long_sentences("2019, 2020, 2021, 2022, 2023, 2024")) == []
    assert list(shape._iter_long_sentences("1012, 1013, 1014, 1015, 1016 e 1017")) == []
    assert list(shape._iter_long_sentences("Em 2019, 2020 e 2021 fomos juntos ao sítio.")) != []

    src_db = _build_small_synthetic_db(tmp_path / "rows-src", n_people=70)
    con = db.connect()
    try:
        tid = con.execute("SELECT id FROM chat_threads LIMIT 1").fetchone()[0]
        con.execute(
            "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
            " VALUES (?, 1700000000, NULL, 1, 'text', '1012, 1013, 1014, 1015, 1016, 1017, 1018', 0, 0)",
            (tid,),
        )
        db.add_card(
            con, "agenda", "rows.vcf",
            [("phone", "2019, 2020, 2021, 2022, 2023", "", "2019, 2020, 2021, 2022, 2023"),
             ("phone", "+351210000071", "", "+351 21 000 0071, +351 21 000 0072")],
            name="Zarbo Quimel",
        )
        con.commit()
    finally:
        con.close()

    ro = db.read_only(src_db)
    try:
        rows = _generated_db(tmp_path / "rows-gen", [
            ("INSERT INTO cards(source, name, nickname, org) VALUES ('agenda', 'Outra Pessoa', ?, ?)",
             ("[1011, 1012, 1013, 1014, 1015, 1016, 1017, 1018, 1019]", "[2018, 2019, 2020, 2021, 2022, 2023, 2024]")),
        ])
        assert shape.leaks(ro, rows) == 0
        written = _generated_db(tmp_path / "rows-phone", [
            ("INSERT INTO cards(source, name, nickname, org) VALUES ('agenda', 'Outra Pessoa', 'apelido', ?)", ("ligar para +351 21 000 0072",)),
        ])
        assert shape.leaks(ro, written) > 0
        digits = _generated_db(tmp_path / "rows-digits", [
            ("INSERT INTO cards(source, name, nickname, org) VALUES ('agenda', 'Outra Pessoa', 'apelido', ?)", ("tel 351210000071 fixo",)),
        ])
        assert shape.leaks(ro, digits) > 0
    finally:
        ro.close()


def test_no_message_is_written_at_a_second_that_reads_as_a_number_of_the_source(tmp_path, isolated_paths):
    """A time is ten digits in a row where it is written as text (the key of a search
    passage), and so is a phone number. The generator moves a message to the next second
    when the filter refuses the digits of its time."""
    from contacts import demo_shape, relations

    assert demo_shape._free_second(1700000000, lambda v: False) == 1700000000
    assert demo_shape._free_second(1700000000, lambda v: v in ("1700000000", "1700000001")) == 1700000002

    src_db = _build_small_synthetic_db(tmp_path / "sec-src", n_people=75)
    ro = db.read_only(src_db)
    try:
        extracted = shape.extract(ro)
        real_avoid = shape.build_avoid(ro)
    finally:
        ro.close()

    asked: list[str] = []

    def avoid(value: str) -> bool:
        # As if a third of all seconds were numbers of the source (a time before 2001 has
        # nine digits).
        if value.isdigit() and len(value) in (9, 10):
            asked.append(value)
            return int(value) % 3 == 0
        return real_avoid(value)

    disg_root = tmp_path / "sec-disg"
    paths.activate_root(disg_root, demo=True, real_root=tmp_path / "sec-src")
    relations._READY.clear()
    demo.generate_from_shape(disg_root / "data" / "contacts.db", extracted, seed=31, avoid=avoid, quiet=True)
    assert asked
    con_d = db.connect()
    try:
        n_mail = con_d.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        n_chat = con_d.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0]
        assert n_mail > 50 and n_chat > 50
        assert con_d.execute("SELECT COUNT(*) FROM messages WHERE ts % 3 = 0 OR internal_ts % 3 = 0").fetchone()[0] == 0
        assert con_d.execute("SELECT COUNT(*) FROM chat_messages WHERE ts % 3 = 0").fetchone()[0] == 0
    finally:
        con_d.close()


def test_public_place_names_are_not_forbidden_and_the_disguised_map_keeps_its_cities(tmp_path, isolated_paths):
    """The name of a city, region or country of the program's public tables is public
    geography: a source whose cards hold the very cities the generator draws from still gets
    a disguised base with many cities. A place text with anything else in it (a street, a
    town the tables do not hold) stays forbidden and is found when planted."""
    from contacts import demo_showcase, places, relations

    assert places.is_public_place_text("São Paulo")
    assert places.is_public_place_text("Lisboa, Portugal")
    assert places.is_public_place_text("Campinas - SP")
    assert places.is_public_place_text("  rio de janeiro / brasil ")
    assert not places.is_public_place_text("Rua das Acácias 12, Lisboa")
    assert not places.is_public_place_text("Vila Inventada do Brejo Fundo")
    assert not places.is_public_place_text("Lisboa perto da estação")
    assert not places.is_public_place_text("")
    assert not places.is_public_place_text(None)

    src_db = _build_small_synthetic_db(tmp_path / "geo-src", n_people=75)
    pool = list(dict.fromkeys(demo_showcase.CITIES["pt"]))
    con = db.connect()
    try:
        for n, (city, country) in enumerate(pool):
            con.execute(
                "INSERT INTO cards(origin, source, name, city, country) VALUES ('agenda', 'geo.vcf', ?, ?, ?)",
                (f"Pessoa Geográfica {n}", city, country),
            )
        con.execute(
            "INSERT INTO cards(origin, source, name, city) VALUES ('agenda', 'geo.vcf', 'Pessoa Da Rua', 'Travessa Zarbo Quimel 77, Lisboa')"
        )
        con.execute(
            "INSERT INTO cards(origin, source, name, city) VALUES ('agenda', 'geo.vcf', 'Pessoa Da Vila', 'Vila Quorvina do Brejo')"
        )
        # Outside the place fields: companies called like a country and like a city (one
        # everyday word each), and a company called like a city of three words.
        con.execute("INSERT INTO cards(origin, source, name, org) VALUES ('agenda', 'geo.vcf', 'Pessoa Do País', 'Brasil')")
        con.execute("INSERT INTO cards(origin, source, name, org) VALUES ('agenda', 'geo.vcf', 'Pessoa Da Cidade', 'Recife')")
        con.execute("INSERT INTO cards(origin, source, name, org) VALUES ('agenda', 'geo.vcf', 'Pessoa Da Firma', 'Rio de Janeiro')")
        con.commit()
    finally:
        con.close()

    ro = db.read_only(src_db)
    try:
        extracted = shape.extract(ro)
        avoid = shape.build_avoid(ro)
        outside = {"Brasil", "Recife", "Rio de Janeiro"}
        for city, country in pool:
            assert avoid(city) is (city in outside), city
            assert avoid(country) is (country in outside), country
        assert avoid("Travessa Zarbo Quimel 77, Lisboa") is True
        assert avoid("Vila Quorvina do Brejo") is True

        with_city = _generated_db(tmp_path / "geo-plain", [
            ("INSERT INTO cards(source, name, nickname, org) VALUES ('agenda', 'Outra Pessoa', 'apelido', 'Rio de Janeiro')", ()),
        ])
        assert shape.leaks(ro, with_city) == 0
        with_street = _generated_db(tmp_path / "geo-street", [
            ("INSERT INTO cards(source, name, nickname, org) VALUES ('agenda', 'Outra Pessoa', 'apelido', 'Travessa Zarbo Quimel 77, Lisboa')", ()),
        ])
        assert shape.leaks(ro, with_street) > 0
        with_town = _generated_db(tmp_path / "geo-town", [
            ("INSERT INTO cards(source, name, nickname, org) VALUES ('agenda', 'Outra Pessoa', 'apelido', 'Vila Quorvina do Brejo')", ()),
        ])
        assert shape.leaks(ro, with_town) > 0
    finally:
        ro.close()

    disg_root = tmp_path / "geo-disg"
    paths.activate_root(disg_root, demo=True, real_root=tmp_path / "geo-src")
    relations._READY.clear()
    demo.generate_from_shape(disg_root / "data" / "contacts.db", extracted, seed=31, avoid=avoid, quiet=True)
    con_d = db.connect()
    try:
        n_cities = con_d.execute("SELECT COUNT(DISTINCT country || '/' || city) FROM person_place WHERE city IS NOT NULL").fetchone()[0]
        n_countries = con_d.execute("SELECT COUNT(DISTINCT country) FROM person_place").fetchone()[0]
        assert n_cities >= 8, n_cities
        assert n_countries >= 4, n_countries
        # One everyday word of the program's own text stays on the map though a company of
        # the source is written the same; a name of several words does not.
        card_cities = {r[0] for r in con_d.execute("SELECT DISTINCT city FROM cards WHERE city IS NOT NULL")}
        assert "Recife" in card_cities and "Rio de Janeiro" not in card_cities, sorted(card_cities)
        assert con_d.execute("SELECT COUNT(*) FROM cards WHERE country = 'Brasil'").fetchone()[0] > 0
        assert con_d.execute("SELECT COUNT(*) FROM person_place WHERE country = 'BR' AND city IS NOT NULL").fetchone()[0] > 0
    finally:
        con_d.close()
    ro_check = db.read_only(src_db)
    try:
        assert shape.leaks(ro_check, disg_root) == 0
    finally:
        ro_check.close()


def test_a_life_fact_the_owner_wrote_never_reaches_the_disguised_base(tmp_path, isolated_paths):
    from contacts import life_facts

    src_db = _build_small_synthetic_db(tmp_path / "fact-src", n_people=75)
    con = db.connect()
    pid, iid = con.execute("SELECT p.id, MIN(pi.identity_id) FROM people p JOIN person_identities pi ON pi.person_id = p.id"
                           " WHERE p.is_me = 0 AND p.kind = 'pessoa' GROUP BY p.id LIMIT 1").fetchone()
    life_facts.set_said(con, pid, iid, None, "mine", {"kind": "work", "what": "Zumbrovia Tecidos Finos", "start": "2012"})
    # One told by messages that the owner only confirmed is kept with their mark, and is private too.
    uid = con.execute("SELECT uid FROM people WHERE id = ?", (pid,)).fetchone()[0]
    con.execute("INSERT INTO life_facts VALUES (?, 'k1', 'them', 'work', 'Quelvaria Moinhos Velhos', '', '2014', NULL, '2014-01-01', '2014-01-01', '[\"x\"]', 0.9)", (uid,))
    life_facts.set_said(con, pid, iid, "k1", "right")
    con.commit()
    con.close()
    ro = db.read_only(src_db)
    try:
        raw = json.dumps(shape.extract(ro), ensure_ascii=False)
        assert "Zumbrovia" not in raw and "Quelvaria" not in raw and "life_fact" not in raw and "life_event" not in raw
        assert shape.build_avoid(ro)("Zumbrovia Tecidos Finos") is True
        assert shape.build_avoid(ro)("Quelvaria Moinhos Velhos") is True
        planted = _generated_db(tmp_path / "fact-leak", [
            ("INSERT INTO cards(source, name, nickname, org) VALUES ('agenda', 'Outra Pessoa', 'apelido', 'Zumbrovia Tecidos Finos')", ())])
        assert shape.leaks(ro, planted) >= 1
    finally:
        ro.close()


def test_owner_place_is_caught_by_avoid_and_leaks_and_never_crosses_to_disguised_base(tmp_path, isolated_paths):
    """Owner place overrides (`owner_place`) never enter `shape.extract` and do not cross into
    the disguised base. A text with more than a place name in it is hashed by
    `shape.build_avoid` and scanned by `shape.leaks`; the bare name of a city of the public
    tables is public geography and is neither."""
    from contacts import places, relations

    src_db = _build_small_synthetic_db(tmp_path / "place-src", n_people=75)
    con = db.connect()
    try:
        pid, iid = con.execute(
            "SELECT p.id, MIN(pi.identity_id) FROM people p"
            " JOIN person_identities pi ON pi.person_id = p.id"
            " WHERE p.is_me = 0 AND p.kind = 'pessoa' GROUP BY p.id LIMIT 1"
        ).fetchone()
        places.set_said(con, pid, iid, "Innsbruck, Austria")
        # Also add a longer custom note-like raw text in owner_place to verify sentence scanning
        con.execute(
            "INSERT OR REPLACE INTO owner_place(identity_id, text, country, region, city, lat, lon, mode, created_at)"
            " VALUES (?, ?, 'AT', 'Tyrol', 'Innsbruck', 47.2627, 11.3945, 'place', 1750000000)",
            (iid, "Innsbruck perto da estação central 994411"),
        )
        con.commit()
    finally:
        con.close()

    ro = db.read_only(src_db)
    try:
        extracted = shape.extract(ro)
        raw_shape = json.dumps(extracted, ensure_ascii=False)
        assert "Innsbruck" not in raw_shape
        assert "994411" not in raw_shape
        assert "owner_place" not in raw_shape

        avoid = shape.build_avoid(ro)
        assert avoid("Innsbruck") is False
        assert avoid("Innsbruck perto da estação central 994411") is True

        planted = _generated_db(tmp_path / "place-leak-city", [
            ("INSERT INTO cards(source, name, nickname, org) VALUES ('agenda', 'Outra Pessoa', 'apelido', 'Innsbruck')", ()),
        ])
        assert shape.leaks(ro, planted) == 0

        planted_long = _generated_db(tmp_path / "place-leak-sent", [
            ("INSERT INTO words_fts(body) VALUES (?)", ("morava em Innsbruck perto da estação central 994411 antes",)),
        ])
        assert shape.leaks(ro, planted_long) > 0
    finally:
        ro.close()

    disg_root = tmp_path / "place-disg"
    paths.activate_root(disg_root, demo=True, real_root=tmp_path / "place-src")
    relations._READY.clear()
    demo.generate_from_shape(disg_root / "data" / "contacts.db", extracted, seed=31, avoid=avoid, quiet=True)

    con_d = db.connect()
    try:
        has_op = con_d.execute("SELECT 1 FROM sqlite_master WHERE name = 'owner_place'").fetchone()
        if has_op:
            assert con_d.execute("SELECT COUNT(*) FROM owner_place").fetchone()[0] == 0
        assert con_d.execute("SELECT COUNT(*) FROM person_place WHERE source = 'owner'").fetchone()[0] == 0
        assert con_d.execute("SELECT COUNT(*) FROM person_place").fetchone()[0] > 0
    finally:
        con_d.close()

    ro_check = db.read_only(src_db)
    try:
        assert shape.leaks(ro_check, disg_root) == 0
    finally:
        ro_check.close()



