"""The words the archive is read with, one table per language (docs/I18N.md, "Dados").

Every rule that reads messages, cards, group titles or names needs words of a language: the
line a mail client writes above a quoted reply, kinship words, desk addresses, bounce
phrases, months. They live here, one data module per language (`pt.py`, `en.py`, `it.py`,
`es.py`; `fr.py` and `de.py` hold the few French and German entries the rules already had;
`neutral.py` holds what belongs to no language: dates, status codes, signs). Each module has
a `TABLES` dict: key -> entries. The functions below join the languages a caller asks for:

    words(key, langs)      -> frozenset of words
    mapping(key, langs)    -> {word: neutral code}
    by_language(key, langs)-> {language: frozenset}, for telling languages apart
    alternation(key, langs)-> "(?:a|b|c)", longest first, for building a regular expression
    pattern(key, langs)    -> that alternation compiled
    compile(template, langs) -> a regular expression with "{key}" placeholders filled in

`langs` is a tuple of codes; None means every table. Which languages a rule reads is its
scope (`langs(scope)`): "archive" (the setting `data_languages`, since one archive mixes
languages), "owner" (the owner's language: his agenda names, his notes), "output" (the one
language a model writes in) and "all" (names and language detection, which do not depend on
the archive's languages). Results are cached per (key, languages).

False friends. An entry can carry a `Note`: `not_in` names languages where the same spelling
means something else ("padre" is a father in Italian and Spanish and a priest in Portuguese),
and `owner_only` marks a word that only means this in the owner's own writing ("Nora", "Tia",
"Mae" are first names elsewhere). By default a lookup keeps every entry, so the rules read
exactly what they read before; `strict=True` drops the entries whose `not_in` language is
being read too, and `owner=False` (the default) drops `owner_only` entries. `alone` marks a
word that names a relative in an agenda entry only when nothing follows it ("Mother" is his
mother, "Mother Teresa" a nun); `flagged(key, langs, "alone")` lists them for the rule.

Protocol markers inside prompts (EU, CONTATO, "(assunto:") are not words of a language: they
live in `contacts.markers` and are never translated.
"""

from __future__ import annotations

import functools
import importlib
import re
from dataclasses import dataclass

LANGS = ("pt", "en", "it", "es")    # the archive languages the owner can switch (setting `data_languages`)
EXTRA = ("fr", "de")                # partial tables, read with every archive until the setting offers them
ALL = LANGS + EXTRA
NEUTRAL = "_"                       # entries of no language, read whatever the languages


@dataclass(frozen=True)
class Note:
    """An entry with a warning. `value` is the word (in a word or pattern list) or the code
    (in a mapping)."""
    value: object
    not_in: tuple[str, ...] = ()    # languages where the same spelling means something else
    owner_only: bool = False        # only in the owner's own words (agenda names, his notes)
    alone: bool = False             # in an agenda name, only on its own: a name after it makes it a title
                                    # or a first name ("Mother Teresa", "Son Nguyen"); see `flagged`
    why: str = ""


@dataclass(frozen=True)
class Key:
    kind: str       # words | map | re (regular-expression fragments)
    scope: str      # archive | owner | output | all | question: whose text it reads (see `langs`)
    what: str


