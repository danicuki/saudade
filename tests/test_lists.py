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
