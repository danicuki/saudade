"""Measure a decision model against what the owner has said about real people.

The gold set is small and hand-given, so the output is deliberately blunt: for
each tag, the mean probability for people who have it versus people who do
not, and how often a person who has it ranks above one who does not.
Console output is aggregate only: no names, no message text.
"""

from __future__ import annotations

import functools
import itertools
import time

import numpy as np

from . import classify, db

# One yes/no question per tag, asked independently.
QUESTIONS = {
    "familia": "O CONTATO é parente de EU (pai, mãe, irmão, irmã, primo, tio, avó)?",
    "socio": "O CONTATO é ou foi sócio de EU, dono de uma empresa junto com EU?",
    "amigo": "Existe amizade pessoal entre EU e o CONTATO que NÃO se explica por parentesco nem só por trabalho ou serviço (lazer juntos, convites pessoais, confidências)?",
    "prestador": "EU contrata ou contratou o CONTATO como prestador de serviço (advogado, treinador, médico, corretor, locador)?",
    "equipe": "O CONTATO trabalha ou trabalhou como funcionário ou assistente de EU?",
    "colega": "O CONTATO trabalha ou trabalhou junto com EU como colega (mesma empresa, projeto ou laboratório), sem ser funcionário nem sócio de EU?",
    "negocios": "O CONTATO é ou foi cliente, comprador, parceiro comercial, investidor ou fornecedor de EU ou de uma empresa de EU?",
    "academico": "O CONTATO é professor, orientador ou colega de pesquisa de EU na universidade?",
}


def windows(items: list[tuple[int, str]], size: int, limit: int) -> list[str]:
    """Cut a whole correspondence into chunks of about `size` characters and
    keep `limit` of them, evenly spread over time."""
    chunks, current, n = [], [], 0
    for _, text in items:
        current.append(text)
        n += len(text)
        if n >= size:
            chunks.append("\n".join(current))
            current, n = [], 0
    if current:
        chunks.append("\n".join(current))
    if len(chunks) > limit:
        chunks = [chunks[i] for i in np.linspace(0, len(chunks) - 1, limit).astype(int)]
    return chunks


def evaluate_laya(truth: dict[str, set[str]], size: int = 4000, limit: int = 12, max_len: int = 2048) -> None:
    """`truth` maps a person's name to the set of tags that are true for them."""
    import laya

    con = db.connect()
    agent = laya.load("convaiinnovations/laya", subfolder="multilingual")
    questions = {tag: {"type": "noul", "instructions": text} for tag, text in QUESTIONS.items()}
    people = {}
    for name in truth:
        found = classify.find_person(con, name)
        if len(found) == 1:
            people[name] = found[0][0]
    print(f"pessoas do gabarito encontradas: {len(people)} de {len(truth)}", flush=True)

    methods: dict[str, dict[str, dict[str, float]]] = {
        "amostra única (40 trechos)": {}, "janelas: média": {}, "janelas: máximo": {},
        "janelas: média das 3 maiores": {},
    }
    started, calls = time.monotonic(), 0
    for name, person_id in people.items():
        items = classify.snippets(con, person_id)
        answers = agent.predict("\n".join(classify.sample(items)), questions, max_len=8192)["answers"]
        calls += 1
        methods["amostra única (40 trechos)"][name] = {t: answers[t]["noul"] for t in QUESTIONS}
        rows = []
        for chunk in windows(items, size, limit):
            answers = agent.predict(chunk, questions, max_len=max_len)["answers"]
            calls += 1
            rows.append([answers[t]["noul"] for t in QUESTIONS])
        p = np.array(rows)
        methods["janelas: média"][name] = dict(zip(QUESTIONS, p.mean(0)))
        methods["janelas: máximo"][name] = dict(zip(QUESTIONS, p.max(0)))
        methods["janelas: média das 3 maiores"][name] = dict(zip(QUESTIONS, np.sort(p, 0)[-3:].mean(0)))
        print(f"  {len(methods['janelas: média'])}/{len(people)} pessoas, {calls} chamadas, "
              f"{time.monotonic() - started:.0f}s", flush=True)
    took = time.monotonic() - started
    print(f"{calls} chamadas em {took:.0f}s ({took / max(calls, 1):.2f}s cada)")

    for method, result in methods.items():
        print("\n" + method)
        for tag in QUESTIONS:
            yes = [result[n][tag] for n in result if tag in truth[n]]
            no = [result[n][tag] for n in result if tag not in truth[n]]
            if not yes or not no:
                continue
            ranked = np.mean([a > b for a, b in itertools.product(yes, no)])
            print(f"  {tag:10} quem é: {np.mean(yes):.2f} (n={len(yes)}) | quem não é: {np.mean(no):.2f} "
                  f"(n={len(no)}) | ordena certo {100 * ranked:.0f}% dos pares")
    con.close()


