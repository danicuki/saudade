"""Tests for local contact photos (`photos.py`), preference ordering/toggle (`settings.py`),
authenticated serving (`GET /api/people/<uid>/photo`), path containment, and batch `has_photo`."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from contacts import db, photos, settings, sources
from contacts.web import actions, context, data, server

# Minimal valid image headers (< 2 MB) for JPEG, PNG, and WEBP.
JPEG_A = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00photo-a\xff\xd9"
JPEG_B = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00photo-b\xff\xd9"
PNG_A = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR-synthetic-png-a"
PNG_B = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR-synthetic-png-b"
WEBP_A = b"RIFF\x18\x00\x00\x00WEBPVP8 \x0c\x00\x00\x00synthetic-webp"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated database, `sources/` and `data/fotos/` in `tmp_path`."""
    src_dir = tmp_path / "sources"
    data_dir = tmp_path / "data"
    db_path = data_dir / "contacts.db"
    src_dir.mkdir()
    data_dir.mkdir()
    monkeypatch.setattr(db, "DATA", data_dir)
    monkeypatch.setattr(db, "SOURCES", src_dir)
    monkeypatch.setattr(db, "DB", db_path)
    monkeypatch.setattr(sources, "SOURCES", src_dir)
    return src_dir, data_dir, db_path


def _b64_lines(raw: bytes, width: int = 40, prefix: str = " ") -> str:
    enc = base64.b64encode(raw).decode("ascii")
    chunks = [enc[i : i + width] for i in range(0, len(enc), width)]
    return chunks[0] + "".join(f"\r\n{prefix}{c}" for c in chunks[1:])


# ---------------------------------------------------------------- build: vCard, folders, WhatsApp


def test_vcard_21_30_40_and_uri_ignored(env):
    src_dir, data_dir, _ = env
    (src_dir / "contacts").mkdir()

    # vCard 2.1 with unindented multiline BASE64 terminated by blank line.
    b64_raw = base64.b64encode(JPEG_A).decode("ascii")
    unindented = "\r\n".join([b64_raw[:20], b64_raw[20:]])
    vc21 = (
        "BEGIN:VCARD\r\nVERSION:2.1\r\nN:Silva;Carla;;;\r\nFN:Carla Silva\r\n"
        "TEL;CELL:+55 11 98888-1111\r\nEMAIL:carla@exemplo.example\r\n"
        f"PHOTO;ENCODING=BASE64;JPEG:\r\n{unindented}\r\n\r\nEND:VCARD\r\n"
    )
    # vCard 3.0 with RFC space folding and ENCODING=b;TYPE=PNG, plus Apple item1.PHOTO prefix.
    vc30 = (
        "BEGIN:VCARD\r\nVERSION:3.0\r\nN:Prado;Bruno;;;\r\nFN:Bruno Prado\r\n"
        "EMAIL;TYPE=INTERNET:bruno@exemplo.example\r\n"
        f"item1.PHOTO;ENCODING=b;TYPE=PNG:{_b64_lines(PNG_A)}\r\nEND:VCARD\r\n"
    )
    # vCard 4.0 with inline data: URI (same bytes as Carla's JPEG_A -> stored once on disk!).
    vc40 = (
        "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Diana Costa\r\nEMAIL:diana@exemplo.example\r\n"
        f"PHOTO:data:image/jpeg;base64,{_b64_lines(JPEG_A)}\r\nEND:VCARD\r\n"
    )
    # vCard with remote HTTP URI: must be ignored (zero network).
    vc_http = (
        "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Remoto\r\nEMAIL:remoto@exemplo.example\r\n"
        "PHOTO;VALUE=URI:https://cdn.exemplo.example/foto.jpg\r\nEND:VCARD\r\n"
    )
    # newline="": the cards already end their lines as the files do (CRLF)
    (src_dir / "contacts" / "agenda.vcf").write_text(vc21 + vc30 + vc40 + vc_http, newline="")

    con = db.connect()
    counts = photos.build(con, quiet=True)
    # Carla has 2 identities (phone + email), Bruno has 1, Diana has 1; Remoto is ignored.
    assert counts["agenda"] == 4 and counts["total"] == 4
    # Carla and Diana share JPEG_A -> only 2 physical files on disk (JPEG_A and PNG_A).
    assert counts["files"] == 2
    sha_jpeg = hashlib.sha256(JPEG_A).hexdigest()
    expected = data_dir / "fotos" / sha_jpeg[:2] / f"{sha_jpeg}.jpg"
    assert expected.is_file() and expected.read_bytes() == JPEG_A

    by_ident = {
        (kind, val): (src, sha)
        for kind, val, src, sha in con.execute(
            "SELECT i.kind, i.value, p.source, p.sha256 FROM photos p JOIN identities i ON i.id = p.identity_id"
        )
    }
    assert by_ident[("phone", "+5511988881111")] == ("agenda", sha_jpeg)
    assert by_ident[("email", "carla@exemplo.example")] == ("agenda", sha_jpeg)
    assert by_ident[("email", "diana@exemplo.example")] == ("agenda", sha_jpeg)
    assert by_ident[("email", "bruno@exemplo.example")] == ("agenda", hashlib.sha256(PNG_A).hexdigest())
    assert ("email", "remoto@exemplo.example") not in by_ident
    con.close()


