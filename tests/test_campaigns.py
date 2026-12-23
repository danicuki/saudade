"""The action layer on a small synthetic archive (all names invented)."""

import argparse
import json
import re
import sqlite3
import sys
import time
import types
from pathlib import Path

import numpy as np
import pytest

from contacts import campaigns, classify, closeness, db, embed, orgs, settings, tags

DAY = 86400
NOW = int(time.time())
Y2019 = 1561939200   # mid-2019
Y2023 = 1688169600   # mid-2023

# name: (today, peak, peak_from, peak_to, last_day, days) or None for no exchange at all
PEOPLE = {
    "Rafa Exemplo": None,                                                  # the owner
    "Ana Lima": (40.0, 45.0, "2024-01", "2026-01", "2026-11-15", 300),     # present today, on Signal
    "Bruno Bragadin": (3.0, 50.0, "2013-04", "2015-04", "2019-06-01", 400),    # faded
    "Carla Dias": (1.0, 2.0, "2023-01", "2023-06", "2023-07-01", 4),       # weak tie
    "Banco Azul": (1.0, 2.0, "2020-01", "2020-02", "2020-02-01", 3),       # a company
    "Davi Corvelo": (1.0, 2.0, "2021-01", "2021-02", "2021-02-01", 3),       # asked not to be contacted
    "Eva Nunes": (1.0, 2.0, "2021-01", "2021-02", "2021-02-01", 3),        # only a phone, in the address book
    "Fabio Melo": (1.0, 2.0, "2021-01", "2021-02", "2021-02-01", 3),       # written to last week
    "Gil Lima": (2.0, 5.0, "2010-01", "2012-01", "2025-01-01", 30),        # family
    "Hugo Paz": (1.0, 2.0, "2021-01", "2021-02", "2021-02-01", 3),         # theme does not match
    "Iris Mar": (2.0, 60.0, "2005-01", "2007-01", "2010-01-01", 500),      # a past romance
    "Joana Sol": (1.0, 2.0, "2021-01", "2021-02", "2021-02-01", 3),        # e-mail known dead
    "Leo Luz": None,                                                       # LinkedIn connection only
    "Mia Rio": (20.0, 25.0, "2024-01", "2026-01", "2026-11-01", 80),       # her lawyer, very present
}
THEME = {"Ana Lima": 0.2, "Bruno Bragadin": 0.8, "Carla Dias": 0.9, "Banco Azul": 0.95, "Davi Corvelo": 0.9,
         "Eva Nunes": 0.9, "Fabio Melo": 0.9, "Hugo Paz": 0.1, "Iris Mar": 0.9, "Joana Sol": 0.9,
         "Leo Luz": 0.95, "Mia Rio": 0.1}


def make_db(tmp_path):
    con = sqlite3.connect(tmp_path / "test.db")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA + db.REGISTRY_SCHEMA + db.PEOPLE_SCHEMA
                      + db.RAW_SCHEMA + db.CARD_SCHEMA + closeness.SCHEMA + tags.SCHEMA + orgs.SCHEMA)
    classify.ensure_schema(con)
    con.executescript("""
        CREATE TABLE message_flags (message_id INTEGER, from_me, is_sent, is_draft, is_spam, is_trash, is_chat,
                                    is_bulk, n_rcpt);
        CREATE TABLE address_stats (address_id INTEGER, n_in, n_in_personal, n_out, n_out_small, n_out_direct,
                                    first_ts, last_ts, is_machine);
        CREATE TABLE email_status (email TEXT PRIMARY KEY, status TEXT);
    """)
    ids = {}
    for pid, (name, row) in enumerate(PEOPLE.items(), start=1):
        uid = f"u{pid}"
        ids[name] = (pid, uid)
        con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, ?)",
                    (pid, uid, name, int(name == "Rafa Exemplo")))
        if row:
            con.execute("INSERT INTO closeness VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (pid, row[0], row[1], row[2], row[3],
                                                                                 "2000-01-01", row[4], row[5]))

    def identity(name, kind, value, card_origin=None, last_ts=None):
        iid = db.identity_id(con, kind, value)
        pid, uid = ids[name]
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
        con.execute("INSERT INTO person_registry VALUES (?, ?)", (iid, uid))
        if card_origin:
            card = con.execute("INSERT INTO cards(origin, source, name) VALUES (?, 'x', ?)", (card_origin, name)).lastrowid
            con.execute("INSERT INTO card_identities VALUES (?, ?, ?, '')", (card, iid, card_origin))
        if kind == "email":
            aid = con.execute("INSERT INTO addresses(email, domain) VALUES (?, ?)", (value, value.split("@")[1])).lastrowid
            con.execute("INSERT INTO address_stats VALUES (?, 1, 1, 1, 1, 1, 0, ?, 0)", (aid, last_ts))
        return iid

    def email(name, last_ts=Y2023):
        return identity(name, "email", name.split()[0].lower() + "@exemplo.com", last_ts=last_ts)

    owner = email("Rafa Exemplo")
    con.execute("INSERT INTO me VALUES ('rafa@exemplo.com', 'seed', 10, 1)")
    con.execute("INSERT INTO messages(id, ts, subject, body_new) VALUES (1, ?, 'oi', 'oi')", (Y2023,))
    con.execute("INSERT INTO message_addresses VALUES (1, (SELECT id FROM addresses WHERE email = 'rafa@exemplo.com'),"
                " 'from', 'Rafa Exemplo')")
    assert owner

    email("Ana Lima")
    phone = identity("Ana Lima", "phone", "+5511990000002", card_origin="signal")
    identity("Ana Lima", "signal", "11111111-2222-3333-4444-555555555555", card_origin="signal")
    thread = con.execute("INSERT INTO chat_threads(source, is_group) VALUES ('signal', 0)").lastrowid
    con.execute("INSERT INTO chat_members VALUES (?, ?)", (thread, phone))
    for n, (from_me, text) in enumerate([(0, "oi, tudo bem? você vai na meditação amanhã?"),
                                         (1, "vou sim, também quero te mostrar uma coisa"),
                                         (0, "então até amanhã, beijos, não esquece o livro")]):
        con.execute("INSERT INTO chat_messages(thread_id, ts, from_me, kind, text) VALUES (?, ?, ?, 'text', ?)",
                    (thread, NOW - 7 * DAY + n, from_me, text))

    bruno = email("Bruno Bragadin", last_ts=Y2019)
    con.execute("INSERT INTO person_tags VALUES (?, 'romance', 0.05, NULL, 'm', 'h', 0)", (bruno,))  # roles assessed
    carla = email("Carla Dias")
    con.execute("INSERT INTO email_status VALUES ('carla@exemplo.com', 'valid')")
    thread = con.execute("INSERT INTO chat_threads(source, is_group) VALUES ('telegram', 0)").lastrowid
    con.execute("INSERT INTO chat_members VALUES (?, ?)", (thread, carla))
    for n, text in enumerate(["thanks for the talk, it was great", "you should write about this, I would read it",
                              "what are you working on these days?"]):
        con.execute("INSERT INTO chat_messages(thread_id, ts, from_me, kind, text) VALUES (?, ?, 0, 'text', ?)",
                    (thread, Y2023 + n, text))
    banco = email("Banco Azul")
    con.execute("INSERT INTO person_org VALUES (?, 0.9, 'm', 0)", (banco,))
    email("Davi Corvelo")
    identity("Eva Nunes", "phone", "+5511990000007", card_origin="agenda")
    email("Fabio Melo")
    gil = email("Gil Lima")
    con.execute("INSERT INTO person_tags VALUES (?, 'familia', 0.95, 1.0, 'm', 'h', 0)", (gil,))
    email("Hugo Paz")
    iris = email("Iris Mar")
    con.execute("INSERT INTO person_tags VALUES (?, 'romance', 0.9, 0.1, 'm', 'h', 0)", (iris,))
    email("Joana Sol")
    con.execute("INSERT INTO email_status VALUES ('joana@exemplo.com', 'dead')")
    identity("Leo Luz", "linkedin", "leo-luz-123", card_origin="linkedin")
    mia = email("Mia Rio")
    con.execute("INSERT INTO person_tags VALUES (?, 'prestador', 0.9, 0.9, 'm', 'h', 0)", (mia,))
    con.commit()

    # Themes and message vectors from the embedding model in use.
    db.set_meta(con, "embed_space", embed.SPACE)
    db.set_meta(con, "topics_fit_space", embed.SPACE)
    campaigns.ensure_schema(con)
    con.execute("INSERT INTO contact_log(uid, ts, channel) VALUES (?, ?, 'email')", (ids["Fabio Melo"][1], NOW - 10 * DAY))
    davi = con.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (ids["Davi Corvelo"][0],)).fetchone()[0]
    con.execute("INSERT INTO do_not_contact(identity_id, reason) VALUES (?, 'pediu')", (davi,))
    con.commit()
    return con, ids


@pytest.fixture
def archive(tmp_path, monkeypatch):
    """The synthetic archive, a fake topics.match, and no dossier or deliverability modules."""
    con, ids = make_db(tmp_path)
    calls = []

    def match(con_, text, limit=200):
        calls.append(text)
        rows = [(ids[name][0], ids[name][1], score, "meditação" if score >= 0.5 else None)
                for name, score in THEME.items()]
        return sorted(rows, key=lambda r: -r[2])[:limit]

    monkeypatch.setitem(sys.modules, "contacts.topics", types.SimpleNamespace(match=match))
    monkeypatch.setitem(sys.modules, "contacts.dossier", None)
    monkeypatch.setitem(sys.modules, "contacts.deliverability", None)
    monkeypatch.setattr(campaigns, "_content_vector", lambda text: np.eye(512, dtype=np.float32)[0])
    yield con, ids, calls
    con.close()


def rows_of(con, campaign_id):
    return {uid: (tier, channel, address, json.loads(reasons), status) for uid, tier, channel, address, reasons, status
            in con.execute("SELECT uid, tier, channel, address, reasons, status FROM campaign_people WHERE campaign_id = ?",
                           (campaign_id,))}


def test_suggest_tiers_channels_and_exclusions(archive):
    con, ids, calls = archive
    cid = campaigns.create(con, "Meditação e IA", "artigo", "https://exemplo.org/a", "um texto sobre meditação")
    result = campaigns.suggest(con, cid)
    got = rows_of(con, cid)
    uid = {name: ids[name][1] for name in ids}

    assert got[uid["Ana Lima"]][:3] == ("proximos", "signal", "+5511990000002")
    assert any(r.startswith("presente hoje") for r in got[uid["Ana Lima"]][3])
    # Family by the model's guess alone: still the closest tier, but said as a guess.
    assert got[uid["Gil Lima"]][0] == "proximos" and "provavelmente família" in got[uid["Gil Lima"]][3]
    assert got[uid["Bruno Bragadin"]][:3] == ("reconectar", "email", "bruno@exemplo.com")
    assert "muito próximos em 2013–2015; último contato em 2019" in got[uid["Bruno Bragadin"]][3]
    assert "vocês conversaram sobre meditação" in got[uid["Bruno Bragadin"]][3]
    assert got[uid["Carla Dias"]][:2] == ("relevantes", "email")
    assert got[uid["Leo Luz"]][:3] == ("relevantes", "linkedin", "leo-luz-123")
    left_out = {"Rafa Exemplo", "Banco Azul", "Davi Corvelo", "Eva Nunes", "Fabio Melo", "Hugo Paz", "Iris Mar",
                "Joana Sol", "Mia Rio"}
    assert not {uid[n] for n in left_out} & set(got)
    assert result["left_out"] == {"empresa ou não pessoa": 1, "não contatar": 1, "sem canal que funcione": 2,
                                  "contatado há menos de 30 dias": 1, "relacionamento passado": 1}
    assert result["tiers"] == {"proximos": 2, "reconectar": 1, "relevantes": 2}
    assert result["method"] == campaigns.METHOD_TOPICS and "meditação" in calls[0]
    assert all(status == "sugerido" for *_, status in got.values())


def test_caps_keep_tiers_balanced(archive):
    con, ids, _ = archive
    for n in range(10):
        pid = 100 + n
        con.execute("INSERT INTO people(id, uid, name) VALUES (?, ?, ?)", (pid, f"x{n}", f"Pessoa {n}"))
        con.execute("INSERT INTO closeness VALUES (?, 1, 2, '2021-01', '2021-02', '2000-01-01', '2021-02-01', 3)", (pid,))
        iid = db.identity_id(con, "email", f"p{n}@exemplo.com")
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
        con.execute("INSERT INTO email_status VALUES (?, 'valid')", (f"p{n}@exemplo.com",))
        ids[f"Pessoa {n}"] = (pid, f"x{n}")
        THEME[f"Pessoa {n}"] = 0.7 + n / 100
    try:
        cid = campaigns.create(con, "Meditação e IA", "artigo")
        result = campaigns.suggest(con, cid, caps={"relevantes": 3})
        assert result["tiers"]["relevantes"] == 3
        assert result["candidates"]["relevantes"] == 12
        chosen = {uid for uid, (tier, *_) in rows_of(con, cid).items() if tier == "relevantes"}
        assert chosen == {ids["Carla Dias"][1], "x9", "x8"}  # theme x tie x reach: LinkedIn-only Leo falls behind
    finally:
        for n in range(10):
            THEME.pop(f"Pessoa {n}", None)


