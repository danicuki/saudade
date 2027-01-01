"""Building people on a small synthetic mailbox and address book. Every name, address and number is invented."""

import argparse
import json
import sqlite3

import pytest

from contacts import db, people, resolve

DAY = 86400
T0 = 1_400_000_000


class Box:
    """A hand-made archive: addresses with display names, address-book entries, one-to-one chats."""

    def __init__(self, path) -> None:
        self.con = sqlite3.connect(path)
        self.con.executescript(
            db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA + db.REGISTRY_SCHEMA + db.RAW_SCHEMA + db.CARD_SCHEMA
            + "CREATE TABLE message_flags (message_id INTEGER PRIMARY KEY, from_me, is_sent, is_draft, is_spam,"
              " is_trash, is_chat, is_bulk, n_rcpt);"
              "CREATE TABLE address_stats (address_id INTEGER PRIMARY KEY, n_in INTEGER, n_in_personal INTEGER,"
              " n_out INTEGER, n_out_small INTEGER, n_out_direct INTEGER, first_ts INTEGER, last_ts INTEGER,"
              " is_machine INTEGER);")
        self.n_msg = 0
        self.n_fill = 0

    def ident(self, kind: str, value: str) -> int:
        return db.identity_id(self.con, kind, value)

    def address(self, email: str, name: str | None = None, mine: int | None = None) -> int:
        aid = self.con.execute("INSERT INTO addresses(email, domain) VALUES (?, ?)", (email, email.split("@")[1])).lastrowid
        self.con.execute("INSERT INTO address_stats VALUES (?, 2, 2, 1, 1, 1, ?, ?, 0)", (aid, T0, T0 + DAY))
        if name:
            self.n_msg += 1
            self.con.execute("INSERT INTO messages(id, ts, body) VALUES (?, ?, 'oi')", (self.n_msg, T0))
            self.con.execute("INSERT INTO message_flags VALUES (?, 0, 0, 0, 0, 0, 0, 0, 1)", (self.n_msg,))
            self.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)", (self.n_msg, aid, name))
        if mine is not None:
            self.con.execute("INSERT INTO me(email, source, confirmed) VALUES (?, 'seed', ?)", (email, mine))
        return self.ident("email", email)

    def card(self, origin: str, name: str, *idents: str, source: str = "x") -> int:
        """idents: "kind:value"."""
        return db.add_card(self.con, origin, source, [(*i.split(":", 1), "", "") for i in idents], name=name)

    def chat(self, source: str, ident: int, first: int, last: int) -> None:
        tid = self.con.execute("INSERT INTO chat_threads(source, is_group) VALUES (?, 0)", (source,)).lastrowid
        self.con.execute("INSERT INTO chat_members VALUES (?, ?)", (tid, ident))
        for ts in (first, last):
            self.con.execute("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text)"
                             " VALUES (?, ?, ?, 0, 'text', 'oi')", (tid, ts, ident))

    def ingest(self, senders, at: int) -> None:
        """A mailbox ingest as `contacts ingest` writes it: fresh tables, ids in the order given,
        no flags or stats (`identify` computes those). senders: (email, display name, [bodies])."""
        for table in db.RAW_TABLES:
            self.con.execute(f"DROP TABLE IF EXISTS {table}")
        self.con.executescript(db.RAW_SCHEMA)
        n = 0
        for email, name, bodies in senders:
            aid = self.con.execute("INSERT INTO addresses(email, domain) VALUES (?, ?)",
                                   (email, email.split("@")[1])).lastrowid
            for body in bodies:
                mid = self.con.execute("INSERT INTO messages(ts, body) VALUES (?, ?)", (T0, body)).lastrowid
                self.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)", (mid, aid, name))
                n += 1
        db.set_meta(self.con, "ingested_messages", n)
        db.set_meta(self.con, "ingested_at", at)
        self.con.commit()

    def fillers(self, n: int, first: str | None = None, last: str | None = None) -> None:
        """People with names of their own, so that name frequencies mean something."""
        letters = "bcdfghjklmnpqrstvwxz"
        for _ in range(n):
            i = self.n_fill = self.n_fill + 1
            tag = letters[i % 20] + letters[i // 20 % 20]
            self.card("agenda", f"{first or 'Fil' + tag + 'a'} {last or 'Ler' + tag + 'o'}", f"phone:+5511970{i:06d}")

    def build(self) -> sqlite3.Connection:
        self.con.commit()
        people.build_people()
        return self.con

    def people_of(self, iid: int) -> list[int]:
        return [r[0] for r in self.con.execute("SELECT person_id FROM person_identities WHERE identity_id = ?", (iid,))]

    def person(self, iid: int) -> int:
        found = self.people_of(iid)
        assert len(found) == 1, found
        return found[0]

    def idents(self, pid: int) -> set[int]:
        return {r[0] for r in self.con.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (pid,))}


@pytest.fixture
def box(tmp_path, monkeypatch):
    from contacts import closeness, interactions

    monkeypatch.setattr(db, "DB", tmp_path / "people.db")
    monkeypatch.setattr(closeness, "build", lambda con: None)      # not what these tests are about
    monkeypatch.setattr(interactions, "build", lambda con: None)
    b = Box(tmp_path / "people.db")
    b.fillers(40)
    yield b
    b.con.close()


@pytest.fixture
def identity(tmp_path, monkeypatch):
    """`contacts identify` with the owner's seed address in an invented config."""
    from contacts import identity

    config = tmp_path / "config.json"
    config.write_text(json.dumps({"me": ["eu@exemplo.example"]}))
    monkeypatch.setattr(identity, "CONFIG", config)
    return identity


def test_exact_name_joins_rare_names_only_and_never_two_accounts(box):
    # A rare name: an address and a LinkedIn connection are one person.
    wolf = box.address("wolf@musica.example", "Wolfgang Mozartino")
    box.card("linkedin", "Wolfgang Mozartino", "linkedin:wolfgang-mozartino")
    wolf_li = box.ident("linkedin", "wolfgang-mozartino")
    # Two LinkedIn connections with one rare name are two people: neither takes the address.
    teo = box.address("teo@exemplo.example", "Teodoro Quimbaya")
    box.card("linkedin", "Teodoro Quimbaya", "linkedin:teodoro-quimbaya-aaa")
    box.card("linkedin", "Teodoro Quimbaya", "linkedin:teodoro-quimbaya-bbb")
    # An initial is not a full name.
    ana_s = box.address("anas@exemplo.example", "Ana S.")
    box.card("agenda", "Ana S.", "phone:+5511955550001")
    # A usual name: two senders called Ana Souza are not one person on the name alone.
    box.fillers(10, first="Ana")
    box.fillers(10, last="Souza")
    souza_1 = box.address("ana.souza@um.example", "Ana Souza")
    souza_2 = box.address("asouza@dois.example", "Ana Souza")
    # Two numbers chatting on WhatsApp at the same time are two people; one after the other, a new number.
    for name, a, b, second_from in (("Bartolomeu Zanzibar", "+5511911110001", "+5511911110002", T0 + 200 * DAY),
                                    ("Clotilde Yrigoyen", "+5511922220001", "+5511922220002", T0 + 800 * DAY)):
        box.card("whatsapp", name, f"phone:{a}")
        box.card("whatsapp", name, f"phone:{b}")
        box.chat("whatsapp", box.ident("phone", a), T0, T0 + 700 * DAY)
        box.chat("whatsapp", box.ident("phone", b), second_from, second_from + 700 * DAY)
    # The owner saved two entries with one name and different numbers: two people.
    box.card("agenda", "Dagoberto Wuppertal", "phone:+5511933330001")
    box.card("agenda", "Dagoberto Wuppertal", "phone:+5511933330002")
    # A near name bridging a phone-less and an email-less part, each with its own LinkedIn: two people.
    box.card("linkedin", "Ernesto Vasquinho", "linkedin:ernesto-v-1")
    box.card("linkedin", "Ernesto Maria Vasquinho", "linkedin:ernesto-v-2", "email:ernesto@exemplo.example")
    box.address("ernesto@exemplo.example", "Ernesto Maria Vasquinho")
    con = box.build()

    assert box.person(wolf) == box.person(wolf_li)
    assert con.execute("SELECT merged_by FROM people WHERE id = ?", (box.person(wolf),)).fetchone() == ("name",)
    assert con.execute(
        "SELECT COUNT(*) FROM (SELECT pi.person_id FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
        " WHERE i.kind = 'linkedin' GROUP BY 1 HAVING COUNT(*) > 1)").fetchone() == (0,)
    assert box.idents(box.person(teo)) == {teo}
    assert box.idents(box.person(ana_s)) == {ana_s}
    assert box.person(souza_1) != box.person(souza_2)
    phone = lambda v: box.person(box.ident("phone", v))  # noqa: E731
    assert phone("+5511911110001") != phone("+5511911110002")   # in parallel
    assert phone("+5511922220001") == phone("+5511922220002")   # one after the other
    assert phone("+5511933330001") != phone("+5511933330002")
    assert box.person(box.ident("linkedin", "ernesto-v-1")) != box.person(box.ident("linkedin", "ernesto-v-2"))


