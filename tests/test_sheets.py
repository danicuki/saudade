"""Tests for `contacts.sheets` (`contacts sheets` / `contacts fichas`).

Synthetic archive only (`*.example`), fake models only (`CONTACTS_NO_REAL_OLLAMA=1`).
"""

from __future__ import annotations

import hashlib
import json
import socket
import sqlite3
import threading
import time
from datetime import date, datetime, timezone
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
    sheet_proof,
    sheets,
    story,
    story_notes,
)


def _ts(day: str, hour: int = 12) -> int:
    return int(datetime.fromisoformat(f"{day}T{hour:02d}:00:00").replace(tzinfo=timezone.utc).timestamp())


@pytest.fixture(autouse=True)
def _same_day(monkeypatch):
    """The open year is cut on its own: a test written in one year must not change in the next."""
    class Day(date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 30)

    monkeypatch.setattr(sheets, "date", Day)
    monkeypatch.setattr(story_notes, "date", Day)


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
        if "NOTAS DE " in user_text:
            return "No ano houve conversas registradas [N1]."
        if "astronomia" in user_text:
            read_order.append("alice")
            return "- 2021-01: EU e CONTATO conversaram sobre astronomia (#1)."
        if "marcenaria" in user_text:
            read_order.append("bruno")
            return "- 2019-01: EU e CONTATO conversaram sobre marcenaria (#1)."
        read_order.append("other")
        return "- 2020-01: Conversa rápida (#1)."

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


def test_the_counts_after_a_run_do_not_cut_everybody_again(tmp_path, monkeypatch):
    """Cutting a long history into blocks is the slow part: the counts at the end use the blocks the run cut."""
    db_path = tmp_path / "counts.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)
    for pid, uid, name in ((2, "pdora0002", "Dora Mello"), (3, "pbento003", "Bento Rocha")):
        _add_contact(con, pid, uid, name, f"{uid}@inventario.example",
                     [(f"2019-{(m % 12) + 1:02d}-{(m % 20) + 1:02d}", m % 2, f"Mensagem {m} de {name}: " + "palavra " * 45)
                      for m in range(1, 22)], today_score=30.0)
    interactions.build(con, quiet=True)
    cut, real = [], story_notes.prepare_person
    monkeypatch.setattr(story_notes, "prepare_person", lambda con, pid, **kw: cut.append(pid) or real(con, pid, **kw))
    for limit, missing in ((1, 1), (None, 0)):
        cut.clear()
        out = sheets.read_sheets(con, limit=limit, chat=lambda *_a, **_kw: "- 2019-01: Nota de teste.",
                                 write_years=False, today="2026-12-30", quiet=True)
        assert out["missing_blocks"] == missing
        assert cut.count(2) <= 2 and cut.count(3) <= 2       # once to read, once to see which notes are still of use
        fresh = sheets.sheets_status(con, today="2026-12-30")
        assert (fresh["cached_blocks"], fresh["missing_blocks"]) == (out["cached_blocks"], out["missing_blocks"])
    con.close()


def _three_people_of_three_years(db_path):
    con = _build_base(db_path)
    for pid, uid, name in ((2, "pdora0002", "Dora Mello"), (3, "pbento003", "Bento Rocha"), (4, "pcaio0004", "Caio Prates")):
        _add_contact(con, pid, uid, name, f"{uid}@inventario.example",
                     [(f"{yr}-{(m % 12) + 1:02d}-{(m % 20) + 1:02d}", m % 2, f"Mensagem {m} de {name} em {yr}: " + f"conteudo_{yr} " * 45)
                      for yr in (2017, 2019, 2021) for m in range(1, 22)], today_score=50.0 - pid)
    interactions.build(con, quiet=True)
    return con


class _Server:
    """A model server that answers several requests at once, the first ones last."""

    def __init__(self, fail=None):
        self.fail, self.lock, self.calls, self.now, self.most = fail, threading.Lock(), [], 0, 0

    def __call__(self, model, messages, **options):
        text = messages[-1]["content"]
        with self.lock:
            self.calls.append(text)
            turn = len(self.calls)
            self.now += 1
            self.most = max(self.most, self.now)
        time.sleep(0.03 if turn % 2 else 0.005)
        with self.lock:
            self.now -= 1
        if self.fail and self.fail in text:
            raise OSError("no answer")
        return f"- 2019-01: Nota sobre {hashlib.sha256(text.encode()).hexdigest()[:8]}."


def test_several_blocks_at_once_give_the_same_notes_in_the_same_order(tmp_path, monkeypatch):
    """`model_requests_at_once` above 1: the same calls, notes, hashes and order; a person who fails
    does not stop the others; `limit` reads exactly that many."""
    rows, calls = {}, {}
    for at_once in (1, 3):
        settings.save({"model_requests_at_once": at_once})
        db_path = tmp_path / f"at{at_once}.db"
        monkeypatch.setattr(db, "DB", db_path)
        con = _three_people_of_three_years(db_path)
        server = _Server()
        out = sheets.read_sheets(con, limit=2, chat=server, write_years=False, today="2026-12-30", quiet=True)
        assert out["blocks_read"] == 2 and len(server.calls) == 2 and out["stopped_early"]
        bad = _Server(fail="de Bento Rocha em 2019")
        out = sheets.read_sheets(con, chat=bad, write_years=False, today="2026-12-30", quiet=True)
        assert out["failed"] == 1 and out["missing_blocks"] == 2      # Dora and Caio are read; Bento stops at 2019
        out = sheets.read_sheets(con, chat=server, write_years=False, today="2026-12-30", quiet=True)
        assert out["missing_blocks"] == 0 and (server.most > 1) == (at_once > 1)
        got = con.execute("SELECT block_hash, model, lang, first_day, last_day, notes FROM story_notes ORDER BY rowid").fetchall()
        rows[at_once], calls[at_once] = got, sorted(server.calls)
        con.close()
    assert len(rows[1]) == 9 and rows[3] == rows[1] and calls[3] == calls[1]


def test_blocks_the_model_is_reading_when_the_time_ends_are_kept(tmp_path, monkeypatch):
    settings.save({"model_requests_at_once": 3})
    db_path = tmp_path / "time.db"
    monkeypatch.setattr(db, "DB", db_path)
    con, server, clock = _three_people_of_three_years(db_path), _Server(), [100.0]
    monkeypatch.setattr(sheets.time, "monotonic", lambda: clock[0])

    together = threading.Barrier(3)

    def slow(*args, **options):
        together.wait(timeout=20)
        answer = server(*args, **options)
        clock[0] += 400.0
        return answer

    out = sheets.read_sheets(con, minutes=5, chat=slow, write_years=False, today="2026-12-30", quiet=True)
    assert out["stopped_early"] and out["blocks_read"] == len(server.calls) == 3
    # Stop is stop: what the model is still writing is left behind.
    clock[0], asked = 100.0, []
    out = sheets.read_sheets(con, chat=lambda *a, **k: asked.append(1) or server(*a, **k), should_stop=lambda: bool(asked),
                             write_years=False, today="2026-12-30", quiet=True)
    assert out["stopped_early"] and out["blocks_read"] == 1
    con.close()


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
    fabio_hashes = {b.digest(story.MODEL, "pt") for b in story_notes.prepare_person(con, 3, today="2026-12-30").blocks}
    assert len(fabio_hashes) == 1
    assert fabio_hashes <= {r[0] for r in con.execute("SELECT block_hash FROM story_notes")}
    assert fabio_hashes <= story_notes.active_hashes(con, today="2026-12-30")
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


# ------------------------------------------------------------------ Step 2 tests: note grounding in passages


def test_note_grounding_links_passages_by_reader_refs_and_marks_unreferenced_notes_unbacked(tmp_path, monkeypatch):
    from contacts import backup, memoria

    assert "sheet_notes" not in backup.OWNER_TABLES

    db_path = tmp_path / "ground.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    _add_contact(
        con, 2, "pmarina02", "Marina Dias", "marina@inventario.example",
        [
            ("2019-04-05", 0, "Oi! Depois da reuniao de trabalho falamos na sexta."),
            ("2019-04-18", 0, "Voltei da expedição de espeleologia na caverna calcária ontem!"),
            ("2020-08-12", 1, "Comprei o telescópio novo para visitarmos o observatório."),
        ],
    )
    interactions.build(con, quiet=True)

    def fake_reader(_m, _msgs, **_kw):
        return "\n".join([
            "- 2019-04: CONTATO contou sobre a expedição na caverna (#2, #1).",
            "- 2020: EU comprou o telescópio para irem ao observatório (#3).",
            "- 2019-04: CONTATO mudou-se para Tóquio sem número de mensagem.",
            "- 2019-04: CONTATO abriu laboratório em Berlim (#42).",
        ])

    story_notes.read_person_notes(con, 2, model=story.MODEL, lang="pt", today="2026-12-30", chat=fake_reader)
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)

    p_rows = mem.execute("SELECT key, body FROM passages").fetchall()
    key_1 = next(k for k, b in p_rows if "reuniao de trabalho" in b)
    key_2 = next(k for k, b in p_rows if "espeleologia" in b)
    key_3 = next(k for k, b in p_rows if "observatório" in b)

    notes = mem.execute(
        "SELECT when_date, text, block_hash, passage_keys, score, backed FROM sheet_notes WHERE uid = 'pmarina02' ORDER BY id"
    ).fetchall()
    assert len(notes) == 4
    w1, _t1, bh1, pk1_json, sc1, b1 = notes[0]
    assert w1 == "2019-04" and b1 == 1 and bh1 and sc1 > 0
    assert json.loads(pk1_json) == [key_1, key_2]

    w2, _t2, _bh2, pk2_json, _sc2, b2 = notes[1]
    assert w2 == "2020" and b2 == 1 and json.loads(pk2_json) == [key_3]

    assert notes[2][5] == 0 and json.loads(notes[2][3]) == []
    assert notes[3][5] == 0 and json.loads(notes[3][3]) == []
    fts_hits = mem.execute("SELECT rowid FROM sheet_notes_fts WHERE sheet_notes_fts MATCH '\"toquio\" OR \"berlim\"'").fetchall()
    assert fts_hits == []

    mem.close()
    con.close()


def test_block_text_restricts_grounding_away_from_passages_outside_that_block(tmp_path, monkeypatch):
    from contacts import memoria

    db_path = tmp_path / "blk_restrict.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    body_b1 = "Planejamos a travessia de veleiro pelo litoral norte com bussola nova. " * 20
    body_b2 = "Comecamos a oficina de xilogravura na escola de artes com madeira nobre. " * 20
    _add_contact(
        con, 2, "pvera0002", "Vera Lins", "vera@inventario.example",
        [
            ("2020-03-04", 0, body_b1),
            ("2020-03-22", 0, body_b2),
        ],
    )
    interactions.build(con, quiet=True)

    orig_prepare = story_notes.prepare_person
    monkeypatch.setattr(
        story_notes,
        "prepare_person",
        lambda c, pid, **kw: orig_prepare(c, pid, **{**kw, "block_chars": 1800, "small_year_chars": 100}),
    )

    prep = story_notes.prepare_person(con, 2, today="2026-12-30")
    assert len(prep.blocks) == 2

    # Block 1 and Block 2 each have only 1 line (`#1`). Block 2's `#1` maps strictly to `2020-03-22` (`xilogravura`),
    # while a note citing `#2` (or dated `2020-03-04` against Block 2's `#1`) is rejected!
    def fake_reader(_m, messages, **_kw):
        prompt = messages[-1]["content"]
        if "veleiro" in prompt:
            return "- 2020-03-04: CONTATO planejou travessia de veleiro pelo litoral norte (#1)."
        return "\n".join([
            "- 2020-03-22: CONTATO iniciou oficina de xilogravura na escola de artes (#1).",
            "- 2020-03-04: CONTATO planejou travessia de veleiro pelo litoral norte (#1).",
        ])

    story_notes.read_person_notes(con, 2, model=story.MODEL, lang="pt", today="2026-12-30", chat=fake_reader, prepared=prep)
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)

    bh_b1 = prep.blocks[0].digest(story.MODEL, "pt")
    bh_b2 = prep.blocks[1].digest(story.MODEL, "pt")
    b2_rows = mem.execute(
        "SELECT text, passage_keys, backed FROM sheet_notes WHERE block_hash = ? ORDER BY id",
        (bh_b2,),
    ).fetchall()
    assert len(b2_rows) == 2
    assert "xilogravura" in b2_rows[0][0] and b2_rows[0][2] == 1
    assert "veleiro" in b2_rows[1][0] and b2_rows[1][2] == 0 and json.loads(b2_rows[1][1]) == []
    b1_rows = mem.execute("SELECT backed, passage_keys FROM sheet_notes WHERE block_hash = ?", (bh_b1,)).fetchall()
    assert len(b1_rows) == 1 and b1_rows[0][0] == 1 and len(json.loads(b1_rows[0][1])) == 1

    mem.close()
    con.close()


