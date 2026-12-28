"""The main language of the exchange between the owner and each person (`person_language`).

What is read: the text the two exchanged one to one, on the same pairs the interaction
stream uses (`interactions`): personal e-mail, only what the sender newly wrote
(`messages.body_new`: no quoted replies, forwards or "-- " signatures), and every one-to-one
chat of every messenger. Group chats are left out. In e-mail, two kinds of paragraph are
skipped: a legal notice (a paragraph carrying several cues of one, in any language:
"confidential", "intended recipient", "por engano", "destinatário"...) and boilerplate, a
long paragraph already seen in two earlier e-mails (a disclaimer, a signature block, a
quoted text the reply did not mark). The first paragraph of an e-mail is always read: that
is what the sender came to say; after it, any paragraph already seen in two earlier e-mails
is boilerplate, however short the note above it, and so is a closing line repeated as often.
A meeting program's block in an invitation the person sends (Teams, Zoom, Meet) and a mail
client's footer ("Sent from Mail for Windows", text.drop_footers) are not read either. Mail
a program wrote in the person's name (calendar invitations, cancellations and their answers,
automatic replies: `MACHINE_SUBJECT`) is not read at all.

How it is decided: by votes, never by one count of all the words. The unit is a day of
contact on one channel (e-mail, chats), as in closeness. The words typical of each language
in that day's text are counted (`WORDS`, plus letters and endings only one of them uses:
"ã" is Portuguese, "ñ" Spanish), and the day votes for a language when it clearly leads
(at least MIN_HITS of its words and CLEAR times the runner-up). So a long English notice
under a short Portuguese note weighs one day at most, and many short Portuguese days are
not outweighed by a few long English ones. The present weighs more than the past: the
votes of the last RECENT_YEARS decide when there are at least MIN_VOTES of them, else the
votes of all the years do.

Stored per person: lang (the winner), share (its fraction of the deciding votes, 0..1),
n_words (the words read in the days that voted), the number of votes, the runner-up and its
share, and whether the recent years decided. The owner has no row; organisations may have one
(every reader keeps people only).

Two strengths of answer. The language is sure with MIN_VOTES days or more, and also with one
or two days that all agree and hold real text (SURE_WORDS words or more): a long conversation
held in one afternoon says its language as well as three short ones do. With one or two
agreeing days of little text ("Oi, tudo bem?") it is likely: on people with a sure answer one
day alone gives the same language nearly every time. `is_sure` is the one rule. Both strengths
find people (the People filter, questions like "who do I talk to in English": `people_query`)
and both are said on the profile and in "Perguntar", a likely one as likely
(`of_person(..., likely=True)`, confidence LIKELY_CONFIDENCE); drafts and groups write in a
language only when it is sure. No row when the one or two days disagree: the language is
never guessed.

People whose days are all too short to vote ("Obrigado!", "ok, combinado") get one more
chance: the words of all their days are counted together and vote once, as a day does. That
answer is always a likely one, stored with `n_votes` 0 (no day voted alone).

`people.id` changes on every build of people, so the table is rebuilt in full with them
(`people.build_people` drops it with the old people and calls `build`); `ensure` rebuilds
it when the people or the sources changed since. Logs print counts per language, never names.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter, defaultdict
from itertools import repeat

from . import db, i18n, interactions, lexicon

VERSION = "4"            # bump when the rows change meaning, so the table is redone
LANGS = ("pt", "en", "it", "es", "fr", "de")    # the codes people_query.LANGUAGES accepts
MIN_HITS = 2             # words of a language a day needs to vote for it...
CLEAR = 2.0              # ...and how many times the runner-up's
MIN_VOTES = 3            # days with a clear language for a sure answer, whatever the amount of text
SURE_WORDS = 40          # one or two agreeing days are sure too when they hold this many words; less: likely
RECENT_YEARS = 3         # these years alone decide when they hold MIN_VOTES votes
LIKELY_CONFIDENCE = 0.9  # what readers say of a likely answer (a sure one says its share of the days)
MAIL_CHARS = 4000        # what is read of each e-mail: the newly written text comes first
CHAT_CHARS = 1000
BOILER_WORDS = 6         # a paragraph this long...
BOILER_SEEN = 2          # ...already seen in this many earlier e-mails is boilerplate
NOTICE_CUES = 3          # distinct cues that make a paragraph a legal notice
SHORT_LINE = 40          # chat lines this short are read once and remembered...
SHORT_LINES_KEPT = 200_000   # ...up to this many distinct ones

# Everyday words of each language (lexicon "detect.words"; add a language there and in LANGS to
# support it). A word listed under two languages is dropped from both, and words common to two
# of them are left out on purpose ("que", "de", "como", "das", "per"...). The lists are lowercase
# and keep their accents; unaccented spellings people type ("nao", "voce") are listed too, which
# is why "to" is under Portuguese as well as English: "to chegando" is "tô chegando", and the
# word says nothing. Every language is read, whatever the archive's (setting data_languages).
WORDS = lexicon.by_language("detect.words", LANGS)
# Cues of a legal notice or of a mail footer, as stems (any language): a paragraph with
# NOTICE_CUES of them is not something a person wrote to the owner.
NOTICE_STEMS = (
    "confiden", "privileg", "recipient", "destinat", "empfänger", "disclaim", "intended", "unauthori",
    "autoriza", "prohibit", "proibid", "vietat", "interdit", "in error", "por engano", "por erro",
    "per errore", "par erreur", "irrtümlich", "attachment", "anexo", "allegat", "pièce", "sender",
    "remetente", "mittente", "expéditeur", "absender", "remitente", "sigilo", "riservat", "vertraulich",
    "printing", "imprimir", "stampare", "imprimer", "ausdrucken", "environment", "environnement",
    "umwelt", "virus",
)
# What a meeting program writes into an invitation the person sends (Teams, Zoom, Meet): in an
# e-mail with MEETING_CUES of them, every paragraph carrying one is the program's, not theirs.
MEETING_STEMS = (
    "microsoft teams", "reunião do microsoft teams", "join on your computer", "click here to join",
    "join the meeting", "meeting id", "id da reunião", "id de reunião", "passcode", "senha de acesso",
    "join zoom meeting", "zoom meeting", "inviting you to a scheduled", "convidando você para uma reunião",
    "google meet", "join with google meet", "participar com o google meet", "meet.google.com",
    "teams.microsoft.com", "zoom.us/", "dial-in", "dial in by phone", "one tap mobile", "join by phone",
    "learn more about teams", "meeting options", "download teams", "join on the web",
)
MEETING_CUES = 2


def _marks() -> dict[str, int]:
    seen: Counter[str] = Counter(w for words in WORDS.values() for w in words)
    return {w: LANGS.index(lang) for lang, words in WORDS.items() for w in words if seen[w] == 1}


MARKS = _marks()
PT, EN, IT, ES, FR, DE = range(len(LANGS))
_TOKEN = re.compile(r"[a-zß-öø-ÿœ]+(?:'[a-zß-öø-ÿœ]+)?")    # lowercase Latin words, "c'est", "don't"
# Links, addresses and bare domains are not words ("exemplo.com.br" is not Portuguese).
_NOT_WORDS = re.compile(r"\S+://\S+|\S+@\S+|www\.\S+"
                        r"|\b[\w-]+(?:\.[\w-]+)*\.(?:com|net|org|edu|gov|br|pt|it|es|fr|de|uk|io|example)\b\S*")
_LINKISH = re.compile(r"[@/]|\.[a-z]")     # cheap test: most text has no link to remove
_PARAGRAPH = re.compile(r"\n\s*\n")
_NOTICE = re.compile("|".join(re.escape(stem) for stem in NOTICE_STEMS))
_MEETING = re.compile("|".join(re.escape(stem) for stem in MEETING_STEMS))
_MEETING_HINT = re.compile(r"meeting|teams|zoom|meet|reunião|passcode|dial")   # cheap tests before the long ones
_FOOTER_HINT = re.compile(r"sent |enviado|outlook|inviato")


def _by_letters(word: str) -> int | None:
    """The language a word's letters or ending belong to alone, if any."""
    if "ã" in word or "õ" in word:
        return PT
    if "ñ" in word or word.endswith(("ción", "ciones")):
        return ES
    if "ß" in word or "ä" in word or "ö" in word:
        return DE
    if word.endswith(("zione", "zioni", "ù", "ì", "ò")):
        return IT
    return None


