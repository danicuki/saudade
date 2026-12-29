"""The person dossier, on the invented history of test_interactions.synthetic_db()."""

import argparse
import json

from test_interactions import (
    DAY, I_ANA_FACEBOOK, I_ANA_PHONE, I_ANA_WORK, I_BETO, I_BETO_TELEGRAM, I_DORA, I_LOJA, I_ME, NOW, synthetic_db,
)

from contacts import db, dossier, feedback, paths, settings

CONTRACT_KEYS = {
    "uid", "person_id", "name", "aliases", "is_me", "is_org", "kind", "identities", "facts", "closeness", "timeline",
    "rhythm", "roles", "owner_said", "groups", "mutual", "topics", "story", "social", "reach", "merge",
}


def _facts(d, field):
    return [(f["value"], f["source"]) for f in d["facts"] if f["field"] == field]


def test_every_key_is_always_there_even_for_an_empty_person():
    con = synthetic_db()
    con.execute("INSERT INTO people(id, uid, name) VALUES (50, 'pempty0001', '')")
    d = dossier.build(con, 50, now=NOW)
    assert set(d) == CONTRACT_KEYS
    assert d["identities"] == d["facts"] == d["timeline"] == d["groups"] == d["mutual"] == d["reach"] == []
    assert d["story"] is None and d["owner_said"] is None
    assert d["rhythm"] == {"curve": [], "initiations": None, "reply_time": None}
    assert d["closeness"] == dict.fromkeys(("today", "peak", "peak_from", "peak_to", "first_day", "last_day", "days"))
    assert d["merge"] == {"evidence": None, "n_identities": 0}
    assert dossier.build(con, 12345) is None
    assert dossier.by_uid(con, "pnobody000") is None
    json.dumps(d)  # serialisable as is


def test_identities_with_sources_use_and_status():
    con = synthetic_db()
    d = dossier.by_uid(con, "pana000001", now=NOW)
    assert set(d) == CONTRACT_KEYS
    by_value = {i["value"]: i for i in d["identities"]}
    assert len(by_value) == 6 and d["merge"] == {"evidence": "card", "n_identities": 6}
    work = by_value["ana@acme.com.br"]
    assert work["sources"] == ["agenda", "gmail"]
    assert (work["n_in"], work["n_out"]) == (3, 1)       # per-address counts: not spam, bulk included
    assert work["last"] == "2026-11-15" and work["status"] == "unknown"
    phone = by_value["+5511987654321"]
    assert phone["sources"] == ["agenda", "signal", "whatsapp"]
    assert (phone["n_in"], phone["n_out"], phone["status"]) == (3, 3, "active")
    assert by_value["0000-ana"]["status"] == "unknown"       # last used two years ago
    assert d["identities"][0]["value"] == "+5511987654321"   # most recently used first


def test_an_x_account_shows_its_handle_and_what_its_public_profile_says():
    con = synthetic_db()
    con.execute("INSERT INTO people(id, uid, name) VALUES (60, 'plia000001', 'Lia Montenegro')")
    lia = db.identity_id(con, "twitter", "900")
    con.execute("INSERT INTO person_identities VALUES (60, ?)", (lia,))
    card = db.add_card(con, "twitter", "x", [("twitter", "900", "", "")], name="Lia Montenegro",
                       nickname="liamontenegro", city="Vila Exemplo")
    con.execute("INSERT INTO person_cards VALUES (60, ?)", (card,))
    con.execute("CREATE TABLE twitter_profiles (identity_id, handle, name, bio, location, website, category, seen_on)")
    con.execute("INSERT INTO twitter_profiles VALUES (?, 'liamontenegro', 'Lia', 'Faço pão e código', 'Vila Exemplo',"
                " 'lia.example', 'Baker', '2026-01-02')", (lia,))
    d = dossier.build(con, 60, now=NOW)
    assert [(i["value"], i["handle"]) for i in d["identities"]] == [("900", "liamontenegro")]
    assert _facts(d, "bio") == [("Faço pão e código", "twitter")] and _facts(d, "title") == [("Baker", "twitter")]
    assert _facts(d, "location") == [("Vila Exemplo", "twitter")]
    site = next(f for f in d["facts"] if f["field"] == "website")
    assert (site["value"], site["url"], site["when"]) == ("https://lia.example", "https://lia.example", "2026-01-02")
    way = next(r for r in d["reach"] if r["channel"] == "twitter")
    assert (way["value"], way["link"]) == ("@liamontenegro", "https://x.com/i/user/900")
    assert "handle" not in dossier.by_uid(con, "pana000001", now=NOW)["identities"][0]


def test_email_status_when_the_table_exists():
    con = synthetic_db()
    con.executescript("""
        CREATE TABLE email_status (email TEXT PRIMARY KEY, status TEXT, reason TEXT);
        INSERT INTO email_status VALUES ('ana@acme.com.br', 'active', 'respondeu há 10 dias'),
                                        ('ana.souza@gmail.com', 'dead', 'voltou: usuário inexistente');
    """)
    d = dossier.by_uid(con, "pana000001", now=NOW)
    by_value = {i["value"]: i for i in d["identities"]}
    assert by_value["ana.souza@gmail.com"]["status"] == "dead"
    assert by_value["ana@acme.com.br"]["status_reason"] == "respondeu há 10 dias"
    email = next(r for r in d["reach"] if r["channel"] == "email")
    assert email["value"] == "ana@acme.com.br" and email["link"] == "mailto:ana@acme.com.br"   # never the dead one


