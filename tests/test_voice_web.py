"""Tests for background voice transcription routes (`web/voice_api.py`) and opt-in anonymous
Whisper model downloads (`voice_models.py`).

Zero network access: external sockets are blocked, the transcription engine is a synthetic double,
and Hugging Face Hub responses are served from an in-memory transport double.
"""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time
import types
from types import SimpleNamespace
import wave

import pytest

from contacts import db, demo_mode, enrich, memoria, paths, settings, voice, voice_engine, voice_models
from contacts.web import data as web_data, server, voice_api

_HF_ENV_VARS = (
    "HF_HOME",
    "HF_HUB_CACHE",
    "HUGGINGFACE_HUB_CACHE",
    "HF_HUB_OFFLINE",
    "HF_HUB_DISABLE_TELEMETRY",
    "HF_HUB_DISABLE_IMPLICIT_TOKEN",
    "HF_TOKEN",
    "HUGGING_FACE_HUB_TOKEN",
)


@pytest.fixture(autouse=True)
def protect_hf_env(monkeypatch):
    """Ensure direct `os.environ[...]` mutations inside `voice_engine`/`voice_models` never leak across tests."""
    for var in _HF_ENV_VARS:
        if var in os.environ:
            monkeypatch.setenv(var, os.environ[var])
        else:
            monkeypatch.setenv(var, "")
            monkeypatch.delenv(var)


def _wav_bytes(tag: int = 1, duration_ms: int = 120, rate: int = 8000) -> bytes:
    buf = io.BytesIO()
    n_frames = max(1, int(rate * duration_ms / 1000))
    sample = int(16 + (tag % 30000)).to_bytes(2, "little", signed=True)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(sample * n_frames)
    return buf.getvalue()


@pytest.fixture(autouse=True)
def block_external_network(monkeypatch):
    """Forbid any non-loopback network connection in every test of this module."""
    real_connect = socket.socket.connect

    def guarded_connect(self, address):
        host = address[0] if isinstance(address, tuple) and address else ""
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"forbidden external network connection to {address!r}")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)


@pytest.fixture()
def env_with_server(tmp_path, monkeypatch):
    orig_root, orig_real, orig_demo = paths.ROOT, paths.REAL_ROOT, paths.DEMO_MODE
    snap_attrs = {k: getattr(paths, k) for k in (
        "ROOT", "REAL_ROOT", "DEMO_MODE", "DEMO_DIR", "DATA", "SOURCES", "TAKEOUT", "MBOX", "DB", "DEMO_DB", "CONFIG",
    )}
    snap_db = (db.DATA, db.DB, db.SOURCES)
    for var in (
        "CONTACTS_ROOT", "CONTACTS_REAL_ROOT", "CONTACTS_DEMO",
        "CONTACTS_DB", "CONTACTS_CONFIG", "CONTACTS_MEMORIA_DB",
    ):
        if var in os.environ:
            monkeypatch.setenv(var, os.environ[var])
        else:
            monkeypatch.setenv(var, "")
            monkeypatch.delenv(var)
    for var in _HF_ENV_VARS:
        monkeypatch.delenv(var, raising=False)

    root = tmp_path / "home"
    hf_home = tmp_path / "hf_home"
    (root / "data").mkdir(parents=True)
    (root / "sources").mkdir(parents=True)
    hf_home.mkdir(parents=True)
    monkeypatch.setenv("HF_HOME", str(hf_home))
    paths.activate_root(root, demo=False)
    settings._PATH_CACHE.clear()
    settings.reset_cache()
    voice_api._LAST_JOB_BY_DB.clear()
    voice_api._AUTO_JOBS_BY_DB.clear()
    voice_api.invalidate_status_cache(include_disk=True)

    srv = server.make_server(0)
    port = srv.server_address[1]
    assert port not in (8765, 8766, 8767)
    t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
    t_srv.start()

    def api_call(method: str, path: str, body: dict | None = None, *, lang: str | None = None) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            headers = {
                "Host": f"127.0.0.1:{port}",
                "X-Contatos-Key": srv.key,
                "Origin": f"http://127.0.0.1:{port}",
            }
            if lang:
                headers["X-Contatos-Lang"] = lang
            payload = None
            if method == "POST":
                headers["Content-Type"] = "application/json"
                payload = json.dumps(body if body is not None else {}).encode("utf-8")
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, json.loads(raw.decode("utf-8") or "{}")
        finally:
            conn.close()

    try:
        yield root, hf_home, srv, api_call
    finally:
        # Wait for any background job to finish before closing server or cleaning tmp_path (Windows safety).
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and (
            server.JOBS.running() is not None or server.VOICE_JOBS.running() is not None
        ):
            time.sleep(0.05)
        srv.shutdown()
        srv.server_close()
        paths.activate_root(orig_root, demo=orig_demo, real_root=orig_real)
        for k, v in snap_attrs.items():
            setattr(paths, k, v)
        db.DATA, db.DB, db.SOURCES = snap_db
        settings._PATH_CACHE.clear()
        settings.reset_cache()


def _seed_voice_archive(clips: list[tuple[bytes, int | None]], *, without_file: int = 1) -> list[str]:
    """Populate `chat_threads`, `chat_messages`, and `chat_media` with synthetic voice clips."""
    con = db.connect()
    shas: list[str] = []
    try:
        have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "cards" not in have:
            db.ddl(con, db.CARD_SCHEMA + db.PEOPLE_SCHEMA)
            con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (1, 'me', 'Dono Exemplo', 1, 'pessoa')")
            con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (2, 'u-ana', 'Ana Exemplo', 0, 'pessoa')")
            iid = db.identity_id(con, "phone", "+5511911112222")
            con.execute("INSERT INTO person_identities VALUES (2, ?)", (iid,))
            tid = con.execute(
                "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', 'wa-1', 'Ana Exemplo', 0)"
            ).lastrowid
            con.execute("INSERT INTO chat_members VALUES (?, ?)", (tid, iid))
        else:
            iid = db.identity_id(con, "phone", "+5511911112222")
            tid = con.execute("SELECT id FROM chat_threads LIMIT 1").fetchone()[0]

        rows: list[tuple] = []
        base_ts = 1740000000
        for idx, (raw, secs) in enumerate(clips, start=1):
            sha, size = voice.store(raw, "wav")
            shas.append(sha)
            rows.append((
                tid,
                base_ts + idx * 60,
                iid,
                0,
                "voice",
                None,
                1,
                0,
                (sha, "wav", "audio/wav", size, secs),
            ))
        for k in range(without_file):
            rows.append((
                tid,
                base_ts + (len(clips) + k + 1) * 60,
                None,
                1,
                "voice",
                None,
                1,
                0,
                (None, None, None, None, 20),
            ))
        voice.insert_chat_messages_with_media(con, rows)
        con.commit()
    finally:
        con.close()
    return shas