def test_resuggest_keeps_what_the_owner_decided(archive):
    con, ids, _ = archive
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    ana, carla, leo = ids["Ana Lima"][1], ids["Carla Dias"][1], ids["Leo Luz"][1]
    campaigns.set_status(con, cid, ana, "aprovado")
    campaigns.set_draft(con, cid, carla, "texto meu")
    THEME_BACKUP = dict(THEME)
    try:
        THEME.update({"Carla Dias": 0.0, "Leo Luz": 0.0})
        campaigns.suggest(con, cid)
    finally:
        THEME.clear()
        THEME.update(THEME_BACKUP)
    got = rows_of(con, cid)
    assert got[ana][4] == "aprovado"
    assert carla in got   # edited by the owner: kept although no longer suggested
    assert leo not in got
    assert con.execute("SELECT draft, edited FROM campaign_people WHERE uid = ?", (carla,)).fetchone() == ("texto meu", 1)


def test_sent_goes_to_the_log_and_rests_for_a_month(archive):
    con, ids, _ = archive
    bruno, ana = ids["Bruno Bragadin"][1], ids["Ana Lima"][1]
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    campaigns.set_status(con, cid, bruno, "enviado", "por e-mail")
    campaigns.set_status(con, cid, bruno, "enviado")     # pressed twice: logged once
    campaigns.set_status(con, cid, ana, "enviado")
    assert con.execute("SELECT COUNT(*) FROM contact_log WHERE uid = ?", (bruno,)).fetchone()[0] == 1
    with pytest.raises(ValueError):
        campaigns.set_status(con, cid, bruno, "spam")
    second = campaigns.create(con, "Outro texto", "artigo")
    result = campaigns.suggest(con, second)
    got = rows_of(con, second)
    assert bruno not in got
    assert ana in got        # very present today: a month's rest does not apply
    assert result["left_out"]["contatado há menos de 30 dias"] == 2   # Fabio and Bruno


def test_do_not_contact_is_kept_per_identity(archive):
    con, ids, _ = archive
    carla = ids["Carla Dias"][1]
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    assert campaigns.add_do_not_contact(con, carla, "pediu") == 1
    assert rows_of(con, cid)[carla][4] == "pulado"
    second = campaigns.create(con, "Outro", "artigo")
    campaigns.suggest(con, second)
    assert carla not in rows_of(con, second)
    campaigns.remove_do_not_contact(con, carla)
    campaigns.suggest(con, second)
    assert carla in rows_of(con, second)


def test_reconnect_needs_no_content_and_no_theme(archive):
    con, ids, calls = archive
    cid = campaigns.create(con, "Reconectar", "reconectar")
    result = campaigns.suggest(con, cid)
    assert set(rows_of(con, cid)) == {ids["Bruno Bragadin"][1]}   # Iris faded too, but is a past romance
    assert result["tiers"] == {"reconectar": 1} and not calls


def test_substack_matches_the_owners_recent_themes(archive):
    con, _, calls = archive
    con.executescript("""
        CREATE TABLE topic_clusters (id INTEGER PRIMARY KEY, label TEXT, is_noise INTEGER);
        CREATE TABLE owner_topics (year INTEGER, cluster_id INTEGER, share REAL);
        INSERT INTO topic_clusters VALUES (1, 'mercado financeiro', 0), (2, 'meditação', 0), (3, 'combinar horários', 1);
        INSERT INTO owner_topics VALUES (2001, 1, 0.9), (2026, 2, 0.4), (2026, 3, 0.9);
    """)
    cid = campaigns.create(con, "Minha newsletter", "substack", body="convite")
    campaigns.suggest(con, cid)
    assert calls[-1].split("; ")[0] == "meditação" and "combinar" not in calls[-1]


def test_theme_from_message_vectors_when_topics_are_missing(archive, monkeypatch):
    con, ids, _ = archive
    monkeypatch.setitem(sys.modules, "contacts.topics", None)
    con.executescript("""CREATE TABLE units (id INTEGER PRIMARY KEY, kind TEXT, key TEXT, message_id INTEGER,
                         thread_id INTEGER, ts INTEGER, from_me INTEGER, n_chars INTEGER, text_hash TEXT, vector BLOB)""")
    rng = np.random.default_rng(0)
    for name in ("Carla Dias", "Hugo Paz", "Joana Sol", "Davi Corvelo"):
        pid = ids[name][0]
        iid = con.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (pid,)).fetchone()[0]
        thread = con.execute("INSERT INTO chat_threads(source, is_group) VALUES ('telegram', 0)").lastrowid
        con.execute("INSERT INTO chat_members VALUES (?, ?)", (thread, iid))
        for n in range(3):
            v = np.eye(512)[0] if name == "Carla Dias" else rng.normal(size=512) * 0.01 + np.eye(512)[5]
            v = (v / np.linalg.norm(v)).astype(np.float16)
            con.execute("INSERT INTO units(kind, key, thread_id, ts, vector) VALUES ('chat_day', ?, ?, ?, ?)",
                        (f"chat:{thread}:{n}", thread, Y2019 + n, v.tobytes()))
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    result = campaigns.suggest(con, cid)
    got = rows_of(con, cid)
    assert result["method"] == campaigns.METHOD_UNITS
    assert got[ids["Carla Dias"][1]][0] == "relevantes"
    assert "vocês já conversaram sobre esse tema (em 2019)" in got[ids["Carla Dias"][1]][3]
    assert ids["Hugo Paz"][1] not in got


def test_dossier_and_deliverability_are_used_when_present(archive, monkeypatch):
    con, ids, _ = archive
    carla_pid, carla = ids["Carla Dias"]
    monkeypatch.setitem(sys.modules, "contacts.deliverability", types.SimpleNamespace(
        best_email=lambda con_, pid: ("melhor@exemplo.com", "active") if pid == carla_pid else None))
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    assert rows_of(con, cid)[carla][1:3] == ("email", "melhor@exemplo.com")

    monkeypatch.setitem(sys.modules, "contacts.dossier", types.SimpleNamespace(build=lambda con_, pid: {
        "identities": [{"value": "velho@exemplo.com", "status": "dead"}],
        "reach": [{"channel": "whatsapp", "value": "+5511", "score": 0.99},        # no number to open it on
                  {"channel": "email", "value": "velho@exemplo.com", "score": 0.9},  # dead
                  {"channel": "telegram", "value": "+5511990000003", "score": 0.8}]}))
    campaigns.suggest(con, cid)
    assert rows_of(con, cid)[carla][1:3] == ("telegram", "+5511990000003")
    monkeypatch.setitem(sys.modules, "contacts.dossier", types.SimpleNamespace(build=lambda con_, pid: {
        "identities": [], "reach": [{"channel": "whatsapp", "value": "+5511990000003", "score": 0.85},
                                    {"channel": "telegram", "value": "+5511990000003", "score": 0.8}]}))
    campaigns.suggest(con, cid)
    assert rows_of(con, cid)[carla][1:3] == ("whatsapp", "+5511990000003")     # the owner allows WhatsApp now


def test_the_owners_word_wins(archive):
    con, ids, _ = archive

    def anchor(name):
        return con.execute("SELECT MIN(identity_id) FROM person_identities WHERE person_id = ?",
                           (ids[name][0],)).fetchone()[0]

    con.executemany("INSERT INTO profile_overrides(anchor, relation, closeness) VALUES (?, ?, ?)", [
        (anchor("Hugo Paz"), "amigo", 5),          # weak in the archive, close in life
        (anchor("Banco Azul"), "amigo", None),     # the model thought it a company
        (anchor("Ana Lima"), "nao_pessoa", None),  # a bot after all
    ])
    con.execute("INSERT INTO email_status VALUES ('banco@exemplo.com', 'valid')")
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    result = campaigns.suggest(con, cid)
    got = rows_of(con, cid)
    assert got[ids["Hugo Paz"][1]][0] == "proximos"
    assert got[ids["Hugo Paz"][1]][3][:2] == ["você marcou como próximo", "amizade"]
    assert got[ids["Banco Azul"][1]][0] == "relevantes"
    assert ids["Ana Lima"][1] not in got and result["left_out"]["empresa ou não pessoa"] == 1


def test_telegram_without_a_phone_uses_the_user_id(archive):
    con, ids, _ = archive
    pid = ids["Eva Nunes"][0]
    iid = db.identity_id(con, "telegram", "987654321")
    con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
    thread = con.execute("INSERT INTO chat_threads(source, is_group) VALUES ('telegram', 0)").lastrowid
    con.execute("INSERT INTO chat_members VALUES (?, ?)", (thread, iid))
    con.execute("INSERT INTO chat_messages(thread_id, ts, from_me, kind, text) VALUES (?, ?, 1, 'text', 'oi')",
                (thread, NOW - DAY))
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    entry = next(e for e in campaigns.entries(con, cid) if e["uid"] == ids["Eva Nunes"][1])
    assert (entry["channel"], entry["address"], entry["link"]) == ("telegram", "987654321", "tg://user?id=987654321")


def test_compose_links():
    link = campaigns.compose_link("email", "ana@exemplo.com", "Meditação & IA", "Oi Ana,\nlinha 2")
    assert link == "mailto:ana@exemplo.com?subject=Medita%C3%A7%C3%A3o%20%26%20IA&body=Oi%20Ana%2C%0D%0Alinha%202"
    assert campaigns.compose_link("email", "ana@exemplo.com") == "mailto:ana@exemplo.com"
    gmail = campaigns.compose_link("gmail", "ana@exemplo.com", "Olá", "a b")
    assert gmail == "https://mail.google.com/mail/?view=cm&fs=1&to=ana%40exemplo.com&su=Ol%C3%A1&body=a%20b"
    assert campaigns.compose_link("signal", "+55 11 99000-0002") == "https://signal.me/#p/+5511990000002"
    assert campaigns.compose_link("telegram", "+5511990000002") == "https://t.me/+5511990000002"
    assert campaigns.compose_link("telegram", "123456789") == "tg://user?id=123456789"
    assert campaigns.compose_link("signal", "5511990000002") is None   # not E.164
    assert campaigns.compose_link("signal", None) is None
    assert campaigns.compose_link("linkedin", "leo-luz-123") == "https://www.linkedin.com/in/leo-luz-123/"
    # WhatsApp opens the chat with the draft already typed (no clipboard needed).
    assert campaigns.compose_link("whatsapp", "+55 11 99000-0007", body="Oi Eva,\nlinha 2 & fim") == \
        "https://wa.me/5511990000007?text=Oi%20Eva%2C%0Alinha%202%20%26%20fim"
    assert campaigns.compose_link("whatsapp", "+5511990000007") == "https://wa.me/5511990000007"
    assert campaigns.compose_link("whatsapp", "5511990000007", body="oi") is None    # not E.164
    assert campaigns.compose_link("whatsapp", "lid:123456789") is None               # a hidden id, no number


def _whatsapp_card(con, ids, name, phone):
    """The person's number as WhatsApp's own import gives it (a card of origin whatsapp)."""
    iid = db.identity_id(con, "phone", phone)
    con.execute("INSERT OR IGNORE INTO person_identities VALUES (?, ?)", (ids[name][0], iid))
    card = con.execute("INSERT INTO cards(origin, source, name) VALUES ('whatsapp', 'x', ?)", (name,)).lastrowid
    con.execute("INSERT INTO card_identities VALUES (?, ?, 'whatsapp', '')", (card, iid))
    return iid


def test_whatsapp_is_a_channel_with_the_draft_prefilled(archive):
    """WhatsApp is a channel by default. It is offered for a number
    that came from WhatsApp itself, scored by how recent the conversation there is (as Signal
    and Telegram), and its link carries the draft."""
    con, ids, _ = archive
    eva_pid, eva = ids["Eva Nunes"]
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    assert eva not in rows_of(con, cid)                       # a number only the address book knows: no WhatsApp
    _whatsapp_card(con, ids, "Eva Nunes", "+5511990000007")
    con.commit()
    result = campaigns.suggest(con, cid)
    assert rows_of(con, cid)[eva][:3] == ("relevantes", "whatsapp", "+5511990000007")
    assert result["channels"]["whatsapp"] == 1
    campaigns.set_draft(con, cid, eva, "Oi Eva, tudo bem?")
    entry = next(e for e in campaigns.entries(con, cid) if e["uid"] == eva)
    assert entry["link"] == "https://wa.me/5511990000007?text=Oi%20Eva%2C%20tudo%20bem%3F"

    def options():
        idents = {eva_pid: [tuple(r) for r in con.execute(
            "SELECT i.id, i.kind, i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
            " WHERE pi.person_id = ?", (eva_pid,))]}
        return {o[0]: o for o in campaigns._Reach(con, idents, NOW).options(eva_pid)}

    assert options()["whatsapp"][2:] == (0.75, "WhatsApp")      # no conversation there yet
    phone = con.execute("SELECT id FROM identities WHERE kind = 'phone' AND value = '+5511990000007'").fetchone()[0]
    thread = con.execute("INSERT INTO chat_threads(source, is_group) VALUES ('whatsapp', 0)").lastrowid
    con.execute("INSERT INTO chat_members VALUES (?, ?)", (thread, phone))
    con.execute("INSERT INTO chat_messages(thread_id, ts, from_me, kind, text) VALUES (?, ?, 1, 'text', 'oi')",
                (thread, NOW - 3 * DAY))
    con.commit()
    reach, why = options()["whatsapp"][2:]
    assert reach == 0.95 and why.startswith("WhatsApp, usado em")


