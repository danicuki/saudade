"""Everything known about one person, assembled on demand.

A dossier answers two questions: who the person is in the world, and what the
relationship with the owner is. Nothing is stored here: each field is read from
the table that already holds it (identities and cards, the interaction stream,
closeness, tags, the owner's corrections) and from the optional tables other
steps fill when they have run (email status, topics, story). Every fact says
where it came from and how sure it is; what the owner said has source 'owner'
and wins.

Only cheap rules run here, so a dossier takes tens of milliseconds: the domain
of a non-free email address hints at an employer, a phone's country and area
code hint at a place, the language is the exchange's (`languages`; before it has
run, stopwords in their own messages), and links repeated at the end of their own
emails are their sites and profiles.
"""

from __future__ import annotations

from urllib.parse import quote, urlsplit

import json
import re
import sqlite3
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from functools import cached_property
from statistics import median

from . import closeness, db, i18n, interactions, kinds, settings, surface, tags
from .i18n import N_, t, tn, tx
from .identity import norm_name
from .people import own_text, person_name

CHANNELS = ("email", "whatsapp", "signal", "telegram", "linkedin", "facebook", "twitter", "instagram", "icq")
CHARS_PER_WORD = 6
MESSAGE_CAP_CHARS = 6000      # a pasted document is not 6,000 words of conversation
HALF_LIFE_DAYS = 730          # as in closeness: a channel unused for two years is worth half
ACTIVE_DAYS = 730             # a chat identity used this recently counts as active
MAX_ALIASES = 12
MAX_MUTUAL = 15
MUTUAL_MAX_RCPT = 30          # a mail to more people than this is an announcement, not a circle
SAMPLE_EMAILS = 120           # their own emails read for language and signature links
SAMPLE_CHATS = 400            # their own chat lines read for language
SIGNATURE_LINES = 15
CURRENT_YEARS = 3             # an org or title dated this recently is today's, ahead of undated cards
RHYTHM_WINDOW_YEARS = 2       # recent window for who initiates conversations and preferred reply time
INITIATION_GAP_SEC = 6 * 3600 # 6 hours of silence on a channel starts a new conversation
MAX_REPLY_SEC = 7 * 86400     # replies longer than a week are ignored for typical reply time
MIN_RECENT_REPLIES = 3        # fall back to full history when a side has fewer recent replies

# The roles, their words and "not a person" are decided in one place for every screen (tags).
OWNER_TO_TAG, ROLE_LABEL, NOT_A_PERSON = tags.OWNER_TO_TAG, tags.ROLE_LABEL, tags.NOT_A_PERSON

STATUS_RANK = {"active": 4, "valid": 3, "unknown": 2, "stale": 1}  # 'dead' is never offered
STATUS_WEIGHT = {"active": 1.0, "valid": 0.8, "unknown": 0.6, "stale": 0.3}
# Rules of `contacts emails` under which mail probably reaches nobody (full, or idle for years
# at a provider that deletes): a preferred provider does not put such an address first. "superseded"
# is not here: the person writes from another address, but this one still receives.
_MAILBOX_IN_DOUBT = frozenset({"full", "purge"})
STATUS_PT = {"active": N_("ativo"), "valid": N_("válido"), "unknown": N_("não verificado"),
             "stale": N_("antigo"), "dead": N_("morto")}
SOURCE_PT = {"email": N_("e-mail"), "whatsapp": "WhatsApp", "signal": "Signal", "telegram": "Telegram",
             "linkedin": "LinkedIn", "facebook": "Facebook", "twitter": "Twitter", "instagram": "Instagram"}
CARD_CONFIDENCE = {"agenda": 0.9, "linkedin": 0.85}

# Owner email verdicts (deliverability.OWNER_VERDICT) and stored deliverability reasons,
# recognized when reading existing SQLite databases so they render in the active interface language.
OWNER_EMAIL_REASONS = {
    "ok": N_("você confirmou que é o e-mail certo"),
    "morto": N_("você disse que este e-mail não funciona mais"),
}
_OWNER_EMAIL_REASON_SET = frozenset(OWNER_EMAIL_REASONS.values())
_OWNER_EMAIL_STATUS = {"ok": "active", "morto": "dead"}

_STATIC_EMAIL_REASONS = frozenset({
    # deliverability.OWNER_VERDICT / owner_identities
    N_("você confirmou que é o e-mail certo"),
    N_("você disse que este e-mail não funciona mais"),
    N_("adicionado por você"),
    # deliverability.RULES (and demo.py)
    N_("erro permanente de entrega"),
    N_("domínio não existe mais"),
    N_("domínio não recebe e-mail"),
    N_("domínio inválido"),
    N_("escreveu nos últimos 3 anos"),
    N_("a pessoa usa outro endereço mais novo"),
    N_("caixa cheia e nada depois"),
    N_("provedor apaga contas paradas"),
    N_("domínio funciona, sem erro, sinal nos últimos 10 anos"),
    N_("nunca trocaram e-mail"),
    N_("você escreveu sem resposta antes de a caixa guardar os erros"),
    N_("último sinal há mais de 10 anos"),
    N_("DNS não respondeu (ou não foi consultado)"),
    # deliverability.verdict() static texts
    N_("o domínio não existe mais"),
    N_("o domínio não recebe e-mail (sem servidor de e-mail)"),
    N_("o domínio do endereço é inválido"),
    N_("o DNS do domínio não respondeu (ou ainda não foi consultado)"),
    N_("nunca trocaram e-mail por este endereço (veio da agenda ou de outra fonte)"),
    N_("ainda não verificado (rode `contacts emails`)"),
    N_("ainda não verificado (a etapa E-mails da tela Fontes verifica)"),
})
_UNCHECKED_EMAIL_CLI = N_("ainda não verificado (rode `contacts emails`)")
_UNCHECKED_EMAIL_SCREEN = N_("ainda não verificado (a etapa E-mails da tela Fontes verifica)")

_RE_BOUNCE = re.compile(
    r"^erro permanente de entrega em (\d{4}-\d{2})(?: \(([^)]+)\))?, sem e-mail deste endereço depois"
    r"(?:; você escreveu em (\d{4}-\d{2}) depois, sem novo erro registrado)?$"
)
_RE_INBOUND = re.compile(
    r"^último e-mail recebido deste endereço em (\d{4}-\d{2})"
    r"(?:; voltou a escrever depois do erro de (\d{4}-\d{2}))?$"
)
_RE_SUPERSEDED = re.compile(
    r"^a pessoa escreve de outro endereço \(até (\d{4}-\d{2})\); deste, o último sinal é de (\d{4}-\d{2})$"
)
_RE_FULL = re.compile(
    r"^caixa cheia em (\d{4}-\d{2}) e nada depois: conta provavelmente abandonada$"
)
_RE_PURGE_WROTE_KNOWN = re.compile(
    r"^você escreveu em (\d{4}-\d{2}) sem erro de entrega, e nenhum sinal desde então; a (.+) apaga contas paradas$"
)
_RE_PURGE_SEEN_KNOWN = re.compile(
    r"^nenhum sinal desde (\d{4}-\d{2}); a (.+) apaga contas paradas$"
)
_RE_PURGE_WROTE_EVID = re.compile(
    r"^você escreveu em (\d{4}-\d{2}) sem erro de entrega, e nenhum sinal desde então;"
    r" neste domínio, (\d+) de (\d+) endereços parados há mais de um ano falharam quando você escreveu$"
)
_RE_PURGE_SEEN_EVID = re.compile(
    r"^nenhum sinal desde (\d{4}-\d{2});"
    r" neste domínio, (\d+) de (\d+) endereços parados há mais de um ano falharam quando você escreveu$"
)
_RE_UNANSWERED = re.compile(
    r"^você escreveu em (\d{4}-\d{2}) e não teve resposta deste endereço;"
    r" a sua caixa não guardava avisos de erro de entrega nessa época, então não há como saber se chegou$"
)
_RE_OLD = re.compile(
    r"^o domínio recebe e-mail, mas a última prova de que este endereço funcionava"
    r" é de (\d{4}-\d{2}), há mais de (\d+) anos$"
)
_RE_VALID_IN = re.compile(
    r"^domínio funciona e nenhum erro de entrega; último e-mail recebido deste endereço em (\d{4}-\d{2})$"
)
_RE_VALID_BOTH = re.compile(
    r"^domínio funciona e nenhum erro de entrega; você escreveu em (\d{4}-\d{2}) sem erro de entrega;"
    r" o último e-mail deste endereço é de (\d{4}-\d{2})$"
)
_RE_VALID_OUT = re.compile(
    r"^domínio funciona e nenhum erro de entrega; você escreveu em (\d{4}-\d{2}),"
    r" sem resposta deste endereço e sem erro de entrega$"
)


def _source_name(channel: str) -> str:
    raw = SOURCE_PT.get(channel, channel)
    return t(raw) if channel == "email" else raw


