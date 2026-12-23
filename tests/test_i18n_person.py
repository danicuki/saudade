"""Frente I5 tests: English translations, structural codes (status_by_owner, relation menu code,
BadRequest.code) and legacy stored owner-decision preservation across dossier, basic, context,
actions, review, memoria_api, ties_api, orgs_api and relations_api."""

from __future__ import annotations

import io
import json
import sqlite3
from contextlib import redirect_stdout
from datetime import datetime, timezone

import pytest

from contacts import classify, closeness, db, deliverability, dossier, feedback, i18n, kinds, orgs, paths, relations, review, ties
from contacts.web import actions, basic, context, memoria_api, orgs_api, relations_api, server, ties_api


# ---------------------------------------------------------------- dossier + basic + status_by_owner

def test_dossier_english_reach_identities_phone_place_and_print():
    from test_interactions import NOW, synthetic_db

    con = synthetic_db()
    con.executescript("""
        CREATE TABLE email_status (email TEXT PRIMARY KEY, status TEXT, rule TEXT, reason TEXT);
        INSERT INTO email_status VALUES
            ('ana@acme.com.br', 'active', 'inbound', 'escreveu nos últimos 3 anos'),
            ('ana.souza@gmail.com', 'dead', 'no_domain', 'o domínio não existe mais');
    """)

    with i18n.using("en"):
        d = dossier.by_uid(con, "pana000001", now=NOW)
        by_val = {i["value"]: i for i in d["identities"]}
        assert by_val["ana@acme.com.br"]["status_reason"] == "wrote in the last 3 years"
        assert by_val["ana@acme.com.br"]["status_by_owner"] is False
        assert by_val["ana.souza@gmail.com"]["status_reason"] == "the domain no longer exists"
        assert by_val["ana.souza@gmail.com"]["status_by_owner"] is False
        assert by_val["+5511987654321"]["status_reason"] == "last message on 2026-11-19"
        assert by_val["+5511987654321"]["status_by_owner"] is False

        # Phone geocoder follows the active language.
        phone_locs = [f["value"] for f in d["facts"] if f["field"] == "location" and f["source"] == "phone"]
        assert phone_locs == ["São Paulo, Brazil"]

        reach = {r["channel"]: r for r in d["reach"]}
        assert reach["email"]["why"] == "active email (wrote in the last 3 years); last exchange on 2026-11-15"
        assert reach["whatsapp"]["why"] == "WhatsApp: last conversation on 2026-11-19 (5 messages)"
        assert reach["phone"]["why"] == "phone; used on 2026-11-19"
        assert reach["linkedin"]["why"] == "LinkedIn connection"
        assert reach["facebook"]["why"] == "Facebook profile; last activity on 2026-05-04"

        # CLI print_dossier renders in English.
        buf = io.StringIO()
        with redirect_stdout(buf):
            dossier.print_dossier(d)
        text = buf.getvalue()
        for heading in ("Facts:", "Contacts:", "How to reach now:", "Year by year:", "Groups in common:", "People in common:",
                        "Your note:", "Merge:"):
            assert heading in text, heading
        assert "friend now (you)" in text

    # Portuguese remains unchanged.
    d_pt = dossier.by_uid(con, "pana000001", now=NOW)
    assert [f["value"] for f in d_pt["facts"] if f["field"] == "location" and f["source"] == "phone"] == ["São Paulo, Brasil"]
    assert {i["value"]: i for i in d_pt["identities"]}["ana@acme.com.br"]["status_reason"] == "escreveu nos últimos 3 anos"


