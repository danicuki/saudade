"""A written story of each relationship, by local reader and writer models.

Decisions stay with yes/no questions (see `tags`); the generative writer only
summarizes what it is handed: the owner's career, what the owner said about the
person (roles, kinship, private notes), address-book and social cards, public
bios (`twitter_profiles`, `person_enrichment`), the classifier's role guesses
with probabilities and whether they still hold, social circles, people in common
and relations (owner-confirmed as fact; rules with p >= 0.8 as guesses), the
contact timeline year by year, resumptions after a year or more of silence,
non-automated social-network signals by year, shared groups (with dated samples
of what the person wrote in them, explicitly marked "em grupo" and never treated
as one-on-one chat), the earliest recorded conversation, and dated notes read
once from the entire correspondence (`story_notes`).

Two model roles can be configured separately (`story_reader_model` for fast
block reading and per-sentence verification; `story_writer_model` for prose).
Story length scales with the depth of the relationship, from 80–150 words for
light history up to ~450 words in 2–5 short paragraphs for long, rich ties,
always weighing the present most and closing with where things stand today.

After writing, deterministic checks verify guarded claims (kinship, romance,
business partnership) and ensure every date and year mentioned exists in the
input; if needed, the writer is asked once to fix them. Then the reader model
scores each sentence with `evaluate.noul` against the input data, dropping
unsupported sentences (`p < 0.3`) and flagging `pouco_apoio` when more than a
third of the sentences had to be removed. An existing story is never deleted
before its replacement is ready.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import re
import time
from collections import Counter
from datetime import date, datetime, timezone

from . import (
    classify, db, evaluate, evidence, i18n, interactions, kinds, markers, ollama, owner, settings, story_notes, tags, topics,
)
from .i18n import t, tn

MODEL = "gemma4:26b-a4b-it-q8_0"
VERSION = 3              # bumped when story prompts or input structure change
CTX = 24576
MAX_EVIDENCE = 55000     # fallback character cap when build_prompt is called without pre-read notes
MIN_WORDS, MAX_WORDS = 80, 260   # default bounds when prompt carries no proportional range
VERIFY_MIN_P = 0.3       # sentences scored below this by the reader model are removed
RELEVANT_NEW_CHARS = 4000  # routine messages below this within the same quarter/block keep the story fresh

# Section character caps so no single auxiliary source overwhelms the writer's context.
CAP_BIO = 1500
CAP_CIRCLES = 800
CAP_RELATIONS = 1800
CAP_RESUMPTIONS = 1000
CAP_SOCIAL = 1500
CAP_GROUPS = 3500
CAP_FIRST_CONV = 1200

SCHEMA = """
CREATE TABLE IF NOT EXISTS person_story (
    uid TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    model TEXT NOT NULL,
    input_hash TEXT NOT NULL,     -- '<core_hash>/<raw_chars>' (or legacy 16-hex digest)
    created_at INTEGER,
    flags TEXT,                   -- JSON list of problems remaining ([] = none)
    lang TEXT NOT NULL DEFAULT 'pt'
);
"""

# The owner's roles, in the tag vocabulary tags.owner_said uses (whichever words he used).
ROLE_WORDS = {
    "familia": "família", "romance": "cônjuge ou namoro", "amigo": "amizade", "socio": "sócio",
    "colega_de_trabalho": "colega de trabalho", "equipe": "trabalhou para você (equipe)", "academico": "vínculo acadêmico",
    "colega_de_estudo": "colega de estudo", "cliente": "cliente", "prestador": "prestador de serviço",
    "conhecido": "conhecido", "organizacao": "organização, não pessoa", "nao_pessoa": "não é pessoa",
    "colega": "colega de trabalho (trabalhou com você, não para você)",
    "negocios": "relação de negócios (cliente, parceiro, investidor ou fornecedor)",
}
ROLE_WORDS_EN = {
    "familia": "family", "romance": "spouse or romantic partner", "amigo": "friendship", "socio": "business partner",
    "colega_de_trabalho": "coworker", "equipe": "worked for you (team)", "academico": "academic tie",
    "colega_de_estudo": "classmate", "cliente": "client", "prestador": "service provider",
    "conhecido": "acquaintance", "organizacao": "organization, not a person", "nao_pessoa": "not a person",
    "colega": "coworker (worked with you, not for you)",
    "negocios": "business relationship (client, partner, investor, or vendor)",
}
TAG_WORDS = {
    "familia": "parente seu", "socio": "sócio seu (dono de empresa junto com você)",
    "romance": "relacionamento amoroso com você (namoro ou casamento)",
    "academico": "vínculo acadêmico (professor, orientador, orientando, coautor)",
    "prestador": "prestador de serviço pago por você", "equipe": "funcionário ou assistente seu",
    "colega": "colega de trabalho seu (mesma empresa, projeto ou laboratório, sem ser seu funcionário)",
    "negocios": "relação de negócios com você (cliente, comprador, parceiro, investidor ou fornecedor)",
}
TAG_WORDS_EN = {
    "familia": "your relative", "socio": "your business partner (co-owner of a company with you)",
    "romance": "romantic relationship with you (dating or marriage)",
    "academico": "academic tie (professor, advisor, advisee, coauthor)",
    "prestador": "service provider paid by you", "equipe": "your employee or assistant",
    "colega": "your coworker (same company, project, or lab, not your employee)",
    "negocios": "business relationship with you (client, buyer, partner, investor, or vendor)",
}
GUARDED = ("familia", "romance", "socio")  # the roles whose invention hurt most
SUPPORT_P = 0.9          # a classifier's guess backs a claim of a guarded role only this sure

SOCIAL_WORDS_PT = {
    "friend": ("amizade", "amizades"),
    "follow": ("você segue", "você segue"),
    "follower": ("segue você", "segue você"),
    "endorsement": ("recomendação", "recomendações"),
    "like": ("curtida", "curtidas"),
    "comment": ("comentário", "comentários"),
    "mention": ("menção", "menções"),
    "reply": ("resposta", "respostas"),
    "retweet": ("retweet", "retweets"),
    "tag": ("marcação", "marcações"),
    "event": ("evento", "eventos"),
    "poke": ("cutucada", "cutucadas"),
}
SOCIAL_WORDS_EN = {
    "friend": ("friendship", "friendships"),
    "follow": ("you follow", "you follow"),
    "follower": ("follows you", "follows you"),
    "endorsement": ("endorsement", "endorsements"),
    "like": ("like", "likes"),
    "comment": ("comment", "comments"),
    "mention": ("mention", "mentions"),
    "reply": ("reply", "replies"),
    "retweet": ("retweet", "retweets"),
    "tag": ("photo tag", "photo tags"),
    "event": ("event", "events"),
    "poke": ("poke", "pokes"),
}

SYSTEM = (
    "Você escreve resumos factuais e cuidadosos sobre relações pessoais, para o próprio dono de um arquivo "
    "privado de mensagens. Você só afirma o que os dados mostram; o que não sabe, simplesmente não conta. "
    "Responda só com o texto pedido, em português do Brasil."
)

_SYSTEM_EN_BODY = (
    "You write factual, careful summaries of personal relationships for the owner of a private "
    "message archive. State only what the data shows; what you do not know, simply leave out. "
    "Reply only with the requested text, in {lang_name}."
)
SYSTEM_BY_LANG: dict[str, str] = {
    "pt": SYSTEM,
    "en": _SYSTEM_EN_BODY.format(lang_name="English"),
    "it": _SYSTEM_EN_BODY.format(lang_name="Italian"),
    "es": _SYSTEM_EN_BODY.format(lang_name="Spanish"),
}

INSTRUCTIONS = """TAREFA: escreva a história da relação entre você (o dono do arquivo) e {name}, em português, de {min_words} a {max_words} palavras, dividida em {paragraphs} separados por uma linha em branco, sem títulos, sem listas e sem copiar trechos literalmente. Fale de {name} na terceira pessoa e trate o dono por "você".

Cubra, nesta ordem, só o que os dados mostram (pule o que não houver, sem dizer que falta):
1. Quem é {name} (profissão, empresa, cidade, bio pública, círculos e pessoas em comum).
2. Como e quando vocês se conheceram e em que contextos (trabalho, estudo, família, amigos, grupos), com os anos.
3. Os períodos de mais contato, projetos, viagens, eventos, afastamentos e retomadas, redes sociais e interesses em comum.
4. No último parágrafo, como a relação está hoje: ativa, esfriou ou acabou, com a data do último contato. O presente pesa mais que o passado e fecha o texto.

REGRAS OBRIGATÓRIAS:
- Não invente. Cada afirmação precisa estar apoiada no que você disse, nas fichas ou nas notas e trechos. Sem apoio, não afirme: deixe de fora.
- Use somente datas e anos que aparecem nos dados fornecidos. Nunca invente meses, dias ou anos.
- O que VOCÊ MESMO DISSE é verdade e vale mais que tudo, inclusive que o classificador.
- Parentesco, namoro ou casamento e sociedade só podem ser afirmados se você disse ou se uma nota ou trecho mostra isso de forma explícita entre EU e o CONTATO. Carinho ("amor", "querida", "beijos", "saudades") é comum entre amigos e parentes no Brasil e não prova namoro. Sobrenome igual não prova grau de parentesco. O CONTATO falar do pai, da esposa ou do sócio de alguém não faz dele essa pessoa.
- Papéis e relações que vêm só do classificador ou de palpites automáticos são palpites: diga "provavelmente" e nunca os trate como certos; os marcados como improváveis não são fatos. Não mencione o classificador, probabilidades nem porcentagens.
- O que aparece marcado como "em grupo" foi dito num grupo para várias pessoas: nunca descreva mensagem de grupo como conversa a dois.
- Date cada papel. Um papel do passado (namoro, sociedade, emprego, orientação) é contado no passado com os anos mostrados nos dados, nunca como se fosse atual. Quem não fala com você há anos não é descrito como próximo hoje.
- Não escreva frases sobre o que falta ou não está claro ("não há informações sobre a profissão", "não está claro o grau de proximidade"): conte só o que se sabe.
- Não escreva e-mails, telefones nem endereços."""

_INSTRUCTIONS_EN_TEMPLATE = f"""TASK: write the story of the relationship between you (the archive owner) and {{name}}, in {{lang_name}}, in {{min_words}} to {{max_words}} words, divided into {{paragraphs}} separated by a blank line, with no headings, no lists, and no quoted excerpts. Refer to {{name}} in the third person and address the owner as "you".

Cover, in this order, only what the data shows (skip anything missing without saying it is missing):
1. Who {{name}} is (profession, company, city, public bio, circles, and people in common).
2. How and when you met and in what contexts (work, study, family, friends, groups), with years.
3. The periods of most contact, shared projects, trips, events, silences and resumptions, social networks, and common interests.
4. In the final paragraph, where the relationship stands today: active, cooled off, or ended, with the date of last contact. The present weighs more than the past and closes the text.