def _wait_voice_idle(api_call, timeout_s: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout_s
    last = {}
    while time.monotonic() < deadline:
        st, payload = api_call("GET", "/api/voice/status")
        assert st == 200
        last = payload
        job = payload.get("job")
        if not job or job["status"] not in ("running", "stopping"):
            return payload
        time.sleep(0.04)
    raise AssertionError(f"voice job did not finish in time: {last!r}")


def test_voice_status_returns_codes_and_numbers_only_and_pending_hours_when_known(
    env_with_server, monkeypatch
):
    _root, _hf_home, _srv, api_call = env_with_server

    # 1. No engine installed: status reports `why == "no_engine"`, identical in PT and EN (no translated prose!).
    class MissingEngine:
        def status(self, req=None):
            return {"engine": "faster-whisper", "model": req, "ok": False, "why": "no_engine"}

        def installed_models(self):
            return []

    monkeypatch.setattr(voice_api, "_ENGINE", MissingEngine())
    # First seed clips WITHOUT known durations -> `pending_hours` is None!
    _seed_voice_archive([(_wav_bytes(1), None), (_wav_bytes(2), None)], without_file=1)

    st_pt, body_pt = api_call("GET", "/api/voice/status", lang="pt")
    st_en, body_en = api_call("GET", "/api/voice/status", lang="en")
    assert st_pt == 200 and st_en == 200
    assert body_pt == body_en  # zero translated text in `/api/voice/status`!
    assert body_pt["messages"] == 3
    assert body_pt["with_file"] == 2
    assert body_pt["without_file"] == 1
    assert body_pt["transcribed"] == 0
    assert body_pt["pending"] == 2
    assert body_pt["pending_seconds"] is None
    assert body_pt["pending_hours"] is None
    assert body_pt["engine"] == {
        "name": "faster-whisper",
        "ok": False,
        "why": "no_engine",
        "installed_models": [],
        "configured_model": "auto",
        "active_model": None,
    }

    # Refuses starting transcription when engine or model is missing, with exact error code.
    code_no_eng, err_no_eng = api_call("POST", "/api/voice/transcribe")
    assert code_no_eng == 400 and err_no_eng["code"] == "no_engine"

    # 2. Engine present, no model installed -> `why == "no_model"`
    class NoModelEngine:
        def status(self, req=None):
            return {"engine": "faster-whisper", "model": req, "ok": False, "why": "no_model"}

        def installed_models(self):
            return []

    monkeypatch.setattr(voice_api, "_ENGINE", NoModelEngine())
    _, body_nm = api_call("GET", "/api/voice/status")
    assert body_nm["engine"]["why"] == "no_model"
    code_no_mod, err_no_mod = api_call("POST", "/api/voice/transcribe")
    assert code_no_mod == 400 and err_no_mod["code"] == "no_model"

    # 3. Add known duration on one pending clip -> `pending_hours` becomes known!
    con = db.connect()
    try:
        con.execute("UPDATE chat_media SET seconds = 1800 WHERE sha256 IS NOT NULL")
        con.commit()
    finally:
        con.close()
    _, body_hrs = api_call("GET", "/api/voice/status")
    assert body_hrs["pending_seconds"] == 3600
    assert body_hrs["pending_hours"] == 1.0
    assert body_hrs["pending_known_files"] == 2


def test_transcribe_one_at_a_time_stop_preserves_progress_refreshes_ask_and_resumes_cleanly(
    env_with_server, monkeypatch
):
    _root, _hf_home, _srv, api_call = env_with_server
    shas = _seed_voice_archive([
        (_wav_bytes(10), 30),
        (_wav_bytes(11), 45),
        (_wav_bytes(12), 60),
    ], without_file=0)

    # Create Ask's word index beforehand so `memoria.refresh` updates passages with new transcripts!
    con = db.connect()
    try:
        memoria.index(con=con, quiet=True)
    finally:
        con.close()

    first_done = threading.Event()
    release_second = threading.Event()
    logged_lines: list[str] = []
    monkeypatch.setattr(web_data, "log", lambda msg: logged_lines.append(str(msg)))

    class ControlledEngine:
        name = "fake-fw"
        model = "small"
        models = ["small", "tiny"]

        def __init__(self):
            self.calls: list[str] = []

        def transcribe(self, audio_path):
            p_str = str(audio_path)
            self.calls.append(p_str)
            if len(self.calls) == 1:
                return {"text": "segredo exclusivo de voz um", "language": "pt", "seconds": 30}
            first_done.set()
            release_second.wait(timeout=10)
            return {"text": f"fala transcrita numero {len(self.calls)}", "language": "pt", "seconds": 45}

        def close(self):
            pass

    eng = ControlledEngine()
    monkeypatch.setattr(voice_api, "_ENGINE", eng)

    # Start round 1
    st_start, started = api_call("POST", "/api/voice/transcribe")
    assert st_start == 200 and started["total"] == 3 and started["model"] == "small"

    # Wait until file 1 is committed and file 2 is in flight
    assert first_done.wait(timeout=10)

    # Starting a second transcription run concurrently is refused (`code == "busy"`)
    st_busy, err_busy = api_call("POST", "/api/voice/transcribe")
    assert st_busy == 400 and err_busy["code"] == "busy"

    # Live status shows `running` with progress
    _, live = api_call("GET", "/api/voice/status")
    assert live["job"]["status"] == "running"
    assert live["job"]["total"] == 3
    assert live["job"]["done"] == 1

    # Request cooperative stop (`should_stop`) while file 2 is finishing; file 3 must NOT run!
    st_stop, stop_res = api_call("POST", "/api/voice/stop")
    assert st_stop == 200 and stop_res["stopping"] is True
    release_second.set()

    after_stop = _wait_voice_idle(api_call)
    assert after_stop["job"]["status"] == "stopped"
    assert after_stop["job"]["result"]["done"] == 2
    assert after_stop["job"]["result"]["pending"] == 1
    assert after_stop["job"]["result"]["stopped"] is True
    assert after_stop["job"]["result"]["refreshed_ask"] is True
    assert after_stop["transcribed"] == 2
    assert after_stop["pending"] == 1
    assert len(eng.calls) == 2

    # Ask (`memoria`) already contains the newly transcribed speech from the stopped round!
    mem_con = memoria.connect()
    try:
        hit = mem_con.execute(
            "SELECT COUNT(*) FROM passages_fts WHERE passages_fts MATCH '\"segredo\"'"
        ).fetchone()[0]
        assert hit >= 1
    finally:
        mem_con.close()

    # Never log transcript content!
    for line in logged_lines:
        assert "segredo" not in line.lower()
        assert "transcrita numero" not in line.lower()

    # Simulate closing/reopening the app (clearing in-memory job pointer) and continuing:
    # round 2 processes ONLY the 1 remaining file!
    voice_api._LAST_JOB_BY_DB.clear()
    st_resume, resumed = api_call("POST", "/api/voice/transcribe")
    assert st_resume == 200 and resumed["total"] == 1
    final_st = _wait_voice_idle(api_call)
    assert final_st["job"]["status"] == "done"
    assert final_st["transcribed"] == 3
    assert final_st["pending"] == 0
    assert len(eng.calls) == 3
    assert len(shas) == 3


def test_failed_files_retry_failed_and_engine_failing_status(env_with_server, monkeypatch):
    _root, _hf_home, _srv, api_call = env_with_server
    shas = _seed_voice_archive([(_wav_bytes(i), 15) for i in range(1, 10)], without_file=0)

    # 1. One bad file fails; subsequent plain run skips it; `retry_failed=True` retries and succeeds!
    should_fail_first = True

    class FlakyOneEngine:
        name = "fake-fw"
        model = "small"

        def transcribe(self, audio_path):
            nonlocal should_fail_first
            if should_fail_first and shas[-1] in str(audio_path):
                raise RuntimeError("corrupt frame")
            return {"text": "audio recuperado", "language": "pt", "seconds": 15}

    monkeypatch.setattr(voice_api, "_ENGINE", FlakyOneEngine())
    st, _ = api_call("POST", "/api/voice/transcribe")
    assert st == 200
    done1 = _wait_voice_idle(api_call)
    assert done1["transcribed"] == 8
    assert done1["failed"] == 1
    assert done1["pending"] == 0

    # Plain run now has 0 pending (does not retry the failed file without `retry_failed=True`)
    should_fail_first = False
    _, started_plain = api_call("POST", "/api/voice/transcribe")
    assert started_plain["total"] == 0
    _wait_voice_idle(api_call)
    _, still_failed = api_call("GET", "/api/voice/status")
    assert still_failed["failed"] == 1

    # `retry_failed=True` retries the 1 failed file and clears `failed`!
    _, started_retry = api_call("POST", "/api/voice/transcribe", {"retry_failed": True})
    assert started_retry["total"] == 1
    done_retry = _wait_voice_idle(api_call)
    assert done_retry["transcribed"] == 9
    assert done_retry["failed"] == 0

    # 2. Broken engine (`FAIL_STREAK` failures + failing probe) reports `why == "engine_failing"` and leaves files pending!
    shas_more = _seed_voice_archive([(_wav_bytes(100 + i), 10) for i in range(voice.FAIL_STREAK + 1)], without_file=0)
    assert len(shas_more) == voice.FAIL_STREAK + 1

    class BrokenEngine:
        name = "fake-fw"
        model = "small"

        def transcribe(self, _audio_path):
            raise RuntimeError("engine crashed")

    monkeypatch.setattr(voice_api, "_ENGINE", BrokenEngine())
    st_b, _ = api_call("POST", "/api/voice/transcribe")
    assert st_b == 200
    broken_st = _wait_voice_idle(api_call)
    assert broken_st["job"]["status"] == "error"
    assert broken_st["job"]["why"] == "engine_failing"
    assert broken_st["job"]["result"]["why"] == "engine_failing"
    assert broken_st["failed"] == 0
    assert broken_st["pending"] == voice.FAIL_STREAK + 1


def test_hardware_recommendation_by_ram_and_cores():
    assert voice_models.recommend_model(ram_bytes=16 * 1024**3, cpu_cores=8) == {
        "ram_gb": 16.0, "cpu_cores": 8, "recommended": "large-v3-turbo", "reason": "strong_machine",
    }
    assert voice_models.recommend_model(ram_bytes=8 * 1024**3, cpu_cores=4) == {
        "ram_gb": 8.0, "cpu_cores": 4, "recommended": "small", "reason": "medium_machine",
    }
    assert voice_models.recommend_model(ram_bytes=4 * 1024**3, cpu_cores=2) == {
        "ram_gb": 4.0, "cpu_cores": 2, "recommended": "base", "reason": "modest_machine",
    }
    assert voice_models.recommend_model(ram_bytes=2 * 1024**3, cpu_cores=2) == {
        "ram_gb": 2.0, "cpu_cores": 2, "recommended": "tiny", "reason": "low_memory",
    }


def test_model_download_consent_outbound_log_anonymity_cancel_resume_and_hf_cache_compatibility(
    env_with_server, monkeypatch
):
    root, hf_home, srv, api_call = env_with_server

    # Plant secret HF tokens in env and `$HF_HOME/token` to PROVE `token=False` never sends them!
    secret_token = "hf_SuperSecretUserTokenDoNotSend999"
    monkeypatch.setenv("HF_TOKEN", secret_token)
    monkeypatch.setenv("HUGGING_FACE_HUB_TOKEN", secret_token)
    (hf_home / "token").write_text(secret_token, encoding="utf-8")
    settings.save({"me": ["secreto.dono@privado.example"]})

    commit_sha = "c" * 40
    cfg_bytes = b'{"architectures": ["WhisperForConditionalGeneration"]}'
    tok_bytes = b'{"version": "1.0"}'
    voc_bytes = b"ola\nmundo\n"
    # 3 chunks of 65536 bytes + tail so cancellation mid-stream leaves a real partial `.incomplete` blob!
    model_bin_bytes = (b"CT2-WEIGHTS-BLOCK-" * 12000)[: 65536 * 3 + 12345]
    model_bin_sha = hashlib.sha256(model_bin_bytes).hexdigest()

    repo_files = {
        "config.json": (_git_blob_sha1(cfg_bytes), cfg_bytes, None),
        "tokenizer.json": (_git_blob_sha1(tok_bytes), tok_bytes, None),
        "vocabulary.txt": (_git_blob_sha1(voc_bytes), voc_bytes, None),
        "model.bin": (model_bin_sha, model_bin_bytes, model_bin_sha),
    }
    tree_payload = [
        {
            "type": "file",
            "path": fname,
            "oid": ("b0" * 20) if lfs_sha else oid,
            "size": 130 if lfs_sha else len(raw),
            **({"lfs": {"oid": lfs_sha, "size": len(raw)}} if lfs_sha else {}),
        }
        for fname, (oid, raw, lfs_sha) in repo_files.items()
    ] + [
        # Ignored non-CTranslate2 file in repo: must not be downloaded
        {"type": "file", "path": "README.md", "oid": "f0" * 20, "size": 999},
    ]

    transport_calls: list[dict] = []
    outbound_rows_at_first_request: list[tuple] = []
    pause_after_first_model_chunk = threading.Event()
    allow_more_chunks = threading.Event()
    enable_pause = True

    class ControlledStream:
        def __init__(self, payload: bytes, *, slow_model: bool = False):
            self._buf = io.BytesIO(payload)
            self._slow = slow_model
            self._reads = 0
            self.closed = False

        def read(self, n: int = -1) -> bytes:
            data_chunk = self._buf.read(n)
            self._reads += 1
            if self._slow and enable_pause and self._reads == 1 and data_chunk:
                pause_after_first_model_chunk.set()
                allow_more_chunks.wait(timeout=10)
            return data_chunk

        def close(self) -> None:
            self.closed = True

    def fake_transport(method: str, url: str, headers: dict[str, str]) -> voice_models.StreamResponse:
        # 1. Prove `outbound_log` was ALREADY committed BEFORE the very first outbound request!
        if not transport_calls:
            check_con = db.connect()
            try:
                outbound_rows_at_first_request.extend(
                    check_con.execute(
                        "SELECT provider, what, person_uid, status FROM outbound_log"
                    ).fetchall()
                )
            finally:
                check_con.close()

        # 2. Prove request is 100% anonymous: no token, no cookie, no owner email, fixed HF host!
        assert url.startswith("https://huggingface.co/Systran/faster-whisper-tiny/") or (
            url == "https://huggingface.co/api/models/Systran/faster-whisper-tiny/tree/main"
        )
        lower_hdrs = {k.lower(): v for k, v in headers.items()}
        assert "authorization" not in lower_hdrs
        assert "cookie" not in lower_hdrs
        for hval in list(headers.values()) + [url]:
            assert secret_token not in hval
            assert "secreto.dono" not in hval
        assert os.environ.get("HF_HUB_DISABLE_TELEMETRY") == "1"

        transport_calls.append({"method": method, "url": url, "headers": dict(headers)})

        if url.endswith("/tree/main"):
            return voice_models.StreamResponse(
                status=200,
                headers={"x-repo-commit": commit_sha, "content-type": "application/json"},
                stream=ControlledStream(json.dumps(tree_payload).encode("utf-8")),
            )

        fname = url.rsplit("/", 1)[-1]
        _oid, full_bytes, _lfs = repo_files[fname]
        range_hdr = lower_hdrs.get("range")
        if range_hdr:
            assert range_hdr.startswith("bytes=") and range_hdr.endswith("-")
            offset = int(range_hdr[6:-1])
            sliced = full_bytes[offset:]
            return voice_models.StreamResponse(
                status=206,
                headers={"content-length": str(len(sliced)), "content-range": f"bytes {offset}-{len(full_bytes)-1}/{len(full_bytes)}"},
                stream=ControlledStream(sliced, slow_model=(fname == "model.bin")),
            )
        return voice_models.StreamResponse(
            status=200,
            headers={"content-length": str(len(full_bytes))},
            stream=ControlledStream(full_bytes, slow_model=(fname == "model.bin")),
        )

    monkeypatch.setattr(voice_models, "_TRANSPORT", fake_transport)

    # Install a synthetic `faster_whisper` module that resolves standard HF Hub `models--<org>--<repo>`
    # snapshots from `cache_dir` offline, so this test works identically with or without the `voice` extra.
    def fake_fw_download_model(name: str, *, local_files_only: bool = False, cache_dir: str | None = None):
        assert local_files_only is True
        spec = voice_models.MODEL_BY_NAME.get(name)
        if spec is None:
            raise FileNotFoundError(name)
        repo_dir = voice_models.repo_cache_folder(spec["repo"], cache_dir=cache_dir)
        ref_main = repo_dir / "refs" / "main"
        if not ref_main.is_file():
            raise FileNotFoundError(str(ref_main))
        commit = ref_main.read_text(encoding="utf-8").strip()
        snap = repo_dir / "snapshots" / commit
        if not snap.is_dir():
            raise FileNotFoundError(str(snap))
        return str(snap)

    fake_fw = types.ModuleType("faster_whisper")
    fake_fw.WhisperModel = lambda *a, **kw: None
    fake_fw.utils = SimpleNamespace(download_model=fake_fw_download_model)
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_fw)
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", fake_fw.utils)

    # --- A. Without explicit consent (`accept: True`), NOTHING leaves and NOTHING is logged! ---
    for bad_body in (
        {"model": "tiny"},
        {"model": "tiny", "accept": False},
        {"model": "tiny", "accept": "true"},
        {"model": "tiny", "accept": 1},
    ):
        st_code, err = api_call("POST", "/api/voice/models/download", bad_body)
        assert st_code == 400 and err["code"] == "consent_required"
    assert transport_calls == []
    con = db.connect()
    try:
        has_ob = con.execute("SELECT 1 FROM sqlite_master WHERE name = 'outbound_log'").fetchone()
        if has_ob:
            assert con.execute("SELECT COUNT(*) FROM outbound_log").fetchone()[0] == 0
    finally:
        con.close()

    # Unknown model or arbitrary repo ID injected from client -> refused before any log or request!
    for bad_model in ("evil/custom-repo", "https://evil.example/m.bin", "whisper:cloud", ""):
        st_code, err = api_call("POST", "/api/voice/models/download", {"model": bad_model, "accept": True})
        assert st_code == 400 and err["code"] == "invalid_model"
    assert transport_calls == []

    # --- B. Demo mode refuses downloading before any log or request! ---
    demo_dir = root / "demo"
    (demo_dir / "data").mkdir(parents=True)
    (demo_dir / "sources").mkdir(parents=True)
    paths.activate_root(demo_dir, demo=True, real_root=root)
    srv.demo_mode = True
    try:
        assert demo_mode.active() is True
        _, st_demo = api_call("GET", "/api/voice/status")
        assert st_demo["download"]["available"] is False
        st_dl_demo, err_demo = api_call("POST", "/api/voice/models/download", {"model": "tiny", "accept": True})
        assert st_dl_demo == 400 and err_demo["code"] == "demo_mode"
        assert transport_calls == []
    finally:
        paths.activate_root(root, demo=False)
        srv.demo_mode = False

    # --- C. Start download with `accept: True`, cancel mid-way, verify partial download is NOT ready! ---
    st_dl1, dl1 = api_call("POST", "/api/voice/models/download", {"model": "tiny", "accept": True})
    assert st_dl1 == 200 and dl1["model"] == "tiny"
    assert pause_after_first_model_chunk.wait(timeout=10)

    # `outbound_log` was already written with status='enviando' and person_uid=None BEFORE first HTTP call!
    assert outbound_rows_at_first_request == [
        ("whisper_model", "modelo Whisper tiny (huggingface.co/Systran/faster-whisper-tiny)", None, "enviando")
    ]

    # Cancel the download!
    st_cancel, cancel_res = api_call("POST", "/api/voice/models/cancel")
    assert st_cancel == 200 and cancel_res["cancelling"] is True
    allow_more_chunks.set()

    after_cancel = _wait_voice_idle(api_call)
    assert after_cancel["job"]["status"] == "stopped"
    assert after_cancel["job"]["why"] == "cancelled"

    # Partial `.incomplete` bytes exist in standard `$HF_HOME/hub`, and the model is NOT treated as installed!
    tiny_entry = next(m for m in after_cancel["download"]["models"] if m["name"] == "tiny")
    assert tiny_entry["installed"] is False
    assert tiny_entry["partial_bytes"] == 65536
    assert voice_engine.status("tiny")["ok"] is False
    assert voice_engine.status("tiny")["why"] == "no_model"
    assert "tiny" not in voice_engine.installed_models()

    # `outbound_log` status was updated to 'cancelado'
    con = db.connect()
    try:
        rows_log = con.execute("SELECT provider, person_uid, status FROM outbound_log ORDER BY id").fetchall()
        assert rows_log == [("whisper_model", None, "cancelado")]
    finally:
        con.close()

    # --- D. Resume the interrupted download: sends `Range: bytes=65536-` and completes in standard HF cache! ---
    enable_pause = False
    transport_calls.clear()
    st_dl2, _ = api_call("POST", "/api/voice/models/download", {"model": "tiny", "accept": True})
    assert st_dl2 == 200
    after_done = _wait_voice_idle(api_call)
    assert after_done["job"]["status"] == "done"
    assert after_done["job"]["why"] == "ok"

    # Only `tree/main` and `model.bin` (with `Range: bytes=65536-`) needed to be fetched on resume!
    model_bin_reqs = [c for c in transport_calls if c["url"].endswith("/model.bin")]
    assert len(model_bin_reqs) == 1
    assert model_bin_reqs[0]["headers"].get("Range") == "bytes=65536-"

    # Standard HF cache (`$HF_HOME/hub/models--Systran--faster-whisper-tiny`) now has the complete model,
    # NO custom project folder was created, and real `voice_engine` resolves it strictly offline (`HF_HUB_OFFLINE=1`)!
    expected_repo_dir = hf_home / "hub" / "models--Systran--faster-whisper-tiny"
    assert expected_repo_dir.is_dir()
    assert not list((root / "data").rglob("*whisper*"))
    assert not list((root / "sources").rglob("*whisper*"))

    st_tiny = voice_engine.status("tiny")
    assert os.environ.get("HF_HUB_OFFLINE") == "1"
    assert st_tiny == {"engine": "faster-whisper", "model": "tiny", "ok": True, "why": "ok"}
    assert "tiny" in voice_engine.installed_models()

    _, final_api_status = api_call("GET", "/api/voice/status")
    tiny_done = next(m for m in final_api_status["download"]["models"] if m["name"] == "tiny")
    assert tiny_done["installed"] is True
    assert tiny_done["partial_bytes"] == 0

    con = db.connect()
    try:
        rows_log2 = con.execute("SELECT provider, person_uid, status FROM outbound_log ORDER BY id").fetchall()
        assert rows_log2 == [
            ("whisper_model", None, "cancelado"),
            ("whisper_model", None, "200"),
        ]
    finally:
        con.close()


