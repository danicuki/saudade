"""Tests for the Messages screen API (src/contacts/web/messages_api.py and HTTP routes).

Covers every filter (source, person across 1-to-1/groups/email, text search with LIKE wildcards
and email body_new-only rule, period, direction, groups), facets, list ordering by latest
matching message, cursor pagination (before, after, around, month, search focus), personal-mail
filtering, fallback email subject threading, and invalid inputs. All data is invented.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone

import pytest

from contacts import db, identity
from contacts.web import actions, messages_api, server


def utc_ts(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=timezone.utc).timestamp())


@pytest.fixture
def msg_con(tmp_path):
    """Synthetic SQLite archive exercising ICQ, WhatsApp (1-to-1 + group), Signal, and Email."""
    path = tmp_path / "messages_test.db"
    con = sqlite3.connect(path)
    for schema in (
        db.RAW_SCHEMA,
        db.RAW_INDEXES,
        db.CURATED_SCHEMA,
        db.CARD_SCHEMA,
        db.CHAT_SCHEMA,
        db.SOCIAL_SCHEMA,
        db.REGISTRY_SCHEMA,
        db.PEOPLE_SCHEMA,
        identity._DERIVED_SCHEMA,
    ):
        con.executescript(schema)

    # Owner: Alex
    con.execute("INSERT INTO me(email, source, n_sent, confirmed) VALUES ('alex@owner.example', 'seed', 20, 1)")
    con.execute("INSERT INTO addresses(id, email, domain) VALUES (1, 'alex@owner.example', 'owner.example')")
    con.execute("INSERT INTO identities(id, kind, value) VALUES (1, 'email', 'alex@owner.example')")
    con.execute(
        "INSERT INTO people(id, uid, name, is_me, kind) VALUES (1, 'u_owner', 'Alex Prado', 1, 'pessoa')"
    )
    con.execute("INSERT INTO person_identities(person_id, identity_id) VALUES (1, 1)")

    # Person A: Clara (email + phone + ICQ)
    con.execute("INSERT INTO addresses(id, email, domain) VALUES (2, 'clara@mail.example', 'mail.example')")
    con.executemany(
        "INSERT INTO identities(id, kind, value) VALUES (?, ?, ?)",
        [
            (2, "email", "clara@mail.example"),
            (3, "phone", "+5511911110001"),
            (4, "icq", "78123456"),
        ],
    )
    con.execute(
        "INSERT INTO people(id, uid, name, is_me, in_agenda, kind) VALUES (2, 'u_clara', 'Clara Exemplo', 0, 1, 'pessoa')"
    )
    con.executemany("INSERT INTO person_identities VALUES (2, ?)", [(2,), (3,), (4,)])

    # Person B: Mateo (email + phone + Signal)
    con.execute("INSERT INTO addresses(id, email, domain) VALUES (3, 'mateo@mail.example', 'mail.example')")
    con.executemany(
        "INSERT INTO identities(id, kind, value) VALUES (?, ?, ?)",
        [
            (5, "email", "mateo@mail.example"),
            (6, "phone", "+5511911110002"),
            (7, "signal", "sig-mateo-uuid"),
        ],
    )
    con.execute(
        "INSERT INTO people(id, uid, name, is_me, in_agenda, kind) VALUES (3, 'u_mateo', 'Mateo Exemplo', 0, 1, 'pessoa')"
    )
    con.executemany("INSERT INTO person_identities VALUES (3, ?)", [(5,), (6,), (7,)])

    # Extra recipients for mass-mail boundary test
    for idx in range(4, 11):
        con.execute(
            "INSERT INTO addresses(id, email, domain) VALUES (?, ?, 'mail.example')",
            (idx, f"extra{idx}@mail.example"),
        )
    con.execute("INSERT INTO addresses(id, email, domain) VALUES (20, 'news@lista.example', 'lista.example')")

    # 1. Old ICQ thread with Clara (140 messages across 2001-03, 2002-06, 2003-11 + non-text 'contact')
    con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (10, 'icq', '78123456', NULL, 0)")
    con.execute("INSERT INTO chat_members(thread_id, identity_id) VALUES (10, 4)")
    icq_msgs = []
    for k in range(140):
        if k < 45:
            ts = utc_ts(2001, 3, 10, 23) + k * 60
        elif k < 95:
            ts = utc_ts(2002, 6, 15, 23) + (k - 45) * 60
        else:
            ts = utc_ts(2003, 11, 20, 23) + (k - 95) * 60
        from_me = k % 2
        kind = "contact" if k == 10 else "text"
        text = None if kind == "contact" else (
            f"Salvei no disquete a parte {k} (100% pronto)" if k in (12, 80, 130) else f"Linha ICQ {k} de madrugada"
        )
        icq_msgs.append((100 + k, 10, ts, None if from_me else 4, from_me, kind, text, 0, 0))
    con.executemany(
        "INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        icq_msgs,
    )

    # 2. WhatsApp 1-to-1 with Clara: owner sent last in 2024, Clara sent in 2026
    con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (20, 'whatsapp', 'wa-clara', NULL, 0)")
    con.execute("INSERT INTO chat_members(thread_id, identity_id) VALUES (20, 3)")
    con.executemany(
        "INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0)",
        [
            (301, 20, utc_ts(2024, 2, 10, 14), None, 1, "text", "Oi Clara, vamos a São Paulo?"),
            (302, 20, utc_ts(2026, 5, 1, 9), 3, 0, "media", None),
            (303, 20, utc_ts(2026, 5, 1, 9, 2), 3, 0, "text", "Cheguei hoje cedo!"),
        ],
    )

    # 3. Signal 1-to-1 with Mateo: owner sent in 2025 (newer sent than Clara's 2024 sent!)
    con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (30, 'signal', 'sig-mateo', NULL, 0)")
    con.execute("INSERT INTO chat_members(thread_id, identity_id) VALUES (30, 7)")
    con.executemany(
        "INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0)",
        [
            (401, 30, utc_ts(2025, 8, 12, 18), None, 1, "text", "Te mandei os dados pelo Signal"),
            (402, 30, utc_ts(2025, 8, 12, 18, 5), 7, 0, "call", None),
        ],
    )

    # 4. WhatsApp group shared with Clara & Mateo
    con.execute(
        "INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (40, 'whatsapp', 'grp-lab', 'Turma do Lab', 1)"
    )
    con.executemany("INSERT INTO chat_members(thread_id, identity_id) VALUES (40, ?)", [(3,), (6,)])
    con.executemany(
        "INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
        " VALUES (?, ?, ?, ?, ?, 'text', ?, 0, 0)",
        [
            (501, 40, utc_ts(2025, 11, 3, 10), 3, 0, "Pessoal, reunião no laboratório amanhã"),
            (502, 40, utc_ts(2025, 11, 3, 10, 4), 6, 0, "Confirmado, levo o café"),
            (503, 40, utc_ts(2025, 11, 3, 10, 9), None, 1, "Ótimo, nos vemos lá"),
        ],
    )

    # 5. Personal Gmail thread with Clara (gm_thrid = 'gm_clara_1'), including quoted text in raw `body` only
    con.executemany(
        "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, subject, body, body_new)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                10,
                "g10",
                "gm_clara_1",
                "<m10@mail.example>",
                utc_ts(2023, 4, 1, 10),
                "Artigo sobre redes",
                "Segue o rascunho inicial do artigo.",
                "Segue o rascunho inicial do artigo.",
            ),
            (
                11,
                "g11",
                "gm_clara_1",
                "<m11@mail.example>",
                utc_ts(2023, 4, 2, 11),
                "Re: Artigo sobre redes",
                "Achei excelente!\n\nOn Apr 1 Clara wrote:\n> palavra_apenas_no_body_cru_citado",
                "Achei excelente!",
            ),
        ],
    )
    con.executemany(
        "INSERT INTO message_flags VALUES (?, ?, ?, 0, 0, 0, 0, 0, ?)",
        [
            (10, 0, 0, 0),
            (11, 1, 1, 1),
        ],
    )
    con.executemany(
        "INSERT INTO message_addresses(message_id, address_id, role, name) VALUES (?, ?, ?, ?)",
        [
            (10, 2, "from", "Clara Exemplo"),
            (10, 1, "to", "Alex Prado"),
            (11, 1, "from", "Alex Prado"),
            (11, 2, "to", "Clara Exemplo"),
        ],
    )

    # 6. Fallback email thread without gm_thrid (grouped by normalized subject) with Mateo, body_new NULL
    con.executemany(
        "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, subject, body, body_new)"
        " VALUES (?, ?, NULL, ?, ?, ?, ?, ?)",
        [
            (20, "g20", "<m20@mail.example>", utc_ts(2019, 9, 5, 15), "Viagem para Lisboa", "Vamos em outubro?", "Vamos em outubro?"),
            (
                21,
                "g21",
                "<m21@mail.example>",
                utc_ts(2019, 9, 6, 9),
                "Re: Fwd: viagem   para lisboa",
                "Sim, já comprei passagem!\n\n> Vamos em outubro?",
                None,
            ),
        ],
    )
    con.executemany("INSERT INTO message_flags VALUES (?, ?, ?, 0, 0, 0, 0, 0, ?)", [(20, 1, 1, 1), (21, 0, 0, 0)])
    con.executemany(
        "INSERT INTO message_addresses(message_id, address_id, role, name) VALUES (?, ?, ?, ?)",
        [
            (20, 1, "from", "Alex Prado"),
            (20, 3, "to", "Mateo Exemplo"),
            (21, 3, "from", "Mateo Exemplo"),
            (21, 1, "to", "Alex Prado"),
        ],
    )

    # 7. Excluded emails: bulk newsletter, spam, draft, and owner mass email to 6 recipients
    con.executemany(
        "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, subject, body, body_new)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (30, "g30", "th_bulk", "<m30@mail.example>", utc_ts(2026, 6, 1), "Boletim", "Ofertas disquete", "Ofertas disquete"),
            (31, "g31", "th_spam", "<m31@mail.example>", utc_ts(2026, 6, 2), "Prêmio", "Ganhou disquete", "Ganhou disquete"),
            (32, "g32", "th_draft", "<m32@mail.example>", utc_ts(2026, 6, 3), "Rascunho", "Texto disquete", "Texto disquete"),
            (33, "g33", "th_mass6", "<m33@mail.example>", utc_ts(2026, 6, 4), "Convite geral", "Festa disquete", "Festa disquete"),
        ],
    )
    con.executemany(
        "INSERT INTO message_flags(message_id, from_me, is_sent, is_draft, is_spam, is_trash, is_chat, is_bulk, n_rcpt)"
        " VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?)",
        [
            (30, 0, 0, 0, 0, 1, 0),  # bulk
            (31, 0, 0, 0, 1, 0, 0),  # spam
            (32, 1, 0, 1, 0, 0, 1),  # draft
            (33, 1, 1, 0, 0, 0, 6),  # owner -> 6 recipients (> 5)
        ],
    )
    con.executemany(
        "INSERT INTO message_addresses VALUES (?, ?, ?, NULL)",
        [(30, 20, "from"), (30, 1, "to"), (31, 20, "from"), (31, 1, "to"), (32, 1, "from"), (32, 2, "to"), (33, 1, "from")]
        + [(33, aid, "to") for aid in (2, 3, 4, 5, 6, 7)],
    )

    con.commit()
    try:
        yield con, path
    finally:
        con.close()


def test_list_order_facets_and_personal_email_filter(msg_con):
    con, _ = msg_con
    res = messages_api.list_threads(con)
    # 4 chat threads + 2 personal email threads (bulk, spam, draft, and >5-recipient mail excluded)
    assert res["total"] == 6
    assert res["facets"] == {
        "email": 4,
        "whatsapp": 6,  # 3 in 1-to-1 + 3 in group
        "signal": 2,
        "telegram": 0,
        "facebook": 0,
        "linkedin": 0,
        "twitter": 0,
        "instagram": 0,
        "icq": 140,
    }
    assert res["total_messages"] == 152

    # Ordered newest first by the latest matching message:
    # wa-clara (2026-05), grp-lab (2025-11), sig-mateo (2025-08), email clara (2023-04), email mateo (2019-09), icq (2003-11)
    ids = [thr["id"] for thr in res["threads"]]
    assert ids[0] == "chat:20"
    assert ids[1] == "chat:40"
    assert ids[2] == "chat:30"
    assert ids[3] == "email:gm_clara_1"
    assert ids[4].startswith("email:s:")
    assert ids[5] == "chat:10"

    # Filtering by source narrows `threads` and `total_messages`, while `facets` keeps counts for all sources!
    only_icq = messages_api.list_threads(con, fonte="icq")
    assert only_icq["total"] == 1
    assert only_icq["total_messages"] == 140
    assert only_icq["facets"] == res["facets"]
    assert only_icq["threads"][0]["person"]["uid"] == "u_clara"
    assert only_icq["threads"][0]["first_day"] == "2001-03-10"
    assert only_icq["threads"][0]["last_day"] == "2003-11-20"

    multi = messages_api.list_threads(con, fonte="icq,signal")
    assert [thr["source"] for thr in multi["threads"]] == ["signal", "icq"]


def test_direction_reorders_by_latest_matching_message(msg_con):
    con, _ = msg_con
    # Unfiltered: chat:20 (Clara received 2026-05, owner sent 2024-02) is ahead of chat:30 (owner sent 2025-08)
    # With dir='enviadas': chat:40 (2025-11) -> chat:30 (2025-08) -> chat:20 (2024-02)!
    sent = messages_api.list_threads(con, dir="enviadas")
    ids = [thr["id"] for thr in sent["threads"]]
    assert ids[:3] == ["chat:40", "chat:30", "chat:20"]
    assert sent["facets"]["whatsapp"] == 2
    assert sent["facets"]["signal"] == 1
    assert sent["facets"]["email"] == 2
    assert sent["facets"]["icq"] == 70

    rcvd = messages_api.list_threads(con, dir="recebidas")
    assert rcvd["facets"]["whatsapp"] == 4
    assert rcvd["facets"]["signal"] == 1
    assert rcvd["facets"]["email"] == 2
    assert rcvd["facets"]["icq"] == 70


def test_person_filter_covers_direct_chats_groups_and_email(msg_con):
    con, _ = msg_con
    clara = messages_api.list_threads(con, pessoa="u_clara")
    assert clara["person"]["uid"] == "u_clara"
    assert clara["person"]["name"] == "Clara Exemplo"
    # Clara is in: wa 1-to-1 (chat:20), wa group (chat:40), email (email:gm_clara_1), icq (chat:10)
    assert {thr["id"] for thr in clara["threads"]} == {"chat:20", "chat:40", "email:gm_clara_1", "chat:10"}
    assert clara["facets"]["signal"] == 0
    assert clara["facets"]["icq"] == 140
    assert clara["facets"]["whatsapp"] == 6
    assert clara["facets"]["email"] == 2

    mateo = messages_api.list_threads(con, pessoa="u_mateo")
    assert len(mateo["threads"]) == 3  # signal 1-to-1, shared wa group, fallback-subject email
    assert {thr["source"] for thr in mateo["threads"]} == {"signal", "whatsapp", "email"}


def test_groups_and_period_filters_and_thread_list_pagination(msg_con):
    con, _ = msg_con
    no_grp = messages_api.list_threads(con, grupos="excluir")
    assert all(not thr["is_group"] for thr in no_grp["threads"])
    assert no_grp["total"] == 5
    assert no_grp["facets"]["whatsapp"] == 3
    assert no_grp["facets"]["email"] == 4

    only_grp = messages_api.list_threads(con, grupos="so")
    assert [thr["id"] for thr in only_grp["threads"]] == ["chat:40"]
    assert only_grp["facets"]["email"] == 0
    assert only_grp["facets"]["whatsapp"] == 3

    # Period filter: year ('2001'..'2003') and year-month ('2002-06')
    old = messages_api.list_threads(con, de="2001", ate="2003")
    assert [thr["id"] for thr in old["threads"]] == ["chat:10"]
    assert old["threads"][0]["count"] == 140

    june_02 = messages_api.list_threads(con, de="2002-06", ate="2002-06")
    assert [thr["id"] for thr in june_02["threads"]] == ["chat:10"]
    assert june_02["threads"][0]["count"] == 50

    # Pagination of thread list
    p1 = messages_api.list_threads(con, page=1, size=2)
    p2 = messages_api.list_threads(con, page=2, size=2)
    assert p1["total"] == 6 and len(p1["threads"]) == 2 and len(p2["threads"]) == 2
    assert p1["threads"][0]["id"] != p2["threads"][0]["id"]


def test_text_search_escapes_wildcards_and_skips_raw_quoted_email_body(msg_con):
    con, _ = msg_con
    # 'disquete' appears in 3 ICQ messages; excluded bulk/spam/draft/mass6 emails also have it and must NOT count
    hits = messages_api.list_threads(con, q="disquete")
    assert hits["total"] == 1
    assert hits["threads"][0]["id"] == "chat:10"
    assert hits["threads"][0]["count"] == 3
    assert "disquete" in hits["threads"][0]["snippet"].lower()

    # Literal '%' wildcard must not match arbitrary percentages/strings
    pct_hits = messages_api.list_threads(con, q="100%")
    assert pct_hits["total"] == 1 and pct_hits["threads"][0]["count"] == 3
    none_pct = messages_api.list_threads(con, q="999%")
    assert none_pct["total"] == 0

    # Accented case-insensitive search ('são paulo' matches 'São Paulo')
    acc = messages_api.list_threads(con, q="são paulo")
    assert [thr["id"] for thr in acc["threads"]] == ["chat:20"]

    # Quoted text present ONLY in raw `messages.body` (not `subject` or `body_new`) must never match
    raw_only = messages_api.list_threads(con, q="palavra_apenas_no_body_cru_citado")
    assert raw_only["total"] == 0
    assert raw_only["facets"]["email"] == 0


def test_fts5_parity_diacritics_snippets_and_plain_text_metacharacters(msg_con):
    from contacts import text_index

    con, _ = msg_con
    # Snapshot results before building FTS5 to verify everything previously found is still found
    pre_queries = ["disquete", "100%", "999%", "são paulo", "isquet", "parte 12 (100%", "viagem", "oi"]
    before = {q: messages_api.list_threads(con, q=q) for q in pre_queries}

    info = text_index.sync(con)
    assert info["supported"] is True
    assert text_index.chat_ready(con) and text_index.email_ready(con)

    for q in pre_queries:
        after = messages_api.list_threads(con, q=q)
        assert [t["id"] for t in after["threads"]] == [t["id"] for t in before[q]["threads"]], q
        assert after["facets"] == before[q]["facets"], q
    assert messages_api.list_threads(con, q="palavra_apenas_no_body_cru_citado")["total"] == 0

    # Diacritic- and case-insensitive search in both directions ("sao paulo" <-> "São Paulo", "joao" <-> "João")
    con.execute(
        "INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
        " VALUES (304, 20, ?, 3, 0, 'text', ?, 0, 0)",
        (
            utc_ts(2026, 5, 2, 10),
            "Texto longo de abertura " + ("bla " * 30) + "encontrei o João na estação central ontem à tarde.",
        ),
    )
    con.execute(
        "INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
        " VALUES (403, 30, ?, 7, 0, 'text', 'Avisei o joao sobre a reuniao.', 0, 0)",
        (utc_ts(2026, 5, 3, 11),),
    )
    con.commit()
    text_index.sync(con)

    for variant in ("joao", "João", "JOÃO", "JOAO"):
        found = messages_api.list_threads(con, q=variant)
        assert [t["id"] for t in found["threads"]] == ["chat:30", "chat:20"], variant
        # Snippet on chat:20 centers around "João" even when queried as unaccented "joao"
        wa_snip = found["threads"][1]["snippet"]
        assert "João" in wa_snip and wa_snip.startswith("…"), (variant, wa_snip)

    for sp_q in ("sao paulo", "São Paulo", "SAO PAULO"):
        sp = messages_api.list_threads(con, q=sp_q)
        assert [t["id"] for t in sp["threads"]] == ["chat:20"]

    for lab_q in ("reuniao no laboratorio", "REUNIÃO NO LABORATÓRIO"):
        lab = messages_api.list_threads(con, q=lab_q)
        assert [t["id"] for t in lab["threads"]] == ["chat:40"]

    # Opening a chat or email thread with unaccented `q` finds and focuses accented matches
    th_wa = messages_api.get_thread(con, "chat:20", q="estacao")
    assert [m["id"] for m in th_wa["matches"]] == [304]
    assert th_wa["focus_id"] == 304

    con.execute("UPDATE messages SET subject = 'Café com João', body_new = 'Reunião em São José' WHERE id = 10")
    con.commit()
    text_index.sync(con)
    em_list = messages_api.list_threads(con, q="sao jose", fonte="email")
    assert [t["id"] for t in em_list["threads"]] == ["email:gm_clara_1"]
    assert "São José" in em_list["threads"][0]["snippet"]
    em_open = messages_api.get_thread(con, "email:gm_clara_1", q="joao")
    assert [m["id"] for m in em_open["matches"]] == [10]
    assert em_open["focus_id"] == 10

    # User queries with quotes, *, -, AND, OR, NOT, NEAR, :, parentheses, backslashes never error or become syntax
    con.execute(
        "INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
        " VALUES (404, 30, ?, None, 1, 'text', ?, 0, 0)".replace("None", "NULL"),
        (utc_ts(2026, 5, 4, 12), 'Nota "urgente": foo:bar - item* AND NOT (teste) C:\\dados\\joao'),
    )
    con.commit()
    text_index.sync(con)

    for tricky in (
        '"urgente"',
        '"""',
        "*",
        "***",
        "-",
        "- item*",
        "AND",
        "AND NOT (teste)",
        "NEAR(a b, 5)",
        "text:disquete",
        "subject:artigo",
        "foo:bar",
        "C:\\dados\\joao",
        "(a OR b) - c:d*",
    ):
        res = messages_api.list_threads(con, q=tricky)
        assert isinstance(res["total"], int)
    assert messages_api.list_threads(con, q='"urgente"')["total"] == 1
    assert messages_api.list_threads(con, q="foo:bar - item*")["total"] == 1
    assert messages_api.list_threads(con, q="text:disquete")["total"] == 0  # literal, not FTS column filter!
    assert messages_api.list_threads(con, q="C:\\dados\\joao")["total"] == 1

    # Queries < 3 folded letters fall back cleanly to LIKE without error
    short = messages_api.list_threads(con, q="oi")
    assert short["total"] >= 1


