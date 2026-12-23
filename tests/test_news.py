"""What's new (#/novidades, news_api.py): arrival tracking by stable identity (`identity_seen`),
first-run seeding (`first_seen = NULL`), new people (first conversation vs imported contact,
including old archives imported today), real-people filtering (no companies, bots, mailing lists,
or bulk senders), merges, re-imports, closeness-ranked moved conversations, long-silence badges,
separate group activity, periods, `last_seen` lifecycle, input validation, and 30k-people /
420k-interactions scale (< 300 ms). All names, addresses, and numbers are synthetic (.example).
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from contacts import closeness, db, identity, interactions, kinds, orgs, paths, people, sources
from contacts.web import actions, news_api, server

BASE_NOW = 1_766_400_000  # 2025-12-22 10:40:00 UTC (synthetic fixed clock)
DAY = 86_400


# ---------------------------------------------------------------- helpers


def _init_mail_base(con) -> int:
    """Create raw email + chat + card schemas and the owner's confirmed seed address."""
    con.executescript(db.RAW_SCHEMA + db.RAW_INDEXES + db.CARD_SCHEMA)
    con.execute("CREATE TABLE label_kinds (label TEXT PRIMARY KEY, kind TEXT, n INTEGER)")
    con.executemany(
        "INSERT INTO label_kinds VALUES (?, ?, 0)",
        [("Sent", "sent"), ("Inbox", "inbox"), ("Spam", "spam"), ("Drafts", "draft")],
    )
    con.execute("INSERT INTO me(email, source, n_sent, confirmed) VALUES ('alex@dono.example', 'seed', 0, 1)")
    cur = con.execute("INSERT INTO addresses(email, domain) VALUES ('alex@dono.example', 'dono.example')")
    return cur.lastrowid


def _addr(con, email: str) -> int:
    row = con.execute("SELECT id FROM addresses WHERE email = ?", (email,)).fetchone()
    if row:
        return row[0]
    return con.execute("INSERT INTO addresses(email, domain) VALUES (?, ?)", (email, email.split("@")[1])).lastrowid


def _add_personal_mail(
    con,
    me_aid: int,
    email: str,
    name: str,
    ts: int,
    *,
    from_me: bool = False,
    bulk: bool = False,
    list_id: str | None = None,
    thrid: str | None = None,
) -> int:
    nxt = (con.execute("SELECT COALESCE(MAX(id), 0) FROM messages").fetchone()[0]) + 1
    aid = _addr(con, email)
    con.execute(
        "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, internal_ts, subject, list_id,"
        " has_unsub, precedence, body, body_new, body_kind, n_att, size)"
        " VALUES (?, ?, ?, ?, ?, ?, 'Assunto', ?, ?, ?, 'Texto inventado.', 'Texto inventado.', 'plain', 0, 300)",
        (
            nxt,
            f"gm{nxt}",
            thrid or f"th-{nxt}",
            f"<{nxt}@demo.example>",
            ts,
            ts,
            list_id,
            1 if bulk else 0,
            "bulk" if bulk else None,
        ),
    )
    if from_me:
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', 'Alex Exemplo')", (nxt, me_aid))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', ?)", (nxt, aid, name))
        con.execute("INSERT INTO message_labels VALUES (?, 'Sent')", (nxt,))
    else:
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)", (nxt, aid, name))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', 'Alex Exemplo')", (nxt, me_aid))
        con.execute("INSERT INTO message_labels VALUES (?, 'Inbox')", (nxt,))
    return nxt


def _add_chat(
    con,
    source: str,
    kind: str,
    value: str,
    name: str,
    timestamps: list[tuple[int, bool]],
    *,
    is_group: bool = False,
    title: str | None = None,
) -> tuple[int, int]:
    iid = db.identity_id(con, kind, value)
    if name and not is_group:
        db.add_card(con, source, source, [(kind, value, "", value)], name=name)
    tid = con.execute(
        "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES (?, ?, ?, ?)",
        (source, f"{source}-{value}-{title or 'dm'}", title if is_group else None, int(is_group)),
    ).lastrowid
    con.execute("INSERT INTO chat_members VALUES (?, ?)", (tid, iid))
    con.executemany(
        "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
        " VALUES (?, ?, ?, ?, 'text', 'Oi, mensagem inventada!', 0, 0)",
        [(tid, ts, None if mine else iid, int(mine)) for ts, mine in timestamps],
    )
    return tid, iid


def _rebuild(monkeypatch, now_ts: int) -> None:
    monkeypatch.setattr(time, "time", lambda: float(now_ts))
    con = db.connect()
    identity._derive(con)
    con.close()
    people.build_people()


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    db_file = tmp_path / "news.db"
    monkeypatch.setattr(db, "DB", db_file)
    monkeypatch.setattr(paths, "DB", db_file)
    monkeypatch.setattr(paths, "SOURCES", tmp_path / "sources")
    monkeypatch.setattr(sources, "SOURCES", tmp_path / "sources")
    return db_file