def test_hf_env_does_not_leak_and_status_works_when_engine_packages_are_absent(
    env_with_server, monkeypatch
):
    import builtins

    _root, _hf_home, _srv, api_call = env_with_server
    # Must start clean even right after `test_model_download_consent...` ran `voice_engine.status(...)`.
    assert "HF_HUB_OFFLINE" not in os.environ
    assert "HF_HUB_DISABLE_TELEMETRY" not in os.environ
    assert "HF_HUB_DISABLE_IMPLICIT_TOKEN" not in os.environ

    for mod_name in ("faster_whisper", "faster_whisper.utils", "ctranslate2", "onnxruntime"):
        monkeypatch.delitem(sys.modules, mod_name, raising=False)
    real_import = builtins.__import__

    def hide_engine(name, globals=None, locals=None, fromlist=(), level=0):
        top = name.split(".", 1)[0]
        if top in ("faster_whisper", "ctranslate2", "onnxruntime"):
            raise ImportError("hidden")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", hide_engine)
    assert voice_engine.status("tiny") == {
        "engine": "faster-whisper",
        "model": "tiny",
        "ok": False,
        "why": "no_engine",
    }
    st_code, payload = api_call("GET", "/api/voice/status")
    assert st_code == 200
    assert payload["engine"]["why"] == "no_engine"