def translate_email_reason(reason: str | None) -> str | None:
    """Render a stored deliverability reason (written in Portuguese in SQLite) in the active
    interface language. Returns Portuguese rows verbatim and unrecognized texts untouched."""
    if reason == _UNCHECKED_EMAIL_CLI:
        return surface.say(terminal=_UNCHECKED_EMAIL_CLI, screen=_UNCHECKED_EMAIL_SCREEN)
    if not reason or i18n.current() == i18n.DEFAULT:
        return reason
    if reason in _STATIC_EMAIL_REASONS:
        return t(reason)
    if m := _RE_BOUNCE.match(reason):
        month, code, tested = i18n.fmt_month(m[1]), m[2], i18n.fmt_month(m[3]) if m[3] else None
        if code and tested:
            return t(
                "erro permanente de entrega em {month} ({code}), sem e-mail deste endereço depois;"
                " você escreveu em {tested} depois, sem novo erro registrado",
                month=month, code=code, tested=tested,
            )
        if code:
            return t(
                "erro permanente de entrega em {month} ({code}), sem e-mail deste endereço depois",
                month=month, code=code,
            )
        if tested:
            return t(
                "erro permanente de entrega em {month}, sem e-mail deste endereço depois;"
                " você escreveu em {tested} depois, sem novo erro registrado",
                month=month, tested=tested,
            )
        return t("erro permanente de entrega em {month}, sem e-mail deste endereço depois", month=month)
    if m := _RE_INBOUND.match(reason):
        month, bounce = i18n.fmt_month(m[1]), i18n.fmt_month(m[2]) if m[2] else None
        if bounce:
            return t(
                "último e-mail recebido deste endereço em {month}; voltou a escrever depois do erro de {bounce}",
                month=month, bounce=bounce,
            )
        return t("último e-mail recebido deste endereço em {month}", month=month)
    if m := _RE_SUPERSEDED.match(reason):
        return t(
            "a pessoa escreve de outro endereço (até {newer}); deste, o último sinal é de {seen}",
            newer=i18n.fmt_month(m[1]), seen=i18n.fmt_month(m[2]),
        )
    if m := _RE_FULL.match(reason):
        return t("caixa cheia em {month} e nada depois: conta provavelmente abandonada", month=i18n.fmt_month(m[1]))
    if m := _RE_PURGE_WROTE_KNOWN.match(reason):
        return t(
            "você escreveu em {tested} sem erro de entrega, e nenhum sinal desde então; a {who} apaga contas paradas",
            tested=i18n.fmt_month(m[1]), who=m[2],
        )
    if m := _RE_PURGE_SEEN_KNOWN.match(reason):
        return t("nenhum sinal desde {seen}; a {who} apaga contas paradas", seen=i18n.fmt_month(m[1]), who=m[2])
    if m := _RE_PURGE_WROTE_EVID.match(reason):
        return t(
            "você escreveu em {tested} sem erro de entrega, e nenhum sinal desde então;"
            " neste domínio, {failed} de {total} endereços parados há mais de um ano falharam quando você escreveu",
            tested=i18n.fmt_month(m[1]), failed=m[2], total=m[3],
        )
    if m := _RE_PURGE_SEEN_EVID.match(reason):
        return t(
            "nenhum sinal desde {seen};"
            " neste domínio, {failed} de {total} endereços parados há mais de um ano falharam quando você escreveu",
            seen=i18n.fmt_month(m[1]), failed=m[2], total=m[3],
        )
    if m := _RE_UNANSWERED.match(reason):
        return t(
            "você escreveu em {month} e não teve resposta deste endereço;"
            " a sua caixa não guardava avisos de erro de entrega nessa época, então não há como saber se chegou",
            month=i18n.fmt_month(m[1]),
        )
    if m := _RE_OLD.match(reason):
        return t(
            "o domínio recebe e-mail, mas a última prova de que este endereço funcionava"
            " é de {month}, há mais de {years} anos",
            month=i18n.fmt_month(m[1]), years=m[2],
        )
    if m := _RE_VALID_IN.match(reason):
        return t(
            "domínio funciona e nenhum erro de entrega; último e-mail recebido deste endereço em {month}",
            month=i18n.fmt_month(m[1]),
        )
    if m := _RE_VALID_BOTH.match(reason):
        return t(
            "domínio funciona e nenhum erro de entrega; você escreveu em {tested} sem erro de entrega;"
            " o último e-mail deste endereço é de {last_in}",
            tested=i18n.fmt_month(m[1]), last_in=i18n.fmt_month(m[2]),
        )
    if m := _RE_VALID_OUT.match(reason):
        return t(
            "domínio funciona e nenhum erro de entrega; você escreveu em {tested},"
            " sem resposta deste endereço e sem erro de entrega",
            tested=i18n.fmt_month(m[1]),
        )
    return reason

# Webmail and internet providers: an address there says nothing about an employer.
FREE_MAIL = frozenset("""
gmail.com googlemail.com hotmail.com hotmail.com.br hotmail.it hotmail.fr hotmail.es hotmail.co.uk
outlook.com outlook.com.br outlook.it outlook.fr outlook.es live.com live.com.br live.it live.fr
live.co.uk msn.com passport.com yahoo.com yahoo.com.br yahoo.it yahoo.fr yahoo.es yahoo.co.uk
yahoo.com.ar yahoo.com.mx ymail.com rocketmail.com aol.com aim.com icloud.com me.com mac.com
protonmail.com protonmail.ch proton.me pm.me tutanota.com tuta.io gmx.com gmx.net gmx.de web.de
mail.com email.com usa.net yandex.com yandex.ru mail.ru zoho.com fastmail.com fastmail.fm hey.com
hushmail.com qq.com 163.com 126.com sina.com naver.com rediffmail.com excite.com lycos.com
netscape.net juno.com compuserve.com prodigy.net earthlink.net comcast.net verizon.net att.net
sbcglobal.net bellsouth.net cox.net charter.net btinternet.com orange.fr wanadoo.fr free.fr
laposte.net sfr.fr neuf.fr terra.es telefonica.net libero.it virgilio.it tiscali.it alice.it tin.it
inwind.it email.it fastwebnet.it katamail.com iol.it uol.com.br bol.com.br terra.com.br ig.com.br
igmail.com.br superig.com.br globo.com globomail.com oi.com.br r7.com zipmail.com.br pop.com.br
click21.com.br brturbo.com.br veloxmail.com.br ibest.com.br itelefonica.com.br uai.com.br
osite.com.br hpg.com.br yahoo.com.au
""".split())
# Hosts whose links in a signature are ads, tools or shared content, not the person.
OTHER_HOSTS = frozenset("""
google.com goo.gl bit.ly t.co tinyurl.com ow.ly microsoft.com aka.ms office.com avast.com avg.com
grisoft.com mcafee.com norton.com symantec.com apple.com facebook.com fb.com instagram.com
youtube.com youtu.be zoom.us dropbox.com mailchimp.com list-manage.com eepurl.com w3.org
blackberry.com android.com whatsapp.com wa.me t.me skype.com
""".split())

_URL = re.compile(
    r"(?:https?://|www\.)[^\s<>()\[\]{}\"'|,]+|\b(?:linkedin\.com/in/|github\.com/|twitter\.com/|x\.com/)[\w.-]+",
    re.I,
)
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}")
_WORD = re.compile(r"[a-zà-öø-ÿ']+")


def _stopwords() -> dict[str, frozenset]:
    lists = {
        "pt": "não você voce é uma isso muito também tambem obrigado obrigada então entao tudo bem ainda já "
              "sim vou meu minha gente pra beijo beijos abraço abraços abs fazer pode estou são sao foi temos "
              "agora depois hoje amanhã ontem coisa onde vocês voces nós",
        "en": "the and you is are of that it for with this have be will thanks thank my we your just can what "
              "about would should they there was were been but not please regards",
        "it": "il che sono per della anche molto grazie ciao questo questa ho hai gli nel perché allora siamo "
              "tutto bene ancora già fatto domani oggi abbiamo sei",
        "es": "el los las pero muy gracias hola usted hay y estoy tienes tengo nosotros también bueno yo qué "
              "muchas mucho saludos",
        "fr": "le les et vous est pas je une des pour avec merci bonjour très nous c'est ce qui du au suis avez "
              "sont cette j'ai oui",
    }
    words = {lang: set(text.split()) for lang, text in lists.items()}
    shared = {w for lang, ws in words.items() for w in ws if any(w in o for l2, o in words.items() if l2 != lang)}
    return {lang: frozenset(ws - shared) for lang, ws in words.items()}


STOPWORDS = _stopwords()


# --- small helpers -----------------------------------------------------------------


def _day(ts) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat() if ts else None


def _years(first, last) -> str | None:
    a, b = (_day(first) or "")[:4], (_day(last) or "")[:4]
    return (a if a == b else f"{a}–{b}") if a and b else (a or b or None)


def _last_year(when: str | None) -> int | None:
    """The last year a fact's `when` names ("2015–2019" -> 2019, "2026" -> 2026)."""
    years = _YEAR.findall(when or "")
    return int(years[-1]) if years else None


def _recency(ts, now: int) -> float:
    return 0.5 ** (max(0, now - ts) / 86400 / HALF_LIFE_DAYS) if ts else 0.0


def _marks(items) -> str:
    return ",".join("?" * len(items))


def _tables(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}


def _optional(con, sql: str, args=()) -> list:
    """Rows from a table another step builds; [] when it is missing or shaped differently."""
    try:
        return con.execute(sql, args).fetchall()
    except sqlite3.OperationalError:
        return []


def _free_mail(domain: str) -> bool:
    return domain in FREE_MAIL or any(domain.endswith("." + d) for d in FREE_MAIL)


def _birthday(raw: str | None) -> str | None:
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 8:
        year, month, day = digits[:4], digits[4:6], digits[6:]
        return f"--{month}-{day}" if year in ("1604", "0000", "1900") else f"{year}-{month}-{day}"
    if len(digits) == 4 and (raw or "").startswith("--"):
        return f"--{digits[:2]}-{digits[2:]}"
    return (raw or "").strip() or None


def _phone_place(e164: str, lang: str | None = None) -> str | None:
    """Country, and region or area code, where the number was issued (people move: weak)."""
    import phonenumbers  # the geocoder data loads on first use (~0.2 s), so only when needed
    from phonenumbers import geocoder

    try:
        number = phonenumbers.parse(e164, None)
    except phonenumbers.NumberParseException:
        return None
    code = lang or i18n.current()
    country = geocoder.country_name_for_number(number, code)
    place = geocoder.description_for_number(number, code)
    if place and country and place != country:
        return f"{place}, {country}"
    return place or country or None


def _digits(phone: str) -> str:
    return re.sub(r"\D", "", phone)


def _clean_url(raw: str) -> str | None:
    url = raw.rstrip(".,;:!?)>]}'\"*")
    if not re.match(r"https?://", url, re.I):
        url = "https://" + url
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().removeprefix("www.")
    except ValueError:
        return None
    path = parts.path.rstrip("/")
    if not host or "." not in host or parts.query or len(path) > 60:
        return None  # tracking links and deep links are content, not the person
    if host.endswith("linkedin.com"):
        m = re.match(r"/in/([^/]+)", path)
        return f"https://www.linkedin.com/in/{m.group(1).lower()}" if m else None
    if host in ("github.com", "twitter.com", "x.com"):
        user = path.strip("/").split("/")[0]
        if not user or "/" in path.strip("/") or user in ("share", "intent", "home", "login"):
            return None
        return f"https://github.com/{user}" if host == "github.com" else f"https://x.com/{user}"
    if _free_mail(host) or any(host == h or host.endswith("." + h) for h in OTHER_HOSTS):
        return None
    if path.count("/") > 1:
        return None
    return f"{parts.scheme.lower()}://{host}{path}"


