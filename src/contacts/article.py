"""Read one of the owner's own published pieces from its link: title, text and language.

The campaign form asks for the text the people are chosen by; the owner would rather give
the link only. This is a request that leaves the machine, so, like every other one, it is
written to `outbound_log` before it goes (provider "artigo"; the address itself is kept only
as a short reference). It reads a public page of his (Substack, a blog, LinkedIn, YouTube):
nothing about anyone else is sent.
"""

from __future__ import annotations

import html as htmllib
import ipaddress
import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

from . import enrich

TIMEOUT = 15
MAX_BYTES = 3_000_000
MAX_CHARS = 20_000           # what campaigns read (topics cut the text into unit-sized chunks)
MAX_REDIRECTS = 5
USER_AGENT = "saudade/0.1"
SAFE_REDIRECT_HEADERS = frozenset({"user-agent", "accept", "accept-language", "accept-encoding"})

PT_WORDS = {"que", "não", "uma", "para", "com", "por", "mais", "como", "mas", "dos", "das", "você", "isso", "também"}
EN_WORDS = {"the", "and", "that", "with", "for", "this", "you", "are", "not", "but", "have", "from", "they", "what"}


class _Page(HTMLParser):
    """Title, meta tags, the language and the paragraphs (inside <article> when there is one)."""

    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "button"}
    BLOCKS = {"p", "h1", "h2", "h3", "h4", "li", "blockquote", "pre"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.lang = ""
        self.title = ""
        self._in_title = False
        self._skip = 0
        self._article = 0
        self._div = 0
        self._body_at: int | None = None   # depth of Substack's <div class="body markup">
        self._blocks: list[tuple[str, list[str]]] = []
        self.blocks: list[tuple[bool, str]] = []   # (inside <article>, text)

    def _flush(self, buf: list[str]) -> None:
        text = " ".join("".join(buf).split())
        buf.clear()
        if len(text) > 1:
            self.blocks.append((self._article > 0, text))

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "html" and a.get("lang"):
            self.lang = a["lang"]
        elif tag == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            if key and a.get("content"):
                self.meta.setdefault(key, a["content"])
        elif tag == "title":
            self._in_title = True
        if tag in self.SKIP:
            self._skip += 1
        if tag == "div":
            self._div += 1
            if "body markup" in (a.get("class") or "") and self._body_at is None:
                self._article += 1
                self._body_at = self._div
        if tag == "article":
            self._article += 1
        if tag in self.BLOCKS and not self._skip:
            if self._blocks:
                self._flush(self._blocks[-1][1])
            self._blocks.append((tag, []))

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        if tag in self.BLOCKS and any(t == tag for t, _ in self._blocks):
            while self._blocks:
                open_tag, buf = self._blocks.pop()
                self._flush(buf)
                if open_tag == tag:
                    break
        if tag == "article" and self._article:
            self._article -= 1
        if tag == "div":
            if self._div == self._body_at:
                self._article -= 1
                self._body_at = None
            self._div = max(0, self._div - 1)

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif self._blocks and not self._skip:
            self._blocks[-1][1].append(data)


def _check_url(url: str) -> urllib.parse.SplitResult:
    """Syntactic check only (no network): http/https URL with a hostname."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("o link precisa começar com http:// ou https://")
    return parts


def _resolve_public(url: str) -> None:
    """Resolve `url`'s hostname and refuse non-global addresses (loopback, LAN, link-local, etc.)."""
    parts = _check_url(url)
    try:
        infos = socket.getaddrinfo(parts.hostname, None)
    except OSError as exc:
        raise ValueError("não encontrei esse site") from exc
    if not infos:
        raise ValueError("não encontrei esse site")
    for info in infos:
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise ValueError("esse link não é de um site público")


def _public(url: str) -> None:
    """Syntactic check plus DNS/IP check (every target must be public)."""
    _check_url(url)
    _resolve_public(url)


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urllib.parse.urlsplit(url)
    return (parts.scheme.lower(), (parts.hostname or "").lower(), parts.port)


class _PublicOnly(urllib.request.HTTPRedirectHandler):
    """Every redirect hop is logged and checked like the first address: never into this
    machine or the LAN, capped at MAX_REDIRECTS, stripping non-safe headers on host change."""

    def __init__(self, con=None, last_row: int | None = None, max_redirects: int = MAX_REDIRECTS) -> None:
        super().__init__()
        self.con = con
        self.last_row = last_row
        self.max_redirects = max_redirects
        self.hops = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.hops += 1
        if self.hops > self.max_redirects:
            raise ValueError("muitos redirecionamentos nesse link")
        _check_url(newurl)
        if self.con is not None:
            if self.last_row is not None:
                enrich.log_status(self.con, self.last_row, str(code))
            self.last_row = enrich.log_outbound(
                self.con, "artigo", f"redirecionamento de publicação sua [ref {enrich.ref(newurl)}]"
            )
        try:
            _public(newurl)
        except Exception as exc:
            if self.con is not None and self.last_row is not None:
                enrich.log_status(self.con, self.last_row, f"erro: {type(exc).__name__}")
            raise
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None and _origin(req.full_url) != _origin(newurl):
            for name in list(new_req.headers):
                if name.lower() not in SAFE_REDIRECT_HEADERS:
                    new_req.remove_header(name)
            for name in list(new_req.unredirected_hdrs):
                if name.lower() not in SAFE_REDIRECT_HEADERS:
                    del new_req.unredirected_hdrs[name]
        return new_req


def language(text: str, declared: str = "") -> str | None:
    """pt or en: what the page says it is, else which common words dominate."""
    declared = (declared or "").lower()[:2]
    if declared in ("pt", "en", "es", "it"):
        return declared
    words = re.findall(r"[a-zà-ú]+", text.lower()[:5000])
    pt, en = sum(w in PT_WORDS for w in words), sum(w in EN_WORDS for w in words)
    if pt + en < 5:
        return None
    return "pt" if pt >= en else "en"


def extract(page: str, url: str = "") -> dict:
    """{title, text, language, site} from the HTML of a page."""
    parser = _Page()
    parser.feed(page)
    meta = parser.meta
    title = (meta.get("og:title") or meta.get("twitter:title") or parser.title or "").strip()
    description = (meta.get("og:description") or meta.get("description") or "").strip()
    inside = [t for art, t in parser.blocks if art]
    blocks = inside if sum(map(len, inside)) > 400 else [t for _, t in parser.blocks]
    text = "\n\n".join(blocks)
    host = urllib.parse.urlsplit(url).hostname or ""
    youtube = "youtube.com" in host or "youtu.be" in host
    if youtube:
        # The page's own data carries the whole description; the meta tag is cut short.
        if m := re.search(r'"shortDescription":"((?:\\.|[^"\\])*)"', page):
            try:
                text = json.loads(f'"{m.group(1)}"')
            except ValueError:
                text = description
        else:
            text = description
    if len(text) < len(description):
        text = description
    text = htmllib.unescape(text).strip()[:MAX_CHARS]
    return {"title": htmllib.unescape(title)[:300], "text": text,
            # YouTube's page language is its interface language (it follows our own header): read the text.
            "language": language(text, "" if youtube else (parser.lang or meta.get("og:locale", ""))),
            "site": meta.get("og:site_name") or host}


def read(con, url: str, fetch=None) -> dict:
    """Fetch the owner's piece at `url` (logged before DNS and on every redirect) and extract it."""
    from . import demo_mode

    if demo_mode.active():
        raise RuntimeError(demo_mode.outbound_error())
    url = (url or "").strip()
    _check_url(url)
    enrich.ensure_schema(con)
    row = enrich.log_outbound(con, "artigo", f"endereço de uma publicação sua [ref {enrich.ref(url)}]")
    handler = _PublicOnly(con, last_row=row)
    try:
        _public(url)
        if fetch is not None:
            status, body, charset = fetch(url)
        else:
            opener = urllib.request.build_opener(handler)
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8"})
            with opener.open(request, timeout=TIMEOUT) as resp:
                status, body = resp.status, resp.read(MAX_BYTES)
                charset = resp.headers.get_content_charset() or "utf-8"
    except ValueError as exc:
        enrich.log_status(con, handler.last_row, f"erro: {type(exc).__name__}")
        raise
    except urllib.error.HTTPError as exc:
        enrich.log_status(con, handler.last_row, str(exc.code))
        raise RuntimeError(f"o site respondeu {exc.code}") from exc
    except Exception as exc:
        enrich.log_status(con, handler.last_row, f"erro: {type(exc).__name__}")
        raise RuntimeError("não consegui abrir esse link") from exc
    enrich.log_status(con, handler.last_row, str(status))
    if status != 200:
        raise RuntimeError(f"o site respondeu {status}")
    try:
        page = body.decode(charset, errors="replace")
    except LookupError:
        page = body.decode("utf-8", errors="replace")
    found = extract(page, url)
    if len(found["text"]) < 80:
        raise RuntimeError("a página quase não tem texto (talvez peça login); cole o texto à mão")
    return found
