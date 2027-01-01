"""Remote Ollama on the user's private network (`contacts.ollama`, `contacts.intake`, `outbound_log`).

Every test simulates DNS (`socket.getaddrinfo`) and HTTP (`ollama._open`); no real network lookup,
no GPU, and no real Ollama process is ever touched.
"""

from __future__ import annotations

import io
import json
import math
import socket
import sqlite3
import subprocess
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from contacts import (
    accents_ai,
    campaigns,
    circles,
    classify,
    db,
    embed,
    evaluate,
    intake,
    memoria,
    ollama,
    orgs,
    paths,
    pipeline,
    relations,
    settings,
    story,
    tags,
    topics,
)
from contacts.web import desktop_api, updates_api


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _addrinfo(*ips: str) -> list[tuple]:
    out = []
    for ip in ips:
        fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
        out.append((fam, socket.SOCK_STREAM, 6, "", (ip, 0)))
    return out


@pytest.fixture(autouse=True)
def _isolate_ollama_host(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    db_path = tmp_path / "contacts.db"
    mem_path = tmp_path / "contacts.memoria.db"
    monkeypatch.setattr(paths, "CONFIG", cfg)
    monkeypatch.setenv("CONTACTS_CONFIG", str(cfg))
    monkeypatch.setenv("CONTACTS_DB", str(db_path))
    monkeypatch.setenv("CONTACTS_MEMORIA_DB", str(mem_path))
    monkeypatch.setattr(db, "DB", db_path)
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.setattr(desktop_api, "SHELL", None)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port: (_ for _ in ()).throw(AssertionError(f"unexpected real DNS lookup for {host}")),
    )
    monkeypatch.setattr(
        ollama,
        "_open",
        lambda req, timeout=0: (_ for _ in ()).throw(AssertionError(f"unexpected real HTTP call to {req}")),
    )
    settings.reset_cache()
    ollama.reset_cache()
    yield
    settings.reset_cache()
    ollama.reset_cache()


# ---------------------------------------------------------------- 1. env_host


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("meu-servidor", "http://meu-servidor:11434"),
        ("meu-servidor:11434", "http://meu-servidor:11434"),
        ("meu-servidor:8080", "http://meu-servidor:8080"),
        ("http://meu-servidor", "http://meu-servidor:11434"),
        ("http://meu-servidor:11434/", "http://meu-servidor:11434"),
        ("  100.64.10.20  ", "http://100.64.10.20:11434"),
        ("100.64.10.20:11435", "http://100.64.10.20:11435"),
        ("fd7a:115c:a1e0::5", "http://[fd7a:115c:a1e0::5]:11434"),
        ("[fd7a:115c:a1e0::5]:11434", "http://[fd7a:115c:a1e0::5]:11434"),
    ],
)
def test_env_host_normalizes_remote_forms_without_dns(monkeypatch, raw, expected):
    monkeypatch.setenv("OLLAMA_HOST", raw)
    assert ollama.env_host() == expected
    # Environment alone never switches active base() away from LOCAL.
    assert ollama.base() == ollama.LOCAL and ollama.is_remote() is False


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "0.0.0.0",
        "0.0.0.0:11434",
        "http://0.0.0.0:11434",
        ":11434",
        "[::]",
        "[::]:11434",
        "::",
        "127.0.0.1",
        "127.0.0.1:11434",
        "http://127.0.0.1:11434/",
        "localhost",
        "localhost:11434",
        "::1",
        "[::1]:11434",
        "lixo com espaco",
    ],
)
def test_env_host_treats_empty_bind_all_and_local_as_this_computer(monkeypatch, raw):
    monkeypatch.setenv("OLLAMA_HOST", raw)
    assert ollama.env_host() is None


