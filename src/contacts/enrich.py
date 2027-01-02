"""Online enrichment: public facts about a person, fetched only with the owner's permission.

Everything else in this project runs on this machine; this module is the one door to
the outside, and it is shut by default. A provider runs only when the owner turns it on
in data/config.json ("online": {"gravatar": true}); every request is written to
`outbound_log` before it leaves, saying what kind of data went where (never the value
itself, only an 8-character hash reference); and `--dry-run`, the default while a
provider is off, only counts who would be looked up and says what would be sent.
Each provider sends as little as it can:

- gravatar: the SHA-256 of an email address -> the public profile the person made on
  Gravatar (name, place, about, job, company, linked accounts, photo address);
- github: the email address itself (GitHub's search takes no hashes) -> the public
  account that uses it (login, name, company, site, place, bio);
- website: a site the person keeps writing in their own email signature -> its title
  and description, after asking its robots.txt, reading at most 200 KB in 5 s.

A redirect is a new request, often to another site, so the fetch never follows one by
itself: `Client` does, at most MAX_REDIRECTS times, writing each hop to outbound_log
before it leaves, dropping the token when the host changes, and (for the website
provider) asking the robots.txt of the site the hop goes to first.

The DNS lookups of correspondents' mail domains (`contacts emails --dns`, in
deliverability.py) go through the same switch ("online": {"dns": true}) and the same log.

Not implemented, on purpose: web search by name. Any search engine would learn whom the
owner knows. The least bad way would be a SearXNG instance run on this machine: it
keeps no cookies or account tying the queries to the owner and can be pointed at
engines that do not profile, but the names still reach those engines, so it would be
one more provider behind the same switch and the same log.

Never looked up (`left_out`), since a lookup cannot be undone: the owner, people marked
"do not contact", accounts he blocked or muted on a social network, and past romances.

Results go to `person_enrichment`, keyed by the stable person uid, and the dossier shows
them as facts whose source is the provider (`facts`). A lookup is redone only when its
input changed or a year has passed (`enrich_runs`), so a long run can stop and resume.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.robotparser import RobotFileParser

from . import db, i18n, paths, surface

VERSION = 1                 # bump when what a provider reads changes, so lookups are redone
REFRESH_DAYS = 365          # public profiles change: look again after a year
# Says it is a robot (robots.txt rules are matched on ROBOT_NAME), never what it is for.
USER_AGENT = "saudade/0.1 (honours robots.txt)"
ROBOT_NAME = "saudade"
TIMEOUT = 5.0               # seconds for a whole request
API_TIMEOUT = 10.0
MAX_BYTES = 200_000
MAX_WAIT = 3600             # longest pause for a provider's rate limit before stopping
MAX_REDIRECTS = 5           # hops followed after the first request (RFC 9309 asks crawlers for 5)
REDIRECTS = (301, 302, 303, 307, 308)
MAX_EMAILS = 3              # per person, the most used first
MAX_SITES = 2               # per person, one per host
CONFIDENCE = {"gravatar": 0.8, "github": 0.8, "website": 0.6}

SCHEMA = """
CREATE TABLE IF NOT EXISTS outbound_log (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,           -- UTC epoch, written before the request leaves
    provider TEXT NOT NULL,
    what TEXT NOT NULL,            -- the kind of data sent, e.g. "SHA-256 de um e-mail [ref 1a2b3c4d]"; never the value
    person_uid TEXT,
    status TEXT                    -- 'enviando' until answered, then the HTTP status or "erro: <kind>"
);
CREATE TABLE IF NOT EXISTS person_enrichment (
    uid TEXT NOT NULL,             -- people.uid, stable across rebuilds
    provider TEXT NOT NULL,        -- gravatar | github | website
    field TEXT NOT NULL,           -- name | location | bio | org | title | website | account | photo
    value TEXT NOT NULL,           -- text to show; for account, photo and most website rows, the link itself
    url TEXT,                      -- link to show with it: the account, the site, or the profile it was read on
    fetched_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_enrichment_uid ON person_enrichment(uid);
CREATE TABLE IF NOT EXISTS enrich_runs (
    uid TEXT NOT NULL,
    provider TEXT NOT NULL,
    input_hash TEXT NOT NULL,      -- what was looked up: same hash, no new request
    status TEXT NOT NULL,          -- found | none | error
    fetched_at INTEGER NOT NULL,
    PRIMARY KEY (uid, provider)
);
"""


# ---------------------------------------------------------------- configuration


def load_config() -> dict:
    from . import settings

    return dict(settings.raw())


def enabled(config: dict, provider: str) -> bool:
    """Only an explicit `true` turns a provider on."""
    return (config.get("online") or {}).get(provider) is True


def ensure_schema(con) -> None:
    con.executescript(SCHEMA)


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def ref(value: str) -> str:
    """Short hash of a value sent out, so the log can be matched to it without holding it."""
    return hashlib.sha256(value.strip().lower().encode()).hexdigest()[:8]


def log_outbound(con, provider: str, what: str, uid: str | None = None, ts: float | None = None) -> int:
    """Record one request in outbound_log before it leaves, committed at once so the record
    survives a crash mid-request. `what` names the kind of data sent, never the value.
    Returns the row id, for log_status. The caller has run ensure_schema."""
    row = con.execute(
        "INSERT INTO outbound_log(ts, provider, what, person_uid, status) VALUES (?, ?, ?, ?, 'enviando')",
        (int(time.time() if ts is None else ts), provider, what, uid),
    ).lastrowid
    con.commit()
    return row


def log_status(con, row: int, status: str) -> None:
    """How a logged request ended: an HTTP status, a count, or "erro: <kind>"."""
    con.execute("UPDATE outbound_log SET status = ? WHERE id = ?", (status, row))
    con.commit()


# ---------------------------------------------------------------- the network


@dataclass
class Response:
    status: int
    body: bytes
    url: str
    headers: dict = field(default_factory=dict)  # lowercase names


LOCAL_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".arpa")


def public_host(host: str) -> bool:
    """Is this a name or address on the public internet? Literals and local names only;
    `http_fetch` also checks what the name resolves to."""
    host = (host or "").lower().rstrip(".")
    if "." not in host or host.endswith(LOCAL_SUFFIXES):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True


def _resolves_public(host: str) -> bool:
    return all(ipaddress.ip_address(info[4][0].split("%")[0]).is_global for info in socket.getaddrinfo(host, None))


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect here: it comes back as a 3xx Response with its Location,
    and `Client.get` decides, logs and sends the next hop itself."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _read(stream, max_bytes: int, deadline: float) -> bytes:
    chunks, size = [], 0
    while size < max_bytes:
        if time.monotonic() > deadline:
            raise TimeoutError("tempo esgotado")
        chunk = getattr(stream, "read1", stream.read)(min(16384, max_bytes - size))
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    return b"".join(chunks)


def http_fetch(url: str, headers: dict, timeout: float, max_bytes: int) -> Response:
    """The only HTTP request in the project: one request, one URL. Redirects are returned,
    not followed (see Client.get). Refuses anything that is not a public http(s) address,
    so a URL found in an email cannot reach this machine or the local network (Ollama
    listens on 127.0.0.1)."""
    from . import demo_mode

    if demo_mode.active():
        raise PermissionError(demo_mode.outbound_error())
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not public_host(parts.hostname or "") \
            or not _resolves_public(parts.hostname):
        raise ValueError("endereço não público recusado")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})
    deadline = time.monotonic() + timeout
    try:
        with urllib.request.build_opener(_NoRedirects).open(request, timeout=timeout) as r:
            return Response(r.status, _read(r, max_bytes, deadline), r.url,
                            {k.lower(): v for k, v in r.headers.items()})
    except urllib.error.HTTPError as e:
        body = _read(e, max_bytes, deadline) if e.fp else b""
        return Response(e.code, body, url, {k.lower(): v for k, v in (e.headers or {}).items()})


class RateLimited(Exception):
    """The provider asked to wait longer than MAX_WAIT: stop and resume another time."""


class Client:
    """Sends one provider's requests: checks the provider is on, keeps its pace, writes
    each request to outbound_log before it leaves, and honours the rate-limit headers."""

    def __init__(self, con, provider, config: dict, fetch, sleep=time.sleep, clock=time.time,
                 max_wait: float = MAX_WAIT):
        self.con, self.provider, self.config = con, provider, config
        self.fetch, self.sleep, self.clock, self.max_wait = fetch, sleep, clock, max_wait
        self.interval = provider.interval(config)
        self.next_at = 0.0
        self.blocked_until = 0.0

    def secret(self, key: str) -> str:
        return str((self.config.get("online") or {}).get(key) or "")

    def _pace(self) -> None:
        now = self.clock()
        if self.blocked_until > now:
            if self.blocked_until - now > self.max_wait:
                raise RateLimited(self.provider.name)
            self.sleep(self.blocked_until - now + 1)
            now = self.blocked_until + 1
        self.blocked_until = 0.0
        if self.next_at > now:
            self.sleep(self.next_at - now)
            now = self.next_at
        self.next_at = now + self.interval

    def _limits(self, resp: Response) -> bool:
        """Note the provider's limits; True when this answer was a refusal for pace.
        GitHub's secondary limit is a 403 with retry-after, or a message about the rate
        limit, while the hourly quota still has room (its x-ratelimit-reset is then the
        hour's, not the wait); a 403 from anyone else (a website) is a plain refusal."""
        h = resp.headers
        remaining = h.get("x-ratelimit-remaining")
        secondary = (self.provider.name == "github" and resp.status == 403
                     and ("retry-after" in h or b"rate limit" in resp.body[:4096].lower()))
        refused = resp.status == 429 or secondary or (resp.status == 403 and remaining == "0")
        if refused or remaining == "0":
            now = self.clock()
            try:
                waits = [now + float(h["retry-after"])] if "retry-after" in h else []
                if "x-ratelimit-reset" in h and (remaining == "0" or (remaining is None and not waits)):
                    waits.append(float(h["x-ratelimit-reset"]))
            except ValueError:
                waits = []
            self.blocked_until = max(max(waits, default=now + 60), now)
        return refused

    def _send(self, url: str, what: str, uid: str | None, headers: dict, timeout: float, max_bytes: int) -> Response:
        """One request (retried once after a short rate-limit wait), logged before it leaves."""
        for attempt in (1, 2):
            self._pace()
            row = log_outbound(self.con, self.provider.name, what, uid, self.clock())
            try:
                resp = self.fetch(url, headers, timeout, max_bytes)
            except Exception as exc:
                log_status(self.con, row, f"erro: {type(exc).__name__}")
                raise
            log_status(self.con, row, str(resp.status))
            if not self._limits(resp):
                return resp
        raise RateLimited(self.provider.name)

    @staticmethod
    def _redirect_target(resp: Response, url: str) -> str | None:
        """Where a redirect answer points, when it is a public http(s) address."""
        location = resp.headers.get("location") if resp.status in REDIRECTS else None
        if not location:
            return None
        target = urllib.parse.urljoin(url, location.strip()).split("#", 1)[0]
        parts = urllib.parse.urlsplit(target)
        if parts.scheme not in ("http", "https") or not public_host(parts.hostname or ""):
            return None
        return target

    @staticmethod
    def _origin(url: str) -> tuple[str, str, int | None]:
        parts = urllib.parse.urlsplit(url)
        scheme = parts.scheme.lower()
        port = parts.port or (443 if scheme == "https" else 80 if scheme == "http" else None)
        return (scheme, (parts.hostname or "").lower(), port)

    def get(self, url: str, what: str, uid: str | None, headers: dict | None = None,
            timeout: float = TIMEOUT, max_bytes: int = MAX_BYTES, allow=None) -> Response:
        """GET `url`, following redirects here rather than inside the fetch, because each hop
        is a new request, maybe to another site: it is logged before it leaves, the token is
        dropped when the origin (scheme, host or port) changes, and `allow(next_url)` (the
        website provider's robots.txt) is asked first. A refused, non-public or too long chain
        ends with the redirect answer itself, unfollowed."""
        if not enabled(self.config, self.provider.name):
            raise PermissionError(f"provedor {self.provider.name} desligado")
        headers = dict(headers or {})
        first_host = urllib.parse.urlsplit(url).hostname
        hop_what = what
        for hop in range(MAX_REDIRECTS + 1):
            resp = self._send(url, hop_what, uid, headers, timeout, max_bytes)
            target = self._redirect_target(resp, url)
            if target is None or hop == MAX_REDIRECTS or (allow is not None and not allow(target)):
                return resp
            if self._origin(target) != self._origin(url):
                headers = {k: v for k, v in headers.items() if k.lower() != "authorization"}  # token is for its origin
            host = urllib.parse.urlsplit(target).hostname
            elsewhere = " para outro site" if host != first_host else ""
            hop_what = f"{what} → redirecionamento {hop + 1}{elsewhere} [ref {ref(target)}]"
            url = target
        return resp  # not reached: the last hop returns above


def _json(resp: Response):
    """Parsed body, None when the provider has nothing on it, an error otherwise."""
    if resp.status in (404, 410, 422):
        return None
    if resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status}")
    return json.loads(resp.body.decode("utf-8"))


def _clean(value, limit: int = 400) -> str:
    return " ".join(str(value or "").split())[:limit]


# ---------------------------------------------------------------- who and what to look up


def person_emails(con, person_id: int) -> list[str]:
    """The person's email addresses, the most used first."""
    has_stats = con.execute("SELECT 1 FROM sqlite_master WHERE name = 'address_stats'").fetchone()
    order = ("(SELECT COALESCE(s.n_in_personal, 0) + COALESCE(s.n_out, 0) FROM addresses ad"
             " JOIN address_stats s ON s.address_id = ad.id WHERE ad.email = i.value) DESC," if has_stats else "")
    return [r[0] for r in con.execute(
        f"SELECT i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
        f" WHERE pi.person_id = ? AND i.kind = 'email' AND i.value LIKE '%_@_%' ORDER BY {order} i.value LIMIT ?",
        (person_id, MAX_EMAILS),
    )]


SITES_VERSION = 1
SITES_SCHEMA = """
CREATE TABLE IF NOT EXISTS enrich_signature_urls (
    identity_id INTEGER NOT NULL,  -- the email identity that keeps writing it
    url TEXT NOT NULL,             -- normalized: https, lowercase host, no trailing slash
    n INTEGER NOT NULL,            -- in how many of their own messages
    PRIMARY KEY (identity_id, url)
);
"""
SIGNATURE_TAIL = 800    # characters at the end of a sender's own text: where signatures live
MIN_TIMES = 2           # a URL in one message is content; in several, a signature
MAX_WRITERS = 10        # written by more senders than this, it is a footer (antivirus, mail app)
# Services that are nobody's own site. Social networks (Facebook, Instagram, Twitter/X,
# LinkedIn, Telegram, Threads, TikTok) keep profiles behind a login or refuse robots: a
# visit would only tell the network who is looking, and a profile link would take the
# slot of a real site. Medium and GitHub pages stay: people write there.
NOT_PERSONAL = (
    "google.com", "goo.gl", "bit.ly", "t.co", "tinyurl.com", "ow.ly", "youtube.com", "youtu.be", "zoom.us",
    "dropbox.com", "wetransfer.com", "avast.com", "avg.com", "mcafee.com", "norton.com", "microsoft.com",
    "aka.ms", "office.com", "apple.com", "outlook.com", "live.com", "yahoo.com", "hotmail.com", "gmail.com",
    "w3.org", "mailchimp.com", "list-manage.com", "wa.me", "whatsapp.com", "facebook.com", "fb.com",
    "instagram.com", "twitter.com", "x.com", "linkedin.com", "t.me", "telegram.me", "threads.net", "tiktok.com",
)
_URL = re.compile(r"(?:https?://|www\.)[^\s<>\"'()\[\]{}|\\^`]+", re.I)
_FILE = re.compile(r"\.(?:png|jpe?g|gif|svg|pdf|zip|rar|docx?|xlsx?|pptx?|mp[34]|exe)$", re.I)
_SCHEME = re.compile(r"https?://", re.I)


def site_url(raw: str) -> str:
    """A URL as written in a message -> the https address of the page, or '' when it is
    not someone's site to visit: a file, a tracking or deep link (content, not the person),
    a shortener, a local address."""
    raw = raw.strip().rstrip(".,;:!?*>»”'\"")
    if not _SCHEME.match(raw):
        raw = "https://" + raw
    try:
        parts = urllib.parse.urlsplit(raw)
        port = parts.port
    except ValueError:
        return ""
    host = (parts.hostname or "").lower().rstrip(".")
    if port not in (None, 80, 443) or not public_host(host) or _FILE.search(parts.path):
        return ""
    if parts.query or parts.path.strip("/").count("/") > 1:
        return ""
    if any(host == d or host.endswith("." + d) for d in NOT_PERSONAL):
        return ""
    return f"https://{host}{parts.path.rstrip('/')}"


def scan_signatures(con) -> None:
    """The URLs each sender keeps writing at the end of their own emails, by email
    identity. Cached in enrich_signature_urls; redone after the mailbox is re-ingested."""
    from .people import own_text

    con.executescript(SITES_SCHEMA)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master")}
    if not {"messages", "message_flags", "message_addresses", "addresses"} <= tables:
        return
    stamp = f"{SITES_VERSION}:{MAX_WRITERS}:" + ":".join(
        str(x) for x in con.execute("SELECT COUNT(*), MAX(id) FROM messages").fetchone())
    if db.get_meta(con, "enrich_signature_urls") == stamp:
        return
    counts: defaultdict[tuple[int, str], int] = defaultdict(int)
    writers: defaultdict[str, set[int]] = defaultdict(set)
    for address_id, body in con.execute(
        """
        SELECT a.address_id, m.body FROM messages m JOIN message_flags f ON f.message_id = m.id
        JOIN message_addresses a ON a.message_id = m.id AND a.role = 'from'
        WHERE f.from_me = 0 AND f.is_bulk = 0 AND f.is_spam = 0 AND (m.body LIKE '%http%' OR m.body LIKE '%www.%')
        """
    ):
        for url in {site_url(raw) for raw in _URL.findall(own_text(body or "")[-SIGNATURE_TAIL:])} - {""}:
            counts[(address_id, url)] += 1
            writers[url].add(address_id)
    identity_of = dict(con.execute(
        "SELECT ad.id, i.id FROM addresses ad JOIN identities i ON i.kind = 'email' AND i.value = ad.email"))
    con.execute("DELETE FROM enrich_signature_urls")
    con.executemany("INSERT OR REPLACE INTO enrich_signature_urls VALUES (?, ?, ?)", [
        (identity_of[address_id], url, n) for (address_id, url), n in counts.items()
        if n >= MIN_TIMES and len(writers[url]) <= MAX_WRITERS and address_id in identity_of
    ])
    db.set_meta(con, "enrich_signature_urls", stamp)
    con.commit()


def person_sites(con, person_id: int) -> list[str]:
    """The sites a person keeps writing in their signature, most frequent first, one per host.
    (The dossier finds the same links for display, but building a whole dossier here would
    rebuild the interaction stream as a side effect; the scan above is cached and also drops
    footers that many senders carry.)"""
    urls = [r[0] for r in con.execute(
        "SELECT s.url FROM enrich_signature_urls s JOIN person_identities pi ON pi.identity_id = s.identity_id"
        " WHERE pi.person_id = ? ORDER BY s.n DESC, s.url", (person_id,))]
    out, hosts = [], set()
    for url in filter(None, map(site_url, urls)):
        host = urllib.parse.urlsplit(url).hostname
        if host not in hosts:
            hosts.add(host)
            out.append(url)
    return out[:MAX_SITES]


# ---------------------------------------------------------------- providers


def parse_gravatar(data: dict) -> list[tuple[str, str, str]]:
    """Gravatar v3 profile -> (field, value, url) rows."""
    page = _clean(data.get("profile_url"), 300)
    rows = [(f, _clean(data.get(k)), page) for f, k in (
        ("name", "display_name"), ("location", "location"), ("bio", "description"),
        ("title", "job_title"), ("org", "company"))]
    if avatar := _clean(data.get("avatar_url"), 300):
        rows.append(("photo", avatar, avatar))
    accounts = [a.get("url") for a in data.get("verified_accounts") or [] if not a.get("is_hidden")] + [page]
    links = [link.get("url") for link in data.get("links") or []]  # only sent to requests with an API key
    rows += [("account", _clean(u, 300), _clean(u, 300)) for u in accounts]
    rows += [("website", _clean(u, 300), _clean(u, 300)) for u in links]
    return [r for r in rows if r[1]]


def parse_github(data: dict) -> list[tuple[str, str, str]]:
    """GitHub user -> (field, value, url) rows."""
    page = _clean(data.get("html_url"), 300)
    blog = _clean(data.get("blog"), 300)
    if blog and not _SCHEME.match(blog):
        blog = "https://" + blog
    rows = [("name", _clean(data.get("name")), page),
            ("org", _clean(data.get("company")).lstrip("@"), page),
            ("location", _clean(data.get("location")), page),
            ("bio", _clean(data.get("bio")), page),
            ("website", blog, blog),
            ("account", page, page)]
    if twitter := _clean(data.get("twitter_username"), 60):
        rows.append(("account", f"https://x.com/{twitter}", f"https://x.com/{twitter}"))
    return [r for r in rows if r[1] and r[2]]


class Gravatar:
    name = "gravatar"
    sends = i18n.N_(
        "envia ao Gravatar (api.gravatar.com) o SHA-256 de cada e-mail da pessoa (até 3, os mais usados), "
        "nunca o e-mail em si. O Gravatar fica sabendo, pelo seu IP, que alguém procurou aquele hash; "
        "cada pedido leva um User-Agent que identifica este programa (saudade)."
    )
    returns = i18n.N_(
        "o perfil público que a pessoa criou no Gravatar, se existir: nome, cidade, 'sobre', cargo, "
        "empresa, contas ligadas e o endereço da foto."
    )
    unit = i18n.N_("e-mails")
    extra = i18n.N_('"gravatar_api_key": "…" (opcional, chave da API do Gravatar: 1.000 consultas por hora em vez de 100, e mais campos)')

    def interval(self, config: dict) -> float:
        return 3.6 if (config.get("online") or {}).get("gravatar_api_key") else 36.0  # 1,000 or 100 an hour

    def prepare(self, con) -> None:
        pass

    def inputs(self, con, person_id: int) -> list[str]:
        return person_emails(con, person_id)

    def lookup(self, client: Client, uid: str, emails: list[str]) -> list[tuple[str, str, str]]:
        headers = {"Accept": "application/json"}
        if key := client.secret("gravatar_api_key"):
            headers["Authorization"] = f"Bearer {key}"
        for email in emails:
            digest = hashlib.sha256(email.strip().lower().encode()).hexdigest()
            resp = client.get(f"https://api.gravatar.com/v3/profiles/{digest}",
                              f"SHA-256 de um e-mail [ref {digest[:8]}]", uid, headers, API_TIMEOUT)
            if data := _json(resp):
                return parse_gravatar(data)
        return []


class GitHub:
    name = "github"
    sends = i18n.N_(
        "envia ao GitHub (api.github.com) cada e-mail da pessoa em claro (até 3; a busca do GitHub não aceita "
        "hash), primeiro na busca de usuários e depois na de commits; se achar uma conta, pede o perfil "
        "público dela. O GitHub fica sabendo, pelo seu IP (e pelo token, se houver), quais e-mails você procurou; "
        "cada pedido leva um User-Agent que identifica este programa (saudade)."
    )
    returns = i18n.N_("login, nome, empresa, site, cidade e bio da conta pública que usa aquele e-mail.")
    unit = i18n.N_("e-mails")
    extra = i18n.N_('"github_token": "…" (opcional: busca 30 por minuto em vez de 10, perfis 5.000 por hora em vez de 60)')

    def interval(self, config: dict) -> float:
        return 2.2 if (config.get("online") or {}).get("github_token") else 6.5  # search: 30 or 10 a minute

    def prepare(self, con) -> None:
        pass

    def inputs(self, con, person_id: int) -> list[str]:
        return person_emails(con, person_id)

    def lookup(self, client: Client, uid: str, emails: list[str]) -> list[tuple[str, str, str]]:
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10"}
        if token := client.secret("github_token"):
            headers["Authorization"] = f"Bearer {token}"
        api = "https://api.github.com"
        for email in emails:
            q = urllib.parse.quote(f"{email} in:email")
            found = _json(client.get(f"{api}/search/users?q={q}&per_page=1",
                                     f"e-mail em claro, busca de usuários [ref {ref(email)}]", uid, headers, API_TIMEOUT))
            items = (found or {}).get("items") or []
            login = items[0].get("login") if (found or {}).get("total_count") == 1 and items else None
            if not login:
                q = urllib.parse.quote(f"author-email:{email}")
                found = _json(client.get(f"{api}/search/commits?q={q}&per_page=1",
                                         f"e-mail em claro, busca de commits [ref {ref(email)}]", uid, headers, API_TIMEOUT))
                items = (found or {}).get("items") or []
                login = ((items[0].get("author") or {}).get("login")) if items else None
            if login and re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})", login):
                user = _json(client.get(f"{api}/users/{login}", f"login público encontrado [ref {ref(login)}]",
                                        uid, headers, API_TIMEOUT))
                if user:
                    return parse_github(user)
        return []