# ------------------------------------------------------------------ Step 3 & Privacy tests: Year sheets & shape non-leak


def test_year_sheets_combine_people_notes_and_groups_cut_uncited_sentences_and_cache_closed_years(
    tmp_path, monkeypatch
):
    from contacts import memoria

    db_path = tmp_path / "years.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    # Person 2 active in 2019 (closed year).
    _add_contact(
        con, 2, "pines0002", "Inês Bastos", "ines@inventario.example",
        [
            ("2019-03-10", 0, "Começamos o curso de botânica no jardim municipal hoje."),
            ("2019-09-14", 1, "As mudas do curso de botânica floresceram no quintal."),
        ],
        today_score=25.0,
    )
    # Active group chat in 2019 ("Clube da Trilha", 3 messages in 2019).
    con.execute("INSERT INTO identities(id, kind, value) VALUES (20, 'whatsapp', '+5511988880002')")
    con.execute("INSERT INTO person_identities VALUES (2, 20)")
    con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (10, 'whatsapp', 'g19@g.us', 'Clube da Trilha', 1)")
    con.execute("INSERT INTO chat_members VALUES (10, 20)")
    con.executemany(
        "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text) VALUES (10, ?, ?, ?, 'text', ?)",
        [
            (_ts("2019-06-02", 9), 20, 0, "Subimos a serra com mochila leve no sábado."),
            (_ts("2019-06-02", 10), None, 1, "A vista do pico da serra estava limpa."),
            (_ts("2019-06-03", 11), 20, 0, "Na próxima trilha levamos cantil extra."),
        ],
    )
    con.commit()
    interactions.build(con, quiet=True)

    story_notes.read_person_notes(
        con, 2, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda *_a, **_kw: "\n".join([
            "- 2019-03: CONTATO iniciou o curso de botânica no jardim municipal (#1).",
            "- 2019-09: EU contou que as mudas de botânica floresceram (#2).",
        ]),
    )
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)

    year_prompts: list[str] = []

    def fake_year_writer(_model, messages, **_kw):
        prompt = messages[-1]["content"]
        year_prompts.append(prompt)
        if "NOTAS DE 2019" in prompt:
            # Verify prompt carries named person notes AND active group chat marked "em grupo".
            assert "Inês Bastos" in prompt and "em grupo 'Clube da Trilha'" in prompt
            return (
                "Em março de 2019, você e Inês Bastos acompanharam o curso de botânica [N1]. "
                "Esta frase inventada não tem citação nenhuma e precisa ser cortada. "
                "Esta outra cita uma nota inexistente [N99]. "
                "Vocês eram casados em 2019 [N1]. "
                "Em 1997 aconteceu outra viagem [N1]. "
                "Em junho, no grupo Clube da Trilha, comentaram a subida da serra [N2]. "
                "Em setembro, as mudas de botânica floresceram [N3]."
            )
        return "Em novembro de 2026, vocês combinaram a visita ao museu naval [N1]."

    res1 = sheets.write_year_sheets(con, mem=mem, chat=fake_year_writer, today="2026-12-30")
    assert res1["written"] == 1 and res1["current"] == 0 and len(year_prompts) == 1

    text_2019, sents_json = con.execute("SELECT text, sentences FROM year_sheets WHERE year = 2019 AND lang = 'pt'").fetchone()
    sents_2019 = json.loads(sents_json)
    # Only the 3 validly cited, date-backed, claim-safe sentences remain; `[N1]` markers stripped from prose!
    assert len(sents_2019) == 3
    assert "curso de botânica" in text_2019
    assert "Clube da Trilha" in text_2019
    assert "mudas de botânica" in text_2019
    assert "frase inventada" not in text_2019
    assert "inexistente" not in text_2019
    assert "casados" not in text_2019
    assert "1997" not in text_2019
    assert "[N" not in text_2019

    # Every kept sentence resolves to real `passages.key` rows in `memoria.db` (one-to-one and group)!
    all_pkeys = {k for (k,) in mem.execute("SELECT key FROM passages")}
    for s in sents_2019:
        assert s["passage_keys"] and set(s["passage_keys"]) <= all_pkeys
    assert any(pk.startswith("g:") for s in sents_2019 for pk in s["passage_keys"])
    assert mem.execute("SELECT COUNT(*) FROM sheet_years WHERE year = 2019").fetchone()[0] == 3

    # Now add a brand-new message and note in 2026: closed year 2019 MUST NOT be recomputed!
    next_mid = con.execute("SELECT MAX(id) + 1 FROM messages").fetchone()[0]
    con.execute(
        "INSERT INTO messages(id, gm_msgid, gm_thrid, ts, subject, body, body_new)"
        " VALUES (?, 'gm2026', 'th2026', ?, 'Museu', 'Vamos visitar o museu naval amanhã.', 'Vamos visitar o museu naval amanhã.')",
        (next_mid, _ts("2026-11-05")),
    )
    con.execute("INSERT INTO message_flags VALUES (?, 0, 0, 0, 0, 0, 0, 0, 1)", (next_mid,))
    con.execute("INSERT INTO message_addresses VALUES (?, 2, 'from', NULL)", (next_mid,))
    con.execute("INSERT INTO message_addresses VALUES (?, 1, 'to', NULL)", (next_mid,))
    con.commit()
    interactions.build(con, quiet=True)
    story_notes.read_person_notes(
        con, 2, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda *_a, **_kw: "- 2026-11: CONTATO convidou para visitar o museu naval (#1).",
    )
    memoria.index(con, mem, quiet=True)

    year_prompts.clear()
    res2 = sheets.write_year_sheets(con, mem=mem, chat=fake_year_writer, today="2026-12-30")
    assert res2["written"] == 1 and res2["current"] == 1
    assert len(year_prompts) == 1 and "NOTAS DE 2026" in year_prompts[0] and "NOTAS DE 2019" not in year_prompts[0]

    mem.close()
    con.close()


def test_multipart_year_sheets_and_multilang_prompts(tmp_path, monkeypatch):
    from contacts import memoria

    assert "Write in Italian." in sheets.YEAR_PROMPT_BY_LANG["it"]
    assert "Write in Spanish." in sheets.YEAR_PROMPT_BY_LANG["es"]
    assert "do not infer" in sheets.YEAR_PROMPT_BY_LANG["en"].lower()

    db_path = tmp_path / "multipart.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    mails = [
        (f"2018-{m:02d}-10", m % 2, f"Relatório técnico detalhado sobre hidrologia costeira etapa {m} na bacia sul.")
        for m in range(1, 9)
    ]
    _add_contact(con, 2, "potavio02", "Otávio Braga", "otavio@inventario.example", mails)
    interactions.build(con, quiet=True)

    story_notes.read_person_notes(
        con, 2, model=story.MODEL, lang="en", today="2026-12-30",
        chat=lambda *_a, **_kw: "\n".join(
            f"- 2018-{m:02d}: CONTACT discussed coastal hidrologia stage {m} in bacia sul (#{m})."
            for m in range(1, 9)
        ),
    )
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)

    part_calls = 0
    final_calls = 0

    def fake_en_writer(_model, messages, **_kw):
        nonlocal part_calls, final_calls
        prompt = messages[-1]["content"]
        if "PART OF THE NOTES FROM 2018" in prompt:
            part_calls += 1
            return f"In 2018 you reviewed coastal hydrology part {part_calls} with Otávio Braga [N1]."
        final_calls += 1
        return "Throughout 2018, you and Otávio Braga reviewed the coastal hydrology stages [N1, N2]."

    # Tiny `part_chars=240` forces multiple chronological part calls followed by 1 synthesis call.
    res = sheets.write_year_sheets(
        con, mem=mem, lang="en", part_chars=240, chat=fake_en_writer, today="2026-12-30"
    )
    assert res["written"] == 1 and part_calls >= 2 and final_calls == 1

    row = con.execute("SELECT text, sentences FROM year_sheets WHERE year = 2018 AND lang = 'en'").fetchone()
    sents = json.loads(row[1])
    assert len(sents) == 1 and "coastal hydrology" in row[0] and "[N" not in row[0]
    assert len(sents[0]["passage_keys"]) >= 2

    mem.close()
    con.close()


def test_disguised_demo_never_carries_planted_sheet_or_year_sheet_text(tmp_path):
    from contacts import circles, demo, demo_shape, memoria, paths, shape

    orig_root, orig_real, orig_demo = paths.ROOT, paths.REAL_ROOT, paths.DEMO_MODE
    snap_attrs = {k: getattr(paths, k) for k in (
        "ROOT", "REAL_ROOT", "DEMO_MODE", "DEMO_DIR", "DATA", "SOURCES", "TAKEOUT", "MBOX", "DB", "DEMO_DB", "CONFIG",
    )}
    snap_db = (db.DATA, db.DB, db.SOURCES)
    try:
        src_root = tmp_path / "real_home"
        src_root.mkdir(parents=True)
        paths.activate_root(src_root, demo=False)
        src_db = src_root / "data" / "contacts.db"
        demo.generate(src_db, n_people=65, quiet=True)

        con = db.connect()
        circles.build(con, name_with_model=False)
        story_notes.ensure_schema(con)
        sheets.ensure_schema(con)

        # Plant distinctive secret texts in `story_notes`, `year_sheets`, and `memoria.db` (`sheet_notes`/`sheet_years`).
        planted_note = "Segredo exclusivo de ficha individual MK_PERSON_SHEET_901 com mais de vinte e cinco letras."
        planted_year = "Resumo secreto anual completo MK_YEAR_SHEET_902 guardado apenas na base real privada."
        con.execute(
            "INSERT OR REPLACE INTO story_notes(block_hash, model, lang, first_day, last_day, notes, created_at)"
            " VALUES ('bh-secret-901', 'demo', 'pt', '2021-01-01', '2021-12-31', ?, 1710000000)",
            (f"- **2021-05**: {planted_note} (#1, #2)",),
        )
        con.execute(
            "INSERT OR REPLACE INTO year_sheets(year, lang, model, input_hash, text, sentences, created_at)"
            " VALUES (2021, 'pt', 'demo', 'ih-902', ?, ?, 1710000000)",
            (planted_year, json.dumps([{"text": planted_year, "passage_keys": ["e:1:1"]}])),
        )
        con.commit()
        mem = memoria.connect()
        sheets.ensure_memoria_schema(mem)
        mem.execute(
            "INSERT INTO sheet_notes(uid, when_date, sort_day, end_day, text, block_hash, passage_keys, score, backed)"
            " VALUES ('p1', '2021-05', '2021-05-01', '2021-05-31', ?, 'bh-secret-901', '[\"e:1:1\"]', 5.0, 1)",
            (planted_note,),
        )
        mem.execute(
            "INSERT INTO sheet_years(year, lang, ord, text, passage_keys) VALUES (2021, 'pt', 1, ?, '[\"e:1:1\"]')",
            (planted_year,),
        )
        mem.commit()
        mem.close()
        con.close()

        ro = db.read_only(src_db)
        try:
            extracted = shape.check(shape.extract(ro, max_people=40, config_path=src_root / "data" / "config.json"))
            avoid = shape.build_avoid(ro, config_path=src_root / "data" / "config.json")
        finally:
            ro.close()

        # Salted collision filter recognizes both planted sheet sentences without keeping plaintext.
        assert avoid(planted_note) is True
        assert avoid(planted_year) is True

        raw_shape_json = json.dumps(extracted, ensure_ascii=False)
        assert "MK_PERSON_SHEET_901" not in raw_shape_json
        assert "MK_YEAR_SHEET_902" not in raw_shape_json

        out_root = tmp_path / "disguised_home"
        (out_root / "data").mkdir(parents=True)
        paths.activate_root(out_root, demo=True, real_root=src_root)
        demo_shape.generate_from_shape(out_root / "data" / "contacts.db", extracted, seed=17, avoid=avoid, quiet=True)

        ro = db.read_only(src_db)
        try:
            assert shape.leaks(ro, out_root, config_path=src_root / "data" / "config.json") == 0
            for fpath in out_root.rglob("*"):
                if fpath.is_file():
                    raw = fpath.read_bytes()
                    assert b"MK_PERSON_SHEET_901" not in raw
                    assert b"MK_YEAR_SHEET_902" not in raw

            # The leak scanner catches a note's text, without the numbers of its lines, and a year's.
            (out_root / "data" / "leaked_note.txt").write_text(planted_note, encoding="utf-8")
            assert shape.leaks(ro, out_root, config_path=src_root / "data" / "config.json") >= 1
            (out_root / "data" / "leaked_note.txt").unlink()
            (out_root / "data" / "leaked_year.txt").write_text(planted_year, encoding="utf-8")
            assert shape.leaks(ro, out_root, config_path=src_root / "data" / "config.json") >= 1
        finally:
            ro.close()
    finally:
        paths.activate_root(orig_root, demo=orig_demo, real_root=orig_real)
        for k, v in snap_attrs.items():
            setattr(paths, k, v)
        db.DATA, db.DB, db.SOURCES = snap_db
        settings._PATH_CACHE.clear()


