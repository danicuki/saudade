"""Content-addressed correspondence block cutting, year caps, merge reuse, decade condensation,
and orphan cleanup (`story_notes.py`). Synthetic archive only; zero real model calls."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

from contacts import classify, db, story_notes


def _ts(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp())


def _base_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.executescript(
        db.CURATED_SCHEMA
        + db.CHAT_SCHEMA
        + db.REGISTRY_SCHEMA
        + db.PEOPLE_SCHEMA
        + db.RAW_SCHEMA
        + db.CARD_SCHEMA
        + classify.PROFILE_SCHEMA
        + """
        CREATE TABLE message_flags (message_id INTEGER, from_me, is_sent, is_draft, is_spam, is_trash, is_chat,
                                    is_bulk, n_rcpt);
        INSERT INTO people(id, uid, name, is_me) VALUES (1, 'pme', 'Eu Mesmo', 1);
        INSERT INTO addresses(id, email, domain) VALUES (1, 'eu@example.com', 'example.com');
        INSERT INTO identities(id, kind, value) VALUES (1, 'email', 'eu@example.com');
        INSERT INTO person_identities VALUES (1, 1);
        """
    )
    return con


def _add_person(con: sqlite3.Connection, pid: int, name: str, email: str, mails: list[tuple[str, int, str]]) -> None:
    con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, 0)", (pid, f"p{pid}", name))
    con.execute("INSERT INTO addresses(id, email, domain) VALUES (?, ?, 'example.com')", (pid, email))
    con.execute("INSERT INTO identities(id, kind, value) VALUES (?, 'email', ?)", (pid, email))
    con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, pid))
    next_mid = (con.execute("SELECT COALESCE(MAX(id), 0) FROM messages").fetchone()[0] or 0) + 1
    for offset, (day, from_me, body) in enumerate(mails):
        mid = next_mid + offset
        con.execute("INSERT INTO messages(id, ts, subject, body_new) VALUES (?, ?, 'Assunto', ?)", (mid, _ts(day), body))
        con.execute("INSERT INTO message_flags VALUES (?, ?, ?, 0, 0, 0, 0, 0, 1)", (mid, from_me, from_me))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', NULL)", (mid, 1 if from_me else pid))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', NULL)", (mid, pid if from_me else 1))
    con.commit()


def test_block_cutting_never_crosses_open_year_and_new_message_only_changes_last_block():
    items = [
        # Closed large year (2020): > 24k chars -> 2 blocks, neither crosses into 2021
        (_ts("2020-03-10"), "[2020-03-10 e-mail] CONTATO: " + ("projeto " * 2000)),
        (_ts("2020-09-15"), "[2020-09-15 e-mail] EU: " + ("relatorio " * 1600)),
        # Two adjacent small closed years (2022 and 2023): deterministically join together
        (_ts("2022-05-01"), "[2022-05-01 e-mail] CONTATO: mudamos de escritorio em maio"),
        (_ts("2023-06-01"), "[2023-06-01 e-mail] EU: parabens pela mudanca nova"),
        # Open/current year (2026): small so far, yet NEVER merges with closed years; >24k splits inside 2026
        (_ts("2026-02-01"), "[2026-02-01 whatsapp] CONTATO: " + ("conversa " * 1800)),
        (_ts("2026-07-01"), "[2026-07-01 whatsapp] EU: " + ("detalhe " * 1800)),
    ]
    before = story_notes.cut_blocks(items, today="2026-12-20")
    assert len(before) == 5
    assert [(b.first_year, b.last_year) for b in before] == [
        (2020, 2020),
        (2020, 2020),
        (2022, 2023),
        (2026, 2026),
        (2026, 2026),
    ]
    assert all(len(b.text) <= story_notes.BLOCK_CHARS for b in before)

    # Appending a new message in 2026 changes ONLY the very last block; all earlier blocks stay byte-identical.
    after = story_notes.cut_blocks(
        [*items, (_ts("2026-12-21"), "[2026-12-21 whatsapp] CONTATO: combinamos o almoco de sexta")],
        today="2026-12-21",
    )
    assert len(after) == 5
    assert [b.digest("leitor", "pt") for b in after[:-1]] == [b.digest("leitor", "pt") for b in before[:-1]]
    assert after[-1].digest("leitor", "pt") != before[-1].digest("leitor", "pt")
    assert "almoco de sexta" in after[-1].text


def test_content_addressed_notes_reuse_everything_across_merges_and_renumbering():
    con = _base_db()
    # Person 2: email history from 2015..2016; Person 3: WhatsApp history from 2024..2026 (same real person before merge).
    _add_person(con, 2, "Marina Costa", "marina@antigo.example", [
        ("2015-04-10", 0, "Oi! Nos conhecemos na oficina de fotografia em Curitiba."),
        ("2016-08-22", 1, "Marina, ficaram otimas as fotos da viagem."),
    ])
    con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (3, 'p3', 'Marina C.', 0)")
    con.execute("INSERT INTO identities(id, kind, value) VALUES (30, 'whatsapp', '+5541999990001')")
    con.execute("INSERT INTO person_identities VALUES (3, 30)")
    con.execute("INSERT INTO chat_threads(id, source, is_group) VALUES (1, 'whatsapp', 0)")
    con.execute("INSERT INTO chat_members VALUES (1, 30)")
    con.executemany(
        "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text) VALUES (1, ?, ?, ?, 'text', ?)",
        [
            (_ts("2024-03-05"), 30, 0, "Voltei a morar em Curitiba este mes!"),
            (_ts("2026-10-12"), None, 1, "Vamos tomar um cafe semana que vem."),
        ],
    )
    con.commit()

    reader_calls: list[str] = []

    def fake_reader(model, messages, **_kw):
        user_msg = messages[-1]["content"]
        reader_calls.append(user_msg)
        if "fotografia" in user_msg:
            return "- 2015-04: CONTATO lembrou que se conheceram na oficina de fotografia em Curitiba."
        if "2024-03-05" in user_msg:
            return "- 2024-03: CONTATO contou que voltou a morar em Curitiba."
        return "- 2026-10: EU convidou para um café."

    notes_a, _, _ = story_notes.read_person_notes(con, 2, model="leitor", lang="pt", today="2026-12-23", chat=fake_reader)
    notes_b, _, _ = story_notes.read_person_notes(con, 3, model="leitor", lang="pt", today="2026-12-23", chat=fake_reader)
    assert "oficina de fotografia" in notes_a and "voltou a morar" in notes_b
    assert len(reader_calls) == 3  # 1 block for 2015-2016 + 1 block for 2024 + 1 block for 2026

    # Now merge person 3 into person 2 AND renumber person 2 -> person 99 (as `contacts people` does).
    reader_calls.clear()
    con.execute("DELETE FROM people WHERE id IN (2, 3)")
    con.execute("DELETE FROM person_identities WHERE person_id IN (2, 3)")
    con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (99, 'pmarina', 'Marina Costa', 0)")
    con.executemany("INSERT INTO person_identities VALUES (99, ?)", [(2,), (30,)])
    con.commit()

    merged_notes, _, used = story_notes.read_person_notes(
        con, 99, model="leitor", lang="pt", today="2026-12-23", chat=fake_reader
    )
    assert reader_calls == []  # ZERO model calls after merging and renumbering!
    assert "oficina de fotografia" in merged_notes and "voltou a morar" in merged_notes and "café" in merged_notes
    assert len(used) == 3


def test_per_person_cap_guarantees_year_floor_and_prefers_cues_and_longer_snippets():
    items = []
    # Year 2015: light year (1,200 chars) -> must keep 100% of its items thanks to the per-year floor.
    items.append((_ts("2015-05-01"), "[2015-05-01 e-mail] CONTATO: " + ("historia antiga " * 70)))
    # Year 2020: heavy year (25 items): 2 with kinship/partnership cues, 3 medium-long filler, 20 tiny filler.
    items.append((_ts("2020-02-10"), "[2020-02-10 e-mail] CONTATO: Oi irmao, nossa mae mandou um abraco da familia."))
    items.append((_ts("2020-06-15"), "[2020-06-15 e-mail] EU: Assinamos o contrato social como socios da consultoria."))
    for d in range(1, 21):
        items.append((_ts(f"2020-03-{d:02d}"), f"[2020-03-{d:02d} whatsapp] CONTATO: ok combinado valeu {d}"))
    for d in range(1, 4):
        items.append((_ts(f"2020-08-0{d}"), f"[2020-08-0{d} e-mail] EU: " + (f"detalhe longo {d} " * 120)))

    kept, capped = story_notes.cap_items(items, cap=4000, year_floor=1500, langs=("pt", "en"))
    assert capped is True
    assert sum(len(t) for _, t in kept) <= 4000
    joined = "\n".join(t for _, t in kept)
    # 2015 light year survived completely:
    assert "2015-05-01" in joined
    # Both cue-bearing messages in 2020 were preferred over short filler:
    assert "nossa mae mandou" in joined
    assert "contrato social como socios" in joined
    # Longer 2020 item preferred over short "ok combinado valeu" lines:
    assert "detalhe longo" in joined
    # Chronological order preserved:
    timestamps = [t for t, _ in kept]
    assert timestamps == sorted(timestamps)


def test_long_notes_condense_by_decade_and_orphan_cleanup_only_deletes_unreferenced():
    con = _base_db()
    mails = [
        ("2001-04-10", 0, " Trabalhamos no laboratorio " * 400),
        ("2005-09-12", 1, " Publicamos o relatorio " * 400),
        ("2014-03-18", 0, " Viajamos para o congresso " * 400),
        ("2026-06-01", 1, " Almoçamos na semana passada " * 100),
    ]
    _add_person(con, 2, "Beto Alves", "beto@example.com", mails)

    calls: list[str] = []

    def fake_chat(model, messages, **_kw):
        prompt = messages[-1]["content"]
        calls.append(prompt)
        if "Condense as notas" in prompt:
            return "- 2001..2005: EU e CONTATO trabalharam no laboratório e publicaram relatório."
        return "- nota detalhada: " + ("fato registrado com data " * 18)

    # Small block_chars + max_notes_chars forces multiple blocks across decades and decade condensation.
    prep = story_notes.prepare_person(con, 2, today="2026-12-23", block_chars=6000, small_year_chars=100)
    assert len(prep.blocks) == 4
    notes, _, used_hashes = story_notes.read_person_notes(
        con, 2, model="leitor", lang="pt", today="2026-12-23",
        max_notes_chars=900, chat=fake_chat, prepared=prep,
    )
    assert any("Condense as notas" in c for c in calls)
    assert "2001..2005" in notes
    assert len(notes) <= 900

    # Insert an orphan note in PT and a note in EN; pruning PT keeps used_hashes + EN note, removes only the PT orphan.
    con.execute(
        "INSERT INTO story_notes VALUES ('orfao_pt', 'leitor', 'pt', '1999-01-01', '1999-01-02', '- velho', 1)"
    )
    con.execute(
        "INSERT INTO story_notes VALUES ('nota_en', 'leitor', 'en', '2020-01-01', '2020-01-02', '- keep en', 1)"
    )
    con.commit()
    removed = story_notes.prune_orphans(con, used_hashes, langs={"pt"})
    assert removed == 1
    remaining = {r[0] for r in con.execute("SELECT block_hash FROM story_notes")}
    assert "orfao_pt" not in remaining
    assert "nota_en" in remaining
    assert used_hashes <= remaining


def test_a_long_decade_is_condensed_in_parts_and_the_latest_notes_are_never_cut():
    con = _base_db()
    _add_person(con, 2, "Contato Dois", "dois@example.org",
                [(f"2021-{m:02d}-10", m % 2, f"conversa {m} " + "palavra " * 330) for m in range(1, 13)]
                + [(f"2022-{m:02d}-10", m % 2, f"conversa {m} " + "palavra " * 330) for m in range(1, 13)])
    seen: list[str] = []

    def chat(model, messages, **options):
        asked = messages[-1]["content"]
        if "NOTAS DA DÉCADA" in asked:
            seen.append(asked)
            return "- condensado"
        return f"- nota {asked.count('conversa')} " + "detalhe " * 300

    prep = story_notes.prepare_person(con, 2, today="2025-01-01", block_chars=3000)
    notes, _, used = story_notes.read_person_notes(con, 2, model="m", chat=chat, prepared=prep, max_notes_chars=9000)
    assert len(seen) > 1 and all(len(x) < story_notes.CONDENSE_CHARS + 1000 for x in seen)
    assert all(f"[{b.period}]" in "".join(seen) for b in prep.blocks)      # every block reached the model
    assert len(notes) <= 9000
    # The pieces are found again, so a full pass never deletes them as orphans.
    con.execute("DELETE FROM story_notes")
    con.commit()

    fit = story_notes._fit("início " + "meio " * 1000 + "fim", 500)
    assert len(fit) <= 500 and fit.startswith("início") and fit.endswith("fim") and "[…]" in fit


def test_decade_parts_keep_every_note_and_their_hash_when_a_newer_block_arrives():
    blocks = [(story_notes.Block(f"2021-{m:02d}-01", f"2021-{m:02d}-28", 2021, 2021, "x"), f"nota {m} " + "a" * 6000)
              for m in range(1, 8)]
    before = story_notes._decade_parts(blocks[:6], "pt")
    after = story_notes._decade_parts(blocks, "pt")
    assert before[:-1] == after[:len(before) - 1]
    assert all(f"nota {m} " in "".join(p for p, _, _ in after) for m in range(1, 8))


def test_a_note_says_which_messages_it_came_from_and_the_writer_never_sees_the_numbers():
    con = _base_db()
    _add_person(con, 2, "Zilda Fictícia", "zilda@example.com", [
        ("2019-03-02", 0, "Comecei hoje na oficina de cerâmica da Vila Imaginária."),
        ("2019-04-10", 1, "Que bom! Passo lá no sábado para ver o forno."),
        ("2019-05-20", 0, "O forno quebrou e a feira de maio foi adiada."),
    ])
    prep = story_notes.prepare_person(con, 2, today="2026-11-20")
    (block,) = prep.blocks
    lines = block.text.split("\n")
    assert len(block.stamps) == len(lines) == 3
    assert list(block.stamps) == [_ts("2019-03-02"), _ts("2019-04-10"), _ts("2019-05-20")]
    assert block.numbered.split("\n") == [f"#{n} {line}" for n, line in enumerate(lines, start=1)]
    seen = []

    def reader(model, messages, **_):
        seen.append(messages[-1]["content"])
        return "- 2019-03: CONTATO começou na oficina de cerâmica (#1)\n- 2019-05: o forno quebrou e a feira foi adiada (#3)."

    text, _, hashes = story_notes.read_person_notes(con, 2, model="leitor", chat=reader, prepared=prep)
    assert "#2 [2019-04-10" in seen[0] and "(#12, #15)" in seen[0]
    assert "#" not in text and "feira foi adiada" in text
    assert story_notes.cached_notes(con, prep, model="leitor") == text
    # what is kept still points at the messages
    (stored,) = con.execute("SELECT notes FROM story_notes WHERE block_hash IN (SELECT value FROM json_each(?))",
                            (json.dumps(sorted(hashes)),)).fetchone()
    assert [story_notes.split_refs(line)[1] for line in stored.split("\n")] == [[1], [3]]


def test_the_numbers_at_the_end_of_a_note_are_read_in_the_ways_a_model_writes_them():
    split = story_notes.split_refs
    assert split("- 2019-04: EU viajei (#12, #15)") == ("- 2019-04: EU viajei", [12, 15])
    assert split("- 2019-04: EU viajei (#12 e #15).") == ("- 2019-04: EU viajei", [12, 15])
    assert split("- 2019-04: EU viajei [#7]") == ("- 2019-04: EU viajei", [7])
    assert split("- 2019-04: EU viajei (#3-#5)") == ("- 2019-04: EU viajei", [3, 4, 5])
    assert split("- 2019-04: EU viajei (#3) (#9)") == ("- 2019-04: EU viajei", [3, 9])
    assert split("- 2019-04: EU viajei (#1-#400)")[1] == [1, 400]     # points at nothing in particular
    assert split("- 2019-04: EU viajei (#12 #15, 17)") == ("- 2019-04: EU viajei", [12, 15, 17])
    # a reply cut short in the middle of its numbers
    assert split("- 2019-04: EU viajei (#12, #15") == ("- 2019-04: EU viajei", [12, 15])
    assert split("- 2019-04: EU viajei (#12, #15, #") == ("- 2019-04: EU viajei", [12, 15])
    for plain in ("- 2019-04: custou 30 (o dobro)", "- 2019-04: sala #4 do prédio", "- 2019-04: fim (2019)", ""):
        assert split(plain) == (plain, [])


def test_blocks_joined_across_years_keep_the_instant_of_every_line():
    items = [(_ts(f"{year}-0{month}-01"), f"[{year}-0{month}-01 e-mail] EU: nota {year}-{month}")
             for year in (2015, 2016, 2017) for month in (1, 2)]
    (block,) = story_notes.cut_blocks(items, today="2026-11-20")
    assert (block.first_year, block.last_year) == (2015, 2017)
    assert list(block.stamps) == [ts for ts, _ in items]
