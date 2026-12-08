"""Group chats suggested next to the people of a campaign (all names and groups invented)."""

import json
import sys
import time
import types

import numpy as np
import pytest

from contacts import backup, campaign_groups as cg, campaigns, db, sources
from test_campaigns import THEME, make_db

DAY = 86400
NOW = int(time.time())


@pytest.fixture
def archive(tmp_path, monkeypatch):
    con, ids = make_db(tmp_path)
    theme = dict(THEME)

    def match(con_, text, limit=200):
        rows = [(pid, uid, theme.get(name, 0.0), None) for name, (pid, uid) in ids.items() if name in theme]
        return sorted(rows, key=lambda r: -r[2])[:limit]

    monkeypatch.setitem(sys.modules, "contacts.topics", types.SimpleNamespace(match=match))
    monkeypatch.setitem(sys.modules, "contacts.dossier", None)
    monkeypatch.setitem(sys.modules, "contacts.deliverability", None)
    monkeypatch.setattr(campaigns, "_content_vector", lambda text: np.eye(512, dtype=np.float32)[0])
    cg.ensure_schema(con)
    yield con, ids, theme
    con.close()


def add_person(con, ids, name, *, family=False, today=None, email=True):
    """A new invented person with a phone (and an e-mail that still works)."""
    pid = con.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM people").fetchone()[0]
    uid = f"u{pid}"
    con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, 0)", (pid, uid, name))
    ids[name] = (pid, uid)
    phone = db.identity_id(con, "phone", f"+55119800{pid:05d}")
    for iid in [phone] + ([db.identity_id(con, "email", f"p{pid}@exemplo.com")] if email else []):
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
        con.execute("INSERT INTO person_registry VALUES (?, ?)", (iid, uid))
    if email:
        con.execute("INSERT INTO email_status VALUES (?, 'valid')", (f"p{pid}@exemplo.com",))
    if family:
        con.execute("INSERT INTO person_tags VALUES (?, 'familia', 0.95, 1.0, 'm', 'h', 0)", (phone,))
    if today is not None:
        con.execute("INSERT INTO closeness VALUES (?, ?, ?, '2020-01', '2026-01', '2000-01-01', '2026-11-01', 50)",
                    (pid, today, today))
    con.commit()
    return phone


def member(con, ids, name) -> int:
    return con.execute("SELECT identity_id FROM person_identities WHERE person_id = ? ORDER BY identity_id",
                       (ids[name][0],)).fetchone()[0]


def add_group(con, source, ext_id, title, members, *, owner_weeks=20, owner_last=1, others_last=2, n_others=None):
    """A group thread: the owner wrote once a week for `owner_weeks` weeks up to `owner_last`
    days ago; `n_others` members (default all) wrote up to `others_last` days ago."""
    tid = con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES (?, ?, ?, 1)",
                      (source, ext_id, title)).lastrowid
    con.executemany("INSERT INTO chat_members VALUES (?, ?)", [(tid, m) for m in members])
    rows = [(tid, NOW - (owner_last + 7 * w) * DAY, None, 1, "text", "oi, gente") for w in range(owner_weeks)]
    rows += [(tid, NOW - (others_last + n) * DAY, m, 0, "text", "bom dia, tudo bem com vocês?")
             for n, m in enumerate(members[: len(members) if n_others is None else n_others])]
    con.executemany("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text) VALUES (?, ?, ?, ?, ?, ?)",
                    rows)
    con.commit()
    return tid


def family(con, ids):
    """Gil (family in the base archive) and three more relatives."""
    out = [member(con, ids, "Gil Lima")]
    for name in ("Rosa Lima", "Teo Lima", "Vera Lima"):
        out.append(add_person(con, ids, name, family=True))
    return out


def theme_members(con, ids):
    """Carla, Eva and Joana talked about the theme; Hugo did not."""
    return [member(con, ids, n) for n in ("Carla Dias", "Eva Nunes", "Joana Sol", "Hugo Paz")]


def groups_of(con, cid):
    return {g["title"]: g for g in cg.entries(con, cid)}


def left_of(con, cid):
    return {g["title"]: g["reason"] for g in cg.left_out(con, cid)}