def test_identity_folders_formats_validation_and_size_limit(env):
    src_dir, _, _ = env
    con = db.connect()
    li_id = db.identity_id(con, "linkedin", "ana-souza-123")
    tw_id = db.identity_id(con, "twitter", "99887766")
    em_id = db.identity_id(con, "email", "marcos+lista@exemplo.example")
    ph_id = db.identity_id(con, "phone", "+5521977776666")
    con.commit()

    for sub in ("linkedin", "twitter", "email", "phone"):
        (src_dir / "fotos" / sub).mkdir(parents=True)

    (src_dir / "fotos" / "linkedin" / "ana-souza-123.jpg").write_bytes(JPEG_A)
    (src_dir / "fotos" / "twitter" / "99887766.webp").write_bytes(WEBP_A)
    # Email and phone filenames escaped via re.sub(r"[^\w.-]", "_", value).
    em_safe = photos.safe_identity_filename("marcos+lista@exemplo.example")
    ph_safe = photos.safe_identity_filename("+5521977776666")
    assert em_safe == "marcos_lista_exemplo.example" and ph_safe == "_5521977776666"
    (src_dir / "fotos" / "email" / f"{em_safe}.png").write_bytes(PNG_A)
    (src_dir / "fotos" / "phone" / f"{ph_safe}.jpeg").write_bytes(JPEG_B)

    # Invalid files that must be rejected: not an image, and > 2 MB.
    (src_dir / "fotos" / "linkedin" / "nao-imagem.jpg").write_bytes(b"<html>not an image</html>")
    (src_dir / "fotos" / "twitter" / "gigante.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * (photos.MAX_BYTES + 1))

    counts = photos.build(con, quiet=True)
    assert counts["linkedin"] == 1
    assert counts["twitter"] == 1
    assert counts["pasta"] == 2
    assert counts["total"] == 4

    rows = dict(con.execute("SELECT identity_id, source FROM photos").fetchall())
    assert rows == {li_id: "linkedin", tw_id: "twitter", em_id: "pasta", ph_id: "pasta"}
    con.close()


def test_whatsapp_zpath_filename_lid_contactsv2_exclusions_and_newest(env):
    src_dir, _, _ = env
    wa = src_dir / "whatsapp"
    prof = wa / "Profile"
    prof.mkdir(parents=True)

    # ContactsV2.sqlite maps 777000111@lid -> 5511991112222@s.whatsapp.net.
    cv2 = sqlite3.connect(wa / "ContactsV2.sqlite")
    cv2.executescript("""
        CREATE TABLE ZWAADDRESSBOOKCONTACT (ZWHATSAPPID TEXT, ZLID TEXT, ZFULLNAME TEXT, ZBUSINESSNAME TEXT);
        INSERT INTO ZWAADDRESSBOOKCONTACT VALUES ('5511991112222@s.whatsapp.net', '777000111@lid', 'Paula', NULL);
    """)
    cv2.close()

    # ChatStorage.sqlite with ZWAPROFILEPICTUREITEM and ZWACHATSESSION.
    cs = sqlite3.connect(wa / "ChatStorage.sqlite")
    cs.executescript("""
        CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID TEXT);
        INSERT INTO ZWACHATSESSION VALUES (1, '120363099999999999@g.us');

        CREATE TABLE ZWAPROFILEPICTUREITEM (ZJID TEXT, ZPATH TEXT, ZPICTUREID TEXT, ZREQUESTDATE REAL);
        -- (1a) ZPATH starting with Media/Profile/... without extension, older vs newer for the same person (lid -> phone)
        INSERT INTO ZWAPROFILEPICTUREITEM VALUES ('5511991112222@s.whatsapp.net', 'Media/Profile/paula-old', '1', 700000100);
        INSERT INTO ZWAPROFILEPICTUREITEM VALUES ('777000111@lid', 'Media/Profile/paula-new', '2', 700000500);
        -- (1b) ZPATH without slash or extension -> Profile/<name>.jpg, for an unmapped @lid
        INSERT INTO ZWAPROFILEPICTUREITEM VALUES ('888000222@lid', 'opaquehash', '3', 700000300);
        -- Excluded JIDs: group, newsletter, bot
        INSERT INTO ZWAPROFILEPICTUREITEM VALUES ('120363011111111111@g.us', 'Media/Profile/grp-pic', '4', 700000400);
        INSERT INTO ZWAPROFILEPICTUREITEM VALUES ('120363022222222222@newsletter', 'news-pic', '5', 700000400);
        INSERT INTO ZWAPROFILEPICTUREITEM VALUES ('13135550002@bot', 'bot-pic', '6', 700000400);
    """)
    cs.close()

    (prof / "paula-old.thumb").write_bytes(JPEG_A)
    (prof / "paula-new.thumb").write_bytes(JPEG_B)
    (prof / "opaquehash.jpg").write_bytes(PNG_A)
    (prof / "grp-pic.jpg").write_bytes(WEBP_A)
    (prof / "news-pic.jpg").write_bytes(WEBP_A)
    (prof / "bot-pic.jpg").write_bytes(WEBP_A)
    # Group in ZWACHATSESSION with no ZWAPROFILEPICTUREITEM row: must still be excluded by filename fallback!
    (prof / "120363099999999999-1700000900.jpg").write_bytes(WEBP_A)

    # (2) Filename fallback `<digits>-<stamp>.<ext>` without ZWAPROFILEPICTUREITEM row:
    # Phone with two timestamps -> newer (-1700000200) must win.
    (prof / "5521988887777-1700000100.thumb").write_bytes(JPEG_A)
    (prof / "5521988887777-1700000200.jpg").write_bytes(PNG_B)
    # Known lid in identities without ContactsV2 mapping:
    con = db.connect()
    known_lid_iid = db.identity_id(con, "whatsapp", "lid:999111222333444")
    con.commit()
    (prof / "999111222333444-1700000300.thumb").write_bytes(WEBP_A)

    counts = photos.build(con, quiet=True)
    assert counts["whatsapp"] == 4 and counts["total"] == 4

    got = {
        (kind, val): sha
        for kind, val, sha in con.execute(
            "SELECT i.kind, i.value, p.sha256 FROM photos p JOIN identities i ON i.id = p.identity_id"
        )
    }
    # Paula's newer @lid photo mapped via ContactsV2 to her normalized phone +5511991112222:
    assert got[("phone", "+5511991112222")] == hashlib.sha256(JPEG_B).hexdigest()
    # Unmapped @lid via bare ZPATH:
    assert got[("whatsapp", "lid:888000222")] == hashlib.sha256(PNG_A).hexdigest()
    # Filename fallback phone (newer PNG_B won over older JPEG_A):
    assert got[("phone", "+5521988887777")] == hashlib.sha256(PNG_B).hexdigest()
    # Filename fallback lid:
    assert got[("whatsapp", "lid:999111222333444")] == hashlib.sha256(WEBP_A).hexdigest()
    assert con.execute("SELECT identity_id FROM photos WHERE sha256 = ?",
                       (hashlib.sha256(WEBP_A).hexdigest(),)).fetchone()[0] == known_lid_iid
    con.close()


def test_idempotent_second_build_and_orphan_cleanup(env):
    src_dir, data_dir, _ = env
    li_dir = src_dir / "fotos" / "linkedin"
    li_dir.mkdir(parents=True)
    pic_file = li_dir / "slug-um.jpg"
    pic_file.write_bytes(JPEG_A)

    con = db.connect()
    photos.build(con, quiet=True)
    sha_a = hashlib.sha256(JPEG_A).hexdigest()
    stored_a = data_dir / "fotos" / sha_a[:2] / f"{sha_a}.jpg"
    assert stored_a.is_file()

    # Record file mtime/inode and SQLite schema_version + data_version before second identical run.
    older = stored_a.stat().st_mtime_ns - 50_000_000_000
    os.utime(stored_a, ns=(older, older))
    st_before = stored_a.stat()
    sv_before = con.execute("PRAGMA schema_version").fetchone()[0]
    observer = db.connect()
    dv_before = observer.execute("PRAGMA data_version").fetchone()[0]

    counts2 = photos.build(con, quiet=True)
    assert counts2["total"] == 1 and counts2["pruned"] == 0
    st_after = stored_a.stat()
    assert (st_after.st_ino, st_after.st_mtime_ns) == (st_before.st_ino, st_before.st_mtime_ns)
    assert con.execute("PRAGMA schema_version").fetchone()[0] == sv_before
    assert observer.execute("PRAGMA data_version").fetchone()[0] == dv_before
    observer.close()

    # Replace image with PNG_A and plant an unrelated orphan file -> JPEG_A and orphan are pruned.
    orphan = data_dir / "fotos" / "ff" / "deadbeef.png"
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(PNG_B)
    pic_file.unlink()
    (li_dir / "slug-um.png").write_bytes(PNG_A)

    counts3 = photos.build(con, quiet=True)
    assert counts3["pruned"] == 2
    assert not stored_a.exists() and not orphan.exists() and not orphan.parent.exists()
    sha_png = hashlib.sha256(PNG_A).hexdigest()
    assert (data_dir / "fotos" / sha_png[:2] / f"{sha_png}.png").is_file()
    con.close()


# ---------------------------------------------------------------- preference choice, serving, security, batch has_photo


@pytest.fixture
def web_env(env):
    """Database with 3 people, multiple photo sources, and a running local HTTP server."""
    src_dir, data_dir, _ = env
    con = db.connect()
    db.ddl(con, db.PEOPLE_SCHEMA + db.CARD_SCHEMA)

    # Person 1 (p-multi): has older address-book photo, two whatsapp photos (different timestamps), and a linkedin photo.
    i_mail1 = db.identity_id(con, "email", "p1@exemplo.example")
    i_ph1a = db.identity_id(con, "phone", "+5511911111111")
    i_ph1b = db.identity_id(con, "phone", "+5511922222222")
    i_li1 = db.identity_id(con, "linkedin", "p1-slug")
    con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (1, 'pmulti001', 'Ana Multi', 0, 'pessoa')")
    con.executemany("INSERT INTO person_identities VALUES (1, ?)", [(i_mail1,), (i_ph1a,), (i_ph1b,), (i_li1,)])

    # Person 2 (p-none): no photo anywhere.
    i_mail2 = db.identity_id(con, "email", "p2@exemplo.example")
    con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (2, 'pnone0002', 'Beto Sem Foto', 0, 'pessoa')")
    con.execute("INSERT INTO person_identities VALUES (2, ?)", (i_mail2,))

    # Person 3 (p-inline): only a legacy inline `data:image/png;base64,...` in `person_enrichment`.
    i_mail3 = db.identity_id(con, "email", "p3@exemplo.example")
    con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (3, 'pinline03', 'Clara Inline', 0, 'pessoa')")
    con.execute("INSERT INTO person_identities VALUES (3, ?)", (i_mail3,))
    con.execute("CREATE TABLE person_enrichment (uid TEXT, provider TEXT, field TEXT, value TEXT, url TEXT)")
    inline_uri = "data:image/png;base64," + base64.b64encode(PNG_B).decode("ascii")
    con.execute("INSERT INTO person_enrichment VALUES ('pinline03', 'local', 'photo', ?, NULL)", (inline_uri,))

    rel_ja, sha_ja, len_ja, _ = photos.store_bytes(JPEG_A)
    rel_jb, sha_jb, len_jb, _ = photos.store_bytes(JPEG_B)
    rel_pa, sha_pa, len_pa, _ = photos.store_bytes(PNG_A)
    rel_wa, sha_wa, len_wa, _ = photos.store_bytes(WEBP_A)

    db.reset(con, photos.PHOTOS_TABLES, photos.PHOTOS_SCHEMA)
    con.executemany(
        "INSERT INTO photos(identity_id, source, file, sha256, bytes, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (i_mail1, "agenda", rel_ja, sha_ja, len_ja, 1_700_000_100),
            (i_ph1a, "whatsapp", rel_jb, sha_jb, len_jb, 1_700_000_200),
            (i_ph1b, "whatsapp", rel_pa, sha_pa, len_pa, 1_700_000_900),  # newer whatsapp identity
            (i_li1, "linkedin", rel_wa, sha_wa, len_wa, 1_700_000_050),
        ],
    )
    con.commit()
    con.close()

    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield base, srv.key, data_dir
    finally:
        srv.shutdown()
        srv.server_close()