def test_nobody_joins_the_owner_by_name_and_his_no_holds(box):
    me = box.address("duarte@eu.example", "Duarte Exemplar Fontes", mine=1)
    box.card("agenda", "Duarte Exemplar Fontes", "email:duarte@eu.example", "phone:+5511944440001")
    stranger = box.address("dfontes@outro.example", "Duarte Exemplar Fontes")
    box.card("linkedin", "Duarte Exemplar Fontes", "linkedin:duarte-fontes-homonimo")
    not_mine = box.address("duarte.f@velho.example", "Duarte Exemplar Fontes", mine=0)  # "não é meu"
    box.card("facebook", "Duarte Fontes", "email:duarte@eu.example", "email:duarte.f@velho.example",
             source="contacts_uploaded")                                                # lists both
    con = box.build()

    owner = con.execute("SELECT id FROM people WHERE is_me = 1").fetchone()[0]
    assert box.idents(owner) == {me, box.ident("phone", "+5511944440001")}
    assert box.people_of(stranger) != [owner] and box.people_of(not_mine) == [box.person(not_mine)] != [owner]
    assert owner not in box.people_of(box.ident("linkedin", "duarte-fontes-homonimo"))


def test_a_card_with_both_sides_of_a_pair_kept_apart_is_split(box):
    ana = box.address("ana@exemplo.example", "Ana Souza")
    carlos_card = box.card("agenda", "Carlos Lima", "phone:+5511955554444")
    carlos = box.ident("phone", "+5511955554444")
    box.con.execute("INSERT INTO link_decisions VALUES (?, ?, 0)", (min(ana, carlos), max(ana, carlos)))
    shared = box.card("facebook", "Carlos Lima", "email:ana@exemplo.example", "phone:+5511955554444",
                      source="contacts_uploaded")  # a later import lists both on one entry
    con = box.build()

    assert len(box.people_of(ana)) == 1 and len(box.people_of(carlos)) == 1
    assert box.person(ana) != box.person(carlos)
    assert box.person(carlos) in {r[0] for r in con.execute("SELECT person_id FROM person_cards WHERE card_id = ?",
                                                                (carlos_card,))}
    cards = {r[0] for r in con.execute("SELECT id FROM cards")}
    assert {r[0] for r in con.execute("SELECT card_id FROM person_cards")} <= cards and shared in {
        r[0] for r in con.execute("SELECT card_id FROM person_cards")}
    # The split entry's name is Carlos's: it does not name Ana, who keeps the name she writes with.
    names = dict(con.execute("SELECT id, name FROM people"))
    assert names[box.person(ana)] == "Ana Souza" and names[box.person(carlos)] == "Carlos Lima"


def test_a_merge_keeps_the_uid_the_owner_acted_on_and_follows_the_other():
    con = sqlite3.connect(":memory:")
    con.executescript("CREATE TABLE contact_log (uid TEXT, ts INTEGER);"
                      "CREATE TABLE people (id INTEGER PRIMARY KEY, uid TEXT);")

    def build(groups):
        uids = people.assign_uids(con, groups)
        con.execute("DELETE FROM people")
        con.executemany("INSERT INTO people VALUES (?, ?)", uids.items())
        return uids

    first = build({1: {10}, 2: {20, 21}})        # P: an email; Q: a phone and its WhatsApp
    u, v = first[1], first[2]
    con.execute("INSERT INTO contact_log VALUES (?, 1)", (u,))   # the owner wrote to P
    merged = build({1: {10, 20, 21}})
    assert merged == {1: u}                       # not Q's, although Q had more identities
    assert people.uid_aliases(con) == {v: u} and people.live_uid(con, v) == u and people.live_uid(con, u) == u
    assert people.live_uid(con, "pnaoexiste") is None
    again = build({1: {10}, 2: {20, 21}})        # the owner split them: each takes its own uid back
    assert again == {1: u, 2: v} and people.uid_aliases(con) == {}

    w = build({1: {10}, 2: {20, 21}, 3: {30}})[3]
    assert build({1: {10}, 3: {20, 21, 30}}) == {1: u, 3: v}          # no action on either: the bigger side's
    assert people.uid_aliases(con) == {w: v}
    assert build({3: {10, 20, 21, 30}}) == {3: u}                      # chains are followed
    assert people.uid_aliases(con) == {v: u, w: u}
    assert build({1: {10}, 2: {20, 21}, 3: {30}}) == {1: u, 2: v, 3: w}


def test_the_owner_can_undo_or_keep_what_was_joined_without_him(box):
    wolf = box.address("wolf@musica.example", "Wolfgang Mozartino")
    box.card("linkedin", "Wolfgang Mozartino", "linkedin:wolfgang-mozartino")
    wolf_li = box.ident("linkedin", "wolfgang-mozartino")
    xio = box.address("xio@uni.example", "Xiomara Albuquerqua")
    box.card("agenda", "Xiomara Albuquerqua", "phone:+5511966660001")
    xio_phone = box.ident("phone", "+5511966660001")
    con = box.build()
    assert box.person(wolf) == box.person(wolf_li) and box.person(xio) == box.person(xio_phone)

    links = resolve.person_links(con, box.person(wolf))
    assert [(x["evidence"], set(x["a"]) | set(x["b"])) for x in links] == [("name", {wolf, wolf_li})]
    items = resolve.merged_pairs_for_review(con, limit=10)
    assert len(items) == resolve.merged_pairs_count(con) == 2
    item = next(i for i in items if {i["ident_a"], i["ident_b"]} == {wolf, wolf_li})
    assert item["evidence"] == "name" and item["uid"] and item["candidate"] is None
    sides = {s["identity_id"]: s for s in (item["a"], item["b"])}
    assert [x["value"] for x in sides[wolf]["identities"]] == ["wolf@musica.example"]
    assert sides[wolf_li]["names"] == ["Wolfgang Mozartino"] and sides[wolf_li]["cards"][0]["origin"] == "linkedin"
    uid = item["uid"]

    resolve.decide_merge(con, item["ident_a"], item["ident_b"], False)        # not the same person
    other = next(i for i in items if i is not item)
    resolve.decide_merge(con, other["ident_b"], other["ident_a"], True)       # this one is
    assert resolve.merged_pairs_count(con) == 0                               # both ruled, before any rebuild
    with pytest.raises(KeyError):
        resolve.decide_merge(con, wolf, xio, False)

    con = box.build()
    assert box.person(wolf) != box.person(wolf_li)
    assert uid in {con.execute("SELECT uid FROM people WHERE id = ?", (box.person(i),)).fetchone()[0]
                   for i in (wolf, wolf_li)}
    assert con.execute("SELECT merged_by FROM people WHERE id = ?", (box.person(xio),)).fetchone() == ("owner",)
    assert resolve.merged_pairs_for_review(con) == []

    # From a person's page: the owner picks the identities that are someone else.
    box.con.execute("INSERT OR REPLACE INTO link_decisions VALUES (?, ?, 1)", (min(wolf, wolf_li), max(wolf, wolf_li)))
    con = box.build()
    assert box.person(wolf) == box.person(wolf_li)
    pid = box.person(wolf)
    uid = con.execute("SELECT uid FROM people WHERE id = ?", (pid,)).fetchone()[0]
    for bad in ([], [wolf, wolf_li], [xio], ["x"]):
        with pytest.raises(ValueError):
            resolve.split(con, uid, bad)
    with pytest.raises(KeyError):
        resolve.split(con, "pnaoexiste", [wolf])
    done = resolve.split(con, uid, [wolf_li])
    assert done == {"uid": uid, "pairs": 1, "keep": 1, "apart": 1}
    assert con.execute("SELECT same FROM link_decisions WHERE a = ? AND b = ?",
                       (min(wolf, wolf_li), max(wolf, wolf_li))).fetchone() == (0,)
    box.build()
    assert box.person(wolf) != box.person(wolf_li)


def test_merge_sides_cover_the_person():
    """Each link of a person splits its nodes in exactly two sides."""
    nodes = ["a", "b", "c", "d"]
    edges = [("a", "b", "card", 1, 2), ("b", "c", "name", 2, 3), ("a", "d", "approx", 1, 4)]
    rows = people._merge_rows(9, nodes, edges, lambda n: [{"a": 1, "b": 2, "c": 3, "d": 4}[n]])
    sides = {r[2]: (json.loads(r[5]), json.loads(r[6])) for r in rows}
    assert sides == {"card": ([1, 4], [2, 3]), "name": ([1, 2, 4], [3]), "approx": ([1, 2, 3], [4])}


