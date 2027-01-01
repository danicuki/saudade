"""The whole chain, in order: sources -> identity -> understanding.

Every step is incremental (importers rebuild only their own rows; model steps skip
what has not changed), so running it again after adding a file or deciding some
duplicates redoes only what is needed. The steps that use the local model on the
GPU run one at a time, after the fast ones.

The order matters: people must exist before anything about them; matches found on
one build of people can link more people, so the identity loop runs twice; companies
(orgs) are told from people on the final people, and leave the ranking before roles
(tags) and stories, which read it; stories read roles and topics. Circles (a few seconds, no
model) close the fast steps and are redone on the final people, without the companies, where
the local model names the ones whose group titles changed.

Before anything changes, a backup of the database and of the owner's decisions
(`contacts backup`). A source that fails to import keeps its previous rows and the
chain goes on with them; any other step that fails stops it, with the command that
resumes from that step.
"""

from __future__ import annotations

import json
import sqlite3
import time
import traceback
import urllib.request

from . import i18n, ollama, surface
from .i18n import N_, t

FAST = [
    ("import", N_("fontes (agenda, Signal, WhatsApp, LinkedIn, Telegram, Facebook, Instagram, Twitter, ICQ)")),
    ("people", N_("pessoas")),
    ("matches", N_("candidatos a mesma pessoa")),
    ("people", N_("pessoas, com as ligações novas")),
    ("emails", N_("validade dos e-mails")),
    ("circulos", N_("círculos de relacionamento")),
]
GPU = [
    ("embed", N_("vetores das mensagens novas")),
    ("topics", N_("temas")),
    ("judge", N_("juiz local nos pares incertos")),
    ("matches", N_("candidatos, depois do juiz")),
    ("people", N_("pessoas, com as decisões do juiz")),
    ("matches", N_("candidatos, na base nova")),
    ("people", N_("pessoas, final")),
    ("orgs", N_("empresa ou pessoa, para quem ainda não foi examinado")),
    ("circulos", N_("círculos de relacionamento, na base final e sem as empresas, com nomes do modelo local")),
    ("emails", N_("validade dos e-mails, com as pessoas novas")),
    ("topics", N_("temas das pessoas, na base final")),
    ("papeis-estimar", N_("papéis estimados para todos (regras e classificador rápido)")),
    ("relacoes", N_("relações entre as pessoas (casais, família, colegas), por regras")),
    ("tag", N_("papéis das 300 pessoas mais importantes")),
    ("story", N_("a história de cada relação, das 300 mais importantes")),
    ("fichas", N_("notas datadas e fichas do ano para o Perguntar")),
    ("relacoes-modelo", N_("relações em dúvida entre pessoas próximas, com o modelo local (só com --relacoes-modelo)")),
    ("fatos", N_("fatos com data de cada pessoa, tirados das notas")),
]
STEPS = FAST + GPU  # numbered from 1 in this order whatever the flags, so --desde N always names the same step
ARGS = {"judge": ["--limit", "5000"], "orgs": ["--todos"], "tag": ["--limit", "300", "--incertos", "50"], "story": ["--limit", "300"],
        "relacoes-modelo": ["--limite", "40"]}
OPTIONAL = {"relacoes-modelo"}   # steps that run only when asked (their number stays the same)
OLLAMA_TAGS = "http://127.0.0.1:11434/api/tags"  # the local Ollama only


def plan(gpu: bool = True, skip_import: bool = False, start: int = 1,
         optional: frozenset | set = frozenset()) -> list[tuple[int, str, str]]:
    """(number, command, what) for each step to run; an OPTIONAL step only when in `optional`."""
    last = len(FAST) + (len(GPU) if gpu else 0)
    return [(n, command, what) for n, (command, what) in enumerate(STEPS[:last], start=1)
            if n >= start and not (skip_import and command == "import")
            and (command not in OPTIONAL or command in optional)]


