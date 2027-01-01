"""Identity resolution v2 on a small synthetic base. Every name and address is invented."""

import sqlite3

import pytest

import json

from contacts import closeness, db, resolve, resolve_calib, settings

DAY = 86400
T0 = 1_500_000_000


class Base:
    """A hand-made current build: people, their identities, cards, mail and chats."""

    def __init__(self) -> None:
        self.con = sqlite3.connect(":memory:")
        self.con.executescript(
            db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA + db.REGISTRY_SCHEMA + db.RAW_SCHEMA
            + db.CARD_SCHEMA + db.PEOPLE_SCHEMA
            + "CREATE TABLE message_flags (message_id INTEGER PRIMARY KEY, from_me, is_sent, is_draft, is_spam,"
              " is_trash, is_chat, is_bulk, n_rcpt);"
        )
        self.ident: dict[str, int] = {}
        self.n_msg = 0

    def person(self, pid, *idents, cards=(), mail=False, me=False):
        self.con.execute(
            "INSERT INTO people(id, uid, name, is_me, n_in_personal, n_out, first_ts, last_ts) VALUES (?, ?, '', ?, ?, ?, ?, ?)",
            (pid, f"u{pid}", int(me), 5 * mail, 5 * mail, T0 if mail else None, T0 + 400 * DAY if mail else None))
        for value in idents:
            kind = "email" if "@" in value else "phone" if value.startswith("+") else value.split(":")[0]
            value = value.split(":", 1)[1] if kind not in ("email", "phone") else value
            iid = db.identity_id(self.con, kind, value)
            self.ident[value] = iid
            self.con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
            if kind == "email":
                self.con.execute("INSERT OR IGNORE INTO addresses(email, domain) VALUES (?, ?)",
                                 (value, value.split("@")[1]))
        for card in cards:
            cur = self.con.execute("INSERT INTO cards(origin, source, name, nickname, org) VALUES (?, 'x', ?, ?, ?)",
                                   (card["origin"], card.get("name", ""), card.get("nickname", ""), card.get("org")))
            self.con.execute("INSERT INTO person_cards VALUES (?, ?)", (pid, cur.lastrowid))
            for value in idents:
                self.con.execute("INSERT INTO card_identities(card_id, identity_id) VALUES (?, ?)",
                                 (cur.lastrowid, self.ident[value.split(":", 1)[-1]]))

    def address(self, email):
        return self.con.execute("SELECT id FROM addresses WHERE email = ?", (email,)).fetchone()[0]

    def mail(self, sender, name, to, body="oi", from_me=0, ts=T0):
        self.n_msg += 1
        self.con.execute("INSERT INTO messages(id, ts, body, body_new) VALUES (?, ?, ?, ?)", (self.n_msg, ts, body, body))
        self.con.execute("INSERT INTO message_flags VALUES (?, ?, 0, 0, 0, 0, 0, 0, ?)", (self.n_msg, from_me, len(to)))
        self.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)", (self.n_msg, self.address(sender), name))
        for email in to:
            self.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', NULL)", (self.n_msg, self.address(email)))

    def chat(self, source, members, messages, group=False):
        cur = self.con.execute("INSERT INTO chat_threads(source, is_group) VALUES (?, ?)", (source, int(group)))
        for value in members:
            self.con.execute("INSERT INTO chat_members VALUES (?, ?)", (cur.lastrowid, self.ident[value]))
        for ts, from_me, text in messages:
            self.con.execute(
                "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text) VALUES (?, ?, ?, ?, 'text', ?)",
                (cur.lastrowid, ts, None if from_me else self.ident[members[0]], from_me, text))


def _filler_name(i: int) -> str:
    letters = "bcdfghjklmnpqrstvwxz"
    return f"Fil{letters[i % 20]}{letters[i // 20]}a Ler{letters[i // 20]}{letters[i % 20]}o"


@pytest.fixture
def base(monkeypatch):
    monkeypatch.setattr(resolve, "_region_default", lambda: "BR")
    b = Base()
    b.person(3, "eu@x.com", mail=True, me=True)
    # Ana: known by email; on WhatsApp only as a number with her first name.
    b.person(1, "ana.souza@acme.com.br", mail=True)
    b.person(2, "+5511987654321", cards=[{"origin": "whatsapp", "nickname": "Ana"}])
    b.mail("ana.souza@acme.com.br", "Ana Souza", ["eu@x.com"])
    b.chat("whatsapp", ["+5511987654321"], [
        (T0 + 500 * DAY, 0, "oi! meu email é Ana.Souza@acme.com.br, manda lá"),
        (T0 + 500 * DAY, 0, "ou no teu, eu@x.com"),             # the owner's address: says nothing about her
        (T0 + 501 * DAY, 1, "beleza")])
    # A rare name: a WhatsApp profile and an email sender, never on the same channel.
    b.person(4, "+5521991234567", cards=[{"origin": "whatsapp", "nickname": "Wolfgang Mozartino"}])
    b.person(5, "wolf@musica.com", mail=True)
    b.mail("wolf@musica.com", "Wolfgang Mozartino", ["eu@x.com"])
    b.chat("whatsapp", ["+5521991234567"], [(T0 + 900 * DAY, 0, "tudo certo")])
    # Father and son.
    b.person(6, "joao.pereira@gmail.com", mail=True)
    b.mail("joao.pereira@gmail.com", "Joao Pereira", ["eu@x.com"])
    b.person(7, "+5531988887777", cards=[{"origin": "agenda", "name": "Joao Pereira Filho"}])
    # Carlos sends the owner his accountant's address, and the owner forwards Ana's.
    b.person(8, "+5511955554444", cards=[{"origin": "whatsapp", "name": "Carlos Lima"}])
    b.person(9, "contabil@beta.com", mail=True)
    b.mail("contabil@beta.com", "Contabilidade Beta", ["eu@x.com"])
    b.chat("whatsapp", ["+5511955554444"], [
        (T0, 0, "manda pro contabil@beta.com que eles resolvem"),
        (T0, 1, "o da Ana é ana.souza@acme.com.br")])          # written by the owner: skipped
    # A first-name-only group member and the full name who mails the same people.
    b.person(11, "+5511900000011", cards=[{"origin": "whatsapp", "nickname": "Bruna"}])
    b.person(15, "bruna.c@corp.com", mail=True)
    b.mail("bruna.c@corp.com", "Bruna Castro", ["eu@x.com"])
    friends, phones = [], []
    for pid in (12, 13, 14):
        phone, email = f"+55119000000{pid}", f"amigo{pid}@corp.com"
        b.person(pid, phone, email, cards=[{"origin": "agenda", "name": _filler_name(200 + pid)}], mail=True)
        friends.append(email)
        phones.append(phone)
    b.chat("whatsapp", ["+5511900000011", *phones], [], group=True)
    b.mail("bruna.c@corp.com", "Bruna Castro", ["eu@x.com", *friends])
    # An address that spells a LinkedIn connection's name.
    b.person(16, "rcostello@empresa.com", mail=True)
    b.mail("rcostello@empresa.com", None, ["eu@x.com"])
    b.person(17, "linkedin:rafael-costello", cards=[{"origin": "linkedin", "name": "Rafael Costello"}])
    # Paula writes her personal address in her own email, above a quoted reply.
    b.person(20, "paula@work.com", mail=True)
    b.person(21, "paula.bragadin@gmail.com", cards=[{"origin": "agenda", "name": "Paula"}])
    for day in (0, 30):  # in her signature, so in more than one message
        b.mail("paula@work.com", "Paula Bragadin", ["eu@x.com"],
               "Oi, segue.\nPaula Bragadin | pessoal: paula.bragadin@gmail.com\n\n"
               "On Mon, Jan 1, 2020 at 10:00 AM Eu <eu@x.com> wrote:\n> fala com ana.souza@acme.com.br", ts=T0 + day * DAY)
    # A rare name inside a longer one, LinkedIn against email.
    b.person(18, "linkedin:xiomara-alb", cards=[{"origin": "linkedin", "name": "Xiomara Albuquerqua"}])
    b.person(19, "xiomara@uni.edu", mail=True)
    b.mail("xiomara@uni.edu", "Xiomara Bento Albuquerqua", ["eu@x.com"])
    # Enough other people for name frequencies to mean something, a crowd in one group.
    crowd = []
    for i in range(150):
        pid, phone = 1000 + i, f"+55119{70000000 + i}"
        b.person(pid, phone, cards=[{"origin": "agenda", "name": _filler_name(i)}])
        crowd.append(phone)
    b.chat("whatsapp", crowd[:40], [], group=True)
    b.con.commit()
    return b


def _pair(con, a, b):
    """The stored candidate between two people, from either side."""
    for row in con.execute("SELECT uid_a, uid_b, features, prior, status, ident_a, ident_b FROM match_candidates"):
        if {row[0], row[1]} == {f"u{a}", f"u{b}"}:
            import json

            return {"uid_a": row[0], "features": json.loads(row[2]), "prior": row[3], "status": row[4],
                    "idents": (row[5], row[6])}
    return None


def test_name_helpers():
    assert resolve.tokens("Dr. João da Silva Filho") == (("joao", "silva"), "filho")
    assert resolve.tokens("SOUZA, ANA") == (("ana", "souza"), "")
    assert resolve.relation(("ana", "souza"), ("ana", "maria", "souza")) == "contained"
    assert resolve.relation(("ana", "m", "souza"), ("ana", "maria", "souza")) == "same"
    assert resolve.relation(("ana", "clara", "souza"), ("ana", "maria", "souza")) == "other_middle"
    assert resolve.relation(("ana", "souza"), ("bia", "souza")) is None
    forms = resolve.local_forms(("rafael", "costello"))
    assert forms["rcostello"] == "initial" and forms["rafaelcostello"] == "full"


def test_candidates_evidence_and_priors(base):
    con = base.con
    counts = resolve.generate(con)
    ana = _pair(con, 1, 2)
    assert ana["features"]["evidence"] == "written" and ana["features"]["written"]["strong"]
    writer_side = "a" if ana["uid_a"] == "u2" else "b"
    assert ana["features"]["written"]["writer"] == writer_side
    # Strong written mention whose names agree merges automatically.
    assert ana["features"]["names"] == "agree" and ana["status"] == "auto" and ana["prior"] >= resolve.AUTO
    assert base.ident["+5511987654321"] in ana["idents"] and base.ident["ana.souza@acme.com.br"] in ana["idents"]

    assert not any(3 in (a, b) for a, b in [(int(r[0][1:]), int(r[1][1:]))
                                            for r in con.execute("SELECT uid_a, uid_b FROM match_candidates")])
    assert _pair(con, 1, 8) is None                      # the owner wrote Ana's address, not Carlos

    mozart = _pair(con, 4, 5)
    assert mozart["features"]["relation"] == "same" and mozart["features"]["rarity"]["class"] == "rare"
    assert mozart["status"] == "auto"

    son = _pair(con, 6, 7)
    assert son is None or (son["features"].get("suffix_clash") and son["prior"] < 0.40)  # weak: father and son

    # Written contact whose names clash (accountant) is not stored as a candidate pair.
    assert _pair(con, 8, 9) is None

    bruna = _pair(con, 11, 15)
    assert bruna["features"]["relation"] == "first_only" and bruna["features"]["mutual"] == 3
    assert bruna["status"] == "pending" and resolve.JUDGE_MIN <= bruna["prior"] < resolve.AUTO

    costello = _pair(con, 16, 17)
    assert costello["features"]["relation"] == "local_part" and costello["features"]["local_form"] == "initial"
    assert costello["status"] == "pending"

    # Twice in her own emails, and her entry's first name agrees: auto-merged.
    paula = _pair(con, 20, 21)
    assert paula["features"]["written"]["channels"] == ["email"] and paula["features"]["written"]["n"] == 2
    assert paula["features"]["names"] == "agree" and paula["status"] == "auto"
    assert _pair(con, 20, 1) is None                     # Ana's address sat in the quoted part

    xiomara = _pair(con, 18, 19)
    assert xiomara["features"]["relation"] == "contained" and xiomara["status"] == "pending"
    assert xiomara["prior"] > 0.8

    assert counts[("status", "auto")] == 3
    total = con.execute("SELECT COUNT(*) FROM match_candidates").fetchone()[0]
    resolve.generate(con)                                 # idempotent
    assert con.execute("SELECT COUNT(*) FROM match_candidates").fetchone()[0] == total


def test_decisions_links_and_forbidden(base):
    con = base.con
    resolve.generate(con)
    ids = {frozenset((r[1], r[2])): r[0] for r in con.execute("SELECT id, uid_a, uid_b FROM match_candidates")}
    resolve.decide(con, ids[frozenset(("u11", "u15"))], True)
    resolve.decide(con, ids[frozenset(("u16", "u17"))], False)
    decisions = con.execute("SELECT a < b, same FROM link_decisions ORDER BY same").fetchall()
    assert decisions == [(1, 0), (1, 1)]

    links = resolve.extra_links(con)
    evidence = {frozenset((a, b)): ev for a, b, ev in links}
    bruna = frozenset((base.ident["+5511900000011"], base.ident["bruna.c@corp.com"]))
    assert evidence[bruna] == "owner"
    assert evidence[frozenset((base.ident["paula@work.com"], base.ident["paula.bragadin@gmail.com"]))] == "written"
    assert "name" in evidence.values()                     # Mozartino
    assert [ev for *_, ev in links] == sorted((ev for *_, ev in links), key=resolve.STRENGTH.index)

    banned = resolve.forbidden(con)
    costello = frozenset((base.ident["rcostello@empresa.com"], base.ident["rafael-costello"]))
    assert banned == {costello} and costello not in evidence

    resolve.generate(con)                                  # verdicts survive a new pass
    assert _pair(con, 11, 15)["status"] == "confirmed" and _pair(con, 16, 17)["status"] == "rejected"
    assert _pair(con, 20, 21)["status"] == "auto"
    # The owner's word also reaches a pair found later by other identities of the same people.
    con.execute("DELETE FROM match_candidates")
    resolve.generate(con)
    assert _pair(con, 16, 17)["status"] == "rejected"


def test_review_queue_uncertain_first(base):
    con = base.con
    resolve.generate(con)
    queue = resolve.review_queue(con, limit=10)
    assert queue and all(c["status"] == "pending" for c in queue)
    distance = [abs(c["p"] - 0.5) for c in queue]
    assert distance == sorted(distance)
    first = queue[0]
    assert {"uid", "name", "person_id", "identity_id"} <= set(first["a"]) and first["a"]["uid"] != first["b"]["uid"]
    # Once the two sides are one person, the pair leaves the queue.
    a, b = first["a"]["person_id"], first["b"]["person_id"]
    con.execute("UPDATE person_identities SET person_id = ? WHERE person_id = ?", (a, b))
    assert first["id"] not in {c["id"] for c in resolve.review_queue(con, limit=10)}


