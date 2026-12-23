"""A short written story of each relationship, by a local model.

Decisions stay with yes/no questions (see `tags`); the generative model only
writes, and only from what it is handed: the owner's career, what the owner
said about the person, address-book facts, the roles the classifier found (as
probabilities, with whether they still hold), the contact timeline year by
year, the person's subjects, and dated passages from the whole correspondence
(see `evidence`).

Earlier generative attempts invented relations (a friend called partner, a
father called acquaintance, a past partner from long ago called
spouse). So the prompt puts the owner's word first (the roles every screen
shows, `tags.effective_roles`: once he has said who someone is, his roles are
the facts and no guess is shown), marks the classifier's roles as guesses with
their odds when he has not, gives every role a time, states today's
date next to the date of the last contact, and asks for "não está claro"
rather than a guess. After writing, a check looks for kinship, romance or
partnership claims that nothing in the input supports; if it finds one, the
model is asked once to rewrite, and whatever remains is stored as a flag for
the interface to show. Present weighs more than past: the text ends with
where the relationship stands today.

Languages (docs/I18N.md): Portuguese prompts and hashes remain byte-for-byte
identical so existing archives never rewrite stories unnecessarily. English is
the second full prompt set; Italian and Spanish reuse the English prompt
scaffold with an explicit output-language instruction. A language is only
offered for stories once all safety filters (unsupported kinship, romance and
partnership claims, hedges/negations, and empty-doubt stripping) exist for it;
otherwise `output_language()` falls back and reports why. Switching the
interface language never deletes stored stories: `status_for()` / `story_of()`
marks them as "in another language" so callers can offer to rewrite them.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import date, datetime, timezone

from . import db, evidence, i18n, interactions, kinds, markers, owner, tags, topics
from .i18n import t, tn

MODEL = "gemma4:26b-a4b-it-q8_0"
VERSION = 2              # bump when the prompt changes, so stories are rewritten
CTX = 24576
MAX_EVIDENCE = 55000     # characters of passages (~3 per token): the prompt stays under ~21k tokens
MIN_WORDS, MAX_WORDS = 100, 260   # outside this the model is asked once to fix the length

SCHEMA = """
CREATE TABLE IF NOT EXISTS person_story (
    uid TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    model TEXT NOT NULL,
    input_hash TEXT NOT NULL,     -- of the prompt and the silence since the last contact (see input_hash,
                                  -- without today's date); rewritten only when it changes
    created_at INTEGER,
    flags TEXT,                   -- JSON list of problems the check still found ([] = none)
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

INSTRUCTIONS = """TAREFA: escreva a história da relação entre você (o dono do arquivo) e {name}, em português, num único texto corrido de 120 a 220 palavras, sem títulos, sem listas e sem copiar trechos. Fale de {name} na terceira pessoa e trate o dono por "você".

Cubra, nesta ordem, só o que os dados mostram (pule o que não houver, sem dizer que falta):
1. Quem é {name} (profissão, empresa, cidade).
2. Como e quando vocês se conheceram e em que contextos (trabalho, estudo, família, amigos), com os anos.
3. Os períodos de mais contato, os projetos e os interesses em comum.
4. Por último, como a relação está hoje: ativa, esfriou ou acabou, com a data do último contato. O presente pesa mais que o passado.

REGRAS OBRIGATÓRIAS:
- Não invente. Cada afirmação precisa estar apoiada no que você disse, nas fichas ou nos trechos. Sem apoio, não afirme: deixe de fora.
- O que VOCÊ MESMO DISSE é verdade e vale mais que tudo, inclusive que o classificador.
- Parentesco, namoro ou casamento e sociedade só podem ser afirmados se você disse ou se um trecho mostra isso de forma explícita entre EU e o CONTATO. Carinho ("amor", "querida", "beijos", "saudades") é comum entre amigos e parentes no Brasil e não prova namoro. Sobrenome igual não prova grau de parentesco. O CONTATO falar do pai, da esposa ou do sócio de alguém não faz dele essa pessoa.
- Papéis que vêm só do classificador são palpites: diga "provavelmente" e nunca os trate como certos; os marcados como improváveis não são fatos. Não mencione o classificador, probabilidades nem porcentagens.
- Date cada papel. Um papel do passado (namoro, sociedade, emprego, orientação) é contado no passado e com os anos ("foram sócios por volta de 2010 a 2014"), nunca como se fosse atual. Quem não fala com você há anos não é descrito como próximo hoje.
- Não escreva frases sobre o que falta ou não está claro ("não há informações sobre a profissão", "não está claro o grau de proximidade"): conte só o que se sabe.
- Não escreva e-mails, telefones nem endereços."""

_INSTRUCTIONS_EN_TEMPLATE = f"""TASK: write the story of the relationship between you (the archive owner) and {{name}}, in {{lang_name}}, in a single continuous text of 120 to 220 words, with no headings, no lists, and no quoted excerpts. Refer to {{name}} in the third person and address the owner as "you".

Cover, in this order, only what the data shows (skip anything missing without saying it is missing):
1. Who {{name}} is (profession, company, city).
2. How and when you met and in what contexts (work, study, family, friends), with years.
3. The periods of most contact, shared projects, and common interests.
4. Finally, where the relationship stands today: active, cooled off, or ended, with the date of last contact. The present weighs more than the past.

MANDATORY RULES:
- Do not invent. Every claim must be backed by what you said, the cards, or the excerpts. Without backing, do not claim it: leave it out.
- What YOU YOURSELF SAID is truth and overrides everything else, including the classifier.
- Kinship, dating or marriage, and business partnership may only be stated if you said so or an excerpt explicitly shows it between {markers.ME} and {markers.CONTACT}. Affection ("love", "dear", "hugs", "miss you", "kisses") is common among friends and relatives and does not prove a romantic relationship. Sharing a surname does not prove a family tie. {markers.CONTACT} mentioning someone else's father, spouse, or business partner does not make them that person.
- Roles that come only from the classifier are guesses: say "probably" and never treat them as certain; those marked unlikely are not facts. Do not mention the classifier, probabilities, or percentages.
- Date every role. A past role (dating, business partnership, job, advising) is told in the past tense with years ("you were business partners around 2010 to 2014"), never as if it were current. Someone who has not spoken with you in years is not described as close today.
- Do not write sentences about what is missing or unclear ("there is no information about their profession", "it is unclear how close they are"): tell only what is known.
- Do not include email addresses, phone numbers, or street addresses."""

INSTRUCTIONS_BY_LANG: dict[str, str] = {
    "pt": INSTRUCTIONS,
    "en": _INSTRUCTIONS_EN_TEMPLATE.replace("{lang_name}", "English"),
    "it": _INSTRUCTIONS_EN_TEMPLATE.replace("{lang_name}", "Italian") + "\n\nWrite in Italian.",
    "es": _INSTRUCTIONS_EN_TEMPLATE.replace("{lang_name}", "Spanish") + "\n\nWrite in Spanish.",
}

# ---------------------------------------------------------------- safety filters (per output language)

# Claims that need support. "Paulo é seu pai" or "vocês namoraram" claim a relation between
# the owner and the contact; "pelo seu pai" (the owner's father) or "eles são irmãos" do not.
# A sentence that opens on the verb ("Foram sócios de 2010 a 2014") has the two of them as
# its subject in a story told to the owner about the contact.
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
# Hedged or negated: "não está claro se são parentes", "provavelmente foram sócios", "não foram sócios".
DOUBT = re.compile(r"não está claro|não (?:há|existe)|não se sabe|não (?:é|era|foi|são|eram|foram|parece)\b|"
                   r"nada indica|sem (?:indício|evidência|prova)|\b(?:talvez|provavelmente|possivelmente|"
                   r"incert\w*|dúvida|pode ter sido)\b")

# English: distinguish plural pair subjects ("you two", "you and she") from singular "you" so
# "you congratulated her when she got married" is not misread as "you married her".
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
    r"|\b(?:is|was|were|are) not\b"     # a copula, like the Portuguese "não é/era/foi": "has not
    r"|\b(?:isn't|wasn't|weren't|aren't)\b"   # written since 2019" still claims what it says
    r"|\b(?:were|are|was|is)\s+never\b"
    r"|\bnever\s+(?:dated|married|co-?founded|co-?owned)\b"
    r"|\b(?:probably|likely|possibly|perhaps|maybe|might be|might have been|may be|may have been|"
    r"could be|could have been|seems to be|appears to be|uncertain|doubtful|unconfirmed|"
    r"allegedly|supposedly)\b"
)

# Italian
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

# Spanish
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

# Sentences that only say what is not known: the model still writes them now and then.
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

# Registry of safety filters by output language (candidate to move into contacts/lexicon/
# with scope "output" once lexicon files are opened for editing).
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
    """Structured i18n message explaining why stories fall back from `requested` to `used`."""
    return i18n.msg(
        "Histórias em {requested} ainda não têm filtros de segurança; usando {used}.",
        requested=_lang_msg(requested), used=_lang_msg(used),
    )


def status_for(row: dict | str | None, target_lang: str | None = None) -> dict:
    """Language status of a stored story against `target_lang` (defaults to the current
    interface language). Returns codes plus structured i18n messages so callers (dossier,
    person.js) can show "em outra língua: reescrever" without erasing the stored story."""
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


def _level(score: float | None, lang: str = "pt") -> str:
    """Closeness (0-100) in words."""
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


def roles(con, person_id: int, lang: str = "pt") -> tuple[str, str, set[str]]:
    """-> (what the owner said, as text; the classifier's guesses, as text; the guarded roles
    the input supports). The roles are the ones every screen shows (tags.effective_roles):
    once the owner has said who the person is, his roles are the facts and no guess is shown;
    otherwise the classifier's likely tags from its latest run, with their odds. A guarded
    role (kinship, romance, partnership) the owner stated is supported, in whatever words he
    stated it; a guess only when the classifier is nearly sure (SUPPORT_P). A likelier-than-not
    guess is still a guess: the story must hedge it, and a plain claim of it is flagged."""
    told = tags.owner_said(con, person_id)
    # An estimate (roles_estimate) never reaches a story: it was not read from their messages.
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
    if lang == "pt":
        lines = [f"- papéis: {', '.join(said)}"] if said else []
        if not said and told and "desconhecido" in told["roles"]:    # his "none of these" on the page
            lines.append("- papéis: nenhum papel específico (você descartou os palpites de parentesco, namoro, sociedade etc.)")
        if told and told["note"]:
            lines.append(f"- nota sua: {told['note']}")
    else:
        lines = [f"- roles: {', '.join(said)}"] if said else []
        if not said and told and "desconhecido" in told["roles"]:
            lines.append("- roles: no specific role (you dismissed the guesses of kinship, romance, business partnership, etc.)")
        if told and told["note"]:
            lines.append(f"- your note: {told['note']}")
    supported = {r["tag"] for r in found
                 if r["tag"] in GUARDED and (r["source"] == "owner" or r["p"] >= SUPPORT_P)}
    return "\n".join(lines), "\n".join(guesses), supported


def cards(con, person_id: int, lang: str = "pt") -> str:
    rows = con.execute(
        "SELECT k.origin, k.org, k.title, k.city, k.country, k.birthday, k.note FROM person_cards pc"
        " JOIN cards k ON k.id = pc.card_id WHERE pc.person_id = ?",
        (person_id,),
    ).fetchall() if _has(con, "cards") else []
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


def timeline(con, person_id: int, lang: str = "pt") -> str:
    """Messages per year and channel, both directions, from the one stream of contact the
    dossier and closeness use (see `interactions`): each message counted once, for one person."""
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


def groups(con, person_id: int, lang: str = "pt") -> str:
    rows = con.execute(
        "SELECT t.source, t.title, (SELECT MAX(ts) FROM chat_messages WHERE thread_id = t.id)"
        " FROM person_identities pi JOIN chat_members cm ON cm.identity_id = pi.identity_id"
        " JOIN chat_threads t ON t.id = cm.thread_id AND t.is_group = 1 WHERE pi.person_id = ?"
        " GROUP BY t.id ORDER BY 3 DESC",
        (person_id,),
    ).fetchall()
    if not rows:
        return ""
    if lang == "pt":
        named = [f"'{title}' ({source}, até {_year(last)})" for source, title, last in rows if title][:8]
        return f"{len(rows)} grupo(s) de conversa em comum" + (": " + "; ".join(named) if named else "")
    named = [f"'{title}' ({source}, until {_year(last)})" for source, title, last in rows if title][:8]
    return f"{len(rows)} shared group chat(s)" + (": " + "; ".join(named) if named else "")


def _owner_facts(lang: str) -> str:
    return owner.facts() if lang == "pt" else owner.facts(lang=lang)


def build_prompt(con, person_id: int, about: str | None = None, lang: str = "pt") -> tuple[str, str, set[str], str]:
    """-> (prompt body, name, roles the input supports, last contact day)."""
    out_lang, _ = output_language(lang)
    name, uid = con.execute("SELECT name, uid FROM people WHERE id = ?", (person_id,)).fetchone()
    name = name or ("o contato" if out_lang == "pt" else "the contact")
    about = _owner_facts(out_lang) if about is None else about
    said_text, tags_text, supported = roles(con, person_id, lang=out_lang)
    close = con.execute("SELECT today, peak, peak_from, peak_to, first_day, last_day, days FROM closeness"
                        " WHERE person_id = ?", (person_id,)).fetchone() if _has(con, "closeness") else None
    passages, _found = evidence.gather(con, person_id)
    if len(passages) > MAX_EVIDENCE:
        passages = passages[:MAX_EVIDENCE] + "\n[…]"
    subjects = topics.topics_of(con, uid, 5)

    sections = []
    if out_lang == "pt":
        if about:
            sections.append(about + f"\n(Nos trechos abaixo você aparece como {markers.ME}.)")
        sections.append(f"O CONTATO: {name} (nos trechos aparece como {markers.CONTACT})")
        sections.append("O QUE VOCÊ MESMO DISSE SOBRE ESTA PESSOA (verdade; prevalece sobre todo o resto):\n"
                        + (said_text or "- nada"))
        if text := cards(con, person_id, lang="pt"):
            sections.append("FICHAS DE AGENDA E REDES:\n" + text)
        if tags_text:
            sections.append("PAPÉIS ESTIMADOS POR UM CLASSIFICADOR AUTOMÁTICO (palpites que podem estar errados):\n" + tags_text)
        if close:
            today, peak, peak_from, peak_to, first_day, last_day, days = close
            sections.append(
                f"CONTATO AO LONGO DO TEMPO (medido pelo volume de mensagens): primeiro contato em {first_day}; "
                f"último contato em {last_day}; {days} dias com alguma troca. Fase de mais contato: de {peak_from} a {peak_to} "
                f"(contato {_level(peak, 'pt')}). Contato hoje: {_level(today, 'pt')}.")
        if text := timeline(con, person_id, lang="pt"):
            sections.append("MENSAGENS POR ANO:\n" + text)
        if subjects:
            sections.append("ASSUNTOS MAIS FREQUENTES NAS CONVERSAS (agrupamento automático): "
                            + ", ".join(f"{subj['label']} ({100 * subj['share']:.0f}%)" for subj in subjects if subj["label"]))
        if text := groups(con, person_id, lang="pt"):
            sections.append("GRUPOS: " + text)
        sections.append(f"TRECHOS DA CORRESPONDÊNCIA ({markers.ME} = você; {markers.CONTACT} = {name}):\n" + passages)
        sections.append(INSTRUCTIONS.format(name=name))
    else:
        if about:
            sections.append(about + f"\n(In the excerpts below, you appear as {markers.ME}.)")
        sections.append(f"THE CONTACT: {name} (appears as {markers.CONTACT} in the excerpts)")
        sections.append("WHAT YOU YOURSELF SAID ABOUT THIS PERSON (truth; overrides everything else):\n"
                        + (said_text or "- nothing"))
        if text := cards(con, person_id, lang=out_lang):
            sections.append("ADDRESS BOOK AND SOCIAL CARDS:\n" + text)
        if tags_text:
            sections.append("ROLES ESTIMATED BY AN AUTOMATIC CLASSIFIER (guesses that may be wrong):\n" + tags_text)
        if close:
            today, peak, peak_from, peak_to, first_day, last_day, days = close
            sections.append(
                f"CONTACT OVER TIME (measured by message volume): first contact on {first_day}; "
                f"last contact on {last_day}; {days} days with some exchange. Peak contact period: from {peak_from} to {peak_to} "
                f"({_level(peak, out_lang)} contact). Contact today: {_level(today, out_lang)}.")
        if text := timeline(con, person_id, lang=out_lang):
            sections.append("MESSAGES BY YEAR:\n" + text)
        if subjects:
            sections.append("MOST FREQUENT TOPICS IN CONVERSATIONS (automatic grouping): "
                            + ", ".join(f"{subj['label']} ({100 * subj['share']:.0f}%)" for subj in subjects if subj["label"]))
        if text := groups(con, person_id, lang=out_lang):
            sections.append("GROUPS: " + text)
        sections.append(f"CORRESPONDENCE EXCERPTS ({markers.ME} = you; {markers.CONTACT} = {name}):\n" + passages)
        sections.append(INSTRUCTIONS_BY_LANG[out_lang].format(name=name))
    return "\n\n".join(sections), name, supported, close[5] if close else ""


def unsupported(text: str, supported: set[str], lang: str = "pt") -> list[str]:
    """Kinship, romance or partnership asserted without support (a hedged or
    negated sentence does not count)."""
    eff, _ = output_language(lang)
    doubt = DOUBT_BY_LANG[eff]
    claims = CLAIMS_BY_LANG[eff]
    prefix = _OWNED_PREFIX[eff]
    of_words = _OF_BY_LANG[eff]
    found = []
    for sentence in re.split(r"(?<=[.!?;])\s+", text.lower()):
        if doubt.search(sentence):
            continue
        for tag, (nouns, pair) in claims.items():
            if tag in supported or tag in found:
                continue
            owned = re.finditer(rf"{prefix}(?:{nouns})\b", sentence)
            if pair.search(sentence) or any(not m.group(1) or m.group(1).strip() not in of_words for m in owned):
                found.append(tag)
    return found


def problems(text: str, supported: set[str], lang: str = "pt") -> list[str]:
    words = len(text.split())
    out = [f"sem_prova:{tag}" for tag in unsupported(text, supported, lang=lang)]
    if words < MIN_WORDS:
        out.append(f"curto:{words}")
    elif words > MAX_WORDS:
        out.append(f"longo:{words}")
    return out


FIX = {
    "sem_prova": "Você afirmou {what} sem prova nos dados. Retire essa afirmação ou diga que não está claro.",
    "curto": "O texto ficou curto demais ({n} palavras); escreva entre 120 e 220 palavras, só com o que os dados mostram.",
    "longo": "O texto ficou longo demais ({n} palavras); reduza para no máximo 220 palavras.",
}
FIX_EN = {
    "sem_prova": "You claimed {what} without proof in the data. Remove that claim or state that it is unclear.",
    "curto": "The text is too short ({n} words); write between 120 and 220 words, using only what the data shows.",
    "longo": "The text is too long ({n} words); shorten it to at most 220 words.",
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


def _clean(text: str, lang: str = "pt") -> str:
    text = re.sub(r"^\s*#+.*$", "", text, flags=re.M)          # stray headings
    text = " ".join(text.replace("**", "").split())
    sentences = re.split(r"(?<=[.!?])\s+", text)
    eff, _ = output_language(lang)
    empty_doubt = EMPTY_DOUBT_BY_LANG[eff]
    keep_fact = KEEP_FACT_BY_LANG.get(eff, KEEP_FACT)
    # A doubt that carries a fact stays: a date ("não há registro de contato desde 2019") or a
    # contrast ("não é possível afirmar que foram sócios, mas dividiram o projeto X").
    return " ".join(x for x in sentences if not empty_doubt.search(x.strip()) or keep_fact.search(x))


def write(model: str, prompt: str, supported: set[str], lang: str = "pt") -> tuple[str, list[str]]:
    """-> (story, problems left after at most one rewrite)."""
    out_lang, _ = output_language(lang)
    messages = [{"role": "system", "content": SYSTEM_BY_LANG[out_lang]}, {"role": "user", "content": prompt}]
    text = _clean(topics.chat(model, messages, num_predict=700, num_ctx=CTX), lang=out_lang)
    found = problems(text, supported, lang=out_lang)
    if found:
        fix = FIX_BY_LANG[out_lang]
        claim_words = CLAIM_WORDS_BY_LANG[out_lang]
        asks = []
        for item in found:
            kind, _, detail = item.partition(":")
            asks.append(fix[kind].format(what=claim_words.get(detail, detail), n=detail))
        messages += [{"role": "assistant", "content": text},
                     {"role": "user", "content": " ".join(asks) + RETRY_SUFFIX_BY_LANG[out_lang]}]
        text = _clean(topics.chat(model, messages, num_predict=700, num_ctx=CTX), lang=out_lang)
        found = problems(text, supported, lang=out_lang)
    return text, found


def input_hash(model: str, prompt: str, last_day: str, today: str, lang: str = "pt") -> str:
    """What a story is rewritten on: the prompt, and how long the silence since the last
    contact has lasted (tags.still_key: it moves at 3, 6, 12, 24 and 48 months), so "vocês
    seguem em contato" does not outlive years of silence. A new day alone redoes nothing.
    The output language enters the hash only when it is not Portuguese, so existing
    Portuguese databases keep the exact same hashes."""
    still = tags.still_key(last_day or None, today)
    payload = f"{VERSION}|{model}|{still}|{prompt}"
    if lang != "pt":
        payload += f"\nlang:{lang}"
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def write_stories(limit: int = 300, model: str = MODEL, today: str | None = None,
                  uids: list[str] | None = None, lang: str | None = None) -> dict[str, int]:
    """The stories of the top `limit` and of whoever already has one; with `uids`, only those
    people (right after the owner joined or split someone), whatever their rank. A person the
    model fails on is skipped, not fatal: the counts say what happened, {"written", "current"
    (already up to date), "failed"}."""
    con = db.connect()
    ensure_schema(con)
    today = today or date.today().isoformat()
    out_lang, fallback_from = output_language(lang)
    if fallback_from:
        print(i18n.render(fallback_notice(fallback_from, out_lang)), flush=True)
    if uids is not None:
        rows = [con.execute("SELECT id, uid FROM people WHERE uid = ? AND is_me = 0", (u,)).fetchone() for u in uids]
        top, limit = [r for r in rows if r], 0
    else:
        top = None
    top = top if top is not None else con.execute(
        "SELECT c.person_id, p.uid FROM closeness c JOIN people p ON p.id = c.person_id"
        f" WHERE {kinds.PERSON_ONLY} ORDER BY MAX(c.today, c.peak * 0.6) DESC LIMIT ?",
        (limit,),
    ).fetchall()
    # Whoever already has a story is kept up to date too, in or out of the top: the dossier
    # shows it and drafts quote it.
    seen = {uid for _, uid in top}
    more = [] if uids is not None else [(pid, uid) for pid, uid in con.execute(
        "SELECT p.id, p.uid FROM person_story s JOIN people p ON p.uid = s.uid WHERE p.is_me = 0"
        f" AND {kinds.PERSON_ONLY} ORDER BY p.id"
    ) if uid not in seen]
    people = top + more
    abouts: dict[str, str] = {}
    known = {uid: (digest, text, json.loads(flags or "[]"), row_lang or "pt")
             for uid, digest, text, flags, row_lang in con.execute(
                 "SELECT uid, input_hash, text, flags, lang FROM person_story")}
    if more:
        print(tn(len(people),
                 "{n} pessoa ({top} mais presente hoje ou no auge e {more} que já tinham história), modelo {model}.",
                 "{n} pessoas (as {top} mais presentes hoje ou no auge e {more} que já tinham história), modelo {model}.",
                 top=i18n.fmt_num(len(top)), more=i18n.fmt_num(len(more)), model=model), flush=True)
    else:
        print(tn(len(people),
                 "{n} pessoa ({top} mais presente hoje ou no auge), modelo {model}.",
                 "{n} pessoas (as {top} mais presentes hoje ou no auge), modelo {model}.",
                 top=i18n.fmt_num(len(top)), model=model), flush=True)
    started, done, skipped, failed, flagged, words, rechecked = time.monotonic(), 0, 0, 0, 0, 0, 0
    for _, uid in people:
        # `contacts people` renumbers people while a long run goes on: find the person by the
        # stable uid each time, or a story would be written from someone else's data.
        row = con.execute("SELECT id FROM people WHERE uid = ?", (uid,)).fetchone()
        if row is None:
            from . import people as people_mod
            live = people_mod.live_uid(con, uid)
            row = con.execute("SELECT id FROM people WHERE uid = ?", (live,)).fetchone() if live else None
            if row is None:
                continue
            uid = live
        person_id = row[0]
        # A story keeps the language it was written in: switching the interface marks it and
        # offers a rewrite (story_of), it never rewrites every story. Only a language asked
        # for (--lang) or a new story takes the interface language.
        p_lang = out_lang
        if lang is None and uid in known and has_safety_filters(known[uid][3]):
            p_lang = known[uid][3]
        if p_lang not in abouts:
            abouts[p_lang] = _owner_facts(p_lang)
        prompt, _name, supported, last = build_prompt(con, person_id, abouts[p_lang], lang=p_lang)
        digest = input_hash(model, prompt, last, today, lang=p_lang)
        if uid in known and known[uid][0] == digest:
            # Same input, same text; but what backs a claim may have changed (an owner's word,
            # a stricter rule), so the stored text is checked again. No model call.
            found = problems(known[uid][1], supported, lang=known[uid][3])
            if found != known[uid][2]:
                con.execute("UPDATE person_story SET flags = ? WHERE uid = ?", (json.dumps(found), uid))
                con.commit()
                rechecked += 1
            skipped += 1
            continue
        header = f"HOJE: {today}\n\n" if p_lang == "pt" else f"TODAY: {today}\n\n"  # outside the hash
        try:
            text, found = (write(model, header + prompt, supported) if p_lang == "pt"
                           else write(model, header + prompt, supported, lang=p_lang))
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
            (uid, text, model, digest, int(time.time()), json.dumps(found), p_lang),
        )
        con.commit()
        done += 1
        flagged += bool(found)
        words += len(text.split())
        if done % 10 == 0:
            rate = (time.monotonic() - started) / done
            left = (len(people) - done - skipped - failed) * rate / 3600
            print("  " + t("{done} feitas, {rate}s cada, faltam ~{left} h",
                           done=i18n.fmt_num(done), rate=i18n.fmt_num(rate), left=i18n.fmt_num(left, 1)),
                  flush=True)
    if uids is None:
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
    if rechecked:
        summary.append(tn(rechecked,
                          "{n} história já escrita teve os alertas revistos.",
                          "{n} histórias já escritas tiveram os alertas revistos."))
    print(" ".join(summary))
    return {"written": done, "current": skipped, "failed": failed}


def story_of(con, uid: str, target_lang: str | None = None) -> dict | None:
    """The story as the dossier wants it: {"text", "model", "updated", "flags", "lang",
    "target_lang", "other_language", "rewrite", "fallback_from", "notice", "fallback_notice"}."""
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
    status = status_for(row_lang or "pt", target_lang=target_lang)
    return {
        "text": text,
        "model": model,
        "updated": updated,
        "flags": json.loads(flags or "[]"),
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
        print(f"\n{name}{alert}\n  {text}")
        shown += 1
        if shown >= limit:
            break
    con.close()


def register(sub) -> list[str]:
    p = sub.add_parser("story", help=t("escreve a história de cada relação com o modelo local (gemma)"))
    p.add_argument("--limit", type=int, default=300,
                   help=t("quantas pessoas do topo do ranking (padrão: 300); quem já tem história é sempre revisto"))
    p.add_argument("--model", default=MODEL)
    p.add_argument("--lang", default=None,
                   help=t("língua das histórias (padrão: a língua da interface)"))
    p.add_argument("--show", nargs="?", const="", default=None, metavar="NOME",
                   help=t("mostra as histórias já escritas (mostra nomes e conteúdo: rode você mesmo)"))
    return ["story"]


def run(args) -> None:
    if args.show is not None:
        print_stories(args.show or None)
    else:
        write_stories(limit=args.limit, model=args.model, lang=getattr(args, "lang", None))