# ---------------------------------------------------------------- 1. primeira vez


def test_first_run_marks_existing_identities_without_date_so_base_is_not_new(isolated_db, monkeypatch):
    con = db.connect()
    me_aid = _init_mail_base(con)
    # Old email contact (2021), silent address-book card, and silent LinkedIn connection.
    _add_personal_mail(con, me_aid, "antiga@correio.example", "Helena Antiga", BASE_NOW - 900 * DAY, from_me=False)
    _add_personal_mail(con, me_aid, "antiga@correio.example", "Helena Antiga", BASE_NOW - 900 * DAY + 600, from_me=True)
    db.add_card(
        con, "agenda", "agenda.vcf",
        [("phone", "+5511900000101", "cell", "+5511900000101")],
        name="Bento Agenda",
    )
    db.add_card(
        con, "linkedin", "Connections.csv",
        [("linkedin", "carla-rede-101", "", "")],
        name="Carla Rede",
    )
    con.commit()
    con.close()

    _rebuild(monkeypatch, BASE_NOW - 20 * DAY)

    con = db.connect()
    rows = con.execute("SELECT identity_id, first_seen FROM identity_seen").fetchall()
    assert len(rows) >= 4
    assert all(first_seen is None for _, first_seen in rows)

    res = news_api.get_news(con, period="30d", now=BASE_NOW)
    assert res["new_people"]["total"] == 0
    assert res["conversations"]["total"] == 0

    # Simulate an older pre-Frente-17 database where `people` exists but `identity_seen` was empty:
    # opening GET /api/news seeds existing identities with NULL instead of marking the base new.
    con.execute("DELETE FROM identity_seen")
    con.execute("DELETE FROM meta WHERE key = ?", (db.SEEN_INIT_KEY,))
    con.commit()
    res_upgraded = news_api.get_news(con, period="90d", now=BASE_NOW)
    assert res_upgraded["new_people"]["total"] == 0
    seeded = con.execute("SELECT first_seen FROM identity_seen").fetchall()
    assert seeded and all(r[0] is None for r in seeded)
    con.close()


# ---------------------------------------------------------------- 2. pessoa nova & gente de verdade


def test_new_people_two_proofs_old_archive_import_and_only_real_people(isolated_db, monkeypatch):
    con = db.connect()
    me_aid = _init_mail_base(con)
    _add_personal_mail(con, me_aid, "base@correio.example", "Marco Base", BASE_NOW - 500 * DAY, from_me=False)
    _add_personal_mail(con, me_aid, "base@correio.example", "Marco Base", BASE_NOW - 500 * DAY + 300, from_me=True)
    con.commit()
    con.close()
    _rebuild(monkeypatch, BASE_NOW - 40 * DAY)

    # Now a new delivery arrives at BASE_NOW - 3 * DAY:
    arrival_ts = BASE_NOW - 3 * DAY
    con = db.connect()
    # (a) Proof "conversa": brand-new person with first-ever WhatsApp exchange 3 days ago.
    _add_chat(
        con, "whatsapp", "phone", "+5511900000201", "Sofia Nova",
        [(arrival_ts, False), (arrival_ts + 120, True), (arrival_ts + 240, False)],
    )
    # (b) Proof "importacao": brand-new LinkedIn connection with 0 messages.
    db.add_card(
        con, "linkedin", "Connections.csv",
        [("linkedin", "diego-conexao-202", "", ""), ("email", "diego.novo@rede.example", "linkedin", "")],
        name="Diego Conexão",
    )
    # (c) Proof "importacao" from an old 2001 ICQ archive imported today:
    #     conversations from 2001 must NOT enter `conversations`, while the person enters `new_people` as "importacao".
    ts_2001 = 990_000_000  # May 2001
    _add_chat(
        con, "icq", "icq", "78000203", "Paula Discada",
        [(ts_2001, False), (ts_2001 + 90, True)],
    )
    # (d) Non-people that arrived in the same period: company, bot (`outro`), mailing list, bulk sender.
    _add_personal_mail(con, me_aid, "contato@loja-exemplo.example", "Loja Exemplo Ltda", arrival_ts, from_me=False)
    _add_personal_mail(
        con, me_aid, "newsletter@ofertas-exemplo.example", "Ofertas Semana", arrival_ts,
        from_me=False, bulk=True, list_id="<ofertas.exemplo.example>",
    )
    _add_personal_mail(
        con, me_aid, "turma-lista@googlegroups.com", "Lista Turma", arrival_ts,
        from_me=False, list_id="<turma-lista.googlegroups.com>",
    )
    _, bot_iid = _add_chat(
        con, "telegram", "telegram", "9900099", "Assistente Automático",
        [(arrival_ts, False), (arrival_ts + 60, True)],
    )
    con.commit()
    con.close()

    _rebuild(monkeypatch, arrival_ts)

    # Mark the Telegram bot explicitly as `outro` (as the owner does on screen).
    con = db.connect()
    bot_pid = con.execute("SELECT person_id FROM person_identities WHERE identity_id = ?", (bot_iid,)).fetchone()[0]
    kinds.set_said(con, bot_pid, bot_iid, kinds.OUTRO)
    kinds.apply(con, [bot_pid])
    con.commit()

    res = news_api.get_news(con, period="7d", now=BASE_NOW)
    new_by_name = {p["name"]: p for p in res["new_people"]["items"]}
    assert set(new_by_name) == {"Sofia Nova", "Diego Conexão", "Paula Discada"}

    assert new_by_name["Sofia Nova"]["proof"] == "conversa"
    assert new_by_name["Sofia Nova"]["messages"] == 3
    assert new_by_name["Sofia Nova"]["channels"] == ["whatsapp"]

    assert new_by_name["Diego Conexão"]["proof"] == "importacao"
    assert "linkedin" in new_by_name["Diego Conexão"]["sources"]
    assert new_by_name["Diego Conexão"]["messages"] == 0

    assert new_by_name["Paula Discada"]["proof"] == "importacao"
    assert "icq" in new_by_name["Paula Discada"]["sources"]

    # 2001 ICQ messages, company, bot, mailing list, and bulk sender do NOT enter `conversations`.
    conv_names = {p["name"] for p in res["conversations"]["items"]}
    assert conv_names == {"Sofia Nova"}
    con.close()


