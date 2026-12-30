"""Tests for `contacts.names_owner` and end-to-end propagation of owner-chosen names across
rebuilds, merges/splits, entity kinds, gender, screens/searches, backups, disguised mode,
and `POST /api/person/<uid>/name`. Every name, number, and address is invented."""

from __future__ import annotations

from datetime import date
import json
import os
from pathlib import Path
import sqlite3
import threading
import urllib.error
import urllib.request

import pytest

from contacts import (
    backup,
    campaigns,
    circles,
    closeness,
    db,
    demo,
    gender,
    kinds,
    lists,
    memoria,
    names_owner,
    orgs,
    paths,
    people,
    people_query,
    relations,
    resolve,
    settings,
    shape,
    ties,
)
from contacts.web import actions, campaigns_api, data as web_data, lists_api, messages_api, orgs_api, server, ties_api

DAY = 86400
T0 = 1_500_000_000


@pytest.fixture()
def isolated_paths(monkeypatch):
    """Snapshot and restore `paths`, `db`, `settings`, and env vars around each test."""
    orig_root, orig_real, orig_demo = paths.ROOT, paths.REAL_ROOT, paths.DEMO_MODE
    snap_attrs = {
        k: getattr(paths, k)
        for k in (
            "ROOT",
            "REAL_ROOT",
            "DEMO_MODE",
            "DEMO_DIR",
            "DATA",
            "SOURCES",
            "TAKEOUT",
            "MBOX",
            "DB",
            "DEMO_DB",
            "CONFIG",
        )
    }
    snap_db = (db.DATA, db.DB, db.SOURCES)
    for var in (
        "CONTACTS_ROOT",
        "CONTACTS_REAL_ROOT",
        "CONTACTS_DEMO",
        "CONTACTS_DB",
        "CONTACTS_CONFIG",
        "CONTACTS_MEMORIA_DB",
    ):
        if var in os.environ:
            monkeypatch.setenv(var, os.environ[var])
        else:
            monkeypatch.delenv(var, raising=False)
    yield
    paths.activate_root(orig_root, demo=orig_demo, real_root=orig_real)
    for k, v in snap_attrs.items():
        setattr(paths, k, v)
    db.DATA, db.DB, db.SOURCES = snap_db
    settings._PATH_CACHE.clear()


