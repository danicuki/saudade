"""`contacts atualizar` and the operations around it: the order of the steps, what a failed
step does to the rest, the backup of the owner's decisions, company detection over everyone
a campaign can pick, and the update path the docs give. Synthetic data, invented names; no
model, no network (cli.main and the Ollama check are replaced)."""

import argparse
import io
import json
import os
import sqlite3
import sys
import zipfile
from datetime import date
from pathlib import Path

import pytest

from contacts import backup, campaigns, classify, cli, closeness, db, extract, i18n, ollama, orgs, paths, people, pipeline, stats

ROOT = Path(__file__).resolve().parents[1]


def commands(steps) -> list[str]:
    return [command for command, _ in steps]


@pytest.fixture
def calls(monkeypatch):
    """cli.main replaced by a recorder; a test sets `fail` to make one command fail."""
    seen, fail = [], {}

    def main(argv):
        seen.append(list(argv))
        if argv[0] in fail:
            raise fail[argv[0]]

    monkeypatch.setattr(cli, "main", main)
    monkeypatch.setattr(pipeline, "missing_models", lambda: [])
    return seen, fail


# --- order -------------------------------------------------------------------------------

def test_orgs_runs_on_the_final_people_before_roles_and_stories():
    gpu = commands(pipeline.GPU)
    assert "orgs" not in commands(pipeline.FAST) and gpu.count("orgs") == 1
    last_people = len(gpu) - 1 - gpu[::-1].index("people")
    at = gpu.index("orgs")
    assert at == last_people + 1                       # right after the final people
    assert at < gpu.index("tag") and at < gpu.index("story")
    assert at < len(gpu) - 1 - gpu[::-1].index("topics")   # and before the final topics
    assert pipeline.ARGS["orgs"] == ["--todos"]


def test_orgs_todos_means_everyone(monkeypatch):
    got = []
    monkeypatch.setattr(orgs, "find_orgs", lambda limit=800, model=orgs.MODEL: got.append(limit))
    cli.main(["orgs", "--todos"])
    cli.main(["orgs", "-n", "50"])
    cli.main(["orgs"])
    assert got == [None, 50, 800]


def test_steps_keep_their_numbers_whatever_the_flags():
    full = pipeline.plan(optional=pipeline.OPTIONAL)
    assert [n for n, _, _ in full] == list(range(1, len(pipeline.STEPS) + 1))
    assert pipeline.plan() == [s for s in full if s[1] not in pipeline.OPTIONAL]   # optional steps keep their number
    assert [c for _, c, _ in pipeline.plan(gpu=False)] == commands(pipeline.FAST)
    assert pipeline.plan(skip_import=True)[0][0] == 2
    assert pipeline.plan(start=9, optional=pipeline.OPTIONAL) == full[8:]


def test_relations_run_after_the_final_people_and_the_model_only_when_asked(calls):
    gpu = commands(pipeline.GPU)
    last_people = len(gpu) - 1 - gpu[::-1].index("people")
    assert last_people < gpu.index("papeis-estimar") < gpu.index("relacoes") < gpu.index("tag")
    assert gpu.index("tag") < gpu.index("relacoes-modelo")
    seen, _ = calls
    pipeline.run_all(backup=False, skip_import=True, start=len(pipeline.FAST) + gpu.index("relacoes") + 1)
    assert ["relacoes"] in seen and not any(c[0] == "relacoes-modelo" for c in seen)
    seen.clear()
    from contacts import settings

    pipeline.run_all(backup=False, skip_import=True, start=23, relations_model=True)
    assert seen == [["relacoes-modelo", "--limite", "40"], ["fatos", "--minutos", str(settings.get("sheets_budget_minutes"))]]


