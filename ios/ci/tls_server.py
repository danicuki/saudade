"""A small stand-in for the computer, so the tests try the real thing: HTTPS with a certificate nobody
signed, recognised only by its fingerprint. Standard library and openssl only.

    python3 ios/ci/tls_server.py <folder>      makes two certificates in <folder> and serves until stopped

It listens on every address, on free ports, and writes <folder>/server.json once it answers:
{"port": <the computer>, "stranger": <another certificate>, "fingerprint": "<43 characters>"}.
It prints when each connection comes, is secured, asks and is answered: a test that waited in vain can
be held against it, to know on which side the time went.
"""

from __future__ import annotations

import base64
import hashlib
import json
import socketserver
import ssl
import subprocess
import sys
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TOKEN = "test-token"


def _say(caller: tuple, what: str) -> None:
    print(f"{datetime.now(UTC):%H:%M:%S.%f} {caller[1]} {what}", flush=True)


class Computer(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self) -> None:
        self.request.do_handshake()
        _say(self.client_address, "secured")
        super().setup()

    def parse_request(self) -> bool:
        good = super().parse_request()
        if good:
            _say(self.client_address, f"asks {self.command} {self.path} of {self.headers.get('Host')}")
        return good

    def _answer(self, status: int, body: dict, **headers: str) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        for name, value in {"Content-Type": "application/json", "Content-Length": str(len(data)), **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)
        _say(self.client_address, f"answered {status}")

    def _hello(self) -> dict:
        address = "%s:%d" % self.connection.getsockname()[:2]
        return {"api": 1, "version": "0.0.0", "name": "Test computer", "lang": "en", "demo": True, "addresses": [address]}

    def do_GET(self) -> None:
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self._answer(401, {"error": "removed", "code": "key"})
        if self.path == "/api/phone/hello":
            return self._answer(200, self._hello())
        if self.path == "/away":
            return self._answer(302, {}, Location="https://elsewhere.example/")
        self._answer(200, {"path": self.path, "lang": self.headers.get("X-Contatos-Lang"), "cookie": self.headers.get("Cookie")},
                     **{"Set-Cookie": "kept=1"})

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path != "/api/phone/pair":
            return self._answer(404, {"error": "", "code": "not_found"})
        if body.get("code") != "good" or self.headers.get("Authorization"):
            return self._answer(403, {"error": "This code is no longer good.", "code": "pair"})
        self._answer(200, {"token": TOKEN, "device": {"id": "1", "name": body.get("name")}, "server": self._hello()})

    def log_message(self, *_args) -> None:
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self) -> None:
        # The one of the standard library also asks the network for this machine's name: on a Mac
        # of the workflow that alone takes longer than the tests are willing to wait.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "computer", self.server_address[1]

    def process_request(self, request, client_address) -> None:
        _say(client_address, f"comes to {self.server_port}")
        super().process_request(request, client_address)

    def handle_error(self, request, client_address) -> None:
        # Refusing a stranger's certificate, or an answer no longer wanted, ends a connection halfway.
        _say(client_address, f"ended: {sys.exc_info()[1]!r}")


def _serve(folder: Path, name: str) -> tuple[int, str]:
    key, cert = folder / f"{name}.key", folder / f"{name}.pem"
    subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", key], check=True)
    subprocess.run(["openssl", "req", "-new", "-x509", "-key", key, "-out", cert, "-days", "3650", "-subj", f"/CN={name}"], check=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    server = Server(("0.0.0.0", 0), Computer)
    server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    der = ssl.PEM_cert_to_DER_cert(cert.read_text())
    return server.server_address[1], base64.urlsafe_b64encode(hashlib.sha256(der).digest()).decode().rstrip("=")


def main() -> None:
    folder = Path(sys.argv[1])
    folder.mkdir(parents=True, exist_ok=True)
    port, fingerprint = _serve(folder, "computer")
    stranger, _ = _serve(folder, "stranger")
    made = folder / "server.json.new"
    made.write_text(json.dumps({"port": port, "stranger": stranger, "fingerprint": fingerprint}))
    made.rename(folder / "server.json")
    threading.Event().wait()


if __name__ == "__main__":
    main()