# ---------------------------------------------------------------- 3. junção


def test_merging_old_people_or_attaching_new_identity_to_old_person_creates_no_new_person(isolated_db, monkeypatch):
    con = db.connect()
    me_aid = _init_mail_base(con)
    # Two separate old identities of the same human (email from 2019 + phone card from Agenda).
    _add_personal_mail(con, me_aid, "renata@antigo.example", "Renata Duarte", BASE_NOW - 800 * DAY, from_me=False)
    _add_personal_mail(con, me_aid, "renata@antigo.example", "Renata Duarte", BASE_NOW - 800 * DAY + 300, from_me=True)
    db.add_card(
        con, "agenda", "agenda.vcf",
        [("phone", "+5511900000301", "cell", "+5511900000301")],
        name="R. Duarte",
    )
    # Another old person who will later receive a brand-new phone identity.
    _add_personal_mail(con, me_aid, "lucas@antigo.example", "Lucas Quimerino", BASE_NOW - 600 * DAY, from_me=False)
    _add_personal_mail(con, me_aid, "lucas@antigo.example", "Lucas Quimerino", BASE_NOW - 600 * DAY + 300, from_me=True)
    con.commit()
    con.close()

    _rebuild(monkeypatch, BASE_NOW - 60 * DAY)

    con = db.connect()
    iid_mail = con.execute("SELECT id FROM identities WHERE value = 'renata@antigo.example'").fetchone()[0]
    iid_phone = con.execute("SELECT id FROM identities WHERE value = '+5511900000301'").fetchone()[0]
    iid_lucas = con.execute("SELECT id FROM identities WHERE value = 'lucas@antigo.example'").fetchone()[0]
    uid_mail_before = con.execute(
        "SELECT p.uid FROM people p JOIN person_identities pi ON pi.person_id = p.id WHERE pi.identity_id = ?",
        (iid_mail,),
    ).fetchone()[0]
    uid_phone_before = con.execute(
        "SELECT p.uid FROM people p JOIN person_identities pi ON pi.person_id = p.id WHERE pi.identity_id = ?",
        (iid_phone,),
    ).fetchone()[0]
    assert uid_mail_before != uid_phone_before

    # Force uid change by recording user action on the phone side before merging the two old people.
    con.execute("CREATE TABLE IF NOT EXISTS contact_log (uid TEXT, ts INTEGER, channel TEXT, campaign_id INTEGER)")
    con.execute("INSERT INTO contact_log VALUES (?, ?, 'phone', NULL)", (uid_phone_before, BASE_NOW - 50 * DAY))
    a, b = sorted((iid_mail, iid_phone))
    con.execute("INSERT INTO link_decisions(a, b, same) VALUES (?, ?, 1)", (a, b))

    # Also add a brand-new WhatsApp number for Lucas today and merge it with old Lucas.
    _, iid_lucas_wa = _add_chat(
        con, "whatsapp", "phone", "+5511900000399", "Lucas Quimerino",
        [(BASE_NOW - 2 * DAY, False), (BASE_NOW - 2 * DAY + 120, True)],
    )
    la, lb = sorted((iid_lucas, iid_lucas_wa))
    con.execute("INSERT INTO link_decisions(a, b, same) VALUES (?, ?, 1)", (la, lb))
    con.commit()
    con.close()

    _rebuild(monkeypatch, BASE_NOW - 2 * DAY)

    con = db.connect()
    # Confirm `identities.id` stayed identical and Renata's merged uid changed to the acted-on uid.
    assert con.execute("SELECT id FROM identities WHERE value = 'renata@antigo.example'").fetchone()[0] == iid_mail
    assert con.execute("SELECT id FROM identities WHERE value = '+5511900000301'").fetchone()[0] == iid_phone
    uid_merged = con.execute(
        "SELECT p.uid FROM people p JOIN person_identities pi ON pi.person_id = p.id WHERE pi.identity_id = ?",
        (iid_mail,),
    ).fetchone()[0]
    assert uid_merged == uid_phone_before

    res = news_api.get_news(con, period="30d", now=BASE_NOW)
    # Neither the merged old Renata nor old Lucas (who gained a new WhatsApp number) is a new person.
    assert res["new_people"]["total"] == 0
    # Lucas's conversation moved (and resumed after > 1 year of silence!).
    assert [p["name"] for p in res["conversations"]["items"]] == ["Lucas Quimerino"]
    assert res["conversations"]["items"][0]["silence_years"] >= 1
    con.close()