def test_the_search_indexes_follow_the_base_after_the_steps(calls, monkeypatch, tmp_path):
    """Ask searched an older archive when only its own button refreshed its index: an update now
    ends by bringing both search indexes in line (Ask's vectors only on a run that may use the
    model)."""
    from contacts import memoria, text_index

    seen = []
    monkeypatch.setattr(text_index, "sync", lambda *a, **k: seen.append("messages"))
    monkeypatch.setattr(memoria, "refresh", lambda **k: seen.append(("ask", k)))
    base = tmp_path / "contacts.db"
    base.write_bytes(b"")
    monkeypatch.setattr(db, "DB", base)

    def real(argv):
        pass

    real.__module__ = "contacts.cli"
    pipeline._refresh_indexes(lambda argv: None, gpu=True)      # a test's recorder ran no step: nothing to follow
    assert seen == []
    pipeline._refresh_indexes(real, gpu=False)
    assert seen == ["messages", ("ask", {"vectors": False, "quiet": False})]
    seen.clear()
    pipeline._refresh_indexes(real, gpu=True)
    assert seen == ["messages", ("ask", {"vectors": True, "quiet": False})]
    seen.clear()
    monkeypatch.setattr(db, "DB", tmp_path / "missing.db")
    pipeline._refresh_indexes(real, gpu=True)
    assert seen == []

    # ... and the update calls it once, after its last step, saying whether the model may be used.
    got = []
    monkeypatch.setattr(pipeline, "_refresh_indexes", lambda main, gpu: got.append((len(calls[0]), gpu)))
    pipeline.run_all(gpu=False, skip_import=True, backup=False)
    assert got == [(len(calls[0]), False)] and calls[0]
    pipeline.run_all(gpu=True, skip_import=True, backup=False)
    assert got[-1] == (len(calls[0]), True)


# --- failures ------------------------------------------------------------------------------

def test_a_failed_import_does_not_stop_the_chain(calls, capsys):
    seen, fail = calls
    fail["import"] = SystemExit("Importação: 1 fonte(s) falharam: telegram")
    with pytest.raises(SystemExit) as end:
        pipeline.run_all(gpu=False)
    assert [argv[0] for argv in seen] == ["backup", *commands(pipeline.FAST)]  # every later step ran
    assert end.value.code and "telegram" in end.value.code                  # and the exit is not zero
    assert "continuando com o que já estava importado" in capsys.readouterr().out


def test_a_step_that_found_the_base_in_use_starts_over(monkeypatch, capsys):
    monkeypatch.setattr(pipeline, "LOCKED_WAITS", (0.0, 0.0))
    seen = []

    def main(argv):                               # another program wrote during the first try
        seen.append(list(argv))
        if len(seen) == 1:
            raise sqlite3.OperationalError("database is locked")

    assert pipeline._call(main, ["import"]) is None
    assert seen == [["import"], ["import"]]
    assert "tentando esta etapa de novo" in capsys.readouterr().out

    def always(argv):                             # still in use after every wait: say so, once
        seen.append(list(argv))
        raise sqlite3.OperationalError("database is locked")

    del seen[:]
    assert "OperationalError" in pipeline._call(always, ["import"])
    assert len(seen) == 3

    def broken(argv):                             # any other failure is not tried again
        seen.append(list(argv))
        raise sqlite3.OperationalError("no such table: nada")

    del seen[:]
    assert "OperationalError" in pipeline._call(broken, ["import"])
    assert len(seen) == 1


def test_a_failed_step_stops_with_the_command_that_resumes_it(calls, monkeypatch):
    seen, fail = calls
    fail["tag"] = RuntimeError("boom")
    with pytest.raises(SystemExit) as end:
        pipeline.run_all(gpu=True)
    n = commands(pipeline.STEPS).index("tag") + 1
    assert seen[-1] == ["tag", "--limit", "300", "--incertos", "50"]          # nothing after it ran
    hint = end.value.code
    assert f"Passo {n} falhou" in hint and "RuntimeError" in hint
    command = hint.split("uv run contacts ")[1].split()
    parser = argparse.ArgumentParser()
    pipeline.register(parser.add_subparsers(dest="cmd"))
    args = parser.parse_args(command)
    assert args.sem_importar and args.sem_backup and args.desde == n and not args.sem_gpu

    # Resuming runs that step and the ones after it, nothing before, no new import or backup.
    seen.clear()
    fail.clear()
    pipeline.run(args)
    assert [argv[0] for argv in seen] == [c for c in commands(pipeline.STEPS)[n - 1:] if c not in pipeline.OPTIONAL]