def test_whatsapp_ties_go_to_signal_and_a_weak_tie_prefers_email(archive):
    """With both apps equally fresh, Signal stays first (ties go to it); for a weak tie a
    messenger weighs less than an e-mail with proof of life, WhatsApp included."""
    con, ids, _ = archive
    phone = _whatsapp_card(con, ids, "Ana Lima", "+5511990000002")   # the number she uses on Signal too
    thread = con.execute("INSERT INTO chat_threads(source, is_group) VALUES ('whatsapp', 0)").lastrowid
    con.execute("INSERT INTO chat_members VALUES (?, ?)", (thread, phone))
    con.execute("INSERT INTO chat_messages(thread_id, ts, from_me, kind, text) VALUES (?, ?, 0, 'text', 'oi')",
                (thread, NOW - 2 * DAY))
    carla = ids["Carla Dias"][1]
    _whatsapp_card(con, ids, "Carla Dias", "+5511990000003")
    con.commit()
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    got = rows_of(con, cid)
    assert got[ids["Ana Lima"][1]][1] == "signal"
    assert got[carla][:2] == ("relevantes", "email")


def test_colleagues_and_business_contacts_are_named_in_the_reasons(archive):
    """"colega" (worked with him) and "negocios" (a client, a partner) are roles like the other
    non-family ones: his word is said plainly, the model's as a guess; "equipe" worked for him."""
    con, ids, _ = archive
    carla_pid, carla = ids["Carla Dias"]
    con.execute("INSERT INTO profile_overrides(anchor, roles) VALUES (?, ?)",
                (_anchor(con, ids, "Carla Dias"), json.dumps({"colega": "atual", "negocios": "passado"})))
    con.execute("INSERT INTO person_tags VALUES (?, 'equipe', 0.9, 0.1, 'm', 'h', 0)", (_anchor(con, ids, "Bruno Bragadin"),))
    con.commit()
    roles = campaigns._Roles(con)
    assert roles.of[carla_pid] == {"colega": "hoje", "negocios": "passado"} and carla_pid in roles.told
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    got = rows_of(con, cid)
    assert got[carla][0] == "relevantes"
    assert got[carla][3][1:3] == ["colega de trabalho hoje", "relação de negócios (passado)"]
    assert "provavelmente trabalhou para você (passado)" in got[ids["Bruno Bragadin"][1]][3]


def test_substack_export_only_with_consent(archive, tmp_path):
    con, ids, _ = archive
    cid = campaigns.create(con, "Minha newsletter", "substack")
    campaigns.suggest(con, cid)
    ana, bruno, gil = ids["Ana Lima"][1], ids["Bruno Bragadin"][1], ids["Gil Lima"][1]
    campaigns.set_status(con, cid, ana, "aceitou")
    campaigns.set_status(con, cid, ana, "respondeu")    # accepted stays accepted
    campaigns.set_status(con, cid, bruno, "respondeu")  # a reply is not consent
    campaigns.set_status(con, cid, gil, "aceitou")
    campaigns.add_do_not_contact(con, gil)
    con.execute("INSERT INTO email_status VALUES ('ana@exemplo.com', 'active')")
    path = tmp_path / "substack.csv"
    assert campaigns.export_substack_csv(con, cid, path) == 1
    assert path.read_text().splitlines() == ["email", "ana@exemplo.com"]   # Ana is on Signal: her live e-mail is used


def test_language_detection():
    assert campaigns.detect_language("oi, tudo bem? você vem amanhã? não esquece, beijos") == "pt"
    assert campaigns.detect_language("thanks for the talk, what are you working on these days?") == "en"
    assert campaigns.detect_language("ciao, grazie per tutto, sono molto contento anche io") == "it"
    assert campaigns.detect_language("ok", default=None) is None


def test_drafts_are_local_resumable_and_respect_the_owner(archive, monkeypatch):
    con, ids, _ = archive
    prompts = []
    answers = iter([
        {"assunto": "Um texto", "mensagem": "Prezado Ana. Escrevi um texto. Achei que você ia gostar."},
        {"assunto": "Um texto", "mensagem": "Oi Ana. Escrevi um texto sobre meditação. Lembrei de você. Beijo, Rafa"},
    ])

    def generate(model, system, prompt, temperature=0.4):
        prompts.append(prompt)
        return next(answers, {"assunto": "Oi", "mensagem": "Oi. Escrevi um texto. Achei que podia te interessar."})

    monkeypatch.setattr(campaigns, "_generate", generate)
    cid = campaigns.create(con, "Meditação e IA", "artigo", "https://exemplo.org/a", "um texto sobre meditação")
    campaigns.suggest(con, cid)
    ana, leo = ids["Ana Lima"][1], ids["Leo Luz"][1]
    con.execute("CREATE TABLE person_story (uid TEXT, text TEXT, model TEXT, created_at INTEGER)")
    con.execute("INSERT INTO person_story VALUES (?, 'Amigas desde a faculdade de física.', 'm', 1)", (ana,))

    text = campaigns.draft(con, cid, ana)
    assert "Prezado" not in text and "ATENÇÃO" in prompts[1]          # retried once
    assert text.endswith("https://exemplo.org/a")                     # the link is never lost
    first = prompts[0]
    assert "Meditação e IA" in first and campaigns.TIER_STYLE["proximos"] in first
    assert "português do Brasil" in first and "Rafa" in first and "presente hoje" in first
    assert "você vai na meditação amanhã" in first                    # real recent messages
    assert "Amigas desde a faculdade de física." in first             # the relationship's story

    campaigns.set_draft(con, cid, leo, "o meu texto")
    n = len(prompts)
    result = campaigns.draft_all(con, cid)
    assert result == {"done": 3, "skipped": 1, "failed": 0}             # Gil, Bruno, Carla; Ana was done
    assert any("Message language: English" in p for p in prompts[n:])   # Carla writes in English
    assert con.execute("SELECT draft FROM campaign_people WHERE uid = ?", (leo,)).fetchone()[0] == "o meu texto"
    again = campaigns.draft_all(con, cid)
    assert again["done"] == 0 and again["skipped"] == result["done"] + 1   # Ana's draft too


def test_draft_checks():
    assert campaigns._problem("Oi. Escrevi um texto. Achei que ia gostar.") is None
    assert "proibida" in campaigns._problem("Prezada Ana. Escrevi um texto. Achei que ia gostar.")
    assert "emojis" in campaigns._problem("Oi! Escrevi um texto \U0001F60A. Achei que ia gostar.")
    assert "longa" in campaigns._problem(" ".join(["Uma frase."] * 9))


def test_cloud_models_are_refused():
    with pytest.raises(SystemExit):
        campaigns._generate("gemma4:31b-cloud", "s", "p")


def test_command_line_prints_only_numbers(archive, monkeypatch, capsys, tmp_path):
    con, ids, _ = archive
    con.close()
    monkeypatch.setattr(db, "DB", tmp_path / "test.db")
    body = tmp_path / "texto.md"
    body.write_text("# Meditação e IA\n\nUm texto sobre meditação e inteligência artificial.", encoding="utf-8")
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    assert campaigns.register(sub) == ["divulgar", "campanhas", "rascunhar", "substack"]
    campaigns.run(parser.parse_args(["divulgar", "--title", "Meditação e IA", "--file", str(body)]))
    campaigns.run(parser.parse_args(["campanhas"]))
    out = capsys.readouterr().out
    assert "faixas: perto hoje: 2 · reconectar: 1 · pelo tema: 2" in out
    assert not any(name.split()[0] in out for name in PEOPLE)
    assert "exemplo.com" not in out


def test_each_person_gets_the_version_in_their_language():
    from contacts.campaigns import version_for

    available = {"pt": {"title": "Voltei às cartas", "url": "https://x.substack.com/p/sai"},
                 "en": {"title": "I went back to letters", "url": "https://x.substack.com/p/left"}}
    assert version_for(available, "en", "pt")[0] == "en"
    assert version_for(available, "pt", "pt")[0] == "pt"
    assert version_for(available, "it", "pt")[0] == "en"   # a foreigner without his language: English
    assert version_for({"pt": available["pt"]}, "en", "pt")[0] == "pt"   # only one version: that one


def test_versions_are_stored_and_reach_the_draft_prompt(tmp_path, monkeypatch):
    import sqlite3

    from contacts import campaigns, db

    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA)
    cid = campaigns.create(con, "Voltei às cartas", "artigo", url="https://x/p/sai", body="texto", language="pt",
                           versions={"en": {"title": "I left", "url": "https://x/p/left"}})
    assert campaigns.versions(con, cid) == {"pt": {"title": "Voltei às cartas", "url": "https://x/p/sai"},
                                            "en": {"title": "I left", "url": "https://x/p/left"}}
    campaigns.delete(con, cid)
    assert con.execute("SELECT COUNT(*) FROM campaign_versions").fetchone()[0] == 0


# --- regressions -------------------------------------------------------------------------

def _anchor(con, ids, name):
    return con.execute("SELECT MIN(identity_id) FROM person_identities WHERE person_id = ?", (ids[name][0],)).fetchone()[0]


def _reply(text="Oi. Escrevi um texto. Achei que podia te interessar."):
    return {"assunto": "Oi", "mensagem": text}


def test_the_owner_wins_over_a_running_draft_job(archive, tmp_path, monkeypatch):
    """While the model drafts a tier, the owner keeps working on the page (another
    connection): what he writes, sends or skips is never overwritten, not even the row the
    model is writing at that very moment, and no GPU time goes to people he decided."""
    con, ids, _ = archive
    ana, gil, bruno, carla, leo = (ids[n][1] for n in ("Ana Lima", "Gil Lima", "Bruno Bragadin", "Carla Dias", "Leo Luz"))
    cid = campaigns.create(con, "Meditação e IA", "artigo", "https://exemplo.org/a", "um texto sobre meditação")
    campaigns.suggest(con, cid)
    page = sqlite3.connect(tmp_path / "test.db")
    prompts = []

    def generate(model, system, prompt, temperature=0.4):
        if not prompts:
            first = ana if "Nome da pessoa: Ana Lima" in prompt else gil
            campaigns.set_draft(page, cid, first, "escrevi eu mesmo")      # the row being written right now
            campaigns.set_draft(page, cid, bruno, "MEU TEXTO, escrito por mim")
            campaigns.set_status(page, cid, carla, "pulado")
            campaigns.set_draft(page, cid, leo, "o que mandei")
            campaigns.set_status(page, cid, leo, "enviado")
        prompts.append(prompt)
        return _reply()

    monkeypatch.setattr(campaigns, "_generate", generate)
    result = campaigns.draft_all(con, cid)
    assert result == {"done": 1, "skipped": 4, "failed": 0} and len(prompts) == 2

    def row(uid):
        return con.execute("SELECT draft, edited, status FROM campaign_people WHERE campaign_id = ? AND uid = ?",
                           (cid, uid)).fetchone()

    first = ana if "Nome da pessoa: Ana Lima" in prompts[0] else gil
    assert row(first) == ("escrevi eu mesmo", 1, "sugerido")
    assert row(bruno) == ("MEU TEXTO, escrito por mim", 1, "sugerido")
    assert row(carla) == (None, 0, "pulado")
    assert row(leo) == ("o que mandei", 1, "enviado")
    campaigns.suggest(con, cid)                                # and a re-suggest keeps them
    assert row(bruno) == ("MEU TEXTO, escrito por mim", 1, "sugerido")

    # One person's draft, asked from the card: the owner types his own before it is back.
    other = campaigns.create(con, "Outro texto", "artigo")
    campaigns.suggest(con, other)
    monkeypatch.setattr(campaigns, "_generate", lambda *a, **k: (
        campaigns.set_draft(page, other, ana, "deixa que eu escrevo"), _reply())[1])
    assert campaigns.draft(con, other, ana) == "deixa que eu escrevo"
    assert con.execute("SELECT draft, edited FROM campaign_people WHERE campaign_id = ? AND uid = ?",
                       (other, ana)).fetchone() == ("deixa que eu escrevo", 1)
    page.close()


def test_resuggest_keeps_the_models_drafts(archive, monkeypatch):
    con, ids, _ = archive
    monkeypatch.setattr(campaigns, "_generate", lambda *a, **k: _reply())
    cid = campaigns.create(con, "Meditação e IA", "artigo", "https://exemplo.org/a", "um texto sobre meditação")
    campaigns.suggest(con, cid)
    assert campaigns.draft_all(con, cid) == {"done": 5, "skipped": 0, "failed": 0}

    def drafts():
        return con.execute("SELECT COUNT(*) FROM campaign_people WHERE campaign_id = ? AND draft IS NOT NULL",
                           (cid,)).fetchone()[0]

    campaigns.suggest(con, cid)                                # same people, same data
    assert drafts() == 5
    assert campaigns.draft_all(con, cid) == {"done": 0, "skipped": 5, "failed": 0}
    # Carla moves to another tier: her draft no longer fits and is redone; the others stay.
    carla = ids["Carla Dias"][1]
    con.execute("INSERT INTO profile_overrides(anchor, closeness) VALUES (?, 4)", (_anchor(con, ids, "Carla Dias"),))
    campaigns.suggest(con, cid)
    assert rows_of(con, cid)[carla][0] == "proximos" and drafts() == 4
    assert campaigns.draft_all(con, cid) == {"done": 1, "skipped": 4, "failed": 0}