# ---------------------------------------------------------------- 4. reimportação


def test_reimporting_sources_preserves_identity_ids_and_only_surfaces_genuinely_new_contacts(isolated_db, monkeypatch):
    contacts_dir = paths.SOURCES / "contacts"
    contacts_dir.mkdir(parents=True)
    vcf_path = contacts_dir / "agenda.vcf"
    vcf_initial = (
        "BEGIN:VCARD\nVERSION:3.0\nFN:Camila Rocha\nTEL;TYPE=CELL:+55 11 90000-0401\nEND:VCARD\n"
        "BEGIN:VCARD\nVERSION:3.0\nFN:Tia Sem Telefone\nEND:VCARD\n"
    )
    vcf_path.write_text(vcf_initial, encoding="utf-8")

    con = db.connect()
    _init_mail_base(con)
    monkeypatch.setattr(time, "time", lambda: float(BASE_NOW - 50 * DAY))
    sources.import_agenda(con)
    con.close()
    _rebuild(monkeypatch, BASE_NOW - 50 * DAY)

    con = db.connect()
    camila_iid_before = con.execute("SELECT id FROM identities WHERE value = '+5511900000401'").fetchone()[0]
    con.close()

    # Re-import the exact same .vcf today: zero new people, same identity_id, NULL first_seen preserved.
    con = db.connect()
    monkeypatch.setattr(time, "time", lambda: float(BASE_NOW - DAY))
    sources.import_agenda(con)
    con.close()
    _rebuild(monkeypatch, BASE_NOW - DAY)

    con = db.connect()
    camila_iid_after = con.execute("SELECT id FROM identities WHERE value = '+5511900000401'").fetchone()[0]
    assert camila_iid_after == camila_iid_before
    assert con.execute("SELECT first_seen FROM identity_seen WHERE identity_id = ?", (camila_iid_after,)).fetchone()[0] is None
    assert news_api.get_news(con, period="30d", now=BASE_NOW)["new_people"]["total"] == 0
    con.close()

    # Re-import .vcf with one new contact added alongside the two existing ones.
    vcf_path.write_text(
        vcf_initial
        + "BEGIN:VCARD\nVERSION:3.0\nFN:Otávio Novo\nTEL;TYPE=CELL:+55 11 90000-0402\nEND:VCARD\n",
        encoding="utf-8",
    )
    con = db.connect()
    monkeypatch.setattr(time, "time", lambda: float(BASE_NOW - 3600))
    sources.import_agenda(con)
    con.close()
    _rebuild(monkeypatch, BASE_NOW - 3600)

    con = db.connect()
    res = news_api.get_news(con, period="7d", now=BASE_NOW)
    assert [p["name"] for p in res["new_people"]["items"]] == ["Otávio Novo"]
    assert res["new_people"]["items"][0]["proof"] == "importacao"
    assert "agenda" in res["new_people"]["items"][0]["sources"]
    con.close()


# ---------------------------------------------------------------- 5. silêncio, ordem e grupos


