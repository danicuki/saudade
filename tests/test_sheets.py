"""Tests for `contacts.sheets` (`contacts sheets` / `contacts fichas`).

Synthetic archive only (`*.example`), fake models only (`CONTACTS_NO_REAL_OLLAMA=1`).
"""

from __future__ import annotations

import socket
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from contacts import (
    classify,
    closeness,
    db,
    enrich,
    i18n,
    interactions,
    ollama,
    settings,
    sheets,
    story,
    story_notes,
)


def _ts(day: str, hour: int = 12) -> int:
    return int(datetime.fromisoformat(f"{day}T{hour:02d}:00:00").replace(tzinfo=timezone.utc).timestamp())


def _build_base(db_path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(db_path)
    con.executescript(
        db.CURATED_SCHEMA
        + db.CHAT_SCHEMA
        + db.SOCIAL_SCHEMA
        + db.REGISTRY_SCHEMA
        + db.PEOPLE_SCHEMA
        + db.RAW_SCHEMA
        + db.CARD_SCHEMA
        + closeness.SCHEMA
        + classify.PROFILE_SCHEMA
        + """
        CREATE TABLE message_flags (
            message_id INTEGER PRIMARY KEY,
            from_me INTEGER,
            is_sent INTEGER,
            is_draft INTEGER,
            is_spam INTEGER,
            is_trash INTEGER,
            is_chat INTEGER,
            is_bulk INTEGER,
            n_rcpt INTEGER
        );
        INSERT INTO people(id, uid, name, is_me, kind) VALUES (1, 'pme000001', 'Dono Inventado', 1, 'pessoa');
        INSERT INTO addresses(id, email, domain) VALUES (1, 'dono@inventario.example', 'inventario.example');
        INSERT INTO identities(id, kind, value) VALUES (1, 'email', 'dono@inventario.example');
        INSERT INTO person_identities VALUES (1, 1);
        """
    )
    con.commit()
    return con


def _add_contact(
    con: sqlite3.Connection,
    pid: int,
    uid: str,
    name: str,
    email: str,
    mails: list[tuple[str, int, str]],
    *,
    kind: str = "pessoa",
    today_score: float = 10.0,
    peak_score: float = 15.0,
) -> None:
    con.execute(
        "INSERT INTO people(id, uid, name, is_me, kind) VALUES (?, ?, ?, 0, ?)",
        (pid, uid, name, kind),
    )
    con.execute("INSERT INTO addresses(id, email, domain) VALUES (?, ?, 'inventario.example')", (pid, email))
    con.execute("INSERT INTO identities(id, kind, value) VALUES (?, 'email', ?)", (pid, email))
    con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, pid))
    if kind == "pessoa":
        first_d = mails[0][0] if mails else "2020-01-01"
        last_d = mails[-1][0] if mails else "2020-01-01"
        con.execute(
            "INSERT INTO closeness(person_id, today, peak, peak_from, peak_to, first_day, last_day, days)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (pid, today_score, peak_score, first_d[:7], last_d[:7], first_d, last_d, max(1, len(mails))),
        )
    next_mid = (con.execute("SELECT COALESCE(MAX(id), 0) FROM messages").fetchone()[0] or 0) + 1
    for offset, (day, from_me, body) in enumerate(mails):
        mid = next_mid + offset
        con.execute(
            "INSERT INTO messages(id, gm_msgid, gm_thrid, ts, subject, body, body_new)"
            " VALUES (?, ?, ?, ?, 'Conversa', ?, ?)",
            (mid, f"gm{mid}", f"th{mid}", _ts(day, 9 + (offset % 10)), body, body),
        )
        con.execute("INSERT INTO message_flags VALUES (?, ?, ?, 0, 0, 0, 0, 0, 1)", (mid, from_me, from_me))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', NULL)", (mid, 1 if from_me else pid))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', NULL)", (mid, pid if from_me else 1))
    con.commit()