MANDATORY RULES:
- Do not invent. Every claim must be backed by what you said, the cards, or the notes and excerpts. Without backing, do not claim it: leave it out.
- Use only dates and years that appear in the provided data. Never invent months, days, or years.
- What YOU YOURSELF SAID is truth and overrides everything else, including the classifier.
- Kinship, dating or marriage, and business partnership may only be stated if you said so or a note or excerpt explicitly shows it between {markers.ME} and {markers.CONTACT}. Affection ("love", "dear", "hugs", "miss you", "kisses") is common among friends and relatives and does not prove a romantic relationship. Sharing a surname does not prove a family tie. {markers.CONTACT} mentioning someone else's father, spouse, or business partner does not make them that person.
- Roles and relations that come only from the classifier or automatic guesses are guesses: say "probably" and never treat them as certain; those marked unlikely are not facts. Do not mention the classifier, probabilities, or percentages.
- Anything marked "in group" was written in a group chat to multiple people: never describe a group message as a one-on-one conversation.
- Date every role. A past role (dating, business partnership, job, advising) is told in the past tense with the years shown in the data, never as if it were current. Someone who has not spoken with you in years is not described as close today.
- Do not write sentences about what is missing or unclear ("there is no information about their profession", "it is unclear how close they are"): tell only what is known.
- Do not include email addresses, phone numbers, or street addresses."""

INSTRUCTIONS_BY_LANG: dict[str, str] = {
    "pt": INSTRUCTIONS,
    "en": _INSTRUCTIONS_EN_TEMPLATE.replace("{lang_name}", "English"),
    "it": _INSTRUCTIONS_EN_TEMPLATE.replace("{lang_name}", "Italian") + "\n\nWrite in Italian.",
    "es": _INSTRUCTIONS_EN_TEMPLATE.replace("{lang_name}", "Spanish") + "\n\nWrite in Spanish.",
}

VERIFY_SYSTEM = (
    "Você confere se cada frase de um resumo está apoiada nos dados fornecidos "
    "(notas da correspondência, fichas e contagens). Baseie-se só no que está nos dados. "
    "Responda apenas com uma palavra: sim ou não."
)
VERIFY_QUESTION = (
    "A frase abaixo está apoiada nos dados acima, sem inventar fatos, lugares, eventos ou vínculos "
    "que não aparecem neles?\nFRASE: {sentence}"
)

# ---------------------------------------------------------------- model & size configuration


def reader_model(override: str | None = None) -> str:
    m = (override or settings.get("story_reader_model") or MODEL).strip()
    ollama.check_local(m)
    return m


def writer_model(override: str | None = None) -> str:
    m = (override or settings.get("story_writer_model") or MODEL).strip()
    ollama.check_local(m)
    return m


def default_limit(override: int | None = None) -> int:
    return int(override) if override is not None else int(settings.get("story_people"))


def length_spec(history_chars: int, n_years: int = 1, lang: str = "pt") -> tuple[tuple[int, int], tuple[int, int], str]:
    """Proportional length from history richness ->
    `((prompt_min, prompt_max), (check_min, check_max), paragraphs_phrase)`."""
    pt = lang == "pt"
    if history_chars < 6_000 and n_years <= 3:
        return (80, 150), (65, 180), ("1 ou 2 parágrafos curtos" if pt else "1 or 2 short paragraphs")
    if history_chars < 40_000:
        return (150, 280), (115, 330), ("2 ou 3 parágrafos curtos" if pt else "2 or 3 short paragraphs")
    if history_chars < 120_000:
        return (240, 360), (185, 420), ("3 ou 4 parágrafos curtos" if pt else "3 or 4 short paragraphs")
    return (300, 450), (225, 510), ("3 a 5 parágrafos curtos" if pt else "3 to 5 short paragraphs")


def word_bounds(history_chars: int, n_years: int = 1) -> tuple[int, int]:
    """Validation `(min_words, max_words)` for a person with `history_chars` across `n_years`."""
    return length_spec(history_chars, n_years)[1]


_PROMPT_RANGE_RE = re.compile(
    r"(?:de\s+(\d{2,3})\s+a\s+(\d{2,3})\s+palavras|in\s+(\d{2,3})\s+to\s+(\d{2,3})\s+words)"
)


def _bounds_from_prompt(prompt: str) -> tuple[tuple[int, int], tuple[int, int]] | None:
    m = _PROMPT_RANGE_RE.search(prompt or "")
    if not m:
        return None
    lo = int(m.group(1) or m.group(3))
    hi = int(m.group(2) or m.group(4))
    return (lo, hi), (max(50, int(lo * 0.8)), int(hi * 1.15) + 10)


# ---------------------------------------------------------------- safety filters (per output language)

_PAIR = r"\b(?:vocês|os dois|ambos|você e (?:ela|ele))\b[^.;!?]{0,60}?\b"
_BARE = r"^\s*(?:foram|eram|são)\s+"
CLAIMS = {
    "familia": ("pai|mãe|irmã|irmão|irmãos|irmãs|filha|filho|filhos|prima|primo|primos|tia|tio|avó|avô|"
                "sobrinha|sobrinho|cunhada|cunhado|sogra|sogro|parente|parentes",
                re.compile(_PAIR + r"(?:parentes|irmãos|irmãs|primos|primas)\b")),
    "romance": ("namorada|namorado|esposa|marido|mulher|noiva|noivo|companheira|companheiro|cônjuge",
                re.compile(_PAIR + r"(?:namor\w*|casaram|casados|noivos|um casal|relacionamento amoroso|"
                           r"relação amorosa)\b|" + _BARE + r"(?:namorados|casados)\b")),
    "socio": ("sócio|sócia|sócios", re.compile(_PAIR + r"(?:sócios|sociedade)\b|" + _BARE + r"sócios\b")),
}
_OF = {"do", "da", "dos", "das", "ao", "à", "aos", "às", "pelo", "pela", "pelos", "pelas", "no", "na", "nos", "nas",
       "de", "com", "para", "sobre", "que", "e"}
DOUBT = re.compile(r"não está claro|não (?:há|existe)|não se sabe|não (?:é|era|foi|são|eram|foram|parece)\b|"
                   r"nada indica|sem (?:indício|evidência|prova)|\b(?:talvez|provavelmente|possivelmente|"
                   r"incert\w*|dúvida|pode ter sido)\b")

_PAIR_EN = r"\b(?:you two|you both|the two of you|both of you|you and (?:she|he|they|her|him))\b[^.;!?]{0,60}?\b"
_YOU_EN = r"\byou(?:\s+and\s+[a-zà-öø-ÿ]{2,20})?\s+(?:(?:once|also|briefly|later|previously|formerly|eventually|still|have|had)\s+){0,2}"
_EN_DET = r"(?:(?:the|a|an|that|this|their|our|your|his|her|its|several|many|various|multiple|joint|same)\s+)?"
_BUSINESS_PARTNER_AFTER_EN = (
    r"\s+(?:"
    r"at\s+(?:work\b|" + _EN_DET + r"(?:firm|law\s+firm|company|office|agency|studio|practice|clinic|"
    r"lab|laboratory|fund|bank|consultancy|consulting\s+firm|startup|venture|business|shop|store|"
    r"enterprise|organi[sz]ation|corporation|group|bureau|chambers|partnership|desk|branch|department)\b|"
    r"[\w&.'-]{2,30}\s+(?:labs?|firm|law|llc|inc|ltd|corp|co|company|group|partners|associates|"
    r"consulting|consultancy|studio|agency|ventures|capital|fund|bank|clinic|technologies|tech|"
    r"systems|solutions|media|press|design|works)\b)"
    r"|in\s+(?:business|law|consulting|finance|research|trade|commerce|investments?|real\s+estate|"
    r"architecture|medicine|" + _EN_DET + r"(?:firm|law\s+firm|company|business(?:es)?|ventures?|"
    r"startups?|office|agency|studio|practice|clinic|lab|laboratory|fund|consultancy|shop|store|"
    r"enterprise|projects?|deals?|cases?|stud(?:y|ies)|work|research|initiatives?|operations?|"
    r"partnerships?|engagements?|matters?|transactions?))\b"
    r"|on\s+" + _EN_DET + r"(?:projects?|deals?|cases?|papers?|stud(?:y|ies)|accounts?|pitch(?:es)?|"
    r"grants?|bids?|engagements?|matters?|assignments?|initiatives?|campaigns?|books?|articles?|"
    r"reports?|contracts?|products?|transactions?|ventures?|board|committee|team)\b"
    r"|for\s+" + _EN_DET + r"(?:projects?|deals?|cases?|pitch(?:es)?|ventures?|campaigns?|clients?|"
    r"accounts?|events?|launch(?:es)?|assignments?|engagements?|bids?|contracts?|markets?|regions?)\b"
    r"|from\s+(?:work\b|" + _EN_DET + r"(?:firm|law\s+firm|company|office|agency|studio|practice|"
    r"lab|laboratory|consultancy|startup|venture|business|project)\b)"
    r")"
)
_CLAIMS_EN = {
    "familia": (
        "father|dad|mother|mom|mum|parent|parents|sister|sisters|brother|brothers|sibling|siblings|"
        "daughter|daughters|son|sons|child|children|cousin|cousins|aunt|aunts|uncle|uncles|"
        "grandmother|grandma|grandfather|grandpa|grandparent|grandparents|niece|nieces|nephew|nephews|"
        "sister-in-law|brother-in-law|mother-in-law|father-in-law|in-law|in-laws|"
        "stepfather|stepmother|stepbrother|stepsister|half-brother|half-sister|relative|relatives|"
        "family member|family members",
        re.compile(
            _PAIR_EN + r"(?:relatives|related|siblings|brothers|sisters|cousins|family members|"
            r"part of the same family)\b"
            r"|" + _YOU_EN + r"(?:are|were|been)\s+(?:relatives|related|siblings|brothers|sisters|cousins|family members)\b"
            r"|\brelated to you\b"
            r"|\b(?:father|dad|mother|mom|mum|sister|brother|sibling|daughter|son|cousin|aunt|uncle|"
            r"grandmother|grandfather|niece|nephew|mother-in-law|father-in-law|sister-in-law|"
            r"brother-in-law|relative)\s+of\s+yours\b"
        ),
    ),
    "romance": (
        "girlfriend|boyfriend|wife|husband|spouse|fianc[eé]e?|romantic partner|life partner|"
        "domestic partner|significant other|lover|"
        r"(?:(?:longtime|long-term)\s+)?partner\b(?!" + _BUSINESS_PARTNER_AFTER_EN + r")",
        re.compile(
            _PAIR_EN + r"(?:dated|dating|were dating|were together romantically|got married|were married|"
            r"are married|married|got engaged|engaged to be married|were a couple|are a couple|"
            r"(?:romantic|life|domestic) partners|"
            r"romantic relationship|romantic involvement|had an affair|affair|fell in love|"
            r"romantically involved)\b"
            r"|" + _YOU_EN + r"(?:dated|were dating|been dating|got married|were married|are married|been married|"
            r"got engaged|were engaged to be married|were a couple|are a couple|been a couple|"
            r"(?:were|are|been)\s+(?:romantic|life|domestic) partners|"
            r"had an affair|had a romantic relationship|were romantically involved|fell in love)\b"
            r"|\b(?:dated|married|engaged to|married to|(?:in|had) a romantic relationship with|"
            r"had an affair with|fell in love with|romantically involved with)\s+you\b"
            r"|\b(?:girlfriend|boyfriend|wife|husband|spouse|fianc[eé]e?|romantic partner|lover)\s+of\s+yours\b"
        ),
    ),
    "socio": (
        "business partner|business partners|co-?founder|co-?founders|co-?owner|co-?owners|"
        "equity partner|equity partners|company partner|company partners",
        re.compile(
            _PAIR_EN + r"(?:business partners|co-?founders|co-?owners|equity partners|business partnership|"
            r"co-?founded|co-?owned|founded [\w\s]{0,30} together|owned [\w\s]{0,30} together)\b"
            r"|" + _YOU_EN + r"(?:(?:were|are|been|became)\s+(?:business partners|co-?founders|co-?owners|"
            r"equity partners|partners in (?:a|the) (?:company|firm|business|startup|venture))|"
            r"(?:had|formed|shared|built)\s+a\s+business partnership|co-?founded|co-?owned)\b"
            r"|\b(?:co-?founded|co-?owned)\b[^.;!?]{0,40}\bwith you\b"
            r"|\b(?:business partner|co-?founder|co-?owner|equity partner)\s+of\s+yours\b"
        ),
    ),
}
_OF_EN = {"of", "to", "for", "with", "about", "from", "by", "on", "in", "at", "through", "via",
          "like", "than", "and", "or", "that"}
_DOUBT_EN = re.compile(
    r"\b(?:it is )?(?:not clear|unclear)\b"
    r"|\bthere (?:is|are) no (?:evidence|indication|proof|information|record|sign)\b"
    r"|\bno (?:evidence|indication|proof|confirmation)\b"
    r"|\b(?:cannot|can't|hard to|difficult to|impossible to) (?:tell|say|confirm|determine|know)\b"
    r"|\bnot enough information\b"
    r"|\b(?:is|was|were|are) not\b"
    r"|\b(?:isn't|wasn't|weren't|aren't)\b"
    r"|\b(?:were|are|was|is)\s+never\b"
    r"|\bnever\s+(?:dated|married|co-?founded|co-?owned)\b"
    r"|\b(?:probably|likely|possibly|perhaps|maybe|might be|might have been|may be|may have been|"
    r"could be|could have been|seems to be|appears to be|uncertain|doubtful|unconfirmed|"
    r"allegedly|supposedly)\b"
)

_PAIR_IT = r"\b(?:voi|voi due|entrambi|tutti e due|tu e (?:lei|lui))\b[^.;!?]{0,60}?\b"
_CLAIMS_IT = {
    "familia": (
        "padre|papà|madre|mamma|genitore|genitori|sorella|sorelle|fratello|fratelli|figlia|figlie|"
        "figlio|figli|cugina|cugine|cugino|cugini|zia|zie|zio|zii|nonna|nonno|nonni|nipote|nipoti|"
        "cognata|cognato|suocera|suocero|parente|parenti|familiare|familiari",
        re.compile(
            _PAIR_IT + r"(?:parenti|familiari|fratelli|sorelle|cugini|cugine|imparentati)\b"
            r"|\b(?:siete|eravate|siete stati|siete state)\s+(?:parenti|familiari|fratelli|sorelle|cugini|cugine|imparentati)\b"
        ),
    ),
    "romance": (
        "fidanzata|fidanzato|ragazza|ragazzo|moglie|marito|coniuge|compagna|compagno|partner|amante",
        re.compile(
            _PAIR_IT + r"(?:fidanzat\w*|sposat\w*|una coppia|relazione amorosa|relazione sentimentale|"
            r"relazione romantica|storia d'amore|stati insieme|innamorat\w*)\b"
            r"|\b(?:siete stati|siete state|siete|eravate|vi siete)\s+(?:fidanzat\w*|sposat\w*|"
            r"una coppia|insieme sentimentalmente|innamorat\w*)\b"
            r"|\b(?:avete avuto|avevate)\s+una\s+(?:relazione amorosa|relazione sentimentale|"
            r"relazione romantica|storia d'amore)\b"
        ),
    ),
    "socio": (
        "socio|socia|soci|socie|co-?fondatore|co-?fondatrice|co-?fondatori|"
        "partner d'affari|socio in affari|socia in affari",
        re.compile(
            _PAIR_IT + r"(?:soci|socie|co-?fondatori|società insieme|in società|fondato insieme)\b"
            r"|\b(?:siete stati|siete state|siete|eravate)\s+(?:soci|socie|in società|co-?fondatori)\b"
            r"|\bavete\s+(?:co-?fondato|fondato insieme)\b"
        ),
    ),
}
_OF_IT = {
    "di", "del", "dello", "della", "dei", "degli", "delle", "a", "al", "allo", "alla", "ai", "agli", "alle",
    "da", "dal", "dallo", "dalla", "dai", "dagli", "dalle", "in", "nel", "nello", "nella", "nei", "negli", "nelle",
    "con", "col", "coi", "su", "sul", "sullo", "sulla", "sui", "sugli", "sulle", "per", "tra", "fra", "che", "e",
}
_DOUBT_IT = re.compile(
    r"\bnon è chiaro\b|\bnon risulta\b"
    r"|\bnon (?:ci sono|esistono|si sa|è|era|siete|eravate|foste|avete|sembra|pare)\b"
    r"|\bnulla indica\b|\bsenza (?:prove|indizi|evidenze|conferm\w*)\b"
    r"|\b(?:forse|probabilmente|possibilmente|presumibilmente|incert\w*|dubbi\w*|"
    r"potrebbe essere|potreste essere|sembra essere)\b"
)

_PAIR_ES = r"\b(?:ustedes|vosotros|ambos|los dos|las dos|tú y (?:ella|él)|vos y (?:ella|él))\b[^.;!?]{0,60}?\b"
_BARE_ES = r"^\s*(?:fueron|eran|son|fuisteis|erais|sois)\s+"
_CLAIMS_ES = {
    "familia": (
        "padre|papá|madre|mamá|hermana|hermanas|hermano|hermanos|hija|hijas|hijo|hijos|"
        "prima|primas|primo|primos|tía|tías|tío|tíos|abuela|abuelo|abuelos|sobrina|sobrinas|"
        "sobrino|sobrinos|cuñada|cuñado|suegra|suegro|pariente|parientes|familiar|familiares",
        re.compile(
            _PAIR_ES + r"(?:parientes|familiares|hermanos|hermanas|primos|primas)\b"
            r"|" + _BARE_ES + r"(?:parientes|familiares|hermanos|hermanas|primos|primas)\b"
            r"|\b(?:sois|erais|fuisteis)\s+(?:parientes|familiares|hermanos|hermanas|primos|primas)\b"
        ),
    ),
    "romance": (
        "novia|novio|esposa|esposo|marido|mujer|prometida|prometido|pareja|cónyuge|"
        "compañera sentimental|compañero sentimental|amante",
        re.compile(
            _PAIR_ES + r"(?:salieron|salían|fueron pareja|eran pareja|son pareja|fueron novios|eran novios|"
            r"son novios|se casaron|estuvieron casados|están casados|casados|prometidos|"
            r"relación amorosa|relación sentimental|relación romántica|romance|se enamoraron)\b"
            r"|" + _BARE_ES + r"(?:novios|pareja|casados|prometidos)\b"
            r"|\b(?:fuisteis|erais|sois)\s+(?:novios|pareja|casados)\b"
            r"|\b(?:salisteis|os casasteis|tuvisteis una relación (?:amorosa|sentimental|romántica))\b"
        ),
    ),
    "socio": (
        "socio|socia|socios|socias|cofundador|cofundadora|co-?fundador(?:a|es)?|"
        "copropietario|copropietaria|socio comercial|socia comercial",
        re.compile(
            _PAIR_ES + r"(?:socios|socias|cofundadores|co-?fundadores|sociedad|fundaron juntos|cofundaron)\b"
            r"|" + _BARE_ES + r"(?:socios|socias|cofundadores|co-?fundadores)\b"
            r"|\b(?:fuisteis|erais|sois)\s+(?:socios|socias|cofundadores)\b"
            r"|\b(?:cofundasteis|fundasteis juntos)\b"
        ),
    ),
}
_OF_ES = {"de", "del", "a", "al", "con", "por", "para", "en", "sobre", "desde", "hacia", "sin", "que", "y", "e", "o"}
_DOUBT_ES = re.compile(
    r"\bno está claro\b|\bno queda claro\b"
    r"|\bno (?:hay|existe|existen|se sabe|es|era|fue|son|eran|fueron|sois|erais|fuisteis|parece)\b"
    r"|\bnada indica\b|\bsin (?:indicios?|evidencias?|pruebas?|confirmación)\b"
    r"|\b(?:tal vez|quizá|quizás|probablemente|posiblemente|posible|inciert\w*|dud\w+|"
    r"puede haber sido|podría ser|podrían haber sido)\b"
)

EMPTY_DOUBT = re.compile(r"^(?:no entanto, |mas |porém, |contudo, )?(?:não está claro|não fica claro|não é possível "
                         r"(?:saber|determinar|afirmar)|não há (?:informaç|dados|registro))", re.I)
_EMPTY_DOUBT_EN = re.compile(
    r"^(?:however, |still, |though, |but |yet |nevertheless, )?"
    r"(?:it is (?:not clear|unclear|hard to tell|difficult to tell|impossible to (?:tell|say|know|determine))|"
    r"(?:it )?remains unclear|"
    r"there (?:is|are) (?:no|not enough|insufficient|little) (?:information|data|evidence|details?|record)|"
    r"not enough information|"
    r"(?:it is )?not possible to (?:know|determine|confirm|tell|say)|"
    r"no (?:information|data|details?|record) (?:is|are) available)",
    re.I,
)
_EMPTY_DOUBT_IT = re.compile(
    r"^(?:tuttavia, |però, |ma |ciononostante, )?"
    r"(?:non è chiaro|non risulta chiaro|non è possibile (?:sapere|determinare|stabilire|affermare|confermare)|"
    r"non (?:ci sono|vi sono|emergono) (?:informazioni|dati|prove|dettagli|indicazioni)|"
    r"mancano (?:informazioni|dati|dettagli))",
    re.I,
)
_EMPTY_DOUBT_ES = re.compile(
    r"^(?:sin embargo, |no obstante, |pero |aunque )?"
    r"(?:no está claro|no queda claro|no es posible (?:saber|determinar|afirmar|confirmar)|"
    r"no hay (?:información|datos|registros?|evidencia|detalles?)|"
    r"no se dispone de (?:información|datos))",
    re.I,
)

KEEP_FACT = re.compile(r"\b(?:19|20)\d\d\b|\bdesde\b|,\s*(?:mas|porém|embora)\b", re.I)
_KEEP_FACT_EN = re.compile(r"\b(?:19|20)\d\d\b|\bsince\b|,\s*(?:but|though|although|yet)\b", re.I)
_KEEP_FACT_IT = re.compile(r"\b(?:19|20)\d\d\b|\bdal\b|\bda\b[^.;!?]{0,20}\b(?:anni|mesi)\b|,\s*(?:ma|però|anche se|sebbene)\b", re.I)
_KEEP_FACT_ES = re.compile(r"\b(?:19|20)\d\d\b|\bdesde\b|,\s*(?:pero|aunque|sin embargo)\b", re.I)

CLAIMS_BY_LANG: dict[str, dict[str, tuple[str, re.Pattern]]] = {
    "pt": CLAIMS,
    "en": _CLAIMS_EN,
    "it": _CLAIMS_IT,
    "es": _CLAIMS_ES,
}
_OWNED_PREFIX: dict[str, str] = {
    "pt": r"(\w+\s+)?\b(?:seu|sua|seus|suas)\s+(?:ex-?\s*)?",
    "en": r"(\w+\s+)?\b(?:your)\s+(?:ex-?\s*|former\s+)?",
    "it": r"(\w+\s+)?(?:\b(?:il|la|lo|i|gli|le)\s+)?\b(?:tuo|tua|tuoi|tue)\s+(?:ex-?\s*|vecchi[oa]\s+)?",
    "es": r"(\w+\s+)?\b(?:tu|tus)\s+(?:ex-?\s*|antigu[oa]s?\s+)?",
}
_OF_BY_LANG: dict[str, set[str]] = {
    "pt": _OF,
    "en": _OF_EN,
    "it": _OF_IT,
    "es": _OF_ES,
}
DOUBT_BY_LANG: dict[str, re.Pattern] = {
    "pt": DOUBT,
    "en": _DOUBT_EN,
    "it": _DOUBT_IT,
    "es": _DOUBT_ES,
}
EMPTY_DOUBT_BY_LANG: dict[str, re.Pattern] = {
    "pt": EMPTY_DOUBT,
    "en": _EMPTY_DOUBT_EN,
    "it": _EMPTY_DOUBT_IT,
    "es": _EMPTY_DOUBT_ES,
}
KEEP_FACT_BY_LANG: dict[str, re.Pattern] = {
    "pt": KEEP_FACT,
    "en": _KEEP_FACT_EN,
    "it": _KEEP_FACT_IT,
    "es": _KEEP_FACT_ES,
}


# ---------------------------------------------------------------- deterministic date & year check

# Full month names (unambiguous in prose) and abbreviations (accepted in structured input data).
_PROSE_MONTHS: dict[str, int] = {
    "janeiro": 1, "fevereiro": 2, "março": 3, "abril": 4, "maio": 5, "junho": 6,
    "julho": 7, "agosto": 8, "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12,
    "january": 1, "february": 2, "march": 3, "april": 4, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
    "gennaio": 1, "febbraio": 2, "marzo": 3, "aprile": 4, "maggio": 5, "giugno": 6,
    "luglio": 7, "settembre": 9, "ottobre": 10, "novembre": 11, "dicembre": 12,
    "enero": 1, "febrero": 2, "mayo": 5, "junio": 6, "julio": 7,
    "septiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
}
_INPUT_MONTHS: dict[str, int] = {
    **_PROSE_MONTHS,
    "marco": 3, "may": 5,
    "jan": 1, "fev": 2, "feb": 2, "mar": 3, "abr": 4, "apr": 4, "jun": 6,
    "jul": 7, "ago": 8, "aug": 8, "set": 9, "sep": 9, "sept": 9,
    "out": 10, "oct": 10, "ott": 10, "nov": 11, "dez": 12, "dec": 12, "dic": 12,
    "gen": 1, "ene": 1, "mag": 5, "giu": 6, "lug": 7,
}
_PROSE_MONTH_PAT = "|".join(sorted(_PROSE_MONTHS, key=len, reverse=True))
_INPUT_MONTH_PAT = "|".join(sorted(_INPUT_MONTHS, key=len, reverse=True))

_ISO_YMD_RE = re.compile(r"\b((?:19|20)\d\d)-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])\b")
_ISO_YM_RE = re.compile(r"\b((?:19|20)\d\d)-(0[1-9]|1[0-2])(?!-\d)\b")
_SLASH_DMY_RE = re.compile(r"\b(0?[1-9]|[12]\d|3[01])/(0?[1-9]|1[0-2])/((?:19|20)\d\d)\b")
_YEAR_SPAN_RE = re.compile(r"\b((?:19|20)\d\d)\s*[–-]\s*((?:19|20)\d\d)\b")
_YEAR_RE = re.compile(r"\b((?:19|20)\d\d)\b")
_DECADE_RE = re.compile(
    r"(?:\b(?:década\s+de|anos|años|anni)\s+((?:19|20)\d0)\b|\b((?:19|20)\d0)s\b)",
    re.I,
)
_INPUT_DMY_TEXT_RE = re.compile(
    rf"\b(0?[1-9]|[12]\d|3[01])\s+(?:de\s+|di\s+)?({_INPUT_MONTH_PAT})\.?\s+(?:de\s+|del?\s+|of\s+)?((?:19|20)\d\d)\b",
    re.I,
)
_INPUT_MDY_TEXT_RE = re.compile(
    rf"\b({_INPUT_MONTH_PAT})\.?\s+(0?[1-9]|[12]\d|3[01]),?\s+((?:19|20)\d\d)\b",
    re.I,
)
_INPUT_MY_TEXT_RE = re.compile(
    rf"\b({_INPUT_MONTH_PAT})\.?\s+(?:de\s+|del?\s+|di\s+|of\s+)?((?:19|20)\d\d)\b",
    re.I,
)
_PROSE_DMY_RE = re.compile(
    rf"\b(0?[1-9]|[12]\d|3[01])\s+(?:de\s+|di\s+|of\s+)?({_PROSE_MONTH_PAT}|May)\s+(?:de\s+|del?\s+|of\s+)?((?:19|20)\d\d)\b",
    re.I,
)
_PROSE_MDY_RE = re.compile(
    rf"\b(?:({_PROSE_MONTH_PAT})\s+(0?[1-9]|[12]\d|3[01]),?\s+((?:19|20)\d\d)|(May)\s+(0?[1-9]|[12]\d|3[01]),?\s+((?:19|20)\d\d))"
)
_PROSE_MY_RE = re.compile(
    rf"\b(?:(?i:({_PROSE_MONTH_PAT})\s+(?:de\s+|del?\s+|di\s+|of\s+)?((?:19|20)\d\d))|(?:in|since|from|until|by|during|around|of)\s+(May)\s+((?:19|20)\d\d))\b"
)


def strip_instructions(full_prompt: str) -> str:
    """Return only the factual input sections of a prompt, stripping the trailing `TAREFA:`/`TASK:` rules."""
    for marker in ("\n\nTAREFA:", "\n\nTASK:"):
        idx = full_prompt.rfind(marker)
        if idx != -1:
            return full_prompt[:idx]
    return full_prompt


def _allowed_dates(input_data: str) -> tuple[set[str], set[tuple[str, int]], set[tuple[str, int, int]]]:
    years: set[str] = set(_YEAR_RE.findall(input_data))
    for y1_s, y2_s in _YEAR_SPAN_RE.findall(input_data):
        y1, y2 = int(y1_s), int(y2_s)
        if 0 <= y2 - y1 <= 20:
            years.update(str(y) for y in range(y1, y2 + 1))
    ym: set[tuple[str, int]] = set()
    ymd: set[tuple[str, int, int]] = set()
    for y, m, d in _ISO_YMD_RE.findall(input_data):
        ym.add((y, int(m)))
        ymd.add((y, int(m), int(d)))
    for y, m in _ISO_YM_RE.findall(input_data):
        ym.add((y, int(m)))
    for d, m, y in _SLASH_DMY_RE.findall(input_data):
        ym.add((y, int(m)))
        ymd.add((y, int(m), int(d)))
    for d, m_word, y in _INPUT_DMY_TEXT_RE.findall(input_data):
        mn = _INPUT_MONTHS[m_word.lower()]
        ym.add((y, mn))
        ymd.add((y, mn, int(d)))
    for m_word, d, y in _INPUT_MDY_TEXT_RE.findall(input_data):
        mn = _INPUT_MONTHS[m_word.lower()]
        ym.add((y, mn))
        ymd.add((y, mn, int(d)))
    for m_word, y in _INPUT_MY_TEXT_RE.findall(input_data):
        ym.add((y, _INPUT_MONTHS[m_word.lower()]))
    return years, ym, ymd


def unbacked_dates(text: str, input_data: str) -> list[str]:
    """Return any dates or years mentioned in `text` that do not appear in `input_data` (no model)."""
    data = strip_instructions(input_data or "")
    if not data.strip() or not text.strip():
        return []
    years, ym, ymd = _allowed_dates(data)
    bad: list[str] = []

    def add_bad(item: str) -> None:
        if item not in bad:
            bad.append(item)

    # Decade references ("anos 2010", "2010s") are backed whenever any year of that decade exists.
    decade_spans: list[tuple[int, int]] = []
    for m in _DECADE_RE.finditer(text):
        dec_str = m.group(1) or m.group(2)
        dec = int(dec_str)
        decade_spans.append(m.span())
        if not any(str(y) in years for y in range(dec, dec + 10)):
            add_bad(f"{dec}s")

    # Full day-month-year mentions
    checked_spans: list[tuple[int, int]] = list(decade_spans)
    for m in _ISO_YMD_RE.finditer(text):
        y, mo, d = m.group(1), int(m.group(2)), int(m.group(3))
        checked_spans.append(m.span())
        if (y, mo, d) not in ymd:
            add_bad(f"{y}-{mo:02d}-{d:02d}")
    for m in _SLASH_DMY_RE.finditer(text):
        d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
        checked_spans.append(m.span())
        if (y, mo, d) not in ymd:
            add_bad(f"{y}-{mo:02d}-{d:02d}")
    for m in _PROSE_DMY_RE.finditer(text):
        d, m_word, y = int(m.group(1)), m.group(2), m.group(3)
        if m_word.lower() == "may" and m_word != "May":
            continue
        mn = 5 if m_word == "May" else _PROSE_MONTHS[m_word.lower()]
        checked_spans.append(m.span())
        if (y, mn, d) not in ymd:
            add_bad(f"{y}-{mn:02d}-{d:02d}")
    for m in _PROSE_MDY_RE.finditer(text):
        if m.group(1):
            mn, d, y = _PROSE_MONTHS[m.group(1).lower()], int(m.group(2)), m.group(3)
        else:
            mn, d, y = 5, int(m.group(5)), m.group(6)
        checked_spans.append(m.span())
        if (y, mn, d) not in ymd:
            add_bad(f"{y}-{mn:02d}-{d:02d}")

    def _inside_checked(span: tuple[int, int]) -> bool:
        return any(a <= span[0] and span[1] <= b for a, b in checked_spans)

    # Month-year mentions
    for m in _ISO_YM_RE.finditer(text):
        if _inside_checked(m.span()):
            continue
        y, mo = m.group(1), int(m.group(2))
        checked_spans.append(m.span())
        if (y, mo) not in ym:
            add_bad(f"{y}-{mo:02d}")
    for m in _PROSE_MY_RE.finditer(text):
        if _inside_checked(m.span()):
            continue
        if m.group(1):
            mn, y = _PROSE_MONTHS[m.group(1).lower()], m.group(2)
        else:
            mn, y = 5, m.group(4)
        checked_spans.append(m.span())
        if (y, mn) not in ym:
            add_bad(f"{y}-{mn:02d}")

    # Standalone 4-digit years
    for m in _YEAR_RE.finditer(text):
        if _inside_checked(m.span()):
            continue
        y = m.group(1)
        if y not in years:
            add_bad(y)
    return bad


# ---------------------------------------------------------------- language & schema helpers


def has_safety_filters(lang: str) -> bool:
    """True only when every guarded claim category (familia, romance, socio), the doubt
    filter and the empty-doubt filter exist for `lang` (docs/I18N.md)."""
    claims = CLAIMS_BY_LANG.get(lang)
    return (
        isinstance(claims, dict)
        and all(tag in claims for tag in GUARDED)
        and lang in _OWNED_PREFIX
        and lang in _OF_BY_LANG
        and lang in DOUBT_BY_LANG
        and lang in EMPTY_DOUBT_BY_LANG
    )


SAFE_LANGS: tuple[str, ...] = tuple(code for code in SYSTEM_BY_LANG if has_safety_filters(code))


def output_language(requested: str | None = None, *, fallback: str = "en") -> tuple[str, str | None]:
    """-> (effective_lang, fallback_from). A language is only used for stories when its
    prompts and complete safety filters exist; otherwise it falls back to `fallback` (English,
    or Portuguese if unavailable) and reports the requested code in `fallback_from`."""
    raw = requested if requested is not None else i18n.current()
    req = re.split(r"[-_.@]", (raw or "pt").strip().lower(), maxsplit=1)[0] or "pt"
    if req in SYSTEM_BY_LANG and req in INSTRUCTIONS_BY_LANG and has_safety_filters(req):
        return req, None
    fb = fallback if (fallback in SYSTEM_BY_LANG and fallback in INSTRUCTIONS_BY_LANG and has_safety_filters(fallback)) else "pt"
    return fb, req


def _lang_msg(code: str):
    key = i18n.LABELS["language"].get(code)
    return {"k": key, "a": {}} if key else str(code)


def fallback_notice(requested: str, used: str) -> dict:
    return i18n.msg(
        "Histórias em {requested} ainda não têm filtros de segurança; usando {used}.",
        requested=_lang_msg(requested), used=_lang_msg(used),
    )


def status_for(row: dict | str | None, target_lang: str | None = None) -> dict:
    if isinstance(row, dict):
        stored = (row.get("lang") or "pt").strip().lower()
    elif isinstance(row, str) and row.strip():
        stored = row.strip().lower()
    else:
        stored = "pt"
    effective, fallback_from = output_language(target_lang)
    other = stored != effective
    notice = (
        i18n.msg(
            "História em {lang} — reescreva para {target}",
            lang=_lang_msg(stored), target=_lang_msg(effective),
        )
        if other else None
    )
    fb_notice = fallback_notice(fallback_from, effective) if fallback_from else None
    return {
        "lang": stored,
        "target_lang": effective,
        "other_language": other,
        "rewrite": other,
        "fallback_from": fallback_from,
        "notice": notice,
        "fallback_notice": fb_notice,
    }


def ensure_schema(con) -> None:
    db.ddl(con, SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(person_story)")}
    if "lang" not in cols:
        con.execute("ALTER TABLE person_story ADD COLUMN lang TEXT NOT NULL DEFAULT 'pt'")


def _year(ts: int | None) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y") if ts else "?"


def _day(ts: int | None) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d") if ts else ""


def _clip_block(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[: limit - 4].rsplit("\n", 1)[0] if "\n" in text[: limit - 4] else text[: limit - 4]
    return cut.rstrip() + "\n[…]"


def _level(score: float | None, lang: str = "pt") -> str:
    if lang == "pt":
        if not score:
            return "nenhum"
        return "muito frequente" if score >= 50 else "frequente" if score >= 25 else "ocasional" if score >= 10 else "raro"
    if not score:
        return "none"
    return "very frequent" if score >= 50 else "frequent" if score >= 25 else "occasional" if score >= 10 else "rare"


def _odds(p: float, lang: str = "pt") -> str:
    if lang == "pt":
        return "provável" if p >= 0.7 else "incerto" if p >= 0.4 else "improvável"
    return "likely" if p >= 0.7 else "uncertain" if p >= 0.4 else "unlikely"


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


# ---------------------------------------------------------------- prompt sections


def _owner_direct_kin(con, person_id: int, lang: str = "pt") -> tuple[str | None, set[str]]:
    """Specific kinship/relation confirmed by the owner between `is_me` and `person_id` in `owner_relations`."""
    if not _has(con, "owner_relations") or not _has(con, "people") or not _has(con, "person_identities"):
        return None, set()
    me = con.execute("SELECT id FROM people WHERE is_me = 1 LIMIT 1").fetchone()
    if not me or me[0] == person_id:
        return None, set()
    rows = con.execute(
        "SELECT o.relation, o.created_at, o.holder, o.ident_a, o.ident_b, o.rowid"
        " FROM owner_relations o"
        " JOIN person_identities pm ON (pm.identity_id = o.ident_a OR pm.identity_id = o.ident_b) AND pm.person_id = ?"
        " JOIN person_identities pp ON (pp.identity_id = o.ident_a OR pp.identity_id = o.ident_b) AND pp.person_id = ?"
        " WHERE o.ident_a != o.ident_b",
        (me[0], person_id),
    ).fetchall()
    if not rows:
        return None, set()
    rows.sort(key=lambda r: (r[1] or 0, r[5]))
    rel, _at, holder, _ia, _ib, _rid = rows[-1]
    if not rel or rel == "nenhuma":
        return None, set()
    from . import relations

    me_ids = {r[0] for r in con.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (me[0],))}
    person_ids = {r[0] for r in con.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (person_id,))}
    holder_pid = me[0] if holder in me_ids else (person_id if holder in person_ids else None)
    genders = relations._genders(con, {me[0], person_id})
    shown = relations._view_for(me[0], person_id, genders)(rel, holder_pid)
    rel_code = shown["relation"]
    with i18n.using("pt" if lang == "pt" else "en"):
        label = i18n.label("relation", rel_code)
    backed: set[str] = set()
    if rel in ("conjuge", "ex_conjuge"):
        backed.add("romance")
    elif rel in relations.KIN or rel == "familia":
        backed.add("familia")
    line = (f"- vínculo específico confirmado por você: {label}" if lang == "pt"
            else f"- specific relationship confirmed by you: {label}")
    return line, backed


def roles(con, person_id: int, lang: str = "pt") -> tuple[str, str, set[str]]:
    """-> (what the owner said, as text; the classifier's guesses, as text; the guarded roles
    the input supports)."""
    told = tags.owner_said(con, person_id)
    found = [r for r in tags.effective_roles(con, person_id) if r["source"] != "estimado"]
    role_words = ROLE_WORDS if lang == "pt" else ROLE_WORDS_EN
    tag_words = TAG_WORDS if lang == "pt" else TAG_WORDS_EN
    said, guesses = [], []
    for role in found:
        if role["source"] == "owner":
            word = role_words.get(role["tag"], role["label"])
            if lang == "pt":
                said.append(f"{word} (no passado, não mais hoje)" if role["when"] == "passado" else f"{word} (vale hoje)")
            else:
                said.append(f"{word} (in the past, no longer today)" if role["when"] == "passado" else f"{word} (current)")
        elif role["tag"] in tag_words:
            p, p_now = role["p"], role["p_current"]
            line = f"- {tag_words[role['tag']]}: {_odds(p, lang)} ({100 * p:.0f}%)"
            if role["tag"] != "familia" and p_now is not None:
                still_label = "ainda hoje" if lang == "pt" else "still today"
                line += f"; {still_label}: {_odds(p_now, lang)} ({100 * p_now:.0f}%)"
            guesses.append(line)
    kin_line, kin_supported = _owner_direct_kin(con, person_id, lang=lang)
    if lang == "pt":
        lines = [f"- papéis: {', '.join(said)}"] if said else []
        if kin_line:
            lines.append(kin_line)
        if not said and not kin_line and told and "desconhecido" in told["roles"]:
            lines.append("- papéis: nenhum papel específico (você descartou os palpites de parentesco, namoro, sociedade etc.)")
        if told and told["note"]:
            lines.append(f"- nota sua: {told['note']}")
    else:
        lines = [f"- roles: {', '.join(said)}"] if said else []
        if kin_line:
            lines.append(kin_line)
        if not said and not kin_line and told and "desconhecido" in told["roles"]:
            lines.append("- roles: no specific role (you dismissed the guesses of kinship, romance, business partnership, etc.)")
        if told and told["note"]:
            lines.append(f"- your note: {told['note']}")
    supported = ({r["tag"] for r in found
                  if r["tag"] in GUARDED and (r["source"] == "owner" or r["p"] >= SUPPORT_P)}
                 | kin_supported)
    return "\n".join(lines), "\n".join(guesses), supported


def cards(con, person_id: int, lang: str = "pt") -> str:
    rows = con.execute(
        "SELECT k.origin, k.org, k.title, k.city, k.country, k.birthday, k.note FROM person_cards pc"
        " JOIN cards k ON k.id = pc.card_id WHERE pc.person_id = ?",
        (person_id,),
    ).fetchall() if (_has(con, "cards") and _has(con, "person_cards")) else []
    lines = set()
    for origin, org, title, city, country, birthday, note in rows:
        if lang == "pt":
            bits = [f"empresa: {org}" if org else "", f"cargo: {title}" if title else "",
                    f"cidade: {', '.join(x for x in (city, country) if x)}" if city or country else "",
                    f"aniversário: {birthday}" if birthday else "",
                    f"nota: {' '.join(note.split())[:200]}" if note and origin == "agenda" else ""]
            when = " (cargo na data da exportação)" if origin == "linkedin" else ""
        else:
            bits = [f"company: {org}" if org else "", f"title: {title}" if title else "",
                    f"city: {', '.join(x for x in (city, country) if x)}" if city or country else "",
                    f"birthday: {birthday}" if birthday else "",
                    f"note: {' '.join(note.split())[:200]}" if note and origin == "agenda" else ""]
            when = " (title as of the export date)" if origin == "linkedin" else ""
        if any(bits):
            lines.add(f"- {origin}{when}: " + "; ".join(b for b in bits if b))
    return "\n".join(sorted(lines))


def public_bio(con, person_id: int, uid: str, lang: str = "pt") -> str:
    """Public profile information from `twitter_profiles` and `person_enrichment`."""
    lines: list[str] = []
    if _has(con, "twitter_profiles") and _has(con, "person_identities"):
        rows = con.execute(
            "SELECT tp.handle, tp.bio, tp.location, tp.website, tp.category, tp.seen_on"
            " FROM twitter_profiles tp JOIN person_identities pi ON pi.identity_id = tp.identity_id"
            " WHERE pi.person_id = ? ORDER BY tp.handle",
            (person_id,),
        ).fetchall()
        for handle, bio, location, website, category, seen_on in rows:
            clean_bio = " ".join((bio or "").split())[:300]
            clean_loc = " ".join((location or "").split())[:100]
            clean_cat = " ".join((category or "").split())[:100]
            clean_web = (website or "").strip() if website and "…" not in website else ""
            if lang == "pt":
                bits = [
                    f"bio: {clean_bio}" if clean_bio else "",
                    f"categoria: {clean_cat}" if clean_cat else "",
                    f"local: {clean_loc}" if clean_loc else "",
                    f"site: {clean_web}" if clean_web else "",
                ]
                when = f", lido em {seen_on}" if seen_on else ""
            else:
                bits = [
                    f"bio: {clean_bio}" if clean_bio else "",
                    f"category: {clean_cat}" if clean_cat else "",
                    f"location: {clean_loc}" if clean_loc else "",
                    f"website: {clean_web}" if clean_web else "",
                ]
                when = f", read on {seen_on}" if seen_on else ""
            if any(bits):
                lines.append(f"- twitter (@{handle}{when}): " + "; ".join(b for b in bits if b))
    if _has(con, "person_enrichment") and uid:
        from . import enrich

        by_src: dict[tuple[str, str], list[str]] = {}
        for f in enrich.facts(con, uid):
            val = " ".join(str(f.get("value") or "").split())[:280]
            if val:
                by_src.setdefault((f["source"], f.get("when") or ""), []).append(f"{f['field']}: {val}")
        for (src, when), bits in sorted(by_src.items()):
            stamp = f" ({when})" if when else ""
            lines.append(f"- {src}{stamp}: " + "; ".join(bits))
    return _clip_block("\n".join(lines), CAP_BIO) if lines else ""


def person_circles(con, person_id: int, uid: str, lang: str = "pt") -> str:
    """Relationship circles this person belongs to (`circles` + `circle_members`)."""
    if not (_has(con, "circles") and _has(con, "circle_members") and uid):
        return ""
    has_ov = _has(con, "circle_overrides")
    ov_join = " LEFT JOIN circle_overrides o ON o.key = c.key" if has_ov else ""
    ov_name = "o.name" if has_ov else "NULL"
    ov_where = " AND COALESCE(o.hidden, 0) = 0" if has_ov else ""
    rows = con.execute(
        f"SELECT COALESCE({ov_name}, c.model_name, c.name, c.auto_name), c.size, MAX(m.core)"
        f" FROM circle_members m JOIN circles c ON c.id = m.circle_id{ov_join}"
        f" WHERE m.uid = ?{ov_where} GROUP BY c.id"
        " ORDER BY MAX(m.core) DESC, MAX(m.weight) DESC, c.size DESC, c.id LIMIT 8",
        (uid,),
    ).fetchall()
    if not rows:
        return ""
    lines = []
    for cname, size, core in rows:
        label = (cname or "").strip()
        if not label:
            continue
        if lang == "pt":
            role = "membro central" if core else "aparece em grupo do círculo"
            lines.append(f"- {label} ({role}, {size} pessoas)")
        else:
            role = "core member" if core else "in a group of this circle"
            lines.append(f"- {label} ({role}, {size} people)")
    return _clip_block("\n".join(lines), CAP_CIRCLES) if lines else ""


def _mutual_people(con, person_id: int, limit: int = 8) -> list[tuple[str, int]]:
    """Top people appearing alongside `person_id` in small groups (<=25) and small personal emails (<=6)."""
    shared: Counter[int] = Counter()
    if _has(con, "chat_members") and _has(con, "chat_threads") and _has(con, "person_identities"):
        for pid, n in con.execute(
            """WITH mine AS (
                   SELECT cm.thread_id FROM chat_members cm
                   JOIN chat_threads t ON t.id = cm.thread_id AND t.is_group = 1
                   WHERE cm.thread_id IN (
                       SELECT cm0.thread_id FROM chat_members cm0
                       JOIN person_identities pi0 ON pi0.identity_id = cm0.identity_id
                       WHERE pi0.person_id = ?
                   )
                   GROUP BY cm.thread_id HAVING COUNT(DISTINCT cm.identity_id) <= 25
               )
               SELECT pi.person_id, COUNT(DISTINCT cm2.thread_id)
               FROM mine JOIN chat_members cm2 ON cm2.thread_id = mine.thread_id
               JOIN person_identities pi ON pi.identity_id = cm2.identity_id
               WHERE pi.person_id != ?
               GROUP BY pi.person_id""",
            (person_id, person_id),
        ):
            shared[pid] += n
    if _has(con, "message_flags") and _has(con, "message_addresses") and _has(con, "addresses"):
        for pid, n in con.execute(
            """WITH theirs AS (
                   SELECT DISTINCT a.message_id FROM message_addresses a
                   JOIN addresses ad ON ad.id = a.address_id
                   JOIN identities i ON i.kind = 'email' AND i.value = ad.email
                   JOIN person_identities pi ON pi.identity_id = i.id AND pi.person_id = ?
                   JOIN message_flags f ON f.message_id = a.message_id
                   WHERE a.role IN ('from', 'to', 'cc')
                     AND f.is_bulk = 0 AND f.is_spam = 0 AND f.is_draft = 0 AND f.n_rcpt <= 6
               )
               SELECT pi2.person_id, COUNT(DISTINCT COALESCE(m.gm_thrid, CAST(m.id AS TEXT)))
               FROM theirs JOIN messages m ON m.id = theirs.message_id
               JOIN message_addresses b ON b.message_id = theirs.message_id AND b.role IN ('from', 'to', 'cc')
               JOIN addresses ad2 ON ad2.id = b.address_id
               JOIN identities i2 ON i2.kind = 'email' AND i2.value = ad2.email
               JOIN person_identities pi2 ON pi2.identity_id = i2.id
               WHERE pi2.person_id != ?
               GROUP BY pi2.person_id""",
            (person_id, person_id),
        ):
            shared[pid] += n
    if not shared:
        return []
    cols = {r[1] for r in con.execute("PRAGMA table_info(people)")}
    kind_where = f" AND {kinds.PERSON_ONLY}" if "kind" in cols else ""
    rows = con.execute(
        f"SELECT p.id, p.name FROM people p WHERE p.is_me = 0{kind_where}"
        " AND p.id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(shared)),),
    ).fetchall()
    named = [(name.strip(), shared[pid]) for pid, name in rows if name and name.strip()]
    named.sort(key=lambda kv: (-kv[1], kv[0]))
    return named[:limit]


def people_and_relations(con, person_id: int, lang: str = "pt") -> str:
    """Owner-confirmed relations (as fact), high-confidence rule/model relations (p >= 0.8, as guess),
    and people in common."""
    lines: list[str] = []
    has_pr = _has(con, "person_relations")
    has_or = _has(con, "owner_relations")
    if has_pr or has_or:
        from . import relations

        if has_pr and has_or:
            rel_data = relations.for_person(con, person_id, limit=10)
            items = rel_data.get("of") or []
        else:
            items = _partial_relations_of(con, person_id, has_or=has_or, has_pr=has_pr)
        for entry in items:
            other_name = (entry.get("name") or "").strip()
            if not other_name:
                continue
            rel_code = entry.get("self_relation") or entry.get("relation") or ""
            with i18n.using("pt" if lang == "pt" else "en"):
                rel_lbl = i18n.label("relation", rel_code)
            if lang == "pt":
                phrase = entry.get("phrase") or f"{rel_lbl} de"
                if entry.get("band") == "dono":
                    lines.append(f"- confirmado por você: {phrase} {other_name}")
                elif (entry.get("p") or 0) >= 0.8:
                    lines.append(f"- palpite automático (pode errar): provavelmente {phrase} {other_name}")
            else:
                if entry.get("band") == "dono":
                    lines.append(f"- confirmed by you: {rel_lbl} of {other_name}")
                elif (entry.get("p") or 0) >= 0.8:
                    lines.append(f"- automatic guess (may be wrong): probably {rel_lbl} of {other_name}")
    mutual = _mutual_people(con, person_id, limit=8)
    if mutual:
        joined = ", ".join(f"{n} ({c})" for n, c in mutual)
        if lang == "pt":
            lines.append(f"- pessoas em comum em conversas ou grupos pequenos: {joined}")
        else:
            lines.append(f"- people in common in small conversations or groups: {joined}")
    return _clip_block("\n".join(lines), CAP_RELATIONS) if lines else ""


def _partial_relations_of(con, person_id: int, *, has_or: bool, has_pr: bool) -> list[dict]:
    """Read `owner_relations` or `person_relations` when only one of the two tables exists in a test DB."""
    from . import relations

    out: list[dict] = []
    me_ids = {r[0] for r in con.execute("SELECT id FROM people WHERE is_me = 1")}
    cols = {r[1] for r in con.execute("PRAGMA table_info(people)")}
    kind_where = f" AND {kinds.PERSON_ONLY}" if "kind" in cols else ""
    seen_other: set[int] = set()
    if has_or:
        rows = con.execute(
            "SELECT x.person_id, y.person_id, o.relation, o.created_at, o.holder, o.ident_a, o.ident_b, o.rowid"
            " FROM owner_relations o"
            " JOIN person_identities x ON x.identity_id = o.ident_a"
            " JOIN person_identities y ON y.identity_id = o.ident_b"
            " WHERE (x.person_id = ? OR y.person_id = ?) AND x.person_id != y.person_id",
            (person_id, person_id),
        ).fetchall()
        by_other: dict[int, list] = {}
        for x, y, rel, at, holder, ia, ib, rid in rows:
            other = y if x == person_id else x
            if other in me_ids:
                continue
            holder_pid = x if holder == ia else (y if holder == ib else None)
            by_other.setdefault(other, []).append((at or 0, rid, rel, holder_pid))
        genders = relations._genders(con, {person_id, *by_other})
        for other, entries in by_other.items():
            entries.sort()
            _, _, rel, holder_pid = entries[-1]
            if not rel or rel == "nenhuma":
                seen_other.add(other)
                continue
            name_row = con.execute(f"SELECT name FROM people p WHERE p.id = ?{kind_where}", (other,)).fetchone()
            if not name_row or not name_row[0]:
                continue
            v = relations._view_for(person_id, other, genders)(rel, holder_pid)
            phrase = relations.PHRASE.get(v["self_relation"]) or f"{v['self_label']} de"
            out.append({**v, "name": name_row[0], "band": "dono", "p": 1.0, "phrase": phrase})
            seen_other.add(other)
    if has_pr:
        uid_row = con.execute("SELECT uid FROM people WHERE id = ?", (person_id,)).fetchone()
        if uid_row and uid_row[0]:
            uid = uid_row[0]
            pcols = {r[1] for r in con.execute("PRAGMA table_info(person_relations)")}
            h_col = "holder_uid" if "holder_uid" in pcols else "NULL"
            rows = con.execute(
                f"SELECT uid_a, uid_b, relation, p, {h_col} FROM person_relations"
                " WHERE (uid_a = ? OR uid_b = ?) AND p >= 0.8 ORDER BY p DESC",
                (uid, uid),
            ).fetchall()
            for ua, ub, rel, p, h_uid in rows:
                if rel in ("nenhuma", "mesmo_grupo", "familia"):
                    continue
                other_uid = ub if ua == uid else ua
                orow = con.execute(f"SELECT id, name FROM people p WHERE p.uid = ?{kind_where}", (other_uid,)).fetchone()
                if not orow or orow[0] in me_ids or orow[0] in seen_other or not orow[1]:
                    continue
                other = orow[0]
                holder_pid = person_id if h_uid == uid else (other if h_uid == other_uid else None)
                genders = relations._genders(con, {person_id, other})
                v = relations._view_for(person_id, other, genders)(rel, holder_pid)
                phrase = relations.PHRASE.get(v["self_relation"]) or f"{v['self_label']} de"
                out.append({**v, "name": orow[1], "band": "provavel", "p": float(p), "phrase": phrase})
                seen_other.add(other)
    return out[:10]


def timeline(con, person_id: int, lang: str = "pt") -> str:
    """Messages per year and channel, both directions, from `interactions`."""
    interactions.ensure(con)
    years: dict[str, dict[str, list[int]]] = {}
    mail_label = "e-mail" if lang == "pt" else "email"
    for year, channel, out, n, calls in con.execute(
        "SELECT substr(day, 1, 4), channel, direction = 'out', COUNT(*), SUM(kind = 'call') FROM interactions"
        " WHERE person_id = ? GROUP BY 1, 2, 3",
        (person_id,),
    ):
        counts = years.setdefault(year, {}).setdefault(mail_label if channel == "email" else channel, [0, 0, 0])
        counts[1 if out else 0] += n
        counts[2] += calls or 0
    lines = []
    for year in sorted(years):
        parts = []
        for channel, (theirs, mine, calls) in sorted(years[year].items()):
            if lang == "pt":
                parts.append(f"{channel} {theirs + mine} (você {mine}, contato {theirs})" + (f", {calls} ligações" if calls else ""))
            else:
                parts.append(f"{channel} {theirs + mine} (you {mine}, contact {theirs})" + (f", {calls} calls" if calls else ""))
        lines.append(f"{year}: " + "; ".join(parts))
    return "\n".join(lines)


def resumptions(con, person_id: int, lang: str = "pt", ready: bool = False) -> str:
    """Contact resumptions after a gap of 1 year (365 days) or more of complete silence.
    `ready`: the caller already ran `interactions.ensure`."""
    if not ready:
        interactions.ensure(con)
    rows = con.execute(
        "SELECT day, channel, direction FROM interactions WHERE person_id = ? AND day IS NOT NULL"
        " ORDER BY day ASC, ts ASC",
        (person_id,),
    ).fetchall()
    if len(rows) < 2:
        return ""
    gaps: list[str] = []
    prev_day_str = rows[0][0][:10]
    try:
        prev_d = date.fromisoformat(prev_day_str)
    except ValueError:
        return ""
    for day_str, channel, direction in rows[1:]:
        cur_str = day_str[:10]
        if cur_str == prev_day_str:
            continue
        try:
            cur_d = date.fromisoformat(cur_str)
        except ValueError:
            continue
        diff = (cur_d - prev_d).days
        if diff >= 365:
            yrs = diff / 365.25
            ch = ("e-mail" if channel == "email" else channel) if lang == "pt" else channel
            if lang == "pt":
                who = "você" if direction == "out" else "o contato"
                gaps.append(f"- de {prev_day_str} a {cur_str} ({yrs:.1f} anos em silêncio; retomado por {who} via {ch})")
            else:
                who = "you" if direction == "out" else "the contact"
                gaps.append(f"- from {prev_day_str} to {cur_str} ({yrs:.1f} years of silence; resumed by {who} via {ch})")
        prev_day_str, prev_d = cur_str, cur_d
    return _clip_block("\n".join(gaps[:10]), CAP_RESUMPTIONS) if gaps else ""


def social(con, person_id: int, lang: str = "pt") -> str:
    """Non-automated `social_events`: friendships/follows (with earliest date) and interactions by year."""
    if not (_has(con, "social_events") and _has(con, "person_identities")):
        return ""
    rows = con.execute(
        "SELECT e.source, e.kind, e.ts FROM social_events e"
        " JOIN person_identities pi ON pi.identity_id = e.identity_id"
        " WHERE pi.person_id = ? AND COALESCE(e.automated, 0) = 0"
        " AND e.kind NOT IN ('block', 'mute', 'not_registered')"
        " ORDER BY COALESCE(e.ts, 0) ASC, e.id ASC",
        (person_id,),
    ).fetchall()
    if not rows:
        return ""
    vocab = SOCIAL_WORDS_PT if lang == "pt" else SOCIAL_WORDS_EN
    tie_kinds = {"friend", "follow", "follower", "endorsement"}
    ties: dict[tuple[str, str], tuple[int, int | None]] = {}
    by_year: dict[str, dict[str, Counter[str]]] = {}
    undated_acts: dict[str, Counter[str]] = {}
    for source, kind, ts in rows:
        if kind in tie_kinds:
            prev_n, prev_ts = ties.get((source, kind), (0, None))
            first_ts = ts if (ts and (prev_ts is None or ts < prev_ts)) else prev_ts
            ties[(source, kind)] = (prev_n + 1, first_ts)
        else:
            if ts:
                yr = _year(ts)
                by_year.setdefault(yr, {}).setdefault(source, Counter())[kind] += 1
            else:
                undated_acts.setdefault(source, Counter())[kind] += 1
    lines: list[str] = []
    for (source, kind), (cnt, first_ts) in sorted(ties.items()):
        one, many = vocab.get(kind, (kind, kind))
        word = one if cnt == 1 else many
        if first_ts:
            since = f"desde {_day(first_ts)}" if lang == "pt" else f"since {_day(first_ts)}"
            extra = f" ({cnt})" if kind == "endorsement" and cnt > 1 else ""
            lines.append(f"- {source}: {word}{extra} {since}")
        else:
            extra = f" ({cnt})" if cnt > 1 and kind not in ("follow", "follower", "friend") else ""
            lines.append(f"- {source}: {word}{extra}")
    for yr in sorted(by_year):
        src_parts = []
        for source, counts in sorted(by_year[yr].items()):
            bits = []
            for kind, cnt in counts.most_common():
                one, many = vocab.get(kind, (kind, kind))
                bits.append(f"{cnt} {one if cnt == 1 else many}")
            src_parts.append(f"{source}: {', '.join(bits)}")
        lines.append(f"- {yr}: " + "; ".join(src_parts))
    for source, counts in sorted(undated_acts.items()):
        bits = [f"{cnt} {vocab.get(k, (k, k))[0 if cnt == 1 else 1]}" for k, cnt in counts.most_common()]
        no_date = "sem data" if lang == "pt" else "undated"
        lines.append(f"- {source} ({no_date}): " + ", ".join(bits))
    return _clip_block("\n".join(lines), CAP_SOCIAL) if lines else ""


def groups(con, person_id: int, lang: str = "pt") -> str:
    """Shared group chats plus a dated sample of what the PERSON wrote in them, explicitly
    marked 'em grupo' / 'in group' so it is never mistaken for one-on-one conversation."""
    if not (_has(con, "chat_threads") and _has(con, "chat_members") and _has(con, "person_identities")):
        return ""
    rows = con.execute(
        "SELECT t.id, t.source, t.title,"
        " (SELECT MIN(ts) FROM chat_messages WHERE thread_id = t.id),"
        " (SELECT MAX(ts) FROM chat_messages WHERE thread_id = t.id)"
        " FROM person_identities pi JOIN chat_members cm ON cm.identity_id = pi.identity_id"
        " JOIN chat_threads t ON t.id = cm.thread_id AND t.is_group = 1 WHERE pi.person_id = ?"
        " GROUP BY t.id ORDER BY 5 DESC",
        (person_id,),
    ).fetchall()
    if not rows:
        return ""

    said = interactions.said_sql(con)
    # Messages written specifically by this person (via an identity owned solely by them) inside shared groups.
    written_rows = con.execute(
        f"""SELECT t.source, t.title, m.ts, {said} AS said
           FROM chat_messages m
           JOIN chat_threads t ON t.id = m.thread_id AND t.is_group = 1
           JOIN person_identities pi ON pi.identity_id = m.sender_id AND pi.person_id = ?
           WHERE m.from_me = 0 AND said IS NOT NULL AND TRIM(said) != ''
             AND (SELECT COUNT(DISTINCT person_id) FROM person_identities WHERE identity_id = m.sender_id) = 1
           ORDER BY m.ts ASC, m.id ASC""",
        (person_id,),
    ).fetchall() if _has(con, "chat_messages") else []

    def _span(first: int | None, last: int | None) -> str:
        fy, ly = _year(first), _year(last)
        if first and last and fy != ly:
            return f"{fy}–{ly}"
        return (f"até {ly}" if lang == "pt" else f"until {ly}")

    if lang == "pt":
        named = [f"'{title}' ({source}, {_span(first, last)})" for _tid, source, title, first, last in rows if title][:10]
        head = f"{len(rows)} grupo(s) de conversa em comum" + (": " + "; ".join(named) if named else "")
    else:
        named = [f"'{title}' ({source}, {_span(first, last)})" for _tid, source, title, first, last in rows if title][:10]
        head = f"{len(rows)} shared group chat(s)" + (": " + "; ".join(named) if named else "")

    if not written_rows:
        return _clip_block(head, CAP_GROUPS)

    formatted_items: list[tuple[int, str]] = []
    for source, title, ts, text in written_rows:
        clean = " ".join(text.split())
        if len(clean) > 260:
            clean = clean[:259] + "…"
        day_lbl = _day(ts) or "????-??-??"
        gname = f" '{title}'" if title else ""
        if lang == "pt":
            line = f"- [{day_lbl} em grupo{gname} ({source})] {markers.CONTACT}: {clean}"
        else:
            line = f"- [{day_lbl} in group{gname} ({source})] {markers.CONTACT}: {clean}"
        formatted_items.append((ts or 0, line))

    sampled = classify.sample(formatted_items, max_snippets=10)
    if lang == "pt":
        sample_head = (
            f"Mensagens que {markers.CONTACT} escreveu em grupo "
            f"({len(written_rows)} no total; ditas ao grupo, nunca em conversa a dois):"
        )
    else:
        sample_head = (
            f"Messages {markers.CONTACT} wrote in group chats "
            f"({len(written_rows)} total; addressed to the group, never one-on-one):"
        )
    return _clip_block(head + "\n" + sample_head + "\n" + "\n".join(sampled), CAP_GROUPS)


def _owner_facts(lang: str) -> str:
    return owner.facts() if lang == "pt" else owner.facts(lang=lang)


def build_prompt(
    con,
    person_id: int,
    about: str | None = None,
    lang: str = "pt",
    *,
    notes: str | None = None,
    prepared: story_notes.PreparedPerson | None = None,
    note_model: str | None = None,
) -> tuple[str, str, set[str], str]:
    """-> (prompt body, name, guarded roles the input supports, last contact day).
    Pure read-only prompt construction: never invokes a language model."""
    out_lang, _ = output_language(lang)
    name, uid = con.execute("SELECT name, uid FROM people WHERE id = ?", (person_id,)).fetchone()
    name = name or ("o contato" if out_lang == "pt" else "the contact")
    about = _owner_facts(out_lang) if about is None else about
    said_text, tags_text, supported = roles(con, person_id, lang=out_lang)
    close = con.execute(
        "SELECT today, peak, peak_from, peak_to, first_day, last_day, days FROM closeness WHERE person_id = ?",
        (person_id,),
    ).fetchone() if _has(con, "closeness") else None

    cards_text = cards(con, person_id, lang=out_lang)
    bio_text = public_bio(con, person_id, uid, lang=out_lang)
    circles_text = person_circles(con, person_id, uid, lang=out_lang)
    relations_text = people_and_relations(con, person_id, lang=out_lang)
    timeline_text = timeline(con, person_id, lang=out_lang)
    resumptions_text = resumptions(con, person_id, lang=out_lang)
    social_text = social(con, person_id, lang=out_lang)
    groups_text = groups(con, person_id, lang=out_lang)
    subjects = topics.topics_of(con, uid, 6)

    prep = prepared if prepared is not None else story_notes.prepare_person(con, person_id)
    first_conv = "\n".join(prep.first_conversation)
    if first_conv:
        first_conv = _clip_block(first_conv, CAP_FIRST_CONV)

    used_notes = notes
    if used_notes is None:
        used_notes = story_notes.cached_notes(
            con, prep, model=note_model or settings.get("story_reader_model") or MODEL, lang=out_lang,
        )

    n_years = max(1, len(timeline_text.splitlines())) if timeline_text else 1
    richness_chars = prep.raw_chars + len(groups_text) + len(bio_text) + len(social_text)
    (ask_min, ask_max), _bounds, para_phrase = length_spec(richness_chars, n_years, lang=out_lang)

    sections = []
    if out_lang == "pt":
        if about:
            sections.append(about + f"\n(Nas notas e trechos abaixo você aparece como {markers.ME}.)")
        sections.append(f"O CONTATO: {name} (nas notas e trechos aparece como {markers.CONTACT})")
        sections.append("O QUE VOCÊ MESMO DISSE SOBRE ESTA PESSOA (verdade; prevalece sobre todo o resto):\n"
                        + (said_text or "- nada"))
        if cards_text:
            sections.append("FICHAS DE AGENDA E REDES:\n" + cards_text)
        if bio_text:
            sections.append("BIO E PERFIS PÚBLICOS:\n" + bio_text)
        if tags_text:
            sections.append("PAPÉIS ESTIMADOS POR UM CLASSIFICADOR AUTOMÁTICO (palpites que podem estar errados):\n" + tags_text)
        if circles_text:
            sections.append("CÍRCULOS DE CONVIVÊNCIA:\n" + circles_text)
        if relations_text:
            sections.append("PESSOAS EM COMUM E RELAÇÕES:\n" + relations_text)
        if close:
            today_sc, peak, peak_from, peak_to, first_day, last_day, days = close
            sections.append(
                f"CONTATO AO LONGO DO TEMPO (medido pelo volume de mensagens): primeiro contato em {first_day}; "
                f"último contato em {last_day}; {days} dias com alguma troca. Fase de mais contato: de {peak_from} a {peak_to} "
                f"(contato {_level(peak, 'pt')}). Contato hoje: {_level(today_sc, 'pt')}.")
        if resumptions_text:
            sections.append("RETOMADAS DEPOIS DE LONGO SILÊNCIO (1 ano ou mais sem contato):\n" + resumptions_text)
        if timeline_text:
            sections.append("MENSAGENS POR ANO:\n" + timeline_text)
        if social_text:
            sections.append("REDES SOCIAIS (sinais não automáticos):\n" + social_text)
        if subjects:
            sections.append("ASSUNTOS MAIS FREQUENTES NAS CONVERSAS (agrupamento automático): "
                            + ", ".join(f"{subj['label']} ({100 * subj['share']:.0f}%)" for subj in subjects if subj["label"]))
        if groups_text:
            sections.append("GRUPOS EM COMUM (tudo aqui foi dito em grupo para várias pessoas, nunca em conversa a dois):\n" + groups_text)
        if first_conv:
            sections.append(f"PRIMEIRA CONVERSA REGISTRADA ({markers.ME} = você; {markers.CONTACT} = {name}):\n" + first_conv)
        if used_notes is not None:
            if used_notes:
                sections.append(f"NOTAS DA CORRESPONDÊNCIA COMPLETA ({markers.ME} = você; {markers.CONTACT} = {name}):\n" + used_notes)
            elif not groups_text and not social_text:
                sections.append("NOTAS DA CORRESPONDÊNCIA COMPLETA:\n- nenhuma mensagem individual registrada")
        else:
            passages, _found = evidence.gather(con, person_id)
            if len(passages) > MAX_EVIDENCE:
                passages = passages[:MAX_EVIDENCE] + "\n[…]"
            sections.append(f"TRECHOS DA CORRESPONDÊNCIA ({markers.ME} = você; {markers.CONTACT} = {name}):\n" + passages)
        sections.append(INSTRUCTIONS.format(name=name, min_words=ask_min, max_words=ask_max, paragraphs=para_phrase))
    else:
        if about:
            sections.append(about + f"\n(In the notes and excerpts below, you appear as {markers.ME}.)")
        sections.append(f"THE CONTACT: {name} (appears as {markers.CONTACT} in the notes and excerpts)")
        sections.append("WHAT YOU YOURSELF SAID ABOUT THIS PERSON (truth; overrides everything else):\n"
                        + (said_text or "- nothing"))
        if cards_text:
            sections.append("ADDRESS BOOK AND SOCIAL CARDS:\n" + cards_text)
        if bio_text:
            sections.append("PUBLIC BIO AND PROFILES:\n" + bio_text)
        if tags_text:
            sections.append("ROLES ESTIMATED BY AN AUTOMATIC CLASSIFIER (guesses that may be wrong):\n" + tags_text)
        if circles_text:
            sections.append("SOCIAL CIRCLES:\n" + circles_text)
        if relations_text:
            sections.append("PEOPLE IN COMMON AND RELATIONS:\n" + relations_text)
        if close:
            today_sc, peak, peak_from, peak_to, first_day, last_day, days = close
            sections.append(
                f"CONTACT OVER TIME (measured by message volume): first contact on {first_day}; "
                f"last contact on {last_day}; {days} days with some exchange. Peak contact period: from {peak_from} to {peak_to} "
                f"({_level(peak, out_lang)} contact). Contact today: {_level(today_sc, out_lang)}.")
        if resumptions_text:
            sections.append("RESUMPTIONS AFTER LONG SILENCE (1 year or more without contact):\n" + resumptions_text)
        if timeline_text:
            sections.append("MESSAGES BY YEAR:\n" + timeline_text)
        if social_text:
            sections.append("SOCIAL NETWORKS (non-automated signals):\n" + social_text)
        if subjects:
            sections.append("MOST FREQUENT TOPICS IN CONVERSATIONS (automatic grouping): "
                            + ", ".join(f"{subj['label']} ({100 * subj['share']:.0f}%)" for subj in subjects if subj["label"]))
        if groups_text:
            sections.append("SHARED GROUPS (everything here was written in a group to multiple people, never in one-on-one conversation):\n" + groups_text)
        if first_conv:
            sections.append(f"FIRST RECORDED CONVERSATION ({markers.ME} = you; {markers.CONTACT} = {name}):\n" + first_conv)
        if used_notes is not None:
            if used_notes:
                sections.append(f"NOTES FROM THE FULL CORRESPONDENCE ({markers.ME} = you; {markers.CONTACT} = {name}):\n" + used_notes)
            elif not groups_text and not social_text:
                sections.append("NOTES FROM THE FULL CORRESPONDENCE:\n- no one-on-one messages recorded")
        else:
            passages, _found = evidence.gather(con, person_id)
            if len(passages) > MAX_EVIDENCE:
                passages = passages[:MAX_EVIDENCE] + "\n[…]"
            sections.append(f"CORRESPONDENCE EXCERPTS ({markers.ME} = you; {markers.CONTACT} = {name}):\n" + passages)
        sections.append(INSTRUCTIONS_BY_LANG[out_lang].format(
            name=name, min_words=ask_min, max_words=ask_max, paragraphs=para_phrase,
        ))
    return "\n\n".join(sections), name, supported, close[5] if close else ""


# ---------------------------------------------------------------- checks & verification


def unsupported(text: str, supported: set[str], lang: str = "pt") -> list[str]:
    """Kinship, romance or partnership asserted without support (a hedged or
    negated sentence does not count)."""
    eff, _ = output_language(lang)
    doubt = DOUBT_BY_LANG[eff]
    claims = CLAIMS_BY_LANG[eff]
    prefix = _OWNED_PREFIX[eff]
    of_words = _OF_BY_LANG[eff]
    found = []
    for sentence in re.split(r"(?<=[.!?;])\s+|\n+", text.lower()):
        if not sentence.strip() or doubt.search(sentence):
            continue
        for tag, (nouns, pair) in claims.items():
            if tag in supported or tag in found:
                continue
            owned = re.finditer(rf"{prefix}(?:{nouns})\b", sentence)
            if pair.search(sentence) or any(not m.group(1) or m.group(1).strip() not in of_words for m in owned):
                found.append(tag)
    return found


def problems(
    text: str,
    supported: set[str],
    lang: str = "pt",
    *,
    bounds: tuple[int, int] | None = None,
    input_data: str | None = None,
    check_length: bool = True,
) -> list[str]:
    words = len(text.split())
    out = [f"sem_prova:{tag}" for tag in unsupported(text, supported, lang=lang)]
    if input_data:
        out.extend(f"data_sem_apoio:{d}" for d in unbacked_dates(text, input_data)[:4])
    if check_length:
        lo, hi = bounds if bounds is not None else (MIN_WORDS, MAX_WORDS)
        if words < lo:
            out.append(f"curto:{words}")
        elif words > hi:
            out.append(f"longo:{words}")
    return out


FIX = {
    "sem_prova": "Você afirmou {what} sem prova nos dados. Retire essa afirmação ou diga que não está claro.",
    "data_sem_apoio": "Você citou a data ou ano {what}, que não aparece nos dados. Use apenas datas e anos presentes nos dados, ou retire.",
    "curto": "O texto ficou curto demais ({n} palavras); escreva entre {min_words} e {max_words} palavras, só com o que os dados mostram.",
    "longo": "O texto ficou longo demais ({n} palavras); reduza para no máximo {max_words} palavras.",
}
FIX_EN = {
    "sem_prova": "You claimed {what} without proof in the data. Remove that claim or state that it is unclear.",
    "data_sem_apoio": "You mentioned the date or year {what}, which does not appear in the data. Use only dates and years present in the data, or remove it.",
    "curto": "The text is too short ({n} words); write between {min_words} and {max_words} words, using only what the data shows.",
    "longo": "The text is too long ({n} words); shorten it to at most {max_words} words.",
}
FIX_BY_LANG: dict[str, dict[str, str]] = {"pt": FIX, "en": FIX_EN, "it": FIX_EN, "es": FIX_EN}

CLAIM_WORDS = {"familia": "parentesco entre você e o contato", "romance": "um relacionamento amoroso entre vocês",
               "socio": "uma sociedade entre vocês"}
CLAIM_WORDS_EN = {"familia": "kinship between you and the contact", "romance": "a romantic relationship between you two",
                  "socio": "a business partnership between you two"}
CLAIM_WORDS_BY_LANG: dict[str, dict[str, str]] = {
    "pt": CLAIM_WORDS, "en": CLAIM_WORDS_EN, "it": CLAIM_WORDS_EN, "es": CLAIM_WORDS_EN,
}
RETRY_SUFFIX_BY_LANG: dict[str, str] = {
    "pt": " Responda só com o texto corrigido.",
    "en": " Reply only with the corrected text.",
    "it": " Reply only with the corrected text, in Italian.",
    "es": " Reply only with the corrected text, in Spanish.",
}


def _split_paragraphs(raw: str) -> list[str]:
    """Split prose into paragraphs, preserving blank-line breaks (and multi-sentence single-newline paragraphs)."""
    stripped = raw.strip()
    if not stripped:
        return []
    if re.search(r"\n\s*\n", stripped):
        return [p for p in re.split(r"\n\s*\n+", stripped) if p.strip()]
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    if len(lines) > 1 and all(len(ln) >= 60 and ln[-1] in ".!?\"”" for ln in lines):
        return lines
    return [stripped]


def _clean(text: str, lang: str = "pt") -> str:
    """Clean markdown headings/bold and strip empty-doubt filler while preserving paragraphs."""
    text = re.sub(r"^\s*#+.*$", "", text, flags=re.M)          # stray headings
    text = text.replace("**", "")
    eff, _ = output_language(lang)
    empty_doubt = EMPTY_DOUBT_BY_LANG[eff]
    keep_fact = KEEP_FACT_BY_LANG.get(eff, KEEP_FACT)
    cleaned_paras: list[str] = []
    for raw_para in _split_paragraphs(text):
        flat_para = " ".join(raw_para.split())
        if not flat_para:
            continue
        sentences = re.split(r"(?<=[.!?])\s+", flat_para)
        kept = [x.strip() for x in sentences if x.strip() and (not empty_doubt.search(x.strip()) or keep_fact.search(x))]
        if kept:
            cleaned_paras.append(" ".join(kept))
    return "\n\n".join(cleaned_paras)


def verify_sentences(
    text: str,
    input_data: str,
    *,
    reader: str | None = None,
    ask=None,
    check_with_model: bool = True,
) -> tuple[str, int, int]:
    """Check every sentence of `text` against `input_data`:
    1) deterministically drop sentences citing dates/years absent from `input_data`;
    2) when `check_with_model` is True, ask `reader` via `evaluate.noul` (`ask`) whether each
       remaining sentence is backed by `input_data`, removing any sentence with `p < 0.3`.
    Returns `(verified_text, dropped_count, total_sentences)`. Raises `EmptyResponse` if empty."""
    data = strip_instructions(input_data or "")
    paras = _split_paragraphs(text)
    para_sents = [[s.strip() for s in re.split(r"(?<=[.!?])\s+", p.strip()) if s.strip()] for p in paras]
    para_sents = [sents for sents in para_sents if sents]
    total = sum(len(sents) for sents in para_sents)
    if total == 0:
        raise ollama.EmptyResponse("história vazia")
    if not data.strip():
        return "\n\n".join(" ".join(sents) for sents in para_sents), 0, total

    noul_fn = ask or evaluate.noul
    r_model = reader or reader_model()
    kept_paras: list[str] = []
    dropped = 0
    for sents in para_sents:
        kept_sents: list[str] = []
        for s in sents:
            if unbacked_dates(s, data):
                dropped += 1
                continue
            if check_with_model:
                p = noul_fn(r_model, data, VERIFY_QUESTION.format(sentence=s), CTX, system=VERIFY_SYSTEM)
                if p < VERIFY_MIN_P:
                    dropped += 1
                    continue
            kept_sents.append(s)
        if kept_sents:
            kept_paras.append(" ".join(kept_sents))
    if not kept_paras:
        raise ollama.EmptyResponse("nenhuma frase apoiada nos dados")
    return "\n\n".join(kept_paras), dropped, total


def write(
    model: str,
    prompt: str,
    supported: set[str],
    lang: str = "pt",
    *,
    bounds: tuple[int, int] | None = None,
    verify_context: str | None = None,
    reader: str | None = None,
    chat=None,
    ask=None,
) -> tuple[str, list[str]]:
    """-> `(story_text, remaining_flags)`. Runs writer, retries at most once on guarded-claim,
    date, or length violations, and (when `verify_context` is given) verifies each sentence."""
    ollama.check_local(model)
    out_lang, _ = output_language(lang)
    chat_fn = chat or topics.chat

    parsed_range = _bounds_from_prompt(prompt)
    if bounds is not None:
        eff_bounds = bounds
        ask_min, ask_max = parsed_range[0] if parsed_range else bounds
    elif parsed_range is not None:
        (ask_min, ask_max), eff_bounds = parsed_range
    else:
        eff_bounds = (MIN_WORDS, MAX_WORDS)
        ask_min, ask_max = 120, 220

    input_for_dates = strip_instructions(verify_context or (prompt if parsed_range else ""))
    max_tokens = 1100 if ask_max > 280 else 750
    messages = [{"role": "system", "content": SYSTEM_BY_LANG[out_lang]}, {"role": "user", "content": prompt}]
    text = _clean(chat_fn(model, messages, num_predict=max_tokens, num_ctx=CTX), lang=out_lang)
    if not text.strip():
        raise ollama.EmptyResponse("história vazia")
    found = problems(text, supported, lang=out_lang, bounds=eff_bounds, input_data=input_for_dates or None)
    if found:
        fix = FIX_BY_LANG[out_lang]
        claim_words = CLAIM_WORDS_BY_LANG[out_lang]
        asks = []
        for item in found:
            kind, _, detail = item.partition(":")
            asks.append(fix[kind].format(
                what=claim_words.get(detail, detail), n=detail,
                min_words=ask_min, max_words=ask_max,
            ))
        messages += [{"role": "assistant", "content": text},
                     {"role": "user", "content": " ".join(asks) + RETRY_SUFFIX_BY_LANG[out_lang]}]
        text = _clean(chat_fn(model, messages, num_predict=max_tokens, num_ctx=CTX), lang=out_lang)
        if not text.strip():
            raise ollama.EmptyResponse("história vazia")

    if verify_context is not None:
        text, dropped, total = verify_sentences(
            text, verify_context, reader=reader or model, ask=ask, check_with_model=True,
        )
        found = problems(text, supported, lang=out_lang, check_length=False)
        if total > 0 and dropped * 3 > total:
            found.append("pouco_apoio")
    else:
        if input_for_dates:
            text, _d, _t = verify_sentences(text, input_for_dates, check_with_model=False)
        found = problems(text, supported, lang=out_lang, bounds=eff_bounds)
    return text, found


_ORIG_WRITE = write


# ---------------------------------------------------------------- freshness & status (no model calls)


def input_hash(model: str, prompt: str, last_day: str, today: str, lang: str = "pt") -> str:
    """Deterministic digest of `(VERSION, model, still_key(last_day, today), prompt)` (plus
    `lang` when non-Portuguese)."""
    still = tags.still_key(last_day or None, today)
    payload = f"{VERSION}|{model}|{still}|{prompt}"
    if lang != "pt":
        payload += f"\nlang:{lang}"
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def _steady(circles_text: str, bio_text: str) -> tuple[str, str]:
    """The two sections without what moves on every update though nothing happened (a circle's
    size, the day a profile was read), for the freshness hash."""
    return (re.sub(r", \d+ (?:pessoas|people)\)", ")", circles_text),
            re.sub(r", (?:lido em|read on) [\d-]+|(?<=[a-z]) \(\d{4}[\d-]*\)(?=:)", "", bio_text))


def freshness_state(con, person_id: int, *, model: str, today: str, about: str = "",
                    lang: str = "pt") -> tuple[str, int, str]:
    """`(core_hash, written_chars, last_day)`, in a few milliseconds: no model, and no message
    is read. `core_hash` moves with `still_key`, roles, notes, kinship and relations the owner
    stated, names, merges and splits, cards, public bio, circles, silences and the closeness
    band. `written_chars` is all that was written one to one: under `RELEVANT_NEW_CHARS` more
    of it, routine messages leave the story alone. The caller runs `interactions.ensure` once."""
    out_lang, _ = output_language(lang)
    row = con.execute("SELECT name, uid FROM people WHERE id = ?", (person_id,)).fetchone()
    name, uid = (row[0] or "", row[1] or "") if row else ("", "")
    ident_ids = [r[0] for r in con.execute(
        "SELECT identity_id FROM person_identities WHERE person_id = ? ORDER BY identity_id", (person_id,)
    )] if _has(con, "person_identities") else []
    said_text, tags_text, _supported = roles(con, person_id, lang=out_lang)
    circles_text, bio_text = _steady(person_circles(con, person_id, uid, lang=out_lang),
                                     public_bio(con, person_id, uid, lang=out_lang))
    stated = con.execute(
        "SELECT ident_a, ident_b, relation, holder FROM owner_relations"
        " WHERE ident_a IN (SELECT value FROM json_each(:ids)) OR ident_b IN (SELECT value FROM json_each(:ids))"
        " ORDER BY 1, 2", {"ids": json.dumps(ident_ids)}).fetchall() if _has(con, "owner_relations") else []
    close = con.execute(
        "SELECT today, peak, peak_from, peak_to, first_day, last_day FROM closeness WHERE person_id = ?",
        (person_id,),
    ).fetchone() if _has(con, "closeness") else None
    last_day = (close[5] if close else "") or ""
    close_band = (
        f"{close[4]}|{close[2]}|{close[3]}|{_level(close[1], out_lang)}|{_level(close[0], out_lang)}"
        if close else ""
    )
    core_payload = "\n--\n".join([
        f"v:{VERSION}",
        f"m:{model}",
        f"still:{tags.still_key(last_day or None, today)}",
        f"name:{name}",
        f"ids:{','.join(str(i) for i in ident_ids)}",
        f"about:{about}",
        f"said:{said_text}",
        f"tags:{tags_text}",
        f"cards:{cards(con, person_id, lang=out_lang)}",
        f"bio:{bio_text}",
        f"circles:{circles_text}",
        f"rels:{stated}",
        f"resump:{resumptions(con, person_id, lang=out_lang, ready=True)}",
        f"close:{close_band}",
    ])
    if out_lang != "pt":
        core_payload += f"\nlang:{out_lang}"
    written = con.execute("SELECT COALESCE(SUM(chars), 0) FROM interactions WHERE person_id = ?", (person_id,)).fetchone()[0]
    return hashlib.sha256(core_payload.encode()).hexdigest()[:16], written, last_day


def format_freshness_token(core_hash: str, written_chars: int) -> str:
    return f"{core_hash}/{written_chars}"


def is_story_fresh(stored_token: str | None, core_hash: str, written_chars: int) -> bool:
    """True when `stored_token` has the same `core_hash` and less than `RELEVANT_NEW_CHARS` was
    written since."""
    core, _, before = (stored_token or "").partition("/")
    return core == core_hash and before.isdigit() and abs(written_chars - int(before)) < RELEVANT_NEW_CHARS


def _person_only_sql(con) -> str:
    cols = {r[1] for r in con.execute("PRAGMA table_info(people)")}
    return f"p.is_me = 0 AND {kinds.PERSON_ONLY}" if "kind" in cols else "p.is_me = 0"


def _stored_stories_by_live_uid(con) -> dict[str, tuple[str, str, list, str]]:
    """Map live person `uid` -> `(input_hash, text, flags_list, lang)`, following `uid_alias`
    when a merge retired an older `uid` whose story still sits under `old_uid`."""
    if not _has(con, "person_story"):
        return {}
    cols = {r[1] for r in con.execute("PRAGMA table_info(person_story)")}
    lang_sel = "lang" if "lang" in cols else "'pt'"
    flags_sel = "flags" if "flags" in cols else "'[]'"
    created_sel = "COALESCE(created_at, 0)" if "created_at" in cols else "0"
    raw = {
        u: (h or "", txt or "", json.loads(fl or "[]") if fl else [], (lg or "pt"), ts)
        for u, h, txt, fl, lg, ts in con.execute(
            f"SELECT uid, input_hash, text, {flags_sel}, {lang_sel}, {created_sel} FROM person_story"
        )
    }
    if not raw:
        return {}
    out: dict[str, tuple[str, str, list, str]] = {}
    live_uids = {u for (u,) in con.execute("SELECT uid FROM people WHERE is_me = 0")} if _has(con, "people") else set()
    for u in live_uids:
        if u in raw:
            h, txt, fl, lg, _ = raw[u]
            out[u] = (h, txt, fl, lg)
    if _has(con, "uid_alias"):
        for old_u, new_u in con.execute("SELECT old_uid, uid FROM uid_alias ORDER BY old_uid"):
            if new_u in live_uids and new_u not in out and old_u in raw:
                h, txt, fl, lg, _ = raw[old_u]
                out[new_u] = ("", txt, fl, lg)  # absorbed from merge: mark outdated so combined story is written
    return out


def story_status(
    con,
    *,
    limit: int | None = None,
    model: str | None = None,
    today: str | None = None,
) -> dict[str, object]:
    """Count written, up-to-date, outdated, and missing stories WITHOUT calling any model."""
    lim = default_limit(limit)
    w_model = writer_model(model)
    r_model = reader_model()
    today_iso = today or date.today().isoformat()
    if not (_has(con, "people") and _has(con, "closeness")):
        return {
            "target": 0, "written": 0, "current": 0, "outdated": 0, "missing": 0,
            "model": w_model, "reader_model": r_model,
        }
    person_where = _person_only_sql(con)
    top = con.execute(
        f"SELECT c.person_id, p.uid FROM closeness c JOIN people p ON p.id = c.person_id"
        f" WHERE {person_where} ORDER BY MAX(c.today, c.peak * 0.6) DESC LIMIT ?",
        (lim,),
    ).fetchall()
    known = _stored_stories_by_live_uid(con)
    top_uids = {u for _, u in top}
    missing = sum(1 for _, u in top if u not in known)

    pid_by_uid = dict(con.execute(
        f"SELECT p.uid, p.id FROM people p WHERE {person_where} AND p.uid IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(known)),),
    ).fetchall()) if known else {}

    interactions.ensure(con)
    abouts: dict[str, str] = {}
    current = outdated = 0
    outdated_uids: list[str] = []
    # Check top-ranked people with stories first, then anyone else who already has a story.
    ordered_uids = [u for _, u in top if u in pid_by_uid] + [u for u in sorted(pid_by_uid) if u not in top_uids]
    for uid in ordered_uids:
        pid = pid_by_uid[uid]
        stored_hash, _txt, _flags, row_lang = known[uid]
        p_lang = row_lang if has_safety_filters(row_lang) else "pt"
        if p_lang not in abouts:
            abouts[p_lang] = _owner_facts(p_lang)
        core, written_chars, _last = freshness_state(
            con, pid, model=w_model, today=today_iso, about=abouts[p_lang], lang=p_lang,
        )
        if is_story_fresh(stored_hash, core, written_chars):
            current += 1
        else:
            outdated += 1
            outdated_uids.append(uid)

    return {
        "target": len(top),
        "written": len(pid_by_uid),
        "current": current,
        "outdated": outdated,
        "missing": missing,
        "outdated_uids": outdated_uids,
        "model": w_model,
        "reader_model": r_model,
    }


def print_status(limit: int | None = None, model: str | None = None, today: str | None = None) -> dict[str, object]:
    """Print aggregate story freshness counts without calling any model or printing names."""
    con = db.connect()
    try:
        st = story_status(con, limit=limit, model=model, today=today)
    finally:
        con.close()
    print(t(
        "Histórias: {written} escritas ({current} em dia, {outdated} atrasadas) · "
        "{missing} sem história nas {target} do topo · leitor {reader}, escritor {writer}.",
        written=i18n.fmt_num(int(st["written"])),
        current=i18n.fmt_num(int(st["current"])),
        outdated=i18n.fmt_num(int(st["outdated"])),
        missing=i18n.fmt_num(int(st["missing"])),
        target=i18n.fmt_num(int(st["target"])),
        reader=st["reader_model"],
        writer=st["model"],
    ))
    return st


# ---------------------------------------------------------------- main batch runner


def _call_writer(write_fn, w_model: str, full_prompt: str, supported: set[str], p_lang: str,
                 *, bounds: tuple[int, int], r_model: str, chat=None, ask=None) -> tuple[str, list[str]]:
    """Invoke `write` (or a simpler test monkeypatch on `story.write` lacking keyword extras)."""
    if write_fn is _ORIG_WRITE:
        return write_fn(
            w_model, full_prompt, supported, lang=p_lang,
            bounds=bounds, verify_context=full_prompt, reader=r_model, chat=chat, ask=ask,
        )
    params = inspect.signature(write_fn).parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kw: dict[str, object] = {}
    if p_lang != "pt" or "lang" in params or accepts_var_kw:
        if p_lang != "pt":
            kw["lang"] = p_lang
    for k, v in (("bounds", bounds), ("verify_context", full_prompt), ("reader", r_model), ("chat", chat), ("ask", ask)):
        if k in params or accepts_var_kw:
            kw[k] = v
    return write_fn(w_model, full_prompt, supported, **kw)


SECONDS_EACH = 100       # reading a correspondence and writing about it, before this computer was measured


def seconds_each(con) -> float:
    """How long one story takes here: measured by the last run that wrote a few, else a guess."""
    try:
        return max(1.0, float(db.get_meta(con, "story_seconds")))
    except (TypeError, ValueError):
        return float(SECONDS_EACH)


def write_stories(
    limit: int | None = None,
    model: str | None = None,
    today: str | None = None,
    uids: list[str] | None = None,
    lang: str | None = None,
    *,
    reader: str | None = None,
    outdated_only: bool = False,
    chat=None,
    ask=None,
) -> dict[str, int]:
    """Write or refresh stories for the top `limit` (default `story_people`) and anyone who
    already has a story. With `outdated_only=True`, only existing stories that went out of date
    are redone. With `uids`, only those people are processed. An existing story is never erased
    before the new verified story is ready."""
    con = db.connect()
    ensure_schema(con)
    story_notes.ensure_schema(con)
    lim = default_limit(limit)
    w_model = writer_model(model)
    r_model = reader_model(model if (reader is None and model is not None) else reader)
    today_iso = today or date.today().isoformat()
    out_lang, fallback_from = output_language(lang)
    if fallback_from:
        print(i18n.render(fallback_notice(fallback_from, out_lang)), flush=True)

    person_where = _person_only_sql(con)
    known = _stored_stories_by_live_uid(con)

    if uids is not None:
        rows = [con.execute("SELECT id, uid FROM people WHERE uid = ? AND is_me = 0", (u,)).fetchone() for u in uids]
        top, lim = [r for r in rows if r], 0
        more: list[tuple[int, str]] = []
    elif outdated_only:
        st = story_status(con, limit=lim, model=w_model, today=today_iso)
        stale_uids = list(st["outdated_uids"])
        top = [
            row for u in stale_uids
            if (row := con.execute("SELECT id, uid FROM people WHERE uid = ? AND is_me = 0", (u,)).fetchone())
        ]
        more = []
    else:
        top = con.execute(
            f"SELECT c.person_id, p.uid FROM closeness c JOIN people p ON p.id = c.person_id"
            f" WHERE {person_where} ORDER BY MAX(c.today, c.peak * 0.6) DESC LIMIT ?",
            (lim,),
        ).fetchall() if _has(con, "closeness") else []
        seen = {u for _, u in top}
        more = [
            (pid, u) for pid, u in con.execute(
                f"SELECT p.id, p.uid FROM people p WHERE {person_where} ORDER BY p.id"
            )
            if u in known and u not in seen
        ]

    people = top + more
    abouts: dict[str, str] = {}
    model_desc = w_model if w_model == r_model else f"{r_model} -> {w_model}"
    if outdated_only:
        print(tn(
            len(people),
            "{n} história atrasada para refazer, modelo {model}.",
            "{n} histórias atrasadas para refazer, modelo {model}.",
            model=model_desc,
        ), flush=True)
    elif more:
        print(tn(
            len(people),
            "{n} pessoa ({top} mais presente hoje ou no auge e {more} que já tinham história), modelo {model}.",
            "{n} pessoas (as {top} mais presentes hoje ou no auge e {more} que já tinham história), modelo {model}.",
            top=i18n.fmt_num(len(top)), more=i18n.fmt_num(len(more)), model=model_desc,
        ), flush=True)
    else:
        print(tn(
            len(people),
            "{n} pessoa ({top} mais presente hoje ou no auge), modelo {model}.",
            "{n} pessoas (as {top} mais presentes hoje ou no auge), modelo {model}.",
            top=i18n.fmt_num(len(top)), model=model_desc,
        ), flush=True)

    interactions.ensure(con)
    started = time.monotonic()
    done = skipped = failed = flagged = words = rechecked = capped_people = 0
    spent = 0.0
    active_note_hashes: set[str] = set()
    active_langs: set[str] = set()
    custom_writer = write is not _ORIG_WRITE

    with ollama.logged_step("story", con, lazy=True):
        for _, uid in people:
            row = con.execute("SELECT id FROM people WHERE uid = ?", (uid,)).fetchone()
            if row is None:
                from . import people as people_mod

                live = people_mod.live_uid(con, uid)
                row = con.execute("SELECT id FROM people WHERE uid = ?", (live,)).fetchone() if live else None
                if row is None:
                    continue
                uid = live
            person_id = row[0]

            p_lang = out_lang
            if lang is None and uid in known and has_safety_filters(known[uid][3]):
                p_lang = known[uid][3]
            active_langs.add(p_lang)
            if p_lang not in abouts:
                abouts[p_lang] = _owner_facts(p_lang)

            core, written_chars, _last = freshness_state(
                con, person_id, model=w_model, today=today_iso, about=abouts[p_lang], lang=p_lang,
            )
            token = format_freshness_token(core, written_chars)

            if uid in known and (lang is None or known[uid][3] == p_lang) and is_story_fresh(known[uid][0], core, written_chars):
                # Re-verify guarded claims against current roles/support without calling any model.
                _s_txt, _t_txt, supported = roles(con, person_id, lang=known[uid][3])
                prior_flags = list(known[uid][2])
                carry = [f for f in prior_flags if isinstance(f, str) and f.startswith("pouco_apoio")]
                found = problems(known[uid][1], supported, lang=known[uid][3], check_length=False) + carry
                if found != prior_flags:
                    con.execute("UPDATE person_story SET flags = ? WHERE uid = ?", (json.dumps(found), uid))
                    con.commit()
                    rechecked += 1
                skipped += 1
                continue

            began = time.monotonic()
            prep = story_notes.prepare_person(con, person_id, today=today_iso)
            if prep.capped:
                capped_people += 1
            active_note_hashes.update(b.digest(r_model, p_lang) for b in prep.blocks)

            ollama.mark_step_used()
            header = f"HOJE: {today_iso}\n\n" if p_lang == "pt" else f"TODAY: {today_iso}\n\n"
            try:
                if custom_writer and chat is None:
                    # A test replaced `story.write` directly: build prompt without calling Ollama for notes.
                    notes_text = story_notes.cached_notes(con, prep, model=r_model, lang=p_lang)
                else:
                    notes_text, prep, used_h = story_notes.read_person_notes(
                        con, person_id, model=r_model, lang=p_lang, today=today_iso, chat=chat, prepared=prep,
                    )
                    active_note_hashes.update(used_h)
                prompt, _name, supported, _last_day = build_prompt(
                    con, person_id, abouts[p_lang], lang=p_lang, notes=notes_text, prepared=prep, note_model=r_model,
                )
                parsed = _bounds_from_prompt(prompt)
                eff_bounds = parsed[1] if parsed else (MIN_WORDS, MAX_WORDS)
                text, found = _call_writer(
                    write, w_model, header + prompt, supported, p_lang,
                    bounds=eff_bounds, r_model=r_model, chat=chat, ask=ask,
                )
                if not text or not text.strip():
                    raise ollama.EmptyResponse("história vazia")
            except SystemExit:
                raise
            except Exception as exc:
                failed += 1
                if failed <= 3:
                    print("  " + t("falha ({error}); seguindo", error=type(exc).__name__), flush=True)
                continue

            con.execute(
                "INSERT OR REPLACE INTO person_story (uid, text, model, input_hash, created_at, flags, lang)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (uid, text, w_model, token, int(time.time()), json.dumps(found), p_lang),
            )
            # Clean up any retired alias row only AFTER the merged live uid has its new story stored.
            if _has(con, "uid_alias"):
                con.execute(
                    "DELETE FROM person_story WHERE uid IN (SELECT old_uid FROM uid_alias WHERE uid = ? AND old_uid != ?)",
                    (uid, uid),
                )
            done += 1
            spent += time.monotonic() - began
            if done >= 3:            # one or two say little: a single long correspondence would dominate
                db.set_meta(con, "story_seconds", round(spent / done, 1))
            con.commit()
            flagged += bool(found)
            words += len(text.split())
            if done % 10 == 0:
                rate = (time.monotonic() - started) / done
                left = (len(people) - done - skipped - failed) * rate / 3600
                print("  " + t("{done} feitas, {rate}s cada, faltam ~{left} h",
                               done=i18n.fmt_num(done), rate=i18n.fmt_num(rate), left=i18n.fmt_num(left, 1)),
                      flush=True)

    # Prune orphaned notes ONLY after a complete pass (not `uids`, not `outdated_only`, and zero failures).
    if uids is None and not outdated_only and failed == 0:
        from . import sheets

        all_pids = [pid for pid, _ in people]
        langs_by_pid = {
            pid: (known[u][3] if (lang is None and u in known and has_safety_filters(known[u][3])) else out_lang)
            for pid, u in people
        }
        active_note_hashes |= story_notes.active_hashes_for(
            con, all_pids, model=r_model, langs_by_pid=langs_by_pid, today=today_iso,
        )
        sheet_hashes, _ = sheets.active_hashes(
            con, model=r_model, out_lang=out_lang, known_stories=known, lang_forced=(lang is not None), today=today_iso,
        )
        active_note_hashes |= sheet_hashes
        story_notes.prune_orphans(con, active_note_hashes, langs=active_langs)

    if uids is None and (not outdated_only or done > 0):
        db.set_meta(con, "stories_built_at", int(time.time()))
        con.commit()
    con.close()

    took = time.monotonic() - started
    summary = [t("Pronto: {done} histórias, {skipped} já em dia, {failed} falhas, {mins} min.",
                 done=i18n.fmt_num(done), skipped=i18n.fmt_num(skipped),
                 failed=i18n.fmt_num(failed), mins=i18n.fmt_num(took / 60))]
    if done:
        summary.append(t("{rate}s cada; média de {words} palavras; {flagged} com alerta para revisar.",
                         rate=i18n.fmt_num(took / done), words=i18n.fmt_num(words / done),
                         flagged=i18n.fmt_num(flagged)))
    if capped_people:
        summary.append(tn(
            capped_people,
            "{n} pessoa passou do teto de correspondência e foi amostrada por ano.",
            "{n} pessoas passaram do teto de correspondência e foram amostradas por ano.",
        ))
    if rechecked:
        summary.append(tn(rechecked,
                          "{n} história já escrita teve os alertas revistos.",
                          "{n} histórias já escritas tiveram os alertas revistos."))
    print(" ".join(summary))
    return {"written": done, "current": skipped, "failed": failed}


# ---------------------------------------------------------------- reading & CLI


def story_of(con, uid: str, target_lang: str | None = None) -> dict | None:
    """The story as the dossier wants it."""
    if not _has(con, "person_story"):
        return None
    cols = {r[1] for r in con.execute("PRAGMA table_info(person_story)")}
    if "lang" in cols:
        row = con.execute(
            "SELECT text, model, created_at, flags, lang FROM person_story WHERE uid = ?", (uid,),
        ).fetchone()
    else:
        old = con.execute(
            "SELECT text, model, created_at, flags FROM person_story WHERE uid = ?", (uid,),
        ).fetchone()
        row = (*old, "pt") if old else None
    if not row:
        return None
    text, model, created, flags, row_lang = row
    updated = datetime.fromtimestamp(created, timezone.utc).date().isoformat() if created else None
    flag_list = json.loads(flags or "[]")
    low_support = any(isinstance(f, str) and f.split(":", 1)[0] == "pouco_apoio" for f in flag_list)
    status = status_for(row_lang or "pt", target_lang=target_lang)
    return {
        "text": text,
        "model": model,
        "updated": updated,
        "flags": flag_list,
        "low_support": low_support,
        **status,
    }


def print_stories(query: str | None = None, limit: int = 20) -> None:
    """Show the stories. Prints names and content: run it yourself."""
    from .identity import norm_name

    con = db.connect()
    ensure_schema(con)
    wanted = norm_name(query) if query else ""
    shown = 0
    for name, text, flags in con.execute(
        "SELECT p.name, s.text, s.flags FROM person_story s JOIN people p ON p.uid = s.uid"
        " JOIN closeness c ON c.person_id = p.id ORDER BY MAX(c.today, c.peak * 0.6) DESC"
    ):
        if wanted and wanted not in norm_name(name or ""):
            continue
        flag_list = json.loads(flags or "[]") if flags else []
        alert = "  " + t("[revisar: {flags}]", flags=", ".join(flag_list)) if flag_list else ""
        indented = "\n\n".join("  " + p for p in _split_paragraphs(text))
        print(f"\n{name}{alert}\n{indented}")
        shown += 1
        if shown >= limit:
            break
    con.close()


def register(sub) -> list[str]:
    p = sub.add_parser("story", help=t("escreve a história de cada relação com o modelo local (gemma)"))
    p.add_argument("--limit", type=int, default=None,
                   help=t("quantas pessoas do topo do ranking (padrão: 300); quem já tem história é sempre revisto"))
    p.add_argument("--model", default=None)
    p.add_argument("--leitor", default=None,
                   help=t("modelo local leitor das notas e conferência (padrão: preferência story_reader_model)"))
    p.add_argument("--atrasadas", action="store_true",
                   help=t("só refaz as histórias já escritas que ficaram atrasadas"))
    p.add_argument("--estado", action="store_true",
                   help=t("mostra quantas histórias estão em dia, atrasadas ou faltando, sem chamar modelo"))
    p.add_argument("--lang", default=None,
                   help=t("língua das histórias (padrão: a língua da interface)"))
    p.add_argument("--show", nargs="?", const="", default=None, metavar="NOME",
                   help=t("mostra as histórias já escritas (mostra nomes e conteúdo: rode você mesmo)"))
    return ["story"]


def run(args) -> None:
    if args.show is not None:
        print_stories(args.show or None)
    elif getattr(args, "estado", False):
        print_status(limit=args.limit, model=args.model)
    else:
        write_stories(
            limit=args.limit,
            model=args.model,
            reader=getattr(args, "leitor", None),
            outdated_only=bool(getattr(args, "atrasadas", False)),
            lang=getattr(args, "lang", None),
        )
