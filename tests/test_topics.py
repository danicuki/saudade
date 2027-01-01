"""Topics on a synthetic archive: invented people, invented text, vectors built by hand.
No model is called: labelling and embedding are replaced by stand-ins."""

import hashlib
import json
import sqlite3
from datetime import datetime, timezone

import numpy as np
import pytest

from contacts import db, embed, evaluate, topics

NOW = int(datetime(2026, 11, 20, tzinfo=timezone.utc).timestamp())
DAY = 86400
YEAR = 365 * DAY
rng = np.random.default_rng(7)


def direction(n: int) -> np.ndarray:
    v = np.zeros(embed.DIM, dtype=np.float32)
    v[n] = 1.0
    return v


FOOTBALL, PHYSICS, SMALLTALK = direction(0), direction(1), direction(2)
TEXT = {
    0: "Viu o jogo de ontem? O time jogou muito bem no segundo tempo e o gol de falta foi lindo demais.",
    1: "Revisei a seção sobre emaranhamento quântico do artigo, as desigualdades de Bell estão certas agora.",
    2: "EU: ok, chego às 10h amanhã na portaria do prédio\nCONTATO: beleza, te espero lá embaixo então",
}


def vec(topic: np.ndarray) -> bytes:
    v = topic + 0.05 * rng.standard_normal(embed.DIM).astype(np.float32)
    return (v / np.linalg.norm(v)).astype(np.float16).tobytes()


def archive() -> sqlite3.Connection:
    """Owner (person 1); Ana (2) writes about football by email; Beto (3) chats about
    physics on a messenger; Caio (4) talked football long ago and physics lately.
    Everybody also has small talk."""
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.REGISTRY_SCHEMA + db.PEOPLE_SCHEMA + db.RAW_SCHEMA
                      + embed.SCHEMA + """
        CREATE TABLE message_flags (message_id INTEGER, from_me, is_sent, is_draft, is_spam, is_trash, is_chat,
                                    is_bulk, n_rcpt);
        INSERT INTO people(id, uid, name, is_me) VALUES (1, 'pme', 'Eu Mesmo', 1), (2, 'pana', 'Ana Teste', 0),
            (3, 'pbeto', 'Beto Teste', 0), (4, 'pcaio', 'Caio Teste', 0);
        INSERT INTO addresses(id, email, domain) VALUES (1, 'eu@example.com', 'example.com'),
            (2, 'ana@example.com', 'example.com'), (4, 'caio@example.com', 'example.com');
        INSERT INTO identities(id, kind, value) VALUES (1, 'email', 'eu@example.com'), (2, 'email', 'ana@example.com'),
            (3, 'phone', '+5511900000003'), (4, 'email', 'caio@example.com');
        INSERT INTO person_identities VALUES (1, 1), (2, 2), (3, 3), (4, 4);
        INSERT INTO chat_threads(id, source, is_group) VALUES (1, 'signal', 0);
        INSERT INTO chat_members VALUES (1, 3);
    """)
    mid = 0

    def email(address: int, from_me: int, topic: int, ts: int) -> None:
        nonlocal mid
        mid += 1
        con.execute("INSERT INTO messages(id, ts, subject, body_new) VALUES (?, ?, 'assunto', ?)", (mid, ts, TEXT[topic]))
        con.execute("INSERT INTO message_flags VALUES (?, ?, ?, 0, 0, 0, 0, 0, 1)", (mid, from_me, from_me))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', NULL)", (mid, 1 if from_me else address))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', NULL)", (mid, address if from_me else 1))
        text = embed._clip(f"assunto\n{TEXT[topic]}")
        con.execute("INSERT INTO units(kind, key, message_id, ts, from_me, n_chars, text_hash, vector)"
                    " VALUES ('email', ?, ?, ?, ?, ?, ?, ?)",
                    (f"email:{mid}", mid, ts, from_me, len(text), hashlib.sha256(text.encode()).hexdigest()[:16],
                     vec((FOOTBALL, PHYSICS, SMALLTALK)[topic])))

    def chat_day(topic: int, ts: int, owner_writes: bool) -> None:
        day = datetime.fromtimestamp(ts, timezone.utc).date().isoformat()
        lines = TEXT[topic].split("\n") if topic == 2 else [("EU: " if owner_writes else "CONTATO: ") + TEXT[topic]]
        for n, line in enumerate(lines):
            from_me = line.startswith("EU: ")
            con.execute("INSERT INTO chat_messages(thread_id, ts, from_me, kind, text) VALUES (1, ?, ?, 'text', ?)",
                        (ts + n, int(from_me), line.split(": ", 1)[1]))
        text = embed._clip("\n".join(lines))
        con.execute("INSERT INTO units(kind, key, thread_id, ts, n_chars, text_hash, vector)"
                    " VALUES ('chat_day', ?, 1, ?, ?, ?, ?)",
                    (f"chat:1:{day}", ts, len(text), hashlib.sha256(text.encode()).hexdigest()[:16],
                     vec((FOOTBALL, PHYSICS, SMALLTALK)[topic])))

    for n in range(12):
        email(2, n % 2, 0, NOW - (n + 1) * 30 * DAY)                   # Ana: football, both ways
        email(2, 0, 2, NOW - (n + 1) * 31 * DAY)                       # and small talk
        chat_day(1, NOW - (n + 1) * 20 * DAY, owner_writes=n % 3 == 0)  # Beto: physics on a messenger
        chat_day(2, NOW - (n + 1) * 21 * DAY - 3 * 3600, owner_writes=True)
        email(4, 0, 0, NOW - 12 * YEAR - n * DAY)                      # Caio: football twelve years ago,
        email(4, 1, 1, NOW - (n + 1) * 15 * DAY)                       # physics now
    con.execute("INSERT INTO units(kind, key, message_id, ts, from_me, n_chars, text_hash, vector)"
                " VALUES ('email', 'email:999', 999, ?, 0, 12, 'x', ?)", (NOW, vec(FOOTBALL)))  # near-empty: ignored
    con.commit()
    return con