def test_top_shows_what_the_owner_said_over_all_identities(tmp_path, monkeypatch, capsys):
    """After merges one person can carry the owner's word on two identities: both count."""
    from contacts import classify, closeness

    monkeypatch.setattr(db, "DB", tmp_path / "top.db")
    con = db.connect()
    con.executescript(db.PEOPLE_SCHEMA + closeness.SCHEMA)
    classify.ensure_schema(con)
    con.execute("INSERT INTO people(id, uid, name) VALUES (1, 'u1', 'Pessoa Inventada')")
    con.executemany("INSERT INTO person_identities VALUES (1, ?)", [(10,), (11,)])
    con.execute("INSERT INTO closeness VALUES (1, 40, 50, '2020-01', '2022-01', '2019-01-01', '2026-01-01', 99)")
    con.execute("INSERT INTO profile_overrides(anchor, roles) VALUES (10, ?)", (json.dumps({"amigo": "atual"}),))
    con.execute("INSERT INTO profile_overrides(anchor, roles) VALUES (11, ?)",
                (json.dumps({"prestador_de_servico": "passado"}),))
    con.commit()
    con.close()
    people.print_top(5)
    line = capsys.readouterr().out.splitlines()[1]
    assert "[amigo, ex-prestador de serviço]" in line


def test_a_new_ingest_redoes_the_signature_cache_and_waits_for_identify(box, identity):
    """Every ingest renumbers the addresses: a phone cached from signatures follows its sender's
    address, not the old id, and people are not built on another ingest's flags and stats."""
    box.card("agenda", "", "phone:+5511988881111")  # a number saved without a name
    phone = box.ident("phone", "+5511988881111")
    signed = "Abraço,\nRita\n+55 11 98888-1111"
    rita = ("rita@um.example", "Rita Quintanilha", ["oi", signed, signed])
    beto = ("beto@dois.example", None, ["oi", "tudo certo?"])
    box.ingest([rita, beto], 1000)
    with pytest.raises(SystemExit, match="contacts identify"):
        box.build()
    identity.identify()
    con = box.build()
    rita_id, beto_id = box.ident("email", rita[0]), box.ident("email", beto[0])
    assert box.person(rita_id) == box.person(phone)
    assert con.execute("SELECT merged_by FROM people WHERE id = ?", (box.person(phone),)).fetchone() == ("signature",)

    box.ingest([beto, rita], 2000)  # a new Takeout: the same senders under each other's old ids
    with pytest.raises(SystemExit, match="contacts identify"):
        box.build()
    with pytest.raises(SystemExit, match="contacts identify"):  # nor are matches looked for on it
        resolve.run(argparse.Namespace(cmd="matches"))
    db.set_meta(box.con, "ingest_state", "running")  # an ingest still running, or stopped midway
    box.con.commit()
    with pytest.raises(SystemExit, match="contacts ingest"):
        identity.identify()
    db.set_meta(box.con, "ingest_state", "done")
    box.con.commit()
    identity.identify()
    box.build()
    assert box.person(rita_id) == box.person(phone) != box.person(beto_id)
    assert box.idents(box.person(beto_id)) == {beto_id}


def test_an_unreviewed_namesake_address_is_not_the_owners(box, identity, capsys):
    """An address found only because it sends under the owner's display name may be a namesake:
    until he confirms it, its mail is not his and it does not join him."""
    owner = ("eu@exemplo.example", "Duarte Exemplar Fontes", ["oi", "tudo bem?", "abraço"])
    namesake = ("duarte@outro.example", "Duarte Exemplar Fontes", ["olá", "segue o arquivo"])
    box.ingest([owner, namesake], 1000)
    identity.identify()
    last = capsys.readouterr().out.strip().splitlines()[-1]  # the pending count closes the run
    assert last.startswith("1 endereço(s) aguardando sua conferência") and "contacts me --review" in last
    con = box.con
    assert con.execute("SELECT source, confirmed FROM me WHERE email = ?", (namesake[0],)).fetchone() == ("name", None)
    from_me = dict(con.execute(
        "SELECT ad.email, MAX(f.from_me) FROM message_flags f JOIN message_addresses a ON a.message_id = f.message_id"
        " JOIN addresses ad ON ad.id = a.address_id GROUP BY ad.email"))
    assert from_me == {owner[0]: 1, namesake[0]: 0}
    box.build()
    other = box.ident("email", namesake[0])
    assert con.execute("SELECT is_me FROM people WHERE id = ?", (box.person(other),)).fetchone() == (0,)

    con.execute("UPDATE me SET confirmed = 1 WHERE email = ?", (namesake[0],))  # he says it is his
    con.commit()
    identity.identify()
    box.build()
    assert con.execute("SELECT is_me FROM people WHERE id = ?", (box.person(other),)).fetchone() == (1,)


def test_the_owners_number_on_someone_elses_contact_stays_his(box):
    box.address("duarte@eu.example", "Duarte Exemplar Fontes", mine=1)
    box.card("agenda", "Duarte Exemplar Fontes", "email:duarte@eu.example", "phone:+5511944440001")
    mine = box.ident("phone", "+5511944440001")
    # His own number in a chat contact saved under another (longer) name.
    box.card("telegram", "Zeferino Bastos de Albuquerque Neto", "phone:+5511944440001")
    # A friend's entry that also lists his number (a shared line) keeps her own number only.
    box.card("agenda", "Hermengarda Lobo", "phone:+5511944440001", "phone:+5511944440002")
    # A "same person" between his number and someone else (a candidate shown for that contact).
    ludovico = box.address("ludovico@outro.example", "Ludovico Prata")
    box.con.execute("INSERT INTO link_decisions VALUES (?, ?, 1)", (min(mine, ludovico), max(mine, ludovico)))
    # Someone with no display name who passes his number on in their own emails.
    anon = box.address("contato@terceiro.example")
    for _ in range(2):
        box.n_msg += 1
        box.con.execute("INSERT INTO messages(id, ts, body) VALUES (?, ?, ?)",
                        (box.n_msg, T0, "Liga pro Duarte: +55 11 94444-0001"))
        box.con.execute("INSERT INTO message_flags VALUES (?, 0, 0, 0, 0, 0, 0, 0, 1)", (box.n_msg,))
        box.con.execute("INSERT INTO message_addresses SELECT ?, id, 'from', NULL FROM addresses WHERE email = ?",
                        (box.n_msg, "contato@terceiro.example"))
    con = box.build()

    owner = con.execute("SELECT id FROM people WHERE is_me = 1").fetchone()[0]
    assert box.people_of(mine) == [owner]
    assert con.execute("SELECT name FROM people WHERE id = ?", (owner,)).fetchone() == ("Duarte Exemplar Fontes",)
    assert box.idents(box.person(box.ident("phone", "+5511944440002"))) == {box.ident("phone", "+5511944440002")}
    assert box.person(ludovico) != owner and box.idents(box.person(anon)) == {anon}
    assert con.execute("SELECT COUNT(*) FROM people p WHERE NOT EXISTS ("
                       "SELECT 1 FROM person_identities pi WHERE pi.person_id = p.id)").fetchone() == (0,)


def test_an_email_listed_by_two_differently_named_entries_joins_neither(box):
    family = box.address("familia@casa.example", "Familia Prado")
    box.card("agenda", "Rodolfo Prado", "email:familia@casa.example", "phone:+5511977770001")
    box.card("agenda", "Ines Moraes", "email:familia@casa.example", "phone:+5511977770002")
    # One person's two entries, with compatible names, still join the address they list.
    tito = box.address("tito@exemplo.example", "Tito Barreto")
    box.card("agenda", "Tito Barreto", "email:tito@exemplo.example", "phone:+5511977770003")
    box.card("facebook", "Tito", "email:tito@exemplo.example", source="contacts_uploaded")
    box.build()

    rodolfo, ines = (box.person(box.ident("phone", v)) for v in ("+5511977770001", "+5511977770002"))
    assert rodolfo != ines and box.idents(box.person(family)) == {family}
    assert box.people_of(family) == [box.person(family)]
    assert box.person(tito) == box.person(box.ident("phone", "+5511977770003"))