def _git_blob_sha1(raw: bytes) -> str:
    return hashlib.sha1(f"blob {len(raw)}\0".encode("ascii") + raw).hexdigest()


def test_model_download_preserves_lf_and_crlf_bytes_without_windows_text_fd_translation(
    env_with_server, monkeypatch
):
    _root, hf_home, _srv, _api_call = env_with_server

    # Simulate Windows CRT `os.open` without `O_BINARY`: any fd opened via `os.open` lacking
    # `O_BINARY` translates `\n` -> `\r\n` when wrapped by `os.fdopen`, corrupting binary blobs.
    real_os_open = os.open
    real_os_fdopen = os.fdopen
    o_binary = getattr(os, "O_BINARY", 0x8000)
    text_mode_fds: set[int] = set()

    def win_os_open(path, flags, mode=0o777, *, dir_fd=None):
        clean_flags = flags & ~o_binary if not hasattr(os, "O_BINARY") else flags
        fd = real_os_open(path, clean_flags, mode) if dir_fd is None else real_os_open(path, clean_flags, mode, dir_fd=dir_fd)
        if not (flags & o_binary):
            text_mode_fds.add(fd)
        return fd

    class _WinTextModeTrap:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, *exc):
            return self._inner.__exit__(*exc)

        def write(self, data):
            if isinstance(data, (bytes, bytearray)):
                translated = bytes(data).replace(b"\n", b"\r\n")
                return self._inner.write(translated)
            return self._inner.write(data)

        def __getattr__(self, attr):
            return getattr(self._inner, attr)

    def win_os_fdopen(fd, *args, **kwargs):
        was_text = fd in text_mode_fds
        text_mode_fds.discard(fd)
        fp = real_os_fdopen(fd, *args, **kwargs)
        return _WinTextModeTrap(fp) if was_text else fp

    monkeypatch.setattr(os, "open", win_os_open)
    monkeypatch.setattr(os, "fdopen", win_os_fdopen)

    commit_sha = "d" * 40
    cfg_bytes = b'{\n  "model_type": "whisper",\r\n  "newline": "\\n"\n}\r\n'
    voc_bytes = b"linha_lf_1\nlinha_crlf_2\r\nlinha_lf_3\n\r\nfim\n"
    # Include `\n`, `\r\n`, lone `\r`, and `\x1a` (Windows Ctrl-Z EOF in text mode) across >1 chunk for resume!
    pattern = b"W\nX\r\nY\rZ\x1a\x00\n\r\n"
    model_bytes = (pattern * 9000)[: 65536 + 8192]
    model_sha = hashlib.sha256(model_bytes).hexdigest()

    repo_files = {
        "config.json": (_git_blob_sha1(cfg_bytes), cfg_bytes, None),
        "vocabulary.txt": (_git_blob_sha1(voc_bytes), voc_bytes, None),
        "model.bin": (model_sha, model_bytes, model_sha),
    }
    tree_payload = [
        {
            "type": "file",
            "path": fname,
            "oid": ("e0" * 20) if lfs_sha else oid,
            "size": 128 if lfs_sha else len(raw),
            **({"lfs": {"oid": lfs_sha, "size": len(raw)}} if lfs_sha else {}),
        }
        for fname, (oid, raw, lfs_sha) in repo_files.items()
    ]

    # First run cancels after 1 chunk of `model.bin` ("wb"), second run resumes ("ab").
    stop_flag = {"first_run": True, "chunks": 0}

    class _ChunkedStream:
        def __init__(self, data: bytes, *, track_model: bool = False):
            self._buf = io.BytesIO(data)
            self._track = track_model

        def read(self, n: int = -1) -> bytes:
            chunk = self._buf.read(n)
            if self._track and chunk and stop_flag["first_run"]:
                stop_flag["chunks"] += 1
            return chunk

        def close(self) -> None:
            pass

    def transport(method: str, url: str, headers: dict[str, str]) -> voice_models.StreamResponse:
        if url.endswith("/tree/main"):
            return voice_models.StreamResponse(
                status=200,
                headers={"x-repo-commit": commit_sha, "content-type": "application/json"},
                stream=_ChunkedStream(json.dumps(tree_payload).encode("utf-8")),
            )
        fname = url.rsplit("/", 1)[-1]
        _oid, raw, _lfs = repo_files[fname]
        rng = {k.lower(): v for k, v in headers.items()}.get("range")
        if rng:
            off = int(rng[6:-1])
            part = raw[off:]
            return voice_models.StreamResponse(
                status=206,
                headers={"content-length": str(len(part)), "content-range": f"bytes {off}-{len(raw)-1}/{len(raw)}"},
                stream=_ChunkedStream(part, track_model=(fname == "model.bin")),
            )
        return voice_models.StreamResponse(
            status=200,
            headers={"content-length": str(len(raw))},
            stream=_ChunkedStream(raw, track_model=(fname == "model.bin")),
        )

    res1 = voice_models.download_model(
        "tiny",
        accept=True,
        cache_dir=hf_home / "hub",
        transport=transport,
        should_stop=lambda: stop_flag["first_run"] and stop_flag["chunks"] >= 1,
    )
    assert res1["cancelled"] is True and res1["partial_bytes"] == 65536

    stop_flag["first_run"] = False
    res2 = voice_models.download_model(
        "tiny",
        accept=True,
        cache_dir=hf_home / "hub",
        transport=transport,
    )
    assert res2["model"] == "tiny"
    snap = hf_home / "hub" / "models--Systran--faster-whisper-tiny" / "snapshots" / commit_sha
    assert (snap / "config.json").read_bytes() == cfg_bytes
    assert (snap / "vocabulary.txt").read_bytes() == voc_bytes
    assert (snap / "model.bin").read_bytes() == model_bytes