def cluster_of(con, axis: int) -> int:
    rows = con.execute("SELECT id, centroid FROM topic_clusters").fetchall()
    return max(rows, key=lambda r: np.frombuffer(r[1], dtype=np.float32)[axis])[0]


def test_build_without_model_gives_clusters_people_and_owner_profile():
    con = archive()
    topics.build(con, labels=False, k=3, now=NOW)
    assert con.execute("SELECT COUNT(*), SUM(size) FROM topic_clusters").fetchone() == (3, 72)  # 6 a month × 12
    assert con.execute("SELECT COUNT(*) FROM topic_clusters WHERE label IS NOT NULL").fetchone()[0] == 0
    football, physics = cluster_of(con, 0), cluster_of(con, 1)
    assert len({football, physics, cluster_of(con, 2)}) == 3
    # the owner is never a "person" here; everyone else has a vector
    assert [r[0] for r in con.execute("SELECT uid FROM person_vectors ORDER BY uid")] == ["pana", "pbeto", "pcaio"]
    top = dict(con.execute("SELECT uid, cluster_id FROM person_topics t WHERE share = "
                           "(SELECT MAX(share) FROM person_topics WHERE uid = t.uid)"))
    assert top["pbeto"] == physics
    # Caio talked football long ago and physics lately: today weighs more
    caio = dict(con.execute("SELECT cluster_id, share FROM person_topics WHERE uid = 'pcaio'"))
    assert caio[physics] > 0.9 and caio.get(football, 0) < 0.1
    vector = np.frombuffer(con.execute("SELECT vector FROM person_vectors WHERE uid = 'pana'").fetchone()[0], np.float16)
    assert abs(float(np.linalg.norm(vector.astype(np.float32))) - 1) < 1e-2
    # the owner's own subjects, per year, from what he wrote (emails from him, his chat lines)
    years = {r[0] for r in con.execute("SELECT DISTINCT year FROM owner_topics")}
    assert years and max(years) == 2026
    assert con.execute("SELECT SUM(share) FROM owner_topics WHERE year = 2026").fetchone()[0] == pytest.approx(1, abs=0.05)


def test_labels_noise_and_resume(monkeypatch):
    con = archive()
    calls = {"label": 0, "noul": 0}

    def fake_generate(model, system, prompt, **kw):
        calls["label"] += 1
        return '"Futebol."' if "gol de falta" in prompt else "Física quântica" if "Bell" in prompt else "Combinar encontros"

    unit_texts = {u[-1] for u in (*embed.email_units(con), *embed.chat_units(con))}

    def fake_noul(model, state, question, num_ctx=0, system=None):
        calls["noul"] += 1
        # one unit at a time, under a prompt that does not assume a single contact
        assert state in unit_texts
        assert question == topics.NOISE_QUESTION and system == topics.NOISE_SYSTEM and "CONTATO" not in system
        return 0.1 if "chego" in state else 0.9

    monkeypatch.setattr(topics, "generate", fake_generate)
    monkeypatch.setattr(evaluate, "noul", fake_noul)
    topics.build(con, labels=True, k=3, now=NOW)
    assert calls == {"label": 3, "noul": 12}       # each cluster's 4 samples (2 sources × 2) judged one by one
    labels = dict(con.execute("SELECT label, is_noise FROM topic_clusters"))
    assert labels == {"Futebol": 0, "Física quântica": 0, "Combinar encontros": 1}
    # small talk is nobody's interest
    noise = con.execute("SELECT id FROM topic_clusters WHERE is_noise = 1").fetchone()[0]
    assert not con.execute("SELECT 1 FROM person_topics WHERE cluster_id = ?", (noise,)).fetchone()
    assert [t["label"] for t in topics.topics_of(con, "pana")] == ["Futebol"]
    assert topics.topics_of(con, "pana")[0]["share"] == pytest.approx(1.0)

    topics.build(con, labels=True, now=NOW)  # same units: nothing is asked again
    assert calls == {"label": 3, "noul": 12}
    topics.build(con, labels=False, refit=True, k=3, now=NOW)  # refit, same samples: labels survive
    assert dict(con.execute("SELECT label, is_noise FROM topic_clusters")) == labels