def _social_link(kind: str, value: str) -> str | None:
    """Profile link for an identity. Twitter identities are account numbers; Facebook ones are
    usually display names (the export has no ids), which give no link."""
    if kind == "linkedin":
        return f"https://www.linkedin.com/in/{quote(value, safe='')}"
    if kind == "twitter":
        return f"https://x.com/i/user/{value}" if value.isdigit() else f"https://x.com/{quote(value.lstrip('@'), safe='')}"
    if kind == "facebook" and value.isdigit():
        return f"https://www.facebook.com/profile.php?id={value}"
    if kind == "instagram" and not value.startswith("name:") and re.fullmatch(r"[A-Za-z0-9._]{1,30}", value.lstrip("@")):
        return f"https://www.instagram.com/{quote(value.lstrip('@'), safe='._')}/"
    # A Facebook identity from the export is a display name: no link leads to that one person
    # (a name search finds anyone with the name), so none is offered.
    return None


# --- the parts of a dossier ---------------------------------------------------------


class _Person:
    """What every part needs: the person's identities and addresses, read once and only when used."""

    def __init__(self, con, row, now: int, tables: set[str] | None = None):
        self.con = con
        self.id, self.uid, self.name, self.is_me, self.merged_by = row
        self.now = now
        self.tables = tables if tables is not None else _tables(con)
        self.idents = con.execute(
            "SELECT i.id, i.kind, i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
            " WHERE pi.person_id = ? ORDER BY i.kind, i.value",
            (self.id,),
        ).fetchall()
        self.ids = [i for i, _, _ in self.idents]
        self.in_ids = _marks(self.ids)
        self.emails = [v for _, k, v in self.idents if k == "email"]
        self.has_mail = {"messages", "message_addresses", "addresses", "message_flags"} <= self.tables
        self.wrong_facts: list[dict] = []   # facts the owner marked wrong (filled by facts())

    @cached_property
    def address_ids(self) -> list[int]:
        if not self.emails or "addresses" not in self.tables:
            return []
        return [r[0] for r in self.con.execute(
            f"SELECT id FROM addresses WHERE email IN ({_marks(self.emails)})", self.emails)]

    @cached_property
    def told(self) -> dict | None:
        """What the owner said, merged over all the person's identities, roles in tag words
        and 'atual'/'passado' (tags.owner_said)."""
        if "profile_overrides" not in self.tables or not self.ids:
            return None
        return tags.owner_said(self.con, self.id)

    @cached_property
    def own_chats(self) -> str:
        """JSON list of the one-to-one chats that are this person's: a chat on a number two
        people share belongs to one of them only (interactions.chat_pairs, as everywhere)."""
        if not self.ids:
            return "[]"
        return json.dumps([r[0] for r in self.con.execute(
            f"SELECT thread_id FROM ({interactions.chat_pairs(self.con, person=':pid')}) WHERE person_id = :pid",
            {"pid": self.id})])

    @cached_property
    def chat_use(self) -> dict[int, tuple]:
        """One-to-one chat use per identity: (n_in, n_out, first_ts, last_ts)."""
        if not self.ids:
            return {}
        return {iid: tuple(rest) for iid, *rest in self.con.execute(
            f"""SELECT cm.identity_id, SUM(m.from_me = 0), SUM(m.from_me = 1), MIN(m.ts), MAX(m.ts)
                FROM chat_members cm JOIN chat_threads t ON t.id = cm.thread_id AND t.is_group = 0
                JOIN chat_messages m ON m.thread_id = t.id
                WHERE cm.identity_id IN ({self.in_ids}) AND t.id IN (SELECT value FROM json_each(?))
                GROUP BY cm.identity_id""",
            (*self.ids, self.own_chats),
        )}

    @cached_property
    def sources(self) -> defaultdict[int, set]:
        """Where each identity was seen: card origins, chat sources, social sources."""
        found: defaultdict[int, set] = defaultdict(set)
        if not self.ids:
            return found
        queries = ["SELECT DISTINCT cm.identity_id, t.source FROM chat_members cm"
                   f" JOIN chat_threads t ON t.id = cm.thread_id WHERE cm.identity_id IN ({self.in_ids})",
                   f"SELECT DISTINCT identity_id, source FROM social_events WHERE identity_id IN ({self.in_ids})"]
        if "cards" in self.tables:
            queries.append("SELECT DISTINCT ci.identity_id, k.origin FROM card_identities ci"
                           f" JOIN cards k ON k.id = ci.card_id WHERE ci.identity_id IN ({self.in_ids})")
        for sql in queries:
            for iid, source in self.con.execute(sql, self.ids):
                found[iid].add(source)
        return found

    @cached_property
    def mail_use(self) -> dict[str, tuple]:
        """Email use per address, from the per-address counts: (n_in, n_out, first_ts, last_ts)."""
        if not self.emails or "address_stats" not in self.tables:
            return {}
        return {email: tuple(rest) for email, *rest in self.con.execute(
            "SELECT ad.email, s.n_in, s.n_out, s.first_ts, s.last_ts FROM addresses ad"
            f" JOIN address_stats s ON s.address_id = ad.id WHERE ad.email IN ({_marks(self.emails)})",
            self.emails,
        )}

    @cached_property
    def email_owner_verdicts(self) -> dict[str, str]:
        if not self.emails or "email_owner" not in self.tables:
            return {}
        lowered = [e.lower() for e in self.emails]
        return {e.lower(): v for e, v in _optional(
            self.con, f"SELECT email, verdict FROM email_owner WHERE email IN ({_marks(lowered)})", lowered)}

    @cached_property
    def owner_added_emails(self) -> set[str]:
        if not self.emails or "owner_identities" not in self.tables:
            return set()
        lowered = [e.lower() for e in self.emails]
        return {e.lower() for (e,) in _optional(
            self.con,
            f"SELECT value FROM owner_identities WHERE kind = 'email' AND value IN ({_marks(lowered)})",
            lowered,
        )}

    @cached_property
    def _email_status_rows(self) -> dict[str, tuple[str, str | None, str | None]]:
        """email -> (status, raw_reason, rule), reading rule when the column exists."""
        if not self.emails or "email_status" not in self.tables:
            return {}
        cols = {r[1] for r in _optional(self.con, "PRAGMA table_info(email_status)")}
        if "rule" in cols:
            return {e: (s, r, rl) for e, s, r, rl in _optional(
                self.con,
                f"SELECT email, status, reason, rule FROM email_status WHERE email IN ({_marks(self.emails)})",
                self.emails)}
        return {e: (s, r, None) for e, s, r in _optional(
            self.con, f"SELECT email, status, reason FROM email_status WHERE email IN ({_marks(self.emails)})",
            self.emails)}

    @cached_property
    def email_status(self) -> dict[str, tuple[str, str | None]]:
        out: dict[str, tuple[str, str | None]] = {}
        for email in self.emails:
            verdict = self.email_owner_verdicts.get(email.lower())
            if verdict in OWNER_EMAIL_REASONS:
                out[email] = (_OWNER_EMAIL_STATUS[verdict], t(OWNER_EMAIL_REASONS[verdict]))
            elif email in self._email_status_rows:
                s, raw_reason, _ = self._email_status_rows[email]
                out[email] = (s, translate_email_reason(raw_reason))
            elif email.lower() in self.owner_added_emails:
                out[email] = ("unknown", t("adicionado por você"))
        return out

    def _email_by_owner(self, email: str) -> bool:
        if self.email_owner_verdicts.get(email.lower()) in OWNER_EMAIL_REASONS:
            return True
        row = self._email_status_rows.get(email)
        if row is None:
            return False
        _, raw_reason, rule = row
        return rule == "owner" or raw_reason in _OWNER_EMAIL_REASON_SET

    @cached_property
    def shut(self) -> list[str]:
        """The apps where the owner blocked or muted this person (social_events 'block' or
        'mute', any source): "do not contact" with the setting `blocked_as_do_not_contact`
        (see campaigns)."""
        if not self.ids:
            return []
        return [r[0] for r in self.con.execute(
            f"SELECT DISTINCT source FROM social_events WHERE identity_id IN ({self.in_ids})"
            " AND kind IN ('block', 'mute') ORDER BY source", self.ids)]

    @cached_property
    def blocked(self) -> set[int]:
        """Identities never to contact: those the owner marked (campaigns' do_not_contact) and,
        when he blocked or muted the person on some app (and the setting
        `blocked_as_do_not_contact` is on), all of them, as a mark does."""
        if self.shut and settings.get("blocked_as_do_not_contact"):
            return set(self.ids)
        if "do_not_contact" not in self.tables or not self.ids:
            return set()
        return {r[0] for r in _optional(
            self.con, f"SELECT identity_id FROM do_not_contact WHERE identity_id IN ({self.in_ids})", self.ids)}

    # -- identities ------------------------------------------------------------------

    @cached_property
    def handles(self) -> dict[int, str]:
        """The @ of each X account, whose identity is only a number."""
        from . import sources_twitter

        return sources_twitter.handles(self.con, [i for i, kind, _ in self.idents if kind == "twitter"])

    def identities(self) -> list[dict]:
        out = []
        for iid, kind, value in self.idents:
            sources = set(self.sources.get(iid, ()))
            status, reason, by_owner = "unknown", None, False
            if kind == "email":
                n_in, n_out, first, last = self.mail_use.get(value, (0, 0, None, None))
                if value in self.mail_use:
                    sources.add("gmail")
                status, reason = self.email_status.get(value, ("unknown", None))
                by_owner = self._email_by_owner(value)
            else:
                n_in, n_out, first, last = self.chat_use.get(iid, (0, 0, None, None))
                if last and self.now - last <= ACTIVE_DAYS * 86400:
                    status, reason = "active", t("última mensagem em {day}", day=_day(last))
            out.append({
                "kind": kind, "value": value, "sources": sorted(sources), "first": _day(first), "last": _day(last),
                "n_in": n_in or 0, "n_out": n_out or 0, "status": status or "unknown", "status_reason": reason,
                "status_by_owner": by_owner,
                "added_by_owner": kind == "email" and value.lower() in self.owner_added_emails,
                **({"handle": self.handles[iid]} if iid in self.handles else {}),
            })
        out.sort(key=lambda d: (d["last"] or "", d["n_in"] + d["n_out"]), reverse=True)
        return out

    # -- names -------------------------------------------------------------------------

    def aliases(self) -> list[str]:
        return self.alias_list

    @cached_property
    def alias_list(self) -> list[str]:
        counts: Counter[str] = Counter()
        if "cards" in self.tables:
            for name, nickname in self.con.execute(
                "SELECT k.name, k.nickname FROM person_cards pc JOIN cards k ON k.id = pc.card_id WHERE pc.person_id = ?",
                (self.id,),
            ):
                counts[person_name(name)] += 5
                counts[(nickname or "").strip()] += 1
        if "message_addresses" in self.tables and self.address_ids:
            for raw, n in self.con.execute(
                f"SELECT name, COUNT(*) FROM message_addresses WHERE address_id IN ({_marks(self.address_ids)})"
                " AND name IS NOT NULL GROUP BY name",
                self.address_ids,
            ):
                counts[person_name(raw)] += n
        seen = {norm_name(self.name or "")}
        out = []
        for alias, _ in counts.most_common():
            key = norm_name(alias)
            if alias and key and key not in seen:
                seen.add(key)
                out.append(alias)
        return out[:MAX_ALIASES]

    # -- facts -------------------------------------------------------------------------

    def _their_emails(self) -> list[str]:
        """Bodies of their own recent personal emails (quotes included; callers cut them)."""
        if not self.has_mail or not self.address_ids:
            return []
        return [body for (body,) in self.con.execute(
            f"""SELECT m.body FROM message_addresses a
                JOIN message_flags f ON f.message_id = a.message_id
                JOIN messages m ON m.id = a.message_id
                WHERE a.address_id IN ({_marks(self.address_ids)}) AND a.role = 'from'
                  AND f.from_me = 0 AND f.is_bulk = 0 AND f.is_spam = 0
                ORDER BY a.message_id DESC LIMIT ?""",
            (*self.address_ids, SAMPLE_EMAILS),
        ) if body]

    def _their_chat_lines(self) -> list[str]:
        if not self.ids:
            return []
        return [text for (text,) in self.con.execute(
            f"""SELECT m.text FROM chat_members cm JOIN chat_threads t ON t.id = cm.thread_id AND t.is_group = 0
                JOIN chat_messages m ON m.thread_id = t.id
                WHERE cm.identity_id IN ({self.in_ids}) AND t.id IN (SELECT value FROM json_each(?))
                  AND m.from_me = 0 AND m.text IS NOT NULL
                ORDER BY m.ts DESC LIMIT ?""",
            (*self.ids, self.own_chats, SAMPLE_CHATS),
        )]

    def facts(self) -> list[dict]:
        """Every fact with its source. Org and title are ordered by how current they are (see
        _current_first); the facts the owner marked wrong (feedback) are left out and kept in
        `wrong_facts`, so his page can take the mark back."""
        facts: list[dict] = []
        seen = set()

        def add(field, value, source, confidence, when=None, url=None, sure=None):
            value = " ".join(str(value or "").split())
            key = (field, norm_name(value) or value.lower(), source)
            if value and key not in seen:
                seen.add(key)
                item = {"field": field, "value": value, "source": source,
                        "confidence": round(confidence, 2), "when": when, "url": url}
                if sure is not None:
                    item["sure"] = bool(sure)
                facts.append(item)

        owner_place_verdict = None
        if not self.is_me and not self.is_org() and self.kind() == kinds.PESSOA and "owner_place" in self.tables:
            from . import places as places_mod

            owner_place_verdict = places_mod.said(self.con, self.id)
            if owner_place_verdict and owner_place_verdict.get("mode") == places_mod.MODE_PLACE and owner_place_verdict.get("country"):
                add(
                    "location",
                    places_mod.format_place(
                        owner_place_verdict["country"],
                        owner_place_verdict.get("region"),
                        owner_place_verdict.get("city"),
                    ),
                    "owner",
                    1.0,
                    sure=True,
                )
        hide_auto_location = bool(owner_place_verdict and owner_place_verdict.get("mode") == "none")

        if self.told and self.told["note"]:
            add("bio", self.told["note"], "owner", 1.0)
        if "cards" in self.tables:
            for origin, file, org, title, city, country, birthday, note in self.con.execute(
                "SELECT k.origin, k.source, k.org, k.title, k.city, k.country, k.birthday, k.note"
                " FROM person_cards pc JOIN cards k ON k.id = pc.card_id WHERE pc.person_id = ?",
                (self.id,),
            ):
                confidence = CARD_CONFIDENCE.get(origin, 0.6)
                # LinkedIn says what someone does on the day of the export.
                when = (_YEAR.findall(file or "") or [None])[-1] if origin == "linkedin" else None
                add("org", org, origin, confidence, when)
                add("title", title, origin, confidence, when)
                if not hide_auto_location:
                    add("location", ", ".join(x.strip() for x in (city, country) if x and x.strip()), origin, confidence)
                add("birthday", _birthday(birthday), origin, confidence)
                if origin in ("agenda", "signal") and note:
                    add("bio", note[:300], origin, confidence)
        if "twitter_profiles" in self.tables and self.ids:
            for handle, bio, website, category, seen_on in self.con.execute(
                f"SELECT handle, bio, website, category, seen_on FROM twitter_profiles WHERE identity_id IN ({self.in_ids})",
                self.ids,
            ):
                page = f"https://x.com/{handle}"
                add("bio", (bio or "")[:300], "twitter", 0.7, seen_on, page)
                add("title", category, "twitter", 0.5, seen_on, page)
                if website and "…" not in website:
                    add("website", f"https://{website}", "twitter", 0.7, seen_on, f"https://{website}")
        for email in self.emails:
            domain = email.rpartition("@")[2]
            if domain and not _free_mail(domain):
                _, _, first, last = self.mail_use.get(email, (0, 0, None, None))
                add("org", domain, "email", 0.4, _years(first, last))
        phone_pt_places: dict[str, str] = {}
        for _, kind, value in self.idents:
            if kind == "phone" and not hide_auto_location:
                place = _phone_place(value)
                add("location", place, "phone", 0.3)
                if place and i18n.current() != i18n.DEFAULT:
                    pt_place = _phone_place(value, i18n.DEFAULT)
                    if pt_place and pt_place != place:
                        phone_pt_places[place] = pt_place
        if "profiles" in self.tables and self.ids and not hide_auto_location:
            for (place,) in _optional(self.con, f"SELECT place FROM profiles WHERE anchor IN ({self.in_ids})", self.ids):
                add("location", place, "model", 0.5)

        owns = [own_text(body[:30000]) for body in self._their_emails()]
        for lang, share in self._languages(owns):
            add("language", lang, "messages", share)
        if (not self.is_me and not self.is_org() and self.kind() == kinds.PESSOA
                and "person_gender" in self.tables and settings.get("estimate_gender")):
            from . import gender

            if g := gender.of_person(self.con, self.id, likely=True):
                add("gender", g["gender"], g["source"], g["confidence"], sure=g["sure"])
        for url, confidence in self._signature_links(owns):
            add("website", url, "signature", confidence)
        # Public profiles found online, by the providers the owner switched on when they ran
        # (see enrich); what a provider fetched stays here after it is switched off.
        from . import enrich, feedback

        for f in enrich.facts(self.con, self.uid):
            if hide_auto_location and f["field"] == "location":
                continue
            add(f["field"], f["value"], f["source"], f["confidence"], f["when"], f.get("url"))
        facts.sort(key=lambda f: (f["source"] != "owner", -f["confidence"]))
        facts = self._current_first(facts)
        wrong = {r for r, v in feedback.verdicts(self.con, self.uid, "fact").items() if v == "errado"}
        kept, self.wrong_facts = [], []
        for f in facts:
            is_wrong = False
            if wrong and f["source"] != "owner":
                is_wrong = feedback.fact_ref(f) in wrong
                if not is_wrong and f["field"] == "location" and f["source"] == "phone":
                    pt_val = phone_pt_places.get(f["value"])
                    is_wrong = bool(pt_val and feedback.fact_ref({**f, "value": pt_val}) in wrong)
            (self.wrong_facts if is_wrong else kept).append(f)
        return kept

    def _current_first(self, facts: list[dict]) -> list[dict]:
        """Org and title facts reordered among themselves (each keeps its place in the list):
        the owner's word first, then those dated within the last CURRENT_YEARS (a LinkedIn
        export, an address in use), then the rest; by confidence, then the newest years.
        An undated address-book card no longer beats a recent dated job, and of several
        company domains the one used lately comes first."""
        year = datetime.fromtimestamp(self.now, timezone.utc).year

        def key(f):
            last = _last_year(f["when"])
            recent = last is not None and last >= year - CURRENT_YEARS
            return (f["source"] != "owner", not recent, -f["confidence"], -(last or 0))

        out = list(facts)
        for field in ("org", "title"):
            places = [n for n, f in enumerate(out) if f["field"] == field]
            for n, f in zip(places, sorted((out[n] for n in places), key=key)):
                out[n] = f
        return out

    def _languages(self, owns: list[str]) -> list[tuple[str, float]]:
        """The languages of the exchange with their share: the one rule of `languages` once
        it has run (no row there: no text that says it, so nothing is said here either; a
        likely answer, from little text, is said with `LIKELY_CONFIDENCE`);
        before that, the stopwords of their own recent messages."""
        from . import languages
        from .text import strip_quotes

        if "person_language" in self.tables:
            found = languages.of_person(self.con, self.id, likely=True)
            if not found:
                return []
            if not found["sure"]:
                return [(found["lang"], languages.LIKELY_CONFIDENCE)]
            return [(lang, share) for lang, share in ((found["lang"], found["share"]),
                                                      (found["second"], found["second_share"]))
                    if lang and (share or 0) >= 0.15]
        hits: Counter[str] = Counter()
        texts = [strip_quotes(text) for text in owns] + self._their_chat_lines()
        for text in texts:
            for word in _WORD.findall(text.lower()):
                for lang, words in STOPWORDS.items():
                    if word in words:
                        hits[lang] += 1
        total = sum(hits.values())
        if total < 15:
            return []
        return [(lang, n / total) for lang, n in hits.most_common() if n / total >= 0.15]

    def _signature_links(self, owns: list[str]) -> list[tuple[str, float]]:
        """Links repeated at the end of their own emails that are clearly theirs: a profile,
        the site of their mail domain, or a site carrying their name. Any other link there is
        usually a footer (an ad, a campaign, a mail tool) that many unrelated senders share."""
        found: Counter[str] = Counter()
        for text in owns:
            lines = [line for line in text.split("\n") if line.strip()]
            tail = "\n".join(lines[-SIGNATURE_LINES:])
            found.update({url for raw in _URL.findall(tail) if (url := _clean_url(raw))})
        domains = {email.rpartition("@")[2] for email in self.emails}
        tokens = {tok for name in (self.name, *self.alias_list) for tok in norm_name(name or "").split() if len(tok) >= 4}
        out = []
        for url, n in found.most_common():
            rest = url.split("://", 1)[1]
            host = rest.split("/", 1)[0]
            if n < 2:
                break
            if "linkedin.com/in/" in url or host in ("github.com", "x.com"):
                out.append((url, 0.8))
            elif any(host == d or host.endswith("." + d) or d.endswith("." + host) for d in domains):
                out.append((url, 0.7))
            elif any(tok in norm_name(rest).replace(" ", "") for tok in tokens):
                out.append((url, 0.8))
        return out[:6]

    # -- relationship --------------------------------------------------------------------

    def closeness(self) -> dict:
        keys = ("today", "peak", "peak_from", "peak_to", "first_day", "last_day", "days")
        row = None
        if "closeness" in self.tables:
            row = self.con.execute(f"SELECT {', '.join(keys)} FROM closeness WHERE person_id = ?", (self.id,)).fetchone()
        return dict(zip(keys, row or (None,) * len(keys)))

    def timeline(self) -> list[dict]:
        years: dict[int, dict] = {}
        for year, channel, n, calls, chars in self.con.execute(
            "SELECT CAST(substr(day, 1, 4) AS INTEGER), channel, SUM(kind != 'call'), SUM(kind = 'call'),"
            " SUM(MIN(chars, ?)) FROM interactions WHERE person_id = ? GROUP BY 1, 2",
            (MESSAGE_CAP_CHARS, self.id),
        ):
            entry = years.setdefault(year, {"year": year, **dict.fromkeys(CHANNELS, 0), "calls": 0, "words": 0})
            entry[channel] = entry.get(channel, 0) + n
            entry["calls"] += calls
            entry["words"] += chars
        if not years:
            return []
        channels = {k for e in years.values() for k in e} - {"year", "calls", "words"}
        out = []
        for year in range(min(years), max(years) + 1):
            entry = years.get(year) or {"year": year, "calls": 0, "words": 0}
            out.append({"year": year, **{c: entry.get(c, 0) for c in sorted(channels, key=_channel_order)},
                        "calls": entry["calls"], "words": round(entry["words"] / CHARS_PER_WORD)})
        return out

    def rhythm(self) -> dict:
        """Relationship rhythm from `interactions` and `closeness`:
        - `curve`: [{year, score}], the closeness as it stood at the end of each year, up to
          today's score (`closeness.yearly`: same rule, same scale; empty when not ranked);
        - `initiations`: who starts conversations over the last 2 years (or None);
        - `reply_time`: median reply time in seconds per side, and the period it comes from:
          `window_years` (the last 2 years) or, when those had too few replies, the years
          `from_year`-`to_year` of the replies used (or None)."""
        empty = {"curve": [], "initiations": None, "reply_time": None}
        if "interactions" not in self.tables:
            return empty
        rows = self.con.execute(
            "SELECT ts, channel, direction, thread_ref FROM interactions WHERE person_id = ? ORDER BY ts ASC",
            (self.id,),
        ).fetchall()
        if not rows:
            return empty

        cutoff_2y = self.now - RHYTHM_WINDOW_YEARS * 365 * 86400
        seen_email_threads: set[str] = set()
        last_ts_by_channel: dict[str, int] = {}
        last_by_stream: dict[str, tuple[int, str]] = {}
        init_me = init_them = 0
        replies: dict[str, list[tuple[int, int]]] = {"out": [], "in": []}  # side -> [(ts, seconds)]

        for ts, channel, direction, thread_ref in rows:
            # Conversation initiations: first message of an email thread, or >= 6h silence on a channel.
            if channel == "email" and thread_ref:
                is_start = thread_ref not in seen_email_threads
                seen_email_threads.add(thread_ref)
            else:
                prev_ts = last_ts_by_channel.get(channel)
                is_start = prev_ts is None or (ts - prev_ts) >= INITIATION_GAP_SEC
            last_ts_by_channel[channel] = ts
            if is_start and ts >= cutoff_2y:
                if direction == "out":
                    init_me += 1
                elif direction == "in":
                    init_them += 1

            # Reply times: direction flips within the same email thread or same channel, up to 7 days.
            stream_key = thread_ref if (channel == "email" and thread_ref) else channel
            if stream_key in last_by_stream:
                prev_ts, prev_dir = last_by_stream[stream_key]
                dt = ts - prev_ts
                if direction != prev_dir and direction in replies and 0 < dt <= MAX_REPLY_SEC:
                    replies[direction].append((ts, dt))
            last_by_stream[stream_key] = (ts, direction)

        # Who initiates conversations (2-year window).
        total_init = init_me + init_them
        initiations = (
            {
                "me": init_me,
                "them": init_them,
                "total": total_init,
                "pct_me": round(init_me / total_init, 3),
                "pct_them": round(init_them / total_init, 3),
                "window_years": RHYTHM_WINDOW_YEARS,
            }
            if total_init > 0 else None
        )

        # Typical (median) reply time per side: the last 2 years, or all the history when they
        # had too few replies, then dated by the years of the replies used.
        def used(side: str) -> list[tuple[int, int]]:
            recent = [r for r in replies[side] if r[0] >= cutoff_2y]
            return recent if len(recent) >= MIN_RECENT_REPLIES else replies[side]

        me_used, them_used = used("out"), used("in")
        both = me_used + them_used
        reply_time = None
        if both:
            years = [datetime.fromtimestamp(ts, timezone.utc).year for ts, _ in both]
            reply_time = {
                "me_sec": int(round(median(dt for _, dt in me_used))) if me_used else None,
                "them_sec": int(round(median(dt for _, dt in them_used))) if them_used else None,
                "me_n": len(me_used),
                "them_n": len(them_used),
                "window_years": RHYTHM_WINDOW_YEARS if all(ts >= cutoff_2y for ts, _ in both) else None,
                "from_year": min(years),
                "to_year": max(years),
            }

        curve = closeness.yearly(self.con, self.id) if "closeness" in self.tables else []
        return {"curve": curve, "initiations": initiations, "reply_time": reply_time}

    def owner_said(self) -> dict | None:
        """{relation, roles: {role: "atual"|"passado"}, note}, the same shape whichever screen or
        command the owner used (the command line stores weights, the page 'atual'/'passado')."""
        told = self.told
        if not told or not (told["relation"] or told["roles"] or told["note"]):
            return None
        return {"relation": told["relation"], "roles": told["roles"], "note": told["note"]}

    def roles(self) -> list[dict]:
        """The roles every screen uses (tags.effective_roles): the owner's, exactly, once he named
        any; otherwise the model's likely tags from its latest run."""
        return tags.effective_roles(self.con, self.id) if self.ids else []

    def is_org(self) -> bool:
        """An organisation, not a person (kinds.py: the owner's word first, then the model and
        the name rules), decided now, so a verdict given since the last rebuild counts."""
        return self.id in kinds.organisations(self.con, [self.id]) if self.ids else False

    def kind(self) -> str:
        """'pessoa', 'organizacao' or 'outro' (kinds.decide_all), decided now."""
        return kinds.decide_all(self.con, [self.id])[self.id][0] if self.ids else kinds.PESSOA

    def groups(self) -> list[dict]:
        if not self.ids:
            return []
        rows = self.con.execute(
            f"""SELECT t.source, t.title,
                       (SELECT COUNT(DISTINCT identity_id) FROM chat_members WHERE thread_id = t.id),
                       (SELECT MAX(ts) FROM chat_messages WHERE thread_id = t.id)
                FROM chat_threads t WHERE t.is_group = 1
                  AND t.id IN (SELECT thread_id FROM chat_members WHERE identity_id IN ({self.in_ids}))""",
            self.ids,
        ).fetchall()
        rows.sort(key=lambda r: r[3] or 0, reverse=True)
        return [{"source": s, "title": title, "n_members": n, "last": _day(last)} for s, title, n, last in rows]

    def lists(self) -> list[dict]:
        """The e-mail lists (people.email_lists) this person wrote to or was copied on with,
        most recent first: {source: 'list', title: the list address, n_messages, first, last}."""
        if not self.address_ids or not {"email_lists", "message_flags"} <= self.tables:
            return []
        marks = _marks(self.address_ids)
        rows = self.con.execute(
            f"""SELECT l.email, COUNT(DISTINCT b.message_id), MIN(m.ts), MAX(m.ts)
                FROM message_addresses b
                JOIN message_addresses a ON a.message_id = b.message_id
                JOIN email_lists l ON l.address_id = a.address_id
                JOIN message_flags f ON f.message_id = b.message_id AND f.is_spam = 0
                JOIN messages m ON m.id = b.message_id
                WHERE b.address_id IN ({marks}) AND b.role IN ('from', 'to', 'cc', 'reply_to')
                  AND l.address_id NOT IN ({marks})
                GROUP BY l.address_id""",
            (*self.address_ids, *self.address_ids),
        ).fetchall()
        rows.sort(key=lambda r: r[3] or 0, reverse=True)
        return [{"source": "list", "title": email, "n_members": None, "n_messages": n, "first": _day(first),
                 "last": _day(last)} for email, n, first, last in rows]

    def mutual(self) -> list[dict]:
        """People this person and the owner both know: members of the same small groups and of
        the same personal email threads. A group or a mail with more than MUTUAL_MAX_RCPT
        people is an audience, not a circle. Organisations, people the owner keeps out of
        contact, and anyone holding one of the owner's own identities are not listed. Ranked
        by what they share, weighted by how close each one is to the owner today."""
        shared: Counter[int] = Counter()
        if self.ids:
            for pid, n in self.con.execute(
                f"""WITH small AS (
                        SELECT cm.thread_id FROM chat_members cm
                        WHERE cm.thread_id IN (SELECT c1.thread_id FROM chat_members c1
                                               JOIN chat_threads t ON t.id = c1.thread_id AND t.is_group = 1
                                               WHERE c1.identity_id IN ({self.in_ids}))
                        GROUP BY cm.thread_id HAVING COUNT(DISTINCT cm.identity_id) <= ?)
                    SELECT pi.person_id, COUNT(DISTINCT cm2.thread_id)
                    FROM small JOIN chat_members cm2 ON cm2.thread_id = small.thread_id
                    JOIN person_identities pi ON pi.identity_id = cm2.identity_id
                    GROUP BY pi.person_id""",
                (*self.ids, MUTUAL_MAX_RCPT),
            ):
                shared[pid] += n
        if self.has_mail and self.address_ids:
            for pid, n in self.con.execute(
                f"""WITH theirs AS (
                        SELECT DISTINCT a.message_id FROM message_addresses a
                        JOIN message_flags f ON f.message_id = a.message_id
                        WHERE a.address_id IN ({_marks(self.address_ids)}) AND a.role IN ('from', 'to', 'cc')
                          AND f.is_bulk = 0 AND f.is_spam = 0 AND f.is_draft = 0 AND f.n_rcpt <= ?)
                    SELECT pi.person_id, COUNT(DISTINCT COALESCE(m.gm_thrid, m.id))
                    FROM theirs JOIN messages m ON m.id = theirs.message_id
                    JOIN message_addresses b ON b.message_id = theirs.message_id AND b.role IN ('from', 'to', 'cc')
                    JOIN addresses ad ON ad.id = b.address_id
                    JOIN identities i ON i.kind = 'email' AND i.value = ad.email
                    JOIN person_identities pi ON pi.identity_id = i.id
                    GROUP BY pi.person_id""",
                (*self.address_ids, MUTUAL_MAX_RCPT),
            ):
                shared[pid] += n
        for pid in self._not_mutual(set(shared)):
            shared.pop(pid, None)
        if not shared:
            return []
        packed = json.dumps(sorted(shared))
        today = dict(self.con.execute(
            "SELECT person_id, today FROM closeness WHERE person_id IN (SELECT value FROM json_each(?))", (packed,))
        ) if "closeness" in self.tables else {}
        top = sorted(shared.items(), key=lambda kv: (-kv[1] * (1 + (today.get(kv[0]) or 0) / 50), -kv[1], kv[0]))
        top = top[:MAX_MUTUAL]
        names = {pid: (uid, name) for pid, uid, name in self.con.execute(
            f"SELECT id, uid, name FROM people WHERE id IN ({_marks(top)})", [pid for pid, _ in top])}
        return [{"uid": names[pid][0], "name": names[pid][1], "n_shared": n, "today": today.get(pid)}
                for pid, n in top if pid in names]

    def _not_mutual(self, pids: set[int]) -> set[int]:
        """Of these people, those never listed as in common: this person, the owner and whoever
        holds one of his identities, organisations (the owner's word first, then the model's),
        and people he keeps out of contact (do_not_contact, or blocked or muted on an app)."""
        if not pids:
            return set()
        packed = json.dumps(sorted(pids))
        within = "pi.person_id IN (SELECT value FROM json_each(?))"
        out = {self.id} | {r[0] for r in self.con.execute(
            f"SELECT DISTINCT pi.person_id FROM person_identities pi WHERE {within} AND pi.identity_id IN"
            " (SELECT o.identity_id FROM person_identities o JOIN people p ON p.id = o.person_id AND p.is_me = 1)",
            (packed,))}
        out |= {r[0] for r in self.con.execute(
            "SELECT id FROM people WHERE is_me = 1 AND id IN (SELECT value FROM json_each(?))", (packed,))}
        out |= kinds.organisations(self.con, pids)
        if "do_not_contact" in self.tables:
            out |= {r[0] for r in self.con.execute(
                f"SELECT DISTINCT pi.person_id FROM do_not_contact d JOIN person_identities pi"
                f" ON pi.identity_id = d.identity_id WHERE {within}", (packed,))}
        if settings.get("blocked_as_do_not_contact"):
            out |= {r[0] for r in self.con.execute(
                f"SELECT DISTINCT pi.person_id FROM social_events e JOIN person_identities pi ON pi.identity_id = e.identity_id"
                f" WHERE e.kind IN ('block', 'mute') AND {within}", (packed,))}
        return out

    # -- optional, from other steps --------------------------------------------------------

    def topics(self) -> list[dict]:
        if not {"person_topics", "topic_clusters"} <= self.tables:
            return []
        # Clusters without a name yet, or judged to have no real subject, say nothing to the owner.
        rows = _optional(self.con, "SELECT c.label, t.share FROM person_topics t JOIN topic_clusters c ON c.id = t.cluster_id"
                                   " WHERE t.uid = ? AND c.label IS NOT NULL AND c.is_noise IS NOT 1"
                                   " ORDER BY t.share DESC LIMIT 12", (self.uid,))
        return [{"label": label, "share": round(share, 3) if share is not None else None} for label, share in rows]

    def story(self) -> dict | None:
        """{text, model, updated, unsupported, lang, target_lang, other_language, rewrite,
        fallback_from, notice, fallback_notice}. `unsupported` lists the kinship, romance or
        partnership claims (familia | romance | socio) the check in `story` found without
        support even after the rewrite: the text must not be shown or reused as fact."""
        if "person_story" not in self.tables:
            return None
        from . import story as story_mod

        cols = {r[1] for r in self.con.execute("PRAGMA table_info(person_story)")}
        if "text" not in cols:
            return None
        flags_sel = ", flags" if "flags" in cols else ", NULL"
        lang_sel = ", lang" if "lang" in cols else ", 'pt'"
        rows = _optional(
            self.con,
            f"SELECT text, model, created_at{flags_sel}{lang_sel} FROM person_story WHERE uid = ? ORDER BY created_at DESC LIMIT 1",
            (self.uid,),
        )
        if not rows or not rows[0][0]:
            return None
        text, model, created, flags, row_lang = rows[0]
        updated = _day(created) if isinstance(created, (int, float)) else (str(created)[:10] if created else None)
        try:
            flags = json.loads(flags) if flags else []
        except ValueError:
            flags = []
        unsupported = [f.split(":", 1)[1] for f in flags if isinstance(f, str) and f.startswith("sem_prova:")]
        low_support = any(isinstance(f, str) and f.split(":", 1)[0] == "pouco_apoio" for f in flags)
        return {
            "text": text,
            "model": model,
            "updated": updated,
            "unsupported": unsupported,
            **({"low_support": True} if low_support else {}),
            **story_mod.status_for(row_lang or "pt"),
        }

    def social(self) -> list[dict]:
        if not self.ids:
            return []
        rows = self.con.execute(
            f"SELECT source, kind, COUNT(*), MIN(ts) FROM social_events WHERE identity_id IN ({self.in_ids})"
            " AND automated = 0 GROUP BY source, kind ORDER BY COUNT(*) DESC",
            self.ids,
        ).fetchall()
        return [{"source": s, "kind": k, "n": n, "first": _day(first)} for s, k, n, first in rows]

    # -- how to reach them now --------------------------------------------------------------

    def best_email(self) -> tuple[str, str, str | None, int | None] | None:
        """-> (address, status, reason, last_ts) of the address to write to, or None: the best
        one by evidence, unless the user prefers a provider (setting `preferred_email_domains`)."""
        return self._preferred(self._email_options)

    def _preferred(self, options: list[tuple]) -> tuple | None:
        """The first address of a preferred provider, when there is one that still works; an
        address the user confirmed comes before that, and only then the first of all."""
        wanted = set(settings.get("preferred_email_domains"))
        if not wanted:
            return options[0] if options else None
        confirmed = [o for o in options if self.email_owner_verdicts.get(o[0].lower()) == "ok"]
        for option in confirmed or options:
            _, _, rule = self._email_status_rows.get(option[0], (None, None, None))
            if option[0].rpartition("@")[2].lower() in wanted and rule not in _MAILBOX_IN_DOUBT:
                return option
        return (confirmed or options or [None])[0]

    @cached_property
    def _email_options(self) -> list[tuple[str, str, str | None, int | None]]:
        """The addresses one may write to, best evidence first; never a dead or blocked one."""
        found = []
        for email in self.emails:
            iid = next(i for i, k, v in self.idents if k == "email" and v == email)
            status, reason = self.email_status.get(email, ("unknown", None))
            status = status or "unknown"
            if iid in self.blocked or status not in STATUS_RANK:
                continue
            n_in, n_out, _, last = self.mail_use.get(email, (0, 0, None, None))
            key = (STATUS_RANK[status], last or 0, (n_in or 0) + (n_out or 0))
            found.append((key, (email, status, reason, last)))
        return [option for _, option in sorted(found, key=lambda f: f[0], reverse=True)]

    def reach(self) -> list[dict]:
        """Ways to reach the person today, best first; none through an app the user no longer
        uses (setting `apps_left`)."""
        out: dict[str, dict] = {}
        left = set(settings.get("apps_left"))

        at = {value: f"@{self.handles[iid]}" for iid, _, value in self.idents if iid in self.handles}

        def offer(channel, value, score, why, link):
            if channel in left:
                return
            if channel == "twitter":   # the @ people know; the link keeps the number, which never changes
                value = at.get(value, value)
            if channel not in out or score > out[channel]["score"]:
                out[channel] = {"channel": channel, "value": value, "score": round(score, 2), "why": why, "link": link}

        if best := self.best_email():
            email, status, reason, last = best
            # E-mail ranks among the channels by its best evidence, whichever address is preferred.
            _, s, _, seen = self._email_options[0]
            score = STATUS_WEIGHT[s] * (0.3 + 0.7 * _recency(seen, self.now))
            st_label = t(STATUS_PT[status])
            if reason and last:
                why = t("e-mail {status} ({reason}); última troca em {day}",
                        status=st_label, reason=reason, day=_day(last))
            elif reason:
                why = t("e-mail {status} ({reason}); nunca trocaram mensagens por ele",
                        status=st_label, reason=reason)
            elif last:
                why = t("e-mail {status}; última troca em {day}", status=st_label, day=_day(last))
            else:
                why = t("e-mail {status}; nunca trocaram mensagens por ele", status=st_label)
            offer("email", email, score, why, f"mailto:{quote(email, safe='@.+_-')}")

        by_kind = defaultdict(list)
        for iid, kind, value in self.idents:
            if iid not in self.blocked:
                by_kind[kind].append((iid, value))

        def phone_for(source: str) -> str | None:
            """The person's phone number known to that messenger, most recently used first."""
            phones = [(self.chat_use.get(iid, (0, 0, None, 0))[3] or 0, value)
                      for iid, value in by_kind["phone"] if source in self.sources.get(iid, ())]
            return max(phones)[1] if phones else None

        used = {iid for iid, _, _ in self.idents if iid not in self.blocked}
        for channel, n_in, n_out, last in self.con.execute(
            "SELECT channel, n_in, n_out, last_ts FROM interaction_channels WHERE person_id = ? AND channel != 'email'",
            (self.id,),
        ):
            # Only channels reached through an identity the owner did not block.
            if not any(channel in self.sources.get(iid, ()) for iid in used):
                continue
            phone = phone_for(channel) if channel in ("whatsapp", "signal", "telegram") else None
            link, value = None, phone
            if channel == "whatsapp" and phone:
                link = f"https://wa.me/{_digits(phone)}"
            elif channel == "signal" and phone:
                link = f"https://signal.me/#p/{phone}"
            elif channel == "telegram":
                if phone:
                    link = f"https://t.me/+{_digits(phone)}"
                elif by_kind["telegram"]:
                    value = by_kind["telegram"][0][1]
                    handle = value.lstrip("@")
                    link = f"tg://user?id={handle}" if handle.isdigit() else f"https://t.me/{quote(handle, safe='')}"
            elif channel in ("linkedin", "facebook", "twitter", "instagram") and by_kind[channel]:
                if channel == "instagram":
                    handle_val = next((v for _i, v in by_kind[channel] if not v.startswith("name:")), None)
                    if handle_val:
                        value = f"@{handle_val.lstrip('@')}"
                        link = _social_link("instagram", handle_val)
                    else:
                        raw_v = by_kind[channel][0][1]
                        value = self.name or raw_v.removeprefix("name:")
                        link = None
                else:
                    value = by_kind[channel][0][1]
                    link = _social_link(channel, value)
            score = 0.95 * (0.25 + 0.75 * _recency(last, self.now))
            if channel == "linkedin":
                score *= 0.6  # read late, and feels like work
            why = tn(n_in + n_out, "{channel}: última conversa em {day} ({n} mensagem)",
                     "{channel}: última conversa em {day} ({n} mensagens)",
                     channel=_source_name(channel), day=_day(last))
            offer(channel, value, score, why, link)

        # The phone itself, and the messengers tied to it even with no conversation there yet:
        # a Signal or WhatsApp account is the phone number.
        phones = sorted(((self.chat_use.get(iid, (0, 0, None, 0))[3] or 0, value) for iid, value in by_kind["phone"]),
                        reverse=True)
        if phones:
            last_used, phone = phones[0]
            recent = _recency(last_used or None, self.now) if last_used else 0.0
            phone_why = t("telefone; usado em {day}", day=_day(last_used)) if last_used else t("telefone salvo")
            offer("phone", phone, 0.3 + 0.4 * recent, phone_why, f"tel:+{_digits(phone)}")
            for channel in ("signal", "whatsapp"):
                # Only a number that came from that app: a contact may hide theirs on Signal.
                own = phone_for(channel)
                if channel not in out and own:
                    link = (f"https://signal.me/#p/+{_digits(own)}" if channel == "signal"
                            else f"https://wa.me/{_digits(own)}")
                    offer(channel, own, 0.25 + 0.3 * recent,
                          t("conta no {channel} pelo telefone", channel=_source_name(channel)), link)

        social_last = dict(self.con.execute(
            f"SELECT source, MAX(ts) FROM social_events WHERE identity_id IN ({self.in_ids}) AND automated = 0"
            " GROUP BY source", self.ids
        )) if self.ids else {}
        # A profile alone is a weak way in: a message there is easily missed.
        for kind, base, plain, dated in (
            ("linkedin", 0.2, N_("conexão no LinkedIn"), N_("conexão no LinkedIn; último sinal em {day}")),
            ("facebook", 0.05, N_("perfil no Facebook"), N_("perfil no Facebook; último sinal em {day}")),
            ("twitter", 0.05, N_("perfil no Twitter"), N_("perfil no Twitter; último sinal em {day}")),
            ("instagram", 0.05, N_("perfil no Instagram"), N_("perfil no Instagram; último sinal em {day}")),
        ):
            for _, value in by_kind[kind][:1]:
                if kind == "instagram" and value.startswith("name:"):
                    continue
                shown = f"@{value.lstrip('@')}" if kind == "instagram" else value
                last = social_last.get(kind)
                why = t(dated, day=_day(last)) if last else t(plain)
                offer(kind, shown, base + 0.15 * _recency(last, self.now), why, _social_link(kind, value))
        return sorted(out.values(), key=lambda r: -r["score"])


