"""Estimated roles (roles_estimate) on a synthetic archive: invented people only. No model, no
network, no real data (the owner's LinkedIn jobs and surnames are invented)."""

import json
import sqlite3
import time

import numpy as np
import pytest

from contacts import campaigns, classify, db, embed, owner, roles_estimate as est, tags
from contacts.web import data

NOW = int(time.mktime((2026, 11, 1, 12, 0, 0, 0, 0, 0)))
DAY = 86400

EXTRA = """
CREATE TABLE closeness (person_id INTEGER PRIMARY KEY, today REAL, peak REAL, peak_from TEXT, peak_to TEXT,
                        first_day TEXT, last_day TEXT, days INTEGER);
CREATE TABLE interaction_channels (person_id INTEGER, channel TEXT, n_in INTEGER, n_out INTEGER, n_calls INTEGER,
                                   chars INTEGER, first_ts INTEGER, last_ts INTEGER);
CREATE TABLE chat_threads (id INTEGER PRIMARY KEY, source TEXT, ext_id TEXT, title TEXT, is_group INTEGER);
CREATE TABLE chat_members (thread_id INTEGER, identity_id INTEGER);
CREATE TABLE addresses (id INTEGER PRIMARY KEY, email TEXT, domain TEXT);
CREATE TABLE address_stats (address_id INTEGER, n_in INTEGER, n_in_personal INTEGER, n_out INTEGER,
                            n_out_small INTEGER, n_out_direct INTEGER, first_ts INTEGER, last_ts INTEGER,
                            is_machine INTEGER);
CREATE TABLE person_vectors (uid TEXT PRIMARY KEY, vector BLOB NOT NULL, n_units INTEGER NOT NULL, updated_at INTEGER);
"""


def _connect(path):
    con = sqlite3.connect(path)
    con.executescript(db.CURATED_SCHEMA + db.PEOPLE_SCHEMA + tags.SCHEMA + EXTRA)
    classify.ensure_schema(con)
    est.ensure_schema(con)
    return con


def add_person(con, pid, name="", *, kinds=("email",), today=0.0, peak=0.0, days=0, last_day=None, vector=None,
               channels=None):
    """One invented person, identity ids pid*10 + n (the first is the anchor)."""
    con.execute("INSERT INTO people(id, uid, name) VALUES (?, ?, ?)", (pid, f"u{pid}", name))
    for n, kind in enumerate(kinds):
        iid = pid * 10 + n
        con.execute("INSERT INTO identities(id, kind, value) VALUES (?, ?, ?)", (iid, kind, f"{kind}-{pid}-{n}"))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
    if days:
        con.execute("INSERT INTO closeness VALUES (?, ?, ?, '2020-01', '2022-01', '2015-01-01', ?, ?)",
                    (pid, today, peak, last_day or "2026-10-01", days))
    for channel, n in (channels or {}).items():
        con.execute("INSERT INTO interaction_channels VALUES (?, ?, ?, ?, 0, 0, 0, 0)", (pid, channel, n, n))
    if vector is not None:
        v = np.asarray(vector, dtype=np.float32)
        v /= np.linalg.norm(v)
        con.execute("INSERT INTO person_vectors VALUES (?, ?, 10, 0)", (f"u{pid}", v.astype(np.float16).tobytes()))


def model_run(con, pid, **p):
    """A local-model run for the person: the given tags, every other one a clear no."""
    for tag in est.MODEL_TAGS:
        con.execute("INSERT INTO person_tags VALUES (?, ?, ?, NULL, 'm', 'h/k', ?)", (pid * 10, tag, p.get(tag, 0.05), NOW))


def owner_says(con, pid, roles):
    con.execute("INSERT INTO profile_overrides(anchor, roles) VALUES (?, ?)", (pid * 10, json.dumps(roles)))


def estimate(con, pid, tag, p, when="hoje", source="classificador", reason="motivo"):
    con.execute("INSERT OR REPLACE INTO role_estimates VALUES (?, ?, ?, ?, ?, ?, '1', 0)",
                (f"u{pid}", tag, p, when, source, reason))