def _http_get(url: str, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers), err.read()


def test_preference_order_recency_toggle_and_inline_unification(web_env):
    con = db.connect()
    # Default order: ["agenda", "whatsapp", "linkedin", "twitter", "pasta"] -> agenda (JPEG_A) wins.
    assert photos.pick_for_person(con, 1)["sha256"] == hashlib.sha256(JPEG_A).hexdigest()

    # Reorder so whatsapp comes first -> newer whatsapp photo (PNG_A, ts 900) beats older (JPEG_B, ts 200).
    settings.save({"photo_sources": ["whatsapp", "linkedin", "agenda"]})
    assert settings.get("photo_sources") == ["whatsapp", "linkedin", "agenda"]
    assert photos.pick_for_person(con, 1)["sha256"] == hashlib.sha256(PNG_A).hexdigest()

    # Keep only linkedin -> WEBP_A wins.
    settings.save({"photo_sources": ["linkedin"]})
    assert photos.pick_for_person(con, 1)["sha256"] == hashlib.sha256(WEBP_A).hexdigest()
    assert context.person_work(con, 1)["photo"]["src"] == "/api/people/pmulti001/photo"

    # Legacy inline data:image/ continues working via person_work and has_photo.
    assert context.person_work(con, 3)["photo"] == {
        "src": "data:image/png;base64," + base64.b64encode(PNG_B).decode("ascii"),
        "local": True,
    }
    assert photos.people_with_photo(con, [1, 2, 3]) == {1, 3}

    # Global off switch disables both `photos` and inline `data:image/`.
    settings.save({"show_photos": False})
    assert photos.pick_for_person(con, 1) is None
    assert photos.people_with_photo(con, [1, 2, 3]) == set()
    assert context.person_work(con, 1)["photo"] is None
    assert context.person_work(con, 3)["photo"] is None
    con.close()


