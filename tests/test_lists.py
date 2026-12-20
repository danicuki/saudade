"""Your own lists (contacts.lists): made by hand, kept by identity, suggested closest first.
Every name, address and message is made up."""

import json
import sqlite3

import pytest

from contacts import backup, lists, people_query
from test_memoria import T, chat
from test_people_query import build


@pytest.fixture()
def con(tmp_path):
    c = build(tmp_path / "contacts.db")
    yield c
    c.close()


def pid_of(con, uid):
    return con.execute("SELECT id FROM people WHERE uid = ?", (uid,)).fetchone()[0]


def test_a_list_is_made_named_and_its_words_cleaned(con):
    made = lists.create(con, "  Fizeram   Vipassana ", "vipassana, Vipássana, dhamma,, goenka")
    assert made["name"] == "Fizeram Vipassana" and made["words"] == ["vipassana", "dhamma", "goenka"]
    assert made["n"] == 0 and lists.listing(con)[0]["id"] == made["id"]
    with pytest.raises(ValueError):
        lists.create(con, "fizeram vipassana")       # the same name, accents and case aside
    with pytest.raises(ValueError):
        lists.create(con, "   ")
    assert lists.update(con, made["id"], name="Vipassana", words=["retiro"])["words"] == ["retiro"]
    assert lists.update(con, 999, name="x") is None
    assert lists.delete(con, made["id"]) and lists.listing(con) == []


def test_reads_never_create_the_tables(con):
    assert lists.listing(con) == [] and lists.get(con, 1) is None and lists.said(con) == {}
    assert not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'owner_lists'").fetchone()


def test_who_is_in_is_kept_by_identity_and_follows_a_rebuild(con):
    lst = lists.create(con, "Vôlei")["id"]
    beto = pid_of(con, "pbeto00001")
    assert lists.set_member(con, lst, beto, True) == {"list_id": lst, "member": True, "before": None}
    assert lists.member_ids(con, lst) == {beto}
    # A rebuild gives Beto another person id; his identities stay, and so does his place.
    con.execute("UPDATE person_identities SET person_id = 99 WHERE person_id = ?", (beto,))
    con.execute("UPDATE people SET id = 99 WHERE id = ?", (beto,))
    assert lists.member_ids(con, lst) == {99}
    assert lists.lists_of(con, 99) == [{"id": lst, "name": "Vôlei", "member": True}]
    assert lists.set_member(con, lst, 99, False)["before"] is True
    assert lists.members(con, lst) == {99: False} and lists.member_ids(con, lst) == set()
    assert lists.set_member(con, lst, 99, None)["before"] is False
    assert lists.members(con, lst) == {}
    assert lists.set_member(con, 12345, 99, True) is None


def test_suggestions_come_from_what_was_said_and_from_circles_closest_first(con):
    chat(con, 1, T(2026, 10, 2, 9, 0), 0, "Voltei do retiro de Vipássana, 10 dias em silêncio")
    chat(con, 2, T(2024, 6, 2, 9, 0), 0, "fiz vipassana em 2019")
    con.execute("CREATE TABLE circles (id INTEGER PRIMARY KEY, key TEXT, name TEXT, auto_name TEXT)")
    con.execute("CREATE TABLE circle_members (circle_id INTEGER, person_id INTEGER, uid TEXT, weight REAL, core INTEGER)")
    con.execute("INSERT INTO circles VALUES (1, 'c1', NULL, 'Grupo Vipassana Sul')")
    con.executemany("INSERT INTO circle_members VALUES (1, ?, NULL, 1.0, ?)",
                    [(pid_of(con, "pgil000001"), 1), (pid_of(con, "pcarla0001"), 0)])
    con.commit()
    lst = lists.create(con, "Vipassana")["id"]       # no words: the name is the word
    got = lists.suggestions(con, lst)
    uids = [i["uid"] for i in got["items"]]
    assert set(uids) == {"pbeto00001", "peva000001", "pgil000001"}   # Carla is not a member of the circle
    closeness = {i["uid"]: max(i["today"] or 0, i["peak"] or 0) for i in got["items"]}
    assert [closeness[u] for u in uids] == sorted(closeness.values(), reverse=True)
    beto = next(i for i in got["items"] if i["uid"] == "pbeto00001")
    assert beto["mentions"] == 1 and beto["words"] == ["Vipassana"] and beto["circles"] == []
    gil = next(i for i in got["items"] if i["uid"] == "pgil000001")
    assert gil["circles"] == ["Grupo Vipassana Sul"] and gil["mentions"] == 0
    # Yes and no both leave the suggestions; a no is never offered again.
    lists.set_member(con, lst, pid_of(con, "pbeto00001"), True)
    lists.set_member(con, lst, pid_of(con, "pgil000001"), False)
    assert [i["uid"] for i in lists.suggestions(con, lst)["items"]] == ["peva000001"]
    # Organisations and the owner are never suggested, whatever they said.
    assert lists.suggestions(con, 404) is None