def test_judge_is_local_resumable_and_moves_status(base, monkeypatch):
    from contacts import evaluate

    con = base.con
    # Force Ana's written pair to wait for the judge (as when another person also wrote the address).
    resolve.generate(con)
    con.execute("UPDATE match_candidates SET status = 'pending' WHERE uid_a IN ('u1', 'u2')")
    con.commit()
    asked = []

    def fake_noul(model, state, question, num_ctx=0):
        asked.append(state)
        assert "PESSOA A" in state and "PESSOA B" in state
        if '"Ana"' in state:  # the sentence she wrote, with her address masked
            assert "Onde B escreveu o contato de A: [2018 chat] oi! meu email é [contato de A], manda lá" in state
        return 0.97

    monkeypatch.setattr(evaluate, "noul", fake_noul)
    counts = resolve.judge(con=con, limit=100)
    in_band = con.execute("SELECT COUNT(*) FROM match_candidates WHERE prior >= ? AND p_judge IS NOT NULL",
                          (resolve.JUDGE_MIN,)).fetchone()[0]
    assert counts["judged"] == len(asked) == in_band >= 3
    # A rare name inside a longer one, confirmed by the judge, merges by itself; so does Ana's
    # address once the judge read her sentence; a first name alone does not.
    assert _pair(con, 18, 19)["status"] == "auto" and _pair(con, 1, 2)["status"] == "auto"
    assert any('"Ana"' in state for state in asked)
    assert _pair(con, 11, 15)["status"] == "pending"
    again = resolve.judge(con=con, limit=100)
    assert again["judged"] == 0 and again["unchanged"] == counts["judged"] - counts["auto"]
    with pytest.raises(SystemExit):
        resolve.judge("gemma4:31b-cloud", con=con)


def test_judge_also_reads_decided_pairs_by_their_identities_and_keeps_the_verdicts(monkeypatch):
    """The calibration learns from the owner's verdicts: the judge reads decided pairs too, by
    their two identities (a confirmed pair is one person now), and never changes the verdict."""
    from contacts import evaluate

    b = Base()
    b.person(3, "eu@x.com", mail=True, me=True)
    b.person(1, "quiteria.farfalla@acme.example", mail=True)
    b.person(2, "+5511987654321", cards=[{"origin": "whatsapp", "nickname": "Quitéria Farfalla"}])
    b.mail("quiteria.farfalla@acme.example", "Quitéria Farfalla", ["eu@x.com"])
    b.person(4, "zebedeu.ventosa@acme.example", mail=True)
    b.person(5, "+5511912345678", cards=[{"origin": "whatsapp", "nickname": "Zebedeu Ventosa"}])
    b.mail("zebedeu.ventosa@acme.example", "Zebedeu Ventosa", ["eu@x.com"])
    b.con.commit()
    resolve.generate(b.con)
    con = b.con
    ana, bruno = _pair(con, 1, 2), _pair(con, 4, 5)
    assert ana and bruno
    resolve.decide(con, None, True, ana["idents"])
    resolve.decide(con, None, False, bruno["idents"])
    # Ana's two identities are one person now, as after the next rebuild.
    con.execute("UPDATE person_identities SET person_id = 1 WHERE person_id = 2")
    con.commit()
    asked = []

    def fake_noul(model, state, question, num_ctx=0):
        asked.append(state)
        return 0.9 if "Quitéria" in state else 0.1

    monkeypatch.setattr(evaluate, "noul", fake_noul)
    counts = resolve.judge(con=con, limit=100)
    assert counts["decided"] == 2 and len(asked) >= 2
    rows = {tuple(sorted(r[:2])): r[2:] for r in con.execute(
        "SELECT ident_a, ident_b, status, p_judge FROM match_candidates")}
    assert rows[tuple(sorted(ana["idents"]))] == ("confirmed", 0.9)
    assert rows[tuple(sorted(bruno["idents"]))] == ("rejected", 0.1)
    ana_state = next(state for state in asked if "Quitéria" in state)
    assert "endereços de e-mail: quiteria.farfalla@acme.example" in ana_state and "WhatsApp" in ana_state
    assert resolve.judge(con=con, limit=100)["judged"] == 0   # resumable: nothing changed


def test_guard_refuses_unions_across_forbidden_pairs():
    guard = resolve.Guard({frozenset((1, 2))})
    parent = {}

    def find(x):
        while parent.get(x, x) != x:
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra == rb or not guard.allows(ra, rb):
            return ra == rb
        parent[rb] = ra
        guard.joined(ra, rb)
        return True

    for node, idents in {"x": [1], "y": [2], "z": [3]}.items():
        guard.mark(node, idents)
    assert union("x", "z")               # unrelated: fine
    assert not union("z", "y")           # z's component now holds 1, which must stay apart from 2
    assert not union("y", "x")
    assert guard.refused == 2 and find("y") == "y"


def test_two_accounts_never_merge_by_themselves(base):
    """Two LinkedIn connections with one rare name, and an address with that name: the address
    cannot be both, so nothing merges without the owner."""
    con = base.con
    for i in range(40):  # more people, so that a name three people carry is still rare
        base.person(2000 + i, f"+55119{80000000 + i}", cards=[{"origin": "agenda", "name": _filler_name(160 + i)}])
    base.person(30, "linkedin:zebulon-q-1", cards=[{"origin": "linkedin", "name": "Zebulon Quixote"}])
    base.person(31, "linkedin:zebulon-q-2", cards=[{"origin": "linkedin", "name": "Zebulon Quixote"}])
    base.person(32, "zq@exemplo.com", mail=True)
    base.mail("zq@exemplo.com", "Zebulon Quixote", ["eu@x.com"])
    con.commit()
    counts = resolve.generate(con)

    two = _pair(con, 30, 31)
    assert two["features"]["conflict"] == "linkedin" and two["features"]["points"]["two_accounts"] < 0
    assert two["status"] == "pending"
    assert "A e B têm, cada um, a sua própria conta no LinkedIn." in resolve.pair_facts(two["features"])
    for one in (30, 31):
        pair = _pair(con, one, 32)
        assert "conflict" not in pair["features"] and pair["features"]["rarity"]["class"] == "rare"
        assert pair["prior"] >= resolve.AUTO and pair["features"]["ambiguous"] and pair["status"] == "pending"
        assert not resolve.auto_ok(pair["features"], pair["prior"], 0.99)
    assert counts["conflict"] == 1 and counts["ambiguous"] == 2
    assert _pair(con, 4, 5)["status"] == "auto"          # an unambiguous rare name still merges by itself


def test_written_non_matching_names_are_dropped_and_reopened_when_already_merged(base):
    """Written evidence with non-matching names (unknown, profile_clash, clash) is not stored
    as a candidate pair; an older 'auto' row that no longer satisfies auto_ok reopens."""
    con = base.con
    base.person(50, "+5511944443333", cards=[{"origin": "whatsapp"}])
    base.person(51, "terceiro@empresa.com", mail=True)
    base.mail("terceiro@empresa.com", None, ["eu@x.com"])
    base.chat("whatsapp", ["+5511944443333"], [
        (T0 + 10 * DAY, 0, "o email é terceiro@empresa.com"),
        (T0 + 40 * DAY, 0, "manda de novo pro terceiro@empresa.com")])
    # profile_clash: Carol Domingos sends Caio Salvador's email
    base.person(52, "+5511944443352", cards=[{"origin": "whatsapp", "nickname": "Carol Domingos"}])
    base.person(53, "caio@empresa.example", mail=True)
    base.mail("caio@empresa.example", "Caio Salvador", ["eu@x.com"])
    base.chat("whatsapp", ["+5511944443352"], [(T0 + 15 * DAY, 0, "escreve pro caio@empresa.example")])
    con.commit()
    resolve.generate(con)
    assert _pair(con, 50, 51) is None  # names == 'unknown' -> not stored
    assert _pair(con, 52, 53) is None  # names == 'profile_clash' -> not stored

    # An older 'auto' row whose two sides already merged, but auto_ok rejects, goes back to pending.
    ia, ib = min(base.ident["+5511944443333"], base.ident["terceiro@empresa.com"]), max(
        base.ident["+5511944443333"], base.ident["terceiro@empresa.com"])
    stale_feat = {"written": {"n": 2, "channels": ["chat"], "strong": True}, "names": "unknown", "evidence": "written"}
    assert not resolve.auto_ok(stale_feat, 0.95, None)
    assert resolve.auto_ok(stale_feat, 0.95, 0.9)
    con.execute("INSERT INTO match_candidates(uid_a, uid_b, ident_a, ident_b, features, prior, status, created_at)"
                " VALUES ('u50', 'u51', ?, ?, ?, 0.95, 'auto', 0)", (ia, ib, json.dumps(stale_feat)))
    for gone, kept in ((51, 50), (5, 4)):               # 4/5: Mozartino, a rare name, auto on its own
        con.execute("UPDATE person_identities SET person_id = ? WHERE person_id = ?", (kept, gone))
        con.execute("DELETE FROM people WHERE id = ?", (gone,))
    counts = resolve.generate(con)
    assert _pair(con, 50, 51)["status"] == "pending" and counts["reopened"] == 1
    assert _pair(con, 4, 5)["status"] == "auto"
    reopened = set(_pair(con, 50, 51)["idents"])
    assert not any({a, b} == reopened for a, b, _ in resolve.extra_links(con))


def test_a_contact_holding_the_owners_number_is_nobodys_mutual(base):
    """The owner's number saved under another name became a person of its own in an older build:
    sitting in every group he is in, it must not count as everyone's contact."""
    con = base.con
    con.execute("INSERT INTO person_identities VALUES (3, ?)", (db.identity_id(con, "phone", "+5511999990000"),))
    base.ident["+5511999990000"] = db.identity_id(con, "phone", "+5511999990000")
    base.person(60, "+5511999990000", cards=[{"origin": "telegram", "name": "Outro Nome"}])
    base.chat("telegram", ["+5511999990000", "+5511970000100", "+5511970000101"], [], group=True)
    con.commit()
    people = resolve.load(con)
    assert 60 not in people[1100].contacts and 1101 in people[1100].contacts
    assert not people[60].contacts and not people[60].groups


def test_names_shown_as_often_as_each_other_are_always_the_same_three():
    """An address counts with the three names it is shown with most: among equals the choice never
    depends on the order the mail was read in."""
    names = ["Lia Prado", "Lia Prado Nunes", "Lia Nunes", "Lia Torres"]
    found = set()
    for shift in range(len(names)):
        b = Base()
        b.person(3, "eu@x.example", mail=True, me=True)
        b.person(1, "lia@exemplo.example", mail=True)
        for name in names[shift:] + names[:shift]:
            b.mail("lia@exemplo.example", name, ["eu@x.example"])
        found.add(frozenset(map(str, resolve.load(b.con)[1].names)))
    assert len(found) == 1 and len(next(iter(found))) == 3


def test_an_icq_number_written_in_a_signature_says_whose_it_is(base):
    """Old mail signatures carried the sender's ICQ number: it ties the sender to the ICQ
    contact with that number. The owner writing it, or a number without "ICQ", says nothing."""
    con = base.con
    base.person(70, "icq:123456789", cards=[{"origin": "icq", "name": "Wolfgang Mozartino"}])
    base.person(71, "icq:555666777", cards=[{"origin": "icq", "name": "Ana Souza"}])
    base.person(72, "icq:888999000", cards=[{"origin": "icq", "name": "Bruna Castro"}])
    base.mail("wolf@musica.com", "Wolfgang Mozartino", ["eu@x.com"], body="abraço\n--\nWolf\nICQ# 123-456-789")
    base.mail("eu@x.com", "Eu", ["ana.souza@acme.com.br"], body="meu ICQ: 555666777", from_me=1)
    base.mail("bruna.c@corp.com", "Bruna Castro", ["eu@x.com"], body="pedido 888999000 enviado")
    con.commit()
    found = resolve.mentions(con)
    assert found[(base.ident["wolf@musica.com"], base.ident["123456789"], "email")] == 1
    assert not any(written in (base.ident["555666777"], base.ident["888999000"]) for _, written, _ in found)
    resolve.generate(con)
    assert _pair(con, 5, 70)["features"]["written"]["channels"] == ["email"]
    assert _pair(con, 1, 71) is None or "written" not in _pair(con, 1, 71)["features"]


def test_written_phones_come_from_this_ingests_signatures(base):
    """Signature phones are cached by address id, which every ingest renumbers: a new ingest
    redoes the cache (inside the caller's transaction) instead of reading another sender's."""
    from contacts import people

    con = base.con
    people.signature_phones(con)                          # this ingest's cache: no phones in these mails
    ana = base.address("ana.souza@acme.com.br")
    con.execute("INSERT INTO signature_phones VALUES (?, '+5511955554444', 3)", (ana,))
    con.commit()
    key = (base.ident["ana.souza@acme.com.br"], base.ident["+5511955554444"], "email")
    assert resolve.mentions(con)[key] == 3
    db.set_meta(con, "ingested_at", 2000)                 # a new ingest: the cache is someone else's now
    with pytest.raises(SystemExit, match="contacts identify"):
        resolve.mentions(con)                             # nor is it redone from the old ingest's flags
    db.set_meta(con, "identified_at", 2000)               # `identify` ran on the new one
    assert key not in resolve.mentions(con)
    con.rollback()                                        # rebuilt, but nothing committed behind the caller:
    assert resolve.mentions(con)[key] == 3                # the old ingest and its cache come back whole


def _p(pid, names=(), singles=(), source="profile"):
    return resolve.Person(pid=pid, uid=f"u{pid}", is_me=False,
                          names={tuple(n.lower().split()): ("", source) for n in names}, singles=set(singles))


def test_profile_names_with_other_first_names_clash_but_nicknames_do_not():
    carol, caio = _p(1, ["Carol Domingos"]), _p(2, ["Caio Salvador"])
    assert resolve.name_check(carol, caio) == "profile_clash"
    assert resolve.name_check(_p(3, ["Paula Bragadin"], source="email"), _p(4, singles=["paulinha"])) != "profile_clash"
    assert resolve.name_check(_p(5, ["Ana Souza"], source="email"), _p(6, singles=["aninha"])) != "profile_clash"


def test_a_number_passed_on_under_another_name_is_not_the_writers(tmp_path):
    """Carol sends Caio's number in a chat: a rule for 'my new number' must not join them."""
    feats = {"written": {"n": 1, "channels": ["chat"], "strong": True}, "names": "profile_clash", "evidence": "written"}
    assert not resolve.auto_ok(feats, 0.95, 0.9)


def test_the_queue_puts_pairs_the_judge_rejects_last_and_close_people_first(tmp_path):
    con = sqlite3.connect(tmp_path / "q.db")
    con.executescript(db.CURATED_SCHEMA + db.PEOPLE_SCHEMA + closeness.SCHEMA)
    resolve.ensure_schema(con)
    for pid in range(1, 7):
        iid = db.identity_id(con, "phone", f"+55119000000{pid}")
        con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, 0)", (pid, f"u{pid}", f"P{pid}"))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
    con.executemany("INSERT INTO closeness(person_id, today, peak, peak_from, peak_to, first_day, last_day, days)"
                    " VALUES (?, ?, ?, '2020-01', '2021-01', '2020-01-01', '2026-01-01', 10)",
                    [(1, 1, 1), (2, 1, 1), (3, 60, 60), (4, 1, 1), (5, 1, 1), (6, 1, 1)])

    def cand(a, b, prior, judge, names):
        con.execute("INSERT INTO match_candidates(uid_a, uid_b, ident_a, ident_b, features, prior, p_judge, model,"
                    " input_hash, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'x', 'h', 'pending', 0)",
                    (f"u{a}", f"u{b}", a, b, json.dumps({"names": names, "evidence": "written"}), prior, judge))
    cand(1, 2, 0.91, 0.003, "profile_clash")   # the rule against the judge and the names
    cand(3, 4, 0.6, 0.6, "agree")              # someone close today, uncertain
    cand(5, 6, 0.5, 0.5, "agree")              # a stranger, perfectly uncertain
    assert [c["a"]["uid"] for c in resolve.review_queue(con)] == ["u3", "u5"]   # the rejected pair is hidden
    order = [(c["a"]["uid"], c["likely_different"], round(c["p"], 2)) for c in resolve.review_queue(con, include_unlikely=True)]
    assert [o[0] for o in order] == ["u3", "u5", "u1"]
    assert order[-1][1] is True and order[-1][2] < 0.05