def _words(low: str) -> list[str]:
    """The words of a lowercased text, links and addresses left out."""
    if _LINKISH.search(low):
        low = _NOT_WORDS.sub(" ", low)
    return _TOKEN.findall(low.replace("’", "'"))


def _count(words: list[str], hits: list[int]) -> None:
    # A long text looks each distinct word up once; a chat line is quicker word by word.
    for word, n in Counter(words).items() if len(words) > 20 else zip(words, repeat(1)):
        lang = MARKS.get(word)
        if lang is None and not word.isascii():
            lang = _by_letters(word)
        if lang is not None:
            hits[lang] += n


def marks(text: str) -> tuple[int, list[int]]:
    """(words, words typical of each language, in LANGS order) of a text."""
    words = _words((text or "").lower())
    hits = [0] * len(LANGS)
    _count(words, hits)
    return len(words), hits


def _key(words: list[str]) -> int:
    """A paragraph's identity across e-mails: its words of four letters or more. A passcode
    or an id changes each time ("abc123", "Xk9mPq"), and leaves only short scraps of letters.
    Deterministic across processes and fits SQLite's signed 64-bit integer."""
    joined = " ".join(w for w in words if len(w) > 3).encode("utf-8")
    return int.from_bytes(hashlib.blake2b(joined, digest_size=8).digest(), "little", signed=True)


