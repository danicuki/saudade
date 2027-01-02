"""Tagging runs on a synthetic archive: invented people only. The model, the evidence and the
owner's notes are replaced by stand-ins; nothing here reads real data or calls Ollama."""

import sqlite3
import time
from datetime import date

import pytest

from contacts import classify, db, evidence, owner, tags
from contacts.evaluate import EVIDENCE_QUESTIONS

TAG_OF = {text: tag for tag, text in EVIDENCE_QUESTIONS.items()}


class Model:
    """Answers the tag questions from `answers`, and "still true?" from how long the silence is."""

    def __init__(self):
        self.answers: dict[int, dict[str, float]] = {}   # person id -> tag -> p
        self.asked: list[tuple] = []
        self.fail = False

    def noul(self, model, state, question, ctx, batch=None):
        person = int(state.split("PESSOA ")[1].split()[0])
        self.asked.append(("p", person, TAG_OF[question]))
        return self.answers.get(person, {}).get(TAG_OF[question], 0.05)

    def still_true(self, model, state, tag, last_day, today):
        if self.fail:
            raise TimeoutError("ollama")
        self.asked.append(("still", int(state.split("PESSOA ")[1].split()[0]), tag))
        if tag == "familia":
            return 1.0
        return 0.9 if (date.fromisoformat(today) - date.fromisoformat(last_day)).days < 365 else 0.1