@pytest.fixture
def con(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB", tmp_path / "synthetic.db")
    monkeypatch.setattr(owner, "positions", lambda: [])
    monkeypatch.setattr(classify, "_owner_surnames", lambda con: {"quaresmal"})
    c = _connect(tmp_path / "synthetic.db")
    c.execute("INSERT INTO people(id, uid, name, is_me) VALUES (1, 'me', 'Dono Quaresmal', 1)")
    yield c
    c.close()


# --- layer 1 -----------------------------------------------------------------------------

def test_rules_fire_with_reasons(con):
    add_person(con, 2, "Tia Quaresmal", kinds=("whatsapp",))           # family group + surname
    add_person(con, 3, "Primo Outronome", kinds=("whatsapp",))         # family group only
    add_person(con, 4, "Homonimo Quaresmal")                           # surname only
    add_person(con, 5, "Conexao Profissional", kinds=("linkedin",))    # LinkedIn, never talked
    add_person(con, 6, "Conversa Linkedin", kinds=("linkedin",), channels={"linkedin": 3})
    add_person(con, 7, "Colega Antigo")                                # wrote from the old employer's domain
    con.execute("INSERT INTO chat_threads VALUES (1, 'whatsapp', 'x', 'Família Reunida', 1)")
    con.executemany("INSERT INTO chat_members VALUES (1, ?)", [(20,), (30,)])
    con.execute("INSERT INTO addresses VALUES (1, 'email-7-0', 'acme.com.br')")
    con.execute("UPDATE identities SET value = 'email-7-0' WHERE id = 70")
    con.execute("INSERT INTO address_stats VALUES (1, 5, 5, 4, 4, 4, ?, ?, 0)",
                (int(time.mktime((2007, 3, 1, 0, 0, 0, 0, 0, 0))), int(time.mktime((2009, 6, 1, 0, 0, 0, 0, 0, 0)))))
    found, flags = est.rules(con, workplaces={"acme.com.br": (2005, 2010, "seu LinkedIn")}, now=NOW)
    got = {(pid, tag): (p, when, reason) for pid, tag, p, when, reason in found}
    assert got[(2, "familia")][0] == est.P_FAMILY_GROUP_SURNAME and "sobrenome" in got[(2, "familia")][2]
    assert got[(3, "familia")][0] == est.P_FAMILY_GROUP
    assert got[(4, "familia")][0] == est.P_SURNAME < tags.ESTIMATE_SHOW     # the surname alone stays a doubt
    assert got[(5, "conhecido")][:2] == (est.P_LINKEDIN_ONLY, "hoje") and "LinkedIn" in got[(5, "conhecido")][2]
    assert (6, "conhecido") not in got                                       # they talked: not this rule
    p, when, reason = got[(7, "colega")]                                     # worked with him: a colleague,
    assert (p, when) == (est.P_COLLEAGUE, "passado") and "2005–2010" in reason
    assert (7, "equipe") not in got                                          # not his staff by the domain alone
    assert tags.estimate_role("colega", p, when, reason)["label"] == "colega"
    assert (1, "familia") not in got                                         # never the owner himself
    assert flags["org_overlap"] == {7} and 2 in flags["same_surname"]


def test_owner_jobs_are_matched_to_mail_domains_but_not_webmail_or_universities(con):
    for n, domain in enumerate(("acme.com.br", "gmail.com", "uniexemplo.br", "outra.com")):
        con.execute("INSERT INTO identities(kind, value) VALUES ('email', ?)", (f"x{n}@{domain}",))
    places = est.owner_workplaces(con, positions=[("Acme Tecnologia Ltda", 2005, 2010), ("Gmail", 2001, None),
                                                  ("Uniexemplo", 1999, 2003)], now_year=2026)
    assert places == {"acme.com.br": (2005, 2010, "seu LinkedIn")}


# --- layer 2 -----------------------------------------------------------------------------

def _separable_world(con, rng, n_labelled=100, n_new=20):
    """Partners talk about one subject, everyone else about another; the model tagged the first
    n_labelled people, the rest are new."""
    a, b = rng.normal(size=embed.DIM), rng.normal(size=embed.DIM)
    truth = {}
    for i in range(n_labelled + n_new):
        pid = 100 + i
        partner = i % 4 == 0
        add_person(con, pid, f"Pessoa {i}", today=10, peak=20, days=30,
                   vector=(a if partner else b) + 0.3 * rng.normal(size=embed.DIM), channels={"email": 20})
        truth[pid] = partner
        if i < n_labelled:
            model_run(con, pid, socio=0.9 if partner else 0.05)
    con.commit()
    return truth


def test_the_classifier_learns_a_separable_role_and_predicts_it(con):
    truth = _separable_world(con, np.random.default_rng(1))
    summary = est.build(con, now=NOW, quiet=True)
    m = summary["metrics"]["socio"]
    assert m["auc"] > 0.95 and m["ap"] > 0.9
    assert summary["metrics"]["romance"].get("skipped")                   # no positives: no classifier
    new = [pid for pid in truth if pid >= 200]
    p = dict(con.execute("SELECT e.uid, e.p FROM role_estimates e WHERE e.tag = 'socio' AND e.source = 'classificador'"))
    assert all(p[f"u{pid}"] >= tags.ESTIMATE_SHOW for pid in new if truth[pid])
    assert all(p[f"u{pid}"] < 0.3 for pid in new if not truth[pid])
    shown = tags.effective_roles(con, next(pid for pid in new if truth[pid]))
    assert [(r["tag"], r["source"]) for r in shown] == [("socio", "estimado")] and shown[0]["reason"]


def test_the_owners_labels_beat_the_models(con):
    add_person(con, 2, "Amiga Dois", days=10)
    model_run(con, 2, socio=0.9, familia=0.4)
    owner_says(con, 2, {"amigo": "atual"})
    add_person(con, 3, "Pessoa Tres", days=10)
    model_run(con, 3, socio=0.9, familia=0.4)
    con.commit()
    got = est.labels(con)
    said, weight, source = got[2]
    assert source == "dono" and weight == est.OWNER_WEIGHT > got[3][1]
    assert said["amigo"] == 1 and said["socio"] == 0 and said["familia"] == 0
    assert got[3][0]["socio"] == 1 and "familia" not in got[3][0] and "amigo" not in got[3][0]   # the middle is left out


def test_the_new_roles_learn_from_the_owner_and_from_older_words(con):
    """colega and negocios are trained like the others. An owner's "equipe" (where colleagues
    went before "colega" existed) says nothing of colega, nor his "prestador" of negocios; his
    older CLI words "colega_de_trabalho" and "cliente" are those roles."""
    add_person(con, 2, "Colega Dois", days=10)
    owner_says(con, 2, {"colega": "passado", "amigo": "atual"})
    add_person(con, 3, "Equipe Tres", days=10)
    owner_says(con, 3, {"equipe": "passado"})
    add_person(con, 4, "Advogada Quatro", days=10)
    owner_says(con, 4, {"prestador": "atual"})
    add_person(con, 5, "Cliente Cinco", days=10)
    owner_says(con, 5, {"colega_de_trabalho": "passado", "cliente": "atual"})
    add_person(con, 6, "Pessoa Seis", days=10)
    model_run(con, 6, negocios=0.8, colega=0.1)
    con.commit()
    got = est.labels(con)
    assert {"colega", "negocios"} <= set(est.TRAINED) <= set(est.MODEL_TAGS) | {"amigo"}
    assert got[2][0]["colega"] == 1 and got[2][0]["negocios"] == 0
    assert "colega" not in got[3][0] and got[3][0]["equipe"] == 1 and got[3][0]["negocios"] == 0
    assert "negocios" not in got[4][0] and got[4][0]["colega"] == 0
    assert got[5][0]["colega"] == 1 and got[5][0]["negocios"] == 1
    assert got[6][0]["negocios"] == 1 and got[6][0]["colega"] == 0


def test_owner_answers_flip_what_the_classifier_learns(con):
    """The model calls every partner-subject person a partner; the owner says the ones he
    answered are not. With his answers weighing more, the estimate follows him."""
    rng = np.random.default_rng(2)
    a, b = rng.normal(size=embed.DIM), rng.normal(size=embed.DIM)
    for i in range(60):
        pid = 100 + i
        partner_subject = i % 2 == 0
        add_person(con, pid, f"Pessoa {i}", today=10, peak=20, days=30, channels={"email": 20},
                   vector=(a if partner_subject else b) + 0.3 * rng.normal(size=embed.DIM))
        model_run(con, pid, socio=0.9 if partner_subject else 0.05)
        if partner_subject and i < 50:
            owner_says(con, pid, {"amigo": "atual"})
    con.commit()
    est.build(con, now=NOW, quiet=True)
    later = [f"u{100 + i}" for i in range(50, 60, 2)]
    ps = [p for (p,) in con.execute("SELECT p FROM role_estimates WHERE tag = 'socio' AND source = 'classificador'"
                                    " AND uid IN (SELECT value FROM json_each(?))", (json.dumps(later),))]
    assert ps and max(ps) < 0.5


# --- the shared rule and its readers ------------------------------------------------------------

def test_effective_roles_precedence_owner_then_model_then_estimate(con):
    add_person(con, 2, "Pessoa Dois", days=10)
    estimate(con, 2, "familia", 0.9, "sempre")
    model_run(con, 2, socio=0.8)
    owner_says(con, 2, {"amigo": "atual"})
    con.commit()
    assert [(r["tag"], r["source"]) for r in tags.effective_roles(con, 2)] == [("amigo", "owner")]
    con.execute("DELETE FROM profile_overrides")
    assert [(r["tag"], r["source"]) for r in tags.effective_roles(con, 2)] == [("socio", "model")]
    con.execute("DELETE FROM person_tags")
    roles = tags.effective_roles(con, 2)
    assert [(r["tag"], r["source"], r["when"]) for r in roles] == [("familia", "estimado", "sempre")]
    assert set(roles[0]) >= {"tag", "label", "p", "p_current", "when", "source"}
    assert data.roles_by_person(con) == {2: roles}                       # the bulk path gives the same


def test_a_colleague_follows_the_same_precedence(con):
    """The rule's "provável colega" gives way to a model run, and both to the owner's word,
    which keeps "equipe" as he said it (his older answers are not rewritten)."""
    add_person(con, 2, "Pessoa Dois", days=10)
    estimate(con, 2, "colega", est.P_COLLEAGUE, "passado", source="regra")
    con.commit()
    assert [(r["tag"], r["label"], r["source"]) for r in tags.effective_roles(con, 2)] == [("colega", "colega", "estimado")]
    model_run(con, 2, colega=0.9, negocios=0.7)
    con.commit()
    assert {(r["tag"], r["source"]) for r in tags.effective_roles(con, 2)} == {("colega", "model"), ("negocios", "model")}
    owner_says(con, 2, {"equipe": "passado"})
    con.commit()
    assert [(r["tag"], r["when"], r["source"]) for r in tags.effective_roles(con, 2)] == [("equipe", "passado", "owner")]
    assert data.main_role(tags.effective_roles(con, 2)) == "equipe"


def test_an_estimate_below_the_bar_is_not_shown(con):
    add_person(con, 2, "Pessoa Dois", days=10)
    estimate(con, 2, "amigo", 0.65)
    estimate(con, 2, "socio", 0.69, source="regra")
    con.commit()
    assert tags.effective_roles(con, 2) == []
    assert 2 not in data.roles_by_person(con)
    estimate(con, 2, "amigo", 0.71, source="regra")                      # the likeliest source counts
    assert [r["tag"] for r in tags.effective_roles(con, 2)] == ["amigo"]


def test_campaigns_take_no_permission_from_an_estimate(con):
    add_person(con, 2, "Amigo Estimado", days=10)
    estimate(con, 2, "amigo", 0.95)
    estimate(con, 2, "familia", 0.95, "sempre")
    con.execute("CREATE TABLE do_not_contact (identity_id INTEGER, reason TEXT)")
    con.execute("INSERT INTO do_not_contact VALUES (20, 'x')")
    add_person(con, 3, "Ex Estimada", days=10)
    estimate(con, 3, "romance", 0.8, "passado")
    estimate(con, 3, "amigo", 0.9)
    add_person(con, 4, "Talvez Ex", days=10)
    estimate(con, 4, "romance", 0.5, "passado")
    con.commit()
    roles = campaigns._Roles(con)
    assert 2 not in roles.of and 2 not in roles.assessed                 # no role, no family tier, not "verified"
    assert not campaigns._exempt_from_rest(con, 2)
    out = campaigns.excluded_people(con, roles=roles)
    assert out[2] == campaigns.DNC                                       # the estimated friend lifts nothing
    assert out[3] == campaigns.PAST_ROMANCE                              # a likely past romance keeps them out
    assert 4 in roles.maybe_ex and 4 not in out                          # a doubtful one waits for the owner


def test_the_review_queue_lists_doubtful_estimates_by_closeness(con):
    add_person(con, 2, "Perto", today=40, peak=40, days=50)
    add_person(con, 3, "Longe", today=5, peak=10, days=8)
    add_person(con, 4, "Certo", today=30, peak=30, days=40)
    add_person(con, 5, "Ja Visto", today=35, peak=35, days=40)
    for pid in (2, 3, 5):
        estimate(con, pid, "romance", 0.5, "passado")
    estimate(con, 4, "amigo", 0.9)
    estimate(con, 4, "prestador", 0.5)                                   # a doubt, but not on a role that matters
    model_run(con, 5, socio=0.9)
    con.commit()
    items = data.uncertain_roles(con)
    assert [it["uid"] for it in items] == ["u2", "u3"]
    assert items[0]["uncertain"] == ["romance"] and items[0]["tags"][0]["source"] == "estimado"


# --- layer 3 -----------------------------------------------------------------------------

def test_who_still_needs_the_model(con):
    add_person(con, 2, "Duvida", today=30, peak=30, days=20)
    add_person(con, 3, "Poucos Dias", today=40, peak=40, days=3)
    add_person(con, 4, "Ja Rodou", today=20, peak=20, days=20)
    add_person(con, 5, "Dono Falou", today=20, peak=20, days=20)
    add_person(con, 6, "Segura", today=50, peak=50, days=20)
    add_person(con, 7, "Outra Duvida", today=10, peak=10, days=20)
    for pid in (2, 3, 4, 5, 7):
        estimate(con, pid, "familia", 0.45, "sempre")
    estimate(con, 6, "familia", 0.9, "sempre")
    estimate(con, 6, "amigo", 0.5)               # the model is never asked "friend": that doubt is the owner's
    model_run(con, 4)
    owner_says(con, 5, {"amigo": "atual"})
    con.commit()
    assert est.needs_llm(con) == [2, 7]
    assert est.needs_llm(con, 1) == [2]
    assert 6 in est.doubts(con)                  # ... and it still goes to the owner's review queue


def test_a_weak_role_gives_doubts_only(con, monkeypatch):
    """A role the classifier ranks poorly is capped under the bar: it feeds the review queue
    and the campaigns' caution, never a "provável" on the screens."""
    truth = _separable_world(con, np.random.default_rng(3))
    monkeypatch.setattr(est, "MIN_AP", 1.01)
    summary = est.build(con, now=NOW, quiet=True)
    assert summary["metrics"]["socio"]["capped"]
    top = con.execute("SELECT MAX(p) FROM role_estimates WHERE tag = 'socio'").fetchone()[0]
    assert top <= tags.ESTIMATE_DOUBT[1] and not any(tags.effective_roles(con, pid) for pid in truth if pid >= 200)


def test_family_surnames_count_anywhere_after_the_first_name(con):
    """The owner's other family branches, from the preferences: compound, in the middle or last."""
    from contacts import settings
    settings.save({"family_surnames": ["Di Orvalho", "Tamarindo"]})
    add_person(con, 2, "Ana Tamarindo Silva")      # in the middle
    add_person(con, 3, "Joao Di Orvalho")          # two words
    add_person(con, 4, "Pedro Orvalho")            # half of a compound surname: no
    add_person(con, 5, "Tamarindo Souza")          # a first name that happens to be a surname: no
    add_person(con, 6, "Rita Quaresmal")           # the owner's own surname still counts
    surnames = est.owner_surnames(con)
    assert {"di orvalho", "tamarindo", "quaresmal"} <= surnames
    assert est.surname_people(con, surnames) == {2, 6, 3}
    found, _ = est.rules(con, now=NOW)
    assert {pid for pid, tag, p, *_ in found if tag == "familia" and p == est.P_SURNAME} == {2, 3, 6}


def test_the_classifier_alone_never_says_family(con):
    """Talking like the family does (the same subjects, as closely) makes a friend look like a
    cousin: without a cue of kin the estimate stays a doubt for the owner to settle."""
    rng = np.random.default_rng(5)
    a, b = rng.normal(size=embed.DIM), rng.normal(size=embed.DIM)
    for i in range(120):
        pid, kin = 100 + i, i % 4 == 0
        name = f"Pessoa {i}" + (" Quaresmal" if kin and i >= 100 else "")
        add_person(con, pid, name, today=10, peak=20, days=30,
                   vector=(a if kin else b) + 0.3 * rng.normal(size=embed.DIM), channels={"email": 20})
        if i < 100:
            model_run(con, pid, familia=0.9 if kin else 0.05)
    con.commit()
    summary = est.build(con, now=NOW, quiet=True)
    assert not summary["metrics"]["familia"].get("skipped")
    p = dict(con.execute("SELECT uid, p FROM role_estimates WHERE tag = 'familia' AND source = 'classificador'"))
    with_surname = [f"u{100 + i}" for i in range(100, 120) if i % 4 == 0]
    alike = [f"u{100 + i}" for i in range(100) if i % 4 == 0]
    assert all(p[u] >= tags.ESTIMATE_SHOW for u in with_surname)            # a cue of kin: shown
    assert all(p[u] <= tags.ESTIMATE_DOUBT[1] for u in alike)              # alike, no cue: a doubt


def test_role_estimate_reasons_render_in_english_from_codes_and_legacy_rows(con):
    from contacts import i18n

    truth = _separable_world(con, np.random.default_rng(7))
    add_person(con, 2, "Tia Quaresmal", kinds=("whatsapp",))
    add_person(con, 5, "Conexao Profissional", kinds=("linkedin",))
    add_person(con, 7, "Colega Antigo")
    con.execute("INSERT INTO chat_threads VALUES (1, 'whatsapp', 'x', 'Família Reunida', 1)")
    con.execute("INSERT INTO chat_members VALUES (1, 20)")
    con.execute("INSERT INTO addresses VALUES (1, 'email-7-0', 'acme.com.br')")
    con.execute("UPDATE identities SET value = 'email-7-0' WHERE id = 70")
    con.execute("INSERT INTO address_stats VALUES (1, 5, 5, 4, 4, 4, ?, ?, 0)",
                (int(time.mktime((2007, 3, 1, 0, 0, 0, 0, 0, 0))), int(time.mktime((2009, 6, 1, 0, 0, 0, 0, 0, 0)))))
    owner_says(con, 201, {"amigo": "atual"})  # user decision must survive intact
    con.commit()

    est.build(con, now=NOW, quiet=True)
    # Also insert a legacy rule row without a `role_estimate_reasons` entry to prove fallback parsing.
    con.execute(
        "INSERT OR REPLACE INTO role_estimates VALUES ('u7', 'colega', 0.7, 'passado', 'regra',"
        " 'colega: e-mail na empresa onde você trabalhou (2005–2010, seu LinkedIn)', '1', 0)"
    )
    con.execute("DELETE FROM role_estimate_reasons WHERE uid = 'u7'")
    con.commit()

    partner_pid = next(pid for pid in truth if pid >= 200 and truth[pid] and pid != 201)
    with i18n.using("en"):
        fam_roles = tags.effective_roles(con, 2)
        assert fam_roles[0]["reason"] == "in a family group and shares your surname"
        ln_roles = tags.effective_roles(con, 5)
        assert ln_roles[0]["reason"] == "LinkedIn connection, with no conversation (professional)"
        col_roles = tags.effective_roles(con, 7)
        assert col_roles[0]["reason"] == "coworker: email at a company where you worked (2005–2010, your LinkedIn)"
        clf_roles = tags.effective_roles(con, partner_pid)
        assert clf_roles[0]["reason"].startswith("similar to people who are already business partner to you")
        # Owner decision was preserved untouched.
        owner_roles = tags.effective_roles(con, 201)
        assert [(r["tag"], r["source"]) for r in owner_roles] == [("amigo", "owner")]