class _Box:
    """Small synthetic mailbox and address book for `people.build_people()` tests."""

    def __init__(self, root: Path) -> None:
        (root / "data").mkdir(parents=True, exist_ok=True)
        paths.activate_root(root, demo=False)
        self.con = db.connect()
        self.con.executescript(
            db.CURATED_SCHEMA
            + db.CHAT_SCHEMA
            + db.SOCIAL_SCHEMA
            + db.REGISTRY_SCHEMA
            + db.RAW_SCHEMA
            + db.CARD_SCHEMA
            + "CREATE TABLE IF NOT EXISTS message_flags (message_id INTEGER PRIMARY KEY, from_me, is_sent, is_draft,"
            " is_spam, is_trash, is_chat, is_bulk, n_rcpt);"
            "CREATE TABLE IF NOT EXISTS address_stats (address_id INTEGER PRIMARY KEY, n_in INTEGER,"
            " n_in_personal INTEGER, n_out INTEGER, n_out_small INTEGER, n_out_direct INTEGER,"
            " first_ts INTEGER, last_ts INTEGER, is_machine INTEGER);"
        )
        self.n_msg = 0
        self.n_fill = 0

    def ident(self, kind: str, value: str) -> int:
        return db.identity_id(self.con, kind, value)

    def address(self, email: str, name: str | None = None, mine: int | None = None) -> int:
        aid = self.con.execute(
            "INSERT INTO addresses(email, domain) VALUES (?, ?)",
            (email, email.split("@")[1]),
        ).lastrowid
        self.con.execute(
            "INSERT INTO address_stats VALUES (?, 3, 3, 2, 2, 2, ?, ?, 0)",
            (aid, T0, T0 + DAY),
        )
        if name:
            self.n_msg += 1
            self.con.execute("INSERT INTO messages(id, ts, body) VALUES (?, ?, 'olá')", (self.n_msg, T0))
            self.con.execute("INSERT INTO message_flags VALUES (?, 0, 0, 0, 0, 0, 0, 0, 1)", (self.n_msg,))
            self.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)", (self.n_msg, aid, name))
        if mine is not None:
            self.con.execute("INSERT INTO me(email, source, confirmed) VALUES (?, 'seed', ?)", (email, mine))
        return self.ident("email", email)

    def card(self, origin: str, name: str, *idents: str, source: str = "x.vcf") -> int:
        return db.add_card(self.con, origin, source, [(*i.split(":", 1), "", "") for i in idents], name=name)

    def fillers(self, n: int) -> None:
        letters = "bcdfghjklmnpqrstvwxz"
        for _ in range(n):
            i = self.n_fill = self.n_fill + 1
            tag = letters[i % 20] + letters[i // 20 % 20]
            self.card("agenda", f"Fil{tag}a Ler{tag}o", f"phone:+5511970{i:06d}")

    def build(self) -> sqlite3.Connection:
        self.con.commit()
        people.build_people()
        return self.con

    def person(self, iid: int) -> int:
        rows = [
            r[0]
            for r in self.con.execute("SELECT person_id FROM person_identities WHERE identity_id = ?", (iid,))
        ]
        assert len(rows) == 1
        return rows[0]


def test_clean_name_say_and_said_normalize_update_immediately_and_restore_auto(tmp_path, isolated_paths):
    box = _Box(tmp_path / "clean")
    box.address("eu.ventosa@casa.example", "Eudoro Ventosa", mine=1)
    quiteria_em = box.address("q.farfalla@correio.example", "Quiteria F.")
    box.card("agenda", "Quiteria Farfalla", "email:q.farfalla@correio.example")
    con = box.build()
    try:
        # 1. Normalization: control characters stripped, tabs/newlines/spaces collapsed, 200-char limit.
        assert names_owner.clean_name(None) is None
        assert names_owner.clean_name("") is None
        assert names_owner.clean_name("   \t\n\x00\x07\x1f\x7f\x85  ") is None
        assert (
            names_owner.clean_name("  Quitéria\t\x00\x07  Farfalla\n\r\x1fBrastomil  ")
            == "Quitéria Farfalla Brastomil"
        )
        long_input = ("Z" * 199) + " " + ("Q" * 40)
        cleaned_long = names_owner.clean_name(long_input)
        assert cleaned_long == "Z" * 199  # capped at 200 and trailing space stripped
        assert len(names_owner.clean_name("A" * 240)) == 200

        with pytest.raises(names_owner.OwnerNameError) as bad_type:
            names_owner.clean_name(123)  # type: ignore[arg-type]
        assert bad_type.value.code == "invalid_name"

        # 2. Immediate update on `say()` without rebuild, keeping `name_auto` intact across multiple edits.
        pid = box.person(quiteria_em)
        assert names_owner.said(con, pid) is None
        assert names_owner.current_and_auto(con, pid) == ("Quiteria Farfalla", "Quiteria Farfalla")

        chosen1 = names_owner.say(con, pid, "  Quitéria\x07   Farfalla  Ventosa ")
        assert chosen1 == "Quitéria Farfalla Ventosa"
        assert names_owner.said(con, pid) == "Quitéria Farfalla Ventosa"
        row1 = con.execute("SELECT name, name_auto FROM people WHERE id = ?", (pid,)).fetchone()
        assert row1 == ("Quitéria Farfalla Ventosa", "Quiteria Farfalla")

        # Second rename does NOT overwrite `name_auto` with the first owner name.
        chosen2 = names_owner.say(con, pid, "Dona Quitéria Brastomil")
        assert chosen2 == "Dona Quitéria Brastomil"
        row2 = con.execute("SELECT name, name_auto FROM people WHERE id = ?", (pid,)).fetchone()
        assert row2 == ("Dona Quitéria Brastomil", "Quiteria Farfalla")

        # Clearing with empty string or None restores `name_auto` immediately and empties `owner_name`.
        assert names_owner.say(con, pid, "   \x00 ") is None
        assert names_owner.said(con, pid) is None
        assert con.execute("SELECT name, name_auto FROM people WHERE id = ?", (pid,)).fetchone() == (
            "Quiteria Farfalla",
            "Quiteria Farfalla",
        )
        assert con.execute("SELECT COUNT(*) FROM owner_name").fetchone()[0] == 0
    finally:
        con.close()


def test_owner_name_survives_rebuild_merges_and_splits_without_joining_or_splitting_anyone(tmp_path, isolated_paths):
    box = _Box(tmp_path / "rebuild")
    box.fillers(25)
    box.address("eu.ventosa@casa.example", "Eudoro Ventosa", mine=1)
    # Two distinct people who will later be merged and split:
    a_em = box.address("zulmira.a@correio.example", "Zulmira A.")
    b_ph = box.ident("phone", "+5511988110001")
    box.card("agenda", "Z. Brastomil", "phone:+5511988110001")
    # Two unrelated people with different source names; renaming one to match the other must NEVER merge them:
    c_em = box.address("abelardo.c@correio.example", "Abelardo Corvelo")
    d_ph = box.ident("phone", "+5511988110002")
    box.card("agenda", "Belisário Xarbel", "phone:+5511988110002")

    con = box.build()
    try:
        pid_a, pid_b = box.person(a_em), box.person(b_ph)
        pid_c, pid_d = box.person(c_em), box.person(d_ph)
        assert len({pid_a, pid_b, pid_c, pid_d}) == 4

        # Both A and B get owner names; B is named after A so B's `created_at` is strictly newer.
        names_owner.say(con, pid_a, "Zulmira Antiga Ventosa")
        names_owner.say(con, pid_b, "Zulmira Recente Brastomil")
        ts_a = con.execute("SELECT created_at FROM owner_name WHERE identity_id = ?", (a_em,)).fetchone()[0]
        ts_b = con.execute("SELECT created_at FROM owner_name WHERE identity_id = ?", (b_ph,)).fetchone()[0]
        assert ts_b > ts_a

        # Rename C to have the exact same rare full name as D's card ("Belisário Xarbel"):
        names_owner.say(con, pid_c, "Belisário Xarbel")

        # Rebuild people (`contacts people`):
        # - A and B stay separate, each keeping their own `owner_name`;
        # - C and D stay separate (owner_name never feeds name matching or `resolve.py` candidates!).
        con = box.build()
        assert box.person(c_em) != box.person(d_ph)
        assert con.execute("SELECT name, name_auto FROM people WHERE id = ?", (box.person(c_em),)).fetchone() == (
            "Belisário Xarbel",
            "Abelardo Corvelo",
        )
        resolve.generate(con)
        c_uid = con.execute("SELECT uid FROM people WHERE id = ?", (box.person(c_em),)).fetchone()[0]
        d_uid = con.execute("SELECT uid FROM people WHERE id = ?", (box.person(d_ph),)).fetchone()[0]
        pair = tuple(sorted((c_uid, d_uid)))
        cand_pairs = {
            tuple(sorted((u1, u2)))
            for u1, u2 in con.execute("SELECT uid_a, uid_b FROM match_candidates")
        }
        assert pair not in cand_pairs

        # Merge A and B (`link_decisions(..., same=1)`): the newer `owner_name` ("Zulmira Recente Brastomil") wins.
        con.execute("INSERT INTO link_decisions(a, b, same) VALUES (?, ?, 1)", (min(a_em, b_ph), max(a_em, b_ph)))
        con = box.build()
        merged_pid = box.person(a_em)
        assert merged_pid == box.person(b_ph)
        assert names_owner.said(con, merged_pid) == "Zulmira Recente Brastomil"
        assert con.execute("SELECT name FROM people WHERE id = ?", (merged_pid,)).fetchone()[0] == (
            "Zulmira Recente Brastomil"
        )

        # Split A and B (`link_decisions(..., same=0)`): each identity still carries its row, so each recovers its name.
        con.execute(
            "INSERT OR REPLACE INTO link_decisions(a, b, same) VALUES (?, ?, 0)",
            (min(a_em, b_ph), max(a_em, b_ph)),
        )
        con = box.build()
        assert box.person(a_em) != box.person(b_ph)
        assert con.execute("SELECT name FROM people WHERE id = ?", (box.person(a_em),)).fetchone()[0] == (
            "Zulmira Antiga Ventosa"
        )
        assert con.execute("SELECT name FROM people WHERE id = ?", (box.person(b_ph),)).fetchone()[0] == (
            "Zulmira Recente Brastomil"
        )
    finally:
        con.close()


def test_owner_name_preserves_kind_and_owner_gender_updates_auto_gender_and_keeps_saved_contact(
    tmp_path, isolated_paths
):
    box = _Box(tmp_path / "kinds-gender")
    box.fillers(20)
    me_em = box.address("eu.ventosa@casa.example", "Eudoro Ventosa", mine=1)
    # Person 1: automatic gender will follow the new name when owner_gender is NOT set.
    p1_em = box.address("r.brastomil@correio.example", "Roberto Brastomil")
    # Person 2: has explicit `owner_gender = 'm'`; renaming to "Helena ..." must NOT touch their gender!
    p2_em = box.address("m.corvelo@correio.example", "Marcelo Corvelo")
    # Company by business word in source name:
    org_em = box.address("contato@clinica-xarbel.example", "Clínica Xarbel Ltda")
    # Saved-only contact (0 messages, address-book card only):
    saved_ph = box.ident("phone", "+5511988770099")
    box.card("agenda", "Teobaldo Ventosa", "phone:+5511988770099")

    con = box.build()
    try:
        closeness.build(con)
        gender.ensure(con)

        p1_id = box.person(p1_em)
        p2_id = box.person(p2_em)
        org_id = box.person(org_em)
        me_id = box.person(me_em)
        saved_id = box.person(saved_ph)

        assert con.execute("SELECT kind FROM people WHERE id = ?", (p1_id,)).fetchone()[0] == kinds.PESSOA
        assert con.execute("SELECT kind FROM people WHERE id = ?", (org_id,)).fetchone()[0] == kinds.ORGANIZACAO
        assert saved_id not in kinds.owner_kept(con)

        # 1. Renaming a person to a name full of business words never flips `people.kind` to `organizacao`!
        names_owner.say(con, p1_id, "Clínica Consultoria Ventosa Ltda")
        orgs.name_rules(con)
        orgs.person_name_guard(con)
        closeness.build(con)
        assert con.execute("SELECT kind FROM people WHERE id = ?", (p1_id,)).fetchone()[0] == kinds.PESSOA

        con = box.build()
        closeness.build(con)
        p1_id = box.person(p1_em)
        assert con.execute("SELECT kind, name, name_auto FROM people WHERE id = ?", (p1_id,)).fetchone() == (
            kinds.PESSOA,
            "Clínica Consultoria Ventosa Ltda",
            "Roberto Brastomil",
        )

        # 2. Automatic gender reads the new first name when `owner_gender` is absent, and reverts when cleared.
        gender.ensure(con)
        names_owner.say(con, p1_id, "Helena Brastomil")
        g_auto = gender.of_person(con, p1_id, likely=True)
        assert g_auto is not None and g_auto["gender"] == "f" and g_auto["source"] != "owner"
        names_owner.say(con, p1_id, None)
        g_back = gender.of_person(con, p1_id, likely=True)
        assert g_back is not None and g_back["gender"] == "m"

        # 3. Explicit `owner_gender` is NEVER overwritten by renaming, neither immediately nor on rebuild.
        p2_id = box.person(p2_em)
        gender.set_said(con, p2_id, p2_em, "m")
        assert gender.said(con, p2_id) == "m"
        names_owner.say(con, p2_id, "Helena Catarina Corvelo")
        assert gender.said(con, p2_id) == "m"
        assert gender.of_person(con, p2_id, likely=True)["gender"] == "m"
        assert gender.of_person(con, p2_id, likely=True)["source"] == "owner"

        con = box.build()
        gender.build(con)
        p2_id = box.person(p2_em)
        assert gender.said(con, p2_id) == "m"
        assert gender.of_person(con, p2_id, likely=True)["gender"] == "m"

        # 4. Company and `is_me` can both be renamed and survive rebuilds.
        org_id, me_id, saved_id = box.person(org_em), box.person(me_em), box.person(saved_ph)
        names_owner.say(con, org_id, "Instituto Xarbelina Exemplo")
        names_owner.say(con, me_id, "Eudoro Quorvinal Ventosa")
        names_owner.say(con, saved_id, "Teobaldo Brastomil")
        assert saved_id in kinds.owner_kept(con)

        con = box.build()
        closeness.build(con)
        assert con.execute("SELECT name, kind FROM people WHERE id = ?", (box.person(org_em),)).fetchone() == (
            "Instituto Xarbelina Exemplo",
            kinds.ORGANIZACAO,
        )
        assert con.execute("SELECT name, is_me FROM people WHERE id = ?", (box.person(me_em),)).fetchone() == (
            "Eudoro Quorvinal Ventosa",
            1,
        )
        assert box.person(saved_ph) in kinds.owner_kept(con)
    finally:
        con.close()


def test_owner_name_propagates_across_people_messages_lists_campaigns_map_circles_ties_companies_and_ask(
    tmp_path, isolated_paths, monkeypatch
):
    root = tmp_path / "prop"
    (root / "data").mkdir(parents=True)
    monkeypatch.setenv("CONTACTS_MEMORIA_DB", str(root / "data" / "memoria.db"))
    paths.activate_root(root, demo=False)
    relations._READY.clear()

    demo.generate(root / "data" / "contacts.db", n_people=70, quiet=True)
    con = db.connect()
    try:
        circles.build(con, name_with_model=False)
        ties.build(con)
        memoria.index(con=con)

        # Pick a close person who belongs to at least one circle and has conversation threads.
        pid, uid, orig_name = con.execute(
            "SELECT p.id, p.uid, p.name FROM people p"
            " JOIN closeness c ON c.person_id = p.id"
            " JOIN circle_members cm ON cm.person_id = p.id AND cm.core = 1"
            " WHERE p.is_me = 0 AND p.kind = 'pessoa' ORDER BY c.today DESC LIMIT 1"
        ).fetchone()
        circle_key = con.execute(
            "SELECT ci.key FROM circles ci JOIN circle_members cm ON cm.circle_id = ci.id"
            " WHERE cm.person_id = ? AND cm.core = 1 LIMIT 1",
            (pid,),
        ).fetchone()[0]
        org_uid, orig_org_name = con.execute(
            "SELECT uid, name FROM people WHERE is_me = 0 AND kind = 'organizacao' ORDER BY id LIMIT 1"
        ).fetchone()
        me_uid, orig_me_name = con.execute(
            "SELECT uid, name FROM people WHERE is_me = 1 LIMIT 1"
        ).fetchone()

        # Warm `memoria._NAMES` BEFORE renaming to prove cache invalidation works immediately!
        pre_ans = memoria.ask(f"Quantas mensagens troquei com {orig_name}?", con=con)
        assert pre_ans["found"] is True

        new_name = "Zulmira Quorvinal Brastomil"
        new_org = "Oficina Xarbelina Brastomil"
        new_me = "Eudoro Quorvinal Exemplo"

        res_p = actions.set_name(con, uid, new_name)
        assert res_p["name"] == new_name
        assert res_p["name_auto"] == orig_name
        assert res_p["source"] == "owner"
        assert res_p["owner_said"] == new_name
        assert orig_name in res_p["aliases"]

        res_org = actions.set_name(con, org_uid, new_org)
        assert res_org["name"] == new_org and res_org["name_auto"] == orig_org_name and res_org["gender"] is None

        res_me = actions.set_name(con, me_uid, new_me)
        assert res_me["name"] == new_me and res_me["name_auto"] == orig_me_name and res_me["gender"] is None

        # 1. People list, search by new name, and sort order (`Zulmira...` sorts under Z).
        total_q, rows_q = web_data.people_list(con, q="Quorvinal")
        assert total_q == 1 and rows_q[0]["uid"] == uid and rows_q[0]["name"] == new_name
        _, rows_z = web_data.people_list(con, sort="name", desc=True, limit=5, scope="all")
        assert any(r["uid"] == uid and r["name"] == new_name for r in rows_z)
        # Renamed, and still found by the name the sources give (a nickname must not hide anyone).
        _, rows_o = web_data.people_list(con, q=orig_name, scope="all")
        assert any(r["uid"] == uid and r["name"] == new_name for r in rows_o)

        # 2. Dossier (`actions.dossier`):
        dos = actions.dossier(con, uid)
        assert dos["name"] == new_name
        assert orig_name in dos["aliases"]
        assert dos["web"]["name"] == {
            "name": new_name,
            "name_auto": orig_name,
            "source": "owner",
            "owner_said": new_name,
        }

        # 3. Messages (`messages_api.list_threads` and `get_thread`):
        thr_listing = messages_api.list_threads(con, pessoa=uid)
        assert thr_listing["person"]["name"] == new_name
        assert thr_listing["threads"], "expected at least one thread for ranked person"
        first_tid = thr_listing["threads"][0]["id"]
        assert any(new_name in (p.get("name") or "") for p in thr_listing["threads"][0]["participants"])
        opened = messages_api.get_thread(con, first_tid, person=uid)
        assert any(new_name == (p.get("name") or "") for p in opened["participants"])

        # 4. Lists (`lists_api.get_list` and `lists.unmatched` candidate matching by new name):
        made_list = lists.create(con, "Lista Ventosa", ["viagem"])
        lists.set_member(con, made_list["id"], pid, True)
        got_list = lists_api.get_list(con, {}, {}, str(made_list["id"]))
        assert any(r["uid"] == uid and r["name"] == new_name for r in got_list["rows"])
        lists.import_addresses(con, made_list["id"], f"{new_name},zulmira.quorvinal@novo.example")
        unm = lists.unmatched(con, made_list["id"])
        assert any(
            any(c["uid"] == uid and c["name"] == new_name for c in item["candidates"])
            for item in unm["items"]
        )

        # 5. Campaigns / Outreach (`campaigns.entries`, `campaigns_api.get_campaign`, Substack skipped report):
        cid = campaigns.create(con, "Ensaio Brastomil", "artigo", url="https://ensaio.example/1", language="pt")
        inc = campaigns.include(con, cid, uid, "proximos")
        assert inc["name"] == new_name
        camp_view = campaigns_api.get_campaign(con, {}, {}, str(cid))
        assert any(p["uid"] == uid and p["name"] == new_name for p in camp_view["people"])

        # 6. Map (`web_data.map_points`):
        mp = web_data.map_points(con)
        assert any(pt[0] == uid and pt[1] == new_name for pt in mp["points"])

        # 7. Circles (`circles.detail`):
        cdet = circles.detail(con, circle_key)
        assert any(m["uid"] == uid and m["name"] == new_name for m in cdet["members"])

        # 8. Ties (`ties_api.get_person`):
        t_view = ties_api.get_person(con, {}, {}, uid)
        assert t_view["name"] == new_name

        # 9. Companies (`orgs_api.listing` & `orgs_api.detail`):
        org_list = orgs_api.listing(con, q="Xarbelina")
        assert org_list["total"] == 1 and org_list["rows"][0]["uid"] == org_uid and org_list["rows"][0]["name"] == new_org
        org_det = orgs_api.detail(con, org_uid)
        assert org_det["name"] == new_org
        assert org_det["name_info"] == {
            "name": new_org,
            "name_auto": orig_org_name,
            "source": "owner",
            "owner_said": new_org,
        }

        # 10. Ask (`memoria.ask` & `people_query.find`) finds the person by their new owner name immediately!
        pq_found = people_query.find(con, {"order": "name", "limit": 500})
        assert any(r["uid"] == uid and r["name"] == new_name for r in pq_found["rows"])
        post_ans = memoria.ask(f"Quantas mensagens troquei com {new_name}?", con=con)
        assert post_ans["found"] is True
        assert new_name in post_ans["answer"]

        # And `memoria.refresh` updates stored passage headers in `memoria.db` as well:
        memoria.refresh(con=con)
        mem_con = sqlite3.connect(root / "data" / "memoria.db")
        try:
            n_hdr = mem_con.execute(
                "SELECT COUNT(*) FROM passages WHERE header LIKE ?",
                (f"%{new_name}%",),
            ).fetchone()[0]
            assert n_hdr > 0
        finally:
            mem_con.close()
    finally:
        con.close()


def test_backup_exports_and_restores_owner_name_and_accepts_older_json_without_it(tmp_path, isolated_paths):
    assert backup.OWNER_TABLES.get("owner_name") == ("identity_id",)

    # 1. Build archive A, set owner names, and run `backup.backup(...)`.
    box_a = _Box(tmp_path / "src_a")
    box_a.address("eu.ventosa@casa.example", "Eudoro Ventosa", mine=1)
    q_em = box_a.address("quiteria@correio.example", "Quiteria F.")
    z_ph = box_a.ident("phone", "+5511988001122")
    box_a.card("agenda", "Zebedeu V.", "phone:+5511988001122")
    con_a = box_a.build()
    try:
        names_owner.say(con_a, box_a.person(q_em), "Quitéria Farfalla Brastomil")
        names_owner.say(con_a, box_a.person(z_ph), "Zebedeu Ventosa Corvelo")
    finally:
        con_a.close()

    res = backup.backup(keep=2, today=date(2026, 11, 14))
    assert res["copy"].is_file() and res["decisions"].is_file()
    payload = json.loads(res["decisions"].read_text(encoding="utf-8"))
    on_table = payload["tables"]["owner_name"]
    assert on_table["identity_columns"] == ["identity_id"]
    exported_by_ident = {tuple(row[0]): (row[1], row[2]) for row in on_table["rows"]}
    assert exported_by_ident[("email", "quiteria@correio.example")][0] == "Quitéria Farfalla Brastomil"
    assert exported_by_ident[("phone", "+5511988001122")][0] == "Zebedeu Ventosa Corvelo"

    # Full `.db` copy also carries `owner_name` intact.
    copy_con = sqlite3.connect(res["copy"])
    try:
        assert copy_con.execute("SELECT COUNT(*) FROM owner_name").fetchone()[0] == 2
    finally:
        copy_con.close()

    # 2. Round-trip restore into archive B where integer `identity_id`s are shifted!
    box_b = _Box(tmp_path / "dst_b")
    box_b.fillers(15)  # shifts every subsequent `identity_id`
    box_b.address("eu.ventosa@casa.example", "Eudoro Ventosa", mine=1)
    q_em_b = box_b.address("quiteria@correio.example", "Quiteria F.")
    z_ph_b = box_b.ident("phone", "+5511988001122")
    box_b.card("agenda", "Zebedeu V.", "phone:+5511988001122")
    assert q_em_b != q_em and z_ph_b != z_ph

    def _restore_decisions(con: sqlite3.Connection, decisions_json: dict) -> None:
        tables = decisions_json.get("tables") or {}
        if "owner_name" not in tables:
            return
        names_owner.ensure_schema(con)
        t_info = tables["owner_name"]
        cols = t_info["columns"]
        id_cols = set(t_info.get("identity_columns") or ())
        for raw_row in t_info["rows"]:
            vals = []
            for col, val in zip(cols, raw_row):
                if col in id_cols and isinstance(val, list) and len(val) == 2:
                    vals.append(db.identity_id(con, val[0], val[1]))
                else:
                    vals.append(val)
            placeholders = ",".join("?" * len(cols))
            con.execute(
                f"INSERT OR REPLACE INTO owner_name({','.join(cols)}) VALUES ({placeholders})",
                vals,
            )
        con.commit()

    _restore_decisions(box_b.con, payload)
    con_b = box_b.build()
    try:
        assert con_b.execute("SELECT name, name_auto FROM people WHERE id = ?", (box_b.person(q_em_b),)).fetchone() == (
            "Quitéria Farfalla Brastomil",
            "Quiteria F.",
        )
        assert con_b.execute("SELECT name, name_auto FROM people WHERE id = ?", (box_b.person(z_ph_b),)).fetchone() == (
            "Zebedeu Ventosa Corvelo",
            "Zebedeu V.",
        )

        # 3. Older backup JSON without `"owner_name"` restores cleanly without error.
        legacy_payload = {
            **payload,
            "tables": {k: v for k, v in payload["tables"].items() if k != "owner_name"},
        }
        assert "owner_name" not in legacy_payload["tables"]
        con_b.execute("DROP TABLE owner_name")
        _restore_decisions(con_b, legacy_payload)
        con_b = box_b.build()
        assert con_b.execute("SELECT name, name_auto FROM people WHERE id = ?", (box_b.person(q_em_b),)).fetchone() == (
            "Quiteria F.",
            "Quiteria F.",
        )
    finally:
        con_b.close()


def test_disguised_mode_never_copies_or_leaks_owner_name_even_in_raw_sqlite_bytes(tmp_path, isolated_paths):
    """Plant a very distinct invented name in `owner_name` (and check `name_auto` underneath it):
    prove it never enters `shape.json`, is caught by `shape.build_avoid` and `shape.leaks`, and
    never appears anywhere in the raw bytes of any file in the disguised archive."""
    src_root = tmp_path / "disg-src"
    (src_root / "data").mkdir(parents=True)
    paths.activate_root(src_root, demo=False)
    src_db = src_root / "data" / "contacts.db"
    demo.generate(src_db, n_people=75, quiet=True)

    planted_person = "Zulmira Quorvinal Brastomil"
    planted_nick = "Zarboquimel"
    planted_org = "Oficina Xarbelina Vespúcio"
    planted_me = "Eudoro Torquato Grimalkin"

    con = db.connect()
    try:
        circles.build(con, name_with_model=False)
        top_two = con.execute(
            "SELECT p.id, p.name FROM people p JOIN closeness c ON c.person_id = p.id"
            " WHERE p.is_me = 0 AND p.kind = 'pessoa' ORDER BY c.today DESC LIMIT 2"
        ).fetchall()
        (pid, orig_person_name), (pid2, _orig2) = top_two[0], top_two[1]
        org_pid = con.execute(
            "SELECT id FROM people WHERE is_me = 0 AND kind = 'organizacao' ORDER BY id LIMIT 1"
        ).fetchone()[0]
        me_pid = con.execute("SELECT id FROM people WHERE is_me = 1 LIMIT 1").fetchone()[0]

        names_owner.say(con, pid, planted_person)
        names_owner.say(con, pid2, planted_nick)
        names_owner.say(con, org_pid, planted_org)
        names_owner.say(con, me_pid, planted_me)
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        con.close()

    # Confirm the planted strings truly sit in the source SQLite bytes.
    src_bytes_lower = src_db.read_bytes().lower()
    for token in (b"quorvinal", b"zarboquimel", b"xarbelina", b"grimalkin"):
        assert token in src_bytes_lower

    ro = db.read_only(src_db)
    try:
        extracted = shape.extract(ro)
        raw_shape = json.dumps(extracted, ensure_ascii=False).lower()
        for forbidden in ("zulmira", "quorvinal", "brastomil", "zarboquimel", "xarbelina", "grimalkin", "owner_name"):
            assert forbidden not in raw_shape, forbidden

        avoid = shape.build_avoid(ro)
        assert avoid(planted_person) is True
        assert avoid(f"Conversa com {planted_person}") is True
        assert avoid(planted_nick) is True
        assert avoid(planted_org) is True
        assert avoid(planted_me) is True
        # Underlying automatic name (`people.name_auto`) is ALSO protected even though `people.name` was replaced!
        assert avoid(orig_person_name) is True

        # Positive control: if a generated SQLite file contained the planted `owner_name` or `name_auto`, `shape.leaks` catches it.
        leak_dir = tmp_path / "planted-leak"
        leak_dir.mkdir()
        leak_con = sqlite3.connect(leak_dir / "bad.db")
        try:
            leak_con.execute("CREATE TABLE notes (txt TEXT)")
            leak_con.execute("INSERT INTO notes VALUES (?)", (planted_person,))
            leak_con.commit()
        finally:
            leak_con.close()
        assert shape.leaks(ro, leak_dir) > 0

        leak_auto_dir = tmp_path / "planted-auto-leak"
        leak_auto_dir.mkdir()
        leak_auto_con = sqlite3.connect(leak_auto_dir / "bad_auto.db")
        try:
            leak_auto_con.execute("CREATE TABLE notes (txt TEXT)")
            leak_auto_con.execute("INSERT INTO notes VALUES (?)", (orig_person_name,))
            leak_auto_con.commit()
        finally:
            leak_auto_con.close()
        assert shape.leaks(ro, leak_auto_dir) > 0
    finally:
        ro.close()

    # Build the full disguised archive and scan both SQLite tables and raw file bytes across the entire folder.
    disg_root = tmp_path / "disg-out"
    (disg_root / "data").mkdir(parents=True)
    (disg_root / "shape.json").write_text(json.dumps(extracted, ensure_ascii=False), encoding="utf-8")
    paths.activate_root(disg_root, demo=True, real_root=src_root)
    relations._READY.clear()
    demo.generate_from_shape(disg_root / "data" / "contacts.db", extracted, seed=29, avoid=avoid, quiet=True)

    con_d = db.connect()
    try:
        has_on = con_d.execute("SELECT 1 FROM sqlite_master WHERE name = 'owner_name'").fetchone()
        if has_on:
            assert con_d.execute("SELECT COUNT(*) FROM owner_name").fetchone()[0] == 0
        disg_names = {
            r[0] for r in con_d.execute("SELECT name FROM people WHERE name IS NOT NULL AND name != ''")
        }
        assert planted_person not in disg_names
        assert planted_org not in disg_names
        assert planted_me not in disg_names
        assert orig_person_name not in disg_names
    finally:
        con_d.close()

    ro_check = db.read_only(src_db)
    try:
        assert shape.leaks(ro_check, disg_root) == 0
    finally:
        ro_check.close()

    disg_files = [p for p in disg_root.rglob("*") if p.is_file()]
    assert any(p.name == "contacts.db" for p in disg_files)
    forbidden_bytes = [
        b"zulmira",
        b"quorvinal",
        b"brastomil",
        b"zarboquimel",
        b"xarbelina",
        b"grimalkin",
        orig_person_name.lower().encode("utf-8"),
    ]
    for fpath in disg_files:
        raw_lower = fpath.read_bytes().lower()
        for needle in forbidden_bytes:
            assert needle not in raw_lower, (fpath, needle)


def _http_json(
    base: str,
    path: str,
    *,
    method: str = "GET",
    body: dict | None = None,
    key: str | None = None,
) -> tuple[int, dict]:
    headers = {"Accept": "application/json", "Origin": base}
    if key:
        headers["X-Contatos-Key"] = key
    payload = None
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=payload, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read() or b"{}")