@pytest.fixture
def world(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.db"
    con = sqlite3.connect(path)
    con.executescript(db.CURATED_SCHEMA + db.PEOPLE_SCHEMA + tags.SCHEMA + """
        CREATE TABLE closeness (person_id INTEGER PRIMARY KEY, today REAL, peak REAL, peak_from TEXT, peak_to TEXT,
                                first_day TEXT, last_day TEXT, days INTEGER);
        INSERT INTO people(id, uid, name) VALUES (1, 'p1', 'Pessoa Um'), (2, 'p2', 'Pessoa Dois');
        -- Person 1 is identities 5 and 10 (10 was her anchor before a merge brought 5 in); person 2 is 20.
        INSERT INTO person_identities VALUES (1, 5), (1, 10), (2, 20);
        INSERT INTO closeness VALUES (1, 30, 50, '2020-01', '2022-01', '2015-01-01', '2026-10-01', 400),
                                     (2, 20, 40, '2020-01', '2022-01', '2015-01-01', '2026-10-01', 300);
    """)
    con.commit()
    con.close()
    model = Model()
    monkeypatch.setattr(db, "DB", path)
    monkeypatch.setattr(evidence, "gather", lambda con, pid: (f"PESSOA {pid} trechos", {}))
    monkeypatch.setattr(owner, "facts", lambda: "")
    monkeypatch.setattr(classify, "_owner_surnames", lambda con: set())
    monkeypatch.setattr(tags, "noul", model.noul)
    monkeypatch.setattr(tags, "still_true", model.still_true)
    return path, model


def _rows(path, anchor):
    con = sqlite3.connect(path)
    rows = dict((tag, (p, pc)) for tag, p, pc in con.execute(
        "SELECT tag, p, p_current FROM person_tags WHERE anchor = ? AND p >= 0.5", (anchor,)))
    con.close()
    return rows


def _roles(path, person_id):
    con = sqlite3.connect(path)
    out = [(r["tag"], r["when"]) for r in tags.effective_roles(con, person_id)]
    con.close()
    return out


def test_still_true_is_asked_again_when_the_silence_grows_and_only_that(world):
    path, model = world
    model.answers = {1: {"socio": 0.9}, 2: {"familia": 0.95}}
    tags.tag_people(today="2026-11-22")
    assert sorted(a for a in model.asked if a[0] == "still") == [("still", 1, "socio"), ("still", 2, "familia")]
    assert _roles(path, 1) == [("socio", "hoje")]

    model.asked.clear()
    tags.tag_people(today="2026-12-15")                     # same evidence, same stretch of silence
    assert model.asked == []

    tags.tag_people(today="2028-01-10")                     # nothing new written for over a year
    assert all(kind == "still" for kind, _, _ in model.asked)              # the six tag questions are not redone
    assert sorted(model.asked) == [("still", 1, "socio"), ("still", 2, "familia")]
    assert _roles(path, 1) == [("socio", "passado")]
    assert _rows(path, 5)["socio"] == (0.9, 0.1)

    model.asked.clear()
    tags.tag_people(today="2028-02-10")
    assert model.asked == []


def test_still_key_moves_with_the_quarter_and_the_silence():
    assert tags.still_key("2026-10-01", "2026-11-22") == "2026T4~<3m"
    assert tags.still_key("2026-10-01", "2026-12-20") == "2026T4~<3m"
    assert tags.still_key("2026-10-01", "2027-01-05") == "2026T4~<6m"
    assert tags.still_key("2026-10-01", "2027-04-15") == "2026T4~<12m"
    assert tags.still_key("2027-01-02", "2027-01-05") == "2027T1~<3m"     # contact resumed in a new quarter
    assert tags.still_key("2016-10-01", "2026-11-22") == tags.still_key("2016-10-01", "2030-01-01") == "2016T4~velho"
    assert tags.still_key(None, "2026-11-22") == "nunca"


def test_a_failed_still_question_keeps_the_tags(world):
    path, model = world
    model.answers = {1: {"socio": 0.9}}
    tags.tag_people(today="2026-11-22")
    model.fail = True
    tags.tag_people(today="2028-01-10")
    assert _rows(path, 5) == {"socio": (0.9, 0.9)}
    model.fail = False
    tags.tag_people(today="2028-01-10")
    assert _rows(path, 5) == {"socio": (0.9, 0.1)}


def test_earlier_runs_of_the_same_person_are_removed(world):
    path, model = world
    con = sqlite3.connect(path)
    # A run from before the merge, under her old anchor, said romance. Person 2's own run sits on
    # 20, a number person 1's card also carries.
    con.execute("INSERT INTO person_identities VALUES (1, 20)")
    con.executemany("INSERT INTO person_tags VALUES (?, ?, ?, ?, 'm', 'old', ?)",
                    [(10, "romance", 0.9, 0.8, int(time.time()) + 100), (20, "familia", 0.95, 1.0, 1)])
    con.commit()
    con.close()
    model.answers = {1: {"academico": 0.8}}
    tags.tag_people(today="2026-11-22", limit=1)            # person 1 only
    assert _rows(path, 10) == {}                            # the rejected romance does not linger
    assert _roles(path, 1) == [("academico", "hoje")]
    assert _rows(path, 20) == {"familia": (0.95, 1.0)}      # another person's anchor is not hers to clear

    # Also when her evidence did not change and nothing is asked.
    con = sqlite3.connect(path)
    con.execute("INSERT INTO person_tags VALUES (10, 'romance', 0.9, 0.8, 'm', 'old', 1)")
    con.commit()
    con.close()
    model.asked.clear()
    tags.tag_people(today="2026-11-22", limit=1)
    assert model.asked == [] and _rows(path, 10) == {}


def test_printed_tags_are_the_roles_every_screen_shows(world, capsys):
    path, model = world
    model.answers = {1: {"socio": 0.9, "romance": 0.7}, 2: {"academico": 0.8}}
    tags.tag_people(today="2026-11-22")
    con = sqlite3.connect(path)
    classify.ensure_schema(con)
    con.execute("INSERT INTO profile_overrides(anchor, relation, roles, note) VALUES (5, 'amigo', NULL, 'da escola')")
    con.commit()
    con.close()
    capsys.readouterr()
    tags.print_tags()
    out = capsys.readouterr().out.split("\n")
    assert out[1] == "    amigo (você) hoje" and out[2] == "    sua nota: da escola"   # the guesses are gone
    assert out[4] == "    acadêmico 80% hoje"


def test_a_role_added_later_is_asked_alone_of_people_already_tagged(world):
    """A new question ("colega" and "negocios", 2026-11) is asked of everyone already tagged, on
    the same evidence and alone: the other answers stand, and "still true today?" is asked only
    for a new role found."""
    path, model = world
    model.answers = {1: {"socio": 0.9}, 2: {"colega": 0.8}}
    tags.tag_people(today="2026-11-22")
    assert _roles(path, 2) == [("colega", "hoje")]
    con = sqlite3.connect(path)
    con.execute("DELETE FROM person_tags WHERE tag IN ('colega', 'negocios')")   # a run from before the two roles
    con.commit()
    con.close()
    model.asked.clear()
    tags.tag_people(today="2026-12-15")                     # same evidence, same stretch of silence
    assert sorted(model.asked) == [("p", 1, "colega"), ("p", 1, "negocios"), ("p", 2, "colega"),
                                   ("p", 2, "negocios"), ("still", 2, "colega")]
    assert _roles(path, 1) == [("socio", "hoje")] and _roles(path, 2) == [("colega", "hoje")]
    assert set(_rows(path, 20)) == {"colega"} and _rows(path, 20)["colega"] == (0.8, 0.9)
    model.asked.clear()
    tags.tag_people(today="2026-12-15")
    assert model.asked == []                                # complete now: nothing asked twice


def test_runs_from_before_the_still_key_are_not_redone_needlessly(world):
    path, model = world
    model.answers = {1: {"socio": 0.9}}
    tags.tag_people(today=date.today().isoformat(), limit=1)
    con = sqlite3.connect(path)
    # As the earlier version stored it: the evidence hash alone, asked today.
    con.execute("UPDATE person_tags SET input_hash = substr(input_hash, 1, 16)")
    con.commit()
    con.close()
    model.asked.clear()
    tags.tag_people(today=date.today().isoformat(), limit=1)
    assert model.asked == []
    con = sqlite3.connect(path)
    con.execute("UPDATE person_tags SET input_hash = substr(input_hash, 1, 16), created_at = ?",
                (int(time.mktime(date(2026, 11, 22).timetuple())),))
    con.commit()
    con.close()
    tags.tag_people(today="2028-01-10", limit=1)            # asked long ago: only "still true?" again
    assert model.asked == [("still", 1, "socio")]


def test_everyone_in_the_passado_circle_is_tagged_beyond_the_top(world):
    """Campaigns offer the "passado" circle to reconnect with: a past romance among them must be
    known, so they are tagged even when they are far from the top N."""
    path, model = world
    con = sqlite3.connect(path)
    con.executescript("""
        INSERT INTO people(id, uid, name) VALUES (3, 'p3', 'Pessoa Tres'), (4, 'p4', 'Pessoa Quatro');
        INSERT INTO person_identities VALUES (3, 30), (4, 40);
        -- 3 was close and faded (peak 14: never in the top by 0.6 x peak); 4 never was close.
        INSERT INTO closeness VALUES (3, 1, 14, '2008-01', '2009-01', '2005-01-01', '2012-01-01', 90),
                                     (4, 2, 5, '2020-01', '2020-02', '2020-01-01', '2020-03-01', 3);
    """)
    con.commit()
    con.close()
    tags.tag_people(today="2026-11-22", limit=1)
    assert {person for kind, person, _ in model.asked if kind == "p"} == {1, 3}


def test_new_runs_sit_on_the_persons_own_identity_not_a_shared_one(world):
    """A family landline (the smallest id of both people) is not either one's anchor."""
    path, model = world
    con = sqlite3.connect(path)
    con.executemany("INSERT INTO person_identities VALUES (?, ?)", [(1, 2), (2, 2)])
    con.commit()
    con.close()
    model.answers = {1: {"romance": 0.9}, 2: {"familia": 0.95}}
    tags.tag_people(today="2026-11-22")
    assert _rows(path, 2) == {} and "romance" in _rows(path, 5) and "familia" in _rows(path, 20)
    assert _roles(path, 2) == [("familia", "sempre")] and _roles(path, 1) == [("romance", "hoje")]


def _said(path, person_id):
    con = sqlite3.connect(path)
    told = tags.owner_said(con, person_id)
    con.close()
    return told


def test_a_verdict_on_a_shared_identity_yields_to_ones_own(world):
    """The owner's word sits on an anchor. A row on an identity two people share (a family
    landline) may be about either: it shows for both only until one has a row of their own,
    and then, field by field, their own row speaks for them alone."""
    import json

    path, _ = world
    con = sqlite3.connect(path)
    classify.ensure_schema(con)
    con.executemany("INSERT INTO person_identities VALUES (?, ?)", [(1, 2), (2, 2)])   # 2: the shared landline
    con.execute("INSERT INTO profile_overrides(anchor, relation, roles, note) VALUES (2, 'conjuge_ou_namoro', ?,"
                " 'terminamos em 2010')", (json.dumps({"conjuge_ou_namoro": "passado"}),))
    con.commit()
    con.close()
    assert _said(path, 1)["roles"] == _said(path, 2)["roles"] == {"romance": "passado"}   # unsure: both, for now

    con = sqlite3.connect(path)
    assert tags.own_anchor(con, 2) == 20 and tags.own_anchor(con, 1) == 5
    con.execute("INSERT INTO profile_overrides(anchor, relation, roles) VALUES (20, 'familia', ?)",
                (json.dumps({"familia": "atual"}),))   # the mother's own word, on her own number
    con.commit()
    con.close()
    mother, ex = _said(path, 2), _said(path, 1)
    assert mother["roles"] == {"familia": "atual"} and ex["roles"] == {"romance": "passado"}
    assert ex["note"] == "terminamos em 2010"
    con = sqlite3.connect(path)
    con.execute("UPDATE profile_overrides SET note = 'minha mãe' WHERE anchor = 20")
    con.commit()
    con.close()
    assert _said(path, 2)["note"] == "minha mãe"
    assert _roles(path, 2) == [("familia", "sempre")]


def test_given_uids_are_tagged_whatever_their_rank_and_the_cache_still_holds(world):
    """The web redoes someone the owner just joined or split: exactly those people, by their
    live uid (an absorbed uid leads to the person it went into), and nobody else."""
    path, model = world
    con = sqlite3.connect(path)
    con.executescript("""
        INSERT INTO people(id, uid, name) VALUES (3, 'p3', 'Pessoa Tres');
        INSERT INTO person_identities VALUES (3, 30);   -- no closeness row: far from any top
        CREATE TABLE uid_alias (old_uid TEXT PRIMARY KEY, uid TEXT NOT NULL);
        INSERT INTO uid_alias VALUES ('p9', 'p2');      -- p9 was merged into p2
    """)
    con.commit()
    con.close()
    tags.tag_people(today="2026-11-22", uids=["p3", "p9", "nobody"])
    assert {person for kind, person, _ in model.asked if kind == "p"} == {2, 3}
    model.asked.clear()
    tags.tag_people(today="2026-11-22", uids=["p3"])
    assert model.asked == []                             # same evidence, same quarter: nothing redone


def test_incertos_adds_the_people_the_estimates_leave_in_doubt(world):
    from contacts import roles_estimate

    path, model = world
    con = sqlite3.connect(path)
    roles_estimate.ensure_schema(con)
    con.execute("INSERT INTO role_estimates VALUES ('p2', 'romance', 0.5, 'passado', 'classificador', '', '1', 0)")
    con.commit()
    con.close()
    tags.tag_people(today="2026-11-22", limit=1)
    assert {person for kind, person, _ in model.asked if kind == "p"} == {1}
    tags.tag_people(today="2026-11-22", limit=1, incertos=5)
    assert {person for kind, person, _ in model.asked if kind == "p"} == {1, 2}


def test_tag_people_and_print_tags_skip_organisations(world, capsys):
    path, model = world
    con = sqlite3.connect(path)
    con.execute("UPDATE people SET kind = 'organizacao' WHERE id = 2")
    con.commit()
    con.close()
    model.answers = {1: {"socio": 0.9}, 2: {"negocios": 0.9}}
    tags.tag_people(today="2026-11-22")
    assert {person for kind, person, _ in model.asked if kind == "p"} == {1}

    # Even if an organisation already had tags from earlier, print_tags leaves it out.
    con = sqlite3.connect(path)
    con.execute("INSERT INTO person_tags VALUES (20, 'negocios', 0.9, 0.9, 'm', 'h', 1)")
    con.commit()
    con.close()
    capsys.readouterr()
    tags.print_tags()
    out = capsys.readouterr().out
    assert "Pessoa Um" in out and "Pessoa Dois" not in out


def test_bulk_role_loading_matches_per_person_rules_on_shared_identities(world):
    import json
    from contacts import roles_estimate
    from contacts.web import data

    path, _ = world
    con = sqlite3.connect(path)
    classify.ensure_schema(con)
    roles_estimate.ensure_schema(con)
    con.executescript("""
        INSERT INTO people(id, uid, name) VALUES (3, 'p3', 'Pessoa Tres'), (4, 'p4', 'Pessoa Quatro'),
                                                 (5, 'p5', 'Pessoa Cinco');
        -- Shared landline id=2 held by 1 (own=5) and 2 (own=20); person 3 holds only shared id=2 and id=3;
        -- person 4 has note-only override + estimate; person 5 has "desconhecido" dropping model + estimate.
        INSERT INTO person_identities VALUES (1, 2), (2, 2), (3, 2), (3, 3), (4, 40), (5, 50);
    """)
    con.execute("INSERT INTO profile_overrides(anchor, relation, roles, note) VALUES (2, 'conjuge_ou_namoro', ?, 'compartilhada')",
                (json.dumps({"conjuge_ou_namoro": "passado"}),))
    con.execute("INSERT INTO profile_overrides(anchor, relation, roles) VALUES (20, 'familia', ?)",
                (json.dumps({"familia": "atual"}),))
    con.execute("INSERT INTO profile_overrides(anchor, note) VALUES (40, 'apenas nota')")
    con.execute("INSERT INTO profile_overrides(anchor, roles) VALUES (50, ?)",
                (json.dumps({"desconhecido": "atual"}),))
    con.executemany("INSERT INTO person_tags VALUES (?, ?, ?, ?, 'm', 'h', ?)", [
        (5, "socio", 0.85, 0.9, 10),
        (10, "romance", 0.9, 0.9, 5),      # older run on person 1
        (50, "colega", 0.95, 0.9, 10),     # dropped by owner's "desconhecido"
    ])
    con.executemany("INSERT INTO role_estimates VALUES (?, ?, ?, ?, 'regra', '', '1', 0)", [
        ("p4", "amigo", 0.85, "hoje"),
        ("p5", "amigo", 0.9, "hoje"),
    ])
    con.commit()

    all_ids = [1, 2, 3, 4, 5]
    bulk_said = tags.owner_said_all(con)
    bulk_model = tags.model_tags_all(con)
    bulk_eff = tags.effective_roles_all(con)
    for pid in all_ids:
        assert bulk_said.get(pid) == tags.owner_said(con, pid), pid
        assert bulk_model.get(pid, []) == tags.model_tags(con, pid), pid
        assert bulk_eff.get(pid, []) == tags.effective_roles(con, pid), pid
    assert data.roles_by_person(con) == bulk_eff
    assert data.roles_by_person(con, [2, 4, 5]) == {2: bulk_eff[2], 4: bulk_eff[4]}
    assert data.said_none(con) == {5}
    assert tags.assessed_people(con) == {1, 2, 3, 5}   # 4 has only a note, no role or model run
    con.close()


def test_web_kept_out_and_phone_search_follow_settings(tmp_path, monkeypatch):
    from contacts import paths, settings
    from contacts.web import data

    monkeypatch.setattr(paths, "CONFIG", tmp_path / "config.json")
    settings.reset_cache()
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.SOCIAL_SCHEMA + db.PEOPLE_SCHEMA + """
        CREATE TABLE do_not_contact (identity_id INTEGER PRIMARY KEY, reason TEXT);
        INSERT INTO people(id, uid, name) VALUES (1, 'p1', 'Pessoa Um'), (2, 'p2', 'Pessoa Dois');
        INSERT INTO identities VALUES (1, 'twitter', '100'), (2, 'phone', '+14155550199');
        INSERT INTO person_identities VALUES (1, 1), (2, 2);
        INSERT INTO social_events(source, kind, ts, identity_id, direction, automated)
        VALUES ('twitter', 'block', 1, 1, 'out', 0);
    """)
    assert data.kept_out(con, [1, 2]) == {1}
    settings.save({"blocked_as_do_not_contact": False})
    assert data.kept_out(con, [1, 2]) == set()
    con.execute("INSERT INTO do_not_contact VALUES (1, 'pediu')")
    assert data.kept_out(con, [1, 2]) == {1}

    settings.save({"default_region": "US"})
    _, rows = data.people_list(con, q="(415) 555-0199")
    assert [r["uid"] for r in rows] == ["p2"]
    con.close()
    settings.reset_cache()


