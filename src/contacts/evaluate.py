"""Yes/no questions to a local model, read as a probability: what the model thinks of "yes"
against "no" in its first word. Roles (`tags`), organisations, topics, relations, duplicates and
the proofs of Ask all ask through `noul`. Nothing is printed here."""

from __future__ import annotations

import functools

# --- yes/no questions answered by a local language model, read as probabilities --

OLLAMA = "http://127.0.0.1:11434/api/chat"
NOUL_SYSTEM = (
    "Você responde perguntas sobre a correspondência privada entre EU (o dono do arquivo) e um CONTATO. "
    "Baseie-se só no que está escrito. Responda apenas com uma palavra: sim ou não."
)


# Many questions about one long text: the server keeps what it read up to its last batch and reads that
# batch again for every question. With small ones, a question after the first costs a fifth of the time
# (measured on 11,600 tokens: 3.9 s with the default 1024, 0.8 s with 128; the first one 15% slower).
SAME_TEXT_BATCH = 128


def noul(model: str, state: str, question: str, num_ctx: int = 12288, system: str | None = None,
         batch: int | None = None) -> float:
    """Probability that the answer is yes, read from the model's token
    probabilities instead of from generated text (no text is generated beyond
    one token, except when a model always reasons and needs `think: "low"`).
    The state comes first so consecutive questions reuse its cache.
    `system` replaces NOUL_SYSTEM, which frames the text as one contact's
    correspondence with the owner (topics judges snippets of many people).
    `batch`: SAME_TEXT_BATCH in a loop of many questions about each text; changing it makes
    Ollama load the model again, so it is one value for a whole step."""
    import json
    import math
    import urllib.request

    from . import ollama

    ollama.check_local(model)
    think, predict = ollama.think_options(model, 1)
    body = json.dumps({
        "model": model, "stream": False, "think": think, "logprobs": True, "top_logprobs": 20,
        "options": {"temperature": 0, "num_predict": predict, "num_ctx": num_ctx,
                    **({"num_batch": batch} if batch else {})},
        "messages": [{"role": "system", "content": NOUL_SYSTEM if system is None else system},
                     {"role": "user", "content": f"CORRESPONDÊNCIA:\n{state}\n\nPERGUNTA: {question}\nRESPOSTA:"}],
    }).encode()
    request = urllib.request.Request(OLLAMA, body, {"Content-Type": "application/json"})
    with ollama.open_model(request, timeout=900) as response:
        top = ollama.first_answer_logprobs(json.load(response))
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
    return noul(model, header + "\n\n" + state, STILL[tag] + " Responda sim se ainda é atual, não se já acabou.", 24576,
                batch=SAME_TEXT_BATCH)