# ------------------------------------------------------------------ Step 4 tests: Ask (`memoria._open`) with sheets


def test_ask_wide_year_and_decade_questions_receive_chronological_notes_first_and_cite_passages(
    tmp_path, monkeypatch
):
    from contacts import memoria

    db_path = tmp_path / "ask_wide.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    _add_contact(
        con, 2, "pines0002", "Inês Bastos", "ines@inventario.example",
        [
            ("2012-04-10", 0, "Começamos o laboratório de cerâmica artesanal no bairro."),
            ("2019-03-10", 0, "Iniciamos o curso de botânica no jardim municipal hoje."),
            ("2019-09-14", 1, "As mudas do curso de botânica floresceram no quintal."),
        ],
        today_score=30.0,
    )
    interactions.build(con, quiet=True)

    def fake_reader(_m, messages, **_kw):
        p = messages[-1]["content"]
        if "2012-04-10" in p:
            return "- 2012-04: CONTATO iniciou o laboratório de cerâmica artesanal (#1)."
        return "\n".join([
            "- 2019-03: CONTATO iniciou o curso de botânica no jardim municipal (#1).",
            "- 2019-09: EU contou que as mudas de botânica floresceram (#2).",
            "- 2019-11: CONTATO viajou para Marte sem nenhuma prova nos trechos.",
        ])

    story_notes.read_person_notes(con, 2, model=story.MODEL, lang="pt", today="2026-12-30", chat=fake_reader)
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)
    sheets.write_year_sheets(
        con, mem=mem, today="2026-12-30",
        chat=lambda _m, msgs, **_kw: (
            "Em 2012 houve o laboratório de cerâmica artesanal com Inês Bastos [N1]."
            if "NOTAS DE 2012" in msgs[-1]["content"]
            else "Em 2019 você acompanhou o curso de botânica e viu as mudas florescerem [N1, N2]."
        ),
    )

    m = memoria.Memoria(con=con, mem=mem, now=_ts("2026-12-30"))
    seen_prompts: list[str] = []

    def stub_ask_model(_model, messages, _schema):
        user_p = messages[-1]["content"]
        seen_prompts.append(user_p)
        return {
            "acao": "responder",
            "consulta": "",
            "resposta": "Em 2019 você fez o curso de botânica com Inês [N1] e as mudas floresceram em setembro [N3, N99].",
            "citacoes": ["N1", "N3", "N99", "e:gm1:1"],
        }

    # 1. "Como foi 2019?" (has zero content terms beyond the year!):
    r_2019 = memoria.ask("Como foi 2019?", memoria=m, chat=stub_ask_model)
    assert r_2019["found"] is True and r_2019["route"] == "busca"
    assert len(seen_prompts) == 1
    p_2019 = seen_prompts[0]
    # Notes come BEFORE passages, in chronological order, and unbacked "Marte" note is completely excluded!
    assert p_2019.index("NOTAS DO PERÍODO") < p_2019.index("TRECHOS")
    assert p_2019.index("2019-03") < p_2019.index("2019-09")
    assert "Marte" not in p_2019
    # Citations in the result are the REAL email passages (`e:gm2:1`, `e:gm3:1`), NEVER note objects!
    all_passage_keys = {k for (k,) in mem.execute("SELECT key FROM passages")}
    cited_keys = [c["key"] for c in r_2019["citations"]]
    assert len(cited_keys) == 2 and set(cited_keys) <= all_passage_keys
    assert "[1]" in r_2019["answer"] and "[2]" in r_2019["answer"]
    assert "N1" not in r_2019["answer"] and "N99" not in r_2019["answer"]

    # 2. Decade question ("Como foi a década de 2010?"): spans 2010..2019, putting 2012 before 2019!
    seen_prompts.clear()
    r_dec = memoria.ask(
        "Como foi a década de 2010?",
        memoria=m,
        chat=lambda _m, msgs, _s: (
            seen_prompts.append(msgs[-1]["content"])
            or {"acao": "responder", "consulta": "", "resposta": "Cerâmica em 2012 e botânica em 2019 [N1, N3].", "citacoes": ["N1", "N3"]}
        ),
    )
    assert r_dec["found"] is True
    assert r_dec["period"]["start"] == "2010-01-01" and r_dec["period"]["end"] == "2019-12-31"
    assert seen_prompts[0].index("Resumo de 2012") < seen_prompts[0].index("Resumo de 2019")
    assert all(c["key"] in all_passage_keys for c in r_dec["citations"])

    m.close()
    con.close()


def test_ask_relationship_evolution_and_point_questions_verify_codes_and_preserve_fresh_db(
    tmp_path, monkeypatch
):
    from contacts import memoria

    db_path = tmp_path / "ask_rel.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    # Give Ana 11 dated emails from 2014 to 2024 (> TOP_K=8 passages, so some notes point to passages outside `shown`!).
    mails = [
        (f"{2014 + i}-05-12", i % 2, f"Conversamos sobre o projeto editorial capítulo {i + 1} na editora.")
        for i in range(11)
    ]
    _add_contact(con, 2, "pana00002", "Ana Prado", "ana@inventario.example", mails, today_score=40.0)
    interactions.build(con, quiet=True)
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)

    # A. Before any notes exist (fresh DB): `_prompt` has NO `NOTAS` section at all!
    m_fresh = memoria.Memoria(con=con, mem=mem, now=_ts("2026-12-30"))
    fresh_prompts: list[str] = []
    memoria.ask(
        "O que a Ana Prado disse sobre o projeto editorial?",
        memoria=m_fresh,
        chat=lambda _m, msgs, _s: (
            fresh_prompts.append(msgs[-1]["content"])
            or {"acao": "responder", "consulta": "", "resposta": "Falou do capítulo [P1].", "citacoes": ["P1"]}
        ),
    )
    assert len(fresh_prompts) == 1 and "NOTAS" not in fresh_prompts[0]
    assert fresh_prompts[0].endswith("(códigos como P1).")

    # B. Now read Ana's notes across 2014..2024 (forcing 1 block or per-year blocks) and re-sync `memoria`.
    def fake_reader(_m, messages, **_kw):
        p = messages[-1]["content"]
        lines = []
        for ln in p.splitlines():
            if ln.startswith("#") and "capítulo " in ln:
                num = ln.split()[0]
                yr = ln.split("[")[1][:4]
                cap = ln.split("capítulo ")[1].split()[0]
                lines.append(f"- {yr}-05: EU e CONTATO avançaram no projeto editorial capítulo {cap} ({num}).")
        return "\n".join(lines)

    story_notes.read_person_notes(con, 2, model=story.MODEL, lang="pt", today="2026-12-30", chat=fake_reader)
    sheets.sync_memoria(con, mem, today="2026-12-30")
    m = memoria.Memoria(con=con, mem=mem, now=_ts("2026-12-30"))

    # 1. Relationship evolution ("Como mudou minha relação com a Ana Prado?"):
    #    - `NOTAS DO PERÍODO` comes FIRST in chronological order (2014 -> ... -> 2024).
    #    - Every shown note carries a shown proof passage (`-> Pk`) and resolves to real `passages` in `memoria.db`.
    rel_prompts: list[str] = []

    def stub_rel(_m, msgs, _s):
        up = msgs[-1]["content"]
        rel_prompts.append(up)
        shown_ns = sheets.re.findall(r"- \[(N\d+) -> P\d+\]", up)
        return {
            "acao": "responder",
            "consulta": "",
            "resposta": f"Começou no capítulo 1 [{shown_ns[0]}] e seguiu até [{shown_ns[-1]}].",
            "citacoes": [shown_ns[0], shown_ns[-1]],
        }

    r_rel = memoria.ask("Como mudou minha relação com a Ana Prado?", memoria=m, chat=stub_rel)
    assert r_rel["found"] is True
    assert rel_prompts[0].index("NOTAS DO PERÍODO") < rel_prompts[0].index("TRECHOS")
    assert rel_prompts[0].index("2014-05") < rel_prompts[0].index("2024-05")
    assert len(r_rel["citations"]) == 2
    cited_keys = {c["key"] for c in r_rel["citations"]}
    consulted_keys = {c["key"] for c in r_rel["consulted"]}
    assert cited_keys <= consulted_keys
    assert all(k.startswith("e:gm") for k in cited_keys)

    # 2. Invalid/invented note citations alone are rejected in code (`found = False`, `citations = []`).
    r_bad = memoria.ask(
        "Como mudou minha relação com a Ana Prado?",
        memoria=m,
        chat=lambda *_a: {"acao": "responder", "consulta": "", "resposta": "Inventado [N99].", "citacoes": ["N99"]},
    )
    assert r_bad["found"] is False and r_bad["citations"] == []

    # 3. Point question ("O que a Ana Prado disse sobre o capítulo 3?"):
    #    `TRECHOS` stays FIRST, with at most `POINT_MAX_NOTES` (<= 4) related notes after `TRECHOS`!
    pt_prompts: list[str] = []
    r_pt = memoria.ask(
        "O que a Ana Prado disse sobre o capítulo 3?",
        memoria=m,
        chat=lambda _m, msgs, _s: (
            pt_prompts.append(msgs[-1]["content"])
            or {"acao": "responder", "consulta": "", "resposta": "Falou do capítulo 3 [P1].", "citacoes": ["P1"]}
        ),
    )
    assert r_pt["found"] is True
    assert pt_prompts[0].index("TRECHOS") < pt_prompts[0].index("NOTAS RELACIONADAS")
    n_extra_notes = len(sheets.re.findall(r"^- \[N\d+", pt_prompts[0], flags=sheets.re.M))
    assert 1 <= n_extra_notes <= sheets.POINT_MAX_NOTES

    m.close()
    con.close()


# ------------------------------------------------------------------ 36b Stage A1 tests (Items 1, 9, 11a)