def _mail_paragraphs(body: str) -> list[list[str]]:
    """Non-empty word lists of each e-mail paragraph after dropping client footers, legal
    notices and meeting-program blocks."""
    from .text import drop_footers

    low_body = (body or "").lower()
    if _FOOTER_HINT.search(low_body):
        body = drop_footers(body)
    paragraphs = [p for p in _PARAGRAPH.split(body or "") if p.strip()]
    meeting = bool(_MEETING_HINT.search(low_body)) and len(set(_MEETING.findall(low_body))) >= MEETING_CUES
    out: list[list[str]] = []
    for paragraph in paragraphs:
        low = paragraph.lower()
        if len(set(_NOTICE.findall(low))) >= NOTICE_CUES:
            continue
        if meeting and _MEETING.search(low):
            continue
        words = _words(low)
        if words:
            out.append(words)
    return out


def mail_marks(body: str, seen: Counter | None = None, *,
               boilerplate: set[int] | frozenset[int] | None = None) -> tuple[int, list[int]]:
    """`marks` of an e-mail's new text without its legal notices, meeting invitations, mail
    client footers and boilerplate. The first paragraph with words is what the sender came to
    say, so it is read even when repeated (a habitual phrase, a note sent to several people
    one by one); a paragraph after it that is boilerplate (either in the precomputed two-pass
    `boilerplate` set, or met in more than BOILER_SEEN earlier e-mails via `seen`) is skipped,
    however short the note above it."""
    paras = _mail_paragraphs(body)
    total, hits = 0, [0] * len(LANGS)
    last_idx = len(paras) - 1
    for idx, words in enumerate(paras):
        if boilerplate is not None:
            if idx > 0 and (len(words) >= BOILER_WORDS or idx == last_idx) and _key(words) in boilerplate:
                continue
        elif seen is not None:
            if idx > 0 and (len(words) >= BOILER_WORDS or idx == last_idx):
                key = _key(words)
                seen[key] += 1
                if seen[key] > BOILER_SEEN:
                    continue
            elif len(words) >= BOILER_WORDS:
                seen[_key(words)] += 1
        total += len(words)
        _count(words, hits)
    return total, hits


