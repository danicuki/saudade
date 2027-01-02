"""The iPhone's door (contacts.phone, web/phone_api.py): closed until the owner opens it, one
key per phone, one phone per code, this computer's certificate and no other, and nothing for
anybody else. Real TLS connections to this computer, over the invented base."""

import base64
import contextlib
import gzip
import hashlib
import http.client
import json
import os
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlsplit

import pytest
from test_web import KEYS, start_server

from contacts import db, demo_mode, paths, phone


def call(base, path, body=None, key=None):
    """(status, answer) of a request the page makes to its own server."""
    head = {"X-Contatos-Key": key or KEYS[base], "Origin": base, "Content-Type": "application/json"}
    request = urllib.request.Request(base + path, headers=head, data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read() or b"{}")


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    import demo

    keep = (db.DB, paths.DB)
    path = tmp_path_factory.mktemp("phone") / "demo.db"
    demo.generate(path, n_people=60, quiet=True)
    srv, url = start_server()
    yield url
    srv.shutdown()
    srv.server_close()
    db.DB, paths.DB = keep


@pytest.fixture
def door(base, monkeypatch):
    """The page's server with the iPhone's door able to open on a free port."""
    import shutil

    from contacts.web import phone_api

    place = phone.folder(db.DB)
    shutil.rmtree(place, ignore_errors=True)
    monkeypatch.setattr(phone, "_ALL", {})
    monkeypatch.setattr(phone, "PORT", 0)
    monkeypatch.setattr(phone, "addresses", lambda port: [f"127.0.0.1:{port}"])
    phone_api.DOOR.start()
    yield phone_api.DOOR
    phone_api.DOOR.stop()
    shutil.rmtree(place, ignore_errors=True)


class App:
    """What the app does: one TLS connection, the certificate checked by its fingerprint."""

    def __init__(self, link):
        q = {k: v[0] for k, v in parse_qs(urlsplit(link).query).items()}
        self.code, self.print = q["c"], q["f"]
        host, port = q["a"].split(",")[0].rsplit(":", 1)
        self.at = (host, int(port))
        self.token = None
        self.conn = self.connect()

    def connect(self):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        conn = http.client.HTTPSConnection(*self.at, context=ctx, timeout=20)
        conn.connect()
        der = conn.sock.getpeercert(binary_form=True)
        assert base64.urlsafe_b64encode(hashlib.sha256(der).digest()).decode().rstrip("=") == self.print
        return conn

    def ask(self, path, body=None, token=True, headers=None):
        head = {"Accept-Encoding": "gzip", **(headers or {})}
        if token and self.token:
            head["Authorization"] = f"Bearer {self.token}"
        data = None
        if body is not None:
            head["Content-Type"], data = "application/json", json.dumps(body).encode()
        self.conn.request("POST" if body is not None else "GET", path, body=data, headers=head)
        r = self.conn.getresponse()
        raw = r.read()
        self.last = r
        return r.status, json.loads(gzip.decompress(raw) if r.headers.get("Content-Encoding") == "gzip" else raw)

    def pair(self, name="Telefone da Ana"):
        status, out = self.ask("/api/phone/pair", {"v": 1, "code": self.code, "name": name, "model": "iPhone16,1"})
        if status == 200:
            self.token = out["token"]
        return status, out


def opened(base):
    assert call(base, "/api/phone", {"on": True})[0] == 200
    return call(base, "/api/phone/code", {})[1]


def test_closed_until_the_owner_opens_it(base, door):
    status, out = call(base, "/api/phone")
    assert status == 200 and (out["on"], out["open"], out["phones"]) == (False, False, [])
    assert door.server is None
    status, out = call(base, "/api/phone/code", {})
    assert status == 400 and out["code"] == "closed"