def test_a_failed_backup_stops_before_anything_changes(calls):
    seen, fail = calls
    fail["backup"] = OSError("disco")
    with pytest.raises(SystemExit) as end:
        pipeline.run_all(gpu=False)
    assert seen == [["backup"]] and "--sem-backup" in end.value.code


def test_the_backup_goes_first_and_is_cheap_to_skip(calls):
    seen, _ = calls
    pipeline.run_all(gpu=False, skip_import=True)
    assert seen[0] == ["backup"]
    seen.clear()
    pipeline.run_all(gpu=False, skip_import=True, backup=False)
    assert ["backup"] not in seen and seen[0] == ["people"]
    parser = argparse.ArgumentParser()
    pipeline.register(parser.add_subparsers(dest="cmd"))
    assert parser.parse_args(["atualizar", "--sem-backup"]).sem_backup


# --- models --------------------------------------------------------------------------------

def test_missing_models_stop_before_any_step_with_the_pull_line(monkeypatch):
    listed = {"models": [{"name": "nomic-embed-text:latest", "model": "nomic-embed-text:latest"},
                         {"name": "qwen3.8:latest", "model": "qwen3.8:latest"}]}
    asked = []

    def urlopen(url, timeout=None):
        asked.append(url)
        return io.BytesIO(json.dumps(listed).encode())

    monkeypatch.setattr(ollama, "_open", urlopen)
    needed = pipeline.gpu_models()
    assert {"nomic-embed-text:latest", "qwen3.8:latest", "gemma4:26b-a4b-it-q8_0"} <= set(needed)
    assert pipeline.missing_models() == [m for m in needed if m not in ("nomic-embed-text:latest", "qwen3.8:latest")]
    assert asked and all(url.startswith("http://127.0.0.1:11434/") for url in asked)

    ran = []
    monkeypatch.setattr(cli, "main", lambda argv: ran.append(argv))
    with pytest.raises(SystemExit) as end:
        pipeline.run_all(gpu=True)
    assert ran == [] and "ollama pull gemma4:26b-a4b-it-q8_0" in end.value.code
    pipeline.run_all(gpu=False, skip_import=True)      # the fast steps need no model
    assert ran


def test_ollama_down_says_how_to_go_on(monkeypatch):
    def urlopen(url, timeout=None):
        raise ConnectionRefusedError()

    monkeypatch.setattr(ollama, "_open", urlopen)
    with pytest.raises(SystemExit) as end:
        pipeline.missing_models()
    assert "--sem-gpu" in end.value.code
    with i18n.using("en"):
        with pytest.raises(SystemExit) as end_en:
            pipeline.missing_models()
    assert "uv run contacts update --no-gpu" in end_en.value.code


def test_step_numbers_and_order_are_pinned():
    """Every step keeps its exact number so `--desde N` / `--from N` never shifts."""
    expected = [
        (1, "import"), (2, "people"), (3, "matches"), (4, "people"), (5, "emails"), (6, "circulos"),
        (7, "embed"), (8, "topics"), (9, "judge"), (10, "matches"), (11, "people"), (12, "matches"),
        (13, "people"), (14, "orgs"), (15, "circulos"), (16, "emails"), (17, "topics"),
        (18, "papeis-estimar"), (19, "relacoes"), (20, "tag"), (21, "story"), (22, "fichas"), (23, "relacoes-modelo"),
        (24, "fatos"),
    ]
    actual = [(n, cmd) for n, cmd, _ in pipeline.plan(optional=pipeline.OPTIONAL)]
    assert actual == expected