def vote(hits: list[int]) -> int | None:
    """The language (index in LANGS) a text clearly is in, or None."""
    best = max(range(len(hits)), key=hits.__getitem__)
    top = hits[best]
    runner_up = max((n for i, n in enumerate(hits) if i != best), default=0)
    return best if top >= MIN_HITS and top >= CLEAR * runner_up else None


def detect(text: str) -> str | None:
    """The language a text is clearly in ('pt', 'en'...), or None when it is short or mixed."""
    found = vote(marks(text)[1])
    return None if found is None else LANGS[found]


# --- the table ----------------------------------------------------------------------

SCHEMA = """
CREATE TABLE person_language (
    person_id INTEGER PRIMARY KEY,   -- people.id of this build
    lang TEXT NOT NULL,              -- the main language of the exchange: pt | en | it | es | fr | de
    share REAL,                      -- its share of the votes that decided, 0..1
    n_words INTEGER,                 -- words read in the days that voted (the evidence)
    n_votes INTEGER,                 -- days with a clear language that decided (0: all the days together)
    second TEXT,                     -- the runner-up, when some day voted for another language
    second_share REAL,
    recent INTEGER NOT NULL          -- 1: the last RECENT_YEARS decided; 0: all the years did
);
CREATE INDEX idx_person_language_lang ON person_language(lang);
"""

# Survives `people.build_people`'s `DROP TABLE IF EXISTS person_language`, keyed by each person's
# identity composition + assigned 1:1 chats so unchanged people are reused without re-reading text.
CACHE_SCHEMA = """
CREATE TABLE IF NOT EXISTS person_language_cache (
    sig TEXT PRIMARY KEY,
    lang TEXT,
    share REAL,
    n_words INTEGER,
    n_votes INTEGER,
    second TEXT,
    second_share REAL,
    recent INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS person_language_boiler (
    key INTEGER PRIMARY KEY
);
"""

# Mail a program wrote in the person's name, in the program's language: calendar invitations
# and their answers (the calendar's subjects carry " @ " and the date), automatic replies.
MACHINE_SUBJECT = re.compile(
    r"^\s*(?:(?:updated |new )?invitation|convite(?: atualizado)?|invitación|invito|einladung|accepted|aceito|aceita"
    r"|declined|recusado|recusada|tentatively accepted|(?:canceled|cancelled) event|evento cancelado"
    r"|convite cancelado|invitation canceled|invitation cancelled)\b[^:]{0,40}:.*\s@\s"
    r"|^\s*(?:automatic reply|auto-reply|autoreply|resposta automática|respuesta automática|risposta automatica"
    r"|réponse automatique|out of office|fora do escritório|abwesenheitsnotiz)\b",
    re.IGNORECASE)

# Personal e-mail with each person (interactions' pairs), with its new text.
MAIL_SQL = f"""
SELECT h.person_id, m.id, m.ts, m.subject, substr(m.body_new, 1, {MAIL_CHARS})
FROM ({interactions.EMAIL_HITS}) h
JOIN messages m ON m.id = h.message_id
WHERE m.ts BETWEEN :min_ts AND :max_ts AND m.body_new IS NOT NULL AND m.body_new != ''
ORDER BY m.id
"""

CHAT_SQL = f"""
SELECT pr.person_id, m.ts, substr(m.text, 1, {CHAT_CHARS})
FROM ({{pairs}}) pr
JOIN chat_messages m ON m.thread_id = pr.thread_id
WHERE m.kind = 'text' AND m.text IS NOT NULL AND m.text != '' AND m.ts BETWEEN :min_ts AND :max_ts
"""

