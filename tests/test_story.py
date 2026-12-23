"""Relationship stories on a synthetic archive: invented people and messages only.
The model is replaced by a stand-in; nothing here reads real data or calls Ollama."""

import json
import sqlite3
from datetime import datetime, timezone

import pytest

from contacts import classify, db, evaluate, i18n, interactions, ollama, owner, settings, story, story_notes, topics


@pytest.fixture(autouse=True)
def _no_real_ollama(monkeypatch):
    """Never touch a real local model in tests; default sentence check approves unless overridden."""
    import urllib.request

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("teste tentou chamar Ollama real")),
    )
    monkeypatch.setattr(evaluate, "noul", lambda *a, **k: 0.95)


def ts(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp())


# Three cases like the ones the owner found wrong in earlier attempts.
PEOPLE = {
    2: ("Ana Lima", "ana@example.com", [  # a friend who writes affectionately
        ("2010-03-02", 0, "Oi querida! Saudades, te amo amiga. Vamos jantar sábado com a turma da faculdade?"),
        ("2010-03-03", 1, "Bora! Levo o vinho. Beijos"),
        ("2016-07-10", 0, "Mandei o capítulo do nosso livro sobre educação pública, me diz o que achou"),
        ("2024-05-20", 1, "Ana, li teu artigo sobre escolas públicas, muito bom. Vamos tomar um café?"),
        ("2025-09-01", 0, "Querida, o café de ontem foi ótimo. Beijos, até a próxima"),
    ]),
    3: ("Paulo Souza", "paulo@example.com", [  # the owner's father
        ("2008-01-10", 0, "Filho, sua mãe pediu para você ligar no domingo. Abraço do pai"),
        ("2012-06-15", 1, "Oi pai, chego em Campinas na sexta para o aniversário da vó"),
        ("2023-12-24", 0, "Feliz Natal, filho. Estamos com saudades, venha nos visitar"),
        ("2025-11-02", 1, "Pai, vou passar aí no feriado, combinado?"),
    ]),
    4: ("Carla Dias", "carla@example.com", [  # ex-girlfriend, twenty years ago
        ("2003-04-01", 0, "Meu amor, adorei o fim de semana em Paraty. Te amo"),
        ("2004-08-12", 1, "Saudades de você, minha linda. Nosso namoro é a melhor coisa deste ano"),
        ("2005-11-30", 0, "Acho melhor terminarmos. Desejo tudo de bom para você"),
        ("2020-02-10", 1, "Feliz aniversário, Carla! Tudo de bom"),
    ]),
}


def archive(con: sqlite3.Connection) -> None:
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.REGISTRY_SCHEMA + db.PEOPLE_SCHEMA + db.RAW_SCHEMA
                      + db.CARD_SCHEMA + classify.PROFILE_SCHEMA + """
        CREATE TABLE message_flags (message_id INTEGER, from_me, is_sent, is_draft, is_spam, is_trash, is_chat,
                                    is_bulk, n_rcpt);
        CREATE TABLE closeness (person_id INTEGER PRIMARY KEY, today REAL, peak REAL, peak_from TEXT, peak_to TEXT,
                                first_day TEXT, last_day TEXT, days INTEGER);
        CREATE TABLE person_tags (anchor INTEGER, tag TEXT, p REAL, p_current REAL, model TEXT, input_hash TEXT,
                                  created_at INTEGER, PRIMARY KEY (anchor, tag));
        INSERT INTO people(id, uid, name, is_me) VALUES (1, 'pme', 'Eu Mesmo', 1);
        INSERT INTO addresses(id, email, domain) VALUES (1, 'eu@example.com', 'example.com');
        INSERT INTO identities(id, kind, value) VALUES (1, 'email', 'eu@example.com');
        INSERT INTO person_identities VALUES (1, 1);
    """)
    mid = 0
    for pid, (name, email, messages) in PEOPLE.items():
        con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, 0)", (pid, f"p{pid}", name))
        con.execute("INSERT INTO addresses(id, email, domain) VALUES (?, ?, 'example.com')", (pid, email))
        con.execute("INSERT INTO identities(id, kind, value) VALUES (?, 'email', ?)", (pid, email))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, pid))
        for day, from_me, text in messages:
            mid += 1
            con.execute("INSERT INTO messages(id, ts, subject, body_new) VALUES (?, ?, '', ?)", (mid, ts(day), text))
            con.execute("INSERT INTO message_flags VALUES (?, ?, ?, 0, 0, 0, 0, 0, 1)", (mid, from_me, from_me))
            con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', NULL)", (mid, 1 if from_me else pid))
            con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', NULL)", (mid, pid if from_me else 1))
        days = [m[0] for m in messages]
        con.execute("INSERT INTO closeness VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (pid, {2: 35, 3: 40, 4: 2}[pid], {2: 50, 3: 45, 4: 60}[pid], days[0][:7], days[1][:7],
                     days[0], days[-1], len(days)))
    con.execute("INSERT INTO cards(id, origin, source, name, org, title, city) VALUES"
                " (1, 'linkedin', 'x', 'Ana Lima', 'Universidade Exemplo', 'Professora', NULL)")
    con.execute("INSERT INTO person_cards VALUES (2, 1)")
    tags = [(2, "romance", 0.55, 0.5), (2, "academico", 0.62, 0.3), (2, "familia", 0.05, None),
            (3, "familia", 0.97, 1.0), (3, "socio", 0.04, None),
            (4, "romance", 0.95, 0.04), (4, "familia", 0.02, None)]
    con.executemany("INSERT INTO person_tags VALUES (?, ?, ?, ?, 'm', 'h', 0)", tags)
    # The owner's word: Ana is a friend; Carla is a friend today and an ex-girlfriend.
    con.execute("INSERT INTO profile_overrides(anchor, relation, roles, note) VALUES (2, 'amigo', NULL, NULL)")
    con.execute("INSERT INTO profile_overrides(anchor, relation, roles, note) VALUES (4, 'amigo', ?, ?)",
                (json.dumps({"amigo": "atual", "conjuge_ou_namoro": "passado"}), "namoramos de 2003 a 2005"))
    con.commit()


@pytest.fixture
def con():
    c = sqlite3.connect(":memory:")
    archive(c)
    return c


def test_prompt_puts_owner_word_first_and_dates_roles(con):
    prompt, name, supported, last = story.build_prompt(con, 2, about="")
    assert name == "Ana Lima" and last == "2025-09-01"
    assert "amizade (vale hoje)" in prompt
    # the owner said "friend": those are the roles (tags.effective_roles), no guess is shown
    head = prompt.split("TRECHOS")[0]
    assert "relacionamento amoroso" not in head and "vínculo acadêmico" not in head and "CLASSIFICADOR" not in head
    assert "Professora" in prompt and "cargo na data da exportação" in prompt
    assert "2010: e-mail 2 (você 1, contato 1)" in prompt
    assert "te amo amiga" in prompt                       # passages from the whole correspondence
    assert supported == set()                             # no kinship, romance or partnership is backed

    prompt, _, supported, _ = story.build_prompt(con, 4, about="")
    assert "cônjuge ou namoro (no passado, não mais hoje)" in prompt and "namoramos de 2003 a 2005" in prompt
    assert supported == {"romance"}
    assert "Contato hoje: raro" in prompt and "último contato em 2020-02-10" in prompt

    prompt, _, supported, _ = story.build_prompt(con, 3, about="")
    assert "parente seu: provável (97%)" in prompt and "- nada" in prompt
    assert supported == {"familia"}


def test_unsupported_claims_are_caught_unless_hedged():
    assert story.unsupported("Ana é sua namorada desde 2010.", set()) == ["romance"]
    assert story.unsupported("Vocês namoraram entre 2003 e 2005.", {"romance"}) == []
    assert story.unsupported("Não está claro se são parentes.", set()) == []
    assert story.unsupported("Paulo é seu pai e mora em Campinas.", set()) == ["familia"]
    assert story.unsupported("Ela fala muito do pai dela.", set()) == []
    assert story.unsupported("Foram sócios na consultoria. Ele é seu ex-sócio.", set()) == ["socio"]
    assert story.unsupported("A sociedade brasileira mudou muito.", set()) == []
    assert story.unsupported("Ela perguntou pelo seu pai. Eles são irmãos.", set()) == []
    assert story.unsupported("Vocês são primos.", set()) == ["familia"]
    assert story.unsupported("Você e ela namoraram, mas não se falam mais.", set()) == ["romance"]
    assert story.unsupported("Carla, sua ex-namorada, mora em Paraty.", set()) == ["romance"]
    assert story.unsupported("Vocês não foram sócios.", set()) == []