def test_an_active_family_group_is_suggested(archive):
    con, ids, _ = archive
    add_group(con, "whatsapp", "120363000000000001@g.us", "Família Lima", family(con, ids))
    cid = campaigns.create(con, "Meditação e atenção", "artigo", url="https://exemplo.com/a", language="pt")
    result = campaigns.suggest(con, cid)
    assert result["groups"]["picked"] == 1
    group = groups_of(con, cid)["Família Lima"]
    assert group["status"] == "sugerido" and group["n_members"] == 4 and group["n_relevant"] == 4
    assert group["app"] == "WhatsApp" and group["link"] is None and group["excluded"] is None
    assert "você escreve aqui toda semana" in group["reasons"] and "família (4 de 4 membros)" in group["reasons"]
    # Their own cards say they are also in the group.
    gil = ids["Gil Lima"][1]
    assert cg.member_groups(con, cid)[gil][0]["title"] == "Família Lima"


def test_big_silent_channel_small_and_excluded_groups_are_not_suggested(archive):
    con, ids, _ = archive
    relatives = family(con, ids)
    crowd = relatives + [db.identity_id(con, "phone", f"+5511977{n:06d}") for n in range(70)]
    add_group(con, "whatsapp", "1@g.us", "Grupo enorme", crowd)
    add_group(con, "whatsapp", "2@g.us", "Grupo parado", relatives, owner_last=100, others_last=100)
    add_group(con, "signal", "group:aaa", "Avisos", relatives, n_others=1)
    add_group(con, "signal", "group:bbb", "Só nós dois", relatives[:1])
    add_group(con, "whatsapp", "3@g.us", "Família com ex", relatives + [member(con, ids, "Iris Mar")])
    add_group(con, "whatsapp", "4@g.us", "Família e quem não quer", relatives + [member(con, ids, "Davi Corvelo")])
    add_group(con, "whatsapp", "5@g.us", "Onde quase não escrevo", relatives, owner_weeks=2)
    cid = campaigns.create(con, "Meditação e atenção", "artigo", language="pt")
    result = campaigns.suggest(con, cid)
    assert result["groups"]["picked"] == 0 and groups_of(con, cid) == {}
    left = left_of(con, cid)
    assert left["Grupo enorme"] == cg.TOO_BIG.format(74)
    assert left["Grupo parado"] == cg.SILENT.format(cg.ALIVE_DAYS)
    assert left["Avisos"] == cg.CHANNEL
    assert left["Só nós dois"] == cg.TOO_SMALL.format(1)
    assert left["Família com ex"] == cg.HAS_EXCLUDED.format(campaigns.PAST_ROMANCE)
    assert left["Família e quem não quer"] == cg.HAS_EXCLUDED.format(campaigns.DNC)
    assert "Onde quase não escrevo" not in left   # he is not active there: not even considered


def test_a_group_must_fit_the_piece(archive):
    con, ids, theme = archive
    friends = [add_person(con, ids, f"Amigo {n}", today=1.0) for n in range(4)]
    add_group(con, "signal", "group:ccc", "Futebol", friends)
    add_group(con, "whatsapp", "6@g.us", "Leitores", theme_members(con, ids))
    cid = campaigns.create(con, "Meditação e atenção", "artigo", language="pt")
    campaigns.suggest(con, cid)
    assert left_of(con, cid)["Futebol"] == cg.NO_FIT   # nobody close, nobody into the theme
    readers = groups_of(con, cid)["Leitores"]
    assert readers["n_relevant"] == 3 and "3 de 4 membros conversaram com você sobre esse tema" in readers["reasons"]
    # A reconnection is always one person at a time.
    reconnect = campaigns.create(con, "Reencontros", "reconectar", language="pt")
    assert campaigns.suggest(con, reconnect)["groups"]["picked"] == 0 and cg.entries(con, reconnect) == []


def test_at_most_three_groups_ranked_by_relevant_members_and_activity(archive):
    con, ids, _ = archive
    relatives = family(con, ids)
    for n, weeks in enumerate((6, 20, 10, 15, 8)):
        add_group(con, "whatsapp", f"{10 + n}@g.us", f"Família {n}", relatives, owner_weeks=weeks)
    cid = campaigns.create(con, "Meditação e atenção", "artigo", language="pt")
    assert campaigns.suggest(con, cid)["groups"]["picked"] == cg.MAX_GROUPS == 3
    assert [g["title"] for g in cg.entries(con, cid)] == ["Família 1", "Família 3", "Família 2"]
    left = left_of(con, cid)
    assert left == {"Família 0": cg.OVER_CAP, "Família 4": cg.OVER_CAP}
    # A group he skipped no longer takes a place; one he sent does.
    cg.set_status(con, cid, cg.thread_key("whatsapp", "11@g.us", None), "pulado", "não é o momento")
    campaigns.suggest(con, cid)
    shown = {g["title"]: g["status"] for g in cg.entries(con, cid)}
    assert shown == {"Família 1": "pulado", "Família 3": "sugerido", "Família 2": "sugerido", "Família 4": "sugerido"}


