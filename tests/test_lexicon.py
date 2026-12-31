"""The lexicon (src/contacts/lexicon/): the words the archive is read with, one table per
language, joined for the languages each rule reads (docs/I18N.md, "Data").

Moving the tables there changed nothing for today's archives: the tables as they were
(tests/lexicon_legacy.py, frozen copies) and the lexicon give the same results on a corpus of
invented examples (generated from every entry, plus hand-written mail), and the default demo
builds the same people, organisations, languages, roles and relations as before the move (a
fingerprint taken then). Everything here is invented."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import math
import re
import time
import unicodedata
from datetime import date, datetime, timezone

import pytest

try:
    from re import _parser as sre_parse
except ImportError:  # Python < 3.11
    import sre_parse

import lexicon_legacy as OLD
from contacts import lexicon, settings
from contacts.lexicon import ALL, KEYS, LANGS, NEUTRAL, Note


@pytest.fixture(autouse=True)
def _fresh_cache():
    lexicon.clear_cache()
    yield
    lexicon.clear_cache()


# --- a corpus from the entries themselves ------------------------------------------------------

_CATEGORY = {"CATEGORY_DIGIT": "7", "CATEGORY_WORD": "a", "CATEGORY_SPACE": " ", "CATEGORY_NOT_DIGIT": "a",
             "CATEGORY_NOT_WORD": "-", "CATEGORY_NOT_SPACE": "a"}


def _expand(parsed, cap: int = 6) -> list[str]:
    outs = [""]
    for op, av in parsed:
        options = _options(str(op), av, cap)
        outs = list(dict.fromkeys(a + b for a in outs for b in options))[:cap]
    return outs


def _options(op: str, av, cap: int) -> list[str]:
    if op == "LITERAL":
        return [chr(av)]
    if op in ("NOT_LITERAL", "ANY"):
        return ["x"]
    if op == "IN":
        if any(str(o) == "NEGATE" for o, _ in av):
            return ["x"]
        found = []
        for o, a in av:
            if str(o) == "LITERAL":
                found.append(chr(a))
            elif str(o) == "RANGE":
                found.append(chr(a[0]))
            elif str(o) == "CATEGORY":
                found.append(_CATEGORY.get(str(a), "a"))
        return found[:2] or ["x"]
    if op in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
        lo, hi, sub = av
        inner = _expand(sub, cap)[:2]
        return [s * n for n in sorted({lo, min(lo + 1, hi)}) for s in inner]
    if op == "SUBPATTERN":
        return _expand(av[-1], cap)
    if op == "BRANCH":
        return [s for branch in av[1] for s in _expand(branch, cap)][:cap]
    if op in ("AT", "ASSERT", "ASSERT_NOT"):
        return [""]
    if op == "CATEGORY":
        return [_CATEGORY.get(str(av), "a")]
    raise AssertionError(f"no sample for {op}")


def samples(fragment: str) -> list[str]:
    """A few strings a regular-expression fragment matches (or nearly: assertions are skipped)."""
    return _expand(sre_parse.parse(fragment))


def entries_of(key: str) -> list[str]:
    """Every entry of a key in every table, as a fragment (words escaped)."""
    out = []
    for lang in (NEUTRAL, *ALL):
        for entry, _, _ in lexicon.entries(key, lang):
            out.append(entry if KEYS[key].kind == "re" else re.escape(str(entry)))
    return out


def corpus(*keys: str, extra: tuple[str, ...] = ()) -> list[str]:
    """Texts built around samples of every entry of the keys: alone, in a sentence, glued to
    letters, upper and capitalised, on their own line, quoted, and in pairs."""
    seeds = [s for key in keys for fragment in entries_of(key) for s in samples(fragment)] + list(extra)
    texts = []
    for s in seeds:
        texts += [s, s.upper(), s.capitalize(), f"ontem {s} chegou.", f"x{s}", f"{s}x", f"\n{s}\n", f"> {s}",
                  f"Hi,\n\n{s}\nbye", f"-- {s} --"]
    texts += [f"{a} {b}" for a, b in zip(seeds, seeds[1:])] + [f"{a}\n{b}" for a, b in zip(seeds, seeds[3:])]
    return list(dict.fromkeys(texts))


def spans(pattern: re.Pattern, text: str) -> list[tuple[int, int, str]]:
    return [(m.start(), m.end(), m.group(0)) for m in pattern.finditer(text)]


def first(pattern: re.Pattern, text: str) -> int | None:
    m = pattern.search(text)
    return m.start() if m else None


def plain(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).lower()


ARCHIVE = lexicon.LANGS + lexicon.EXTRA      # what the archive scope reads by default


# --- joining languages -------------------------------------------------------------------------

def test_words_join_the_languages_asked_and_the_neutral_ones():
    pt = lexicon.words("org.not_an_org", ("pt",))
    en = lexicon.words("org.not_an_org", ("en",))
    assert "autonomo" in pt and "autonomo" not in en and "retired" in en and "retired" not in pt
    assert "" in pt and "" in en and "n a" in pt          # neutral entries come with any language
    assert lexicon.words("org.not_an_org", ("pt", "en")) == pt | en
    assert lexicon.words("org.not_an_org") == lexicon.words("org.not_an_org", ALL)
    assert lexicon.words("org.not_an_org", "pt") == pt   # one code alone is a language too
    assert lexicon.mapping("mail.labels", ("it",))["posta inviata"] == "sent"
    assert "lixeira" not in lexicon.mapping("mail.labels", ("it",))
    split = lexicon.by_language("detect.words", ("pt", "en"))
    assert set(split) == {"pt", "en"} and "você" in split["pt"] and "the" in split["en"]
    with pytest.raises(KeyError):
        lexicon.words("no.such.key")
    with pytest.raises(TypeError):
        lexicon.mapping("org.business")


def test_a_word_two_languages_read_differently_goes_to_the_first_asked(monkeypatch):
    from contacts.lexicon import it

    monkeypatch.setitem(it.TABLES, "kin.card", {**it.TABLES["kin.card"], "nora": "x"})
    lexicon.clear_cache()
    assert lexicon.mapping("kin.card", ("pt", "it"))["nora"] == "nora"
    assert lexicon.mapping("kin.card", ("it", "pt"))["nora"] == "x"


def test_an_alternation_is_longest_first_with_words_escaped():
    sent = lexicon.alternation("mail.outlook.sent", ("pt",))
    assert sent.startswith("(?:") and sent.index("Enviada") < sent.index("Data")
    assert sent.index(re.escape("Enviada em")) < sent.index("|Enviada|")      # "Enviada em" before "Enviada"
    business = lexicon.pattern("org.business", ("pt",))
    assert business.fullmatch("s.a.") and not business.fullmatch("sxax")     # a word is a word, not a pattern
    nothing = lexicon.pattern("kin.owner_possessive", ("fr",))               # no entry: never matches
    assert nothing.pattern == "(?!)" and not nothing.search("anything at all")


def test_compile_fills_the_keys_and_leaves_regular_counts_alone():
    line = r"^-{2,} ?{mail.quote.separator} ?-{2,}$"
    assert lexicon.compile(line, ("en",), re.M).search("hi\n---- Original Message ----")
    assert not lexicon.compile(line, ("pt",), re.M).search("hi\n---- Original Message ----")
    assert lexicon.compile(line, ("pt",), re.M).search("----- Mensagem original -----")
    assert lexicon.compile(r"a{2}b", ("pt",)).fullmatch("aab")
    with pytest.raises(KeyError):
        lexicon.compile(r"{no.such.key}", ("pt",))


def test_results_are_cached_per_key_and_languages():
    assert lexicon.pattern("bounce.hard", ("pt", "en"), re.I) is lexicon.pattern("bounce.hard", ("pt", "en"), re.I)
    assert lexicon.pattern("bounce.hard", ("pt",), re.I) is not lexicon.pattern("bounce.hard", ("pt", "en"), re.I)
    assert lexicon.words("names.titles") is lexicon.words("names.titles")
    template = r"^{mail.footer}[^\n]*$"
    assert lexicon.compile(template, ARCHIVE, re.M) is lexicon.compile(template, ARCHIVE, re.M)
    before = lexicon._merged.cache_info().hits
    lexicon.mapping("kin.card", ("pt",))
    lexicon.mapping("kin.card", ("pt",))
    assert lexicon._merged.cache_info().hits > before
    lexicon.mapping("kin.card", ("pt",))["pai"] = "changed"          # a caller's copy, not the cache
    assert lexicon.mapping("kin.card", ("pt",))["pai"] == "pai"


# --- false friends -----------------------------------------------------------------------------

def test_a_false_friend_is_read_unless_strict_and_the_other_language_is_read():
    assert lexicon.mapping("kin.card")["padre"] == "pai"                       # as before: father
    assert "padre" not in lexicon.mapping("kin.card", ("pt", "it"), strict=True)  # a priest in Portuguese
    assert lexicon.mapping("kin.card", ("it", "es"), strict=True)["padre"] == "pai"
    family = lexicon.compile(r"\b({cues.familia})\b", ("pt", "it"))
    assert family.search("o papa visitou") and family.search("ciao papa")      # not strict: as before
    strict = lexicon.pattern("cues.familia", ("pt", "it"), strict=True)
    assert not strict.fullmatch("papa") and strict.fullmatch("mamma")


def test_an_owner_only_word_needs_the_owners_own_writing():
    pt = ("pt",)
    assert lexicon.mapping("kin.owner", pt, owner=True)["nora"] == ("genro", "f")
    assert "nora" not in lexicon.mapping("kin.owner", pt) and "tia" not in lexicon.mapping("kin.owner", pt)
    assert lexicon.mapping("kin.owner", pt)["cunhada"] == ("cunhado", "f")


def test_the_known_false_friends_carry_their_warning():
    def note(lang, key, word):
        found = [n for w, _, n in lexicon.entries(key, lang) if w == word]
        assert found and found[0] is not None, (lang, key, word)
        return found[0]

    for lang in ("it", "es"):
        assert note(lang, "kin.card", "padre").not_in == ("pt",)
        assert note(lang, "kin.card", "madre").not_in == ("pt",)
    assert note("it", "cues.familia", "papa").not_in == ("pt",)
    assert set(note("pt", "cues.familia", "mano").not_in) == {"es", "it"}
    assert set(note("pt", "kin.owner", "mano").not_in) == {"es", "it"}
    for word in ("nora", "tia", "mae"):
        assert note("pt", "kin.owner", word).owner_only
    for word in ("ago", "set", "out"):
        assert note("pt", "dates.months", word).not_in == ("en",)
    assert note("pt", "dates.months", "mar").why


# --- the tables are well formed ----------------------------------------------------------------

def _tables():
    for lang in (NEUTRAL, *ALL):
        yield lang, lexicon._table(lang)


def test_every_table_key_is_registered_and_of_its_kind():
    used = set()
    for lang, tables in _tables():
        for key, value in tables.items():
            assert key in KEYS, (lang, key)
            used.add(key)
            kind = KEYS[key].kind
            assert isinstance(value, dict) == (kind == "map"), (lang, key)
            for entry, code, note in lexicon.entries(key, lang):
                if note:
                    assert set(note.not_in) <= set(ALL) and lang not in note.not_in, (lang, key, entry)
                if kind == "re":
                    re.compile(entry)
                if kind == "map":
                    assert code is not None, (lang, key, entry)
    assert used == set(KEYS), set(KEYS) - used                  # no key without a single entry
    assert {k.scope for k in KEYS.values()} <= set(lexicon.SCOPES)


def test_no_word_means_two_things_in_two_languages_unless_flagged():
    for key, spec in KEYS.items():
        if spec.kind != "map":
            continue
        seen: dict[str, list] = {}
        for lang in ALL:
            for word, code, note in lexicon.entries(key, lang):
                seen.setdefault(word, []).append((lang, code, note))
        for word, found in seen.items():
            for lang_a, code_a, note_a in found:
                for lang_b, code_b, note_b in found:
                    if code_a != code_b:
                        warned = (note_a and lang_b in note_a.not_in) or (note_b and lang_a in note_b.not_in)
                        assert warned, f"{key}: {word!r} is {code_a} in {lang_a} and {code_b} in {lang_b}"


def test_tables_read_against_flattened_text_are_flattened():
    flat_keys = [k for k in KEYS if k.split(".")[0] in ("names", "kin", "cues", "sensitive", "question", "search",
                                                        "dates", "channel")] + ["org.not_an_org"]
    for lang, tables in _tables():
        for key in flat_keys:
            for entry, _, _ in lexicon.entries(key, lang):
                assert plain(str(entry)) == str(entry), (lang, key, entry)


# --- which languages a rule reads --------------------------------------------------------------

def test_each_scope_reads_its_languages():
    assert lexicon.langs("archive") == ("pt", "en", "it", "es", "fr", "de")
    assert lexicon.langs("owner") == ("pt",) and lexicon.langs("output") == ("pt",)
    assert lexicon.langs("question") == ("pt", "en") and lexicon.langs("all") == ALL
    assert lexicon.langs("output", "it") == ("it",)
    settings.save({"data_languages": ["es", "pt"], "language": "en"})
    assert lexicon.langs("archive") == ("pt", "es", "fr", "de")      # in LANGS order, whatever the file's
    assert lexicon.langs("owner") == ("en",) and lexicon.langs("output") == ("en",)   # interface "auto"
    settings.save({"interface_language": "es"})
    assert lexicon.langs("output") == ("es",)
    settings.save({"data_languages": []})                            # none: the owner's language
    assert lexicon.langs("archive") == ("en", "fr", "de")
    with pytest.raises(ValueError):
        lexicon.langs("everything")


def test_turning_a_language_off_removes_its_words():
    from contacts import evidence, identity, relations, text

    italian = "Ciao!\n\nIl giorno 3 marzo 2020, Ana <ana@posta.example> ha scritto:\n> vecchio testo"
    portuguese = "Oi!\n\nEm 3 de março de 2020, Ana <ana@correio.example> escreveu:\n> texto antigo"
    assert text.strip_quotes(italian) == "Ciao!" and text.strip_quotes(portuguese) == "Oi!"
    assert identity.label_kind("Posta inviata") == "sent"
    assert evidence.cue_patterns()["familia"].search("mio fratello arriva")
    assert evidence.is_sensitive("e il divorce?")

    settings.save({"data_languages": ["pt", "es"]})
    assert "ha scritto:" in text.strip_quotes(italian)               # Italian no longer cut...
    assert text.strip_quotes(portuguese) == "Oi!"                    # ...Portuguese still is
    assert identity.label_kind("Posta inviata") is None and identity.label_kind("Enviados") == "sent"
    assert not evidence.cue_patterns()["familia"].search("mio fratello arriva")
    assert not evidence.is_sensitive("e il divorce?") and evidence.is_sensitive("o divorcio")
    assert "moglie" not in lexicon.mapping("kin.card", lexicon.langs("archive"))
    assert relations._kin_word("Mãe") == ("genitor", "f")             # the owner's words follow his language

    settings.save({"data_languages": ["pt", "en", "it", "es"]})
    assert text.strip_quotes(italian) == "Ciao!"


# --- the move changed nothing: old tables against the lexicon ---------------------------------

def _pt_en_corpus(*keys: str, extra: tuple[str, ...] = ()) -> list[str]:
    """Corpus built from the neutral and non-(it, es) entries (pt, en, fr, de), so parity tests
    prove that completing `it` and `es` never changes how PT/EN/FR/DE mail is read."""
    seeds = [s for key in keys for lang in (NEUTRAL, "pt", "en", "fr", "de")
             for entry, _, _ in lexicon.entries(key, lang)
             for s in samples(entry if KEYS[key].kind == "re" else re.escape(str(entry)))] + list(extra)
    texts = []
    for s in seeds:
        texts += [s, s.upper(), s.capitalize(), f"ontem {s} chegou.", f"x{s}", f"{s}x", f"\n{s}\n", f"> {s}",
                  f"Hi,\n\n{s}\nbye", f"-- {s} --"]
    texts += [f"{a} {b}" for a, b in zip(seeds, seeds[1:])] + [f"{a}\n{b}" for a, b in zip(seeds, seeds[3:])]
    return list(dict.fromkeys(texts))


def _quoted_mail() -> list[str]:
    """Bodies with every kind of quoted reply from before D1, and some that only look like one."""
    out = []
    heads = ["On Mon, 3 Mar 2014 at 10:22, Ana Lima <ana@mail.example> wrote:",
             "On Mon, 3 Mar 2014 at 10:22, Ana Lima <ana@mail.example>\nwrote:",
             "Em seg., 3 de mar. de 2014 às 10:22, Ana Lima <ana@correio.example> escreveu:",
             "Il giorno lun 3 mar 2014 alle ore 10:22 Ana <ana@posta.example> ha scritto:",
             "El lun, 3 mar 2014 a las 10:22, Ana (<ana@correo.example>) escribió:",
             "Le lun. 3 mars 2014 à 10:22, Ana <ana@mail.example> a écrit :",
             "2014-03-03 10:22 GMT-03:00 Ana Lima <ana@mail.example>:",
             "---------- Forwarded message ---------", "-----Original Message-----", "----- Mensagem Original -----",
             "-------- Messaggio originale --------", "----- Mensaje reenviado -----", "--- Mensagem encaminhada ---",
             "________________________________\nFrom: Ana", "________________________________\nDe: Ana",
             "On it", "Em breve escrevo", "Il caffè", "El fin", "Data: amanhã", "From the desk of Ana"]
    froms, tos = ("From", "De", "Da"), ("To", "Para", "A", "Cc")
    sents = ("Sent", "Date", "Enviada em", "Enviado em", "Enviada", "Data", "Inviato", "Fecha")
    for f in froms:
        for t in tos:
            for s in sents:
                heads.append(f"{f}: Ana Lima <ana@mail.example>\n{t}: Bruno <b@mail.example>\n{s}: 3/3/2014")
                heads.append(f"{f}: Ana\n{s}: ontem")
                heads.append(f"{f}: Ana\n{t}: B\n{t}: C\n{t}: D\n{t}: E\n{s}: ontem")
    footers = ["Sent from my iPhone", "sent from my phone", "Sent from Yahoo Mail", "Sent from Mail for Windows",
               "Sent from Outlook", "Sent from Mail", "Sent from Mailbox", "Sent with Proton Mail secure email",
               "Enviado do meu iPhone", "Enviado de meu celular", "Enviado desde mi teléfono", "Inviato da iPhone",
               "Enviado via Android", "Enviado do Email para Windows", "Enviado do E-mail para Windows 10",
               "Enviado do Outlook", "Enviado com o Proton Mail", "Get Outlook for Android", "Obter o Outlook para iOS",
               "Sentimentos à parte"]
    for head in heads:
        for foot in footers[::5]:
            out.append(f"Oi, tudo bem?\nSegue.\n\n{foot}\n\n{head}\n> antigo\n> mais")
        out.append(f"{head}\n> só citação")
        out.append(f"Texto\n-- \nAssinatura\n{head}")
    for foot in footers:
        out.append(f"Linha um\n{foot}\nLinha dois\n{foot.upper()}")
    return out


def test_quote_headers_and_footers_are_cut_where_they_were():
    from contacts import people, text

    old_strip = lambda body: _old_strip_quotes(body)  # noqa: E731
    for body in _quoted_mail() + _pt_en_corpus("mail.footer", "mail.quote.separator"):
        assert first(OLD.TEXT_REPLY_HEADER, body) == first(text.reply_header(), body), body
        assert spans(OLD.TEXT_REPLY_HEADER, body) == spans(text.reply_header(), body), body
        assert OLD.TEXT_FOOTER.sub("", body) == text.drop_footers(body), body
        assert old_strip(body) == text.strip_quotes(body), body
        assert _old_own_text(body) == people.own_text(body), body


def _old_strip_quotes(text_: str) -> str:
    from contacts.text import _SIGNATURE, clean_text

    m = OLD.TEXT_REPLY_HEADER.search(text_)
    if m:
        text_ = text_[: m.start()]
    text_ = "\n".join(line for line in text_.split("\n") if not line.startswith(">"))
    m = _SIGNATURE.search(text_)
    if m:
        text_ = text_[: m.start()]
    return clean_text(OLD.TEXT_FOOTER.sub("", text_))


def _old_own_text(body: str) -> str:
    m = OLD.TEXT_REPLY_HEADER.search(body)
    if m:
        body = body[: m.start()]
    return "\n".join(line for line in body.split("\n") if not line.startswith(">"))


def test_bounce_notices_are_read_as_before():
    from contacts import deliverability as d

    def old_kind(text_):
        for pattern, kind in ((OLD.DELIVERABILITY_FULL, "full"), (OLD.DELIVERABILITY_HARD, "hard"),
                              (OLD.DELIVERABILITY_SOFT, "soft"), (OLD.DELIVERABILITY_PERMANENT, "hard")):
            if pattern.search(text_):
                return kind
        return None

    langs = lexicon.langs("archive")
    pairs = [(OLD.DELIVERABILITY_BOUNCE_SUBJECT, lexicon.pattern("bounce.subject", langs, re.I), "bounce.subject"),
             (OLD.DELIVERABILITY_FULL, lexicon.pattern("bounce.full", langs, re.I), "bounce.full"),
             (OLD.DELIVERABILITY_HARD, lexicon.pattern("bounce.hard", langs, re.I), "bounce.hard"),
             (OLD.DELIVERABILITY_SOFT, lexicon.pattern("bounce.soft", langs, re.I), "bounce.soft"),
             (OLD.DELIVERABILITY_PERMANENT, lexicon.pattern("bounce.permanent", langs, re.I), "bounce.permanent"),
             (OLD.DELIVERABILITY_COPY_STARTS, lexicon.pattern("bounce.copy_starts", langs, re.I | re.M),
              "bounce.copy_starts")]
    texts = _pt_en_corpus(*(key for _, _, key in pairs), extra=(
        "550 5.1.1 <ana@mail.example>: Recipient address rejected: User unknown",
        "A mensagem não pôde ser entregue: caixa postal está cheia", "452 4.2.2 Mailbox full",
        "Conta de destinatário inexistente", "O endereço de e-mail informado não foi encontrado",
        "Delivery to the following recipient has been delayed"))
    for text_ in texts:
        for old, new, key in pairs:
            assert first(old, text_) == first(new, text_), (key, text_)
        assert old_kind(text_) == d.failure_kind(text_), text_
        assert (OLD.DELIVERABILITY_COPY_STARTS.search(text_) is None) == (d._system_text(text_) == text_)
    prefix = lexicon.compile(d.REPLY_PREFIX, langs, re.I)
    for subject in ["Re: x", "RE : x", "Fwd: x", "FW: x", "Enc: x", "RES: x", "TR: x", "RV: x", "AW: x", "WG: x",
                    "Reunião", "Fwd x", " re: x", "Resumo: x"]:
        assert bool(OLD.DELIVERABILITY_REPLY_PREFIX.match(subject)) == bool(prefix.match(subject)), subject
        assert d.looks_like_bounce("someone@mail.example", None, subject) == (
            not OLD.DELIVERABILITY_REPLY_PREFIX.match(subject) and bool(OLD.DELIVERABILITY_BOUNCE_SUBJECT.search(subject)))


def test_mail_labels_machine_and_list_addresses_are_read_as_before():
    from contacts import identity, people

    def old_label(label):
        key = label.strip().lower()
        return next((kind for kind, names in OLD.IDENTITY_LABEL_KINDS.items() if key in names), None)

    labels = {name for names in OLD.IDENTITY_LABEL_KINDS.values() for name in names} | {"Livros", "Trabalho", "Sent "}
    for label in labels | {label.title() for label in labels} | {label.upper() for label in labels}:
        assert old_label(label) == identity.label_kind(label), label
    machine, lists = identity.machine_local(), lexicon.compile(people.LIST_WORDS, lexicon.langs("archive"))
    for local in _pt_en_corpus("mail.machine_local", "mail.list_local", extra=("ana.lima", "joao", "todos.alunos")):
        for variant in (local, local.lower(), f"x.{local}", f"{local}-y", f"{local}2", f"a{local}"):
            if "_" not in variant:   # "no_reply", "nao_responda": programs too, on purpose (the old code missed them)
                assert bool(OLD.IDENTITY_MACHINE_LOCAL.search(variant)) == bool(machine.search(variant)), variant
            assert bool(OLD.PEOPLE_LIST_WORDS.search(variant)) == bool(lists.search(variant)), variant


def test_names_tables_are_the_same_sets():
    from contacts import relations, resolve

    # PT, EN, FR and DE stay identical to the legacy sets; IT and ES add their particles, titles and suffixes.
    pt_en = ("pt", "en", "fr", "de")
    assert (lexicon.words("names.particles", pt_en) | lexicon.words("names.titles", pt_en)) == (
        OLD.RESOLVE_DROP - {"di", "del", "della"})
    assert frozenset(lexicon.mapping("names.suffix", pt_en)) == OLD.RESOLVE_SUFFIX
    assert (lexicon.words("names.particles", pt_en) | lexicon.words("names.numeral", pt_en)
            | {w for w, g in lexicon.mapping("names.suffix", pt_en).items() if g == "m"}) == (
        OLD.RELATIONS_PARTICLES - {"di", "del", "della"})
    assert OLD.RESOLVE_DROP <= resolve._DROP and OLD.RESOLVE_SUFFIX <= resolve._SUFFIX
    assert OLD.RELATIONS_PARTICLES <= relations.PARTICLES


def test_kin_family_and_organisation_tables_read_as_before():
    from contacts import circles, orgs, relations, roles_estimate

    langs = lexicon.langs("archive")
    pt_en = ("pt", "en", "fr", "de")
    card_all = lexicon.mapping("kin.card", langs, owner=True)
    assert all(card_all.get(w) == c for w, c in OLD.RELATIONS_CARD_WORDS.items())
    assert lexicon.mapping("kin.card", pt_en, owner=True) == {
        w: c for w, c in OLD.RELATIONS_CARD_WORDS.items()
        if w not in {"moglie", "marito", "madre", "padre", "fratello", "sorella"}}
    assert lexicon.mapping("kin.owner", lexicon.langs("owner"), owner=True) == OLD.RELATIONS_OWNER_KIN_WORDS
    assert relations.owner_vocabulary() == (OLD.RELATIONS_OWNER_KIN_WORDS, frozenset({"meu", "minha"}), frozenset())
    assert set(OLD.RELATIONS_CONNECTORS) <= lexicon.words("kin.connector", langs)
    assert lexicon.words("kin.connector", pt_en) == set(OLD.RELATIONS_CONNECTORS) - {"di", "del"}
    assert OLD.RELATIONS_NOT_AN_ORG == OLD.CIRCLES_NOT_AN_ORG <= lexicon.words("org.not_an_org", langs)
    assert lexicon.words("org.not_an_org", pt_en) == OLD.RELATIONS_NOT_AN_ORG
    rel_title = lexicon.compile(relations.FAMILY_TITLE, langs, re.I)
    roles_title = lexicon.compile(roles_estimate.FAMILY_TITLE, langs, re.I)
    business, desk = orgs._builtin(orgs.BUSINESS_WORDS), orgs._builtin(orgs.GENERIC_LOCAL)
    rel_title_pt_en = lexicon.compile(relations.FAMILY_TITLE, pt_en, re.I)
    roles_title_pt_en = lexicon.compile(roles_estimate.FAMILY_TITLE, pt_en, re.I)
    business_pt_en = lexicon.compile(orgs.BUSINESS_WORDS, pt_en, re.I)
    desk_pt_en = lexicon.compile(orgs.GENERIC_LOCAL, pt_en, re.I)
    pt_en_seeds = [s for key in ("group.family_title", "group.household_title", "org.business", "org.desk_local")
                   for lang in (NEUTRAL, *pt_en) for entry, _, _ in lexicon.entries(key, lang)
                   for s in samples(entry if KEYS[key].kind == "re" else re.escape(str(entry)))]
    pt_en_texts = list(dict.fromkeys(
        [s for seed in pt_en_seeds for s in (seed, seed.upper(), seed.capitalize(), f"ontem {seed} chegou.", f"x{seed}", f"{seed}x")]
        + ["Família Prado", "Casa da praia", "Casamento", "Clã", "Primos e primas", "Loja do Zé"]))
    for text_ in pt_en_texts:
        for variant in (text_, plain(text_)):
            assert bool(OLD.RELATIONS_FAMILY_TITLE.search(variant)) == bool(rel_title_pt_en.search(variant)), variant
            assert bool(OLD.ROLES_ESTIMATE_FAMILY_TITLE.search(variant)) == bool(roles_title_pt_en.search(variant)), variant
            assert bool(OLD.ORGS_BUSINESS_WORDS.search(variant)) == bool(business_pt_en.search(variant)), variant
            assert bool(OLD.ORGS_GENERIC_LOCAL.search(variant)) == bool(desk_pt_en.search(variant)), variant
    for text_ in corpus("group.family_title", "group.household_title", "org.business", "org.desk_local",
                        extra=("Família Prado", "Famiglia Rossi", "Casa da praia", "hola", "Loja do Zé")):
        for variant in (text_, plain(text_)):
            if OLD.RELATIONS_FAMILY_TITLE.search(variant):
                assert rel_title.search(variant), variant
            if OLD.ROLES_ESTIMATE_FAMILY_TITLE.search(variant):
                assert roles_title.search(variant), variant
            if OLD.ORGS_BUSINESS_WORDS.search(variant):
                assert business.search(variant), variant
            if OLD.ORGS_GENERIC_LOCAL.search(variant):
                assert desk.search(variant), variant
    for org in ("Autônomo", "Self-employed", "N/A", "Aurora Sistemas Ltda", "Casa", "home", "Freelancer"):
        key = " ".join(w for w in relations.norm_name(org).split() if w not in relations.COMPANY_NOISE)
        assert relations.org_key(org) == ("" if key in OLD.RELATIONS_NOT_AN_ORG or len(key) < 3 else key)
        assert circles.org_key(org) != "" or org in ("Autônomo", "Self-employed", "N/A", "Casa", "home", "Freelancer")


def test_the_evidence_cues_find_the_same_passages():
    from contacts import evidence

    new = evidence.cue_patterns()
    assert list(new) == list(OLD.EVIDENCE_CUES)
    old = {tag: re.compile(p) for tag, p in OLD.EVIDENCE_CUES.items()}
    old_sensitive = re.compile("|".join(f"(?:{p})" for p in OLD.EVIDENCE_SENSITIVE.values()))
    keys = [f"cues.{tag}" for tag in old] + ["sensitive.romance", "sensitive.money_hr", "sensitive.health_grief"]
    for text_ in corpus(*keys, extra=("meu pai e minha mae", "o filhao do tio", "ex-namorada do primo")):
        flat = plain(text_)
        for tag in old:
            assert spans(old[tag], flat) == spans(new[tag], flat), (tag, flat)
        assert bool(old_sensitive.search(flat)) == evidence.is_sensitive(text_), flat


def test_the_question_tables_are_the_same():
    from contacts import memoria

    assert OLD.MEMORIA_MONTHS.items() <= memoria.MONTHS.items()
    assert memoria.MONTHS == lexicon.mapping("dates.months", ("pt", "en", "it", "es"))
    assert memoria.NOT_NAMES == OLD.MEMORIA_NOT_NAMES and memoria.STOPWORDS == OLD.MEMORIA_STOPWORDS
    assert list(memoria.CHANNEL_WORDS) == list(OLD.MEMORIA_CHANNEL_WORDS)
    assert {c: set(w) for c, w in memoria.CHANNEL_WORDS.items()} == \
        {c: set(w) for c, w in OLD.MEMORIA_CHANNEL_WORDS.items()}


def test_the_language_detection_words_are_the_same():
    from contacts import campaigns, languages

    assert {lang: set(words) for lang, words in languages.WORDS.items()} == \
        {lang: set(text_.split()) for lang, text_ in OLD.LANGUAGES_WORDS.items()}
    seen = {}
    for text_ in OLD.LANGUAGES_WORDS.values():
        for w in set(text_.split()):
            seen[w] = seen.get(w, 0) + 1
    old_marks = {w: languages.LANGS.index(lang) for lang, text_ in OLD.LANGUAGES_WORDS.items()
                 for w in text_.split() if seen[w] == 1}
    assert languages.MARKS == old_marks
    assert list(campaigns._WORDS) == list(OLD.CAMPAIGNS_LANGUAGE_WORDS)
    assert {lang: set(w) for lang, w in campaigns._WORDS.items()} == \
        {lang: set(text_.split()) for lang, text_ in OLD.CAMPAIGNS_LANGUAGE_WORDS.items()}


# --- the default demo builds what it built before ----------------------------------------------

# Taken with the code before the lexicon (the default demo, 600 people, the clock at FROZEN; the
# smaller demo has too few relatives to notice a missing kin word). A deliberate change of what
# the rules read changes these: check the change, then update them.
GOLDEN = {
    "people": "9da56b26f3dfc640", "identities": "77c5d42a2366ad13", "person_org": "eb3ecca4e59fe419",
    "person_language": "5e47f164995eebbc", "person_language_likely": "1d287c7a983e8d30",
    "relations": "af61b6783a70f03c", "roles": "e21104de9d75c293",
    "message_flags": "7ac0b4a181034f10", "closeness": "807a0963297969e4",
}
FROZEN = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)


@pytest.fixture
def frozen_clock(monkeypatch):
    """The clock stopped at FROZEN for every rule that reads it (closeness fades with the days)."""
    from contacts import closeness, roles_estimate, tags

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return FROZEN if tz else FROZEN.replace(tzinfo=None)

    class Today(date):
        @classmethod
        def today(cls):
            return FROZEN.date()

    monkeypatch.setattr(time, "time", lambda: FROZEN.timestamp())
    monkeypatch.setattr(closeness, "datetime", Frozen)
    monkeypatch.setattr(roles_estimate, "date", Today)
    monkeypatch.setattr(tags, "date", Today)


def fingerprint(con) -> dict[str, str]:
    """A hash per derived table, of what it says (not of its row ids, which a build renumbers)."""
    def rows(sql):
        return sorted((tuple(round(x, 6) if isinstance(x, float) else x for x in r) for r in con.execute(sql)), key=repr)

    def h(x):
        return hashlib.sha256(json.dumps(x, ensure_ascii=False, default=str).encode()).hexdigest()[:16]

    return {
        "people": h(rows("SELECT uid, name, is_me, n_emails, n_phones, n_cards, in_agenda, merged_by, n_in_personal,"
                         " n_out, n_out_small, n_out_direct, first_ts, last_ts, chat_in, chat_out, n_groups, kind,"
                         " kind_by FROM people")),
        "identities": h(rows("SELECT p.uid, i.kind, i.value FROM person_identities pi JOIN people p ON p.id = pi.person_id"
                             " JOIN identities i ON i.id = pi.identity_id")),
        "person_org": h(rows("SELECT i.kind, i.value, g.p, g.model FROM person_org g JOIN identities i ON i.id = g.anchor")),
        # The sure answers, as before there was a likely one (languages.MIN_VOTES), and the likely ones apart.
        "person_language": h(rows("SELECT p.uid, l.lang, l.share, l.n_words, l.n_votes, l.second, l.second_share,"
                                  " l.recent FROM person_language l JOIN people p ON p.id = l.person_id"
                                  " WHERE l.n_votes >= 3")),
        "person_language_likely": h(rows("SELECT p.uid, l.lang, l.n_words, l.n_votes FROM person_language l"
                                         " JOIN people p ON p.id = l.person_id WHERE l.n_votes < 3")),
        "relations": h(rows("SELECT uid_a, uid_b, relation, p, source, reason FROM person_relations")),
        "roles": h(rows("SELECT uid, tag, p, \"when\", source, reason, model_version FROM role_estimates")),
        "message_flags": h(rows("SELECT * FROM message_flags ORDER BY message_id")),
        "closeness": h(rows("SELECT p.uid, c.today, c.peak, c.peak_from, c.peak_to, c.first_day, c.last_day, c.days"
                            " FROM closeness c JOIN people p ON p.id = c.person_id")),
    }


def _build_demo(path, monkeypatch, **options):
    import demo
    from contacts import db, paths, relations, roles_estimate

    monkeypatch.setattr(db, "DB", db.DB)
    monkeypatch.setattr(paths, "DB", paths.DB)
    demo.generate(path, n_people=options.pop("n_people", 160), quiet=True, **options)
    con = db.connect()
    with contextlib.redirect_stdout(io.StringIO()):
        roles_estimate.build(con, quiet=True)
        relations.build(con, quiet=True)
    return con


def test_the_default_demo_builds_what_it_built_before(tmp_path, monkeypatch, frozen_clock):
    from contacts import kinds

    con = _build_demo(tmp_path / "demo.db", monkeypatch, n_people=600)
    try:
        assert fingerprint(con) == GOLDEN
        layers = kinds.layers(con)
        assert layers["so_listas"] == 3
        assert sum(layers[k] for k, *_ in kinds.LAYERS) == layers["pessoas"]
        so_listas_names = {
            r[0] for r in con.execute(
                f"SELECT name FROM people p WHERE p.is_me = 0 AND {kinds.PERSON_ONLY} AND {kinds.layer_condition('so_listas')}"
            )
        }
        assert so_listas_names == {"Ana Silva", "Diego Exemplo Zamith", "Natália Exemplo Prado"}
        full_ctx = con.execute(
            "SELECT mc.features FROM match_candidates mc"
            " JOIN person_identities pi ON pi.identity_id IN (mc.ident_a, mc.ident_b)"
            " JOIN people p ON p.id = pi.person_id"
            " WHERE p.name = 'Ana Silva' AND json_extract(mc.features, '$.context.unique') = 1"
        ).fetchone()
        assert full_ctx is not None and json.loads(full_ctx[0])["points"].get("context_name") == 1.5
        first_ctx = con.execute(
            "SELECT mc.features FROM match_candidates mc"
            " JOIN person_identities pi ON pi.identity_id IN (mc.ident_a, mc.ident_b)"
            " JOIN people p ON p.id = pi.person_id"
            " WHERE p.name = 'Natália Exemplo Prado' AND json_extract(mc.features, '$.context.unique') = 1"
        ).fetchone()
        assert first_ctx is not None and json.loads(first_ctx[0])["relation"] == "first_only"
    finally:
        con.close()


# --- reading a local model's yes or no ---------------------------------------------------------

def test_a_yes_or_a_no_in_several_languages():
    from contacts.evaluate import yes_or_no

    for token in ("sim", "Sim", " S", "yes", "Yes", "y", "Sí", "si", "Sì", "oui", "Ja", "simmm"):
        assert yes_or_no(token) == "yes", token
    for token in ("não", "Não", "nao", "N", "no", "No", "non", "Nein", "nope"):
        assert yes_or_no(token) == "no", token
    for token in ("talvez", "maybe", "", "**", "forse", "sin", "jamais"):
        assert yes_or_no(token) is None, token


def test_noul_reads_an_answer_in_another_language_and_keeps_its_portuguese_prompt(monkeypatch):
    import urllib.request

    from contacts import evaluate, ollama

    def fake_urlopen(request, timeout=0):
        answer = {"logprobs": [{"top_logprobs": [{"token": "Sí", "logprob": math.log(0.6)},
                                                 {"token": "Non", "logprob": math.log(0.2)},
                                                 {"token": "Hmm", "logprob": math.log(0.1)}]}]}
        return io.BytesIO(json.dumps(answer).encode())

    monkeypatch.setattr(ollama, "_open", fake_urlopen)
    assert evaluate.noul("gemma", "trecho", "pergunta?") == pytest.approx(0.75)
    assert evaluate.NOUL_SYSTEM == ("Você responde perguntas sobre a correspondência privada entre EU (o dono do "
                                    "arquivo) e um CONTATO. Baseie-se só no que está escrito. Responda apenas com uma "
                                    "palavra: sim ou não.")


# --- an English-speaking owner -----------------------------------------------------------------

def test_an_english_owners_words_for_his_relatives():
    from contacts import relations

    assert relations._kin_word("Mom") is None and relations._kin_word("Mãe") == ("genitor", "f")   # pt owner
    settings.save({"language": "en"})
    assert relations._kin_word("Mom") == ("genitor", "f") and relations._kin_word("Mãe") is None
    assert relations._kin_word("Sister in law Jane") == ("cunhado", "f")      # a phrase is one word of three
    assert relations._kin_word("Uncle Peter") == ("tio", "m")
    assert relations._kin_word("Mother of John") is None                      # someone else's mother
    assert relations._kin_word("Brother Pizza Shop") is None                  # a business
    assert relations._kin_word("Lives nearby; my brother in law, a great cook", note=True) == ("cunhado", "m")
    assert relations._kin_word("Sister, the younger one", note=True) == ("irmao", "f")
    assert relations._kin_word("my friend", note=True) is None


def test_an_english_kin_word_that_is_also_a_name_or_a_title_counts_only_alone():
    from contacts import relations

    settings.save({"language": "en"})
    assert lexicon.flagged("kin.owner", "alone", ("en",), owner=True) >= {"son", "mother", "father", "sister",
                                                                           "brother", "bro", "sis"}
    for name in ("Son Nguyen", "Son Tran Van", "Mother Teresa", "Father Michael", "Sister Anne", "Bro Lee"):
        assert relations._kin_word(name) is None, name                 # a first name, a title, a nickname
    assert relations._kin_word("Son") == ("filho", "m") and relations._kin_word("Mother") == ("genitor", "f")
    assert relations._kin_word("Sis") == ("irmao", "f")
    assert relations._kin_word("Sister in law Jane") == ("cunhado", "f")   # a phrase is not the word alone
    assert relations._kin_word("Mom Jane") == ("genitor", "f") and relations._kin_word("Aunt May") == ("tio", "f")
    assert relations._kin_word("Lives in Leeds, my son", note=True) == ("filho", "m")   # his note says so
    assert lexicon.flagged("kin.owner", "alone", ("pt",), owner=True) == frozenset()   # Portuguese as before


@pytest.mark.parametrize("language", ["fr", "de"])
def test_an_owner_language_without_kin_words_reads_his_archives_languages(language):
    from contacts import relations

    settings.save({"language": language})
    assert lexicon.langs("owner", key="kin.owner") == LANGS
    assert lexicon.langs("owner") == LANGS                           # not one of the four: the archive's
    assert relations._kin_word("Mãe") == ("genitor", "f")             # as before this front: Portuguese read
    assert relations._kin_word("Tia Rosa") == ("tio", "f")
    assert relations._kin_word("minha cunhada", note=True) == ("cunhado", "f")
    assert relations._kin_word("Mom") == ("genitor", "f")             # and the other archive languages
    settings.save({"data_languages": ["pt"]})
    assert lexicon.langs("owner", key="kin.owner") == ("pt",) and relations._kin_word("Mom") is None
    settings.save({"language": "en"})
    assert lexicon.langs("owner", key="kin.owner") == ("en",)        # a language with the words: its own


def test_the_default_demo_over_an_english_one_is_portuguese_again(tmp_path, monkeypatch):
    from contacts import paths, relations

    path = tmp_path / "demo.db"
    monkeypatch.setattr(paths, "DATA", tmp_path / "data")
    monkeypatch.setattr(paths, "CONFIG", paths.DATA / "config.json")   # preferences beside the demo
    monkeypatch.delenv("CONTACTS_CONFIG", raising=False)
    _build_demo(path, monkeypatch, n_people=60, lang="en").close()
    assert settings.path() == paths.config_for(path)
    assert settings.get("language") == "en" and settings.get("default_region") == "GB"
    monkeypatch.setattr(relations, "_READY", set())      # this process already set up a base at this path
    con = _build_demo(path, monkeypatch, n_people=60)
    try:
        assert settings.get("language") == "pt" and settings.get("default_region") == "BR"
        assert relations._kin_word("Mãe") == ("genitor", "f")
    finally:
        con.close()
    fresh = tmp_path / "fresh" / "demo.db"
    fresh.parent.mkdir()
    _build_demo(fresh, monkeypatch, n_people=60).close()
    assert not paths.config_for(fresh).exists()                      # the default demo writes no preferences


def test_the_english_demo(tmp_path, monkeypatch):
    con = _build_demo(tmp_path / "en.db", monkeypatch, n_people=120, lang="en")
    try:
        from contacts import relations

        assert settings.get("language") == "en" and settings.get("default_region") == "GB"
        langs = dict(con.execute("SELECT lang, COUNT(*) FROM person_language GROUP BY lang").fetchall())
        assert max(langs, key=langs.get) == "en"
        assert con.execute("SELECT COUNT(*) FROM messages WHERE body LIKE '%wrote:%'").fetchone()[0] > 0
        assert con.execute("SELECT COUNT(*) FROM messages WHERE body_new LIKE '%wrote:%' OR body_new LIKE '%escreveu:%'"
                           " OR body_new LIKE '%Sent from my%'").fetchone()[0] == 0
        titles = {t for (t,) in con.execute("SELECT title FROM chat_threads WHERE is_group = 1")}
        assert "Morgan Family" in titles and "Família Prado" not in titles
        assert relations.owner_kin(con)                       # his English notes name relatives
        assert con.execute("SELECT COUNT(*) FROM me WHERE email = 'alex@morgan.example'").fetchone()[0] == 1
    finally:
        con.close()
    import demo

    assert demo.HOME == "pt"                                 # the next demo is the default again
    with pytest.raises(ValueError):
        demo.generate(tmp_path / "x.db", n_people=10, lang="xx")
