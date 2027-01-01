"""Command line entry point: `contacts <command>`.

Commands and options accept both the original Portuguese names and their English
aliases, while keeping every internal command name and argparse `dest` unchanged
so plugins and callers never break. Help text is translated at parser-build time
from `contacts.i18n` (never when the module loads).
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import os
import sys
from pathlib import Path

from . import i18n, settings
from .i18n import N_, NX_, t

# Modules that bring their own commands: each defines `register(sub) -> list[str]`
# (the command names it added) and `run(args)`. A module not written yet is skipped.
PLUGINS = (
    "sources_facebook", "sources_instagram", "sources_twitter", "deliverability", "interactions", "resolve",
    "topics", "story", "sheets", "life_facts", "dossier", "campaigns", "enrich", "web", "pipeline", "backup",
    "feedback", "circles", "roles_estimate", "memoria", "relations", "languages", "gender", "places", "voice",
    "relay_inbox",
)

# Canonical (internal) command path -> English alias(es), preferred name first.
COMMAND_ALIASES: dict[tuple[str, ...], tuple[str, ...]] = {
    ("atualizar",): ("update",),
    ("divulgar",): ("outreach", "share"),
    ("campanhas",): ("campaigns",),
    ("rascunhar",): ("draft",),
    ("circulos",): ("circles",),
    ("dossier",): ("profile",),
    ("fichas",): ("sheets",),
    ("fatos",): ("facts",),
    ("linguas",): ("languages",),
    ("genero",): ("gender",),
    ("lugares",): ("places",),
    ("memoria",): ("memory",),
    ("memoria", "indexar"): ("index",),
    ("memoria", "perguntar"): ("ask",),
    ("memoria", "avaliar"): ("evaluate",),
    ("relacoes",): ("relations",),
    ("relacoes-modelo",): ("relations-model",),
    ("revisar",): ("review-queue",),
    ("papeis-estimar",): ("estimate-roles", "roles-estimate"),
    ("sincronizador",): ("relay",),
    ("sincronizador", "instalar"): ("install",),
    ("sincronizador", "receber"): ("receive",),
    ("sincronizador", "estado"): ("status",),
    ("voz",): ("voice",),
}

_ALIAS_TO_CANON: dict[tuple[tuple[str, ...], str], str] = {
    (path[:-1], alias): path[-1]
    for path, aliases in COMMAND_ALIASES.items()
    for alias in aliases
}

# Portuguese CLI option flag -> English alias (keeping the original argparse dest).
OPTION_ALIASES: dict[str, str] = {
    "--incertos": "--uncertain",
    "--todos": "--all",
    "--sem-gpu": "--no-gpu",
    "--sem-importar": "--no-import",
    "--sem-backup": "--no-backup",
    "--sem-ativar": "--no-enable",
    "--desde": "--from",
    "--relacoes-modelo": "--relations-model",
    "--manter": "--keep",
    "--versao": "--version",
    "--sem-nomear": "--no-names",
    "--juntar": "--join",
    "--teto": "--cap",
    "--fios": "--threads",
    "--raio-x": "--xray",
    "--vetores": "--vectors",
    "--limite": "--limit",
    "--modelo-vetores": "--vector-model",
    "--prefixo-doc": "--doc-prefix",
    "--prefixo-busca": "--query-prefix",
    "--pessoa": "--person",
    "--sem-grupos": "--no-groups",
    "--a-fundo": "--deep",
    "--modelo": "--model",
    "--mostrar-trechos": "--show-passages",
    "--pessoas": "--people",
    "--gerar": "--generate",
    "--com-modelo": "--with-model",
    "--criar-modelo": "--create-template",
    "--atrasadas": "--outdated",
    "--estado": "--status",
    "--leitor": "--reader",
    "--minutos": "--minutes",
    "--transcrever": "--transcribe",
    "--refazer-falhas": "--retry-failed",
}

_METAVARS: dict[str, str] = {
    "IDIOMA": N_("IDIOMA"),
    "TITULO": N_("TITULO"),
    "ESTADO": N_("ESTADO"),
    "NOME": N_("NOME"),
    "TEXTO": N_("TEXTO"),
}

_POSITIONAL_METAVARS: dict[str, str] = {
    "pergunta": N_("pergunta"),
}

# Plugin help strings that interpolate a module default constant.
_DYNAMIC_HELP: dict[tuple[tuple[str, ...], str], str] = {
    (("backup",), "--manter"): N_("quantas cópias guardar (padrão: {default})"),
    (("circulos",), "--juntar"): N_(
        "quanto dois grupos precisam ter das mesmas pessoas para ficar no mesmo círculo, "
        "de 0 a 1 (padrão: {default}; maior dá círculos menores)"
    ),
    (("circulos",), "--teto"): N_(
        "acima deste tamanho um círculo só cresce com o que já está quase todo dentro dele (padrão: {default})"
    ),
    (("circulos",), "--fios"): N_(
        "maior que 0: conversas de e-mail entre poucas pessoas ajudam a ver se um domínio é de uma "
        "organização (padrão: {default}: não ajudam)"
    ),
}

# Static help strings registered by plugin modules (translated here when building the parser).
_PLUGIN_HELP: tuple[str, ...] = (
    # sources_facebook.py / sources_instagram.py / sources_twitter.py
    N_("importa o arquivo do Facebook (sources/facebook/*.zip): conversas, amigos, curtidas, comentários e a agenda enviada"),
    N_("importa o arquivo do Instagram (sources/instagram/*.zip): seguidores, conversas, amigos próximos e a agenda enviada"),
    N_("importa o arquivo do Twitter/X (sources/twitter/*.zip) e mostra o que foi robô"),
    # deliverability.py
    N_("quais e-mails ainda funcionam (erros de entrega e idade; DNS opcional, sai da máquina; sem sondar servidores)"),
    N_('consulta o DNS dos domínios que faltam no que já está guardado: sai da máquina, e só roda '
       'se ligado em data/config.json ("online": {"dns": true}); sem isto, usa só o já guardado'),
    # interactions.py
    N_("refaz o fluxo único de contatos (e-mail, mensageiros, ligações) por pessoa"),
    # resolve.py
    N_("procura pessoas que talvez sejam a mesma em canais diferentes (só números)"),
    N_("o modelo local opina sobre os pares duvidosos (retomável)"),
    N_("quantos pares julgar nesta rodada (padrão: 100)"),
    N_("raio-x da fila de revisão de duplicatas (só contagens)"),
    N_("mostra contagens da fila por evidência, tipo de identidade, prior, juiz, proximidade e concordância"),
    # topics.py
    N_("agrupa o histórico em temas; temas de cada pessoa e os seus ao longo dos anos"),
    N_("não chama o modelo para dar nome aos temas"),
    N_("refaz o agrupamento mesmo que o arquivo não tenha crescido"),
    N_("número de temas (padrão: escolhido entre 60, 80 e 100)"),
    N_("mostra os temas já calculados (mostra conteúdo: rode você mesmo)"),
    N_("para quem um texto novo interessa; TEXTO ou @arquivo.txt (mostra nomes: rode você mesmo)"),
    N_("quantas pessoas mostrar com --match"),
    # story.py
    N_("escreve a história de cada relação com o modelo local (gemma)"),
    N_("quantas pessoas do topo do ranking (padrão: 300); quem já tem história é sempre revisto"),
    N_("modelo local leitor das notas e conferência (padrão: preferência story_reader_model)"),
    N_("só refaz as histórias já escritas que ficaram atrasadas"),
    N_("mostra quantas histórias estão em dia, atrasadas ou faltando, sem chamar modelo"),
    N_("mostra as histórias já escritas (mostra nomes e conteúdo: rode você mesmo)"),
    # campaigns.py
    N_("prepara a divulgação de um conteúdo: quem, por quê e por qual canal (você aprova e envia cada mensagem)"),
    N_("título do conteúdo"),
    N_("o texto do conteúdo (.txt ou .md)"),
    N_("idioma do conteúdo (pt, en, it...); detectado se omitido"),
    N_("a mesma peça em outra língua, ex.: --versao en 'My title' https://...; repita para mais línguas"),
    N_("máximo de pessoas (padrão: 300)"),
    N_("já escreve os rascunhos com o modelo local (demora)"),
    N_("lista as campanhas com quantas pessoas em cada faixa e estado"),
    N_("escreve (ou retoma) os rascunhos de uma campanha com o modelo local"),
    N_("número da campanha (veja `contacts campanhas`)"),
    N_("exporta os e-mails de quem aceitou receber a newsletter (só com consentimento)"),
    N_("número da campanha (veja `contacts campanhas`); sem ele, quem aceitou em qualquer campanha"),
    N_("arquivo .csv (padrão: data/substack-campanha-N.csv, ou data/substack-todos.csv)"),
    # enrich.py
    N_("busca dados públicos online (desligado por padrão: cada provedor precisa ser ligado em data/config.json)"),
    N_("quantas pessoas do topo da proximidade (padrão: 100)"),
    N_("só esta pessoa (uid estável)"),
    N_("só conta quem seria consultado e diz o que seria enviado"),
    # web/__init__.py
    N_("abre a interface local no navegador (só em 127.0.0.1, com a chave mostrada ao iniciar)"),
    N_("porta em 127.0.0.1 (padrão: 8765)"),
    N_("abre os dados de exemplo, numa pasta à parte (montados na primeira vez)"),
    # backup.py
    N_("cópia de segurança do banco e das suas decisões em data/backups/ (só você lê; nada sai da máquina)"),
    # feedback.py
    N_("lista os seus comentários feitos na interface (com --stats: só contagens)"),
    N_("só números: marcas certo/errado, comentários, suas decisões"),
    N_("só os comentários neste estado"),
    N_("muda o estado de um comentário: novo, visto ou resolvido"),
    N_("quantos comentários, os mais novos primeiro (padrão: 50)"),
    # circles.py
    N_("descobre os círculos de relacionamento (comunidades, escolas, empresas) "
       "nos grupos, listas de e-mail e domínios em comum; só números, salvo --show"),
    N_("mostra os nomes dos círculos (só para você)"),
    N_("não pede nomes ao modelo local; ficam os nomes tirados dos títulos dos grupos"),
    N_("pessoas para ser um círculo (padrão: preferência circle_min_members)"),
    # roles_estimate.py
    N_("estima papéis para todos (regras e um classificador rápido treinado "
       "nas suas respostas e no modelo local); mostra só números"),
    N_("só conta quem ainda precisa do modelo local (papel estimado em dúvida)"),
    # memoria.py
    N_("pergunte ao seu passado: busca no arquivo e responde citando as mensagens"),
    N_("monta ou atualiza data/memoria.db (trechos e busca por palavras; só números)"),
    N_("também os vetores de busca (usa a GPU)"),
    N_("no máximo N vetores nesta rodada (os mais recentes)"),
    N_("responde uma pergunta citando os trechos (mostra conteúdo: rode você mesmo)"),
    N_("uid da pessoa, para fixar de quem se fala"),
    N_("não busca nos grupos"),
    N_("faz várias buscas e junta o que achar (leva minutos)"),
    N_("mostra o texto inteiro de cada trecho citado"),
    N_("mede o piloto e mostra só números agregados"),
    N_("pessoas sorteadas para as perguntas estruturadas"),
    N_("o modelo local escreve N perguntas de conteúdo (GPU)"),
    N_("roda também as suas perguntas abertas (GPU)"),
    N_("cria o arquivo das suas perguntas, se não existir"),
    # relations.py
    N_("relações entre as pessoas (casais, família, colegas), por regras; "
       "mostra só números (--show mostra nomes: rode você mesmo)"),
    N_("lista os pares mais prováveis, com nomes (não recalcula)"),
    N_("quantos pares em --show (padrão: 50)"),
    N_("pergunta ao modelo local sobre os pares em dúvida entre pessoas próximas de você (usa a GPU); mostra só números"),
    N_("quantos pares, os mais próximos primeiro (padrão: 40)"),
    # languages.py / gender.py / places.py
    N_("calcula a língua principal da conversa com cada pessoa (só números)"),
    N_("estima o gênero de cada pessoa pelo prenome e pelas conversas (só números)"),
    N_("estima o país e a cidade de cada pessoa pelas fichas e pelos telefones (só números)"),
)


# Help strings containing a literal "|" need a gettext context so "|" is not read as a plural separator.
_CONTEXT_HELP: dict[str, str] = {
    "gravatar | github | website (sem isto: mostra o que está ligado)": NX_(
        "cli", "gravatar | github | website (sem isto: mostra o que está ligado)"
    ),
}


def _translate_help(text: str, path: tuple[str, ...], option_strings: tuple[str, ...], default) -> str:
    if default is not None:
        for flag in option_strings:
            template = _DYNAMIC_HELP.get((path, flag))
            if template and text == template.format(default=default):
                return t(template, default=default)
    return t(_CONTEXT_HELP.get(text, text))


def _translate_metavar(metavar):
    if isinstance(metavar, tuple):
        return tuple(t(_METAVARS[m]) if m in _METAVARS else m for m in metavar)
    if isinstance(metavar, str) and metavar in _METAVARS:
        return t(_METAVARS[metavar])
    return metavar


class _ParserProxy:
    """Wraps a subcommand ArgumentParser to add English option aliases and translate help."""

    def __init__(self, parser: argparse.ArgumentParser, path: tuple[str, ...], canon: dict[str, dict[str, str]]):
        self._parser = parser
        self._path = path
        self._canon = canon

    def add_argument(self, *option_strings: str, **kwargs):
        english = i18n.current() != "pt"
        if "help" in kwargs and kwargs["help"] not in (None, argparse.SUPPRESS):
            kwargs["help"] = _translate_help(kwargs["help"], self._path, option_strings, kwargs.get("default"))
        if "metavar" in kwargs and kwargs["metavar"] is not None:
            kwargs["metavar"] = _translate_metavar(kwargs["metavar"])
        if option_strings and option_strings[0].startswith("-"):
            opts = list(option_strings)
            pt_flags = [o for o in opts if o in OPTION_ALIASES]
            if pt_flags:
                if "dest" not in kwargs:
                    first = next((o for o in opts if o.startswith("--")), opts[0])
                    kwargs["dest"] = first.lstrip("-").replace("-", "_")
                en_flags = [OPTION_ALIASES[o] for o in pt_flags if OPTION_ALIASES[o] not in opts]
                if english:
                    primary_en = [OPTION_ALIASES[o] for o in pt_flags]
                    rest = [o for o in opts if o not in primary_en]
                    opts = primary_en + rest
                    if "metavar" not in kwargs and kwargs.get("action") not in (
                        "store_true", "store_false", "store_const", "count", "help", "version",
                    ):
                        kwargs["metavar"] = primary_en[0].lstrip("-").replace("-", "_").upper()
                else:
                    opts = opts + en_flags
            return self._parser.add_argument(*opts, **kwargs)
        if english and len(option_strings) == 1 and option_strings[0] in _POSITIONAL_METAVARS and "metavar" not in kwargs:
            kwargs["metavar"] = t(_POSITIONAL_METAVARS[option_strings[0]])
        return self._parser.add_argument(*option_strings, **kwargs)

    def add_subparsers(self, **kwargs):
        dest = kwargs.get("dest") or f"sub_{'_'.join(self._path)}"
        kwargs.setdefault("metavar", t("COMANDO"))
        sub = self._parser.add_subparsers(**kwargs)
        return _SubProxy(sub, self._path, dest, self._canon)

    def __getattr__(self, name: str):
        return getattr(self._parser, name)


class _SubProxy:
    """Wraps an argparse subparsers action to add English command aliases and translate help."""

    def __init__(self, sub, path: tuple[str, ...], dest: str, canon: dict[str, dict[str, str]]):
        self._sub = sub
        self._path = path
        self._dest = dest
        self._canon = canon

    def add_parser(self, name: str, **kwargs):
        english = i18n.current() != "pt"
        canonical = _ALIAS_TO_CANON.get((self._path, name), name)
        full_path = (*self._path, canonical)
        if "help" in kwargs and kwargs["help"] not in (None, argparse.SUPPRESS):
            kwargs["help"] = _translate_help(kwargs["help"], full_path, (), None)
        if "description" in kwargs and kwargs["description"] is not None:
            kwargs["description"] = t(kwargs["description"])
        passed_aliases = list(kwargs.pop("aliases", ()))
        extra_aliases = list(COMMAND_ALIASES.get(full_path, ()))
        en_aliases: list[str] = []
        for alias in (*extra_aliases, *passed_aliases, name):
            if alias != canonical and alias not in en_aliases:
                en_aliases.append(alias)
        if english and en_aliases:
            primary = en_aliases[0]
            aliases = [*en_aliases[1:], canonical]
        else:
            primary = canonical
            aliases = en_aliases
        if aliases:
            kwargs["aliases"] = aliases
        kwargs.setdefault("allow_abbrev", False)
        parser = self._sub.add_parser(primary, **kwargs)
        mapping = self._canon.setdefault(self._dest, {})
        for alias in (primary, *aliases):
            mapping[alias] = canonical
        return _ParserProxy(parser, full_path, self._canon)

    def __getattr__(self, name: str):
        return getattr(self._sub, name)


def display_argv(argv: list[str]) -> list[str]:
    """Format a canonical command argv for display in the current interface language."""
    if not argv or i18n.current() == "pt":
        return list(argv)
    out: list[str] = []
    path: tuple[str, ...] = ()
    in_options = False
    for tok in argv:
        if tok.startswith("-"):
            in_options = True
            out.append(OPTION_ALIASES.get(tok, tok))
        elif not in_options and (*path, tok) in COMMAND_ALIASES:
            path = (*path, tok)
            out.append(COMMAND_ALIASES[path][0])
        else:
            if not path and not in_options:
                path = (tok,)
            out.append(tok)
    return out


def _peek_lang(argv: list[str] | None) -> str | None:
    """Find a top-level --lang/--lingua before the subcommand so --help already speaks it."""
    tokens = sys.argv[1:] if argv is None else list(argv)
    offered = i18n.offered()
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            break
        if tok in ("--lang", "--lingua"):
            val = tokens[i + 1] if i + 1 < len(tokens) else None
            return val if val in offered else None
        if tok.startswith(("--lang=", "--lingua=")):
            val = tok.split("=", 1)[1]
            return val if val in offered else None
        if not tok.startswith("-"):
            break
        i += 1
    return None


def _plugins(sub) -> dict:
    owners = {}
    for name in PLUGINS:
        try:
            module = importlib.import_module(f"contacts.{name}")
        except ModuleNotFoundError as exc:
            if exc.name == f"contacts.{name}":
                continue
            raise
        if hasattr(module, "register"):
            for command in module.register(sub):
                owners[command] = module
    return owners


def build_parser() -> tuple[argparse.ArgumentParser, dict, dict[str, dict[str, str]]]:
    """Build the CLI parser in the current interface language, with PT/EN aliases."""
    parser = argparse.ArgumentParser(
        prog="contacts",
        description=t("Mapa privado e local das pessoas no seu arquivo de e-mail."),
        allow_abbrev=False,
    )
    lang_flags = ("--lingua", "--lang") if i18n.current() == "pt" else ("--lang", "--lingua")
    parser.add_argument(
        *lang_flags,
        dest="lang",
        choices=i18n.offered(),
        default=None,
        help=t("língua da interface (pt, en); padrão: CONTACTS_LANG ou preferência"),
    )
    canon: dict[str, dict[str, str]] = {}
    sub = _SubProxy(
        parser.add_subparsers(dest="cmd", required=True, metavar=t("COMANDO")),
        (),
        "cmd",
        canon,
    )

    p = sub.add_parser("extract", help=t("extrai o mbox do zip do Google Takeout"))
    p.add_argument("--zip", type=Path, default=None)

    p = sub.add_parser("ingest", help=t("indexa o mbox no SQLite local (reconstrói do zero)"))
    p.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2))

    sub.add_parser("identify", help=t("descobre quais endereços são seus e calcula números por contato"))
    imp = sub.add_parser("import", help=t("importa as outras fontes em sources/ (agenda, redes, mensageiros)"))
    imp.add_argument("--force", action="store_true", help=t("lê de novo também as fontes cujos arquivos não mudaram"))
    p = sub.add_parser("accents", help=t("recupera acentos que a exportação do Gmail perdeu (roda sozinho após importar)"))
    p.add_argument("--force", action="store_true", help=t("refaz mesmo sem mensagens novas"))
    p.add_argument("--ai", action="store_true", help=t("pergunta ao modelo local o que as palavras do arquivo não resolvem (usa a GPU)"))
    sub.add_parser("people", help=t("junta endereços, telefones e contatos da agenda em pessoas"))
    p = sub.add_parser("top", help=t("lista as pessoas com mais troca, com e-mails e telefones"))
    p.add_argument("-n", type=int, default=50, help=t("quantas pessoas (padrão: 50)"))
    p.add_argument("--by", choices=("today", "peak"), default="today", help=t("ordenar por hoje ou pelo auge"))
    p = sub.add_parser("review", help=t("você marca, com poucas letras, o que cada pessoa importante é para você"))
    p.add_argument("-n", type=int, default=100, help=t("quantas pessoas percorrer (padrão: 100)"))
    p.add_argument("--redo", action="store_true", help=t("inclui as que você já marcou"))
    p = sub.add_parser("classify", help=t("descreve cada relação com um modelo local (Ollama)"))
    p.add_argument("--model", default=None)
    p.add_argument("--limit", type=int, default=None, help=t("só as N pessoas de maior volume"))
    p.add_argument("--min-messages", type=int, default=5)
    p = sub.add_parser("profiles", help=t("mostra as descrições geradas (opcionalmente filtrando por nome)"))
    p.add_argument("name", nargs="?")
    p.add_argument("-n", type=int, default=50)
    p = sub.add_parser("set", help=t("corrige à mão a relação ou a proximidade de uma pessoa"))
    p.add_argument("name")
    p.add_argument("--relation", default=None, help=t("o papel principal"))
    p.add_argument("--roles", nargs="+", default=None, help=t("papéis com peso, ex.: amigo:90 socio:10"))
    p.add_argument("--closeness", type=int, choices=range(1, 6), default=None)
    p.add_argument("--note", default=None, help=t("um fato em texto livre, ex.: 'é minha irmã'"))
    p.add_argument("--pick", type=int, default=None, help=t("qual das pessoas listadas, quando há homônimos"))
    p = sub.add_parser("embed", help=t("vetoriza todo o histórico com o nomic-embed-text local "
                                       "(prefixo clustering:, 768 dimensões)"))
    p.add_argument("--limit", type=int, default=None)
    p = sub.add_parser("tag", help=t("dá a cada pessoa várias tags, cada uma com probabilidade (modelo local)"))
    p.add_argument("--limit", type=int, default=300, help=t("quantas pessoas do topo do ranking (padrão: 300)"))
    p.add_argument("--incertos", type=int, default=0, metavar="N",
                   help=t("mais N pessoas cujo papel estimado está em dúvida (veja contacts papeis-estimar)"))
    p = sub.add_parser("tags", help=t("mostra as tags de cada pessoa (opcionalmente filtrando por nome)"))
    p.add_argument("name", nargs="?")
    p.add_argument("-n", type=int, default=50)
    p = sub.add_parser("orgs", help=t("lê algumas mensagens de cada contato e tira as empresas do ranking"))
    p.add_argument("-n", type=int, default=800, help=t("quantos contatos do topo examinar (padrão: 800)"))
    p.add_argument("--todos", action="store_true",
                   help=t("examina todos que uma campanha pode escolher (quem já foi examinado fica)"))
    sub.add_parser("stats", help=t("mostra só números agregados (sem nomes, endereços ou conteúdo)"))
    sub.add_parser("status", help=t("mostra o estado das etapas e quantas histórias estão atrasadas, sem chamar modelo"))
    p = sub.add_parser("me", help=t("lista os endereços marcados como seus, para você conferir"))
    p.add_argument("--add", nargs="+", metavar="EMAIL", help=t("marca endereços como seus"))
    p.add_argument("--reject", nargs="+", metavar="EMAIL", help=t("marca endereços como não sendo seus"))
    p.add_argument("--confirm-all", action="store_true", help=t("confirma todos os pendentes"))
    p.add_argument("--review", action="store_true",
                   help=t("pergunta endereço por endereço se é seu e recalcula no final"))
    p.add_argument("--candidates", action="store_true",
                   help=t("lista endereços que podem ser apelidos seus ou endereços de grupo"))

    owners = _plugins(sub)
    return parser, owners, canon


def _canonicalize(args: argparse.Namespace, canon: dict[str, dict[str, str]]) -> None:
    """Normalize any command or subcommand alias back to its canonical internal name."""
    for dest, mapping in canon.items():
        value = getattr(args, dest, None)
        if value in mapping:
            setattr(args, dest, mapping[value])


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments and normalize aliases to their canonical internal names."""
    lang = _peek_lang(argv)
    ctx = i18n.using(lang) if lang else contextlib.nullcontext()
    with ctx:
        parser, _, canon = build_parser()
        args = parser.parse_args(argv)
        _canonicalize(args, canon)
        return args