def test_a_near_name_bridges_a_phone_and_an_email_only_when_rare(box):
    box.fillers(50)                 # enough names that two carrying one make it rare
    box.fillers(30, first="Pedro")
    box.fillers(30, last="Almeida")
    xio = box.address("xiomara@uni.example", "Xiomara Albuquerqua")
    box.card("agenda", "Xiomara Bento Albuquerqua", "phone:+5511966660001")
    pedro = box.address("pedro@exemplo.example", "Pedro Almeida")              # a usual name
    box.card("agenda", "Pedro Henrique Almeida", "phone:+5511966660002")
    wolf = box.address("wolf@musica.example", "Wolfgang Mozartino")            # rare, but no phone
    box.card("linkedin", "Wolfgang Amadeus Mozartino", "linkedin:wolfgang-mozartino")
    con = box.build()

    phone = lambda v: box.person(box.ident("phone", v))  # noqa: E731
    assert box.person(xio) == phone("+5511966660001")
    assert con.execute("SELECT merged_by FROM people WHERE id = ?", (box.person(xio),)).fetchone() == ("approx",)
    assert box.person(pedro) != phone("+5511966660002")
    assert box.person(wolf) != box.person(box.ident("linkedin", "wolfgang-mozartino"))


def test_people_with_only_a_name_keep_their_uid_when_the_mailbox_grows(box):
    box.card("agenda", "Genoveva Quaresma")       # entries with a name and nothing else
    box.card("agenda", "Florisvaldo Antunes")
    box.address("um@exemplo.example", "Primeiro Remetente")
    con = box.build()
    bare = ("SELECT p.name, p.uid FROM people p WHERE NOT EXISTS ("
            "SELECT 1 FROM person_identities pi WHERE pi.person_id = p.id)")
    before = dict(con.execute(bare))
    assert set(before) == {"Genoveva Quaresma", "Florisvaldo Antunes"}
    box.address("dois@exemplo.example", "Segundo Remetente")  # one more correspondent: later ids shift
    con = box.build()
    assert dict(con.execute(bare)) == before


def _mail(box, sender_aid: int, roles: dict, name: str | None = None, bulk: int = 0, list_id: str | None = None) -> None:
    """One received mail: from `sender_aid`, with {role: [address ids]}."""
    box.n_msg += 1
    box.con.execute("INSERT INTO messages(id, ts, body, list_id) VALUES (?, ?, 'oi', ?)", (box.n_msg, T0, list_id))
    box.con.execute("INSERT INTO message_flags VALUES (?, 0, 0, 0, 0, 0, 0, ?, 1)", (box.n_msg, bulk))
    box.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)", (box.n_msg, sender_aid, name))
    for role, aids in roles.items():
        for aid in aids:
            box.con.execute("INSERT INTO message_addresses VALUES (?, ?, ?, NULL)", (box.n_msg, aid, role))


def _aid(box, email: str) -> int:
    return box.con.execute("SELECT id FROM addresses WHERE email = ?", (email,)).fetchone()[0]


def test_a_personal_reply_to_is_the_senders_own_address(box):
    work = box.address("bia@obra.example", "Bia Quintanilha")
    box.con.execute("INSERT INTO addresses(email, domain) VALUES ('bia.q@pessoal.example', 'pessoal.example')")
    _mail(box, _aid(box, "bia@obra.example"), {"reply_to": [_aid(box, "bia.q@pessoal.example")]}, "Bia Quintanilha")
    box.build()
    home = box.ident("email", "bia.q@pessoal.example")
    assert box.person(home) == box.person(work)


def test_a_sender_whose_reply_to_changes_every_mail_joins_nobody(box):
    """A newsletter tool that answers to each recipient: one sender, many Reply-To addresses."""
    tool = box.address("katia@mentoria.example", "Kátia Mentora")
    sender = _aid(box, "katia@mentoria.example")
    others = []
    for n, name in enumerate(("Ana Brisola", "Caio Durvalino", "Edu Ferrabraz", "Gil Hortelano", "Ivo Jaburandi")):
        others.append(box.address(f"pessoa{n}@lugar{n}.example", name))
        _mail(box, sender, {"reply_to": [_aid(box, f"pessoa{n}@lugar{n}.example")]}, "Kátia Mentora")
    box.build()
    assert len({box.person(i) for i in others}) == 5
    assert all(box.person(i) != box.person(tool) for i in others)


def test_a_relayed_reply_to_becomes_a_person_named_from_the_relay(box):
    relay = box.con.execute("INSERT INTO addresses(email, domain) VALUES ('comments@docs.example', 'docs.example')").lastrowid
    box.con.execute("INSERT INTO address_stats VALUES (?, 50, 0, 0, 0, 0, ?, ?, 1)", (relay, T0, T0))
    box.con.execute("INSERT INTO addresses(email, domain) VALUES ('teo.v@pessoal.example', 'pessoal.example')")
    _mail(box, relay, {"reply_to": [_aid(box, "teo.v@pessoal.example")]}, "Teodoro Valquíria (via Docs)")
    box.build()
    pid = box.person(box.ident("email", "teo.v@pessoal.example"))
    assert box.con.execute("SELECT name FROM people WHERE id = ?", (pid,)).fetchone()[0] == "Teodoro Valquíria"


def test_mailing_lists_are_not_people(box):
    # Many people write to a list that never writes a mail of its own.
    lista = box.address("professores@escola.example")
    writers = [box.address(f"prof{n}@escola.example", f"Professor Numero{n}") for n in range(12)]
    for n in range(12):
        _mail(box, _aid(box, f"prof{n}@escola.example"), {"to": [_aid(box, "professores@escola.example")]})
    # A List-Id names another list.
    grupo = box.address("turma2010@grupos.example")
    _mail(box, _aid(box, "prof0@escola.example"), {"to": [_aid(box, "turma2010@grupos.example")]},
          list_id="Turma <turma2010.grupos.example>")
    box.build()
    assert box.people_of(lista) == [] and box.people_of(grupo) == []
    assert all(box.people_of(w) for w in writers)
    why = dict(box.con.execute("SELECT email, why FROM email_lists"))
    assert why["turma2010@grupos.example"] == "List-Id" and "professores@escola.example" in why


def test_inferred_unions_never_build_a_giant_person():
    groups = people._Groups()
    nodes = [("a", n) for n in range(people.MAX_NODES + 10)]
    for a in nodes:
        groups.find(a)
    joined = sum(groups.union(nodes[0], b, "written") for b in nodes[1:])
    assert joined == people.MAX_NODES - 1 and groups.vetoed["grande demais"] == 10
    assert groups.union(nodes[0], nodes[-1], "card")  # an address-book card still may


def test_list_servers_and_dash_l_addresses_are_lists(box):
    a = box.address("pesquisa@googlegroups.com", "Grupo Pesquisa")
    b = box.address("intro101-l@dept.example", "INTRO101")
    box.build()
    assert box.people_of(a) == [] and box.people_of(b) == []


def test_a_reply_to_under_another_persons_name_is_not_the_senders(box):
    """An assistant writes for the boss: the Reply-To carries the boss's name."""
    helper = box.address("assistente@firma.example", "Rosana Quixadá")
    box.con.execute("INSERT INTO addresses(email, domain) VALUES ('chefe@firma.example', 'firma.example')")
    chefe = _aid(box, "chefe@firma.example")
    box.con.execute("INSERT INTO address_stats VALUES (?, 2, 2, 1, 1, 1, ?, ?, 0)", (chefe, T0, T0 + DAY))
    box.n_msg += 1
    box.con.execute("INSERT INTO messages(id, ts, body) VALUES (?, ?, 'oi')", (box.n_msg, T0))
    box.con.execute("INSERT INTO message_flags VALUES (?, 0, 0, 0, 0, 0, 0, 0, 1)", (box.n_msg,))
    box.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', 'Rosana Quixadá')",
                    (box.n_msg, _aid(box, "assistente@firma.example")))
    box.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'reply_to', 'Tibúrcio Andaraí')", (box.n_msg, chefe))
    box.build()
    assert box.person(box.ident("email", "chefe@firma.example")) != box.person(helper)


def test_an_address_the_owner_wrote_to_alone_is_never_a_list(box):
    pessoa = box.address("leitora@obra.example")
    box.con.execute("UPDATE address_stats SET n_out_direct = 3 WHERE address_id = ?", (_aid(box, "leitora@obra.example"),))
    for n in range(12):
        box.address(f"colega{n}@obra.example", f"Colega Numero{n}")
        _mail(box, _aid(box, f"colega{n}@obra.example"), {"to": [_aid(box, "leitora@obra.example")]})
    box.build()
    assert box.people_of(pessoa)


def test_an_address_that_only_receives_list_mail_is_a_list(box):
    lista = box.address("orientados@uni.example")
    box.con.execute("UPDATE address_stats SET n_out_direct = 1 WHERE address_id = ?", (_aid(box, "orientados@uni.example"),))
    prof = box.address("prof@uni.example", "Professor Orientador")
    for _ in range(6):
        _mail(box, _aid(box, "prof@uni.example"), {"to": [_aid(box, "orientados@uni.example")]}, list_id="<grupo.uni.example>")
    box.build()
    assert box.people_of(lista) == [] and box.people_of(prof)