class _Head(HTMLParser):
    """Title and description of a page, from its <head>."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title: list[str] = []
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            a = {k.lower(): (v or "") for k, v in attrs}
            key = (a.get("name") or a.get("property") or "").lower()
            if key in ("description", "og:description", "og:title", "twitter:description") and key not in self.meta:
                self.meta[key] = a.get("content", "")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title.append(data)


def page_summary(resp: Response) -> tuple[str, str]:
    """(title, description) of an HTML page."""
    kind = resp.headers.get("content-type", "")
    if kind and "html" not in kind.lower():
        return "", ""
    charset = re.search(r"charset=[\"']?([\w-]+)", kind, re.I) or \
        re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", resp.body[:4096], re.I)
    name = charset.group(1) if charset else "utf-8"
    name = name.decode("ascii", "replace") if isinstance(name, bytes) else name
    try:
        text = resp.body.decode(name, errors="replace")
    except LookupError:
        text = resp.body.decode("utf-8", errors="replace")
    head = _Head()
    head.feed(text)
    title = _clean(head.meta.get("og:title") or "".join(head.title), 200)
    description = _clean(head.meta.get("description") or head.meta.get("og:description")
                         or head.meta.get("twitter:description"), 400)
    return title, description


def _robots(client: Client, uid: str, url: str) -> RobotFileParser:
    """The robots.txt of the site (scheme, host and port) that `url` is on. Its own
    redirects are followed (and logged): robots.txt is the permission itself."""
    parts = urllib.parse.urlsplit(url)
    rules = RobotFileParser()
    resp = client.get(f"{parts.scheme}://{parts.netloc}/robots.txt", f"robots.txt de um site [ref {ref(parts.netloc)}]", uid)
    if resp.status in (401, 403) or resp.status >= 500 or 300 <= resp.status < 400:
        rules.disallow_all = True       # closed, broken, or redirecting without end: do not visit
    elif resp.status >= 400:
        rules.allow_all = True          # no robots.txt: visiting is allowed
    else:
        rules.parse(resp.body.decode("utf-8", errors="replace").splitlines())
    return rules


class Website:
    name = "website"
    sends = i18n.N_(
        "visita o próprio site, como um robô que respeita o robots.txt: primeiro o robots.txt e, só se ele "
        "permitir, a página (até 2 sites por pessoa, os que ela mesma escreve na assinatura dos e-mails; no "
        "máximo 200 KB e 5 s cada). Se o site redirecionar, cada salto é uma visita nova, registrada à parte e "
        "feita só se o robots.txt do destino permitir (no máximo 5 saltos). Cada visita leva o endereço da "
        "página e os cabeçalhos comuns de HTTP, entre eles um User-Agent que diz ser um robô "
        "(saudade). O dono de cada site vê uma visita vinda do seu IP; e um serviço que hospeda "
        "vários desses sites (GitHub Pages, Cloudflare, Wix, Medium...) vê todas essas visitas, em "
        "sequência, vindas do mesmo IP."
    )
    returns = i18n.N_("o título e a descrição da página.")
    unit = i18n.N_("sites")
    extra = ""

    def interval(self, config: dict) -> float:
        return 1.0

    def prepare(self, con) -> None:
        scan_signatures(con)

    def inputs(self, con, person_id: int) -> list[str]:
        return person_sites(con, person_id)

    def lookup(self, client: Client, uid: str, urls: list[str]) -> list[tuple[str, str, str]]:
        rows, answered, failure = [], 0, None
        robots: dict[str, RobotFileParser] = {}

        def allowed(target: str) -> bool:
            """Asked before the page and before every redirect hop: the robots.txt of the
            site the request goes to (fetched once per site) must allow that path."""
            parts = urllib.parse.urlsplit(target)
            site = f"{parts.scheme}://{parts.netloc}".lower()
            if site not in robots:
                robots[site] = _robots(client, uid, target)
            return robots[site].can_fetch(ROBOT_NAME, target)

        for url in urls:
            if not site_url(url):
                continue
            try:
                if not allowed(url):
                    answered += 1
                    continue
                page = client.get(url, f"página de um site [ref {ref(url)}]", uid, allow=allowed)
            except (RateLimited, PermissionError):
                raise
            except Exception as exc:  # a dead site from 2003 is not a reason to stop
                failure = exc
                continue
            answered += 1
            if page.status == 200:
                title, description = page_summary(page)
                if title or description:
                    rows.append(("website", " — ".join(x for x in (title, description) if x), site_url(page.url) or url))
        if failure and not answered:
            raise failure  # nothing answered at all: maybe the network, try again next time
        return rows


PROVIDERS = {p.name: p for p in (Gravatar(), GitHub(), Website())}


# ---------------------------------------------------------------- running


# The owner's limits kept in tables, as subqueries on people p, with the reason shown when
# he asks for one of these people by uid. Any source's block or mute counts.
LEFT_OUT = (
    ("do_not_contact", i18n.N_("marcada como não contatar"),
     "SELECT 1 FROM do_not_contact d JOIN person_identities pi ON pi.identity_id = d.identity_id"
     " WHERE pi.person_id = p.id"),
    ("social_events", i18n.N_("bloqueada ou silenciada por você numa rede social"),
     "SELECT 1 FROM social_events s JOIN person_identities pi ON pi.identity_id = s.identity_id"
     " WHERE pi.person_id = p.id AND s.kind IN ('block', 'mute')"),
)
PAST_ROMANCE = i18n.N_("relacionamento passado")
NOT_PERSON = i18n.N_("não é pessoa")


def _left_out_rules() -> tuple:
    """LEFT_OUT as the user's settings have it: blocks and mutes only with
    `blocked_as_do_not_contact`."""
    from . import settings

    blocked = settings.get("blocked_as_do_not_contact")
    return tuple(rule for rule in LEFT_OUT if blocked or rule[0] != "social_events")


def _past_romance(con, person_id: int) -> bool:
    """A past romance by the shared roles rule (the owner's word, else the model's), when the
    user keeps past romances out (setting `exclude_past_romance`)."""
    from . import settings, tags

    if not settings.get("exclude_past_romance"):
        return False

    return any(r["tag"] == "romance" and r["when"] == "passado" for r in tags.effective_roles(con, person_id))


def _is_not_person(con, person_id: int) -> bool:
    from . import kinds

    kinds.ensure(con)
    row = con.execute("SELECT kind FROM people WHERE id = ?", (person_id,)).fetchone()
    return bool(row and row[0] != kinds.PESSOA)


def left_out(con, person_id: int) -> str | None:
    """Why online lookups never touch this person, or None: an organisation, or the same
    limits campaigns keep ("do not contact", blocked or muted, a past romance, as the
    settings have them). A lookup cannot be undone."""
    if _is_not_person(con, person_id):
        return NOT_PERSON
    for table, reason, sql in _left_out_rules():
        if _has(con, table) and con.execute(f"SELECT EXISTS ({sql}) FROM people p WHERE p.id = ?",
                                            (person_id,)).fetchone()[0]:
            return reason
    return PAST_ROMANCE if _past_romance(con, person_id) else None


def targets(con, limit: int | None, uid: str | None = None) -> list[tuple[int, str]]:
    """(person_id, uid) to look up: one person, or the `limit` closest today or at their
    peak. Left out: the owner, organisations, and everyone in `left_out`; one of them asked
    for by uid is refused, saying why. The limit counts only the people kept."""
    from . import kinds

    kinds.ensure(con)
    if uid:
        found = con.execute("SELECT id, uid FROM people WHERE uid = ? AND is_me = 0", (uid,)).fetchall()
        if found and (reason := left_out(con, found[0][0])):
            print(i18n.t("Esta pessoa fica fora das consultas online ({reason}); nada foi enviado.",
                         reason=i18n.t(reason)))
            return []
        return found
    if not _has(con, "closeness"):
        raise SystemExit(surface.say(
            terminal=i18n.N_("Falta a proximidade: rode `contacts people` antes."),
            screen=i18n.N_("Falta a proximidade: abra a tela Fontes e atualize a etapa Pessoas antes."),
        ))
    kept = "".join(f" AND NOT EXISTS ({sql})" for table, _reason, sql in _left_out_rules() if _has(con, table))
    out: list[tuple[int, str]] = []
    for person_id, person_uid in con.execute(
        f"SELECT p.id, p.uid FROM people p JOIN closeness c ON c.person_id = p.id"
        f" WHERE p.is_me = 0 AND {kinds.PERSON_ONLY} AND p.uid IS NOT NULL{kept}"
        f" ORDER BY MAX(c.today, c.peak * 0.6) DESC, p.uid"
    ):
        if limit is not None and 0 <= limit <= len(out):
            break
        if not _past_romance(con, person_id):
            out.append((person_id, person_uid))
    return out


def _digest(provider: str, inputs: list[str]) -> str:
    return hashlib.sha256(f"{VERSION}|{provider}|{chr(10).join(sorted(inputs))}".encode()).hexdigest()[:16]


def how_to_enable(provider: str) -> str:
    p = PROVIDERS[provider]
    lines = [
        i18n.t('O provedor "{provider}" está desligado; nada foi enviado.', provider=provider),
        i18n.t("Ligado, este provedor {sends}", sends=i18n.t(p.sends)),
        i18n.t("Volta: {returns}", returns=i18n.t(p.returns)),
        i18n.t('Para ligar, ponha em {config}:  "online": {"{provider}": true}',
               config=paths.CONFIG, provider=provider),
    ]
    if p.extra:
        lines.append(i18n.t("No mesmo bloco, {extra}.", extra=i18n.t(p.extra)))
    lines.append(i18n.t(
        "Cada requisição fica registrada em outbound_log (o tipo de dado e um código curto, nunca o valor). "
        "Para desligar, tire a chave ou ponha false."
    ))
    return "\n".join(lines)


def enrich(con, provider: str, limit: int | None = 100, uid: str | None = None, dry_run: bool = False,
           config: dict | None = None, fetch=None, sleep=time.sleep, clock=time.time,
           max_wait: float = MAX_WAIT) -> dict:
    """Look people up with one provider. Without the provider turned on in config, or with
    dry_run, nothing is sent: it only counts. Returns aggregate counts."""
    live = config is None
    config = load_config() if live else config
    ensure_schema(con)
    p = PROVIDERS[provider]
    p.prepare(con)
    known = {u: (h, s, t) for u, h, s, t in con.execute(
        "SELECT uid, input_hash, status, fetched_at FROM enrich_runs WHERE provider = ?", (provider,))}
    now = int(clock())
    people = targets(con, limit, uid)
    todo, fresh, empty = [], 0, 0
    for person_id, person_uid in people:
        inputs = p.inputs(con, person_id)
        if not inputs:
            empty += 1
            continue
        digest = _digest(provider, inputs)
        last = known.get(person_uid)
        if last and last[0] == digest and last[1] != "error" and now - last[2] < REFRESH_DAYS * 86400:
            fresh += 1
            continue
        todo.append((person_uid, inputs, digest))
    counts = {"people": len(people), "without_input": empty, "up_to_date": fresh, "to_query": len(todo),
              "inputs": sum(len(t[1]) for t in todo), "found": 0, "none": 0, "failed": 0, "sent": False}
    on = enabled(config, provider)
    unit_lbl = i18n.t(p.unit)
    if not on:
        print(how_to_enable(provider))
    if dry_run or not on:
        sim = i18n.t(
            "Simulação, nada foi enviado. Das {people} pessoas escolhidas, {todo} seriam "
            "consultadas ({inputs} {unit}); {fresh} já consultadas e em dia; "
            "{empty} sem {unit}.",
            people=i18n.fmt_num(len(people)),
            todo=i18n.fmt_num(len(todo)),
            inputs=i18n.fmt_num(counts["inputs"]),
            unit=unit_lbl,
            fresh=i18n.fmt_num(fresh),
            empty=i18n.fmt_num(empty),
        )
        if on:
            sim += "\n" + i18n.t("Este provedor {sends}", sends=i18n.t(p.sends))
        print(sim)
        return counts

    client = Client(con, p, config, fetch or http_fetch, sleep, clock, max_wait)
    before = con.execute("SELECT COUNT(*) FROM outbound_log WHERE provider = ?", (provider,)).fetchone()[0]
    print(i18n.t(
        "{provider}: {todo} pessoas a consultar ({inputs} {unit}), {fresh} em dia, {empty} sem {unit}.",
        provider=provider,
        todo=i18n.fmt_num(len(todo)),
        inputs=i18n.fmt_num(counts["inputs"]),
        unit=unit_lbl,
        fresh=i18n.fmt_num(fresh),
        empty=i18n.fmt_num(empty),
    ), flush=True)
    for done, (person_uid, inputs, digest) in enumerate(todo, start=1):
        # A run takes hours: what the owner said since it started holds for whoever is still to come.
        if live and not enabled(load_config(), provider):
            print(i18n.t("Este provedor foi desligado nas Preferências: a consulta parou aqui."), flush=True)
            break
        person = con.execute("SELECT id FROM people WHERE uid = ? AND is_me = 0", (person_uid,)).fetchone()
        if person is None or left_out(con, person[0]):
            continue
        try:
            rows = p.lookup(client, person_uid, inputs)
            status = "found" if rows else "none"
        except RateLimited:
            print(i18n.t(
                "O provedor pediu para esperar mais do que o razoável; rode de novo mais tarde "
                "(continua de onde parou)."
            ), flush=True)
            break
        except PermissionError:
            raise
        except Exception as exc:
            rows, status = [], "error"
            counts["failed"] += 1
            if counts["failed"] <= 3:
                print("  " + i18n.t("falha ({error}); seguindo", error=type(exc).__name__), flush=True)
        if status != "error":
            counts[status] += 1
            con.execute("DELETE FROM person_enrichment WHERE uid = ? AND provider = ?", (person_uid, provider))
            fetched = int(clock())
            con.executemany("INSERT INTO person_enrichment VALUES (?, ?, ?, ?, ?, ?)",
                            [(person_uid, provider, f, v, u, fetched) for f, v, u in rows])
        con.execute("INSERT OR REPLACE INTO enrich_runs VALUES (?, ?, ?, ?, ?)",
                    (person_uid, provider, digest, status, int(clock())))
        con.commit()
        if done % 10 == 0:
            print("  " + i18n.t("{done} de {todo}", done=i18n.fmt_num(done), todo=i18n.fmt_num(len(todo))), flush=True)
    counts["sent"] = True
    counts["requests"] = con.execute(
        "SELECT COUNT(*) FROM outbound_log WHERE provider = ?", (provider,)).fetchone()[0] - before
    print(i18n.t(
        "Pronto: {found} com dados públicos, {none} sem nada, {failed} falhas; "
        "{requests} requisições, todas em outbound_log.",
        found=i18n.fmt_num(counts["found"]),
        none=i18n.fmt_num(counts["none"]),
        failed=i18n.fmt_num(counts["failed"]),
        requests=i18n.fmt_num(counts["requests"]),
    ))
    return counts


def facts(con, uid: str) -> list[dict]:
    """What the online lookups found about one person, as dossier facts: their own rows and
    those of every uid a merge absorbed into them (`uid_alias`). The rows stay under the old
    uid, so a later split gives them back (the dossier drops repeated facts)."""
    if not _has(con, "person_enrichment"):
        return []
    uids = [uid]
    if _has(con, "uid_alias"):
        uids += [old for (old,) in con.execute("SELECT old_uid FROM uid_alias WHERE uid = ? ORDER BY old_uid", (uid,))]
    return [
        {"field": f, "value": v, "source": p, "confidence": CONFIDENCE.get(p, 0.5),
         "when": datetime.fromtimestamp(t, timezone.utc).date().isoformat(), "url": u}
        for p, f, v, u, t in con.execute(
            f"SELECT provider, field, value, url, fetched_at FROM person_enrichment WHERE uid IN"
            f" ({','.join('?' * len(uids))}) ORDER BY provider, field, rowid", uids)
    ]


def print_status(con, config: dict) -> None:
    """Which providers are on, and what they did. Numbers only."""
    ensure_schema(con)
    month_ago = int(time.time()) - 30 * 86400
    for name in PROVIDERS:
        people = con.execute("SELECT COUNT(DISTINCT uid) FROM person_enrichment WHERE provider = ?", (name,)).fetchone()[0]
        sent, recent = con.execute(
            "SELECT COUNT(*), COALESCE(SUM(ts >= ?), 0) FROM outbound_log WHERE provider = ?", (month_ago, name)).fetchone()
        state_lbl = i18n.t("LIGADO") if enabled(config, name) else i18n.t("desligado")
        detail = i18n.t(
            "{people} pessoas com dados · {sent} requisições registradas ({recent} nos últimos 30 dias)",
            people=i18n.fmt_num(people),
            sent=i18n.fmt_num(sent),
            recent=i18n.fmt_num(recent),
        )
        print(f"{name:<9} {state_lbl:<9}  {detail}")
    sent, recent = con.execute(
        "SELECT COUNT(*), COALESCE(SUM(ts >= ?), 0) FROM outbound_log WHERE provider = 'dns'", (month_ago,)).fetchone()
    dns_state = i18n.t("LIGADO") if enabled(config, "dns") else i18n.t("desligado")
    dns_detail = i18n.t(
        "domínios dos e-mails, só com `contacts emails --dns` · {sent} lotes registrados ({recent} nos últimos 30 dias)",
        sent=i18n.fmt_num(sent),
        recent=i18n.fmt_num(recent),
    )
    print(f"{'dns':<9} {dns_state:<9}  {dns_detail}")
    print(i18n.t(
        'Cada provedor só roda se ligado em {config}, ex.: "online": {"gravatar": true}. '
        "Veja o que cada um envia com: contacts enrich --provider NOME --dry-run",
        config=paths.CONFIG,
    ))


# ---------------------------------------------------------------- command line


def register(sub) -> list[str]:
    p = sub.add_parser("enrich", help="busca dados públicos online (desligado por padrão: cada provedor "
                                      "precisa ser ligado em data/config.json)")
    p.add_argument("--provider", choices=list(PROVIDERS), default=None,
                   help="gravatar | github | website (sem isto: mostra o que está ligado)")
    p.add_argument("--limit", type=int, default=100, help="quantas pessoas do topo da proximidade (padrão: 100)")
    p.add_argument("--uid", default=None, help="só esta pessoa (uid estável)")
    p.add_argument("--dry-run", action="store_true", help="só conta quem seria consultado e diz o que seria enviado")
    return ["enrich"]


def run(args) -> None:
    con = db.connect()
    config = load_config()
    if args.provider:
        enrich(con, args.provider, limit=args.limit, uid=args.uid, dry_run=args.dry_run)
    else:
        print_status(con, config)
    con.close()