def gpu_models() -> dict[str, list[str]]:
    """Each local model the GPU steps use -> the commands that use it."""
    from . import circles, embed, orgs, relations, resolve, story, tags, topics

    uses = [
        ("embed", embed.MODEL),
        ("topics", topics.LABEL_MODEL),
        ("judge", resolve.MODEL),
        ("orgs", orgs.MODEL),
        ("circulos", circles.NAME_MODEL),
        ("tag", tags.MODEL),
        ("story", story.reader_model()),
        ("story", story.writer_model()),
        ("fichas", story.reader_model()),
        ("fichas", story.writer_model()),
        ("relacoes-modelo", relations.MODEL),
        ("fatos", story.reader_model()),
    ]
    out: dict[str, list[str]] = {}
    for command, model in uses:
        cmds = out.setdefault(model, [])
        if command not in cmds:
            cmds.append(command)
    return out


def _tag(name: str) -> str:
    return name if ":" in name else f"{name}:latest"


def missing_models() -> list[str]:
    """The GPU steps' models the active Ollama does not have. Stops when Ollama does not answer."""
    try:
        with ollama.urlopen(OLLAMA_TAGS, timeout=10) as response:
            listed = json.load(response).get("models", [])
    except (OSError, ValueError) as exc:
        raise SystemExit(surface.say(
            terminal=N_(
                "O Ollama não respondeu em {address} ({error}). Inicie o Ollama "
                "ou rode só os passos rápidos: uv run contacts atualizar --sem-gpu"
            ),
            screen=N_(
                "O Ollama não respondeu em {address} ({error}). Inicie o Ollama "
                "ou use Atualizar tudo na tela Fontes para os passos rápidos."
            ),
            address=ollama.address(),
            error=type(exc).__name__,
        ))
    have = {_tag(m[key]) for m in listed for key in ("name", "model") if m.get(key)}
    return [model for model in gpu_models() if _tag(model) not in have]


def _resume(n: int, gpu: bool, dns: bool, relations_model: bool = False) -> str:
    if i18n.current() == "pt":
        flags = ["--sem-importar", "--sem-backup", *([] if gpu else ["--sem-gpu"]), *(["--dns"] if dns else []),
                 *(["--relacoes-modelo"] if relations_model else [])]
        return f"uv run contacts atualizar {' '.join(flags)} --desde {n}"
    flags = ["--no-import", "--no-backup", *([] if gpu else ["--no-gpu"]), *(["--dns"] if dns else []),
             *(["--relations-model"] if relations_model else [])]
    return f"uv run contacts update {' '.join(flags)} --from {n}"


def _auto_refresh_stories(main) -> None:
    """When `story_auto` is enabled, rewrite outdated stories and write missing ones at the end of a `--no-gpu` run
    if local Ollama answers; if Ollama is offline or lacks the model, continue without error."""
    from . import story

    try:
        with ollama.urlopen(OLLAMA_TAGS, timeout=5) as response:
            listed = json.load(response).get("models", [])
    except (OSError, ValueError):
        print(t("Histórias atrasadas mantidas para depois: o Ollama não respondeu."), flush=True)
        return
    if listed:
        have = {_tag(m[key]) for m in listed for key in ("name", "model") if m.get(key)}
        needed = [m for m in dict.fromkeys((story.reader_model(), story.writer_model())) if _tag(m) not in have]
        if needed:
            print(t("Histórias atrasadas mantidas para depois: faltam modelos no Ollama ({models}).",
                    models=", ".join(needed)), flush=True)
            return
    label = t("histórias atrasadas ou que faltam (story_auto)")
    print(f"\n=== {label}", flush=True)
    _call(main, ["story"])


def _auto_transcribe_voice() -> None:
    """When `voice_auto` is enabled, transcribe new voice messages before Ask's index refresh;
    never fails the update pipeline if the engine/model is absent or transcription errors."""
    from . import voice

    try:
        voice.auto_transcribe(quiet=False)
    except (Exception, SystemExit) as exc:
        print(t("Transcrição automática de voz adiada ({error}).", error=type(exc).__name__), flush=True)


# A step that read the base and then writes fails at once ("database is locked", no waiting)
# when another program of the owner's wrote in between: a transcription, the screen. Every step
# can be run again, so it starts over a little later instead of leaving the update half done.
LOCKED_WAITS = (5.0, 20.0)


def _locked(exc: BaseException) -> bool:
    return isinstance(exc, sqlite3.OperationalError) and ("locked" in str(exc) or "busy" in str(exc))