def test_aliases_and_facts_with_provenance():
    con = synthetic_db()
    d = dossier.by_uid(con, "pana000001", now=NOW)
    assert d["name"] == "Ana Souza" and "Ana Souza" not in d["aliases"]
    assert {"Ana S.", "Aninha", "Ana C. Souza", "Aninha Souza"} <= set(d["aliases"])
    assert d["facts"][0] == {"field": "bio", "value": "conheci na faculdade", "source": "owner",
                             "confidence": 1.0, "when": None, "url": None}
    assert ("Acme", "agenda") in _facts(d, "org") and ("Acme Corp", "linkedin") in _facts(d, "org")
    assert ("acme.com.br", "email") in _facts(d, "org")
    assert not any("gmail" in v for v, _ in _facts(d, "org"))           # free mail says nothing
    linkedin = next(f for f in d["facts"] if f["source"] == "linkedin" and f["field"] == "title")
    assert linkedin["when"] == "2026"
    assert _facts(d, "birthday") == [("1980-03-15", "agenda")]
    assert ("São Paulo, Brasil", "agenda") in _facts(d, "location")
    assert ("São Paulo, Brasil", "phone") in _facts(d, "location")
    assert _facts(d, "language")[0] == ("pt", "messages")
    assert set(_facts(d, "website")) == {("https://anasouza.com.br", "signature"),      # her name
                                         ("https://acme.com.br", "signature"),          # her mail domain
                                         ("https://www.linkedin.com/in/ana-souza", "signature")}
    # the footer link shared by unrelated senders is not hers
    domain = next(f for f in d["facts"] if f["value"] == "acme.com.br")
    assert domain["confidence"] == 0.4 and domain["when"] == "2025–2026"


def test_language_of_someone_who_writes_english():
    con = synthetic_db()
    con.execute("INSERT INTO messages(id, gm_thrid, ts, body, body_new) VALUES (20, 't20', ?, ?, ?)",
                (NOW, "Thanks, this is just what we need. I will send you the rest about the plan.",
                 "Thanks, this is just what we need. I will send you the rest about the plan."))
    con.execute("INSERT INTO message_addresses VALUES (20, 4, 'from', 'Beto Lima')")
    con.execute("INSERT INTO message_flags(message_id, from_me, is_draft, is_spam, is_bulk, n_rcpt) VALUES (20, 0, 0, 0, 0, 0)")
    d = dossier.by_uid(con, "pbeto00001", now=NOW)
    assert [v for v, _ in _facts(d, "language")] == ["en"]


def test_timeline_roles_and_closeness():
    con = synthetic_db()
    d = dossier.by_uid(con, "pana000001", now=NOW)
    assert [t["year"] for t in d["timeline"]] == [2024, 2025, 2026]
    last = d["timeline"][-1]
    assert (last["email"], last["whatsapp"], last["calls"], last["signal"], last["telegram"]) == (2, 5, 1, 0, 0)
    assert d["timeline"][0]["signal"] == 2
    assert all({"linkedin", "facebook", "twitter", "words"} <= set(t) for t in d["timeline"])
    assert last["words"] > 0
    assert d["closeness"]["today"] == 41.2 and d["closeness"]["peak_from"] == "2013-04"
    roles = [(r["tag"], r["when"], r["source"]) for r in d["roles"]]
    # The owner said "friend": that is who she is; the model's `socio` and romance guesses are dropped.
    assert roles == [("amigo", "hoje", "owner")]
    assert d["owner_said"] == {"relation": "amigo", "roles": {"amigo": "atual"}, "note": "conheci na faculdade"}
    assert d["is_org"] is False
    assert dossier.by_uid(con, "ploja00001", now=NOW)["is_org"] is True
    beto = dossier.by_uid(con, "pbeto00001", now=NOW)      # the owner said nothing: the model's tags, dated
    assert [(r["tag"], r["label"], r["when"], r["source"]) for r in beto["roles"]] == [
        ("academico", "acadêmico", "passado", "model")]


def test_owner_word_wins_over_the_model():
    con = synthetic_db()
    con.execute("UPDATE profile_overrides SET relation = NULL, roles = ? WHERE anchor = ?",
                (json.dumps({"socio": "atual", "familia": "atual"}), I_ANA_WORK))
    d = dossier.by_uid(con, "pana000001", now=NOW)
    socio = [r for r in d["roles"] if r["tag"] == "socio"]
    assert socio == [{"tag": "socio", "label": "sócio", "p": 1.0, "p_current": 1.0, "when": "hoje", "source": "owner"}]
    assert next(r for r in d["roles"] if r["tag"] == "familia")["when"] == "sempre"


def test_owner_said_has_one_shape_whatever_screen_he_used():
    con = synthetic_db()
    # The command line stores weights and its own role names; the page 'atual'/'passado' and its names.
    con.execute("UPDATE profile_overrides SET relation = 'amigo', roles = ? WHERE anchor = ?",
                (json.dumps({"amigo": 70, "conjuge_ou_namoro": 30}), I_ANA_WORK))
    d = dossier.by_uid(con, "pana000001", now=NOW)
    assert d["owner_said"]["roles"] == {"amigo": "atual", "romance": "atual"}
    assert {(r["tag"], r["when"], r["source"]) for r in d["roles"]} == {("amigo", "hoje", "owner"),
                                                                       ("romance", "hoje", "owner")}
    con.execute("UPDATE profile_overrides SET roles = ? WHERE anchor = ?",
                (json.dumps({"amigo": "atual", "romance": "passado"}), I_ANA_WORK))
    d = dossier.by_uid(con, "pana000001", now=NOW)
    assert d["owner_said"]["roles"] == {"amigo": "atual", "romance": "passado"}
    assert {r["uid"] for r in dossier.list_people(con, role="conjuge_ou_namoro")[1]} == {"pana000001"}
    assert {r["uid"] for r in dossier.list_people(con, role="romance")[1]} == {"pana000001"}
    # A verdict kept under another of her identities (after a merge) is hers too.
    con.execute("INSERT INTO profile_overrides(anchor, note) VALUES (?, 'mora perto')", (I_ANA_PHONE,))
    d = dossier.by_uid(con, "pana000001", now=NOW)
    assert d["owner_said"]["note"] == "conheci na faculdade · mora perto"
    assert ("conheci na faculdade · mora perto", "owner") in _facts(d, "bio")