def test_marking_a_group_sent_covers_its_members_and_can_be_undone(archive):
    con, ids, _ = archive
    add_group(con, "whatsapp", "7@g.us", "Família Lima", family(con, ids))
    cid = campaigns.create(con, "Meditação e atenção", "artigo", url="https://exemplo.com/a", language="pt")
    campaigns.suggest(con, cid)
    rows = {uid: status for uid, status in con.execute(
        "SELECT uid, status FROM campaign_people WHERE campaign_id = ?", (cid,))}
    relatives = [ids[n][1] for n in ("Gil Lima", "Rosa Lima", "Teo Lima", "Vera Lima")]
    assert all(rows[u] == "sugerido" for u in relatives)   # family: in the closest band
    rosa, teo = ids["Rosa Lima"][1], ids["Teo Lima"][1]
    campaigns.set_draft(con, cid, rosa, "Rosa, escrevi isto pensando em você")   # his own words: untouched
    campaigns.set_status(con, cid, teo, "aprovado")                              # his decision: untouched
    key = cg.thread_key("whatsapp", "7@g.us", None)
    assert cg.set_status(con, cid, key, "enviado") == {"covered": 2, "restored": 0}
    state = {uid: (status, note) for uid, status, note in con.execute(
        "SELECT uid, status, note FROM campaign_people WHERE campaign_id = ?", (cid,))}
    assert state[ids["Gil Lima"][1]] == ("pulado", campaigns.NOTE_GROUP_PREFIX + "Família Lima")
    gil_entry = next(e for e in campaigns.entries(con, cid) if e["uid"] == ids["Gil Lima"][1])
    assert gil_entry["note"] == "recebeu pelo grupo Família Lima"
    assert state[rosa][0] == "sugerido" and state[teo][0] == "aprovado"
    logged = {uid for (uid,) in con.execute("SELECT uid FROM contact_log WHERE campaign_id = ? AND note = ?",
                                            (cid, cg.LOG_NOTE + key))}
    assert logged == set(relatives)
    assert campaigns.list_campaigns(con)[0]["skipped_by"] == {"recebeu pelo grupo": 2}
    # Undo: the log entries go, the rows come back.
    assert cg.set_status(con, cid, key, "sugerido") == {"covered": 0, "restored": 2}
    assert not con.execute("SELECT 1 FROM contact_log WHERE note = ?", (cg.LOG_NOTE + key,)).fetchone()
    assert con.execute("SELECT status, note, via_group FROM campaign_people WHERE campaign_id = ? AND uid = ?",
                       (cid, ids["Gil Lima"][1])).fetchone() == ("sugerido", None, None)


def test_a_row_the_owner_moves_after_a_group_send_stays_his(archive):
    con, ids, _ = archive
    add_group(con, "whatsapp", "7@g.us", "Família Lima", family(con, ids))
    cid = campaigns.create(con, "Meditação e atenção", "artigo", language="pt")
    campaigns.suggest(con, cid)
    key = cg.thread_key("whatsapp", "7@g.us", None)
    cg.set_status(con, cid, key, "enviado")
    gil = ids["Gil Lima"][1]
    campaigns.set_status(con, cid, gil, "sugerido")   # he wants to write to Gil himself
    campaigns.set_status(con, cid, gil, "enviado")
    cg.set_status(con, cid, key, "pulado", "mandei no privado")
    assert con.execute("SELECT status FROM campaign_people WHERE campaign_id = ? AND uid = ?",
                       (cid, gil)).fetchone()[0] == "enviado"