def test_open_thread_cursors_months_search_matches_and_email_details(msg_con):
    con, _ = msg_con
    # 1. Default open on 140-message ICQ thread with limit=50 loads latest 50 in chronological order
    latest = messages_api.get_thread(con, "chat:10", limit=50)
    assert latest["total"] == 140
    assert latest["months"] == ["2001-03", "2002-06", "2003-11"]
    assert len(latest["messages"]) == 50
    assert latest["has_before"] is True and latest["has_after"] is False
    stamps = [(m["ts"], m["id"]) for m in latest["messages"]]
    assert stamps == sorted(stamps)

    # Walk backward with `before=prev_cursor` until the beginning: exact partition of 140 messages
    mid_chunk = messages_api.get_thread(con, "chat:10", limit=50, before=latest["prev_cursor"])
    assert len(mid_chunk["messages"]) == 50
    assert mid_chunk["has_before"] is True and mid_chunk["has_after"] is True
    first_chunk = messages_api.get_thread(con, "chat:10", limit=50, before=mid_chunk["prev_cursor"])
    assert len(first_chunk["messages"]) == 40
    assert first_chunk["has_before"] is False and first_chunk["has_after"] is True
    all_ids = [m["id"] for m in first_chunk["messages"] + mid_chunk["messages"] + latest["messages"]]
    assert all_ids == list(range(100, 240))
    # Non-text 'contact' message at k=10 (id=110) keeps its kind code
    msg_110 = next(m for m in first_chunk["messages"] if m["id"] == 110)
    assert msg_110["kind"] == "contact" and msg_110["text"] == ""

    # Walk forward from first_chunk with `after=next_cursor`
    fwd = messages_api.get_thread(con, "chat:10", limit=50, after=first_chunk["next_cursor"])
    assert [m["id"] for m in fwd["messages"]] == [m["id"] for m in mid_chunk["messages"]]

    # Jump to month '2002-06'
    jumped = messages_api.get_thread(con, "chat:10", limit=30, month="2002-06")
    assert jumped["messages"][0]["id"] == 145  # k=45 is the first message in June 2002
    assert jumped["has_before"] is True and jumped["has_after"] is True

    # Open with `q='disquete'`: centers around first match (k=12 -> id=112) and lists all 3 matches
    searched = messages_api.get_thread(con, "chat:10", limit=20, q="disquete")
    assert [m["id"] for m in searched["matches"]] == [112, 180, 230]
    assert searched["focus_id"] == 112
    assert any(m["id"] == 112 for m in searched["messages"])

    # Group thread includes sender name and uid on received messages
    grp = messages_api.get_thread(con, "chat:40")
    assert grp["is_group"] is True and grp["title"] == "Turma do Lab" and grp["n_members"] == 2
    assert grp["messages"][0]["sender"] == {"uid": "u_clara", "name": "Clara Exemplo"}
    assert grp["messages"][1]["sender"] == {"uid": "u_mateo", "name": "Mateo Exemplo"}
    assert grp["messages"][2]["from_me"] is True and grp["messages"][2]["sender"] is None

    # Email thread (gm_thrid and fallback normalized subject)
    em = messages_api.get_thread(con, "email:gm_clara_1")
    assert em["source"] == "email" and em["total"] == 2
    assert em["messages"][0]["from"]["name"] == "Clara Exemplo"
    assert em["messages"][0]["to"][0]["is_me"] is True
    assert em["messages"][1]["text"] == "Achei excelente!"  # quoted line excluded
    assert em["messages"][1]["gmail"].startswith("https://mail.google.com/mail/")

    mateo_em_id = next(t["id"] for t in messages_api.list_threads(con, pessoa="u_mateo", fonte="email")["threads"])
    em_sub = messages_api.get_thread(con, mateo_em_id)
    assert em_sub["total"] == 2
    # Message 21 had body_new=NULL, so own_text(body) strips "> Vamos em outubro?"
    assert em_sub["messages"][1]["text"] == "Sim, já comprei passagem!"