def test_interrupted_labelling_keeps_what_was_done(monkeypatch):
    con = archive()
    asked = []

    def flaky(model, system, prompt, **kw):
        asked.append(prompt)
        if "Bell" in prompt and len(asked) <= 3:
            raise TimeoutError("model busy")
        return "Assunto"

    monkeypatch.setattr(topics, "generate", flaky)
    monkeypatch.setattr(evaluate, "noul", lambda m, state, q, n=0, system=None: 0.9)
    topics.build(con, labels=True, k=3, now=NOW)
    assert con.execute("SELECT COUNT(*) FROM topic_clusters WHERE label IS NULL").fetchone()[0] == 1
    topics.build(con, labels=True, now=NOW)           # only the cluster that failed is asked again
    assert len(asked) == 4
    assert con.execute("SELECT COUNT(*) FROM topic_clusters WHERE label IS NULL").fetchone()[0] == 0


def test_naming_topics_holds_no_write_lock_and_an_interruption_leaves_no_half_fit(monkeypatch):
    """What the clusters were fitted on is stored with the clusters, never before: naming them takes
    minutes of model work, and a run stopped in the middle must fit again, not keep the old clusters."""
    con = archive()
    topics.build(con, labels=False, k=3, now=NOW)
    before = con.execute("SELECT id, centroid FROM topic_clusters ORDER BY id").fetchall()
    fitted = db.get_meta(con, "topics_fit_space"), db.get_meta(con, "topics_fit_units")
    monkeypatch.setattr(embed, "SPACE", "another-model:64")
    open_transaction = []

    def stopped(model, system, prompt, **kw):
        open_transaction.append(con.in_transaction)
        if len(open_transaction) == 2:
            raise KeyboardInterrupt
        return "Assunto"

    monkeypatch.setattr(topics, "generate", stopped)
    monkeypatch.setattr(evaluate, "noul", lambda m, state, q, n=0, system=None: 0.9)
    with pytest.raises(KeyboardInterrupt):
        topics.build(con, labels=True, k=2, now=NOW)
    con.rollback()
    assert open_transaction == [False, False]
    assert con.execute("SELECT id, centroid FROM topic_clusters ORDER BY id").fetchall() == before
    assert (db.get_meta(con, "topics_fit_space"), db.get_meta(con, "topics_fit_units")) == fitted
    monkeypatch.setattr(topics, "choose_k", lambda X: 2)
    topics.build(con, labels=False, now=NOW)           # still the old model's clusters: fitted again
    assert con.execute("SELECT COUNT(*) FROM topic_clusters").fetchone()[0] == 2
    assert db.get_meta(con, "topics_fit_space") == "another-model:64"


def test_match_ranks_by_subject(monkeypatch):
    con = archive()
    monkeypatch.setattr(topics, "generate", lambda *a, **k: "Futebol" if "gol" in a[2] else "Física" if "Bell" in a[2] else "Conversa")
    monkeypatch.setattr(evaluate, "noul", lambda m, state, q, n=0, system=None: 0.1 if "chego" in state else 0.9)
    topics.build(con, labels=True, k=3, now=NOW)
    monkeypatch.setattr(topics, "embed_text", lambda text, prefix=topics.QUERY_PREFIX: PHYSICS)
    found = topics.match(con, "um texto sobre física")
    assert found and found[0][1] in ("pbeto", "pcaio") and found[0][3] == "Física"
    assert "pana" not in [f[1] for f in found[:2]] and "pme" not in [f[1] for f in found]
    assert all(0 < f[2] <= 1 for f in found)
    assert {f[1]: f[0] for f in found}["pbeto"] == 3       # person ids of the current build
    monkeypatch.setattr(topics, "embed_text", lambda text, prefix=topics.QUERY_PREFIX: FOOTBALL)
    assert topics.match(con, "um texto sobre futebol")[0][1] == "pana"
    con.execute("UPDATE people SET id = id + 100")  # `contacts people` renumbers; uids stay
    assert topics.match(con, "um texto sobre futebol")[0][:2] == (102, "pana")