def test_role_labels_translate_dynamically(world):
    from contacts import i18n

    path, model = world
    model.answers = {1: {"socio": 0.9}, 2: {"negocios": 0.85}}
    tags.tag_people(today="2026-11-22")
    con = sqlite3.connect(path)
    classify.ensure_schema(con)
    con.execute("INSERT INTO profile_overrides(anchor, relation, roles) VALUES (5, 'familia', NULL)")
    con.commit()
    try:
        assert tags.role_label("familia") == "família"
        assert tags.estimate_role("socio", 0.8, "hoje", None)["label"] == "sócio"
        with i18n.using("en"):
            assert tags.role_label("familia") == "family"
            assert tags.role_label("negocios") == "business contact"
            assert tags.role_label("nao_pessoa") == "not a person"
            assert tags.estimate_role("socio", 0.8, "hoje", None)["label"] == "business partner"
            assert tags.effective_roles(con, 1)[0]["label"] == "family"
            assert tags.effective_roles(con, 2)[0]["label"] == "business contact"
            bulk = tags.effective_roles_all(con, [1, 2])
            assert bulk[1][0]["label"] == "family" and bulk[2][0]["label"] == "business contact"
        # Module-level dict remains Portuguese msgids (never frozen at import)
        assert tags.ROLE_LABEL["familia"] == "família"
        assert tags.effective_roles(con, 1)[0]["label"] == "família"
    finally:
        con.close()