def test_pipeline_register_accepts_pt_and_en_directly():
    for lang in ("pt", "en"):
        with i18n.using(lang):
            parser = argparse.ArgumentParser()
            pipeline.register(parser.add_subparsers(dest="cmd"))
            a = parser.parse_args(["atualizar", "--sem-gpu", "--sem-importar", "--sem-backup", "--desde", "5", "--relacoes-modelo"])
            b = parser.parse_args(["update", "--no-gpu", "--no-import", "--no-backup", "--from", "5", "--relations-model"])
            assert (a.sem_gpu, a.sem_importar, a.sem_backup, a.desde, a.relacoes_modelo) == (True, True, True, 5, True)
            assert (b.sem_gpu, b.sem_importar, b.sem_backup, b.desde, b.relacoes_modelo) == (True, True, True, 5, True)


def test_pipeline_output_and_resume_in_english(calls, capsys):
    seen, fail = calls
    with i18n.using("en"):
        pipeline.run_all(gpu=False)
    out = capsys.readouterr().out
    assert "=== backup (contacts backup; skip with --no-backup)" in out
    assert "=== 1/6 sources (address book," in out
    assert "=== 6/6 relationship circles (contacts circles --no-names)" in out
    assert "All done in " in out
    assert seen[-1] == ["circulos", "--sem-nomear"]   # canonical internal command stays unchanged

    seen.clear()
    fail["tag"] = RuntimeError("boom")
    n = commands(pipeline.STEPS).index("tag") + 1
    with i18n.using("en"):
        with pytest.raises(SystemExit) as end:
            pipeline.run_all(gpu=True)
    hint = end.value.code
    assert f"Step {n} failed (error RuntimeError)." in hint
    assert f"uv run contacts update --no-import --no-backup --from {n}" in hint
    resume_argv = hint.split("uv run contacts ")[1].split()
    with i18n.using("en"):
        parser = argparse.ArgumentParser()
        pipeline.register(parser.add_subparsers(dest="cmd"))
        args = parser.parse_args(resume_argv)
    assert args.sem_importar and args.sem_backup and args.desde == n and not args.sem_gpu

    # Failed backup and invalid --from translate cleanly too.
    fail.clear()
    fail["backup"] = OSError("disk")
    with i18n.using("en"):
        with pytest.raises(SystemExit) as backup_end:
            pipeline.run_all(gpu=False)
    assert "The backup failed" in backup_end.value.code and "uv run contacts update --no-backup" in backup_end.value.code

    fail.clear()
    with i18n.using("en"):
        with pytest.raises(SystemExit) as range_end:
            pipeline.run_all(gpu=False, start=99)
    assert "No steps to run: --from goes from 1 to 6." in range_end.value.code


# --- company detection --------------------------------------------------------------------