def test_a_business_is_told_by_its_name_or_its_desk_address(tmp_path):
    import sqlite3
    from contacts import orgs
    con = sqlite3.connect(tmp_path / "o.db")
    con.executescript(db.CURATED_SCHEMA + db.PEOPLE_SCHEMA)
    def person(pid, name, email):
        iid = db.identity_id(con, "email", email)
        con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, 0)", (pid, f"u{pid}", name))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
    person(1, "Beauty Bar Tolentino", "agenda@beautybar.example")
    person(2, "", "reservas@hotelzinho.example")
    person(3, "Yoav Bar", "yoav@mail.example")
    person(4, "Ana Souza", "ana@mail.example")
    person(5, "Acme via Assinaturas", "docs@assinaturas.example")    # a service sending on someone's behalf
    person(6, "", "ajuda@servico.example")                           # a Helô Tamburini
    person(7, "Ana Souza via Forum", "ana.souza@mail.example")      # a person relayed: the domain is not "forum"
    assert orgs.name_rules(con) == 4
    judged = {r[0] for r in con.execute("SELECT pi.person_id FROM person_org g JOIN person_identities pi ON pi.identity_id = g.anchor")}
    assert judged == {1, 2, 5, 6}


def test_a_plain_person_name_is_never_a_company(tmp_path):
    import sqlite3
    from contacts import orgs
    con = sqlite3.connect(tmp_path / "g.db")
    con.executescript(db.CURATED_SCHEMA + db.PEOPLE_SCHEMA + orgs.SCHEMA)
    names = ["Rodrigo Mattar", "João Silva Advogados", "Acme"] + [f"Rodrigo Teste{i}" for i in range(8)] + [f"João X{i}" for i in range(8)]
    for pid, name in enumerate(names, start=1):
        iid = db.identity_id(con, "email", f"p{pid}@x.example")
        con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, 0)", (pid, f"u{pid}", name))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
    for pid in (1, 2, 3):
        con.execute("INSERT INTO person_org VALUES (?, 0.99, 'modelo', 0)", (pid,))
    assert orgs.person_name_guard(con) == 1
    assert dict(con.execute("SELECT anchor, p FROM person_org")) == {1: 0.2, 2: 0.99, 3: 0.99}


def test_a_system_writing_in_the_owners_name_is_not_a_person(box, identity):
    me = box.address("eu@exemplo.example", "Eu Mesmo Dono", mine=1)
    relay = box.address("buzz+abc123@relay.example", "Eu Mesmo Dono")
    friend = box.address("amiga@exemplo.example", "Amiga Verdadeira")
    box.build()
    assert box.people_of(relay) == [] and box.people_of(friend)


def test_decisions_waiting_are_those_the_last_build_did_not_read(box):
    ana = box.address("ana@exemplo.example", "Anabela Quintarelli")
    beto = box.address("beto@outro.example", "Betino Ravasqueira")
    carla = box.address("carla@terceiro.example", "Carlota Uzbequiana")
    pair = lambda x, y: (min(x, y), max(x, y))  # noqa: E731
    box.con.execute("INSERT INTO link_decisions VALUES (?, ?, 1)", pair(ana, beto))
    box.con.commit()
    assert people.decisions_waiting(box.con) == 1        # no people yet: every decision waits
    con = box.build()
    assert box.person(ana) == box.person(beto)
    assert people.decisions_waiting(con) == 0            # the build followed it

    con.execute("INSERT INTO link_decisions VALUES (?, ?, 0)", pair(ana, carla))           # a new one
    assert people.decisions_waiting(con) == 1
    con.execute("UPDATE link_decisions SET same = 0 WHERE a = ? AND b = ?", pair(ana, beto))  # a change
    assert people.decisions_waiting(con) == 2
    con.execute("DELETE FROM link_decisions WHERE a = ? AND b = ?", pair(ana, carla))         # undone at once
    con.execute("DELETE FROM link_decisions WHERE a = ? AND b = ?", pair(ana, beto))          # taken back
    assert people.decisions_waiting(con) == 1

    # A base built before the record existed: what the people on screen contradict.
    con.execute("DROP TABLE applied_decisions")
    con.execute("INSERT INTO link_decisions VALUES (?, ?, 1)", pair(ana, beto))     # followed: together
    con.execute("INSERT INTO link_decisions VALUES (?, ?, 1)", pair(ana, carla))    # not yet: apart
    assert people.decisions_waiting(con) == 1
    con.execute("UPDATE link_decisions SET same = 0 WHERE a = ? AND b = ?", pair(ana, beto))  # still together
    assert people.decisions_waiting(con) == 2


def test_me_identities_joins_non_email_accounts_to_owner_and_survives_rebuilds(box):
    from contacts import backup
    from contacts.web import actions

    me_email = box.address("duarte@eu.example", "Duarte Exemplar Fontes", mine=1)
    box.card("agenda", "Duarte Exemplar Fontes", "email:duarte@eu.example")
    # A separate contact carrying only non-email identities of the owner.
    box.card("telegram", "Duarte Celular", "phone:+5511944449999", "telegram:987654321")
    # Another person's card that happens to list the owner's claimed phone alongside her own.
    box.card("agenda", "Beatriz Amiga", "phone:+5511944449999", "phone:+5511944448888")
    con = box.build()

    owner_before = con.execute("SELECT id FROM people WHERE is_me = 1").fetchone()[0]
    tg_id = box.ident("telegram", "987654321")
    my_phone = box.ident("phone", "+5511944449999")
    bia_phone = box.ident("phone", "+5511944448888")
    other_pid = box.person(tg_id)
    assert other_pid != owner_before
    other_uid = con.execute("SELECT uid FROM people WHERE id = ?", (other_pid,)).fetchone()[0]

    res = actions.this_is_me(con, other_uid)
    assert res["emails"] == 0 and res["others"] == 2
    assert con.execute("SELECT COUNT(*) FROM link_decisions").fetchone()[0] == 0
    assert {r[0] for r in con.execute("SELECT identity_id FROM me_identities")} == {tg_id, my_phone}
    assert people.decisions_waiting(con) == 2

    # Backup exports me_identities as portable [kind, value] pairs.
    exported = backup.export(con)["tables"]["me_identities"]["rows"]
    assert {tuple(row[0]) for row in exported} == {("telegram", "987654321"), ("phone", "+5511944449999")}

    # Rebuild: claimed non-email identities join is_me = 1 and survive a second rebuild.
    for _ in range(2):
        con = box.build()
        owner = con.execute("SELECT id FROM people WHERE is_me = 1").fetchone()[0]
        assert {me_email, tg_id, my_phone} <= box.idents(owner)
        assert box.people_of(tg_id) == [owner] and box.people_of(my_phone) == [owner]
        assert box.idents(box.person(bia_phone)) == {bia_phone}
        assert people.decisions_waiting(con) == 0


def test_single_word_owner_display_name_does_not_drop_correspondents(box):
    box.address("eu@exemplo.example", "Duarte Exemplar", mine=1)
    # Owner also once sent an email with a single-word display name.
    aid_me = box.con.execute("SELECT id FROM addresses WHERE email = 'eu@exemplo.example'").fetchone()[0]
    box.n_msg += 1
    box.con.execute("INSERT INTO messages(id, ts, body) VALUES (?, ?, 'oi')", (box.n_msg, T0))
    box.con.execute("INSERT INTO message_flags VALUES (?, 1, 1, 0, 0, 0, 0, 0, 1)", (box.n_msg,))
    box.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', 'Admin')", (box.n_msg, aid_me))

    correspondent = box.address("suporte.ti@parceiro.example", "Admin")
    relay = box.address("notify@sistema.example", "Duarte Exemplar")
    box.build()
    assert box.people_of(correspondent), "single-word owner display name must not drop real correspondents"
    assert box.people_of(relay) == []


def test_unnamed_card_sharing_an_identity_does_not_merge_incompatible_people(box):
    # Unnamed card listed first on a shared landline must not transitively merge João and Maria.
    box.card("whatsapp", "", "phone:+551133330001")
    box.card("agenda", "João Silva", "phone:+551133330001", "email:joao@silva.example")
    box.card("agenda", "Maria Souza", "phone:+551133330001", "email:maria@souza.example")
    # Bare surname card must not bridge Carlos Silva and Lucia Silva.
    box.card("agenda", "Silva", "phone:+551133330002")
    box.card("agenda", "Carlos Silva", "phone:+551133330002", "email:carlos@silva.example")
    box.card("agenda", "Lucia Silva", "phone:+551133330002", "email:lucia@silva.example")
    # Compatible unnamed + named cards on one person's own phone still merge.
    box.card("whatsapp", "", "phone:+551133330003")
    box.card("agenda", "Pedro Yunes", "phone:+551133330003", "email:pedro@yunes.example")
    box.build()

    assert box.person(box.ident("email", "joao@silva.example")) != box.person(box.ident("email", "maria@souza.example"))
    assert box.person(box.ident("email", "carlos@silva.example")) != box.person(box.ident("email", "lucia@silva.example"))
    assert box.person(box.ident("phone", "+551133330003")) == box.person(box.ident("email", "pedro@yunes.example"))