def test_two_groups_sent_and_one_undone_keeps_the_other_cover(archive):
    con, ids, _ = archive
    relatives = family(con, ids)
    add_group(con, "whatsapp", "7@g.us", "Família Lima", relatives)
    add_group(con, "signal", "group:ddd", "Primos", relatives)
    cid = campaigns.create(con, "Meditação e atenção", "artigo", language="pt")
    campaigns.suggest(con, cid)
    first, second = cg.thread_key("whatsapp", "7@g.us", None), cg.thread_key("signal", "group:ddd", None)
    cg.set_status(con, cid, first, "enviado")
    cg.set_status(con, cid, second, "enviado")
    cg.set_status(con, cid, first, "sugerido")
    assert con.execute("SELECT status, note FROM campaign_people WHERE campaign_id = ? AND uid = ?",
                       (cid, ids["Gil Lima"][1])).fetchone() == ("pulado", campaigns.NOTE_GROUP_PREFIX + "Primos")
    gil_entry = next(e for e in campaigns.entries(con, cid) if e["uid"] == ids["Gil Lima"][1])
    assert gil_entry["note"] == "recebeu pelo grupo Primos"


def test_a_group_send_counts_as_contact_across_campaigns(archive):
    con, ids, _ = archive
    add_group(con, "whatsapp", "8@g.us", "Leitores", theme_members(con, ids))
    first = campaigns.create(con, "Meditação e atenção", "artigo", language="pt")
    campaigns.suggest(con, first)
    key = cg.thread_key("whatsapp", "8@g.us", None)
    cg.set_status(con, first, key, "enviado")
    second = campaigns.create(con, "Mais sobre meditação", "artigo", language="pt")
    campaigns.suggest(con, second)
    assert cg.entries(con, second) == []
    assert left_of(con, second)["Leitores"].startswith("recebeu «Meditação e atenção» há 0 dias")
    # The people in it rest too (a weak tie is not written to again within the month).
    carla = ids["Carla Dias"][1]
    assert con.execute("SELECT reason FROM campaign_left_out WHERE campaign_id = ? AND uid = ?",
                       (second, carla)).fetchone()[0] == campaigns.RESTING


def test_a_member_marked_later_blocks_the_send(archive):
    con, ids, _ = archive
    add_group(con, "whatsapp", "7@g.us", "Família Lima", family(con, ids))
    cid = campaigns.create(con, "Meditação e atenção", "artigo", language="pt")
    campaigns.suggest(con, cid)
    campaigns.add_do_not_contact(con, ids["Vera Lima"][1], "pediu")
    key = cg.thread_key("whatsapp", "7@g.us", None)
    assert cg.entries(con, cid)[0]["excluded"] == cg.HAS_EXCLUDED.format(campaigns.DNC)
    with pytest.raises(ValueError):
        cg.set_status(con, cid, key, "enviado")
    with pytest.raises(ValueError):
        cg.draft(con, cid, key)
    cg.set_status(con, cid, key, "pulado")   # skipping is always possible


def test_the_key_survives_a_reimport_that_renumbers_threads(archive):
    con, ids, _ = archive
    relatives = family(con, ids)
    add_group(con, "whatsapp", "9@g.us", "Família Lima", relatives)
    add_group(con, "signal", "17", "Clube", relatives)            # imported before Signal groups had a key
    add_group(con, "facebook", "inbox/familialima_123", "Família no Messenger", relatives)
    cid = campaigns.create(con, "Meditação e atenção", "artigo", language="pt")
    campaigns.suggest(con, cid)
    before = {g["title"]: g["key"] for g in cg.entries(con, cid)}
    assert before["Clube"] == "signal:title:clube"
    for g in cg.entries(con, cid):
        cg.set_status(con, cid, g["key"], "enviado")
    # The next import rebuilds every thread with new ids; Signal now gives its master-key ref,
    # and Facebook files the thread under another folder.
    con.execute("DELETE FROM chat_messages")
    con.execute("DELETE FROM chat_members")
    con.execute("DELETE FROM chat_threads")
    con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (500, 'twitter', 'x', NULL, 0)")
    add_group(con, "facebook", "archived_threads/familialima_123", "Família no Messenger", relatives)
    add_group(con, "signal", sources.signal_group_ref(b"k" * 32), "Clube", relatives)
    add_group(con, "whatsapp", "9@g.us", "Família Lima", relatives)
    after = {g["title"]: (g["key"], g["status"]) for g in cg.entries(con, cid)}
    assert after["Família Lima"] == (before["Família Lima"], "enviado")
    assert after["Família no Messenger"] == (before["Família no Messenger"], "enviado")
    assert after["Clube"] == ("signal:" + sources.signal_group_ref(b"k" * 32), "enviado")
    assert con.execute("SELECT COUNT(*) FROM contact_log WHERE note = ?",
                       (cg.LOG_NOTE + after["Clube"][0],)).fetchone()[0] == 4
    # Another campaign sees all three as recently sent.
    second = campaigns.create(con, "Mais sobre meditação", "artigo", language="pt")
    campaigns.suggest(con, second)
    assert all(r.startswith("recebeu «") for r in left_of(con, second).values()) and len(left_of(con, second)) == 3