@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB", tmp_path / "orgs.db")
    monkeypatch.setattr(closeness, "build", lambda con=None, today=None: None)  # not what these tests are about
    con = db.connect()
    db.ddl(con, db.PEOPLE_SCHEMA + db.RAW_SCHEMA + closeness.SCHEMA + orgs.SCHEMA)
    con.execute("CREATE TABLE message_flags (message_id INTEGER, from_me, is_draft, is_spam, is_bulk, n_rcpt)")

    def person(pid, name, kinds, ranked=None, is_me=0, in_agenda=0, **counts):
        con.execute("INSERT INTO people(id, uid, name, is_me, in_agenda, n_in_personal, n_out, chat_in, chat_out)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (pid, f"u{pid}", name, is_me, in_agenda, counts.get("n_in", 0), counts.get("n_out", 0),
                     counts.get("chat_in", 0), counts.get("chat_out", 0)))
        ids = [db.identity_id(con, kind, f"{name.split()[0].lower()}-{k}") for k, kind in enumerate(kinds)]
        con.executemany("INSERT INTO person_identities VALUES (?, ?)", [(pid, i) for i in ids])
        if ranked is not None:
            con.execute("INSERT INTO closeness(person_id, today, peak) VALUES (?, ?, ?)", (pid, ranked, ranked))
        return ids

    person(1, "Rafa Dono", ["phone"], is_me=1, chat_in=9)
    person(2, "Ana Primeira", ["phone"], ranked=40.0)
    bento = person(3, "Bento Agenda", ["phone"], in_agenda=1, chat_in=2, chat_out=1)   # unranked, talked on chat
    person(4, "Caio Mudo", ["phone"], in_agenda=1)                                     # in the address book, never talked
    dora = person(5, "Dora Junta", ["phone", "phone"], ranked=10.0)                    # merged after being judged
    con.execute("INSERT INTO person_org VALUES (?, 0.1, 'm', 0)", (dora[1],))          # on her larger identity id
    person(6, "Edu Rede", ["linkedin"], n_out=1)                                       # LinkedIn, wrote to once
    person(7, "Fia Solta", ["phone"], n_in=3)                                          # unknown and unranked
    con.commit()
    con.close()

    judged = []

    def noul(model, state, question, num_ctx=0):
        judged.append(state.split("\n")[0].removeprefix("Nome do contato: "))
        return 0.1

    monkeypatch.setattr(orgs, "noul", noul)
    return judged, bento


def test_orgs_judges_everyone_a_campaign_can_pick_once(world, capsys):
    judged, bento = world
    orgs.find_orgs(limit=1)                 # the top of the ranking only
    assert judged == ["Ana Primeira"]
    judged.clear()
    orgs.find_orgs(limit=None)              # everyone: unranked address-book and LinkedIn contacts too
    assert sorted(judged) == ["Bento Agenda", "Edu Rede"]   # not the merged Dora, not who never talked
    judged.clear()
    orgs.find_orgs(limit=None)
    assert judged == []                     # nobody twice
    con = sqlite3.connect(db.DB)
    assert con.execute("SELECT 1 FROM person_org WHERE anchor = ?", (bento[0],)).fetchone()
    assert con.execute("SELECT COUNT(*) FROM person_org").fetchone()[0] == 4
    assert "que uma campanha pode escolher" in capsys.readouterr().out


# --- backup --------------------------------------------------------------------------------

@pytest.fixture
def owner_db(tmp_path, monkeypatch):
    path = tmp_path / "data" / "contacts.db"
    path.parent.mkdir()
    monkeypatch.setattr(db, "DB", path)
    con = db.connect()
    con.executescript(campaigns.SCHEMA + people.UID_SCHEMA)
    classify.ensure_schema(con)
    ana = db.identity_id(con, "email", "ana@exemplo.com")
    ana_phone = db.identity_id(con, "phone", "+5511900000001")
    beto = db.identity_id(con, "email", "beto@exemplo.com")
    con.execute("INSERT INTO me VALUES ('eu@exemplo.com', 'seed', 3, 1)")
    con.execute("INSERT INTO link_decisions VALUES (?, ?, 1)", (ana, ana_phone))
    con.execute("INSERT INTO do_not_contact(identity_id, reason, uid, created_at) VALUES (?, 'pediu', 'u2', 1)", (beto,))
    con.execute("INSERT INTO profile_overrides(anchor, relation, note) VALUES (?, 'amigo', 'nota inventada')", (ana,))
    con.execute("INSERT INTO person_registry VALUES (?, 'u1')", (ana,))
    con.execute("INSERT INTO contact_log(uid, ts, channel) VALUES ('u1', 1, 'email')")
    con.commit()
    con.close()
    return path


