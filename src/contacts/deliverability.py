"""Which of the owner's email addresses still reach someone today.

No mail server is ever contacted: probing them hurts the owner's sender
reputation. The verdict comes from evidence already in the mailbox, plus DNS
answers (asked only when the owner turned DNS on, see below):

- Bounces. Delivery-failure notices the owner received name the address that
  failed and why. They are read from the raw message in the mbox when it is
  there (the X-Failed-Recipients header, the machine-readable delivery-status
  part), else from the text the mail system wrote, cut before the copy of the
  original message so the owner's own words are not mistaken for failures.
  A failure is "hard" (no such mailbox or domain), "full" (over quota: an
  abandoned mailbox fills up with spam) or "soft" (delays, spam filters),
  which says nothing about the address.
- Life signs. Mail from the address after a bounce revives it.
- DNS. A domain with neither MX nor A records, or with a null MX, takes no mail.
  Asking DNS leaves the machine: each correspondent's mail domain (the part after
  the @, never the address) goes to the system's resolver, which learns from the
  owner's IP whom he writes to. So it is an online provider like those of
  enrich.py: it runs only when data/config.json has "online": {"dns": true} and
  the command asks for it (`contacts emails --dns`), and each batch is written to
  outbound_log (how many domains, never which) before it is sent. Otherwise only
  the answers already cached in domain_dns are used; a domain never asked counts
  as "DNS did not answer".
- Age. An address silent for years is stale at a provider that deletes idle
  accounts: Microsoft, Yahoo and AOL by their own policies, and any other domain
  where the owner's own messages to long-silent addresses bounced often. So is
  an old address of someone who now writes from a newer one.
- Proof. Having no bounce proves something only for a send made while the
  mailbox kept its failure notices (from the first year with several of them);
  and a sign of life more than ten years old says nothing about today.

The first rule that applies decides:
  dead     hard bounce not followed by mail from the address, or no mail domain
  active   mail from the address in the last three years
  stale    superseded by a newer address of the same person, mailbox found full
           (and no mail from it or tested send after), or no proof for over a
           year at a provider that purges idle accounts
  valid    domain fine, no bounce, and in the last ten years mail from the address
           or a send of the owner's whose failure the mailbox would have kept
  unknown  never exchanged mail (address book only); DNS did not answer or was
           not asked; only unanswered sends from before failures were kept; or
           the last proof is more than ten years old
"""

from __future__ import annotations

import argparse
import email
import json
import re
import subprocess
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

from . import db, enrich, i18n, paths, surface
from .mbox import GMAIL_FROM
from .paths import MBOX
from .text import html_to_text, smart_decode

DAY = 86400
ACTIVE_DAYS = 3 * 365        # mail from the address this recent: it works
OLD_DAYS = 10 * 365          # no proof of life this long: having no bounce no longer says it works
SUPERSEDED_DAYS = 365        # another address of the person newer by this much replaces it
SILENCE_DAYS = 365           # a send after this much silence tests whether the account survived
PURGE_IDLE_DAYS = 365        # at a purging provider, no proof of life this long: the account may be gone
FULL_RETEST_DAYS = 30        # a send this long after a mailbox-full notice, with no new one, tests it again
PURGE_MIN_FAILED = 2         # a domain purges when at least this many tested addresses failed...
PURGE_MIN_SHARE = 0.25       # ...and they are at least this share of those tested
DNS_MAX_AGE_DAYS = 30
DNS_THREADS = 16
DNS_BATCH = 250              # domains per outbound_log row (and per commit)
VERSION = "1"

SCHEMA = """
CREATE TABLE IF NOT EXISTS domain_dns (
    domain TEXT PRIMARY KEY,
    has_mx INTEGER,          -- NULL when DNS did not answer (asked again next run)
    has_a INTEGER,           -- A or AAAA: mail goes there when there is no MX
    null_mx INTEGER,         -- "MX 0 .": the domain declares it takes no mail
    rcode TEXT,              -- NOERROR | NXDOMAIN | SERVFAIL | ... | error
    checked_at INTEGER
);
-- Rebuilt on every refresh from the notices in the mailbox.
CREATE TABLE IF NOT EXISTS email_bounces (
    email TEXT NOT NULL,
    ts INTEGER,
    kind TEXT NOT NULL,      -- hard | full | soft
    code TEXT,               -- enhanced status (5.1.1) or SMTP code (550) when given
    notice TEXT NOT NULL,    -- the notice's Gmail id
    PRIMARY KEY (email, notice)
);
CREATE TABLE IF NOT EXISTS email_status (
    email TEXT PRIMARY KEY,
    status TEXT NOT NULL,    -- active | valid | stale | dead | unknown
    rule TEXT NOT NULL,      -- the evidence that decided (see RULES)
    reason TEXT NOT NULL,    -- the same, in words, for the owner
    last_inbound INTEGER,    -- last message from the address
    last_outbound INTEGER,   -- last message the owner sent to it
    last_bounce INTEGER,     -- latest hard or mailbox-full failure
    checked_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_email_status_status ON email_status(status);
CREATE TABLE IF NOT EXISTS email_owner (
    email TEXT PRIMARY KEY,
    verdict TEXT NOT NULL,   -- ok (it is theirs and works) | morto (it no longer works) | nao_e (not theirs)
    created_at INTEGER NOT NULL
);
"""

OWNER_VERDICT = {   # the owner's word beats any evidence, and survives every recomputation
    "ok": ("active", "owner", "você confirmou que é o e-mail certo"),
    "morto": ("dead", "owner", "você disse que este e-mail não funciona mais"),
}
OWNER_ADDED_RULE = "owner_added"
OWNER_ADDED_REASON = "adicionado por você"


def owner_verdicts(con) -> dict[str, str]:
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'email_owner'").fetchone():
        return {}
    return dict(con.execute("SELECT email, verdict FROM email_owner"))


def owner_added_emails(con) -> set[str]:
    if not _has(con, "owner_identities"):
        return set()
    return {e.lower() for (e,) in con.execute("SELECT value FROM owner_identities WHERE kind = 'email'")}