def test_photo_route_auth_headers_etag_404_readonly_and_path_traversal(web_env, tmp_path):
    base, key, data_dir = web_env
    port = base.rsplit(":", 1)[1]
    auth = {"Cookie": f"contatos_{port}={key}"}

    # 1. Without cookie or key header -> 401 refused.
    st, _, _ = _http_get(f"{base}/api/people/pmulti001/photo")
    assert st == 401
    st_bad, _, _ = _http_get(f"{base}/api/people/pmulti001/photo", {"Cookie": f"contatos_{port}=errada"})
    assert st_bad == 401

    # 2. Authenticated -> 200 with exact bytes, Content-Type, private Cache-Control, and ETag (sha256).
    observer = db.connect()
    dv_before = observer.execute("PRAGMA data_version").fetchone()[0]
    sha_ja = hashlib.sha256(JPEG_A).hexdigest()
    st, hdrs, body = _http_get(f"{base}/api/people/pmulti001/photo", auth)
    assert st == 200 and body == JPEG_A
    assert hdrs["Content-Type"] == "image/jpeg"
    assert hdrs["Cache-Control"] == "private, max-age=86400"
    assert hdrs["ETag"] == f'"{sha_ja}"'
    # If-None-Match returns 304 without rewriting or resending bytes.
    st304, _, body304 = _http_get(f"{base}/api/people/pmulti001/photo", {**auth, "If-None-Match": f'"{sha_ja}"'})
    assert st304 == 304 and body304 == b""

    # 3. Person without photo and unknown uid -> 404.
    assert _http_get(f"{base}/api/people/pnone0002/photo", auth)[0] == 404
    assert _http_get(f"{base}/api/people/pnaoexiste/photo", auth)[0] == 404

    # 4. Inline data:image/ person -> 200 image/png.
    st_in, hdrs_in, body_in = _http_get(f"{base}/api/people/pinline03/photo", auth)
    assert st_in == 200 and hdrs_in["Content-Type"] == "image/png" and body_in == PNG_B

    # GET never wrote anything to the database.
    assert observer.execute("PRAGMA data_version").fetchone()[0] == dv_before
    observer.close()

    # 5. Path outside data/fotos/ (relative '..', absolute path, and symlink escaping data/fotos/) -> refused (404).
    outside = tmp_path / "fora.jpg"
    outside.write_bytes(JPEG_B)
    escape_link = data_dir / "fotos" / "escape.jpg"
    escape_link.parent.mkdir(parents=True, exist_ok=True)
    escape_link.symlink_to(outside)

    con = db.connect()
    for bad_path in ("../../fora.jpg", str(outside), "escape.jpg"):
        con.execute("UPDATE photos SET file = ? WHERE identity_id IN"
                    " (SELECT identity_id FROM person_identities WHERE person_id = 1)", (bad_path,))
        con.commit()
        settings.save({"photo_sources": ["agenda"]})
        st_out, _, body_out = _http_get(f"{base}/api/people/pmulti001/photo", auth)
        assert st_out == 404 and JPEG_B not in body_out, bad_path
    con.close()