def test_conversations_closeness_order_multichannel_long_silence_and_groups(isolated_db, monkeypatch):
    con = db.connect()
    me_aid = _init_mail_base(con)

    # Person A: very close friend (lots of recent 2025 history + multi-channel messages in last 5 days, no long silence).
    for k in range(20):
        ts = BASE_NOW - (60 + k * 5) * DAY
        _add_personal_mail(con, me_aid, "proxima@correio.example", "Beatriz Próxima", ts, from_me=(k % 2 == 0))
    _add_personal_mail(con, me_aid, "proxima@correio.example", "Beatriz Próxima", BASE_NOW - 2 * DAY, from_me=False)
    _add_personal_mail(con, me_aid, "proxima@correio.example", "Beatriz Próxima", BASE_NOW - 2 * DAY + 600, from_me=True)
    _add_chat(
        con, "whatsapp", "phone", "+5511900000501", "Beatriz Próxima",
        [(BASE_NOW - DAY, False), (BASE_NOW - DAY + 60, True), (BASE_NOW - DAY + 120, False)],
    )
    db.add_card(
        con, "agenda", "agenda.vcf",
        [("email", "proxima@correio.example", "", ""), ("phone", "+5511900000501", "cell", "")],
        name="Beatriz Próxima",
    )

    # Person B: old friend silent for 3 years (last message ~3.2 years ago), then 4 messages over 2 days this week.
    three_years_ago = BASE_NOW - int(3.2 * 365 * DAY)
    _add_personal_mail(con, me_aid, "silencio@correio.example", "Rodrigo Silêncio", three_years_ago, from_me=False)
    _add_personal_mail(con, me_aid, "silencio@correio.example", "Rodrigo Silêncio", three_years_ago + 600, from_me=True)
    for k in range(4):
        _add_personal_mail(
            con, me_aid, "silencio@correio.example", "Rodrigo Silêncio",
            BASE_NOW - 4 * DAY + k * 21_600, from_me=(k % 2 == 1),
        )

    # Person C: silent for 6 months (< 1 year) -> no silence badge.
    six_months_ago = BASE_NOW - 180 * DAY
    _add_personal_mail(con, me_aid, "curto@correio.example", "Marina Curto", six_months_ago, from_me=False)
    _add_personal_mail(con, me_aid, "curto@correio.example", "Marina Curto", BASE_NOW - 3 * DAY, from_me=False)

    # Group 1 (active in last 7 days) + Group 2 (inactive since last year) + group-only member.
    gid_active, grp_member = _add_chat(
        con, "whatsapp", "phone", "+5511900000590", "",
        [(BASE_NOW - 2 * DAY + k * 60, k % 3 == 0) for k in range(12)],
        is_group=True, title="Vôlei de Domingo",
    )
    db.add_card(con, "whatsapp", "ChatStorage.sqlite", [("phone", "+5511900000590", "cell", "")], name="Igor Só Grupo")
    _add_chat(
        con, "telegram", "telegram", "8800591", "",
        [(BASE_NOW - 400 * DAY, False)],
        is_group=True, title="Grupo Antigo",
    )
    con.commit()
    con.close()

    _rebuild(monkeypatch, BASE_NOW - DAY)

    con = db.connect()
    res = news_api.get_news(con, period="7d", now=BASE_NOW)
    items = res["conversations"]["items"]
    names = [p["name"] for p in items]
    assert names[0] == "Beatriz Próxima"  # closest first
    assert "Igor Só Grupo" not in names   # group traffic never floods 1-on-1 conversations

    by_name = {p["name"]: p for p in items}
    beatriz = by_name["Beatriz Próxima"]
    assert beatriz["messages"] == 5
    assert {c["channel"]: c["messages"] for c in beatriz["channels"]} == {"whatsapp": 3, "email": 2}
    assert beatriz["silence_years"] is None

    rodrigo = by_name["Rodrigo Silêncio"]
    assert rodrigo["messages"] == 4
    assert rodrigo["silence_years"] == 3

    assert by_name["Marina Curto"]["silence_years"] is None

    # Active group returned separately, inactive group excluded.
    assert res["groups"]["total"] == 1
    assert res["groups"]["total_messages"] == 12
    g0 = res["groups"]["items"][0]
    assert g0["thread_id"] == f"chat:{gid_active}"
    assert g0["title"] == "Vôlei de Domingo"
    assert g0["channel"] == "whatsapp"
    assert g0["messages"] == 12
    con.close()


# ---------------------------------------------------------------- 6. períodos, paginação, última visita e validação