def test_small_file_git_sha1_verification_and_wrong_206_content_range_restarts_from_zero(
    env_with_server,
):
    _root, hf_home, _srv, _api_call = env_with_server
    cache_dir = hf_home / "hub"
    commit_sha = "e" * 40
    cfg_bytes = b'{"architectures": ["WhisperForConditionalGeneration"]}'
    tampered_cfg = b'{"architectures": ["TamperedSameLengthModelXXXXXXXX"]}'
    assert len(tampered_cfg) == len(cfg_bytes)
    cfg_oid = _git_blob_sha1(cfg_bytes)

    model_bytes = (b"WEIGHT-DATA-SEGMENT-" * 4500)[: 65536 + 10000]
    model_sha = hashlib.sha256(model_bytes).hexdigest()

    tree_payload = [
        {"type": "file", "path": "config.json", "oid": cfg_oid, "size": len(cfg_bytes)},
        {
            "type": "file",
            "path": "model.bin",
            "oid": "f1" * 20,
            "size": 128,
            "lfs": {"oid": model_sha, "size": len(model_bytes)},
        },
    ]

    # 1. Tampered small file (`config.json`) with matching length MUST fail git blob SHA-1 check
    #    with `checksum_mismatch`, erase `.incomplete`, and leave `refs/main` absent!
    serve_tampered_cfg = True
    bad_206_modes = ["wrong_start", "missing_header"]
    seen_model_ranges: list[str | None] = []

    def transport(method: str, url: str, headers: dict[str, str]) -> voice_models.StreamResponse:
        if url.endswith("/tree/main"):
            return voice_models.StreamResponse(
                status=200,
                headers={"x-repo-commit": commit_sha, "content-type": "application/json"},
                stream=io.BytesIO(json.dumps(tree_payload).encode("utf-8")),
            )
        fname = url.rsplit("/", 1)[-1]
        if fname == "config.json":
            body = tampered_cfg if serve_tampered_cfg else cfg_bytes
            return voice_models.StreamResponse(
                status=200,
                headers={"content-length": str(len(body))},
                stream=io.BytesIO(body),
            )
        assert fname == "model.bin"
        rng = {k.lower(): v for k, v in headers.items()}.get("range")
        seen_model_ranges.append(rng)
        if rng and bad_206_modes:
            bad_kind = bad_206_modes.pop(0)
            # Server returns 206 with mismatched Content-Range (starts at 0 instead of `have`, or missing)!
            hdrs = {"content-length": str(len(model_bytes))}
            if bad_kind == "wrong_start":
                hdrs["content-range"] = f"bytes 0-{len(model_bytes) - 1}/{len(model_bytes)}"
            return voice_models.StreamResponse(
                status=206,
                headers=hdrs,
                stream=io.BytesIO(model_bytes),
            )
        if rng:
            off = int(rng[6:-1])
            part = model_bytes[off:]
            return voice_models.StreamResponse(
                status=206,
                headers={"content-length": str(len(part)), "content-range": f"bytes {off}-{len(model_bytes) - 1}/{len(model_bytes)}"},
                stream=io.BytesIO(part),
            )
        return voice_models.StreamResponse(
            status=200,
            headers={"content-length": str(len(model_bytes))},
            stream=io.BytesIO(model_bytes),
        )

    with pytest.raises(voice_models.ModelDownloadError) as exc_info:
        voice_models.download_model("tiny", accept=True, cache_dir=cache_dir, transport=transport)
    assert exc_info.value.code == "checksum_mismatch"

    repo_dir = voice_models.repo_cache_folder("Systran/faster-whisper-tiny", cache_dir=cache_dir)
    assert not (repo_dir / "blobs" / f"{cfg_oid}.incomplete").exists()
    assert not (repo_dir / "blobs" / cfg_oid).exists()
    assert not (repo_dir / "refs" / "main").exists()

    # 2. Seed a partial `model.bin.incomplete` (10,000 bytes of garbage from a stale/broken range) and
    #    test BOTH wrong-offset `Content-Range` and missing `Content-Range` on 206: both restart cleanly from 0!
    serve_tampered_cfg = False
    for expected_bad in ("wrong_start", "missing_header"):
        # Reset repo cache with a partial `.incomplete` blob whose bytes would corrupt the SHA-256 if appended!
        if repo_dir.exists():
            import shutil

            shutil.rmtree(repo_dir)
        blobs_dir = repo_dir / "blobs"
        blobs_dir.mkdir(parents=True)
        (blobs_dir / f"{model_sha}.incomplete").write_bytes(b"STALE-GARBAGE" * 800)
        seen_model_ranges.clear()

        res = voice_models.download_model("tiny", accept=True, cache_dir=cache_dir, transport=transport)
        assert res["model"] == "tiny", expected_bad
        # First tried Range, got bogus 206 Content-Range, then restarted from 0 with no Range header!
        assert len(seen_model_ranges) == 2, expected_bad
        assert seen_model_ranges[0] is not None and seen_model_ranges[0].startswith("bytes=")
        assert seen_model_ranges[1] is None
        snap = repo_dir / "snapshots" / commit_sha
        assert (snap / "config.json").read_bytes() == cfg_bytes
        assert (snap / "model.bin").read_bytes() == model_bytes


def test_voice_uses_dedicated_job_slot_and_survives_concurrent_long_sqlite_update(
    env_with_server, monkeypatch
):
    _root, _hf_home, _srv, api_call = env_with_server
    _seed_voice_archive([(_wav_bytes(200 + i), 20) for i in range(4)], without_file=0)

    voice_in_flight = threading.Event()
    release_voice = threading.Event()

    class SlowEngine:
        name = "fake-fw"
        model = "small"
        models = ["small"]

        def __init__(self):
            self.n = 0

        def transcribe(self, _path):
            self.n += 1
            if self.n == 1:
                voice_in_flight.set()
                release_voice.wait(timeout=10)
            else:
                time.sleep(0.03)
            return {"text": f"clipe concorrente {self.n}", "language": "pt", "seconds": 20}

    monkeypatch.setattr(voice_api, "_ENGINE", SlowEngine())

    # 1. Start a voice transcription job in `VOICE_JOBS`.
    st_v, started_v = api_call("POST", "/api/voice/transcribe")
    assert st_v == 200 and started_v["total"] == 4
    assert voice_in_flight.wait(timeout=10)

    # Voice transcription and Whisper model download stay mutually exclusive in `VOICE_JOBS`.
    st_v2, err_v2 = api_call("POST", "/api/voice/transcribe")
    assert st_v2 == 400 and err_v2["code"] == "busy"
    st_dl, err_dl = api_call("POST", "/api/voice/models/download", {"model": "tiny", "accept": True})
    assert st_dl == 400 and err_dl["code"] == "busy"

    # 2. Meanwhile, `server.JOBS` is FREE: an update / rebuild / Ask / story job starts immediately
    #    and writes repeatedly to SQLite (`BEGIN IMMEDIATE` transactions holding the write lock briefly)
    #    while voice finishes and commits all 4 clips one by one — neither job fails!
    update_holding_lock = threading.Event()
    update_done = threading.Event()

    def long_sqlite_update(job_con, progress):
        progress(0, 3, "atualizando base")
        for step_idx in range(1, 4):
            job_con.execute("BEGIN IMMEDIATE")
            db.set_meta(job_con, f"concurrent_step_{step_idx}", str(step_idx))
            if step_idx == 1:
                update_holding_lock.set()
            time.sleep(0.08)
            job_con.commit()
            progress(step_idx, 3, f"passo {step_idx}")
        update_done.set()
        return {"ok": True}

    upd_job = server.JOBS.start("atualização concorrente", long_sqlite_update, meta={"kind": "sources"})
    assert update_holding_lock.wait(timeout=10)

    # Release voice while the update currently holds `BEGIN IMMEDIATE`: SQLite busy_timeout + retry
    # lets both complete cleanly without `database is locked`!
    release_voice.set()
    assert update_done.wait(timeout=10)
    final_voice = _wait_voice_idle(api_call)
    assert final_voice["job"]["status"] == "done"
    assert final_voice["transcribed"] == 4
    assert final_voice["pending"] == 0

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and upd_job["status"] == "running":
        time.sleep(0.02)
    assert upd_job["status"] == "done" and upd_job["result"] == {"ok": True}

    # 3. Reverse direction: while a non-voice GPU/update job runs in `server.JOBS`, starting a new
    #    voice transcription in `VOICE_JOBS` ALSO succeeds (not blocked by `JOBS`).
    hold_gpu = threading.Event()
    gpu_started = threading.Event()

    def fake_gpu_job(_con, _prog):
        gpu_started.set()
        hold_gpu.wait(timeout=10)
        return {"ok": True}

    gpu_job = server.JOBS.start("histórias GPU", fake_gpu_job, meta={"kind": "story"})
    try:
        assert gpu_started.wait(timeout=5)
        _seed_voice_archive([(_wav_bytes(301), 15)], without_file=0)
        st_v3, started_v3 = api_call("POST", "/api/voice/transcribe")
        assert st_v3 == 200 and started_v3["total"] == 1
        done_v3 = _wait_voice_idle(api_call)
        assert done_v3["job"]["status"] == "done"
        assert done_v3["transcribed"] == 5
    finally:
        hold_gpu.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and gpu_job["status"] == "running":
            time.sleep(0.02)


