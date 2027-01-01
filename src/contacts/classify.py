"""Describe each relationship with a local language model.

For every person with real two-way exchange, a sample of the correspondence
(email and messengers, both directions, spread over the years) goes to a model
running on this machine through Ollama, which answers with a small JSON
profile. Nothing leaves the machine: only a local Ollama server is accepted
and cloud-hosted models are refused.

Profiles are keyed by a stable identity, so they survive `contacts people`
rebuilds, and are only recomputed when the person's sample changes.
"""

from __future__ import annotations

import hashlib
import json
import time
import urllib.request
from collections import Counter
from datetime import datetime, timezone

from . import db, i18n, interactions, markers
from .i18n import t
from .identity import norm_name
from .paths import DATA

OLLAMA = "http://127.0.0.1:11434/api/chat"
DEFAULT_MODEL = "qwen3.6:35b"  # in a small trial a 12b model contradicted its own evidence
PROMPT_VERSION = 5  # bump when instructions or labels change, so profiles are redone
MAX_SNIPPETS = 40
SNIPPET_CHARS = 500
TWO_WAY = "((p.n_out_small >= 1 AND p.n_in_personal >= 1) OR (p.chat_in >= 1 AND p.chat_out >= 1))"
VOLUME = "(p.n_out_small + p.n_in_personal + p.chat_in + p.chat_out)"

# A relationship usually has several sides (an old friend who was also
# a business partner), so each person gets several roles, each with the share of
# the relationship it accounts for. The largest share is the main role.
ROLES = [
    "familia", "conjuge_ou_namoro", "amigo", "socio", "colega_de_trabalho", "equipe", "academico",
    "colega_de_estudo", "cliente", "prestador_de_servico", "conhecido", "organizacao", "nao_pessoa",
    "desconhecido",
]
# Models sometimes answer outside the list; map what they meant, most specific first.
_NEAR = (
    ("conjuge", "conjuge_ou_namoro"), ("namor", "conjuge_ou_namoro"), ("amoros", "conjuge_ou_namoro"),
    ("famil", "familia"), ("parente", "familia"), ("soci", "socio"), ("fundador", "socio"),
    ("amig", "amigo"), ("academ", "academico"), ("orientad", "academico"), ("profess", "academico"),
    ("estud", "colega_de_estudo"), ("client", "cliente"), ("equipe", "equipe"), ("funcion", "equipe"),
    ("colega", "colega_de_trabalho"), ("trabalh", "colega_de_trabalho"), ("profission", "colega_de_trabalho"),
    ("prestador", "prestador_de_servico"), ("servic", "prestador_de_servico"), ("fornec", "prestador_de_servico"),
    ("organiza", "organizacao"), ("empresa", "organizacao"), ("robo", "nao_pessoa"), ("agente", "nao_pessoa"),
    ("conhecid", "conhecido"),
)
MAX_CLOSENESS = {"conhecido": 2, "prestador_de_servico": 3, "organizacao": 1, "nao_pessoa": 1, "desconhecido": 2}
MIN_CLOSENESS = {"conjuge_ou_namoro": 5}
OWNER_NOTES = DATA / "sobre-mim.txt"  # optional: facts about the owner, given to the model with every person


def _role(value) -> str:
    role = str(value or "").strip().lower().replace(" ", "_")
    if role in ROLES:
        return role
    return next((label for needle, label in _NEAR if needle in role), "desconhecido")


def weigh(roles) -> dict[str, int]:
    """Any list of roles, with or without weights -> {role: percent}, largest
    first, summing to 100."""
    weights: dict[str, float] = {}
    for item in roles or []:
        if isinstance(item, dict):
            role, weight = _role(item.get("papel")), item.get("peso")
        else:
            role, weight = _role(item), None
        try:
            weight = max(float(weight), 0)
        except (TypeError, ValueError):
            weight = 1.0
        weights[role] = weights.get(role, 0) + (weight or 1.0)
    if len(weights) > 1:
        weights.pop("desconhecido", None)
    if not weights:
        return {"desconhecido": 100}
    total = sum(weights.values())
    top = sorted(weights.items(), key=lambda kv: -kv[1])[:4]
    percents = {role: round(100 * w / total) for role, w in top}
    first = next(iter(percents))
    percents[first] += 100 - sum(percents.values())  # rounding drift goes to the main role
    return {role: pct for role, pct in percents.items() if pct > 0}