def test_a_request_keeps_its_own_topics_while_another_loads_new_ones():
    """Two web requests read the same cache: loading a new build must not change, or empty, the data
    the first one is still scoring."""
    con = archive()
    topics.build(con, labels=False, k=3, now=NOW)
    held = topics._load(con)
    assert topics._load(con) is held                    # nothing changed: kept
    people, shape = list(held["uid"]), held["shares"].shape
    con.execute("DELETE FROM person_vectors WHERE uid = 'pana'")
    db.set_meta(con, "topics_built_at", NOW + 1)
    assert "pana" not in topics._load(con)["uid"]
    assert held["uid"] == people and held["shares"].shape == shape


def test_unit_text_rebuilds_what_was_embedded():
    con = archive()
    produced = {key: text for _, key, *_rest, text in (*embed.email_units(con), *embed.chat_units(con))}
    for kind, key, message_id, thread_id, text_hash in con.execute(
            "SELECT kind, key, message_id, thread_id, text_hash FROM units WHERE n_chars >= 80"):
        text = topics.unit_text(con, kind, key, message_id, thread_id)
        assert text == produced[key]
        assert hashlib.sha256(text.encode()).hexdigest()[:16] == text_hash


def test_representatives_are_spread_over_sources():
    cluster = np.zeros(10, dtype=int)
    sims = np.linspace(1, 0.5, 10)
    source = np.asarray(["a"] * 6 + ["b", "c", "d", "e"], dtype=object)
    assert topics.representatives(cluster, sims, source, 0, n=5, per_source=2) == [0, 1, 6, 7, 8]


def test_clean_label_and_cloud_refusal():
    assert topics.clean_label('"Mercado imobiliário."\n') == "Mercado imobiliário"
    assert topics.clean_label("Assunto: **futebol**") == "futebol"
    assert topics.clean_label("um nome comprido demais para um tema qualquer") == "um nome comprido demais para"
    with pytest.raises(SystemExit):
        topics.generate("gemma4:31b-cloud", "s", "p")


def test_a_new_embedding_model_redoes_vectors_and_clusters(monkeypatch):
    """Vectors of two models cannot be compared: a model switch empties them all, and the
    next topics build refits its clusters instead of keeping the old model's centroids."""
    con = archive()
    db.set_meta(con, "embed_space", "outro-modelo|Document: |512")
    n = con.execute("SELECT COUNT(*) FROM units WHERE vector IS NOT NULL").fetchone()[0]
    assert n and embed.ensure_space(con) is True
    assert con.execute("SELECT COUNT(*) FROM units WHERE vector IS NOT NULL").fetchone()[0] == 0
    assert embed.ensure_space(con) is False          # same model: nothing to redo

    con = archive()
    db.set_meta(con, "embed_space", embed.SPACE)
    topics.build(con, labels=False, k=3, now=NOW)
    assert db.get_meta(con, "topics_fit_space") == embed.SPACE
    fits = []
    real_fit = topics.fit
    monkeypatch.setattr(topics, "fit", lambda X, k: fits.append(k) or real_fit(X, k))
    topics.build(con, labels=False, now=NOW)         # same model, same archive: clusters kept
    assert fits == []
    monkeypatch.setattr(topics, "choose_k", lambda X: 3)
    db.set_meta(con, "topics_fit_space", "outro-modelo|Document: |512")
    topics.build(con, labels=False, now=NOW)         # clusters of another model: refit
    assert fits == [3]


def test_embed_drops_units_of_messages_that_are_gone(tmp_path, monkeypatch):
    """A re-import renumbers chat threads: the old days' units must leave, or their vectors
    stay in the topics of nobody."""
    mem = archive()
    path = tmp_path / "a.db"
    mem.backup(disk := sqlite3.connect(path))
    disk.execute("INSERT INTO units(kind, key, thread_id, ts, n_chars, text_hash, vector)"
                 " VALUES ('chat_day', 'chat:77:2020-01-01', 77, 0, 100, 'x', ?)", (vec(PHYSICS),))
    db.set_meta(disk, "embed_space", embed.SPACE)
    disk.commit()
    disk.close()
    monkeypatch.setattr(db, "DB", path)
    monkeypatch.setattr(embed, "_embed", lambda texts: np.stack([
        np.frombuffer(vec(SMALLTALK), dtype=np.float16) for _ in texts]))
    embed.embed()
    con = sqlite3.connect(path)
    assert con.execute("SELECT COUNT(*) FROM units WHERE key = 'chat:77:2020-01-01'").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM units WHERE key LIKE 'chat:1:%'").fetchone()[0] > 0