def test_prune_preserves_all_people_across_lang_reader_and_threshold_and_model_never_becomes_reader(
    tmp_path, monkeypatch, capsys
):
    from types import SimpleNamespace

    db_path = tmp_path / "prune_36b.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    # Person 2 (closest, 22 msgs in 2021) + Person 3 (distant, 21 msgs in 2020).
    _add_contact(
        con, 2, "palice002", "Alice Rocha", "alice@inventario.example",
        [(f"2021-{(i % 12) + 1:02d}-{(i % 20) + 1:02d}", i % 2, f"Alice falou sobre astronomia observacional passo {i}.") for i in range(22)],
        today_score=50.0, peak_score=50.0,
    )
    _add_contact(
        con, 3, "pbruno003", "Bruno Prado", "bruno@inventario.example",
        [(f"2020-{(i % 12) + 1:02d}-{(i % 20) + 1:02d}", i % 2, f"Bruno falou sobre marcenaria fina passo {i}.") for i in range(21)],
        today_score=5.0, peak_score=8.0,
    )
    interactions.build(con, quiet=True)
    con.close()

    models_called: list[tuple[str, str]] = []

    def fake_chat(model, messages, **_kw):
        usr_p = messages[-1]["content"]
        kind = "year" if ("NOTAS DE " in usr_p or "NOTES FROM " in usr_p) else "read"
        models_called.append((kind, model))
        if kind == "year":
            return "Em 2021 houve astronomia observacional [N1]." if "NOTAS DE " in usr_p else "In 2021 there was astronomy [N1]."
        return "- 2021-01: EU e CONTATO falaram sobre astronomia observacional (#1)." if "astronomia" in usr_p else "- 2020-01: EU e CONTATO falaram sobre marcenaria fina (#1)."

    # 1. `--model` on `sheets` is strictly for year summaries and MUST NOT become the reader model!
    sheets.read_sheets(model="writer-ano:latest", chat=fake_chat, today="2026-12-30", quiet=True)
    read_models = {m for k, m in models_called if k == "read"}
    year_models = {m for k, m in models_called if k == "year"}
    assert read_models == {story.MODEL}
    assert year_models == {"writer-ano:latest"}

    # `sheets.run` with `--estado --modelo writer-ano:latest` must ALSO report the reader model, never `--modelo`.
    capsys.readouterr()
    sheets.run(SimpleNamespace(estado=True, leitor=None, modelo="writer-ano:latest", lang="pt"))
    assert story.MODEL in capsys.readouterr().out

    # 2. Read notes with a second `--reader` model as well (`leitor-extra:latest`).
    sheets.read_sheets(reader="leitor-extra:latest", write_years=False, chat=fake_chat, today="2026-12-30", quiet=True)

    con = db.connect()
    hashes_default_pt = {
        r[0] for r in con.execute("SELECT block_hash FROM story_notes WHERE model = ? AND lang = 'pt'", (story.MODEL,))
    }
    hashes_extra_pt = {
        r[0] for r in con.execute("SELECT block_hash FROM story_notes WHERE model = 'leitor-extra:latest' AND lang = 'pt'")
    }
    assert len(hashes_default_pt) == 2 and len(hashes_extra_pt) == 2
    # Plant a true orphan to make sure real stale rows are still cleaned up.
    con.execute(
        "INSERT INTO story_notes(block_hash, model, lang, first_day, last_day, notes, created_at)"
        " VALUES ('orfao_real_999', ?, 'pt', '2010-01-01', '2010-01-02', '- 2010-01: velho', 1)",
        (story.MODEL,),
    )
    con.commit()
    con.close()

    # 3. Raise `sheets_min_messages` to 100 (so NEITHER Alice NOR Bruno is eligible for sheets!),
    #    set `story_people` to 1 (so Bruno is NOT eligible for stories either!),
    #    and switch `interface_language` to `en`!
    settings.save({"sheets_min_messages": 100, "story_people": 1, "interface_language": "en"})

    # Run a full `sheets.read_sheets()` pass in English (default reader) AND a full `story.write_stories(limit=1)` pass!
    sheets.read_sheets(chat=fake_chat, today="2026-12-30", quiet=True)

    def fake_story_en(model, messages, **_kw):
        usr_p = messages[-1]["content"]
        if "Write short, factual notes" in usr_p:
            return "- 2021-05: EU and CONTATO discussed astronomia."
        return (
            "Alice Rocha exchanged frequent messages with you throughout 2021 about astronomy and shared study steps "
            "by email across several months of 2021.\n\n"
            "The last recorded contact between you and Alice Rocha was in December 2021, closing that sequence of "
            "2021 conversations about astronomy in your archive."
            + (" You discussed astronomy observations together in 2021 by email." * 3)
        )

    res_story = story.write_stories(limit=1, today="2026-12-30", chat=fake_story_en, ask=lambda *_a, **_kw: 0.95)
    assert res_story["failed"] == 0

    con = db.connect()
    surviving = {r[0] for r in con.execute("SELECT block_hash FROM story_notes")}
    con.close()

    # EVERY previously read note (both people, both reader models, both pt and en) survived, while true orphan died!
    assert hashes_default_pt <= surviving
    assert hashes_extra_pt <= surviving
    assert "orfao_real_999" not in surviving


def test_duplicate_text_blocks_count_as_one_and_do_not_stop_round_early(tmp_path, monkeypatch):
    db_path = tmp_path / "dup_blocks.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    _add_contact(
        con, 2, "palice002", "Alice Rocha", "alice@inventario.example",
        [(f"2020-{(i % 12) + 1:02d}-05", i % 2, f"Alice texto {i}") for i in range(21)],
        today_score=50.0,
    )
    _add_contact(
        con, 3, "pbruno003", "Bruno Prado", "bruno@inventario.example",
        [(f"2021-{(i % 12) + 1:02d}-06", i % 2, f"Bruno marcenaria {i}") for i in range(21)],
        today_score=20.0,
    )
    interactions.build(con, quiet=True)
    con.close()

    # Force Alice (rank #1) to produce two blocks with the exact same text (identical block_hash).
    dup_text = "[2020-03-05 e-mail] CONTATO: Mensagem identica repetida em dois blocos."
    dup_blocks = [
        story_notes.Block("2020-03-05", "2020-03-05", 2020, 2020, dup_text, stamps=(_ts("2020-03-05"),)),
        story_notes.Block("2020-03-05", "2020-03-05", 2020, 2020, dup_text, stamps=(_ts("2020-03-05"),)),
    ]
    orig_prepare = story_notes.prepare_person

    def patched_prepare(c, pid, **kw):
        if int(pid) == 2:
            return story_notes.PreparedPerson(len(dup_text) * 2, len(dup_text) * 2, False, list(dup_blocks), [])
        return orig_prepare(c, pid, **kw)

    monkeypatch.setattr(story_notes, "prepare_person", patched_prepare)

    st0 = sheets.sheets_status(db.connect(), today="2026-12-30")
    # Two identical blocks for Alice + 1 block for Bruno = 2 distinct blocks total (NOT 3).
    assert st0["blocks"] == 2 and st0["missing_blocks"] == 2

    res = sheets.read_sheets(
        chat=lambda _m, msgs, **_kw: (
            "Em 2021 houve marcenaria [N1]."
            if "NOTAS DE " in msgs[-1]["content"]
            else "- 2021-01: CONTATO falou de marcenaria (#1)."
            if "marcenaria" in msgs[-1]["content"]
            else "- 2020-03: CONTATO enviou mensagem identica (#1)."
        ),
        today="2026-12-30",
        quiet=True,
    )
    # Round MUST NOT stop early after Alice: Bruno's block and year sheets must also run!
    assert res["stopped_early"] is False
    assert res["blocks_read"] == 2
    assert res["missing_blocks"] == 0


def test_time_budget_covers_cpu_work_and_runs_at_most_one_sync_per_round(tmp_path, monkeypatch):
    db_path = tmp_path / "cpu_budget.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    _add_contact(
        con, 2, "pcpu00002", "Contato 2", "c2@inventario.example",
        [(f"2020-{(i % 12) + 1:02d}-10", i % 2, f"Assunto mineralogia regional 2 item {i}.") for i in range(21)],
        today_score=40.0,
    )
    interactions.build(con, quiet=True)
    con.close()

    # 1. Verify at most ONE `sync_memoria` call per `read_sheets` round (even when blocks are read AND year sheets written).
    sync_calls = 0
    orig_sync = sheets.sync_memoria

    def counted_sync(*a, **kw):
        nonlocal sync_calls
        sync_calls += 1
        return orig_sync(*a, **kw)

    monkeypatch.setattr(sheets, "sync_memoria", counted_sync)
    res_full = sheets.read_sheets(
        chat=lambda _m, msgs, **_kw: (
            "Em 2020 houve mineralogia regional [N1]."
            if "NOTAS DE " in msgs[-1]["content"]
            else "- 2020-01: CONTATO falou de mineralogia regional (#1)."
        ),
        today="2026-12-30",
        quiet=True,
    )
    assert res_full["blocks_read"] == 1 and res_full["years_written"] == 1
    assert sync_calls == 1

    # Add two more eligible contacts for part 2.
    con = db.connect()
    for idx in (1, 2):
        pid = idx + 2
        _add_contact(
            con, pid, f"pcpu0000{pid}", f"Contato {pid}", f"c{pid}@inventario.example",
            [(f"2021-{(i % 12) + 1:02d}-10", i % 2, f"Assunto cartografia {pid} item {i}.") for i in range(21)],
            today_score=35.0 - idx * 5,
        )
    interactions.build(con, quiet=True)
    con.close()

    # 2. Verify CPU work BEFORE the people loop (e.g. `eligible_people`) + inside `prepare_person` is covered by `minutes`.
    clock = [500.0]
    monkeypatch.setattr(sheets.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(story_notes.time, "monotonic", lambda: clock[0])

    orig_elig = sheets.eligible_people

    def slow_cpu_elig(c, **kw):
        clock[0] += 70.0  # > 1 minute of CPU time before the loop even starts!
        return orig_elig(c, **kw)

    monkeypatch.setattr(sheets, "eligible_people", slow_cpu_elig)

    model_calls = 0

    def should_not_be_called(*_a, **_kw):
        nonlocal model_calls
        model_calls += 1
        return "- 2021-05: Nota."

    res_cpu = sheets.read_sheets(minutes=1, chat=should_not_be_called, today="2026-12-30", quiet=True)
    assert model_calls == 0
    assert res_cpu["blocks_read"] == 0
    assert res_cpu["stopped_early"] is True


# ------------------------------------------------------------------ 36b Stage A2 tests (Items 2, 3)


def test_ask_never_syncs_or_writes_memoria_db_even_when_sheets_are_behind(tmp_path, monkeypatch):
    from contacts import memoria

    db_path = tmp_path / "ask_nosync.db"
    mem_path = tmp_path / "ask_nosync.memoria.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    _add_contact(
        con, 2, "palice002", "Alice Rocha", "alice@inventario.example",
        [
            ("2019-04-10", 0, "Iniciamos o curso de botanica aplicada no jardim municipal."),
            ("2019-08-15", 1, "Colhemos as sementes de botanica aplicada no jardim."),
        ],
        today_score=40.0,
    )
    interactions.build(con, quiet=True)
    story_notes.read_person_notes(
        con, 2, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda *_a, **_kw: "- 2019-04: CONTATO iniciou o curso de botanica aplicada (#1).",
    )
    mem = memoria.connect(mem_path)
    memoria.index(con, mem, quiet=True)
    mem.close()

    # Add a brand-new contact & note in `story_notes` WITHOUT syncing `memoria.db` yet!
    _add_contact(
        con, 3, "pbruno003", "Bruno Prado", "bruno@inventario.example",
        [("2019-11-05", 0, "Montamos a bancada de marcenaria artesanal na oficina.")],
        today_score=30.0,
    )
    interactions.build(con, quiet=True)
    story_notes.read_person_notes(
        con, 3, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda *_a, **_kw: "- 2019-11: CONTATO montou bancada de marcenaria artesanal (#1).",
    )

    # Forbid `sync_memoria` during `ask()` and open `memoria.db` in strict SQLite READ-ONLY mode (`mode=ro`)!
    monkeypatch.setattr(
        sheets, "sync_memoria",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("ask() must NEVER call sync_memoria")),
    )
    ro_mem = sqlite3.connect(f"file:{mem_path}?mode=ro", uri=True)
    m = memoria.Memoria(con=con, mem=ro_mem, now=_ts("2026-12-30"))
    changes_before = ro_mem.total_changes

    res = memoria.ask(
        "Como foi 2019?",
        memoria=m,
        chat=lambda _m, _msgs, _s: {
            "acao": "responder",
            "consulta": "",
            "resposta": "Em 2019 houve o curso de botânica [N1].",
            "citacoes": ["N1"],
        },
    )
    assert res["found"] is True
    assert ro_mem.total_changes == changes_before
    ro_mem.close()
    con.close()