def test_a_decision_lands_on_the_pair_seen_even_after_the_candidates_were_renumbered(tmp_path):
    con = sqlite3.connect(tmp_path / "d.db")
    con.executescript(db.CURATED_SCHEMA)
    resolve.ensure_schema(con)
    a, b = db.identity_id(con, "email", "x@ex.example"), db.identity_id(con, "phone", "+5511900000001")
    con.execute("INSERT INTO match_candidates(id, uid_a, uid_b, ident_a, ident_b, features, prior, model, input_hash,"
                " status, created_at) VALUES (77, 'u1', 'u2', ?, ?, '{}', 0.5, 'x', 'h', 'pending', 0)", (a, b))
    resolve.decide(con, 5, False, (a, b))          # the page still had the old number 5
    assert con.execute("SELECT same FROM link_decisions").fetchall() == [(0,)]
    assert con.execute("SELECT status FROM match_candidates WHERE id = 77").fetchone() == ("rejected",)


def test_two_letter_nicknames_are_near_their_names():
    assert resolve.name_check(_p(1, singles=["lu"]), _p(2, ["Luciana Prado"], source="email")) != "profile_clash"


def test_a_shared_surname_alone_is_not_the_same_name():
    """A wife whose WhatsApp says only her married surname is not her husband."""
    assert resolve.name_check(_p(1, singles=["kagan"]), _p(2, ["Leandro Kagan"], source="email")) != "agree"
    assert resolve.name_check(_p(3, singles=["leandro"]), _p(4, ["Leandro Kagan"], source="email")) == "agree"


def test_clashing_names_linked_only_by_a_contact_passed_on_are_two_people():
    """Written evidence whose names do not match (clash, profile_clash, unknown) is always
    dropped, even when strong; only agreeing names (or non-written unknown) survive."""
    passed = {"names": "clash", "written": {"n": 2, "channels": ["email"], "strong": False}, "mutual": 29}
    assert resolve.names_apart(passed)
    assert resolve.names_apart({**passed, "written": {"n": 1, "strong": True}})
    assert resolve.names_apart({**passed, "names": "profile_clash"})
    assert resolve.names_apart({**passed, "names": "unknown"})
    assert not resolve.names_apart({**passed, "names": "agree"})
    assert not resolve.names_apart({"names": "unknown", "evidence": "local_part"})
    assert resolve.names_apart({"names": "clash"})


def test_one_answer_covers_the_same_two_people_through_other_identities(base):
    """A's e-mail with B's phone, then B's e-mail with A's phone: the owner answers once."""
    con = base.con
    resolve.generate(con)
    row = con.execute("SELECT id, ident_a, ident_b FROM match_candidates WHERE status = 'pending' LIMIT 1").fetchone()
    cid, ia, ib = row
    pa = con.execute("SELECT MIN(person_id) FROM person_identities WHERE identity_id = ?", (ia,)).fetchone()[0]
    pb = con.execute("SELECT MIN(person_id) FROM person_identities WHERE identity_id = ?", (ib,)).fetchone()[0]
    # Another identity of each, asked about the other way round.
    xa = db.identity_id(con, "email", "outro.a@exemplo.example")
    xb = db.identity_id(con, "email", "outro.b@exemplo.example")
    con.execute("INSERT INTO person_identities VALUES (?, ?)", (pa, xa))
    con.execute("INSERT INTO person_identities VALUES (?, ?)", (pb, xb))
    twin = con.execute("INSERT INTO match_candidates(ident_a, ident_b, features, prior, status)"
                       " VALUES (?, ?, '{}', 0.5, 'pending')", (xb, xa)).lastrowid
    con.commit()
    shown = [c for c in resolve.review_queue(con, 10000) if {c["a"]["person_id"], c["b"]["person_id"]} == {pa, pb}]
    assert len(shown) == 1                                  # asked once
    resolve.decide(con, cid, False, (ia, ib))
    assert con.execute("SELECT status FROM match_candidates WHERE id = ?", (twin,)).fetchone()[0] == "rejected"
    assert not [c for c in resolve.review_queue(con, 10000) if {c["a"]["person_id"], c["b"]["person_id"]} == {pa, pb}]


def test_judge_skips_organisations_and_match_count_matches_review_queue_on_shared_identities(tmp_path, monkeypatch):
    from contacts import evaluate
    from contacts.web import actions

    con = sqlite3.connect(tmp_path / "org_match.db")
    con.executescript(
        db.CURATED_SCHEMA + db.PEOPLE_SCHEMA + db.CARD_SCHEMA + db.CHAT_SCHEMA + db.RAW_SCHEMA
        + "CREATE TABLE message_flags (message_id INTEGER PRIMARY KEY, from_me, is_sent, is_draft,"
          " is_spam, is_trash, is_chat, is_bulk, n_rcpt);")
    resolve.ensure_schema(con)
    # P1 (pessoa, id=1) shares identity `shared_a` with O2 (organizacao, id=2).
    # O3 (organizacao, id=3) shares identity `shared_b` with P4 (pessoa, id=4).
    # P5 (pessoa, id=5) is a plain person.
    con.executemany("INSERT INTO people(id, uid, name, is_me, kind) VALUES (?, ?, ?, 0, ?)", [
        (1, "u1", "Ana Pessoa", "pessoa"),
        (2, "u2", "Empresa Alfa", "organizacao"),
        (3, "u3", "Empresa Beta", "organizacao"),
        (4, "u4", "Bruno Pessoa", "pessoa"),
        (5, "u5", "Carla Pessoa", "pessoa"),
    ])
    shared_a = db.identity_id(con, "phone", "+551133330001")
    shared_b = db.identity_id(con, "phone", "+551133330002")
    ident_5 = db.identity_id(con, "email", "carla@exemplo.example")
    con.executemany("INSERT INTO person_identities VALUES (?, ?)", [
        (1, shared_a), (2, shared_a), (3, shared_b), (4, shared_b), (5, ident_5),
    ])
    # Pair 1: shared_a (lowest holder P1=pessoa) vs ident_5 (P5=pessoa) -> BOTH review_queue and match_count include.
    # Pair 2: shared_b (lowest holder O3=organizacao) vs ident_5 (P5=pessoa) -> BOTH exclude, and judge skips!
    con.execute("INSERT INTO match_candidates(ident_a, ident_b, features, prior, status)"
                " VALUES (?, ?, '{}', 0.7, 'pending')", (shared_a, ident_5))
    con.execute("INSERT INTO match_candidates(ident_a, ident_b, features, prior, status)"
                " VALUES (?, ?, '{}', 0.8, 'pending')", (shared_b, ident_5))
    con.commit()

    queue = resolve.review_queue(con, 100)
    assert len(queue) == actions.match_count(con) == 1
    assert {queue[0]["a"]["person_id"], queue[0]["b"]["person_id"]} == {1, 5}

    # judge() must only call the local model on the person-person pair, skipping the organisation pair.
    asked = []
    monkeypatch.setattr(evaluate, "noul", lambda model, state, q, ctx: (asked.append(state), 0.6)[1])
    counts = resolve.judge(model="stub", limit=10, con=con)
    assert counts["judged"] == 1 and counts["org"] == 1 and len(asked) == 1
    con.close()


def test_queue_xray_counts_slices_agreement_stars_homonyms_and_prints_no_pii(tmp_path, monkeypatch, capsys):
    from contacts import cli

    db_path = tmp_path / "xray.db"
    con = sqlite3.connect(db_path)
    con.executescript(
        db.CURATED_SCHEMA + db.PEOPLE_SCHEMA + db.CARD_SCHEMA + db.CHAT_SCHEMA + db.RAW_SCHEMA + closeness.SCHEMA
    )
    resolve.ensure_schema(con)

    # People with invented names, emails, phones, and social accounts.
    people_rows = [
        (1, "u1", "Ana", "pessoa"),                      # single-name star hub (3 pairs)
        (2, "u2", "Ana Castro", "pessoa"),
        (3, "u3", "Ana Lima", "pessoa"),
        (4, "u4", "Ana Quintela", "pessoa"),
        (5, "u5", "Bruno Dias", "pessoa"),               # homonym group of 3 (u5, u6, u7)
        (6, "u6", "Bruno Dias", "pessoa"),
        (7, "u7", "Bruno Dias", "pessoa"),
        (8, "u8", "Carla Yunes", "pessoa"),             # written + profile_clash pending
        (9, "u9", "Diego Corvelo", "pessoa"),
        (10, "u10", "Elena Costa", "pessoa"),            # decided confirmed (already merged!)
        (11, "u11", "Fabio Nunes", "pessoa"),            # decided rejected
        (12, "u12", "Empresa Gama", "organizacao"),      # org: skipped from queue
    ]
    con.executemany("INSERT INTO people(id, uid, name, is_me, kind) VALUES (?, ?, ?, 0, ?)", people_rows)

    idents = {
        1: db.identity_id(con, "phone", "+5511911110001"),
        2: db.identity_id(con, "email", "ana.castro@alpha.example"),
        3: db.identity_id(con, "email", "ana.lima@alpha.example"),
        4: db.identity_id(con, "email", "ana.quintela@alpha.example"),
        5: db.identity_id(con, "email", "bruno.d1@alpha.example"),
        6: db.identity_id(con, "email", "bruno.d2@alpha.example"),
        7: db.identity_id(con, "linkedin", "bruno-dias-7"),
        8: db.identity_id(con, "phone", "+5511911110008"),
        9: db.identity_id(con, "email", "diego.corvelo@alpha.example"),
        10: db.identity_id(con, "linkedin", "elena-costa-10"),
        "10b": db.identity_id(con, "phone", "+5511911110010"),  # merged into person 10!
        11: db.identity_id(con, "email", "fabio.nunes@alpha.example"),
        12: db.identity_id(con, "email", "contato@gama.example"),
    }
    for k, iid in idents.items():
        pid = 10 if k == "10b" else k
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))

    # Closeness: u2 and u8 have closeness >= 8; u5 has < 8; u1, u3, u4, u6, u7, u9 are zero; u10 > 0.
    con.executemany(
        "INSERT INTO closeness(person_id, today, peak, peak_from, peak_to, first_day, last_day, days)"
        " VALUES (?, ?, ?, '2022-01', '2023-01', '2022-01-01', '2026-01-01', 10)",
        [(2, 25, 30), (5, 4, 4), (8, 12, 15), (10, 30, 40)],
    )

    def add_cand(ia, ib, features, prior, p_judge=None, status="pending"):
        a, b = min(ia, ib), max(ia, ib)
        con.execute(
            "INSERT INTO match_candidates(ident_a, ident_b, features, prior, p_judge, status, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 0)",
            (a, b, json.dumps(features), prior, p_judge, status),
        )

    # 3 star pairs for single-name Ana (u1):
    for other, pr in ((2, 0.42), (3, 0.30), (4, 0.28)):
        add_cand(idents[1], idents[other], {"evidence": "first_only", "relation": "first_only", "names": "agree"}, pr)
    # Homonym clique of 3 for Bruno Dias (u5, u6, u7): 3 pairs
    add_cand(idents[5], idents[6], {"evidence": "name", "relation": "same", "names": "agree"}, 0.85, 0.40)
    add_cand(idents[5], idents[7], {"evidence": "name", "relation": "same", "names": "agree"}, 0.85, 0.90)
    add_cand(idents[6], idents[7], {"evidence": "name", "relation": "same", "names": "agree"}, 0.85)
    # Written + profile_clash pending
    add_cand(idents[8], idents[9], {"evidence": "written", "names": "profile_clash", "written": {"n": 1, "strong": True}}, 0.72)
    # Org pair: excluded from queue
    add_cand(idents[8], idents[12], {"evidence": "name", "relation": "same", "names": "agree"}, 0.80)
    # Decided confirmed pair whose identities already merged into person 10 (linkedin + phone):
    add_cand(idents[10], idents["10b"], {"evidence": "name", "relation": "same", "names": "agree"}, 0.86, 0.96, status="confirmed")
    con.execute("INSERT INTO link_decisions VALUES (?, ?, 1)",
                (min(idents[10], idents["10b"]), max(idents[10], idents["10b"])))
    # Decided rejected written pair with clash (email + phone):
    add_cand(idents[11], idents[8], {"evidence": "written", "names": "clash", "written": {"n": 1, "strong": False}}, 0.30, 0.02, status="rejected")
    con.execute("INSERT INTO link_decisions VALUES (?, ?, 0)",
                (min(idents[11], idents[8]), max(idents[11], idents[8])))
    con.commit()

    # Default (review_include_distant=False): the 3 zero-closeness pairs are excluded, and the
    # written+profile_clash pair (8,9) is excluded by names_apart, leaving 3 active pairs.
    xray_default = resolve.queue_xray(con)
    assert xray_default["available"] is True
    assert xray_default["summary"]["queue"] == len(resolve.review_queue(con, limit=1000)) == 3
    assert xray_default["summary"]["pending_distant"] == 3
    assert xray_default["summary"]["pending_unlikely"] == 1
    assert xray_default["summary"]["pending_orgs"] == 1

    # With include_distant=True, zero-closeness pairs rejoin the queue (6 pairs: 3 star + 3 homonym).
    xray = resolve.queue_xray(con, include_distant=True)
    assert xray["summary"]["queue"] == len(resolve.review_queue(con, limit=1000, include_distant=True)) == 6
    assert xray["summary"]["decided_candidates"] == 2
    assert xray["summary"]["decided_candidates_same"] == 1
    assert xray["summary"]["decided_candidates_diff"] == 1

    ev = {r["key"]: r for r in xray["by_evidence"]}
    assert ev["first_only"]["pending"] == 3
    assert ev["name"]["pending"] == 3 and ev["name"]["same"] == 1 and ev["name"]["agree_rate"] == 1.0
    assert ev["written"]["pending"] == 0 and ev["written"]["diff"] == 1 and ev["written"]["agree_rate"] == 0.0

    wn = {r["key"]: r for r in xray["by_written_names"]}
    assert wn["clash"]["diff"] == 1

    kp = {r["key"]: r for r in xray["by_kind_pair"]}
    assert kp["linkedin+phone"]["same"] == 1 and kp["linkedin+phone"]["agree_rate"] == 1.0
    assert kp["email+phone"]["pending"] == 3 and kp["email+phone"]["diff"] == 1

    cl = {r["key"]: r for r in xray["by_closeness"]}
    assert cl["ambos zero"]["pending"] == 3    # (1,3), (1,4), (6,7)
    assert cl["um lado (<8)"]["pending"] == 2  # (5,6), (5,7)
    assert cl["um lado (>=8)"]["pending"] == 1 # (1,2)
    assert cl["já juntos (>0)"]["same"] == 1   # merged confirmed pair on person 10

    assert xray["stars"]["single_name_hubs"] == 1
    assert xray["stars"]["single_name_pairs"] == 3
    assert xray["stars"]["single_name_max_degree"] == 3
    assert xray["homonyms"]["groups_3plus"] == 1
    assert xray["homonyms"]["profiles_in_groups"] == 3
    assert xray["homonyms"]["pairs_in_groups"] == 3
    con.close()

    # CLI entry point prints only aggregate counts — never any name, email, phone, or handle.
    monkeypatch.setattr(db, "DB", db_path)
    cli.main(["revisar", "--raio-x"])
    out = capsys.readouterr().out
    assert "RAIO-X DA FILA DE DUPLICATAS" in out
    assert "sem proximidade" in out
    assert "POR EVIDÊNCIA" in out and "POR PAR DE TIPOS DE IDENTIDADE" in out
    assert "POR FAIXA DE PRIOR" in out and "POR PROXIMIDADE DOS DOIS LADOS" in out
    for secret in ("Ana", "Bruno", "Carla", "Diego", "Elena", "Fabio", "Castro", "Dias",
                   "alpha.example", "551191111", "elena-costa", "bruno-dias"):
        assert secret not in out