# Every key a table may use. A rule reads its key with the languages of its scope.
KEYS: dict[str, Key] = {
    # --- mail: what a mail client or server writes around what a person wrote (text.py, people.py)
    "mail.quote.attribution": Key("re", "archive", "the line above a quoted reply: 'On <date>, <name> wrote:'"),
    "mail.quote.separator": Key("re", "archive", "the dashed line of a quoted or forwarded message"),
    "mail.outlook.from": Key("words", "archive", "Outlook's quoted header: the sender field"),
    "mail.outlook.to": Key("words", "archive", "Outlook's quoted header: the recipient fields"),
    "mail.outlook.sent": Key("words", "archive", "Outlook's quoted header: the date field"),
    "mail.footer": Key("re", "archive", "a mail client's own line under the text ('Sent from my phone')"),
    "mail.reply_prefix": Key("words", "archive", "a subject's reply or forward prefix ('Re:', 'Fwd:', 'Enc:')"),
    "mail.labels": Key("map", "archive", "a Takeout system label -> sent | draft | spam | trash | chat | inbox"),
    "mail.machine_local": Key("re", "archive", "an address's local part written by a program (no-reply, alerts)"),
    "mail.list_local": Key("re", "archive", "a mailing list's local part (todos@, staff@)"),
    # --- bounces (deliverability.py)
    "bounce.subject": Key("re", "archive", "the subject of a delivery-failure notice"),
    "bounce.full": Key("re", "archive", "a failure because the mailbox is full"),
    "bounce.hard": Key("re", "archive", "a failure because the address does not exist"),
    "bounce.soft": Key("re", "archive", "a temporary failure or a refusal about the message"),
    "bounce.permanent": Key("re", "archive", "any other permanent failure"),
    "bounce.copy_starts": Key("re", "archive", "where a notice's copy of the original message starts"),
    # --- names (resolve.py, relations.py): a name's words come from its culture, not the archive's language
    "names.particles": Key("words", "all", "words inside a name that are no name ('de', 'van', 'della')"),
    "names.titles": Key("words", "all", "titles written with a name ('dr', 'prof', 'mr')"),
    "names.suffix": Key("map", "all", "generational suffixes -> the gender they carry ('filho' m, 'filha' f)"),
    "names.numeral": Key("words", "all", "generational numerals ('ii', 'iii')"),
    # --- gender cues in cards, salutations and first-person messages (gender.py)
    "gender.title": Key("map", "all", "gendered honorific titles written with a name ('dra' f, 'mr' m)"),
    "gender.greeting": Key("map", "archive", "opening 1-to-1 salutations from the owner -> 'f' | 'm'"),
    "gender.self": Key("map", "archive", "first-person words the sender writes of themself -> ('f'|'m', 'strong'|'weak')"),
    # --- kinship and couples (relations.py, roles_estimate.py)
    "group.family_title": Key("re", "archive", "a group chat's title saying it is a family's (prefixes)"),
    "group.household_title": Key("re", "archive", "a group chat's title saying it is a couple's or a home's"),
    "kin.card": Key("map", "archive", "a word on a card naming how its person relates to someone named after it"),
    "kin.connector": Key("words", "archive", "the small word between a kin word and a name ('do', 'of')"),
    "kin.owner": Key("map", "owner", "the owner's word for his own relative -> (category, gender)"),
    "kin.owner_possessive": Key("words", "owner", "'my' in the owner's notes ('minha cunhada')"),
    # --- organisations (orgs.py, relations.py, circles.py)
    "org.business": Key("words", "archive", "a word in a name that makes it a business's"),
    "org.desk_local": Key("words", "archive", "a desk address's local part (contato@, sales@)"),
    "org.not_an_org": Key("words", "archive", "what people write as their organisation when they have none"),
    # --- what the model is shown about a relationship (evidence.py): accent-free, lowercase
    "cues.familia": Key("re", "archive", "words that may show kinship"),
    "cues.socio": Key("re", "archive", "words that may show a business partnership"),
    "cues.romance": Key("re", "archive", "words that may show a romance"),
    "cues.academico": Key("re", "archive", "words that may show academic work together"),
    "cues.prestador": Key("re", "archive", "words that may show a paid service"),
    "cues.equipe": Key("re", "archive", "words that may show someone working for the owner"),
    "cues.colega_trabalho": Key("re", "archive", "words that may show colleagues"),
    "sensitive.romance": Key("re", "archive", "breakups and divorces (on top of cues.romance): never in drafts"),
    "sensitive.money_hr": Key("re", "archive", "billing, debt and firing: never in drafts"),
    "sensitive.health_grief": Key("re", "archive", "health, mental health and grief: never in drafts"),
    # --- telling languages apart (languages.py, campaigns.py): every language, whatever the archive
    "detect.words": Key("words", "all", "everyday words of a language (languages.py votes with them)"),
    "detect.short": Key("words", "all", "a shorter list for loose texts: titles, drafts (campaigns.detect_language)"),
    # --- the owner's questions (memoria.py): his language, pt and en for now
    "dates.months": Key("map", "question", "month names and abbreviations -> 1..12"),
    "question.not_names": Key("words", "question", "capitalised words in a question that are no one's name"),
    "search.stopwords": Key("words", "question", "words that say nothing in a search (on top of question.not_names)"),
    "question.subject_verbs": Key("words", "question", "verbs that make the word left in a people question its subject (did, practise, mention)"),
    "question.mention_verbs": Key("words", "question", "words around a subject in \"people who did / mentioned X\": X is the subject"),
    "question.framing": Key("words", "question", "framing words of wide overview or relationship questions ('importante', 'mudou', 'highlights')"),
    "note.negation": Key("words", "archive", "negation words checked between a dated note and the message lines it cites"),
    "channel.words": Key("map", "question", "how a channel is called -> its code"),
    # --- reading a local model's answer (evaluate.noul): the model may answer in any language
    "model.yes": Key("words", "all", "'yes' as a model's first token; a trailing '*' also takes longer tokens"),
    "model.no": Key("words", "all", "'no' as a model's first token; a trailing '*' also takes longer tokens"),
}