def _recompute_one(con, email: str, *, create: bool = False) -> tuple[str, str, str] | None:
    """Recompute one address's email_status row from stored evidence (when the owner takes back
    his verdict or adds an email by hand, so the UI immediately reflects the stored evidence)."""
    if not _has(con, "email_status"):
        return None
    email = (email or "").strip().lower()
    row = con.execute(
        "SELECT last_inbound, last_outbound, last_bounce, checked_at FROM email_status WHERE email = ?", (email,),
    ).fetchone()
    if row is None and not create:
        return None
    now = int(time.time())
    if row is None:
        last_in = last_out = last_bounce = None
        if all(_has(con, tbl) for tbl in ("messages", "addresses", "message_addresses", "message_flags")):
            r_in = con.execute(
                "SELECT MAX(m.ts) FROM addresses ad JOIN message_addresses a ON a.address_id = ad.id"
                " JOIN message_flags f ON f.message_id = a.message_id JOIN messages m ON m.id = a.message_id"
                " WHERE ad.email = ? AND m.ts IS NOT NULL AND f.is_spam = 0"
                " AND a.role = 'from' AND f.from_me = 0", (email,),
            ).fetchone()
            r_out = con.execute(
                "SELECT MAX(m.ts) FROM addresses ad JOIN message_addresses a ON a.address_id = ad.id"
                " JOIN message_flags f ON f.message_id = a.message_id JOIN messages m ON m.id = a.message_id"
                " WHERE ad.email = ? AND m.ts IS NOT NULL AND f.is_spam = 0"
                " AND a.role IN ('to', 'cc', 'bcc') AND f.from_me = 1 AND f.is_draft = 0", (email,),
            ).fetchone()
            last_in = r_in[0] if r_in else None
            last_out = r_out[0] if r_out else None
        checked_at = now
    else:
        last_in, last_out, last_bounce, checked_at = row
    bounces = con.execute("SELECT ts, kind, code FROM email_bounces WHERE email = ?", (email,)).fetchall() \
        if _has(con, "email_bounces") else []
    if row is None and bounces:
        last_bounce = max((ts for ts, kind, _ in bounces if kind in ("hard", "full") and ts), default=None)
    said = owner_verdicts(con).get(email)
    if said in OWNER_VERDICT:
        status, rule, reason = OWNER_VERDICT[said]
    else:
        kept_since = _kept_since(
            ts for (ts,) in con.execute("SELECT ts FROM email_bounces WHERE ts IS NOT NULL")
        ) if _has(con, "email_bounces") else None
        domain = ascii_domain(email.rsplit("@", 1)[1]) if "@" in email else None
        dns_row = con.execute(
            "SELECT has_mx, has_a, null_mx, rcode FROM domain_dns WHERE domain = ?", (domain,),
        ).fetchone() if domain and _has(con, "domain_dns") else None
        purge = f"a {who} apaga contas paradas" if domain and (who := known_purger(domain)) else None
        status, rule, reason = verdict(
            last_in=last_in, last_out=last_out, bounces=bounces,
            domain="invalid" if domain is None else domain_state(dns_row),
            purge=purge, newer=None, now=checked_at or now, kept_since=kept_since,
        )
        if status == "unknown" and rule in ("no_history", "dns_error") and email in owner_added_emails(con):
            rule, reason = OWNER_ADDED_RULE, OWNER_ADDED_REASON
    if row is None:
        con.execute(
            "INSERT INTO email_status(email, status, rule, reason, last_inbound, last_outbound, last_bounce, checked_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (email, status, rule, reason, last_in, last_out, last_bounce, checked_at),
        )
    else:
        con.execute(
            "UPDATE email_status SET status = ?, rule = ?, reason = ? WHERE email = ?",
            (status, rule, reason, email),
        )
    return status, rule, reason


def set_owner_verdict(con, email: str, verdict: str | None) -> dict:
    """The owner on one address: 'ok', 'morto', or None to take his word back (the evidence
    decides again right away). Applied to email_status at once when that table exists."""
    con.execute("CREATE TABLE IF NOT EXISTS email_owner (email TEXT PRIMARY KEY, verdict TEXT NOT NULL,"
                " created_at INTEGER NOT NULL)")
    email = (email or "").strip().lower()
    if verdict is None:
        con.execute("DELETE FROM email_owner WHERE email = ?", (email,))
        _recompute_one(con, email)
    else:
        if verdict not in OWNER_VERDICT:
            raise ValueError("veredito inválido")
        now = int(time.time())
        con.execute("INSERT OR REPLACE INTO email_owner VALUES (?, ?, ?)", (email, verdict, now))
        status, rule, reason = OWNER_VERDICT[verdict]
        if _has(con, "email_status"):
            cur = con.execute(
                "UPDATE email_status SET status = ?, rule = ?, reason = ? WHERE email = ?",
                (status, rule, reason, email),
            )
            if cur.rowcount == 0:
                con.execute(
                    "INSERT INTO email_status(email, status, rule, reason, checked_at) VALUES (?, ?, ?, ?, ?)",
                    (email, status, rule, reason, now),
                )
    con.commit()
    return {"email": email, "verdict": verdict}

STATUSES = ("active", "valid", "unknown", "stale", "dead")  # best first
LABEL = {
    "active": i18n.N_("ativo"),
    "valid": i18n.N_("válido"),
    "stale": i18n.N_("velho"),
    "dead": i18n.N_("morto"),
    "unknown": i18n.N_("incerto"),
}
RULES = {
    "bounce": i18n.N_("erro permanente de entrega"),
    "no_domain": i18n.N_("domínio não existe mais"),
    "no_mx": i18n.N_("domínio não recebe e-mail"),
    "invalid": i18n.N_("domínio inválido"),
    "inbound": i18n.N_("escreveu nos últimos 3 anos"),
    "superseded": i18n.N_("a pessoa usa outro endereço mais novo"),
    "full": i18n.N_("caixa cheia e nada depois"),
    "purge": i18n.N_("provedor apaga contas paradas"),
    "ok": i18n.N_("domínio funciona, sem erro, sinal nos últimos 10 anos"),
    "no_history": i18n.N_("nunca trocaram e-mail"),
    "unanswered": i18n.N_("você escreveu sem resposta antes de a caixa guardar os erros"),
    "old": i18n.N_("último sinal há mais de 10 anos"),
    "dns_error": i18n.N_("DNS não respondeu (ou não foi consultado)"),
    "owner_added": i18n.N_("adicionado por você"),
    "owner": i18n.N_("marcado por você"),
}

# --- recognising a delivery-failure notice ------------------------------------

DAEMON = re.compile(r"^(mailer-?daemon|mail-?daemon|maildaemon|postmaster|mdaemon|bounces?)$", re.I)
DAEMON_NAME = re.compile(r"mail delivery|mailer.?daemon|postmaster|mail administrator", re.I)
# What mail servers write, in each language (lexicon "bounce.*" and "mail.reply_prefix"), read in
# the archive's languages; status codes (5.1.1, 550) are the same in all of them.
REPLY_PREFIX = r"^\s*({mail.reply_prefix})\s*:"