def test_write_retries_once_and_flags_what_remains(monkeypatch):
    good = " ".join(["palavra"] * 150)
    answers = iter(["Ana é sua namorada. " + good, good])
    seen = []
    monkeypatch.setattr(topics, "chat", lambda model, messages, **kw: seen.append(messages) or next(answers))
    text, found = story.write("gemma", "prompt", set())
    assert found == [] and text == good and len(seen) == 2
    assert "relacionamento amoroso" in seen[1][-1]["content"]

    answers = iter(["Ana é sua namorada. " + good] * 2)
    text, found = story.write("gemma", "prompt", set())
    assert found == ["sem_prova:romance"]
    answers = iter(["curto demais", "ainda curto"])
    assert story.write("gemma", "prompt", set())[1] == ["curto:2"]


def test_write_stories_end_to_end_and_resume(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.db"
    c = sqlite3.connect(path)
    archive(c)
    c.close()
    monkeypatch.setattr(db, "DB", path)
    monkeypatch.setattr(owner, "facts", lambda: "SOBRE EU, O DONO DO ARQUIVO (fatos verdadeiros):\n- Estudei física.")
    writer_calls, reader_calls = [], []
    text = "Ana Lima é professora e amiga de longa data. " + " ".join(["fato"] * 120)

    def fake_chat(model, messages, **kw):
        if "notas curtas" in messages[0]["content"]:
            reader_calls.append(messages)
            return "- 2008-01: troca registrada entre EU e CONTATO."
        writer_calls.append(messages)
        return text

    monkeypatch.setattr(topics, "chat", fake_chat)
    story.write_stories(limit=2)
    assert len(writer_calls) == 2 and len(reader_calls) >= 2
    assert "HOJE: " in writer_calls[0][1]["content"] and "Estudei física." in writer_calls[0][1]["content"]
    assert "NOTAS DA CORRESPONDÊNCIA COMPLETA" in writer_calls[0][1]["content"]
    c = sqlite3.connect(path)
    rows = c.execute("SELECT uid, model, flags FROM person_story ORDER BY uid").fetchall()
    # the two first by MAX(today, peak * 0.6): the father (40) and the ex-girlfriend (60 * 0.6)
    assert rows == [("p3", story.MODEL, "[]"), ("p4", story.MODEL, "[]")]
    assert story.story_of(c, "p3")["text"] == text and story.story_of(c, "p2") is None
    c.close()
    story.write_stories(limit=2)                     # nothing changed: nothing rewritten
    assert len(writer_calls) == 2


def test_the_time_estimate_comes_from_this_computer(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.db"
    c = sqlite3.connect(path)
    archive(c)
    assert story.seconds_each(c) == story.SECONDS_EACH       # nothing measured yet
    c.close()
    monkeypatch.setattr(db, "DB", path)
    monkeypatch.setattr(owner, "facts", lambda: "")
    clock = [0.0]

    def fake_chat(model, messages, **kw):
        clock[0] += 40.0
        return "- 2008-01: troca registrada." if "notas curtas" in messages[0]["content"] else " ".join(["fato"] * 120)

    monkeypatch.setattr(topics, "chat", fake_chat)
    monkeypatch.setattr(story.time, "monotonic", lambda: clock[0])
    story.write_stories(limit=2)
    c = sqlite3.connect(path)
    assert story.seconds_each(c) == story.SECONDS_EACH       # two stories say too little
    c.execute("DELETE FROM person_story")
    c.commit()
    c.close()
    story.write_stories(limit=50)
    c = sqlite3.connect(path)
    n = c.execute("SELECT COUNT(*) FROM person_story").fetchone()[0]
    assert n >= 3 and 40 <= story.seconds_each(c) != story.SECONDS_EACH
    c.close()


def test_owner_roles_in_the_web_vocabulary_are_supported_facts(con, monkeypatch):
    # The web page stores 'romance' and 'prestador'; the command line 'conjuge_ou_namoro'. Same meaning.
    con.execute("UPDATE profile_overrides SET relation = 'amigo', roles = ? WHERE anchor = 4",
                (json.dumps({"amigo": "atual", "romance": "passado"}),))
    prompt, _, supported, _ = story.build_prompt(con, 4, about="")
    assert supported == {"romance"}
    assert "cônjuge ou namoro (no passado, não mais hoje)" in prompt
    told = "Vocês namoraram entre 2003 e 2005 e hoje são amigos. " + " ".join(["fato"] * 120)
    assert story.problems(told, supported) == []
    calls = []
    monkeypatch.setattr(topics, "chat", lambda model, messages, **kw: calls.append(messages) or told)
    assert story.write("gemma", prompt, supported) == (told, []) and len(calls) == 1   # never asked to retract it

    # A role the owner named in the page's words hides the classifier's guess about it, like any other.
    con.execute("INSERT INTO person_tags VALUES (3, 'prestador', 0.8, 0.8, 'm', 'h', 0)")
    con.execute("INSERT INTO profile_overrides(anchor, relation, roles) VALUES (3, 'prestador', ?)",
                (json.dumps({"prestador": "atual"}),))
    prompt, _, supported, _ = story.build_prompt(con, 3, about="")
    head = prompt.split("TRECHOS")[0]
    assert "prestador de serviço (vale hoje)" in head and "prestador de serviço pago por você" not in head
    assert "parente seu" not in head and supported == set()   # the owner spoke: the family guess is gone too


def test_owner_saying_none_of_these_drops_the_guesses(con):
    con.execute("INSERT INTO profile_overrides(anchor, relation, roles) VALUES (3, 'desconhecido', ?)",
                (json.dumps({"desconhecido": "atual"}),))
    prompt, _, supported, _ = story.build_prompt(con, 3, about="")
    head = prompt.split("TRECHOS")[0]
    assert "nenhum papel específico" in head and "parente seu" not in head and supported == set()


def test_guesses_come_from_the_latest_run_only_when_the_owner_said_nothing(con):
    # Paulo was tagged twice, under two anchors (a merge in between): the newest run says not family.
    con.execute("INSERT INTO identities(id, kind, value) VALUES (30, 'phone', '+5500000000030')")
    con.execute("INSERT INTO person_identities VALUES (3, 30)")
    con.execute("UPDATE person_tags SET created_at = 1 WHERE anchor = 3")
    con.executemany("INSERT INTO person_tags VALUES (30, ?, ?, ?, 'm', 'h', 2)",
                    [("familia", 0.1, None), ("academico", 0.9, 0.2)])
    prompt, _, supported, _ = story.build_prompt(con, 3, about="")
    head = prompt.split("TRECHOS")[0]
    assert "parente seu" not in head and supported == set()
    assert "vínculo acadêmico (professor, orientador, orientando, coautor): provável (90%); ainda hoje: improvável (20%)" in head


def test_timeline_counts_each_message_once(con):
    # A one-to-one Telegram chat whose members are two identities of Carla's (her number and her account).
    con.executemany("INSERT INTO identities(id, kind, value) VALUES (?, ?, ?)",
                    [(41, "phone", "+5500000000041"), (42, "telegram", "4242")])
    con.executemany("INSERT INTO person_identities VALUES (4, ?)", [(41,), (42,)])
    con.execute("INSERT INTO chat_threads(id, source, is_group) VALUES (9, 'telegram', 0)")
    con.executemany("INSERT INTO chat_members VALUES (9, ?)", [(41,), (42,)])
    con.executemany("INSERT INTO chat_messages(thread_id, ts, from_me, kind, text) VALUES (9, ?, ?, ?, ?)",
                    [(ts("2021-01-01"), 0, "text", "oi"), (ts("2021-01-02"), 1, "call", None)])
    lines = story.timeline(con, 4).split("\n")
    assert lines[0] == "2003: e-mail 1 (você 0, contato 1)"
    assert "2021: telegram 2 (você 1, contato 1), 1 ligações" in lines


def test_cloud_models_are_refused(con):
    with pytest.raises(SystemExit):
        story.write("gemma4:31b-cloud", "prompt", set())


def test_a_story_is_rewritten_as_the_silence_grows(con):
    # Paulo, last contact 2025-11-02, nothing since: the prompt stays the same for years.
    prompt, _, _, last = story.build_prompt(con, 3, about="")
    assert last == "2025-11-02"
    now = story.input_hash("gemma", prompt, last, "2026-11-23")
    assert story.input_hash("gemma", prompt, last, "2026-12-20") == now      # a new day alone redoes nothing
    assert story.input_hash("gemma", prompt, last, "2028-11-23") != now      # two years of silence later


def test_write_stories_follows_the_silence_and_everyone_with_a_story(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.db"
    c = sqlite3.connect(path)
    archive(c)
    c.close()
    monkeypatch.setattr(db, "DB", path)
    monkeypatch.setattr(owner, "facts", lambda: "")
    calls = []
    text = "Paulo é provavelmente parente seu, com contato raro hoje. " + " ".join(["fato"] * 120)

    def fake_chat(model, messages, **kw):
        if "notas curtas" in messages[0]["content"]:
            return "- nota factual do período."
        calls.append(messages)
        return text

    monkeypatch.setattr(topics, "chat", fake_chat)
    story.write_stories(limit=2, today="2026-11-23")
    assert len(calls) == 2 and "HOJE: 2026-11-23" in calls[0][1]["content"]
    story.write_stories(limit=2, today="2026-12-20")
    assert len(calls) == 2
    # Two years on, with no contact since: Paulo's story is told again, against today. Carla's
    # was written after more than four years of silence already, and stays.
    story.write_stories(limit=2, today="2028-11-23")
    assert len(calls) == 3 and "HOJE: 2028-11-23" in calls[2][1]["content"] and "Paulo Souza" in calls[2][1]["content"]
    # Carla (p4) leaves the top 1, but her story is still kept up to date.
    c = sqlite3.connect(path)
    c.execute("INSERT INTO cards(id, origin, source, name, org) VALUES (2, 'linkedin', 'x', 'Carla Dias', 'Ateliê')")
    c.execute("INSERT INTO person_cards VALUES (4, 2)")
    c.commit()
    c.close()
    story.write_stories(limit=1, today="2028-11-23")
    assert len(calls) == 4 and "Ateliê" in calls[3][1]["content"]


def test_a_likely_guess_of_partnership_does_not_back_a_plain_claim(con):
    con.execute("UPDATE person_tags SET p = 0.58, p_current = 0.2 WHERE anchor = 3 AND tag = 'socio'")
    prompt, _, supported, _ = story.build_prompt(con, 3, about="")
    assert "sócio seu (dono de empresa junto com você): incerto (58%)" in prompt
    assert supported == {"familia"}                     # the 97% family guess still backs a claim
    claim = "Vocês foram sócios numa consultoria entre 2010 e 2014. " + " ".join(["fato"] * 120)
    assert story.problems(claim, supported) == ["sem_prova:socio"]
    hedged = "Vocês provavelmente foram sócios numa consultoria. " + " ".join(["fato"] * 120)
    assert story.problems(hedged, supported) == []
    assert story.unsupported("Foram sócios de 2010 a 2014.", set()) == ["socio"]
    assert story.unsupported("Eram namorados na faculdade.", set()) == ["romance"]
    assert story.unsupported("Foram colegas de trabalho e sócios de outra pessoa.", set()) == []


def test_stored_stories_are_checked_again_without_the_model(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.db"
    c = sqlite3.connect(path)
    archive(c)
    c.execute("UPDATE person_tags SET p = 0.58, p_current = 0.2 WHERE anchor = 3 AND tag = 'socio'")
    c.commit()
    c.close()
    monkeypatch.setattr(db, "DB", path)
    monkeypatch.setattr(owner, "facts", lambda: "")
    calls = []
    text = "Vocês foram sócios numa consultoria entre 2008 e 2012. " + " ".join(["fato"] * 120)

    def fake_chat(model, messages, **kw):
        calls.append(messages)
        if "notas curtas" in messages[0]["content"]:
            return "- 2008-01: mensagem entre EU e CONTATO."
        return text

    monkeypatch.setattr(topics, "chat", fake_chat)
    story.write_stories(limit=1, today="2026-11-23")
    c = sqlite3.connect(path)
    assert c.execute("SELECT flags FROM person_story WHERE uid = 'p3'").fetchone() == ('["sem_prova:socio"]',)
    # A story written under the old rule (a 58% guess counted as support) was stored clean.
    c.execute("UPDATE person_story SET flags = '[]'")
    c.commit()
    c.close()
    asked = len(calls)
    story.write_stories(limit=1, today="2026-11-23")
    assert len(calls) == asked                           # same input: no model call
    c = sqlite3.connect(path)
    assert c.execute("SELECT flags FROM person_story WHERE uid = 'p3'").fetchone() == ('["sem_prova:socio"]',)
    c.close()


def test_sentences_that_only_say_what_is_unclear_are_dropped():
    from contacts import story
    text = ("Ana é designer em Lisboa. Não está claro o grau de proximidade pessoal ou a natureza exata do vínculo. "
            "Vocês trabalharam juntos de 2015 a 2018. No entanto, não fica claro como se conheceram. Hoje falam pouco.")
    assert story._clean(text) == "Ana é designer em Lisboa. Vocês trabalharam juntos de 2015 a 2018. Hoje falam pouco."


def test_a_doubt_that_carries_a_date_or_a_fact_stays():
    from contacts import story
    text = ("Vocês trabalharam juntos de 2008 a 2012. Não há registro de contato desde março de 2019. "
            "Não é possível afirmar que foram sócios, mas dividiram um projeto. Não está claro o grau de proximidade.")
    assert story._clean(text) == ("Vocês trabalharam juntos de 2008 a 2012. Não há registro de contato desde março de 2019. "
                                  "Não é possível afirmar que foram sócios, mas dividiram um projeto.")


def test_pt_prompts_and_hashes_are_invariant_across_ui_languages(con):
    assert story.VERSION == 3
    for pid in (2, 3, 4):
        prompt, _, _, last = story.build_prompt(con, pid, about="")
        with i18n.using("en"):
            assert story.build_prompt(con, pid, about="", lang="pt")[0] == prompt
        pt_h = story.input_hash("gemma", prompt, last, "2026-11-23")
        assert story.input_hash("gemma", prompt, last, "2026-11-23", lang="pt") == pt_h
        # Output language enters the hash whenever lang != "pt" (even for the same prompt text).
        en_h = story.input_hash("gemma", prompt, last, "2026-11-23", lang="en")
        it_h = story.input_hash("gemma", prompt, last, "2026-11-23", lang="it")
        es_h = story.input_hash("gemma", prompt, last, "2026-11-23", lang="es")
        assert len({pt_h, en_h, it_h, es_h}) == 4


# --- English, Italian, Spanish prompts & protocol markers (Rule 2) -----------------------------

def test_english_it_es_prompts_preserve_protocol_markers(con):
    from contacts import markers

    prompt_en, name, supported, last = story.build_prompt(con, 2, about="", lang="en")
    assert name == "Ana Lima" and last == "2025-09-01" and supported == set()
    assert f"THE CONTACT: Ana Lima (appears as {markers.CONTACT} in the notes and excerpts)" in prompt_en
    assert f"CORRESPONDENCE EXCERPTS ({markers.ME} = you; {markers.CONTACT} = Ana Lima):" in prompt_en
    assert f"between {markers.ME} and {markers.CONTACT}" in prompt_en
    assert "friendship (current)" in prompt_en
    assert "title as of the export date" in prompt_en
    assert "2010: email 2 (you 1, contact 1)" in prompt_en
    assert "in English" in prompt_en
    head_en = prompt_en.split("CORRESPONDENCE EXCERPTS")[0]
    assert "CLASSIFIER" not in head_en and "romantic relationship" not in head_en

    prompt_en_3, _, supported_3, _ = story.build_prompt(con, 3, about="", lang="en")
    assert "your relative: likely (97%)" in prompt_en_3 and "- nothing" in prompt_en_3
    assert supported_3 == {"familia"}

    prompt_en_4, _, supported_4, _ = story.build_prompt(con, 4, about="", lang="en")
    assert "spouse or romantic partner (in the past, no longer today)" in prompt_en_4
    assert "Contact today: rare" in prompt_en_4 and "last contact on 2020-02-10" in prompt_en_4
    assert supported_4 == {"romance"}

    prompt_it, _, _, _ = story.build_prompt(con, 2, about="", lang="it")
    prompt_es, _, _, _ = story.build_prompt(con, 2, about="", lang="es")
    assert "in Italian" in prompt_it and "Write in Italian." in prompt_it
    assert f"({markers.ME} = you; {markers.CONTACT} = Ana Lima)" in prompt_it
    assert "in Spanish" in prompt_es and "Write in Spanish." in prompt_es
    assert f"({markers.ME} = you; {markers.CONTACT} = Ana Lima)" in prompt_es


# --- Safety filters in English, Italian and Spanish --------------------------------------------

def test_english_safety_filters_claims_doubt_and_empty_doubt():
    # Romance
    assert story.unsupported("Ana is your girlfriend since 2010.", set(), lang="en") == ["romance"]
    assert story.unsupported("Carla, your ex-girlfriend, lives in London.", set(), lang="en") == ["romance"]
    assert story.unsupported("Carla is your partner.", set(), lang="en") == ["romance"]
    assert story.unsupported("Carla is your former partner.", set(), lang="en") == ["romance"]
    assert story.unsupported("Carla, your ex-partner, lives in London.", set(), lang="en") == ["romance"]
    assert story.unsupported("Carla was your longtime partner.", set(), lang="en") == ["romance"]
    assert story.unsupported("Carla was your partner at the time.", set(), lang="en") == ["romance"]
    assert story.unsupported("Carla was your partner in college.", set(), lang="en") == ["romance"]
    assert story.unsupported("Carla was your partner for five years.", set(), lang="en") == ["romance"]
    assert story.unsupported("You two were romantic partners.", set(), lang="en") == ["romance"]
    assert story.unsupported("She is your wife.", set(), lang="en") == ["romance"]
    assert story.unsupported("You dated between 2003 and 2005.", set(), lang="en") == ["romance"]
    assert story.unsupported("You dated in 2003 and never spoke again.", set(), lang="en") == ["romance"]
    assert story.unsupported("You and Ana dated in college.", set(), lang="en") == ["romance"]
    assert story.unsupported("You two got married in 2012.", set(), lang="en") == ["romance"]
    assert story.unsupported("You had an affair in 2015.", set(), lang="en") == ["romance"]
    assert story.unsupported("She had a romantic relationship with you.", set(), lang="en") == ["romance"]
    assert story.unsupported("You fell in love during the trip.", set(), lang="en") == ["romance"]
    assert story.unsupported("You dated between 2003 and 2005.", {"romance"}, lang="en") == []

    # Family
    assert story.unsupported("Paulo is your father and lives in Oxford.", set(), lang="en") == ["familia"]
    assert story.unsupported("Ana is your sister.", set(), lang="en") == ["familia"]
    assert story.unsupported("You two are cousins.", set(), lang="en") == ["familia"]
    assert story.unsupported("You are siblings.", set(), lang="en") == ["familia"]
    assert story.unsupported("She is a cousin of yours.", set(), lang="en") == ["familia"]
    assert story.unsupported("He is related to you.", set(), lang="en") == ["familia"]
    assert story.unsupported("Paulo is your father.", {"familia"}, lang="en") == []

    # Business partnership (distinct from romantic "partner")
    assert story.unsupported("Marco is your business partner.", set(), lang="en") == ["socio"]
    assert story.unsupported("Marco is your co-founder at Example Labs.", set(), lang="en") == ["socio"]
    assert story.unsupported("Marco is your former co-owner.", set(), lang="en") == ["socio"]
    assert story.unsupported("She is your equity partner.", set(), lang="en") == ["socio"]
    assert story.unsupported("You co-founded a consultancy in 2010.", set(), lang="en") == ["socio"]
    assert story.unsupported("You and Marco were business partners from 2010 to 2014.", set(), lang="en") == ["socio"]
    assert story.unsupported("He co-founded the agency with you.", set(), lang="en") == ["socio"]
    assert story.unsupported("You were business partners.", {"socio"}, lang="en") == []

    # Non-claims & third-party mentions (must NOT trigger false positives)
    assert story.unsupported("She often talks about her father.", set(), lang="en") == []
    assert story.unsupported("She asked about your father. They are siblings.", set(), lang="en") == []
    assert story.unsupported("He works with your sister and knows a friend of your wife.", set(), lang="en") == []
    assert story.unsupported("She is a partner at Example Law Firm.", set(), lang="en") == []
    assert story.unsupported("Marco is your partner at the firm.", set(), lang="en") == []
    assert story.unsupported("Marco was your former partner at Example Law Firm.", set(), lang="en") == []
    assert story.unsupported("Marco was your longtime partner at the agency.", set(), lang="en") == []
    assert story.unsupported("Marco was your partner in the venture.", set(), lang="en") == []
    assert story.unsupported("Marco was your partner in business.", set(), lang="en") == []
    assert story.unsupported("Marco was your partner on the project.", set(), lang="en") == []
    assert story.unsupported("Marco was your partner for the pitch.", set(), lang="en") == []
    assert story.unsupported("Marco, your partner from the office, wrote in May.", set(), lang="en") == []
    assert story.unsupported("You congratulated her when she got married in 2018.", set(), lang="en") == []
    assert story.unsupported("You are engaged in a research project together.", set(), lang="en") == []

    # Hedges and negations (DOUBT)
    assert story.unsupported("You probably dated in college.", set(), lang="en") == []
    assert story.unsupported("He is likely your business partner.", set(), lang="en") == []
    assert story.unsupported("She might be your cousin.", set(), lang="en") == []
    assert story.unsupported("Possibly your co-founder in 2011.", set(), lang="en") == []
    assert story.unsupported("It is unclear whether you are relatives.", set(), lang="en") == []
    assert story.unsupported("Not enough information to confirm she is your sister.", set(), lang="en") == []
    assert story.unsupported("It is hard to tell if you were business partners.", set(), lang="en") == []
    assert story.unsupported("You were not business partners.", set(), lang="en") == []
    assert story.unsupported("You never married.", set(), lang="en") == []

    # EMPTY_DOUBT stripping and KEEP_FACT retention
    text = (
        "Ana is a designer in Lisbon. It is unclear how close the relationship is. "
        "You worked together from 2015 to 2018. However, there is no information about how you met. "
        "There is no record of contact since March 2019. "
        "It is not possible to confirm you were business partners, but you shared project X. "
        "Today you rarely speak."
    )
    assert story._clean(text, lang="en") == (
        "Ana is a designer in Lisbon. You worked together from 2015 to 2018. "
        "There is no record of contact since March 2019. "
        "It is not possible to confirm you were business partners, but you shared project X. "
        "Today you rarely speak."
    )


def test_italian_safety_filters_claims_doubt_and_empty_doubt():
    assert story.unsupported("Ana è la tua fidanzata dal 2010.", set(), lang="it") == ["romance"]
    assert story.unsupported("Carla, la tua ex moglie, vive a Roma.", set(), lang="it") == ["romance"]
    assert story.unsupported("Vi siete sposati nel 2012.", set(), lang="it") == ["romance"]
    assert story.unsupported("Avete avuto una relazione amorosa.", set(), lang="it") == ["romance"]
    assert story.unsupported("Vi siete sposati nel 2012.", {"romance"}, lang="it") == []

    assert story.unsupported("Paolo è tuo padre e vive a Milano.", set(), lang="it") == ["familia"]
    assert story.unsupported("Voi due siete cugini.", set(), lang="it") == ["familia"]
    assert story.unsupported("Siete fratelli.", set(), lang="it") == ["familia"]

    assert story.unsupported("Marco è il tuo socio.", set(), lang="it") == ["socio"]
    assert story.unsupported("Marco è il tuo ex socio.", set(), lang="it") == ["socio"]
    assert story.unsupported("Siete stati soci dal 2010 al 2014.", set(), lang="it") == ["socio"]
    assert story.unsupported("Avete co-fondato una società.", set(), lang="it") == ["socio"]

    # Non-claims & hedges (DOUBT)
    assert story.unsupported("Ha chiesto di tuo padre. Parla spesso di suo padre.", set(), lang="it") == []
    assert story.unsupported("Lavora con tua sorella e ha parlato del tuo socio.", set(), lang="it") == []
    assert story.unsupported("Probabilmente siete stati soci.", set(), lang="it") == []
    assert story.unsupported("Non è chiaro se siete parenti.", set(), lang="it") == []
    assert story.unsupported("Non siete mai stati fidanzati.", set(), lang="it") == []
    assert story.unsupported("Forse è tua cugina.", set(), lang="it") == []

    # EMPTY_DOUBT & KEEP_FACT
    text = (
        "Ana è designer a Milano. Non è chiaro il grado di vicinanza. "
        "Avete lavorato insieme dal 2015 al 2018. Tuttavia, non ci sono informazioni su come vi siete conosciuti. "
        "Non ci sono dati di contatto dal 2019. "
        "Non è possibile confermare che siate stati soci, ma avete condiviso un progetto."
    )
    assert story._clean(text, lang="it") == (
        "Ana è designer a Milano. Avete lavorato insieme dal 2015 al 2018. "
        "Non ci sono dati di contatto dal 2019. "
        "Non è possibile confermare che siate stati soci, ma avete condiviso un progetto."
    )


def test_spanish_safety_filters_claims_doubt_and_empty_doubt():
    assert story.unsupported("Ana es tu novia desde 2010.", set(), lang="es") == ["romance"]
    assert story.unsupported("Carla, tu exnovia, vive en Valencia.", set(), lang="es") == ["romance"]
    assert story.unsupported("Ustedes salieron entre 2003 y 2005.", set(), lang="es") == ["romance"]
    assert story.unsupported("Fueron pareja en la universidad.", set(), lang="es") == ["romance"]
    assert story.unsupported("Ustedes salieron entre 2003 y 2005.", {"romance"}, lang="es") == []

    assert story.unsupported("Paulo es tu padre y vive en Madrid.", set(), lang="es") == ["familia"]
    assert story.unsupported("Ustedes son primos.", set(), lang="es") == ["familia"]
    assert story.unsupported("Tú y ella son hermanos.", set(), lang="es") == ["familia"]

    assert story.unsupported("Marco es tu socio.", set(), lang="es") == ["socio"]
    assert story.unsupported("Marco es tu cofundador.", set(), lang="es") == ["socio"]
    assert story.unsupported("Fueron socios de 2010 a 2014.", set(), lang="es") == ["socio"]
    assert story.unsupported("Ustedes cofundaron una consultora.", set(), lang="es") == ["socio"]

    # Non-claims & hedges (DOUBT)
    assert story.unsupported("Ella habla mucho de su padre. Preguntó por tu padre.", set(), lang="es") == []
    assert story.unsupported("Trabaja con tu hermana. La sociedad española cambió mucho.", set(), lang="es") == []
    assert story.unsupported("No está claro si son parientes.", set(), lang="es") == []
    assert story.unsupported("Probablemente fueron socios.", set(), lang="es") == []
    assert story.unsupported("Ustedes no fueron socios.", set(), lang="es") == []
    assert story.unsupported("Tal vez es tu prima.", set(), lang="es") == []

    # EMPTY_DOUBT & KEEP_FACT
    text = (
        "Ana es diseñadora en Madrid. No está claro el grado de cercanía. "
        "Trabajaron juntos de 2015 a 2018. Sin embargo, no hay información sobre cómo se conocieron. "
        "No hay registros de contacto desde marzo de 2019. "
        "No es posible afirmar que fueron socios, pero compartieron un proyecto."
    )
    assert story._clean(text, lang="es") == (
        "Ana es diseñadora en Madrid. Trabajaron juntos de 2015 a 2018. "
        "No hay registros de contacto desde marzo de 2019. "
        "No es posible afirmar que fueron socios, pero compartieron un proyecto."
    )


def test_write_retries_in_english_and_it_es(monkeypatch):
    good_en = " ".join(["fact"] * 150)
    answers = iter(["Ana is your girlfriend. " + good_en, good_en])
    seen = []
    monkeypatch.setattr(topics, "chat", lambda model, messages, **kw: seen.append(messages) or next(answers))
    text, found = story.write("gemma", "prompt", set(), lang="en")
    assert found == [] and text == good_en and len(seen) == 2
    assert "in English" in seen[0][0]["content"]
    assert "romantic relationship" in seen[1][-1]["content"]
    assert seen[1][-1]["content"].endswith("Reply only with the corrected text.")

    seen.clear()
    answers = iter(["Marco è il tuo socio. " + good_en, good_en])
    text, found = story.write("gemma", "prompt", set(), lang="it")
    assert found == [] and len(seen) == 2
    assert "in Italian" in seen[0][0]["content"]
    assert seen[1][-1]["content"].endswith("Reply only with the corrected text, in Italian.")


def test_safety_registry_gates_languages_and_falls_back(monkeypatch):
    from contacts import i18n

    assert set(story.SAFE_LANGS) == {"pt", "en", "it", "es"}
    for code in ("pt", "en", "it", "es"):
        assert story.has_safety_filters(code)
        assert story.output_language(code) == (code, None)

    assert not story.has_safety_filters("fr")
    assert not story.has_safety_filters("de")
    assert story.output_language("fr") == ("en", "fr")
    assert story.output_language("de", fallback="pt") == ("pt", "de")
    assert story.output_language("en-US") == ("en", None)
    assert story.output_language("pt_BR") == ("pt", None)

    # Translated fallback notice in PT and EN
    note = story.fallback_notice("fr", "en")
    assert i18n.render(note, lang="pt") == "Histórias em francês ainda não têm filtros de segurança; usando inglês."
    assert i18n.render(note, lang="en") == "Stories in French do not have safety filters yet; using English."

    # Removing any guarded category disables the language automatically (real safety gate).
    incomplete = {k: v for k, v in story.CLAIMS_BY_LANG["it"].items() if k != "socio"}
    monkeypatch.setitem(story.CLAIMS_BY_LANG, "it", incomplete)
    assert not story.has_safety_filters("it")
    assert story.output_language("it") == ("en", "it")


# --- Stored story language, migration & "other language: rewrite" ------------------------------

def test_schema_migration_preserves_existing_pt_stories_and_reports_other_language():
    from contacts import i18n

    con = sqlite3.connect(":memory:")
    # Legacy 6-column table without `lang`.
    con.executescript("""
        CREATE TABLE person_story (
            uid TEXT PRIMARY KEY, text TEXT NOT NULL, model TEXT NOT NULL,
            input_hash TEXT NOT NULL, created_at INTEGER, flags TEXT
        );
        INSERT INTO person_story VALUES ('p1', 'História antiga em português.', 'gemma', 'abc', 1700000000, '[]');
    """)

    # Even before ensure_schema migrates it, story_of reads it safely as 'pt'.
    before = story.story_of(con, "p1")
    assert before["lang"] == "pt" and before["other_language"] is False and before["notice"] is None

    # Idempotent migration adds `lang` defaulting to 'pt' without touching existing rows.
    story.ensure_schema(con)
    story.ensure_schema(con)
    cols = {r[1] for r in con.execute("PRAGMA table_info(person_story)")}
    assert "lang" in cols
    assert con.execute("SELECT text, lang FROM person_story WHERE uid = 'p1'").fetchone() == (
        "História antiga em português.", "pt",
    )

    # Switching interface language to English NEVER deletes/overwrites the PT story;
    # instead it flags other_language=True and provides a structured rewrite notice.
    with i18n.using("en"):
        s_en = story.story_of(con, "p1")
        assert s_en["text"] == "História antiga em português."
        assert s_en["lang"] == "pt" and s_en["target_lang"] == "en"
        assert s_en["other_language"] is True and s_en["rewrite"] is True
        assert s_en["fallback_from"] is None and s_en["fallback_notice"] is None
        assert i18n.render(s_en["notice"]) == "Story in Portuguese — rewrite in English"
        assert i18n.render(s_en["notice"], lang="pt") == "História em português — reescreva para inglês"

    # Unsupported target language reports both fallback_from and fallback_notice.
    st_fr = story.status_for({"lang": "pt"}, target_lang="fr")
    assert st_fr["target_lang"] == "en" and st_fr["other_language"] is True and st_fr["fallback_from"] == "fr"
    assert i18n.render(st_fr["fallback_notice"], lang="en") == (
        "Stories in French do not have safety filters yet; using English."
    )
    # Existing row is still completely intact.
    assert con.execute("SELECT text, lang FROM person_story WHERE uid = 'p1'").fetchone() == (
        "História antiga em português.", "pt",
    )


def test_write_stories_in_english_stores_lang_and_preserves_pt_on_failure(tmp_path, monkeypatch, capsys):
    from contacts import i18n

    path = tmp_path / "synthetic.db"
    c = sqlite3.connect(path)
    archive(c)
    c.close()
    monkeypatch.setattr(db, "DB", path)
    monkeypatch.setattr(owner, "facts", lambda lang="pt": (
        "SOBRE EU, O DONO DO ARQUIVO (fatos verdadeiros):\n- Estudei física."
        if lang == "pt" else "ABOUT EU, THE ARCHIVE OWNER (true facts):\n- Studied physics."
    ))

    # First write in PT.
    pt_text = "Paulo é seu pai e mora em Campinas. " + " ".join(["fato"] * 120)
    monkeypatch.setattr(topics, "chat", lambda model, messages, **kw: pt_text)
    story.write_stories(limit=1, today="2026-11-23")
    c = sqlite3.connect(path)
    assert c.execute("SELECT lang, text FROM person_story WHERE uid = 'p3'").fetchone() == ("pt", pt_text)
    c.close()

    # Switch to EN; if the model fails, the existing PT story stays untouched.
    def fail(*_a, **_kw):
        raise ConnectionError("offline")

    monkeypatch.setattr(topics, "chat", fail)
    with i18n.using("en"):
        res = story.write_stories(limit=1, today="2026-11-23", lang="en")
    assert res == {"written": 0, "current": 0, "failed": 1}
    out = capsys.readouterr().out
    assert "failed (ConnectionError); continuing" in out and "Done: 0 stories" in out
    c = sqlite3.connect(path)
    assert c.execute("SELECT lang, text FROM person_story WHERE uid = 'p3'").fetchone() == ("pt", pt_text)
    c.close()

    # Now model answers in English: rewrites with lang='en', TODAY header, English owner facts.
    calls = []
    en_text = "Paulo is your father and lives in Campinas. " + " ".join(["fact"] * 120)

    def fake_en_chat(model, messages, **kw):
        if "short dated notes" in messages[0]["content"]:
            return "- 2008-01: Paulo wrote to you."
        calls.append(messages)
        return en_text

    monkeypatch.setattr(topics, "chat", fake_en_chat)
    with i18n.using("en"):
        res = story.write_stories(limit=1, today="2026-11-23", lang="en")
    assert res == {"written": 1, "current": 0, "failed": 0}
    assert len(calls) == 1
    assert "in English" in calls[0][0]["content"]
    assert "TODAY: 2026-11-23" in calls[0][1]["content"] and "Studied physics." in calls[0][1]["content"]
    c = sqlite3.connect(path)
    with i18n.using("en"):
        s = story.story_of(c, "p3")
        assert s["lang"] == "en" and s["other_language"] is False and s["notice"] is None
    # Switching back to PT keeps the EN story and flags it as other_language.
    s_pt = story.story_of(c, "p3")
    assert s_pt["lang"] == "en" and s_pt["other_language"] is True
    assert i18n.render(s_pt["notice"]) == "História em inglês — reescreva para português"
    c.close()

    # Running again in EN does not call the model again (same EN input_hash).
    with i18n.using("en"):
        res2 = story.write_stories(limit=1, today="2026-11-23")
    assert res2 == {"written": 0, "current": 1, "failed": 0} and len(calls) == 1

    # Requesting an unsupported language falls back to EN and prints the translated notice.
    with i18n.using("en"):
        story.write_stories(limit=1, today="2026-11-23", lang="fr")
    out = capsys.readouterr().out
    assert "Stories in French do not have safety filters yet; using English." in out


def test_story_cli_help_and_print_stories_translate_in_english(tmp_path, monkeypatch, capsys):
    import argparse
    from contacts import i18n

    path = tmp_path / "synthetic.db"
    c = sqlite3.connect(path)
    archive(c)
    story.ensure_schema(c)
    c.execute(
        "INSERT INTO person_story (uid, text, model, input_hash, created_at, flags, lang)"
        " VALUES ('p3', 'Paulo is your partner.', 'gemma', 'h', 1700000000, ?, 'en')",
        (json.dumps(["sem_prova:romance"]),),
    )
    c.commit()
    c.close()
    monkeypatch.setattr(db, "DB", path)

    with i18n.using("en"):
        story.print_stories("Paulo")
        printed = capsys.readouterr().out
        assert "Paulo Souza  [review: sem_prova:romance]" in printed

        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers()
        story.register(sub)
        help_text = sub.choices["story"].format_help()
        assert "write the story of each relationship" in help_text or "language for the stories" in help_text





def test_switching_the_interface_language_never_rewrites_existing_stories(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.db"
    c = sqlite3.connect(path)
    archive(c)
    c.close()
    monkeypatch.setattr(db, "DB", path)
    monkeypatch.setattr(owner, "facts", lambda *a, **k: "")
    calls = []
    text = "Ana Lima é professora e amiga de longa data. " + " ".join(["fato"] * 120)

    def fake_chat(model, messages, **kw):
        if "notas curtas" in messages[0]["content"] or "short dated notes" in messages[0]["content"]:
            return "- 2008-01: troca registrada."
        calls.append(messages)
        return text

    monkeypatch.setattr(topics, "chat", fake_chat)
    story.write_stories(limit=2)
    assert len(calls) == 2
    with i18n.using("en"):
        story.write_stories(limit=2)                 # the interface in English: the stories stay
    story.write_stories(limit=2)
    assert len(calls) == 2
    c = sqlite3.connect(path)
    assert {lang for (lang,) in c.execute("SELECT lang FROM person_story")} == {"pt"}
    c.close()
    story.write_stories(limit=2, lang="en")          # asked for: rewritten in English
    assert len(calls) == 4


def test_english_negation_that_is_not_a_copula_still_claims():
    assert story._DOUBT_EN.search("She is not your wife.")
    assert not story._DOUBT_EN.search("She is your wife and has not written since 2019.")



# --- Full history sources, proportional paragraphs, verification, models & freshness -----------


def test_missing_sources_enter_prompt_with_groups_marked_never_one_on_one(con):
    from contacts import circles, enrich, relations, sources_twitter

    con.executescript(
        db.SOCIAL_SCHEMA
        + circles.SCHEMA
        + relations.SCHEMA
        + enrich.SCHEMA
        + sources_twitter.SCHEMA
    )
    # Twitter bio + website
    con.execute("INSERT INTO identities(id, kind, value) VALUES (20, 'twitter', '9001')")
    con.execute("INSERT INTO person_identities VALUES (2, 20)")
    con.execute(
        "INSERT INTO twitter_profiles VALUES (20, 'analima_ex', 'Ana Lima', "
        "'Pesquisadora em educação pública e políticas escolares', 'São Paulo', 'analima.example', 'Educação', '2026-03-01')"
    )
    # Enrichment fact (GitHub)
    con.execute(
        "INSERT INTO person_enrichment VALUES ('p2', 'github', 'bio', 'Ferramentas abertas para escolas', 'https://github.example/ana', ?)",
        (ts("2026-02-15"),),
    )
    # Social events: automated=1 must stay OUT; friend + non-automated likes/mentions go IN
    con.executemany(
        "INSERT INTO social_events(source, kind, ts, identity_id, direction, automated) VALUES (?, ?, ?, 20, ?, ?)",
        [
            ("facebook", "friend", ts("2011-04-10"), "mutual", 0),
            ("facebook", "like", ts("2018-06-01"), "in", 0),
            ("facebook", "comment", ts("2018-07-01"), "out", 0),
            ("twitter", "mention", ts("2019-05-01"), "out", 1),  # automated bot: excluded!
        ],
    )
    # Circle membership
    con.execute(
        "INSERT INTO circles(id, key, name, auto_name, size, n_close, n_present, presence, first_year, last_year, sources) "
        "VALUES (1, 'c1', 'Educação Pública', 'Educação Pública', 24, 5, 8, 180.0, 2010, 2026, '[]')"
    )
    con.execute("INSERT INTO circle_members VALUES (1, 2, 'p2', 0.8, 1)")
    # Shared group chat where Ana (CONTATO) wrote; plus another person (Paulo, id=3) in the same group
    con.execute("INSERT INTO chat_threads(id, source, title, is_group) VALUES (50, 'whatsapp', 'Rede de Escolas', 1)")
    con.executemany("INSERT INTO chat_members VALUES (50, ?)", [(1,), (2,), (3,)])
    con.executemany(
        "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text) VALUES (50, ?, ?, ?, 'text', ?)",
        [
            (ts("2022-09-14"), 2, 0, "Pessoal do grupo, saiu o edital novo das oficinas pedagógicas!"),
            (ts("2022-09-15"), 3, 0, "Mensagem escrita por Paulo que não é da Ana"),
        ],
    )
    # Third-party relations: owner-confirmed spouse (fact) vs rule p=0.85 (guess) vs low p=0.45 (excluded)
    con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (5, 'p5', 'Roberto Prado', 0)")
    con.execute("INSERT INTO identities(id, kind, value) VALUES (50, 'email', 'roberto@example.com')")
    con.execute("INSERT INTO person_identities VALUES (5, 50)")
    relations.set_owner(con, 2, 5, "conjuge", now=ts("2026-01-01"))
    con.execute(
        "INSERT INTO person_relations(uid_a, uid_b, relation, p, source, reason, created_at) "
        "VALUES ('p2', 'p4', 'colega', 0.88, 'regra', 'mesma empresa', 1)"
    )
    con.execute(
        "INSERT INTO person_relations(uid_a, uid_b, relation, p, source, reason, created_at) "
        "VALUES ('p2', 'p3', 'negocios', 0.45, 'regra', 'fraco', 1)"
    )
    con.commit()

    prompt, _, _, _ = story.build_prompt(con, 2, about="", notes="- 2010-03: primeira troca sobre jantar da turma.")
    assert "BIO E PERFIS PÚBLICOS:" in prompt
    assert "Pesquisadora em educação pública" in prompt and "Ferramentas abertas para escolas" in prompt
    assert "CÍRCULOS DE CONVIVÊNCIA:\n- Educação Pública (membro central, 24 pessoas)" in prompt
    assert "PESSOAS EM COMUM E RELAÇÕES:" in prompt
    assert "confirmado por você:" in prompt and "Roberto Prado" in prompt
    assert "palpite automático (pode errar): provavelmente" in prompt and "Carla Dias" in prompt
    assert "negocios" not in prompt and "negócios" not in prompt  # p=0.45 excluded
    assert "Paulo Souza" in prompt  # mutual person in small group
    assert "RETOMADAS DEPOIS DE LONGO SILÊNCIO" in prompt
    assert "de 2010-03-03 a 2016-07-10" in prompt and "de 2016-07-10 a 2024-05-20" in prompt
    assert "REDES SOCIAIS (sinais não automáticos):" in prompt
    assert "facebook: amizade desde 2011-04-10" in prompt
    assert "2018: facebook: 1 curtida, 1 comentário" in prompt
    assert "2019" not in prompt  # automated Twitter mention stayed out!
    assert "GRUPOS EM COMUM (tudo aqui foi dito em grupo para várias pessoas, nunca em conversa a dois):" in prompt
    assert "[2022-09-14 em grupo 'Rede de Escolas' (whatsapp)] CONTATO: Pessoal do grupo, saiu o edital" in prompt
    assert "Mensagem escrita por Paulo" not in prompt
    assert "PRIMEIRA CONVERSA REGISTRADA" in prompt
    assert "nunca descreva mensagem de grupo como conversa a dois" in prompt


def test_proportional_length_and_paragraph_preservation():
    assert story.length_spec(1_200, 1)[0] == (80, 150)
    assert story.length_spec(20_000, 4)[0] == (150, 280)
    assert story.length_spec(80_000, 8)[0] == (240, 360)
    assert story.length_spec(200_000, 12)[0] == (300, 450)

    multi = (
        "# Resumo\n\n"
        "**Ana Lima** é professora em São Paulo. Não está claro o grau de proximidade.\n\n"
        "Vocês trabalharam juntos num livro sobre escolas públicas em 2016.\n\n"
        "Hoje seguem próximos, com último café em setembro de 2025."
    )
    cleaned = story._clean(multi)
    paras = cleaned.split("\n\n")
    assert len(paras) == 3
    assert paras[0] == "Ana Lima é professora em São Paulo."
    assert paras[1] == "Vocês trabalharam juntos num livro sobre escolas públicas em 2016."
    assert paras[2] == "Hoje seguem próximos, com último café em setembro de 2025."


def test_unbacked_dates_and_years_are_caught_without_a_model():
    input_data = (
        "HOJE: 2026-11-23\n\n"
        "CONTATO AO LONGO DO TEMPO: primeiro contato em 2010-03-02; último contato em 2025-09-01.\n"
        "MENSAGENS POR ANO:\n2010: e-mail 2\n2016: e-mail 1\n2025: e-mail 1\n"
        "FICHAS:\n- agenda: aniversário: 10 dez 1984\n\n"
        + story.INSTRUCTIONS.format(name="Ana", min_words=80, max_words=150, paragraphs="1 ou 2 parágrafos curtos")
    )
    # Valid prose reformulations of dates present in input_data:
    assert story.unbacked_dates(
        "Ana nasceu em 10 de dezembro de 1984. Vocês se conheceram em março de 2010, "
        "conversaram nos anos 2010 e voltaram a falar em 1 de setembro de 2025.",
        input_data,
    ) == []
    # English modal "may" and "ago" do not misfire as May or August:
    assert story.unbacked_dates(
        "You may have met in March 2010, and spoke again a year ago in September 2025.",
        input_data,
    ) == []
    # Invented year, invented month, and invented day are all caught deterministically:
    assert story.unbacked_dates("Trabalharam juntos em 2019.", input_data) == ["2019"]
    assert story.unbacked_dates("O último café foi em julho de 2025.", input_data) == ["2025-07"]
    assert story.unbacked_dates("O encontro foi em 22 de setembro de 2025.", input_data) == ["2025-09-22"]


def test_sentence_verification_drops_unbacked_lines_and_flags_over_one_third():
    data = "HOJE: 2026-11-23\n\nNOTAS:\n- 2016-07: escreveram um livro juntos.\n- 2025-09: tomaram café."
    draft = (
        "Ana é professora e escreve sobre educação. "
        "Em 2016 publicaram um capítulo juntos. "
        "Ela morou cinco anos em Tóquio estudando arquitetura.\n\n"
        "Hoje continuam em contato próximo, com café em setembro de 2025."
    )
    judged: list[str] = []

    def fake_noul(model, state, question, num_ctx=0, system=None):
        judged.append((model, question))
        return 0.12 if "Tóquio" in question else 0.91

    verified, dropped, total = story.verify_sentences(draft, data, reader="leitor-moe", ask=fake_noul)
    assert (dropped, total) == (1, 4)  # 1/4 <= 1/3 -> clean, no alert
    assert "Tóquio" not in verified and "\n\n" in verified
    assert all(m == "leitor-moe" for m, _ in judged)

    # Now 2 out of 3 sentences fail verification (2/3 > 1/3) -> flags "pouco_apoio".
    def strict_noul(model, state, question, num_ctx=0, system=None):
        return 0.10 if ("Tóquio" in question or "professora" in question) else 0.88

    prompt = data + "\n\nTAREFA: escreva a história de 80 a 150 palavras."
    long_enough = (
        "Ana é professora universitária titular com longa carreira acadêmica internacional e muitos prêmios, "
        + ("atuação constante em conselhos editoriais, " * 5) + "reconhecida na área. "
        "Ela estudou em Tóquio por muitos anos trabalhando com projetos de arquitetura escolar experimental. "
        "\n\nEm 2016 vocês escreveram um capítulo juntos e hoje seguem conversando com frequência, "
        + ("combinando encontros e revisões detalhadas de capítulos sobre escolas, " * 5)
        + "com um café recente em setembro de 2025."
    )
    out_text, flags = story.write(
        "escritor-denso", prompt, set(),
        verify_context=prompt, reader="leitor-moe",
        chat=lambda m, msgs, **kw: long_enough,
        ask=strict_noul,
    )
    assert "Tóquio" not in out_text and "professora" not in out_text
    assert "pouco_apoio" in flags


def test_old_story_is_never_deleted_when_rewrite_is_empty_or_fails(tmp_path, monkeypatch):
    path = tmp_path / "keep_old.db"
    c = sqlite3.connect(path)
    archive(c)
    story.ensure_schema(c)
    c.execute(
        "INSERT INTO person_story(uid, text, model, input_hash, created_at, flags, lang) "
        "VALUES ('p3', 'História anterior válida.', 'antigo', 'velho', 1700000000, '[]', 'pt')"
    )
    c.commit()
    c.close()
    monkeypatch.setattr(db, "DB", path)
    monkeypatch.setattr(owner, "facts", lambda *a, **k: "")

    # 1. Writer returns empty text (e.g. exhausted tokens thinking) -> failure, old story stays!
    res = story.write_stories(
        limit=1,
        today="2026-11-23",
        chat=lambda m, msgs, **kw: "- nota" if "notas curtas" in msgs[0]["content"] else (_ for _ in ()).throw(ollama.EmptyResponse("vazio")),
    )
    assert res == {"written": 0, "current": 0, "failed": 1}
    c = sqlite3.connect(path)
    assert c.execute("SELECT text, model FROM person_story WHERE uid = 'p3'").fetchone() == (
        "História anterior válida.", "antigo"
    )
    c.close()

    # 2. Reader rejects every sentence (p < 0.3) -> failure, old story stays!
    res2 = story.write_stories(
        limit=1,
        today="2026-11-23",
        chat=lambda m, msgs, **kw: "- nota" if "notas curtas" in msgs[0]["content"] else ("Frase inventada sem base. " * 15),
        ask=lambda *a, **kw: 0.05,
    )
    assert res2 == {"written": 0, "current": 0, "failed": 1}
    c = sqlite3.connect(path)
    assert c.execute("SELECT text, model FROM person_story WHERE uid = 'p3'").fetchone() == (
        "História anterior válida.", "antigo"
    )
    c.close()


def test_reader_and_writer_models_and_routine_messages_vs_outdated(tmp_path, monkeypatch, capsys):
    path = tmp_path / "freshness.db"
    c = sqlite3.connect(path)
    archive(c)
    c.close()
    monkeypatch.setattr(db, "DB", path)
    monkeypatch.setattr(owner, "facts", lambda *a, **k: "")
    settings.save({"story_reader_model": "moe-fast:latest", "story_writer_model": "dense-writer:28b", "story_people": 2})

    used_models: list[tuple[str, str]] = []
    valid_story = (
        "Paulo enviou mensagens carinhosas desde 2008 e combinou visitas em família em 2012 e no Natal de 2023.\n\n"
        "Em novembro de 2025 vocês combinaram passar o feriado juntos, mantendo contato próximo até hoje. "
        + ("Detalhes adicionais confirmados nas notas da correspondência ao longo dos anos. " * 6)
    )

    def fake_chat(model, messages, **kw):
        role = "reader" if "notas curtas" in messages[0]["content"] else "writer"
        used_models.append((role, model))
        if role == "reader":
            return "- 2008..2025: conversas familiares entre EU e CONTATO."
        return valid_story

    checked_models: list[str] = []

    def fake_noul(model, state, question, num_ctx=0, system=None):
        checked_models.append(model)
        return 0.92

    # Before writing: status reports 0 written, 2 missing, 0 outdated, without calling any model.
    c = sqlite3.connect(path)
    st0 = story.story_status(c, today="2025-11-10")
    c.close()
    assert (st0["target"], st0["written"], st0["missing"], st0["outdated"]) == (2, 0, 2, 0)
    assert used_models == [] and checked_models == []

    # Write top 2 (uses story_people=2, reader=moe-fast:latest, writer=dense-writer:28b).
    res = story.write_stories(today="2025-11-10", chat=fake_chat, ask=fake_noul)
    assert res == {"written": 2, "current": 0, "failed": 0}
    assert ("reader", "moe-fast:latest") in used_models
    assert ("writer", "dense-writer:28b") in used_models
    assert set(checked_models) == {"moe-fast:latest"}

    # A short routine message on the next day (same quarter, < RELEVANT_NEW_CHARS) does NOT mark p3 outdated!
    c = sqlite3.connect(path)
    c.execute("INSERT INTO messages(id, ts, subject, body_new) VALUES (99, ?, '', 'Combinado, até amanhã!')", (ts("2025-11-11"),))
    c.execute("INSERT INTO message_flags VALUES (99, 0, 0, 0, 0, 0, 0, 0, 1)")
    c.execute("INSERT INTO message_addresses VALUES (99, 3, 'from', NULL), (99, 1, 'to', NULL)")
    c.execute("UPDATE closeness SET last_day = '2025-11-11', days = days + 1 WHERE person_id = 3")
    c.commit()
    st_routine = story.story_status(c, today="2025-11-12")
    c.close()
    assert st_routine["outdated"] == 0 and st_routine["current"] == 2

    used_models.clear()
    assert story.write_stories(outdated_only=True, today="2025-11-12", chat=fake_chat, ask=fake_noul) == {
        "written": 0, "current": 0, "failed": 0,
    }
    assert used_models == []

    # Now a relevant new block (>= RELEVANT_NEW_CHARS) arrives for p3; p2 remains without a story (missing=1 if limit=3).
    c = sqlite3.connect(path)
    big_body = "Relato detalhado da viagem e novos planos de trabalho " * 90  # > 4,500 chars
    c.execute("INSERT INTO messages(id, ts, subject, body_new) VALUES (100, ?, 'Planos', ?)", (ts("2025-11-15"), big_body))
    c.execute("INSERT INTO message_flags VALUES (100, 0, 0, 0, 0, 0, 0, 0, 1)")
    c.execute("INSERT INTO message_addresses VALUES (100, 3, 'from', NULL), (100, 1, 'to', NULL)")
    c.commit()
    st_big = story.story_status(c, limit=3, today="2025-11-16")
    c.close()
    assert st_big["outdated"] == 1 and st_big["missing"] == 1 and st_big["outdated_uids"] == ["p3"]

    # `--outdated` (`outdated_only=True`) refreshes ONLY p3 (who changed), NOT p2 (who has no story yet) nor p4 (current)!
    capsys.readouterr()
    story.print_status(limit=3, today="2025-11-16")
    status_line = capsys.readouterr().out
    assert "2 escritas (1 em dia, 1 atrasadas)" in status_line and "1 sem história" in status_line

    res_out = story.write_stories(limit=3, outdated_only=True, today="2025-11-16", chat=fake_chat, ask=fake_noul)
    assert res_out == {"written": 1, "current": 0, "failed": 0}
    c = sqlite3.connect(path)
    assert story.story_of(c, "p2") is None  # missing story untouched by --outdated
    assert story.story_status(c, limit=3, today="2025-11-16")["outdated"] == 0
    c.close()


def test_write_stories_reports_how_many_people_exceeded_the_cap(tmp_path, monkeypatch, capsys):
    path = tmp_path / "capped.db"
    c = sqlite3.connect(path)
    archive(c)
    c.close()
    monkeypatch.setattr(db, "DB", path)
    monkeypatch.setattr(owner, "facts", lambda *a, **k: "")
    monkeypatch.setattr(story_notes, "PERSON_CAP_CHARS", 120)
    # Patch prepare_person default via wrapper so person 3 (>120 chars) exceeds the cap.
    orig_prepare = story_notes.prepare_person
    monkeypatch.setattr(
        story_notes, "prepare_person",
        lambda con, pid, **kw: orig_prepare(con, pid, **{**kw, "cap": 120}),
    )
    valid = "Paulo manteve contato familiar desde 2008 até novembro de 2025. " + ("Fato registrado nas notas. " * 18)
    story.write_stories(
        limit=1,
        today="2026-11-23",
        chat=lambda m, msgs, **kw: "- 2008..2025: notas." if "notas curtas" in msgs[0]["content"] else valid,
        ask=lambda *a, **kw: 0.9,
    )
    out = capsys.readouterr().out
    assert "1 pessoa passou do teto de correspondência" in out


def test_what_moves_on_every_update_does_not_make_a_story_outdated():
    old = story._steady("- Coral Quimera (membro central, 40 pessoas)", "- twitter (@quimera, lido em 2025-01-02): bio: canto")
    new = story._steady("- Coral Quimera (membro central, 41 pessoas)", "- twitter (@quimera, lido em 2025-03-04): bio: canto")
    assert old == new
    assert story._steady("- Outro (membro central, 40 pessoas)", "") != story._steady("- Coral (membro central, 40 pessoas)", "")


def test_a_story_is_outdated_by_how_much_was_written_not_by_what_fits_the_reading_cap():
    token = story.format_freshness_token("abc", 400_000)
    assert story.is_story_fresh(token, "abc", 401_000)
    assert not story.is_story_fresh(token, "abc", 405_000)
    assert not story.is_story_fresh(token, "abd", 400_000)
    assert not story.is_story_fresh("0123456789abcdef", "0123456789abcdef", 0)   # stories from before


def test_a_relation_the_owner_stated_reaches_the_story_and_backs_it(con):
    """His word on the tie between him and her, and between her and someone else."""
    from contacts import relations

    interactions.ensure(con)
    before = story.freshness_state(con, 2, model="m", today="2025-01-01")[0]
    db.ddl(con, relations.SCHEMA)
    con.execute("INSERT INTO owner_relations(ident_a, ident_b, relation, created_at, holder) VALUES (1, 2, 'prima', 5, 2)")
    con.execute("INSERT INTO owner_relations(ident_a, ident_b, relation, created_at, holder) VALUES (2, 3, 'irma', 6, 2)")
    con.commit()
    prompt, _name, supported, _last = story.build_prompt(con, 2, about="", notes="- nota")
    assert "vínculo específico confirmado por você: prima" in prompt and "familia" in supported
    assert "confirmado por você: irmã de Paulo" in prompt
    assert story.freshness_state(con, 2, model="m", today="2025-01-01")[0] != before