def test_the_lists_are_in_the_backup_of_the_owners_word(con):
    lst = lists.create(con, "Vôlei")["id"]
    lists.set_member(con, lst, pid_of(con, "pana000001"), True)
    out = backup.export(con)["tables"]
    assert out["owner_lists"]["rows"][0][1] == "Vôlei"
    row = out["owner_list_members"]["rows"][0]
    assert ["email", "ana@acme.example"] in row      # the identity, readable without this database
    assert json.loads(out["owner_lists"]["rows"][0][2]) == []


def test_the_messages_behind_a_suggestion_show_the_words_around_it(con):
    chat(con, 1, T(2026, 10, 2, 9, 0), 0, "Oi! " + "bla " * 80 + "Voltei do retiro de Vipássana, 10 dias em silêncio, foi incrível")
    chat(con, 1, T(2026, 10, 3, 9, 0), 1, "Que bom! Eu fiz vipassana em 2015")
    chat(con, 1, T(2026, 10, 4, 9, 0), 0, "nada a ver")
    con.commit()
    lst = lists.create(con, "Vipassana")["id"]
    ev = lists.evidence(con, lst, pid_of(con, "pbeto00001"))
    assert ev["total"] == 2
    newest, older = ev["items"]
    assert newest["mine"] is True and newest["snippet"] == {"before": "Que bom! Eu fiz ", "word": "vipassana", "after": " em 2015"}
    assert older["mine"] is False and older["channel"] == "whatsapp" and older["snippet"]["word"] == "Vipássana"
    assert older["snippet"]["before"].startswith("…") and len(older["snippet"]["before"]) < 180
    assert lists.evidence(con, 404, 1) is None


def test_normalize_address_handles_gmail_googlemail_mailto_and_other_domains():
    assert lists.normalize_address("  Ana@Acme.Example  ") == "ana@acme.example"
    assert lists.normalize_address("mailto:Beto@Lima.Example") == "beto@lima.example"
    assert lists.normalize_address("MAILTO:Beto@Lima.Example?subject=Oi") == "beto@lima.example"
    assert lists.normalize_address("Pessoa.Um+newsletter@Gmail.COM") == "pessoaum@gmail.com"
    assert lists.normalize_address("mailto:p.e.s.s.o.a.um+tag123@GoogleMail.com") == "pessoaum@gmail.com"
    # Non-Gmail domains keep dots and +tags after lowercasing.
    assert lists.normalize_address("Carla.Dias+sub@Dias.Example") == "carla.dias+sub@dias.example"
    for invalid in ("", "   ", None, "nao-e-email", "+sotag@gmail.com", "@acme.example"):
        assert lists.normalize_address(invalid) is None


