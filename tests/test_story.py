"""Relationship stories on a synthetic archive: invented people and messages only.
The model is replaced by a stand-in; nothing here reads real data or calls Ollama."""

import json
import sqlite3
from datetime import datetime, timezone

import pytest

from contacts import classify, db, i18n, owner, story, topics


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
    calls = []
    text = "Ana Lima é professora e amiga de longa data. " + " ".join(["fato"] * 120)
    monkeypatch.setattr(topics, "chat", lambda model, messages, **kw: calls.append(messages) or text)
    story.write_stories(limit=2)
    assert len(calls) == 2
    assert "HOJE: " in calls[0][1]["content"] and "Estudei física." in calls[0][1]["content"]
    c = sqlite3.connect(path)
    rows = c.execute("SELECT uid, model, flags FROM person_story ORDER BY uid").fetchall()
    # the two first by MAX(today, peak * 0.6): the father (40) and the ex-girlfriend (60 * 0.6)
    assert rows == [("p3", story.MODEL, "[]"), ("p4", story.MODEL, "[]")]
    assert story.story_of(c, "p3")["text"] == text and story.story_of(c, "p2") is None
    c.close()
    story.write_stories(limit=2)                     # nothing changed: nothing rewritten
    assert len(calls) == 2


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
    monkeypatch.setattr(topics, "chat", lambda model, messages, **kw: calls.append(messages) or text)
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
    text = "Vocês foram sócios numa consultoria entre 2010 e 2014. " + " ".join(["fato"] * 120)
    monkeypatch.setattr(topics, "chat", lambda model, messages, **kw: calls.append(messages) or text)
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


# --- Portuguese prompt byte-for-byte & hash invariance (Rule 1) --------------------------------

LEGACY_PT_SYSTEM = (
    "Você escreve resumos factuais e cuidadosos sobre relações pessoais, para o próprio dono de um arquivo "
    "privado de mensagens. Você só afirma o que os dados mostram; o que não sabe, simplesmente não conta. "
    "Responda só com o texto pedido, em português do Brasil."
)

LEGACY_PT_INSTRUCTIONS = """TAREFA: escreva a história da relação entre você (o dono do arquivo) e {name}, em português, num único texto corrido de 120 a 220 palavras, sem títulos, sem listas e sem copiar trechos. Fale de {name} na terceira pessoa e trate o dono por "você".

Cubra, nesta ordem, só o que os dados mostram (pule o que não houver, sem dizer que falta):
1. Quem é {name} (profissão, empresa, cidade).
2. Como e quando vocês se conheceram e em que contextos (trabalho, estudo, família, amigos), com os anos.
3. Os períodos de mais contato, os projetos e os interesses em comum.
4. Por último, como a relação está hoje: ativa, esfriou ou acabou, com a data do último contato. O presente pesa mais que o passado.

REGRAS OBRIGATÓRIAS:
- Não invente. Cada afirmação precisa estar apoiada no que você disse, nas fichas ou nos trechos. Sem apoio, não afirme: deixe de fora.
- O que VOCÊ MESMO DISSE é verdade e vale mais que tudo, inclusive que o classificador.
- Parentesco, namoro ou casamento e sociedade só podem ser afirmados se você disse ou se um trecho mostra isso de forma explícita entre EU e o CONTATO. Carinho ("amor", "querida", "beijos", "saudades") é comum entre amigos e parentes no Brasil e não prova namoro. Sobrenome igual não prova grau de parentesco. O CONTATO falar do pai, da esposa ou do sócio de alguém não faz dele essa pessoa.
- Papéis que vêm só do classificador são palpites: diga "provavelmente" e nunca os trate como certos; os marcados como improváveis não são fatos. Não mencione o classificador, probabilidades nem porcentagens.
- Date cada papel. Um papel do passado (namoro, sociedade, emprego, orientação) é contado no passado e com os anos ("foram sócios por volta de 2010 a 2014"), nunca como se fosse atual. Quem não fala com você há anos não é descrito como próximo hoje.
- Não escreva frases sobre o que falta ou não está claro ("não há informações sobre a profissão", "não está claro o grau de proximidade"): conte só o que se sabe.
- Não escreva e-mails, telefones nem endereços."""

LEGACY_PT_FIX = {
    "sem_prova": "Você afirmou {what} sem prova nos dados. Retire essa afirmação ou diga que não está claro.",
    "curto": "O texto ficou curto demais ({n} palavras); escreva entre 120 e 220 palavras, só com o que os dados mostram.",
    "longo": "O texto ficou longo demais ({n} palavras); reduza para no máximo 220 palavras.",
}

LEGACY_PT_CLAIM_WORDS = {
    "familia": "parentesco entre você e o contato",
    "romance": "um relacionamento amoroso entre vocês",
    "socio": "uma sociedade entre vocês",
}

# Frozen before M1 edits: exact prompt SHA-256 and input_hash for synthetic people 2, 3, 4 on 2026-11-23.
LEGACY_PT_BASELINES = {
    2: ("5ee87139b07a3f51", "1e33802ff5e8f40cb759af930d8f2033dcc1bde8c0e2c824991214f36f7299ca"),
    3: ("af684f1d8150af50", "cacfd19a64c27bc4cb0e377c4c4d3783e9ec1fdf1622ca1d2932a088c2c67679"),
    4: ("fff3d2952327cd4d", "19aa4c19601c458cadd6bc22a5cabc5d2dec1949ff5596cba0379bd25ab0d8e0"),
}


def test_pt_prompts_and_hashes_remain_byte_for_byte_identical(con):
    import hashlib

    assert story.SYSTEM == LEGACY_PT_SYSTEM
    assert story.INSTRUCTIONS == LEGACY_PT_INSTRUCTIONS
    assert story.FIX == LEGACY_PT_FIX
    assert story.CLAIM_WORDS == LEGACY_PT_CLAIM_WORDS
    for pid, (want_hash, want_sha) in LEGACY_PT_BASELINES.items():
        prompt, _, _, last = story.build_prompt(con, pid, about="")
        assert hashlib.sha256(prompt.encode()).hexdigest() == want_sha
        assert story.build_prompt(con, pid, about="", lang="pt")[0] == prompt
        assert story.input_hash("gemma", prompt, last, "2026-11-23") == want_hash
        assert story.input_hash("gemma", prompt, last, "2026-11-23", lang="pt") == want_hash
        # Output language enters the hash whenever lang != "pt" (even for the same prompt text).
        en_h = story.input_hash("gemma", prompt, last, "2026-11-23", lang="en")
        it_h = story.input_hash("gemma", prompt, last, "2026-11-23", lang="it")
        es_h = story.input_hash("gemma", prompt, last, "2026-11-23", lang="es")
        assert len({want_hash, en_h, it_h, es_h}) == 4


# --- English, Italian, Spanish prompts & protocol markers (Rule 2) -----------------------------

def test_english_it_es_prompts_preserve_protocol_markers(con):
    from contacts import markers

    prompt_en, name, supported, last = story.build_prompt(con, 2, about="", lang="en")
    assert name == "Ana Lima" and last == "2025-09-01" and supported == set()
    assert f"THE CONTACT: Ana Lima (appears as {markers.CONTACT} in the excerpts)" in prompt_en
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
    monkeypatch.setattr(topics, "chat", lambda model, messages, **kw: calls.append(messages) or en_text)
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
    monkeypatch.setattr(topics, "chat", lambda model, messages, **kw: calls.append(messages) or text)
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
