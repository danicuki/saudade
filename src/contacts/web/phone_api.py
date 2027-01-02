"""The door for the owner's iPhone: a second listener, HTTPS only, that answers the same API as
the page to phones that were paired (`contacts.phone`, `docs/IPHONE.md`), and the routes of the
card in Preferences that opens the door, pairs a phone and removes one.

The page's own listener does not change: it stays on 127.0.0.1. This one exists only while the
switch is on. What makes it safe away from this computer:
- the phone checks the certificate by its fingerprint, learnt from the QR code on this screen;
- every request carries the phone's own key; without it only the pairing route answers, and that
  one needs the code on the screen (one phone, ten minutes, few tries);
- only private addresses are let in, so a door left open to the internet by a router answers nobody;
- a browser gets nothing here: no pages, no cookie, no file.
"""

from __future__ import annotations

import contextlib
import errno
import gzip
import socket
import ssl
import sys
import threading
import traceback
from http import HTTPStatus
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .. import db, demo_mode, phone
from ..i18n import current, t
from . import actions
from .server import Handler, Server, route

HANDSHAKE_SECONDS = 15
IDLE_SECONDS = 300          # longer than the phone keeps an idle connection: it closes first
MAX_CONNECTIONS = 64
GZIP_FROM = 1400            # bytes: a smaller answer fits in one packet anyway
DRAIN = 1 << 20

# What only the computer itself may do: open files and programs on it, choose which phones come
# in, and put another base (the demonstration) in the place of this one.
_NOT_FOR_A_PHONE = ("/api/desktop", "/api/phone", "/api/demo/switch")


def _refused(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in _NOT_FOR_A_PHONE)


class PhoneHandler(Handler):
    """The page's handler with another way to know who asks: the phone's key, no cookie."""

    protocol_version = "HTTP/1.1"       # one connection for many requests: no handshake for each
    timeout = IDLE_SECONDS
    disable_nagle_algorithm = True
    wbufsize = 1 << 16
    phone: dict | None = None

    def _host_ok(self) -> bool:
        return True         # a page on another site cannot use this door: it has no key to send

    def _origin_ok(self) -> bool:
        return True

    def _authed(self) -> bool:
        return self.phone is not None

    def _need_key(self) -> bool:
        if self.phone is not None:
            return True
        self._error(HTTPStatus.UNAUTHORIZED, "key", t("este telefone não tem acesso; emparelhe de novo"))
        return False

    def _dispatch(self, fn) -> None:
        self._body_read = False         # the same handler serves every request of a connection
        given = (self.headers.get("Authorization") or "").strip()
        scheme, _, token = given.partition(" ")
        phones = self.server.phones
        if not phones.on:       # just switched off: gone, not "this phone has no access"
            self.close_connection = True
            return
        self.phone = phones.check(token.strip()) if scheme.lower() == "bearer" else None
        super()._dispatch(fn)

    def _send(self, status, payload, ctype, cache="no-store", headers=None) -> None:
        headers = dict(headers or {})
        if (len(payload) >= GZIP_FROM and ctype.startswith("application/json")
                and "gzip" in (self.headers.get("Accept-Encoding") or "").lower()):
            payload = gzip.compress(payload, 5, mtime=0)
            headers["Content-Encoding"] = "gzip"
        if not self._clear_body():
            headers["Connection"] = "close"
        super()._send(status, payload, ctype, cache, headers)

    def _clear_body(self) -> bool:
        """Take off the connection the body of a request refused before it was read, so that the
        next request starts where it should. False: not possible, the connection must close."""
        if self.command in ("GET", "HEAD") or self._body_read:
            return True
        self._body_read = True
        if self.command != "POST" or self.headers.get("Transfer-Encoding"):
            return False
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return False
        if not 0 <= length <= DRAIN:
            return False
        return len(self.rfile.read(length)) == length

    def _get(self) -> None:
        if not self._need_key():
            return
        url = urlsplit(self.path)
        path = url.path
        if path == "/api/phone/hello":
            return self._json(HTTPStatus.OK, self._hello())
        if path == "/api/i18n":     # some answers carry a sentence and its values: the words are here
            return self._catalog(parse_qs(url.query).get("lang", [""])[-1])
        if self._allowed(path):
            self._api("GET", path, None)

    def _post(self) -> None:
        path = urlsplit(self.path).path
        if path == "/api/phone/pair":
            return self._pair()
        if not self._need_key():
            return
        if path == "/api/phone/leave":
            self.server.phones.remove(self.phone["id"])
            return self._json(HTTPStatus.OK, {"ok": True})
        if self._allowed(path):
            super()._post()

    def _allowed(self, path: str) -> bool:
        if not path.startswith("/api/"):
            self._error(HTTPStatus.NOT_FOUND, "not_found", t("não encontrado"))
            return False
        if _refused(path):
            self._error(HTTPStatus.FORBIDDEN, "phone", t("isto só se faz no computador"))
            return False
        return True

    def _hello(self) -> dict:
        return {"api": phone.API, "version": _version(), "name": socket.gethostname().split(".")[0],
                "lang": current(), "demo": demo_mode.active(),
                "addresses": phone.addresses(self.server.server_address[1])}

    def _pair(self) -> None:
        body = self._read_json()
        if body is None:
            return
        try:
            token, who = self.server.phones.pair(body.get("code"), body.get("name"), body.get("model"))
        except phone.PairError:
            return self._error(HTTPStatus.FORBIDDEN, "pair",
                               t("código errado, já usado ou vencido: gere outro no computador"))
        self._json(HTTPStatus.OK, {"token": token, "device": {"id": who["id"], "name": who["name"]},
                                   "server": self._hello()})