def _channel_order(channel: str) -> tuple:
    return (CHANNELS.index(channel) if channel in CHANNELS else len(CHANNELS), channel)


# --- public -----------------------------------------------------------------------


def build(con, person_id: int, now: int | None = None, wrong: list | None = None) -> dict | None:
    """The dossier of one person (see docs/ARCHITECTURE.md); None if there is no such person.
    `wrong`, when a list, receives the facts the owner marked wrong (left out of `facts`),
    for the page that lets him take the mark back."""
    row = con.execute("SELECT id, uid, name, is_me, merged_by FROM people WHERE id = ?", (person_id,)).fetchone()
    if row is None:
        return None
    interactions.ensure(con)
    p = _Person(con, row, int(now or time.time()))
    facts = p.facts()
    if wrong is not None:
        wrong.extend(p.wrong_facts)
    return {
        "uid": p.uid, "person_id": p.id, "name": p.name or "", "aliases": p.aliases(),
        "is_me": bool(p.is_me), "is_org": p.is_org(), "kind": p.kind(),
        "identities": p.identities(),
        "facts": facts,
        "closeness": p.closeness(),
        "timeline": p.timeline(),
        "rhythm": p.rhythm(),
        "roles": p.roles(),
        "owner_said": p.owner_said(),
        "groups": p.groups(),
        "mutual": p.mutual(),
        "topics": p.topics(),
        "story": p.story(),
        "social": p.social(),
        "reach": p.reach(),
        "merge": {"evidence": p.merged_by, "n_identities": len(p.ids)},
    }