def test_extract_addresses_from_csv_with_header_extra_columns_and_dedup():
    csv_text = """email,name,created_at,active,notes
"Ana@Acme.Example","Ana Souza",2026-01-10T12:00:00Z,true,"plano anual"
Pessoa.Um+sub@gmail.com,Pessoa Um,2026-01-11T08:30:00Z,true,newsletter
mailto:pessoaum@googlemail.com,Duplicado Gmail,2026-01-12T09:00:00Z,false,mesma conta
"Beto Lima" <beto@lima.example>,Beto,2026-02-01,true,"também carla.dias+news@dias.example, ANA@acme.example"
"""
    assert lists.extract_addresses(csv_text) == [
        "ana@acme.example",
        "pessoaum@gmail.com",
        "beto@lima.example",
        "carla.dias+news@dias.example",
    ]
    assert lists.extract_addresses("sem arroba nenhuma") == []


def test_import_counts_add_replace_membership_override_merge_and_deletion(con):
    lst = lists.create(con, "Assinantes")["id"]
    ana = pid_of(con, "pana000001")
    beto = pid_of(con, "pbeto00001")
    carla = pid_of(con, "pcarla0001")
    davi = pid_of(con, "pdavi00001")
    eva = pid_of(con, "peva000001")
    gil = pid_of(con, "pgil000001")

    csv_batch = (
        "email,subscribed_at,tier\n"
        "Ana@acme.example,2026-01-01,free\n"
        "mailto:BETO@lima.example,2026-01-02,paid\n"
        "ana@acme.example,2026-01-03,free\n"
        "leitor1@blog.example,2026-01-04,free\n"
        "leitor2@blog.example,2026-01-05,free\n"
    )
    r1 = lists.import_addresses(con, lst, csv_batch)
    assert r1 == {
        "read": 4, "new": 4, "already_there": 0, "people_matched": 2, "unmatched": 2,
        "n_addresses": 4, "n_matched": 2, "n": 2,
    }
    assert lists.member_ids(con, lst) == {ana, beto}
    info = lists.get(con, lst)
    assert info["n"] == 2 and info["n_addresses"] == 4 and info["n_matched"] == 2
    assert lists.lists_of(con, ana) == [{"id": lst, "name": "Assinantes", "member": True}]

    # Export backup carries owner_list_addresses so imported addresses survive rebuilds/restores.
    exported = backup.export(con)["tables"]
    assert "owner_list_addresses" in exported and len(exported["owner_list_addresses"]["rows"]) == 4

    # Add mode keeps existing addresses and counts duplicates vs new ones.
    r2 = lists.import_addresses(con, lst, "beto@lima.example, carla@dias.example, leitor3@blog.example", mode="add")
    assert r2["read"] == 3 and r2["new"] == 2 and r2["already_there"] == 1
    assert r2["people_matched"] == 2 and r2["unmatched"] == 1 and r2["n_addresses"] == 6 and r2["n"] == 3
    assert lists.member_ids(con, lst) == {ana, beto, carla}

    # Owner's "taken out" (member=0) stays final and overrides an address match.
    out_res = lists.set_member(con, lst, beto, False)
    assert out_res["before"] is None
    assert lists.member_ids(con, lst) == {ana, carla}
    assert lists.get(con, lst)["n"] == 2
    assert lists.lists_of(con, beto) == [{"id": lst, "name": "Assinantes", "member": False}]
    # Undoing (member=None) restores address-based membership; setting False again keeps him out across re-imports.
    lists.set_member(con, lst, beto, None)
    assert beto in lists.member_ids(con, lst)
    lists.set_member(con, lst, beto, False)
    lists.import_addresses(con, lst, "beto@lima.example", mode="add")
    assert beto not in lists.member_ids(con, lst)

    # A merged person with a matching address on any identity (normalized Gmail too) matches,
    # and someone who acquires an already-imported email on a later rebuild joins automatically.
    con.execute("INSERT INTO identities VALUES (50, 'email', 'Eva.Nunes+revista@googlemail.com')")
    con.execute("INSERT INTO person_identities VALUES (?, 50)", (eva,))
    con.execute("INSERT INTO identities VALUES (51, 'email', 'leitor1@blog.example')")
    con.execute("INSERT INTO person_identities VALUES (?, 51)", (gil,))
    con.commit()
    assert gil in lists.member_ids(con, lst)   # joined automatically when rebuild linked leitor1@blog.example
    r3 = lists.import_addresses(con, lst, "evanunes@gmail.com", mode="add")
    assert r3["people_matched"] == 1 and eva in lists.member_ids(con, lst)

    # Replace mode replaces the stored addresses; empty text in replace mode removes all of them.
    r4 = lists.import_addresses(con, lst, "davi@corvelo.example", mode="replace")
    assert r4["read"] == 1 and r4["n_addresses"] == 1 and lists.member_ids(con, lst) == {davi}
    r5 = lists.import_addresses(con, lst, "", mode="replace")
    assert r5["read"] == 0 and r5["n_addresses"] == 0 and lists.member_ids(con, lst) == set()

    # Invalid mode raises ValueError; unknown list returns None; deleting a list deletes its addresses.
    with pytest.raises(ValueError):
        lists.import_addresses(con, lst, "ana@acme.example", mode="invalid")
    assert lists.import_addresses(con, 99999, "ana@acme.example") is None
    lists.import_addresses(con, lst, "ana@acme.example, leitor1@blog.example", mode="replace")
    assert con.execute("SELECT COUNT(*) FROM owner_list_addresses WHERE list_id = ?", (lst,)).fetchone()[0] == 2
    assert lists.delete(con, lst) is True
    assert con.execute("SELECT COUNT(*) FROM owner_list_addresses WHERE list_id = ?", (lst,)).fetchone()[0] == 0