def test_renumbered_messages_and_chats_keep_labels_and_topics(monkeypatch):
    """A re-import renumbers chat threads and a re-ingest renumbers messages; `embed` then
    moves each unit to its new key and keeps its vector (tests/test_embed.py). The same
    samples under new numbers must not be labelled again, nor change anybody's topics."""
    con = archive()
    calls = {"label": 0, "noul": 0}
    monkeypatch.setattr(topics, "generate", lambda *a, **k: calls.__setitem__("label", calls["label"] + 1) or "Assunto")
    monkeypatch.setattr(evaluate, "noul", lambda m, state, q, n=0, system=None:
                        calls.__setitem__("noul", calls["noul"] + 1) or (0.1 if "chego" in state else 0.9))
    topics.build(con, labels=True, k=3, now=NOW)
    asked = dict(calls)
    clusters = sorted(con.execute("SELECT id, label, is_noise, sample_hash FROM topic_clusters"))
    profile = sorted(con.execute("SELECT uid, cluster_id, share FROM person_topics"))
    yearly = sorted(con.execute("SELECT year, cluster_id, share FROM owner_topics"))

    con.executescript("""
        UPDATE chat_threads SET id = 7 WHERE id = 1;
        UPDATE chat_members SET thread_id = 7 WHERE thread_id = 1;
        UPDATE chat_messages SET thread_id = 7 WHERE thread_id = 1;
        UPDATE messages SET id = id + 100;
        UPDATE message_flags SET message_id = message_id + 100;
        UPDATE message_addresses SET message_id = message_id + 100;
    """)
    units = con.execute("SELECT kind, key, message_id, thread_id, ts, from_me, n_chars, text_hash, vector FROM units"
                        " ORDER BY id DESC").fetchall()
    con.execute("DELETE FROM units")
    con.executemany(
        "INSERT INTO units(kind, key, message_id, thread_id, ts, from_me, n_chars, text_hash, vector)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(kind, f"email:{mid + 100}" if kind == "email" else key.replace("chat:1:", "chat:7:"),
          mid and mid + 100, tid and 7, *rest) for kind, key, mid, tid, *rest in units])
    produced = {key: text for _, key, *_rest, text in (*embed.email_units(con), *embed.chat_units(con))}
    assert {k for (k,) in con.execute("SELECT key FROM units WHERE n_chars >= 80")} <= set(produced)

    topics.build(con, labels=True, now=NOW)
    assert calls == asked                                  # no label or noise call
    assert sorted(con.execute("SELECT id, label, is_noise, sample_hash FROM topic_clusters")) == clusters
    assert sorted(con.execute("SELECT uid, cluster_id, share FROM person_topics")) == profile
    assert sorted(con.execute("SELECT year, cluster_id, share FROM owner_topics")) == yearly


def test_a_cluster_is_noise_when_fewer_than_half_of_its_samples_have_content(monkeypatch):
    monkeypatch.setattr(topics, "generate", lambda *a, **k: "Assunto")
    texts = ["a", "b", "c", "d"]
    for content, share, noise in ((set("abcd"), 1.0, False), (set("ab"), 0.5, False), (set("a"), 0.25, True),
                                  (set(), 0.0, True)):
        monkeypatch.setattr(evaluate, "noul", lambda m, state, q, n=0, system=None: 0.8 if state in content else 0.3)
        label, p_subject = topics.label_cluster(None, "gemma", texts)
        assert (label, p_subject) == ("Assunto", share) and (p_subject < 0.5) == noise


def test_build_warns_when_most_units_fall_in_noise(monkeypatch, capsys):
    con = archive()
    monkeypatch.setattr(topics, "generate", lambda *a, **k: "Assunto")
    monkeypatch.setattr(evaluate, "noul", lambda m, state, q, n=0, system=None: 0.9 if "Bell" in state else 0.1)
    topics.build(con, labels=True, k=3, now=NOW)
    out = capsys.readouterr().out
    assert "2 são ruído, com 67% das unidades" in out and "Aviso: 67% das unidades" in out
    con = archive()
    monkeypatch.setattr(evaluate, "noul", lambda m, state, q, n=0, system=None: 0.1 if "chego" in state else 0.9)
    topics.build(con, labels=True, k=3, now=NOW)
    out = capsys.readouterr().out
    assert "1 são ruído, com 33% das unidades" in out and "Aviso" not in out