def shared_groups(con, person_id: int) -> list[dict]:
    """The group chats and e-mail lists the person is in with the owner, most recent first,
    without building the whole dossier (the review screen asks for it per side of each pair)."""
    row = con.execute("SELECT id, uid, name, is_me, merged_by FROM people WHERE id = ?", (person_id,)).fetchone()
    if row is None:
        return []
    p = _Person(con, row, int(time.time()))
    return sorted(p.groups() + p.lists(), key=lambda g: g["last"] or "", reverse=True)


def by_uid(con, uid: str, now: int | None = None) -> dict | None:
    row = con.execute("SELECT id FROM people WHERE uid = ?", (uid,)).fetchone()
    return build(con, row[0], now) if row else None


# --- the people list ------------------------------------------------------------------

# Bands of closeness for the list: the circles every screen uses, plus "no contact".
def _circles() -> dict[str, str]:
    return {**closeness.circles_sql(), "sem_contato": "c.person_id IS NULL"}


def __getattr__(name: str):
    if name == "CIRCLES":
        return _circles()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
SORTS = {
    "today": "c.today DESC NULLS LAST, c.peak DESC NULLS LAST, volume DESC",
    "peak": "c.peak DESC NULLS LAST, c.today DESC NULLS LAST, volume DESC",
    "last": "last_ts DESC NULLS LAST",
    "name": "p.name = '', p.name COLLATE NOCASE",
    "volume": "volume DESC",
}