def test_env_host_reads_launchctl_on_macos_and_caches_once(monkeypatch):
    monkeypatch.setattr(ollama.sys, "platform", "darwin")
    calls: list[list[str]] = []

    def fake_run(cmd, **_kw):
        calls.append(list(cmd))
        assert cmd == ["launchctl", "getenv", "OLLAMA_HOST"]
        return SimpleNamespace(returncode=0, stdout="mac-mini.exemplo.ts.net:11434\n")

    monkeypatch.setattr(ollama.subprocess, "run", fake_run)
    assert ollama.env_host() == "http://mac-mini.exemplo.ts.net:11434"
    assert ollama.env_host() == "http://mac-mini.exemplo.ts.net:11434"
    assert len(calls) == 1  # cached in memory for the whole process execution

    # Direct os.environ wins over launchctl without running subprocess.
    ollama.reset_cache()
    calls.clear()
    monkeypatch.setenv("OLLAMA_HOST", "0.0.0.0")
    assert ollama.env_host() is None
    assert calls == []


def test_env_host_reads_login_shell_with_garbage_and_timeout_only_in_desktop_app(monkeypatch):
    monkeypatch.setattr(ollama.sys, "platform", "linux")
    monkeypatch.setenv("SHELL", "/bin/zsh")

    # Outside desktop app (`desktop_api.SHELL is None`): never spawns login shell.
    ran: list[list[str]] = []
    monkeypatch.setattr(ollama.subprocess, "run", lambda cmd, **_kw: ran.append(cmd))
    assert ollama.env_host() is None and ran == []

    # Inside desktop app: extracts between markers even with terminal title echo + noisy greeting.
    ollama.reset_cache()
    monkeypatch.setattr(desktop_api, "SHELL", object())

    def noisy_shell(cmd, **kw):
        ran.append(list(cmd))
        assert cmd[:3] == ["/bin/zsh", "-l", "-i"]
        assert kw.get("stdin") == subprocess.DEVNULL and kw.get("timeout") == 4
        noisy = (
            "\x1b]2;printf '__S__%s__E__' \"$OLLAMA_HOST\"\x07"
            "Bem-vindo ao shell!\n"
            "__S__100.64.99.8:11434__E__"
            "\nPrompt final > "
        )
        return SimpleNamespace(returncode=0, stdout=noisy)

    monkeypatch.setattr(ollama.subprocess, "run", noisy_shell)
    assert ollama.env_host() == "http://100.64.99.8:11434"
    assert ollama.env_host() == "http://100.64.99.8:11434"
    assert len(ran) == 1

    # Shell that hangs / times out -> ignored silently -> None.
    ollama.reset_cache()

    def slow_shell(cmd, **_kw):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=4)

    monkeypatch.setattr(ollama.subprocess, "run", slow_shell)
    assert ollama.env_host() is None


# ---------------------------------------------------------------- 2. check_private & settings


@pytest.mark.parametrize(
    "host, resolved_ips",
    [
        ("http://10.0.0.8:11434", ("10.0.0.8",)),
        ("http://172.20.1.3:11434", ("172.20.1.3",)),
        ("http://192.168.15.4:11434", ("192.168.15.4",)),
        ("http://100.64.42.7:11434", ("100.64.42.7",)),       # Tailscale CGNAT 100.64/10
        ("http://127.0.0.1:11434", ("127.0.0.1",)),
        ("http://169.254.10.2:11434", ("169.254.10.2",)),     # link-local
        ("http://[::1]:11434", ("::1",)),
        ("http://[fd12:3456::9]:11434", ("fd12:3456::9",)),   # ULA fc00::/7
        ("http://[fe80::1]:11434", ("fe80::1%eth0",)),        # IPv6 link-local with zone
        ("http://meu-mac.exemplo.ts.net:11434", ("100.90.1.2", "fd7a:115c:a1e0::2")),
    ],
)
def test_check_private_accepts_private_ranges_and_caches_resolution(monkeypatch, host, resolved_ips):
    lookups = []

    def fake_dns(name, port):
        lookups.append((name, port))
        return _addrinfo(*resolved_ips)

    monkeypatch.setattr(socket, "getaddrinfo", fake_dns)
    ollama.check_private(host)
    ollama.check_private(host)
    assert len(lookups) == 1  # resolved once per execution