def normalize(answer: dict) -> dict:
    """Make the model's answer internally consistent and within the label list."""
    roles = weigh(answer.get("papeis"))
    main = next(iter(roles))
    try:
        closeness = min(5, max(1, int(answer.get("proximidade") or 1)))
    except (TypeError, ValueError):
        closeness = 1
    closeness = max(MIN_CLOSENESS.get(main, 1), min(MAX_CLOSENESS.get(main, 5), closeness))
    return {**answer, "principal": main, "papeis": roles, "proximidade": closeness}


SCHEMA = {
    "type": "object",
    "properties": {
        # Asked first on purpose: the model has to point at facts before it picks labels.
        "evidencia": {"type": "string"},
        "papeis": {
            "type": "array", "minItems": 1, "maxItems": 4,
            "items": {
                "type": "object",
                "properties": {"papel": {"type": "string", "enum": ROLES},
                               "peso": {"type": "integer", "minimum": 1, "maximum": 100}},
                "required": ["papel", "peso"],
            },
        },
        "parentesco": {"type": "string"},
        "contexto": {"type": "string"},
        "temas": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
        "resumo": {"type": "string"},
        "proximidade": {"type": "integer", "minimum": 1, "maximum": 5},
        "tom": {"type": "string", "enum": ["formal", "informal", "intimo"]},
        "idiomas": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
        "local": {"type": "string"},
        "confianca": {"type": "integer", "minimum": 1, "maximum": 3},
    },
    "required": ["evidencia", "papeis", "parentesco", "contexto", "temas", "resumo",
                 "proximidade", "tom", "idiomas", "local", "confianca"],
}

SYSTEM = (
    "Você analisa a correspondência privada entre o DONO de um arquivo de mensagens e UM contato, "
    "e descreve a relação entre os dois. Nas mensagens, 'EU' é o dono e 'CONTATO' é a outra pessoa. "
    "Baseie-se apenas no que está escrito e no que o dono informar; quando não der para saber, use "
    "'desconhecido' ou deixe vazio. Não invente fatos nem graus de parentesco. "
    "Responda somente com o JSON pedido, em português."
)
INSTRUCTIONS = """
Preencha:
- evidencia: uma frase com os fatos concretos das mensagens que mostram qual é o vínculo (quem é quem, o que fazem juntos). Sem fatos, escreva "sem evidência clara".
- papeis: TODOS os papéis que o CONTATO tem ou teve na minha vida (de 1 a 4), cada um com um peso: a porcentagem da relação COMO UM TODO que aquele papel representa. Os pesos somam 100. Exemplos: amigo de décadas que também foi sócio por uns anos = amigo 85, socio 15; orientador de doutorado que virou amigo = academico 55, amigo 45; advogado que só presta serviço = prestador_de_servico 100.
  * Quando houver amizade ou parentesco junto com trabalho ou sociedade, o vínculo pessoal costuma pesar mais, a não ser que a convivência pessoal seja claramente pequena. Os e-mails tendem a mostrar mais o lado profissional do que ele pesa de verdade.
  * familia: há parentesco.
  * conjuge_ou_namoro: SOMENTE com evidência explícita de namoro, casamento ou vida de casal entre EU e o CONTATO. Linguagem carinhosa ("amor", "querido", "beijos", "te amo", "saudades") é comum entre amigos e parentes no Brasil e NÃO indica romance. "Parceiro" de negócio não é isto.
  * amigo: há convivência pessoal fora de trabalho ou estudo (encontros, família, confidências, lazer).
  * socio: SOMENTE quem é ou foi dono de empresa ou projeto junto comigo, dito de forma explícita. Trabalhar na minha empresa, prestar serviço a ela ou tratar de negócios comigo NÃO faz de alguém sócio.
  * equipe: trabalha ou trabalhou para mim ou para uma empresa minha (funcionário, secretária, assistente, estagiário), ou eu trabalhei para a pessoa.
  * colega_de_trabalho: trabalhamos juntos, sem sociedade nem subordinação clara.
  * academico: vínculo de universidade ou pesquisa (orientador, orientando, professor, coautor, banca).
  * colega_de_estudo: estudamos juntos (escola, faculdade, curso).
  * cliente: a pessoa contrata ou compra de mim ou da minha empresa.
  * prestador_de_servico: eu contrato a pessoa (advogado, contador, médico, treinador, corretor, proprietário de imóvel que alugo, fornecedor).
  * conhecido: contato pessoal eventual, sem vínculo definido.
  * organizacao: é uma empresa ou instituição, não um indivíduo.
  * nao_pessoa: robô, sistema, assistente de IA ou conta automática.
- parentesco: o grau de parentesco, SÓ se estiver dito nas mensagens ou informado por mim (ex.: "irmã", "pai", "primo"). Se houver parentesco mas o grau não estiver claro, escreva "parente (grau não identificado)". Vazio se não for familia. Nunca deduza o grau pela idade, pelo tom ou pelo sobrenome.
- contexto: de onde nos conhecemos, em poucas palavras. Vazio se não der para saber.
- temas: até 5 assuntos de que o CONTATO fala ou pelos quais demonstra interesse.
- resumo: 2 a 3 frases sobre a história da relação, em ordem cronológica.
- proximidade: 1 = contato pontual e impessoal; 2 = conhecido; 3 = relação cordial e recorrente, amigo comum; 4 = amigo próximo, sócio ou colega de convivência intensa; 5 = íntimo (família próxima, cônjuge, melhor amigo).
- tom: como os dois se tratam.
- idiomas: códigos dos idiomas usados (pt, it, en, es...).
- local: cidade ou país onde o CONTATO vive, se as mensagens indicarem. Vazio se não.
- confianca: 1 = pouco material ou ambíguo; 3 = material claro.
Os rótulos não podem contradizer a evidência nem o contexto que você mesmo escreveu.
"""