def test_not_a_person_is_the_owners_call_then_the_models():
    con = synthetic_db()
    con.execute("INSERT INTO profile_overrides(anchor, relation) VALUES (?, 'organizacao')", (I_DORA,))
    assert dossier.by_uid(con, "pdora00001", now=NOW)["is_org"] is True          # no model verdict needed
    con.execute("INSERT INTO profile_overrides(anchor, relation) VALUES (?, 'amigo')", (I_LOJA,))
    assert dossier.by_uid(con, "ploja00001", now=NOW)["is_org"] is False         # the owner overrides the model
    con.execute("UPDATE profile_overrides SET relation = 'nao_pessoa', roles = ? WHERE anchor = ?",
                (json.dumps({"nao_pessoa": "atual"}), I_LOJA))
    assert dossier.by_uid(con, "ploja00001", now=NOW)["is_org"] is True
    con.execute("DELETE FROM profile_overrides WHERE anchor = ?", (I_LOJA,))
    assert dossier.by_uid(con, "ploja00001", now=NOW)["is_org"] is True          # the model's verdict, again


def test_model_roles_come_from_the_latest_run_only():
    con = synthetic_db()
    # Beto was tagged again after a merge, under his other identity: no longer academic.
    con.execute("INSERT INTO person_tags VALUES (?, 'academico', 0.3, NULL, 'test', 'h2', 5)", (I_BETO_TELEGRAM,))
    assert dossier.by_uid(con, "pbeto00001", now=NOW)["roles"] == []
    assert dossier.list_people(con, role="academico") == (0, [])


def test_story_with_an_unsupported_claim_says_so():
    con = synthetic_db()
    from contacts import story

    story.ensure_schema(con)
    con.execute("INSERT INTO person_story(uid, text, model, input_hash, created_at, flags)"
                " VALUES ('pana000001', 'Ela é sua sócia.', 'gemma', 'h', ?, ?)",
                (NOW, json.dumps(["sem_prova:socio", "curto:4"])))
    d = dossier.by_uid(con, "pana000001", now=NOW)
    assert d["story"]["unsupported"] == ["socio"] and d["story"]["text"] == "Ela é sua sócia."
    import io
    from contextlib import redirect_stdout

    out = io.StringIO()
    with redirect_stdout(out):
        dossier.print_dossier(d)
    assert "[revisar: a história afirma sem prova nos dados: socio]" in out.getvalue()


def test_groups_mutual_social():
    con = synthetic_db()
    d = dossier.by_uid(con, "pana000001", now=NOW)
    assert [(g["source"], g["title"], g["n_members"]) for g in d["groups"]] == [
        ("whatsapp", "Turma", 2), ("signal", "Família", 2)]       # most recent first
    assert d["groups"][0]["last"] == "2026-11-18"
    assert [(m["uid"], m["n_shared"]) for m in d["mutual"]] == [
        ("pcarla0001", 2), ("pbeto00001", 1), ("pdora00001", 1)]   # two groups; one mail thread each
    assert d["mutual"][0]["name"] == "Carla Dias"
    assert d["social"] == [{"source": "facebook", "kind": "like", "n": 2, "first": "2026-01-24"},
                           {"source": "facebook", "kind": "friend", "n": 1, "first": "2013-03-13"}]


def test_reach_ranks_channels_by_recency_and_validity():
    con = synthetic_db()
    d = dossier.by_uid(con, "pana000001", now=NOW)
    reach = {r["channel"]: r for r in d["reach"]}
    assert d["reach"][0]["channel"] == "whatsapp"
    assert reach["whatsapp"]["link"] == "https://wa.me/5511987654321"
    assert reach["signal"]["link"] == "https://signal.me/#p/+5511987654321"
    assert reach["signal"]["score"] < reach["whatsapp"]["score"]            # unused for two years
    assert reach["email"]["value"] == "ana@acme.com.br"     # both last used the same day; the busier one
    assert reach["linkedin"]["link"] == "https://www.linkedin.com/in/ana-souza"
    assert reach["facebook"]["link"] is None   # a name leads to no one person: no link
    assert reach["phone"]["link"].startswith("tel:+")   # the phone itself is always a way in
    assert reach["facebook"]["score"] < reach["linkedin"]["score"] < reach["email"]["score"]
    assert all(0 <= r["score"] <= 1 and r["why"] for r in d["reach"])
    beto = dossier.by_uid(con, "pbeto00001", now=NOW)
    assert next(r for r in beto["reach"] if r["channel"] == "telegram")["link"] == "tg://user?id=777"


