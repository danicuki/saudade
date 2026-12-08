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

from . import db, paths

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


def norm_name(name: str) -> str:
    s = unicodedata.normalize("NFKD", name)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return " ".join(re.findall(r"[a-z]+", s))


def load_seeds() -> list[str]:
    from . import settings

    cfg = Path(CONFIG) if CONFIG != _CONFIG_AT_IMPORT else settings.path()
    if not cfg.exists():
        raise SystemExit(
            f'Crie {cfg} com seu endereço principal, por exemplo: {{"me": ["voce@exemplo.com"]}}'
        )
    seeds = [s.strip().lower() for s in json.loads(cfg.read_text()).get("me", [])]
    if not seeds:
        raise SystemExit(f'{cfg} precisa de pelo menos um endereço em "me"')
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
    how = "nome conhecido"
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
            how = f"inferido ({100 * best[2] / best[1]:.0f}% das mensagens são do endereço principal)"
        else:
            how = "não encontrado"
    con.execute("DROP TABLE IF EXISTS label_kinds")
    con.execute("CREATE TABLE label_kinds (label TEXT PRIMARY KEY, kind TEXT, n INTEGER)")
    con.executemany(
        "INSERT INTO label_kinds VALUES (?, ?, ?)", [(label, kinds[label], n) for label, n in labels]
    )
    print(f"Marcador de enviados: {how}")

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


def identify() -> None:
    con = db.connect()
    if db.get_meta(con, "ingest_state") not in (None, "done"):
        con.close()
        raise SystemExit("A indexação do e-mail não terminou: espere `contacts ingest` acabar (ou rode de novo, "
                         "se ele parou no meio) e depois rode `contacts identify`.")
    from . import ingest

    if ingest.body_new_stale(con):
        print("Recortando mensagens para as línguas do arquivo...", flush=True)
        n_recut = ingest.recut_bodies(con)
        print(f"  {n_recut:,} mensagem(ns) atualizada(s).", flush=True)
    _find_me(con)
    by_source = dict(
        con.execute(f"SELECT me.source, COUNT(*) FROM me WHERE {MINE} GROUP BY me.source")
    )
    n_owner = by_source.get("owner", 0)
    extra = f", {n_owner} marcado(s) como você" if n_owner else ""
    print(
        f"Endereços seus: {by_source.get('seed', 0)} informado(s), "
        f"{by_source.get('sent', 0)} achado(s) em Enviados, "
        f"{by_source.get('name', 0)} pelo seu nome{extra}."
    )
    print("Calculando direção das mensagens e números por endereço...", flush=True)
    _derive(con)
    pending = con.execute("SELECT COUNT(*) FROM me WHERE confirmed IS NULL").fetchone()[0]
    con.close()
    print("Pronto.")
    if pending:
        print(f"{pending} endereço(s) aguardando sua conferência; os que só têm o seu nome não contam como "
              f"seus até você confirmar (rode `contacts me --review`).")


def print_me(add: list[str] | None = None, reject: list[str] | None = None, confirm_all: bool = False) -> None:
    """Show (and curate) the owner's addresses. Prints addresses: run it yourself."""
    con = db.connect()
    try:
        for email in add or ():
            con.execute(
                "INSERT INTO me(email, source, confirmed) VALUES (?, 'seed', 1) "
                "ON CONFLICT(email) DO UPDATE SET confirmed = 1",
                (email.strip().lower(),),
            )
        for email in reject or ():
            con.execute("UPDATE me SET confirmed = 0 WHERE email = ?", (email.strip().lower(),))
        if confirm_all:
            con.execute("UPDATE me SET confirmed = 1 WHERE confirmed IS NULL")
        con.commit()
        state = {None: "a conferir", 1: "seu", 0: "não é seu"}
        for email, source, n, confirmed in con.execute(
            "SELECT email, source, n_sent, confirmed FROM me ORDER BY confirmed IS NULL DESC, n_sent DESC"
        ):
            print(f"{state[confirmed]:>10}  {source:<5} {n or 0:>7,}  {email}")
        if add or reject or confirm_all:
            print("\nAlterado. Rode `contacts identify` para recalcular.")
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
    print("Endereços que receberam mensagens guardadas na sua caixa sem você estar entre os destinatários.")
    print("Se algum for seu (apelido, redirecionamento), marque com: contacts me --add ENDERECO\n")
    print(f"{'recebidas':>9}  {'enviou':>6}  {'anos':<9}  endereço")
    for email, n, n_from, first, last in con.execute(_ALIAS_SQL, (limit,)):
        print(f"{n:>9,}  {n_from:>6,}  {first}-{last}  {email}")
    con.close()


def review(limit: int = 40) -> None:
    """Ask, one address at a time, whether it belongs to the owner; then recompute.
    Interactive and prints addresses: run it yourself."""
    con = db.connect()
    pending = con.execute(
        "SELECT email, source, n_sent FROM me WHERE confirmed IS NULL ORDER BY n_sent DESC"
    ).fetchall()
    candidates = con.execute(_ALIAS_SQL, (limit,)).fetchall()
    print("Para cada endereço: s = é meu, n = não é meu, Enter = pular, q = parar.\n")
    changed = 0

    def ask(text: str) -> str:
        try:
            return input(text + "  [s/n/Enter/q] ").strip().lower()[:1]
        except EOFError:
            return "q"

    stop = False
    if pending:
        print(f"-- {len(pending)} endereços que o programa acha que são seus --")
    for email, source, n_sent in pending:
        why = "achado em Enviados" if source == "sent" else "tem o seu nome"
        answer = ask(f"{email}  ({why}, {n_sent or 0:,} mensagens enviadas)")
        if answer == "q":
            stop = True
            break
        if answer in ("s", "n"):
            con.execute("UPDATE me SET confirmed = ? WHERE email = ?", (int(answer == "s"), email))
            changed += 1
    if not stop and candidates:
        print("\n-- endereços que receberam mensagens da sua caixa sem você nos destinatários --")
        print("   (responda s só se o endereço for SEU; de outra pessoa ou de grupo, n ou Enter)")
    for email, n, n_from, first, last in ([] if stop else candidates):
        answer = ask(f"{email}  ({n:,} recebidas, {n_from:,} enviadas, {first}-{last})")
        if answer == "q":
            break
        if answer == "s":
            con.execute("INSERT INTO me(email, source, confirmed) VALUES (?, 'seed', 1)", (email,))
            changed += 1
    con.commit()
    con.close()
    if not changed:
        print("\nNada alterado.")
        return
    print(f"\n{changed} resposta(s) gravada(s). Recalculando...")
    from .people import build_people

    identify()
    build_people()