def test_backup_copies_the_database_and_exports_the_owners_decisions(owner_db, capsys):
    for day in (1, 2, 3):
        backup.backup(keep=2, today=date(2026, 11, day))
    where = owner_db.parent / "backups"
    assert sorted(p.name for p in where.iterdir()) == [
        "contacts-2026-11-02.db", "contacts-2026-11-03.db",
        "contacts-decisoes-2026-11-02.json", "contacts-decisoes-2026-11-03.json"]
    if os.name != "nt":   # permission bits are a Unix notion
        assert where.stat().st_mode & 0o777 == 0o700
        assert all(p.stat().st_mode & 0o777 == 0o600 for p in where.iterdir())

    data = json.loads((where / "contacts-decisoes-2026-11-03.json").read_text())["tables"]
    assert data["link_decisions"]["rows"] == [[["email", "ana@exemplo.com"], ["phone", "+5511900000001"], 1]]
    assert data["do_not_contact"]["rows"][0][0] == ["email", "beto@exemplo.com"]
    assert data["profile_overrides"]["identity_columns"] == ["anchor"]
    assert data["person_registry"]["rows"] == [[["email", "ana@exemplo.com"], "u1"]]
    assert data["me"]["rows"] == [["eu@exemplo.com", "seed", 3, 1]]
    assert len(data["contact_log"]["rows"]) == 1 and "campaigns" in data and "uid_former" in data

    copy = sqlite3.connect(where / "contacts-2026-11-03.db")
    original = sqlite3.connect(owner_db)
    for table in ("link_decisions", "do_not_contact", "profile_overrides", "identities"):
        assert copy.execute(f"SELECT * FROM {table}").fetchall() == original.execute(f"SELECT * FROM {table}").fetchall()
    out = capsys.readouterr().out
    assert "@" not in out and "nota" not in out          # numbers and file names only


def test_backup_from_the_command_line_and_other_databases_keep_their_own(owner_db, monkeypatch):
    cli.main(["backup", "--manter", "1"])
    where = owner_db.parent / "backups"
    assert len(list(where.glob("contacts-*.db"))) == 1 and len(list(where.glob("contacts-decisoes-*.json"))) == 1
    demo = owner_db.with_name("demo.db")
    sqlite3.connect(demo).execute("CREATE TABLE x (y)").connection.close()
    backup.backup(keep=1, path=demo, today=date(2026, 1, 1))
    assert len(list(where.glob("contacts-*.db"))) == 1 and len(list(where.glob("demo-*.db"))) == 1


def test_screen_backups_keep_the_days_first_database_copy(owner_db, capsys):
    where, day = owner_db.parent / "backups", date(2026, 11, 7)
    first = backup.backup(today=day, keep_today=True)
    assert first["kept"] is False and first["copy"].exists()

    con = sqlite3.connect(owner_db)
    con.execute("UPDATE do_not_contact SET reason = 'mudou depois'")
    con.commit()
    con.close()
    again = backup.backup(today=day, keep_today=True)
    assert again["kept"] is True and again["copy"] == first["copy"]
    copy = sqlite3.connect(where / "contacts-2026-11-07.db")
    assert copy.execute("SELECT reason FROM do_not_contact").fetchall() == [("pediu",)]   # before the 1st click
    copy.close()
    data = json.loads((where / "contacts-decisoes-2026-11-07.json").read_text())["tables"]
    assert data["do_not_contact"]["rows"][0][1] == "mudou depois"                         # the latest decisions
    assert "a primeira de hoje" in capsys.readouterr().out

    backup.backup(today=day)   # `contacts backup` still replaces the day's copy
    copy = sqlite3.connect(where / "contacts-2026-11-07.db")
    assert copy.execute("SELECT reason FROM do_not_contact").fetchall() == [("mudou depois",)]
    copy.close()


def test_backup_without_room_keeps_the_decisions(owner_db, monkeypatch, capsys):
    monkeypatch.setattr(backup.shutil, "disk_usage", lambda path: type("U", (), {"free": 0})())
    result = backup.backup(today=date(2026, 11, 5))
    assert result["copy"] is None and result["decisions"].exists()
    assert "Pouco espaço" in capsys.readouterr().out


# --- the update path in the docs, the stats, the demo --------------------------------------