def test_signature_phones_respects_default_region_and_cache_key(box, identity):
    from contacts import settings

    box.card("agenda", "", "phone:+351912345678")
    phone = box.ident("phone", "+351912345678")
    signed = "Um abraço,\nInês\n912345678"
    ines = ("ines@lisboa.example", "Inês Alvarenga", [signed, signed])
    box.ingest([ines], 1000)
    identity.identify()
    box.build()
    ines_id = box.ident("email", ines[0])
    assert box.person(ines_id) != box.person(phone)  # default BR does not parse Portuguese local number

    settings.save({"default_region": "PT"})
    box.build()
    assert box.person(ines_id) == box.person(phone)


def test_identity_handles_owner_source_and_print_me(box, identity, capsys):
    owner = ("eu@exemplo.example", "Duarte Exemplar Fontes", ["oi", "tudo bem?"])
    extra = ("duarte.alt@outro.example", "Duarte Alt", ["segue o anexo"])
    box.ingest([owner, extra], 1000)
    box.con.execute("INSERT INTO me(email, source, confirmed) VALUES (?, 'owner', 1)", (extra[0],))
    box.con.commit()
    identity.identify()
    out = capsys.readouterr().out
    assert "1 marcado(s) como você" in out
    from_me = dict(box.con.execute(
        "SELECT ad.email, MAX(f.from_me) FROM message_flags f JOIN message_addresses a ON a.message_id = f.message_id"
        " JOIN addresses ad ON ad.id = a.address_id GROUP BY ad.email"))
    assert from_me[extra[0]] == 1
    identity.print_me()
    out2 = capsys.readouterr().out
    assert "owner" in out2 and extra[0] in out2


def test_a_company_name_never_joins_two_senders(box):
    box.fillers(40)   # a base with other names, so this one counts as rare
    # A shop and someone impersonating it from another domain, under the same rare "full name".
    shop = box.address("atendimento@lojaexemplo.example", "Atendimento Lojaexemplo.com.br")
    fake = box.address("cliente@hospedagem.example", "Atendimento Lojaexemplo.com.br")
    # The shop's other desk under the same name is still the shop; a contact saved under it is not.
    desk = box.address("vendas@lojaexemplo.example", "Atendimento Lojaexemplo.com.br")
    box.card("agenda", "Atendimento Lojaexemplo.com.br", "phone:+5511944440001")
    box.build()
    assert box.person(shop) != box.person(fake)
    assert box.person(shop) == box.person(desk)
    assert box.person(box.ident("phone", "+5511944440001")) != box.person(shop)


def _bulk_list_msg(box: Box, list_id: str, from_email: str, from_name: str | None,
                   to_emails: list[str] = (), cc_emails: list[str] = (),
                   reply_to: tuple[str, str | None] | None = None) -> None:
    """Insert a list message without adding personal exchange counts to the participants."""
    def ensure_addr(em: str, is_mach: int = 0) -> int:
        row = box.con.execute("SELECT id FROM addresses WHERE email = ?", (em,)).fetchone()
        if row:
            return row[0]
        aid = box.con.execute("INSERT INTO addresses(email, domain) VALUES (?, ?)", (em, em.split("@")[1])).lastrowid
        box.con.execute("INSERT INTO address_stats VALUES (?, 1, 0, 0, 0, 0, ?, ?, ?)", (aid, T0, T0, is_mach))
        return aid

    box.n_msg += 1
    mid = box.n_msg
    box.con.execute("INSERT INTO messages(id, gm_thrid, ts, list_id, body, body_new) VALUES (?, ?, ?, ?, 'post', 'post')",
                    (mid, f"lst-{list_id}", T0, list_id))
    box.con.execute("INSERT INTO message_flags VALUES (?, 0, 0, 0, 0, 0, 0, 1, ?)",
                    (mid, len(to_emails) + len(cc_emails)))
    box.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)",
                    (mid, ensure_addr(from_email), from_name))
    for em in to_emails:
        box.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', NULL)", (mid, ensure_addr(em)))
    for em in cc_emails:
        box.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'cc', NULL)", (mid, ensure_addr(em)))
    if reply_to is not None:
        r_em, r_name = reply_to
        box.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'reply_to', ?)",
                        (mid, ensure_addr(r_em), r_name))