def test_noul_takes_another_system_prompt_and_keeps_its_own_by_default(monkeypatch):
    import io
    import math
    import urllib.request

    bodies = []

    def fake_urlopen(request, timeout=0):
        if request.full_url.endswith("/api/show"):
            return io.BytesIO(b"{}")
        bodies.append(json.loads(request.data))
        answer = {"logprobs": [{"top_logprobs": [{"token": "sim", "logprob": math.log(0.75)},
                                                 {"token": "não", "logprob": math.log(0.25)}]}]}
        return io.BytesIO(json.dumps(answer).encode())

    from contacts import ollama

    monkeypatch.setattr(ollama, "_open", fake_urlopen)
    assert evaluate.noul("gemma", "trecho", "pergunta?") == pytest.approx(0.75)
    assert evaluate.noul("gemma", "trecho", "pergunta?", 8192, system="outro sistema") == pytest.approx(0.75)
    assert bodies[0]["messages"][0]["content"] == evaluate.NOUL_SYSTEM
    assert bodies[1]["messages"][0]["content"] == "outro sistema" and bodies[1]["options"]["num_ctx"] == 8192
    assert bodies[0]["messages"][1] == bodies[1]["messages"][1]


LEGACY_LABEL_SYSTEM_PT = "Você dá nomes curtos e concretos a assuntos. Responda só com o nome, em português."
LEGACY_LABEL_PROMPT_PT = (
    "Os trechos abaixo vêm de uma correspondência privada (e-mails e conversas) e foram agrupados por "
    "semelhança. Diga em 2 a 4 palavras, em português, o assunto que eles têm em comum (exemplos: "
    "'mercado imobiliário', 'receitas de bolo', 'futebol', 'viagens de bicicleta', 'combinar encontros'). "
    "Responda só com o nome do assunto, sem aspas e sem ponto final.\n\nTRECHOS:\n{samples}"
)
LEGACY_NOISE_SYSTEM_PT = (
    "Você responde perguntas sobre trechos de uma correspondência privada (e-mails e conversas). "
    "Baseie-se só no que está escrito. Responda apenas com uma palavra: sim ou não."
)
LEGACY_NOISE_QUESTION_PT = (
    "Este trecho trata de algum assunto de conteúdo (trabalho, estudo, projeto, interesse, notícia pessoal), "
    "e não só de cumprimento, agradecimento, combinar horário ou propaganda?"
)


def test_portuguese_prompts_and_sample_hash_are_byte_identical_to_legacy(monkeypatch):
    """Rule 1 (docs/I18N.md): existing PT prompts and hashes must stay byte-for-byte identical
    so existing Portuguese databases never re-label clusters."""
    assert topics.LABEL_SYSTEM == LEGACY_LABEL_SYSTEM_PT
    assert topics.LABEL_PROMPT == LEGACY_LABEL_PROMPT_PT
    assert topics.NOISE_SYSTEM == LEGACY_NOISE_SYSTEM_PT
    assert topics.NOISE_QUESTION == LEGACY_NOISE_QUESTION_PT

    seen = []

    def capture(model, system, prompt, **kw):
        seen.append((system, prompt))
        return "Futebol"

    monkeypatch.setattr(topics, "generate", capture)
    monkeypatch.setattr(evaluate, "noul", lambda m, state, q, n=0, system=None: 0.9)
    topics.label_cluster(None, "gemma", ["trecho um", "trecho dois"])
    assert seen == [(LEGACY_LABEL_SYSTEM_PT, LEGACY_LABEL_PROMPT_PT.format(samples="1. trecho um\n2. trecho dois"))]

    # Legacy hash formula on a real synthetic build in PT.
    con = archive()
    topics.build(con, labels=True, k=3, now=NOW)
    unit_hashes = dict(con.execute("SELECT text_hash, text_hash FROM units WHERE n_chars >= ?", (topics.MIN_CHARS,)))
    assert unit_hashes
    rows = con.execute("SELECT sample_hash FROM topic_clusters").fetchall()
    assert len(rows) == 3 and all(len(r[0]) == 16 for r in rows)

    sample = ["aaa111", "bbb222", "ccc333"]
    legacy_digest = hashlib.sha256("|".join([str(topics.VERSION), "gemma", *sample]).encode()).hexdigest()[:16]
    assert topics._sample_hash("gemma", sample, lang="pt") == legacy_digest
    assert topics._sample_hash("gemma", sample) == legacy_digest
    en_digest = topics._sample_hash("gemma", sample, lang="en")
    it_digest = topics._sample_hash("gemma", sample, lang="it")
    es_digest = topics._sample_hash("gemma", sample, lang="es")
    assert len({legacy_digest, en_digest, it_digest, es_digest}) == 4


