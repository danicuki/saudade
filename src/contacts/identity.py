"""Work out which addresses belong to the mailbox owner, then derive per-message
direction flags and per-address exchange counts.

Everything here is derived and rebuilt on each run, except the `me` table,
where the owner's confirmations and rejections are kept.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from . import db, i18n, paths, surface
from .i18n import N_, t

_CONFIG_AT_IMPORT = paths.CONFIG
CONFIG = _CONFIG_AT_IMPORT

# Takeout writes system labels in the account's language: lexicon "mail.labels" (label -> kind),
# read in the archive's languages (label_kind).
# A local part a program writes from (no-reply@, alertas@), in the archive's languages.
MACHINE_LOCAL = r"(?:^|[._+-]){mail.machine_local}(?:$|[._+-])"
_LIST_DOMAINS = ("yahoogroups.com", "yahoogrupos.com.br", "googlegroups.com", "groups.google.com")
_HEXISH = re.compile(r"[0-9a-f]{16,}")
# A plus-address whose tag is a long random token of letters and digits: a service's reply
# address, one per thread or notification ("buzz+z13zc1...@gmail.com", "reply+AB12...@reply.github.com").
# A person's own alias ("ana+news@...") has a short word as its tag.
_PLUS_TOKEN = re.compile(r"\+(?=[a-z0-9]*\d)(?=[a-z0-9]*[a-z])[a-z0-9]{20,}$")
# Services that hand each user a throwaway address and relay messages through it (event hosts,
# marketplace sellers, rental hosts, a network's "reply to this message"). The address is the
# service's, not the person's: it never becomes a contact. Personal aliases the person keeps
# and answers from (Firefox Relay, Hide My Email) are not here: those are the person.
_RELAY_DOMAINS = ("luma-mail.com", "reply.linkedin.com", "reply.airbnb.com", "marketplace.amazon.com",
                  "in.constantcontact.com", "plus.google.com", "events.sessionize.com")

# Which rows of `me` count as the owner's: confirmed ones, and unreviewed ones found in Sent
# or given as seeds. An address that only sends under the owner's display name may be a
# namesake: it counts once he confirms it (`contacts me --review`).
MINE = "(me.confirmed = 1 OR (me.confirmed IS NULL AND me.source != 'name'))"


def label_kind(label: str, langs: tuple[str, ...] | None = None) -> str | None:
    """sent | draft | spam | trash | chat | inbox for a Takeout system label (in these
    languages, default the archive's), else None."""
    from . import lexicon

    kinds = lexicon.mapping("mail.labels", langs if langs is not None else lexicon.langs("archive"))
    return kinds.get(label.strip().lower())


def _list_domains() -> tuple[str, ...]:
    """Mailing-list domains: the known ones plus the user's (setting `mailing_list_domains`)."""
    from . import settings

    return _LIST_DOMAINS + tuple(settings.get("mailing_list_domains"))


def _relay_domains() -> tuple[str, ...]:
    """Relay services: the known ones plus the user's (setting `relay_domains`)."""
    from . import settings

    return _RELAY_DOMAINS + tuple(settings.get("relay_domains"))


def is_relay(domain: str) -> bool:
    return any(domain == d or domain.endswith("." + d) for d in _relay_domains())


def machine_local(langs: tuple[str, ...] | None = None) -> re.Pattern:
    """A program's local part, in these languages (default: the archive's)."""
    from . import lexicon

    return lexicon.compile(MACHINE_LOCAL, langs if langs is not None else lexicon.langs("archive"))


def is_machine(email: str) -> bool:
    local, _, domain = email.partition("@")
    return bool(
        is_relay(domain) or
        machine_local().search(local)
        or "=" in local
        or _HEXISH.search(local)
        or _PLUS_TOKEN.search(local.lower())
        or len(local) > 48
        or domain.endswith(_list_domains())
        or domain.startswith(("lists.", "listas.", "liste.", "list.", "bounce.", "bounces."))
    )


class _Kept(dict):
    """The table `str.translate` drops accents with, filled with each character as it is met."""

    def __missing__(self, code: int) -> int | None:
        self[code] = kept = None if unicodedata.combining(chr(code)) else code
        return kept


_NO_ACCENTS = _Kept()
_LETTERS = re.compile(r"[a-z]+")


def plain(text: str) -> str:
    """Lowercase and without accents. Every name and every message read goes through here, so
    plain English letters, which have nothing to drop, take the short way."""
    if text.isascii():
        return text.lower()
    return unicodedata.normalize("NFKD", text).translate(_NO_ACCENTS).lower()


def norm_name(name: str) -> str:
    return " ".join(_LETTERS.findall(plain(name)))


def load_seeds() -> list[str]:
    from . import settings

    cfg = Path(CONFIG) if CONFIG != _CONFIG_AT_IMPORT else settings.path()
    if not cfg.exists():
        raise SystemExit(surface.say(
            terminal=N_('Crie {cfg} com seu endereço principal, por exemplo: {"me": ["voce@exemplo.com"]}'),
            screen=N_(
                "Informe o seu endereço de e-mail principal em Preferências → Seus endereços de e-mail "
                "antes de identificar as mensagens."
            ),
            cfg=cfg,
        ))
    seeds = [s.strip().lower() for s in json.loads(cfg.read_text()).get("me", [])]
    if not seeds:
        raise SystemExit(surface.say(
            terminal=N_('{cfg} precisa de pelo menos um endereço em "me"'),
            screen=N_(
                "Informe pelo menos um endereço seu em Preferências → Seus endereços de e-mail "
                "antes de identificar as mensagens."
            ),
            cfg=cfg,
        ))
    return seeds


def _find_me(con) -> None:
    seeds = load_seeds()
    for email in seeds:
        con.execute(
            "INSERT INTO me(email, source, confirmed) VALUES (?, 'seed', 1) "
            "ON CONFLICT(email) DO UPDATE SET confirmed = 1",
            (email,),
        )

    # Classify labels; if no known "Sent" name is present, pick the label whose
    # messages are most consistently written by the seed address.
    labels = con.execute("SELECT label, COUNT(*) FROM message_labels GROUP BY label").fetchall()
    kinds = {label: label_kind(label) for label, _ in labels}
    how = t("nome conhecido")
    if "sent" not in kinds.values():
        marks = ",".join("?" * len(seeds))
        rows = con.execute(
            f"""
            SELECT ml.label, COUNT(*) AS n, SUM(ml.message_id IN (
                SELECT a.message_id FROM message_addresses a JOIN addresses ad ON ad.id = a.address_id
                WHERE a.role = 'from' AND ad.email IN ({marks}))) AS n_seed
            FROM message_labels ml GROUP BY ml.label HAVING n >= 50
            """,
            seeds,
        ).fetchall()
        best = max(rows, key=lambda r: r[2] * (r[2] / r[1]) ** 2, default=None)
        if best and best[2] / best[1] >= 0.5:
            kinds[best[0]] = "sent"
            how = t("inferido ({pct}% das mensagens são do endereço principal)",
                    pct=f"{100 * best[2] / best[1]:.0f}")
        else:
            how = t("não encontrado")
    con.execute("DROP TABLE IF EXISTS label_kinds")
    con.execute("CREATE TABLE label_kinds (label TEXT PRIMARY KEY, kind TEXT, n INTEGER)")
    con.executemany(
        "INSERT INTO label_kinds VALUES (?, ?, ?)", [(label, kinds[label], n) for label, n in labels]
    )
    print(t("Marcador de enviados: {how}", how=how))

    # Anything that wrote messages sitting in Sent is one of the owner's addresses.
    rows = con.execute(
        """
        SELECT ad.email, COUNT(DISTINCT a.message_id) AS n
        FROM message_labels ml
        JOIN label_kinds lk ON lk.label = ml.label AND lk.kind = 'sent'
        JOIN message_addresses a ON a.message_id = ml.message_id AND a.role = 'from'
        JOIN addresses ad ON ad.id = a.address_id
        GROUP BY ad.email HAVING n >= 3
        """
    ).fetchall()
    con.executemany(
        "INSERT INTO me(email, source, n_sent) VALUES (?, 'sent', ?) "
        "ON CONFLICT(email) DO UPDATE SET n_sent = excluded.n_sent",
        rows,
    )

    # Old addresses that never made it into Sent: same display name as the owner.
    names: Counter[str] = Counter()
    for name, n in con.execute(
        """
        SELECT a.name, COUNT(*) FROM message_addresses a
        JOIN addresses ad ON ad.id = a.address_id
        JOIN me ON me.email = ad.email AND me.confirmed IS NOT 0 AND me.source IN ('seed', 'sent', 'owner')
        WHERE a.role = 'from' AND a.name IS NOT NULL GROUP BY a.name
        """
    ):
        key = norm_name(name)
        if len(key.split()) >= 2:
            names[key] += n
    total = sum(names.values())
    owner_names = {k for k, n in names.items() if n >= 0.1 * total}

    known = {email for (email,) in con.execute("SELECT email FROM me")}
    as_owner: defaultdict[str, int] = defaultdict(int)
    as_anyone: defaultdict[str, int] = defaultdict(int)
    for email, name, n in con.execute(
        """
        SELECT ad.email, a.name, COUNT(*) FROM message_addresses a
        JOIN addresses ad ON ad.id = a.address_id
        WHERE a.role = 'from' GROUP BY ad.email, a.name
        """
    ):
        as_anyone[email] += n
        if name and norm_name(name) in owner_names:
            as_owner[email] += n
    candidates = [
        (email, n)
        for email, n in as_owner.items()
        if email not in known and n >= 2 and n >= 0.8 * as_anyone[email] and not is_machine(email)
    ]
    con.executemany("INSERT INTO me(email, source, n_sent) VALUES (?, 'name', ?)", candidates)
    con.commit()


def _derive(con) -> None:
    con.executescript(
        f"""
        DROP TABLE IF EXISTS temp.me_ids;
        CREATE TEMP TABLE me_ids AS
            SELECT ad.id AS address_id FROM addresses ad
            JOIN me ON me.email = ad.email WHERE {MINE};

        DROP TABLE IF EXISTS temp.from_me;
        CREATE TEMP TABLE from_me (message_id INTEGER PRIMARY KEY);
        INSERT INTO from_me SELECT DISTINCT message_id FROM message_addresses
            WHERE role = 'from' AND address_id IN (SELECT address_id FROM me_ids);

        DROP TABLE IF EXISTS temp.lab;
        CREATE TEMP TABLE lab (message_id INTEGER PRIMARY KEY, is_sent, is_draft, is_spam, is_trash, is_chat);
        INSERT INTO lab
            SELECT ml.message_id, MAX(lk.kind = 'sent'), MAX(lk.kind = 'draft'), MAX(lk.kind = 'spam'),
                   MAX(lk.kind = 'trash'), MAX(lk.kind = 'chat')
            FROM message_labels ml JOIN label_kinds lk ON lk.label = ml.label
            WHERE lk.kind IS NOT NULL GROUP BY ml.message_id;

        DROP TABLE IF EXISTS temp.rcpt;
        CREATE TEMP TABLE rcpt (message_id INTEGER PRIMARY KEY, n INTEGER);
        INSERT INTO rcpt
            SELECT message_id, COUNT(DISTINCT address_id) FROM message_addresses
            WHERE role IN ('to', 'cc', 'bcc') AND address_id NOT IN (SELECT address_id FROM me_ids)
            GROUP BY message_id;

        DROP TABLE IF EXISTS message_flags;
        CREATE TABLE message_flags AS
            SELECT m.id AS message_id,
                   (fm.message_id IS NOT NULL) AS from_me,
                   COALESCE(lab.is_sent, 0) AS is_sent,
                   COALESCE(lab.is_draft, 0) AS is_draft,
                   COALESCE(lab.is_spam, 0) AS is_spam,
                   COALESCE(lab.is_trash, 0) AS is_trash,
                   COALESCE(lab.is_chat, 0) AS is_chat,
                   COALESCE(m.has_unsub = 1 OR m.list_id IS NOT NULL OR m.auto_submitted = 1
                            OR m.precedence IN ('bulk', 'junk', 'list'), 0) AS is_bulk,
                   COALESCE(rcpt.n, 0) AS n_rcpt
            FROM messages m
            LEFT JOIN from_me fm ON fm.message_id = m.id
            LEFT JOIN lab ON lab.message_id = m.id
            LEFT JOIN rcpt ON rcpt.message_id = m.id;
        CREATE UNIQUE INDEX idx_flags_message ON message_flags(message_id);
        """
    )

    con.execute("DROP TABLE IF EXISTS temp.machines")
    con.execute("CREATE TEMP TABLE machines (address_id INTEGER PRIMARY KEY)")
    con.executemany(
        "INSERT INTO machines VALUES (?)",
        [(i,) for i, email in con.execute("SELECT id, email FROM addresses") if is_machine(email)],
    )

    con.executescript(
        """
        DROP TABLE IF EXISTS address_stats;
        CREATE TABLE address_stats AS
        WITH inbound AS (
            SELECT a.address_id,
                   COUNT(DISTINCT a.message_id) AS n_in,
                   COUNT(DISTINCT CASE WHEN f.is_bulk = 0 THEN a.message_id END) AS n_in_personal,
                   MIN(m.ts) AS first_ts, MAX(m.ts) AS last_ts
            FROM message_addresses a
            JOIN message_flags f ON f.message_id = a.message_id
            JOIN messages m ON m.id = a.message_id
            WHERE a.role = 'from' AND f.from_me = 0 AND f.is_spam = 0
            GROUP BY a.address_id
        ), outbound AS (
            SELECT a.address_id,
                   COUNT(DISTINCT a.message_id) AS n_out,
                   COUNT(DISTINCT CASE WHEN f.n_rcpt <= 5 THEN a.message_id END) AS n_out_small,
                   COUNT(DISTINCT CASE WHEN f.n_rcpt = 1 THEN a.message_id END) AS n_out_direct,
                   MIN(m.ts) AS first_ts, MAX(m.ts) AS last_ts
            FROM message_addresses a
            JOIN message_flags f ON f.message_id = a.message_id
            JOIN messages m ON m.id = a.message_id
            WHERE a.role IN ('to', 'cc', 'bcc') AND f.from_me = 1 AND f.is_spam = 0 AND f.is_draft = 0
            GROUP BY a.address_id
        )
        SELECT ad.id AS address_id,
               COALESCE(i.n_in, 0) AS n_in,
               COALESCE(i.n_in_personal, 0) AS n_in_personal,
               COALESCE(o.n_out, 0) AS n_out,
               COALESCE(o.n_out_small, 0) AS n_out_small,
               COALESCE(o.n_out_direct, 0) AS n_out_direct,
               MIN(COALESCE(i.first_ts, o.first_ts), COALESCE(o.first_ts, i.first_ts)) AS first_ts,
               MAX(COALESCE(i.last_ts, o.last_ts), COALESCE(o.last_ts, i.last_ts)) AS last_ts,
               (ad.id IN (SELECT address_id FROM machines)) AS is_machine
        FROM addresses ad
        LEFT JOIN inbound i ON i.address_id = ad.id
        LEFT JOIN outbound o ON o.address_id = ad.id
        WHERE ad.id NOT IN (SELECT address_id FROM me_ids);
        CREATE UNIQUE INDEX idx_stats_address ON address_stats(address_id);
        """
    )
    # Flags and stats are keyed by message and address ids, which every ingest renumbers:
    # record which ingest they were computed from (people.py refuses stale ones).
    ingested = db.get_meta(con, "ingested_at")
    if ingested is not None:
        db.set_meta(con, "identified_at", ingested)
    db.analyze(con)   # message_flags is new: without statistics the people rebuild crawls
    con.commit()
    from . import text_index

    text_index.sync_if_present(con, chat=False, email=True)


_DERIVED_SCHEMA = """
CREATE TABLE IF NOT EXISTS label_kinds (label TEXT PRIMARY KEY, kind TEXT, n INTEGER);
CREATE TABLE IF NOT EXISTS message_flags (
    message_id INTEGER PRIMARY KEY,
    from_me INTEGER,
    is_sent INTEGER,
    is_draft INTEGER,
    is_spam INTEGER,
    is_trash INTEGER,
    is_chat INTEGER,
    is_bulk INTEGER,
    n_rcpt INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_flags_message ON message_flags(message_id);
CREATE TABLE IF NOT EXISTS address_stats (
    address_id INTEGER PRIMARY KEY,
    n_in INTEGER,
    n_in_personal INTEGER,
    n_out INTEGER,
    n_out_small INTEGER,
    n_out_direct INTEGER,
    first_ts INTEGER,
    last_ts INTEGER,
    is_machine INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_stats_address ON address_stats(address_id);
"""


def _optional_seeds() -> list[str]:
    from . import settings

    cfg = Path(CONFIG) if CONFIG != _CONFIG_AT_IMPORT else settings.path()
    if not cfg.is_file():
        return []
    try:
        raw = json.loads(cfg.read_text()).get("me", [])
    except (OSError, ValueError):
        return []
    return [s.strip().lower() for s in raw if isinstance(s, str) and s.strip()]


def _update_signature_phones_incremental(con, new_mids: set[int], prev_ingested_at: str | None) -> None:
    if not prev_ingested_at or not new_mids:
        return
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'signature_phones'").fetchone():
        return
    if db.get_meta(con, "signature_phones_version") != "2":
        return
    from . import lexicon, people, settings
    from .phones import normalize_phone

    region = settings.get("default_region")
    langs = lexicon.langs("archive")
    suffix = f"|{region}" + (f"|{','.join(langs)}" if langs != lexicon.LANGS + lexicon.EXTRA else "")
    if db.get_meta(con, "signature_phones_ingest", "") != f"{prev_ingested_at}{suffix}":
        return
    found: dict[tuple[int, str], int] = defaultdict(int)
    for address_id, body in con.execute(
        """
        SELECT a.address_id, m.body FROM messages m
        JOIN message_flags f ON f.message_id = m.id
        JOIN message_addresses a ON a.message_id = m.id AND a.role = 'from'
        WHERE m.id IN (SELECT value FROM json_each(?))
          AND f.from_me = 0 AND f.is_bulk = 0 AND f.is_spam = 0
          AND m.body GLOB '*[0-9][0-9][0-9][0-9]*'
        """,
        (json.dumps(sorted(new_mids)),),
    ):
        for raw in set(people._PHONE_TEXT.findall(people.own_text(body or "", langs)[-1500:])):
            if phone := normalize_phone(raw, region):
                found[(address_id, phone)] += 1
    if found:
        con.executemany(
            "INSERT INTO signature_phones(address_id, phone, n) VALUES (?, ?, ?) "
            "ON CONFLICT(address_id, phone) DO UPDATE SET n = signature_phones.n + excluded.n",
            [(a, ph, n) for (a, ph), n in found.items()],
        )
    now_ingested = db.get_meta(con, "ingested_at") or ""
    db.set_meta(con, "signature_phones_ingest", f"{now_ingested}{suffix}")


def identify_incremental(
    con=None,
    *,
    touched_messages=(),
    prev_ingested_at: str | None = None,
) -> dict[str, int]:
    """Incrementally update `label_kinds`, `me`, `message_flags`, `address_stats`, and email
    `identities` for newly ingested or label-merged messages without re-scanning the mailbox."""
    from . import ingest

    own_con = con is None
    con = con or db.connect()
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "messages" not in tables:
            return {"messages": 0, "addresses": 0}
        if ingest.body_new_stale(con):
            ingest.recut_bodies(con)

        if not con.in_transaction:
            con.execute("BEGIN")
        try:
            db.invalidate_init_cache(con)
            db.ddl(con, _DERIVED_SCHEMA)

            prev_mine = {
                r[0] for r in con.execute(f"SELECT ad.id FROM addresses ad JOIN me ON me.email = ad.email WHERE {MINE}")
            }
            for email in _optional_seeds():
                con.execute(
                    "INSERT INTO me(email, source, confirmed) VALUES (?, 'seed', 1) "
                    "ON CONFLICT(email) DO UPDATE SET confirmed = 1",
                    (email,),
                )

            unflagged = {
                r[0]
                for r in con.execute(
                    "SELECT m.id FROM messages m LEFT JOIN message_flags f ON f.message_id = m.id "
                    "WHERE f.message_id IS NULL"
                )
            }
            explicit_touched = {int(m) for m in (touched_messages or ())}
            target_mids = unflagged | explicit_touched

            if target_mids:
                mids_json = json.dumps(sorted(target_mids))
                touched_labels = [
                    r[0]
                    for r in con.execute(
                        "SELECT DISTINCT label FROM message_labels WHERE message_id IN (SELECT value FROM json_each(?))",
                        (mids_json,),
                    )
                ]
                if touched_labels:
                    existing_kinds = dict(con.execute("SELECT label, kind FROM label_kinds"))
                    counts = con.execute(
                        "SELECT label, COUNT(*) FROM message_labels WHERE label IN (SELECT value FROM json_each(?)) "
                        "GROUP BY label",
                        (json.dumps(touched_labels),),
                    ).fetchall()
                    con.executemany(
                        "INSERT OR REPLACE INTO label_kinds(label, kind, n) VALUES (?, ?, ?)",
                        [
                            (
                                lbl,
                                existing_kinds[lbl]
                                if lbl in existing_kinds
                                else (label_kind(lbl) or label_kind(lbl, ("en",))),
                                cnt,
                            )
                            for lbl, cnt in counts
                        ],
                    )

                sent_senders = [
                    r[0]
                    for r in con.execute(
                        """
                        SELECT DISTINCT a.address_id
                        FROM message_labels ml
                        JOIN label_kinds lk ON lk.label = ml.label AND lk.kind = 'sent'
                        JOIN message_addresses a ON a.message_id = ml.message_id AND a.role = 'from'
                        WHERE ml.message_id IN (SELECT value FROM json_each(?))
                        """,
                        (mids_json,),
                    )
                ]
                if sent_senders:
                    sent_rows = con.execute(
                        """
                        SELECT ad.email, COUNT(DISTINCT a.message_id) AS n
                        FROM message_addresses a
                        JOIN message_labels ml ON ml.message_id = a.message_id
                        JOIN label_kinds lk ON lk.label = ml.label AND lk.kind = 'sent'
                        JOIN addresses ad ON ad.id = a.address_id
                        WHERE a.role = 'from' AND a.address_id IN (SELECT value FROM json_each(?))
                        GROUP BY ad.id HAVING n >= 3
                        """,
                        (json.dumps(sent_senders),),
                    ).fetchall()
                    if sent_rows:
                        con.executemany(
                            "INSERT INTO me(email, source, n_sent) VALUES (?, 'sent', ?) "
                            "ON CONFLICT(email) DO UPDATE SET n_sent = excluded.n_sent",
                            sent_rows,
                        )

            curr_mine = {
                r[0] for r in con.execute(f"SELECT ad.id FROM addresses ad JOIN me ON me.email = ad.email WHERE {MINE}")
            }
            changed_mine = curr_mine ^ prev_mine
            if changed_mine:
                extra_mids = {
                    r[0]
                    for r in con.execute(
                        "SELECT DISTINCT message_id FROM message_addresses "
                        "WHERE address_id IN (SELECT value FROM json_each(?))",
                        (json.dumps(sorted(changed_mine)),),
                    )
                }
                target_mids |= extra_mids

            mine_json = json.dumps(sorted(curr_mine))
            if target_mids:
                mids_json = json.dumps(sorted(target_mids))
                con.execute(
                    "DELETE FROM message_flags WHERE message_id IN (SELECT value FROM json_each(?))",
                    (mids_json,),
                )
                con.execute(
                    """
                    WITH target AS (
                        SELECT value AS message_id FROM json_each(:mids)
                    ),
                    me_ids AS (
                        SELECT value AS address_id FROM json_each(:mine)
                    ),
                    from_me AS (
                        SELECT DISTINCT a.message_id
                        FROM message_addresses a
                        JOIN target t ON t.message_id = a.message_id
                        WHERE a.role = 'from' AND a.address_id IN (SELECT address_id FROM me_ids)
                    ),
                    lab AS (
                        SELECT ml.message_id,
                               MAX(lk.kind = 'sent') AS is_sent,
                               MAX(lk.kind = 'draft') AS is_draft,
                               MAX(lk.kind = 'spam') AS is_spam,
                               MAX(lk.kind = 'trash') AS is_trash,
                               MAX(lk.kind = 'chat') AS is_chat
                        FROM message_labels ml
                        JOIN target t ON t.message_id = ml.message_id
                        JOIN label_kinds lk ON lk.label = ml.label
                        WHERE lk.kind IS NOT NULL
                        GROUP BY ml.message_id
                    ),
                    rcpt AS (
                        SELECT a.message_id, COUNT(DISTINCT a.address_id) AS n
                        FROM message_addresses a
                        JOIN target t ON t.message_id = a.message_id
                        WHERE a.role IN ('to', 'cc', 'bcc')
                          AND a.address_id NOT IN (SELECT address_id FROM me_ids)
                        GROUP BY a.message_id
                    )
                    INSERT INTO message_flags
                    SELECT m.id AS message_id,
                           (fm.message_id IS NOT NULL) AS from_me,
                           COALESCE(lab.is_sent, 0) AS is_sent,
                           COALESCE(lab.is_draft, 0) AS is_draft,
                           COALESCE(lab.is_spam, 0) AS is_spam,
                           COALESCE(lab.is_trash, 0) AS is_trash,
                           COALESCE(lab.is_chat, 0) AS is_chat,
                           COALESCE(m.has_unsub = 1 OR m.list_id IS NOT NULL OR m.auto_submitted = 1
                                    OR m.precedence IN ('bulk', 'junk', 'list'), 0) AS is_bulk,
                           COALESCE(rcpt.n, 0) AS n_rcpt
                    FROM messages m
                    JOIN target t ON t.message_id = m.id
                    LEFT JOIN from_me fm ON fm.message_id = m.id
                    LEFT JOIN lab ON lab.message_id = m.id
                    LEFT JOIN rcpt ON rcpt.message_id = m.id
                    """,
                    {"mids": mids_json, "mine": mine_json},
                )

            target_aids = set(changed_mine) | {
                r[0]
                for r in con.execute(
                    "SELECT ad.id FROM addresses ad LEFT JOIN address_stats s ON s.address_id = ad.id "
                    "WHERE s.address_id IS NULL"
                )
            }
            if target_mids:
                target_aids |= {
                    r[0]
                    for r in con.execute(
                        "SELECT DISTINCT address_id FROM message_addresses "
                        "WHERE message_id IN (SELECT value FROM json_each(?))",
                        (json.dumps(sorted(target_mids)),),
                    )
                }

            to_clear = sorted(target_aids | curr_mine)
            if to_clear:
                con.execute(
                    "DELETE FROM address_stats WHERE address_id IN (SELECT value FROM json_each(?))",
                    (json.dumps(to_clear),),
                )

            non_mine_aids = sorted(target_aids - curr_mine)
            if non_mine_aids:
                aids_json = json.dumps(non_mine_aids)
                machines = [
                    aid
                    for aid, em in con.execute(
                        "SELECT id, email FROM addresses WHERE id IN (SELECT value FROM json_each(?))",
                        (aids_json,),
                    )
                    if is_machine(em)
                ]
                con.execute(
                    """
                    WITH target_ad AS (
                        SELECT value AS address_id FROM json_each(:aids)
                    ),
                    mach AS (
                        SELECT value AS address_id FROM json_each(:machines)
                    ),
                    inbound AS (
                        SELECT a.address_id,
                               COUNT(DISTINCT a.message_id) AS n_in,
                               COUNT(DISTINCT CASE WHEN f.is_bulk = 0 THEN a.message_id END) AS n_in_personal,
                               MIN(m.ts) AS first_ts, MAX(m.ts) AS last_ts
                        FROM message_addresses a
                        JOIN target_ad t ON t.address_id = a.address_id
                        JOIN message_flags f ON f.message_id = a.message_id
                        JOIN messages m ON m.id = a.message_id
                        WHERE a.role = 'from' AND f.from_me = 0 AND f.is_spam = 0
                        GROUP BY a.address_id
                    ),
                    outbound AS (
                        SELECT a.address_id,
                               COUNT(DISTINCT a.message_id) AS n_out,
                               COUNT(DISTINCT CASE WHEN f.n_rcpt <= 5 THEN a.message_id END) AS n_out_small,
                               COUNT(DISTINCT CASE WHEN f.n_rcpt = 1 THEN a.message_id END) AS n_out_direct,
                               MIN(m.ts) AS first_ts, MAX(m.ts) AS last_ts
                        FROM message_addresses a
                        JOIN target_ad t ON t.address_id = a.address_id
                        JOIN message_flags f ON f.message_id = a.message_id
                        JOIN messages m ON m.id = a.message_id
                        WHERE a.role IN ('to', 'cc', 'bcc') AND f.from_me = 1 AND f.is_spam = 0 AND f.is_draft = 0
                        GROUP BY a.address_id
                    )
                    INSERT INTO address_stats
                    SELECT ad.id AS address_id,
                           COALESCE(i.n_in, 0) AS n_in,
                           COALESCE(i.n_in_personal, 0) AS n_in_personal,
                           COALESCE(o.n_out, 0) AS n_out,
                           COALESCE(o.n_out_small, 0) AS n_out_small,
                           COALESCE(o.n_out_direct, 0) AS n_out_direct,
                           MIN(COALESCE(i.first_ts, o.first_ts), COALESCE(o.first_ts, i.first_ts)) AS first_ts,
                           MAX(COALESCE(i.last_ts, o.last_ts), COALESCE(o.last_ts, i.last_ts)) AS last_ts,
                           (ad.id IN (SELECT address_id FROM mach)) AS is_machine
                    FROM addresses ad
                    JOIN target_ad t ON t.address_id = ad.id
                    LEFT JOIN inbound i ON i.address_id = ad.id
                    LEFT JOIN outbound o ON o.address_id = ad.id
                    """,
                    {"aids": aids_json, "machines": json.dumps(machines)},
                )

            if curr_mine or non_mine_aids:
                for (em,) in con.execute(
                    """
                    SELECT ad.email FROM addresses ad
                    LEFT JOIN address_stats s ON s.address_id = ad.id
                    WHERE ad.id IN (SELECT value FROM json_each(:mine))
                       OR (ad.id IN (SELECT value FROM json_each(:aids))
                           AND COALESCE(s.is_machine, 0) = 0
                           AND (COALESCE(s.n_in_personal, 0) >= 1 OR COALESCE(s.n_out, 0) >= 1))
                    """,
                    {"mine": mine_json, "aids": json.dumps(non_mine_aids)},
                ):
                    db.identity_id(con, "email", em)

            if not changed_mine and not (explicit_touched - unflagged):
                _update_signature_phones_incremental(con, unflagged, prev_ingested_at)

            ingested = db.get_meta(con, "ingested_at")
            if ingested is not None:
                db.set_meta(con, "identified_at", ingested)
            con.commit()
            from . import text_index

            text_index.sync_if_present(con, chat=False, email=True)
        except BaseException:
            con.rollback()
            raise

        return {"messages": len(target_mids), "addresses": len(non_mine_aids)}
    finally:
        if own_con:
            con.close()


def identify() -> None:
    con = db.connect()
    if db.get_meta(con, "ingest_state") not in (None, "done"):
        con.close()
        raise SystemExit(surface.say(
            terminal=N_(
                "A indexação do e-mail não terminou: espere `contacts ingest` acabar (ou rode de novo, "
                "se ele parou no meio) e depois rode `contacts identify`."
            ),
            screen=N_(
                "A indexação do e-mail não terminou: na tela Fontes, espere a etapa Indexar e-mail acabar "
                "(ou atualize essa etapa de novo, se parou no meio) e depois atualize Identificar seus endereços."
            ),
        ))
    from . import ingest

    if ingest.body_new_stale(con):
        print(t("Recortando mensagens para as línguas do arquivo..."), flush=True)
        n_recut = ingest.recut_bodies(con)
        print("  " + t("{n} mensagem(ns) atualizada(s).", n=i18n.fmt_num(n_recut)), flush=True)
    _find_me(con)
    by_source = dict(
        con.execute(f"SELECT me.source, COUNT(*) FROM me WHERE {MINE} GROUP BY me.source")
    )
    n_owner = by_source.get("owner", 0)
    if n_owner:
        print(t(
            "Endereços seus: {seed} informado(s), {sent} achado(s) em Enviados, "
            "{name} pelo seu nome, {owner} marcado(s) como você.",
            seed=by_source.get("seed", 0),
            sent=by_source.get("sent", 0),
            name=by_source.get("name", 0),
            owner=n_owner,
        ))
    else:
        print(t(
            "Endereços seus: {seed} informado(s), {sent} achado(s) em Enviados, {name} pelo seu nome.",
            seed=by_source.get("seed", 0),
            sent=by_source.get("sent", 0),
            name=by_source.get("name", 0),
        ))
    print(t("Calculando direção das mensagens e números por endereço..."), flush=True)
    _derive(con)
    from . import text_index

    text_index.sync(con)
    pending = con.execute("SELECT COUNT(*) FROM me WHERE confirmed IS NULL").fetchone()[0]
    con.close()
    print(t("Pronto."))
    if pending:
        print(surface.say(
            terminal=N_(
                "{pending} endereço(s) aguardando sua conferência; os que só têm o seu nome não contam como "
                "seus até você confirmar (rode `contacts me --review`)."
            ),
            screen=N_(
                "{pending} endereço(s) aguardando sua conferência; os que só têm o seu nome não contam como "
                "seus até você confirmar em Preferências → Seus endereços de e-mail."
            ),
            pending=pending,
        ))


def pending_me(con) -> list[dict]:
    """Unconfirmed candidate addresses of the owner (`confirmed IS NULL`), without printing them."""
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "me" not in tables:
        return []
    return [
        {"email": email, "source": source, "n_sent": int(n or 0)}
        for email, source, n in con.execute(
            "SELECT email, source, n_sent FROM me WHERE confirmed IS NULL ORDER BY n_sent DESC, email ASC"
        )
    ]


def curate_me(
    con,
    *,
    add: list[str] | None = None,
    confirm: list[str] | None = None,
    reject: list[str] | None = None,
    confirm_all: bool = False,
) -> int:
    """Record owner confirmations, additions, or rejections in `me` without printing addresses."""
    changed = 0
    for email in add or ():
        norm = email.strip().lower()
        if norm:
            cur = con.execute(
                "INSERT INTO me(email, source, confirmed) VALUES (?, 'seed', 1) "
                "ON CONFLICT(email) DO UPDATE SET confirmed = 1",
                (norm,),
            )
            changed += max(cur.rowcount, 0)
    for email in confirm or ():
        norm = email.strip().lower()
        if norm:
            cur = con.execute("UPDATE me SET confirmed = 1 WHERE email = ?", (norm,))
            changed += max(cur.rowcount, 0)
    for email in reject or ():
        norm = email.strip().lower()
        if norm:
            cur = con.execute("UPDATE me SET confirmed = 0 WHERE email = ?", (norm,))
            changed += max(cur.rowcount, 0)
    if confirm_all:
        cur = con.execute("UPDATE me SET confirmed = 1 WHERE confirmed IS NULL")
        changed += max(cur.rowcount, 0)
    if add or confirm or reject or confirm_all:
        con.commit()
    return changed


def print_me(add: list[str] | None = None, reject: list[str] | None = None, confirm_all: bool = False) -> None:
    """Show (and curate) the owner's addresses. Prints addresses: run it yourself."""
    con = db.connect()
    try:
        curate_me(con, add=add, reject=reject, confirm_all=confirm_all)
        state = {None: t("a conferir"), 1: t("seu"), 0: t("não é seu")}
        for email, source, n, confirmed in con.execute(
            "SELECT email, source, n_sent, confirmed FROM me ORDER BY confirmed IS NULL DESC, n_sent DESC"
        ):
            print(f"{state[confirmed]:>10}  {source:<5} {i18n.fmt_num(n or 0):>7}  {email}")
        if add or reject or confirm_all:
            print("\n" + t("Alterado. Rode `contacts identify` para recalcular."))
    finally:
        con.close()


_ALIAS_SQL = f"""
    WITH mine AS (
        SELECT ad.id FROM addresses ad JOIN me ON me.email = ad.email WHERE {MINE}
    ), stray AS (
        SELECT f.message_id FROM message_flags f
        WHERE f.from_me = 0 AND f.is_bulk = 0 AND f.is_spam = 0 AND NOT EXISTS (
            SELECT 1 FROM message_addresses a WHERE a.message_id = f.message_id
            AND a.role IN ('to', 'cc') AND a.address_id IN (SELECT id FROM mine))
    )
    SELECT ad.email, COUNT(DISTINCT a.message_id) AS n,
           (SELECT COUNT(*) FROM message_addresses b WHERE b.address_id = ad.id AND b.role = 'from'),
           strftime('%Y', MIN(m.ts), 'unixepoch'), strftime('%Y', MAX(m.ts), 'unixepoch')
    FROM stray JOIN message_addresses a ON a.message_id = stray.message_id AND a.role IN ('to', 'cc')
    JOIN addresses ad ON ad.id = a.address_id JOIN messages m ON m.id = a.message_id
    WHERE ad.email NOT IN (SELECT email FROM me)
    GROUP BY ad.id ORDER BY n DESC LIMIT ?
"""


def print_alias_candidates(limit: int = 40) -> None:
    """Addresses that received mail kept in this mailbox although none of the
    owner's known addresses was a recipient: forgotten aliases of the owner,
    or group addresses (a team, a class). Prints addresses: run it yourself."""
    con = db.connect()
    print(t("Endereços que receberam mensagens guardadas na sua caixa sem você estar entre os destinatários."))
    print(t("Se algum for seu (apelido, redirecionamento), marque com: contacts me --add ENDERECO") + "\n")
    print(f"{t('recebidas'):>9}  {t('enviou'):>6}  {t('anos'):<9}  {t('endereço')}")
    for email, n, n_from, first, last in con.execute(_ALIAS_SQL, (limit,)):
        print(f"{i18n.fmt_num(n):>9}  {i18n.fmt_num(n_from):>6}  {first}-{last}  {email}")
    con.close()


def review(limit: int = 40) -> None:
    """Ask, one address at a time, whether it belongs to the owner; then recompute.
    Interactive and prints addresses: run it yourself."""
    con = db.connect()
    pending = con.execute(
        "SELECT email, source, n_sent FROM me WHERE confirmed IS NULL ORDER BY n_sent DESC"
    ).fetchall()
    candidates = con.execute(_ALIAS_SQL, (limit,)).fetchall()
    print(t("Para cada endereço: s = é meu, n = não é meu, Enter = pular, q = parar.") + "\n")
    changed = 0

    def ask(text: str) -> str:
        try:
            return input(text + "  " + t("[s/n/Enter/q]") + " ").strip().lower()[:1]
        except EOFError:
            return "q"

    stop = False
    if pending:
        print(t("-- {n} endereços que o programa acha que são seus --", n=len(pending)))
    for email, source, n_sent in pending:
        why = t("achado em Enviados") if source == "sent" else t("tem o seu nome")
        answer = ask(t("{email}  ({why}, {n} mensagens enviadas)",
                       email=email, why=why, n=i18n.fmt_num(n_sent or 0)))
        if answer == "q":
            stop = True
            break
        if answer in ("s", "y", "n"):
            con.execute("UPDATE me SET confirmed = ? WHERE email = ?", (int(answer in ("s", "y")), email))
            changed += 1
    if not stop and candidates:
        print("\n" + t("-- endereços que receberam mensagens da sua caixa sem você nos destinatários --"))
        print("   " + t("(responda s só se o endereço for SEU; de outra pessoa ou de grupo, n ou Enter)"))
    for email, n, n_from, first, last in ([] if stop else candidates):
        answer = ask(t("{email}  ({received} recebidas, {sent} enviadas, {first}-{last})",
                       email=email, received=i18n.fmt_num(n), sent=i18n.fmt_num(n_from),
                       first=first, last=last))
        if answer == "q":
            break
        if answer in ("s", "y"):
            con.execute("INSERT INTO me(email, source, confirmed) VALUES (?, 'seed', 1)", (email,))
            changed += 1
    con.commit()
    con.close()
    if not changed:
        print("\n" + t("Nada alterado."))
        return
    print("\n" + t("{changed} resposta(s) gravada(s). Recalculando...", changed=changed))
    from .people import build_people

    identify()
    build_people()