def _with_role(con, tables: set[str], role: str) -> list[int]:
    """People whose roles (tags.effective_roles, as the dossier shows them) include this one.
    SQL finds everyone who might (a model tag or an owner's word under any of the names),
    then the shared rule decides, so a guess the owner replaced does not match."""
    tag = OWNER_TO_TAG.get(role, role)
    names = sorted({tag} | {k for k, v in OWNER_TO_TAG.items() if v == tag})
    maybe: set[int] = set()
    if "person_tags" in tables:
        maybe |= {r[0] for r in con.execute(
            "SELECT DISTINCT pi.person_id FROM person_tags t JOIN person_identities pi ON pi.identity_id = t.anchor"
            f" WHERE t.p >= 0.5 AND t.tag IN ({_marks(names)})", names)}
    if "profile_overrides" in tables:
        likes = " OR ".join(["o.roles LIKE ?"] * len(names))
        maybe |= {r[0] for r in con.execute(
            "SELECT DISTINCT pi.person_id FROM profile_overrides o JOIN person_identities pi ON pi.identity_id = o.anchor"
            f" WHERE o.relation IN ({_marks(names)}) OR {likes}", names + [f'%"{n}"%' for n in names])}
    maybe |= {pid for pid, by_tag in tags.estimates_by_person(con).items() if tag in by_tag}
    return sorted(pid for pid in maybe if any(r["tag"] == tag for r in tags.effective_roles(con, pid)))