DAY = 86400


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def fingerprint(con) -> str:
    return f"{VERSION}|{interactions.fingerprint(con)}" if _has(con, "person_identities") else VERSION


def is_fresh(con) -> bool:
    return _has(con, "person_language") and db.get_meta(con, "languages_fingerprint") == fingerprint(con)


def _sources_fingerprint(con, now: int) -> str:
    """Changes whenever message/chat sources, owner identity, recut state, version, or UTC day
    changes; does NOT change when only `people.id` numbers are renumbered."""
    parts: list = [VERSION, now // DAY, db.get_meta(con, "body_new_langs") if _has(con, "meta") else ""]
    if _has(con, "chat_threads"):
        # Which thread each id is: a re-import may hand the same ids to other threads.
        h = hashlib.blake2b(digest_size=8)
        for row in con.execute("SELECT id, source, ext_id FROM chat_threads ORDER BY id"):
            h.update(repr(row).encode())
        parts.append(h.hexdigest())
    if _has(con, "chat_messages"):
        parts += con.execute("SELECT COUNT(*), MAX(id) FROM chat_messages").fetchone()
    if _has(con, "messages"):
        parts += con.execute("SELECT COUNT(*), MAX(id) FROM messages").fetchone()
    if _has(con, "message_flags"):
        parts += con.execute(
            "SELECT COUNT(*), COALESCE(SUM(from_me), 0), COALESCE(SUM(is_bulk), 0), COALESCE(SUM(is_spam), 0)"
            " FROM message_flags"
        ).fetchone()
    if _has(con, "people") and _has(con, "person_identities"):
        me_ids = [r[0] for r in con.execute(
            "SELECT pi.identity_id FROM person_identities pi JOIN people p ON p.id = pi.person_id"
            " WHERE p.is_me = 1 ORDER BY pi.identity_id"
        )]
        parts.append(hashlib.blake2b(",".join(map(str, me_ids)).encode(), digest_size=8).hexdigest())
    return "|".join(str(p) for p in parts)


def _person_signatures(con) -> dict[int, str]:
    """person_id -> composition signature from email identity_ids and assigned 1:1 chat
    thread_ids (independent of `people.id`, so rebuilds reuse unchanged people)."""
    emails: dict[int, list[int]] = defaultdict(list)
    if _has(con, "identities"):
        for pid, iid in con.execute(
            "SELECT pi.person_id, pi.identity_id FROM person_identities pi"
            " JOIN people p ON p.id = pi.person_id AND p.is_me = 0"
            " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"
            " ORDER BY pi.person_id, pi.identity_id"
        ):
            emails[pid].append(iid)
    chats: dict[int, list[int]] = defaultdict(list)
    if _has(con, "chat_threads") and _has(con, "chat_members"):
        for pid, tid, _ in con.execute(interactions.chat_pairs(con)):
            chats[pid].append(tid)
    sigs: dict[int, str] = {}
    for pid in set(emails) | set(chats):
        raw = f"e:{','.join(map(str, emails.get(pid, [])))}|c:{','.join(map(str, sorted(chats.get(pid, []))))}".encode()
        sigs[pid] = hashlib.blake2b(raw, digest_size=12).hexdigest()
    return sigs


def _find_boilerplate(con, params: dict) -> set[int]:
    """Pass 1 over personal e-mails: paragraph keys seen in more than BOILER_SEEN e-mails,
    so repeated footers and taglines never vote, not even on their first two appearances."""
    if not all(_has(con, t) for t in ("messages", "message_addresses", "addresses", "message_flags")):
        return set()
    seen: Counter[int] = Counter()
    last_id = None
    for _, message_id, _, subject, body in con.execute(MAIL_SQL, params):
        if message_id == last_id:
            continue
        last_id = message_id
        if MACHINE_SUBJECT.search(subject or ""):
            continue
        paras = _mail_paragraphs(body)
        if not paras:
            continue
        last_idx = len(paras) - 1
        per_mail: set[int] = set()
        for idx, words in enumerate(paras):
            if len(words) >= BOILER_WORDS or (idx > 0 and idx == last_idx):
                per_mail.add(_key(words))
        for k in per_mail:
            seen[k] += 1
    return {k for k, n in seen.items() if n > BOILER_SEEN}


def _add(units: dict, key: tuple, ts: int, words: int, hits: list[int]) -> None:
    unit = units.get(key)
    if unit is None:
        units[key] = [ts, words, *hits]
        return
    unit[0] = max(unit[0], ts)
    unit[1] += words
    for i, n in enumerate(hits, start=2):
        unit[i] += n


def _units(con, params: dict, *, boilerplate: set[int] | frozenset[int] | None = None,
           only: set[int] | None = None) -> dict[tuple, list]:
    """(person, channel, day) -> [last ts, words, hits per language], streaming the text once.
    An e-mail to two of the owner's people is read once and counts for each (the rows come
    by message, so only the current one is kept); a short chat line said again ("ok", "bom
    dia", "kkkk") is looked up, not read again. With `boilerplate` (two-pass mode), repeated
    footers are skipped on every appearance; with `only`, only those person_ids are read."""
    units: dict[tuple, list] = {}
    qparams = {**params, "only": json.dumps(sorted(only))} if only is not None else params
    if all(_has(con, t) for t in ("messages", "message_addresses", "addresses", "message_flags")):
        seen: Counter | None = None if boilerplate is not None else Counter()
        nothing = (0, [0] * len(LANGS))
        last_id, found = None, nothing
        mail_sql = MAIL_SQL
        if only is not None:
            mail_sql = mail_sql.replace(
                "ORDER BY m.id",
                "AND h.person_id IN (SELECT value FROM json_each(:only))\nORDER BY m.id",
            )
        for person_id, message_id, ts, subject, body in con.execute(mail_sql, qparams):
            if message_id != last_id:
                last_id = message_id
                found = nothing if MACHINE_SUBJECT.search(subject or "") else mail_marks(body, seen, boilerplate=boilerplate)
            if found[0]:
                _add(units, (person_id, 0, ts // DAY), ts, *found)
    lines: dict[str, tuple[int, list[int]]] = {}
    chat_sql = CHAT_SQL.format(pairs=interactions.chat_pairs(con))
    if only is not None:
        chat_sql += " AND pr.person_id IN (SELECT value FROM json_each(:only))"
    for person_id, ts, text in con.execute(chat_sql, qparams):
        short = len(text) <= SHORT_LINE
        found = lines.get(text) if short else None
        if found is None:
            found = marks(text)
            if short and len(lines) < SHORT_LINES_KEPT:
                lines[text] = found
        if found[0]:
            _add(units, (person_id, 1, ts // DAY), ts, *found)
    return units


def _votes(units: dict) -> tuple[defaultdict[int, list], set[int]]:
    """(each person's votes [(language index, ts, words)], a day at a time; the people whose
    one vote is all their days together). A person with no day that voted alone gets one vote
    from the words of all the days, when together they vote as a day does."""
    votes: defaultdict[int, list] = defaultdict(list)
    loose: dict[int, list] = {}
    for (person_id, _, _), (ts, words, *hits) in units.items():
        lang = vote(hits)
        if lang is not None:
            votes[person_id].append((lang, ts, words))
        elif any(hits):
            kept = loose.setdefault(person_id, [0, 0, [0] * len(LANGS)])
            kept[0] = max(kept[0], ts)
            kept[1] += words
            for index, n in enumerate(hits):
                kept[2][index] += n
    together: set[int] = set()
    for person_id, (ts, words, hits) in loose.items():
        if person_id not in votes and (lang := vote(hits)) is not None:
            votes[person_id].append((lang, ts, words))
            together.add(person_id)
    return votes, together


def is_sure(n_votes: int | None, n_words: int | None) -> bool:
    """Whether a stored answer is sure: MIN_VOTES days, or fewer agreeing days with real text.
    All the days together (`n_votes` 0) are never more than likely."""
    n_votes = n_votes or 0
    return n_votes >= MIN_VOTES or (n_votes >= 1 and (n_words or 0) >= SURE_WORDS)


def _answers(units: dict, since: int) -> dict[int, tuple]:
    """Each person's `decide` row, for everyone the text read says something about."""
    votes, together = _votes(units)
    out: dict[int, tuple] = {}
    for person_id, own in votes.items():
        decided = decide(own, since)
        if decided is not None:
            out[person_id] = (*decided[:3], 0, *decided[4:]) if person_id in together else decided
    return out


def decide(votes: list[tuple[int, int, int]], since: int) -> tuple | None:
    """One person's votes [(language index, ts, words)] -> (lang, share, n_words, n_votes,
    second, second_share, recent), or None when no day voted or the one or two days there are
    disagree. `is_sure` says, from the votes and the words, how strong the answer is."""
    recent = [v for v in votes if v[1] >= since]
    chosen, is_recent = (recent, 1) if len(recent) >= MIN_VOTES else (votes, 0)
    if not chosen or (len(chosen) < MIN_VOTES and len({lang for lang, _, _ in chosen}) > 1):
        return None
    count: Counter[int] = Counter(lang for lang, _, _ in chosen)
    last: dict[int, int] = {}
    for lang, ts, _ in chosen:
        last[lang] = max(ts, last.get(lang, 0))
    ranked = sorted(count, key=lambda lang: (-count[lang], -last[lang]))   # a tie goes to the newest
    n = len(chosen)
    second = ranked[1] if len(ranked) > 1 else None
    return (LANGS[ranked[0]], round(count[ranked[0]] / n, 3), sum(w for _, _, w in chosen), n,
            LANGS[second] if second is not None else None,
            round(count[second] / n, 3) if second is not None else None, is_recent)


def build(con, quiet: bool = False, now: int | None = None) -> dict[str, int]:
    """Recompute person_language for every person and replace the table in one short
    transaction (the reading happens before it). When sources have not changed since the last
    build, reuses cached rows by each person's identity composition instead of re-reading text
    (even across `people.build_people` rebuilds that renumber `people.id`). Commits whatever
    the connection had pending first. -> the number of people per language."""
    started = time.monotonic()
    now = int(now or time.time())
    since = now - int(RECENT_YEARS * 365.25 * DAY)
    con.commit()
    src_fp = _sources_fingerprint(con, now)
    cache_valid = (
        _has(con, "person_language_cache")
        and _has(con, "person_language_boiler")
        and _has(con, "meta")
        and db.get_meta(con, "languages_cache_sources") == src_fp
    )
    rows: list[tuple] = []
    new_cache: list[tuple] = []
    boilerplate: set[int] | None = None
    considered = 0
    if _has(con, "people") and _has(con, "person_identities"):
        params = {"min_ts": interactions.MIN_TS, "max_ts": now + interactions.FUTURE_SLACK}
        sigs = _person_signatures(con)
        considered = len(sigs)
        cached: dict[str, tuple] = {}
        if cache_valid:
            cached = {
                sig: rest for sig, *rest in con.execute(
                    "SELECT sig, lang, share, n_words, n_votes, second, second_share, recent"
                    " FROM person_language_cache"
                )
            }
            missing = {pid for pid, sig in sigs.items() if sig not in cached}
            if missing:
                boilerplate = {k for (k,) in con.execute("SELECT key FROM person_language_boiler")}
                answers = _answers(_units(con, params, boilerplate=boilerplate, only=missing), since)
                for pid in missing:
                    decided = answers.get(pid)
                    val = decided if decided is not None else (None, None, None, None, None, None, 0)
                    cached[sigs[pid]] = val
                    new_cache.append((sigs[pid], *val))
            for pid, sig in sigs.items():
                val = cached.get(sig)
                if val and val[0] is not None:
                    rows.append((pid, *val))
        else:
            boilerplate = _find_boilerplate(con, params)
            answers = _answers(_units(con, params, boilerplate=boilerplate), since)
            seen_sigs: set[str] = set()
            for pid in set(sigs) | set(answers):
                decided = answers.get(pid)
                if decided is not None:
                    rows.append((pid, *decided))
                if pid in sigs and sigs[pid] not in seen_sigs:
                    seen_sigs.add(sigs[pid])
                    val = decided if decided is not None else (None, None, None, None, None, None, 0)
                    new_cache.append((sigs[pid], *val))
    con.execute("BEGIN IMMEDIATE")
    try:
        con.execute("DROP TABLE IF EXISTS person_language")
        db.ddl(con, SCHEMA)
        con.executemany("INSERT INTO person_language VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        db.ddl(con, CACHE_SCHEMA)
        if not cache_valid:
            con.execute("DELETE FROM person_language_cache")
            con.execute("DELETE FROM person_language_boiler")
            if new_cache:
                con.executemany("INSERT OR REPLACE INTO person_language_cache VALUES (?, ?, ?, ?, ?, ?, ?, ?)", new_cache)
            if boilerplate:
                con.executemany("INSERT OR IGNORE INTO person_language_boiler VALUES (?)", [(k,) for k in boilerplate])
        elif new_cache:
            con.executemany("INSERT OR REPLACE INTO person_language_cache VALUES (?, ?, ?, ?, ?, ?, ?, ?)", new_cache)
        db.set_meta(con, "languages_fingerprint", fingerprint(con))
        db.set_meta(con, "languages_built_at", now)
        db.set_meta(con, "languages_cache_sources", src_fp)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    by_lang = dict(Counter(row[1] for row in rows).most_common())
    if not quiet:
        said = ", ".join(f"{lang} {i18n.fmt_num(n)}" for lang, n in by_lang.items()) or i18n.t("nenhuma")
        print(i18n.t(
            "Línguas: {n} pessoas com a língua da conversa ({said}), {likely} delas só provável (pouco texto, "
            "em um ou dois dias); {few} sem texto que diga a língua; em {sec} s.",
            n=i18n.fmt_num(len(rows)),
            said=said,
            likely=i18n.fmt_num(sum(1 for row in rows if not is_sure(row[4], row[3]))),
            few=i18n.fmt_num(max(0, considered - len(rows))),
            sec=f"{time.monotonic() - started:.1f}",
        ))
    return by_lang


def ensure(con) -> bool:
    """Rebuild the table if people or sources changed since it was built. True if rebuilt."""
    if is_fresh(con):
        return False
    build(con, quiet=True)
    return True


def of_person(con, person_id: int, likely: bool = False) -> dict | None:
    """{lang, share, n_words, n_votes, second, second_share, recent, sure} of one person, or
    None. Only a sure answer (`is_sure`), unless `likely` asks for the weaker one too."""
    if not _has(con, "person_language"):
        return None
    row = con.execute("SELECT lang, share, n_words, n_votes, second, second_share, recent FROM person_language"
                      " WHERE person_id = ?", (person_id,)).fetchone()
    sure = row is not None and is_sure(row[3], row[2])
    if row is None or not (sure or likely):
        return None
    keys = ("lang", "share", "n_words", "n_votes", "second", "second_share", "recent")
    return {**dict(zip(keys, row)), "recent": bool(row[6]), "sure": sure}


# --- command line ------------------------------------------------------------------


def register(sub) -> list[str]:
    sub.add_parser("linguas", help="calcula a língua principal da conversa com cada pessoa (só números)")
    return ["linguas"]


def run(args) -> None:
    con = db.connect()
    build(con)
    con.close()
