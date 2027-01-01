"""The interface language: translated text, plurals, coded labels and formats (docs/I18N.md).

The Portuguese text is the key (gettext style): `t("Pessoas")`, `t("Gravado: {label}", label=x)`.
Portuguese is the identity, so it needs no catalog; every other language reads flat JSON
catalogs in `locales/<lang>/<area>.json` (one file per front, so parallel work never edits
the same file), merged per language:

    {"Pessoas": "People",
     "pessoa|pessoas": {"one": "person", "other": "people"},     # tn(n, "pessoa", "pessoas")
     "círculo\\u0004presentes": "present"}                        # tx("círculo", "presentes")

A key without a translation falls back to the Portuguese text (and tests/test_i18n.py fails).
Msgids are always string literals at the call site (t, tx, tn, N_, NX_, msg, msgn), so a test
can find them all; a table of labels keeps msgids marked with N_() and translates them when
shown, never when a module loads (the language changes while the program runs).

Which language: `current()` reads, on every call, the language set for this context
(`using`, one per web request and inherited by background jobs through contextvars), then the
CONTACTS_LANG environment variable, then the `interface_language` preference ("auto" follows
`language`), then Portuguese. `negotiate` picks among the languages offered from any mix of
candidates (an Accept-Language header, "pt_BR.UTF-8", "auto").

Formats (numbers, percentages, dates, months, "há 3 semanas", lists) come from small tables,
never from `locale.setlocale`: that is global to the process, races between the web server's
threads and would break the English dates the importers read.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import json
import os
import re
import threading
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

SUPPORTED = ("pt", "en", "it", "es")
DEFAULT = "pt"
# The languages offered to choose from: those whose catalogs are complete (a test checks it).
OFFERED = ("pt", "en")
# Each language by its own name, as a language switch shows them (never translated).
AUTONYM = {"pt": "Português", "en": "English", "it": "Italiano", "es": "Español"}
# The web page's locale tag for each language (Intl formats, <html lang>).
TAG = {"pt": "pt-BR", "en": "en", "it": "it", "es": "es"}
LOCALES = Path(__file__).parent / "locales"
CTX = "\x04"   # gettext's separator between a context and its msgid

_LANG: contextvars.ContextVar[str | None] = contextvars.ContextVar("contacts_lang", default=None)


def N_(msgid: str, /) -> str:
    """Marks a msgid kept in a table: translated where it is shown, with t()."""
    return msgid


def NX_(context: str, msgid: str, /) -> str:
    """Marks a msgid with a context kept in a table (t() translates the joined key)."""
    return f"{context}{CTX}{msgid}"


# ---------------------------------------------------------------- which language

def offered() -> tuple[str, ...]:
    """The languages the interface can be switched to: their catalogs are complete."""
    return OFFERED


def _codes(value) -> tuple[str, ...]:
    """Language codes in a candidate, best first: "en-US,en;q=0.9,pt;q=0.8" (Accept-Language),
    "pt_BR.UTF-8" (a POSIX locale), "en", "auto" (nothing: the next candidate decides)."""
    return _parse_codes(value) if value and isinstance(value, str) else ()


@functools.lru_cache(maxsize=64)   # every message asks for the language, and the answers are few
def _parse_codes(value: str) -> tuple[str, ...]:
    found = []
    for i, part in enumerate(value.split(",")):
        tag, _, params = part.strip().partition(";")
        q = 1.0
        match = re.search(r"q\s*=\s*([0-9.]+)", params)
        if match:
            try:
                q = float(match[1])
            except ValueError:
                q = 0.0
        code = re.split(r"[-_.@]", tag.strip().lower(), maxsplit=1)[0]
        if q > 0 and re.fullmatch(r"[a-z]{2,3}", code):
            found.append((-q, i, code))
    return tuple(code for _, _, code in sorted(found))


def negotiate(*candidates, among=None) -> str:
    """The first language of the candidates (in order, each in its own preference order) that
    is offered (or in `among`); Portuguese when none is."""
    pool = tuple(among) if among is not None else offered()
    for candidate in candidates:
        for code in _codes(candidate):
            if code in pool:
                return code
    return DEFAULT


def preferred() -> str | None:
    """The language the preferences ask for: `interface_language`, or `language` when it is
    "auto". None when the preferences cannot be read."""
    try:
        from . import settings

        chosen = settings.get("interface_language")
        return settings.get("language") if chosen == "auto" else chosen
    except Exception:   # a broken preferences file never breaks a message
        return None


def current() -> str:
    """The interface language now. Read on every call, never kept at import."""
    lang = _LANG.get()
    if lang:
        return lang
    asked = os.environ.get("CONTACTS_LANG")
    if any(code in offered() for code in _codes(asked)):   # the preferences are not read for nothing
        return negotiate(asked)
    return negotiate(preferred())


@contextlib.contextmanager
def using(lang):
    """Everything inside (and every job started from inside) speaks `lang`, any supported
    language (offered or not: a catalog in progress can be checked this way)."""
    code = negotiate(lang, among=SUPPORTED) if _codes(lang) else current()
    token = _LANG.set(code)
    try:
        yield code
    finally:
        _LANG.reset(token)


# ---------------------------------------------------------------- catalogs

_catalogs: dict[str, dict] = {}
_lock = threading.Lock()


def catalog(lang: str) -> dict:
    """The merged catalog of a language ({} for Portuguese, the identity). Read once."""
    if lang == DEFAULT or lang not in SUPPORTED:
        return {}
    with _lock:
        if lang not in _catalogs:
            merged: dict = {}
            folder = LOCALES / lang
            for file in sorted(folder.glob("*.json")) if folder.is_dir() else ():
                data = json.loads(file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    merged.update(data)
            _catalogs[lang] = merged
        return _catalogs[lang]


def reload() -> None:
    """Forget the catalogs read (tests that write one)."""
    with _lock:
        _catalogs.clear()


def _lookup(key: str):
    lang = current()
    return catalog(lang).get(key) if lang != DEFAULT else None


def _bare(key: str) -> str:
    return key.rsplit(CTX, 1)[-1]


_FIELD = re.compile(r"\{(\w+)\}")


def _fill(text: str, params: dict) -> str:
    if not params:
        return text

    def one(m: re.Match) -> str:
        if m[1] not in params:
            return m[0]
        value = params[m[1]]
        return render(value) if _is_msg(value) else str(value)
    return _FIELD.sub(one, text)


def t(msgid: str, /, **params) -> str:
    """The text in the current language, with {name} filled from `params`."""
    hit = _lookup(msgid)
    return _fill(hit if isinstance(hit, str) and hit else _bare(msgid), params)


def tx(context: str, msgid: str, /, **params) -> str:
    """t() for a short word that means different things ("presentes" as a circle)."""
    return t(f"{context}{CTX}{msgid}", **params)


def plural_one(n) -> bool:
    """The "one" form: n == 1 in Portuguese, English, Italian and Spanish ("0 pessoas")."""
    try:
        return float(n) == 1
    except (TypeError, ValueError):
        return False


def tn(n, one: str, other: str, /, **params) -> str:
    """The singular or plural sentence for `n`; {n} is the number, formatted."""
    form = "one" if plural_one(n) else "other"
    hit = _lookup(f"{one}|{other}")
    text = hit.get(form) if isinstance(hit, dict) else None
    params.setdefault("n", fmt_num(n))
    return _fill(text or (one if form == "one" else other), params)


# ---------------------------------------------------------------- messages that travel

def msg(msgid: str, /, **params) -> dict:
    """A message to translate where it is shown: {"k": msgid, "a": params}, JSON-safe (the
    params must be: numbers, text, other messages). Store or send this, not the text."""
    return {"k": msgid, "a": params}


def msgn(n, one: str, other: str, /, **params) -> dict:
    """A message whose sentence depends on a count: rendered with tn()."""
    return {"k": [one, other], "a": {**params, "n": n}}


def _is_msg(value) -> bool:
    return isinstance(value, dict) and "k" in value


def render(m, lang: str | None = None) -> str:
    """The text of a message in the current language (or `lang`). A plain string is already
    text (older rows, data) and passes through as it is."""
    if lang:
        with using(lang):
            return render(m)
    if m is None:
        return ""
    if not _is_msg(m):
        return m if isinstance(m, str) else str(m)
    args = dict(m.get("a") or {})
    key = m["k"]
    if isinstance(key, (list, tuple)) and len(key) == 2:
        n = args.pop("n", 0)
        return tn(n, key[0], key[1], **args)
    return t(str(key), **args)


# ---------------------------------------------------------------- coded vocabulary

# Codes travel between server and screen; these tables give each its Portuguese msgid.
LABELS: dict[str, dict[str, str]] = {
    "role": {
        "familia": N_("família"), "amigo": N_("amigo"), "romance": N_("relacionamento"), "socio": N_("sócio"),
        "equipe": N_("equipe"), "colega": N_("colega"), "academico": N_("acadêmico"),
        "negocios": N_("relação de negócios"), "prestador": N_("prestador de serviço"), "conhecido": N_("conhecido"),
        "nao_pessoa": N_("não é pessoa"), "organizacao": N_("organização"), "cliente": N_("cliente"),
        "colega_de_trabalho": N_("colega de trabalho"), "colega_de_estudo": N_("colega de estudo"),
        "conjuge_ou_namoro": N_("relacionamento"), "prestador_de_servico": N_("prestador de serviço"),
        "desconhecido": N_("nenhum destes papéis"),
    },
    "circle": {
        "proximos": NX_("círculo", "próximos"), "presentes": NX_("círculo", "presentes"),
        "passado": NX_("círculo", "passado"), "distantes": NX_("círculo", "distantes"),
    },
    "channel": {
        "email": N_("e-mail"), "phone": N_("telefone"), "calls": N_("ligações"), "sms": "SMS/iMessage",
        "gmail": "Gmail", "whatsapp": "WhatsApp", "signal": "Signal", "telegram": "Telegram", "linkedin": "LinkedIn",
        "facebook": "Facebook", "twitter": "Twitter/X", "instagram": "Instagram", "icq": "ICQ",
    },
    "email_status": {
        "active": N_("ativo"), "valid": N_("válido"), "unknown": N_("incerto"), "stale": N_("velho"),
        "dead": N_("morto"), "none": N_("sem e-mail"),
    },
    "language": {
        "pt": N_("português"), "en": N_("inglês"), "es": N_("espanhol"), "it": N_("italiano"),
        "fr": N_("francês"), "de": N_("alemão"), "auto": N_("automática"),
    },
}


def label(domain: str, code) -> str:
    """The name of a code in the current language ("role", "familia" -> "família"); an unknown
    code is shown as it is."""
    key = LABELS.get(domain, {}).get(code)
    return t(key) if key else ("" if code is None else str(code))


# ---------------------------------------------------------------- formats

_FORMAT = {
    "pt": {"dec": ",", "group": ".", "min_group": 1, "pct": "%",
           "mon": "jan fev mar abr mai jun jul ago set out nov dez".split(),
           "month": "janeiro fevereiro março abril maio junho julho agosto setembro outubro novembro dezembro".split(),
           "short": "{d} {mon} {y}", "long": "{d} de {month} de {y}", "mon_y": "{mon} {y}", "month_y": "{month} de {y}"},
    "en": {"dec": ".", "group": ",", "min_group": 1, "pct": "%",
           "mon": "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(),
           "month": "January February March April May June July August September October November December".split(),
           "short": "{mon} {d}, {y}", "long": "{month} {d}, {y}", "mon_y": "{mon} {y}", "month_y": "{month} {y}"},
    "it": {"dec": ",", "group": ".", "min_group": 1, "pct": "%",
           "mon": "gen feb mar apr mag giu lug ago set ott nov dic".split(),
           "month": "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre".split(),
           "short": "{d} {mon} {y}", "long": "{d} {month} {y}", "mon_y": "{mon} {y}", "month_y": "{month} {y}"},
    "es": {"dec": ",", "group": ".", "min_group": 2, "pct": " %",
           "mon": "ene feb mar abr may jun jul ago sept oct nov dic".split(),
           "month": "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split(),
           "short": "{d} {mon} {y}", "long": "{d} de {month} de {y}", "mon_y": "{mon} {y}", "month_y": "{month} de {y}"},
}


def _fmt() -> dict:
    return _FORMAT.get(current(), _FORMAT[DEFAULT])


def fmt_num(x, digits: int = 0) -> str:
    """1234.5 -> "1.234,5" (pt), "1,234.5" (en); rounding half up, like the page; None -> "–"."""
    if x is None:
        return "–"
    try:
        value = Decimal(str(x)).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return str(x)
    f = _fmt()
    sign = "-" if value < 0 and value != 0 else ""
    whole, _, frac = f"{abs(value):.{digits}f}".partition(".")
    if len(whole) >= 4 + f["min_group"] - 1:
        head = len(whole) % 3 or 3
        whole = f["group"].join([whole[:head]] + [whole[i:i + 3] for i in range(head, len(whole), 3)])
    return sign + whole + (f["dec"] + frac if frac else "")


def fmt_pct(p, digits: int = 0) -> str:
    """0.42 -> "42%" ("42 %" in Spanish); None -> "–"."""
    return "–" if p is None else fmt_num(p * 100, digits) + _fmt()["pct"]


def _parts(value) -> tuple[int | None, int | None, int | None]:
    if isinstance(value, datetime):
        return value.year, value.month, value.day
    if isinstance(value, date):
        return value.year, value.month, value.day
    m = re.match(r"(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?", str(value or ""))
    if not m:
        return None, None, None
    return int(m[1]), (int(m[2]) if m[2] else None), (int(m[3]) if m[3] else None)


def fmt_month(value, long: bool = False) -> str:
    """"2015-03" -> "mar 2015" ("março de 2015" when long); a year alone stays a year."""
    y, m, _ = _parts(value)
    if y is None:
        return "–"
    if not m:
        return str(y)
    f = _fmt()
    return (f["month_y"] if long else f["mon_y"]).format(mon=f["mon"][m - 1], month=f["month"][m - 1], y=y)


def fmt_date(value, style: str = "short") -> str:
    """An ISO day (or date) in the current language. style: "short" ("3 mar 2015", "Mar 3,
    2015"), "long" ("3 de março de 2015", "March 3, 2015"), "month" or "year". A value with
    no day is shown as its month; with no month, as its year."""
    y, m, d = _parts(value)
    if y is None:
        return "–"
    if style == "year" or not m:
        return str(y)
    if style == "month" or not d:
        return fmt_month(value if d is None else f"{y:04d}-{m:02d}", long=style == "long")
    f = _fmt()
    return f["long" if style == "long" else "short"].format(d=d, mon=f["mon"][m - 1], month=f["month"][m - 1], y=y)


def fmt_ago(value, today: date | None = None) -> str:
    """How long ago, the way the page says it: "esta semana", "há 3 sem.", "há 2 meses",
    "há 3 anos". `value`: a number of days, or an ISO day / date."""
    if value is None or value == "":
        return "–"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        days = int(value)
    else:
        y, m, d = _parts(value)
        if y is None:
            return "–"
        days = ((today or date.today()) - date(y, m or 1, d or 1)).days
    if days < 7:
        return t("esta semana")
    if days < 30:
        return tn(days // 7, "há {n} sem.", "há {n} sem.")
    if days < 365:
        return tn(days // 30, "há {n} mês", "há {n} meses")
    return tn(days // 365, "há {n} ano", "há {n} anos")


def join(items, last: str = "and") -> str:
    """["a", "b", "c"] -> "a, b e c" (pt), "a, b and c" (en); last="or" -> "a, b ou c"."""
    items = [str(i) for i in items if i is not None and str(i) != ""]
    if len(items) < 2:
        return items[0] if items else ""
    head, tail = ", ".join(items[:-1]), items[-1]
    return t("{a} ou {b}", a=head, b=tail) if last == "or" else t("{a} e {b}", a=head, b=tail)