@pytest.mark.parametrize(
    "bad_host, dns_behavior, want_code",
    [
        ("http://93.184.216.34:11434", ("93.184.216.34",), "public_host"),
        ("http://[2001:4860:4860::8888]:11434", ("2001:4860:4860::8888",), "public_host"),
        ("http://[::ffff:8.8.8.8]:11434", ("::ffff:8.8.8.8",), "public_host"),
        ("http://misto.exemplo:11434", ("10.0.0.2", "93.184.216.34"), "public_host"),
        ("http://nao-existe.lan:11434", socket.gaierror("not found"), "unresolvable_host"),
        ("https://10.0.0.2:11434", ("10.0.0.2",), "invalid_scheme"),
        ("ftp://10.0.0.2:11434", ("10.0.0.2",), "invalid_scheme"),
        ("http://0.0.0.0:11434", ("0.0.0.0",), "invalid_host"),
        ("http://user:pass@10.0.0.2:11434", ("10.0.0.2",), "invalid_host"),
        ("http://10.0.0.2:11434/caminho", ("10.0.0.2",), "invalid_host"),
    ],
)
def test_check_private_refuses_public_unresolvable_and_non_http(monkeypatch, bad_host, dns_behavior, want_code):
    def fake_dns(_name, _port):
        if isinstance(dns_behavior, Exception):
            raise dns_behavior
        return _addrinfo(*dns_behavior)

    monkeypatch.setattr(socket, "getaddrinfo", fake_dns)
    with pytest.raises(ollama.HostError) as exc:
        ollama.check_private(bad_host)
    assert isinstance(exc.value, ValueError)
    assert exc.value.code == want_code
    with pytest.raises(ValueError):
        settings.validate("ollama_host", bad_host)


def test_at_proxy_bypass_and_cloud_refusal_with_remote(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda _h, _p: _addrinfo("100.64.5.6"))

    # Default local: at() returns exact input URL; no DNS lookup happens.
    assert ollama.at("http://127.0.0.1:11434/api/chat") == "http://127.0.0.1:11434/api/chat"
    assert ollama.at("http://127.0.0.1:19999/api/chat") == "http://127.0.0.1:19999/api/chat"

    # Saved private host: normalized and rewritten at call time.
    settings.save({"ollama_host": "meu-servidor.ts.net"})
    assert settings.get("ollama_host") == "http://meu-servidor.ts.net:11434"
    assert ollama.base() == "http://meu-servidor.ts.net:11434"
    assert ollama.at("http://127.0.0.1:11434/api/chat") == "http://meu-servidor.ts.net:11434/api/chat"
    assert ollama.at("http://127.0.0.1:19999/api/chat") == "http://127.0.0.1:19999/api/chat"

    # `:cloud` models stay refused even when a remote private host is active.
    with pytest.raises(SystemExit):
        ollama.check_local("qwen3:cloud")
    with pytest.raises(ValueError):
        settings.validate("story_reader_model", "gemma4:26b-cloud")
    with pytest.raises(intake.IntakeError) as pull_exc:
        intake.validate_pull_model("gemma4:cloud")
    assert pull_exc.value.code == "cloud_model"

    # Dedicated no-proxy opener ignores system HTTP_PROXY.
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    assert not any(isinstance(h, urllib.request.ProxyHandler) for h in ollama._NO_PROXY_OPENER.handlers)


# ---------------------------------------------------------------- 3. Every Ollama caller obeys base()