def _phrases(key: str, flags: int = re.I) -> re.Pattern:
    from . import lexicon

    return lexicon.pattern(key, lexicon.langs("archive"), flags)


def looks_like_bounce(sender: str, name: str | None, subject: str | None) -> bool:
    """A message worth opening as a possible failure notice (a person forwarding
    or answering one is not)."""
    from . import lexicon

    if lexicon.compile(REPLY_PREFIX, lexicon.langs("archive"), re.I).match(subject or ""):
        return False
    return bool(DAEMON.match(sender.split("@")[0]) or DAEMON_NAME.search(name or "")
                or _phrases("bounce.subject").search(subject or ""))


# --- reading one -------------------------------------------------------------

ADDRESS = re.compile(r"[a-z0-9][a-z0-9._%+'=-]*@[a-z0-9-]+(?:\.[a-z0-9-]+)+", re.I)
CODE = re.compile(r"\b([45]\.\d{1,3}\.\d{1,3})\b|\b([45][0-5]\d)\b")
COPY_TYPES = ("message/rfc822", "text/rfc822-headers", "message/rfc822-headers")
MAX_TEXT = 200_000


def failure_kind(text: str) -> str | None:
    """hard | full | soft, or None when the text says no delivery failed. In this order:
    a full mailbox, an address that does not exist, a temporary failure or a refusal about
    the message or the sender (security, policy: not the mailbox), and only then any other
    permanent failure ("mailbox unavailable" is also what servers say for policy refusals)."""
    if _phrases("bounce.full").search(text):
        return "full"
    if _phrases("bounce.hard").search(text):
        return "hard"
    if _phrases("bounce.soft").search(text):
        return "soft"
    if _phrases("bounce.permanent").search(text):
        return "hard"
    return None


def _code(text: str) -> str:
    """The most specific status code in a diagnostic: 5.1.1 over 550."""
    codes = CODE.findall(text)
    return next((c for c, _ in codes if c), next((c for _, c in codes if c), ""))


def _walk(part, texts: list[str], blocks: list[dict]) -> None:
    """Collect what the mail system wrote, skipping the copy of the original."""
    ctype = part.get_content_type()
    if ctype in COPY_TYPES:
        return
    if ctype == "message/delivery-status":
        payload = part.get_payload()
        if isinstance(payload, list):
            blocks.extend({k.lower(): str(v) for k, v in b.items()} for b in payload)
        else:  # encoded: parse the blocks by hand
            data = part.get_payload(decode=True) or b""
            for chunk in re.split(r"\r?\n\s*\r?\n", smart_decode(data)):
                blocks.append({k.lower(): str(v) for k, v in email.message_from_string(chunk.strip()).items()})
        return
    if part.is_multipart():
        payload = part.get_payload()
        for sub in payload if isinstance(payload, list) else ():
            _walk(sub, texts, blocks)
        return
    if ctype not in ("text/plain", "text/html") or "attachment" in str(part.get("Content-Disposition") or "").lower():
        return
    try:
        data = part.get_payload(decode=True) or b""
        charset = part.get_content_charset()
    except Exception:
        return
    text = smart_decode(data[:MAX_TEXT], charset)
    texts.append(html_to_text(text) if ctype == "text/html" else text)


def _system_text(text: str) -> str:
    """What the mail system wrote: the text up to where its copy of the original message starts."""
    m = _phrases("bounce.copy_starts", re.I | re.M).search(text)
    return text[: m.start()] if m else text


def read_notice(raw: bytes | None, body: str = "", subject: str = "") -> dict[str, tuple[str, str]]:
    """A delivery-failure notice -> {failed address: (kind, code)}; empty when it
    is not one. Reads the raw message when given, else the stored body text."""
    texts: list[str] = []
    blocks: list[dict] = []
    named: list[str] = []
    if raw:
        nl = raw.find(b"\n") if GMAIL_FROM.match(raw) else -1
        msg = email.message_from_bytes(raw[nl + 1:])
        named = [a.lower() for v in msg.get_all("X-Failed-Recipients") or () for a in ADDRESS.findall(str(v))]
        _walk(msg, texts, blocks)
    else:
        texts = [body or ""]
    said = "\n".join(_system_text(t) for t in texts)
    whole = f"{subject}\n{said}"
    failed: dict[str, tuple[str, str]] = {}

    for b in blocks:  # the machine-readable report, one block per recipient
        # The address the owner wrote to may forward elsewhere: both failed.
        found = {a.lower() for key in ("original-recipient", "final-recipient") for a in ADDRESS.findall(b.get(key) or "")}
        action = (b.get("action") or "").strip().lower()
        if not found or action.startswith(("delivered", "relayed", "expanded")):
            continue
        status, diag = (b.get("status") or "").strip(), b.get("diagnostic-code") or ""
        kind = failure_kind(f"{status} {diag}")
        if action.startswith("delayed") or status.startswith("4"):
            kind = "full" if kind == "full" else "soft"
        elif kind is None:
            kind = "hard" if action.startswith("failed") or status.startswith("5") else None
        if kind:
            failed.update(dict.fromkeys(found, (kind, _code(f"{status} {diag}"))))

    lowered = said.lower()

    def window(address: str) -> str:
        i = lowered.find(address)
        return said[max(0, i - 150): i + 500] if i >= 0 else ""

    for address in named:  # X-Failed-Recipients: failed for sure; the text says how
        if address not in failed:
            near = window(address)
            kind = failure_kind(near) or failure_kind(whole) or "hard"
            failed[address] = (kind, _code(near) or _code(said))
    if failed:
        return failed

    # Nothing machine-readable: an address counts only when the words right
    # around it describe a failure.
    for address in dict.fromkeys(a.lower() for a in ADDRESS.findall(said)):
        if DAEMON.match(address.split("@")[0]):
            continue
        near = window(address)
        kind = failure_kind(near)
        if kind:
            failed[address] = (kind, _code(near))
    return failed