def _version() -> str:
    from importlib import metadata

    try:
        return metadata.version("saudade")
    except metadata.PackageNotFoundError:
        return ""


class PhoneServer(Server):
    """HTTPS on every address of this computer, private callers only."""

    def __init__(self, port: int, phones: phone.Phones) -> None:
        pem, self.fingerprint = phone.certificate(phones.place)
        self.phones = phones
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.minimum_version = ssl.TLSVersion.TLSv1_2
        self.tls.load_cert_chain(pem)
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(("", port), PhoneHandler)

    def server_close(self) -> None:
        ThreadingHTTPServer.server_close(self)   # what is kept in memory belongs to the computer's pages

    def verify_request(self, request, client_address) -> bool:
        return phone.private(client_address[0])

    def process_request(self, request, client_address) -> None:
        if not self._slots.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def finish_request(self, request, client_address) -> None:
        """The handshake happens here, in the connection's own thread: a caller that says nothing
        holds up nobody else."""
        request.settimeout(HANDSHAKE_SECONDS)
        try:
            conn = self.tls.wrap_socket(request, server_side=True)
        except (OSError, ValueError):       # not TLS, or a phone that did not like the certificate
            return
        try:
            self.RequestHandlerClass(conn, client_address, self)
        finally:
            with contextlib.suppress(OSError):
                conn.shutdown(socket.SHUT_RDWR)
            conn.close()

    def handle_error(self, request, client_address) -> None:
        if not isinstance(sys.exc_info()[1], OSError):      # a phone that left is not news
            traceback.print_exc()


class Door:
    """Opens and closes the listener as the switch says. One per process."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._server: PhoneServer | None = None
        self.serving = False        # this process runs the web server (not a test, not a job)
        self.error: str | None = None

    def sync(self) -> None:
        phones = phone.of(db.DB)
        with self._lock:
            want = self.serving and phones.on and not demo_mode.active()
            if want and self._server is not None and self._server.phones is phones:
                return
            self._close()
            self.error = None
            if not want:
                return
            try:
                self._server = PhoneServer(phones.port, phones)
            except (OSError, ValueError) as exc:
                busy = getattr(exc, "errno", None) in (errno.EADDRINUSE, errno.EACCES)
                self.error = "port" if busy else "failed"
                return
            threading.Thread(target=self._server.serve_forever, daemon=True, name="phone").start()

    def _close(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def start(self) -> None:
        self.serving = True
        self.sync()

    def stop(self) -> None:
        self.serving = False
        with self._lock:
            self._close()

    @property
    def server(self) -> PhoneServer | None:
        return self._server


DOOR = Door()


# ------------------------------------------------------------------ the card in Preferences

def _state() -> dict:
    phones = phone.of(db.DB)
    srv = DOOR.server
    return {"on": phones.on, "open": srv is not None, "error": DOOR.error, "demo": demo_mode.active(),
            "port": srv.server_address[1] if srv is not None else phones.port,
            "addresses": phone.addresses(srv.server_address[1]) if srv is not None else [],
            "waiting": phones.waiting(), "phones": phones.listed()}


def _own_base() -> None:
    if demo_mode.active():
        raise actions.BadRequest(t("na demonstração, nenhum telefone entra"), code="demo_mode")


@route("GET", "/api/phone")
def get_phone(con, query, body):
    return _state()


@route("POST", "/api/phone")
def post_phone(con, query, body):
    """{"on": true | false}: open the door to paired phones, or close it to all at once."""
    _own_base()
    if not isinstance(body.get("on"), bool):
        raise actions.BadRequest(t("ação inválida"), code="invalid_action")
    phone.of(db.DB).switch(body["on"])
    DOOR.sync()
    return _state()


@route("POST", "/api/phone/code")
def post_code(con, query, body):
    """A new code for one phone, as the link the app reads and as the image to point it at."""
    _own_base()
    srv = DOOR.server
    if srv is None:
        raise actions.BadRequest(t("ligue o acesso pelo iPhone primeiro"), code="closed")
    where = phone.addresses(srv.server_address[1])
    if not where:
        raise actions.BadRequest(t("este computador não está em nenhuma rede"), code="no_network")
    code, until = srv.phones.new_code()
    text = phone.link(where, srv.fingerprint, code)
    return {"link": text, "svg": phone.qr_svg(text), "until": until, "addresses": where}


@route("POST", "/api/phone/remove")
def post_remove(con, query, body):
    """A removed phone is refused at its next request; what it showed was never kept on it."""
    _own_base()
    if not isinstance(body.get("id"), str) or not phone.of(db.DB).remove(body["id"]):
        raise actions.NotFound()
    return _state()