def test_an_address_of_a_preferred_provider_is_the_one_shown_to_write_to(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "CONFIG", tmp_path / "config.json")
    con = synthetic_db()
    person = 70
    con.execute("INSERT INTO people(id, uid, name) VALUES (?, 'pteo000001', 'Teo Brasão')", (person,))
    addresses = ("teo@oficina.example", "teo@correio.example", "teo@caixa.example")
    for address in addresses:
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (person, db.identity_id(con, "email", address)))
    con.execute("CREATE TABLE IF NOT EXISTS email_status (email TEXT PRIMARY KEY, status TEXT, rule TEXT, reason TEXT,"
                " last_inbound INTEGER, last_outbound INTEGER, last_bounce INTEGER, checked_at INTEGER)")

    def judge(**rules):
        for name, (status, rule) in rules.items():
            con.execute("INSERT OR REPLACE INTO email_status(email, status, rule, reason) VALUES (?, ?, ?, '')",
                        (f"teo@{name}.example", status, rule))

    def shown():
        return next(r for r in dossier.build(con, person, now=NOW)["reach"] if r["channel"] == "email")

    judge(oficina=("active", "inbound"), correio=("stale", "superseded"), caixa=("unknown", "old"))
    by_evidence = shown()
    assert by_evidence["value"] == "teo@oficina.example"          # no preference: the best evidence
    settings.save({"preferred_email_domains": ["correio.example"]})
    assert shown()["value"] == "teo@correio.example"              # writes from elsewhere, still receives
    assert shown()["score"] == by_evidence["score"]               # e-mail keeps its place among the channels
    for rule in ("full", "purge"):                                # nobody reads it any more: does not move up
        judge(correio=("stale", rule))
        assert shown()["value"] == "teo@oficina.example"
    judge(correio=("dead", "bounce"))
    assert shown()["value"] == "teo@oficina.example"
    judge(correio=("valid", "ok"))
    con.execute("CREATE TABLE IF NOT EXISTS email_owner (email TEXT PRIMARY KEY, verdict TEXT, at INTEGER)")
    con.execute("INSERT INTO email_owner(email, verdict) VALUES ('teo@caixa.example', 'ok')")
    assert shown()["value"] == "teo@caixa.example"                # the user's own word beats the provider


def test_reach_never_offers_what_the_owner_blocked():
    con = synthetic_db()
    con.executescript(f"CREATE TABLE do_not_contact (identity_id INTEGER PRIMARY KEY, reason TEXT);"
                      f"INSERT INTO do_not_contact VALUES ({I_ANA_PHONE}, 'pediu');")
    reach = {r["channel"]: r for r in dossier.by_uid(con, "pana000001", now=NOW)["reach"]}
    assert "whatsapp" not in reach
    assert reach["signal"]["link"] is None       # Signal itself is fine, but not through the blocked number


def test_optional_tables_from_other_steps():
    con = synthetic_db()
    con.executescript("""
        CREATE TABLE topic_clusters (id INTEGER PRIMARY KEY, label TEXT, is_noise INTEGER);
        CREATE TABLE person_topics (uid TEXT, cluster_id INTEGER, share REAL);
        CREATE TABLE person_story (uid TEXT PRIMARY KEY, text TEXT, model TEXT, created_at INTEGER);
        INSERT INTO topic_clusters VALUES (1, 'inteligência artificial', 0), (2, 'vinho', NULL),
                                          (3, NULL, NULL), (4, 'saudações', 1);
        INSERT INTO person_topics VALUES ('pana000001', 2, 0.2), ('pana000001', 1, 0.5),
                                         ('pana000001', 3, 0.6), ('pana000001', 4, 0.9);
    """)
    con.execute("INSERT INTO person_story VALUES ('pana000001', 'Amigos desde a faculdade.', 'gemma', ?)", (NOW,))
    d = dossier.by_uid(con, "pana000001", now=NOW)
    assert d["topics"] == [{"label": "inteligência artificial", "share": 0.5}, {"label": "vinho", "share": 0.2}]
    assert d["story"] == {
        "text": "Amigos desde a faculdade.", "model": "gemma", "updated": "2026-11-20",
        "unsupported": [], "lang": "pt", "target_lang": "pt", "other_language": False,
        "rewrite": False, "fallback_from": None, "notice": None, "fallback_notice": None,
    }
    with dossier.i18n.using("en"):
        en_story = dossier.by_uid(con, "pana000001", now=NOW)["story"]
        assert en_story["lang"] == "pt" and en_story["target_lang"] == "en"
        assert en_story["other_language"] is True and en_story["rewrite"] is True
        assert dossier.i18n.render(en_story["notice"]) == "Story in Portuguese — rewrite in English"
    # A table shaped differently than expected is ignored, not fatal.
    con.executescript("DROP TABLE person_story; CREATE TABLE person_story (uid TEXT, body TEXT);")
    assert dossier.by_uid(con, "pana000001", now=NOW)["story"] is None


def test_people_list_filters_and_pages():
    con = synthetic_db()
    total, rows = dossier.list_people(con)
    assert total == 5 and rows[0]["uid"] == "pana000001" and rows[1]["uid"] == "pbeto00001"
    ana = rows[0]
    assert ana["channels"][0] == "whatsapp" and set(ana["channels"]) == {"whatsapp", "email", "signal"}
    assert [r["tag"] for r in ana["roles"]] == ["amigo"]
    assert ana["email_status"] == "unknown" and ana["is_org"] is False and ana["today"] == 41.2
    assert dossier.list_people(con, q="SOUZA")[0] == 1
    assert dossier.list_people(con, q="lima.dev")[1][0]["uid"] == "pbeto00001"   # by address too
    assert {r["uid"] for r in dossier.list_people(con, q="+5521")[1]} == {"pcarla0001"}   # by number
    assert dossier.list_people(con, role="socio") == (0, [])       # a model guess the owner's word replaced
    assert dossier.list_people(con, role="romance") == (0, [])
    assert {r["uid"] for r in dossier.list_people(con, role="amigo")[1]} == {"pana000001"}
    assert {r["uid"] for r in dossier.list_people(con, role="academico")[1]} == {"pbeto00001"}
    assert {r["uid"] for r in dossier.list_people(con, channel="telegram")[1]} == {"pbeto00001"}
    assert {r["uid"] for r in dossier.list_people(con, circle="proximos")[1]} == {"pana000001"}
    assert {r["uid"] for r in dossier.list_people(con, circle="passado")[1]} == {"pbeto00001"}
    total, page = dossier.list_people(con, sort="name", limit=2, offset=2)
    assert total == 5 and [r["name"] for r in page] == ["Carla Dias", "Dora"]
    assert next(r for r in dossier.list_people(con, q="loja")[1])["is_org"] is True