def test_the_terminal_review_writes_on_an_identity_only_that_person_holds(tmp_path, monkeypatch):
    from contacts import closeness, review

    monkeypatch.setattr(db, "DB", tmp_path / "review.db")
    con = db.connect()
    con.executescript(db.PEOPLE_SCHEMA + closeness.SCHEMA + """
        INSERT INTO people(id, uid, name, is_me) VALUES (1, 'plia', 'Lia Prado', 0), (2, 'pteo', 'Téo Prado', 0);
        INSERT INTO identities(id, kind, value) VALUES (1, 'phone', '+5511900000001'), (2, 'email', 'lia@exemplo.example'),
            (3, 'email', 'teo@exemplo.example');
        INSERT INTO person_identities VALUES (1, 1), (1, 2), (2, 1), (2, 3);   -- one landline, two people
        INSERT INTO closeness VALUES (1, 90, 90, '2020-01', '2021-01', '2020-01-01', '2026-01-01', 9),
                                     (2, 50, 50, '2020-01', '2021-01', '2020-01-01', '2026-01-01', 9);
    """)
    con.commit()
    answers = iter(["f", "q"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    monkeypatch.setattr(closeness, "build", lambda _con: None)
    review.review()
    assert tags.owner_said(con, 1)["roles"] and tags.owner_said(con, 2) is None
    con.close()