def test_auto_transcribe_time_budget_newest_first_progress_cancel_skip_when_running_and_surfaces_why(
    env_with_server, monkeypatch
):
    from contacts.web import updates_api

    _root, _hf_home, _srv, api_call = env_with_server
    assert voice.AUTO_BUDGET_SECONDS == 600

    shas = _seed_voice_archive([
        (_wav_bytes(401), 10),  # oldest (ts = base + 60)
        (_wav_bytes(402), 10),
        (_wav_bytes(403), 10),
        (_wav_bytes(404), 10),
        (_wav_bytes(405), 10),  # newest (ts = base + 300)
    ], without_file=0)
    settings.save({"voice_auto": True})
    monkeypatch.setattr(updates_api, "run_backup", lambda: None)
    monkeypatch.setattr(updates_api, "run_step", lambda con, key, **kw: None)

    # 1. Time budget (`AUTO_BUDGET_SECONDS`): newest clips first, stops when budget expires,
    #    leaves older clips pending, reports progress, and surfaces `why == "time_budget"` in `/api/voice/status`!
    seen_shas: list[str] = []

    class BudgetEngine:
        name = "fake-fw"
        model = "small"
        models = ["small"]

        def transcribe(self, path):
            p = str(path)
            for s in shas:
                if s in p:
                    seen_shas.append(s)
            time.sleep(0.045)
            return {"text": f"auto {len(seen_shas)}", "language": "pt", "seconds": 10}

    monkeypatch.setattr(voice_api, "_ENGINE", BudgetEngine())
    monkeypatch.setattr(voice, "AUTO_BUDGET_SECONDS", 0.07)

    prog_seen: list[tuple[int, int]] = []
    con = db.connect()
    try:
        res_budget = voice.auto_transcribe(con, quiet=True, progress=lambda d, tot: prog_seen.append((d, tot)))
    finally:
        con.close()
    assert res_budget is not None
    assert res_budget["why"] == "time_budget"
    assert res_budget["budget_reached"] is True
    assert 1 <= res_budget["done"] < 5
    assert res_budget["pending"] == 5 - res_budget["done"]
    # Strictly newest-first!
    assert seen_shas == list(reversed(shas))[: len(seen_shas)]
    assert prog_seen[0] == (0, 5) and prog_seen[-1] == (res_budget["done"], 5)

    # 2. Screen update (`updates_api.start_steps(..., auto_voice=True)`): shows progress in job detail
    #    AND stops immediately when the update is cancelled (`POST /api/jobs/stop`)!
    monkeypatch.setattr(voice, "AUTO_BUDGET_SECONDS", 600)
    clip_in_flight = threading.Event()
    release_clip = threading.Event()

    class CancellableAutoEngine:
        name = "fake-fw"
        model = "small"
        models = ["small"]

        def __init__(self):
            self.calls = 0

        def transcribe(self, _path):
            self.calls += 1
            if self.calls == 1:
                clip_in_flight.set()
                release_clip.wait(timeout=10)
            return {"text": f"auto cancelavel {self.calls}", "language": "pt", "seconds": 10}

    canc_eng = CancellableAutoEngine()
    monkeypatch.setattr(voice_api, "_ENGINE", canc_eng)

    started_upd = updates_api.start_steps(["pessoas"], "atualizar rápido", auto_voice=True)
    upd_id = started_upd["job"]
    assert clip_in_flight.wait(timeout=10)

    # While `auto_transcribe` is running inside the update, `/api/voice/status` shows it live!
    _, live_st = api_call("GET", "/api/voice/status")
    assert live_st["job"]["status"] == "running"
    assert live_st["job"]["auto"] is True

    # Cancel the update job via `POST /api/jobs/stop`: stops after the in-flight clip!
    st_stop, stop_body = api_call("POST", "/api/jobs/stop", {"job": upd_id})
    assert st_stop == 200 and stop_body["stopping"] is True
    release_clip.set()

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        j = server.JOBS.get(upd_id)
        if j and j["status"] != "running":
            break
        time.sleep(0.03)
    assert server.JOBS.get(upd_id)["status"] == "done"
    assert canc_eng.calls == 1  # remaining pending clip(s) were NOT transcribed after stop!
    _, after_upd_stop = api_call("GET", "/api/voice/status")
    assert after_upd_stop["job"]["status"] == "stopped"
    assert after_upd_stop["job"]["why"] == "stopped"

    # 3. If a screen transcription is already running in `VOICE_JOBS`, `auto_transcribe` skips
    #    without starting a second engine!
    hold_screen = threading.Event()
    screen_started = threading.Event()

    class ScreenHoldEngine:
        name = "fake-fw"
        model = "small"
        models = ["small"]

        def transcribe(self, _path):
            screen_started.set()
            hold_screen.wait(timeout=10)
            return {"text": "da tela", "language": "pt", "seconds": 10}

    monkeypatch.setattr(voice_api, "_ENGINE", ScreenHoldEngine())
    st_scr, _ = api_call("POST", "/api/voice/transcribe")
    assert st_scr == 200
    assert screen_started.wait(timeout=5)
    try:
        con = db.connect()
        try:
            skipped = voice.auto_transcribe(con, quiet=True)
        finally:
            con.close()
        assert skipped is not None
        assert skipped["why"] == "already_running" and skipped["skipped"] is True
        check_c = db.connect()
        try:
            skip_api = voice_api.run_auto_for_update(check_c)
        finally:
            check_c.close()
        assert skip_api is not None and skip_api["why"] == "already_running"
    finally:
        hold_screen.set()
        _wait_voice_idle(api_call)

    # 4. Non-ok `why` from `auto_transcribe` (e.g. `engine_failing`) is NOT swallowed in silence:
    #    `/api/voice/status` exposes `job.status == "error"` and `job.why == "engine_failing"` for Sources!
    _seed_voice_archive([(_wav_bytes(500 + i), 10) for i in range(voice.FAIL_STREAK + 1)], without_file=0)

    class FailingAutoEngine:
        name = "fake-fw"
        model = "small"
        models = ["small"]

        def transcribe(self, _path):
            raise RuntimeError("auto engine crashed")

    monkeypatch.setattr(voice_api, "_ENGINE", FailingAutoEngine())
    started_upd2 = updates_api.start_steps(["pessoas"], "atualizar com erro voz", auto_voice=True)
    upd2_id = started_upd2["job"]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        j2 = server.JOBS.get(upd2_id)
        if j2 and j2["status"] != "running":
            break
        time.sleep(0.03)
    # The update itself still succeeded (`status == "done"`), AND `/api/voice/status` surfaces `engine_failing`!
    assert server.JOBS.get(upd2_id)["status"] == "done"
    _, st_surfaced = api_call("GET", "/api/voice/status")
    assert st_surfaced["job"]["status"] == "error"
    assert st_surfaced["job"]["why"] == "engine_failing"