def test_sheets_reads_eligible_people_closest_first_skips_companies_and_shares_cache_with_stories(
    tmp_path, monkeypatch, capsys
):
    db_path = tmp_path / "sheets.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    # Person 2 (distant, today=12): 22 messages in 2019 -> eligible, second in order.
    _add_contact(
        con, 2, "pbruno002", "Bruno Prado", "bruno@inventario.example",
        [(f"2019-{(i % 12) + 1:02d}-{(i % 20) + 1:02d}", i % 2, f"Bruno falou sobre marcenaria passo {i}.") for i in range(22)],
        today_score=12.0, peak_score=18.0,
    )
    # Person 3 (closest, today=45): 21 messages in 2021 -> eligible, FIRST in order.
    _add_contact(
        con, 3, "palice003", "Alice Rocha", "alice@inventario.example",
        [(f"2021-{(i % 12) + 1:02d}-{(i % 20) + 1:02d}", i % 2, f"Alice falou sobre astronomia passo {i}.") for i in range(21)],
        today_score=45.0, peak_score=50.0,
    )
    # Person 4 (below threshold): 10 messages in 2020 + 10 in 2021 (never 20 in one year) -> NOT eligible.
    _add_contact(
        con, 4, "pcaio0004", "Caio Nunes", "caio@inventario.example",
        [(f"2020-03-{i + 1:02d}", i % 2, f"Caio 2020 msg {i}") for i in range(10)]
        + [(f"2021-04-{i + 1:02d}", i % 2, f"Caio 2021 msg {i}") for i in range(10)],
        today_score=60.0, peak_score=60.0,
    )
    # Entity 5 (organization with 30 messages in 2021): excluded by `kinds.PERSON_ONLY`.
    _add_contact(
        con, 5, "porg00005", "Padaria Central Ltda", "contato@padaria.example",
        [(f"2021-05-{(i % 25) + 1:02d}", 0, f"Nota fiscal {i}") for i in range(30)],
        kind="organizacao",
    )
    interactions.build(con, quiet=True)
    con.close()

    read_order: list[str] = []

    def fake_reader(model, messages, **_kw):
        user_text = messages[-1]["content"]
        if "astronomia" in user_text:
            read_order.append("alice")
            return "- 2021-06: EU e CONTATO conversaram sobre astronomia."
        if "marcenaria" in user_text:
            read_order.append("bruno")
            return "- 2019-05: EU e CONTATO conversaram sobre marcenaria."
        read_order.append("other")
        return "- 2020-01: Conversa rápida."

    capsys.readouterr()
    st0 = sheets.print_status()
    out0 = capsys.readouterr().out
    assert st0["people"] == 2 and st0["missing_blocks"] == 2 and st0["cached_blocks"] == 0
    assert "Alice" not in out0 and "Bruno" not in out0 and "astronomia" not in out0

    res = sheets.read_sheets(chat=fake_reader, today="2026-12-30")
    out1 = capsys.readouterr().out
    assert res["blocks_read"] == 2 and res["missing_blocks"] == 0
    assert read_order == ["alice", "bruno"]  # closest person first!
    assert "Alice" not in out1 and "Bruno" not in out1

    # Running `sheets` a second time makes ZERO model calls.
    read_order.clear()
    res2 = sheets.read_sheets(chat=fake_reader, today="2026-12-30")
    assert res2["blocks_read"] == 0 and read_order == []

    # Now `story.write_stories` writes Alice's story: it reuses `story_notes` with ZERO reader calls!
    writer_prompts: list[str] = []

    def fake_story_chat(model, messages, **_kw):
        prompt = messages[-1]["content"]
        if "Tire notas curtas e factuais" in prompt:
            raise AssertionError("story reader should not re-read a block already read by sheets")
        writer_prompts.append(prompt)
        return (
            "Alice Rocha conversou com você ao longo de 2021 sobre astronomia e observações conjuntas em vários meses "
            "daquele ano, trocando mensagens frequentes por e-mail sobre os passos do estudo e leituras compartilhadas.\n\n"
            "Depois dessa fase intensa em 2021, o contato ficou registrado até dezembro de 2021, mantendo o histórico "
            "dessa troca constante sobre astronomia nos registros do arquivo pessoal."
            + (" Vocês registraram observações detalhadas em 2021 sobre astronomia." * 3)
        )

    story.write_stories(
        uids=["palice003"],
        today="2026-12-30",
        chat=fake_story_chat,
        ask=lambda *_a, **_kw: 0.95,
    )
    assert len(writer_prompts) == 1
    assert "conversaram sobre astronomia" in writer_prompts[0]