def test_sync_is_incremental_person_by_person_and_takes_stamp_before_reading(tmp_path, monkeypatch):
    from contacts import memoria

    db_path = tmp_path / "inc_sync.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    for pid, uid, name, topic in (
        (2, "palice002", "Alice Rocha", "astronomia"),
        (3, "pbruno003", "Bruno Prado", "marcenaria"),
        (4, "pclara004", "Clara Lins", "ceramica"),
    ):
        _add_contact(
            con, pid, uid, name, f"{uid}@inventario.example",
            [(f"2020-0{m}-10", m % 2, f"Projeto de {topic} experimental fase {m}.") for m in range(1, 5)],
            today_score=40.0 - pid,
        )
    interactions.build(con, quiet=True)

    # Initially only Alice and Bruno have notes read.
    for pid, topic in ((2, "astronomia"), (3, "marcenaria")):
        story_notes.read_person_notes(
            con, pid, model=story.MODEL, lang="pt", today="2026-12-30",
            chat=lambda _m, _msgs, t=topic, **_kw: f"- 2020-02: CONTATO trabalhou em {t} experimental (#2).",
        )

    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)
    assert mem.execute("SELECT COUNT(*) FROM sheet_notes WHERE backed = 1").fetchone()[0] == 2

    # Now read Clara's block (1 new block!). Spy on `prepare_person` so we verify Alice & Bruno are NOT re-prepared!
    story_notes.read_person_notes(
        con, 4, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda *_a, **_kw: "- 2020-03: CONTATO iniciou ceramica experimental (#3).",
    )

    prepared_pids: list[int] = []
    orig_prep = story_notes.prepare_person

    def spy_prep(c, pid, **kw):
        prepared_pids.append(int(pid))
        return orig_prep(c, pid, **kw)

    monkeypatch.setattr(story_notes, "prepare_person", spy_prep)
    # Wait: keep stable function identity check or test incremental when `prepare_person` wasn't swapped:
    # Even better: wrap inside `story_notes` before initial sync! Let's check:
    sheets.sync_memoria(con, mem, today="2026-12-30")
    assert mem.execute("SELECT COUNT(*) FROM sheet_notes WHERE backed = 1").fetchone()[0] == 3

    # Now add a 4th contact Dora after spy_prep is already active so function identity is unchanged!
    _add_contact(
        con, 5, "pdora0005", "Dora Paz", "dora@inventario.example",
        [(f"2021-0{m}-12", m % 2, f"Estudo de cartografia nautica etapa {m}.") for m in range(1, 5)],
        today_score=10.0,
    )
    interactions.build(con, quiet=True)
    memoria.index(con, mem, quiet=True)
    prepared_pids.clear()

    # Read Dora's notes and sync: ONLY Dora (pid=5), or 0 already-cached people (Alice/Bruno/Clara MUST NOT be prepared!).
    story_notes.read_person_notes(
        con, 5, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda *_a, **_kw: "- 2021-02: CONTATO estudou cartografia nautica (#2).",
    )
    prepared_pids.clear()
    sheets.sync_memoria(con, mem, today="2026-12-30")
    assert 2 not in prepared_pids and 3 not in prepared_pids and 4 not in prepared_pids
    assert mem.execute("SELECT COUNT(*) FROM sheet_notes WHERE backed = 1").fetchone()[0] == 4

    # Stamp MUST be taken BEFORE reading: if a new `story_notes` row lands mid-sync (while Dora is being prepared),
    # the saved `sheets_stamp` must NOT swallow that post-start change!
    _add_contact(
        con, 6, "peva00006", "Eva Mota", "eva@inventario.example",
        [("2021-06-10", 0, "Pesquisa de oceanografia polar profunda.")],
        today_score=8.0,
    )
    interactions.build(con, quiet=True)
    memoria.index(con, mem, quiet=True)
    eva_prep = orig_prep(con, 6, today="2026-12-30")
    eva_bh = eva_prep.blocks[0].digest(story.MODEL, "pt")

    # Trigger a sync for Dora by updating Dora's note text, and mid-sync insert Eva's `story_notes` row!
    dora_bh = orig_prep(con, 5, today="2026-12-30").blocks[0].digest(story.MODEL, "pt")
    con.execute(
        "UPDATE story_notes SET notes = '- 2021-03: CONTATO revisou cartografia nautica etapa 3 (#3).', created_at = created_at + 50"
        " WHERE block_hash = ?",
        (dora_bh,),
    )
    con.commit()

    injected = False

    def inject_concurrent_note(c, pid, **kw):
        nonlocal injected
        res = orig_prep(c, pid, **kw)
        if not injected and int(pid) == 5:
            injected = True
            c.execute(
                "INSERT OR REPLACE INTO story_notes(block_hash, model, lang, first_day, last_day, notes, created_at)"
                " VALUES (?, ?, 'pt', '2021-06-10', '2021-06-10', '- 2021-06: CONTATO pesquisou oceanografia polar (#1).', 1999999999)",
                (eva_bh, story.MODEL),
            )
            c.commit()
        return res

    monkeypatch.setattr(story_notes, "prepare_person", inject_concurrent_note)
    sheets.sync_memoria(con, mem, today="2026-12-30")
    assert injected is True

    # Next `sync_memoria` MUST see that `sheets_stamp` is still behind Eva's concurrent insert and ground Eva's note!
    monkeypatch.setattr(story_notes, "prepare_person", orig_prep)
    sheets.sync_memoria(con, mem, today="2026-12-30")
    eva_backed = mem.execute("SELECT backed FROM sheet_notes WHERE uid = 'peva00006'").fetchone()
    assert eva_backed is not None and eva_backed[0] == 1

    mem.close()
    con.close()


def test_index_and_no_gpu_never_embed_and_building_vectors_leaves_the_notes_alone(
    tmp_path, monkeypatch
):
    import numpy as np
    from contacts import memoria

    db_path = tmp_path / "gpu_vec_notes.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    _add_contact(
        con, 2, "praul0002", "Raul Serra", "raul@inventario.example",
        [
            ("2021-09-10", 0, "Comprei os bilhetes aéreos e reservei a hospedagem costeira ontem."),
            ("2021-09-25", 1, "Precisamos revisar a planilha trimestral de impostos."),
        ],
    )
    interactions.build(con, quiet=True)
    story_notes.read_person_notes(
        con, 2, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda *_a, **_kw: "- 2021-09: CONTATO adquiriu passagens de avião e pousada no litoral (#1).",
    )

    def boom_embed(*_a, **_kw):
        raise AssertionError("index(), refresh(vectors=False), and sync_memoria() must NEVER call the embedding model")

    monkeypatch.setattr(memoria, "ollama_embed", boom_embed)
    mem = memoria.connect(":memory:")
    space = memoria.make_space("stub-sem", "doc: ", "q: ", 8)
    memoria.index(con, mem, quiet=True)
    memoria.refresh(con=con, mem=mem, vectors=False, embedder=boom_embed, quiet=True)
    assert mem.execute("SELECT backed FROM sheet_notes WHERE uid = 'praul0002'").fetchone()[0] == 1

    # Build passage vectors in tiny batches (`EMBED_BATCH = 1` -> 2 batches) and count `sync_memoria` calls:
    # the notes' proof does not use vectors, so building them syncs nothing; remote Ollama is still logged.
    monkeypatch.setattr(memoria, "EMBED_BATCH", 1)
    sync_count = 0
    orig_sync = sheets.sync_memoria

    def spy_sync(*a, **kw):
        nonlocal sync_count
        sync_count += 1
        return orig_sync(*a, **kw)

    monkeypatch.setattr(sheets, "sync_memoria", spy_sync)
    monkeypatch.setattr(
        socket, "getaddrinfo",
        lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.10.55", 11434))],
    )
    ollama.reset_cache()
    settings.save({"ollama_host": "http://192.168.10.55:11434"})
    try:
        memoria.build_vectors(
            mem, space,
            embedder=lambda texts, _m, dim: np.ones((len(texts), dim), dtype=np.float32),
            quiet=True,
        )
        assert sync_count == 0
        check_con = db.connect()
        enrich.ensure_schema(check_con)
        logged = check_con.execute("SELECT what FROM outbound_log WHERE provider = 'ollama'").fetchall()
        check_con.close()
        assert logged
    finally:
        ollama.reset_cache()

    mem.close()
    con.close()


# ------------------------------------------------------------------ 36b Stage A3 tests (Items 6, 7, 8, 10)


def test_year_sheets_run_within_reserved_budget_before_all_blocks_finish_and_refresh_when_more_notes_arrive(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(sheets, "YEAR_MIN_READY_PEOPLE", 1)
    monkeypatch.setattr(sheets, "YEAR_REWRITE_DAYS", 0)
    db_path = tmp_path / "year_early.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    # Contact 2 (closest, 2019): will yield 3 backed notes in 2019 (>= threshold -> 2019 summarized immediately!).
    _add_contact(
        con, 2, "palice002", "Alice Rocha", "alice@inventario.example",
        [
            ("2019-02-10", 0, "Iniciamos astronomia observacional com luneta refratora."),
            ("2019-06-12", 1, "Montamos botanica tropical na estufa nova."),
            ("2019-10-15", 0, "Concluimos ceramica esmaltada no forno eletrico."),
        ] + [(f"2019-{(i % 12) + 1:02d}-20", i % 2, f"Conversa extra {i} no arquivo.") for i in range(18)],
        today_score=60.0,
    )
    # Contact 3 (second, 2018): yields only 1 backed note in 2018, while Contact 5 ALSO has unread 2018 messages
    # -> 2018 does NOT have enough notes yet during a partial run!
    _add_contact(
        con, 3, "pbruno003", "Bruno Prado", "bruno@inventario.example",
        [("2018-04-10", 0, "Estudamos xilogravura japonesa na oficina.")]
        + [(f"2018-{(i % 12) + 1:02d}-22", i % 2, f"Nota curta {i} do Bruno.") for i in range(20)],
        today_score=40.0,
    )
    # Contact 4 (third, ALSO 2019): unread in Round 1; when read in Round 2, adds a new 2019 note -> 2019 MUST refresh by hash!
    _add_contact(
        con, 4, "pclara004", "Clara Lins", "clara@inventario.example",
        [("2019-11-08", 0, "Fizemos expedicao de espeleologia calcaria na serra.")]
        + [(f"2019-{(i % 12) + 1:02d}-25", i % 2, f"Detalhe {i} da Clara.") for i in range(20)],
        today_score=25.0,
    )
    # Contact 5 (fourth, ALSO 2018): unread in Round 1, keeping 2018 pending.
    _add_contact(
        con, 5, "pdora0005", "Dora Paz", "dora@inventario.example",
        [("2018-09-14", 0, "Revisamos cartografia nautica costeira antiga.")]
        + [(f"2018-{(i % 12) + 1:02d}-27", i % 2, f"Detalhe {i} da Dora.") for i in range(20)],
        today_score=10.0,
    )
    interactions.build(con, quiet=True)
    con.close()

    clock = [1000.0]
    monkeypatch.setattr(sheets.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(story_notes.time, "monotonic", lambda: clock[0])

    year_calls: list[str] = []

    def timed_chat(_model, messages, **_kw):
        prompt = messages[-1]["content"]
        if "NOTAS DE " in prompt:
            clock[0] += 15.0
            year_calls.append(prompt)
            if "NOTAS DE 2019" in prompt:
                if "espeleologia" in prompt:
                    return "Em 2019 houve astronomia, botânica, cerâmica e espeleologia [N1, N2, N3, N4]."
                return "Em 2019 houve astronomia, botânica e cerâmica [N1, N2, N3]."
            return "Em 2018 houve xilogravura e cartografia [N1]."

        # Reader call: each block takes 460s out of a 20-min (1200s) budget.
        # With reserved year budget, 2 blocks (920s) fit in the block share (~900s) leaving ~280s for year summaries!
        clock[0] += 460.0
        ref_of = lambda needle: next(ln.split()[0] for ln in prompt.splitlines() if ln.startswith("#") and needle in ln)  # noqa: E731
        if "luneta refratora" in prompt:
            return "\n".join([
                f"- 2019-02: CONTATO iniciou astronomia observacional com luneta refratora ({ref_of('luneta refratora')}).",
                f"- 2019-06: EU montou botanica tropical na estufa nova ({ref_of('botanica tropical')}).",
                f"- 2019-10: CONTATO concluiu ceramica esmaltada no forno eletrico ({ref_of('ceramica esmaltada')}).",
            ])
        if "xilogravura japonesa" in prompt:
            return f"- 2018-04: CONTATO estudou xilogravura japonesa na oficina ({ref_of('xilogravura japonesa')})."
        if "espeleologia calcaria" in prompt:
            return f"- 2019-11: CONTATO fez expedicao de espeleologia calcaria na serra ({ref_of('espeleologia calcaria')})."
        return f"- 2018-09: CONTATO revisou cartografia nautica costeira antiga ({ref_of('cartografia nautica')})."

    # Round 1 (20 min budget): stops block reading after 2 of 4 contacts, STILL writes 2019 (3 notes >= threshold),
    # and holds back 2018 (only 1 note while Contact 5 still has unread 2018 blocks)!
    r1 = sheets.read_sheets(minutes=20, chat=timed_chat, today="2026-12-30", quiet=True)
    assert r1["blocks_read"] == 2 and r1["missing_blocks"] == 2
    assert r1["years_written"] == 1

    con = db.connect()
    y2019_v1 = con.execute("SELECT text, input_hash FROM year_sheets WHERE year = 2019 AND lang = 'pt'").fetchone()
    y2018_v1 = con.execute("SELECT text FROM year_sheets WHERE year = 2018 AND lang = 'pt'").fetchone()
    con.close()
    assert y2019_v1 is not None and "astronomia" in y2019_v1[0] and "espeleologia" not in y2019_v1[0]
    assert y2018_v1 is None

    # Round 2 (20 min budget): reads Contacts 4 and 5 -> 2019 gets Clara's new note so its hash changes and 2019 is
    # REFRESHED, and 2018 now has all blocks read so 2018 is also summarized!
    r2 = sheets.read_sheets(minutes=20, chat=timed_chat, today="2026-12-30", quiet=True)
    assert r2["blocks_read"] == 2 and r2["missing_blocks"] == 0
    assert r2["years_written"] == 2

    con = db.connect()
    y2019_v2 = con.execute("SELECT text, input_hash FROM year_sheets WHERE year = 2019 AND lang = 'pt'").fetchone()
    y2018_v2 = con.execute("SELECT text FROM year_sheets WHERE year = 2018 AND lang = 'pt'").fetchone()
    con.close()
    assert y2019_v2 is not None and y2019_v2[1] != y2019_v1[1] and "espeleologia" in y2019_v2[0]
    assert y2018_v2 is not None and "xilogravura" in y2018_v2[0]


def test_year_sheet_role_guard_uses_only_people_behind_cited_notes_not_whole_year(tmp_path, monkeypatch):
    from contacts import memoria

    db_path = tmp_path / "year_guard.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    # Person 2 (Maria): owner explicitly marked her as `familia` in `profile_overrides` (anchor = 2).
    _add_contact(
        con, 2, "pmaria002", "Maria Prado", "maria@inventario.example",
        [("2019-03-10", 0, "Organizamos o almoco de domingo no sitio antigo.")],
        today_score=50.0,
    )
    con.execute(
        "INSERT INTO profile_overrides(anchor, relation, roles) VALUES (2, 'familia', ?)",
        (json.dumps({"familia": 100}),),
    )
    # Person 3 (Ines): colleague with NO guarded role (`familia`, `romance`, `socio` all unsupported).
    _add_contact(
        con, 3, "pines0003", "Inês Bastos", "ines@inventario.example",
        [("2019-07-15", 0, "Revisamos o relatorio de hidrologia urbana ontem.")],
        today_score=30.0,
    )
    con.commit()
    interactions.build(con, quiet=True)

    story_notes.read_person_notes(
        con, 2, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda *_a, **_kw: "- 2019-03: CONTATO organizou almoco de domingo no sitio antigo (#1).",
    )
    story_notes.read_person_notes(
        con, 3, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda *_a, **_kw: "- 2019-07: CONTATO revisou relatorio de hidrologia urbana (#1).",
    )
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)

    # N1 is Maria (familia supported); N2 is Ines (familia NOT supported!).
    # Sentence 1 cites [N1] ("Maria Prado, sua irmã,") -> ALLOWED.
    # Sentence 2 cites [N2] ("Inês Bastos, sua irmã,") -> MUST BE DROPPED even though Maria is in the same year!
    sheets.write_year_sheets(
        con, mem=mem, today="2026-12-30",
        chat=lambda *_a, **_kw: (
            "Em março de 2019, Maria Prado, sua irmã, organizou o almoço no sítio [N1]. "
            "Em julho de 2019, Inês Bastos, sua irmã, revisou o relatório de hidrologia [N2]."
        ),
    )
    txt, sents_json = con.execute("SELECT text, sentences FROM year_sheets WHERE year = 2019 AND lang = 'pt'").fetchone()
    sents = json.loads(sents_json)
    assert len(sents) == 1
    assert "Maria Prado" in txt
    assert "Inês Bastos" not in txt

    mem.close()
    con.close()


def test_note_codes_only_count_inside_square_brackets_preserving_n95_and_rodovia_n1(tmp_path, monkeypatch):
    from contacts import memoria

    # 1. Year summary sentence extraction:
    # - Bare "rodovia N1" without `[N1]` is NOT a valid citation -> dropped!
    # - "máscaras N95" and "rodovia N1" in a properly `[N1]`-cited sentence MUST stay intact!
    sents = sheets.extract_verified_year_sentences(
        "Vocês viajaram pela rodovia N1 sem colchetes. "
        "Em maio de 2020, você comprou máscaras N95 e seguiu pela rodovia N1 [N1].",
        {"N1": ["e:gm1:1"]},
        lang="pt",
        allowed_dates_text="2020\n2020-05",
    )
    assert len(sents) == 1
    assert "máscaras N95" in sents[0]["text"]
    assert "rodovia N1" in sents[0]["text"]
    assert "[N1]" not in sents[0]["text"]

    # 2. Ask `resolve_open_citations`:
    db_path = tmp_path / "codes_ask.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)
    _add_contact(
        con, 2, "palice002", "Alice Rocha", "alice@inventario.example",
        [("2020-05-10", 0, "Comprei mascaras N95 para a viagem pela rodovia N1.")],
    )
    interactions.build(con, quiet=True)
    story_notes.read_person_notes(
        con, 2, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda *_a, **_kw: "- 2020-05: CONTATO comprou mascaras N95 para viagem pela rodovia N1 (#1).",
    )
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)
    m = memoria.Memoria(con=con, mem=mem, now=_ts("2026-12-30"))

    res = memoria.ask(
        "Como foi 2020?",
        memoria=m,
        chat=lambda *_a: {
            "acao": "responder",
            "consulta": "",
            "resposta": "Em maio de 2020, Alice comprou máscaras N95 para a viagem pela rodovia N1 [N1].",
            "citacoes": ["N1"],
        },
    )
    assert res["found"] is True
    assert "máscaras N95" in res["answer"]
    assert "rodovia N1 [1]" in res["answer"]

    m.close()
    con.close()