def test_periods_last_visit_lifecycle_pagination_and_validation(isolated_db, monkeypatch):
    con = db.connect()
    me_aid = _init_mail_base(con)
    # Seed baseline before tracking new arrivals.
    _add_personal_mail(con, me_aid, "velho@correio.example", "Velho Contato", BASE_NOW - 400 * DAY, from_me=False)
    con.commit()
    con.close()
    _rebuild(monkeypatch, BASE_NOW - 200 * DAY)

    # Add arrivals & conversations chronologically at 60d, 20d, and 5d ago.
    for tag, days_ago in (("Sessenta Dias", 60), ("Vinte Dias", 20), ("Cinco Dias", 5)):
        ts = BASE_NOW - days_ago * DAY
        con = db.connect()
        slug = tag.lower().replace(" ", ".")
        _add_personal_mail(con, me_aid, f"{slug}@correio.example", tag, ts, from_me=False)
        _add_personal_mail(con, me_aid, f"{slug}@correio.example", tag, ts + 120, from_me=True)
        con.commit()
        con.close()
        _rebuild(monkeypatch, ts + 120)

    con = db.connect()
    # First visit (`last_seen` unset): default "visita" uses 30 days, and reading NEVER sets `last_seen`.
    r1 = news_api.get_news(con, now=BASE_NOW)
    assert r1["period"] == "visita" and r1["first_visit"] is True and r1["last_seen"] is None
    assert {p["name"] for p in r1["conversations"]["items"]} == {"Cinco Dias", "Vinte Dias"}
    assert news_api.get_last_seen(con) is None

    # Reloading (`get_news` again) still does NOT empty the screen.
    r1_reload = news_api.get_news(con, now=BASE_NOW + 10)
    assert r1_reload["first_visit"] is True
    assert {p["name"] for p in r1_reload["conversations"]["items"]} == {"Cinco Dias", "Vinte Dias"}

    # Explicit periods: 7d, 30d, 90d.
    assert {p["name"] for p in news_api.get_news(con, period="7d", now=BASE_NOW)["conversations"]["items"]} == {"Cinco Dias"}
    assert {p["name"] for p in news_api.get_news(con, period="30d", now=BASE_NOW)["conversations"]["items"]} == {
        "Cinco Dias", "Vinte Dias"
    }
    assert {p["name"] for p in news_api.get_news(con, period="90d", now=BASE_NOW)["conversations"]["items"]} == {
        "Cinco Dias", "Vinte Dias", "Sessenta Dias"
    }

    # Mark seen at BASE_NOW - 10 * DAY: "visita" now shows only "Cinco Dias".
    seen1 = news_api.mark_seen(con, at=BASE_NOW - 10 * DAY, now=BASE_NOW)
    assert seen1["previous_seen"] is None and seen1["last_seen"] == BASE_NOW - 10 * DAY
    r_after_10d = news_api.get_news(con, period="visita", now=BASE_NOW)
    assert r_after_10d["first_visit"] is False
    assert {p["name"] for p in r_after_10d["conversations"]["items"]} == {"Cinco Dias"}

    # Posting an older `at` is monotonic (does not rewind `last_seen`).
    seen_old = news_api.mark_seen(con, at=BASE_NOW - 25 * DAY, now=BASE_NOW)
    assert seen_old["last_seen"] == BASE_NOW - 10 * DAY

    # Mark all seen at BASE_NOW -> "visita" is empty, while "30d" still has 2 people.
    seen2 = news_api.mark_seen(con, at=BASE_NOW, now=BASE_NOW)
    assert news_api.get_news(con, period="visita", now=BASE_NOW)["conversations"]["total"] == 0
    assert news_api.get_news(con, period="30d", now=BASE_NOW)["conversations"]["total"] == 2

    # Undo (`restore`) brings back the previous state, including `None` (first visit).
    news_api.mark_seen(con, restore=seen2["previous_seen"], now=BASE_NOW)
    assert news_api.get_last_seen(con) == BASE_NOW - 10 * DAY
    news_api.mark_seen(con, restore=None, now=BASE_NOW)
    assert news_api.get_last_seen(con) is None

    # Pagination cap (max 50 at a time): add 58 imported contacts at BASE_NOW - DAY.
    for idx in range(58):
        db.add_card(
            con, "agenda", "lote.vcf",
            [("phone", f"+551191111{idx:04d}", "cell", "")],
            name=f"Contato Lote {idx:02d}",
        )
    con.commit()
    con.close()
    _rebuild(monkeypatch, BASE_NOW - DAY)

    con = db.connect()
    page1 = news_api.get_news(con, period="30d", now=BASE_NOW)
    assert page1["new_people"]["total"] == 60  # 2 from 5d/20d + 58 imported
    assert len(page1["new_people"]["items"]) == 50
    assert page1["new_people"]["has_more"] is True

    page2 = news_api.get_news(con, period="30d", limit=50, people_offset=50, now=BASE_NOW)
    assert len(page2["new_people"]["items"]) == 10
    assert page2["new_people"]["has_more"] is False
    uids_1 = {p["uid"] for p in page1["new_people"]["items"]}
    uids_2 = {p["uid"] for p in page2["new_people"]["items"]}
    assert not (uids_1 & uids_2) and len(uids_1 | uids_2) == 60

    # Input validation over direct Python calls and authenticated HTTP routes.
    for bad_kwargs in (
        {"period": "15d"},
        {"period": "tudo"},
        {"limit": 0},
        {"limit": 51},
        {"limit": -3},
        {"limit": "abc"},
        {"limit": True},
        {"people_offset": -1},
        {"conv_offset": "nada"},
        {"groups_offset": 5_000_000},
    ):
        with pytest.raises(actions.BadRequest):
            news_api.get_news(con, now=BASE_NOW, **bad_kwargs)

    for bad_seen in (
        {"at": 0},
        {"at": -10},
        {"at": "ontem"},
        {"at": True},
        {"at": BASE_NOW + 10_000},
        {"restore": -1},
        {"restore": False},
        {"at": BASE_NOW, "restore": None},
    ):
        with pytest.raises(actions.BadRequest):
            news_api.mark_seen(con, now=BASE_NOW, **bad_seen)
    con.close()

    # HTTP authentication, Origin check, and query/body validation.
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        def http_call(path, body=None, key=srv.key, origin=base):
            headers = {"Accept": "application/json"}
            if key:
                headers["X-Contatos-Key"] = key
            payload = None
            if body is not None:
                payload = json.dumps(body).encode()
                headers["Content-Type"] = "application/json"
                if origin:
                    headers["Origin"] = origin
            req = urllib.request.Request(base + path, data=payload, headers=headers, method="POST" if body is not None else "GET")
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    return resp.status, json.loads(resp.read())
            except urllib.error.HTTPError as err:
                return err.code, json.loads(err.read() or b"{}")

        assert http_call("/api/news", key=None)[0] == 401
        assert http_call("/api/news/seen", body={}, key=None)[0] == 401
        assert http_call("/api/news/seen", body={}, origin="http://evil.example")[0] == 403

        st, ok_data = http_call("/api/news?periodo=7d&limit=20")
        assert st == 200 and ok_data["period"] == "7d" and len(ok_data["new_people"]["items"]) == 20

        for bad_url in (
            "/api/news?periodo=14d",
            "/api/news?limit=0",
            "/api/news?limit=51",
            "/api/news?limit=abc",
            "/api/news?people_offset=-1",
            "/api/news?period=7d&periodo=30d",
            "/api/news?desconhecido=1",
        ):
            assert http_call(bad_url)[0] == 400, bad_url

        for bad_body in ({"at": "bad"}, {"at": -1}, {"extra": 1}, {"at": 100, "restore": 50}):
            assert http_call("/api/news/seen", body=bad_body)[0] == 400, bad_body

        now_real = int(time.time())
        st_seen, seen_resp = http_call("/api/news/seen", body={"at": now_real})
        assert st_seen == 200 and seen_resp["ok"] is True and seen_resp["last_seen"] == now_real
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------- 7. escala (30k pessoas, 420k interações < 300 ms)