PROFILE_SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles (
    anchor INTEGER PRIMARY KEY,   -- smallest identity id of the person when profiled
    model TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    relation TEXT,                -- the role with the largest share
    roles TEXT,                   -- JSON object: {role: percent of the relationship}
    kinship TEXT,
    context TEXT, topics TEXT, summary TEXT, evidence TEXT,
    closeness INTEGER, tone TEXT, languages TEXT, place TEXT, confidence INTEGER,
    n_snippets INTEGER,
    created_at INTEGER
);
-- The owner's corrections. Never touched by the model; they win over it and
-- are handed back to it as facts when the profile is redone.
CREATE TABLE IF NOT EXISTS profile_overrides (
    anchor INTEGER PRIMARY KEY,
    relation TEXT,
    roles TEXT,
    closeness INTEGER,
    note TEXT
);
"""


def ensure_schema(con) -> None:
    columns = {r[1] for r in con.execute("PRAGMA table_info(profiles)")}
    stale = "roles" not in columns or con.execute("SELECT 1 FROM profiles WHERE roles LIKE '[%' LIMIT 1").fetchone()
    if columns and stale:
        con.execute("DROP TABLE profiles")  # older layout; profiles are derived and get redone
    con.executescript(PROFILE_SCHEMA)
    if "note" not in {r[1] for r in con.execute("PRAGMA table_info(profile_overrides)")}:
        con.execute("ALTER TABLE profile_overrides ADD COLUMN roles TEXT")
        con.execute("ALTER TABLE profile_overrides ADD COLUMN note TEXT")


def _anchor_sql(alias: str) -> str:
    return f"(SELECT identity_id FROM person_identities WHERE person_id = {alias}.id)"


def _day(ts: int | None) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d") if ts else "????-??-??"


def _clip(text: str, limit: int | None = None) -> str:
    cap = SNIPPET_CHARS if limit is None else limit
    text = " ".join(text.split())
    return text if len(text) <= cap else text[:cap] + "…"


def chat_snippets(con, person_id: int, cap: int) -> list[tuple[int, str]]:
    """Chat messages are short: each day's run by the same author is joined into one snippet.
    Each one-to-one chat counts for one person only (interactions.chat_pairs): a number two people
    share does not hand one of them the other's conversation. What was said in a transcribed voice
    message counts like what was typed."""
    out: list[tuple[int, str]] = []
    run: list[str] = []
    run_ts, key = 0, None
    said = interactions.said_sql(con)
    rows = con.execute(
        f"""
        SELECT pr.source, m.ts, m.from_me, {said} AS said
        FROM ({interactions.chat_pairs(con, ":person_id")}) pr
        JOIN chat_messages m ON m.thread_id = pr.thread_id
        WHERE pr.person_id = :person_id AND said IS NOT NULL
        ORDER BY pr.thread_id, m.ts
        """,
        {"person_id": person_id},
    ).fetchall()
    for source, ts, from_me, text in [*rows, (None, None, None, None)]:
        this = (source, _day(ts), from_me) if source else None
        if this != key and run:
            who = markers.who(key[2])
            out.append((run_ts, f"[{key[1]} {key[0]}] {who}: {_clip(' / '.join(run), cap)}"))
            run = []
        if source:
            if not run:
                run_ts = ts or 0
            run.append(text)
            key = this
    return out


def snippets(con, person_id: int, snippet_chars: int | None = None) -> list[tuple[int, str]]:
    """Everything exchanged with the person, as (timestamp, one-line text)."""
    cap = SNIPPET_CHARS if snippet_chars is None else snippet_chars
    out: list[tuple[int, str]] = []
    for ts, from_me, subject, body in con.execute(
        """
        SELECT m.ts, f.from_me, m.subject, m.body_new
        FROM person_identities pi
        JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'
        JOIN addresses ad ON ad.email = i.value
        JOIN message_addresses a ON a.address_id = ad.id
        JOIN message_flags f ON f.message_id = a.message_id
        JOIN messages m ON m.id = a.message_id
        WHERE pi.person_id = ? AND f.is_spam = 0 AND (
              (a.role = 'from' AND f.from_me = 0 AND f.is_bulk = 0)
           OR (a.role IN ('to', 'cc', 'bcc') AND f.from_me = 1 AND f.n_rcpt <= 5 AND f.is_draft = 0))
        GROUP BY m.id
        """,
        (person_id,),
    ):
        if body and body.strip():
            who = markers.who(from_me)
            out.append((ts or 0, f"[{_day(ts)} e-mail] {who}: {markers.subject(_clip(subject or '', cap)[:120])} {_clip(body, cap)}"))

    out += chat_snippets(con, person_id, cap)
    out.sort()
    return out


def sample(items: list[tuple[int, str]], max_snippets: int | None = None) -> list[str]:
    """Spread over the whole history; within each stretch, keep the richest snippet."""
    limit = MAX_SNIPPETS if max_snippets is None else max_snippets
    if len(items) <= limit:
        return [text for _, text in items]
    size = len(items) / limit
    picked = []
    for b in range(limit):
        stretch = items[int(b * size) : max(int((b + 1) * size), int(b * size) + 1)]
        picked.append(max(stretch, key=lambda it: len(it[1]))[1])
    return picked


_surnames_cache: dict[tuple, set[str]] = {}


def _owner_surnames(con) -> set[str]:
    """Last names the owner signs mail with (accent-free lowercase; a strong hint of kinship),
    cached per database path so distinct or in-memory databases never leak into each other."""
    db_path = con.execute("PRAGMA database_list").fetchone()[2] or ""
    confirmed = tuple(sorted(r[0] for r in con.execute("SELECT email FROM me WHERE confirmed = 1")))
    key = (db_path, confirmed)
    if db_path and key in _surnames_cache:
        return set(_surnames_cache[key])
    rows = con.execute(
        "SELECT a.name, COUNT(*) AS n FROM message_addresses a JOIN addresses ad ON ad.id = a.address_id"
        " JOIN me ON me.email = ad.email AND me.confirmed = 1"
        " WHERE a.role = 'from' AND a.name IS NOT NULL GROUP BY a.name ORDER BY n DESC LIMIT 5"
    ).fetchall()
    found = {parts[-1] for name, _ in rows if len(parts := norm_name(name).split()) >= 2}
    if db_path:
        _surnames_cache[key] = found
    return set(found)


def _override(con, person_id: int):
    return con.execute(
        "SELECT relation, roles, closeness, note FROM profile_overrides WHERE anchor IN"
        " (SELECT identity_id FROM person_identities WHERE person_id = ?) LIMIT 1",
        (person_id,),
    ).fetchone()


def build_prompt(con, person_id: int) -> tuple[str, int]:
    name, n_in, n_out, chat_in, chat_out, first, last, chat_first, chat_last = con.execute(
        "SELECT name, n_in_personal, n_out_small, chat_in, chat_out, first_ts, last_ts, chat_first_ts, chat_last_ts"
        " FROM people WHERE id = ?",
        (person_id,),
    ).fetchone()
    facts = []
    if OWNER_NOTES.is_file() and (about := OWNER_NOTES.read_text().strip()):
        facts.append("SOBRE MIM (informado por mim, é verdade):\n" + about[:3000] + "\n")
    facts.append(f"Nome do contato: {name or '(desconhecido)'}")
    told = _override(con, person_id)
    if told and any(told):
        relation, roles, closeness, note = told
        said = [f"papel principal: {relation}" if relation else "",
                "pesos dos papéis: " + ", ".join(f"{r} {w}%" for r, w in json.loads(roles).items()) if roles else "",
                f"proximidade: {closeness}" if closeness else "", note or ""]
        facts.append("O QUE EU, O DONO, AFIRMO SOBRE ESTE CONTATO (é verdade; siga isto): "
                     + "; ".join(x for x in said if x))
    parts = norm_name(name or "").split()
    surname = parts[-1] if len(parts) >= 2 else ""
    if surname and surname in _owner_surnames(con):
        facts.append("O contato tem o mesmo sobrenome que eu: provavelmente é meu parente (grau a confirmar).")
    if n_in + n_out:
        facts.append(f"E-mail: {n_out} mensagens minhas, {n_in} do contato, de {_day(first)[:4]} a {_day(last)[:4]}")
    if chat_in + chat_out:
        facts.append(
            f"Mensageiros: {chat_out} mensagens minhas, {chat_in} do contato, de {_day(chat_first)[:4]} a {_day(chat_last)[:4]}"
        )
    card = con.execute(
        "SELECT k.org, k.title, k.categories FROM person_cards pc JOIN cards k ON k.id = pc.card_id"
        " WHERE pc.person_id = ? AND k.origin = 'agenda' LIMIT 1",
        (person_id,),
    ).fetchone()
    if card and (card[0] or card[1]):
        facts.append(f"Na minha agenda: {' - '.join(x for x in card[:2] if x)}")
    domains = [r[0] for r in con.execute(
        "SELECT DISTINCT substr(i.value, instr(i.value, '@') + 1) FROM person_identities pi"
        " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email' WHERE pi.person_id = ? LIMIT 5",
        (person_id,),
    )]
    if domains:
        facts.append("Domínios de e-mail do contato: " + ", ".join(domains))
    groups = [r[0] for r in con.execute(
        "SELECT DISTINCT t.title FROM person_identities pi JOIN chat_members cm ON cm.identity_id = pi.identity_id"
        " JOIN chat_threads t ON t.id = cm.thread_id AND t.is_group = 1 WHERE pi.person_id = ? AND t.title != '' LIMIT 12",
        (person_id,),
    )]
    if groups:
        facts.append("Grupos em comum: " + "; ".join(groups))
    picked = sample(snippets(con, person_id))
    prompt = "\n".join(facts) + "\n\nMENSAGENS (amostra, em ordem cronológica):\n" + "\n".join(picked) + "\n" + INSTRUCTIONS
    return prompt, len(picked)


def ask(model: str, prompt: str) -> dict:
    from . import ollama

    ollama.check_local(model)
    body = json.dumps({
        "model": model,
        "stream": False,
        "think": False,
        "format": SCHEMA,
        "options": {"temperature": 0, "num_ctx": 12288, "num_predict": 700},
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
    }).encode()
    request = urllib.request.Request(OLLAMA, body, {"Content-Type": "application/json"})
    with ollama.open_model(request, timeout=600) as response:
        return normalize(json.loads(json.load(response)["message"]["content"]))


def classify(model: str = DEFAULT_MODEL, limit: int | None = None, min_messages: int = 5) -> None:
    con = db.connect()
    ensure_schema(con)
    people = con.execute(
        f"""
        SELECT p.id, (SELECT MIN(identity_id) FROM person_identities WHERE person_id = p.id) AS anchor
        FROM people p WHERE p.is_me = 0 AND {TWO_WAY} AND {VOLUME} >= ?
        ORDER BY {VOLUME} DESC
        """,
        (min_messages,),
    ).fetchall()
    if limit:
        people = people[:limit]
    known = dict(con.execute("SELECT anchor, input_hash || '|' || model FROM profiles"))
    started = time.monotonic()
    done = skipped = failed = 0
    relations: Counter[str] = Counter()
    print(t("{n} pessoas a descrever com {model} (as de maior volume primeiro).",
            n=i18n.fmt_num(len(people)), model=model), flush=True)
    from . import ollama

    with ollama.logged_step("classify", con, lazy=True):
        for person_id, anchor in people:
            prompt, n_snippets = build_prompt(con, person_id)
            digest = hashlib.sha256(f"{PROMPT_VERSION}|{prompt}".encode()).hexdigest()[:16]
            if known.get(anchor) == f"{digest}|{model}":
                skipped += 1
                continue
            ollama.mark_step_used()
            try:
                r = ask(model, prompt)
            except SystemExit:
                raise
            except Exception as exc:
                failed += 1
                if failed <= 3:
                    print("  " + t("falha ({error}); seguindo", error=type(exc).__name__), flush=True)
                continue
            con.execute(
                "INSERT OR REPLACE INTO profiles(anchor, model, input_hash, relation, roles, kinship, context, topics,"
                " summary, evidence, closeness, tone, languages, place, confidence, n_snippets, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    anchor, model, digest, r["principal"], json.dumps(r["papeis"]), r.get("parentesco"),
                    r.get("contexto"), json.dumps(r.get("temas", []), ensure_ascii=False), r.get("resumo"),
                    r.get("evidencia"), r["proximidade"], r.get("tom"),
                    json.dumps(r.get("idiomas", []), ensure_ascii=False), r.get("local"), r.get("confianca"),
                    n_snippets, int(time.time()),
                ),
            )
            con.commit()
            done += 1
            relations[r["principal"]] += 1
            if done % 25 == 0:
                rate = (time.monotonic() - started) / done
                left = (len(people) - done - skipped - failed) * rate / 3600
                print("  " + t("{done} feitas, {rate}s cada, faltam ~{left} h",
                               done=i18n.fmt_num(done), rate=f"{rate:.1f}", left=f"{left:.1f}"), flush=True)
    con.close()
    took = time.monotonic() - started
    print(t("Pronto: {done} descritas, {skipped} já estavam em dia, {failed} falhas, {mins} min.",
            done=i18n.fmt_num(done), skipped=i18n.fmt_num(skipped),
            failed=i18n.fmt_num(failed), mins=f"{took / 60:.1f}"))
    if relations:
        print("  " + ", ".join(f"{k}: {n}" for k, n in relations.most_common()))


def find_person(con, name: str) -> list[tuple[int, str, int]]:
    """People whose name contains `name`, ignoring accents and case, busiest first."""
    wanted = norm_name(name)
    rows = con.execute(
        "SELECT p.id, p.name, (SELECT MIN(identity_id) FROM person_identities WHERE person_id = p.id)"
        f" FROM people p WHERE p.is_me = 0 AND p.name != '' ORDER BY {VOLUME} DESC"
    ).fetchall()
    exact = [r for r in rows if norm_name(r[1]) == wanted]
    return exact[:1] if len(exact) == 1 else (exact or [r for r in rows if wanted and wanted in norm_name(r[1])])[:15]


def set_override(name: str, relation: str | None = None, roles: list[str] | None = None,
                 closeness: int | None = None, note: str | None = None, pick: int | None = None) -> bool:
    """Record the owner's own verdict about a person. It wins over the model,
    survives every rebuild, and is given to the model as a fact next time.
    Prints names: run it yourself."""
    con = db.connect()
    ensure_schema(con)
    parsed = []
    for item in roles or []:
        role, _, weight = item.partition(":")
        parsed.append({"papel": role, "peso": weight.rstrip("%") or None})
    for role in [relation, *(i["papel"] for i in parsed)]:
        if role and role not in ROLES:
            raise SystemExit(t("Papel inválido: {role}. Opções: {options}",
                               role=role, options=", ".join(ROLES)))
    weights = weigh(parsed) if parsed else None
    if weights and not relation:
        relation = next(iter(weights))
    matches = find_person(con, name)
    if pick and 1 <= pick <= len(matches):
        matches = [matches[pick - 1]]
    if len(matches) != 1:
        print(t("{name}: ninguém com esse nome.", name=name) if not matches
              else t("{name}: mais de uma pessoa; repita o comando com --pick N:", name=name))
        for n, (pid, found, _) in enumerate(matches, start=1):
            volume, hint = con.execute(
                f"SELECT {VOLUME}, (SELECT i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
                " WHERE pi.person_id = p.id AND i.kind IN ('email', 'phone') ORDER BY i.kind LIMIT 1)"
                " FROM people p WHERE p.id = ?",
                (pid,),
            ).fetchone()
            hint_str = hint or t("sem e-mail nem telefone")
            print("  " + t("{n}. {found}  ({volume} mensagens; {hint})",
                           n=n, found=found, volume=i18n.fmt_num(volume), hint=hint_str))
        con.close()
        return False
    _, found, anchor = matches[0]
    con.execute(
        "INSERT INTO profile_overrides(anchor, relation, roles, closeness, note) VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT(anchor) DO UPDATE SET relation = COALESCE(excluded.relation, relation),"
        " roles = COALESCE(excluded.roles, roles), closeness = COALESCE(excluded.closeness, closeness),"
        " note = COALESCE(excluded.note, note)",
        (anchor, relation, json.dumps(weights) if weights else None, closeness, note),
    )
    con.commit()
    con.close()
    print(t("Gravado para {found}.", found=found))
    return True


def print_profiles(query: str | None = None, limit: int = 50) -> None:
    """Show profiles, optionally filtered by name. Prints names and summaries:
    meant to be run by the owner, on their own terminal."""
    con = db.connect()
    ensure_schema(con)
    wanted = norm_name(query) if query else ""
    rows = con.execute(
        f"""
        SELECT p.name, {VOLUME} AS volume, COALESCE(o.relation, pr.relation), COALESCE(o.roles, pr.roles),
               COALESCE(o.closeness, pr.closeness), pr.kinship, pr.context, pr.topics, pr.summary, pr.place,
               pr.evidence, o.note, (o.anchor IS NOT NULL)
        FROM people p
        JOIN profiles pr ON pr.anchor IN {_anchor_sql('p')}
        LEFT JOIN profile_overrides o ON o.anchor IN {_anchor_sql('p')}
        WHERE p.is_me = 0 GROUP BY p.id ORDER BY volume DESC
        """
    ).fetchall()
    shown = 0
    for name, volume, relation, roles, closeness, kinship, context, topics, summary, place, evidence, note, fixed in rows:
        if wanted and wanted not in norm_name(name or ""):
            continue
        shares = json.loads(roles or "{}")
        if relation not in shares:  # your main role wins; the model's shares follow it
            shares = {relation: 100} if not shares else {relation: "?", **shares}
        label = " · ".join(f"{i18n.label('role', r)} {w}%" for r, w in shares.items())
        mark = "  " + t("[corrigido por você]") if fixed else ""
        header = t("{label}, proximidade {closeness}, {volume} mensagens",
                   label=label, closeness=closeness, volume=i18n.fmt_num(volume))
        print(f"\n{name}  [{header}]{mark}")
        details = [x for x in (kinship, context, place) if x]
        if details:
            print("  " + " | ".join(details))
        if topics and json.loads(topics):
            print("  " + t("temas: {topics}", topics=", ".join(json.loads(topics))))
        print("  " + (summary or ""))
        if evidence:
            print("  " + t("evidência: {evidence}", evidence=evidence))
        if note:
            print("  " + t("sua nota: {note}", note=note))
        shown += 1
        if shown >= limit:
            break
    con.close()