SCOPES = ("archive", "owner", "output", "all", "question")
QUESTION_LANGS = ("pt", "en")       # the languages the owner's questions are read in today (front I7 adds more)


def _table(lang: str) -> dict:
    name = "neutral" if lang == NEUTRAL else lang
    return importlib.import_module(f"{__name__}.{name}").TABLES


def _check_langs(langs) -> tuple[str, ...]:
    if langs is None:
        return ALL
    if isinstance(langs, str):
        langs = (langs,)
    out = tuple(dict.fromkeys(lang for lang in langs if lang in ALL))
    return out


def _unwrap(item) -> tuple[object, Note | None]:
    return (item.value, item) if isinstance(item, Note) else (item, None)


def entries(key: str, lang: str) -> list[tuple[object, object, Note | None]]:
    """The raw entries of one language's table for a key: [(word or fragment, code or None, note)]."""
    if key not in KEYS:
        raise KeyError(f"unknown lexicon key {key!r}")
    raw = _table(lang).get(key)
    if raw is None:
        return []
    if isinstance(raw, dict):
        out = []
        for word, value in raw.items():
            code, note = _unwrap(value)
            out.append((word, code, note))
        return out
    if isinstance(raw, str):
        raw = raw.split()
    out = []
    for item in raw:
        word, note = _unwrap(item)
        out.append((word, None, note))
    return out


def _keep(note: Note | None, langs: tuple[str, ...], owner: bool, strict: bool) -> bool:
    if note is None:
        return True
    if note.owner_only and not owner:
        return False
    return not (strict and any(lang in langs for lang in note.not_in))


@functools.lru_cache(maxsize=None)
def _merged(key: str, langs: tuple[str, ...], owner: bool, strict: bool) -> tuple[tuple[object, object], ...]:
    """(entry, code) of the languages asked plus the neutral table, each entry once: the first
    language in `langs` order wins a conflict (a word two languages map differently)."""
    seen: dict[object, object] = {}
    for lang in (NEUTRAL, *langs):
        for word, code, note in entries(key, lang):
            if word not in seen and _keep(note, langs, owner, strict):
                seen[word] = code
    return tuple(seen.items())


def words(key: str, langs=None, *, owner: bool = False, strict: bool = False) -> frozenset:
    """The entries of `key` in the languages asked (and the neutral ones), as a set."""
    return _words(key, _check_langs(langs), owner, strict)


@functools.lru_cache(maxsize=None)
def _words(key, langs, owner, strict) -> frozenset:
    return frozenset(word for word, _ in _merged(key, langs, owner, strict))


def mapping(key: str, langs=None, *, owner: bool = False, strict: bool = False) -> dict:
    """{entry: code} of `key` in the languages asked (a fresh dict: the caller may keep it)."""
    if KEYS[key].kind != "map":
        raise TypeError(f"{key!r} is a list, not a mapping")
    return dict(_merged(key, _check_langs(langs), owner, strict))


def flagged(key: str, flag: str, langs=None, *, owner: bool = False, strict: bool = False) -> frozenset:
    """The entries of `key` read in these languages whose note sets `flag` ("alone", "owner_only")."""
    return _flagged(key, flag, _check_langs(langs), owner, strict)


@functools.lru_cache(maxsize=None)
def _flagged(key, flag, langs, owner, strict) -> frozenset:
    kept = _words(key, langs, owner, strict)
    return frozenset(word for lang in (NEUTRAL, *langs) for word, _, note in entries(key, lang)
                     if note is not None and getattr(note, flag) and word in kept and _keep(note, langs, owner, strict))