def test_preferences_and_voice_status_survive_oserror_on_engine_import(
    env_with_server, monkeypatch
):
    import builtins

    _root, _hf_home, _srv, api_call = env_with_server
    monkeypatch.setattr(voice_api, "_ENGINE", None)
    for mod in ("faster_whisper", "faster_whisper.utils", "faster_whisper.vad"):
        monkeypatch.delitem(sys.modules, mod, raising=False)
    real_import = builtins.__import__

    def broken_cdll_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "faster_whisper" or name.startswith("faster_whisper."):
            raise OSError("WinError 126: SensitiveUserFolder\\ctranslate2.dll failed")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", broken_cdll_import)

    st_v, body_v = api_call("GET", "/api/voice/status")
    assert st_v == 200
    assert body_v["engine"]["ok"] is False
    assert body_v["engine"]["why"] == "no_engine"
    assert body_v["engine"]["reason"] == "load_failed"
    dumped = json.dumps(body_v)
    assert "WinError" not in dumped and "SensitiveUserFolder" not in dumped

    st_p, body_p = api_call("GET", "/api/preferences")
    assert st_p == 200
    vm = next(s for s in body_p["settings"] if s["key"] == "voice_model")
    assert [c["value"] for c in vm["choices"]] == ["auto"]

    # Even if `voice_engine.installed_models` itself raises unexpectedly, `/api/preferences` opens cleanly!
    monkeypatch.setattr(builtins, "__import__", real_import)
    monkeypatch.setattr(voice_engine, "installed_models", lambda **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    st_p2, body_p2 = api_call("GET", "/api/preferences")
    assert st_p2 == 200
    vm2 = next(s for s in body_p2["settings"] if s["key"] == "voice_model")
    assert vm2["choices"][0]["value"] == "auto"


def test_missing_configured_model_falls_back_to_best_installed_and_transcribes(
    env_with_server, monkeypatch
):
    _root, _hf_home, _srv, api_call = env_with_server
    _seed_voice_archive([(_wav_bytes(601), 12)], without_file=0)

    installed_now: list[str] = []

    class FallbackAwareEngine:
        name = "faster-whisper"

        def installed_models(self):
            return list(installed_now)

        def status(self, req=None):
            if req is not None:
                if req in installed_now:
                    return {"engine": "faster-whisper", "model": req, "ok": True, "why": "ok"}
                return {"engine": "faster-whisper", "model": req, "ok": False, "why": "no_model"}
            if installed_now:
                return {"engine": "faster-whisper", "model": installed_now[0], "ok": True, "why": "ok"}
            return {"engine": "faster-whisper", "model": None, "ok": False, "why": "no_model"}

        def open(self, req=None):
            st = self.status(req)
            if not st["ok"]:
                raise voice_engine.EngineUnavailableError("no_model", engine="faster-whisper", model=req)
            chosen = st["model"]

            class _Inst:
                name = "faster-whisper"
                model = chosen

                def transcribe(self, _path):
                    return {"text": f"transcrito com {chosen}", "language": "pt", "seconds": 12}

                def close(self):
                    pass

            return _Inst()

    monkeypatch.setattr(voice_api, "_ENGINE", FallbackAwareEngine())

    # Owner had saved `medium` (not in download catalog!), which is no longer on disk, and 0 models are installed.
    settings.save({"voice_model": "medium"})
    _, st0 = api_call("GET", "/api/voice/status")
    assert st0["engine"]["ok"] is False and st0["engine"]["why"] == "no_model"
    assert st0["engine"]["configured_model"] == "medium"

    # Once the owner downloads `small`, status IMMEDIATELY leaves `no_model` -> `ok=True`, `why="fallback_model"`,
    # `active_model="small"`, and transcription succeeds using `small`!
    installed_now.append("small")
    _, st1 = api_call("GET", "/api/voice/status")
    assert st1["engine"]["ok"] is True
    assert st1["engine"]["why"] == "fallback_model"
    assert st1["engine"]["configured_model"] == "medium"
    assert st1["engine"]["active_model"] == "small"

    # Preferences only lists `medium` because it is the currently saved stale value; `large-v3` (not on disk) is omitted.
    _, prefs = api_call("GET", "/api/preferences")
    vm = next(s for s in prefs["settings"] if s["key"] == "voice_model")
    assert [c["value"] for c in vm["choices"]] == ["auto", "small", "medium"]

    code_tr, started = api_call("POST", "/api/voice/transcribe")
    assert code_tr == 200 and started["model"] == "small"
    done_st = _wait_voice_idle(api_call)
    assert done_st["job"]["status"] == "done"
    assert done_st["transcribed"] == 1

    # Switching preference to `"auto"` clears `fallback_model` -> `why == "ok"`.
    st_save, _ = api_call("POST", "/api/preferences", {"values": {"voice_model": "auto"}})
    assert st_save == 200
    _, st2 = api_call("GET", "/api/voice/status")
    assert st2["engine"]["why"] == "ok" and st2["engine"]["active_model"] == "small"


def test_mid_run_error_still_refreshes_ask_index_and_model_load_error_reports_code(
    env_with_server, monkeypatch
):
    _root, _hf_home, _srv, api_call = env_with_server
    _seed_voice_archive([(_wav_bytes(701), 15), (_wav_bytes(702), 15)], without_file=0)

    con = db.connect()
    try:
        memoria.index(con=con, quiet=True)
    finally:
        con.close()

    # 1. Model fails to load in `open` -> `status == "error"`, `why == "model_load_failed"`.
    class UnloadableModelEngine:
        name = "faster-whisper"

        def installed_models(self):
            return ["small"]

        def status(self, req=None):
            return {"engine": "faster-whisper", "model": req or "small", "ok": True, "why": "ok"}

        def open(self, req=None):
            raise RuntimeError("corrupted model.bin weights")

    monkeypatch.setattr(voice_api, "_ENGINE", UnloadableModelEngine())
    st_code, _ = api_call("POST", "/api/voice/transcribe")
    assert st_code == 200
    st_err1 = _wait_voice_idle(api_call)
    assert st_err1["job"]["status"] == "error"
    assert st_err1["job"]["why"] == "model_load_failed"

    # 2. Unhandled fatal exception AFTER clip 1 already saved a transcript -> job ends in `error`
    #    (`why == "transcribe_failed"`), AND Ask's index (`memoria.db`) is STILL refreshed with clip 1!
    real_store_transcript = voice.store_transcript
    store_calls = 0

    def fail_on_second_store(con, sha256, **kwargs):
        nonlocal store_calls
        store_calls += 1
        if store_calls == 2:
            raise RuntimeError("simulated mid-run storage crash")
        return real_store_transcript(con, sha256, **kwargs)

    class TwoClipEngine:
        name = "fake-fw"
        model = "small"
        models = ["small"]

        def transcribe(self, _path):
            return {"text": "achado raro salvo antes da falha", "language": "pt", "seconds": 15}

    monkeypatch.setattr(voice, "store_transcript", fail_on_second_store)
    monkeypatch.setattr(voice_api, "_ENGINE", TwoClipEngine())

    st_code2, _ = api_call("POST", "/api/voice/transcribe")
    assert st_code2 == 200
    st_err2 = _wait_voice_idle(api_call)
    assert st_err2["job"]["status"] == "error"
    assert st_err2["job"]["why"] == "transcribe_failed"
    assert st_err2["transcribed"] == 1
    assert st_err2["pending"] == 1

    mem_con = memoria.connect()
    try:
        hit = mem_con.execute(
            "SELECT COUNT(*) FROM passages_fts WHERE passages_fts MATCH '\"raro\"'"
        ).fetchone()[0]
        assert hit >= 1
    finally:
        mem_con.close()


def test_voice_status_uses_disk_cache_and_in_memory_counters_during_running_job(
    env_with_server, monkeypatch
):
    _root, _hf_home, _srv, api_call = env_with_server
    _seed_voice_archive([(_wav_bytes(801), 30), (_wav_bytes(802), 30)], without_file=0)

    scan_calls = 0
    real_scan = voice_api._scan_voice_dir_files

    def counted_scan(vdir):
        nonlocal scan_calls
        scan_calls += 1
        return real_scan(vdir)

    monkeypatch.setattr(voice_api, "_scan_voice_dir_files", counted_scan)

    clip1_done = threading.Event()
    release_clip2 = threading.Event()

    class LiveCounterEngine:
        name = "fake-fw"
        model = "small"
        models = ["small"]

        def __init__(self):
            self.n = 0

        def transcribe(self, _path):
            self.n += 1
            if self.n == 1:
                return {"text": "primeiro em memoria", "language": "pt", "seconds": 30}
            clip1_done.set()
            release_clip2.wait(timeout=10)
            return {"text": "segundo em memoria", "language": "pt", "seconds": 30}

    monkeypatch.setattr(voice_api, "_ENGINE", LiveCounterEngine())

    # First idle GET scans disk once; repeated idle GETs reuse cache (0 extra disk scans!).
    voice_api.invalidate_status_cache(include_disk=True)
    _, st_idle1 = api_call("GET", "/api/voice/status")
    assert st_idle1["files"] == 2 and st_idle1["pending"] == 2
    assert scan_calls == 1
    for _ in range(4):
        _, st_cached = api_call("GET", "/api/voice/status")
        assert st_cached["pending"] == 2
    assert scan_calls == 1

    # Start job and wait until clip 1 finished and clip 2 is running.
    code_start, _ = api_call("POST", "/api/voice/transcribe")
    assert code_start == 200
    assert clip1_done.wait(timeout=10)

    # Forbid ANY SQLite/disk recount while the job is running: status MUST come from in-memory counters!
    real_compute = voice_api._compute_or_cached_counts
    monkeypatch.setattr(
        voice_api,
        "_compute_or_cached_counts",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not query disk/SQLite counts while job runs")),
    )
    _, st_live = api_call("GET", "/api/voice/status")
    assert st_live["job"]["status"] == "running"
    assert st_live["job"]["done"] == 1
    assert st_live["transcribed"] == 1
    assert st_live["pending"] == 1
    assert st_live["pending_seconds"] == 30
    assert scan_calls == 1

    # Restore `_compute_or_cached_counts` for post-job refresh; when the round ends, counts refresh
    # from SQLite STILL without re-scanning `<sources>/voice/` on disk (`scan_calls` stays 1)!
    monkeypatch.setattr(voice_api, "_compute_or_cached_counts", real_compute)
    release_clip2.set()
    st_done = _wait_voice_idle(api_call)
    assert st_done["transcribed"] == 2 and st_done["pending"] == 0
    assert scan_calls == 1

    # Importing a new audio file bumps disk epoch and refreshes the disk cache automatically!
    _seed_voice_archive([(_wav_bytes(803), 15)], without_file=0)
    _, st_after_import = api_call("GET", "/api/voice/status")
    assert st_after_import["files"] == 3 and st_after_import["pending"] == 1
    assert scan_calls == 2


def test_stop_and_cancel_remain_active_after_sqlite_locked_retry(
    env_with_server, monkeypatch
):
    import sqlite3

    _root, _hf_home, _srv, api_call = env_with_server
    _seed_voice_archive([(_wav_bytes(901), 10), (_wav_bytes(902), 10), (_wav_bytes(903), 10)], without_file=0)
    monkeypatch.setattr(server, "RETRY_BASE_SECONDS", 0.02)

    # 1. Transcription hits `OperationalError("database is locked")` on attempt 0, retries on attempt 1,
    #    and `POST /api/voice/stop` STILL stops the job!
    second_attempt_clip2 = threading.Event()
    release_clip2 = threading.Event()
    real_tp = voice.transcribe_pending
    tp_attempts = 0

    def flaky_lock_tp(con, **kwargs):
        nonlocal tp_attempts
        tp_attempts += 1
        if tp_attempts == 1:
            raise sqlite3.OperationalError("database is locked")
        return real_tp(con, **kwargs)

    class RetryStopEngine:
        name = "fake-fw"
        model = "small"
        models = ["small"]

        def __init__(self):
            self.n = 0

        def transcribe(self, _path):
            self.n += 1
            if self.n == 2:
                second_attempt_clip2.set()
                release_clip2.wait(timeout=10)
            return {"text": f"apos retry {self.n}", "language": "pt", "seconds": 10}

    retry_eng = RetryStopEngine()
    monkeypatch.setattr(voice, "transcribe_pending", flaky_lock_tp)
    monkeypatch.setattr(voice_api, "_ENGINE", retry_eng)

    st_tr, started_tr = api_call("POST", "/api/voice/transcribe")
    assert st_tr == 200
    assert second_attempt_clip2.wait(timeout=10)
    assert tp_attempts == 2

    st_stop, stop_payload = api_call("POST", "/api/voice/stop")
    assert st_stop == 200 and stop_payload == {"ok": True, "stopping": True, "job": started_tr["job"]}
    release_clip2.set()

    done_tr = _wait_voice_idle(api_call)
    assert done_tr["job"]["status"] == "stopped"
    assert retry_eng.n == 2
    assert done_tr["transcribed"] == 2 and done_tr["pending"] == 1
    assert voice_api._CONTROLS == {}

    # 2. Model download hits `OperationalError("database is locked")` on attempt 0, retries on attempt 1,
    #    and `POST /api/voice/models/cancel` STILL cancels the download!
    dl_attempts = 0
    second_dl_in_flight = threading.Event()
    release_dl = threading.Event()

    def flaky_lock_downloader(model_name, *, repo, cache_dir, token, on_progress, should_stop):
        nonlocal dl_attempts
        dl_attempts += 1
        if dl_attempts == 1:
            raise sqlite3.OperationalError("database is locked")
        if on_progress:
            on_progress(10_000, 75_000_000)
        second_dl_in_flight.set()
        release_dl.wait(timeout=10)
        if should_stop and should_stop():
            return {"model": model_name, "repo": repo, "cancelled": True, "partial_bytes": 10_000}
        return {"model": model_name, "repo": repo, "bytes": 75_000_000}

    monkeypatch.setattr(voice_models, "_DOWNLOADER", flaky_lock_downloader)
    st_dl, started_dl = api_call("POST", "/api/voice/models/download", {"model": "tiny", "accept": True})
    assert st_dl == 200
    assert second_dl_in_flight.wait(timeout=10)
    assert dl_attempts == 2

    st_can, can_payload = api_call("POST", "/api/voice/models/cancel")
    assert st_can == 200 and can_payload == {"ok": True, "cancelling": True, "job": started_dl["job"]}
    release_dl.set()

    done_dl = _wait_voice_idle(api_call)
    assert done_dl["job"]["status"] == "stopped"
    assert done_dl["job"]["why"] == "cancelled"
    assert voice_api._CONTROLS == {}


def test_concurrent_post_race_always_returns_busy_code_and_registers_control_before_thread_starts(
    env_with_server, monkeypatch
):
    _root, _hf_home, _srv, api_call = env_with_server
    _seed_voice_archive([(_wav_bytes(951), 12)], without_file=0)

    saw_control_on_entry: list[bool] = []
    saw_total_on_entry: list[int | None] = []
    work_checked = threading.Event()
    hold_work = threading.Event()

    class RaceCheckEngine:
        name = "fake-fw"
        model = "small"
        models = ["small"]

        def transcribe(self, _path):
            running = server.VOICE_JOBS.running()
            jid = running["id"] if running else ""
            with voice_api._LOCK:
                saw_control_on_entry.append(jid in voice_api._CONTROLS)
            saw_total_on_entry.append(running.get("total") if running else None)
            work_checked.set()
            hold_work.wait(timeout=10)
            return {"text": "sem corrida", "language": "pt", "seconds": 12}

    monkeypatch.setattr(voice_api, "_ENGINE", RaceCheckEngine())

    # Synchronize two concurrent POSTs so BOTH pass the unlocked `VOICE_JOBS.running()` pre-check
    # and race directly into `VOICE_JOBS.start(...)`, and hold `VOICE_JOBS.start` return until
    # the worker thread has already inspected `_CONTROLS` and `job["total"]`.
    barrier = threading.Barrier(2)
    real_start = server.VOICE_JOBS.start

    def synced_start(*args, **kwargs):
        try:
            barrier.wait(timeout=3)
        except threading.BrokenBarrierError:
            pass
        job = real_start(*args, **kwargs)
        assert work_checked.wait(timeout=5)
        return job

    monkeypatch.setattr(server.VOICE_JOBS, "start", synced_start)

    results: list[tuple[int, dict]] = []

    def fire_post():
        results.append(api_call("POST", "/api/voice/transcribe"))

    t1 = threading.Thread(target=fire_post)
    t2 = threading.Thread(target=fire_post)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    hold_work.set()
    _wait_voice_idle(api_call)

    assert len(results) == 2
    codes = sorted(r[0] for r in results)
    assert codes == [200, 400]
    loser = next(r[1] for r in results if "error" in r[1])
    assert loser["code"] == "busy"
    assert saw_control_on_entry == [True]
    assert saw_total_on_entry == [1]
    assert voice_api._CONTROLS == {}


def test_windows_hardlink_fallback_before_copy_and_cache_disk_space_check(
    env_with_server, monkeypatch
):
    _root, hf_home, _srv, api_call = env_with_server
    cache_dir = hf_home / "hub"

    # --- 1. `_link_or_copy_blob`: when `os.symlink` raises `OSError` (Windows without Developer Mode),
    # `os.link` is used before `shutil.copyfile`, sharing the exact same inode without duplicating 1.6 GB!
    blob = cache_dir / "models--test" / "blobs" / ("a" * 64)
    dst = cache_dir / "models--test" / "snapshots" / ("b" * 40) / "model.bin"
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(b"whisper-weights-" * 64)

    def no_symlink(*_a, **_kw):
        raise OSError("WinError 1314: symlink privilege not held")

    copy_calls: list[tuple] = []
    real_copyfile = voice_models.shutil.copyfile

    def tracked_copyfile(src, dest, *a, **kw):
        copy_calls.append((str(src), str(dest)))
        return real_copyfile(src, dest, *a, **kw)

    monkeypatch.setattr(voice_models.os, "symlink", no_symlink)
    monkeypatch.setattr(voice_models.shutil, "copyfile", tracked_copyfile)

    voice_models._link_or_copy_blob(blob, dst)
    assert dst.is_file() and not dst.is_symlink()
    assert dst.stat().st_ino == blob.stat().st_ino
    assert copy_calls == []

    # And when `os.link` ALSO fails (e.g. exFAT external drive), it still falls back cleanly to copy!
    dst2 = cache_dir / "models--test" / "snapshots" / ("b" * 40) / "config.json"
    monkeypatch.setattr(voice_models.os, "link", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("exFAT")))
    voice_models._link_or_copy_blob(blob, dst2)
    assert dst2.is_file()
    assert dst2.read_bytes() == blob.read_bytes()
    assert len(copy_calls) == 1

    # --- 2. Pre-download free-space check (`remaining + headroom`): refuses with `code == "no_space"`
    # and exact `missing_bytes` BEFORE touching `outbound_log` or the network!
    # `large-v3-turbo` is 1_600_000_000 bytes + 100_000_000 headroom = 1_700_000_000 needed.
    # With 900_000_000 free -> 800_000_000 missing!
    monkeypatch.setattr(voice_models, "cache_free_bytes", lambda cache_dir=None: 900_000_000)

    transport_hits: list[str] = []

    def forbidden_transport(method, url, headers):
        transport_hits.append(url)
        raise AssertionError("network must not be touched when disk space is insufficient")

    monkeypatch.setattr(voice_models, "_TRANSPORT", forbidden_transport)

    with pytest.raises(voice_models.ModelDownloadError) as exc_info:
        voice_models.download_model("large-v3-turbo", accept=True)
    assert exc_info.value.code == "no_space"
    assert exc_info.value.extra["missing_bytes"] == 800_000_000
    assert exc_info.value.extra["needed_bytes"] == 1_700_000_000
    assert exc_info.value.extra["free_bytes"] == 900_000_000
    assert transport_hits == []

    code_api, body_api = api_call(
        "POST",
        "/api/voice/models/download",
        {"model": "large-v3-turbo", "accept": True},
    )
    assert code_api == 400
    assert body_api["code"] == "no_space"
    assert body_api["missing_bytes"] == 800_000_000
    assert "800" in body_api["error"] and "MB" in body_api["error"]

    con = db.connect()
    try:
        has_ob = con.execute("SELECT 1 FROM sqlite_master WHERE name = 'outbound_log'").fetchone()
        if has_ob:
            assert con.execute("SELECT COUNT(*) FROM outbound_log").fetchone()[0] == 0
    finally:
        con.close()

    # Partial `.incomplete` bytes reduce `remaining_bytes`: if 1_000_000_000 bytes are already on disk,
    # remaining is 600_000_000 + 100_000_000 headroom = 700_000_000 <= 900_000_000 free -> check passes!
    monkeypatch.setattr(voice_models, "partial_download_bytes", lambda name, *, cache_dir=None: 1_000_000_000)
    space_ok = voice_models.check_cache_space("large-v3-turbo", cache_dir=cache_dir)
    assert space_ok["remaining_bytes"] == 600_000_000
    assert space_ok["needed_bytes"] == 700_000_000
    assert space_ok["missing_bytes"] == 0