def test_voice_filter_lists_and_walks_only_voice_messages(msg_con, monkeypatch):
    """The voice filter: conversations that hold voice messages, counted by them; "audio" keeps
    only those whose file is here; an open conversation walks its voice messages as hits."""
    from contacts import voice

    con, path = msg_con
    before = messages_api.list_threads(con)
    assert before["voice"] == {"messages": False, "audio": False}

    sha = "ab" * 32
    voice.insert_chat_messages_with_media(con, [
        (20, utc_ts(2026, 5, 2, 9), 3, 0, "voice", None, 1, 0, (sha, "ogg", "audio/ogg", 2048, 42)),   # Clara, with audio
        (20, utc_ts(2026, 5, 3, 9), None, 1, "voice", None, 1, 0, (None, None, None, None, 18)),       # the owner, no file
        (40, utc_ts(2025, 11, 4, 8), 6, 0, "voice", None, 1, 0, (None, None, None, None, 7)),          # in the group
    ])
    con.commit()
    v_clara, v_mine = (r[0] for r in con.execute(
        "SELECT id FROM chat_messages WHERE thread_id = 20 AND kind = 'voice' ORDER BY ts"))

    everything = messages_api.list_threads(con)
    assert everything["total"] == before["total"] and everything["voice"] == {"messages": True, "audio": True}
    assert messages_api.list_threads(con, voz="talvez")["total"] == before["total"]   # an unknown value is no filter

    only_voice = messages_api.list_threads(con, voz="1")
    assert [(thr["id"], thr["count"]) for thr in only_voice["threads"]] == [("chat:20", 2), ("chat:40", 1)]
    assert only_voice["total_messages"] == 3
    assert only_voice["facets"]["whatsapp"] == 3 and only_voice["facets"]["email"] == 0 and only_voice["facets"]["icq"] == 0
    newest = only_voice["threads"][0]
    assert (newest["snippet_kind"], newest["snippet_seconds"], newest["snippet_from_me"], newest["snippet"]) == (
        "voice", 18, True, "")
    assert (newest["first_day"], newest["last_day"]) == ("2026-05-02", "2026-05-03")

    with_audio = messages_api.list_threads(con, voz="audio")
    assert [(thr["id"], thr["count"], thr["snippet_seconds"], thr["snippet_from_me"]) for thr in with_audio["threads"]] == [
        ("chat:20", 1, 42, False)]

    # The other filters still apply, over the voice messages only.
    assert [(thr["id"], thr["count"]) for thr in messages_api.list_threads(con, voz="1", dir="enviadas")["threads"]] == [
        ("chat:20", 1)]
    assert [thr["id"] for thr in messages_api.list_threads(con, voz="1", grupos="so")["threads"]] == ["chat:40"]
    assert [thr["id"] for thr in messages_api.list_threads(con, voz="1", grupos="excluir")["threads"]] == ["chat:20"]
    assert [thr["id"] for thr in messages_api.list_threads(con, voz="1", de="2026")["threads"]] == ["chat:20"]
    assert [thr["id"] for thr in messages_api.list_threads(con, voz="1", fonte="signal")["threads"]] == []
    assert [thr["id"] for thr in messages_api.list_threads(con, voz="1", pessoa="u_clara")["threads"]] == [
        "chat:20", "chat:40"]
    assert [thr["id"] for thr in messages_api.list_threads(con, voz="1", pessoa="u_mateo")["threads"]] == ["chat:40"]

    # A search text with the voice filter looks in the transcripts only.
    assert messages_api.list_threads(con, voz="1", q="Clara")["total"] == 0
    con.execute("INSERT INTO voice_transcripts(sha256, text, language, engine, model, seconds, created_ts)"
                " VALUES (?, 'Passo na padaria nova antes do almoço.', 'pt', 'manual', 'test', 42, 1)", (sha,))
    con.commit()
    said = messages_api.list_threads(con, voz="1", q="padaria")
    assert [(thr["id"], thr["count"]) for thr in said["threads"]] == [("chat:20", 1)]
    assert "padaria" in said["threads"][0]["snippet"]

    # An open conversation walks its voice messages, oldest first, and opens at the first.
    opened = messages_api.get_thread(con, "chat:20", voz="1")
    assert [m["id"] for m in opened["matches"]] == [v_clara, v_mine] and opened["total_matches"] == 2
    assert opened["focus_id"] == v_clara
    assert [m["id"] for m in messages_api.get_thread(con, "chat:20", voz="audio")["matches"]] == [v_clara]
    assert messages_api.get_thread(con, "chat:20", voz="1", q="padaria")["total_matches"] == 1
    assert messages_api.get_thread(con, "chat:30", voz="1")["matches"] == []      # none there: the latest messages
    assert messages_api.get_thread(con, "chat:20")["matches"] == []

    from contacts import paths

    monkeypatch.setattr(db, "DB", path)
    monkeypatch.setattr(paths, "DB", path)
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def http_get(rel: str):
        req = urllib.request.Request(base + rel, headers={"X-Contatos-Key": srv.key})
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read())

    try:
        assert [thr["id"] for thr in http_get("/api/messages/threads?voice=audio")["threads"]] == ["chat:20"]
        assert http_get("/api/messages/thread?id=chat:20&voice=1")["total_matches"] == 2
    finally:
        srv.shutdown()
        srv.server_close()