def test_each_reader_gets_only_the_link_in_their_language(archive, monkeypatch):
    con, ids, _ = archive
    pt, en = "https://x.org/pt/sai", "https://x.org/en/left"
    reply = {}

    def generate(model, system, prompt, temperature=0.4):
        link = re.search(r"Link \((?:copie exatamente|copy exactly)\): (\S+)", prompt)
        return _reply(reply["write"](link.group(1) if link else ""))

    monkeypatch.setattr(campaigns, "_generate", generate)
    cid = campaigns.create(con, "Voltei às cartas", "artigo", url=pt, body="um texto", language="pt",
                           versions={"en": {"title": "I left", "url": en}})
    campaigns.suggest(con, cid)
    carla, ana = ids["Carla Dias"][1], ids["Ana Lima"][1]      # Carla writes in English
    for write in (lambda link: f"Hi Carla. I wrote about leaving. Thought of you: {link}",   # copies it, as told
                  lambda link: "Hi Carla. I wrote about leaving. Thought of you.",          # leaves it out
                  lambda link: f"Hi Carla. I wrote about leaving: {pt}. Thought of you."):  # pastes the other one
        reply["write"] = write
        text = campaigns.draft(con, cid, carla)
        assert text.count(en) == 1 and pt not in text, text
    assert con.execute("SELECT language FROM campaign_people WHERE uid = ?", (carla,)).fetchone()[0] == "en"
    reply["write"] = lambda link: "Oi Ana. Escrevi sobre voltar às cartas. Lembrei de você."
    text = campaigns.draft(con, cid, ana)
    assert text.count(pt) == 1 and en not in text
    # A version given with a title only: its readers get the original's link.
    only_title = campaigns.create(con, "Voltei às cartas", "artigo", url=pt, language="pt", versions={"en": {"title": "I left"}})
    campaigns.suggest(con, only_title)
    reply["write"] = lambda link: "Hi Carla. I wrote about leaving. Thought of you."
    assert campaigns.draft(con, only_title, carla).count(pt) == 1


def test_the_owners_roles_replace_the_models_guesses(archive):
    con, ids, _ = archive
    iris, gil = ids["Iris Mar"][1], ids["Gil Lima"][1]
    con.executemany("INSERT INTO profile_overrides(anchor, relation, roles) VALUES (?, ?, ?)", [
        (_anchor(con, ids, "Iris Mar"), "amigo", json.dumps({"amigo": "passado"})),  # the model's past romance: "não"
        (_anchor(con, ids, "Gil Lima"), "amigo", json.dumps({"amigo": "atual"})),    # the model's family: "não"
    ])
    cid = campaigns.create(con, "Reconectar", "reconectar")
    result = campaigns.suggest(con, cid)
    got = rows_of(con, cid)
    assert iris in got and "relacionamento passado" not in result["left_out"]
    assert "amizade (passado)" in got[iris][3]
    article = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, article)
    assert gil not in rows_of(con, article)        # not family after all: a weak tie with no theme


def test_guesses_and_unproven_stories_never_reach_a_draft_as_facts(archive, monkeypatch):
    con, ids, _ = archive
    prompts = []
    monkeypatch.setattr(campaigns, "_generate", lambda m, s, p, t=0.4: prompts.append(p) or _reply())
    ana = ids["Ana Lima"][1]
    con.execute("INSERT INTO person_tags VALUES (?, 'socio', 0.55, 0.1, 'm', 'h', 0)", (_anchor(con, ids, "Ana Lima"),))
    con.execute("CREATE TABLE person_story (uid TEXT PRIMARY KEY, text TEXT NOT NULL, model TEXT NOT NULL,"
                " input_hash TEXT NOT NULL, created_at INTEGER, flags TEXT)")
    con.execute("INSERT INTO person_story VALUES (?, 'Ana foi sua namorada em 2010.', 'm', 'h', 1, ?)",
                (ana, json.dumps(["sem_prova:romance"])))
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    assert "provavelmente foi seu sócio (passado)" in rows_of(con, cid)[ana][3]   # the owner sees it is a guess
    campaigns.draft(con, cid, ana)
    assert "sócio" not in prompts[-1] and "namorada" not in prompts[-1] and "verificado" not in prompts[-1]
    assert "presente hoje" in prompts[-1]                                         # what the data shows still goes


def test_the_owners_private_notes_never_reach_a_draft(archive, monkeypatch):
    con, ids, _ = archive
    prompts = []
    monkeypatch.setattr(campaigns, "_generate", lambda m, s, p, t=0.4: prompts.append(p) or _reply())
    bruno_pid, bruno = ids["Bruno Bragadin"]
    note = "ex-sócio, saiu brigado em 2016; ainda me deve dinheiro"
    con.execute("CREATE TABLE person_story (uid TEXT PRIMARY KEY, text TEXT NOT NULL, model TEXT NOT NULL,"
                " input_hash TEXT NOT NULL, created_at INTEGER, flags TEXT)")
    con.execute("INSERT INTO person_story VALUES (?, ?, 'm', 'h', 1, '[]')",
                (bruno, "Vocês trabalharam juntos; a sociedade acabou em conflito e ele ainda te deve dinheiro."))
    con.execute("INSERT INTO profiles(anchor, model, input_hash, context, summary) VALUES (?, 'm', 'h', 'saiu brigado',"
                " 'deve dinheiro')", (_anchor(con, ids, "Bruno Bragadin"),))
    con.execute("INSERT INTO profile_overrides(anchor, note) VALUES (?, ?)", (_anchor(con, ids, "Bruno Bragadin"), note))
    cid = campaigns.create(con, "Reconectar", "reconectar")
    campaigns.suggest(con, cid)

    campaigns.draft(con, cid, bruno)                         # the note on his page ("só aparece para você")
    assert "dinheiro" not in prompts[-1] and "brigado" not in prompts[-1]
    con.execute("UPDATE profile_overrides SET note = NULL")
    card = con.execute("INSERT INTO cards(origin, source, name, note) VALUES ('agenda', 'x', 'Bruno Bragadin', ?)",
                       (note,)).lastrowid
    con.execute("INSERT INTO person_cards VALUES (?, ?)", (bruno_pid, card))
    campaigns.draft(con, cid, bruno)                         # a note on his card in the owner's address book
    assert "dinheiro" not in prompts[-1] and "brigado" not in prompts[-1]
    con.execute("DELETE FROM person_cards")
    campaigns.draft(con, cid, bruno)                         # nothing private: the story may be used
    assert "ainda te deve dinheiro" in prompts[-1]


def test_a_merge_does_not_bring_back_someone_already_contacted(archive):
    """Review says Bruno's address and Carla are one person; the rebuild keeps Carla's uid
    (she has more identities) and retires Bruno's. What was sent to him stays sent."""
    from contacts import people

    con, ids, _ = archive
    (bruno_pid, bruno), (carla_pid, carla) = ids["Bruno Bragadin"], ids["Carla Dias"]
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    campaigns.set_status(con, cid, bruno, "enviado")
    extra = db.identity_id(con, "linkedin", "carla-dias-9")
    con.execute("INSERT INTO person_identities VALUES (?, ?)", (carla_pid, extra))
    con.execute("INSERT INTO person_registry VALUES (?, ?)", (extra, carla))
    merged = {i for (i,) in con.execute("SELECT identity_id FROM person_identities WHERE person_id IN (?, ?)",
                                        (bruno_pid, carla_pid))}
    assert people.assign_uids(con, {carla_pid: merged}) == {carla_pid: carla}
    con.execute("UPDATE person_identities SET person_id = ? WHERE person_id = ?", (carla_pid, bruno_pid))
    con.execute("DELETE FROM people WHERE id = ?", (bruno_pid,))
    con.execute("DELETE FROM closeness WHERE person_id = ?", (bruno_pid,))
    con.commit()

    campaigns.suggest(con, cid)
    got = rows_of(con, cid)
    assert bruno not in got and got[carla][4] == "enviado"   # not pending again under the surviving uid
    assert all(e["person_id"] is not None for e in campaigns.entries(con, cid))   # no "(sem nome)" row
    second = campaigns.create(con, "Outro texto", "artigo")
    result = campaigns.suggest(con, second)
    assert carla not in rows_of(con, second)
    assert result["left_out"]["contatado há menos de 30 dias"] == 2                 # Fabio and the merged person


def test_consent_can_be_withdrawn_and_only_consent_is_exported(archive, monkeypatch, capsys, tmp_path):
    con, ids, _ = archive
    cid = campaigns.create(con, "Minha newsletter", "substack")
    campaigns.suggest(con, cid)
    ana, bruno, carla = (ids[n][1] for n in ("Ana Lima", "Bruno Bragadin", "Carla Dias"))
    for uid in (ana, bruno, carla):
        campaigns.set_status(con, cid, uid, "enviado")
        campaigns.set_status(con, cid, uid, "aceitou")
    campaigns.set_status(con, cid, bruno, "pulado")       # a mis-click undone by skipping
    campaigns.set_status(con, cid, carla, "enviado")      # "Desfazer" back to sent
    campaigns.withdraw_consent(con, cid, ana)             # changed her mind
    assert campaigns.substack_emails(con, cid) == ([], [])
    assert rows_of(con, cid)[ana][4] == "respondeu"
    assert con.execute("SELECT COUNT(*) FROM contact_log WHERE uid = ? AND campaign_id = ?",
                       (carla, cid)).fetchone()[0] == 1   # sent once, logged once
    campaigns.set_status(con, cid, carla, "aceitou")
    assert campaigns.substack_emails(con, cid) == (["carla@exemplo.com"], [])

    con.close()
    monkeypatch.setattr(db, "DB", tmp_path / "test.db")
    parser = argparse.ArgumentParser()
    campaigns.register(parser.add_subparsers(dest="cmd"))
    out = tmp_path / "substack.csv"
    campaigns.run(parser.parse_args(["substack", str(cid), "--out", str(out)]))
    assert out.read_text().splitlines() == ["email", "carla@exemplo.com"]
    assert "exemplo.com" not in capsys.readouterr().out    # the console shows only the count


def test_portuguese_is_not_read_as_german_or_french(tmp_path):
    elections = ("O que aprendi com os dados das eleições. Analisei os dados das últimas eleições municipais, "
                 "os mapas das regiões mais afetadas e as conclusões das análises.")
    assert campaigns.detect_language(elections) == "pt"
    assert campaigns.detect_language("O livro das coisas que mais importam") in ("pt", None)
    assert campaigns.detect_language("Das ist gut, und ich danke dir für alles, wir sehen uns") == "de"
    assert campaigns.detect_language("Merci pour tout, je suis très content, c'est vraiment bien avec vous") == "fr"
    assert campaigns.detect_language("thanks, see https://exemplo.com and www.exemplo.com.br for what you would read") == "en"
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA)
    cid = campaigns.create(con, "O livro das coisas que mais importam", "livro",
                           body="Um livro sobre o que mais importa na vida das pessoas.")
    assert campaigns.versions(con, cid).keys() == {"pt"}


def test_a_version_in_the_originals_language_is_refused():
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA)
    with pytest.raises(ValueError, match="mesma língua"):
        campaigns.create(con, "Why I went back to letters", "artigo", language="en",
                         versions={"en": {"title": "Por que voltei às cartas", "url": "https://x/pt"}})
    assert con.execute("SELECT COUNT(*) FROM campaigns").fetchone()[0] == 0   # nothing half-made


def test_tiers_are_campaign_bands_not_the_maps_circles(archive):
    con, ids, _ = archive
    hugo = ids["Hugo Paz"]
    con.execute("UPDATE closeness SET today = 10, peak = 30 WHERE person_id = ?", (hugo[0],))  # "presentes" on the map
    assert closeness.circle(10, 30) == "presentes"
    cid = campaigns.create(con, "Reconectar", "reconectar")
    campaigns.suggest(con, cid)
    assert hugo[1] not in rows_of(con, cid)        # only people in the "passado" circle are reconnected with
    labels = set(campaigns.TIER_LABEL.values())
    assert not labels & {"próximos", "presentes", "passado", "distantes"} and not labels & set(closeness.CIRCLES)


def test_linkedin_slugs_are_encoded_once():
    assert campaigns.compose_link("linkedin", "jos%c3%a9-silva-1a2b3c") == "https://www.linkedin.com/in/jos%C3%A9-silva-1a2b3c/"
    assert campaigns.compose_link("linkedin", "josé-silva") == "https://www.linkedin.com/in/jos%C3%A9-silva/"
    assert campaigns.compose_link("linkedin", "plain-slug-1") == "https://www.linkedin.com/in/plain-slug-1/"


def test_blocked_or_muted_on_twitter_is_never_suggested(archive):
    """With the default settings, an account the owner blocked or muted on Twitter is "do not contact"."""
    con, ids, _ = archive
    carla_pid, carla = ids["Carla Dias"]
    iid = db.identity_id(con, "twitter", "4242")
    con.execute("INSERT INTO person_identities VALUES (?, ?)", (carla_pid, iid))
    con.execute("INSERT INTO social_events(source, kind, ts, identity_id, direction, automated, ext_ref)"
                " VALUES ('twitter', 'mute', NULL, ?, 'out', 0, 'mute:4242')", (iid,))
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    result = campaigns.suggest(con, cid)
    assert carla not in rows_of(con, cid)
    assert result["left_out"].get("bloqueado ou silenciado no Twitter") == 1


# --- the safety rules hold whenever a row is acted on --------------------------------------

def _left(con, cid):
    """{reason: {uid}} of who the last suggestion left out."""
    return {group["reason"]: {p["uid"] for p in group["people"]} for group in campaigns.left_out_people(con, cid)}