def find_bounces(con, mbox: Path | None = MBOX) -> tuple[list[tuple], int]:
    """Every failure notice in the mailbox -> ([(email, ts, kind, code, notice id)],
    number of notices read). Reads only the notices' byte ranges of the mbox."""
    candidates = [
        (mid, gm, ts, subject)
        for mid, gm, ts, sender, name, subject in con.execute(
            """
            SELECT m.id, m.gm_msgid, m.ts, ad.email, a.name, m.subject
            FROM messages m JOIN message_flags f ON f.message_id = m.id AND f.from_me = 0
            JOIN message_addresses a ON a.message_id = m.id AND a.role = 'from'
            JOIN addresses ad ON ad.id = a.address_id
            """
        )
        if looks_like_bounce(sender, name, subject)
    ]
    # Each message is read from its own account's mbox (messages.mbox_file, beside `mbox` or under sources/relay/).
    from . import ingest

    has_file = any(r[1] == "mbox_file" for r in con.execute("PRAGMA table_info(messages)"))
    handles: dict = {}

    def handle_for(name):
        if name not in handles:
            path = ingest.mbox_path(name, mbox) if name else mbox
            handles[name] = open(path, "rb") if path and Path(path).exists() else None
        return handles[name]

    out, notices = [], 0
    try:
        for mid, gm, ts, subject in candidates:
            body, offset, length, name = con.execute(
                f"SELECT body, mbox_offset, mbox_length, {'mbox_file' if has_file else 'NULL'} FROM messages"
                " WHERE id = ?", (mid,)).fetchone()
            raw = None
            handle = handle_for(name)
            if handle and offset is not None and length:
                handle.seek(offset)
                raw = handle.read(length)
                head = GMAIL_FROM.match(raw)
                if not head or (gm and head.group(1).decode() != gm):
                    raw = None  # the mbox is not the one that was indexed
            try:
                failed = read_notice(raw, body or "", subject or "")
            except Exception:  # decades of malformed mail: one bad notice never stops the run
                continue
            notices += bool(failed)
            out.extend((address, ts, kind, code, gm or f"m{mid}") for address, (kind, code) in failed.items())
    finally:
        for h in handles.values():
            if h:
                h.close()
    return out, notices


# --- DNS -----------------------------------------------------------------------

_DOMAIN = re.compile(r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})$")


def ascii_domain(domain: str) -> str | None:
    """The domain as DNS knows it, or None when it cannot be one."""
    domain = domain.strip().strip(".").lower()
    try:
        domain = domain.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    return domain if _DOMAIN.match(domain) else None


def parse_dig(output: str, rtype: str) -> tuple[str | None, list[str]]:
    """`dig +noall +comments +answer` output -> (response code, record data)."""
    status = re.search(r"status: ([A-Z]+)", output)
    records = []
    for line in output.splitlines():
        parts = line.split(None, 4)
        if line and not line.startswith(";") and len(parts) == 5 and parts[3] == rtype:
            records.append(parts[4].strip())
    return (status.group(1) if status else None), records