def test_zero_closeness_pairs_leave_queue_by_default_and_follow_preference(tmp_path):
    from contacts import settings
    from contacts.web import actions

    con = sqlite3.connect(tmp_path / "dist.db")
    con.executescript(db.CURATED_SCHEMA + db.PEOPLE_SCHEMA + closeness.SCHEMA)
    resolve.ensure_schema(con)
    for pid in range(1, 5):
        iid = db.identity_id(con, "email", f"p{pid}@ex.example")
        con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, 0)", (pid, f"u{pid}", f"Pessoa {pid}"))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
    # Only person 1 has closeness > 0; persons 2, 3, 4 have closeness 0 (not in closeness or 0).
    con.execute("INSERT INTO closeness(person_id, today, peak, peak_from, peak_to, first_day, last_day, days)"
                " VALUES (1, 15, 20, '2024-01', '2025-01', '2024-01-01', '2026-01-01', 10)")
    con.execute("INSERT INTO match_candidates(ident_a, ident_b, features, prior, status)"
                " VALUES (1, 2, '{\"evidence\":\"name\",\"names\":\"agree\"}', 0.7, 'pending')")
    con.execute("INSERT INTO match_candidates(ident_a, ident_b, features, prior, status)"
                " VALUES (3, 4, '{\"evidence\":\"name\",\"names\":\"agree\"}', 0.7, 'pending')")
    con.commit()

    assert settings.get("review_include_distant") is False
    assert [c["a"]["uid"] for c in resolve.review_queue(con)] == ["u1"]
    assert actions.match_count(con) == resolve.queue_count(con) == 1

    settings.save({"review_include_distant": True})
    assert {c["a"]["uid"] for c in resolve.review_queue(con)} == {"u1", "u3"}
    assert actions.match_count(con) == resolve.queue_count(con) == 2
    con.close()


def test_star_questions_pick_one_or_reject_all(tmp_path):
    con = sqlite3.connect(tmp_path / "stars.db")
    con.executescript(db.CURATED_SCHEMA + db.PEOPLE_SCHEMA + closeness.SCHEMA)
    resolve.ensure_schema(con)
    people = [
        (1, "u1", "Sofia"),
        (2, "u2", "Sofia Costa"),
        (3, "u3", "Sofia Melo"),
        (4, "u4", "Sofia Pires"),
    ]
    for pid, uid, name in people:
        con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, 0)", (pid, uid, name))
        iid = db.identity_id(con, "phone" if pid == 1 else "email",
                             "+5511900010001" if pid == 1 else f"sofia{pid}@ex.example")
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
    con.execute("INSERT INTO closeness(person_id, today, peak, peak_from, peak_to, first_day, last_day, days)"
                " VALUES (1, 15, 20, '2024-01', '2025-01', '2024-01-01', '2026-01-01', 10)")
    for other, prior in ((2, 0.7), (3, 0.5), (4, 0.4)):
        con.execute("INSERT INTO match_candidates(ident_a, ident_b, features, prior, status)"
                    " VALUES (1, ?, '{\"evidence\":\"first_only\",\"relation\":\"first_only\",\"names\":\"agree\"}', ?, 'pending')",
                    (other, prior))
    con.commit()

    stars = resolve.star_questions(con)
    assert len(stars) == 1 and stars[0]["hub"]["uid"] == "u1" and stars[0]["n_pairs"] == 3
    pairs = [(c["hub_identity_id"], c["identity_id"]) for c in stars[0]["candidates"]]

    # Pick candidate 2: confirms (1, 2) and rejects (1, 3) and (1, 4).
    res = resolve.decide_star(con, pairs, chosen_ident=2)
    assert res == {"confirmed": 1, "rejected": 2, "decided": 3}
    assert resolve.star_questions(con) == []
    assert dict(con.execute("SELECT b, same FROM link_decisions WHERE a = 1")) == {2: 1, 3: 0, 4: 0}

    # Multi-select: picking [2, 3] confirms (1, 2), (1, 3) AND (2, 3), and rejects (1, 4).
    con.execute("DELETE FROM link_decisions")
    con.execute("UPDATE match_candidates SET status = 'pending'")
    con.commit()
    res_multi = resolve.decide_star(con, pairs, chosen_ident=[2, 3])
    assert res_multi == {"confirmed": 3, "rejected": 1, "decided": 4}
    assert dict(con.execute("SELECT a || '-' || b, same FROM link_decisions")) == {
        "1-2": 1, "1-3": 1, "1-4": 0, "2-3": 1,
    }
    assert resolve.star_questions(con) == []
    with pytest.raises(ValueError):
        resolve.decide_star(con, pairs, chosen_ident=[999])

    # Reset and test "nenhum" (chosen_ident=None): rejects all 3 pairs.
    con.execute("DELETE FROM link_decisions")
    con.execute("UPDATE match_candidates SET status = 'pending'")
    con.commit()
    res_none = resolve.decide_star(con, pairs, chosen_ident=None)
    assert res_none == {"confirmed": 0, "rejected": 3, "decided": 3}
    assert dict(con.execute("SELECT b, same FROM link_decisions WHERE a = 1")) == {2: 0, 3: 0, 4: 0}
    assert resolve.review_queue(con) == []
    con.close()


def test_homonym_groups_sort_into_piles_and_write_same_and_different(tmp_path):
    con = sqlite3.connect(tmp_path / "hom.db")
    con.executescript(db.CURATED_SCHEMA + db.PEOPLE_SCHEMA + closeness.SCHEMA)
    resolve.ensure_schema(con)
    for pid in range(1, 5):
        con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, 'Helena Duarte', 0)", (pid, f"u{pid}"))
        iid = db.identity_id(con, "email", f"helena{pid}@ex.example")
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
    con.execute("INSERT INTO closeness(person_id, today, peak, peak_from, peak_to, first_day, last_day, days)"
                " VALUES (1, 20, 20, '2024-01', '2025-01', '2024-01-01', '2026-01-01', 10)")
    for a in range(1, 5):
        for b in range(a + 1, 5):
            con.execute("INSERT INTO match_candidates(ident_a, ident_b, features, prior, status)"
                        " VALUES (?, ?, '{\"evidence\":\"name\",\"relation\":\"same\",\"names\":\"agree\"}', 0.8, 'pending')",
                        (a, b))
    con.commit()

    groups = resolve.homonym_groups(con, include_distant=True)
    assert len(groups) == 1 and groups[0]["name"] == "Helena Duarte"
    assert groups[0]["n_profiles"] == 4 and groups[0]["n_pairs"] == 6

    # Sort into 2 piles: [1, 2] are one person, [3, 4] are another.
    res = resolve.decide_homonyms(con, [[1, 2], [3, 4]])
    assert res == {"same_pairs": 2, "diff_pairs": 4, "decided": 6}
    verdicts = {(a, b): same for a, b, same in con.execute("SELECT a, b, same FROM link_decisions")}
    assert verdicts[(1, 2)] == 1 and verdicts[(3, 4)] == 1
    for a in (1, 2):
        for b in (3, 4):
            assert verdicts[(a, b)] == 0
    assert resolve.homonym_groups(con, include_distant=True) == []
    con.close()


def test_queue_xray_handles_missing_candidates_table(tmp_path, capsys):
    con = sqlite3.connect(tmp_path / "empty.db")
    con.executescript(db.CURATED_SCHEMA + db.PEOPLE_SCHEMA)
    report = resolve.print_xray(con)
    assert report["available"] is False
    assert "Nenhum candidato" in capsys.readouterr().out
    con.close()


def test_pair_facts_and_pair_state_stay_byte_for_byte_identical_even_in_english(monkeypatch):
    """pair_facts and pair_state feed the local judge's input hash and prompt: their Portuguese
    output is frozen byte for byte regardless of the active interface language."""
    from contacts import i18n

    monkeypatch.setattr(resolve, "_region_default", lambda: "BR")
    samples = [
        (
            {
                "written": {"writer": "a", "channels": ["chat", "email"], "n": 2, "strong": True},
                "mutual": 4,
                "shared_groups": 1,
                "complementary": True,
                "same_app": {"whatsapp": "sequence", "signal": "parallel"},
                "conflict": "linkedin",
                "rarity": {"class": "rare"},
            },
            [
                "A escreveu numa conversa individual e no texto dos próprios e-mails um e-mail ou telefone que pertence a B (2 vez(es)).",
                "A e B têm 4 contato(s) em comum (pessoas que aparecem com os dois em grupos ou e-mails).",
                "A e B estão juntos em 1 grupo(s) de conversa.",
                "A e B nunca aparecem no mesmo canal.",
                "No WhatsApp, as conversas de A e de B acontecem uma depois da outra.",
                "No Signal, as conversas de A e de B acontecem ao mesmo tempo.",
                "A e B têm, cada um, a sua própria conta no LinkedIn.",
                "O nome é raro neste arquivo.",
            ],
        ),
        (
            {
                "written": {"writer": "b", "channels": ["chat"], "n": 1, "strong": False},
                "conflict": "agenda_phone",
                "rarity": {"class": "uncommon"},
            },
            [
                "B escreveu numa conversa individual um e-mail ou telefone que pertence a A (1 vez(es)).",
                "O dono salvou A e B na agenda dele como dois contatos, com números diferentes.",
                "O nome é pouco comum neste arquivo.",
            ],
        ),
        (
            {
                "mutual": 1,
                "shared_groups": 3,
                "conflict": "twitter",
                "rarity": {"class": "usual"},
            },
            [
                "A e B têm 1 contato(s) em comum (pessoas que aparecem com os dois em grupos ou e-mails).",
                "A e B estão juntos em 3 grupo(s) de conversa.",
                "A e B têm, cada um, a sua própria conta no Twitter.",
                "O nome é razoavelmente comum neste arquivo.",
            ],
        ),
        (
            {"rarity": {"class": "common"}},
            ["O nome é muito comum neste arquivo."],
        ),
        ({}, []),
    ]

    b = Base()
    b.person(3, "eu@x.com", mail=True, me=True)
    b.person(1, "ana.souza@acme.com.br", mail=True)
    b.person(2, "+5511987654321", cards=[{"origin": "whatsapp", "nickname": "Ana"}])
    b.mail("ana.souza@acme.com.br", "Ana Souza", ["eu@x.com"])
    b.chat("whatsapp", ["+5511987654321"], [
        (T0 + 500 * DAY, 0, "oi! meu email é Ana.Souza@acme.com.br, manda lá"),
        (T0 + 501 * DAY, 1, "beleza"),
    ])
    b.person(4, "+5521991234567", cards=[{"origin": "whatsapp", "nickname": "Wolfgang Mozartino"}])
    b.person(5, "wolf@musica.com", mail=True)
    b.mail("wolf@musica.com", "Wolfgang Mozartino", ["eu@x.com"])
    b.chat("whatsapp", ["+5521991234567"], [(T0 + 900 * DAY, 0, "tudo certo")])
    b.con.commit()
    resolve.generate(b.con)

    expected_state_1_2 = (
        'Duas fichas do arquivo de EU que talvez sejam da mesma pessoa.\n\n'
        'PESSOA A\n'
        '- nomes: "Ana Souza" (nome no e-mail)\n'
        '- contas: 1 e-mail\n'
        '- endereços de e-mail: ana.souza@acme.com.br\n'
        '- atividade: e-mail 2017–2017 (1 mensagens)\n'
        '- algumas linhas que a pessoa escreveu:\n'
        '  [2017 e-mail] oi\n\n'
        'PESSOA B\n'
        '- nomes: "Ana" (nome que a própria pessoa escolheu no WhatsApp)\n'
        '- contas: 1 telefone (telefone de: BR)\n'
        '- atividade: WhatsApp 2018–2018 (2 mensagens na conversa individual)\n'
        '- algumas linhas que a pessoa escreveu:\n'
        '  [2018 chat] oi! meu email é Ana.Souza@acme.com.br, manda lá\n\n'
        'FATOS SOBRE O PAR:\n'
        '- B escreveu numa conversa individual um e-mail ou telefone que pertence a A (1 vez(es)).\n'
        '- A e B nunca aparecem no mesmo canal.\n'
        '- Onde B escreveu o contato de A: [2018 chat] oi! meu email é [contato de A], manda lá'
    )
    expected_state_4_5 = (
        'Duas fichas do arquivo de EU que talvez sejam da mesma pessoa.\n\n'
        'PESSOA A\n'
        '- nomes: "Wolfgang Mozartino" (nome que a própria pessoa escolheu no WhatsApp)\n'
        '- contas: 1 telefone (telefone de: BR)\n'
        '- atividade: WhatsApp 2019–2019 (1 mensagens na conversa individual)\n\n'
        'PESSOA B\n'
        '- nomes: "Wolfgang Mozartino" (nome no e-mail)\n'
        '- contas: 1 e-mail\n'
        '- endereços de e-mail: wolf@musica.com\n'
        '- atividade: e-mail 2017–2017 (1 mensagens)\n'
        '- algumas linhas que a pessoa escreveu:\n'
        '  [2017 e-mail] oi\n\n'
        'FATOS SOBRE O PAR:\n'
        '- A e B nunca aparecem no mesmo canal.\n'
        '- O nome é razoavelmente comum neste arquivo.'
    )

    pair_1_2 = _pair(b.con, 1, 2)
    pair_4_5 = _pair(b.con, 4, 5)
    for lang in ("pt", "en"):
        with i18n.using(lang):
            for feat, expected_facts in samples:
                assert resolve.pair_facts(feat) == expected_facts
            assert resolve.pair_state(b.con, *pair_1_2["idents"], pair_1_2["features"]) == expected_state_1_2
            assert resolve.pair_state(b.con, *pair_4_5["idents"], pair_4_5["features"]) == expected_state_4_5
    b.con.close()