# --- yes/no questions answered by a local language model, read as probabilities --

OLLAMA = "http://127.0.0.1:11434/api/chat"
NOUL_SYSTEM = (
    "Você responde perguntas sobre a correspondência privada entre EU (o dono do arquivo) e um CONTATO. "
    "Baseie-se só no que está escrito. Responda apenas com uma palavra: sim ou não."
)


def noul(model: str, state: str, question: str, num_ctx: int = 12288, system: str | None = None) -> float:
    """Probability that the answer is yes, read from the model's token
    probabilities instead of from generated text (no text is generated beyond
    one token). The state comes first so consecutive questions reuse its cache.
    `system` replaces NOUL_SYSTEM, which frames the text as one contact's
    correspondence with the owner (topics judges snippets of many people)."""
    import json
    import math
    import urllib.request

    if "cloud" in model.lower():
        raise SystemExit(f"Modelo '{model}' roda fora desta máquina; recusado.")
    body = json.dumps({
        "model": model, "stream": False, "think": False, "logprobs": True, "top_logprobs": 20,
        "options": {"temperature": 0, "num_predict": 1, "num_ctx": num_ctx},
        "messages": [{"role": "system", "content": NOUL_SYSTEM if system is None else system},
                     {"role": "user", "content": f"CORRESPONDÊNCIA:\n{state}\n\nPERGUNTA: {question}\nRESPOSTA:"}],
    }).encode()
    request = urllib.request.Request(OLLAMA, body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=900) as response:
        top = json.load(response)["logprobs"][0]["top_logprobs"]
    yes = no = 0.0
    for item in top:
        said = yes_or_no(item["token"])
        if said == "yes":
            yes += math.exp(item["logprob"])
        elif said == "no":
            no += math.exp(item["logprob"])
    return yes / (yes + no) if yes + no > 0 else 0.5


@functools.lru_cache(maxsize=None)
def _answer_words(key: str) -> tuple[frozenset, tuple[str, ...]]:
    """(the exact tokens, the starts of longer tokens) for lexicon "model.yes" or "model.no", in
    every language: a model asked in one language may answer in another ("Sí", "Oui")."""
    from . import lexicon

    found = lexicon.words(key, lexicon.langs("all"))
    return (frozenset(w.rstrip("*") for w in found), tuple(sorted(w[:-1] for w in found if w.endswith("*"))))


def yes_or_no(token: str) -> str | None:
    """'yes', 'no' or None for a model's first token: sim/s, yes/y, sí/si, sì, oui, ja; não/nao/n,
    no, non, nein (and longer tokens starting with sim, yes, não, nao or no)."""
    token = (token or "").strip().lower()
    for answer, key in (("yes", "model.yes"), ("no", "model.no")):
        exact, starts = _answer_words(key)
        if token in exact or (starts and token.startswith(starts)):
            return answer
    return None