def list_people(con, q: str | None = None, role: str | None = None, channel: str | None = None,
                circle: str | None = None, sort: str = "today", limit: int = 50, offset: int = 0) -> tuple[int, list[dict]]:
    """One page of the people list -> (total matching, rows). Each row: uid, person_id, name,
    today, peak, last_day, roles (top three), channels (most recent first), email_status
    (of the address one would write to), is_org."""
    interactions.ensure(con)
    tables = _tables(con)
    where, args = ["p.is_me = 0", kinds.PERSON_ONLY], []
    if q and q.strip():
        # By name (accents and case ignored) or by any address, number or profile.
        con.create_function("contacts_norm", 1, lambda s: norm_name(s or ""), deterministic=True)
        by_name = "contacts_norm(p.name) LIKE ? OR " if norm_name(q) else ""
        where.append(f"({by_name}p.id IN (SELECT pi.person_id FROM person_identities pi"
                     " JOIN identities i ON i.id = pi.identity_id WHERE i.value LIKE ?))")
        args += ([f"%{norm_name(q)}%"] if by_name else []) + [f"%{q.strip().lower()}%"]
    if role:
        matching = _with_role(con, tables, role)
        where.append(f"p.id IN ({','.join(str(int(pid)) for pid in matching)})" if matching else "0")
    if channel:
        where.append("p.id IN (SELECT person_id FROM interaction_channels WHERE channel = ?)")
        args.append(channel)
    if circle:
        circles = _circles()
        if circle not in circles:
            raise ValueError(f"circle must be one of {', '.join(circles)}")
        where.append(circles[circle])
    if sort not in SORTS:
        raise ValueError(f"sort must be one of {', '.join(SORTS)}")
    closeness = "LEFT JOIN closeness c ON c.person_id = p.id" if "closeness" in tables else \
        "LEFT JOIN (SELECT NULL AS person_id, NULL AS today, NULL AS peak, NULL AS last_day) c ON 0"
    base = f"FROM people p {closeness} WHERE {' AND '.join(where)}"
    total = con.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
    rows = con.execute(
        f"""SELECT p.id, p.uid, p.name, c.today, c.peak, c.last_day, p.is_me, p.merged_by,
                   COALESCE(p.n_in_personal, 0) + COALESCE(p.n_out, 0) + p.chat_in + p.chat_out AS volume,
                   (SELECT MAX(last_ts) FROM interaction_channels WHERE person_id = p.id) AS last_ts
            {base} ORDER BY {SORTS[sort]} LIMIT ? OFFSET ?""",
        (*args, limit, offset),
    ).fetchall()
    now = int(time.time())
    out = []
    for pid, uid, name, today, peak, last_day, is_me, merged_by, _volume, last_ts in rows:
        person = _Person(con, (pid, uid, name, is_me, merged_by), now, tables)
        best = person.best_email()
        out.append({
            "uid": uid, "person_id": pid, "name": name or "", "today": today, "peak": peak,
            "last_day": last_day or _day(last_ts),
            "roles": [{"tag": r["tag"], "label": r["label"], "when": r["when"], "source": r["source"]}
                      for r in person.roles()[:3]],
            "channels": [c for (c,) in con.execute(
                "SELECT channel FROM interaction_channels WHERE person_id = ? ORDER BY last_ts DESC", (pid,))],
            "email_status": best[1] if best else None,
            "is_org": person.is_org(), "kind": person.kind(),
        })
    return total, out