def test_merged_pairs_order_by_closeness_then_calib_doubt_then_weakest_evidence_with_circles(tmp_path):
    from contacts import people, resolve_calib

    con = sqlite3.connect(tmp_path / "order.db")
    con.executescript(db.CURATED_SCHEMA + db.PEOPLE_SCHEMA + closeness.SCHEMA + people.MERGES_SCHEMA)
    resolve.ensure_schema(con)
    resolve_calib.ensure_schema(con)

    # Four people across circles:
    # u1: today=30, peak=30 -> max=30.0 (proximos)
    # u2: today=12, peak=10 -> max=12.0 (presentes)
    # u3: today=2,  peak=20 -> max=12.0 (passado) — tied with u2 on MAX(today, peak*0.6)=12.0!
    # u4: today=2,  peak=4  -> max=2.4  (distantes)
    # u5: not in closeness  -> max=0.0  (circle=None)
    people_rows = [
        (1, "u1", "Pessoa Proxima", "pessoa"),
        (2, "u2", "Pessoa Presente", "pessoa"),
        (3, "u3", "Pessoa Passado", "pessoa"),
        (4, "u4", "Pessoa Distante", "pessoa"),
        (5, "u5", "Pessoa Sem Contato", "pessoa"),
    ]
    con.executemany("INSERT INTO people(id, uid, name, is_me, kind) VALUES (?, ?, ?, 0, ?)", people_rows)
    con.executemany(
        "INSERT INTO closeness(person_id, today, peak) VALUES (?, ?, ?)",
        [(1, 30.0, 30.0), (2, 12.0, 10.0), (3, 2.0, 20.0), (4, 2.0, 4.0)],
    )

    def add_link(pid, seq, ev, kind_a="email", kind_b="phone"):
        ia = db.identity_id(con, kind_a, f"a-{pid}-{seq}@ex.example" if kind_a == "email" else f"+5511900{pid:02d}{seq:03d}")
        ib = db.identity_id(con, kind_b, f"b-{pid}-{seq}@ex.example" if kind_b == "email" else f"+5511910{pid:02d}{seq:03d}")
        con.executemany("INSERT OR IGNORE INTO person_identities VALUES (?, ?)", [(pid, ia), (pid, ib)])
        con.execute(
            "INSERT INTO person_merges(person_id, seq, evidence, ident_a, ident_b, side_a, side_b)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (pid, seq, ev, ia, ib, json.dumps([ia]), json.dumps([ib])),
        )
        return ia, ib

    # u1 has highest closeness (30.0) even though merged by strongest reviewable evidence ('signature').
    add_link(1, 1, "signature")
    # u2 and u3 tie at closeness 12.0:
    # u2 has two links: 'written' (stronger) and 'approx' (weaker) -> 'approx' before 'written'.
    add_link(2, 1, "written")
    add_link(2, 2, "approx")
    # u3 has a 'signature' link flagged as calibration doubt (p_cal=0.06) -> beats u2's non-doubted links on the tie!
    ia3, ib3 = add_link(3, 1, "signature")
    # u4 has closeness 2.4 ('judge') and u5 has closeness 0.0 ('calib').
    add_link(4, 1, "judge")
    add_link(5, 1, "calib")

    cid3 = con.execute(
        "INSERT INTO match_candidates(uid_a, uid_b, ident_a, ident_b, features, prior, status, created_at)"
        " VALUES ('u3', 'u3', ?, ?, '{\"evidence\":\"name\"}', 0.8, 'auto', 0)",
        (min(ia3, ib3), max(ia3, ib3)),
    ).lastrowid
    con.execute(
        "INSERT INTO match_calibration_state(id, input_hash, active, n_pos, n_neg, auc, brier, low_cutoff, high_cutoff, metrics_json, updated_at)"
        " VALUES (1, 'h', 1, 20, 20, 0.95, 0.05, 0.20, 0.90, '{}', 1)"
    )
    con.execute(
        "INSERT INTO match_calibration(candidate_id, p_cal, band, reason, updated_at)"
        " VALUES (?, 0.06, 'low', 'calibrado como diferentes: nome comum', 1)",
        (cid3,),
    )
    con.commit()

    items = resolve.merged_pairs_for_review(con, limit=20)
    assert [(it["uid"], it["evidence"], it["circle"]) for it in items] == [
        ("u1", "signature", "proximos"),
        ("u3", "signature", "passado"),
        ("u2", "approx", "presentes"),
        ("u2", "written", "presentes"),
        ("u4", "judge", "distantes"),
        ("u5", "calib", None),
    ]
    # Within a single band ('signature'), closeness still comes first (u1=30.0 before u3=12.0).
    sig_only = resolve.merged_pairs_for_review(con, limit=20, evidence=("signature",))
    assert [it["uid"] for it in sig_only] == ["u1", "u3"]
    con.close()


def test_merged_pairs_leave_out_all_four_org_cases_and_count_them(tmp_path):
    from contacts import kinds, orgs, people

    con = sqlite3.connect(tmp_path / "orgs_out.db")
    con.executescript(
        db.CURATED_SCHEMA + db.PEOPLE_SCHEMA + db.CARD_SCHEMA + closeness.SCHEMA + people.MERGES_SCHEMA + orgs.SCHEMA
    )
    kinds.ensure_schema(con)

    def add_person_merge(pid, name, side_a_vals, side_b_vals, b_card_name=None):
        con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (?, ?, ?, 0, 'pessoa')",
                    (pid, f"u{pid}", name))
        sa_ids, sb_ids = [], []
        for kind, val in side_a_vals:
            iid = db.identity_id(con, kind, val)
            sa_ids.append(iid)
            con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
        for kind, val in side_b_vals:
            iid = db.identity_id(con, kind, val)
            sb_ids.append(iid)
            con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
        if b_card_name:
            cid = db.add_card(con, "agenda", "x.vcf", [(k, v, "", v) for k, v in side_b_vals], name=b_card_name)
            con.execute("INSERT INTO person_cards VALUES (?, ?)", (pid, cid))
        con.execute(
            "INSERT INTO person_merges(person_id, seq, evidence, ident_a, ident_b, side_a, side_b)"
            " VALUES (?, 1, 'name', ?, ?, ?, ?)",
            (pid, sa_ids[0], sb_ids[0], json.dumps(sa_ids), json.dumps(sb_ids)),
        )
        return sa_ids, sb_ids

    # Left out (a): side B has an identity anchored in person_org with p >= orgs.THRESHOLD
    _, sb1 = add_person_merge(1, "Ana Pessoa", [("email", "ana@pessoal.example")], [("email", "ana@loja.example")])
    con.execute("INSERT INTO person_org(anchor, p, model, created_at) VALUES (?, ?, 'modelo', 1)",
                (sb1[0], orgs.THRESHOLD))

    # Left out (b1 & b2): owner_kind says 'organizacao' or 'outro' on an identity of the side
    _, sb2 = add_person_merge(2, "Bruno Pessoa", [("email", "bruno@pessoal.example")], [("phone", "+5511922220002")])
    con.execute("INSERT INTO owner_kind(identity_id, kind, created_at) VALUES (?, 'organizacao', 1)", (sb2[0],))
    _, sb3 = add_person_merge(3, "Carla Pessoa", [("email", "carla@pessoal.example")], [("phone", "+5511922220003")])
    con.execute("INSERT INTO owner_kind(identity_id, kind, created_at) VALUES (?, 'outro', 1)", (sb3[0],))

    # Left out (c): card name on side B matches orgs.business_name
    add_person_merge(4, "Diego Pessoa", [("email", "diego@pessoal.example")], [("phone", "+5511922220004")],
                     b_card_name="Clínica Modelo Ltda")

    # Left out (d): side B has ONLY emails, all desk or machine addresses
    add_person_merge(5, "Elena Pessoa", [("email", "elena@pessoal.example")],
                     [("email", "atendimento@empresa.example"), ("email", "no_reply@empresa.example")])

    # Kept 1: plain person+person merge (person_org below threshold and owner_kind == 'pessoa')
    _, sb6 = add_person_merge(6, "Fabio Pessoa", [("email", "fabio@pessoal.example")], [("phone", "+5511922220006")],
                              b_card_name="Fabio Nunes")
    con.execute("INSERT INTO person_org(anchor, p, model, created_at) VALUES (?, ?, 'modelo', 1)",
                (sb6[0], orgs.THRESHOLD - 0.05))
    con.execute("INSERT INTO owner_kind(identity_id, kind, created_at) VALUES (?, 'pessoa', 1)", (sb6[0],))

    # Kept 2: side B has a desk email PLUS a personal email -> NOT all desk/machine, stays in list
    add_person_merge(7, "Gabi Pessoa", [("phone", "+5511922220007")],
                     [("email", "contato@estudiogabi.example"), ("email", "gabi@estudiogabi.example")])

    # Kept 3: side B has a desk email PLUS a phone -> NOT email-only, stays in list
    add_person_merge(8, "Hugo Pessoa", [("email", "hugo@pessoal.example")],
                     [("email", "suporte@hugo.example"), ("phone", "+5511922220008")])
    con.commit()

    kept = resolve.merged_pairs_for_review(con, limit=20)
    assert [it["uid"] for it in kept] == ["u6", "u7", "u8"]
    assert resolve.merged_pairs_count(con) == 3
    assert resolve.merged_orgs_count(con) == 5

    org_items = resolve.merged_pairs_for_review(con, limit=20, only_orgs=True)
    assert {it["uid"] for it in org_items} == {"u1", "u2", "u3", "u4", "u5"}
    con.close()


def test_side_clues_profile_names_period_and_shared_group_titles():
    from contacts import people

    b = Base()
    b.con.executescript(people.MERGES_SCHEMA)
    b.person(3, "eu@x.com", mail=True, me=True)
    # Person 1 holds two merged sides:
    # Side A: email + old phone + address-book card + twitter card (handle in nickname is NOT a messenger profile_name!)
    # Side B: new phone with ONLY a WhatsApp card whose nickname is "Rafa Monteiro" (no saved name).
    ia_mail = db.identity_id(b.con, "email", "rafa@exemplo.example")
    ia_phone = db.identity_id(b.con, "phone", "+5511911112222")
    ia_tw = db.identity_id(b.con, "twitter", "rafamont")
    ib_phone = db.identity_id(b.con, "phone", "+5511933334444")
    other_phone = db.identity_id(b.con, "phone", "+5511955556666")
    b.ident.update({
        "rafa@exemplo.example": ia_mail,
        "+5511911112222": ia_phone,
        "rafamont": ia_tw,
        "+5511933334444": ib_phone,
        "+5511955556666": other_phone,
    })
    b.con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (1, 'u1', 'Rafael Monteiro', 0, 'pessoa')")
    b.con.execute("INSERT INTO addresses(email, domain) VALUES ('rafa@exemplo.example', 'exemplo.example')")
    for iid in (ia_mail, ia_phone, ia_tw, ib_phone):
        b.con.execute("INSERT INTO person_identities VALUES (1, ?)", (iid,))

    c_ag = db.add_card(b.con, "agenda", "a.vcf", [("email", "rafa@exemplo.example", "", ""), ("phone", "+5511911112222", "", "")],
                       name="Rafael Monteiro")
    c_tw = db.add_card(b.con, "twitter", "tw", [("twitter", "rafamont", "", "")], name="Rafael Monteiro", nickname="@rafamont")
    c_wa_b = db.add_card(b.con, "whatsapp", "wa", [("phone", "+5511933334444", "", "")], name="", nickname="Rafa Monteiro")
    for cid in (c_ag, c_tw, c_wa_b):
        b.con.execute("INSERT INTO person_cards VALUES (1, ?)", (cid,))

    # Activity on Side A: 2 personal emails (Mar 2018 and Jun 2019) + 3 direct WhatsApp messages (Aug 2020) = 5 msgs.
    ts_2018_03 = 1521000000  # 2018-03-14
    ts_2019_06 = 1560500000  # 2019-06-14
    ts_2020_08 = 1597500000  # 2020-08-15
    b.mail("rafa@exemplo.example", "Rafael Monteiro", ["eu@x.com"], ts=ts_2018_03)
    b.mail("eu@x.com", "Eu", ["rafa@exemplo.example"], from_me=1, ts=ts_2019_06)
    b.chat("whatsapp", ["+5511911112222"], [
        (ts_2020_08, 0, "oi"),
        (ts_2020_08 + 60, 1, "tudo bem"),
        (ts_2020_08 + 120, 0, "mudei de numero"),
    ])

    # Activity on Side B: 2 direct WhatsApp messages (Jan 2021) + 1 message sent by ib_phone in a group (May 2023)
    # (plus 1 message sent by someone else in that group, which must NOT count toward Side B!).
    ts_2021_01 = 1610500000  # 2021-01-13
    ts_2023_05 = 1684000000  # 2023-05-13
    b.chat("whatsapp", ["+5511933334444"], [
        (ts_2021_01, 0, "numero novo!"),
        (ts_2021_01 + 30, 1, "anotado"),
    ])
    for idx, title in enumerate(["Grupo Um", "Grupo Dois", "Grupo Três", "Grupo Quatro"]):
        cur = b.con.execute("INSERT INTO chat_threads(source, title, is_group) VALUES ('whatsapp', ?, 1)", (title,))
        gid = cur.lastrowid
        b.con.executemany("INSERT INTO chat_members VALUES (?, ?)", [(gid, ia_phone), (gid, ib_phone), (gid, other_phone)])
        if idx == 0:
            b.con.execute("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text) VALUES (?, ?, ?, 0, 'text', 'fala pessoal')",
                          (gid, ts_2023_05, ib_phone))
            b.con.execute("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text) VALUES (?, ?, ?, 0, 'text', 'mensagem de terceiro')",
                          (gid, ts_2023_05 + 100, other_phone))

    b.con.execute(
        "INSERT INTO person_merges(person_id, seq, evidence, ident_a, ident_b, side_a, side_b)"
        " VALUES (1, 1, 'judge', ?, ?, ?, ?)",
        (ia_mail, ib_phone, json.dumps([ia_mail, ia_phone, ia_tw]), json.dumps([ib_phone])),
    )
    b.con.commit()

    items = resolve.merged_pairs_for_review(b.con, limit=10)
    assert len(items) == 1
    it = items[0]
    # Twitter handle is not in profile_names; WhatsApp push name on Side B is!
    assert it["a"]["profile_names"] == []
    assert it["b"]["names"] == []
    assert it["b"]["profile_names"] == [{"origin": "whatsapp", "name": "Rafa Monteiro"}]
    assert it["a"]["period"] == {"first": "2018-03-14", "last": "2020-08-15", "n": 5}
    assert it["b"]["period"] == {"first": "2021-01-13", "last": "2023-05-13", "n": 3}
    assert len(it["shared_groups"]) == 3
    assert it["shared_groups"] == ["Grupo Um", "Grupo Dois", "Grupo Três"]
    b.con.close()


def test_pair_fact_msgs_and_calib_reason_in_portuguese_and_english():
    from contacts import i18n, resolve_calib

    real_case = {
        "relation": "same",
        "names": "agree",
        "name_source": ["profile", "saved"],
        "sources": [["agenda", "email", "whatsapp"], ["whatsapp"]],
        "rarity": {"class": "rare", "expected": 0.01, "carriers": 2},
        "same_app": {"whatsapp": "sequence"},
        "shared_groups": 1,
        "mutual": 3,
    }
    msgs = resolve.pair_fact_msgs(real_case)
    pt = [i18n.render(m, "pt") for m in msgs]
    en = [i18n.render(m, "en") for m in msgs]
    assert pt == [
        "Mesmo nome completo: o nome de B é o do perfil no WhatsApp; o de A, o que você salvou na agenda.",
        "A e B têm 3 contatos em comum (pessoas que aparecem com os dois em grupos ou e-mails).",
        "A e B estão juntos em 1 grupo de conversa.",
        "As conversas pelo número de A param e as pelo número de B começam: parece troca de número.",
        "O nome é raro neste arquivo.",
    ]
    assert en == [
        "Same full name: B's comes from their WhatsApp profile; A's is the one you saved in your contacts.",
        "A and B have 3 mutual contacts (people who appear with both in groups or emails).",
        "A and B are together in 1 group chat.",
        "Conversations on A's number stop and those on B's number begin: looks like a number change.",
        "The name is rare in this archive.",
    ]

    # Reversed chronological order (B stopped before A started) flips {old}/{new} to B -> A.
    rev_msgs = resolve.pair_fact_msgs(
        {"same_app": {"whatsapp": "sequence"}},
        side_a={"identities": [{"kind": "phone", "value": "+551190002"}], "period": {"first": "2023-01-01", "last": "2025-01-01", "n": 4}},
        side_b={"identities": [{"kind": "phone", "value": "+551190001"}], "period": {"first": "2019-01-01", "last": "2022-06-01", "n": 9}},
    )
    assert [i18n.render(m, "pt") for m in rev_msgs] == [
        "As conversas pelo número de B param e as pelo número de A começam: parece troca de número."
    ]
    assert [i18n.render(m, "en") for m in rev_msgs] == [
        "Conversations on B's number stop and those on A's number begin: looks like a number change."
    ]

    # Calibration technical reason stays untouched in PT and translates cleanly in EN.
    raw_pos = "calibrado nas suas decisões: pontuação das regras · opinião do modelo local · e-mail × telefone"
    raw_neg = "calibrado como diferentes: nome raro · conversas em sequência"
    with i18n.using("pt"):
        assert resolve_calib.localize_reason(raw_pos) == raw_pos
        assert resolve_calib.localize_reason(raw_neg) == raw_neg
    with i18n.using("en"):
        assert resolve_calib.localize_reason(raw_pos) == (
            "calibrated on your decisions: rule score · local model's opinion · email × phone"
        )
        assert resolve_calib.localize_reason(raw_neg) == (
            "calibrated as different: rare name · sequential conversations"
        )