def evaluate_llm(truth: dict[str, set[str]], model: str = "gemma4:26b-a4b-it-q8_0", n_snippets: int = 40) -> None:
    con = db.connect()
    people = {}
    for name in truth:
        found = classify.find_person(con, name)
        if len(found) == 1:
            people[name] = found[0][0]
    print(f"pessoas do gabarito encontradas: {len(people)} de {len(truth)} | modelo {model} | {n_snippets} trechos", flush=True)
    result: dict[str, dict[str, float]] = {}
    started = time.monotonic()
    keep, classify.MAX_SNIPPETS = classify.MAX_SNIPPETS, n_snippets
    try:
        for name, person_id in people.items():
            state = "\n".join(classify.sample(classify.snippets(con, person_id)))  # no owner notes: a fair test
            ctx = 12288 if len(state) < 30000 else 24576
            result[name] = {tag: noul(model, state, text, ctx) for tag, text in QUESTIONS.items()}
            print(f"  {len(result)}/{len(people)} pessoas, {time.monotonic() - started:.0f}s", flush=True)
    finally:
        classify.MAX_SNIPPETS = keep
    for tag in QUESTIONS:
        yes = [result[n][tag] for n in result if tag in truth[n]]
        no = [result[n][tag] for n in result if tag not in truth[n]]
        if not yes or not no:
            continue
        ranked = np.mean([a > b for a, b in itertools.product(yes, no)])
        right = sum(p >= 0.5 for p in yes) + sum(p < 0.5 for p in no)
        print(f"  {tag:10} quem é: {np.mean(yes):.2f} (n={len(yes)}) | quem não é: {np.mean(no):.2f} (n={len(no)}) "
              f"| ordena certo {100 * ranked:.0f}% dos pares | acerto no corte de 50%: {right}/{len(yes) + len(no)}")
        print(f"             probabilidades de quem é: {np.round(sorted(yes), 2).tolist()} | de quem não é: {np.round(sorted(no), 2).tolist()}")
    con.close()


# --- the whole person, with evidence gathered from the entire correspondence ------

EVIDENCE_QUESTIONS = {
    "familia": "O CONTATO é parente de EU (pai, mãe, irmão, irmã, filho, primo, tio, avó)? Falar SOBRE um parente de EU com um amigo não conta: o próprio CONTATO tem de ser o parente.",
    "socio": "EU e o CONTATO são ou foram, em algum momento, sócios (donos da mesma empresa)? Trabalhar na empresa, ser cliente, investidor ou fornecedor não conta.",
    "romance": "EU e o CONTATO têm ou tiveram, em algum momento, um relacionamento amoroso (namoro, casamento)? Carinho entre parentes ou amigos não conta.",
    "academico": "O CONTATO é ou foi professor, orientador, orientando ou coautor de pesquisa de EU na universidade?",
    "prestador": "EU paga ou pagou o CONTATO por um serviço profissional (advogado, contador, médico, treinador, corretor, locador de imóvel)? Ajuda de parente ou amigo não conta.",
    "equipe": "O CONTATO é ou foi funcionário, secretária, assistente ou estagiário de EU ou de uma empresa de EU?",
    # Added later: asked on their own for people already tagged (see tags.tag_people).
    "colega": "EU e o CONTATO trabalham ou trabalharam juntos como colegas (na mesma empresa, no mesmo projeto ou no mesmo laboratório), lado a lado ou com o CONTATO como chefe de EU? Ser funcionário, secretária, assistente ou estagiário de EU não conta, nem ser sócio (dono da empresa junto com EU), cliente, fornecedor ou prestador de serviço.",
    "negocios": "O CONTATO tem ou teve uma relação de negócios com EU ou com uma empresa de EU: cliente ou comprador, parceiro estratégico ou comercial, investidor (que investiu ou a quem EU propôs um investimento), fornecedor ou a outra parte de uma negociação? Não conta ser sócio de EU (dono da mesma empresa), colega ou funcionário na mesma empresa, nem prestador de um serviço pago por EU (advogado, contador, médico, treinador, corretor, locador de imóvel).",
}