def test_command_prints_one_dossier(capsys, monkeypatch):
    con = synthetic_db()
    monkeypatch.setattr(dossier.db, "connect", lambda: con)
    sub = argparse.ArgumentParser().add_subparsers(dest="cmd")
    assert dossier.register(sub) == ["dossier"]
    dossier.run(argparse.Namespace(cmd="dossier", name="pana000001", json=True, pick=None))
    assert json.loads(capsys.readouterr().out)["uid"] == "pana000001"


def test_text_rendering_has_every_section():
    con = synthetic_db()
    d = dossier.by_uid(con, "pana000001", now=NOW)
    import io
    from contextlib import redirect_stdout

    out = io.StringIO()
    with redirect_stdout(out):
        dossier.print_dossier(d)
    text = out.getvalue()
    for heading in ("Fatos:", "Contatos:", "Como falar agora:", "Ano a ano:", "Grupos em comum", "Pessoas em comum"):
        assert heading in text


def test_link_cleaning():
    clean = dossier._clean_url
    assert clean("http://www.Example.com.br/") == "http://example.com.br"
    assert clean("www.example.com/about).") == "https://example.com/about"
    assert clean("https://example.com/a/b/c") is None                        # deep link: content
    assert clean("https://example.com/?utm_source=x") is None                # tracking
    assert clean("https://github.com/someone/repo") is None
    assert clean("github.com/someone") == "https://github.com/someone"
    assert clean("https://twitter.com/someone") == "https://x.com/someone"
    assert clean("https://br.linkedin.com/in/Some-One/") == "https://www.linkedin.com/in/some-one"
    assert clean("http://www.hotmail.com") is None and clean("https://www.avast.com") is None


# --- the owner's rules and corrections, and what the dossier shows first ------------------


def test_blocked_or_muted_on_an_app_offers_no_way_in():
    """The owner's rule: whoever he blocked or muted (Twitter today; any app once imported) is
    "do not contact". The dossier offers no channel at all, as with his own mark."""
    con = synthetic_db()
    assert dossier.by_uid(con, "pana000001", now=NOW)["reach"]
    con.execute("INSERT INTO social_events(source, kind, ts, identity_id, direction, automated)"
                " VALUES ('twitter', 'mute', ?, ?, 'out', 0)", (NOW - DAY, I_ANA_FACEBOOK))
    d = dossier.by_uid(con, "pana000001", now=NOW)
    assert d["reach"] == []
    assert {"source": "twitter", "kind": "mute", "n": 1, "first": "2026-11-19"} in d["social"]
    assert dossier.by_uid(con, "pbeto00001", now=NOW)["reach"]       # nobody else is touched


def test_a_shared_number_chat_counts_for_one_person_only():
    """A chat on a number two people hold (a family landline) is the one person's whose
    messenger card carries it (interactions.chat_pairs): the other holder's dossier shows
    neither its use nor its lines."""
    con = synthetic_db()
    con.execute("INSERT INTO people(id, uid, name, is_me, merged_by) VALUES (7, 'pmae000001', 'Mãe da Ana', 0, NULL)")
    con.execute("INSERT INTO person_identities VALUES (7, ?)", (I_ANA_PHONE,))
    mother = dossier.build(con, 7, now=NOW)
    phone = next(i for i in mother["identities"] if i["kind"] == "phone")
    assert (phone["n_in"], phone["n_out"], phone["status"]) == (0, 0, "unknown")
    row = con.execute("SELECT id, uid, name, is_me, merged_by FROM people WHERE id = 7").fetchone()
    assert dossier._Person(con, row, NOW)._their_chat_lines() == []
    ana = {i["value"]: i for i in dossier.by_uid(con, "pana000001", now=NOW)["identities"]}
    assert (ana["+5511987654321"]["n_in"], ana["+5511987654321"]["n_out"]) == (3, 3)   # still hers


def test_people_in_common_leave_out_audiences_companies_and_the_owner():
    con = synthetic_db()
    # A WhatsApp group of 40: its members share an audience with Ana, not a circle.
    con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (6, 'whatsapp', NULL, 'Condomínio', 1)")
    con.execute("INSERT INTO chat_members VALUES (6, ?)", (I_ANA_PHONE,))
    for n in range(40):
        iid, pid = 100 + n, 100 + n
        con.execute("INSERT INTO identities VALUES (?, 'phone', ?)", (iid, f"+55119000000{n:02d}"))
        con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, 0)", (pid, f"pviz{n:06d}", f"Vizinho {n}"))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
        con.execute("INSERT INTO chat_members VALUES (6, ?)", (iid,))
    con.execute("INSERT INTO closeness(person_id, today, peak) VALUES (100, 90.0, 90.0)")   # close, yet only the big group
    # Someone close today, in one small group with her: ahead of Carla, who shares two.
    con.execute("INSERT INTO identities VALUES (60, 'phone', '+5511911112222')")
    con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (60, 'pedu000001', 'Edu Bragadin', 0)")
    con.execute("INSERT INTO person_identities VALUES (60, 60)")
    con.execute("INSERT INTO chat_members VALUES (5, 60)")
    con.execute("INSERT INTO closeness(person_id, today, peak) VALUES (60, 80.0, 80.0)")
    # The owner's own address sits in another person too (a phantom): never "in common".
    con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (61, 'pfant00001', 'Outro Nome', 0)")
    con.execute("INSERT INTO person_identities VALUES (61, ?)", (I_ME,))
    con.execute("INSERT INTO chat_members VALUES (3, ?)", (I_ME,))
    d = dossier.by_uid(con, "pana000001", now=NOW)
    assert [(m["uid"], m["n_shared"]) for m in d["mutual"]] == [
        ("pedu000001", 1), ("pcarla0001", 2), ("pbeto00001", 1), ("pdora00001", 1)]
    assert d["mutual"][0]["today"] == 80.0 and d["mutual"][1]["today"] is None
    # Companies (the model's verdict) and people out of contact are not listed either.
    con.execute("INSERT INTO person_org VALUES (?, 0.9, 'test', 0)", (I_DORA,))
    con.executescript(f"CREATE TABLE do_not_contact (identity_id INTEGER PRIMARY KEY, reason TEXT);"
                      f"INSERT INTO do_not_contact VALUES ({I_BETO}, 'pediu');")
    assert [m["uid"] for m in dossier.by_uid(con, "pana000001", now=NOW)["mutual"]] == ["pedu000001", "pcarla0001"]
    # The owner says Dora is a person: his word wins over the model's.
    con.execute("INSERT INTO profile_overrides(anchor, relation) VALUES (?, 'amigo')", (I_DORA,))
    assert "pdora00001" in [m["uid"] for m in dossier.by_uid(con, "pana000001", now=NOW)["mutual"]]