def test_extract_finds_the_takeout_zip_in_the_project_or_in_data_takeout(tmp_path, monkeypatch):
    root, takeout = tmp_path, tmp_path / "data" / "takeout"
    takeout.mkdir(parents=True)
    monkeypatch.setattr(extract, "ROOT", root)
    monkeypatch.setattr(extract, "TAKEOUT", takeout)
    with pytest.raises(SystemExit) as none:
        extract.find_zip()
    assert str(Path("data") / "takeout") in none.value.code
    zipfile.ZipFile(takeout / "takeout-20261101T000000Z-001.zip", "w").close()
    assert extract.find_zip() == takeout / "takeout-20261101T000000Z-001.zip"
    zipfile.ZipFile(root / "gmail-takeout-1.zip", "w").close()
    with pytest.raises(SystemExit, match="Mais de um"):
        extract.find_zip()


def test_the_docs_give_the_whole_gmail_path_in_order():
    readme = (ROOT / "README.md").read_text()
    at = readme.index("contacts extract")
    for step in ("ingest", "identify", "me --review", "update"):   # each one after the one before
        at = readme.index(f"contacts {step}", at)
    assert "docs/VALIDATE.md" in readme and "--no-import" in readme and "ssh -N -L 8765:127.0.0.1:8765" in readme
    fontes = (ROOT / "src/contacts/web/static/views/sources.js").read_text()
    assert "/api/sources/run" in fontes and "data/takeout/" in fontes and "sources/" in fontes
    assert "contacts " not in fontes and "uv run" not in fontes


def test_stats_counts_people_by_the_circles_of_the_screens(tmp_path, capsys):
    con = sqlite3.connect(tmp_path / "stats.db")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.RAW_SCHEMA + db.PEOPLE_SCHEMA + closeness.SCHEMA)
    for pid, (today, peak) in enumerate([(25.0, 30.0), (10.0, 12.0), (2.0, 40.0), (1.0, 2.0), (3.0, 5.0)], start=1):
        con.execute("INSERT INTO people(id, uid, name) VALUES (?, ?, 'x')", (pid, f"u{pid}"))
        con.execute("INSERT INTO closeness(person_id, today, peak) VALUES (?, ?, ?)", (pid, today, peak))
    stats.summary(con)
    out = capsys.readouterr().out
    assert "15+" not in out
    assert f"próximos hoje ({closeness.CLOSE}+): 1" in out
    assert f"presentes ({closeness.PRESENT}-{closeness.CLOSE - 1}): 1" in out
    assert "já foram próximos, hoje não: 1" in out and "distantes (contato leve): 2" in out


def test_the_demo_topics_are_in_todays_vector_space(tmp_path, monkeypatch):
    from contacts import embed

    sys.path.insert(0, str(ROOT / "tests"))
    import demo

    monkeypatch.setattr(db, "DB", db.DB)       # generate() points the code at the demo: undone after the test
    monkeypatch.setattr(paths, "DB", paths.DB)
    demo.generate(tmp_path / "demo.db", n_people=40, quiet=True)
    con = sqlite3.connect(tmp_path / "demo.db")
    assert {r[0] for r in con.execute("SELECT LENGTH(centroid) FROM topic_clusters")} == {embed.DIM * 4}
    assert db.get_meta(con, "topics_fit_space") == embed.SPACE