def test_post_person_name_http_route_codes_entities_and_errors(tmp_path, isolated_paths):
    root = tmp_path / "srv"
    (root / "data").mkdir(parents=True)
    paths.activate_root(root, demo=False)
    demo.generate(root / "data" / "contacts.db", n_people=65, quiet=True)

    con = db.connect()
    try:
        person_uid, person_orig = con.execute(
            "SELECT uid, name FROM people WHERE is_me = 0 AND kind = 'pessoa' ORDER BY id LIMIT 1"
        ).fetchone()
        org_uid, org_orig = con.execute(
            "SELECT uid, name FROM people WHERE is_me = 0 AND kind = 'organizacao' ORDER BY id LIMIT 1"
        ).fetchone()
        me_uid, me_orig = con.execute(
            "SELECT uid, name FROM people WHERE is_me = 1 LIMIT 1"
        ).fetchone()
        other_uid, other_orig = con.execute(
            "SELECT uid, name FROM people WHERE is_me = 0 AND kind = 'pessoa' AND uid != ? ORDER BY id LIMIT 1",
            (person_uid,),
        ).fetchone()
        actions.set_kind(con, other_uid, kinds.OUTRO)
    finally:
        con.close()

    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        # Unauthenticated request rejected with 401.
        st_unauth, _ = _http_json(base, f"/api/person/{person_uid}/name", method="POST", body={"name": "Teste"})
        assert st_unauth == 401

        # Save cleaned owner name on `pessoa`: returns neutral codes and structured fields only.
        st_ok, body_ok = _http_json(
            base,
            f"/api/person/{person_uid}/name",
            method="POST",
            body={"name": "  Clarice\t\x07Ventosa   Brastomil  "},
            key=srv.key,
        )
        assert st_ok == 200
        assert set(body_ok.keys()) == {"previous", "name", "name_auto", "source", "owner_said", "aliases", "gender"}
        assert body_ok["previous"] is None
        assert body_ok["name"] == "Clarice Ventosa Brastomil"
        assert body_ok["name_auto"] == person_orig
        assert body_ok["source"] == "owner"
        assert body_ok["owner_said"] == "Clarice Ventosa Brastomil"
        assert person_orig in body_ok["aliases"]
        assert body_ok["gender"] is not None and body_ok["gender"]["gender"] == "f"

        # Revert with `None` restores `name_auto` and reports `previous` + `source="auto"`.
        st_rev, body_rev = _http_json(
            base,
            f"/api/person/{person_uid}/name",
            method="POST",
            body={"name": None},
            key=srv.key,
        )
        assert st_rev == 200
        assert body_rev["previous"] == "Clarice Ventosa Brastomil"
        assert body_rev["name"] == person_orig
        assert body_rev["name_auto"] == person_orig
        assert body_rev["source"] == "auto"
        assert body_rev["owner_said"] is None

        # Works identically for `organizacao`, `outro`, and `is_me`.
        for target_uid, orig, chosen in (
            (org_uid, org_orig, "Oficina Xarbelina Exemplo"),
            (other_uid, other_orig, "Agente Automático Exemplo"),
            (me_uid, me_orig, "Eudoro Ventosa Exemplo"),
        ):
            st_e, res_e = _http_json(
                base,
                f"/api/person/{target_uid}/name",
                method="POST",
                body={"name": chosen},
                key=srv.key,
            )
            assert st_e == 200 and res_e["name"] == chosen and res_e["name_auto"] == orig
            assert res_e["source"] == "owner" and res_e["gender"] is None
            st_c, res_c = _http_json(
                base,
                f"/api/person/{target_uid}/name",
                method="POST",
                body={"name": "   "},
                key=srv.key,
            )
            assert st_c == 200 and res_c["name"] == orig and res_c["owner_said"] is None

        # Validation & not-found errors carry structured error codes.
        for bad_body in ({}, {"name": 42}, {"name": ["Clarice"]}):
            st_bad, err_bad = _http_json(
                base,
                f"/api/person/{person_uid}/name",
                method="POST",
                body=bad_body,
                key=srv.key,
            )
            assert st_bad == 400 and err_bad["code"] == "invalid_name"

        st_404, err_404 = _http_json(
            base,
            "/api/person/p000000000/name",
            method="POST",
            body={"name": "Ninguém"},
            key=srv.key,
        )
        assert st_404 == 404 and err_404["code"] == "not_found"
    finally:
        srv.shutdown()
        srv.server_close()
