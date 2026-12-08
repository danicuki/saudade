"""Article link reader (contacts.article): URL/SSRF checks, outbound_log before DNS and
on every redirect hop, redirect cap, header stripping, error status logging, YouTube JSON
fallback, and nested HTML blocks. No real network calls."""

import io
import socket
import sqlite3
import urllib.error
import urllib.request

import pytest

from contacts import article, enrich


def _db(tmp_path):
    con = sqlite3.connect(tmp_path / "article.db")
    enrich.ensure_schema(con)
    return con


def _addrinfo(ip: str):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return [(family, socket.SOCK_STREAM, 6, "", (ip, 0))]


def test_user_agent_is_neutral():
    assert article.USER_AGENT == "saudade/0.1"
    for forbidden in ("Linux", "Windows", "Macintosh", "dono"):
        assert forbidden not in article.USER_AGENT


def test_check_url_is_syntactic_only_without_dns(monkeypatch):
    def no_dns(*args, **kwargs):
        raise AssertionError("DNS must not run during syntactic check")

    monkeypatch.setattr(socket, "getaddrinfo", no_dns)
    assert article._check_url("https://blog.example/post").hostname == "blog.example"
    for bad in ("", "ftp://blog.example/x", "javascript:alert(1)", "data:text/html,hi", "http:///nohost"):
        with pytest.raises(ValueError):
            article._check_url(bad)


def test_resolve_public_blocks_private_loopback_and_dns_errors(monkeypatch):
    for ip in ("127.0.0.1", "::1", "10.0.0.5", "192.168.1.2", "169.254.169.254"):
        monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, _ip=ip: _addrinfo(_ip))
        with pytest.raises(ValueError, match="público"):
            article._resolve_public("https://private.example/p")

    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port: (_ for _ in ()).throw(socket.gaierror("nope")))
    with pytest.raises(ValueError, match="não encontrei"):
        article._resolve_public("https://missing.example/p")

    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port: _addrinfo("93.184.216.34"))
    article._resolve_public("https://public.example/p")


def test_outbound_log_is_committed_before_dns_lookup(tmp_path, monkeypatch):
    con = _db(tmp_path)
    seen_before_dns = []

    def fake_dns(host, port):
        rows = con.execute("SELECT provider, status, what FROM outbound_log").fetchall()
        seen_before_dns.append(rows)
        return _addrinfo("127.0.0.1")

    monkeypatch.setattr(socket, "getaddrinfo", fake_dns)
    with pytest.raises(ValueError, match="público"):
        article.read(con, "https://internal.example/secret")
    # The row was already committed as 'enviando' before socket.getaddrinfo ran.
    assert len(seen_before_dns) == 1 and seen_before_dns[0][0][:2] == ("artigo", "enviando")
    assert "internal.example" not in seen_before_dns[0][0][2]
    # After rejection, the row is updated to an error status (never stuck at 'enviando').
    assert con.execute("SELECT status FROM outbound_log").fetchall() == [("erro: ValueError",)]


def test_redirect_logs_each_hop_caps_redirects_and_strips_headers_across_hosts(tmp_path, monkeypatch):
    con = _db(tmp_path)
    first_row = enrich.log_outbound(con, "artigo", "ref-0")
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port: _addrinfo("93.184.216.34"))

    handler = article._PublicOnly(con, last_row=first_row, max_redirects=2)
    req = urllib.request.Request(
        "https://site-a.example/start",
        headers={"User-Agent": article.USER_AGENT, "Accept-Language": "pt-BR", "Authorization": "Bearer secret", "Cookie": "s=1"},
    )
    # Hop 1: same host keeps headers and logs the hop.
    hop1 = handler.redirect_request(req, None, 302, "Found", {}, "https://site-a.example/next")
    assert hop1.get_header("Authorization") == "Bearer secret"

    # Hop 2: different host strips sensitive headers, keeps User-Agent/Accept-Language, logs hop.
    hop2 = handler.redirect_request(hop1, None, 301, "Moved", {}, "https://site-b.example/final")
    assert hop2.get_header("Authorization") is None and hop2.get_header("Cookie") is None
    assert hop2.get_header("User-agent") == article.USER_AGENT
    assert hop2.get_header("Accept-language") == "pt-BR"

    # Hop 3 exceeds max_redirects=2.
    with pytest.raises(ValueError, match="redirecionamentos"):
        handler.redirect_request(hop2, None, 302, "Found", {}, "https://site-b.example/loop")

    rows = con.execute("SELECT status FROM outbound_log ORDER BY id").fetchall()
    assert rows == [("302",), ("301",), ("enviando",)]


def test_non_200_and_http_error_log_numeric_status(tmp_path, monkeypatch):
    con = _db(tmp_path)
    monkeypatch.setattr(article, "_public", lambda url: None)

    # Via fetch callback returning 404
    with pytest.raises(RuntimeError, match="404"):
        article.read(con, "https://blog.example/missing", fetch=lambda url: (404, b"not found", "utf-8"))

    # Via urllib HTTPError (real opener path)
    class FakeOpener:
        def open(self, req, timeout=15):
            raise urllib.error.HTTPError(req.full_url, 503, "Unavailable", {}, io.BytesIO(b""))

    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: FakeOpener())
    with pytest.raises(RuntimeError, match="503"):
        article.read(con, "https://blog.example/down")

    assert con.execute("SELECT status FROM outbound_log ORDER BY id").fetchall() == [("404",), ("503",)]


def test_youtube_malformed_short_description_falls_back_to_meta():
    # Invalid JSON escape (\x) inside shortDescription must not raise JSONDecodeError.
    page = (
        '<html><head><meta property="og:title" content="Vídeo Teste">'
        '<meta property="og:description" content="Descrição segura vinda da meta tag para o vídeo completo.">'
        '</head><body><script>var x = {"shortDescription":"texto quebrado \\xZZ fim"};</script></body></html>'
    )
    found = article.extract(page, "https://www.youtube.com/watch?v=xyz")
    assert found["title"] == "Vídeo Teste"
    assert found["text"] == "Descrição segura vinda da meta tag para o vídeo completo."


def test_nested_html_blocks_preserve_all_text_in_order():
    page = (
        "<html><body><article>"
        "<ul><li>Item inicial <p>Parágrafo dentro da lista.</p> continuação do item.</li>"
        "<li><p>Segundo item só no parágrafo.</p></li></ul>"
        "<blockquote><p>Primeira citação longa.</p><p>Segunda citação longa.</p></blockquote>"
        "</article></body></html>"
    )
    text = article.extract(page, "https://blog.example/post")["text"]
    assert "Item inicial" in text
    assert "Parágrafo dentro da lista." in text
    assert "continuação do item." in text
    assert "Segundo item só no parágrafo." in text
    assert "Primeira citação longa." in text and "Segunda citação longa." in text
    assert text.index("Item inicial") < text.index("Parágrafo dentro da lista.") < text.index("continuação do item.")
