"""Unit tests for voice message storage, schema migration, backups, closeness invariance,
start-over cleanup, and disguised-demo privacy barriers."""

from __future__ import annotations

from datetime import date
import hashlib
import io
import os
from pathlib import Path
import sqlite3
import wave

import pytest

from contacts import (
    backup,
    circles,
    closeness,
    db,
    demo,
    demo_mode,
    desktop,
    interactions,
    kinds,
    memoria,
    paths,
    people,
    people_query,
    relations,
    settings,
    shape,
    voice,
)


def make_wav_bytes(duration_ms: int = 120, rate: int = 8000) -> bytes:
    """Build a minimal valid PCM WAV clip in memory using stdlib `wave`."""
    buf = io.BytesIO()
    n_frames = max(1, int(rate * duration_ms / 1000))
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x10\x00" * n_frames)
    return buf.getvalue()


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    orig_root, orig_real, orig_demo = paths.ROOT, paths.REAL_ROOT, paths.DEMO_MODE
    snap_attrs = {k: getattr(paths, k) for k in (
        "ROOT", "REAL_ROOT", "DEMO_MODE", "DEMO_DIR", "DATA", "SOURCES", "TAKEOUT", "MBOX", "DB", "DEMO_DB", "CONFIG",
    )}
    snap_db = (db.DATA, db.DB, db.SOURCES)
    for var in (
        "CONTACTS_ROOT", "CONTACTS_REAL_ROOT", "CONTACTS_DEMO",
        "CONTACTS_DB", "CONTACTS_CONFIG", "CONTACTS_MEMORIA_DB",
        "HF_HUB_OFFLINE", "HF_HUB_DISABLE_TELEMETRY", "HF_HUB_DISABLE_IMPLICIT_TOKEN",
    ):
        if var in os.environ:
            monkeypatch.setenv(var, os.environ[var])
        else:
            monkeypatch.setenv(var, "")
            monkeypatch.delenv(var)
    root = tmp_path / "home"
    (root / "data").mkdir(parents=True)
    (root / "sources").mkdir(parents=True)
    paths.activate_root(root, demo=False)
    yield root
    paths.activate_root(orig_root, demo=orig_demo, real_root=orig_real)
    for k, v in snap_attrs.items():
        setattr(paths, k, v)
    db.DATA, db.DB, db.SOURCES = snap_db
    settings._PATH_CACHE.clear()


def test_store_content_addressed_idempotent_and_rejections(tmp_path):
    sources_dir = tmp_path / "sources"
    raw = make_wav_bytes(150)
    expected_sha = hashlib.sha256(raw).hexdigest()

    # Store from file-like object
    sha1, size1 = voice.store(io.BytesIO(raw), "wav", sources_dir=sources_dir)
    assert sha1 == expected_sha
    assert size1 == len(raw)

    stored_path = voice.path(sha1, "wav", sources_dir=sources_dir)
    assert stored_path == sources_dir / "voice" / expected_sha[:2] / f"{expected_sha}.wav"
    assert stored_path.is_file()
    assert stored_path.read_bytes() == raw

    # Idempotent re-store from a Path keeps exact inode/content without leftover temp files
    src_file = tmp_path / "outside-name-ignored.wav"
    src_file.write_bytes(raw)
    inode_before = stored_path.stat().st_ino
    sha2, size2 = voice.store(src_file, ".WAV", sources_dir=sources_dir)
    assert (sha2, size2) == (expected_sha, len(raw))
    assert stored_path.stat().st_ino == inode_before
    shard_files = list(stored_path.parent.iterdir())
    assert shard_files == [stored_path]

    # Every closed-list extension works and maps to a MIME type
    for ext in ("opus", "ogg", "oga", "m4a", "mp4", "aac", "mp3", "amr", "wav", "caf"):
        assert ext in voice.ALLOWED_EXTS
        assert voice.mime_for(ext)
        s_ext, _ = voice.store(b"synthetic-audio-" + ext.encode(), ext, sources_dir=sources_dir)
        assert voice.path(s_ext, ext, sources_dir=sources_dir).is_file()

    # Disallowed extensions, path traversal attempts, empty payloads, and oversized payloads fail
    for bad_ext in ("exe", "txt", "html", "opus/../../etc/passwd", "../wav", "", "flac"):
        with pytest.raises(ValueError):
            voice.store(io.BytesIO(raw), bad_ext, sources_dir=sources_dir)

    for bad_sha in ("../" + "a" * 61, "xyz", "g" * 64, "a" * 63, ""):
        with pytest.raises(ValueError):
            voice.path(bad_sha, "opus", sources_dir=sources_dir)

    with pytest.raises(ValueError):
        voice.store(io.BytesIO(b""), "opus", sources_dir=sources_dir)

    with pytest.raises(ValueError):
        voice.store(io.BytesIO(b"x" * 1025), "opus", sources_dir=sources_dir, max_bytes=1024)

    # No partial temp files left after a size rejection
    for p in (sources_dir / "voice").rglob("*"):
        assert not p.name.endswith(".tmp")


def test_schema_migration_backup_clear_chats_pending_and_stats(isolated_env):
    db_path = isolated_env / "data" / "contacts.db"

    # Simulate a legacy database created before `chat_media` and `voice_transcripts` existed
    legacy = sqlite3.connect(db_path)
    legacy.executescript(
        """
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE identities (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, value TEXT NOT NULL, UNIQUE (kind, value));
        CREATE TABLE chat_threads (id INTEGER PRIMARY KEY, source TEXT NOT NULL, ext_id TEXT, title TEXT, is_group INTEGER NOT NULL);
        CREATE TABLE chat_members (thread_id INTEGER NOT NULL, identity_id INTEGER NOT NULL);
        CREATE TABLE chat_messages (
            id INTEGER PRIMARY KEY, thread_id INTEGER NOT NULL, ts INTEGER, sender_id INTEGER,
            from_me INTEGER NOT NULL, kind TEXT NOT NULL, text TEXT, n_att INTEGER DEFAULT 0, n_reactions INTEGER DEFAULT 0
        );
        INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (1, 'whatsapp', NULL, NULL, 0);
        INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (2, 'instagram', NULL, NULL, 0);
        INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text, n_att)
            VALUES (10, 1, 1700000100, NULL, 1, 'media', NULL, 1);
        """
    )
    legacy.close()
    db.invalidate_init_cache()

    con = db.connect()
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"chat_media", "voice_transcripts"} <= tables

        # Store two audio blobs and link messages across two sources
        sha_wa, bytes_wa = voice.store(make_wav_bytes(200), "opus")
        sha_ig, bytes_ig = voice.store(b"ig-m4a-payload", "m4a")

        con.execute("UPDATE chat_messages SET kind = 'voice' WHERE id = 10")
        con.execute(
            "INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text, n_att)"
            " VALUES (11, 1, 1700000200, NULL, 0, 'voice', NULL, 1)"
        )
        con.execute(
            "INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text, n_att)"
            " VALUES (20, 2, 1700000300, NULL, 0, 'voice', NULL, 1)"
        )
        con.executemany(
            "INSERT INTO chat_media(message_id, kind, sha256, ext, mime, bytes, seconds) VALUES (?, 'voice', ?, ?, ?, ?, ?)",
            [
                (10, sha_wa, "opus", "audio/ogg", bytes_wa, 42),
                (11, None, None, None, None, 18),  # file absent
                (20, sha_ig, "m4a", "audio/mp4", bytes_ig, 15),
            ],
        )
        con.commit()

        # Stats per source
        st = voice.stats(con)
        assert st["whatsapp"] == {
            "messages": 2, "with_file": 1, "without_file": 1, "seconds": 60, "transcribed": 0,
        }
        assert st["instagram"] == {
            "messages": 1, "with_file": 1, "without_file": 0, "seconds": 15, "transcribed": 0,
        }

        # Both stored files are pending transcription
        pend = voice.pending(con)
        assert [p["sha256"] for p in pend] == [sha_wa, sha_ig]

        # Insert manual transcript row for sha_wa
        con.execute(
            "INSERT INTO voice_transcripts(sha256, text, language, engine, model, seconds, created_ts)"
            " VALUES (?, ?, 'pt', 'manual', 'none', 42, 1700000500)",
            (sha_wa, "Oi, passando para confirmar o encontro de amanhã."),
        )
        con.commit()

        assert [p["sha256"] for p in voice.pending(con)] == [sha_ig]
        assert voice.stats(con)["whatsapp"]["transcribed"] == 1

        # Durable backup exports `voice_transcripts` and omits recomputable `chat_media`
        assert "voice_transcripts" in backup.OWNER_TABLES
        assert "chat_media" not in backup.OWNER_TABLES
        exported = backup.export(con)
        assert "voice_transcripts" in exported["tables"]
        assert "chat_media" not in exported["tables"]
        assert len(exported["tables"]["voice_transcripts"]["rows"]) == 1

        # `db.clear_chats('whatsapp')` removes whatsapp's `chat_media` rows, leaves instagram's
        # `chat_media` untouched, and preserves `voice_transcripts`!
        db.clear_chats(con, "whatsapp")
        con.commit()
        rem_media = con.execute("SELECT message_id, sha256 FROM chat_media").fetchall()
        assert rem_media == [(20, sha_ig)]
        rem_vt = con.execute("SELECT sha256 FROM voice_transcripts").fetchall()
        assert rem_vt == [(sha_wa,)]
    finally:
        con.close()


def test_start_over_erases_sources_voice_folder(tmp_path, monkeypatch):
    home = tmp_path / "app-home"
    (home / "data").mkdir(parents=True)
    (home / "sources").mkdir(parents=True)
    sha, _ = voice.store(make_wav_bytes(100), "opus", sources_dir=home / "sources")
    audio_file = voice.path(sha, "opus", sources_dir=home / "sources")
    assert audio_file.is_file()

    monkeypatch.setattr(desktop, "OWN_HOME", True)
    desktop.ask_start_over(home)
    assert desktop.start_over_asked(home)
    left = desktop.erase(home)
    assert left == []
    assert not audio_file.exists()
    assert not (home / "sources" / "voice").exists()
    assert not (home / "sources").exists()