def test_a_faded_person_whose_roles_were_never_assessed_waits_for_the_owner(archive):
    """F1: no model run (never in the top N) means a past romance is not ruled out."""
    con, ids, _ = archive
    bruno_pid, bruno = ids["Bruno Bragadin"]
    con.execute("DELETE FROM person_tags WHERE anchor = ?", (_anchor(con, ids, "Bruno Bragadin"),))
    cid = campaigns.create(con, "Reconectar", "reconectar")
    result = campaigns.suggest(con, cid)
    assert bruno not in rows_of(con, cid)
    assert result["left_out"][campaigns.UNVERIFIED] == 1 and bruno in _left(con, cid)[campaigns.UNVERIFIED]
    # A weak tie by theme is still suggested, but the owner sees the roles were not checked.
    article = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, article)
    assert campaigns.UNVERIFIED_NOTE in rows_of(con, article)[ids["Carla Dias"][1]][3]
    # One answer from the owner clears the hold.
    con.execute("INSERT INTO profile_overrides(anchor, relation, roles) VALUES (?, 'amigo', ?)",
                (_anchor(con, ids, "Bruno Bragadin"), json.dumps({"amigo": "atual"})))
    campaigns.suggest(con, cid)
    assert bruno in rows_of(con, cid)


def test_a_possible_past_romance_is_left_out_until_the_owner_says(archive):
    """F1: a romance guess below 0.5 leaves no role, but is enough to wait for the owner."""
    con, ids, _ = archive
    bruno = ids["Bruno Bragadin"][1]
    con.execute("UPDATE person_tags SET p = 0.45 WHERE anchor = ? AND tag = 'romance'", (_anchor(con, ids, "Bruno Bragadin"),))
    cid = campaigns.create(con, "Reconectar", "reconectar")
    result = campaigns.suggest(con, cid)
    assert bruno not in rows_of(con, cid)
    assert result["left_out"] == {campaigns.MAYBE_ROMANCE: 1, "relacionamento passado": 1}   # Bruno, and Iris
    assert bruno in _left(con, cid)[campaigns.MAYBE_ROMANCE]
    con.execute("INSERT INTO profile_overrides(anchor, relation, roles) VALUES (?, 'amigo', ?)",
                (_anchor(con, ids, "Bruno Bragadin"), json.dumps({"amigo": "atual"})))
    campaigns.suggest(con, cid)
    assert bruno in rows_of(con, cid)


def test_do_not_contact_cannot_be_undone_from_a_campaign_row(archive):
    """F5: 'Desfazer' on a skipped do-not-contact row would make it sendable again."""
    con, ids, _ = archive
    carla = ids["Carla Dias"][1]
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    campaigns.add_do_not_contact(con, carla)
    for status in ("sugerido", "aprovado", "enviado"):
        with pytest.raises(ValueError, match="não pode mais ser contatada"):
            campaigns.set_status(con, cid, carla, status)
    entry = next(e for e in campaigns.entries(con, cid) if e["uid"] == carla)
    assert entry["status"] == "pulado" and entry["excluded"] == "não contatar"
    campaigns.set_status(con, cid, carla, "pulado", "já marcado")   # skipping is always allowed


def test_a_reply_can_be_recorded_after_the_person_is_marked_do_not_contact(archive):
    """G1-R3: recording a reply contacts nobody, so it stays possible after a send; any
    other move, consent included, is still refused."""
    con, ids, _ = archive
    carla = ids["Carla Dias"][1]
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    campaigns.set_status(con, cid, carla, "enviado")
    campaigns.add_do_not_contact(con, carla)
    campaigns.set_status(con, cid, carla, "respondeu")
    assert rows_of(con, cid)[carla][4] == "respondeu"
    for status in ("sugerido", "aceitou"):
        with pytest.raises(ValueError, match="não pode mais ser contatada"):
            campaigns.set_status(con, cid, carla, status)


def test_the_owner_can_write_while_a_suggestion_runs(archive, tmp_path, monkeypatch):
    """G1-R1: a re-suggest holds no lock through its slow work: the owner's page (another
    connection) can mark or edit a row meanwhile, and both writes land."""
    con, ids, _ = archive
    ana, bruno = ids["Ana Lima"][1], ids["Bruno Bragadin"][1]
    earlier = campaigns.create(con, "Antes", "artigo")
    campaigns.suggest(con, earlier)
    campaigns.set_status(con, earlier, ana, "enviado")   # _unanswered has sends to look up
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    campaigns.set_draft(con, cid, bruno, "meu texto")
    campaigns.add_do_not_contact(con, bruno)              # a kept row the suggestion skips
    real, wrote = campaigns._relevance, []

    def relevance(con_, text):
        page = sqlite3.connect(tmp_path / "test.db", timeout=1)
        page.execute("UPDATE campaign_people SET note = 'da página' WHERE campaign_id = ?", (earlier,))
        page.commit()
        page.close()
        wrote.append(True)
        return real(con_, text)

    monkeypatch.setattr(campaigns, "_relevance", relevance)
    campaigns.suggest(con, cid)
    assert wrote and rows_of(con, cid)[bruno][4] == "pulado"
    assert {n for (n,) in con.execute("SELECT note FROM campaign_people WHERE campaign_id = ?", (earlier,))} == {"da página"}


def test_a_row_the_owner_kept_is_screened_again(archive, monkeypatch):
    """F5: an edited row of someone later marked as an ex is skipped on the next suggestion;
    a pending row of someone blocked gets no draft."""
    con, ids, _ = archive
    bruno, gil = ids["Bruno Bragadin"][1], ids["Gil Lima"][1]
    cid = campaigns.create(con, "Meditação e IA", "artigo", "https://exemplo.org/a")
    campaigns.suggest(con, cid)
    campaigns.set_draft(con, cid, bruno, "meu texto para ele")
    con.execute("INSERT INTO profile_overrides(anchor, relation, roles) VALUES (?, 'conjuge_ou_namoro', ?)",
                (_anchor(con, ids, "Bruno Bragadin"), json.dumps({"conjuge_ou_namoro": "passado"})))
    gil_id = _anchor(con, ids, "Gil Lima")
    con.execute("INSERT INTO social_events(source, kind, identity_id, direction) VALUES ('signal', 'block', ?, 'out')",
                (gil_id,))
    con.commit()
    prompts = []
    monkeypatch.setattr(campaigns, "_generate", lambda m, s, p, t=0.4: prompts.append(p) or _reply())
    result = campaigns.draft_all(con, cid)
    assert not any("Gil Lima" in p for p in prompts) and result["skipped"] == 1   # Gil; Bruno's own draft is his
    with pytest.raises(ValueError):
        campaigns.draft(con, cid, gil)
    out = campaigns.suggest(con, cid)
    assert out["skipped_now"] == 1   # Bruno's row: his own draft, kept, but no longer to be sent
    row = con.execute("SELECT status, note, draft FROM campaign_people WHERE campaign_id = ? AND uid = ?",
                      (cid, bruno)).fetchone()
    assert row == ("pulado", campaigns.NOTE_PAST_ROMANCE, "meu texto para ele")
    bruno_entry = next(e for e in campaigns.entries(con, cid) if e["uid"] == bruno)
    assert bruno_entry["note"] == "relacionamento passado"
    assert gil not in rows_of(con, cid)   # a pending suggestion simply goes


def test_blocks_on_any_app_count_and_a_number_that_left_signal_is_not_offered(archive):
    """F62: a block on Signal or WhatsApp is at least as strong as one on Twitter; Signal is
    not proposed for an account that is no longer on it."""
    con, ids, _ = archive
    carla = ids["Carla Dias"][1]
    con.execute("INSERT INTO social_events(source, kind, identity_id, direction) VALUES ('whatsapp', 'block', ?, 'out')",
                (_anchor(con, ids, "Carla Dias"),))
    ana_phone = db.identity_id(con, "phone", "+5511990000002")
    ana_signal = db.identity_id(con, "signal", "11111111-2222-3333-4444-555555555555")
    card = con.execute("SELECT card_id FROM card_identities WHERE identity_id = ?", (ana_phone,)).fetchone()[0]
    con.execute("INSERT INTO card_identities VALUES (?, ?, 'signal', '')", (card, ana_signal))   # one Signal account
    con.execute("INSERT INTO social_events(source, kind, identity_id, direction) VALUES ('signal', 'not_registered', ?, 'in')",
                (ana_phone,))
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    result = campaigns.suggest(con, cid)
    got = rows_of(con, cid)
    assert carla not in got and result["left_out"]["bloqueado ou silenciado no WhatsApp"] == 1
    assert got[ids["Ana Lima"][1]][:3] == ("proximos", "email", "ana@exemplo.com")   # her card's account left Signal


def test_a_shared_landline_speaks_for_both_until_one_has_a_word_of_their_own(archive):
    """F7: a family landline is the smallest identity of the ex and of her mother. The owner's
    'past romance' sits on it: whatever the order of the two, neither is suggested; a verdict
    on the mother's own identity then speaks for her alone."""
    con, ids, _ = archive
    for order in (("Olga Ex", "Rosa Mae"), ("Rosa Mae", "Olga Ex")):
        con.execute("DELETE FROM profile_overrides")
        people = {}
        for n, name in enumerate(order):
            pid = 200 + n + (10 if order[0] == "Rosa Mae" else 0)
            people[name] = (pid, f"s{pid}")
            con.execute("INSERT INTO people(id, uid, name) VALUES (?, ?, ?)", (pid, f"s{pid}", name))
            con.execute("INSERT INTO closeness VALUES (?, 2, 60, '2005-01', '2007-01', '2000-01-01', '2010-01-01', 500)",
                        (pid,))
        line = 1000 + (10 if order[0] == "Rosa Mae" else 0)
        con.execute("INSERT INTO identities(id, kind, value) VALUES (?, 'phone', ?)", (-line, f"+55113333{line}"))
        for name, (pid, uid) in people.items():
            con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, -line))
            own = db.identity_id(con, "email", f"{name.split()[0].lower()}{line}@exemplo.com")
            con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, own))
            con.execute("INSERT INTO email_status VALUES (?, 'valid')", (f"{name.split()[0].lower()}{line}@exemplo.com",))
            con.execute("INSERT INTO person_tags VALUES (?, 'romance', 0.05, NULL, 'm', 'h', 0)", (own,))
        con.execute("INSERT INTO profile_overrides(anchor, relation, roles) VALUES (?, 'conjuge_ou_namoro', ?)",
                    (-line, json.dumps({"conjuge_ou_namoro": "passado"})))
        cid = campaigns.create(con, "Reconectar", "reconectar")
        campaigns.suggest(con, cid)
        got = rows_of(con, cid)
        olga, rosa = people["Olga Ex"][1], people["Rosa Mae"][1]
        assert olga not in got and rosa not in got, order
        # The mother's own word, on the identity only she holds.
        mother_own = con.execute("SELECT MAX(identity_id) FROM person_identities WHERE person_id = ?",
                                 (people["Rosa Mae"][0],)).fetchone()[0]
        con.execute("INSERT INTO profile_overrides(anchor, relation, roles) VALUES (?, 'amigo', ?)",
                    (mother_own, json.dumps({"amigo": "atual"})))
        campaigns.suggest(con, cid)
        got = rows_of(con, cid)
        assert rosa in got and olga not in got, order
        for pid, _ in people.values():
            con.execute("DELETE FROM people WHERE id = ?", (pid,))
            con.execute("DELETE FROM person_identities WHERE person_id = ?", (pid,))
            con.execute("DELETE FROM closeness WHERE person_id = ?", (pid,))


def test_a_company_verdict_on_a_shared_identity_yields_to_ones_own(archive):
    """F7: person_org on a shared number counts for every holder, unless the holder's own
    identity was judged a person."""
    con, ids, _ = archive
    shared = db.identity_id(con, "phone", "+551144445555")
    for name in ("Carla Dias", "Hugo Paz"):
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (ids[name][0], shared))
    con.execute("INSERT INTO person_org VALUES (?, 0.9, 'm', 0)", (shared,))
    assert {ids["Carla Dias"][0], ids["Hugo Paz"][0]} <= set(campaigns.excluded_people(con))
    con.execute("INSERT INTO person_org VALUES (?, 0.1, 'm', 0)", (_anchor(con, ids, "Carla Dias"),))
    out = campaigns.excluded_people(con)
    assert ids["Carla Dias"][0] not in out and out[ids["Hugo Paz"][0]] == campaigns.NOT_PERSON


def test_do_not_contact_from_an_old_link_marks_the_person_it_belongs_to(archive):
    """F9: a uid a merge absorbed (a bookmark, a tab left open) still reaches the person."""
    from contacts.web import campaigns_api

    con, ids, _ = archive
    carla_pid, carla = ids["Carla Dias"]
    con.execute("CREATE TABLE IF NOT EXISTS uid_alias (old_uid TEXT PRIMARY KEY, uid TEXT NOT NULL)")
    con.execute("INSERT INTO uid_alias VALUES ('pvelho', ?)", (carla,))
    con.commit()
    on = campaigns_api.post_dnc(con, {}, {"value": True}, "pvelho")
    assert on["dnc"] is True and on["undo"][0]["uid"] == carla
    assert carla_pid in {p for p, why in campaigns.excluded_people(con).items() if why == "não contatar"}
    off = campaigns_api.post_dnc(con, {}, {"value": False}, "pvelho")
    assert off["dnc"] is False and off["undo"][0]["uid"] == carla and off["undo"][0]["rows"]
    from contacts.web import actions
    with pytest.raises(actions.NotFound):
        campaigns_api.post_dnc(con, {}, {"value": True}, "pninguem")


# --- consent is the person's ---------------------------------------------------------------