def test_people_list_with_list_out_returns_complement_within_other_filters(con):
    from contacts.web import data

    lst = lists.create(con, "Assinantes do blog")["id"]
    lists.import_addresses(con, lst, "ana@acme.example\nbeto@lima.example\nsemcadastro@blog.example")
    lists.set_member(con, lst, pid_of(con, "peva000001"), True)    # manual member without email
    lists.set_member(con, lst, pid_of(con, "pbeto00001"), False)   # taken out overrides address match

    all_total, all_rows = data.people_list(con, limit=100)
    in_total, in_rows = data.people_list(con, lst=str(lst), list_out=False, limit=100)
    out_total, out_rows = data.people_list(con, lst=str(lst), list_out=True, limit=100)
    in_uids = {r["uid"] for r in in_rows}
    out_uids = {r["uid"] for r in out_rows}
    assert in_uids == {"pana000001", "peva000001"}
    assert in_total == 2 and out_total == all_total - 2
    assert not (in_uids & out_uids) and (in_uids | out_uids) == {r["uid"] for r in all_rows}

    # Within another filter (channel='email'), list and list_out remain exact complements.
    mail_total, mail_rows = data.people_list(con, channel="email", limit=100)
    mail_in_n, mail_in = data.people_list(con, channel="email", lst=str(lst), list_out=False, limit=100)
    mail_out_n, mail_out = data.people_list(con, channel="email", lst=str(lst), list_out=True, limit=100)
    assert mail_in_n == 1 and {r["uid"] for r in mail_in} == {"pana000001"}
    assert mail_out_n == mail_total - 1
    assert {r["uid"] for r in mail_in} | {r["uid"] for r in mail_out} == {r["uid"] for r in mail_rows}
    assert data.people_list(con, lst="9999", list_out=True)[0] == 0


def test_list_by_email_includes_person_after_owner_adds_email(con):
    from contacts import db
    from contacts.web import actions

    # Person 55 (phone only, no email yet)
    con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (55, 'pcel000001', 'Lúcia WhatsApp', 0, 'pessoa')")
    ph = db.identity_id(con, "phone", "+5511977770005")
    con.execute("INSERT INTO person_identities VALUES (55, ?)", (ph,))
    con.commit()

    lid = lists.create(con, "Assinantes novos")["id"]
    lists.import_addresses(con, lid, "lucia.manual@exemplo.example")
    assert 55 not in lists.member_ids(con, lid)

    actions.add_email(con, "pcel000001", "lucia.manual@exemplo.example")
    assert 55 in lists.member_ids(con, lid)

    actions.remove_email(con, "pcel000001", "lucia.manual@exemplo.example")
    assert 55 not in lists.member_ids(con, lid)