def evaluate_evidence(truth: dict[str, set[str]], unsure: tuple[str, ...] = (), model: str = "gemma4:26b-a4b-it-q8_0",
                      with_owner: bool = False) -> None:
    """Score whole people: a person counts as right only if every tag is right.
    `unsure` names people whose full tag set the owner never stated."""
    from . import evidence

    con = db.connect()
    people = {}
    for name in truth:
        found = classify.find_person(con, name)
        if len(found) == 1:
            people[name] = found[0][0]
    print(f"pessoas do gabarito encontradas: {len(people)} de {len(truth)} | modelo {model}", flush=True)
    surnames = classify._owner_surnames(con)
    about = ""
    if with_owner:
        from . import owner

        about = owner.facts()
        print(f"com fatos sobre o dono: {len(about):,} chars", flush=True)
    result, started = {}, time.monotonic()
    for name, person_id in people.items():
        state, found = evidence.gather(con, person_id)
        if name.split()[-1].lower() in surnames:
            state = "FATO: o CONTATO tem o mesmo sobrenome que EU.\n\n" + state
        if about:
            state = about + "\n\n" + state
        result[name] = {tag: noul(model, state, text, 24576) for tag, text in EVIDENCE_QUESTIONS.items()}
        print(f"  {len(result)}/{len(people)}  {time.monotonic() - started:.0f}s  texto {len(state):,} chars  "
              f"trechos por tipo {list(found.values())}", flush=True)
    tags = list(EVIDENCE_QUESTIONS)
    print()
    for tag in tags:
        yes = [result[n][tag] for n in result if tag in truth[n]]
        no = [result[n][tag] for n in result if tag not in truth[n] and n not in unsure]
        right = sum(p >= 0.5 for p in yes) + sum(p < 0.5 for p in no)
        print(f"  {tag:10} acerto {right}/{len(yes) + len(no)} | quem é: {np.round(sorted(yes), 2).tolist()} "
              f"| maiores de quem não é: {np.round(sorted(no)[-4:], 2).tolist()}")
    whole, wrong = 0, []
    judged = [n for n in result if n not in unsure]
    for name in judged:
        got = {tag for tag in tags if result[name][tag] >= 0.5}
        if got == truth[name]:
            whole += 1
        else:
            wrong.append(f"{name}: esperado {sorted(truth[name]) or '-'}, saiu {sorted(got) or '-'}")
    print(f"\nPESSOA INTEIRA CERTA: {whole} de {len(judged)}")
    for line in wrong:
        print("   " + line)
    con.close()


# --- is it still true today? -------------------------------------------------------

STILL = {
    "socio": "EU e o CONTATO AINDA são sócios hoje (nos últimos 2 anos), ou a sociedade já acabou?",
    "romance": "EU e o CONTATO AINDA são um casal hoje, ou o relacionamento já acabou?",
    "academico": "O vínculo acadêmico (orientação, aulas, pesquisa juntos) entre EU e o CONTATO AINDA está ativo hoje, nos últimos 2 anos?",
    "prestador": "O CONTATO AINDA presta serviço a EU hoje, nos últimos 2 anos?",
    "equipe": "O CONTATO AINDA trabalha para EU ou para uma empresa de EU hoje, nos últimos 2 anos?",
    "colega": "EU e o CONTATO AINDA trabalham juntos hoje (na mesma empresa, projeto ou laboratório, nos últimos 2 anos), ou isso já acabou?",
    "negocios": "A relação de negócios entre EU e o CONTATO (cliente, parceria, investimento, fornecimento, negociação) AINDA está ativa hoje, nos últimos 2 anos?",
}


def still_true(model: str, state: str, tag: str, last_day: str | None, today: str) -> float:
    """Probability that a role found in the past still holds today. Family never lapses."""
    if tag == "familia":
        return 1.0
    header = f"FATO: hoje é {today}." + (f" O último contato entre EU e o CONTATO foi em {last_day}." if last_day else "")
    return noul(model, header + "\n\n" + state, STILL[tag] + " Responda sim se ainda é atual, não se já acabou.", 24576)


def evaluate_time(cases: dict[str, dict[str, bool]], model: str = "gemma4:26b-a4b-it-q8_0") -> None:
    """`cases`: name -> {tag: still true today?}, as the owner stated."""
    from datetime import date

    from . import evidence

    con = db.connect()
    today = date.today().isoformat()
    right = total = 0
    for name, tags in cases.items():
        found = classify.find_person(con, name)
        if len(found) != 1:
            continue
        person_id = found[0][0]
        state, _ = evidence.gather(con, person_id)
        last = con.execute("SELECT last_day FROM closeness WHERE person_id = ?", (person_id,)).fetchone()
        for tag, truth in tags.items():
            p = still_true(model, state, tag, last[0] if last else None, today)
            total += 1
            right += (p >= 0.5) == truth
            print(f"  {tag:10} esperado {'atual' if truth else 'passado':7} | P(atual) = {p:.2f}", flush=True)
    print(f"atual vs passado: {right} de {total} certos ({model})")
    con.close()