def test_sensitive_group_passages_are_filtered_out_before_choosing_year_snippets(tmp_path, monkeypatch):
    from contacts import memoria

    db_path = tmp_path / "sens_group.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    _add_contact(
        con, 2, "pines0002", "Inês Bastos", "ines@inventario.example",
        [("2021-03-10", 0, "Iniciamos o projeto de jardinagem urbana no parque.")],
        today_score=25.0,
    )
    con.execute("INSERT INTO identities(id, kind, value) VALUES (20, 'whatsapp', '+5511988880002')")
    con.execute("INSERT INTO person_identities VALUES (2, 20)")
    con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (10, 'whatsapp', 'g21@g.us', 'Turma do Parque', 1)")
    con.execute("INSERT INTO chat_members VALUES (10, 20)")
    # Session 1 (sensitive: hospital / cirurgia / quimioterapia) and Session 2 (4 hours later, safe: piquenique / mudas).
    con.executemany(
        "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text) VALUES (10, ?, ?, ?, 'text', ?)",
        [
            (_ts("2021-04-02", 9), 20, 0, "Ele ficou internado no hospital para cirurgia e quimioterapia."),
            (_ts("2021-04-02", 15), 20, 0, "Levamos mudas de manjericão para o piquenique no gramado."),
            (_ts("2021-04-02", 16), None, 1, "O piquenique com as mudas de manjericão foi ótimo."),
        ],
    )
    con.commit()
    interactions.build(con, quiet=True)
    story_notes.read_person_notes(
        con, 2, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda *_a, **_kw: "- 2021-03: CONTATO iniciou projeto de jardinagem urbana (#1).",
    )
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)

    seen_year_prompts: list[str] = []
    sheets.write_year_sheets(
        con, mem=mem, today="2026-12-30",
        chat=lambda _m, msgs, **_kw: (
            seen_year_prompts.append(msgs[-1]["content"])
            or "Em 2021 houve jardinagem e piquenique [N1, N2]."
        ),
    )
    assert len(seen_year_prompts) == 1
    assert "manjericão" in seen_year_prompts[0]
    assert "quimioterapia" not in seen_year_prompts[0]
    assert "hospital" not in seen_year_prompts[0]

    mem.close()
    con.close()


# ------------------------------------------------------------------ 36b Stage A4 tests (Items 4, 5, 11b, 12, 13)


def test_wide_questions_use_lexicon_framing_in_four_languages_and_return_panorama(tmp_path, monkeypatch):
    from contacts import lexicon, memoria

    # Framing words must live in `lexicon` across all 4 languages, never a hardcoded set in `sheets.py`.
    assert "question.framing" in lexicon.KEYS
    for lg in ("pt", "en", "it", "es"):
        assert len(lexicon.words("question.framing", (lg,))) >= 10
    assert not hasattr(sheets, "_FRAMING_TERMS")

    db_path = tmp_path / "wide_lex.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)
    _add_contact(
        con, 2, "pines0002", "Inês Bastos", "ines@inventario.example",
        [
            ("2018-05-10", 0, "Começamos a oficina de cerâmica artesanal no bairro."),
            ("2019-04-12", 0, "Iniciamos o curso de botânica no jardim municipal."),
            ("2019-09-18", 1, "As mudas de botânica floresceram na primavera."),
        ],
        today_score=35.0,
    )
    interactions.build(con, quiet=True)
    story_notes.read_person_notes(
        con, 2, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda _m, msgs, **_kw: "\n".join(
            f"{note} ({next(ln.split()[0] for ln in msgs[-1]['content'].splitlines() if ln.startswith('#') and dt in ln)})"
            for dt, note in (
                ("2018-05-10", "- 2018-05: CONTATO iniciou oficina de cerâmica artesanal"),
                ("2019-04-12", "- 2019-04: CONTATO iniciou curso de botânica no jardim"),
                ("2019-09-18", "- 2019-09: EU contou que mudas de botânica floresceram"),
            ) if dt in msgs[-1]["content"]
        ),
    )
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)
    m = memoria.Memoria(con=con, mem=mem, now=_ts("2026-12-30"))

    for q in (
        "Como minha vida mudou ao longo do tempo?",
        "O que aconteceu de importante em 2019?",
        "O que eu fiz em 2019?",
        "What were the highlights of 2019?",
        "Cosa è successo di importante nel 2019?",
        "¿Qué pasó de importante en 2019?",
    ):
        plan = memoria.search_plan(m, q)
        _notes_first, notes_shown, sheet_pids = sheets.open_context(m, q, plan, lang=memoria.language(q))
        assert len(notes_shown) >= 2, f"Expected panorama notes for {q!r}, got 0"
        assert len(sheet_pids) >= 1

    m.close()
    con.close()


def test_named_person_guides_notes_instead_of_filtering_in_open_and_followup_search(tmp_path, monkeypatch):
    from contacts import memoria

    db_path = tmp_path / "named_notes.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    # Ana's own correspondence only talks about botany in 2018.
    _add_contact(
        con, 2, "pana00002", "Ana Prado", "ana@inventario.example",
        [("2018-03-10", 0, "Estudamos botanica tropical na estufa.")],
        today_score=45.0,
    )
    # Bruno's correspondence tells the owner about Ana's move to Lisbon and her architecture studio!
    _add_contact(
        con, 3, "pbruno003", "Bruno Valgrande", "bruno@inventario.example",
        [
            ("2021-05-14", 0, "A Ana Prado contou que abriu escritorio de arquitetura sustentável em Lisboa."),
            ("2021-08-20", 0, "A Ana Prado ganhou premio de urbanismo bioclimatico em Lisboa."),
        ],
        today_score=30.0,
    )
    interactions.build(con, quiet=True)
    story_notes.read_person_notes(
        con, 2, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda *_a, **_kw: "- 2018-03: CONTATO estudou botanica tropical na estufa (#1).",
    )
    story_notes.read_person_notes(
        con, 3, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda *_a, **_kw: (
            "- 2021-05: CONTATO contou que Ana Prado abriu escritorio de arquitetura sustentável em Lisboa (#1).\n"
            "- 2021-08: CONTATO disse que Ana Prado ganhou premio de urbanismo bioclimatico em Lisboa (#2)."
        ),
    )
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)
    m = memoria.Memoria(con=con, mem=mem, now=_ts("2026-12-30"))

    # 1. Name in question (`plan["named"]` non-empty): must NOT filter out Bruno's note about Ana!
    q = "O que aconteceu com o escritório de arquitetura da Ana Prado?"
    plan = memoria.search_plan(m, q)
    assert plan["named"]
    _nf, notes_shown, _pids = sheets.open_context(m, q, plan, "pt")
    assert any("arquitetura" in it["line"] and "Bruno Valgrande" in it["line"] for it in notes_shown.values())

    # Follow-up `buscar` turn (`extend_notes_for_search`) with `named=plan["named"]` must ALSO find Bruno's second note!
    sheets.extend_notes_for_search(
        m, ["urbanismo", "bioclimatico"], plan["filt"], "pt", notes_shown, named=plan["named"]
    )
    assert any("urbanismo" in it["line"] and "Bruno Valgrande" in it["line"] for it in notes_shown.values())

    # 2. Pinned by explicit `uid` (`plan["named"]` empty): MUST strictly filter to Ana's `uid` only!
    plan_uid = memoria.search_plan(m, "O que aconteceu com o escritório de arquitetura?", uid="pana00002")
    assert plan_uid["named"] == []
    _nf_u, notes_uid, _ = sheets.open_context(m, "O que aconteceu com o escritório de arquitetura?", plan_uid, "pt")
    assert notes_uid == {}
    notes_ext_uid: dict[str, dict] = {}
    sheets.extend_notes_for_search(
        m, ["urbanismo", "bioclimatico"], plan_uid["filt"], "pt", notes_ext_uid, named=plan_uid["named"]
    )
    assert notes_ext_uid == {}

    m.close()
    con.close()