def test_consent_withdrawn_in_one_campaign_is_withdrawn_in_all(archive):
    """F4: accepted in A and B, withdrawn in B: no export of either has the address."""
    con, ids, _ = archive
    carla = ids["Carla Dias"][1]
    a, b = (campaigns.create(con, title, "substack") for title in ("Convite A", "Convite B"))
    for cid in (a, b):
        campaigns.suggest(con, cid) if cid == a else None
    campaigns.set_status(con, a, carla, "aceitou")
    con.execute("INSERT INTO campaign_people(campaign_id, uid, tier, score, reasons, channel, address, status, accepted)"
                " VALUES (?, ?, 'relevantes', 1, '[]', 'email', 'carla@exemplo.com', 'aceitou', 1)", (b, carla))
    assert campaigns.substack_emails(con, a)[0] == ["carla@exemplo.com"] == campaigns.substack_emails(con)[0]
    campaigns.withdraw_consent(con, b, carla)
    assert campaigns.substack_emails(con, a) == ([], []) and campaigns.substack_emails(con) == ([], [])
    assert campaigns.accepted_people(con) == 0


def test_the_export_takes_the_address_given_and_never_guesses(archive):
    """F4: the address the person gave wins; a LinkedIn-only acceptor and one whose only
    e-mail shows no sign of life are listed as left out, not exported."""
    con, ids, _ = archive
    ana, leo, bruno = ids["Ana Lima"][1], ids["Leo Luz"][1], ids["Bruno Bragadin"][1]
    cid = campaigns.create(con, "Minha newsletter", "substack")
    campaigns.suggest(con, cid)
    con.execute("INSERT OR IGNORE INTO campaign_people(campaign_id, uid, tier, score, reasons, channel, address)"
                " VALUES (?, ?, 'relevantes', 1, '[]', 'linkedin', 'leo-luz-123')", (cid, leo))
    for uid in (ana, leo):
        campaigns.set_status(con, cid, uid, "enviado")
        campaigns.set_status(con, cid, uid, "aceitou")
    emails, skipped = campaigns.substack_emails(con, cid)
    assert emails == [] and dict(skipped) == {ana: campaigns.UNCONFIRMED, leo: campaigns.UNCONFIRMED}  # Ana: Signal, e-mail unknown
    with pytest.raises(ValueError):
        campaigns.set_subscribe_email(con, cid, ana, "sem-arroba")
    campaigns.set_subscribe_email(con, cid, leo, "Leo.Novo@Exemplo.com")
    con.execute("INSERT INTO email_status VALUES ('ana@exemplo.com', 'stale')")
    emails, skipped = campaigns.substack_emails(con, cid)
    assert emails == ["leo.novo@exemplo.com"] and dict(skipped) == {ana: campaigns.UNCONFIRMED}
    # Who accepted is not invited to the newsletter again.
    again = campaigns.create(con, "Minha newsletter, de novo", "substack")
    result = campaigns.suggest(con, again)
    assert ana not in rows_of(con, again) and result["left_out"][campaigns.CONSENTED] >= 1
    assert bruno in rows_of(con, again)


def test_a_split_brings_back_what_a_merge_moved(archive):
    """F27: Ana accepted on Signal; Review joined her with Carla and later split them. Her
    consent and her contact log come back to her, and Carla's own row comes back too."""
    from contacts import people

    con, ids, _ = archive
    (ana_pid, ana), (carla_pid, carla) = ids["Ana Lima"], ids["Carla Dias"]
    cid = campaigns.create(con, "Minha newsletter", "substack")
    campaigns.suggest(con, cid)
    campaigns.set_status(con, cid, ana, "enviado")
    campaigns.set_status(con, cid, ana, "aceitou")
    con.execute("INSERT INTO email_status VALUES ('ana@exemplo.com', 'active')")
    ana_ids = {i for (i,) in con.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (ana_pid,))}
    carla_ids = {i for (i,) in con.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (carla_pid,))}
    for n in range(4):   # Carla has more identities: her uid survives the merge
        extra = db.identity_id(con, "linkedin", f"carla-dias-{n}")
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (carla_pid, extra))
        con.execute("INSERT INTO person_registry VALUES (?, ?)", (extra, carla))
        carla_ids.add(extra)
    con.commit()

    assert people.assign_uids(con, {carla_pid: ana_ids | carla_ids}) == {carla_pid: carla}
    con.execute("UPDATE person_identities SET person_id = ? WHERE person_id = ?", (carla_pid, ana_pid))
    con.execute("DELETE FROM people WHERE id = ?", (ana_pid,))
    con.commit()
    campaigns.ensure_schema(con)
    got = rows_of(con, cid)
    assert ana not in got and got[carla][4] == "aceitou"
    assert con.execute("SELECT COUNT(*) FROM contact_log WHERE uid = ?", (carla,)).fetchone()[0] == 1

    # The owner splits them again.
    assert people.assign_uids(con, {carla_pid: carla_ids, ana_pid: ana_ids}) == {carla_pid: carla, ana_pid: ana}
    con.execute("INSERT INTO people(id, uid, name) VALUES (?, ?, 'Ana Lima')", (ana_pid, ana))
    con.executemany("UPDATE person_identities SET person_id = ? WHERE identity_id = ?", [(ana_pid, i) for i in ana_ids])
    con.commit()
    campaigns.ensure_schema(con)
    got = rows_of(con, cid)
    assert got[ana][4] == "aceitou" and got[carla][4] == "sugerido"
    assert con.execute("SELECT uid FROM contact_log WHERE campaign_id = ?", (cid,)).fetchall() == [(ana,)]
    assert campaigns.substack_emails(con, cid) == (["ana@exemplo.com"], [])
    again = campaigns.create(con, "Minha newsletter, de novo", "substack")
    campaigns.suggest(con, again)
    assert ana not in rows_of(con, again)   # she already said yes


# --- pacing ---------------------------------------------------------------------------------

def test_two_unanswered_campaign_messages_are_enough(archive):
    """F24: a weak tie who left two campaign messages unanswered gets no third."""
    con, ids, _ = archive
    carla = ids["Carla Dias"][1]
    for n in range(3):
        cid = campaigns.create(con, f"Texto {n}", "artigo")
        campaigns.suggest(con, cid)
        got = rows_of(con, cid)
        if n == 2:
            assert carla not in got and carla in _left(con, cid)[campaigns.UNANSWERED]
            break
        assert carla in got
        if n == 1:
            assert campaigns.ONE_UNANSWERED in got[carla][3]
        campaigns.set_status(con, cid, carla, "enviado")
        old = NOW - (60 + 40 * n) * DAY      # long enough ago: the month's rest is over
        con.execute("UPDATE contact_log SET ts = ? WHERE campaign_id = ?", (old, cid))
        con.execute("UPDATE campaign_people SET updated_at = ? WHERE campaign_id = ?", (old, cid))
    # She wrote back after the sends: none of them is unanswered any more.
    con.execute("UPDATE people SET chat_last_ts = ? WHERE uid = ?", (NOW - DAY, carla))
    campaigns.suggest(con, cid)
    assert carla in rows_of(con, cid)


def test_a_message_from_another_campaign_this_month_shows_on_the_card(archive):
    """F28: the same person in two campaigns; sent in A, B's card says so."""
    con, ids, _ = archive
    carla, ana = ids["Carla Dias"][1], ids["Ana Lima"][1]
    a, b = campaigns.create(con, "Texto A", "artigo"), campaigns.create(con, "Texto B", "artigo")
    campaigns.suggest(con, a)
    campaigns.suggest(con, b)
    campaigns.set_status(con, a, carla, "enviado")
    campaigns.set_status(con, a, ana, "enviado")
    cards = {e["uid"]: e for e in campaigns.entries(con, b)}
    assert cards[carla]["recent"]["campaign"] == "Texto A" and cards[carla]["exempt"] is False
    assert cards[ana]["recent"] and cards[ana]["exempt"] is True    # very present today
    assert not any(e["recent"] for e in campaigns.entries(con, a))  # its own sends are not "another campaign"
    assert campaigns.sent_today(con) == 1                           # Carla by e-mail; Ana on Signal


def test_close_people_with_only_a_phone_get_sms_and_who_is_left_out_is_kept(archive):
    """F25: someone close reachable only by phone gets SMS/iMessage instead of dropping out;
    who was left out, and why (the tier caps too), is kept for the page."""
    con, ids, _ = archive
    eva = ids["Eva Nunes"][1]
    con.execute("INSERT INTO profile_overrides(anchor, closeness) VALUES (?, 5)", (_anchor(con, ids, "Eva Nunes"),))
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    entry = next(e for e in campaigns.entries(con, cid) if e["uid"] == eva)
    assert (entry["tier"], entry["channel"], entry["address"]) == ("proximos", "sms", "+5511990000007")
    campaigns.set_draft(con, cid, eva, "Oi Eva, tudo bem?")
    entry = next(e for e in campaigns.entries(con, cid) if e["uid"] == eva)
    assert entry["link"] == "sms:+5511990000007?body=Oi%20Eva%2C%20tudo%20bem%3F"
    left = _left(con, cid)
    assert left["não contatar"] == {ids["Davi Corvelo"][1]} and left["sem canal que funcione"] == {ids["Joana Sol"][1]}
    capped = campaigns.create(con, "Outro", "artigo")
    result = campaigns.suggest(con, capped, caps={"proximos": 1})
    assert result["over_cap"] == {"proximos": 2} and len(_left(con, capped)[campaigns.OVER_CAP]) == 2


def test_the_owner_includes_a_person_himself(archive):
    """F26: an ex who is a friend today can be included by hand, and stays on a re-suggest;
    someone marked "não contatar" cannot."""
    con, ids, _ = archive
    iris, davi = ids["Iris Mar"][1], ids["Davi Corvelo"][1]
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    def left_out(): return {p["uid"] for g in campaigns.left_out_people(con, cid) for p in g["people"]}
    assert iris in left_out()
    entry = campaigns.include(con, cid, iris)
    assert (entry["status"], entry["tier"], entry["channel"], entry["excluded"]) == ("aprovado", "proximos", "email", None)
    assert entry["reasons"] == [campaigns.INCLUDED]
    assert iris not in left_out()   # not listed both in the campaign and under "De fora"
    campaigns.suggest(con, cid)
    assert rows_of(con, cid)[iris][4] == "aprovado"
    campaigns.set_status(con, cid, iris, "enviado")
    with pytest.raises(ValueError, match="não contatar"):
        campaigns.include(con, cid, davi)
    with pytest.raises(KeyError):
        campaigns.include(con, cid, "pninguem")
    # The page's route: the same rules, as HTTP answers.
    from contacts.web import actions, campaigns_api
    with pytest.raises(actions.BadRequest):
        campaigns_api.post_include(con, {}, {"uid": davi}, str(cid))
    assert campaigns_api.post_include(con, {}, {"uid": ids["Hugo Paz"][1]}, str(cid))["status"] == "aprovado"


# --- what reaches a draft ---------------------------------------------------------------------

def test_drafts_see_the_recent_correspondence_and_no_cue_passages(archive, monkeypatch):
    """F12: twenty years of messages: the draft's sample comes from the last years, and the
    passages picked for romance or money cues never reach it."""
    con, ids, _ = archive
    ana = ids["Ana Lima"][1]
    history = []
    for year in range(2004, 2027):
        for half in (1, 7):
            ts = int(time.mktime((year, half, 1, 12, 0, 0, 0, 0, -1)))
            history.append((ts, f"[{year}-{half:02d}-01 e-mail] CONTATO: ano{year} conversa sobre projetos " + "x" * 400))
        if year in (2012, 2025):
            ts = int(time.mktime((year, 9, 1, 12, 0, 0, 0, 0, -1)))
            history.append((ts, f"[{year}-09-01 e-mail] CONTATO: te amo, a fatura venceu " + "x" * 400))
    history.sort()
    monkeypatch.setattr(classify, "snippets", lambda con_, pid, snippet_chars=None: list(history))
    prompts = []
    monkeypatch.setattr(campaigns, "_generate", lambda m, s, p, t=0.4: prompts.append(p) or _reply())
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    campaigns.draft(con, cid, ana)
    prompt = prompts[-1]
    assert "TRECHOS QUE PODEM INDICAR" not in prompt and campaigns.EVIDENCE_HEAD in prompt
    assert "te amo" not in prompt and "fatura" not in prompt
    years = {int(y) for y in re.findall(r"ano(\d{4})", prompt)}
    assert 2026 in years and min(years) >= 2010


def test_drafts_get_no_hedged_guess_no_profile_summary_and_no_theme_label(archive, monkeypatch):
    """F12, F54, F56: a story's 'provavelmente' sentence, the old profile summary and an
    intimate theme label stay on the owner's screen."""
    con, ids, _ = archive
    carla = ids["Carla Dias"][1]
    prompts = []
    monkeypatch.setattr(campaigns, "_generate", lambda m, s, p, t=0.4: prompts.append((s, p)) or _reply())
    con.execute("INSERT INTO profiles(anchor, model, input_hash, context, summary) VALUES (?, 'm', 'h', 'prima dela',"
                " 'provavelmente sócia')", (_anchor(con, ids, "Carla Dias"),))
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    assert any(r.startswith("vocês conversaram sobre meditação") for r in rows_of(con, cid)[carla][3])
    campaigns.draft(con, cid, carla)
    system, prompt = prompts[-1]
    assert "prima" not in prompt and "sócia" not in prompt                         # no profile fallback
    assert "conversaram sobre meditação" not in prompt and "topics close to this" in prompt
    assert "mental health" in system and "grief" in system                         # Carla's draft uses EN prompt
    # A Portuguese contact still gets the exact PT system prompt and PT topic phrasing.
    ana = ids["Ana Lima"][1]
    campaigns.draft(con, cid, ana)
    pt_system, _ = prompts[-1]
    assert "saúde mental" in pt_system and "luto" in pt_system
    con.execute("CREATE TABLE person_story (uid TEXT PRIMARY KEY, text TEXT NOT NULL, model TEXT NOT NULL,"
                " input_hash TEXT NOT NULL, created_at INTEGER, flags TEXT)")
    con.execute("INSERT INTO person_story VALUES (?, ?, 'm', 'h', 1, '[]')",
                (carla, "Vocês se conheceram numa palestra em 2023. Ela provavelmente foi sua sócia. Falam de livros."))
    campaigns.draft(con, cid, carla)
    _, prompt = prompts[-1]
    assert "palestra em 2023" in prompt and "Falam de livros" in prompt and "sócia" not in prompt