def _dispatch(args: argparse.Namespace, owners: dict) -> None:
    if args.cmd in owners:
        if args.cmd == "judge":
            from . import ollama

            with ollama.logged_step("judge"):
                owners[args.cmd].run(args)
        else:
            owners[args.cmd].run(args)
    elif args.cmd == "extract":
        from .extract import extract

        extract(args.zip)
    elif args.cmd == "ingest":
        from .ingest import ingest

        from . import accents

        ingest(workers=args.workers)
        accents.report()
    elif args.cmd == "identify":
        from .identity import identify

        identify()
    elif args.cmd == "import":
        from .sources import import_all

        from . import accents

        import_all(force=args.force)
        accents.report()
    elif args.cmd == "accents":
        from . import accents

        accents.report(force=args.force)
        if args.ai:
            from . import accents_ai

            accents_ai.report()
    elif args.cmd == "people":
        from .people import build_people

        build_people()
    elif args.cmd == "top":
        from .people import print_top

        print_top(args.n, args.by)
    elif args.cmd == "review":
        from .review import review

        review(args.n, args.redo)
    elif args.cmd == "classify":
        from .classify import DEFAULT_MODEL, classify

        classify(model=args.model or DEFAULT_MODEL, limit=args.limit, min_messages=args.min_messages)
    elif args.cmd == "profiles":
        from .classify import print_profiles

        print_profiles(args.name, args.n)
    elif args.cmd == "set":
        from .classify import set_override

        set_override(args.name, args.relation, args.roles, args.closeness, args.note, args.pick)
    elif args.cmd == "embed":
        from .embed import embed

        embed(args.limit)
    elif args.cmd == "tag":
        from .tags import tag_people

        tag_people(limit=args.limit, incertos=args.incertos)
    elif args.cmd == "tags":
        from .tags import print_tags

        print_tags(args.name, args.n)
    elif args.cmd == "orgs":
        from .orgs import find_orgs

        find_orgs(None if args.todos else args.n)
    elif args.cmd == "stats":
        from .stats import report

        report()
    elif args.cmd == "status":
        from .stats import status_report

        status_report()
    elif args.cmd == "me":
        from .identity import print_alias_candidates, print_me, review

        if args.review:
            review()
        elif args.candidates:
            print_alias_candidates()
        else:
            print_me(add=args.add, reject=args.reject, confirm_all=args.confirm_all)


def main(argv: list[str] | None = None) -> None:
    lang = _peek_lang(argv)
    ctx = i18n.using(lang) if lang else contextlib.nullcontext()
    with settings.held(), ctx:
        parser, owners, canon = build_parser()
        args = parser.parse_args(argv)
        _canonicalize(args, canon)
        _dispatch(args, owners)


if __name__ == "__main__":
    main()