def test_decade_period_requires_no_following_year_and_no_preceding_number():
    from contacts import memoria

    now = _ts("2026-12-30")
    # Valid decades:
    p_dec = memoria.parse_period("Como foram os anos 2010?", now)
    assert p_dec is not None and p_dec["start"] == memoria._ts(2010) and p_dec["end"] == memoria._ts(2020)
    p_en = memoria.parse_period("What happened in the 2010s?", now)
    assert p_en is not None and p_en["start"] == memoria._ts(2010) and p_en["end"] == memoria._ts(2020)

    # NOT decades: another year follows ("os anos 2010 e 2011") or a number precedes ("plano de 30 anos 2020")!
    p_two = memoria.parse_period("O que fiz nos anos 2010 e 2011?", now)
    assert p_two is None or (p_two["end"] - p_two["start"]) < 5 * 365 * 86400

    p_num = memoria.parse_period("Qual era o plano de 30 anos 2020?", now)
    assert p_num is not None and p_num["start"] == memoria._ts(2020) and p_num["end"] == memoria._ts(2021)


def test_year_with_subject_caps_note_passages_at_two_and_never_uses_panorama(tmp_path, monkeypatch):
    from contacts import memoria

    db_path = tmp_path / "year_subj.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    # Contact 2 (no notes read): 8 emails in 2019 about "hidrologia" and 8 emails in 2019 about "criptografia".
    _add_contact(
        con, 2, "psearch02", "Carlos Busca", "carlos@inventario.example",
        [(f"2019-0{(i % 8) + 1}-10", i % 2, f"Relatorio detalhado de hidrologia fluvial ponto {i}.") for i in range(8)]
        + [(f"2019-0{(i % 8) + 1}-18", i % 2, f"Analise matematica de criptografia eliptica caso {i}.") for i in range(8)],
        today_score=50.0,
    )
    # Contact 3 (with notes read!): 5 emails + 5 backed notes in 2019 about "hidrologia", plus 4 notes about "jardinagem".
    _add_contact(
        con, 3, "pnotes003", "Diana Notas", "diana@inventario.example",
        [(f"2019-0{m}-05", m % 2, f"Medicao de campo sobre hidrologia costeira marco {m}.") for m in range(1, 6)]
        + [(f"2019-0{m}-22", m % 2, f"Canteiro de jardinagem organica canteiro {m}.") for m in range(1, 5)],
        today_score=10.0,
    )
    interactions.build(con, quiet=True)
    story_notes.read_person_notes(
        con, 3, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda _m, msgs, **_kw: "\n".join(
            [
                f"- 2019-0{m}-05: CONTATO mediu hidrologia costeira marco {m} "
                f"({next(ln.split()[0] for ln in msgs[-1]['content'].splitlines() if ln.startswith('#') and f'2019-0{m}-05' in ln)})."
                for m in range(1, 6)
            ] + [
                f"- 2019-0{m}-22: CONTATO cuidou de jardinagem organica canteiro {m} "
                f"({next(ln.split()[0] for ln in msgs[-1]['content'].splitlines() if ln.startswith('#') and f'2019-0{m}-22' in ln)})."
                for m in range(1, 5)
            ]
        ),
    )
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)
    m = memoria.Memoria(con=con, mem=mem, now=_ts("2026-12-30"))

    # 1. Year + subject WITH matching notes ("hidrologia em 2019"):
    #    Make sure Carlos's 8 search emails rank top 8 in `hybrid` (e.g. "hidrologia fluvial em 2019"),
    #    while notes match "hidrologia" -> every one of them is still shown beside Diana's notes.
    seen_p: list[str] = []
    memoria.ask(
        "O que falamos sobre hidrologia fluvial em 2019?",
        memoria=m,
        chat=lambda _m, msgs, _s: (
            seen_p.append(msgs[-1]["content"])
            or {"acao": "responder", "consulta": "", "resposta": "Hidrologia [P1].", "citacoes": ["P1"]}
        ),
    )
    prompt_1 = seen_p[0]
    trechos_part = prompt_1.split("TRECHOS")[1].split("NOTAS")[0]
    diana_passages_shown = trechos_part.count("Diana Notas")
    carlos_passages_shown = trechos_part.count("Carlos Busca")
    assert carlos_passages_shown == 8       # the notes take no place from what the search found
    assert diana_passages_shown <= memoria.WIDE_K - 8

    # 2. Year + subject WITHOUT matching notes ("criptografia em 2019"):
    #    Panorama stays strictly for questions WITHOUT a subject -> ZERO jardinagem/hidrologia notes shown!
    seen_p.clear()
    memoria.ask(
        "O que falamos sobre criptografia em 2019?",
        memoria=m,
        chat=lambda _m, msgs, _s: (
            seen_p.append(msgs[-1]["content"])
            or {"acao": "responder", "consulta": "", "resposta": "Criptografia [P1].", "citacoes": ["P1"]}
        ),
    )
    assert "NOTAS" not in seen_p[0]
    assert "jardinagem" not in seen_p[0]

    m.close()
    con.close()


def test_sheets_code_size_stays_under_1500_lines_without_dead_code():
    src_path = Path(sheets.__file__)
    n_lines = len(src_path.read_text(encoding="utf-8").splitlines())
    assert n_lines < 1500, f"sheets.py has {n_lines} lines (target < 1500)"
    assert "mode" not in sheet_proof.ParsedNote.__dataclass_fields__
    assert not hasattr(sheets, "classify")


# ------------------------------------------------------------------ 36b Part B tests (Items 14, 15, 16, 17)


def test_reader_line_refs_prove_notes_by_channel_and_timestamp_without_word_or_vector_guessing(
    tmp_path, monkeypatch
):
    from contacts import memoria

    assert not hasattr(sheets, "_ground_note")

    db_path = tmp_path / "part_b14.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    # Person 2 has an email on 2019-04-10 AND a WhatsApp chat on 2019-04-10 (same day, different channels!).
    _add_contact(
        con, 2, "praul0002", "Raul Serra", "raul@inventario.example",
        [("2019-04-10", 0, "Comprei os bilhetes aéreos e reservei a hospedagem costeira ontem.")],
        today_score=35.0,
    )
    con.execute("INSERT INTO identities(id, kind, value) VALUES (20, 'phone', '+5511999990002')")
    con.execute("INSERT INTO person_identities VALUES (2, 20)")
    con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (1, 'whatsapp', 'wa-raul', 'Raul Serra', 0)")
    con.execute("INSERT INTO chat_members(thread_id, identity_id) VALUES (1, 20)")
    con.execute(
        "INSERT INTO chat_messages(id, thread_id, ts, from_me, sender_id, kind, text)"
        " VALUES (1, 1, ?, 0, 20, 'text', 'Trouxe as partituras de violoncelo para o ensaio de sabado.')",
        (_ts("2019-04-10", 18),),
    )
    con.commit()
    interactions.build(con, quiet=True)

    # #1 is the email (09:00), #2 is the WhatsApp chat (18:00).
    # - Note 1 paraphrases #1 with zero shared content words + `(#1)` -> MUST be backed by the email passage!
    # - Note 2 cites `(#2)` -> MUST be backed by the WhatsApp passage (never the email on the same day)!
    # - Note 3 copies exact rare words from #1 ("bilhetes aéreos hospedagem costeira") WITHOUT `(#n)` -> MUST be unbacked!
    # - Note 4 cites nonexistent `(#99)` -> MUST be unbacked!
    story_notes.read_person_notes(
        con, 2, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda *_a, **_kw: "\n".join([
            "- 2019-04: CONTATO organizou deslocamento e estadia na praia (#1).",
            "- 2019-04: CONTATO levou musica erudita para praticarem juntos (#2).",
            "- 2019-04: CONTATO comprou bilhetes aéreos e hospedagem costeira.",
            "- 2019-04: CONTATO viajou para Viena (#99).",
        ]),
    )
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)

    email_key = mem.execute("SELECT key FROM passages WHERE channel = 'email'").fetchone()[0]
    wa_key = mem.execute("SELECT key FROM passages WHERE channel = 'whatsapp'").fetchone()[0]
    rows = mem.execute("SELECT text, passage_keys, backed FROM sheet_notes WHERE uid = 'praul0002' ORDER BY id").fetchall()
    assert len(rows) == 4
    assert rows[0][2] == 1 and json.loads(rows[0][1]) == [email_key] and "#1" not in rows[0][0]
    assert rows[1][2] == 1 and json.loads(rows[1][1]) == [wa_key]
    assert rows[2][2] == 0 and json.loads(rows[2][1]) == []
    assert rows[3][2] == 0 and json.loads(rows[3][1]) == []

    # Unbacked notes (no valid ref) NEVER enter Ask prompts!
    m = memoria.Memoria(con=con, mem=mem, now=_ts("2026-12-30"))
    plan = memoria.search_plan(m, "Como foi 2019?")
    _nf, notes_shown, _pids = sheets.open_context(m, "Como foi 2019?", plan, "pt")
    shown_lines = "\n".join(it["line"] for it in notes_shown.values())
    assert "estadia na praia" in shown_lines and "musica erudita" in shown_lines
    assert "bilhetes" not in shown_lines and "Viena" not in shown_lines

    m.close()
    con.close()


def test_note_date_and_lexicon_negation_checks_mark_mismatched_notes_unbacked(tmp_path, monkeypatch):
    from contacts import lexicon, memoria

    assert "note.negation" in lexicon.KEYS
    for lg in ("pt", "en", "it", "es"):
        assert len(lexicon.words("note.negation", (lg,))) >= 5

    db_path = tmp_path / "part_b15.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    _add_contact(
        con, 2, "pclara002", "Clara Mendes", "clara@inventario.example",
        [
            ("2019-04-12", 0, "Assinamos o contrato da editora no bairro ontem."),
            ("2019-05-18", 0, "Não conseguimos aprovar o orçamento da reforma."),
            ("2019-06-10", 0, "I didn't travel to Dublin for the conference."),
            ("2019-07-15", 0, "Non sono andato a Torino quest'estate."),
            ("2019-08-20", 0, "No pude asistir al seminario en Madrid."),
        ],
        today_score=30.0,
    )
    interactions.build(con, quiet=True)

    story_notes.read_person_notes(
        con, 2, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda *_a, **_kw: "\n".join([
            # 1. Matching date + both affirmative (Portuguese "no bairro" is NOT a negation!) -> backed = 1
            "- 2019-04: CONTATO assinou o contrato da editora (#1).",
            # 2. Mismatched month (2019-05 vs line #1's 2019-04-12) -> backed = 0
            "- 2019-05: CONTATO assinou o contrato da editora (#1).",
            # 3. Mismatched exact day (2019-04-25 vs line #1's 2019-04-12) -> backed = 0
            "- 2019-04-25: CONTATO assinou o contrato da editora (#1).",
            # 4. Affirmative line #1, negated note -> backed = 0
            "- 2019-04: CONTATO não assinou o contrato da editora (#1).",
            # 5. Negated line #2, affirmative note -> backed = 0
            "- 2019-05: CONTATO aprovou o orçamento da reforma (#2).",
            # 6. Negated line #2, negated note -> backed = 1
            "- 2019-05: CONTATO contou que não aprovaram o orçamento da reforma (#2).",
            # 7. English negated line #3, affirmative note -> backed = 0
            "- 2019-06: CONTATO viajou para Dublin na conferência (#3).",
            # 8. Italian negated line #4, affirmative note -> backed = 0
            "- 2019-07: CONTATO foi a Torino no verão (#4).",
            # 9. Spanish negated line #5, affirmative note -> backed = 0
            "- 2019-08: CONTATO participou do seminário em Madrid (#5).",
        ]),
    )
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)

    backed_flags = [
        b for (b,) in mem.execute("SELECT backed FROM sheet_notes WHERE uid = 'pclara002' ORDER BY id")
    ]
    assert backed_flags == [1, 0, 0, 0, 0, 1, 0, 0, 0]

    mem.close()
    con.close()