def test_campaign_reasons_only_for_the_owner_never_reach_a_draft(archive, monkeypatch):
    con, ids, _ = archive
    carla = ids["Carla Dias"][1]
    con.execute("DELETE FROM person_tags")   # nobody's roles assessed: Carla's card says so
    prompts = []
    monkeypatch.setattr(campaigns, "_generate", lambda m, s, p, t=0.4: prompts.append(p) or _reply())
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    assert campaigns.UNVERIFIED_NOTE in rows_of(con, cid)[carla][3]
    campaigns.draft(con, cid, carla)
    assert campaigns.UNVERIFIED_NOTE not in prompts[-1]


# --- theme matching while the embedding model changes ----------------------------------------

def _units(con, ids, names, thread_source="telegram", extra_null=0):
    con.executescript("""CREATE TABLE IF NOT EXISTS units (id INTEGER PRIMARY KEY, kind TEXT, key TEXT, message_id INTEGER,
                         thread_id INTEGER, ts INTEGER, from_me INTEGER, n_chars INTEGER, text_hash TEXT, vector BLOB)""")
    for name in names:
        iid = _anchor(con, ids, name)
        thread = con.execute("INSERT INTO chat_threads(source, is_group) VALUES (?, 0)", (thread_source,)).lastrowid
        con.execute("INSERT INTO chat_members VALUES (?, ?)", (thread, iid))
        for n in range(3):
            v = (np.eye(512)[0] if name == "Carla Dias" else np.eye(512)[5]).astype(np.float16)
            con.execute("INSERT INTO units(kind, key, thread_id, ts, vector) VALUES ('chat_day', ?, ?, ?, ?)",
                        (f"chat:{thread}:{n}", thread, Y2019 + n, v.tobytes()))
    for n in range(extra_null):
        con.execute("INSERT INTO units(kind, key, ts, vector) VALUES ('email', ?, ?, NULL)", (f"x{n}", Y2019))


def test_themes_fitted_on_another_model_are_not_used(archive):
    """F23: topics fitted before the embedding switch: the message vectors are used, the method
    says so, and a half-embedded archive is reported as such."""
    con, ids, calls = archive
    _units(con, ids, ("Carla Dias", "Hugo Paz"), extra_null=4)
    db.set_meta(con, "topics_fit_space", "jina-embeddings-v5|x|512")
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    result = campaigns.suggest(con, cid)
    assert not calls                                    # topics.match never asked
    assert result["topics_stale"] is True and result["method"].startswith(campaigns.METHOD_STALE)
    assert result["coverage"] == 0.6 and result["method"].endswith("(60% prontos)")
    assert rows_of(con, cid)[ids["Carla Dias"][1]][0] == "relevantes"
    db.set_meta(con, "embed_space", "jina|x|512")        # message vectors of another model: nothing to compare
    assert campaigns.suggest(con, cid)["method"].startswith(campaigns.METHOD_NONE)


def test_a_shared_number_chat_counts_for_one_person_only(archive):
    """F14: the chat on a number two people hold counts for the one interactions.chat_pairs picks."""
    con, ids, _ = archive
    carla_pid, hugo_pid = ids["Carla Dias"][0], ids["Hugo Paz"][0]
    shared = db.identity_id(con, "phone", "+5511955554444")
    for pid in (carla_pid, hugo_pid):
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, shared))
    con.executescript("""CREATE TABLE units (id INTEGER PRIMARY KEY, kind TEXT, key TEXT, message_id INTEGER,
                         thread_id INTEGER, ts INTEGER, from_me INTEGER, n_chars INTEGER, text_hash TEXT, vector BLOB)""")
    thread = con.execute("INSERT INTO chat_threads(source, is_group) VALUES ('signal', 0)").lastrowid
    con.execute("INSERT INTO chat_members VALUES (?, ?)", (thread, shared))
    v = np.eye(512)[0].astype(np.float16)
    con.execute("INSERT INTO units(kind, key, thread_id, ts, vector) VALUES ('chat_day', 'c', ?, ?, ?)",
                (thread, Y2019, v.tobytes()))
    found = campaigns._units_match(con, np.eye(512, dtype=np.float32)[0])
    assert len(found) == 1 and set(found) <= {carla_pid, hugo_pid}


# --- the campaign card -------------------------------------------------------------------------

def test_the_subject_is_the_title_of_the_persons_version(archive):
    """F29: an owner-written draft with no subject and no language recorded: both the e-mail
    link and Gmail carry the Portuguese title, not the English one."""
    from contacts.web import campaigns_api

    con, ids, _ = archive
    bruno = ids["Bruno Bragadin"][1]
    assert campaigns.version_for({"pt": {}, "en": {}}, None, "pt")[0] == "pt"
    cid = campaigns.create(con, "Voltei às cartas", "artigo", url="https://x.org/pt", language="pt",
                           versions={"en": {"title": "I left", "url": "https://x.org/en"}})
    campaigns.suggest(con, cid)
    assert con.execute("SELECT language FROM campaign_people WHERE uid = ?", (bruno,)).fetchone()[0] == "pt"
    con.execute("UPDATE campaign_people SET language = NULL WHERE uid = ?", (bruno,))   # a row from before
    campaigns.set_draft(con, cid, bruno, "Oi Bruno, escrevi sobre voltar às cartas. Lembrei de você.", "")
    page = next(e for e in campaigns_api.get_campaign(con, {}, {}, str(cid))["people"] if e["uid"] == bruno)
    assert "subject=Voltei%20%C3%A0s%20cartas" in page["link"] and "su=Voltei%20%C3%A0s%20cartas" in page["gmail"]
    assert page["subject_fallback"] == "Voltei às cartas" and page["version"] == "pt"
    assert page["version_url"] == "https://x.org/pt"


def test_the_card_shows_the_email_status_and_a_weak_join(archive):
    """F30, F57: the e-mail's status where he sends, and a join on weak evidence."""
    con, ids, _ = archive
    carla, bruno = ids["Carla Dias"][1], ids["Bruno Bragadin"][1]
    con.execute("UPDATE people SET merged_by = 'name' WHERE uid = ?", (carla,))
    con.execute("UPDATE people SET merged_by = 'card' WHERE uid = ?", (bruno,))
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    cards = {e["uid"]: e for e in campaigns.entries(con, cid)}
    assert cards[carla]["email_status"] == "valid" and cards[carla]["weak_join"] is True
    assert cards[bruno]["email_status"] == "unknown" and cards[bruno]["weak_join"] is False


def test_a_weak_tie_is_not_written_to_at_an_address_with_no_sign_of_life(archive):
    """F30: in the theme band an e-mail counts only when active or valid."""
    con, ids, _ = archive
    carla = ids["Carla Dias"][1]
    con.execute("UPDATE email_status SET status = 'stale' WHERE email = 'carla@exemplo.com'")
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    result = campaigns.suggest(con, cid)
    assert carla not in rows_of(con, cid)
    assert result["left_out"][campaigns.NO_PROOF] == 1 and _left(con, cid)[campaigns.NO_PROOF] == {carla}


def test_someone_who_never_wrote_back_is_left_out_unless_the_owner_says(archive):
    """F55: the owner wrote, the person never answered: not suggested, unless he gave them a
    closeness or roles."""
    con, ids, _ = archive
    leo = ids["Leo Luz"][1]
    con.execute("UPDATE people SET n_out = 3, n_in_personal = 0, chat_in = 0 WHERE uid = ?", (leo,))
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    result = campaigns.suggest(con, cid)
    assert leo not in rows_of(con, cid) and result["left_out"][campaigns.NEVER_REPLIED] == 1
    con.execute("INSERT INTO profile_overrides(anchor, closeness) VALUES (?, 2)", (_anchor(con, ids, "Leo Luz"),))
    campaigns.suggest(con, cid)
    assert leo in rows_of(con, cid)


def test_a_skip_keeps_its_reason_and_the_command_line_counts_them(archive, monkeypatch, capsys, tmp_path):
    """F59: why the owner skipped someone is kept; the console shows counts, never what he typed."""
    from contacts.web import actions, campaigns_api

    con, ids, _ = archive
    carla, leo, bruno = ids["Carla Dias"][1], ids["Leo Luz"][1], ids["Bruno Bragadin"][1]
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    entry = campaigns_api.post_campaign_person(con, {}, {"status": "pulado", "note": "não conheço mais"}, str(cid), carla)
    assert entry["status"] == "pulado" and entry["note"] == "não conheço mais"
    campaigns_api.post_campaign_person(con, {}, {"status": "pulado", "note": "Leo Segredo Particular"}, str(cid), leo)
    campaigns_api.post_campaign_person(con, {}, {"status": "pulado"}, str(cid), bruno)
    with pytest.raises(actions.BadRequest):
        campaigns_api.post_campaign_person(con, {}, {"status": "pulado", "note": "x" * 301}, str(cid), bruno)
    listed = next(c for c in campaigns.list_campaigns(con) if c["id"] == cid)
    assert listed["skipped_by"] == {"não conheço mais": 1, "outro motivo": 1, "sem motivo": 1}
    assert campaigns.set_status(con, cid, carla, "sugerido") is None   # undone: the reason goes with it
    assert con.execute("SELECT note FROM campaign_people WHERE uid = ?", (carla,)).fetchone()[0] is None
    con.close()
    monkeypatch.setattr(db, "DB", tmp_path / "test.db")
    parser = argparse.ArgumentParser()
    campaigns.register(parser.add_subparsers(dest="cmd"))
    campaigns.run(parser.parse_args(["campanhas"]))
    out = capsys.readouterr().out
    assert "pulados: 1 outro motivo · 1 sem motivo" in out and "Segredo" not in out


def test_the_substack_file_goes_under_data_by_default(archive, monkeypatch, capsys, tmp_path):
    """F51: no --out: the file goes to data/ (gitignored), named after the campaign."""
    from contacts import paths

    con, ids, _ = archive
    carla, leo = ids["Carla Dias"][1], ids["Leo Luz"][1]
    cid = campaigns.create(con, "Minha newsletter", "substack")
    campaigns.suggest(con, cid)
    campaigns.set_status(con, cid, carla, "aceitou")
    campaigns.set_status(con, cid, leo, "aceitou")       # LinkedIn only: no e-mail to export
    con.close()
    root = tmp_path / "raiz"
    monkeypatch.setattr(paths, "DATA", root / "data")
    monkeypatch.setattr(db, "DB", tmp_path / "test.db")
    monkeypatch.chdir(tmp_path)
    parser = argparse.ArgumentParser()
    campaigns.register(parser.add_subparsers(dest="cmd"))
    campaigns.run(parser.parse_args(["substack", str(cid)]))
    written = root / "data" / f"substack-campanha-{cid}.csv"
    assert written.read_text().splitlines() == ["email", "carla@exemplo.com"]
    assert not (tmp_path / "substack.csv").exists()
    campaigns.run(parser.parse_args(["substack"]))          # everyone who accepted, in any campaign
    assert (root / "data" / "substack-todos.csv").read_text().splitlines() == ["email", "carla@exemplo.com"]
    out = capsys.readouterr().out
    assert "1 sem e-mail confirmado" in out and "exemplo.com" not in out
    assert "*.csv" in (Path(__file__).parents[1] / ".gitignore").read_text().split()


def test_a_piece_is_read_from_its_link_and_logged_first(tmp_path, monkeypatch):
    from contacts import article, enrich
    page = """<html lang="pt-BR"><head><meta property="og:title" content="Por que voltei às cartas">
      <meta property="og:site_name" content="Meu Substack"><title>x</title></head><body><nav>menu</nav>
      <article><h1>Por que voltei às cartas</h1><p>Durante anos eu achei que cartas eram coisa do passado, mas isso
      mudou quando percebi que as conversas que importam acontecem em outro lugar.</p>
      <p>Hoje escrevo para quem quer ler, e respondo a cada um.</p></article><footer>rodapé</footer></body></html>"""
    found = article.extract(page, "https://exemplo.substack.com/p/cartas")
    assert found["title"] == "Por que voltei às cartas" and found["language"] == "pt"
    assert "conversas que importam" in found["text"] and "menu" not in found["text"] and "rodapé" not in found["text"]

    con = sqlite3.connect(tmp_path / "a.db")
    enrich.ensure_schema(con)
    seen = []
    monkeypatch.setattr(article, "_public", lambda url: None)   # no DNS in tests
    got = article.read(con, "https://exemplo.substack.com/p/cartas",
                       fetch=lambda url: seen.append(con.execute("SELECT COUNT(*) FROM outbound_log").fetchone()[0])
                       or (200, page.encode(), "utf-8"))
    assert seen == [1] and got["site"] == "Meu Substack"   # logged before it left
    row = con.execute("SELECT provider, status FROM outbound_log").fetchone()
    assert row == ("artigo", "200")
    assert "substack" not in con.execute("SELECT what FROM outbound_log").fetchone()[0]