def test_sheets_resumes_block_by_block_under_limit_time_budget_and_stop_signal(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "resume.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    # Give Person 2 correspondence across 3 large closed years -> 3 distinct blocks.
    mails = []
    for idx, yr in enumerate((2017, 2019, 2021)):
        for m in range(1, 22):
            body = f"Mensagem {m} do ano {yr}: " + (f"conteudo_{yr} " * 45)
            mails.append((f"{yr}-{(m % 12) + 1:02d}-{(m % 20) + 1:02d}", m % 2, body))
    _add_contact(con, 2, "pdora0002", "Dora Mello", "dora@inventario.example", mails, today_score=30.0)
    interactions.build(con, quiet=True)
    con.close()

    st = sheets.sheets_status(db.connect(), today="2026-12-30")
    assert st["blocks"] == 3 and st["missing_blocks"] == 3 and st["rate_measured"] is False

    calls: list[str] = []

    def fake_reader(model, messages, **_kw):
        calls.append(messages[-1]["content"])
        return "- 2017-01: Nota de teste."

    # 1. `--limit 1` reads only 1 block and commits it.
    r1 = sheets.read_sheets(limit=1, chat=fake_reader, today="2026-12-30", quiet=True)
    assert r1["blocks_read"] == 1 and r1["missing_blocks"] == 2 and r1["stopped_early"] is True
    assert len(calls) == 1

    # `--status` now uses the measured rate stored in `meta['sheet_block_seconds']`!
    capsys.readouterr()
    with i18n.using("en"):
        st1 = sheets.print_status(lang="pt", today="2026-12-30")
    out_en = capsys.readouterr().out
    assert st1["rate_measured"] is True and st1["cached_blocks"] == 1 and st1["missing_blocks"] == 2
    assert "measured pace" in out_en and "Dora" not in out_en

    # 2. Time budget (`minutes`) expires right after the 2nd block -> stops cleanly with 2 cached, 1 remaining.
    clock = [100.0]
    monkeypatch.setattr(sheets.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(story_notes.time, "monotonic", lambda: clock[0])

    def timed_reader(model, messages, **_kw):
        calls.append(messages[-1]["content"])
        clock[0] += 130.0  # > 2 minutes elapsed during this block
        return "- 2019-01: Segunda nota."

    r2 = sheets.read_sheets(minutes=2, chat=timed_reader, today="2026-12-30", quiet=True)
    assert r2["blocks_read"] == 1 and r2["cached_blocks"] == 2 and r2["missing_blocks"] == 1
    assert r2["stopped_early"] is True

    # 3. Final run without limit reads ONLY the 3rd remaining block (never rereads blocks 1 or 2).
    before = len(calls)
    r3 = sheets.read_sheets(chat=fake_reader, today="2026-12-30", quiet=True)
    assert r3["blocks_read"] == 1 and r3["cached_blocks"] == 3 and r3["missing_blocks"] == 0
    assert r3["stopped_early"] is False and len(calls) - before == 1


def test_story_prune_orphans_preserves_sheet_only_notes_and_deletes_true_orphans(tmp_path, monkeypatch):
    db_path = tmp_path / "prune.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    # Person 2 (rank #1, today=50): gets a story when `story --limit 1` runs (only 5 messages, <20 so story-only!).
    _add_contact(
        con, 2, "ptop00002", " Clara Topo", "clara@inventario.example",
        [(f"2022-03-0{i + 1}", i % 2, f"Clara falou sobre cerâmica item {i}.") for i in range(5)],
        today_score=50.0, peak_score=50.0,
    )
    # Person 3 (rank #2, today=5): outside `story --limit 1` (NO story), but has 22 messages in 2020 (sheet-only!).
    _add_contact(
        con, 3, "psheet003", "Fabio Ficha", "fabio@inventario.example",
        [(f"2020-{(i % 12) + 1:02d}-{(i % 20) + 1:02d}", i % 2, f"Fabio falou sobre ciclismo etapa {i}.") for i in range(22)],
        today_score=5.0, peak_score=8.0,
    )
    interactions.build(con, quiet=True)
    story_notes.ensure_schema(con)
    # Plant a genuinely orphaned block hash in `story_notes`.
    con.execute(
        "INSERT INTO story_notes(block_hash, model, lang, first_day, last_day, notes, created_at)"
        " VALUES ('orfao_antigo_000', ?, 'pt', '2010-01-01', '2010-01-02', '- 2010-01: bloco velho', 1)",
        (story.MODEL,),
    )
    con.commit()
    con.close()

    # Step A: `sheets` reads Fabio's block (sheet-only person).
    sheets.read_sheets(
        chat=lambda _m, _msgs, **_kw: "- 2020-06: EU e CONTATO falaram sobre ciclismo.",
        today="2026-12-30",
        quiet=True,
    )
    con = db.connect()
    fabio_hashes, _ = sheets.active_hashes(con, model=story.MODEL, out_lang="pt", today="2026-12-30")
    assert len(fabio_hashes) == 1
    assert fabio_hashes <= {r[0] for r in con.execute("SELECT block_hash FROM story_notes")}
    con.close()

    # Step B: Complete `story.write_stories(limit=1)` pass runs (processes ONLY Clara, rank #1) and runs `prune_orphans`.
    def fake_story_chat(model, messages, **_kw):
        prompt = messages[-1]["content"]
        if "Tire notas curtas e factuais" in prompt:
            return "- 2022-03: EU e CONTATO conversaram sobre cerâmica."
        return (
            "Clara Topo trocou mensagens com você em março de 2022 sobre cerâmica, compartilhando etapas do trabalho "
            "por e-mail ao longo daquela semana de março de 2022.\n\n"
            "O último registro entre vocês é de março de 2022, encerrando essa breve sequência de mensagens sobre "
            "cerâmica guardada no arquivo."
            + (" Em março de 2022 vocês conversaram sobre cerâmica por e-mail." * 3)
        )

    res = story.write_stories(
        limit=1,
        today="2026-12-30",
        chat=fake_story_chat,
        ask=lambda *_a, **_kw: 0.95,
    )
    assert res["failed"] == 0 and res["written"] == 1

    con = db.connect()
    remaining = {r[0] for r in con.execute("SELECT block_hash FROM story_notes")}
    clara_prep = story_notes.prepare_person(con, 2, today="2026-12-30")
    clara_hashes = {b.digest(story.MODEL, "pt") for b in clara_prep.blocks}
    con.close()

    # Both Clara's (story-only) AND Fabio's (sheet-only) notes survived, while the true orphan was pruned!
    assert clara_hashes <= remaining
    assert fabio_hashes <= remaining
    assert "orfao_antigo_000" not in remaining

    # Step C: Conversely, a complete `sheets.read_sheets()` pass ALSO preserves Clara's story-only notes!
    con = db.connect()
    con.execute(
        "INSERT INTO story_notes(block_hash, model, lang, first_day, last_day, notes, created_at)"
        " VALUES ('orfao_antigo_222', ?, 'pt', '2011-01-01', '2011-01-02', '- 2011-01: outro velho', 1)",
        (story.MODEL,),
    )
    con.commit()
    con.close()

    settings.save({"story_people": 1})
    sheets.read_sheets(
        chat=lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("everything already cached")),
        today="2026-12-30",
        quiet=True,
    )
    con = db.connect()
    remaining_after_sheets = {r[0] for r in con.execute("SELECT block_hash FROM story_notes")}
    con.close()
    assert clara_hashes <= remaining_after_sheets
    assert fabio_hashes <= remaining_after_sheets
    assert "orfao_antigo_222" not in remaining_after_sheets


def test_sheets_refuses_cloud_models_and_logs_remote_ollama_step(tmp_path, monkeypatch):
    db_path = tmp_path / "priv.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)
    _add_contact(
        con, 2, "ppriv0002", "Helena Paz", "helena@inventario.example",
        [(f"2021-07-{(i % 20) + 1:02d}", i % 2, f"Helena mensagem inventada {i}.") for i in range(21)],
    )
    interactions.build(con, quiet=True)
    con.close()

    with pytest.raises(SystemExit):
        sheets.read_sheets(reader="gemma4:cloud", quiet=True)
    with pytest.raises(SystemExit):
        sheets.print_status(reader="qwen3:32b-cloud")

    # Configure a private-LAN Ollama host and verify `outbound_log` records one count/host-only entry, zero names!
    monkeypatch.setattr(
        socket, "getaddrinfo",
        lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.10.50", 11434))],
    )
    ollama.reset_cache()
    settings.save({"ollama_host": "http://192.168.10.50:11434"})
    try:
        sheets.read_sheets(
            chat=lambda _m, _msgs, **_kw: "- 2021-07: Conversaram.",
            today="2026-12-30",
            quiet=True,
        )
        con = db.connect()
        enrich.ensure_schema(con)
        rows = con.execute("SELECT provider, what, person_uid, status FROM outbound_log").fetchall()
        con.close()
        assert len(rows) == 1
        provider, what, p_uid, status = rows[0]
        assert provider == "ollama" and "fichas" in what and "192.168.10.50:11434" in what
        assert p_uid is None and status == "ok"
        assert "Helena" not in what and "helena" not in what
    finally:
        ollama.reset_cache()