def _call(main, argv: list[str]) -> str | None:
    """Run one command; None when it went well, else a short reason (no names: messages are not printed)."""
    for wait in (*LOCKED_WAITS, None):
        try:
            main(argv)
        except SystemExit as exc:
            if exc.code in (0, None):
                return None
            return exc.code if isinstance(exc.code, str) else t("saiu com código {code}", code=exc.code)
        except Exception as exc:
            if wait is not None and _locked(exc):
                print(t("A base estava em uso por outro programa; tentando esta etapa de novo."), flush=True)
                time.sleep(wait)
                continue
            traceback.print_exc()
            return t("erro {error}", error=type(exc).__name__)
        return None
    return None


def shrink_log(con, say=print) -> None:
    """After a long write, the base's write-ahead log goes back to its size; one line when
    another program keeps it from shrinking (the owner sees a file of gigabytes and no reason)."""
    from . import db

    left = db.shrink_log(con)
    if left > db.WAL_HELD_BYTES:
        say(t("O registro de mudanças da base ocupa {mb} MB e não pôde ser esvaziado: outro programa está "
              "lendo a base há muito tempo. Feche-o para recuperar o espaço.", mb=i18n.fmt_num(left / 2**20)))


def _real_base(main) -> bool:
    """Whether the steps ran for real, on a database file: a test's recorder ran no step."""
    from pathlib import Path

    from . import db

    return (getattr(main, "__module__", "") == "contacts.cli"
            and str(db.DB) != ":memory:" and Path(db.DB).is_file())


def _refresh_indexes(main, gpu: bool) -> None:
    """After the steps, the two search indexes follow the base they were built from: the one of
    Messages, and the one Ask answers from (its words always; its vectors only on a run that
    may use the model, and only when the owner already has them)."""
    from . import db, memoria, text_index

    if not _real_base(main):
        return
    text_index.sync()
    print("\n=== " + t("índice de busca do Perguntar"), flush=True)
    memoria.refresh(vectors=gpu, quiet=False)
    con = db.connect()
    try:
        shrink_log(con)
    finally:
        con.close()