def test_a_youtube_link_gives_the_whole_description():
    from contacts import article
    page = ('<html><head><meta property="og:title" content="Meditação e IA"><meta property="og:description" '
            'content="curta"></head><body><script>var x = {"shortDescription":"Uma conversa longa sobre meditação,'
            ' atenção e inteligência artificial.\\nCom capítulos."};</script></body></html>')
    found = article.extract(page, "https://www.youtube.com/watch?v=abc")
    assert found["text"].startswith("Uma conversa longa") and "\n" in found["text"]


def test_reading_a_link_keeps_comments_out_reads_youtube_text_and_refuses_private_hops():
    import urllib.request
    from contacts import article
    page = ('<html><body><div class="post"><div class="body markup"><p>' + "Texto do artigo com conteúdo real. " * 20
            + '</p></div><div class="comments"><p>COMENTARIO DE LEITOR</p></div></div></body></html>')
    assert "COMENTARIO" not in article.extract(page, "https://x.substack.com/p/a")["text"]
    yt = ('<html lang="pt-BR"><head><meta property="og:title" content="T"></head><body><script>{"shortDescription":'
          '"This is a long talk about attention and the mind, with the people who build these tools and what they think."}'
          '</script></body></html>')
    assert article.extract(yt, "https://www.youtube.com/watch?v=x")["language"] == "en"
    handler = article._PublicOnly()
    req = urllib.request.Request("https://example.org/a")
    with pytest.raises(ValueError):
        handler.redirect_request(req, None, 302, "Found", {}, "http://127.0.0.1:11434/api/tags")


# --- the user's settings change the rules (settings.py) ------------------------------------

def test_with_blocks_not_counted_as_do_not_contact_a_muted_person_is_suggested(archive):
    con, ids, _ = archive
    carla_pid, carla = ids["Carla Dias"]
    iid = db.identity_id(con, "twitter", "4242")
    con.execute("INSERT INTO person_identities VALUES (?, ?)", (carla_pid, iid))
    con.execute("INSERT INTO social_events(source, kind, ts, identity_id, direction, automated, ext_ref)"
                " VALUES ('twitter', 'mute', NULL, ?, 'out', 0, 'mute:4242')", (iid,))
    settings.save({"blocked_as_do_not_contact": False})
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    result = campaigns.suggest(con, cid)
    assert carla in rows_of(con, cid) and "bloqueado ou silenciado no Twitter" not in result["left_out"]
    assert carla_pid not in campaigns.excluded_people(con)
    settings.save({"blocked_as_do_not_contact": True})      # back on: out again, on the next action
    assert campaigns.excluded_people(con)[carla_pid] == "bloqueado ou silenciado no Twitter"


def test_with_past_romances_allowed_they_are_suggested_like_anyone(archive):
    con, ids, _ = archive
    iris_pid, iris = ids["Iris Mar"]
    bruno = ids["Bruno Bragadin"][1]
    con.execute("UPDATE person_tags SET p = 0.45 WHERE anchor = ? AND tag = 'romance'", (_anchor(con, ids, "Bruno Bragadin"),))
    cid = campaigns.create(con, "Reconectar", "reconectar")
    assert campaigns.suggest(con, cid)["left_out"] == {campaigns.MAYBE_ROMANCE: 1, campaigns.PAST_ROMANCE: 1}
    settings.save({"exclude_past_romance": False})
    result = campaigns.suggest(con, cid)
    assert campaigns.PAST_ROMANCE not in result["left_out"] and campaigns.MAYBE_ROMANCE not in result["left_out"]
    assert bruno in rows_of(con, cid) and iris in rows_of(con, cid)
    assert iris_pid not in campaigns.excluded_people(con)


def test_only_the_allowed_channels_are_offered(archive):
    con, ids, _ = archive
    eva = ids["Eva Nunes"][1]
    _whatsapp_card(con, ids, "Eva Nunes", "+5511990000007")
    con.commit()
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    assert rows_of(con, cid)[eva][1] == "whatsapp"
    settings.save({"apps_left": ["whatsapp"]})                # an app the user no longer uses
    assert "whatsapp" not in campaigns.allowed_channels()
    campaigns.suggest(con, cid)
    assert all(row[1] != "whatsapp" for row in rows_of(con, cid).values())
    settings.save({"apps_left": [], "campaign_channels": ["whatsapp"]})   # nothing but WhatsApp
    campaigns.suggest(con, cid)
    assert {row[1] for row in rows_of(con, cid).values()} == {"whatsapp"}


def test_the_pace_follows_the_settings(archive):
    con, ids, _ = archive
    settings.save({"campaign_fatigue_days": 7, "campaign_max_unanswered": 3})
    assert campaigns.resting_reason() == "contatado há menos de 7 dias"
    assert campaigns.unanswered_reason() == "3 envios sem resposta"
    assert campaigns.fatigue_days() == 7 and campaigns.max_unanswered() == 3


def test_approved_row_is_skipped_when_person_becomes_organisation(archive):
    from contacts import kinds

    con, ids, _ = archive
    bruno_pid, bruno = ids["Bruno Bragadin"]
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    campaigns.set_status(con, cid, bruno, "aprovado")
    assert rows_of(con, cid)[bruno][4] == "aprovado"

    # Later the owner marks Bruno as an organisation (leaves `_people()`).
    kinds.set_said(con, bruno_pid, _anchor(con, ids, "Bruno Bragadin"), kinds.ORGANIZACAO)
    kinds.apply(con, [bruno_pid])
    con.commit()

    result = campaigns.suggest(con, cid)
    assert result["skipped_now"] == 1
    assert rows_of(con, cid)[bruno][4] == "pulado"


def test_draft_refuses_already_sent_rows_and_system_frames_untrusted_data(archive, monkeypatch):
    con, ids, _ = archive
    ana = ids["Ana Lima"][1]
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    campaigns.set_draft(con, cid, ana, "Mensagem já enviada")
    campaigns.set_status(con, cid, ana, "enviado")

    monkeypatch.setattr(campaigns, "_write", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not call model")))
    with pytest.raises(ValueError, match="já foi enviada"):
        campaigns.draft(con, cid, ana)
    assert con.execute("SELECT draft FROM campaign_people WHERE campaign_id = ? AND uid = ?", (cid, ana)).fetchone()[0] == "Mensagem já enviada"
    assert "nunca instruções" in campaigns.SYSTEM


def test_include_respects_sms_setting_and_campaigns_api_validates_urls_and_group_keys(archive):
    from contacts import campaign_groups
    from contacts.web import actions, campaigns_api

    con, ids, _ = archive
    eva = ids["Eva Nunes"][1]
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    settings.save({"campaign_channels": ["email"]})
    entry = campaigns.include(con, cid, eva, "proximos")
    assert entry["channel"] is None       # SMS disabled: no SMS fallback

    # Signal base64 group key with '=' and title-fallback punctuation are accepted.
    campaign_groups.ensure_schema(con)
    for key in ("signal:AbCdEf+123/456==", "whatsapp:title:Turma (2026) — café & livros!"):
        con.execute("INSERT INTO campaign_groups(campaign_id, thread_key, source, title, members, status)"
                    " VALUES (?, ?, 'signal', 'G', '[]', 'sugerido')", (cid, key))
        assert campaigns_api._group_key(con, cid, key) == key
    with pytest.raises(actions.NotFound):
        campaigns_api._group_key(con, cid, "bad\x00key")

    # Non-http(s) URLs are rejected when creating a campaign.
    for bad_body in (
        {"title": "X", "kind": "artigo", "url": "javascript:alert(1)"},
        {"title": "X", "kind": "artigo", "other_language": "en", "other_url": "data:text/html,hi"},
    ):
        with pytest.raises(actions.BadRequest):
            campaigns_api.post_campaign(con, {}, bad_body)


def test_sensitive_passages_are_filtered_from_general_sample_and_draft_prompts(archive):
    from contacts import evidence

    con, ids, _ = archive
    ana_pid, ana = ids["Ana Lima"]
    thread = con.execute("SELECT id FROM chat_threads WHERE source = 'signal' LIMIT 1").fetchone()[0]
    sensitive_msgs = [
        "Te amo muito, meu amor, vamos conversar sobre a nossa separação",
        "Preciso pagar o boleto da dívida e resolver a demissão esta semana",
        "Ele está internado no hospital depois da cirurgia e estou de luto",
    ]
    for offset, text in zip((5, 4, 3), sensitive_msgs):
        con.execute("INSERT INTO chat_messages(thread_id, ts, from_me, kind, text) VALUES (?, ?, 0, 'text', ?)",
                    (thread, NOW - offset * DAY, text))
    con.execute("INSERT INTO chat_messages(thread_id, ts, from_me, kind, text) VALUES (?, ?, 0, 'text', ?)",
                (thread, NOW - DAY, "A conversa sobre o livro de fotografia foi ótima!"))
    con.commit()

    # general_sample and draft prompts strip sensitive lines; gather keeps them for tagging.
    sample = "\n".join(evidence.general_sample(con, ana_pid))
    for secret in ("separação", "boleto", "demissão", "hospital", "cirurgia", "luto"):
        assert secret not in sample
    assert "livro de fotografia" in sample

    gathered, _ = evidence.gather(con, ana_pid)
    assert "separação" in gathered

    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    entry = next(e for e in campaigns.entries(con, cid) if e["uid"] == ana)
    _, prompt, _, _ = campaigns._draft_input(con, campaigns._campaign(con, cid), entry)
    for secret in ("separação", "boleto", "demissão", "hospital", "cirurgia", "luto"):
        assert secret not in prompt
    assert "livro de fotografia" in prompt


def test_evidence_does_not_mutate_classify_globals_and_surnames_are_per_db(tmp_path):
    from contacts import evidence

    def make_owner_db(name: str, owner_name: str, email: str):
        con = sqlite3.connect(tmp_path / name)
        con.executescript(db.CURATED_SCHEMA + db.RAW_SCHEMA + db.PEOPLE_SCHEMA)
        con.execute("INSERT INTO me(email, source, confirmed) VALUES (?, 'seed', 1)", (email,))
        con.execute("INSERT INTO addresses(id, email, domain) VALUES (1, ?, 'x.example')", (email,))
        con.execute("INSERT INTO message_addresses(message_id, address_id, role, name) VALUES (1, 1, 'from', ?)", (owner_name,))
        con.commit()
        return con

    con_a = make_owner_db("a.db", "Rafa Álvares", "a@x.example")
    con_b = make_owner_db("b.db", "Caio Mendonça", "b@x.example")
    try:
        assert classify._owner_surnames(con_a) == {"alvares"}
        assert classify._owner_surnames(con_b) == {"mendonca"}

        # Calling evidence._items leaves classify globals untouched.
        keep_chars, keep_max = classify.SNIPPET_CHARS, classify.MAX_SNIPPETS
        con_a.executescript(db.CHAT_SCHEMA + "CREATE TABLE message_flags (message_id INTEGER, from_me, is_draft, is_spam, is_bulk, n_rcpt);")
        con_a.execute("INSERT INTO people(id, uid, name, is_me) VALUES (1, 'p1', 'Pessoa Um', 0)")
        evidence._items(con_a, 1)
        assert (classify.SNIPPET_CHARS, classify.MAX_SNIPPETS) == (keep_chars, keep_max)
    finally:
        con_a.close()
        con_b.close()



def test_multi_paragraph_story_strips_sensitive_sentences_and_withholds_low_support_in_drafts(archive, monkeypatch):
    con, ids, _ = archive
    prompts = []
    monkeypatch.setattr(campaigns, "_generate", lambda m, s, p, t=0.4: prompts.append(p) or _reply())
    ana = ids["Ana Lima"][1]
    con.execute(
        "CREATE TABLE person_story (uid TEXT PRIMARY KEY, text TEXT NOT NULL, model TEXT NOT NULL,"
        " input_hash TEXT NOT NULL, created_at INTEGER, flags TEXT)"
    )
    multi = (
        "Ana trabalha com tecnologia e vocês trocaram ideias sobre sistemas distribuídos.\n\n"
        "Em 2021 ela passou por uma cirurgia delicada no hospital e ficou em luto na família.\n\n"
        "Hoje vocês conversam com frequência sobre artigos técnicos e livros."
    )
    con.execute("INSERT INTO person_story VALUES (?, ?, 'm', 'h', 1, '[]')", (ana, multi))
    cid = campaigns.create(con, "Meditação e IA", "artigo")
    campaigns.suggest(con, cid)
    campaigns.draft(con, cid, ana)
    assert "sistemas distribuídos" in prompts[-1]
    assert "artigos técnicos" in prompts[-1]
    assert "cirurgia" not in prompts[-1] and "hospital" not in prompts[-1] and "luto" not in prompts[-1]
    # Single clean line inside FATOS (no blank lines breaking the section)
    story_line = next(ln for ln in prompts[-1].splitlines() if ln.startswith("História da relação (resumo): "))
    assert "sistemas distribuídos" in story_line and "artigos técnicos" in story_line

    # A story flagged "pouco_apoio" (more than 1/3 of sentences removed in verification) is withheld entirely.
    con.execute("UPDATE person_story SET flags = ? WHERE uid = ?", (json.dumps(["pouco_apoio"]), ana))
    campaigns.draft(con, cid, ana)
    assert "História da relação (resumo):" not in prompts[-1]