def test_prompts_for_english_italian_and_spanish(monkeypatch):
    from contacts import i18n

    en_sys, en_prompt = topics.label_prompts("en")
    it_sys, it_prompt = topics.label_prompts("it")
    es_sys, es_prompt = topics.label_prompts("es")
    assert "in English" in en_sys and "in English" in en_prompt and "EXCERPTS:" in en_prompt
    assert "Write in Italian" in it_sys and "Write in Italian" in it_prompt and "EXCERPTS:" in it_prompt
    assert "Write in Spanish" in es_sys and "Write in Spanish" in es_prompt and "EXCERPTS:" in es_prompt

    seen = []
    noul_seen = []
    monkeypatch.setattr(topics, "generate", lambda m, s, p, **kw: seen.append((s, p)) or "Soccer")
    monkeypatch.setattr(evaluate, "noul", lambda m, state, q, n=0, system=None: noul_seen.append((system, q)) or 0.9)

    with i18n.using("en"):
        label, p_subj = topics.label_cluster(None, "gemma", ["great match yesterday"])
    assert label == "Soccer" and p_subj == 1.0
    assert seen == [(en_sys, en_prompt.format(samples="1. great match yesterday"))]
    # Noise judgement is analysis language: stays Portuguese regardless of interface language.
    assert noul_seen == [(LEGACY_NOISE_SYSTEM_PT, LEGACY_NOISE_QUESTION_PT)]


def test_legacy_migration_language_switch_preservation_and_rename(monkeypatch):
    """Existing PT labels migrate cleanly to label_lang='pt', are never deleted when the
    interface switches to English (even on labels=False or model failure), are flagged as
    other_language until renamed in EN, and switching back to PT reuses cached PT labels."""
    from contacts import i18n

    con = archive()
    calls = {"label": 0, "noul": 0}
    prompts = []

    def fake_generate(model, system, prompt, **kw):
        calls["label"] += 1
        prompts.append((system, prompt))
        if "in English" in system:
            return "Soccer" if "gol de falta" in prompt else "Quantum physics" if "Bell" in prompt else "Making plans"
        return "Futebol" if "gol de falta" in prompt else "Física quântica" if "Bell" in prompt else "Combinar encontros"

    def fake_noul(model, state, q, n=0, system=None):
        calls["noul"] += 1
        return 0.1 if "chego" in state else 0.9

    monkeypatch.setattr(topics, "generate", fake_generate)
    monkeypatch.setattr(evaluate, "noul", fake_noul)

    # 1. Build in PT, then simulate a pre-M2 database by stripping `label_lang` columns.
    topics.build(con, labels=True, k=3, now=NOW)
    assert calls == {"label": 3, "noul": 12}
    pt_rows = con.execute(
        "SELECT id, label, size, centroid, sample_hash, is_noise, p_subject, model FROM topic_clusters"
    ).fetchall()
    pt_labels = con.execute(
        "SELECT sample_hash, label, is_noise, p_subject, model FROM topic_labels"
    ).fetchall()
    con.executescript("""
        DROP TABLE topic_clusters;
        DROP TABLE topic_labels;
        CREATE TABLE topic_clusters (
            id INTEGER PRIMARY KEY, label TEXT, size INTEGER NOT NULL, centroid BLOB NOT NULL,
            sample_hash TEXT NOT NULL, is_noise INTEGER, p_subject REAL, model TEXT
        );
        CREATE TABLE topic_labels (
            sample_hash TEXT PRIMARY KEY, label TEXT NOT NULL, is_noise INTEGER NOT NULL,
            p_subject REAL NOT NULL, model TEXT NOT NULL
        );
    """)
    con.executemany("INSERT INTO topic_clusters VALUES (?, ?, ?, ?, ?, ?, ?, ?)", pt_rows)
    con.executemany("INSERT INTO topic_labels VALUES (?, ?, ?, ?, ?)", pt_labels)
    con.commit()

    # Read APIs work even before migration; in EN, legacy PT labels show as other_language=True.
    with i18n.using("en"):
        ana_pre = topics.topics_of(con, "pana")
        assert ana_pre == [{"label": "Futebol", "share": pytest.approx(1.0), "label_lang": "pt", "other_language": True}]
        assert topics.other_language_count(con) == 2
        assert topics.other_language_count(con, include_noise=True) == 3

    # Idempotent migration preserves every existing row as 'pt'.
    topics.ensure_schema(con)
    topics.ensure_schema(con)
    assert {r[0] for r in con.execute("SELECT label_lang FROM topic_clusters")} == {"pt"}
    assert {r[0] for r in con.execute("SELECT label_lang FROM topic_labels")} == {"pt"}

    # Re-running in PT hits the exact legacy hash: zero model calls.
    topics.build(con, labels=True, now=NOW)
    assert calls == {"label": 3, "noul": 12}

    # 2. Switch to English: labels=False and model failure must preserve existing PT labels.
    with i18n.using("en"):
        topics.build(con, labels=False, now=NOW)
        assert topics.topics_of(con, "pana")[0]["label"] == "Futebol"
        assert topics.topics_of(con, "pana")[0]["other_language"] is True
        assert topics.other_language_count(con) == 2

        monkeypatch.setattr(topics, "generate", lambda *a, **k: (_ for _ in ()).throw(TimeoutError("offline")))
        topics.build(con, labels=True, now=NOW)
        assert topics.topics_of(con, "pana")[0]["label"] == "Futebol"
        assert topics.other_language_count(con) == 2

        # With the local model available: renames in English, reuses calibrated noise (0 extra noul calls).
        monkeypatch.setattr(topics, "generate", fake_generate)
        prompts.clear()
        topics.build(con, labels=True, now=NOW)
        assert calls == {"label": 6, "noul": 12}
        assert len(prompts) == 3 and all("in English" in sys_p for sys_p, _ in prompts)
        assert topics.topics_of(con, "pana") == [
            {"label": "Soccer", "share": pytest.approx(1.0), "label_lang": "en", "other_language": False}
        ]
        assert topics.other_language_count(con) == 0
        assert topics.other_language_count(con, include_noise=True) == 0
        # Match cache was invalidated and serves the new English labels immediately.
        monkeypatch.setattr(topics, "embed_text", lambda text, prefix=topics.QUERY_PREFIX: PHYSICS)
        assert topics.match(con, "a paper on quantum physics")[0][3] == "Quantum physics"

        # Running again in EN reuses cached EN labels: zero model calls.
        topics.build(con, labels=True, now=NOW)
        assert calls == {"label": 6, "noul": 12}

    # 3. Switch back to PT: EN labels are flagged as other_language until rebuilt; rebuilding reuses cached PT!
    assert topics.topics_of(con, "pana") == [
        {"label": "Soccer", "share": pytest.approx(1.0), "label_lang": "en", "other_language": True}
    ]
    assert topics.other_language_count(con) == 2
    topics.build(con, labels=True, now=NOW)
    assert calls == {"label": 6, "noul": 12}
    assert topics.topics_of(con, "pana") == [
        {"label": "Futebol", "share": pytest.approx(1.0), "label_lang": "pt", "other_language": False}
    ]
    assert topics.other_language_count(con) == 0