def test_scale_30k_people_420k_interactions_under_300ms(tmp_path, monkeypatch):
    scale_db = tmp_path / "scale.db"
    monkeypatch.setattr(db, "DB", scale_db)
    monkeypatch.setattr(paths, "DB", scale_db)

    con = db.connect()
    db.ddl(con, db.PEOPLE_SCHEMA + closeness.SCHEMA)
    for stmt in interactions.SCHEMA:
        con.execute(stmt)

    now_ts = BASE_NOW
    # Populate 30,000 synthetic people + identities + identity_seen + closeness + 420,000 interactions in set-based SQL.
    con.execute("BEGIN")
    con.execute(
        """
        WITH RECURSIVE seq(n) AS (
            SELECT 1 UNION ALL SELECT n + 1 FROM seq WHERE n < 30000
        )
        INSERT INTO identities(id, kind, value)
        SELECT n, CASE WHEN n % 3 = 0 THEN 'phone' ELSE 'email' END,
               CASE WHEN n % 3 = 0 THEN '+55119' || printf('%08d', n)
                    ELSE 'pessoa' || n || '@escala.example' END
        FROM seq
        """
    )
    # 29,940 pre-existing identities (NULL), 60 newly imported in the last 15 days.
    con.execute(
        """
        INSERT INTO identity_seen(identity_id, first_seen)
        SELECT id, CASE WHEN id > 29940 THEN ? - (id % 14) * 86400 ELSE NULL END
        FROM identities
        """,
        (now_ts,),
    )
    db.set_meta(con, db.SEEN_INIT_KEY, now_ts - 60 * DAY)

    # 30,000 people (1,500 organisations excluded by PERSON_ONLY, 28,500 real people).
    con.execute(
        """
        WITH RECURSIVE seq(n) AS (
            SELECT 1 UNION ALL SELECT n + 1 FROM seq WHERE n < 30000
        )
        INSERT INTO people(id, uid, name, is_me, n_emails, n_phones, n_cards, in_agenda,
                           n_in_personal, n_out, first_ts, last_ts, kind)
        SELECT n, printf('p%09d', n), 'Pessoa Sintética ' || n, 0,
               CASE WHEN n % 3 = 0 THEN 0 ELSE 1 END,
               CASE WHEN n % 3 = 0 THEN 1 ELSE 0 END,
               1, 1,
               7, 7,
               CASE WHEN n > 29970 THEN ? - 5 * 86400 ELSE ? - (200 + (n % 3000)) * 86400 END,
               CASE WHEN n <= 180 OR n > 29970 THEN ? - (n % 12) * 86400 ELSE ? - (45 + (n % 2500)) * 86400 END,
               CASE WHEN n % 20 = 0 THEN 'organizacao' ELSE 'pessoa' END
        FROM seq
        """,
        (now_ts, now_ts, now_ts, now_ts),
    )
    con.execute("INSERT INTO person_identities(person_id, identity_id) SELECT id, id FROM people")
    con.execute(
        """
        INSERT INTO closeness(person_id, today, peak, peak_from, peak_to, first_day, last_day, days)
        SELECT id, ROUND(100.0 / (1 + (id % 500)), 1), ROUND(100.0 / (1 + (id % 200)), 1),
               '2022-01', '2023-12', '2020-01-01', '2025-12-01', 14
        FROM people WHERE kind = 'pessoa' AND id <= 15000
        """
    )

    # 420,000 interactions (14 per person across 30,000 people):
    # - people 1..180: historical messages (including >= 3yr silence for 1..60) + recent messages in last 12 days;
    # - people 181..29940: historical messages older than 45 days;
    # - people 29941..29970: newly imported silent contacts (0 recent messages -> swap their 14 slots onto person 1..30);
    # - people 29971..30000: brand-new people whose 14 messages are all within the last 5 days.
    con.execute(
        """
        WITH RECURSIVE k(m) AS (
            SELECT 0 UNION ALL SELECT m + 1 FROM k WHERE m < 13
        )
        INSERT INTO interactions(person_id, ts, day, channel, direction, chars, thread_ref, kind)
        SELECT
            CASE WHEN p.id BETWEEN 29941 AND 29970 THEN p.id - 29940 ELSE p.id END AS pid,
            CASE
                WHEN p.id > 29970 THEN ? - 5 * 86400 + k.m * 3600
                WHEN p.id <= 60 AND k.m < 10 THEN ? - 1400 * 86400 + k.m * 86400
                WHEN p.id <= 180 AND k.m >= 10 THEN ? - (p.id % 12) * 86400 - (13 - k.m) * 3600
                ELSE ? - (60 + ((p.id * 7 + k.m * 31) % 3000)) * 86400
            END AS ts,
            '2025-12-15',
            CASE WHEN (p.id + k.m) % 3 = 0 THEN 'whatsapp' ELSE 'email' END,
            CASE WHEN k.m % 2 = 0 THEN 'in' ELSE 'out' END,
            120,
            'th:' || p.id,
            'text'
        FROM people p CROSS JOIN k
        """,
        (now_ts, now_ts, now_ts, now_ts),
    )
    con.execute("CREATE INDEX idx_interactions_person ON interactions(person_id, ts)")
    con.execute(interactions.CHANNELS_SQL)
    con.execute("CREATE INDEX idx_ic_last ON interaction_channels(last_ts, person_id)")

    # 80 group chats (5 active in the last 10 days, 75 historical) with 16,000 group messages.
    con.execute(
        """
        WITH RECURSIVE g(id) AS (SELECT 1 UNION ALL SELECT id + 1 FROM g WHERE id < 80)
        INSERT INTO chat_threads(id, source, ext_id, title, is_group)
        SELECT id, 'whatsapp', 'grp-' || id, 'Grupo Escala ' || id, 1 FROM g
        """
    )
    con.execute(
        """
        WITH RECURSIVE m(k) AS (SELECT 1 UNION ALL SELECT k + 1 FROM m WHERE k < 200)
        INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)
        SELECT t.id,
               CASE WHEN t.id <= 5 AND m.k > 180 THEN ? - (t.id * 86400) + m.k * 60
                    ELSE ? - (120 + t.id * 10) * 86400 + m.k * 60 END,
               (t.id * 13 + m.k) % 1000 + 1,
               m.k % 5 = 0,
               'text', 'msg', 0, 0
        FROM chat_threads t CROSS JOIN m
        """,
        (now_ts, now_ts),
    )
    db.set_meta(con, "interactions_fingerprint", interactions.fingerprint(con))
    db.analyze(con)
    con.commit()

    n_people = con.execute("SELECT COUNT(*) FROM people").fetchone()[0]
    n_inter = con.execute("SELECT COUNT(*) FROM interactions").fetchone()[0]
    assert n_people == 30_000 and n_inter == 420_000

    # Warm SQLite page cache once, then measure 30d and 90d queries (< 300 ms target).
    news_api.get_news(con, period="7d", now=now_ts)

    t0 = time.perf_counter()
    res_30 = news_api.get_news(con, period="30d", now=now_ts)
    elapsed_30 = time.perf_counter() - t0

    t1 = time.perf_counter()
    res_90 = news_api.get_news(con, period="90d", now=now_ts)
    elapsed_90 = time.perf_counter() - t1

    assert elapsed_30 < 0.300, f"30d query took {elapsed_30 * 1000:.1f} ms (target < 300 ms)"
    assert elapsed_90 < 0.300, f"90d query took {elapsed_90 * 1000:.1f} ms (target < 300 ms)"
    assert res_30["new_people"]["total"] == 57  # 60 new rows minus the 3 with id % 20 == 0 ('organizacao')
    assert len(res_30["new_people"]["items"]) == 50 and res_30["new_people"]["has_more"] is True
    assert res_30["conversations"]["total"] > 150
    assert len(res_30["conversations"]["items"]) == 50
    assert any(it["silence_years"] and it["silence_years"] >= 3 for it in res_30["conversations"]["items"])
    assert res_30["groups"]["total"] == 5
    con.close()
