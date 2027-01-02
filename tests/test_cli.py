"""CLI aliases (Portuguese and English), translated --help, --lang flag, and dispatch.

Synthetic arguments only; every command handler is replaced by a recorder so no database,
network, or model runs here."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from contacts import (
    backup,
    campaigns,
    circles,
    cli,
    dossier,
    gender,
    i18n,
    languages,
    memoria,
    orgs,
    pipeline,
    places,
    relations,
    resolve,
    roles_estimate,
    sheets,
    tags,
    voice,
)


# Every PT <-> EN command/subcommand/option pair must parse to the exact same Namespace.
EQUIVALENT_INVOCATIONS = [
    # Direct cli.py commands with Portuguese flags
    (["tag", "--limit", "150", "--incertos", "25"], ["tag", "--limit", "150", "--uncertain", "25"]),
    (["orgs", "--todos"], ["orgs", "--all"]),
    # pipeline.py
    (
        ["atualizar", "--sem-gpu", "--sem-importar", "--sem-backup", "--desde", "4", "--dns", "--relacoes-modelo"],
        ["update", "--no-gpu", "--no-import", "--no-backup", "--from", "4", "--dns", "--relations-model"],
    ),
    # Mixed PT command + EN flags and EN command + PT flags
    (["atualizar", "--no-gpu", "--from", "3"], ["update", "--sem-gpu", "--desde", "3"]),
    # backup.py
    (["backup", "--manter", "7"], ["backup", "--keep", "7"]),
    # campaigns.py
    (
        ["divulgar", "--title", "Hello", "--versao", "en", "Title", "https://example.com", "--limit", "20", "--drafts"],
        ["outreach", "--title", "Hello", "--version", "en", "Title", "https://example.com", "--limit", "20", "--drafts"],
    ),
    (
        ["divulgar", "--title", "Hello", "--versao", "es", "Hola", "https://example.com"],
        ["share", "--title", "Hello", "--version", "es", "Hola", "https://example.com"],
    ),
    (["campanhas"], ["campaigns"]),
    (["rascunhar", "3", "--limit", "10"], ["draft", "3", "--limit", "10"]),
    # circles.py
    (
        ["circulos", "--show", "--sem-nomear", "--min", "5", "--juntar", "0.3", "--teto", "200", "--fios", "0.4"],
        ["circles", "--show", "--no-names", "--min", "5", "--join", "0.3", "--cap", "200", "--threads", "0.4"],
    ),
    # dossier.py
    (["dossier", "Ana", "--json", "--pick", "2"], ["profile", "Ana", "--json", "--pick", "2"]),
    # languages.py / gender.py / places.py
    (["linguas"], ["languages"]),
    (["genero"], ["gender"]),
    (["lugares"], ["places"]),
    # memoria.py (top-level + all 3 nested subcommands + all flags)
    (
        [
            "memoria", "indexar", "--vetores", "--limite", "50",
            "--modelo-vetores", "m1", "--prefixo-doc", "d:", "--prefixo-busca", "q:", "--dim", "512",
        ],
        [
            "memory", "index", "--vectors", "--limit", "50",
            "--vector-model", "m1", "--doc-prefix", "d:", "--query-prefix", "q:", "--dim", "512",
        ],
    ),
    (
        ["memoria", "perguntar", "quando viajamos?", "--pessoa", "u1", "--sem-grupos", "--a-fundo", "--modelo", "m2", "--mostrar-trechos"],
        ["memory", "ask", "quando viajamos?", "--person", "u1", "--no-groups", "--deep", "--model", "m2", "--show-passages"],
    ),
    (
        ["memoria", "avaliar", "--pessoas", "80", "--gerar", "5", "--com-modelo", "--modelo", "m3", "--criar-modelo"],
        ["memory", "evaluate", "--people", "80", "--generate", "5", "--with-model", "--model", "m3", "--create-template"],
    ),
    # Mixed nested subcommand
    (["memory", "indexar", "--vectors", "--limite", "10"], ["memoria", "index", "--vetores", "--limit", "10"]),
    # relations.py
    (["relacoes", "--show", "-n", "12"], ["relations", "--show", "-n", "12"]),
    (["relacoes-modelo", "--limite", "25"], ["relations-model", "--limit", "25"]),
    # resolve.py
    (["revisar", "--raio-x"], ["review-queue", "--xray"]),
    # roles_estimate.py
    (["papeis-estimar", "--incertos"], ["estimate-roles", "--uncertain"]),
    (["papeis-estimar", "--incertos"], ["roles-estimate", "--uncertain"]),
    (["sincronizador", "instalar", "--sem-ativar"], ["relay", "install", "--no-enable"]),
    (["sincronizador", "receber"], ["relay", "receive"]),
    (["sincronizador", "estado"], ["relay", "status"]),
    (
        ["story", "--atrasadas", "--estado", "--leitor", "m-leitor"],
        ["story", "--outdated", "--status", "--reader", "m-leitor"],
    ),
    (
        ["fichas", "--limite", "12", "--minutos", "15", "--estado", "--leitor", "m-leitor", "--modelo", "m-ano", "--lang", "en"],
        ["sheets", "--limit", "12", "--minutes", "15", "--status", "--reader", "m-leitor", "--model", "m-ano", "--lang", "en"],
    ),
    (["fatos", "--minutos", "15", "--estado", "--modelo", "m"], ["facts", "--minutes", "15", "--status", "--model", "m"]),
    (
        ["voz", "--transcrever", "--limite", "10", "--modelo", "small", "--refazer-falhas"],
        ["voice", "--transcribe", "--limit", "10", "--model", "small", "--retry-failed"],
    ),
]


@pytest.mark.parametrize("lang", ["pt", "en"])
@pytest.mark.parametrize("pt_argv,en_argv", EQUIVALENT_INVOCATIONS)
def test_pt_and_en_aliases_parse_identically(lang, pt_argv, en_argv):
    with i18n.using(lang):
        pt_args = cli.parse_args(pt_argv)
        en_args = cli.parse_args(en_argv)
    assert vars(pt_args) == vars(en_args)


def test_every_declared_alias_is_tested():
    """Every entry in COMMAND_ALIASES and OPTION_ALIASES appears in EQUIVALENT_INVOCATIONS."""
    seen_tokens = {tok for pair in EQUIVALENT_INVOCATIONS for argv in pair for tok in argv}
    for path, aliases in cli.COMMAND_ALIASES.items():
        assert path[-1] in seen_tokens, f"missing canonical command {path}"
        for alias in aliases:
            assert alias in seen_tokens, f"missing English command alias {alias}"
    for pt_flag, en_flag in cli.OPTION_ALIASES.items():
        assert pt_flag in seen_tokens, f"missing Portuguese flag {pt_flag}"
        assert en_flag in seen_tokens, f"missing English flag {en_flag}"


def test_all_direct_and_already_english_commands_parse_in_both_languages():
    samples = [
        (["extract", "--zip", "a.zip"], "extract"),
        (["ingest", "--workers", "2"], "ingest"),
        (["identify"], "identify"),
        (["import"], "import"),
        (["people"], "people"),
        (["top", "-n", "10", "--by", "peak"], "top"),
        (["review", "-n", "20", "--redo"], "review"),
        (["classify", "--limit", "5", "--min-messages", "3"], "classify"),
        (["profiles", "Ana", "-n", "5"], "profiles"),
        (["set", "Ana", "--relation", "amigo", "--roles", "amigo:80", "--closeness", "4", "--note", "ok", "--pick", "1"], "set"),
        (["embed", "--limit", "10"], "embed"),
        (["tags", "Ana", "-n", "5"], "tags"),
        (["stats"], "stats"),
        (["status"], "status"),
        (["me", "--add", "a@example.com", "--reject", "b@example.com", "--confirm-all"], "me"),
        (["facebook"], "facebook"),
        (["twitter"], "twitter"),
        (["emails", "--dns"], "emails"),
        (["interactions"], "interactions"),
        (["matches"], "matches"),
        (["judge", "--limit", "50"], "judge"),
        (["topics", "--no-labels", "--refit", "-k", "60", "--show"], "topics"),
        (["story", "--limit", "20", "--show", "Ana"], "story"),
        (["substack", "1", "--out", "out.csv"], "substack"),
        (["enrich", "--provider", "github", "--limit", "5", "--uid", "u1", "--dry-run"], "enrich"),
        (["web", "--port", "9000", "--demo"], "web"),
        (["feedback", "--stats", "--status", "novo", "-n", "10"], "feedback"),
    ]
    for lang in ("pt", "en"):
        with i18n.using(lang):
            for argv, expected_cmd in samples:
                args = cli.parse_args(argv)
                assert args.cmd == expected_cmd
    assert cli.parse_args(["extract", "--zip", "a.zip"]).zip == Path("a.zip")


def test_english_aliases_dispatch_to_the_same_handlers_and_arguments(monkeypatch):
    seen = []

    monkeypatch.setattr(pipeline, "run", lambda args: seen.append(("pipeline", args.cmd, args.sem_gpu, args.desde, args.relacoes_modelo)))
    monkeypatch.setattr(campaigns, "run", lambda args: seen.append(("campaigns", args.cmd, getattr(args, "versao", None))))
    monkeypatch.setattr(circles, "run", lambda args: seen.append(("circles", args.cmd, args.sem_nomear, args.juntar, args.teto, args.fios)))
    monkeypatch.setattr(dossier, "run", lambda args: seen.append(("dossier", args.cmd, args.name)))
    monkeypatch.setattr(languages, "run", lambda args: seen.append(("languages", args.cmd)))
    monkeypatch.setattr(gender, "run", lambda args: seen.append(("gender", args.cmd)))
    monkeypatch.setattr(places, "run", lambda args: seen.append(("places", args.cmd)))
    monkeypatch.setattr(memoria, "run", lambda args: seen.append(("memoria", args.cmd, args.memoria_cmd)))
    monkeypatch.setattr(relations, "run", lambda args: seen.append(("relations", args.cmd, getattr(args, "limite", None))))
    monkeypatch.setattr(resolve, "run", lambda args: seen.append(("resolve", args.cmd, getattr(args, "raio_x", None))))
    monkeypatch.setattr(roles_estimate, "run", lambda args: seen.append(("roles_estimate", args.cmd, args.incertos)))
    monkeypatch.setattr(backup, "run", lambda args: seen.append(("backup", args.cmd, args.manter)))
    monkeypatch.setattr(sheets, "run", lambda args: seen.append(("sheets", args.cmd, args.limite, args.minutos, args.estado)))
    monkeypatch.setattr(voice, "run", lambda args: seen.append(("voice", args.cmd, args.transcrever, args.limite, args.modelo)))
    monkeypatch.setattr(orgs, "find_orgs", lambda limit=800: seen.append(("orgs", limit)))
    monkeypatch.setattr(tags, "tag_people", lambda limit=300, incertos=0: seen.append(("tag", limit, incertos)))

    cli.main(["update", "--no-gpu", "--from", "5", "--relations-model"])
    cli.main(["outreach", "--title", "Hello", "--version", "en", "Hi", "https://example.com"])
    cli.main(["share", "--title", "Hello"])
    cli.main(["campaigns"])
    cli.main(["draft", "2"])
    cli.main(["circles", "--no-names", "--join", "0.3", "--cap", "120", "--threads", "0.2"])
    cli.main(["profile", "Ana"])
    cli.main(["languages"])
    cli.main(["gender"])
    cli.main(["places"])
    cli.main(["memory", "index", "--vectors"])
    cli.main(["memory", "ask", "who?", "--no-groups"])
    cli.main(["memory", "evaluate", "--create-template"])
    cli.main(["relations"])
    cli.main(["relations-model", "--limit", "15"])
    cli.main(["review-queue", "--xray"])
    cli.main(["estimate-roles", "--uncertain"])
    cli.main(["roles-estimate", "--uncertain"])
    cli.main(["backup", "--keep", "4"])
    cli.main(["sheets", "--limit", "8", "--minutes", "20", "--status"])
    cli.main(["voice", "--transcribe", "--limit", "5", "--model", "small"])
    cli.main(["orgs", "--all"])
    cli.main(["tag", "--uncertain", "12"])

    assert seen == [
        ("pipeline", "atualizar", True, 5, True),
        ("campaigns", "divulgar", [["en", "Hi", "https://example.com"]]),
        ("campaigns", "divulgar", []),
        ("campaigns", "campanhas", None),
        ("campaigns", "rascunhar", None),
        ("circles", "circulos", True, 0.3, 120, 0.2),
        ("dossier", "dossier", "Ana"),
        ("languages", "linguas"),
        ("gender", "genero"),
        ("places", "lugares"),
        ("memoria", "memoria", "indexar"),
        ("memoria", "memoria", "perguntar"),
        ("memoria", "memoria", "avaliar"),
        ("relations", "relacoes", None),
        ("relations", "relacoes-modelo", 15),
        ("resolve", "revisar", True),
        ("roles_estimate", "papeis-estimar", True),
        ("roles_estimate", "papeis-estimar", True),
        ("backup", "backup", 4),
        ("sheets", "fichas", 8, 20, True),
        ("voice", "voz", True, 5, "small"),
        ("orgs", None),
        ("tag", 300, 12),
    ]


def _collect_help_strings(parser: argparse.ArgumentParser, path: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], str, str]]:
    out = []
    if parser.description:
        out.append((path, "description", parser.description))
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for ca in action._choices_actions:
                out.append(((*path, ca.dest), "cmd_help", ca.help or ""))
            seen: set[int] = set()
            for name, sp in action.choices.items():
                if id(sp) in seen:
                    continue
                seen.add(id(sp))
                out.extend(_collect_help_strings(sp, (*path, name)))
        elif action.dest != "help" and action.help not in (None, argparse.SUPPRESS):
            out.append((path, str(action.option_strings or action.dest), action.help))
    return out


def test_every_help_string_translates_in_english():
    """Not a single help string in the root parser or any of the 41 commands stays in Portuguese."""
    with i18n.using("pt"):
        pt_parser, _, _ = cli.build_parser()
        pt_strings = _collect_help_strings(pt_parser)
    with i18n.using("en"):
        en_parser, _, _ = cli.build_parser()
        en_strings = _collect_help_strings(en_parser)

    assert len(pt_strings) == len(en_strings) > 100
    untranslated = [
        (pt_item, en_item)
        for pt_item, en_item in zip(pt_strings, en_strings)
        if pt_item[2] == en_item[2]
    ]
    assert not untranslated, f"untranslated help strings: {untranslated}"


def _capture_help(argv: list[str], capsys) -> str:
    with pytest.raises(SystemExit) as end:
        cli.main(argv)
    assert end.value.code == 0
    return " ".join(capsys.readouterr().out.split())


def _two_names(help_text: str, first: str, second: str, value: str) -> bool:
    """An option with two names in a help text. Python writes it `--a V, --b V` up to 3.12 and
    `--a, --b V` from 3.13 on."""
    return f"{first} {value}, {second} {value}" in help_text or f"{first}, {second} {value}" in help_text



def test_root_and_subcommand_help_in_pt_and_en(capsys, monkeypatch):
    # Portuguese (default in tests)
    out_pt = _capture_help(["--help"], capsys)
    assert "Mapa privado e local das pessoas no seu arquivo de e-mail." in out_pt
    assert "COMANDO" in out_pt
    # argparse writes an option with two names in one of two ways, by Python version
    assert _two_names(out_pt, "--lingua", "--lang", "{pt,en}")
    assert "atualizar (update)" in out_pt
    assert "roda a cadeia inteira na ordem certa" in out_pt

    # English via CONTACTS_LANG=en
    monkeypatch.setenv("CONTACTS_LANG", "en")
    out_en = _capture_help(["--help"], capsys)
    assert "Private, local map of the people in your email archive." in out_en
    assert "COMMAND" in out_en
    assert _two_names(out_en, "--lang", "--lingua", "{pt,en}")
    assert "update (atualizar)" in out_en
    assert "outreach (share, divulgar)" in out_en
    assert "memory (memoria)" in out_en
    assert "circles (circulos)" in out_en
    assert "Mapa privado" not in out_en
    assert "roda a cadeia inteira" not in out_en

    # Key subcommands in English have English flags, English help, and English metavars
    update_en = _capture_help(["update", "--help"], capsys)
    assert "usage: contacts update " in update_en
    assert "--no-gpu, --sem-gpu" in update_en
    assert _two_names(update_en, "--from", "--desde", "N")
    assert "fast steps only, without the local model" in update_en
    assert "passos rápidos" not in update_en

    memory_en = _capture_help(["memory", "--help"], capsys)
    assert "index (indexar)" in memory_en and "ask (perguntar)" in memory_en and "evaluate (avaliar)" in memory_en

    ask_en = _capture_help(["memory", "ask", "--help"], capsys)
    assert "question" in ask_en
    assert _two_names(ask_en, "--person", "--pessoa", "PERSON")
    assert "--no-groups, --sem-grupos" in ask_en
    assert "--show-passages, --mostrar-trechos" in ask_en
    assert "pergunta" not in ask_en

    outreach_en = _capture_help(["outreach", "--help"], capsys)
    assert _two_names(outreach_en, "--version", "--versao", "LANG TITLE URL")
    assert "IDIOMA" not in outreach_en and "TITULO" not in outreach_en

    circles_en = _capture_help(["circles", "--help"], capsys)
    assert "--no-names, --sem-nomear" in circles_en
    assert _two_names(circles_en, "--join", "--juntar", "JOIN")
    assert _two_names(circles_en, "--cap", "--teto", "CAP")
    assert _two_names(circles_en, "--threads", "--fios", "THREADS")

    backup_en = _capture_help(["backup", "--help"], capsys)
    assert _two_names(backup_en, "--keep", "--manter", "KEEP")
    assert "how many copies to keep (default: 3)" in backup_en

    enrich_en = _capture_help(["enrich", "--help"], capsys)
    assert "gravatar | github | website (if omitted: show what is enabled)" in enrich_en

    story_en = _capture_help(["story", "--help"], capsys)
    assert "--show [NAME]" in story_en and "NOME" not in story_en

    topics_en = _capture_help(["topics", "--help"], capsys)
    assert "--match TEXT" in topics_en and "TEXTO" not in topics_en

    feedback_en = _capture_help(["feedback", "--help"], capsys)
    assert "--set-status ID STATUS" in feedback_en and "ESTADO" not in feedback_en


def test_lang_flag_switches_help_and_runtime_language(capsys, monkeypatch):
    # --lang en overrides default pt for --help (both space and = forms)
    out = _capture_help(["--lang", "en", "--help"], capsys)
    assert "Private, local map of the people in your email archive." in out

    out_eq = _capture_help(["--lang=en", "update", "--help"], capsys)
    assert "fast steps only, without the local model" in out_eq

    # --lingua pt overrides CONTACTS_LANG=en
    monkeypatch.setenv("CONTACTS_LANG", "en")
    out_pt = _capture_help(["--lingua", "pt", "--help"], capsys)
    assert "Mapa privado e local das pessoas no seu arquivo de e-mail." in out_pt

    # --lang also sets i18n.current() while the command runs
    seen_langs = []
    monkeypatch.setattr(languages, "run", lambda args: seen_langs.append(i18n.current()))
    cli.main(["--lang", "pt", "languages"])
    cli.main(["--lang", "en", "linguas"])
    assert seen_langs == ["pt", "en"]
    assert i18n.current() == "en"   # restored after cli.main exits


def test_display_argv_translates_commands_and_flags_in_english():
    assert cli.display_argv(["circulos", "--sem-nomear"]) == ["circulos", "--sem-nomear"]
    with i18n.using("en"):
        assert cli.display_argv(["circulos", "--sem-nomear"]) == ["circles", "--no-names"]
        assert cli.display_argv(["orgs", "--todos"]) == ["orgs", "--all"]
        assert cli.display_argv(["tag", "--limit", "300", "--incertos", "50"]) == ["tag", "--limit", "300", "--uncertain", "50"]
        assert cli.display_argv(["papeis-estimar"]) == ["estimate-roles"]
        assert cli.display_argv(["relacoes"]) == ["relations"]
        assert cli.display_argv(["relacoes-modelo", "--limite", "40"]) == ["relations-model", "--limit", "40"]
        assert cli.display_argv(["memoria", "indexar", "--vetores"]) == ["memory", "index", "--vectors"]
        assert cli.display_argv(["people"]) == ["people"]


def test_terminal_commands_speak_english_end_to_end(tmp_path, monkeypatch, capsys):
    import sqlite3

    from contacts import closeness, db, deliverability, enrich, feedback, stats

    db_path = tmp_path / "en_cli.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = sqlite3.connect(db_path)
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.RAW_SCHEMA + db.PEOPLE_SCHEMA + closeness.SCHEMA)
    con.execute("INSERT INTO people(id, uid, name) VALUES (1, 'u1', 'Alice Example')")
    con.execute("INSERT INTO closeness(person_id, today, peak) VALUES (1, 30.0, 40.0)")
    deliverability.ensure_schema(con)
    con.execute(
        "INSERT INTO email_status(email, status, rule, reason, checked_at) VALUES ('a@b.example', 'active', 'inbound', 'ok', 1)"
    )
    con.commit()

    with i18n.using("en"):
        stats.summary(con)
        deliverability.report(con)
        enrich.print_status(con, {})
        feedback.print_comments([])
    con.close()

    out = capsys.readouterr().out
    assert "GENERAL SUMMARY" in out
    assert "close today" in out
    assert "PERSONAL EMAILS: 1" in out
    assert "wrote in the last 3 years" not in out or "by reason:" in out
    assert "by reason:" in out
    assert "No comments. Use the Comment button" in out
    for pt_only in ("RESUMO GERAL", "E-MAILS PESSOAIS", "por motivo:", "Nenhum comentário"):
        assert pt_only not in out


def test_option_abbreviations_are_rejected_and_full_flags_work():
    """Bilingual option aliases (--limit/--limite, --model/--modelo) make prefix
    abbreviations like --lim and --mod ambiguous; require full option names."""
    for bad in (
        ["story", "--lim", "5"],
        ["story", "--mod", "gemma"],
        ["memoria", "indexar", "--lim", "5"],
        ["memory", "ask", "who", "--mod", "gemma"],
        ["--lan", "en", "stats"],
    ):
        with pytest.raises(SystemExit) as exc:
            cli.parse_args(bad)
        assert exc.value.code == 2, bad

    assert cli.parse_args(["story", "--limit", "5"]).limit == 5
    assert cli.parse_args(["story", "--model", "gemma"]).model == "gemma"
    assert cli.parse_args(["memory", "index", "--limit", "5"]).limite == 5
    assert cli.parse_args(["memory", "index", "--limite", "5"]).limite == 5
    assert cli.parse_args(["memory", "ask", "who", "--model", "gemma"]).modelo == "gemma"
    assert cli.parse_args(["memory", "ask", "who", "--modelo", "gemma"]).modelo == "gemma"


def test_the_report_puts_each_date_in_its_own_five_years():
    import calendar
    import sqlite3

    from contacts import stats

    con = sqlite3.connect(":memory:")
    for year, era in ((1996, "1995-1999"), (2004, "2000-2004"), (2019, "2015-2019"), (2024, "2020-2024"),
                      (2027, "2025-2029"), (2031, "2030-2034")):
        ts = calendar.timegm((year, 6, 1, 0, 0, 0))
        assert con.execute(f"SELECT {stats.ERA.format(col='?1')}", (ts,)).fetchone()[0] == era
    con.close()