def _list_mail(b: Base, list_id: str, sender: str, sender_name: str, cc_emails: list[str],
               *, spam: int = 0, bulk: int = 1, ts: int = T0) -> None:
    b.n_msg += 1
    mid = b.n_msg
    b.con.execute(
        "INSERT INTO messages(id, gm_thrid, ts, list_id, body, body_new) VALUES (?, ?, ?, ?, 'msg', 'msg')",
        (mid, f"th-{mid}", ts, list_id),
    )
    b.con.execute("INSERT INTO message_flags VALUES (?, 0, 0, 0, ?, 0, 0, ?, ?)",
                  (mid, spam, bulk, len(cc_emails)))
    b.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)",
                  (mid, b.address(sender), sender_name))
    for email in cc_emails:
        b.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'cc', NULL)", (mid, b.address(email)))


def test_communities_exclusions_list_threads_and_size_filter(monkeypatch):
    from contacts import kinds, orgs

    monkeypatch.setattr(resolve, "_region_default", lambda: "BR")
    b = Base()
    b.con.executescript(orgs.SCHEMA + kinds.SCHEMA)
    b.person(1, "eu@exemplo.example", "+5511900000001", mail=True, me=True)
    # Shared owner phone on an extra entry -> excluded as owner.
    b.person(2, "+5511900000001", cards=[{"origin": "whatsapp", "nickname": "Clonado"}])
    # Org by person_org, org by owner_kind, org by business_name, machine email, desk email.
    b.person(3, "org1@loja.example", mail=True)
    b.con.execute("INSERT INTO person_org VALUES (?, 0.95, 'modelo', 1)", (b.ident["org1@loja.example"],))
    b.person(4, "+5511900000004", cards=[{"origin": "whatsapp", "nickname": "Bot"}])
    b.con.execute("INSERT INTO owner_kind VALUES (?, 'outro', 1)", (b.ident["+5511900000004"],))
    b.person(5, "+5511900000005", cards=[{"origin": "agenda", "name": "Padaria Central Ltda"}])
    b.person(6, "noreply@sistema.example", mail=True)
    b.person(7, "atendimento@servico.example", mail=True)

    # 12 real people with phones and emails.
    real_pids = list(range(10, 22))
    for pid in real_pids:
        b.person(
            pid,
            f"+55119100000{pid}",
            f"pessoa{pid}@rede.example",
            cards=[{"origin": "agenda", "name": _filler_name(pid)}],
        )

    # Group 1 (valid, 6 real people + all excluded entities -> only the 6 real people enter).
    b.chat(
        "whatsapp",
        ["+5511900000001", "+5511900000004", "+5511900000005", *(f"+55119100000{p}" for p in real_pids[:6])],
        [],
        group=True,
    )
    # Group 2 (exceeds MAX_COMMUNITY when capped at 8 -> filtered out).
    b.chat("whatsapp", [f"+55119100000{p}" for p in real_pids[:10]], [], group=True)
    # 1-on-1 chat -> never a community.
    b.chat("whatsapp", [f"+55119100000{real_pids[0]}"], [(T0, 0, "oi")], group=False)

    # Mailing list 1 (valid: 5 real people + owner + org + machine + desk; bulk=1 allowed).
    _list_mail(
        b,
        "Lista Rede <rede.listas.example>",
        f"pessoa{real_pids[0]}@rede.example",
        _filler_name(real_pids[0]),
        [
            "eu@exemplo.example", "org1@loja.example", "noreply@sistema.example", "atendimento@servico.example",
            *(f"pessoa{p}@rede.example" for p in real_pids[1:5]),
        ],
        bulk=1,
    )
    # Spam list -> excluded.
    _list_mail(
        b,
        "<spam.listas.example>",
        f"pessoa{real_pids[5]}@rede.example",
        _filler_name(real_pids[5]),
        [f"pessoa{p}@rede.example" for p in real_pids[6:9]],
        spam=1,
    )
    # Big non-list email thread (> MAX_PARTIES = 8: 9 real people, bulk=1 allowed).
    b.n_msg += 1
    mid_big = b.n_msg
    b.con.execute("INSERT INTO messages(id, gm_thrid, ts, body, body_new) VALUES (?, 'th-big', ?, 'x', 'x')",
                  (mid_big, T0))
    b.con.execute("INSERT INTO message_flags VALUES (?, 0, 0, 0, 0, 0, 0, 1, 9)", (mid_big,))
    b.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', 'Org')",
                  (mid_big, b.address(f"pessoa{real_pids[0]}@rede.example")))
    for p in real_pids[1:9]:
        b.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'cc', NULL)",
                      (mid_big, b.address(f"pessoa{p}@rede.example")))
    # Small non-list email thread (<= MAX_PARTIES: 4 real people -> NOT an email community).
    b.mail(f"pessoa{real_pids[0]}@rede.example", "P", [f"pessoa{p}@rede.example" for p in real_pids[1:4]])
    b.con.commit()

    monkeypatch.setattr(resolve, "MAX_COMMUNITY", 9)
    people = resolve.load(b.con)
    chat_comms, mail_comms = resolve.communities(b.con, people)
    assert chat_comms == [set(real_pids[:6])]               # size 10 group dropped (> MAX_COMMUNITY=9)
    assert len(mail_comms) == 2                             # valid list (5) + big thread (9); spam & small thread out
    assert set(real_pids[:5]) in mail_comms
    assert set(real_pids[:9]) in mail_comms
    for bad_pid in (1, 2, 3, 4, 5, 6, 7):
        assert all(bad_pid not in c for c in chat_comms + mail_comms)
    b.con.close()


def test_context_scoring_math_completing_lift_candidates_in_group_and_existing_relation(monkeypatch):
    monkeypatch.setattr(resolve, "_region_default", lambda: "BR")
    b = Base()
    b.person(1, "eu@exemplo.example", mail=True, me=True)

    # Background community of 120 people so N is realistic and lift can be tested cleanly.
    bg_phones = []
    for i in range(120):
        pid = 1000 + i
        phone = f"+551197000{i:04d}"
        b.person(pid, phone, cards=[{"origin": "agenda", "name": _filler_name(i)}])
        bg_phones.append(phone)
    b.chat("whatsapp", bg_phones[:50], [], group=True)
    b.chat("whatsapp", bg_phones[50:100], [], group=True)
    b.chat("whatsapp", bg_phones[100:120], [], group=True)

    # 5 already-merged people shared between chat group G1 and mailing list L1 (and 4 of them in L2).
    shared_phones, shared_mails = [], []
    for idx in range(5):
        pid = 10 + idx
        ph, em = f"+55119200000{idx}", f"comum{idx}@comunidade.example"
        b.person(pid, ph, em, cards=[{"origin": "agenda", "name": _filler_name(130 + idx)}], mail=True)
        shared_phones.append(ph)
        shared_mails.append(em)

    # Single-name people in chat group G1 (WhatsApp-only, no email):
    # - 20: "Carla" -> matches 1 unique "Carla Yunes Prado" (30) in L1/L2, while "Carla Na Conversa" (31) is INSIDE G1!
    # - 21: "Bruno 🚀" -> matches 2 Brunos (32, 33) in L1 -> context_some (candidates = 2)
    # - 22: "Helena" -> matches 3 Helenas (34, 35, 36) in L1 -> context_some (candidates = 3)
    # - 23: "Marcos" -> matches 4 Marcos (37, 38, 39, 40) in L1 -> > 3, ignored!
    # - 24: "Lívia" -> accent test against "Livia Tavares" (41) in L1 -> unique!
    # - 25: "Rafa" (with email rcostello@rede.example + single name "Rafael") -> already has local_part with 42, keeps relation & adds context!
    b.person(20, "+5511930000020", cards=[{"origin": "whatsapp", "nickname": "Carla"}])
    b.person(21, "+5511930000021", cards=[{"origin": "whatsapp", "nickname": "Bruno 🚀"}])
    b.person(22, "+5511930000022", cards=[{"origin": "whatsapp", "nickname": "Helena"}])
    b.person(23, "+5511930000023", cards=[{"origin": "whatsapp", "nickname": "Marcos"}])
    b.person(24, "+5511930000024", cards=[{"origin": "whatsapp", "nickname": "Lívia"}])
    b.person(25, "+5511930000025", "rcostello@rede.example", cards=[{"origin": "whatsapp", "nickname": "Rafael"}])

    # B inside G1: "Carla Na Conversa" (31) is in BOTH G1 and L1 -> excluded because B is in G1!
    b.person(31, "+5511930000031", "carla.conversa@comunidade.example",
             cards=[{"origin": "agenda", "name": "Carla Na Conversa"}], mail=True)

    # Email-only full-name members of L1:
    l1_only = [
        (30, "carla.prado@comunidade.example", "Carla Yunes Prado"),
        (32, "bruno.costa@comunidade.example", "Bruno Exemplo Costa"),
        (33, "bruno.nogueira@comunidade.example", "Bruno Exemplo Nogueira"),
        (34, "helena.a@comunidade.example", "Helena Corvelo"),
        (35, "helena.b@comunidade.example", "Helena Duarte"),
        (36, "helena.c@comunidade.example", "Helena Siqueira"),
        (37, "marcos.1@comunidade.example", "Marcos Quintela"),
        (38, "marcos.2@comunidade.example", "Marcos Souza"),
        (39, "marcos.3@comunidade.example", "Marcos Lima"),
        (40, "marcos.4@comunidade.example", "Marcos Carvalhal"),
        (41, "livia.t@comunidade.example", "Livia Tavares"),
        (42, "rafael.costello@comunidade.example", "Rafael Costello"),
    ]
    for pid, em, full_name in l1_only:
        b.person(pid, em)
        b.mail(em, full_name, ["eu@exemplo.example"])

    # Make G1 > MAX_GROUP (65 members total) so resolve.load does NOT create mutual contacts from G1!
    g1_fillers = bg_phones[:53]
    b.chat(
        "whatsapp",
        [*shared_phones, "+5511930000020", "+5511930000021", "+5511930000022", "+5511930000023",
         "+5511930000024", "+5511930000025", "+5511930000031", *g1_fillers],
        [],
        group=True,
    )
    # Add extra background list community so N >= 450 (making G1 of size 65 + L1 of size 18 have high lift: 6 * 450 / (65 * 18) > 2 -> add 350 bg people).
    bg_list_mails = []
    for i in range(350):
        pid = 2000 + i
        em = f"membro{i}@boletim.example"
        b.person(pid, em, cards=[{"origin": "agenda", "name": f"Bol{_filler_name(i)}"}])
        bg_list_mails.append(em)
    _list_mail(b, "<boletim.listas.example>", bg_list_mails[0], "Membro", bg_list_mails[1:])

    # L1 shares 6 people with G1 (10..14 + 31): lift = 6 * ~485 / (65 * 18) = 2.48? Wait: keep G1 at 30 or N at 1000?
    # Better: with 350 bg + 120 bg = ~485 people, make G1 have 62 members and L1 share 15 people -> lift = 15 * 500 / (62 * 27) = 4.48, or 18 shared -> lift = 18 * 510 / (64 * 30) = 4.78, or add 200 more bg people so N = 700 -> lift = 6 * 700 / (65 * 18) = 3.59? With 12 shared: 12 * 700 / (65 * 24) = 5.38 >= 5.0!
    more_shared_ph, more_shared_em = [], []
    for idx in range(7):
        pid = 50 + idx
        ph, em = f"+55119250000{idx}", f"comum_extra{idx}@comunidade.example"
        b.person(pid, ph, em, cards=[{"origin": "agenda", "name": _filler_name(140 + idx)}], mail=True)
        more_shared_ph.append(ph)
        more_shared_em.append(em)
    for idx in range(220):
        pid = 3000 + idx
        em = f"extra{idx}@boletim.example"
        b.person(pid, em, cards=[{"origin": "agenda", "name": f"Ext{_filler_name(idx)}"}])
        bg_list_mails.append(em)
    _list_mail(b, "<boletim2.listas.example>", bg_list_mails[350], "Membro", bg_list_mails[351:])

    # Rebuild G1 cleanly as the sole completing group (size 65 > MAX_GROUP, sharing 13 people with L1 -> lift > 5.5):
    b.con.execute("DELETE FROM chat_members WHERE thread_id = (SELECT MAX(id) FROM chat_threads)")
    b.con.execute("DELETE FROM chat_threads WHERE id = (SELECT MAX(id) FROM chat_threads)")
    b.chat(
        "whatsapp",
        [*shared_phones, *more_shared_ph, "+5511930000020", "+5511930000021", "+5511930000022",
         "+5511930000023", "+5511930000024", "+5511930000025", "+5511930000031", *bg_phones[:46]],
        [],
        group=True,
    )
    # L1 has 13 shared (10..14, 50..56, 31) + 12 l1_only = 25 people; N ≈ 700 -> lift = 13 * 700 / (65 * 25) = 5.60 >= 5.0!
    _list_mail(
        b,
        "<comunidade.listas.example>",
        shared_mails[0],
        "Comum",
        [*shared_mails[1:], *more_shared_em, "carla.conversa@comunidade.example", *(em for _, em, _ in l1_only)],
    )
    # L2 also completes G1 with SMALLER k = 10 (10..14 + 50..54 + Carla 30): shared on (20, 30) must be max(13, 10) = 13!
    _list_mail(
        b,
        "<subgrupo.listas.example>",
        shared_mails[0],
        "Comum",
        [*shared_mails[1:], *more_shared_em[:5], "carla.prado@comunidade.example"],
    )

    # Low-lift pair that must NOT complete: G_low (55 people) and L_low (80 people) sharing k = 4 (lift = 4 * 700 / 4400 = 0.64 < 5.0).
    b.person(70, "+5511940000070", cards=[{"origin": "whatsapp", "nickname": "Zuleika"}])
    b.person(71, "zuleika.raro@outro.example")
    b.mail("zuleika.raro@outro.example", "Zuleika Raro", ["eu@exemplo.example"])
    # Add 2 more Zuleikas and Rafaels elsewhere so archive-wide rare_first does not fire via _first_names.
    for z in (72, 73):
        b.person(z, f"+55119400000{z}", cards=[{"origin": "agenda", "name": f"Zuleika Extra{z}"}])
    for r in (74, 75):
        b.person(r, f"+55119400000{r}", cards=[{"origin": "agenda", "name": f"Rafael Outro{r}"}])
    b.chat("whatsapp", [*shared_phones[:4], "+5511940000070", *bg_phones[50:100]], [], group=True)
    _list_mail(b, "<lista-grande.listas.example>", shared_mails[0], "Comum",
               [*shared_mails[1:4], "zuleika.raro@outro.example", *bg_list_mails[:75]])

    b.con.commit()
    resolve.generate(b.con)

    # 1. Exact scoring math (BASE = -2.0, complementary = +0.7, context_unique = +3.0 -> logit 1.7 -> ~0.8455;
    #    context_some = +1.0 -> logit -0.3 -> ~0.4256).
    carla = _pair(b.con, 20, 30)
    assert carla is not None
    assert carla["features"]["relation"] == "first_only"
    assert carla["features"]["context"]["shared"] == 13
    assert carla["features"]["context"]["candidates"] == 1
    assert carla["features"]["context"]["unique"] is True
    assert carla["features"]["points"] == {"base": -2.0, "context_unique": 3.0, "complementary": 0.7}
    assert carla["prior"] == pytest.approx(resolve._sigmoid(1.7), abs=1e-4)
    assert 0.84 < carla["prior"] < 0.86 and carla["prior"] >= resolve.JUDGE_MIN
    assert carla["status"] == "pending"                  # never auto without the judge!

    # B inside G1 (31) is excluded!
    assert _pair(b.con, 20, 31) is None

    # 2 candidates ("Bruno 🚀"): context_some = 1.0, prior ~0.43.
    for b_pid in (32, 33):
        bruno = _pair(b.con, 21, b_pid)
        assert bruno is not None
        assert bruno["features"]["context"]["shared"] == 13
        assert bruno["features"]["context"]["candidates"] == 2
        assert bruno["features"]["context"]["unique"] is False
        assert bruno["features"]["points"] == {"base": -2.0, "context_some": 1.0, "complementary": 0.7}
        assert bruno["prior"] == pytest.approx(resolve._sigmoid(-0.3), abs=1e-4)
        assert 0.42 < bruno["prior"] < 0.46 and bruno["prior"] >= resolve.JUDGE_MIN
        assert bruno["status"] == "pending"

    # 3 candidates ("Helena"): context_some = 1.0, prior ~0.43.
    for h_pid in (34, 35, 36):
        helena = _pair(b.con, 22, h_pid)
        assert helena is not None
        assert helena["features"]["context"]["candidates"] == 3
        assert helena["features"]["context"]["unique"] is False

    # > 3 candidates ("Marcos", 4 matches): nothing generated!
    for m_pid in (37, 38, 39, 40):
        assert _pair(b.con, 23, m_pid) is None

    # Accent handling ("Lívia" vs "Livia Tavares"): matched as unique!
    livia = _pair(b.con, 24, 41)
    assert livia is not None and livia["features"]["context"]["unique"] is True

    # Existing relation ("local_part" on 25 <-> 42) is NOT overwritten, only `context` is added!
    rafa = _pair(b.con, 25, 42)
    assert rafa is not None
    assert rafa["features"]["relation"] == "local_part"
    assert rafa["features"]["context"]["unique"] is True
    assert "context_unique" in rafa["features"]["points"] and "local_initial" in rafa["features"]["points"]

    # Low-lift pair (70 <-> 71) does NOT complete!
    assert _pair(b.con, 70, 71) is None
    b.con.close()