def test_a_fact_the_owner_marked_wrong_leaves_the_dossier():
    con = synthetic_db()
    d = dossier.by_uid(con, "pana000001", now=NOW)
    birthday = next(f for f in d["facts"] if f["field"] == "birthday")
    feedback.set_verdict(con, "pana000001", "fact", feedback.fact_ref(birthday), "errado")
    wrong = []
    d = dossier.build(con, 2, now=NOW, wrong=wrong)
    assert not any(f["field"] == "birthday" for f in d["facts"]) and wrong == [birthday]
    assert "1980" not in json.dumps(con.execute("SELECT * FROM owner_feedback").fetchall())   # a hash, not the value
    feedback.set_verdict(con, "pana000001", "fact", feedback.fact_ref(birthday), "ok")
    assert birthday in dossier.by_uid(con, "pana000001", now=NOW)["facts"]
    # A verdict kept under a uid a merge absorbed is still this person's.
    con.executescript("CREATE TABLE uid_alias (old_uid TEXT PRIMARY KEY, uid TEXT NOT NULL);"
                      "INSERT INTO uid_alias VALUES ('pantiga001', 'pana000001');")
    con.execute("DELETE FROM owner_feedback")
    con.execute("INSERT INTO owner_feedback VALUES ('pantiga001', 'fact', ?, 'errado', 1)", (feedback.fact_ref(birthday),))
    assert birthday not in dossier.by_uid(con, "pana000001", now=NOW)["facts"]


def test_todays_job_comes_first_and_carries_its_link():
    """An undated address-book card (OldCo) does not beat this year's LinkedIn export; a fact
    read from a web page keeps the link it was read from."""
    con = synthetic_db()
    con.executemany("INSERT INTO cards(id, origin, source, name, org, title) VALUES (?, ?, ?, 'Beto Lima', ?, ?)",
                    [(20, "agenda", "contacts.vcf", "OldCo", "CTO"),
                     (21, "linkedin", "Basic_LinkedInDataExport_11-20-2026.zip", "NewCo", "CTO")])
    con.executemany("INSERT INTO person_cards VALUES (3, ?)", [(20,), (21,)])
    from contacts import enrich

    enrich.ensure_schema(con)
    con.execute("INSERT INTO person_enrichment VALUES ('pbeto00001', 'website', 'website', 'Beto Lima - blog',"
                " 'https://blog.lima.dev/', ?)", (NOW,))
    d = dossier.by_uid(con, "pbeto00001", now=NOW)
    org = [(f["value"], f["source"]) for f in d["facts"] if f["field"] == "org"]
    title = [(f["value"], f["source"]) for f in d["facts"] if f["field"] == "title"]
    assert org[0] == ("NewCo", "linkedin") and title[0] == ("CTO", "linkedin")   # one source for the header
    assert ("OldCo", "agenda") in org
    site = next(f for f in d["facts"] if f["source"] == "website")
    assert site["url"] == "https://blog.lima.dev/" and site["value"] == "Beto Lima - blog"
    # Of two company domains, the one used lately comes first.
    con.execute("INSERT INTO identities VALUES (70, 'email', 'beto@novaempresa.com.br')")
    con.execute("INSERT INTO person_identities VALUES (3, 70)")
    con.execute("INSERT INTO addresses VALUES (70, 'beto@novaempresa.com.br', 'novaempresa.com.br')")
    con.execute("INSERT INTO messages(id, gm_thrid, ts, body, body_new) VALUES (70, 't70', ?, 'oi', 'oi')", (NOW - 20 * DAY,))
    con.execute("INSERT INTO message_addresses VALUES (70, 70, 'from', 'Beto Lima')")
    con.execute("INSERT INTO message_flags(message_id, from_me, is_draft, is_spam, is_bulk, n_rcpt) VALUES (70, 0, 0, 0, 0, 1)")
    con.execute("DELETE FROM person_cards WHERE card_id IN (20, 21)")
    from contacts import identity

    identity._derive(con)
    domains = [f["value"] for f in dossier.by_uid(con, "pbeto00001", now=NOW)["facts"] if f["source"] == "email"]
    assert domains == ["novaempresa.com.br", "lima.dev"]