def _populate_archive_with_kind(root: Path, audio_kind: str) -> dict:
    """Build two identical synthetic databases differing ONLY in whether audio chat messages
    use `kind = 'media'` or `kind = 'voice'`, then run people/closeness/interactions/memoria."""
    paths.activate_root(root, demo=False)
    con = db.connect()
    try:
        db.ddl(con, db.CARD_SCHEMA)
        con.execute("INSERT INTO me(email, source, n_sent, confirmed) VALUES ('eu@exemplo.example', 'seed', 10, 1)")

        # Person A: mixed text + audio messages, latest inbound is audio (tests owed_replies too!)
        iid_a = db.identity_id(con, "phone", "+5511912340001")
        db.add_card(con, "agenda", "c.vcf", [("phone", "+5511912340001", "cell", "+5511912340001")], name="Marina Costa")
        t_a = con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', NULL, NULL, 0)").lastrowid
        con.execute("INSERT INTO chat_members VALUES (?, ?)", (t_a, iid_a))

        # Person B: ONLY audio messages both ways (no text at all: tests known_where, two_way, closeness!)
        iid_b = db.identity_id(con, "phone", "+5511912340002")
        db.add_card(con, "agenda", "c.vcf", [("phone", "+5511912340002", "cell", "+5511912340002")], name="Bruno Martins")
        t_b = con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', NULL, NULL, 0)").lastrowid
        con.execute("INSERT INTO chat_members VALUES (?, ?)", (t_b, iid_b))

        # Person C: inbound audio only (no reply from owner: tests so_elas layer)
        iid_c = db.identity_id(con, "instagram", "carla.exemplo")
        db.add_card(con, "instagram", "ig", [("instagram", "carla.exemplo", "", "")], name="Carla Nogueira")
        t_c = con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('instagram', NULL, NULL, 0)").lastrowid
        con.execute("INSERT INTO chat_members VALUES (?, ?)", (t_c, iid_c))

        rows = [
            (1, t_a, 1750000000, iid_a, 0, "text", "Oi, tudo bem por aí?", 0, 0),
            (2, t_a, 1750000600, None, 1, audio_kind, None, 1, 0),
            (3, t_a, 1755000000, iid_a, 0, audio_kind, None, 1, 0),
            (4, t_b, 1751000000, iid_b, 0, audio_kind, None, 1, 0),
            (5, t_b, 1751000300, None, 1, audio_kind, None, 1, 0),
            (6, t_b, 1752000000, iid_b, 0, audio_kind, None, 1, 0),
            (7, t_c, 1751500000, iid_c, 0, audio_kind, None, 1, 0),
        ]
        con.executemany(
            "INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        if audio_kind == "voice":
            con.executemany(
                "INSERT INTO chat_media(message_id, kind, sha256, ext, mime, bytes, seconds)"
                " VALUES (?, 'voice', NULL, NULL, NULL, NULL, 35)",
                [(2,), (3,), (4,), (5,), (6,), (7,)],
            )
        con.commit()
    finally:
        con.close()

    relations._READY.clear()
    people.build_people()
    con = db.connect()
    try:
        closeness.build(con, today=date(2025, 9, 1))
        interactions.build(con, quiet=True)
        close_rows = con.execute(
            "SELECT p.name, c.today, c.peak, c.days FROM closeness c JOIN people p ON p.id = c.person_id ORDER BY p.name"
        ).fetchall()
        layer_counts = kinds.layers(con)
        known_sql, known_args = kinds.known_where(con, "p")
        known_names = [
            r[0] for r in con.execute(
                f"SELECT p.name FROM people p WHERE p.is_me = 0 AND {kinds.PERSON_ONLY} AND {known_sql} ORDER BY p.name",
                known_args,
            )
        ]
        pq = people_query.find(con, {"min_total": 1})
        pq_summary = [(r["name"], r["sent"], r["received"]) for r in pq["rows"]]
        mem = memoria.Memoria(con=con, mem=memoria.connect(":memory:"), now=1755000000 + 5 * 86400)
        try:
            owed = [(r["name"], r["channel"], r["days"]) for r in memoria.owed_replies(mem)]
        finally:
            mem.close()
        return {
            "closeness": close_rows,
            "layers": layer_counts,
            "known": known_names,
            "people_query": pq_summary,
            "owed": owed,
        }
    finally:
        con.close()


def test_voice_counts_identically_to_media_everywhere(tmp_path, isolated_env):
    res_media = _populate_archive_with_kind(tmp_path / "base-media", "media")
    res_voice = _populate_archive_with_kind(tmp_path / "base-voice", "voice")

    assert res_voice["closeness"] == res_media["closeness"]
    assert len(res_voice["closeness"]) == 2  # Marina Costa & Bruno Martins (voice-only two-way!)
    assert res_voice["layers"] == res_media["layers"]
    assert res_voice["known"] == ["Bruno Martins", "Carla Nogueira", "Marina Costa"]
    assert res_voice["known"] == res_media["known"]
    assert res_voice["people_query"] == res_media["people_query"]
    assert res_voice["owed"] == res_media["owed"]
    assert any(name == "Marina Costa" for name, _, _ in res_voice["owed"])


def test_disguised_demo_transcript_leak_detection_and_no_audio_or_sha256_crossing(tmp_path, isolated_env):
    src_home = tmp_path / "real-home"
    (src_home / "data").mkdir(parents=True)
    (src_home / "sources").mkdir(parents=True)
    paths.activate_root(src_home, demo=False)
    relations._READY.clear()
    demo.generate(src_home / "data" / "contacts.db", n_people=70, quiet=True)

    # Plant a stored voice message with a real content sha256 on disk + a manual transcript
    secret_transcript = "Transcrição exclusiva confidencial sobre a viagem de outubro 984512."
    con = db.connect()
    try:
        circles.build(con, name_with_model=False)
        sha_real, size_real = voice.store(make_wav_bytes(180), "opus", sources_dir=src_home / "sources")
        tid = con.execute("SELECT id FROM chat_threads WHERE is_group = 0 LIMIT 1").fetchone()[0]
        cur = con.execute(
            "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
            " VALUES (?, 1740000123, NULL, 1, 'voice', NULL, 1, 0)",
            (tid,),
        )
        mid = cur.lastrowid
        con.execute(
            "INSERT INTO chat_media(message_id, kind, sha256, ext, mime, bytes, seconds)"
            " VALUES (?, 'voice', ?, 'opus', 'audio/ogg', ?, 37)",
            (mid, sha_real, size_real),
        )
        con.execute(
            "INSERT INTO voice_transcripts(sha256, text, language, engine, model, seconds, created_ts)"
            " VALUES (?, ?, 'pt', 'manual', 'none', 37, 1740000200)",
            (sha_real, secret_transcript),
        )
        interactions.build(con, quiet=True)
        con.commit()
    finally:
        con.close()

    # 1. Build disguised demo: passes `shape.check` and `shape.leaks == 0`, generates invented
    #    voice messages WITHOUT sha256, and copies ZERO audio files into `demo/`!
    meta = demo_mode.build_disguised(src_home, seed=23, in_subprocess=False)
    assert meta["kind"] == "disguised"
    demo_dir = src_home / "demo"
    assert not (demo_dir / "sources" / "voice").exists()
    assert list(demo_dir.rglob("*.opus")) == []
    assert list(demo_dir.rglob("*.wav")) == []

    gen_con = db.read_only(demo_dir / "data" / "contacts.db")
    try:
        n_voice = gen_con.execute("SELECT COUNT(*) FROM chat_messages WHERE kind = 'voice'").fetchone()[0]
        assert n_voice >= 1
        media_rows = gen_con.execute("SELECT sha256, ext, seconds FROM chat_media WHERE kind = 'voice'").fetchall()
        assert len(media_rows) == n_voice
        assert all(r[0] is None and r[1] is None and isinstance(r[2], int) and r[2] > 0 for r in media_rows)
        assert gen_con.execute("SELECT COUNT(*) FROM voice_transcripts").fetchone()[0] == 0
    finally:
        gen_con.close()

    # 2. Planting the source transcript (or the source audio sha256) into the generated folder makes `shape.leaks > 0`!
    leaked_file = demo_dir / "leaked_note.txt"
    leaked_file.write_text(secret_transcript, encoding="utf-8")
    ro_src = db.read_only(src_home / "data" / "contacts.db")
    try:
        assert shape.leaks(ro_src, demo_dir) > 0
        # Leaking the folded (accent-stripped) transcript text is caught too!
        leaked_file.write_text("transcricao exclusiva confidencial sobre a viagem de outubro 984512.", encoding="utf-8")
        assert shape.leaks(ro_src, demo_dir) > 0
        leaked_file.write_text(f"hash={sha_real}", encoding="utf-8")
        assert shape.leaks(ro_src, demo_dir) > 0
        leaked_file.unlink()
        assert shape.leaks(ro_src, demo_dir) == 0
    finally:
        ro_src.close()


def test_whatsapp_export_voice_variants_zip_storage_missing_file_and_reimport(isolated_env):
    import zipfile

    from contacts import sources

    exports_dir = isolated_env / "sources" / "whatsapp" / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    audio_opus = make_wav_bytes(110)
    audio_m4a = make_wav_bytes(220)
    sha_opus = hashlib.sha256(audio_opus).hexdigest()
    sha_m4a = hashlib.sha256(audio_m4a).hexdigest()

    chat_txt = "\n".join([
        "[10/05/2024, 09:00:00] Dono Exemplo: Bom dia!",
        "[10/05/2024, 09:01:00] Ana Exemplo: <attached: 00000010-AUDIO-2024-05-10-09-01-00.opus>",
        "[10/05/2024, 09:02:00] Dono Exemplo: <anexado: PTT-20240510-WA0002.opus>",
        "[10/05/2024, 09:03:00] Ana Exemplo: AUD-20240510-WA0003.m4a (file attached)",
        "[10/05/2024, 09:04:00] Ana Exemplo: AUD-20240510-WA0004.aac (arquivo anexado)",  # cited in txt, missing in zip!
        "[10/05/2024, 09:05:00] Ana Exemplo: audio omitted",
        "[10/05/2024, 09:06:00] Ana Exemplo: áudio ocultado",
        "[10/05/2024, 09:07:00] Ana Exemplo: <Media omitted>",
        "[10/05/2024, 09:08:00] Ana Exemplo: <Mídia oculta>",
        "[10/05/2024, 09:09:00] Ana Exemplo: cancao-banda.mp3 (file attached)",  # music sent as document -> media!
    ])
    zpath = exports_dir / "WhatsApp Chat - Ana Exemplo.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("_chat.txt", chat_txt)
        zf.writestr("00000010-AUDIO-2024-05-10-09-01-00.opus", audio_opus)
        zf.writestr("PTT-20240510-WA0002.opus", audio_opus)  # identical bytes -> deduplicated to 1 file on disk!
        zf.writestr("AUD-20240510-WA0003.m4a", audio_m4a)
        zf.writestr("cancao-banda.mp3", b"music-document-bytes")

    con = db.connect()
    try:
        assert sources.import_whatsapp(con) is True
        # Re-importing the exact same source does not duplicate messages or audio files
        assert sources.import_whatsapp(con) is True

        msgs = con.execute(
            "SELECT m.id, m.from_me, m.kind, m.text, cm.sha256, cm.ext, cm.mime, cm.bytes, cm.seconds"
            " FROM chat_messages m LEFT JOIN chat_media cm ON cm.message_id = m.id AND cm.kind = 'voice'"
            " ORDER BY m.ts, m.id"
        ).fetchall()
        assert len(msgs) == 10
        assert [r[2] for r in msgs] == [
            "text", "voice", "voice", "voice", "voice", "voice", "voice", "media", "media", "media",
        ]
        # Stored files
        assert msgs[1][4:8] == (sha_opus, "opus", "audio/ogg", len(audio_opus))
        assert msgs[2][4:8] == (sha_opus, "opus", "audio/ogg", len(audio_opus))
        assert msgs[3][4:8] == (sha_m4a, "m4a", "audio/mp4", len(audio_m4a))
        # Cited & missing, and omitted audio markers -> voice with sha256=None, never an error
        for idx in (4, 5, 6):
            assert msgs[idx][4:] == (None, None, None, None, None)
        # Music sent as document was NOT stored in sources/voice/
        stored_files = sorted(p.name for p in (isolated_env / "sources" / "voice").rglob("*") if p.is_file())
        assert stored_files == sorted([f"{sha_opus}.opus", f"{sha_m4a}.m4a"])
        assert voice.stats(con)["whatsapp"] == {
            "messages": 6, "with_file": 3, "without_file": 3, "seconds": 0, "transcribed": 0,
        }
    finally:
        con.close()


def test_whatsapp_sqlite_voice_duration_jail_and_mac_local_copy_option(tmp_path, isolated_env, monkeypatch):
    from contacts import intake, sources

    # Simulate WhatsApp for Mac container with ChatStorage.sqlite, ContactsV2.sqlite, Media/Profile, and Message/
    mac_wa = tmp_path / "mac_whatsapp_container"
    (mac_wa / "Media" / "Profile").mkdir(parents=True)
    (mac_wa / "Message" / "Media" / "5511987654321@s.whatsapp.net").mkdir(parents=True)
    outside_secret = tmp_path / "outside_secret.opus"
    outside_secret.write_bytes(make_wav_bytes(100))

    voice_clip = make_wav_bytes(250)
    sha_clip = hashlib.sha256(voice_clip).hexdigest()
    (mac_wa / "Message" / "Media" / "5511987654321@s.whatsapp.net" / "note1.opus").write_bytes(voice_clip)
    # Photo inside Message/ (ZMESSAGETYPE = 1): must NEVER be copied by copy_whatsapp_desktop!
    (mac_wa / "Message" / "Media" / "5511987654321@s.whatsapp.net" / "photo1.jpg").write_bytes(b"\xff\xd8\xffphoto")

    chat_db = sqlite3.connect(mac_wa / "ChatStorage.sqlite")
    chat_db.executescript(
        """
        CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID TEXT, ZPARTNERNAME TEXT);
        CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMEMBERJID TEXT);
        CREATE TABLE ZWAPROFILEPUSHNAME (ZJID TEXT, ZPUSHNAME TEXT);
        CREATE TABLE ZWAMESSAGE (
            Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMESSAGEDATE REAL,
            ZISFROMME INTEGER, ZMESSAGETYPE INTEGER, ZTEXT TEXT, ZGROUPMEMBER INTEGER,
            ZMEDIAITEM INTEGER, ZSTANZAID TEXT
        );
        CREATE TABLE ZWAMEDIAITEM (
            Z_PK INTEGER PRIMARY KEY, ZMESSAGE INTEGER, ZMETADATA BLOB,
            ZMOVIEDURATION REAL, ZMEDIALOCALPATH TEXT
        );
        INSERT INTO ZWACHATSESSION VALUES (1, '5511987654321@s.whatsapp.net', 'Ana Exemplo');
        INSERT INTO ZWAMEDIAITEM VALUES
            (1, 1, NULL, 42.2, 'Media/5511987654321@s.whatsapp.net/note1.opus'),
            (2, 2, NULL, 19.0, 'Media/5511987654321@s.whatsapp.net/missing.opus'),
            (3, 3, NULL, 11.0, '../../outside_secret.opus'),
            (4, 4, NULL, 0.0, 'Media/5511987654321@s.whatsapp.net/photo1.jpg');
        INSERT INTO ZWAMESSAGE VALUES
            (1, 1, 700000100, 0, 3, NULL, NULL, 1, 'st-1'),
            (2, 1, 700000200, 1, 3, NULL, NULL, 2, 'st-2'),
            (3, 1, 700000300, 0, 3, NULL, NULL, 3, 'st-3'),
            (4, 1, 700000400, 0, 1, NULL, NULL, 4, 'st-4');
        """
    )
    chat_db.commit()
    chat_db.close()

    monkeypatch.setattr(intake, "whatsapp_desktop_dir", lambda: mac_wa)

    # 1. Inspect counts before copying: counts ONLY the 1 valid in-jail voice file (never photo or traversal)
    inspected = intake.inspect_whatsapp_desktop()
    assert inspected == {"voice_files": 1, "voice_bytes": len(voice_clip)}

    # 2. Copy with include_voice=False: copies SQLite DBs only, no Message/ folder
    res_no_voice = intake.copy_whatsapp_desktop(include_voice=False)
    assert "voice" not in res_no_voice
    assert not (isolated_env / "sources" / "whatsapp" / "Message").exists()

    # 3. Copy with include_voice=True (the default): copies ONLY the 1 audio file, never photo1.jpg or outside_secret
    res_with_voice = intake.copy_whatsapp_desktop()
    assert res_with_voice["voice"] == 1
    assert res_with_voice["voice_bytes"] == len(voice_clip)
    copied_msg_files = [p.name for p in (isolated_env / "sources" / "whatsapp" / "Message").rglob("*") if p.is_file()]
    assert copied_msg_files == ["note1.opus"]

    # Also plant a traversal target outside `sources/whatsapp/Message` to test `import_whatsapp`'s own jail check
    (isolated_env / "sources" / "outside_secret.opus").write_bytes(make_wav_bytes(90))

    con = db.connect()
    try:
        assert sources.import_whatsapp(con) is True
        rows = con.execute(
            "SELECT m.kind, cm.sha256, cm.ext, cm.seconds"
            " FROM chat_messages m LEFT JOIN chat_media cm ON cm.message_id = m.id AND cm.kind = 'voice'"
            " ORDER BY m.ts"
        ).fetchall()
        assert rows == [
            ("voice", sha_clip, "opus", 42),   # in-jail audio stored + duration kept
            ("voice", None, None, 19),         # missing file -> voice without sha256, duration kept
            ("voice", None, None, 11),         # path traversal `../../outside_secret.opus` REFUSED!
            ("media", None, None, None),       # ZMESSAGETYPE=1 photo stays media
        ]
        assert voice.stats(con)["whatsapp"] == {
            "messages": 3, "with_file": 1, "without_file": 2, "seconds": 72, "transcribed": 0,
        }
    finally:
        con.close()


def test_signal_desktop_voice_readable_vs_encrypted_and_reimport(isolated_env):
    import json

    from contacts import sources

    sig_dir = isolated_env / "sources" / "relay" / "signal"
    (sig_dir / "attachments.noindex" / "ab").mkdir(parents=True)

    readable_wav = make_wav_bytes(160)
    sha_wav = hashlib.sha256(readable_wav).hexdigest()
    (sig_dir / "attachments.noindex" / "ab" / "readable_voice.wav").write_bytes(readable_wav)

    # Simulated encrypted Signal Desktop v7+ attachment (random non-audio ciphertext bytes)
    (sig_dir / "attachments.noindex" / "ab" / "encrypted_voice.aac").write_bytes(b"\x8a\x19\x3c\x71" * 40)

    aci_ana = "aaaaaaaa-0000-4000-8000-000000000001"
    sig_db = sqlite3.connect(sig_dir / "signal-desktop.sqlite")
    sig_db.executescript(
        """
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE contacts (conv_id TEXT, aci TEXT, e164 TEXT, name TEXT, profile_name TEXT);
        CREATE TABLE groups (conv_id TEXT, ref TEXT, title TEXT, members TEXT);
        CREATE TABLE messages (
            id TEXT, conv_id TEXT, sent_at INTEGER, from_me INTEGER, author_aci TEXT,
            kind TEXT, text TEXT, n_att INTEGER, n_reactions INTEGER, attachments TEXT
        );
        INSERT INTO meta VALUES ('format', '1');
        """
    )
    sig_db.execute(
        "INSERT INTO contacts VALUES ('c-ana', ?, '+5511977771234', 'Ana Exemplo', 'Ana')",
        (aci_ana,),
    )
    sig_db.executemany(
        "INSERT INTO messages VALUES (?, 'c-ana', ?, ?, ?, ?, ?, ?, 0, ?)",
        [
            (
                "m1", 1710000100000, 0, aci_ana, "media", None, 1,
                json.dumps([{"contentType": "audio/wav", "flags": 1, "durationSeconds": 28, "path": "ab/readable_voice.wav"}]),
            ),
            (
                "m2", 1710000200000, 1, None, "media", None, 1,
                json.dumps([{"contentType": "audio/aac", "voiceNote": True, "durationSeconds": 14, "path": "ab/encrypted_voice.aac"}]),
            ),
            (
                "m3", 1710000300000, 0, aci_ana, "media", None, 1,
                json.dumps([{"contentType": "audio/mpeg", "flags": 0, "path": "ab/song.mp3"}]),  # regular music attachment -> stays media
            ),
        ],
    )
    sig_db.commit()
    sig_db.close()

    con = db.connect()
    try:
        assert sources.import_signal(con) is True
        assert sources.import_signal(con) is True  # idempotent re-import

        rows = con.execute(
            "SELECT m.kind, cm.sha256, cm.ext, cm.seconds"
            " FROM chat_messages m LEFT JOIN chat_media cm ON cm.message_id = m.id AND cm.kind = 'voice'"
            " ORDER BY m.ts"
        ).fetchall()
        assert rows == [
            ("voice", sha_wav, "wav", 28),   # readable voice attachment stored
            ("voice", None, None, 14),       # encrypted attachment -> voice without file, duration preserved
            ("media", None, None, None),     # audio/* without voice mark -> stays media
        ]
        assert voice.stats(con)["signal"] == {
            "messages": 2, "with_file": 1, "without_file": 1, "seconds": 42, "transcribed": 0,
        }
    finally:
        con.close()


def test_telegram_voice_message_video_message_missing_marker_and_reimport(isolated_env):
    import json
    import zipfile

    from contacts import sources

    tg_dir = isolated_env / "sources" / "telegram"
    tg_dir.mkdir(parents=True)
    clip_ogg = b"OggS" + make_wav_bytes(130)
    sha_ogg = hashlib.sha256(clip_ogg).hexdigest()

    export = {
        "personal_information": {"user_id": 100},
        "contacts": {"list": [{"first_name": "Beto", "last_name": "Exemplo", "phone_number": "+5511966661111"}]},
        "chats": {
            "list": [
                {
                    "id": 200,
                    "name": "Beto Exemplo",
                    "type": "personal_chat",
                    "messages": [
                        {
                            "id": 1,
                            "type": "message",
                            "date_unixtime": "1720000100",
                            "from_id": "user200",
                            "media_type": "voice_message",
                            "file": "chats/chat_01/voice_messages/audio_1.ogg",
                            "mime_type": "audio/ogg",
                            "duration_seconds": 33,
                            "text": "",
                        },
                        {
                            "id": 2,
                            "type": "message",
                            "date_unixtime": "1720000200",
                            "from_id": "user100",
                            "media_type": "voice_message",
                            "file": "(File not included. Change data exporting settings to download.)",
                            "duration_seconds": 17,
                            "text": "",
                        },
                        {
                            "id": 3,
                            "type": "message",
                            "date_unixtime": "1720000300",
                            "from_id": "user200",
                            "media_type": "video_message",
                            "file": "chats/chat_01/round_video_messages/video_1.mp4",
                            "duration_seconds": 9,
                            "text": "",
                        },
                    ],
                }
            ]
        },
    }
    with zipfile.ZipFile(tg_dir / "tg_export.zip", "w") as zf:
        zf.writestr("ChatExport/result.json", json.dumps(export))
        zf.writestr("ChatExport/chats/chat_01/voice_messages/audio_1.ogg", clip_ogg)

    con = db.connect()
    try:
        assert sources.import_telegram(con) is True
        assert sources.import_telegram(con) is True  # idempotent

        rows = con.execute(
            "SELECT m.from_me, m.kind, cm.sha256, cm.ext, cm.seconds"
            " FROM chat_messages m LEFT JOIN chat_media cm ON cm.message_id = m.id AND cm.kind = 'voice'"
            " ORDER BY m.ts"
        ).fetchall()
        assert rows == [
            (0, "voice", sha_ogg, "ogg", 33),
            (1, "voice", None, None, 17),     # "(File not included...)" -> voice without file
            (0, "media", None, None, None),   # video_message -> stays media
        ]
        assert voice.stats(con)["telegram"] == {
            "messages": 2, "with_file": 1, "without_file": 1, "seconds": 50, "transcribed": 0,
        }
    finally:
        con.close()


def test_facebook_and_instagram_audio_files_from_zip_missing_and_reimport(isolated_env):
    import json
    import zipfile

    from contacts import sources_facebook as fb, sources_instagram as ig

    fb_clip = b"\x00\x00\x00\x18ftypM4A " + make_wav_bytes(110)
    ig_clip = b"\x00\x00\x00\x18ftypmp42" + make_wav_bytes(140)
    sha_fb = hashlib.sha256(fb_clip).hexdigest()
    sha_ig = hashlib.sha256(ig_clip).hexdigest()

    # 1. Facebook export with both HTML `<audio src>` and JSON `audio_files: [{"uri": ".../audio/....mp4"}]`
    fb_dir = isolated_env / "sources" / "facebook"
    fb_dir.mkdir(parents=True)
    fb_profile_html = (
        "<html><body><table><tr><th>Nome</th><td>Dono Exemplo</td></tr></table></body></html>"
    )
    fb_msg_html = (
        '<html><body><h1>Carla Exemplo</h1>'
        '<section class="_a6-g"><h2 class="_a6-h _a6-i">Carla Exemplo</h2>'
        '<div class="_a6-p"><div><div></div><div>Carla Exemplo enviou um áudio.</div><div></div><div></div>'
        '<div><audio src="your_facebook_activity/messages/inbox/carla_10/audio/clip1.mp4" controls></audio></div>'
        '</div></div><footer><div class="_a72d">mar 05, 2024 3:04:05 da tarde/noite</div></footer></section>'
        '<section class="_a6-g"><h2 class="_a6-h _a6-i">Dono Exemplo</h2>'
        '<div class="_a6-p"><div><div></div><div></div><div></div><div></div>'
        '<div><audio src="your_facebook_activity/messages/inbox/carla_10/audio/missing.mp4" controls></audio></div>'
        '</div></div><footer><div class="_a72d">mar 05, 2024 3:06:00 da tarde/noite</div></footer></section>'
        '</body></html>'
    )
    fb_json_thread = {
        "participants": [{"name": "Diego Exemplo"}, {"name": "Dono Exemplo"}],
        "title": "Diego Exemplo",
        "messages": [
            {
                "sender_name": "Diego Exemplo",
                "timestamp_ms": 1715000100000,
                "content": "Diego Exemplo enviou um áudio.",
                "audio_files": [{"uri": "your_facebook_activity/messages/inbox/diego_20/audio/clip_json.mp4"}],
            }
        ],
    }
    fb_zip = fb_dir / "fb_voice.zip"
    with zipfile.ZipFile(fb_zip, "w") as zf:
        zf.writestr("personal_information/profile_information/profile_information.html", fb_profile_html)
        zf.writestr("your_facebook_activity/messages/inbox/carla_10/message_1.html", fb_msg_html)
        zf.writestr("your_facebook_activity/messages/inbox/carla_10/audio/clip1.mp4", fb_clip)
        zf.writestr("your_facebook_activity/messages/inbox/diego_20/message_1.json", json.dumps(fb_json_thread))
        zf.writestr("your_facebook_activity/messages/inbox/diego_20/audio/clip_json.mp4", fb_clip)

    # 2. Instagram JSON export with `audio_files: [{"uri": ".../audio/....mp4"}]` (present and absent)
    ig_dir = isolated_env / "sources" / "instagram"
    ig_dir.mkdir(parents=True)
    ig_profile = {
        "profile_user": [
            {
                "string_map_data": {
                    "Username": {"value": "dono.exemplo"},
                    "Name": {"value": "Dono Exemplo"},
                }
            }
        ]
    }
    ig_thread = {
        "participants": [{"name": "Elena Exemplo"}, {"name": "Dono Exemplo"}],
        "title": "Elena Exemplo",
        "messages": [
            {
                "sender_name": "Dono Exemplo",
                "timestamp_ms": 1725000200000,
                "audio_files": [{"uri": "your_instagram_activity/messages/inbox/elena.exemplo_99/audio/missing_ig.mp4"}],
            },
            {
                "sender_name": "Elena Exemplo",
                "timestamp_ms": 1725000100000,
                "content": "Elena Exemplo sent an audio.",
                "audio_files": [{"uri": "your_instagram_activity/messages/inbox/elena.exemplo_99/audio/voice_ig.mp4"}],
            },
        ],
    }
    ig_zip = ig_dir / "ig_voice.zip"
    with zipfile.ZipFile(ig_zip, "w") as zf:
        zf.writestr("personal_information/personal_information/personal_information.json", json.dumps(ig_profile))
        zf.writestr("your_instagram_activity/messages/inbox/elena.exemplo_99/message_1.json", json.dumps(ig_thread))
        zf.writestr("your_instagram_activity/messages/inbox/elena.exemplo_99/audio/voice_ig.mp4", ig_clip)

    con = db.connect()
    try:
        assert fb.import_facebook(con) is not None
        assert fb.import_facebook(con) is not None  # idempotent
        assert ig.import_instagram(con) is not None
        assert ig.import_instagram(con) is not None  # idempotent

        fb_rows = con.execute(
            "SELECT m.from_me, m.kind, cm.sha256, cm.ext"
            " FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id"
            " LEFT JOIN chat_media cm ON cm.message_id = m.id AND cm.kind = 'voice'"
            " WHERE t.source = 'facebook' ORDER BY m.ts"
        ).fetchall()
        assert fb_rows == [
            (0, "voice", sha_fb, "mp4"),
            (1, "voice", None, None),
            (0, "voice", sha_fb, "mp4"),
        ]

        ig_rows = con.execute(
            "SELECT m.from_me, m.kind, cm.sha256, cm.ext"
            " FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id"
            " LEFT JOIN chat_media cm ON cm.message_id = m.id AND cm.kind = 'voice'"
            " WHERE t.source = 'instagram' ORDER BY m.ts"
        ).fetchall()
        assert ig_rows == [
            (0, "voice", sha_ig, "mp4"),
            (1, "voice", None, None),
        ]

        st = voice.stats(con)
        assert st["facebook"] == {
            "messages": 3, "with_file": 2, "without_file": 1, "seconds": 0, "transcribed": 0,
        }
        assert st["instagram"] == {
            "messages": 2, "with_file": 1, "without_file": 1, "seconds": 0, "transcribed": 0,
        }
        stored_names = sorted(p.name for p in (isolated_env / "sources" / "voice").rglob("*") if p.is_file())
        assert stored_names == sorted([f"{sha_fb}.mp4", f"{sha_ig}.mp4"])
    finally:
        con.close()


def test_voice_http_auth_range_chat_media_guard_and_demo_mode(isolated_env, monkeypatch):
    import http.client
    import threading

    from contacts import demo_mode, demo_shape, interactions, people
    from contacts.web import server

    clip = make_wav_bytes(200)
    sha_registered, n_bytes = voice.store(clip, "wav")
    assert n_bytes == len(clip)

    # A second file stored on disk that is NOT referenced in `chat_media`: must never be served!
    orphan_clip = make_wav_bytes(160)
    sha_orphan, _ = voice.store(orphan_clip, "wav")
    assert sha_orphan != sha_registered

    con = db.connect()
    try:
        db.ddl(con, db.CARD_SCHEMA)
        con.execute("INSERT INTO identities(id, kind, value) VALUES (1, 'phone', '+5511988887777')")
        con.execute(
            "INSERT INTO cards(id, origin, source, name) VALUES (1, 'whatsapp', 'wa', 'Ana Exemplo')"
        )
        con.execute("INSERT INTO card_identities(card_id, identity_id) VALUES (1, 1)")
        con.execute(
            "INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (1, 'whatsapp', 'c1', 'Ana Exemplo', 0)"
        )
        con.execute("INSERT INTO chat_members(thread_id, identity_id) VALUES (1, 1)")
        voice.insert_chat_messages_with_media(
            con,
            [(1, 1715000000, 1, 0, "voice", None, 1, 0, (sha_registered, "wav", "audio/wav", len(clip), 42))],
        )
        con.commit()
        people.build_people()
        interactions.build(con, quiet=True)
    finally:
        con.close()

    srv = server.make_server(0)
    port = srv.server_address[1]
    assert port not in (8765, 8766, 8767)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    def request(method: str, path: str, headers: dict[str, str] | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            req_headers = {"Host": f"127.0.0.1:{port}", **(headers or {})}
            conn.request(method, path, headers=req_headers)
            resp = conn.getresponse()
            body = resp.read()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, hdrs, body
        finally:
            conn.close()

    auth = {"X-Contatos-Key": srv.key}
    try:
        # 1. Missing key -> 401; wrong key -> 401
        st, _, _ = request("GET", f"/api/voice/{sha_registered}")
        assert st == 401
        st, _, _ = request("GET", f"/api/voice/{sha_registered}", {"X-Contatos-Key": "wrong-key"})
        assert st == 401

        # 2. Path traversal and non-hash paths -> 404
        for bad in ("../../etc/passwd", "..%2F..%2Fetc%2Fpasswd", "not-a-sha", sha_registered.upper()):
            st, _, _ = request("GET", f"/api/voice/{bad}", auth)
            assert st == 404

        # 3. File exists in sources/voice/ but is NOT in `chat_media` -> 404
        st, _, _ = request("GET", f"/api/voice/{sha_orphan}", auth)
        assert st == 404

        # 4. Full 200 OK + CSP media-src 'self' + Accept-Ranges + ETag 304 + HEAD
        st, hdrs, body = request("GET", f"/api/voice/{sha_registered}", auth)
        assert st == 200
        assert body == clip
        assert hdrs["content-type"] == "audio/wav"
        assert hdrs["accept-ranges"] == "bytes"
        assert hdrs["content-length"] == str(len(clip))
        assert "media-src 'self'" in hdrs["content-security-policy"]
        etag = hdrs["etag"]
        assert etag == f'"{sha_registered}"'

        st, _, body_304 = request("GET", f"/api/voice/{sha_registered}", {**auth, "If-None-Match": etag})
        assert st == 304
        assert body_304 == b""

        st, hdrs_head, body_head = request("HEAD", f"/api/voice/{sha_registered}", auth)
        assert st == 200
        assert hdrs_head["content-length"] == str(len(clip))
        assert body_head == b""

        # 5. HTTP Range (206 Partial Content) for slice, open-ended, and suffix ranges
        st, hdrs_r1, body_r1 = request("GET", f"/api/voice/{sha_registered}", {**auth, "Range": "bytes=0-15"})
        assert st == 206
        assert hdrs_r1["content-range"] == f"bytes 0-15/{len(clip)}"
        assert hdrs_r1["content-length"] == "16"
        assert body_r1 == clip[:16]

        st, hdrs_r2, body_r2 = request("GET", f"/api/voice/{sha_registered}", {**auth, "Range": "bytes=40-"})
        assert st == 206
        assert hdrs_r2["content-range"] == f"bytes 40-{len(clip) - 1}/{len(clip)}"
        assert body_r2 == clip[40:]

        st, hdrs_r3, body_r3 = request("GET", f"/api/voice/{sha_registered}", {**auth, "Range": "bytes=-12"})
        assert st == 206
        assert hdrs_r3["content-range"] == f"bytes {len(clip) - 12}-{len(clip) - 1}/{len(clip)}"
        assert body_r3 == clip[-12:]

        # 6. Invalid / out-of-bounds ranges -> 416 Range Not Satisfiable
        # (a sign that only looks like a digit and a number too long to convert are refused the same way)
        for bad_range in (f"bytes={len(clip)}-{len(clip) + 10}", "bytes=20-5", "bytes=-0",
                          "bytes=\u00b2-", "bytes=0-\u00b2", "bytes=" + "9" * 5000 + "-"):
            st, hdrs_416, body_416 = request("GET", f"/api/voice/{sha_registered}", {**auth, "Range": bad_range})
            assert st == 416
            assert hdrs_416["content-range"] == f"bytes */{len(clip)}"
            assert body_416 == b""

        # 7. Demo mode: an active demo root never serves the real archive's sha256
        demo_dir = isolated_env / "demo"
        (demo_dir / "data").mkdir(parents=True, exist_ok=True)
        (demo_dir / "sources").mkdir(parents=True, exist_ok=True)
        demo.generate(demo_dir / "data" / "contacts.db", n_people=12, quiet=True)
        paths.activate_root(demo_dir, demo=True)
        srv.demo_mode = True
        st_demo, _, _ = request("GET", f"/api/voice/{sha_registered}", auth)
        assert st_demo == 404
        paths.activate_root(isolated_env, demo=False)
    finally:
        srv.shutdown()
        srv.server_close()


def test_messages_api_voice_fields_transcript_search_sources_and_preview(isolated_env):
    import json
    import http.client
    import threading

    from contacts import interactions, people, text_index
    from contacts.web import server

    clip = make_wav_bytes(180)
    sha_clip, n_bytes = voice.store(clip, "wav")

    con = db.connect()
    try:
        db.ddl(con, db.CARD_SCHEMA)
        con.execute("INSERT INTO identities(id, kind, value) VALUES (1, 'phone', '+5511955554444')")
        con.execute("INSERT INTO cards(id, origin, source, name) VALUES (1, 'whatsapp', 'wa', 'Clara Exemplo')")
        con.execute("INSERT INTO card_identities(card_id, identity_id) VALUES (1, 1)")
        con.execute(
            "INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (1, 'whatsapp', 'c1', 'Clara Exemplo', 0)"
        )
        con.execute("INSERT INTO chat_members(thread_id, identity_id) VALUES (1, 1)")
        voice.insert_chat_messages_with_media(
            con,
            [
                (1, 1720000100, 1, 0, "text", "Oi, tudo bem?", 0, 0),
                (1, 1720000200, 1, 0, "voice", None, 1, 0, (sha_clip, "wav", "audio/wav", n_bytes, 42)),
                (1, 1720000300, None, 1, "voice", None, 1, 0, (None, None, None, None, 18)),
            ],
        )
        # Insert a manual voice transcript row (Step 1 contract: tests insert a row by hand)
        con.execute(
            "INSERT INTO voice_transcripts(sha256, text, language, engine, model, seconds, created_ts)"
            " VALUES (?, ?, 'pt', 'manual', 'test', 42, 1720000400)",
            (sha_clip, "Combinamos o almoço de domingo na padaria nova."),
        )
        con.commit()
        people.build_people()
        interactions.build(con, quiet=True)
        uid = con.execute("SELECT uid FROM people WHERE is_me = 0 LIMIT 1").fetchone()[0]
    finally:
        con.close()

    srv = server.make_server(0)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    def get_json(path: str, lang: str = "pt") -> dict:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request(
                "GET",
                path,
                headers={"Host": f"127.0.0.1:{port}", "X-Contatos-Key": srv.key, "X-Contatos-Lang": lang},
            )
            resp = conn.getresponse()
            raw = resp.read()
            assert resp.status == 200, raw
            return json.loads(raw.decode("utf-8"))
        finally:
            conn.close()

    try:
        # 1. Conversation list without search: latest message is `voice` (18s)
        listing = get_json("/api/messages/threads")
        assert listing["total"] == 1
        thr0 = listing["threads"][0]
        assert thr0["id"] == "chat:1"
        assert thr0["snippet_kind"] == "voice"
        assert thr0["snippet_seconds"] == 18

        # 2. Reader payload: per-message `seconds`, `has_file`, `sha256`, `mime`, `transcript`
        detail = get_json("/api/messages/thread?id=chat:1")
        by_kind = [m for m in detail["messages"] if m["kind"] == "voice"]
        assert len(by_kind) == 2
        assert by_kind[0]["seconds"] == 42
        assert by_kind[0]["has_file"] is True
        assert by_kind[0]["sha256"] == sha_clip
        assert by_kind[0]["mime"] == "audio/wav"
        assert by_kind[0]["transcript"] == "Combinamos o almoço de domingo na padaria nova."

        assert by_kind[1]["seconds"] == 18
        assert by_kind[1]["has_file"] is False
        assert by_kind[1]["sha256"] is None
        assert by_kind[1]["mime"] is None
        assert by_kind[1]["transcript"] is None

        # 3. Search finds `voice_transcripts.text` BEFORE `text_index.sync` (LIKE fallback + folded transcript)
        found_before = get_json("/api/messages/threads?q=almoco")
        assert found_before["total"] == 1
        assert found_before["facets"]["whatsapp"] == 1
        assert "almoço" in found_before["threads"][0]["snippet"]

        # 4. Build FTS5 text_index and verify accent-insensitive transcript search STILL works via FTS path!
        con = db.connect()
        try:
            text_index.sync(con)
        finally:
            con.close()

        found_after = get_json("/api/messages/threads?q=almoco")
        assert found_after["total"] == 1
        assert found_after["facets"]["whatsapp"] == 1
        assert "almoço" in found_after["threads"][0]["snippet"]

        detail_hit = get_json("/api/messages/thread?id=chat:1&q=almoco")
        assert detail_hit["total_matches"] == 1
        assert detail_hit["matches"][0]["id"] == by_kind[0]["id"]
        assert detail_hit["focus_id"] == by_kind[0]["id"]

        # 5. Sources endpoint returns voice stats
        src_data = get_json("/api/sources")
        wa_src = next(s for s in src_data["sources"] if s["key"] == "whatsapp")
        assert wa_src["voice"] == {
            "messages": 2,
            "with_file": 1,
            "without_file": 1,
            "seconds": 60,
            "transcribed": 1,
        }

        # 6. Dossier / person preview formats voice sample in PT and EN
        prev_pt = get_json(f"/api/person/{uid}/preview", lang="pt")
        assert prev_pt["items"][0]["kind"] == "voice"
        assert prev_pt["items"][0]["seconds"] == 18
        assert prev_pt["items"][0]["text"] == "mensagem de voz · 0:18"

        prev_en = get_json(f"/api/person/{uid}/preview", lang="en")
        assert prev_en["items"][0]["text"] == "voice message · 0:18"
    finally:
        srv.shutdown()
        srv.server_close()





def _whatsapp_app_copy(folder: Path, messages: list[tuple[int, int, int, str | None]]) -> None:
    """A minimal WhatsApp app database with one chat (Ana Exemplo): `(ts, from_me, type, text)` rows."""
    from contacts import sources

    folder.mkdir(parents=True, exist_ok=True)
    cs = sqlite3.connect(folder / "ChatStorage.sqlite")
    try:
        cs.executescript(
            """
            CREATE TABLE ZWAPROFILEPUSHNAME (ZJID TEXT, ZPUSHNAME TEXT);
            CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID TEXT, ZPARTNERNAME TEXT);
            CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMEMBERJID TEXT);
            CREATE TABLE ZWAMESSAGE (
                Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMESSAGEDATE REAL,
                ZISFROMME INTEGER, ZMESSAGETYPE INTEGER, ZTEXT TEXT, ZGROUPMEMBER INTEGER, ZSTANZAID TEXT
            );
            INSERT INTO ZWACHATSESSION VALUES (1, '5511900000001@s.whatsapp.net', 'Ana Exemplo');
            """
        )
        cs.executemany(
            "INSERT INTO ZWAMESSAGE VALUES (?, 1, ?, ?, ?, ?, NULL, ?)",
            [(n, ts - sources.APPLE_EPOCH, mine, typ, text, f"s{n}")
             for n, (ts, mine, typ, text) in enumerate(messages, start=1)],
        )
        cs.commit()
    finally:
        cs.close()
    cv2 = sqlite3.connect(folder / "ContactsV2.sqlite")
    try:
        cv2.executescript(
            """
            CREATE TABLE ZWAADDRESSBOOKCONTACT (ZWHATSAPPID TEXT, ZLID TEXT, ZFULLNAME TEXT, ZBUSINESSNAME TEXT);
            INSERT INTO ZWAADDRESSBOOKCONTACT VALUES ('5511900000001@s.whatsapp.net', NULL, 'Ana Exemplo', NULL);
            """
        )
        cv2.commit()
    finally:
        cv2.close()


def _whatsapp_kinds(con) -> list[tuple[int, str, str | None]]:
    return con.execute(
        "SELECT m.from_me, m.kind, cm.sha256 FROM chat_messages m"
        " LEFT JOIN chat_media cm ON cm.message_id = m.id AND cm.kind = 'voice' ORDER BY m.ts, m.id"
    ).fetchall()


def test_a_voice_message_is_counted_once_when_an_export_only_says_media_omitted(isolated_env):
    """The app's copy knows a voice message as one; an Android export without media writes the same
    placeholder for a photo and for a voice message. Both are the same message, not two."""
    from datetime import datetime

    from contacts import sources

    at = lambda h, m, s=0: int(datetime(2024, 5, 10, h, m, s).timestamp())  # noqa: E731
    _whatsapp_app_copy(isolated_env / "sources" / "whatsapp", [
        (at(14, 0, 5), 1, 0, "Oi Ana!"),
        (at(14, 1, 20), 0, 3, None),   # a voice message
        (at(14, 2, 40), 0, 1, None),   # a photo
        (at(14, 3, 10), 1, 3, None),   # a voice message of the owner's
    ])
    exports_dir = isolated_env / "sources" / "whatsapp" / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    (exports_dir / "Conversa do WhatsApp com Ana Exemplo.txt").write_text(
        "10/05/2024 14:00 - Dono Exemplo: Oi Ana!\n"
        "10/05/2024 14:01 - Ana Exemplo: <Mídia oculta>\n"
        "10/05/2024 14:02 - Ana Exemplo: <Mídia oculta>\n"
        "10/05/2024 14:03 - Dono Exemplo: <Media omitted>\n",
        encoding="utf-8",
    )
    con = db.connect()
    try:
        assert sources.import_whatsapp(con) is True
        assert _whatsapp_kinds(con) == [(1, "text", None), (0, "voice", None), (0, "media", None), (1, "voice", None)]
        assert con.execute("SELECT COUNT(*) FROM chat_threads WHERE source = 'whatsapp'").fetchone()[0] == 1
    finally:
        con.close()


def test_an_untyped_export_line_becomes_the_voice_message_a_later_export_brings(isolated_env):
    """Two exports of one chat: the first only says "<Media omitted>", the second brings the audio.
    The message is kept once, as a voice message with its file; a photo is never taken for one."""
    import zipfile

    from contacts import sources

    clip = make_wav_bytes(140)
    exports_dir = isolated_env / "sources" / "whatsapp" / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    # Read first (file names are read in order): the export without media.
    (exports_dir / "Conversa do WhatsApp com Ana Exemplo.txt").write_text(
        "10/05/2024 14:00 - Dono Exemplo: Oi Ana!\n"
        "10/05/2024 14:01 - Ana Exemplo: <Mídia oculta>\n"
        "10/05/2024 14:05 - Ana Exemplo: imagem ocultada\n",
        encoding="utf-8",
    )
    with zipfile.ZipFile(exports_dir / "WhatsApp Chat - Ana Exemplo.zip", "w") as zf:
        zf.writestr(
            "_chat.txt",
            "[10/05/2024, 14:00:10] Dono Exemplo: Oi Ana!\n"
            "[10/05/2024, 14:01:30] Ana Exemplo: <attached: 00000010-AUDIO-2024-05-10-14-01-30.opus>\n"
            "[10/05/2024, 14:05:20] Ana Exemplo: audio omitted\n",   # beside a photo: another message
        )
        zf.writestr("00000010-AUDIO-2024-05-10-14-01-30.opus", clip)
    con = db.connect()
    try:
        assert sources.import_whatsapp(con) is True
        assert _whatsapp_kinds(con) == [
            (1, "text", None),
            (0, "voice", hashlib.sha256(clip).hexdigest()),
            (0, "media", None),    # the photo of the first export stays a photo
            (0, "voice", None),    # and the voice message beside it is its own message
        ]
    finally:
        con.close()


def _damage_member(zpath: Path, member: str) -> None:
    """Overwrite a deflated member's data in place, so that reading it fails inside zlib (a file
    cut or damaged on the way), while the archive still opens and lists it."""
    import struct
    import zipfile

    with zipfile.ZipFile(zpath) as zf:
        info = zf.getinfo(member)
    raw = bytearray(zpath.read_bytes())
    name_len, extra_len = struct.unpack_from("<HH", raw, info.header_offset + 26)
    start = info.header_offset + 30 + name_len + extra_len
    raw[start:start + info.compress_size] = b"\xff" * info.compress_size
    zpath.write_bytes(bytes(raw))


def test_a_damaged_audio_file_in_an_archive_does_not_stop_the_import(isolated_env):
    """One audio file that cannot be read costs that one audio, not the whole source: the message
    stays as a voice message without its file and everything else is imported."""
    import json
    import zipfile
    import zlib

    from contacts import sources

    good, bad = make_wav_bytes(150), make_wav_bytes(900)
    sha_good = hashlib.sha256(good).hexdigest()

    # A WhatsApp chat exported with media.
    exports_dir = isolated_env / "sources" / "whatsapp" / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    wa_zip = exports_dir / "WhatsApp Chat - Ana Exemplo.zip"
    with zipfile.ZipFile(wa_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "_chat.txt",
            "[10/05/2024, 09:00:00] Dono Exemplo: Bom dia!\n"
            "[10/05/2024, 09:01:00] Ana Exemplo: <attached: 00000010-AUDIO-2024-05-10-09-01-00.opus>\n"
            "[10/05/2024, 09:02:00] Ana Exemplo: <attached: 00000011-AUDIO-2024-05-10-09-02-00.opus>\n",
        )
        zf.writestr("00000010-AUDIO-2024-05-10-09-01-00.opus", bad)
        zf.writestr("00000011-AUDIO-2024-05-10-09-02-00.opus", good)
    _damage_member(wa_zip, "00000010-AUDIO-2024-05-10-09-01-00.opus")
    with zipfile.ZipFile(wa_zip) as zf, pytest.raises(zlib.error):   # the fault this test is about
        zf.read("00000010-AUDIO-2024-05-10-09-01-00.opus")
    with zipfile.ZipFile(wa_zip) as zf:
        assert voice.try_store_member(zf, zf.getinfo("00000010-AUDIO-2024-05-10-09-01-00.opus"), "opus") is None

    # A Telegram archive.
    tg_dir = isolated_env / "sources" / "telegram"
    tg_dir.mkdir(parents=True)
    tg_zip = tg_dir / "tg_export.zip"
    voice_msg = lambda n, name: {  # noqa: E731
        "id": n, "type": "message", "date_unixtime": str(1720000000 + n * 100), "from_id": "user200",
        "media_type": "voice_message", "file": f"chats/chat_01/voice_messages/{name}",
        "mime_type": "audio/ogg", "duration_seconds": 10 + n, "text": "",
    }
    export = {
        "personal_information": {"user_id": 100},
        "contacts": {"list": [{"first_name": "Beto", "last_name": "Exemplo", "phone_number": "+5511966661111"}]},
        "chats": {"list": [{
            "id": 200, "name": "Beto Exemplo", "type": "personal_chat",
            "messages": [voice_msg(1, "audio_1.ogg"), voice_msg(2, "audio_2.ogg")],
        }]},
    }
    with zipfile.ZipFile(tg_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("ChatExport/result.json", json.dumps(export))
        zf.writestr("ChatExport/chats/chat_01/voice_messages/audio_1.ogg", bad)
        zf.writestr("ChatExport/chats/chat_01/voice_messages/audio_2.ogg", good)
    _damage_member(tg_zip, "ChatExport/chats/chat_01/voice_messages/audio_1.ogg")

    con = db.connect()
    try:
        assert sources.import_whatsapp(con) is True
        assert sources.import_telegram(con) is True
        rows = con.execute(
            "SELECT t.source, m.kind, cm.sha256 FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id"
            " LEFT JOIN chat_media cm ON cm.message_id = m.id AND cm.kind = 'voice' ORDER BY t.source, m.ts"
        ).fetchall()
        assert rows == [
            ("telegram", "voice", None), ("telegram", "voice", sha_good),
            ("whatsapp", "text", None), ("whatsapp", "voice", None), ("whatsapp", "voice", sha_good),
        ]
    finally:
        con.close()
    kept = [p.name for p in (isolated_env / "sources" / "voice").rglob("*") if p.is_file()]
    assert sorted(kept) == sorted([f"{sha_good}.opus", f"{sha_good}.ogg"])   # and no half-written file


def test_a_chat_present_in_three_copies_is_kept_once(isolated_env):
    """The app's copy and two exports of the same chat (or three exports) hold each message once:
    a message matched by one copy is still there for the next copy to find."""
    from datetime import datetime

    from contacts import sources

    at = lambda h, m, s=0: int(datetime(2024, 5, 10, h, m, s).timestamp())  # noqa: E731
    _whatsapp_app_copy(isolated_env / "sources" / "whatsapp", [
        (at(14, 0, 5), 1, 0, "Oi Ana!"),
        (at(14, 1, 20), 0, 0, "ok"),
        (at(14, 1, 40), 0, 0, "ok"),     # said twice: two messages
        (at(14, 2, 10), 0, 3, None),     # a voice message
    ])
    exports_dir = isolated_env / "sources" / "whatsapp" / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    android = (
        "10/05/2024 14:00 - Dono Exemplo: Oi Ana!\n"
        "10/05/2024 14:01 - Ana Exemplo: ok\n"
        "10/05/2024 14:01 - Ana Exemplo: ok\n"
        "10/05/2024 14:02 - Ana Exemplo: <Mídia oculta>\n"
    )
    (exports_dir / "Conversa do WhatsApp com Ana Exemplo.txt").write_text(android, encoding="utf-8")
    (exports_dir / "WhatsApp Chat with Ana Exemplo.txt").write_text(android, encoding="utf-8")
    (exports_dir / "_chat - Ana Exemplo.txt").write_text(
        "[10/05/2024, 14:00:05] Dono Exemplo: Oi Ana!\n"
        "[10/05/2024, 14:01:20] Ana Exemplo: ok\n"
        "[10/05/2024, 14:01:40] Ana Exemplo: ok\n"
        "[10/05/2024, 14:02:10] Ana Exemplo: audio omitted\n"
        "[10/05/2024, 14:09:00] Ana Exemplo: Só neste arquivo\n",
        encoding="utf-8",
    )
    con = db.connect()
    try:
        assert sources.import_whatsapp(con) is True
        got = con.execute("SELECT from_me, kind, text FROM chat_messages ORDER BY ts, id").fetchall()
        assert got == [
            (1, "text", "Oi Ana!"), (0, "text", "ok"), (0, "text", "ok"), (0, "voice", None),
            (0, "text", "Só neste arquivo"),
        ]
    finally:
        con.close()


def test_folded_column_migration_preserves_and_backfills_old_transcripts(isolated_env):
    db_path = isolated_env / "data" / "contacts.db"
    sha_a = "a" * 64
    sha_b = "b" * 64
    sha_fail = "c" * 64

    # Simulate an existing Step-1 database where `voice_transcripts` lacks `folded`
    old = sqlite3.connect(db_path)
    old.executescript(
        """
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE voice_transcripts (
            sha256 TEXT PRIMARY KEY,
            text TEXT,
            language TEXT,
            engine TEXT,
            model TEXT,
            seconds INTEGER,
            created_ts INTEGER
        );
        """
    )
    old.executemany(
        "INSERT INTO voice_transcripts(sha256, text, language, engine, model, seconds, created_ts)"
        " VALUES (?, ?, ?, 'faster-whisper', 'small', 20, 1700000000)",
        [
            (sha_a, "São Paulo e João combinam o almoço!", "pt"),
            (sha_b, "", None),
            (sha_fail, None, None),
        ],
    )
    old.commit()
    old.close()
    db.invalidate_init_cache()

    con = db.connect()
    try:
        cols = [r[1] for r in con.execute("PRAGMA table_info(voice_transcripts)")]
        assert "folded" in cols
        rows = dict(
            con.execute("SELECT sha256, folded FROM voice_transcripts").fetchall()
        )
        assert rows[sha_a] == "sao paulo e joao combinam o almoco!"
        assert rows[sha_b] == ""
        assert rows[sha_fail] is None
    finally:
        con.close()


def test_transcribe_pending_order_dedup_stop_failure_retry_and_missing_engine(isolated_env, monkeypatch):
    import builtins
    import sys

    # Store 5 synthetic audio clips: 4 valid WAV headers + 1 damaged payload
    b_old = make_wav_bytes(110)
    b_mid_fail = make_wav_bytes(140)
    b_silent = make_wav_bytes(170)
    b_newest = make_wav_bytes(210)
    b_corrupt = b"\x00\x01\x02\x03not-an-audio-container"

    sha_old, sz_old = voice.store(b_old, "wav")
    sha_fail, sz_fail = voice.store(b_mid_fail, "wav")
    sha_silent, sz_silent = voice.store(b_silent, "wav")
    sha_newest, sz_newest = voice.store(b_newest, "wav")
    sha_corrupt, sz_corrupt = voice.store(b_corrupt, "opus")

    con = db.connect()
    try:
        con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (1, 'whatsapp', 'c1', NULL, 0)")
        # Note: sha_newest is shared by TWO messages (ts=1000 and ts=5000) -> must be transcribed ONCE, first!
        voice.insert_chat_messages_with_media(
            con,
            [
                (1, 1000, None, 1, "voice", None, 1, 0, (sha_newest, "wav", "audio/wav", sz_newest, 12)),
                (1, 2000, None, 0, "voice", None, 1, 0, (sha_old, "wav", "audio/wav", sz_old, 8)),
                (1, 3000, None, 0, "voice", None, 1, 0, (sha_fail, "wav", "audio/wav", sz_fail, 15)),
                (1, 3500, None, 0, "voice", None, 1, 0, (sha_corrupt, "opus", "audio/ogg", sz_corrupt, 9)),
                (1, 4000, None, 1, "voice", None, 1, 0, (sha_silent, "wav", "audio/wav", sz_silent, 5)),
                (1, 5000, None, 0, "voice", None, 1, 0, (sha_newest, "wav", "audio/wav", sz_newest, 12)),
            ],
        )
        con.commit()

        # 0. Without faster_whisper installed, `transcribe_pending` returns counts + `why="no_engine"` (not an exception).
        monkeypatch.delitem(sys.modules, "faster_whisper", raising=False)
        real_import = builtins.__import__

        def block_fw(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "faster_whisper" or name.startswith("faster_whisper."):
                raise ModuleNotFoundError("No module named 'faster_whisper'")
            return real_import(name, globals, locals, fromlist, level)

        monkeypatch.setattr(builtins, "__import__", block_fw)
        no_eng = voice.transcribe_pending(con)
        assert no_eng["why"] == "no_engine"
        assert no_eng["pending"] == 5
        assert (no_eng["done"], no_eng["empty"], no_eng["failed"]) == (0, 0, 0)
        monkeypatch.setattr(builtins, "__import__", real_import)

        # 1. Fake engine run #1: stop after 2 files via `should_stop`, verifying newest-first order
        #    and that already-finished files remain committed!
        seen_order: list[str] = []
        progress_events: list[tuple[int, int]] = []

        class FakeEngine:
            name = "fake-whisper"

            def __init__(self, model_name: str, *, fail_sha: str | None = sha_fail):
                self.model = model_name
                self.fail_sha = fail_sha

            def transcribe(self, audio_path: Path) -> dict:
                sha = Path(audio_path).stem
                seen_order.append(sha)
                if sha == self.fail_sha:
                    raise RuntimeError("decoder error on audio")
                if sha == sha_silent:
                    return {"text": "   ", "language": "pt", "seconds": 5}
                if sha == sha_newest:
                    return {"text": "Chego em São Paulo amanhã cedo.", "language": "pt", "seconds": 12}
                return {"text": " Lembra de trazer o café! ", "language": "pt", "seconds": 8}

        res_partial = voice.transcribe_pending(
            con,
            engine=FakeEngine("small"),
            progress=lambda d, tot: progress_events.append((d, tot)),
            should_stop=lambda: len(seen_order) >= 2,
        )
        assert seen_order == [sha_newest, sha_silent]
        assert progress_events == [(1, 5), (2, 5)]
        assert "why" not in res_partial
        assert res_partial["done"] == 1
        assert res_partial["empty"] == 1
        assert res_partial["failed"] == 0
        assert res_partial["pending"] == 3
        assert res_partial["audio_seconds"] == 17

        # Verify committed state on a brand-new connection (survives interruption!)
        check_con = db.read_only(isolated_env / "data" / "contacts.db")
        try:
            saved_rows = dict(
                check_con.execute("SELECT sha256, text FROM voice_transcripts").fetchall()
            )
            assert saved_rows == {
                sha_newest: "Chego em São Paulo amanhã cedo.",
                sha_silent: "",
            }
        finally:
            check_con.close()

        # 2. Resume with the same engine & model: finishes remaining 3 files
        #    (sha_corrupt fails header check, sha_fail raises in engine, sha_old succeeds).
        seen_order.clear()
        res_rest = voice.transcribe_pending(con, engine=FakeEngine("small"))
        assert seen_order == [sha_fail, sha_old]  # sha_corrupt rejected by header before engine call!
        assert res_rest["done"] == 1
        assert res_rest["empty"] == 0
        assert res_rest["failed"] == 2
        assert res_rest["pending"] == 0
        assert res_rest["audio_seconds"] == 8

        # 3. Running AGAIN with the SAME (engine, model) retries NOTHING (not even failed files).
        seen_order.clear()
        res_noop = voice.transcribe_pending(con, engine=FakeEngine("small"))
        assert seen_order == []
        assert (res_noop["pending"], res_noop["done"], res_noop["failed"]) == (0, 0, 0)
        assert voice.pending(con) == []

        # 4. Switching to a NEW model ("medium") retries ONLY the failed files (sha_corrupt & sha_fail),
        #    leaving succeeded and empty-speech rows untouched!
        assert [p["sha256"] for p in voice.pending(con, retry=("fake-whisper", "medium"), newest_first=True)] == [
            sha_corrupt,
            sha_fail,
        ]
        seen_order.clear()
        res_retry = voice.transcribe_pending(con, engine=FakeEngine("medium", fail_sha=None))
        assert seen_order == [sha_fail]  # sha_corrupt still fails header check; sha_fail now succeeds!
        assert res_retry["done"] == 1
        assert res_retry["failed"] == 1
        assert res_retry["pending"] == 0

        # Empty transcript does NOT count as `transcribed` in stats; 4 messages (2x sha_newest + sha_old + sha_fail) do!
        st_wa = voice.stats(con)["whatsapp"]
        assert st_wa["messages"] == 6
        assert st_wa["transcribed"] == 4
    finally:
        con.close()


def test_an_older_base_gets_its_transcripts_folded_and_a_search_never_changes_a_base(isolated_env):
    """A base made before the `folded` column: opening it for work adds and fills the column;
    a search over a read-only connection finds the text anyway and changes nothing. The copy of
    the owner's decisions carries the transcripts."""
    from contacts.web import messages_api

    db_path = isolated_env / "data" / "contacts.db"
    sha_old, sha_new = "1" * 64, "2" * 64
    db.connect().close()
    old = sqlite3.connect(db_path)
    old.executescript(
        """
        DROP INDEX IF EXISTS idx_voice_transcripts_unfolded;
        DROP TABLE voice_transcripts;
        CREATE TABLE voice_transcripts (
            sha256 TEXT PRIMARY KEY, text TEXT, language TEXT, engine TEXT, model TEXT,
            seconds INTEGER, created_ts INTEGER);
        """
    )
    old.execute("INSERT INTO voice_transcripts VALUES (?, 'Viagem à Paraíba no verão.', 'pt', 'fake', 'm1', 19, 1700000100)",
                (sha_old,))
    old.commit()
    old.close()
    have = {"chat_media", "voice_transcripts"}

    # Read-only, before any migration: found, and the base is as it was.
    ro = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        assert set(messages_api._matching_transcript_shas(ro, have, "paraiba")) == {sha_old}
        assert set(messages_api._matching_transcript_shas(ro, have, "PARAÍBA")) == {sha_old}
        assert "folded" not in {r[1] for r in ro.execute("PRAGMA table_info(voice_transcripts)")}
    finally:
        ro.close()

    db.invalidate_init_cache()
    con = db.connect()
    try:
        assert con.execute("SELECT folded FROM voice_transcripts WHERE sha256 = ?", (sha_old,)).fetchone() == (
            "viagem a paraiba no verao.",)
        voice.store_transcript(con, sha_new, text="Reunião de orçamento na sexta.", language="pt", engine="fake", model="m1")
        # A row left without its folded copy (written by an older program) is still found.
        con.execute("UPDATE voice_transcripts SET folded = NULL WHERE sha256 = ?", (sha_new,))
        con.commit()
        assert set(messages_api._matching_transcript_shas(con, have, "orcamento")) == {sha_new}
        assert set(messages_api._matching_transcript_shas(con, have, "paraiba")) == {sha_old}
        assert messages_api._matching_transcript_shas(con, have, "nada disso") == {}
        assert con.execute("SELECT folded FROM voice_transcripts WHERE sha256 = ?", (sha_new,)).fetchone() == (None,)

        saved = backup.export(con)["tables"]["voice_transcripts"]
        assert "text" in saved["columns"] and len(saved["rows"]) == 2
    finally:
        con.close()


def test_cli_voz_status_without_engine_transcribe_refresh_and_ctrl_c(isolated_env, monkeypatch, capsys):
    import builtins
    import sys

    from contacts import cli, i18n, voice_engine

    clip1 = make_wav_bytes(150)
    clip2 = make_wav_bytes(200)
    sha1, sz1 = voice.store(clip1, "wav")
    sha2, sz2 = voice.store(clip2, "wav")

    con = db.connect()
    try:
        db.ddl(con, db.CARD_SCHEMA)
        iid = db.identity_id(con, "phone", "+5511977776666")
        db.add_card(con, "agenda", "a.vcf", [("phone", "+5511977776666", "cell", "+5511977776666")], name="Helena Segredo")
        con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (1, 'whatsapp', 'w1', 'Helena Segredo', 0)")
        con.execute("INSERT INTO chat_members VALUES (1, ?)", (iid,))
        voice.insert_chat_messages_with_media(
            con,
            [
                (1, 1730001000, iid, 0, "voice", None, 1, 0, (sha1, "wav", "audio/wav", sz1, 1800)),
                (1, 1730002000, iid, 0, "voice", None, 1, 0, (sha2, "wav", "audio/wav", sz2, 1800)),
                (1, 1730003000, None, 1, "voice", None, 1, 0, (None, None, None, None, 40)),
            ],
        )
        con.commit()
    finally:
        con.close()
    people.build_people()

    # 1. Without engine installed: `contacts voz` and `contacts voz --transcrever` report what is missing,
    #    never leak names or paths, and exit cleanly without error (in both PT and EN).
    monkeypatch.delitem(sys.modules, "faster_whisper", raising=False)
    real_import = builtins.__import__

    def block_fw(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "faster_whisper" or name.startswith("faster_whisper."):
            raise ModuleNotFoundError("No module named 'faster_whisper'")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", block_fw)
    capsys.readouterr()

    cli.main(["voz"])
    out_pt = capsys.readouterr().out
    assert "Mensagens de voz: 3 (2 com arquivo, 0 transcritas); pendentes: 2 (1,0 h de áudio)." in out_pt
    assert "faster-whisper não está instalado" in out_pt
    assert "Helena" not in out_pt and sha1[:12] not in out_pt

    cli.main(["--lang", "en", "voice", "--transcribe"])
    out_en = capsys.readouterr().out
    assert "Voice messages: 3 (2 with file, 0 transcribed); pending: 2 (1.0 h of audio)." in out_en
    assert "faster-whisper is not installed" in out_en
    assert "Helena" not in out_en
    monkeypatch.setattr(builtins, "__import__", real_import)

    # 2. Simulate Ctrl+C (`KeyboardInterrupt`) on the second file via registered fake engine:
    #    the first file stays committed, Ask index (`memoria.db`) refreshes with it, and no traceback escapes!
    calls = 0

    class InterruptingEngine:
        name = "faster-whisper"
        model = "small"

        def transcribe(self, audio_path):
            nonlocal calls
            calls += 1
            if calls == 1:
                return {"text": "Palavra-chave orquídea combinada para sábado.", "language": "pt", "seconds": 1800}
            raise KeyboardInterrupt

    monkeypatch.setitem(
        voice_engine.ENGINES,
        "faster-whisper",
        voice_engine.EngineSpec(
            status=lambda m: {"engine": "faster-whisper", "model": m or "small", "ok": True, "why": "ok"},
            open=lambda m: InterruptingEngine(),
        ),
    )

    cli.main(["voz", "--transcrever"])
    out_int = capsys.readouterr().out
    assert "Transcrição interrompida: 1 com fala gravadas; 1 pendentes." in out_int
    assert "Helena" not in out_int and "orquídea" not in out_int

    # `memoria.db` already finds the first file's transcript!
    m = memoria.Memoria()
    try:
        assert len(memoria.fts_search(m, ["orquidea"], {})) == 1
    finally:
        m.close()

    # 3. Run `contacts voice --transcribe` again without interruption to finish the remaining file!
    class CleanEngine:
        name = "faster-whisper"
        model = "small"

        def transcribe(self, audio_path):
            return {"text": "Segunda mensagem sobre exposição de gravuras.", "language": "pt", "seconds": 1800}

    monkeypatch.setitem(
        voice_engine.ENGINES,
        "faster-whisper",
        voice_engine.EngineSpec(
            status=lambda m: {"engine": "faster-whisper", "model": m or "small", "ok": True, "why": "ok"},
            open=lambda m: CleanEngine(),
        ),
    )
    with i18n.using("en"):
        cli.main(["voice", "--transcribe"])
    out_done = capsys.readouterr().out
    assert "Transcription finished (faster-whisper, small): 1 with speech, 0 without speech, 0 failed, 0 pending" in out_done
    assert "Helena" not in out_done and "gravuras" not in out_done

    m2 = memoria.Memoria()
    try:
        assert len(memoria.fts_search(m2, ["gravuras"], {})) == 1
    finally:
        m2.close()


def _voice_messages(con, shas):
    """One voice message per stored file, in one chat with an invented person."""
    con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (1, 'whatsapp', 't1', 'Bia', 0)")
    for n, (sha, size) in enumerate(shas, start=1):
        con.execute(
            "INSERT INTO chat_messages(id, thread_id, ts, from_me, kind, text) VALUES (?, 1, ?, 0, 'voice', NULL)",
            (n, 1_700_000_000 + n))
        con.execute(
            "INSERT INTO chat_media(message_id, kind, sha256, ext, mime, bytes, seconds)"
            " VALUES (?, 'voice', ?, 'wav', 'audio/wav', ?, 3)", (n, sha, size))
    con.commit()


def test_a_broken_engine_stops_the_run_and_marks_nothing_as_failed(isolated_env):
    """An engine that cannot read even a file that is certainly good is broken: the run stops
    after a few files and leaves them all in the queue, instead of marking the whole archive
    as failed for good."""
    files = [voice.store(make_wav_bytes(200 + n), "wav") for n in range(voice.FAIL_STREAK + 6)]

    class Broken:
        name, model = "fake", "m1"

        def __init__(self):
            self.calls = 0

        def transcribe(self, path):
            self.calls += 1
            raise RuntimeError("the engine is broken")

    class Working:
        name, model = "fake", "m1"

        def transcribe(self, path):
            return {"text": "bom dia", "language": "pt", "seconds": 3}

    with db.connect() as con:
        voice.ensure_schema(con)
        _voice_messages(con, files)
        broken = Broken()
        seen = []
        out = voice.transcribe_pending(con, engine=broken, progress=lambda done, total: seen.append(done))
        assert out["why"] == "engine_failing"
        assert (out["done"], out["empty"], out["failed"], out["pending"]) == (0, 0, 0, len(files))
        assert broken.calls == voice.FAIL_STREAK + 1                  # the files, then the one that is certainly good
        assert con.execute("SELECT COUNT(*) FROM voice_transcripts").fetchone()[0] == 0
        assert len(voice.pending(con, retry=("fake", "m1"))) == len(files)

        # The same engine and model, working again: everything is transcribed, nothing was lost.
        out = voice.transcribe_pending(con, engine=Working())
        assert (out["done"], out["failed"], out["pending"]) == (len(files), 0, 0) and "why" not in out


def test_damaged_files_in_a_row_do_not_stop_a_working_engine_and_can_be_tried_again(isolated_env):
    """Many unreadable files in a row with an engine that still reads a good file: the files
    are the damaged ones. They are marked, the run goes on, and `retry_failed` tries them again."""
    bad = [voice.store(make_wav_bytes(300 + n), "wav") for n in range(voice.FAIL_STREAK + 2)]
    good = voice.store(make_wav_bytes(900), "wav")
    bad_paths = {str(voice.path(sha, "wav")) for sha, _ in bad}

    class Picky:
        name, model = "fake", "m1"

        def __init__(self, refuse):
            self.refuse = refuse

        def transcribe(self, path):
            if str(path) in self.refuse:
                raise ValueError("cannot read this one")
            return {"text": "tudo certo" if str(path) not in bad_paths else "agora sim", "language": "pt", "seconds": 2}

    with db.connect() as con:
        voice.ensure_schema(con)
        _voice_messages(con, [good] + bad)          # the good one is the oldest: it comes last
        out = voice.transcribe_pending(con, engine=Picky(bad_paths))
        assert "why" not in out
        assert (out["done"], out["failed"], out["pending"]) == (1, len(bad), 0)
        assert voice.transcribe_pending(con, engine=Picky(bad_paths))["failed"] == 0     # not tried again

        out = voice.transcribe_pending(con, engine=Picky(set()), retry_failed=True)
        assert (out["done"], out["failed"], out["pending"]) == (len(bad), 0, 0)
        assert con.execute("SELECT COUNT(*) FROM voice_transcripts WHERE text IS NULL").fetchone()[0] == 0