def test_gpu_models_includes_both_story_models_and_story_auto_handles_offline_ollama(monkeypatch, capsys):
    from contacts import settings

    settings.save({
        "story_reader_model": "moe-reader:30b",
        "story_writer_model": "dense-writer:28b",
        "story_people": 120,
        "story_auto": True,
    })
    models = pipeline.gpu_models()
    assert "story" in models["moe-reader:30b"]
    assert "story" in models["dense-writer:28b"]

    # 1. `update --no-gpu` with `story_auto=True` when Ollama is offline: continues without error!
    ran: list[list[str]] = []
    monkeypatch.setattr(cli, "main", lambda argv: ran.append(list(argv)))

    def offline(url, timeout=None):
        raise ConnectionRefusedError("offline")

    monkeypatch.setattr(ollama, "_open", offline)
    pipeline.run_all(gpu=False, skip_import=True, backup=False)
    out_off = capsys.readouterr().out
    assert not any(c[0] == "story" for c in ran)
    assert "o Ollama não respondeu" in out_off

    # 2. `update --no-gpu` with `story_auto=True` when Ollama responds and has both models: refreshes outdated stories!
    ran.clear()
    listed = {
        "models": [
            {"name": "moe-reader:30b", "model": "moe-reader:30b"},
            {"name": "dense-writer:28b", "model": "dense-writer:28b"},
        ]
    }
    monkeypatch.setattr(
        ollama, "_open",
        lambda url, timeout=None: io.BytesIO(json.dumps(listed).encode()),
    )
    pipeline.run_all(gpu=False, skip_import=True, backup=False)
    assert ran[-1] == ["story"]

    # 3. Full GPU pipeline passes configured `story_people` limit to `story` and `sheets_budget_minutes` to `fichas`.
    ran.clear()
    settings.save({"sheets_budget_minutes": 15})
    monkeypatch.setattr(pipeline, "missing_models", lambda: [])
    pipeline.run_all(gpu=True, skip_import=True, backup=False, start=21)
    assert ["story", "--limit", "120"] in ran
    assert ["fichas", "--minutos", "15"] in ran
    assert ran.index(["story", "--limit", "120"]) < ran.index(["fichas", "--minutos", "15"])


def test_voice_auto_off_by_default_runs_before_ask_index_and_never_fails_update(
    calls, monkeypatch, tmp_path, capsys
):
    from contacts import settings, voice
    from contacts.web import server, updates_api

    events: list[str] = []
    monkeypatch.setattr(
        voice,
        "auto_transcribe",
        lambda *a, **kw: events.append("voice") or {"done": 2, "empty": 0, "failed": 0, "pending": 0},
    )
    monkeypatch.setattr(pipeline, "_refresh_indexes", lambda main, gpu: events.append(f"index:{gpu}"))

    # 1. Default (`voice_auto=False`): voice transcription does NOT run during update.
    assert settings.get("voice_auto") is False
    pipeline.run_all(gpu=False, skip_import=True, backup=False)
    assert events == ["index:False"]

    # 2. Enabled (`voice_auto=True`): runs after steps and BEFORE Ask's index refresh!
    events.clear()
    settings.save({"voice_auto": True})
    pipeline.run_all(gpu=False, skip_import=True, backup=False)
    assert events == ["voice", "index:False"]

    # 3. A crash or SystemExit inside voice transcription NEVER brings down `contacts update` or screen updates!
    events.clear()

    def broken_voice(*_a, **_kw):
        events.append("voice_crash")
        raise RuntimeError("broken decoder")

    monkeypatch.setattr(voice, "auto_transcribe", broken_voice)
    pipeline.run_all(gpu=False, skip_import=True, backup=False)
    assert events == ["voice_crash", "index:False"]
    assert "adiada (RuntimeError)" in capsys.readouterr().out

    # Also check screen fast-chain (`updates_api.start_steps(..., auto_voice=True)`): succeeds despite broken voice!
    db_file = tmp_path / "upd.db"
    sqlite3.connect(db_file).close()
    monkeypatch.setattr(db, "DB", db_file)
    monkeypatch.setattr(paths, "DB", db_file)
    step_events: list[str] = []
    monkeypatch.setattr(updates_api, "run_backup", lambda: None)
    monkeypatch.setattr(updates_api, "run_step", lambda con, key, **kw: step_events.append(key))
    started = updates_api.start_steps(["pessoas", "circulos"], "teste", auto_voice=True)
    job_id = started["job"]
    import time

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        j = server.JOBS.get(job_id)
        if j and j["status"] != "running":
            break
        time.sleep(0.05)
    j = server.JOBS.get(job_id)
    assert j is not None and j["status"] == "done"
    assert step_events == ["pessoas", "circulos"]