def test_has_photo_marked_in_single_batch_query_per_page(web_env):
    con = db.connect()
    # Add 12 more people so a page has 15 people total, and count SQL statements touching `photos`.
    for n in range(4, 16):
        iid = db.identity_id(con, "email", f"p{n}@exemplo.example")
        con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (?, ?, ?, 0, 'pessoa')",
                    (n, f"pextra{n:04d}", f"Pessoa {n}"))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (n, iid))
        if n % 2 == 0:
            rel, sha, size, _ = photos.store_bytes(PNG_A)
            con.execute("INSERT INTO photos VALUES (?, 'agenda', ?, ?, ?, 1700000000)", (iid, rel, sha, size))
    con.commit()

    assert data.people_list(con, limit=50)[0] == 0
    photo_queries: list[str] = []
    con.set_trace_callback(lambda sql: photo_queries.append(sql) if "photos" in sql.lower() else None)
    try:
        total, rows = data.people_list(con, limit=50, scope="all")
    finally:
        con.set_trace_callback(None)

    assert total == 15 and len(rows) == 15
    # Exactly ONE query against `photos` for the entire page of 15 people (no per-person query).
    assert len(photo_queries) == 1
    by_uid = {r["uid"]: r["has_photo"] for r in rows}
    assert by_uid["pmulti001"] is True
    assert by_uid["pnone0002"] is False
    assert by_uid["pinline03"] is True
    assert by_uid["pextra0004"] is True and by_uid["pextra0005"] is False

    # Dossier also exposes has_photo.
    d1 = actions.dossier(con, "pmulti001")
    d2 = actions.dossier(con, "pnone0002")
    assert d1["has_photo"] is True and d1["web"]["has_photo"] is True
    assert d2["has_photo"] is False and d2["web"]["has_photo"] is False
    con.close()


def test_whatsapp_picture_ids_that_are_not_paths_are_skipped(tmp_path):
    """Real ChatStorage rows hold opaque picture ids (hundreds of characters, no slash) in ZPATH:
    looking them up must not fail the whole build."""
    from contacts import photos

    folder = tmp_path / "whatsapp"
    (folder / "Profile").mkdir(parents=True)
    hit = (folder / "Profile" / "x.jpg")
    hit.write_bytes(b"\xff\xd8\xff" + b"x" * 10)
    _, by_rel, by_rel_stem, by_name, by_stem = photos._index_wa_files(folder)
    long_id = "CAASFgoI" + "A" * 400 + "=="
    assert photos._resolve_wa_zpath(folder, long_id, by_rel, by_rel_stem, by_name, by_stem) is None
    assert photos._resolve_wa_zpath(folder, "Profile/x", by_rel, by_rel_stem, by_name, by_stem) == hit.resolve()
    empty = tmp_path / "empty"
    empty.mkdir()
    assert photos._resolve_wa_zpath(empty, "Media/Profile/1-2", {}, {}, {}, {}) is None