def test_pair_and_read_the_same_answers_as_the_page(base, door):
    made = opened(base)
    assert made["link"].startswith("saudade://pair?v=1&a=127.0.0.1:") and made["svg"].startswith("<svg")
    assert 0 < made["until"] - time.time() <= phone.CODE_SECONDS
    app = App(made["link"])
    status, out = app.pair()
    assert status == 200 and out["device"]["name"] == "Telefone da Ana" and out["server"]["api"] == 1
    status, hello = app.ask("/api/phone/hello")
    assert status == 200 and hello["addresses"] == [f"127.0.0.1:{app.at[1]}"] and hello["demo"] is False
    for path in ("/api/people?sort=rank", "/api/home", "/api/circles", "/api/messages/threads"):
        status, mine = app.ask(path)
        assert status == 200 and mine == json.loads(json.dumps(call(base, path)[1])), path
    assert app.ask("/api/people")[1] and app.last.headers["Content-Encoding"] == "gzip"
    listed = call(base, "/api/phone")[1]
    assert [p["name"] for p in listed["phones"]] == ["Telefone da Ana"] and listed["waiting"] is False
    assert "hash" not in listed["phones"][0]


def test_the_phones_own_answers_have_what_the_app_reads(base, door):
    """`ios/Contract/hello.json` and `pair.json` are written by hand: this is the listener itself."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
    import ios_fixtures

    reads = json.loads(ios_fixtures.READS.read_text(encoding="utf-8"))
    app = App(opened(base)["link"])
    answers = {"pair": app.pair()[1], "hello": app.ask("/api/phone/hello")[1]}
    for name, answer in answers.items():
        assert ios_fixtures.problems(name, [answer], reads[name]) == []


def test_the_words_of_the_interface_reach_a_paired_phone_only(base, door):
    app = App(opened(base)["link"])
    assert app.ask("/api/i18n?lang=en")[0] == 401
    app.pair()
    status, words = app.ask("/api/i18n?lang=en")
    assert status == 200 and words["lang"] == "en" and words["catalog"] == call(base, "/api/i18n?lang=en")[1]["catalog"]


def test_a_change_made_on_the_phone_is_the_same_change(base, door):
    app = App(opened(base)["link"])
    app.pair()
    uid = next(row["uid"] for row in next(v for v in app.ask("/api/people")[1].values()
                                          if isinstance(v, list) and v and "uid" in v[0]))
    assert app.ask(f"/api/person/{uid}/name", {"name": "Nome Inventado Agora"})[0] == 200
    assert call(base, f"/api/person/{uid}")[1]["name"] == "Nome Inventado Agora"


def test_one_connection_serves_many_requests_also_after_a_refusal(base, door):
    app = App(opened(base)["link"])
    app.pair()
    sock = app.conn.sock
    for path, body, want in (("/api/people", None, 200), ("/api/desktop/open", {"url": "https://a.example"}, 403),
                             ("/api/phone", {"on": False}, 403), ("/api/phone/code", {}, 403),
                             ("/api/phone", None, 403), ("/api/demo/switch", {"to": "demo"}, 403),
                             ("/api/nothing", {"a": "b" * 5000}, 404), ("/", None, 404), ("/api/home", None, 200)):
        assert app.ask(path, body)[0] == want, path
    assert app.conn.sock is sock
    assert call(base, "/api/phone")[1]["on"] is True


def test_nobody_gets_in_without_the_key(base, door):
    app = App(opened(base)["link"])
    for path, body in (("/api/home", None), ("/api/phone/hello", None), ("/api/people", None),
                       ("/api/i18n?lang=en", None), ("/api/phone/leave", {})):
        status, out = app.ask(path, body)
        assert status == 401 and out["code"] == "key" and set(out) <= {"error", "code"}, path
    port = base.rsplit(":", 1)[1]
    for headers in ({"Authorization": "Bearer errada"}, {"Authorization": f"Bearer {KEYS[base]}"},
                    {"X-Contatos-Key": KEYS[base]}, {"Cookie": f"contatos_{port}={KEYS[base]}"}):
        assert app.ask("/api/home", headers=headers)[0] == 401       # the page's key opens the page only
    app.pair()
    assert call(base, "/api/home", key=app.token)[0] == 401          # and the phone's key, the phone's door


def test_a_code_is_for_one_phone_for_a_while_and_few_tries(base, door, monkeypatch):
    first = opened(base)["link"]
    second = call(base, "/api/phone/code", {})[1]["link"]
    assert App(first).pair()[0] == 403                     # a new code on the screen ends the one before
    app = App(second)
    status, out = app.pair()
    assert status == 200
    status, out = App(second).pair()
    assert status == 403 and out["code"] == "pair"         # used
    app = App(call(base, "/api/phone/code", {})[1]["link"])
    right, app.code = app.code, "errado"
    assert [app.pair()[0] for _ in range(phone.CODE_TRIES)] == [403] * phone.CODE_TRIES
    app.code = right
    assert app.pair()[0] == 403                            # too many tries
    app = App(call(base, "/api/phone/code", {})[1]["link"])
    now = time.monotonic()
    monkeypatch.setattr(phone.time, "monotonic", lambda: now + phone.CODE_SECONDS + 1)
    assert app.pair()[0] == 403                            # too late
    assert len(call(base, "/api/phone")[1]["phones"]) == 1


def test_a_removed_phone_is_out_at_its_next_request(base, door):
    app = App(opened(base)["link"])
    who = app.pair()[1]["device"]["id"]
    assert app.ask("/api/home")[0] == 200
    assert call(base, "/api/phone/remove", {"id": who})[1]["phones"] == []
    assert app.ask("/api/home")[0] == 401
    assert call(base, "/api/phone/remove", {"id": who})[0] == 404


def test_a_phone_can_give_its_key_back(base, door):
    app = App(opened(base)["link"])
    app.pair()
    assert app.ask("/api/phone/leave", {})[0] == 200
    assert app.ask("/api/home")[0] == 401 and call(base, "/api/phone")[1]["phones"] == []


def test_switching_off_leaves_the_computers_pages_as_they_were(base, door):
    from contacts.web import memo

    opened(base)
    call(base, "/api/home")
    kept = len(memo._kept)
    call(base, "/api/phone", {"on": False})
    assert kept and len(memo._kept) == kept


def test_switching_off_closes_the_door_and_keeps_the_phones(base, door):
    app = App(opened(base)["link"])
    app.pair()
    out = call(base, "/api/phone", {"on": False})[1]
    assert (out["on"], out["open"], len(out["phones"])) == (False, False, 1)
    with pytest.raises((OSError, http.client.HTTPException)):    # silence, never "no access": the
        app.ask("/api/home")                                     # app would throw its key away
    with pytest.raises(OSError):
        app.connect()
    assert call(base, "/api/phone", {"on": True})[1]["open"] is True
    app.at = ("127.0.0.1", door.server.server_address[1])
    app.conn = app.connect()                                     # the same certificate as before
    assert app.ask("/api/home")[0] == 200


def test_a_silent_or_odd_caller_holds_up_nobody(base, door):
    app = App(opened(base)["link"])
    quiet = [socket.create_connection(app.at) for _ in range(5)]
    plain = socket.create_connection(app.at)
    plain.sendall(b"GET /api/home HTTP/1.1\r\nHost: a.example\r\n\r\n")
    start = time.monotonic()
    assert app.pair()[0] == 200 and time.monotonic() - start < 5
    with contextlib.suppress(ConnectionResetError):
        assert b"200" not in plain.recv(200)    # no answer outside TLS
    for s in (*quiet, plain):
        s.close()


def test_a_chunked_or_endless_body_ends_the_connection(base, door):
    app = App(opened(base)["link"])
    app.pair()
    key = f"Authorization: Bearer {app.token}\r\n"
    for head in ("Transfer-Encoding: chunked\r\n", "Content-Length: 99999999999\r\n", "Content-Length: nada\r\n"):
        conn = app.connect()
        conn.sock.sendall(f"POST /api/phone/code HTTP/1.1\r\nHost: a\r\n{key}{head}\r\n".encode())
        answer = conn.sock.recv(4000)
        assert answer.startswith(b"HTTP/1.1 403") and b"Connection: close" in answer
        conn.close()


@pytest.mark.parametrize("address,ok", [
    ("192.168.1.20", True), ("10.0.0.3", True), ("172.20.1.1", True), ("100.64.0.5", True), ("127.0.0.1", True),
    ("169.254.3.4", True), ("fd7a:115c:a1e0::5", True), ("fe80::1%en0", True), ("::ffff:192.168.1.20", True),
    ("8.8.8.8", False), ("100.128.0.1", False), ("2001:4860:4860::8888", False), ("::ffff:8.8.8.8", False),
    ("0.0.0.0", False), ("224.0.0.1", False), ("", False), ("casa", False)])
def test_only_private_addresses_come_in(address, ok):
    from contacts.web import phone_api

    assert phone.private(address) is ok
    assert phone_api.PhoneServer.verify_request(None, None, (address, 1)) is ok


def test_what_is_kept_on_the_disk(base, door):
    app = App(opened(base)["link"])
    app.pair(name="  Nome\nlongo " + "x" * 200)
    place = phone.folder(db.DB)
    assert sorted(p.name for p in place.iterdir()) == ["phones.json", "server.pem"]
    text = (place / "phones.json").read_text()
    assert app.token not in text and app.code not in text
    kept = json.loads(text)["phones"][0]
    assert kept["name"].startswith("Nome longo x") and len(kept["name"]) <= phone.MAX_NAME
    if os.name != "nt":
        assert place.stat().st_mode & 0o077 == 0 and all(p.stat().st_mode & 0o077 == 0 for p in place.iterdir())


def test_last_used_is_noted_now_and_then_and_an_unreadable_file_locks_nobody_out(tmp_path, monkeypatch):
    phones = phone.Phones(tmp_path / "x.phone")
    phones.switch(True)
    token, who = phones.pair(phones.new_code()[0], None, 7)
    assert who["name"] == "iPhone" and who["model"] == ""
    now = [time.time() + 1000]
    monkeypatch.setattr(phone.time, "time", lambda: now[0])
    assert phones.check(token)["seen"] == int(now[0])
    written = phones.path.stat().st_mtime_ns
    now[0] += 5
    phones.check(token)
    assert phones.path.stat().st_mtime_ns == written
    phones.path.write_text("{ meio")
    assert phones.check(token) is not None and phones.on
    other = phone.Phones(tmp_path / "x.phone")
    assert other.check(token) is None and not other.on


def test_the_list_of_phones_does_not_grow_forever(tmp_path):
    phones = phone.Phones(tmp_path / "x.phone")
    for n in range(phone.MAX_PHONES + 5):
        token, _ = phones.pair(phones.new_code()[0], f"Telefone {n}", "")
    assert len(phones.listed()) == phone.MAX_PHONES and phones.check(token)


def test_two_phones_with_one_code_at_the_same_time(tmp_path):
    phones = phone.Phones(tmp_path / "x.phone")
    code, _ = phones.new_code()
    got, lock = [], threading.Barrier(8)

    def one():
        lock.wait()
        try:
            got.append(phones.pair(code, "a", "b"))
        except phone.PairError:
            pass

    threads = [threading.Thread(target=one) for _ in range(8)]
    [x.start() for x in threads]
    [x.join() for x in threads]
    assert len(got) == 1 == len(phones.listed())


def test_a_port_in_use_is_said_on_the_card(base, door, monkeypatch):
    with socket.create_server(("", 0)) as taken:
        monkeypatch.setattr(phone, "PORT", taken.getsockname()[1])
        monkeypatch.setattr(phone, "_ALL", {})
        out = call(base, "/api/phone", {"on": True})[1]
    assert (out["on"], out["open"], out["error"]) == (True, False, "port")


def test_the_demonstration_lets_no_phone_in(base, door, monkeypatch):
    opened(base)
    monkeypatch.setattr(demo_mode, "active", lambda: True)
    door.sync()
    assert door.server is None
    for path, body in (("/api/phone", {"on": True}), ("/api/phone/code", {}), ("/api/phone/remove", {"id": "a"})):
        status, out = call(base, path, body)
        assert status == 400 and out["code"] == "demo_mode"


def test_a_test_or_a_job_never_opens_the_door(base, door):
    door.stop()
    out = call(base, "/api/phone", {"on": True})[1]
    assert out["on"] is True and out["open"] is False and door.server is None


def test_addresses_are_private_and_the_link_reads_back():
    for entry in phone.addresses(8768):
        host, port = entry.rsplit(":", 1)
        assert port == "8768" and (host.endswith(".local") or phone.private(host))
    text = phone.link(["192.168.1.20:8768", "ana-mac.local:8768"], "f" * 43, "c-_1")
    q = parse_qs(urlsplit(text).query)
    assert q == {"v": ["1"], "a": ["192.168.1.20:8768,ana-mac.local:8768"], "f": ["f" * 43], "c": ["c-_1"]}