def _dig(domain: str, rtype: str) -> tuple[str | None, list[str]]:
    try:
        out = subprocess.run(
            ["dig", "+time=3", "+tries=2", "+noall", "+comments", "+answer", domain, rtype],
            capture_output=True, text=True, timeout=30,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None, []
    return parse_dig(out, rtype)


def resolve(domain: str) -> tuple:
    """-> (has_mx, has_a, null_mx, rcode). has_mx is None when DNS did not answer."""
    rcode, mx = _dig(domain, "MX")
    if rcode == "NXDOMAIN":
        return 0, 0, 0, rcode
    if rcode != "NOERROR":
        return None, None, None, rcode or "error"
    exchanges = [r.split()[-1] for r in mx if r.split()]
    if any(x != "." for x in exchanges):
        return 1, None, 0, rcode
    if exchanges:  # only "MX 0 .": no mail, by the domain's own word
        return 0, None, 1, rcode
    for rtype in ("A", "AAAA"):
        code, records = _dig(domain, rtype)
        if code not in ("NOERROR", "NXDOMAIN"):
            return None, None, None, code or "error"
        if records:
            return 0, 1, 0, rcode
    return 0, 0, 0, rcode


def dns_on(config: dict | None = None) -> bool:
    """The owner turned DNS lookups on: "online": {"dns": true} in data/config.json."""
    return enrich.enabled(enrich.load_config() if config is None else config, "dns")


def how_to_enable_dns() -> str:
    return i18n.t(
        "DNS desligado: nenhum domínio foi consultado; valem só as respostas já guardadas.\n"
        "Ligado, `contacts emails --dns` envia o domínio de cada endereço pessoal (o que vem depois do @, "
        "nunca o endereço) ao resolvedor de DNS do sistema, que fica sabendo, pelo seu IP, com que "
        "domínios você se corresponde.\n"
        'Para ligar, ponha em {config}:  "online": {"dns": true}\n'
        "Cada lote fica registrado em outbound_log (quantos domínios, nunca quais).",
        config=paths.CONFIG,
    )


def check_domains(con, domains, resolver=resolve, now: int | None = None, config: dict | None = None) -> int:
    """Look up the domains never checked, checked over a month ago, or whose last
    lookup failed; in parallel, saved as they come (a failure never overwrites an
    answer). Stops when a whole batch gets no answer: DNS is out of reach. Returns
    how many were asked. The lookups leave the machine, so this refuses unless DNS is
    on in config, and writes each batch to outbound_log (how many domains, never
    which) before it goes."""
    from . import demo_mode

    if demo_mode.active():
        raise PermissionError(demo_mode.outbound_error())
    if not dns_on(config):
        raise PermissionError("consulta de DNS desligada")
    now = now or int(time.time())
    fresh = {d for (d,) in con.execute(
        "SELECT domain FROM domain_dns WHERE has_mx IS NOT NULL AND checked_at >= ?",
        (now - DNS_MAX_AGE_DAYS * DAY,))}
    todo = sorted({d for d in domains if d} - fresh)
    if not todo:
        return 0
    enrich.ensure_schema(con)
    print("  " + i18n.t("consultando o DNS de {n} domínios...", n=i18n.fmt_num(len(todo))), flush=True)
    asked = 0
    with ThreadPoolExecutor(DNS_THREADS) as pool:
        for start in range(0, len(todo), DNS_BATCH):
            batch = todo[start:start + DNS_BATCH]
            row = enrich.log_outbound(con, "dns", f"domínios de e-mail ({len(batch)})")
            try:
                results = list(pool.map(resolver, batch))
            except BaseException as exc:  # an interrupted batch is recorded as such
                enrich.log_status(con, row, f"erro: {type(exc).__name__}")
                raise
            # Saved per batch, so the shared database is locked only briefly. A failed
            # lookup never replaces an answer (a domain that no longer exists would come
            # back as "DNS did not answer"); it keeps the old date, so it is asked again.
            con.executemany(
                "INSERT INTO domain_dns VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(domain) DO UPDATE SET"
                " has_mx = excluded.has_mx, has_a = excluded.has_a, null_mx = excluded.null_mx,"
                " rcode = excluded.rcode, checked_at = excluded.checked_at"
                " WHERE excluded.has_mx IS NOT NULL OR domain_dns.has_mx IS NULL",
                [(domain, *result, now) for domain, result in zip(batch, results)])
            con.commit()
            answered = sum(result[0] is not None for result in results)
            enrich.log_status(con, row, f"{answered} com resposta, {len(batch) - answered} sem")
            asked += len(batch)
            if not answered and asked < len(todo):
                print("  " + i18n.t(
                    "o DNS não respondeu a nenhum dos {n} domínios deste lote (sem rede, ou o "
                    "resolvedor parou de responder): parei aqui. Rode de novo mais tarde; as respostas já "
                    "guardadas continuam valendo.",
                    n=i18n.fmt_num(len(batch)),
                ), flush=True)
                break
            if asked < len(todo):
                print("  " + i18n.t("DNS: {asked} de {todo}",
                                    asked=i18n.fmt_num(asked), todo=i18n.fmt_num(len(todo))), flush=True)
    return asked


def domain_state(row) -> str:
    """ok | gone | no_mx | unknown, from a domain_dns row (has_mx, has_a, null_mx, rcode)."""
    if row is None:
        return "unknown"
    has_mx, has_a, null_mx, rcode = row
    if rcode == "NXDOMAIN":
        return "gone"
    if has_mx is None:
        return "unknown"
    if has_mx or (has_a and not null_mx):
        return "ok"
    return "no_mx"


# --- providers that delete idle accounts ----------------------------------------

KNOWN_PURGERS = re.compile(
    r"^(?:(hotmail|outlook|live|msn|passport|windowslive)|(yahoo|ymail|rocketmail)|(aol|aim))"
    r"\.(?:com|net|[a-z]{2}|com?\.[a-z]{2})$"
)


def known_purger(domain: str) -> str | None:
    m = KNOWN_PURGERS.match(domain)
    if not m:
        return None
    return "Microsoft" if m.group(1) else "Yahoo" if m.group(2) else "AOL"


def purge_evidence(timelines: dict[str, list[tuple[int, bool]]], bounces: dict[str, list[tuple]],
                   since: int | None) -> dict[str, tuple[int, int]]:
    """Per domain, (failed, tested): addresses the owner wrote to after a year or
    more of silence from them, and how many of those then bounced for good.
    Only sends made while the mailbox kept its bounces (from `since`) count."""
    if since is None:
        return {}
    tested: dict[str, set] = defaultdict(set)
    failed: dict[str, set] = defaultdict(set)
    for address, events in timelines.items():
        domain = address.rsplit("@", 1)[1]
        last_in, last_any_in = None, max((ts for ts, inbound in events if inbound), default=None)
        for ts, inbound in events:
            if inbound:
                last_in = ts
            elif ts >= since and last_in and ts - last_in >= SILENCE_DAYS * DAY:
                tested[domain].add(address)
        for ts, kind, _code in bounces.get(address, ()):
            before = max((t for t, inbound in events if inbound and t < ts), default=None)
            if (kind in ("hard", "full") and ts and ts >= since and before and ts - before >= SILENCE_DAYS * DAY
                    and not (last_any_in and last_any_in > ts)):
                failed[domain].add(address)
                tested[domain].add(address)
    return {d: (len(failed[d]), len(tested[d])) for d in tested}


# --- the verdict -------------------------------------------------------------------


def _month(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m")


def verdict(*, last_in: int | None, last_out: int | None, bounces: list[tuple], domain: str,
            purge: str | None, newer: int | None, now: int, kept_since: int | None = None) -> tuple[str, str, str]:
    """-> (status, rule, reason). `bounces`: [(ts, kind, code)]; `domain`: ok | gone | no_mx |
    invalid | unknown; `purge`: why the provider deletes idle accounts, or None; `newer`:
    last mail from another working address of the same person; `kept_since`: from when
    the mailbox kept its failure notices (None: never enough of them), so that a send
    made before it, with no notice, proves nothing."""
    # What proves the address worked: mail from it, or a send of the owner's whose
    # failure the mailbox would have kept.
    tested = last_out if last_out and kept_since is not None and last_out >= kept_since else None
    proof = max(last_in or 0, tested or 0)
    hard = max((b for b in bounces if b[1] == "hard" and b[0]), default=None)
    if hard and not (last_in and last_in > hard[0]):
        code = f" ({hard[2]})" if hard[2] else ""
        later = (f"; você escreveu em {_month(tested)} depois, sem novo erro registrado"
                 if tested and tested > hard[0] else "")
        return "dead", "bounce", (f"erro permanente de entrega em {_month(hard[0])}{code}, "
                                  f"sem e-mail deste endereço depois{later}")
    if domain == "gone":
        return "dead", "no_domain", "o domínio não existe mais"
    if domain == "no_mx":
        return "dead", "no_mx", "o domínio não recebe e-mail (sem servidor de e-mail)"
    if domain == "invalid":
        return "dead", "invalid", "o domínio do endereço é inválido"
    if last_in and now - last_in <= ACTIVE_DAYS * DAY:
        again = f"; voltou a escrever depois do erro de {_month(hard[0])}" if hard else ""
        return "active", "inbound", f"último e-mail recebido deste endereço em {_month(last_in)}{again}"
    seen = last_in or last_out
    if seen and newer and newer > seen + SUPERSEDED_DAYS * DAY:
        return "stale", "superseded", (f"a pessoa escreve de outro endereço (até {_month(newer)}); "
                                       f"deste, o último sinal é de {_month(seen)}")
    full = max((b for b in bounces if b[1] == "full" and b[0]), default=None)
    if full and not (last_in and last_in > full[0]) and not (tested and tested > full[0] + FULL_RETEST_DAYS * DAY):
        return "stale", "full", f"caixa cheia em {_month(full[0])} e nada depois: conta provavelmente abandonada"
    if seen and purge and now - proof > PURGE_IDLE_DAYS * DAY:
        since = (f"você escreveu em {_month(tested)} sem erro de entrega, e nenhum sinal desde então"
                 if tested and tested > (last_in or 0) else f"nenhum sinal desde {_month(seen)}")
        return "stale", "purge", f"{since}; {purge}"
    if domain != "ok":
        return "unknown", "dns_error", "o DNS do domínio não respondeu (ou ainda não foi consultado)"
    if not seen:
        return "unknown", "no_history", "nunca trocaram e-mail por este endereço (veio da agenda ou de outra fonte)"
    if not proof:
        return "unknown", "unanswered", (f"você escreveu em {_month(last_out)} e não teve resposta deste endereço; "
                                         "a sua caixa não guardava avisos de erro de entrega nessa época, "
                                         "então não há como saber se chegou")
    if now - proof > OLD_DAYS * DAY:
        return "unknown", "old", (f"o domínio recebe e-mail, mas a última prova de que este endereço funcionava "
                                  f"é de {_month(proof)}, há mais de {OLD_DAYS // 365} anos")
    if last_in and last_in >= (tested or 0):
        side = f"último e-mail recebido deste endereço em {_month(last_in)}"
    elif last_in:
        side = (f"você escreveu em {_month(tested)} sem erro de entrega; "
                f"o último e-mail deste endereço é de {_month(last_in)}")
    else:
        side = f"você escreveu em {_month(tested)}, sem resposta deste endereço e sem erro de entrega"
    return "valid", "ok", f"domínio funciona e nenhum erro de entrega; {side}"


# --- building everything -------------------------------------------------------------


def ensure_schema(con) -> None:
    mine = not con.in_transaction   # else the caller commits this with its own work, or nothing at all
    if db.get_meta(con, "deliverability_version") != VERSION:
        con.execute("DROP TABLE IF EXISTS email_status")
        con.execute("DROP TABLE IF EXISTS email_bounces")
        columns = {r[1] for r in con.execute("PRAGMA table_info(domain_dns)")}
        if columns and "null_mx" not in columns:
            con.execute("DROP TABLE domain_dns")
        db.set_meta(con, "deliverability_version", VERSION)
    db.ddl(con, SCHEMA)
    if mine:
        con.commit()


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def candidates(con) -> tuple[set[str], dict[str, int]]:
    """The personal addresses (mail exchanged, not a machine) plus every email of a
    person, without the owner's own. Also: address -> person id."""
    mine = {e for (e,) in con.execute("SELECT email FROM me WHERE confirmed IS NOT 0")}
    emails = {e for (e,) in con.execute(
        "SELECT ad.email FROM address_stats s JOIN addresses ad ON ad.id = s.address_id"
        " WHERE s.is_machine = 0 AND (s.n_in_personal >= 1 OR s.n_out >= 1)")}
    person_of: dict[str, int] = {}
    if _has(con, "people"):
        for value, person_id in con.execute(
            "SELECT i.value, pi.person_id FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
            " JOIN people p ON p.id = pi.person_id WHERE i.kind = 'email' AND p.is_me = 0"
        ):
            if "@" in value:
                emails.add(value)
                person_of[value] = person_id
    emails -= mine
    return emails, {e: p for e, p in person_of.items() if e in emails}


def _timelines(con, emails: set[str]) -> dict[str, list[tuple[int, bool]]]:
    """address -> [(ts, came from them)], oldest first: mail from the address, and
    mail the owner sent to it."""
    con.execute("DROP TABLE IF EXISTS temp.dl_emails")
    con.execute("CREATE TEMP TABLE dl_emails (email TEXT PRIMARY KEY)")
    con.executemany("INSERT INTO temp.dl_emails VALUES (?)", ((e,) for e in emails))
    con.commit()
    out: dict[str, list] = defaultdict(list)
    for address, ts, inbound in con.execute(
        """
        SELECT ad.email, m.ts, a.role = 'from'
        FROM temp.dl_emails e JOIN addresses ad ON ad.email = e.email
        JOIN message_addresses a ON a.address_id = ad.id
        JOIN message_flags f ON f.message_id = a.message_id
        JOIN messages m ON m.id = a.message_id
        WHERE m.ts IS NOT NULL AND f.is_spam = 0 AND (
              (a.role = 'from' AND f.from_me = 0)
           OR (a.role IN ('to', 'cc', 'bcc') AND f.from_me = 1 AND f.is_draft = 0))
        """
    ):
        out[address].append((ts, bool(inbound)))
    con.execute("DROP TABLE temp.dl_emails")
    for events in out.values():
        events.sort()
    return out


def _kept_since(notice_ts) -> int | None:
    """Start of the first year with five or more notices: before that the mailbox
    did not keep its bounces, so silence then proves nothing."""
    years = Counter(datetime.fromtimestamp(ts, timezone.utc).year for ts in notice_ts if ts)
    first = min((y for y, n in years.items() if n >= 5), default=None)
    return int(datetime(first, 1, 1, tzinfo=timezone.utc).timestamp()) if first else None


def refresh(con, resolver=resolve, mbox: Path | None = MBOX, today: date | None = None, dns: bool = False,
            config: dict | None = None) -> dict:
    """Rebuild email_bounces and email_status from the mailbox and the cached DNS
    answers. With `dns`, and only when the owner turned DNS on in config, first asks
    DNS about the domains missing or old in the cache (this leaves the machine and is
    logged in outbound_log). Writes only this module's tables (and that log). Returns
    aggregate counts."""
    if not _has(con, "address_stats"):
        raise SystemExit(surface.say(
            terminal=i18n.N_("Faltam os números por endereço: rode `contacts identify` primeiro."),
            screen=i18n.N_(
                "Faltam os números por endereço: abra a tela Fontes e atualize a etapa Identificar seus endereços primeiro."
            ),
        ))
    ensure_schema(con)
    con.commit()
    now = int(datetime.combine(today, datetime.min.time(), timezone.utc).timestamp()) if today else int(time.time())
    emails, person_of = candidates(con)
    print(i18n.t("{n} endereços pessoais. Lendo avisos de erro de entrega...",
                 n=i18n.fmt_num(len(emails))), flush=True)
    found, n_notices = find_bounces(con, mbox)
    kept_since = _kept_since({notice: ts for _a, ts, _k, _c, notice in found}.values())
    found = [row for row in found if row[0] in emails]  # only the people's addresses matter
    bounces: dict[str, list[tuple]] = defaultdict(list)
    for address, ts, kind, code, _notice in found:
        bounces[address].append((ts, kind, code))

    domain_of = {e: ascii_domain(e.rsplit("@", 1)[1]) for e in emails}
    allowed = dns and dns_on(config)
    if dns and not allowed:
        print(how_to_enable_dns(), flush=True)
    asked = check_domains(con, {d for d in domain_of.values() if d}, resolver, now, config) if allowed else 0
    dns_rows = {d: tuple(r) for d, *r in con.execute("SELECT domain, has_mx, has_a, null_mx, rcode FROM domain_dns")}

    timelines = _timelines(con, emails)
    last_in = {e: max((t for t, inbound in ev if inbound), default=None) for e, ev in timelines.items()}
    last_out = {e: max((t for t, inbound in ev if not inbound), default=None) for e, ev in timelines.items()}
    evidence = purge_evidence(timelines, bounces, kept_since)
    purging = {d for d, (failed, tested) in evidence.items()
               if failed >= PURGE_MIN_FAILED and failed >= PURGE_MIN_SHARE * tested}

    def purge_of(domain: str | None) -> str | None:
        if domain and (who := known_purger(domain)):
            return f"a {who} apaga contas paradas"
        if domain in purging:
            failed, tested = evidence[domain]
            return f"neste domínio, {failed} de {tested} endereços parados há mais de um ano falharam quando você escreveu"
        return None

    def judge(address: str, newer: int | None = None) -> tuple[str, str, str]:
        domain = domain_of[address]
        return verdict(
            last_in=last_in.get(address), last_out=last_out.get(address), bounces=bounces.get(address, []),
            domain="invalid" if domain is None else domain_state(dns_rows.get(domain)),
            purge=purge_of(domain), newer=newer, now=now, kept_since=kept_since)

    # An address is superseded only by another of the same person that still works.
    alive: dict[int, list[tuple[int, str]]] = defaultdict(list)  # person -> [(last mail, address)]
    for address, person_id in person_of.items():
        if last_in.get(address) and judge(address)[0] != "dead":
            alive[person_id].append((last_in[address], address))

    rows = []
    said = owner_verdicts(con)
    added = owner_added_emails(con)
    for address in sorted(emails):
        newer = max((ts for ts, other in alive.get(person_of.get(address), ()) if other != address), default=None)
        if said.get(address) in OWNER_VERDICT:
            status, rule, reason = OWNER_VERDICT[said[address]]
        else:
            status, rule, reason = judge(address, newer)
            if address in added and status == "unknown" and rule in ("no_history", "dns_error"):
                rule, reason = OWNER_ADDED_RULE, OWNER_ADDED_REASON
        last_bounce = max((ts for ts, kind, _ in bounces.get(address, ()) if kind in ("hard", "full") and ts),
                          default=None)
        rows.append((address, status, rule, reason, last_in.get(address), last_out.get(address), last_bounce, now))

    con.execute("DELETE FROM email_bounces")
    con.executemany("INSERT OR REPLACE INTO email_bounces VALUES (?, ?, ?, ?, ?)", found)
    con.execute("DELETE FROM email_status")
    con.executemany("INSERT INTO email_status VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    db.set_meta(con, "deliverability_refreshed_at", now)
    con.commit()
    known = [evidence[d] for d in evidence if known_purger(d)]
    return {
        "emails": len(emails), "notices": n_notices, "bounced": len(bounces), "dns_asked": asked, "dns": allowed,
        "purging_known": len({domain_of[e] for e in emails if domain_of[e] and known_purger(domain_of[e])}),
        "known_failed": sum(f for f, _ in known), "known_tested": sum(t for _, t in known),
        "purging_evidence": len(purging), "status": Counter(r[1] for r in rows),
    }


# --- reading it back -------------------------------------------------------------------


def status_of(con, address: str) -> tuple[str, str]:
    """(status, reason) of one address; ('unknown', ...) when it was never checked."""
    from .dossier import translate_email_reason

    addr = address.strip().lower()
    if _has(con, "email_status"):
        row = con.execute("SELECT status, reason FROM email_status WHERE email = ?", (addr,)).fetchone()
        if row:
            return row[0], translate_email_reason(row[1]) or ""
    said = owner_verdicts(con).get(addr)
    if said in OWNER_VERDICT:
        return OWNER_VERDICT[said][0], translate_email_reason(OWNER_VERDICT[said][2]) or ""
    if addr in owner_added_emails(con):
        return "unknown", translate_email_reason(OWNER_ADDED_REASON) or ""
    return "unknown", surface.say(
        terminal=i18n.N_("ainda não verificado (rode `contacts emails`)"),
        screen=i18n.N_("ainda não verificado (a etapa E-mails da tela Fontes verifica)"),
    )


def _rank(status: str | None, last_in: int | None, last_out: int | None) -> tuple:
    return (STATUSES.index(status) if status in STATUSES else STATUSES.index("unknown"),
            -(last_in or 0), -(last_out or 0))


def _best(options: list[tuple]) -> tuple[str, str] | None:
    """[(email, status, last_in, last_out)] -> the one most likely to reach the person."""
    live = [o for o in options if (o[1] or "unknown") != "dead"]
    if not live:
        return None
    address, status, *_ = min(live, key=lambda o: _rank(*o[1:]))
    return address, status or "unknown"


def _options_sql(con, where: str) -> str:
    joined = _has(con, "email_status")
    return f"""
        SELECT pi.person_id, i.value, {'s.status, s.last_inbound, s.last_outbound' if joined else 'NULL, NULL, NULL'}
        FROM person_identities pi JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'
        {'LEFT JOIN email_status s ON s.email = i.value' if joined else ''}
        WHERE {where} AND i.value NOT IN (SELECT email FROM me WHERE confirmed IS NOT 0)
    """


def best_email(con, person_id: int) -> tuple[str, str] | None:
    """(email, status) most likely to reach the person today: the best status first
    (active, valid, unknown, stale), then the most recent mail from it. None when
    the person has no address, or only dead ones."""
    options = [row[1:] for row in con.execute(_options_sql(con, "pi.person_id = ?"), (person_id,))]
    return _best(options)


def best_emails(con, person_ids) -> dict[int, tuple[str, str] | None]:
    """best_email for many people at once."""
    wanted = set(person_ids)
    by_person: dict[int, list] = defaultdict(list)
    for person_id, *option in con.execute(_options_sql(con, "pi.person_id IN (SELECT value FROM json_each(?))"),
                                          (json.dumps(sorted(wanted)),)):
        by_person[person_id].append(tuple(option))
    return {p: _best(by_person.get(p, [])) for p in wanted}


# --- report (aggregates only) ---------------------------------------------------------------


def _people_line(con, person_ids: list[int]) -> str:
    best = best_emails(con, person_ids)
    has_email = {p for (p,) in con.execute(
        "SELECT DISTINCT pi.person_id FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
        " WHERE i.kind = 'email'")}
    counts = Counter(b[1] if b else ("só mortos" if p in has_email else "sem e-mail") for p, b in best.items())
    parts = [f"{i18n.t(LABEL[s])} {i18n.fmt_num(counts[s])}" for s in STATUSES if s != "dead"]
    return ", ".join(parts + [
        i18n.t("só e-mails mortos {n}", n=i18n.fmt_num(counts["só mortos"])),
        i18n.t("sem e-mail {n}", n=i18n.fmt_num(counts["sem e-mail"])),
    ])


def report(con, summary: dict | None = None) -> None:
    total = con.execute("SELECT COUNT(*) FROM email_status").fetchone()[0]
    by_status = dict(con.execute("SELECT status, COUNT(*) FROM email_status GROUP BY status"))
    print("\n" + i18n.t("E-MAILS PESSOAIS: {total}", total=i18n.fmt_num(total)))
    for status in ("active", "valid", "stale", "dead", "unknown"):
        print(f"  {i18n.t(LABEL[status]):<8} {i18n.fmt_num(by_status.get(status, 0)):>7}")
    print("  " + i18n.t("por motivo:"))
    for rule, n in con.execute("SELECT rule, COUNT(*) FROM email_status GROUP BY rule ORDER BY 2 DESC"):
        rule_lbl = i18n.t(RULES[rule]) if rule in RULES else rule
        print(f"    {rule_lbl}: {i18n.fmt_num(n)}")

    print("\n" + i18n.t("ERROS DE ENTREGA NA SUA CAIXA (endereços pessoais)"))
    if summary:
        print("  " + i18n.t(
            "avisos de erro lidos: {notices}; endereços pessoais com erro: {bounced}",
            notices=i18n.fmt_num(summary["notices"]),
            bounced=i18n.fmt_num(summary["bounced"]),
        ))
    rows = con.execute(
        """
        SELECT strftime('%Y', b.ts, 'unixepoch') AS y, COUNT(DISTINCT b.notice),
               SUM(b.kind = 'hard'), SUM(b.kind = 'full'), SUM(b.kind = 'soft')
        FROM email_bounces b JOIN email_status s ON s.email = b.email
        GROUP BY y ORDER BY y
        """
    ).fetchall()
    if rows:
        print(f"  {i18n.t('ano'):<5} {i18n.t('avisos'):>6} {i18n.t('permanente'):>10} {i18n.t('caixa cheia'):>11} {i18n.t('temporário'):>10}")
        for year, notices, hard, full, soft in rows:
            print(f"  {year or '?':<5} {i18n.fmt_num(notices):>6} {i18n.fmt_num(hard):>10} {i18n.fmt_num(full):>11} {i18n.fmt_num(soft):>10}")
    revived = con.execute(  # a later send can also lift a full mailbox: that is not writing again
        "SELECT COUNT(*) FROM email_status WHERE last_bounce IS NOT NULL AND status != 'dead' AND rule != 'full'"
        " AND last_inbound > last_bounce"
    ).fetchone()[0]
    print("  " + i18n.t("endereços com erro que voltaram a escrever depois: {n}", n=i18n.fmt_num(revived)))

    print("\n" + i18n.t("DOMÍNIOS"))
    dns_rows = {d: r for d, *r in con.execute("SELECT domain, has_mx, has_a, null_mx, rcode FROM domain_dns")}
    domains = {ascii_domain(e.rsplit("@", 1)[1]) for (e,) in con.execute("SELECT email FROM email_status")}
    state = Counter("invalid" if d is None else domain_state(dns_rows.get(d)) for d in domains)
    print("  " + i18n.t(
        "distintos: {domains}; recebem e-mail: {ok}; não existem mais: {gone}; "
        "existem mas sem servidor de e-mail (sem MX nem A): {no_mx}; "
        "inválidos: {invalid}; DNS sem resposta ou não consultado: {unknown}",
        domains=i18n.fmt_num(len(domains)),
        ok=i18n.fmt_num(state["ok"]),
        gone=i18n.fmt_num(state["gone"]),
        no_mx=i18n.fmt_num(state["no_mx"]),
        invalid=i18n.fmt_num(state["invalid"]),
        unknown=i18n.fmt_num(state["unknown"]),
    ))
    if summary:
        if summary.get("dns"):
            print("  " + i18n.t(
                "consultados agora: {asked} (os demais vêm do cache de {days} dias)",
                asked=i18n.fmt_num(summary["dns_asked"]),
                days=DNS_MAX_AGE_DAYS,
            ))
        else:
            print("  " + i18n.t("DNS não consultado agora: só as respostas já guardadas (veja `contacts emails --dns`)"))
        print("  " + i18n.t(
            "provedores que apagam contas paradas: {known} domínio(s) pela política "
            "conhecida (Microsoft, Yahoo, AOL), {evidence} pelas evidências na sua caixa",
            known=i18n.fmt_num(summary["purging_known"]),
            evidence=i18n.fmt_num(summary["purging_evidence"]),
        ))
        print("    " + i18n.t(
            "nesses provedores conhecidos, {failed} de {tested} "
            "endereços que você escreveu após um ano de silêncio voltaram com erro",
            failed=i18n.fmt_num(summary["known_failed"]),
            tested=i18n.fmt_num(summary["known_tested"]),
        ))

    if _has(con, "closeness") and _has(con, "people"):
        ranked = [p for (p,) in con.execute("SELECT person_id FROM closeness")]
        top = [p for (p,) in con.execute(
            "SELECT person_id FROM closeness ORDER BY MAX(today, peak * 0.6) DESC LIMIT 300")]
        print("\n" + i18n.t("MELHOR E-MAIL DE CADA PESSOA"))
        print("  " + i18n.t("no ranking de proximidade ({n}): {line}",
                            n=i18n.fmt_num(len(ranked)), line=_people_line(con, ranked)))
        print("  " + i18n.t("as 300 mais próximas, hoje ou no auge: {line}",
                            line=_people_line(con, top)))


def register(sub) -> list[str]:
    p = sub.add_parser("emails", help="quais e-mails ainda funcionam (erros de entrega e idade; DNS opcional, "
                                      "sai da máquina; sem sondar servidores)")
    p.add_argument("--dns", action="store_true",
                   help="consulta o DNS dos domínios que faltam no que já está guardado: sai da máquina, e só roda "
                        'se ligado em data/config.json ("online": {"dns": true}); sem isto, usa só o já guardado')
    # The old opt-out spelling, kept so older scripts still run: not asking is now the default.
    p.add_argument("--no-dns", dest="dns", action="store_false", help=argparse.SUPPRESS)
    return ["emails"]


def run(args) -> None:
    con = db.connect()
    started = time.monotonic()
    summary = refresh(con, dns=bool(getattr(args, "dns", False)))
    report(con, summary)
    print("\n" + i18n.t("Pronto em {secs}s.", secs=f"{time.monotonic() - started:.0f}"))
    con.close()