# --- command line ---------------------------------------------------------------------


def register(sub) -> list[str]:
    p = sub.add_parser("dossier", help=t("mostra tudo o que se sabe de uma pessoa (mostra nomes: rode você mesmo)"))
    p.add_argument("name", help=t("nome (ou parte dele) ou o uid da pessoa"))
    p.add_argument("--json", action="store_true", help=t("o dossiê inteiro em JSON"))
    p.add_argument("--pick", type=int, default=None, help=t("qual das pessoas listadas, quando há homônimos"))
    return ["dossier"]


def run(args) -> None:
    from .classify import find_person

    con = db.connect()
    if con.execute("SELECT 1 FROM people WHERE uid = ?", (args.name,)).fetchone():
        dossier = by_uid(con, args.name)
    else:
        matches = find_person(con, args.name)
        if args.pick and 1 <= args.pick <= len(matches):
            matches = [matches[args.pick - 1]]
        if len(matches) != 1:
            print(t("{name}: ninguém com esse nome.", name=args.name) if not matches
                  else t("{name}: mais de uma pessoa; repita com --pick N:", name=args.name))
            for n, (_, found, _) in enumerate(matches, start=1):
                print(f"  {n}. {found}")
            con.close()
            return
        dossier = build(con, matches[0][0])
    con.close()
    if dossier is None:
        print(t("Pessoa não encontrada."))
    elif args.json:
        print(json.dumps(dossier, ensure_ascii=False, indent=2))
    else:
        print_dossier(dossier)


def print_dossier(d: dict) -> None:
    """The dossier as text. Prints names and addresses: for the owner's own terminal."""
    flags = [x for x, on in ((t("organização"), d.get("kind") == kinds.ORGANIZACAO),
                             (t("não é pessoa"), d.get("kind") == kinds.OUTRO), (t("você"), d["is_me"])) if on]
    print(f"{d['name'] or t('(sem nome)')}  [{d['uid']}]" + (f"  ({', '.join(flags)})" if flags else ""))
    if d["aliases"]:
        print("  " + t("também: {aliases}", aliases=", ".join(d["aliases"])))
    c = d["closeness"]
    if c["today"] is not None:
        print("  " + tn(
            c["days"],
            "proximidade: hoje {today} · auge {peak} ({peak_from} a {peak_to}) · de {first} a {last} · {n} dia de contato",
            "proximidade: hoje {today} · auge {peak} ({peak_from} a {peak_to}) · de {first} a {last} · {n} dias de contato",
            today=f"{c['today']:.0f}", peak=f"{c['peak']:.0f}", peak_from=c["peak_from"], peak_to=c["peak_to"],
            first=c["first_day"], last=c["last_day"],
        ))
    if d["roles"]:
        parts = []
        for r in d["roles"]:
            rlabel = i18n.label("role", r["tag"]) if r.get("tag") else r["label"]
            chunk = rlabel if r["source"] == "owner" else f"{rlabel} {100 * r['p']:.0f}%"
            if r["when"] != "sempre":
                chunk += f" {tx('quando', 'hoje') if r['when'] == 'hoje' else t('no passado')}"
            if r["source"] == "owner":
                chunk += f" {t('(você)')}"
            elif r["source"] == "estimado":
                chunk += f" {t('(provável)')}"
            parts.append(chunk)
        print("  " + t("papéis: {roles}", roles=" · ".join(parts)))
    if d["story"]:
        if d["story"].get("unsupported"):
            print("\n  " + t("[revisar: a história afirma sem prova nos dados: {claims}]",
                             claims=", ".join(d["story"]["unsupported"])))
        print(f"\n  {d['story']['text']}")
    if d["facts"]:
        print("\n" + t("Fatos:"))
        for f in d["facts"]:
            when = f", {f['when']}" if f["when"] else ""
            val = f["value"]
            if f["field"] == "gender":
                val = t("mulher") if val == "f" else t("homem")
                if f.get("sure") is False:
                    val += f" {t('(provável)')}"
            print(f"  {f['field']}: {val}  ({f['source']}, {100 * f['confidence']:.0f}%{when})")
    print("\n" + t("Contatos:"))
    for i in d["identities"]:
        span = t("{first} a {last}", first=i["first"], last=i["last"]) if i["first"] else t("sem uso")
        counts = t("{n_in} recebidas / {n_out} enviadas",
                   n_in=i18n.fmt_num(i["n_in"]), n_out=i18n.fmt_num(i["n_out"]))
        st = t(STATUS_PT[i["status"]]) if i["status"] in STATUS_PT else i["status"]
        print(f"  {i['kind']:<9} {i['value']}  [{', '.join(i['sources'])}]  {span}  {counts}  {st}")
    if d["reach"]:
        print("\n" + t("Como falar agora:"))
        for n, r in enumerate(d["reach"], start=1):
            print(f"  {n}. {_source_name(r['channel'])} {r['value'] or ''}  ({r['score']:.2f}) "
                  f"{r['why']}  {r['link'] or ''}")
    if d["timeline"]:
        print("\n" + t("Ano a ano:"))
        for row in d["timeline"]:
            parts = [f"{_source_name(k)} {i18n.fmt_num(v)}" for k, v in row.items()
                     if k not in ("year", "calls", "words") and v]
            if row["calls"]:
                parts.append(tn(row["calls"], "{n} ligação", "{n} ligações"))
            words = tn(row["words"], "{n} palavra", "{n} palavras")
            print(f"  {row['year']}  " + (" · ".join([*parts, words]) if parts else "-"))
    if d["groups"]:
        print("\n" + t("Grupos em comum: {groups}", groups="; ".join(
            f"{g['title'] or t('(sem título)')} ({_source_name(g['source'])}, {g['n_members']})"
            for g in d["groups"][:15])))
    if d["mutual"]:
        print(t("Pessoas em comum: {people}",
                people=", ".join(f"{m['name'] or m['uid']} ({m['n_shared']})" for m in d["mutual"])))
    if d["topics"]:
        print(t("Temas: {topics}", topics=", ".join(topic["label"] for topic in d["topics"])))
    if d["social"]:
        print(t("Redes: {social}", social=", ".join(f"{s['source']} {s['kind']} {s['n']}" for s in d["social"])))
    if d["owner_said"] and d["owner_said"]["note"]:
        print(t("Sua nota: {note}", note=d["owner_said"]["note"]))
    evidence = d["merge"]["evidence"] or t("uma identidade")
    print(tn(d["merge"]["n_identities"],
             "Junção: {evidence}, {n} identidade",
             "Junção: {evidence}, {n} identidades",
             evidence=evidence))