def test_email_owner_verdict_status_by_owner_and_legacy_preservation():
    """Owner verdicts work across (a) email_owner + email_status via set_owner_verdict,
    (b) legacy 3-column email_status rows storing Portuguese owner reasons with no rule/email_owner,
    and (c) email_owner alone before email_status is created — in both dossier.py and web/basic.py."""
    from test_interactions import NOW, synthetic_db

    # Case 1: Legacy 3-column email_status table (no rule column, no email_owner table).
    con = synthetic_db()
    con.executescript("""
        CREATE TABLE email_status (email TEXT PRIMARY KEY, status TEXT, reason TEXT);
        INSERT INTO email_status VALUES
            ('ana@acme.com.br', 'active', 'você confirmou que é o e-mail certo'),
            ('ana.souza@gmail.com', 'dead', 'você disse que este e-mail não funciona mais');
    """)
    for lang, want_ok, want_dead in (
        ("pt", "você confirmou que é o e-mail certo", "você disse que este e-mail não funciona mais"),
        ("en", "you confirmed this is the right email", "you said this email no longer works"),
    ):
        with i18n.using(lang):
            for builder in (lambda: dossier.by_uid(con, "pana000001", now=NOW), lambda: basic.build(con, 2)):
                by_val = {i["value"]: i for i in builder()["identities"]}
                assert by_val["ana@acme.com.br"]["status_by_owner"] is True
                assert by_val["ana@acme.com.br"]["status_reason"] == want_ok
                assert by_val["ana.souza@gmail.com"]["status_by_owner"] is True
                assert by_val["ana.souza@gmail.com"]["status_reason"] == want_dead
                assert by_val["+5511987654321"]["status_by_owner"] is False

    # Case 2: Full deliverability schema + set_owner_verdict + undo.
    con2 = synthetic_db()
    deliverability.ensure_schema(con2)
    con2.execute(
        "INSERT INTO email_status(email, status, rule, reason, last_inbound, checked_at) VALUES (?, 'active', 'inbound', ?, ?, ?)",
        ("ana@acme.com.br", "último e-mail recebido deste endereço em 2026-11", NOW - 86400, NOW),
    )
    con2.commit()
    with i18n.using("en"):
        before = {i["value"]: i for i in dossier.by_uid(con2, "pana000001", now=NOW)["identities"]}["ana@acme.com.br"]
        assert before["status_by_owner"] is False
        assert before["status_reason"] == "last email received from this address in Nov 2026"

    deliverability.set_owner_verdict(con2, "ana@acme.com.br", "ok")
    with i18n.using("en"):
        confirmed = {i["value"]: i for i in dossier.by_uid(con2, "pana000001", now=NOW)["identities"]}["ana@acme.com.br"]
        assert confirmed["status_by_owner"] is True
        assert confirmed["status"] == "active"
        assert confirmed["status_reason"] == "you confirmed this is the right email"

    deliverability.set_owner_verdict(con2, "ana@acme.com.br", None)
    with i18n.using("en"):
        undone = {i["value"]: i for i in dossier.by_uid(con2, "pana000001", now=NOW)["identities"]}["ana@acme.com.br"]
        assert undone["status_by_owner"] is False
        assert undone["status_reason"] == "last email received from this address in Nov 2026"

    # Case 3: email_owner row alone (before email_status exists).
    con3 = synthetic_db()
    deliverability.set_owner_verdict(con3, "ana@acme.com.br", "morto")
    with i18n.using("en"):
        for builder in (lambda: dossier.by_uid(con3, "pana000001", now=NOW), lambda: basic.build(con3, 2)):
            dead = {i["value"]: i for i in builder()["identities"]}["ana@acme.com.br"]
            assert dead["status_by_owner"] is True and dead["status"] == "dead"
            assert dead["status_reason"] == "you said this email no longer works"