def by_language(key: str, langs=None, *, owner: bool = False, strict: bool = False) -> dict[str, frozenset]:
    """{language: its entries of `key`} (neutral entries left out), for telling languages apart."""
    langs = _check_langs(langs)
    out = {}
    for lang in langs:
        found = frozenset(word for word, _, note in entries(key, lang) if _keep(note, langs, owner, strict))
        if found:
            out[lang] = found
    return out


def _source(key: str, entry: str) -> str:
    return entry if KEYS[key].kind == "re" else re.escape(entry)


@functools.lru_cache(maxsize=None)
def _alternation(key: str, langs: tuple[str, ...], owner: bool, strict: bool) -> str:
    found = [str(entry) for entry, _ in _merged(key, langs, owner, strict)]
    found.sort(key=len, reverse=True)       # stable: equal lengths keep the tables' order
    return "(?:" + "|".join(_source(key, entry) for entry in found) + ")" if found else "(?!)"


def alternation(key: str, langs=None, *, owner: bool = False, strict: bool = False) -> str:
    """The entries of `key` as one non-capturing group of a regular expression, longest first
    (words escaped, fragments as written). Empty: a group that never matches."""
    return _alternation(key, _check_langs(langs), owner, strict)


@functools.lru_cache(maxsize=None)
def _pattern(key, langs, flags, owner, strict) -> re.Pattern:
    return re.compile(_alternation(key, langs, owner, strict), flags)


def pattern(key: str, langs=None, flags: int = 0, *, owner: bool = False, strict: bool = False) -> re.Pattern:
    """`alternation` compiled."""
    return _pattern(key, _check_langs(langs), flags, owner, strict)


_PLACEHOLDER = re.compile(r"\{([a-z][a-z_]*(?:\.[a-z_]+)+)\}")   # "{mail.footer}"; regex counts like {2,} stay


@functools.lru_cache(maxsize=None)
def _compile(template: str, langs: tuple[str, ...], flags: int) -> re.Pattern:
    return re.compile(_PLACEHOLDER.sub(lambda m: _alternation(m.group(1), langs, False, False), template), flags)


def compile(template: str, langs=None, flags: int = 0) -> re.Pattern:  # noqa: A001 - mirrors re.compile
    """A regular expression whose "{key}" placeholders are the keys' alternations in the
    languages asked, compiled once per (template, languages, flags)."""
    return _compile(template, _check_langs(langs), flags)


def langs(scope: str = "archive", lang: str | None = None, key: str | None = None) -> tuple[str, ...]:
    """The languages a rule of this scope reads now:
    - "archive": the setting `data_languages` (the four switchable languages it keeps, in
      LANGS order), plus EXTRA; none kept: the owner's language, else all four;
    - "owner": the owner's language (setting `language`). When the lexicon cannot read it (a
      language with no table for `key`, or, without a key, none of LANGS: French, German), the
      switchable archive languages instead, so his words are still read in some language;
    - "output": `lang`, else the interface's language (`interface_language`, "auto" follows
      `language`);
    - "question": QUESTION_LANGS;
    - "all": every table."""
    from .. import settings

    def archive() -> tuple[str, ...]:
        chosen = settings.get("data_languages")
        kept = tuple(lang for lang in LANGS if lang in chosen)
        if not kept:
            own = settings.get("language")
            kept = (own,) if own in LANGS else LANGS
        return kept

    if scope == "archive":
        return archive() + EXTRA
    if scope == "owner":
        own = settings.get("language")
        readable = own in ALL and (bool(entries(key, own)) if key else own in LANGS)
        return (own,) if readable else archive()
    if scope == "output":
        if lang:
            return (lang,)
        chosen = settings.get("interface_language")
        return (settings.get("language") if chosen == "auto" else chosen,)
    if scope == "question":
        return QUESTION_LANGS
    if scope == "all":
        return ALL
    raise ValueError(f"unknown scope {scope!r}")


def clear_cache() -> None:
    """Forget the joined tables (tests that change a table in place)."""
    for cached in (_merged, _words, _flagged, _alternation, _pattern, _compile):
        cached.cache_clear()