def test_context_auto_ok_requires_unique_and_judge_and_no_vetoes():
    prior_u = resolve._sigmoid(1.7)   # ~0.8455
    feat_unique = {
        "relation": "first_only",
        "names": "agree",
        "complementary": True,
        "context": {"shared": 8, "candidates": 1, "unique": True, "chat": "a"},
        "points": {"base": -2.0, "complementary": 0.7, "context_unique": 3.0},
    }
    # Without judge -> NEVER auto, even if prior is artificially above AUTO!
    assert not resolve.auto_ok(feat_unique, prior_u, None)
    assert not resolve.auto_ok(feat_unique, 0.96, None)
    # Judge below 0.8 -> not auto.
    assert not resolve.auto_ok(feat_unique, 0.96, 0.79)
    # Judge >= 0.8, but combined < AUTO (at p_judge=0.80, combined(0.8455, 0.80) = 0.9163 < 0.92) -> not auto.
    assert not resolve.auto_ok(feat_unique, prior_u, 0.80)
    # Judge >= 0.8 and combined >= AUTO (e.g. p_judge=0.85 -> combined = 0.9287 >= 0.92) -> auto!
    assert resolve.auto_ok(feat_unique, prior_u, 0.85)
    assert resolve.auto_ok(feat_unique, 0.90, 0.80)

    # Non-unique (candidates = 2 or 3) -> NEVER auto, even with p_judge = 0.99 and high prior!
    feat_some = {**feat_unique, "context": {"shared": 8, "candidates": 2, "unique": False, "chat": "a"}}
    assert not resolve.auto_ok(feat_some, 0.96, 0.99)

    # Vetoes block auto even when context.unique and p_judge = 0.99:
    assert not resolve.auto_ok({**feat_unique, "names": "clash"}, 0.96, 0.99)
    assert not resolve.auto_ok({**feat_unique, "names": "profile_clash"}, 0.96, 0.99)
    assert not resolve.auto_ok({**feat_unique, "suffix_clash": True}, 0.96, 0.99)
    assert not resolve.auto_ok({**feat_unique, "conflict": "linkedin"}, 0.96, 0.99)
    assert not resolve.auto_ok({**feat_unique, "ambiguous": True}, 0.96, 0.99)
    assert not resolve.auto_ok({**feat_unique, "same_app": {"whatsapp": "parallel"}}, 0.96, 0.99)
    assert not resolve.auto_ok({**feat_unique, "points": {"parallel_chats": -1.0}}, 0.96, 0.99)


def test_context_pair_facts_and_pair_fact_msgs_pt_and_en():
    from contacts import i18n

    unique_ab = {
        "relation": "first_only",
        "complementary": True,
        "context": {"shared": 6, "candidates": 1, "unique": True, "chat": "a"},
    }
    two_ba = {
        "relation": "first_only",
        "context": {"shared": 5, "candidates": 2, "unique": False, "chat": "b"},
    }
    three_ab = {
        "relation": "first_only",
        "context": {"shared": 4, "candidates": 3, "unique": False, "chat": "a"},
    }

    assert resolve.pair_facts(unique_ab) == [
        "A está num grupo de conversa e B numa lista ou conversa de e-mail que têm 6 pessoas em comum; do lado de B, ninguém mais tem esse primeiro nome.",
        "A e B nunca aparecem no mesmo canal.",
    ]
    assert resolve.pair_facts(two_ba) == [
        "B está num grupo de conversa e A numa lista ou conversa de e-mail que têm 5 pessoas em comum; do lado de A, outra pessoa tem esse primeiro nome.",
    ]
    assert resolve.pair_facts(three_ab) == [
        "A está num grupo de conversa e B numa lista ou conversa de e-mail que têm 4 pessoas em comum; do lado de B, outras 2 pessoas têm esse primeiro nome.",
    ]

    assert [i18n.render(m, "pt") for m in resolve.pair_fact_msgs(unique_ab)] == [
        "Um dos lados tem só o primeiro nome, igual ao primeiro nome do outro.",
        "A está num grupo de conversa e B numa lista ou conversa de e-mail que têm 6 pessoas em comum; do lado de B, ninguém mais tem esse primeiro nome.",
        "A e B nunca aparecem no mesmo canal.",
    ]
    assert [i18n.render(m, "en") for m in resolve.pair_fact_msgs(unique_ab)] == [
        "One side has only a first name, matching the other's first name.",
        "A is in a group chat and B is on a mailing list or email thread that share 6 people; on B's side, nobody else has this first name.",
        "A and B never appear on the same channel.",
    ]
    assert [i18n.render(m, "pt") for m in resolve.pair_fact_msgs(two_ba)] == [
        "Um dos lados tem só o primeiro nome, igual ao primeiro nome do outro.",
        "B está num grupo de conversa e A numa lista ou conversa de e-mail que têm 5 pessoas em comum; do lado de A, outra pessoa tem esse primeiro nome.",
    ]
    assert [i18n.render(m, "en") for m in resolve.pair_fact_msgs(two_ba)] == [
        "One side has only a first name, matching the other's first name.",
        "B is in a group chat and A is on a mailing list or email thread that share 5 people; on A's side, another person has this first name.",
    ]
    assert [i18n.render(m, "en") for m in resolve.pair_fact_msgs(three_ab)] == [
        "One side has only a first name, matching the other's first name.",
        "A is in a group chat and B is on a mailing list or email thread that share 4 people; on B's side, 2 other people have this first name.",
    ]

    full_unique = {
        "relation": "same",
        "name_source": ["email", "profile"],
        "sources": [["whatsapp"], ["email"]],
        "complementary": True,
        "context": {"shared": 7, "candidates": 1, "unique": True, "chat": "a"},
    }
    assert resolve.pair_facts(full_unique) == [
        "A está num grupo de conversa e B numa lista ou conversa de e-mail que têm 7 pessoas em comum; do lado de B, ninguém mais tem esse nome.",
        "A e B nunca aparecem no mesmo canal.",
    ]
    assert [i18n.render(m, "pt") for m in resolve.pair_fact_msgs(full_unique)] == [
        "Mesmo nome completo: o nome de A é o do perfil no WhatsApp; o de B, dos e-mails.",
        "A está num grupo de conversa e B numa lista ou conversa de e-mail que têm 7 pessoas em comum; do lado de B, ninguém mais tem esse nome.",
        "A e B nunca aparecem no mesmo canal.",
    ]
    assert [i18n.render(m, "en") for m in resolve.pair_fact_msgs(full_unique)] == [
        "Same full name: A's comes from their WhatsApp profile; B's comes from emails.",
        "A is in a group chat and B is on a mailing list or email thread that share 7 people; on B's side, nobody else has this name.",
        "A and B never appear on the same channel.",
    ]


def test_context_full_name_same_contained_points_auto_ok_homonyms_and_skipped_blocks(monkeypatch):
    monkeypatch.setattr(resolve, "_region_default", lambda: "BR")
    # Lower MAX_BLOCK to 5 so an over-common full name ("Pedro Corvelo", 7 carriers in archive)
    # is skipped by general name blocking and rescued by Matcher._communities when unique in U!
    monkeypatch.setattr(resolve, "MAX_BLOCK", 5)

    b = Base()
    b.person(1, "eu@exemplo.example", mail=True, me=True)

    # Background chat groups (120 people) so N gives lift >= 5.0 for G1 <-> L1.
    bg_phones = []
    for i in range(120):
        pid = 1000 + i
        ph = f"+55119710{i:05d}"
        b.person(pid, ph, cards=[{"origin": "agenda", "name": _filler_name(i)}])
        bg_phones.append(ph)
    for g_i in range(4):
        b.chat("whatsapp", bg_phones[g_i * 30:(g_i + 1) * 30], [], group=True)

    # 6 Pedros outside G1/L1 so ("pedro", "corvelo") exceeds MAX_BLOCK=5 and counts as common/many_carry_name.
    for k in range(6):
        b.person(500 + k, f"+55119650{k:05d}", cards=[{"origin": "agenda", "name": "Pedro Corvelo"}])

    # Community (G1, L1) completing with ZERO already-merged people — only 4 shared full-name keys!
    # 1. "Pedro Corvelo": 1 in G1 (pid 10), 1 in L1 via rewritten "Pedro Corvelo via Rede" + Reply-To (pid 20) -> rescued from skipped_blocks!
    b.person(10, "+5511982000010", cards=[{"origin": "whatsapp", "nickname": "Pedro Corvelo"}])
    b.person(20, "pedro.corvelo@comunidade.example")
    # 2. "Carla Yunes" (pid 11) in G1 <-> "Carla Yunes Prado" (pid 21) in L1 -> contained + context_name!
    b.person(11, "+5511982000011", cards=[{"origin": "whatsapp", "nickname": "Carla Yunes"}])
    b.person(21, "carla.prado@comunidade.example")
    b.mail("carla.prado@comunidade.example", "Carla Yunes Prado", ["eu@exemplo.example"])
    # 3 & 4. Two more full-name keys to bring k to 4 (with Carla Yunes Prado also saved on pid 12? No: give 12 & 13 exact full names):
    b.person(12, "+5511982000012", cards=[{"origin": "agenda", "name": "Marina Siqueira"}])
    b.person(22, "marina.s@comunidade.example")
    b.mail("marina.s@comunidade.example", "Marina Siqueira", ["eu@exemplo.example"])
    b.person(13, "+5511982000013", cards=[{"origin": "whatsapp", "nickname": "Helena Duarte"}])
    b.person(23, "helena.d@comunidade.example")
    b.mail("helena.d@comunidade.example", "Helena Duarte", ["eu@exemplo.example"])
    # 5. Homonym in U: two "João Silva" on L1 (pids 24, 25) vs one "João Silva" in G1 (pid 14) -> NOT unique in U, NO context_name!
    b.person(14, "+5511982000014", cards=[{"origin": "whatsapp", "nickname": "João Silva"}])
    b.person(24, "joao1@comunidade.example")
    b.mail("joao1@comunidade.example", "João Silva", ["eu@exemplo.example"])
    b.person(25, "joao2@comunidade.example")
    b.mail("joao2@comunidade.example", "João Silva", ["eu@exemplo.example"])
    # 6. Generational suffix clash: "Paulo Costa" in G1 (pid 15) vs "Paulo Costa Filho" in L1 (pid 26) -> NO context_name!
    b.person(15, "+5511982000015", cards=[{"origin": "agenda", "name": "Paulo Costa"}])
    b.person(26, "paulo.filho@comunidade.example")
    b.mail("paulo.filho@comunidade.example", "Paulo Costa Filho", ["eu@exemplo.example"])
    # 7. Already in U (A in G1 & L1, pid 16) vs another "Lucas Lima" in L1 (pid 27) -> A not outside U, NO context!
    b.person(16, "+5511982000016", "lucas1@comunidade.example",
             cards=[{"origin": "agenda", "name": "Lucas Lima"}], mail=True)
    b.person(27, "lucas2@comunidade.example")
    b.mail("lucas2@comunidade.example", "Lucas Lima", ["eu@exemplo.example"])

    b.chat(
        "whatsapp",
        ["+5511982000010", "+5511982000011", "+5511982000012", "+5511982000013",
         "+5511982000014", "+5511982000015", "+5511982000016"],
        [],
        group=True,
    )

    # L1: includes a Google-Groups-style rewritten "Pedro Corvelo via Rede" -> Reply-To pedro.corvelo@comunidade.example!
    list_id = "Rede <rede.listas.example>"
    list_addr = b.con.execute("INSERT INTO addresses(email, domain) VALUES ('rede@listas.example', 'listas.example')").lastrowid
    b.n_msg += 1
    mid = b.n_msg
    b.con.execute("INSERT INTO messages(id, gm_thrid, ts, list_id, body, body_new) VALUES (?, 'th-via', ?, ?, 'oi', 'oi')",
                  (mid, T0, list_id))
    b.con.execute("INSERT INTO message_flags VALUES (?, 0, 0, 0, 0, 0, 0, 1, 8)", (mid,))
    b.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', 'Pedro Corvelo via Rede')", (mid, list_addr))
    b.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'reply_to', NULL)",
                  (mid, b.address("pedro.corvelo@comunidade.example")))
    for em in (
        "carla.prado@comunidade.example", "marina.s@comunidade.example", "helena.d@comunidade.example",
        "joao1@comunidade.example", "joao2@comunidade.example", "paulo.filho@comunidade.example",
        "lucas1@comunidade.example", "lucas2@comunidade.example",
    ):
        b.con.execute("INSERT INTO message_addresses VALUES (?, ?, 'cc', NULL)", (mid, b.address(em)))

    b.con.commit()
    counts = resolve.generate(b.con)
    assert counts["skipped_blocks"] >= 1   # ("pedro", "corvelo") exceeded MAX_BLOCK=5

    # 1. Pedro Corvelo (10 <-> 20): rescued despite skipped_blocks, gets relation="same", context.unique=True, context_name=1.5!
    pedro = _pair(b.con, 10, 20)
    assert pedro is not None
    assert pedro["features"]["relation"] == "same"
    assert pedro["features"]["context"]["unique"] is True
    assert pedro["features"]["points"]["context_name"] == 1.5
    assert "context_unique" not in pedro["features"]["points"]
    assert pedro["status"] == "pending"

    # 2. Contained full name (11 <-> 21: "Carla Yunes" <-> "Carla Yunes Prado"): gets context_name=1.5!
    carla = _pair(b.con, 11, 21)
    assert carla is not None
    assert carla["features"]["relation"] == "contained"
    assert carla["features"]["context"]["unique"] is True
    assert carla["features"]["points"]["context_name"] == 1.5

    # 3. Non-unique in U ("João Silva": 24 and 25 both in L1): NO context!
    for j_pid in (24, 25):
        joao = _pair(b.con, 14, j_pid)
        assert joao is None or "context" not in joao["features"]

    # 4. Suffix clash ("Paulo Costa" vs "Paulo Costa Filho"): NO context!
    paulo = _pair(b.con, 15, 26)
    assert paulo is None or "context" not in paulo["features"]

    # 5. A already in U (16 in G1 & L1 vs 27 in L1): NO context!
    lucas = _pair(b.con, 16, 27)
    assert lucas is None or "context" not in lucas["features"]

    # 6. auto_ok for non-rare context_name pairs: requires judge >= 0.8 and combined >= AUTO and no vetoes!
    assert pedro["features"]["rarity"]["class"] != "rare"
    f_p, pr_p = pedro["features"], pedro["prior"]
    assert not resolve.auto_ok(f_p, pr_p, None)
    assert not resolve.auto_ok(f_p, 0.96, None)
    assert not resolve.auto_ok(f_p, 0.96, 0.79)
    assert resolve.auto_ok(f_p, 0.90, 0.85)
    assert not resolve.auto_ok({**f_p, "conflict": "linkedin"}, 0.96, 0.99)
    b.con.close()