def test_shared_groups_add_the_email_lists_the_person_wrote_to():
    from test_interactions import ANA_WORK, ME, _mail
    con = synthetic_db()
    con.execute("INSERT INTO addresses VALUES (50, 'turma-l@lista.example', 'lista.example')")
    con.execute("CREATE TABLE email_lists (address_id INTEGER PRIMARY KEY, email TEXT, why TEXT)")
    con.execute("INSERT INTO email_lists VALUES (50, 'turma-l@lista.example', 'nome de lista')")
    _mail(con, 40, NOW - 20 * DAY, ANA_WORK, to=[50], cc=[ME], body="Oi, turma")
    _mail(con, 41, NOW - 900 * DAY, ANA_WORK, to=[50], body="Primeira mensagem")
    con.execute("INSERT INTO message_flags(message_id, from_me, is_spam, is_bulk, n_rcpt) VALUES (40, 0, 0, 0, 2), (41, 0, 0, 0, 1)")
    groups = dossier.shared_groups(con, 2)
    assert [(g["source"], g["title"]) for g in groups] == [
        ("whatsapp", "Turma"), ("list", "turma-l@lista.example"), ("signal", "Família")]   # most recent first
    lst = groups[1]
    assert lst["n_messages"] == 2 and lst["n_members"] is None and lst["first"] < lst["last"]
    assert dossier.shared_groups(con, 3) == [] and dossier.shared_groups(con, 999) == []
    assert dossier.by_uid(con, "pana000001", now=NOW)["groups"] == [g for g in groups if g["source"] != "list"]


def test_telegram_username_and_url_encoding_in_reach_links():
    con = synthetic_db()
    # Non-numeric Telegram handle becomes https://t.me/<handle>; special chars are URL-encoded.
    con.execute("UPDATE identities SET value = '@beto_dev' WHERE id = ?", (I_BETO_TELEGRAM,))
    con.execute("INSERT INTO identities VALUES (80, 'linkedin', 'beto?ref=1&x=2')")
    con.execute("INSERT INTO identities VALUES (81, 'twitter', '@beto/handle')")
    con.execute("INSERT INTO identities VALUES (82, 'email', 'beto?subj=x@lima.dev')")
    con.executemany("INSERT INTO person_identities VALUES (3, ?)", [(80,), (81,), (82,)])
    con.execute("DELETE FROM person_identities WHERE person_id = 3 AND identity_id = ?", (I_BETO,))
    d = dossier.by_uid(con, "pbeto00001", now=NOW)
    reach = {r["channel"]: r for r in d["reach"]}
    assert reach["telegram"]["link"] == "https://t.me/beto_dev"
    assert reach["linkedin"]["link"] == "https://www.linkedin.com/in/beto%3Fref%3D1%26x%3D2"
    assert reach["twitter"]["link"] == "https://x.com/beto%2Fhandle"
    assert reach["email"]["link"] == "mailto:beto%3Fsubj%3Dx@lima.dev"


def test_rhythm_curve_initiations_and_reply_time():
    """The curve is closeness's own yearly series and ends at today's score; 2-year initiations
    respect email threads and 6-hour chat gaps; reply time is a median per side, dated."""
    from datetime import datetime, timezone
    from contacts import closeness, interactions

    con = synthetic_db()
    interactions.ensure(con)
    # A ranking built before this version stored no scale: no curve rather than a guessed one.
    assert dossier.by_uid(con, "pana000001", now=NOW)["rhythm"]["curve"] == []
    con.execute("UPDATE people SET n_out = 1, n_in_personal = 1, chat_in = 1, chat_out = 1 WHERE id IN (2, 3)")
    closeness.build(con, today=datetime.fromtimestamp(NOW, timezone.utc).date())
    d = dossier.by_uid(con, "pana000001", now=NOW)
    r = d["rhythm"]
    # Ana's first contact is in 2024 (Signal, 800 days ago); the curve reaches this year at today's score.
    assert [p["year"] for p in r["curve"]] == [2024, 2025, 2026]
    assert r["curve"][-1]["score"] == d["closeness"]["today"]
    assert r["curve"] == closeness.yearly(con, d["person_id"])
    assert all(0 <= p["score"] <= 100 for p in r["curve"])
    # In synthetic_db: within 2y, Ana starts 2 emails + 3 WhatsApp days (them=5); owner starts 1 email (me=1).
    # Signal messages at NOW - 800d are outside the 2-year window.
    assert r["initiations"] == {
        "me": 1, "them": 5, "total": 6,
        "pct_me": round(1 / 6, 3), "pct_them": round(5 / 6, 3), "window_years": 2,
    }
    # The owner has only 2 recent replies (WhatsApp, 60 s), so the old Signal one (2024) counts too:
    # 3 replies, median 60 s, and the figure is dated 2024-2026 instead of "2 anos".
    # Ana flipped out->in once (WhatsApp NOW-2d+60 out -> NOW-1d in = 86340 s).
    assert r["reply_time"] == {"me_sec": 60, "them_sec": DAY - 60, "me_n": 3, "them_n": 1,
                               "window_years": None, "from_year": 2024, "to_year": 2026}