def test_community_list_admission_by_name_keys_via_reply_to_preference_exclusions_and_layers(tmp_path, monkeypatch, capsys):
    from contacts import classify, kinds, orgs, settings, tags

    monkeypatch.setattr(db, "DB", tmp_path / "comm.db")
    box = Box(tmp_path / "comm.db")
    box.fillers(40)
    box.con.executescript(kinds.SCHEMA + orgs.SCHEMA + tags.SCHEMA + classify.PROFILE_SCHEMA)
    # Owner
    box.address("eu@exemplo.example", "Alex Prado", mine=1)

    # Background group chats (80 phone-only contacts) so community population N is large enough for lift >= 5.
    bg_iids = []
    for i in range(80):
        ph = f"+55119600{i:05d}"
        iid = box.ident("phone", ph)
        db.add_card(box.con, "agenda", "bg", [("phone", ph, "cell", ph)], name=f"Fundo{i} Base{i}")
        bg_iids.append(iid)
    for g_idx in range(4):
        tid = box.con.execute("INSERT INTO chat_threads(source, is_group) VALUES ('whatsapp', 1)").lastrowid
        box.con.executemany("INSERT INTO chat_members VALUES (?, ?)",
                            [(tid, iid) for iid in bg_iids[g_idx * 20:(g_idx + 1) * 20]])

    # Make surnames/first-names common enough that exact-name join does NOT auto-merge across G and L.
    for i in range(15):
        box.card("agenda", f"Helena Extra{i}", f"phone:+55119510{i:05d}")
        box.card("agenda", f"Outro{i} Prado", f"phone:+55119520{i:05d}")
        box.card("agenda", f"Carlos Extra{i}", f"phone:+55119530{i:05d}")
        box.card("agenda", f"Outro{i} Yunes", f"phone:+55119540{i:05d}")
        box.card("agenda", f"Roberto Extra{i}", f"phone:+55119550{i:05d}")
        box.card("agenda", f"Outro{i} Siqueira", f"phone:+55119560{i:05d}")

    # Chat group G: ZERO prior phone<->email merges! Overlaps with mailing list L purely by 4 full-name keys
    # (1 saved address-book name, 2 WhatsApp profile nicknames, 1 assembled person's email name).
    g_tid = box.con.execute("INSERT INTO chat_threads(source, title, is_group) VALUES ('whatsapp', 'Comunidade', 1)").lastrowid
    g_phones = []
    # 1. Saved address-book name:
    db.add_card(box.con, "agenda", "vcf", [("phone", "+5511981000001", "cell", "+5511981000001")], name="Helena Prado")
    g_phones.append("+5511981000001")
    # 2 & 3. WhatsApp profile nicknames only (cards.name is empty!):
    db.add_card(box.con, "whatsapp", "wa", [("phone", "+5511981000002", "cell", "+5511981000002")],
                name="", nickname="Cacá Rinaldetti Yunes")
    g_phones.append("+5511981000002")
    db.add_card(box.con, "whatsapp", "wa", [("phone", "+5511981000003", "cell", "+5511981000003")],
                name="", nickname="Marina Duarte")
    g_phones.append("+5511981000003")
    # 4. Phone linked by card to a work email (not on the list) whose personal mail gave the person's name:
    box.address("roberto.work@firma.example", "Roberto Siqueira")
    db.add_card(box.con, "agenda", "vcf",
                [("phone", "+5511981000004", "cell", "+5511981000004"),
                 ("email", "roberto.work@firma.example", "", "roberto.work@firma.example")],
                name="")
    g_phones.append("+5511981000004")
    # 5. Single-name WhatsApp member in G:
    db.add_card(box.con, "whatsapp", "wa", [("phone", "+5511981000005", "cell", "+5511981000005")],
                name="", nickname="Tatiana")
    g_phones.append("+5511981000005")

    box.con.executemany("INSERT INTO chat_members VALUES (?, ?)",
                        [(g_tid, box.ident("phone", ph)) for ph in g_phones])

    # Mailing list L (`<rede.listas.example>`, list address `rede@listas.example`):
    # None of these emails ever exchanged personal mail with the owner!
    list_id = "Comunidade <rede.listas.example>"
    list_em = "rede@listas.example"
    # Rewritten "X via Grupo" -> Reply-To carries the person's email with NULL display name:
    _bulk_list_msg(box, list_id, list_em, "Helena Prado via Comunidade",
                   to_emails=[list_em], reply_to=("helena.lista@pessoal.example", None))
    _bulk_list_msg(box, list_id, list_em, "Tatiana Campos via Comunidade",
                   to_emails=[list_em], reply_to=("tatiana.lista@pessoal.example", None))
    # Direct senders on the list:
    _bulk_list_msg(box, list_id, "carlos.lista@pessoal.example", "Cacá Rinaldetti Yunes", to_emails=[list_em])
    _bulk_list_msg(box, list_id, "marina.lista@pessoal.example", "Marina Duarte", to_emails=[list_em])
    _bulk_list_msg(box, list_id, "roberto.lista@pessoal.example", "Roberto Siqueira", to_emails=[list_em])
    _bulk_list_msg(box, list_id, "otavio.lista@pessoal.example", "Otávio Lima", to_emails=[list_em])

    # Excluded addresses on the SAME completing list L (none of these may become a person):
    # - single-word name (< 2 words)
    _bulk_list_msg(box, list_id, "apelido@pessoal.example", "Visitante", to_emails=[list_em])
    # - machine address
    _bulk_list_msg(box, list_id, "noreply@servico.example", "Aviso Automático", to_emails=[list_em])
    # - desk address
    _bulk_list_msg(box, list_id, "atendimento@parceiro.example", "Equipe Parceiro", to_emails=[list_em])
    # - company name (direct and via Reply-To)
    _bulk_list_msg(box, list_id, "loja@padaria.example", "Padaria Central Ltda", to_emails=[list_em])
    _bulk_list_msg(box, list_id, list_em, "Clínica Sorriso Ltda via Comunidade",
                   to_emails=[list_em], reply_to=("clinica@sorriso.example", None))
    # - owner's own full name on an unreviewed system sender
    _bulk_list_msg(box, list_id, "sistema@portal.example", "Alex Prado", to_emails=[list_em])
    # - owner explicitly said "not a person" (owner_kind and profile_overrides)
    iid_ok = box.ident("email", "vetado1@pessoal.example")
    box.con.execute("INSERT INTO owner_kind VALUES (?, 'organizacao', 1)", (iid_ok,))
    _bulk_list_msg(box, list_id, "vetado1@pessoal.example", "Lucas Vetado", to_emails=[list_em])
    iid_po = box.ident("email", "vetado2@pessoal.example")
    box.con.execute("INSERT INTO profile_overrides(anchor, relation, roles) VALUES (?, 'nao_pessoa', ?)",
                    (iid_po, json.dumps({"nao_pessoa": "atual"})))
    _bulk_list_msg(box, list_id, "vetado2@pessoal.example", "Pedro Vetado", to_emails=[list_em])

    # Unrelated list that does NOT complete any group -> stays out even with a valid person name!
    _bulk_list_msg(box, "<outra.listas.example>", "estranha@outro.example", "Camila Estranha",
                   to_emails=["outra@listas.example"], cc_emails=["colega.outro@outro.example"])

    capsys.readouterr()
    box.build()
    out_on = capsys.readouterr().out
    assert "6 admitido(s) só de listas de uma mesma comunidade" in out_on

    # The 6 valid list-only community people were admitted with clean names (including "via" Reply-To):
    admitted_emails = [
        ("helena.lista@pessoal.example", "Helena Prado"),
        ("tatiana.lista@pessoal.example", "Tatiana Campos"),
        ("carlos.lista@pessoal.example", "Cacá Rinaldetti Yunes"),
        ("marina.lista@pessoal.example", "Marina Duarte"),
        ("roberto.lista@pessoal.example", "Roberto Siqueira"),
        ("otavio.lista@pessoal.example", "Otávio Lima"),
    ]
    admitted_pids = []
    for em, expected_name in admitted_emails:
        iid = box.ident("email", em)
        pids = box.people_of(iid)
        assert len(pids) == 1, em
        nm = box.con.execute("SELECT name FROM people WHERE id = ?", (pids[0],)).fetchone()[0]
        assert nm == expected_name
        admitted_pids.append(pids[0])

    # Zero closeness for admitted list-only people:
    closeness_pids = {r[0] for r in box.con.execute("SELECT person_id FROM closeness")}
    assert not (set(admitted_pids) & closeness_pids)

    # All excluded addresses stayed out of `people`:
    for excluded_em in (
        list_em, "apelido@pessoal.example", "noreply@servico.example", "atendimento@parceiro.example",
        "loja@padaria.example", "clinica@sorriso.example", "sistema@portal.example",
        "vetado1@pessoal.example", "vetado2@pessoal.example", "estranha@outro.example",
    ):
        iid = box.con.execute("SELECT id FROM identities WHERE kind = 'email' AND value = ?", (excluded_em,)).fetchone()
        assert not iid or box.people_of(iid[0]) == [], excluded_em

    # Layers: admitted people land in `so_listas`, existing `so_contatos` stays intact, and layers sum to `pessoas`.
    layers_on = kinds.layers(box.con)
    assert layers_on["so_listas"] == 6
    assert sum(layers_on[k] for k, *_ in kinds.LAYERS) == layers_on["pessoas"]

    # Turn the preference OFF: nothing from the list is admitted, existing layers stay unchanged!
    settings.save({"community_list_people": False})
    capsys.readouterr()
    box.build()
    out_off = capsys.readouterr().out
    assert "0 admitido(s) só de listas de uma mesma comunidade" in out_off
    layers_off = kinds.layers(box.con)
    assert layers_off["so_listas"] == 0
    assert layers_off["so_contatos"] == layers_on["so_contatos"]
    assert layers_off["so_grupos"] == layers_on["so_grupos"]
    assert layers_off["conversou"] == layers_on["conversou"]
    assert sum(layers_off[k] for k, *_ in kinds.LAYERS) == layers_off["pessoas"] == layers_on["pessoas"] - 6
    for em, _ in admitted_emails:
        iid = box.ident("email", em)
        assert box.people_of(iid) == []
    box.con.close()


def test_a_big_list_is_not_brought_in_by_a_few_names_of_a_small_group(tmp_path, monkeypatch):
    """Three names a small group shares with a list of hundreds say nothing about the list: its
    members stay out. The same three names in a small list of the same people bring it in."""
    from contacts import classify, kinds, orgs, tags

    monkeypatch.setattr(db, "DB", tmp_path / "big.db")
    box = Box(tmp_path / "big.db")
    box.fillers(40)
    box.con.executescript(kinds.SCHEMA + orgs.SCHEMA + tags.SCHEMA + classify.PROFILE_SCHEMA)
    box.address("eu@exemplo.example", "Alex Prado", mine=1)
    background = []
    for i in range(420):   # many other groups: the big list beats chance by the lift alone
        ph = f"+55119700{i:05d}"
        background.append(box.ident("phone", ph))
        db.add_card(box.con, "agenda", "bg", [("phone", ph, "cell", ph)], name=f"Fundo{i} Base{i}")
    for g in range(21):
        tid = box.con.execute("INSERT INTO chat_threads(source, is_group) VALUES ('whatsapp', 1)").lastrowid
        box.con.executemany("INSERT INTO chat_members VALUES (?, ?)", [(tid, iid) for iid in background[g * 20:(g + 1) * 20]])
    names = ["Helena Prado", "Carlos Yunes", "Marina Duarte"]
    tid = box.con.execute("INSERT INTO chat_threads(source, title, is_group) VALUES ('whatsapp', 'Turma', 1)").lastrowid
    for n, name in enumerate(names):
        ph = f"+551198200000{n}"
        db.add_card(box.con, "agenda", "vcf", [("phone", ph, "cell", ph)], name=name)
        box.con.execute("INSERT INTO chat_members VALUES (?, ?)", (tid, box.ident("phone", ph)))
    for tag, others in (("pequena", 10), ("grande", 80)):
        list_id, to = f"<{tag}.listas.example>", f"{tag}@listas.example"
        for n, name in enumerate(names):
            _bulk_list_msg(box, list_id, f"p{n}.{tag}@pessoal.example", name, to_emails=[to])
        for i in range(others):
            _bulk_list_msg(box, list_id, f"outra{i}.{tag}@pessoal.example", f"Pessoa{i} Lista{tag.title()}", to_emails=[to])
    box.build()

    def admitted(tag: str, n: int) -> int:
        return sum(1 for i in range(n) if box.people_of(box.ident("email", f"outra{i}.{tag}@pessoal.example")))

    assert admitted("pequena", 10) == 10
    assert admitted("grande", 80) == 0
    box.con.close()