@pytest.mark.parametrize("pt_reason,en_expected", [
    ("erro permanente de entrega em 2024-05 (5.1.1), sem e-mail deste endereço depois; você escreveu em 2025-01 depois, sem novo erro registrado",
     "permanent delivery error in May 2024 (5.1.1), no email from this address since; you wrote in Jan 2025 later with no new error recorded"),
    ("erro permanente de entrega em 2024-05 (550), sem e-mail deste endereço depois",
     "permanent delivery error in May 2024 (550), no email from this address since"),
    ("erro permanente de entrega em 2024-05, sem e-mail deste endereço depois; você escreveu em 2025-01 depois, sem novo erro registrado",
     "permanent delivery error in May 2024, no email from this address since; you wrote in Jan 2025 later with no new error recorded"),
    ("erro permanente de entrega em 2024-05, sem e-mail deste endereço depois",
     "permanent delivery error in May 2024, no email from this address since"),
    ("último e-mail recebido deste endereço em 2025-03; voltou a escrever depois do erro de 2024-01",
     "last email received from this address in Mar 2025; wrote again after the Jan 2024 error"),
    ("a pessoa escreve de outro endereço (até 2026-02); deste, o último sinal é de 2022-07",
     "they write from another address (up to Feb 2026); last activity from this one was in Jul 2022"),
    ("caixa cheia em 2023-08 e nada depois: conta provavelmente abandonada",
     "mailbox full in Aug 2023 and nothing since: likely abandoned account"),
    ("você escreveu em 2023-04 sem erro de entrega, e nenhum sinal desde então; a Microsoft apaga contas paradas",
     "you wrote in Apr 2023 with no delivery error, and no activity since; Microsoft deletes idle accounts"),
    ("nenhum sinal desde 2021-10; a Yahoo apaga contas paradas",
     "no activity since Oct 2021; Yahoo deletes idle accounts"),
    ("você escreveu em 2023-04 sem erro de entrega, e nenhum sinal desde então; neste domínio, 3 de 8 endereços parados há mais de um ano falharam quando você escreveu",
     "you wrote in Apr 2023 with no delivery error, and no activity since; on this domain, 3 of 8 addresses idle for over a year bounced when you wrote"),
    ("nenhum sinal desde 2021-10; neste domínio, 2 de 5 endereços parados há mais de um ano falharam quando você escreveu",
     "no activity since Oct 2021; on this domain, 2 of 5 addresses idle for over a year bounced when you wrote"),
    ("você escreveu em 2012-06 e não teve resposta deste endereço; a sua caixa não guardava avisos de erro de entrega nessa época, então não há como saber se chegou",
     "you wrote in Jun 2012 with no reply from this address; your mailbox did not keep delivery-error notices back then, so there is no way to tell whether it arrived"),
    ("o domínio recebe e-mail, mas a última prova de que este endereço funcionava é de 2010-09, há mais de 10 anos",
     "the domain accepts email, but the last proof this address worked is from Sep 2010, more than 10 years ago"),
    ("domínio funciona e nenhum erro de entrega; último e-mail recebido deste endereço em 2020-12",
     "domain works and no delivery errors; last email received from this address in Dec 2020"),
    ("domínio funciona e nenhum erro de entrega; você escreveu em 2022-03 sem erro de entrega; o último e-mail deste endereço é de 2019-11",
     "domain works and no delivery errors; you wrote in Mar 2022 with no delivery error; the last email from this address is from Nov 2019"),
    ("domínio funciona e nenhum erro de entrega; você escreveu em 2022-03, sem resposta deste endereço e sem erro de entrega",
     "domain works and no delivery errors; you wrote in Mar 2022 with no reply from this address and no delivery error"),
])
def test_translate_email_reason_handles_stored_deliverability_verdicts(pt_reason, en_expected):
    assert dossier.translate_email_reason(pt_reason) == pt_reason
    with i18n.using("en"):
        assert dossier.translate_email_reason(pt_reason) == en_expected


def test_legacy_portuguese_feedback_on_phone_location_is_preserved_in_english():
    from test_interactions import NOW, synthetic_db

    con = synthetic_db()
    pt_dossier = dossier.by_uid(con, "pana000001", now=NOW)
    pt_phone_loc = next(f for f in pt_dossier["facts"] if f["field"] == "location" and f["source"] == "phone")
    assert pt_phone_loc["value"] == "São Paulo, Brasil"
    pt_ref = feedback.fact_ref(pt_phone_loc)
    feedback.set_verdict(con, "pana000001", "fact", pt_ref, "errado")

    with i18n.using("en"):
        wrong: list[dict] = []
        en_dossier = dossier.build(con, 2, now=NOW, wrong=wrong)
        assert not any(f["field"] == "location" and f["source"] == "phone" for f in en_dossier["facts"])
        assert len(wrong) == 1 and wrong[0]["value"] == "São Paulo, Brazil"
        # actions._with_verdicts surfaces the stored ref so clicking "not wrong" removes the legacy row.
        web_wrong = actions._with_verdicts(con, en_dossier, wrong)
        assert web_wrong[0]["ref"] == pt_ref and web_wrong[0]["verdict"] == "errado"