def test_rhythm_edge_cases_threads_gaps_windows_and_missing_tables():
    """Email thread continuation from >2y ago, chat <6h burst vs >=6h start, dt > 7d ignored,
    2-year reply preference when >= 3 replies, no curve for whoever the ranking leaves out, and
    missing interactions."""
    from datetime import datetime, timezone
    from contacts import interactions

    con = synthetic_db()
    interactions.ensure(con)
    # Create a dedicated person (pid=80) and inject controlled interactions directly.
    con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (80, 'prhythm001', 'Clara Nunes', 0)")
    con.execute("INSERT INTO identities VALUES (90, 'phone', '+5511977778888')")
    con.execute("INSERT INTO person_identities VALUES (80, 90)")
    con.execute("DELETE FROM interactions WHERE person_id = 80")

    def add_row(ts, channel, direction, chars=120, thread_ref=None, kind="text"):
        day = datetime.fromtimestamp(ts, timezone.utc).date().isoformat()
        con.execute(
            "INSERT INTO interactions VALUES (80, ?, ?, ?, ?, ?, ?, ?)",
            (ts, day, channel, direction, chars, thread_ref, kind),
        )

    # Old email thread started >2y ago, replied inside 2y: continuation does NOT count as a 2y initiation.
    add_row(NOW - 800 * DAY, "email", "in", 120, "email:old1")
    add_row(NOW - 100 * DAY, "email", "out", 120, "email:old1")  # >7d reply, ignored for reply_time too
    # New email thread inside 2y with fast reply from them (1200s = 20m) and second email by them (ignored).
    add_row(NOW - 50 * DAY, "email", "out", 120, "email:new1")
    add_row(NOW - 50 * DAY + 1200, "email", "in", 120, "email:new1")
    add_row(NOW - 50 * DAY + 1500, "email", "in", 120, "email:new1")
    # Chat burst (<6h apart = 1 initiation by them), plus 3 fast recent replies by me (300s, 600s, 900s)
    # vs 1 very slow old reply by me (3 days) -> recent 3 replies win (median = 600s).
    add_row(NOW - 900 * DAY, "whatsapp", "in", 100, "chat:99")
    add_row(NOW - 900 * DAY + 3 * DAY, "whatsapp", "out", 100, "chat:99")
    base = NOW - 10 * DAY
    add_row(base, "whatsapp", "in", 100, "chat:99")
    add_row(base + 300, "whatsapp", "out", 100, "chat:99")       # me reply #1: 300s
    add_row(base + 1000, "whatsapp", "in", 100, "chat:99")      # <6h: same convo; them reply #2: 700s
    add_row(base + 1600, "whatsapp", "out", 100, "chat:99")     # me reply #2: 600s
    add_row(base + 7 * 3600, "whatsapp", "in", 100, "chat:99")  # 7h after base, 23600s after the last: new convo by them
    add_row(base + 7 * 3600 + 900, "whatsapp", "out", 100, "chat:99")  # me reply #3: 900s
    con.commit()

    # Use _Person directly without triggering interactions.ensure() which would rebuild from chat_messages.
    row = con.execute("SELECT id, uid, name, is_me, merged_by FROM people WHERE id = 80").fetchone()
    r = dossier._Person(con, row, NOW).rhythm()
    # Initiations in 2y: email:new1 (out), whatsapp@base (in), whatsapp@base+7h (in) -> me=1, them=2.
    assert r["initiations"] == {"me": 1, "them": 2, "total": 3, "pct_me": 0.333, "pct_them": 0.667, "window_years": 2}
    # Owner has 3 recent replies (300, 600, 900) -> median 600s (old 3d reply ignored because >=3 recent).
    # Them: email:new1 (1200s), whatsapp@base+1000 (700s), whatsapp@base+7h (23600s) -> median 1200s.
    # Both sides from the last 2 years: the figure says "2 anos".
    assert r["reply_time"] == {"me_sec": 600, "them_sec": 1200, "me_n": 3, "them_n": 3,
                               "window_years": 2, "from_year": 2026, "to_year": 2026}
    # Not in the closeness ranking (no row): no curve on an invented scale.
    assert r["curve"] == []

    # One-sided reply data: only the owner's side.
    con.execute("DELETE FROM interactions WHERE person_id = 80")
    add_row(NOW - 2 * DAY, "whatsapp", "in", 100, "chat:99")
    add_row(NOW - 2 * DAY + 120, "whatsapp", "out", 100, "chat:99")
    r_one = dossier._Person(con, row, NOW).rhythm()
    assert r_one["reply_time"] == {"me_sec": 120, "them_sec": None, "me_n": 1, "them_n": 0,
                                   "window_years": 2, "from_year": 2026, "to_year": 2026}

    # Missing closeness and interactions tables degrade safely.
    con.execute("DROP TABLE closeness")
    assert dossier._Person(con, row, NOW, tables={"interactions"}).rhythm()["curve"] == []
    con.execute("DROP TABLE interactions")
    assert dossier._Person(con, row, NOW).rhythm() == {"curve": [], "initiations": None, "reply_time": None}


def test_dossier_includes_gender_fact_with_provenance_and_likely_flag():
    import io
    from contextlib import redirect_stdout
    from contacts import gender, kinds

    con = synthetic_db()
    try:
        # Add an invented name not in the embedded table so it resolves via name_ending (sure=False)
        con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (88, 'pzorblax1', 'Zorblaxina Exemplo', 0, 'pessoa')")
        zid = db.identity_id(con, "email", "zorblaxina@exemplo.example")
        con.execute("INSERT INTO person_identities VALUES (88, ?)", (zid,))
        kinds.apply(con)
        con.commit()
        gender.build(con, quiet=True)

        d_ana = dossier.by_uid(con, "pana000001", now=NOW)
        g_ana = next(f for f in d_ana["facts"] if f["field"] == "gender")
        assert g_ana["value"] == "f" and g_ana["source"] == "name" and g_ana["sure"] is True

        d_zor = dossier.by_uid(con, "pzorblax1", now=NOW)
        g_zor = next(f for f in d_zor["facts"] if f["field"] == "gender")
        assert g_zor["value"] == "f" and g_zor["source"] == "name_ending" and g_zor["sure"] is False

        buf = io.StringIO()
        with redirect_stdout(buf):
            dossier.print_dossier(d_zor)
        assert "gender: mulher (provável)  (name_ending," in buf.getvalue()

        # Organisations and owner never carry a gender fact
        d_org = dossier.by_uid(con, "ploja00001", now=NOW)
        assert not [f for f in d_org["facts"] if f["field"] == "gender"]
        d_me = dossier.build(con, 1, now=NOW)
        assert not [f for f in d_me["facts"] if f["field"] == "gender"]

        # Turning off `estimate_gender` hides the gender fact immediately
        settings.save({"estimate_gender": False})
        try:
            assert not [f for f in dossier.by_uid(con, "pana000001", now=NOW)["facts"] if f["field"] == "gender"]
        finally:
            settings.save({"estimate_gender": True})
    finally:
        con.close()