def test_every_ollama_caller_routes_to_remote_only_after_acceptance(monkeypatch):
    seen_urls: list[str] = []

    def fake_open(req, timeout=0):
        url = req if isinstance(req, str) else req.full_url
        seen_urls.append(url)
        if url.endswith("/api/tags"):
            return _Resp(json.dumps({"models": [{"name": "nomic-embed-text:latest", "size": 100}]}).encode())
        if url.endswith("/api/ps"):
            return _Resp(json.dumps({"models": [{"model": tags.MODEL}]}).encode())
        if url.endswith("/api/generate") or url.endswith("/api/show"):
            return _Resp(b"{}")
        if url.endswith("/api/embed"):
            payload = json.loads(req.data)
            n = len(payload["input"])
            vecs = [[1.0] + [0.0] * (embed.DIM - 1) for _ in range(n)]
            return _Resp(json.dumps({"embeddings": vecs}).encode())
        if url.endswith("/api/pull"):
            lines = (
                b'{"status":"pulling manifest"}\n'
                b'{"status":"downloading","completed":1024,"total":2048}\n'
                b'{"status":"success"}\n'
            )
            return _Resp(lines)
        body = json.loads(req.data)
        if body.get("logprobs"):
            return _Resp(json.dumps({
                "message": {"role": "assistant", "content": "sim"},
                "logprobs": [{"token": "sim", "top_logprobs": [
                    {"token": "sim", "logprob": math.log(0.9)},
                    {"token": "não", "logprob": math.log(0.1)},
                ]}],
            }).encode())
        if "format" in body:
            return _Resp(json.dumps({
                "message": {
                    "content": json.dumps({
                        "principal": "amigo", "papeis": ["amigo"], "proximidade": 4,
                        "mensagem": "Oi Ana! Tudo bem? Segue o texto novo. Um abraco!",
                        "assunto": "Oi", "ok": True,
                    })
                }
            }).encode())
        return _Resp(json.dumps({"message": {"content": "1. lá"}}).encode())

    monkeypatch.setattr(ollama, "_open", fake_open)
    monkeypatch.setattr(ollama, "UNLOAD_WAIT", 1)       # the fake server never unloads a model

    def exercise_all() -> list[str]:
        seen_urls.clear()
        ollama.reset_cache()
        pipeline.missing_models()
        embed._embed(["texto inventado para vetor"])
        topics.chat("gemma-local:latest", [{"role": "user", "content": "oi"}])
        topics.embed_text("texto de consulta")
        evaluate.noul("gemma-local:latest", "trecho", "pergunta?")
        classify.ask("gemma-local:latest", "fatos")
        accents_ai.ask("gemma-local:latest", [("", f"l{accents_ai.LOST}", "")])
        campaigns._generate("gemma-local:latest", "sys", "prompt")
        memoria.ollama_embed(["clustering: oi"], embed.MODEL, 8)
        memoria.ollama_json("gemma-local:latest", [{"role": "user", "content": "oi"}], {"type": "object"})
        ollama.make_room("keep:latest")
        intake.ai_status()
        intake.pull_ollama_model(embed.MODEL)
        return list(seen_urls)

    # 1. With OLLAMA_HOST set in environment but NOT accepted: 100% of calls stay on 127.0.0.1:11434!
    monkeypatch.setenv("OLLAMA_HOST", "outro-computador.ts.net:11434")
    local_urls = exercise_all()
    assert len(local_urls) >= 13
    assert all(u.startswith("http://127.0.0.1:11434/") for u in local_urls), local_urls

    # 2. After accepting `ollama_host`: every single caller goes to the remote base (except `ai_status.local` probe).
    monkeypatch.setattr(socket, "getaddrinfo", lambda _h, _p: _addrinfo("100.64.7.8"))
    settings.save({"ollama_host": "http://outro-computador.ts.net:11434"})
    remote_urls = exercise_all()
    non_local_probe = [u for u in remote_urls if u != "http://127.0.0.1:11434/api/tags"]
    assert len(non_local_probe) >= 13
    assert all(u.startswith("http://outro-computador.ts.net:11434/") for u in non_local_probe), remote_urls
    # And `ai_status` probed local 127.0.0.1 once for its `local` field.
    assert remote_urls.count("http://127.0.0.1:11434/api/tags") == 1


# ---------------------------------------------------------------- 4. outbound_log