def test_invalid_inputs_and_http_routes(msg_con, monkeypatch):
    con, path = msg_con

    # Direct validation errors
    with pytest.raises(actions.BadRequest):
        messages_api.list_threads(con, fonte="msn")
    with pytest.raises(actions.BadRequest):
        messages_api.list_threads(con, de="2020-13")
    with pytest.raises(actions.BadRequest):
        messages_api.list_threads(con, ate="2020-00")
    with pytest.raises(actions.BadRequest):
        messages_api.list_threads(con, de="2024", ate="2022")
    with pytest.raises(actions.BadRequest):
        messages_api.list_threads(con, dir="todas_errado")
    with pytest.raises(actions.BadRequest):
        messages_api.list_threads(con, grupos="apenas")
    with pytest.raises(actions.BadRequest):
        messages_api.list_threads(con, size=101)
    with pytest.raises(actions.BadRequest):
        messages_api.list_threads(con, size=0)
    with pytest.raises(actions.BadRequest):
        messages_api.list_threads(con, page=0)
    with pytest.raises(actions.BadRequest):
        messages_api.list_threads(con, q="x" * 201)
    with pytest.raises(actions.BadRequest):
        messages_api.list_threads(con, pessoa="../bad")
    with pytest.raises(actions.NotFound):
        messages_api.list_threads(con, pessoa="u_inexistente")

    with pytest.raises(actions.BadRequest):
        messages_api.get_thread(con, "sms:10")
    with pytest.raises(actions.BadRequest):
        messages_api.get_thread(con, "chat:abc")
    with pytest.raises(actions.BadRequest):
        messages_api.get_thread(con, "chat:10", limit=201)
    with pytest.raises(actions.BadRequest):
        messages_api.get_thread(con, "chat:10", before="bad_cursor")
    with pytest.raises(actions.BadRequest):
        messages_api.get_thread(con, "chat:10", before="100:1", after="100:2")
    with pytest.raises(actions.BadRequest):
        messages_api.get_thread(con, "chat:10", month="2002-99")
    with pytest.raises(actions.NotFound):
        messages_api.get_thread(con, "chat:99999")
    with pytest.raises(actions.NotFound):
        messages_api.get_thread(con, "email:nao_existe")

    # HTTP routes check (requires server key, returns 401 without key, 400 on invalid params, 200 on valid)
    from contacts import paths

    monkeypatch.setattr(db, "DB", path)
    monkeypatch.setattr(paths, "DB", path)
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def http_get(rel: str, with_key: bool = True):
        headers = {"X-Contatos-Key": srv.key} if with_key else {}
        req = urllib.request.Request(base + rel, headers=headers)
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read())

    try:
        assert http_get("/api/messages/threads", with_key=False)[0] == 401
        assert http_get("/api/messages/thread?id=chat:10", with_key=False)[0] == 401
        st, payload = http_get("/api/messages/threads?source=icq")
        assert st == 200 and payload["total"] == 1
        st_th, th_payload = http_get("/api/messages/thread?id=chat:10&limit=15")
        assert st_th == 200 and len(th_payload["messages"]) == 15
        assert http_get("/api/messages/threads?source=orkut")[0] == 400
        assert http_get("/api/messages/threads?size=105")[0] == 400
        assert http_get("/api/messages/thread?id=chat:10&limit=250")[0] == 400
        assert http_get("/api/messages/thread?id=chat:10&person=../bad")[0] == 400
        assert http_get("/api/messages/thread?id=chat:10&all=talvez")[0] == 400
        assert http_get("/api/messages/thread?id=chat:10&person=u_inexistente")[0] == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_email_person_scope_gm_and_sub_threads_list_participants_and_http(msg_con, monkeypatch):
    """When `person` is active, opening an email thread (`gm` or fallback `sub`) shows only the
    messages involving that person's addresses (`from`, `to`, `cc`, `bcc`), reports
    `hidden_other_people`, keeps `total`/`months`/cursors/search matches coherent over visible
    messages, restores all messages with `all=1` or without `person`, excludes unrelated people
    from list title/participants, leaves chat threads intact, and restricts `sub` queries to the
    person's `message_addresses` first."""
    con, path = msg_con

    # 1. Shared Gmail thread (`gm_shared_ab`): 3 messages with Clara (2024-01 and 2024-03, one via bcc)
    #    and 2 separate 1-to-1 messages with Mateo (2024-02) merged by Gmail under the same gm_thrid.
    con.executemany(
        "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, subject, body, body_new)"
        " VALUES (?, ?, 'gm_shared_ab', ?, ?, ?, ?, ?)",
        [
            (60, "g60", "<m60@mail.example>", utc_ts(2024, 1, 10, 9), "Convite da oficina", "Clara, vem na oficina?", "Clara, vem na oficina?"),
            (61, "g61", "<m61@mail.example>", utc_ts(2024, 1, 11, 10), "Re: Convite da oficina", "Vou sim, levo os slides!", "Vou sim, levo os slides!"),
            (62, "g62", "<m62@mail.example>", utc_ts(2024, 2, 5, 14), "Convite da oficina", "Mateo, vem na oficina? segredo_mateo", "Mateo, vem na oficina? segredo_mateo"),
            (63, "g63", "<m63@mail.example>", utc_ts(2024, 2, 6, 15), "Re: Convite da oficina", "Estarei viajando em fevereiro.", "Estarei viajando em fevereiro."),
            (64, "g64", "<m64@mail.example>", utc_ts(2024, 3, 12, 16), "Re: Convite da oficina", "Horário confirmado às 10h.", "Horário confirmado às 10h."),
        ],
    )
    con.executemany(
        "INSERT INTO message_flags VALUES (?, ?, ?, 0, 0, 0, 0, 0, ?)",
        [
            (60, 1, 1, 1),  # owner -> Clara (to)
            (61, 0, 0, 0),  # Clara -> owner
            (62, 1, 1, 1),  # owner -> Mateo (to)
            (63, 0, 0, 0),  # Mateo -> owner
            (64, 1, 1, 1),  # owner -> Clara (bcc)
        ],
    )
    con.executemany(
        "INSERT INTO message_addresses(message_id, address_id, role, name) VALUES (?, ?, ?, ?)",
        [
            (60, 1, "from", "Alex Prado"),
            (60, 2, "to", "Clara Exemplo"),
            (61, 2, "from", "Clara Exemplo"),
            (61, 1, "to", "Alex Prado"),
            (62, 1, "from", "Alex Prado"),
            (62, 3, "to", "Mateo Exemplo"),
            (63, 3, "from", "Mateo Exemplo"),
            (63, 1, "to", "Alex Prado"),
            (64, 1, "from", "Alex Prado"),
            (64, 2, "bcc", "Clara Exemplo"),
        ],
    )

    # 2. Fallback subject thread without gm_thrid (`sub`): 3 messages with Clara (2021-04 and 2021-06)
    #    and 2 separate messages with Mateo (2021-05) sharing normalized subject "relatorio anual".
    con.executemany(
        "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, subject, body, body_new)"
        " VALUES (?, ?, NULL, ?, ?, ?, ?, ?)",
        [
            (70, "g70", "<m70@mail.example>", utc_ts(2021, 4, 3, 9), "Relatorio anual", "Clara, segue parte 1.", "Clara, segue parte 1."),
            (71, "g71", "<m71@mail.example>", utc_ts(2021, 4, 4, 11), "Re: Relatorio anual", "Recebido, obrigada!", "Recebido, obrigada!"),
            (72, "g72", "<m72@mail.example>", utc_ts(2021, 5, 8, 13), "Fwd: relatorio   anual", "Mateo, segue resumo.", "Mateo, segue resumo."),
            (73, "g73", "<m73@mail.example>", utc_ts(2021, 5, 9, 17), "Re: Relatorio anual", "Valeu, Alex!", "Valeu, Alex!"),
            (74, "g74", "<m74@mail.example>", utc_ts(2021, 6, 15, 10), "ENC: Relatorio anual", "Clara, fechei a tabela final.", "Clara, fechei a tabela final."),
        ],
    )
    con.executemany(
        "INSERT INTO message_flags VALUES (?, ?, ?, 0, 0, 0, 0, 0, ?)",
        [
            (70, 1, 1, 1),
            (71, 0, 0, 0),
            (72, 1, 1, 1),
            (73, 0, 0, 0),
            (74, 1, 1, 1),
        ],
    )
    con.executemany(
        "INSERT INTO message_addresses(message_id, address_id, role, name) VALUES (?, ?, ?, ?)",
        [
            (70, 1, "from", "Alex Prado"),
            (70, 2, "to", "Clara Exemplo"),
            (71, 2, "from", "Clara Exemplo"),
            (71, 1, "to", "Alex Prado"),
            (72, 1, "from", "Alex Prado"),
            (72, 3, "to", "Mateo Exemplo"),
            (73, 3, "from", "Mateo Exemplo"),
            (73, 1, "to", "Alex Prado"),
            (74, 1, "from", "Alex Prado"),
            (74, 2, "cc", "Clara Exemplo"),
        ],
    )
    con.commit()

    sub_id = messages_api.email_thread_id(None, "Relatorio anual", 70)
    assert sub_id.startswith("email:s:")

    for tid, clara_ids, all_ids, clara_months, all_months in (
        ("email:gm_shared_ab", [60, 61, 64], [60, 61, 62, 63, 64], ["2024-01", "2024-03"], ["2024-01", "2024-02", "2024-03"]),
        (sub_id, [70, 71, 74], [70, 71, 72, 73, 74], ["2021-04", "2021-06"], ["2021-04", "2021-05", "2021-06"]),
    ):
        # Scoped to Clara: 3 visible messages, hidden_other_people == 2, Mateo excluded from months/participants/title
        scoped = messages_api.get_thread(con, tid, person="u_clara")
        assert [m["id"] for m in scoped["messages"]] == clara_ids
        assert scoped["total"] == 3
        assert scoped["hidden_other_people"] == 2
        assert scoped["months"] == clara_months
        assert [p["uid"] for p in scoped["participants"]] == ["u_clara"]
        assert scoped["title"] == "Clara Exemplo"
        assert "Mateo" not in scoped["title"]

        # Cursors (`limit=2`, `before`, `after`, `around`, `month`) count and traverse only visible messages
        tail = messages_api.get_thread(con, tid, person="u_clara", limit=2)
        assert [m["id"] for m in tail["messages"]] == clara_ids[1:]
        assert tail["total"] == 3 and tail["hidden_other_people"] == 2
        assert tail["has_before"] is True and tail["has_after"] is False
        head = messages_api.get_thread(con, tid, person="u_clara", limit=2, before=tail["prev_cursor"])
        assert [m["id"] for m in head["messages"]] == clara_ids[:1]
        assert head["has_before"] is False and head["has_after"] is True
        fwd = messages_api.get_thread(con, tid, person="u_clara", limit=2, after=head["next_cursor"])
        assert [m["id"] for m in fwd["messages"]] == clara_ids[1:]
        ard = messages_api.get_thread(
            con, tid, person="u_clara", limit=2, around=f"{scoped['messages'][0]['ts']}:{clara_ids[0]}"
        )
        assert all(m["id"] in clara_ids for m in ard["messages"])
        m_jump = messages_api.get_thread(con, tid, person="u_clara", limit=2, month=clara_months[-1])
        assert [m["id"] for m in m_jump["messages"]] == [clara_ids[-1]]

        # With `person="u_clara"` and `all=1`: all 5 messages return
        full_with_all = messages_api.get_thread(con, tid, person="u_clara", all=1)
        assert [m["id"] for m in full_with_all["messages"]] == all_ids
        assert full_with_all["total"] == 5
        assert full_with_all["hidden_other_people"] == 0
        assert full_with_all["months"] == all_months

        # Without `person`: all 5 messages return and `hidden_other_people == 0`
        unfiltered = messages_api.get_thread(con, tid, person=None)
        assert [m["id"] for m in unfiltered["messages"]] == all_ids
        assert unfiltered["total"] == 5
        assert unfiltered["hidden_other_people"] == 0
        assert unfiltered["months"] == all_months

    # Search `q` inside a person-scoped email thread ignores hidden messages of other people
    no_hit = messages_api.get_thread(con, "email:gm_shared_ab", person="u_clara", q="segredo_mateo")
    assert no_hit["total_matches"] == 0 and no_hit["matches"] == []
    all_hit = messages_api.get_thread(con, "email:gm_shared_ab", person="u_clara", all=1, q="segredo_mateo")
    assert [m["id"] for m in all_hit["matches"]] == [62]

    # Thread list (`list_threads`): with `pessoa="u_clara"`, title and participants exclude Mateo;
    # without person filter, both participants appear as before.
    clara_list = {
        thr["id"]: thr for thr in messages_api.list_threads(con, pessoa="u_clara", fonte="email")["threads"]
    }
    for tid in ("email:gm_shared_ab", sub_id):
        thr = clara_list[tid]
        assert thr["count"] == 3
        assert thr["title"] == "Clara Exemplo"
        assert "Mateo" not in thr["title"]
        assert [p["uid"] for p in thr["participants"]] == ["u_clara"]

    all_list = {thr["id"]: thr for thr in messages_api.list_threads(con, fonte="email")["threads"]}
    for tid in ("email:gm_shared_ab", sub_id):
        thr_all = all_list[tid]
        assert thr_all["count"] == 5
        assert {p["uid"] for p in thr_all["participants"]} == {"u_clara", "u_mateo"}
        assert "Clara Exemplo" in thr_all["title"] and "Mateo Exemplo" in thr_all["title"]

    # Chat threads (1-to-1 and group) are unchanged by `person`
    grp_scoped = messages_api.get_thread(con, "chat:40", person="u_clara")
    assert grp_scoped["total"] == 3 and len(grp_scoped["messages"]) == 3 and grp_scoped["hidden_other_people"] == 0

    # Performance check on `("sub", ...)` with `person`: listing email threads for Clara never scans
    # all gm_thrid-less messages in `messages`; every SQL query on `messages` goes through an index or primary key.
    traced_sql: list[str] = []
    con.set_trace_callback(traced_sql.append)
    try:
        messages_api.list_threads(con, pessoa="u_clara", fonte="email")
    finally:
        con.set_trace_callback(None)
    sub_selects = [s for s in traced_sql if "gm_thrid IS NULL" in s and s.lstrip().upper().startswith(("WITH", "SELECT"))]
    assert sub_selects, "expected subject-fallback queries during person-filtered email list"
    for sql_stmt in sub_selects:
        assert "message_addresses" in sql_stmt, sql_stmt

    # HTTP route check for `person` and `all=1` on `/api/messages/thread`
    from contacts import paths

    monkeypatch.setattr(db, "DB", path)
    monkeypatch.setattr(paths, "DB", path)
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        req1 = urllib.request.Request(
            f"{base}/api/messages/thread?id=email:gm_shared_ab&person=u_clara",
            headers={"X-Contatos-Key": srv.key},
        )
        with urllib.request.urlopen(req1) as resp1:
            body1 = json.loads(resp1.read())
        assert body1["total"] == 3 and body1["hidden_other_people"] == 2

        req2 = urllib.request.Request(
            f"{base}/api/messages/thread?id=email:gm_shared_ab&person=u_clara&all=1",
            headers={"X-Contatos-Key": srv.key},
        )
        with urllib.request.urlopen(req2) as resp2:
            body2 = json.loads(resp2.read())
        assert body2["total"] == 5 and body2["hidden_other_people"] == 0
    finally:
        srv.shutdown()
        srv.server_close()