def test_topics_cli_and_errors_translate_to_english(monkeypatch, capsys, tmp_path):
    from contacts import i18n

    with i18n.using("en"):
        with pytest.raises(SystemExit, match="runs off this machine; refused"):
            topics.generate("gemma4:31b-cloud", "s", "p")

    con = archive()
    monkeypatch.setattr(topics, "generate", lambda *a, **k: "Topic")
    monkeypatch.setattr(evaluate, "noul", lambda m, state, q, n=0, system=None: 0.9 if "Bell" in state else 0.1)
    with i18n.using("en"):
        topics.build(con, labels=True, k=3, now=NOW)
        out = capsys.readouterr().out
        assert "units with enough text" in out
        assert "Done in" in out and "Warning: 67% of units" in out

    # print_summary shows English noise tag and [other language: pt] when labels are PT.
    path = tmp_path / "topics.db"
    con_pt = archive()
    topics.build(con_pt, labels=True, k=3, now=NOW)
    con_pt.backup(disk := sqlite3.connect(path))
    disk.close()
    monkeypatch.setattr(db, "DB", path)
    with i18n.using("en"):
        topics.print_summary()
        summary = capsys.readouterr().out
        assert "noise" in summary and "[other language: pt]" in summary


def test_build_supports_explicit_it_and_es_output_languages(monkeypatch):
    con = archive()
    seen_systems = []
    monkeypatch.setattr(topics, "generate", lambda m, s, p, **kw: seen_systems.append(s) or "Calcio")
    monkeypatch.setattr(evaluate, "noul", lambda m, state, q, n=0, system=None: 0.9)

    topics.build(con, labels=True, k=3, now=NOW, lang="it")
    assert len(seen_systems) == 3 and all("Write in Italian" in s for s in seen_systems)
    assert {r[0] for r in con.execute("SELECT label_lang FROM topic_clusters")} == {"it"}
    assert topics.other_language_count(con, lang="it") == 0
    assert topics.other_language_count(con, lang="es") == 3

    seen_systems.clear()
    monkeypatch.setattr(topics, "generate", lambda m, s, p, **kw: seen_systems.append(s) or "Fútbol")
    topics.build(con, labels=True, now=NOW, lang="es")
    assert len(seen_systems) == 3 and all("Write in Spanish" in s for s in seen_systems)
    assert {r[0] for r in con.execute("SELECT label_lang FROM topic_clusters")} == {"es"}
    assert topics.other_language_count(con, lang="es") == 0
    assert topics.other_language_count(con, lang="it") == 3