def test_a_not_elsewhere_in_a_long_message_does_not_take_a_notes_proof_away():
    long = ("Não consegui ligar ontem, desculpa. Assinamos o contrato da editora no bairro. "
            "Não esqueças o guarda-chuva!")
    note = "CONTATO assinou o contrato da editora."
    assert not sheet_proof._denied(note, "pt", [long], "pt")
    assert sheet_proof._denied(note, "pt", ["Que semana longa. Não assinamos o contrato da editora."], "pt")
    assert sheet_proof._denied("CONTATO não assinou o contrato da editora.", "pt", ["Assinamos o contrato da editora."], "pt")
    assert not sheet_proof._denied("CONTATO não assinou o contrato.", "pt", ["O contrato? Não assinamos."], "pt")
    # Nothing in common to compare: a short message with a "not" proves nothing, a long one says it somewhere.
    assert sheet_proof._denied("CONTATO foi de férias.", "pt", ["No, we did not move house."], "en")
    assert not sheet_proof._denied("CONTATO foi de férias.", "pt", ["We are at the beach. The kids swim. It is warm. We did not move house."], "en")
    # Portuguese "no" ("in the") is no "not", with or without a word that other languages share.
    assert not sheet_proof._denied("CONTATO falou sobre o remo.", "pt", ["Conversamos sobre o remo no lago."], "pt")
    assert sheet_proof._denied("CONTATO assistiu ao seminário.", "pt", ["No pude asistir al seminario en Madrid."], "pt")


def test_a_year_still_being_read_waits_for_enough_people_and_is_not_rewritten_every_night(tmp_path, monkeypatch):
    from contacts import memoria

    db_path = tmp_path / "year_people.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)
    monkeypatch.setattr(sheets, "YEAR_MIN_READY_PEOPLE", 2)
    subjects = {2: "a cerâmica esmaltada", 3: "o remo no lago", 4: "o coral da vila"}
    for pid, what in subjects.items():
        _add_contact(con, pid, f"ppessoa{pid:03d}", f"Pessoa Inventada {pid}", f"p{pid}@inventario.example",
                     [(f"2019-0{m}-12", 0, f"Conversamos sobre {what} no encontro {m}.") for m in (2, 5, 8)], today_score=30.0 - pid)
    interactions.build(con, quiet=True)
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)

    def read(pid):
        story_notes.read_person_notes(
            con, pid, model=story.MODEL, lang="pt", today="2026-12-30",
            chat=lambda *_a, **_kw: "\n".join(f"- 2019-0{m}: CONTATO falou sobre {subjects[pid]} (#{n})." for n, m in enumerate((2, 5, 8), 1)))

    written = []

    def writer(_m, msgs, **_kw):
        written.append(msgs[-1]["content"])
        return "Você acompanhou conversas sobre vários encontros [N1]."

    def write(pending):
        return sheets.write_year_sheets(con, mem, lang="pt", pending_years=pending, chat=writer, today="2026-12-30")["written"]

    read(2)
    assert write({2019}) == 0 and written == []         # one person is not "that year"
    read(3)
    assert write({2019}) == 1
    read(4)
    assert write({2019}) == 0                           # the notes grew, but it was written today
    con.execute("UPDATE year_sheets SET created_at = created_at - 8 * 86400")
    con.commit()
    assert write({2019}) == 1
    con.execute("UPDATE year_sheets SET input_hash = 'x'")
    con.commit()
    assert write(set()) == 1                            # everyone read: brought up to date at once
    mem.close()
    con.close()


def test_a_whole_relationship_or_year_is_told_from_the_notes_and_not_refused_as_one_fact(tmp_path, monkeypatch):
    from contacts import memoria

    db_path = tmp_path / "wide.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)
    _add_contact(con, 2, "pclara002", "Clara Mendes", "clara@inventario.example",
                 [(f"{y}-04-12", 0, f"Assinamos o contrato da editora número {y}.") for y in (2009, 2012, 2015)], today_score=30.0)
    interactions.build(con, quiet=True)
    story_notes.read_person_notes(
        con, 2, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda _m, msgs, **_kw: "\n".join(
            f"- {year}-04: EU e CONTATO assinaram um contrato da editora ({n})."
            for n, year in sheets.re.findall(r"^(#\d+) \[(\d{4})", msgs[-1]["content"], sheets.re.M)))
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)
    m = memoria.Memoria(con=con, mem=mem, now=_ts("2026-12-30"))
    asked = []

    def chat(_m, msgs, schema):
        if schema is not memoria.STEP_SCHEMA:
            return {}                       # the planner's turn, not the answer's
        asked.append(msgs)
        return {"acao": "nao_encontrei", "consulta": "", "resposta": "Vocês assinaram contratos [N1].", "citacoes": ["N1"]}

    def no_check(*_a):
        raise AssertionError("no single message answers a whole year")

    for question, uid, notes in (("Quais foram os momentos mais importantes da nossa amizade?", "pclara002", 3),
                                 ("Como mudou minha relação com a Clara Mendes?", None, 3),
                                 ("Como foi 2009 para mim?", None, 1), ("How was 2009 for me?", None, 1)):
        asked.clear()
        r = memoria.ask(question, uid=uid, memoria=m, chat=chat, check=no_check)
        system, prompt = asked[0][0]["content"], asked[0][1]["content"]
        assert r["found"] and r["citations"] and len(asked) == 1, question
        assert len(sheets.re.findall(r"^- \[N\d", prompt, sheets.re.M)) == notes, question
        assert memoria.SYSTEM_WIDE["pt"] in system or memoria.SYSTEM_WIDE["en"] in system, question
    # A fact keeps the rules for one fact.
    asked.clear()
    memoria.ask("Que contrato da editora a Clara Mendes assinou?", memoria=m, chat=chat)
    assert not any(wide in asked[0][0]["content"] for wide in memoria.SYSTEM_WIDE.values())
    mem.close()
    con.close()


def test_a_new_rule_for_the_proof_checks_the_notes_again(tmp_path, monkeypatch):
    from contacts import memoria

    db_path = tmp_path / "grounding.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)
    _add_contact(con, 2, "pclara002", "Clara Mendes", "clara@inventario.example",
                 [("2019-04-12", 0, "Assinamos o contrato da editora no bairro ontem.")], today_score=30.0)
    interactions.build(con, quiet=True)
    story_notes.read_person_notes(con, 2, model=story.MODEL, lang="pt", today="2026-12-30",
                                  chat=lambda *_a, **_kw: "- 2019-04: CONTATO assinou o contrato da editora (#1).")
    mem = memoria.connect(":memory:")
    with monkeypatch.context() as mp:
        mp.setattr(sheet_proof, "_denied", lambda *_a: True)
        memoria.index(con, mem, quiet=True)
        assert mem.execute("SELECT backed FROM sheet_notes").fetchall() == [(0,)]
    sheets.sync_memoria(con, mem, today="2026-12-30")
    assert mem.execute("SELECT backed FROM sheet_notes").fetchall() == [(0,)]       # the same rule: nothing to do
    monkeypatch.setattr(sheets, "GROUNDING_VERSION", "next")
    sheets.sync_memoria(con, mem, today="2026-12-30")
    assert mem.execute("SELECT backed FROM sheet_notes").fetchall() == [(1,)]
    mem.close()
    con.close()


def test_only_notes_with_shown_proof_passages_enter_prompt_and_citing_n_only_cites_shown_passages(
    tmp_path, monkeypatch
):
    from contacts import memoria

    db_path = tmp_path / "part_b16.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)

    # 12 dated emails across 2013..2024 (> TOP_K=8 passages shown on step 1).
    mails = [
        (f"{2013 + i}-05-12", i % 2, f"Conversamos sobre o festival literário edição {i + 1} na livraria.")
        for i in range(12)
    ]
    _add_contact(con, 2, "pana00002", "Ana Prado", "ana@inventario.example", mails, today_score=40.0)
    interactions.build(con, quiet=True)

    def fake_reader(_m, messages, **_kw):
        p = messages[-1]["content"]
        out = []
        for ln in p.splitlines():
            if ln.startswith("#") and "edição " in ln:
                num = ln.split()[0]  # e.g. "#1"
                yr = ln.split("[")[1][:4]
                ed = ln.split("edição ")[1].split()[0]
                out.append(f"- {yr}-05: EU e CONTATO prepararam festival literário edição {ed} ({num}).")
        return "\n".join(out)

    story_notes.read_person_notes(con, 2, model=story.MODEL, lang="pt", today="2026-12-30", chat=fake_reader)
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)
    m = memoria.Memoria(con=con, mem=mem, now=_ts("2026-12-30"))

    seen_prompts: list[str] = []
    r = memoria.ask(
        "Como mudou minha relação com a Ana Prado?",
        memoria=m,
        chat=lambda _m, msgs, _s: (
            seen_prompts.append(msgs[-1]["content"])
            or {"acao": "responder", "consulta": "", "resposta": "Evoluiu nas edições [N1, N2].", "citacoes": ["N1", "N2"]}
        ),
    )
    assert r["found"] is True
    prompt = seen_prompts[0]
    # Every single shown note MUST carry `-> Pk` pointing to a passage actually shown in `TRECHOS`;
    # notes whose proof passage did not fit in `TRECHOS` MUST NOT be shown!
    note_headers = sheets.re.findall(r"^- \[([^\]]+)\]", prompt, flags=sheets.re.M)
    assert 2 <= len(note_headers) <= memoria.WIDE_K
    shown_p_codes = set(sheets.re.findall(r"^\[(P\d+)\]", prompt, flags=sheets.re.M))
    for hdr in note_headers:
        assert "->" in hdr, f"Shown note [{hdr}] lacks a shown proof passage in prompt!"
        targets = [c.strip() for c in hdr.split("->", 1)[1].split(",")]
        assert set(targets) <= shown_p_codes

    # Furthermore, `resolve_open_citations` MUST reject any `N` citation whose passage was NOT in `shown_passages`!
    all_p = [
        memoria.read_passage(m, k)
        for (k,) in mem.execute("SELECT key FROM passages ORDER BY ts ASC LIMIT 2")
    ]
    shown_only_p1 = {"P1": all_p[0]}
    fake_notes = {
        "N1": {"passage_keys": [all_p[1]["key"]], "line": "2014-05 · Ana Prado: edição 2"},
    }
    ans, cited, ok = sheets.resolve_open_citations(
        m, {"acao": "responder", "resposta": "Edição 2 [N1].", "citacoes": ["N1"]}, shown_only_p1, fake_notes
    )
    assert ans is None and cited == [] and ok is False

    m.close()
    con.close()


def test_system_prompt_explains_n_lines_are_less_reliable_model_notes_and_passages_win(tmp_path, monkeypatch):
    from contacts import memoria

    db_path = tmp_path / "part_b17.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = _build_base(db_path)
    _add_contact(
        con, 2, "pines0002", "Inês Bastos", "ines@inventario.example",
        [("2019-04-12", 0, "Iniciamos o curso de botânica no jardim municipal.")],
        today_score=30.0,
    )
    interactions.build(con, quiet=True)
    story_notes.read_person_notes(
        con, 2, model=story.MODEL, lang="pt", today="2026-12-30",
        chat=lambda *_a, **_kw: "- 2019-04: CONTATO iniciou curso de botânica no jardim (#1).",
    )
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)
    m = memoria.Memoria(con=con, mem=mem, now=_ts("2026-12-30"))

    seen_systems: list[str] = []
    memoria.ask(
        "Como foi 2019?",
        memoria=m,
        chat=lambda _m, msgs, _s: (
            seen_systems.append(msgs[0]["content"])
            or {"acao": "responder", "consulta": "", "resposta": "Botânica [N1].", "citacoes": ["N1"]}
        ),
    )
    sys_pt = seen_systems[0].lower()
    assert "n1" in sys_pt or "linhas n" in sys_pt
    assert "modelo" in sys_pt and "menos confi" in sys_pt and "vale o trecho" in sys_pt

    seen_systems.clear()
    with i18n.using("en"):
        memoria.ask(
            "What happened in 2019?",
            memoria=m,
            chat=lambda _m, msgs, _s: (
                seen_systems.append(msgs[0]["content"])
                or {"acao": "responder", "consulta": "", "resposta": "Botany [N1].", "citacoes": ["N1"]}
            ),
        )
    sys_en = seen_systems[0].lower()
    assert "model" in sys_en and "less reliable" in sys_en and "passage" in sys_en

    m.close()
    con.close()