def test_transcript_search_uses_sql_folded_and_reads_only_matching_rows(msg_con, monkeypatch):
    from contacts import text_index, voice

    con, _ = msg_con
    voice.ensure_schema(con)

    # Clear any prior test transcripts and populate 30 transcripts:
    # - 2 match "almoço" / "almoco" (one accented, one unaccented)
    # - 1 carries a standalone combining accent ("\u0301") to test queries that fold to ""
    # - 27 unrelated rows that SQL must filter out without reading into Python
    con.execute("DELETE FROM voice_transcripts")
    con.commit()

    sha_accent = f"{1:064x}"
    sha_plain = f"{2:064x}"
    sha_comb = f"{3:064x}"
    voice.store_transcript(
        con, sha_accent, text="Combinamos o almoço na praça às treze horas.", language="pt", engine="fw", model="small", seconds=14
    )
    voice.store_transcript(
        con, sha_plain, text="Depois do almoco passo na livraria.", language="pt", engine="fw", model="small", seconds=9
    )
    # Write a raw NFD combining mark directly so `text` contains U+0301
    con.execute(
        "INSERT INTO voice_transcripts(sha256, text, folded, language, engine, model, seconds, created_ts)"
        " VALUES (?, ?, ?, 'pt', 'fw', 'small', 4, 1)",
        (sha_comb, "marca\u0301 especial", "marca especial"),
    )
    for idx in range(4, 31):
        voice.store_transcript(
            con,
            f"{idx:064x}",
            text=f"Conversa inventada número {idx} sobre jardinagem e bicicleta.",
            language="pt",
            engine="fw",
            model="small",
            seconds=10,
        )
    con.commit()

    have = {"chat_media", "voice_transcripts"}

    # Instrument `con.text_factory` and `text_index.fold_text` to verify SQL does the filtering
    decoded_values: list[str] = []
    orig_factory = con.text_factory

    def counting_factory(raw_bytes: bytes) -> str:
        s = raw_bytes.decode("utf-8")
        if len(s) == 64 or " " in s:        # a row of the table, not the name of a column
            decoded_values.append(s)
        return s

    fold_inputs: list[str] = []
    real_fold = text_index.fold_text

    def counting_fold(s: str) -> str:
        fold_inputs.append(s)
        return real_fold(s)

    monkeypatch.setattr(text_index, "fold_text", counting_fold)
    con.text_factory = counting_factory
    try:
        # Unaccented query matches both accented and unaccented transcripts
        decoded_values.clear()
        fold_inputs.clear()
        hits_unaccented = messages_api._matching_transcript_shas(con, have, "almoco")
        assert set(hits_unaccented) == {sha_accent, sha_plain}
        assert fold_inputs == ["almoco"]  # folded ONLY the query, zero database rows!
        assert len(decoded_values) == 4   # ONLY 2 matching rows × (sha256, text) read from SQLite!

        # Accented uppercase query matches both accented and unaccented transcripts too
        decoded_values.clear()
        fold_inputs.clear()
        hits_accented = messages_api._matching_transcript_shas(con, have, "ALMOÇO")
        assert hits_accented == hits_unaccented
        assert fold_inputs == ["ALMOÇO"]
        assert len(decoded_values) == 4

        # A query made only of marks (`fold_text("\u0301") == ""`) is compared as written
        hits_empty_fold = messages_api._matching_transcript_shas(con, have, "\u0301")
        assert list(hits_empty_fold) == [sha_comb]
    finally:
        con.text_factory = orig_factory