def test_basic_dossier_english_reach_reasons():
    from test_interactions import synthetic_db

    con = synthetic_db()
    with i18n.using("en"):
        b = basic.build(con, 2)
        by_ch = {r["channel"]: r["why"] for r in b["reach"]}
        assert by_ch["email"] == "last exchange in 2026"
        assert by_ch["whatsapp"] == "WhatsApp, last exchange in 2026"
        assert by_ch["linkedin"] == "saved contact"


# ---------------------------------------------------------------- context.py

def test_context_parses_both_portuguese_and_english_linkedin_since():
    from test_interactions import synthetic_db

    con = synthetic_db()
    con.execute("UPDATE cards SET note = 'LinkedIn connection since 01 Mar 2015' WHERE origin = 'linkedin'")
    con.commit()
    work = context.person_work(con, 2)
    assert work["linkedin"]["connected_on"] == "01 Mar 2015"


# ---------------------------------------------------------------- actions.py + BadRequest.code

def test_actions_bad_request_codes_and_english_messages():
    from test_interactions import synthetic_db

    con = synthetic_db()
    # PENDING is stored as a msgid, never translated at module load time.
    assert "quando você aplicar" in actions.PENDING
    with i18n.using("en"):
        assert i18n.t(actions.PENDING) == "Saved. Takes effect when you apply your decisions (or on the next update)."

        assert actions.BadRequest("x").code == "bad_request"

        cases = [
            (lambda: actions.set_roles(con, "pana000001", "not-a-dict"), "invalid_roles", "roles must be an object"),
            (lambda: actions.set_roles(con, "pana000001", {"chefe": "atual"}), "invalid_role", "invalid role: chefe=atual"),
            (lambda: actions.set_kind(con, "pana000001", "bot"), "invalid_kind", "kind must be pessoa, organizacao, outro, or null"),
            (lambda: actions.set_kind(con, "pme0000000", "organizacao"), "is_owner", "this is you"),
            (lambda: actions.set_note(con, "pana000001", 123), "invalid_note", "invalid note"),
            (lambda: actions.feedback_on(con, "pana000001", "bad", "0" * 16, "ok"), "invalid_item", "invalid item"),
            (lambda: actions.feedback_on(con, "pana000001", "fact", "0" * 16, "maybe"), "invalid_verdict", "verdict must be ok, errado, or null"),
            (lambda: actions.join_people(con, "pana000001", ""), "missing_other_person", "choose the other person"),
            (lambda: actions.join_people(con, "pana000001", "pana000001"), "same_person", "that's the same person"),
            (lambda: actions.join_people(con, "pana000001", "pme0000000"), "cannot_join_owner", "you cannot be merged into another person here"),
            (lambda: actions.undo_decisions(con, []), "nothing_to_undo", "nothing to undo"),
            (lambda: actions.undo_decisions(con, [[2, 1, None, None]]), "invalid_decision", "invalid decision"),
            (lambda: actions.email_verdict(con, "pana000001", "nobody@x.example", "ok"), "email_not_owned", "that email does not belong to this person"),
            (lambda: actions.email_verdict(con, "pana000001", "ana@acme.com.br", "bogus"), "invalid_verdict", "invalid verdict"),
            (lambda: actions.this_is_me(con, "pme0000000"), "is_owner", "this is already you"),
            (lambda: actions.batch_people(con, {"uids": [], "action": "role"}), "missing_people", "choose at least one person"),
            (lambda: actions.batch_people(con, {"uids": ["pana000001"], "action": "bogus"}), "invalid_action", "invalid action"),
            (lambda: actions.batch_people(con, {"uids": ["pana000001"], "action": "role", "value": "bogus"}), "invalid_role", "invalid role"),
            (lambda: actions.batch_people(con, {"uids": ["pana000001"], "action": "role", "value": "amigo", "when": "sempre"}), "invalid_when", "invalid time period"),
            (lambda: actions.batch_people(con, {"uids": ["pana000001"], "action": "dnc", "value": "yes"}), "invalid_value", "invalid value"),
            (lambda: actions.batch_people(con, {"uids": ["pana000001"], "action": "kind", "value": "bot"}), "invalid_kind", "invalid kind"),
            (lambda: actions.batch_people(con, {"uids": ["pana000001"], "action": "circle_remove", "circle_key": ""}), "invalid_circle", "invalid circle"),
            (lambda: actions.batch_undo(con, []), "nothing_to_undo", "nothing to undo"),
        ]
        for fn, want_code, want_msg in cases:
            with pytest.raises(actions.BadRequest) as info:
                fn()
            assert info.value.code == want_code and str(info.value) == want_msg, (want_code, info.value.code, str(info.value))

        # Success messages in English.
        joined = actions.join_people(con, "pana000001", "pbeto00001")
        assert joined["message"] == "Saved. Takes effect when you apply your decisions (or on the next update)."
        actions.undo_decisions(con, joined["undo"])

        mine = actions.this_is_me(con, "pbeto00001")
        assert mine["message"] == "Saved: 1 email and 1 other identity are now yours."

        # confirm_joins messages in English (when nothing weak to confirm).
        class FakeResolve:
            def person_links(self, c, pid):
                return []

            def decide_merge(self, c, a, b, same):
                pass

        from contacts.web import data as web_data

        real_opt = web_data.optional
        web_data.optional = lambda name: FakeResolve() if name == "resolve" else real_opt(name)
        try:
            assert actions.confirm_joins(con, "pana000001") == {"confirmed": 0, "message": "Nothing to confirm"}

            class FakeResolveWeak(FakeResolve):
                def person_links(self, c, pid):
                    return [{"evidence": "name", "ident_a": 1, "ident_b": 2}]

            web_data.optional = lambda name: FakeResolveWeak() if name == "resolve" else real_opt(name)
            assert actions.confirm_joins(con, "pana000001") == {"confirmed": 1, "message": "Confirmed: it's one person"}
        finally:
            web_data.optional = real_opt