def test_owner_added_email_survives_rebuild_split_guard_and_backup(box):
    from contacts import backup, deliverability
    from contacts.web import actions

    box.address("eu@exemplo.example", "Alex Prado", mine=1)
    # 1. Phone-only person (no messages, no emails).
    box.card("whatsapp", "Clara Sem Email", "phone:+5511988881111")
    # 2. Person with two phones on one card (will be split).
    box.card("agenda", "Bruno Dois Numeros", "phone:+5511988882222", "phone:+5511988883333")
    # 3. Third person for Guard "different people" check.
    box.card("agenda", "Marta Guard", "phone:+5511988884444")
    box.address("outra.guard@exemplo.example", "Diego Outro")
    con = box.build()

    clara_ph = box.ident("phone", "+5511988881111")
    bruno_p1 = box.ident("phone", "+5511988882222")
    bruno_p2 = box.ident("phone", "+5511988883333")
    marta_ph = box.ident("phone", "+5511988884444")
    diego_em = box.ident("email", "outra.guard@exemplo.example")

    clara_uid = con.execute("SELECT uid FROM people WHERE id = ?", (box.person(clara_ph),)).fetchone()[0]
    bruno_uid = con.execute("SELECT uid FROM people WHERE id = ?", (box.person(bruno_p1),)).fetchone()[0]

    # Add an email with zero messages to Clara, and another to Bruno (anchored to bruno_p1).
    actions.add_email(con, clara_uid, "clara.nova@exemplo.example")
    actions.add_email(con, bruno_uid, "bruno.ancora@exemplo.example")
    clara_em = box.ident("email", "clara.nova@exemplo.example")
    bruno_em = box.ident("email", "bruno.ancora@exemplo.example")

    # Backup exports owner_identities with anchor as [kind, value].
    assert backup.OWNER_TABLES["owner_identities"] == ("anchor",)
    exported = backup.export(con)["tables"]["owner_identities"]
    assert exported["identity_columns"] == ["anchor"]
    rows_by_val = {r[1]: r for r in exported["rows"]}
    assert rows_by_val["clara.nova@exemplo.example"][2] == ["phone", "+5511988881111"]
    assert rows_by_val["bruno.ancora@exemplo.example"][2] == ["phone", "+5511988882222"]

    # Split bruno_p1 from bruno_p2, and insert an owner_identities row that Guard must refuse.
    con.execute("INSERT INTO link_decisions(a, b, same) VALUES (?, ?, 0)", (min(bruno_p1, bruno_p2), max(bruno_p1, bruno_p2)))
    con.execute("INSERT INTO owner_identities VALUES ('email', 'outra.guard@exemplo.example', ?, 1)", (marta_ph,))
    con.execute("INSERT INTO link_decisions(a, b, same) VALUES (?, ?, 0)", (min(marta_ph, diego_em), max(marta_ph, diego_em)))
    con.commit()

    # Rebuild: Clara still has her zero-message email; Bruno's email follows bruno_p1; Guard keeps Marta and Diego apart.
    con = box.build()
    assert clara_em in box.idents(box.person(clara_ph))
    assert con.execute("SELECT n_emails FROM people WHERE id = ?", (box.person(clara_ph),)).fetchone()[0] == 1
    assert bruno_em in box.idents(box.person(bruno_p1))
    assert bruno_em not in box.idents(box.person(bruno_p2))
    assert box.person(bruno_p1) != box.person(bruno_p2)
    assert box.person(marta_ph) != box.person(diego_em)
    assert diego_em not in box.idents(box.person(marta_ph))

    # Deliverability marks the zero-message owner-added address as unknown ("adicionado por você"), never dead/stale.
    deliverability.refresh(con, mbox=None)
    st, rule, reason = con.execute(
        "SELECT status, rule, reason FROM email_status WHERE email = 'clara.nova@exemplo.example'"
    ).fetchone()
    assert (st, rule, reason) == ("unknown", "owner_added", "adicionado por você")

    # Restore backup rows into owner_identities (round-trip via [kind, value]) and rebuild again.
    con.execute("DELETE FROM owner_identities")
    for kind, value, anchor_pair, created_at in exported["rows"]:
        anchor_id = db.identity_id(con, anchor_pair[0], anchor_pair[1])
        con.execute("INSERT INTO owner_identities VALUES (?, ?, ?, ?)", (kind, value, anchor_id, created_at))
    con.commit()
    con = box.build()
    assert clara_em in box.idents(box.person(clara_ph))
    assert bruno_em in box.idents(box.person(bruno_p1))


def test_a_pair_merged_by_the_calibration_is_joined_unless_it_clashes(box):
    """`review_calib_auto_merge` marks pairs as 'auto' with evidence 'calib': the rebuild joins
    them, as weak evidence, so two accounts that one person cannot both have stay apart."""
    from contacts import campaigns, resolve

    assert set(resolve.STRENGTH) <= set(people.EVIDENCE)   # every link resolve hands over can be joined
    assert set(campaigns.WEAK_JOIN) == set(people.EVIDENCE[people.WEAK:])
    mail = box.address("quiteria.farfalla@acme.example", "Quitéria Farfalla")
    phone = box.ident("phone", "+5511970999001")
    box.card("agenda", "Quitéria F. Ventosa", "phone:+5511970999001")
    one, two = box.ident("linkedin", "zebedeu-a"), box.ident("linkedin", "zebedeu-b")
    box.card("linkedin", "Zebedeu Ventosa", "linkedin:zebedeu-a")
    box.card("linkedin", "Zebedeu Farfalla", "linkedin:zebedeu-b")
    resolve.ensure_schema(box.con)
    for a, b in ((mail, phone), (one, two)):
        box.con.execute("INSERT INTO match_candidates(uid_a, uid_b, ident_a, ident_b, features, prior, status, created_at)"
                        " VALUES (?, ?, ?, ?, ?, 0.7, 'auto', 0)",
                        (f"u{a}", f"u{b}", min(a, b), max(a, b), json.dumps({"calib_auto": True})))
    con = box.build()
    pid = box.person(mail)
    assert pid == box.person(phone)
    assert con.execute("SELECT merged_by FROM people WHERE id = ?", (pid,)).fetchone()[0] == "calib"
    assert box.person(one) != box.person(two)


def test_same_person_on_a_number_two_entries_share_joins_them_even_when_names_do_not_fit(box):
    """A number on two entries whose names do not fit (a family line) keeps them apart, each
    with the number. When the owner says "same person" on that number, the next rebuild joins
    them, and the profile stops showing a join that never comes."""
    from contacts.web import actions

    box.card("agenda", "Quitéria Farfalla", "phone:+5511970999101", "email:qf@acme.example")
    box.card("whatsapp", "Zebedeu Ventosa", "phone:+5511970999101", "email:zv@acme.example")
    con = box.build()
    shared = box.ident("phone", "+5511970999101")
    q, z = box.ident("email", "qf@acme.example"), box.ident("email", "zv@acme.example")
    assert box.person(q) != box.person(z) and len(box.people_of(shared)) == 2

    con.execute("INSERT INTO link_decisions VALUES (?, ?, 1)", (shared, shared))
    assert actions.pending_decisions(con, box.person(q))["pending_join"]
    con = box.build()
    assert box.person(q) == box.person(z) == box.person(shared)
    assert actions.pending_decisions(con, box.person(q))["pending_join"] == []


def test_statistics_are_taken_again_only_where_the_tables_changed():
    con = sqlite3.connect(":memory:")
    con.executescript("CREATE TABLE made (a); CREATE TABLE same (a); CREATE TABLE grown (a); CREATE TABLE late (a);"
                      "CREATE TABLE keyed (a PRIMARY KEY) WITHOUT ROWID;")

    def fill(table: str, n: int) -> None:
        con.execute(f"INSERT INTO {table} WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < {n})"
                    f" SELECT x + (SELECT COUNT(*) FROM {table}) FROM c")

    def known() -> dict[str, int]:
        return {name: int(stat.split()[0]) for name, stat in con.execute("SELECT tbl, stat FROM sqlite_stat1")}

    for table in ("made", "same", "grown", "keyed"):
        fill(table, 10)
    db.analyze(con, ("made",))             # no statistics at all yet: every table
    assert known() == {"made": 10, "same": 10, "grown": 10, "keyed": 10}
    for table, n in (("made", 1), ("same", 5), ("grown", 30), ("keyed", 2), ("late", 3)):
        fill(table, n)
    db.analyze(con, ("made",))
    assert known() == {"made": 11, "same": 10, "grown": 40, "keyed": 10, "late": 3}
    db.analyze(con)
    assert known() == {"made": 11, "same": 15, "grown": 40, "keyed": 12, "late": 3}