def run_all(gpu: bool = True, skip_import: bool = False, dns: bool = False, backup: bool = True,
            start: int = 1, relations_model: bool = False) -> None:
    from . import settings
    from .cli import display_argv, main

    steps = plan(gpu, skip_import, start, {"relacoes-modelo"} if relations_model else set())
    total = len(FAST) + (len(GPU) if gpu else 0)
    if not steps:
        raise SystemExit(t("Nenhum passo a rodar: --desde vai de 1 a {total}.", total=total))
    if any(n > len(FAST) for n, _, _ in steps) and (missing := missing_models()):
        pulls = "\n".join(f"  ollama pull {model}" for model in missing)
        raise SystemExit(surface.say(
            terminal=N_(
                "Faltam modelos no Ollama ({address}). Baixe-os e rode de novo:\n{pulls}\n"
                "Ou só os passos rápidos: uv run contacts atualizar --sem-gpu"
            ),
            screen=N_(
                "Faltam modelos no Ollama ({address}): {models}. Baixe-os no cartão Inteligência local "
                "(Fontes → Adicionar dados) ou use Atualizar tudo na tela Fontes para os passos rápidos."
            ),
            address=ollama.address(),
            pulls=pulls,
            models=", ".join(missing),
        ))
    started = time.monotonic()
    if backup:
        print("\n=== " + t("cópia de segurança (contacts backup; pule com --sem-backup)"), flush=True)
        if failed := _call(main, ["backup"]):
            raise SystemExit(surface.say(
                terminal=N_(
                    "A cópia de segurança falhou ({failed}); nada foi mudado. "
                    "Para seguir sem ela: uv run contacts atualizar --sem-backup"
                ),
                screen=N_(
                    "A cópia de segurança falhou ({failed}); nada foi mudado. "
                    "Verifique o espaço em disco e tente de novo pela tela Fontes."
                ),
                failed=failed,
            ))
    import_failed = None
    for n, command, what in steps:
        args = list(ARGS.get(command, []))
        if command == "story":
            args = ["--limit", str(settings.get("story_people"))]
        if command in ("fichas", "fatos"):
            args = ["--minutos", str(settings.get("sheets_budget_minutes"))]
        if command == "emails" and dns:
            args = ["--dns"]  # still only when "online": {"dns": true} in config
        if command == "circulos" and n <= len(FAST):
            args = ["--sem-nomear"]  # the fast steps never use the model; the final circles are named on the GPU
        label = t(what)
        shown = " ".join(display_argv([command, *args]))
        print(f"\n=== {n}/{total} {label} (contacts {shown})", flush=True)
        step_started = time.monotonic()
        if n > len(FAST):
            with ollama.logged_step(command):
                failed = _call(main, [command, *args])
        else:
            failed = _call(main, [command, *args])
        if failed and command == "import":
            # Each failed source kept what it had imported before: the rest can run on that.
            import_failed = failed
            print(t("{failed}; continuando com o que já estava importado.", failed=failed), flush=True)
        elif failed:
            lead = "" if surface.on_screen() else "\n"
            raise SystemExit(lead + surface.say(
                terminal=N_("Passo {n} falhou ({failed}). Para retomar sem reimportar: {cmd}"),
                screen=N_("A etapa {step} falhou ({failed}). Corrija o problema e tente essa etapa de novo pela tela Fontes."),
                n=n, step=label, failed=failed, cmd=_resume(n, gpu, dns, relations_model),
            ))
        print(f"=== {label}: {(time.monotonic() - step_started) / 60:.1f} min", flush=True)
    if not gpu and settings.get("story_auto"):
        _auto_refresh_stories(main)
    if settings.get("voice_auto"):
        _auto_transcribe_voice()
    _refresh_indexes(main, gpu)
    minutes = (time.monotonic() - started) / 60
    if import_failed:
        lead = "" if surface.on_screen() else "\n"
        raise SystemExit(lead + surface.say(
            terminal=N_(
                "Pronto em {minutes} min, mas a importação teve falhas ({failed}): o resto "
                "usou o que já estava importado. Troque o arquivo e rode de novo."
            ),
            screen=N_(
                "Pronto em {minutes} min, mas a importação teve falhas ({failed}): o resto "
                "usou o que já estava importado. Envie o arquivo corrigido em Fontes → Adicionar dados e atualize de novo."
            ),
            minutes=f"{minutes:.0f}", failed=import_failed,
        ))
    print("\n" + t("Tudo pronto em {minutes} min.", minutes=f"{minutes:.0f}"))


def _flags(pt: str, en: str) -> tuple[str, str]:
    return (pt, en) if i18n.current() == "pt" else (en, pt)


def register(sub) -> list[str]:
    name, alias = ("atualizar", "update") if i18n.current() == "pt" else ("update", "atualizar")
    p = sub.add_parser(
        name,
        aliases=[alias],
        help=t("roda a cadeia inteira na ordem certa (cópia de segurança, fontes, pessoas, "
               "e-mails, temas, juiz, empresas, papéis, histórias)"),
    )
    p.add_argument(*_flags("--sem-gpu", "--no-gpu"), dest="sem_gpu", action="store_true",
                   help=t("só os passos rápidos, sem o modelo local"))
    p.add_argument(*_flags("--sem-importar", "--no-import"), dest="sem_importar", action="store_true",
                   help=t("não reimporta as fontes"))
    p.add_argument(*_flags("--sem-backup", "--no-backup"), dest="sem_backup", action="store_true",
                   help=t("não faz a cópia de segurança antes (contacts backup)"))
    p.add_argument(*_flags("--desde", "--from"), dest="desde", type=int, default=1, metavar="N",
                   help=t("retoma do passo N (o número em '=== N/...'); os anteriores não rodam"))
    p.add_argument("--dns", action="store_true",
                   help=t('consulta o DNS dos domínios (sai da máquina; só se ligado em '
                          'data/config.json "online": {"dns": true}; senão usa o já guardado)'))
    p.add_argument(*_flags("--relacoes-modelo", "--relations-model"), dest="relacoes_modelo", action="store_true",
                   help=t("no fim, pergunta ao modelo local sobre as relações em dúvida entre pessoas próximas"))
    return ["atualizar"]


def run(args) -> None:
    run_all(gpu=not args.sem_gpu, skip_import=args.sem_importar, dns=args.dns, backup=not args.sem_backup,
            start=args.desde, relations_model=args.relacoes_modelo)