def test_keys(archive):
    assert cg.thread_key("facebook", "inbox/ana_10", "Ana") == cg.thread_key("facebook", "message_requests/ana_10", "")
    assert cg.thread_key("whatsapp", "1@g.us", "x") == "whatsapp:1@g.us"
    assert cg.thread_key("signal", "12", "  Clube  do Livro ") == "signal:title:clube do livro"
    assert cg.thread_key("signal", "12", "") == "signal:id:12" != cg.thread_key("signal", "13", None)
    ref = sources.signal_group_ref(b"\x01" * 32)
    assert ref == sources.signal_group_ref(b"\x01" * 32) != sources.signal_group_ref(b"\x02" * 32)
    assert ref.startswith("group:") and sources.signal_group_ref(b"") is None


def test_the_group_draft_is_short_names_nobody_and_stays_local(archive, monkeypatch):
    con, ids, _ = archive
    add_group(con, "whatsapp", "7@g.us", "Família Lima", family(con, ids))
    cid = campaigns.create(con, "Meditação e atenção", "artigo", url="https://exemplo.com/a", language="pt",
                           versions={"en": {"title": "Meditation", "url": "https://exemplo.com/en"}})
    campaigns.suggest(con, cid)
    key = cg.thread_key("whatsapp", "7@g.us", None)
    prompts = []
    answers = iter([{"assunto": "", "mensagem": "Gil, olha só o que eu escrevi. Acho que vocês vão gostar."},
                    {"assunto": "", "mensagem": "Escrevi um texto sobre meditação e atenção. Acho que vocês vão gostar."}])

    def fake(model, system, prompt, temperature=0.4):
        if "cloud" in model:
            raise SystemExit("recusado")
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr(campaigns, "_generate", fake)
    text = cg.draft(con, cid, key)
    assert len(prompts) == 2 and "citou o nome de alguém do grupo" in prompts[1]
    assert text.count("https://exemplo.com/a") == 1 and "Gil" not in text
    assert "Gil" not in prompts[0] and "Família Lima" not in prompts[0] and "grupo de família" in prompts[0]
    assert "português" in prompts[0]   # the group writes in Portuguese
    cg.set_draft(con, cid, key, "Meu texto para o grupo")
    assert cg.draft_all(con, cid) == {"done": 0, "skipped": 0, "failed": 0}   # his text is never redrafted
    assert cg.entries(con, cid)[0]["draft"] == "Meu texto para o grupo"
    monkeypatch.undo()
    with pytest.raises(SystemExit):
        campaigns._generate("modelo:cloud", "s", "p")


def test_groups_are_owner_data_and_deleted_with_their_campaign(archive):
    con, ids, _ = archive
    assert "campaign_groups" in backup.OWNER_TABLES
    add_group(con, "whatsapp", "7@g.us", "Família Lima", family(con, ids))
    cid = campaigns.create(con, "Meditação e atenção", "artigo", language="pt")
    campaigns.suggest(con, cid)
    assert backup.export(con)["tables"]["campaign_groups"]["rows"]
    campaigns.delete(con, cid)
    assert not con.execute("SELECT 1 FROM campaign_groups").fetchone()


def test_funnel_counts_only(archive):
    con, ids, _ = archive
    relatives = family(con, ids)
    add_group(con, "whatsapp", "1@g.us", "A", relatives)
    add_group(con, "whatsapp", "2@g.us", "B", relatives, owner_last=100, others_last=100)
    add_group(con, "signal", "group:x", "C", relatives, owner_weeks=1)
    found = cg.funnel(con)
    assert found["grupos"] == {"whatsapp": 2, "signal": 1}
    assert found["você ativo"] == {"whatsapp": 2} and found["vivos"] == found["conversa"] == {"whatsapp": 1}
    assert json.dumps(found).count("A") == 0