# ---------------------------------------------------------------- review.py

def test_review_cli_in_english_preserves_canonical_role_storage(monkeypatch):
    from test_interactions import synthetic_db

    con = synthetic_db()

    class KeepOpen:
        def __getattr__(self, name):
            return getattr(con, name)

        def close(self):
            pass

    monkeypatch.setattr(review.db, "connect", lambda: KeepOpen())
    monkeypatch.setattr(closeness, "build", lambda c=None, today=None: None)

    answers = iter(["?", "zzz", "as-", "q"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    assert "Letras:" in review.HELP   # module-level constant stays Portuguese

    buf = io.StringIO()
    with i18n.using("en"), redirect_stdout(buf):
        review.review(limit=5, redo=True)
    out = buf.getvalue()
    assert "Letters: f family" in out
    assert "you already said: friend (conheci na faculdade)" in out
    assert "didn't understand; type ? to see the letters" in out
    assert "saved: friend, former business partner" in out
    assert "1 person labeled. Run again whenever you want to pick up where you left off." in out
    # Stored roles remain canonical Portuguese codes.
    stored = json.loads(con.execute(
        "SELECT roles FROM profile_overrides WHERE anchor = (SELECT MIN(identity_id) FROM person_identities WHERE person_id = 2)"
    ).fetchone()[0])
    assert stored == {"amigo": "atual", "socio": "passado"}


# ---------------------------------------------------------------- memoria_api + ties_api + orgs_api + relations_api

def test_memoria_api_english_errors_and_job_label(monkeypatch):
    from test_interactions import synthetic_db

    con = synthetic_db()
    started = []

    class FakeJobs:
        def start(self, label, fn, meta=None):
            started.append(label)
            return {"id": "job1"}

    class FakeMem:
        def ask(self, *a, **k):
            return {}

        def status(self):
            return {"ready": True}

    monkeypatch.setattr(memoria_api, "JOBS", FakeJobs())
    monkeypatch.setattr(memoria_api, "_module", lambda: FakeMem())

    with i18n.using("en"):
        for body, code, msg in (
            ({"question": "hi"}, "empty_question", "write a question"),
            ({"question": "x" * 20_001}, "question_too_long", "question is too long (up to 20,000 characters)"),
            ({"question": "who is Ana?", "uid": "bad uid!"}, "invalid_person", "invalid person"),
            ({"question": "who is Ana?", "groups": "yes"}, "invalid_groups", "groups: yes or no"),
        ):
            with pytest.raises(actions.BadRequest) as info:
                memoria_api.post_ask(con, {}, body)
            assert info.value.code == code and str(info.value) == msg

        assert memoria_api.post_ask(con, {}, {"question": "when did I meet Ana?"}) == {"job": "job1"}
        assert started == ["question to your archive"]


def test_ties_api_english_errors_and_relation_labels():
    con = sqlite3.connect(":memory:")
    con.executescript(
        "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
        "CREATE TABLE people (id INTEGER PRIMARY KEY, uid TEXT, name TEXT, is_me INTEGER DEFAULT 0);"
        "CREATE TABLE closeness (person_id INTEGER PRIMARY KEY, today REAL, peak REAL);"
        + ties.SCHEMA
    )
    con.executemany("INSERT INTO people(id, uid, name) VALUES (?, ?, ?)", [(1, "u1", "Ana"), (2, "u2", "Beto")])
    con.executemany("INSERT INTO closeness VALUES (?, ?, ?)", [(1, 80, 90), (2, 10, 20)])
    con.execute("INSERT INTO ties VALUES (1, 2, 3.0, 5, 10, 'conjuge')")
    con.execute("INSERT INTO meta VALUES ('ties_built_at', '1')")
    con.commit()

    with i18n.using("en"):
        with pytest.raises(actions.BadRequest) as info:
            ties_api.get_graph(con, {"circle": "bad circle!"}, {})
        assert info.value.code == "invalid_circle" and str(info.value) == "invalid circle"

        with pytest.raises(actions.BadRequest) as info:
            ties_api.get_path(con, {"a": "u1", "b": "u1"}, {})
        assert info.value.code == "same_person" and str(info.value) == "choose two different people"

        with pytest.raises(actions.BadRequest) as info:
            ties_api.get_path(con, {"a": "bad uid!", "b": "u1"}, {})
        assert info.value.code == "invalid_person" and str(info.value) == "invalid person"

        person = ties_api.get_person(con, {}, {}, "u2")
        assert person["ties"][0]["relation"] == "conjuge"
        assert person["ties"][0]["relation_label"] == "spouse"

        path = ties_api.get_path(con, {"a": "u1", "b": "u2"}, {})
        assert path["direct"]["relation_label"] == "spouse"
        assert path["links"][0]["relation_label"] == "spouse"

    # Portuguese still returns "cônjuge".
    assert ties_api.get_person(con, {}, {}, "u2")["ties"][0]["relation_label"] == "cônjuge"


def test_orgs_api_english_why_reasons_and_not_translated_at_import():
    # Module-level WHY holds Portuguese msgids, never pre-translated.
    assert orgs_api.WHY["modelo"] == "o modelo local leu as mensagens"

    con = sqlite3.connect(":memory:")
    con.executescript(
        db.CURATED_SCHEMA + db.SOCIAL_SCHEMA + db.CARD_SCHEMA + db.PEOPLE_SCHEMA
        + classify.PROFILE_SCHEMA + orgs.SCHEMA + kinds.SCHEMA + closeness.SCHEMA
    )
    rows = [
        (1, "porg1", "Banco Um", "organizacao", kinds.OWNER),
        (2, "porg2", "Loja Dois", "organizacao", "modelo"),
        (3, "porg3", "Clinica Tres", "organizacao", "regra:nome"),
        (4, "porg4", "Contato Quatro", "organizacao", "regra:e-mail"),
        (5, "porg5", "Outro Cinco", "organizacao", "outra_regra"),
    ]
    for pid, uid, name, kind, kind_by in rows:
        iid = db.identity_id(con, "email", f"a{pid}@org{pid}.example")
        con.execute("INSERT INTO people(id, uid, name, is_me, kind, kind_by) VALUES (?, ?, ?, 0, ?, ?)",
                    (pid, uid, name, kind, kind_by))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
    con.commit()

    with i18n.using("en"):
        listed = {r["uid"]: r["why"] for r in orgs_api.listing(con)["rows"]}
        assert listed == {
            "porg1": "you said",
            "porg2": "the local model read the messages",
            "porg3": "the name has a company word",
            "porg4": "service address (info@, sales@…)",
            "porg5": "rule",
        }
        assert orgs_api.detail(con, "porg2")["why"] == "the local model read the messages"

    assert orgs_api.detail(con, "porg2")["why"] == "o modelo local leu as mensagens"


def test_relations_api_menu_codes_and_english_labels_and_phrases(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB", tmp_path / "rel_i18n.db")
    con = db.connect()
    con.executescript(db.CARD_SCHEMA + db.PEOPLE_SCHEMA + classify.PROFILE_SCHEMA)
    relations.ensure_schema(con)
    for pid, name in ((1, "Dono Teste"), (2, "Ana Corvelo"), (3, "Bruno Corvelo"), (4, "Clara Corvelo")):
        con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, ?)", (pid, f"u{pid:03d}", name, int(pid == 1)))
        iid = db.identity_id(con, "email", f"p{pid}@ex.example")
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
    con.commit()

    # Menu carries stable `code` and preserves an existing `code` (D2 forward compatibility).
    with i18n.using("en"):
        menu = relations_api.localize_menu(relations.menu())
        assert [(g["code"], g["group"]) for g in menu] == [("familia", "Family"), ("outros", "Other"), ("nenhuma", "")]
        fam_items = {it["relation"]: it for it in menu[0]["items"]}
        assert fam_items["conjuge"]["label"] == "spouse"
        assert fam_items["mae"]["label"] == "mother"
        assert fam_items["primo"]["label"] == "cousin (m)"
        assert fam_items["prima"]["label"] == "cousin (f)"
        assert fam_items["irmao_criacao"]["label"] == "stepbrother"
        assert fam_items["irmao_criacao"]["hint"] == "stepfather's or stepmother's son"
        assert fam_items["meio_irmao"]["hint"] == "sharing one parent"
        assert [it["label"] for it in menu[1]["items"]] == ["colleague", "business", "friends"]
        assert menu[2]["items"] == [{"relation": "nenhuma", "label": "no relation"}]

        # Existing `code` provided by relations.menu() (e.g. from D2) is preserved.
        custom = relations_api.localize_menu([{"code": "outros", "group": "Whatever", "items": []}])
        assert custom[0]["code"] == "outros" and custom[0]["group"] == "Other"

        # Errors carry semantic codes and English messages.
        with pytest.raises(actions.BadRequest) as info:
            relations_api.post_relation(con, {}, {"a": "bad uid!", "b": "u002", "relation": "amigos"})
        assert info.value.code == "invalid_person" and str(info.value) == "invalid person"

        with pytest.raises(actions.BadRequest) as info:
            relations_api.post_relation(con, {}, {"a": "u002", "b": "u003", "relation": "inimigo"})
        assert info.value.code == "invalid_relation" and str(info.value) == "invalid relation"

        # Saving and reading relations in English translates label, self_label, phrase, reason, suggest.
        saved = relations_api.post_relation(con, {}, {"a": "u002", "b": "u003", "relation": "pai"})
        assert saved["relation"]["label"] == "father"
        assert saved["relation"]["self_label"] == "daughter"
        assert saved["relation"]["reason"] == "you said"
        assert saved["relation"]["band"] == "dono"   # code stays unchanged for JS!

        of_ana = relations_api.get_person_relations(con, {}, {}, "u002")["of"]
        assert of_ana[0]["phrase"] == "daughter of" and of_ana[0]["label"] == "father"

        kin_out = actions.set_kin(con, "u002", "conjuge")
        assert kin_out["kin"]["label"] == "spouse"
        assert any(s["label"] == "spouse" for s in kin_out["kin"]["suggest"])

        # Deductions translate owner side ("you") and labels and choices.
        ded = relations_api.get_deductions(con, {}, {})
        assert [g["code"] for g in ded["choices"]] == ["familia", "outros", "nenhuma"]
        assert any(it["a"]["me"] and it["a"]["name"] == "you" and it["label"] == "father-in-law" for it in ded["items"])

        # Dossier web.relations carries localized choices, kin_choices, of, and kin.
        dos = actions.dossier(con, "u002")
        assert [(g["code"], g["group"]) for g in dos["web"]["relations"]["choices"]] == [
            ("familia", "Family"), ("outros", "Other"), ("nenhuma", "")
        ]
        assert [(g["code"], g["group"]) for g in dos["web"]["relations"]["kin_choices"]] == [("familia", "Family")]
        assert dos["web"]["relations"]["of"][0]["phrase"] == "daughter of"
        assert dos["web"]["relations"]["kin"]["label"] == "spouse"

    con.close()


def test_http_endpoints_speak_english_with_header(tmp_path):
    """End-to-end check: X-Contatos-Lang: en returns English dossier, orgs, and relations menu."""
    import threading
    import urllib.request

    import demo

    keep = (db.DB, paths.DB)
    demo.generate(tmp_path / "demo.db", n_people=40, quiet=True)
    con = db.connect()
    relations.build(con, quiet=True)
    con.close()
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        def get_en(path):
            req = urllib.request.Request(
                base + path,
                headers={"Accept": "application/json", "X-Contatos-Key": srv.key, "X-Contatos-Lang": "en"},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read())

        uid = get_en("/api/people?size=1&circle=ranking")["rows"][0]["uid"]
        person = get_en(f"/api/person/{uid}")
        assert all("status_by_owner" in i for i in person["identities"])
        assert [g["code"] for g in person["web"]["relations"]["choices"]] == ["familia", "outros", "nenhuma"]
        assert [g["group"] for g in person["web"]["relations"]["choices"]] == ["Family", "Other", ""]

        queue = get_en("/api/review/relations?limit=5")
        assert [g["code"] for g in queue["choices"]] == ["familia", "outros", "nenhuma"]
        assert [g["group"] for g in queue["choices"]] == ["Family", "Other", ""]

        orgs_list = get_en("/api/companies?size=10")
        assert orgs_list["rows"]
        valid_en_why = {
            "you said", "the local model read the messages", "the name has a company word",
            "service address (info@, sales@…)", "rule",
        }
        assert all(r["why"] in valid_en_why for r in orgs_list["rows"])
    finally:
        srv.shutdown()
        srv.server_close()
        db.DB, paths.DB = keep


def test_phone_place_marked_wrong_in_english_stays_wrong_in_portuguese():
    """A phone's place is kept under its Portuguese name: marked wrong with the interface in
    English, it is still out of the dossier in Portuguese."""
    from test_interactions import NOW, synthetic_db

    con = synthetic_db()
    with i18n.using("en"):
        en_dossier = dossier.build(con, 2, now=NOW, wrong=[])
        actions._with_verdicts(con, en_dossier, [])
        place = next(f for f in en_dossier["facts"] if f["field"] == "location" and f["source"] == "phone")
        assert place["value"] == "São Paulo, Brazil"
        feedback.set_verdict(con, "pana000001", "fact", place["ref"], "errado")
    wrong: list[dict] = []
    pt_dossier = dossier.build(con, 2, now=NOW, wrong=wrong)
    assert not any(f["field"] == "location" and f["source"] == "phone" for f in pt_dossier["facts"])
    assert [f["value"] for f in wrong] == ["São Paulo, Brasil"]