# --- X accounts: the @, the site, the bio and the signature link --------------------------------


def _x(b, pid, number, handle, name="", bio="", website=""):
    b.person(pid, f"twitter:{number}", cards=[{"origin": "twitter", "name": name, "nickname": handle}])
    b.con.execute("CREATE TABLE IF NOT EXISTS twitter_profiles (identity_id INTEGER PRIMARY KEY, handle, name, bio,"
                  " location, website, category, seen_on)")
    b.con.execute("INSERT INTO twitter_profiles VALUES (?, ?, ?, ?, '', ?, '', '2026-01-02')",
                  (b.ident[number], handle, name, bio, website))


def test_an_x_handle_equal_to_an_address_links_the_two(base):
    b = base
    _x(b, 50, "900050", "Tereza_Quilombar7", "Tereza Quilombar")            # her address, her full name
    b.person(51, "tereza.quilombar7@mail.example", mail=True)
    b.mail("tereza.quilombar7@mail.example", "Tereza Quilombar", ["eu@x.com"])
    _x(b, 52, "900052", "brunzeck77tavio", "Tavinho")                        # the LinkedIn address, another name
    b.person(53, "linkedin:brunzeck77-tavio-1a2b3c4d", cards=[{"origin": "linkedin", "name": "Otavio Brunzeck"}])
    _x(b, 54, "900054", "lojaverde", "Loja Verde")                          # the company, not who writes from it
    b.person(55, "lojaverde@lojaverde.example", mail=True)
    b.mail("lojaverde@lojaverde.example", "Marta Pivetti", ["eu@x.com"])
    _x(b, 56, "900056", "duplicado", "Ivo Trentini")                        # two people hold that address name
    b.person(57, "duplicado@um.example", mail=True)
    b.person(58, "duplicado@dois.example", mail=True)
    resolve.generate(b.con)

    tereza = _pair(b.con, 50, 51)
    assert tereza["features"]["handle"]["by"] == ["email"] and tereza["status"] == "auto"
    otavio = _pair(b.con, 52, 53)
    assert otavio["features"]["handle"]["by"] == ["linkedin"] and otavio["status"] == "pending"
    assert _pair(b.con, 54, 55) is None or "handle" not in _pair(b.con, 54, 55)["features"]
    assert _pair(b.con, 56, 57) is None and _pair(b.con, 56, 58) is None

    side = otavio["features"]["handle"]["side"]
    assert any("LinkedIn" in m["k"] for m in resolve.pair_fact_msgs(otavio["features"]))
    who = "A" if side == "a" else "B"
    assert f"O @ de {who} no Twitter é igual ao endereço do perfil" in " ".join(resolve.pair_facts(otavio["features"]))


def test_auto_with_an_x_handle_needs_the_full_name_or_the_judge():
    f = {"names": "agree", "relation": "first_only", "handle": {"by": ["email"], "side": "a"}, "points": {}}
    assert not resolve.auto_ok(f, 0.95, None) and not resolve.auto_ok(f, 0.95, 0.7)
    assert resolve.auto_ok(f, 0.95, 0.9)
    assert not resolve.auto_ok({**f, "conflict": "twitter"}, 0.99, 0.99)
    assert not resolve.auto_ok({**f, "names": "unknown"}, 0.99, 0.99)
    full = {**f, "relation": "same", "rarity": {"class": "usual"}}
    assert resolve.auto_ok(full, 0.95, None)
    assert not resolve.auto_ok({**full, "rarity": {"class": "common"}}, 0.95, None)


def test_what_an_x_profile_shows_and_a_signature_link_are_written_evidence(base):
    b = base
    _x(b, 60, "900060", "vaniap", "Vânia Perlingeiro", bio="fale comigo: vania@perling.example")
    b.person(61, "vania@perling.example", mail=True)
    b.mail("vania@perling.example", "Vânia Perlingeiro", ["eu@x.com"])
    _x(b, 62, "900062", "caeta", "Caetano Vilhena", website="linkedin.com/in/caetanovilhena")
    b.person(63, "linkedin:caetanovilhena", cards=[{"origin": "linkedin", "name": "Caetano Vilhena"}])
    _x(b, 64, "900064", "zu_ka", "Zuleica Marcondelli")
    b.person(65, "zm@oficina.example", mail=True)
    for day in (0, 9):
        b.mail("zm@oficina.example", "Zuleica Marcondelli", ["eu@x.com"], "Segue.\nZuleica\nhttps://twitter.com/zu_ka",
               ts=T0 + day * DAY)
    b.person(66, "leitor@jornal.example", mail=True)                         # a link to a post is not a signature
    b.mail("leitor@jornal.example", "Leandro Fontoura", ["eu@x.com"], "olha isso https://x.com/zu_ka/status/123")
    _x(b, 67, "900067", "helg", "Helga Sartorelli", website="sartorelli.example")
    b.person(68, "contato.helga@sartorelli.example", mail=True)
    b.mail("contato.helga@sartorelli.example", "Helga Sartorelli", ["eu@x.com"])
    resolve.generate(b.con)

    for a, z, channel in ((60, 61, "profile"), (62, 63, "profile"), (64, 65, "link")):
        pair = _pair(b.con, a, z)
        assert channel in pair["features"]["written"]["channels"] and pair["status"] == "auto", (a, z)
    assert _pair(b.con, 64, 66) is None
    assert "site" in _pair(b.con, 67, 68)["features"]["handle"]["by"]

    zu = _pair(b.con, 64, 65)
    text = resolve.pair_state(b.con, *zu["idents"], zu["features"])
    assert "assina os próprios e-mails com o link do perfil" in text and "@zu_ka" in text
    assert "[contato de" in text                                              # the link itself is masked where it was written
    assert "um e-mail ou telefone que pertence" not in text


def test_the_judge_reads_what_surrounds_each_side_the_same_before_and_after_a_merge(monkeypatch):
    from contacts.resolve_calib import Names

    monkeypatch.setattr(resolve, "_region_default", lambda: "BR")
    b = Base()
    b.person(3, "eu@x.com", mail=True, me=True)
    b.person(70, "ivo@casa.example", mail=True)
    b.person(71, "ivo.balsemin@obra.example", mail=True)
    b.person(72, "socia@obra.example", mail=True)
    b.person(73, "+5511900000073", cards=[{"origin": "whatsapp", "name": "Ivo Rocco Balsemin"}])
    b.con.execute("UPDATE people SET name = 'Sócia Fictícia' WHERE id = 72")
    b.con.execute("UPDATE people SET name = 'Ivo Balsemin' WHERE id IN (70, 71)")
    for n, subject in enumerate(("Telhado", "Orçamento da laje", "Visita")):
        b.mail("ivo.balsemin@obra.example", "Ivo Balsemin", ["eu@x.com", "socia@obra.example", "ivo@casa.example"],
               "Segue em anexo.\nabraço\nIvo Balsemin\nmestre de obras", ts=T0 + n * DAY)
        b.con.execute("UPDATE messages SET subject = ? WHERE id = ?", (subject, b.n_msg))
    b.mail("ivo@casa.example", "Ivo Balsemin", ["eu@x.com"])
    b.con.commit()
    a, z = sorted((b.ident["ivo@casa.example"], b.ident["ivo.balsemin@obra.example"]))
    before = resolve.pair_state(b.con, a, z, {}, Names(b.con))
    assert "- fim dos e-mails dela: Segue em anexo. / abraço / Ivo Balsemin / mestre de obras" in before
    assert "- alguns assuntos: Telhado; Orçamento da laje; Visita" in before
    assert before.count("Sócia Fictícia") == 2 and "que: Ivo Balsemin" not in before   # never each other, by name
    assert "para o nome de A, mais uma ou duas pessoas" in before                      # Ivo Rocco Balsemin
    b.con.execute("UPDATE person_identities SET person_id = 70 WHERE person_id = 71")  # the owner joins them
    assert resolve.pair_state(b.con, a, z, {}, Names(b.con)) == before
    b.con.close()


def _pair_base(path, n_others: int = 1):
    """One person with a phone and `n_others` people with an e-mail, each pair pending."""
    con = sqlite3.connect(path)
    con.executescript(db.CURATED_SCHEMA + db.PEOPLE_SCHEMA + db.CARD_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA + db.RAW_SCHEMA
                      + "CREATE TABLE message_flags (message_id INTEGER PRIMARY KEY, from_me, is_sent, is_draft,"
                        " is_spam, is_trash, is_chat, is_bulk, n_rcpt);")
    resolve.ensure_schema(con)
    for n in range(n_others + 1):
        iid = db.identity_id(con, "email" if n else "phone", f"lia{n}@ex.example" if n else "+551133330001")
        con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, 0)", (n + 1, f"u{n + 1}", f"Lia Prates {n}"))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (n + 1, iid))
        if n:
            con.execute("INSERT INTO match_candidates(ident_a, ident_b, features, prior, status)"
                        " VALUES (1, ?, '{}', 0.7, 'pending')", (iid,))
    con.commit()
    return con


def test_an_answer_given_while_the_model_reads_the_pair_is_not_undone_by_it(tmp_path, monkeypatch):
    from contacts import evaluate

    path = tmp_path / "late.db"
    con = _pair_base(path)

    def slow_model(model, state, question, ctx):
        web = sqlite3.connect(path)          # the owner answers on the screen meanwhile
        resolve.decide(web, 1, False, (1, 2))
        web.close()
        return 0.97

    monkeypatch.setattr(evaluate, "noul", slow_model)
    assert resolve.judge(model="stub", limit=5, con=con)["judged"] == 1
    status, p = con.execute("SELECT status, p_judge FROM match_candidates").fetchone()
    assert status == "rejected" and p == 0.97     # the model's reading is kept, his word stays
    con.close()


def test_an_answer_given_while_candidates_are_searched_is_not_undone(tmp_path, monkeypatch):
    path = tmp_path / "search.db"
    con = _pair_base(path)
    con.execute("DELETE FROM match_candidates")
    con.execute("UPDATE people SET name = 'Lia Prates'")
    con.executemany("INSERT INTO cards(id, origin, source, name) VALUES (?, 'agenda', 'x', 'Lia Prates')", [(1,), (2,)])
    con.executemany("INSERT INTO card_identities(card_id, identity_id) VALUES (?, ?)", [(1, 1), (2, 2)])
    con.executemany("INSERT INTO person_cards VALUES (?, ?)", [(1, 1), (2, 2)])
    con.commit()
    resolve.generate(con)
    assert con.execute("SELECT COUNT(*) FROM match_candidates").fetchone() == (1,)
    weigh = resolve.Matcher.features

    def slow_weigh(self, *args):
        web = sqlite3.connect(path)          # the owner answers on the screen meanwhile
        cid = web.execute("SELECT id FROM match_candidates").fetchone()[0]
        resolve.decide(web, cid, False, (1, 2))
        web.close()
        return weigh(self, *args)

    monkeypatch.setattr(resolve.Matcher, "features", slow_weigh)
    con.execute("UPDATE match_candidates SET status = 'pending'")
    con.commit()
    resolve.generate(con)
    assert con.execute("SELECT status FROM match_candidates").fetchone() == ("rejected",)
    con.close()


def test_an_answer_given_while_the_calibration_marks_pairs_is_not_undone(tmp_path, monkeypatch):
    path = tmp_path / "calib.db"
    con = _pair_base(path)
    con.execute("UPDATE match_candidates SET status = 'pending'")
    con.commit()
    cid = con.execute("SELECT id FROM match_candidates").fetchone()[0]
    monkeypatch.setattr(resolve_calib, "train_and_score", lambda *_a, **_k: {})
    monkeypatch.setattr(resolve_calib, "scores", lambda _con: {cid: (0.99, "high", "x")})
    monkeypatch.setattr(resolve_calib, "state", lambda _con: {"high_cutoff": 0.9})
    monkeypatch.setattr(settings, "get", lambda key, _get=settings.get: key == "review_calib_auto_merge" or _get(key))

    def slow_check(*_args):
        web = sqlite3.connect(path)          # the owner says no on the screen meanwhile
        resolve.decide(web, cid, False, (1, 2))
        web.close()
        return True

    monkeypatch.setattr(resolve, "_calib_auto_safe", slow_check)
    assert resolve.apply_calibration(con)["auto_promoted"] == 0
    assert con.execute("SELECT status FROM match_candidates").fetchone() == ("rejected",)
    con.close()


def test_an_answer_about_many_pairs_is_kept_whole_or_not_at_all(tmp_path, monkeypatch):
    path = tmp_path / "whole.db"
    con = _pair_base(path, n_others=3)
    real, calls = resolve.decide, []

    def breaks_at_the_third(*args, **kwargs):
        calls.append(1)
        if len(calls) == 3:
            raise sqlite3.OperationalError("disk I/O error")
        return real(*args, **kwargs)

    monkeypatch.setattr(resolve, "decide", breaks_at_the_third)
    for answer in (lambda: resolve.decide_star(con, [(1, 2), (1, 3), (1, 4)], 2),
                   lambda: resolve.decide_homonyms(con, [[1, 2], [3, 4]])):
        calls.clear()
        with pytest.raises(sqlite3.OperationalError):
            answer()
        other = sqlite3.connect(path)
        assert other.execute("SELECT COUNT(*) FROM link_decisions").fetchone() == (0,)
        other.close()
        con.rollback()
    con.close()


def test_the_queue_reads_only_the_names_of_the_people_in_it(tmp_path, monkeypatch):
    con = _pair_base(tmp_path / "names.db", n_others=3)
    con.executemany("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, 'Outra Pessoa', 0)",
                    [(n, f"u{n}") for n in range(10, 200)])
    read, real = [], resolve.tokens
    monkeypatch.setattr(resolve, "tokens", lambda raw: read.append(raw) or real(raw))
    resolve.star_questions(con)
    resolve.homonym_groups(con)
    assert read and "Outra Pessoa" not in read
    con.close()