def test_outbound_log_records_one_row_per_step_when_remote_and_none_when_local(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda _h, _p: _addrinfo("100.64.8.9"))

    con = db.connect()
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, ts INTEGER, subject TEXT, body_new TEXT);
        CREATE TABLE IF NOT EXISTS message_flags (message_id INTEGER PRIMARY KEY, is_spam INTEGER, is_draft INTEGER,
                                                  from_me INTEGER, n_rcpt INTEGER, is_bulk INTEGER);
        CREATE TABLE IF NOT EXISTS chat_threads (id INTEGER PRIMARY KEY, is_group INTEGER);
        CREATE TABLE IF NOT EXISTS chat_messages (id INTEGER PRIMARY KEY, thread_id INTEGER, ts INTEGER, from_me INTEGER, text TEXT);
        INSERT INTO messages(id, ts, subject, body_new) VALUES
            (1, 1700000000, 'Assunto inventado', 'Mensagem inventada longa o bastante para gerar unidade.'),
            (2, 1700000100, 'Outro assunto', 'Segunda mensagem inventada longa o bastante para vetorizar.');
        INSERT INTO message_flags(message_id, is_spam, is_draft, from_me, n_rcpt, is_bulk) VALUES
            (1, 0, 0, 1, 1, 0), (2, 0, 0, 0, 1, 0);
        """
    )
    con.commit()
    con.close()

    observed_during_call: list[list[tuple]] = []

    def fake_open(req, timeout=0):
        c = db.connect()
        try:
            has = c.execute("SELECT 1 FROM sqlite_master WHERE name = 'outbound_log'").fetchone()
            rows = c.execute("SELECT provider, what, person_uid, status FROM outbound_log").fetchall() if has else []
            observed_during_call.append(rows)
        finally:
            c.close()
        payload = json.loads(req.data)
        n = len(payload.get("input", [1]))
        vecs = [[1.0] + [0.0] * (embed.DIM - 1) for _ in range(n)]
        return _Resp(json.dumps({"embeddings": vecs}).encode())

    monkeypatch.setattr(ollama, "_open", fake_open)
    monkeypatch.setattr(embed, "BATCH", 1)  # force 2 HTTP calls inside one `embed` step

    # 1. Local mode: zero rows in outbound_log!
    embed.embed()
    con = db.connect()
    has_tbl = con.execute("SELECT 1 FROM sqlite_master WHERE name = 'outbound_log'").fetchone()
    assert not has_tbl or con.execute("SELECT COUNT(*) FROM outbound_log").fetchone()[0] == 0
    con.execute("DELETE FROM units")
    con.commit()
    con.close()

    # 2. Remote mode: 2 HTTP batches inside 1 step -> committed BEFORE request, still ONLY 1 row total!
    observed_during_call.clear()
    settings.save({"ollama_host": "http://servidor-privado.lan:11434"})
    embed.embed()
    assert len(observed_during_call) == 2
    assert observed_during_call[0] == [("ollama", "embed (http://servidor-privado.lan:11434)", None, "enviando")]

    con = db.connect()
    rows = con.execute("SELECT provider, what, person_uid, status FROM outbound_log").fetchall()
    assert rows == [("ollama", "embed (http://servidor-privado.lan:11434)", None, "ok")]
    assert "Assunto" not in rows[0][1] and "Mensagem" not in rows[0][1]

    # Nested step via `updates_api.run_step` (e.g. `juiz` calling `cli.main(['judge'])`) still logs 1 row, not 2.
    monkeypatch.setattr(
        updates_api,
        "_main_base",
        lambda: True,
    )
    from contacts import cli as cli_mod

    monkeypatch.setattr(cli_mod, "_dispatch", lambda args, owners: ollama.logged_step("judge").__enter__() and None)

    with ollama.logged_step("juiz", con):
        with ollama.logged_step("judge", con):
            pass
    rows2 = con.execute("SELECT provider, what, status FROM outbound_log ORDER BY id").fetchall()
    con.close()
    assert len(rows2) == 2
    assert rows2[1] == ("ollama", "juiz (http://servidor-privado.lan:11434)", "ok")


# ---------------------------------------------------------------- 5. Model download (4b)


def test_content_sent_outside_any_step_is_still_logged_before_it_leaves(monkeypatch):
    """A caller nobody wrapped in `logged_step` must not be a way out without a record."""
    monkeypatch.setattr(socket, "getaddrinfo", lambda _h, _p: _addrinfo("100.64.8.9"))
    seen: list[tuple[str, int]] = []

    class Answer:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def read(self):
            return b"{}"

    def rows() -> list[tuple]:
        con = db.connect()
        try:
            if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'outbound_log'").fetchone():
                return []
            return con.execute("SELECT provider, what FROM outbound_log ORDER BY id").fetchall()
        finally:
            con.close()

    def fake_open(req, timeout=0):
        seen.append((req if isinstance(req, str) else req.full_url, len(rows())))
        return Answer()

    monkeypatch.setattr(ollama, "_open", fake_open)
    chat = lambda: urllib.request.Request(ollama.CHAT_URL, data=b'{"model": "m"}', method="POST")  # noqa: E731

    # This computer: nothing leaves, nothing is logged.
    ollama.urlopen(chat(), timeout=5)
    assert seen == [("http://127.0.0.1:11434/api/chat", 0)] and rows() == []

    settings.save({"ollama_host": "http://meu-servidor:11434"})
    ollama.reset_cache()
    seen.clear()
    ollama.urlopen("http://127.0.0.1:11434/api/tags", timeout=5)      # which models it has: not content
    assert seen == [("http://meu-servidor:11434/api/tags", 0)] and rows() == []
    ollama.urlopen(chat(), timeout=5)
    ollama.urlopen(chat(), timeout=5)
    # The line was there before the first request left, and the second request added none.
    assert seen[1:] == [("http://meu-servidor:11434/api/chat", 1), ("http://meu-servidor:11434/api/chat", 1)]
    logged = rows()
    assert len(logged) == 1 and logged[0][0] == "ollama" and "meu-servidor:11434" in logged[0][1]
    assert "{" not in logged[0][1]                                    # the machine and the kind, never content

    # Inside a step the step's own line is the record: no second one.
    with ollama.logged_step("temas"):
        ollama.urlopen(chat(), timeout=5)
    assert [what.split(" (")[0] for _provider, what in rows()] == ["chamada avulsa", "temas"]

    # A step's worker thread does not see the step's context: it still adds no line of its own,
    # and a step that waits for real use ("lazy") gets its line before the request leaves.
    from concurrent.futures import ThreadPoolExecutor

    seen.clear()
    with ollama.logged_step("historias", lazy=True):
        assert len(rows()) == 2                                       # nothing used yet, nothing logged
        with ThreadPoolExecutor(1) as pool:
            pool.submit(ollama.urlopen, chat(), 5).result()
    assert seen == [("http://meu-servidor:11434/api/chat", 3)]
    assert [what.split(" (")[0] for _provider, what in rows()] == ["chamada avulsa", "temas", "historias"]


def test_the_mac_app_says_why_it_reaches_the_local_network():
    """macOS asks the person before an app talks to the local network; the build gives it the reason."""
    from pathlib import Path

    spec = (Path(__file__).resolve().parents[1] / "packaging" / "saudade.spec").read_text(encoding="utf-8")
    assert '"NSLocalNetworkUsageDescription"' in spec and "only when you" in spec


def test_pull_ollama_model_progress_errors_and_dropped_connections(monkeypatch):
    target_model = embed.MODEL
    events: list[tuple] = []

    # 1. Valid streaming download reports human-readable `Baixando ...` progress and finishes cleanly.
    stream_ok = (
        b'{"status":"pulling manifest"}\n'
        b'{"status":"pulling sha256","completed":52428800,"total":209715200}\n'
        b'{"status":"pulling sha256","completed":209715200,"total":209715200}\n'
        b'{"status":"verifying sha256 digest"}\n'
        b'{"status":"success"}\n'
    )
    monkeypatch.setattr(ollama, "_open", lambda _req, timeout=0: _Resp(stream_ok))
    res = intake.pull_ollama_model(target_model, on_progress=lambda d, tot, txt: events.append((d, tot, txt)))
    assert res == {"model": target_model, "host": ollama.LOCAL, "bytes": 209715200}
    assert any(d == 52428800 and tot == 209715200 and "Baixando" in txt and "MB" in txt for d, tot, txt in events)

    # 2. Mid-stream error line from Ollama -> `ollama_error` with Ollama's message.
    stream_err = (
        b'{"status":"pulling manifest"}\n'
        b'{"error":"pull model manifest: file does not exist"}\n'
    )
    monkeypatch.setattr(ollama, "_open", lambda _req, timeout=0: _Resp(stream_err))
    with pytest.raises(intake.IntakeError) as exc_err:
        intake.pull_ollama_model(target_model)
    assert exc_err.value.code == "ollama_error"
    assert "file does not exist" in str(exc_err.value)

    # 3. Disk-full message from Ollama -> `disk_full`.
    stream_disk = b'{"error":"write blob: no space left on device"}\n'
    monkeypatch.setattr(ollama, "_open", lambda _req, timeout=0: _Resp(stream_disk))
    with pytest.raises(intake.IntakeError) as exc_disk:
        intake.pull_ollama_model(target_model)
    assert exc_disk.value.code == "disk_full"

    # 4. Dropped connection mid-stream (both OS reset and abrupt EOF before completion) -> `ollama_unreachable`.
    class BrokenStream:
        def __init__(self):
            self.sent = False

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def readline(self):
            if not self.sent:
                self.sent = True
                return b'{"status":"downloading","completed":1000,"total":9000}\n'
            raise ConnectionResetError("connection reset by peer")

    monkeypatch.setattr(ollama, "_open", lambda _req, timeout=0: BrokenStream())
    with pytest.raises(intake.IntakeError) as exc_drop:
        intake.pull_ollama_model(target_model)
    assert exc_drop.value.code == "ollama_unreachable"
    assert "ConnectionResetError" in str(exc_drop.value)

    monkeypatch.setattr(
        ollama,
        "_open",
        lambda _req, timeout=0: _Resp(b'{"status":"downloading","completed":1000,"total":9000}\n'),
    )
    with pytest.raises(intake.IntakeError) as exc_eof:
        intake.pull_ollama_model(target_model)
    assert exc_eof.value.code == "ollama_unreachable"

    # 5. Model outside Saudade's list is refused.
    with pytest.raises(intake.IntakeError) as exc_unk:
        intake.validate_pull_model("modelo-desconhecido:7b")
    assert exc_unk.value.code == "unknown_model"


# ---------------------------------------------------------------- no real Ollama in a test run


def test_a_run_marked_so_never_leaves_for_a_real_ollama(monkeypatch):
    """The suite sets CONTACTS_NO_REAL_OLLAMA: a request nobody stood in for, to an Ollama on
    its standard port, is refused before the network; a stand-in and another port are let be."""
    import os

    left = []

    def real_network(target, timeout=0):
        left.append(target if isinstance(target, str) else target.full_url)
        return "answered"

    # The program's own way out, untouched by any test (the same object in both places).
    monkeypatch.setattr(ollama, "_DEFAULT_OPEN", real_network)
    monkeypatch.setattr(ollama, "_open", real_network)
    assert os.environ.get(ollama.NO_REAL_ENV) == "1"      # tests/conftest.py turns it on for every test

    for url in (f"{ollama.LOCAL}/api/tags", ollama.CHAT_URL, "http://localhost:11434/api/ps"):
        with pytest.raises(urllib.error.URLError):
            ollama.urlopen(url, rewrite=False)
    assert left == []

    assert ollama.urlopen("http://127.0.0.1:45678/api/tags", rewrite=False) == "answered"   # a pretend server
    monkeypatch.setattr(ollama, "_open", lambda target, timeout=0: "stand-in")              # a test's stand-in
    assert ollama.urlopen(ollama.CHAT_URL, rewrite=False) == "stand-in"
    assert left == ["http://127.0.0.1:45678/api/tags"]

    monkeypatch.setattr(ollama, "_open", real_network)
    monkeypatch.delenv(ollama.NO_REAL_ENV)                # a person's own run: nothing is refused
    assert ollama.urlopen(f"{ollama.LOCAL}/api/tags", rewrite=False) == "answered"