def test_the_list_of_conversations_keeps_only_what_the_page_needs(tmp_path):
    """Many conversations, some at the same second and some without Gmail's number: the pages
    put together are the whole list, in order, and the total counts every conversation."""
    con = db.connect(tmp_path / "c.db")
    for schema in (db.RAW_SCHEMA, db.RAW_INDEXES, identity._DERIVED_SCHEMA):
        con.executescript(schema)
    con.execute("INSERT INTO addresses(id, email, domain) VALUES (1, 'nina@mail.example', 'mail.example')")
    when = 1_600_000_000
    for i in range(1, 61):
        thread = None if i % 6 == 0 else "" if i % 10 == 1 else f"t{i % 25}"
        con.execute("INSERT INTO messages(id, message_id, ts, subject, gm_thrid) VALUES (?, ?, ?, ?, ?)",
                    (i, f"<{i}@mail.example>", when + (i // 4) * 60, f"Assunto {i % 7}", thread))
        con.execute("INSERT INTO message_addresses(message_id, address_id, role) VALUES (?, 1, 'from')", (i,))
        con.execute("INSERT INTO message_flags VALUES (?, 0, 0, 0, 0, 0, 0, 0, 1)", (i,))
    con.commit()
    whole = messages_api.list_threads(con, size=100)
    assert whole["total"] == len(whole["threads"]) > 20
    assert sum(thr["count"] for thr in whole["threads"]) == 60
    pages = [messages_api.list_threads(con, page=n, size=4) for n in range(1, whole["total"] // 4 + 2)]
    assert [thr["id"] for page in pages for thr in page["threads"]] == [thr["id"] for thr in whole["threads"]]
    assert {page["total"] for page in pages} == {whole["total"]}
    con.close()
