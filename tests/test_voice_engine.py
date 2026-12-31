"""Unit tests for `contacts.voice_engine` using synthetic fake modules and engines only.

Never imports a real transcription runtime, never loads a real model, and never uses the network.
"""

from __future__ import annotations

import builtins
import os
import sys
import types
from types import SimpleNamespace

import numpy as np
import pytest

from contacts import paths, settings, voice_engine


@pytest.fixture(autouse=True)
def protect_hf_env(monkeypatch):
    for var in ("HF_HUB_OFFLINE", "HF_HUB_DISABLE_TELEMETRY", "HF_HUB_DISABLE_IMPLICIT_TOKEN", "HF_HOME", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
        if var in os.environ:
            monkeypatch.setenv(var, os.environ[var])
        else:
            monkeypatch.setenv(var, "")
            monkeypatch.delenv(var)


@pytest.fixture()
def isolated_settings(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    monkeypatch.setattr(paths, "CONFIG", cfg)
    monkeypatch.setenv("CONTACTS_CONFIG", str(cfg))
    settings._PATH_CACHE.clear()
    settings.reset_cache()
    yield cfg
    settings._PATH_CACHE.clear()
    settings.reset_cache()


def _install_MissingFasterWhisper(monkeypatch):
    """Ensure `import faster_whisper` raises ModuleNotFoundError even if installed globally."""
    monkeypatch.delitem(sys.modules, "faster_whisper", raising=False)
    monkeypatch.delitem(sys.modules, "faster_whisper.utils", raising=False)
    real_import = builtins.__import__

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "faster_whisper" or name.startswith("faster_whisper."):
            raise ModuleNotFoundError("No module named 'faster_whisper'")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", guarded_import)


def test_status_and_open_when_library_not_installed(monkeypatch):
    _install_MissingFasterWhisper(monkeypatch)

    st = voice_engine.status()
    assert st == {
        "engine": "faster-whisper",
        "model": None,
        "ok": False,
        "why": "no_engine",
    }
    st_named = voice_engine.status("small")
    assert st_named == {
        "engine": "faster-whisper",
        "model": "small",
        "ok": False,
        "why": "no_engine",
    }
    with pytest.raises(voice_engine.EngineUnavailableError) as exc:
        voice_engine.open_engine()
    assert exc.value.why == "no_engine"


def test_faster_whisper_adapter_offline_env_model_order_owner_language_and_reuse(
    tmp_path, monkeypatch, isolated_settings
):
    # Remove offline env vars beforehand so we can prove they are set BEFORE faster_whisper imports.
    # A value left in the environment that would open the network must lose.
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")
    monkeypatch.delenv("HF_HUB_DISABLE_TELEMETRY", raising=False)
    monkeypatch.delitem(sys.modules, "faster_whisper", raising=False)
    monkeypatch.delitem(sys.modules, "faster_whisper.utils", raising=False)

    # Owner's archive languages: only Portuguese and English (NOT Welsh or Spanish!).
    settings.save({"language": "pt", "data_languages": ["pt", "en"]})

    events: dict[str, list] = {
        "env_at_import": [],
        "download_calls": [],
        "init_calls": [],
        "decode_calls": [],
        "detect_calls": [],
        "transcribe_calls": [],
    }
    available_on_disk = {"small": "/fake/hf-cache/faster-whisper-small", "tiny": "/fake/hf-cache/faster-whisper-tiny"}

    def fake_download_model(name: str, *, local_files_only: bool = False):
        events["download_calls"].append((name, local_files_only))
        assert local_files_only is True, "download_model must always set local_files_only=True"
        if name not in available_on_disk:
            raise FileNotFoundError(f"{name} not in local cache")
        return available_on_disk[name]

    def fake_decode_audio(file_path: str, sampling_rate: int = 16000):
        events["decode_calls"].append((file_path, sampling_rate))
        if file_path.endswith("silent.opus"):
            return np.zeros(sampling_rate * 2, dtype=np.float32)
        return np.ones(sampling_rate * 5, dtype=np.float32) * 0.1

    class FakeWhisperModel:
        def __init__(self, model_path, *, device="auto", compute_type="auto", cpu_threads=0, local_files_only=False):
            assert local_files_only is True, "WhisperModel must always set local_files_only=True"
            self.feature_extractor = SimpleNamespace(sampling_rate=16000)
            events["init_calls"].append({
                "model_path": model_path,
                "device": device,
                "compute_type": compute_type,
                "cpu_threads": cpu_threads,
                "local_files_only": local_files_only,
            })

        def detect_language(self, audio, *, vad_filter=False):
            events["detect_calls"].append((len(audio), vad_filter))
            # Short clip fools raw Whisper into ranking Welsh ('cy') and Spanish ('es') higher,
            # while among the owner's languages ('pt', 'en') English (0.21) beats Portuguese (0.14).
            probs = [("cy", 0.42), ("es", 0.23), ("en", 0.21), ("pt", 0.14)]
            return ("cy", 0.42, probs)

        def transcribe(self, audio, *, language=None, vad_filter=False, condition_on_previous_text=True, **kwargs):
            events["transcribe_calls"].append({
                "samples": len(audio),
                "language": language,
                "vad_filter": vad_filter,
                "condition_on_previous_text": condition_on_previous_text,
            })
            if float(np.max(np.abs(audio))) == 0.0:
                # Hallucinated noise segment with high no_speech_prob and low avg_logprob -> must be discarded!
                segs = [
                    SimpleNamespace(text=" Subtitles by community ", no_speech_prob=0.91, avg_logprob=-1.35),
                ]
                return segs, SimpleNamespace(duration=2.0, language=language)
            segs = [
                SimpleNamespace(text="  Let's   meet  ", no_speech_prob=0.04, avg_logprob=-0.18),
                # Mid-clip noise hallucination discarded:
                SimpleNamespace(text="Thank you for watching", no_speech_prob=0.82, avg_logprob=-1.10),
                SimpleNamespace(text=" tomorrow   at  noon. ", no_speech_prob=0.08, avg_logprob=-0.22),
            ]
            return segs, SimpleNamespace(duration=5.2, language=language)

    fake_fw = types.ModuleType("faster_whisper")
    fake_fw.WhisperModel = FakeWhisperModel
    fake_fw.decode_audio = fake_decode_audio
    fake_fw.utils = SimpleNamespace(download_model=fake_download_model)

    real_import = builtins.__import__

    def intercept_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "faster_whisper":
            events["env_at_import"].append((
                os.environ.get("HF_HUB_OFFLINE"),
                os.environ.get("HF_HUB_DISABLE_TELEMETRY"),
            ))
            monkeypatch.setitem(sys.modules, "faster_whisper", fake_fw)
            return fake_fw
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", intercept_import)

    # 1. `status()` checks models in priority order WITHOUT loading WhisperModel, and sets offline env first.
    st = voice_engine.status()
    assert events["env_at_import"] == [("1", "1")]
    assert st == {"engine": "faster-whisper", "model": "small", "ok": True, "why": "ok"}
    assert events["init_calls"] == []
    # Checked large-v3-turbo, large-v3, medium (missing), then stopped at small (present).
    assert [c[0] for c in events["download_calls"]] == ["large-v3-turbo", "large-v3", "medium", "small"]
    assert all(c[1] is True for c in events["download_calls"])

    # Asking for a model not on disk reports `no_model` without loading anything.
    assert voice_engine.status("large-v3") == {
        "engine": "faster-whisper",
        "model": "large-v3",
        "ok": False,
        "why": "no_model",
    }
    # Cloud tags are always refused.
    assert voice_engine.status("whisper:cloud")["why"] == "no_model"

    # 2. `open_engine()` loads WhisperModel ONCE and reuses it across multiple files.
    clip1 = tmp_path / "note1.opus"
    clip2 = tmp_path / "silent.opus"
    clip1.write_bytes(b"OggS-fake-1")
    clip2.write_bytes(b"OggS-fake-2")

    with voice_engine.open_engine() as eng:
        assert eng.name == "faster-whisper"
        assert eng.model == "small"
        assert len(events["init_calls"]) == 1
        init_cfg = events["init_calls"][0]
        assert init_cfg["model_path"] == "/fake/hf-cache/faster-whisper-small"
        assert init_cfg["local_files_only"] is True
        assert init_cfg["device"] == "auto"
        assert init_cfg["compute_type"] == "auto"
        assert init_cfg["cpu_threads"] == max(1, (os.cpu_count() or 2) // 2)

        r1 = eng.transcribe(clip1)
        assert r1 == {
            "text": "Let's meet tomorrow at noon.",
            "language": "en",  # chosen strictly from owner's ["pt", "en"], never "cy" or "es"
            "seconds": 5,
        }

        r2 = eng.transcribe(clip2)
        assert r2 == {
            "text": "",
            "language": None,
            "seconds": 2,
        }

        # Still only ONE WhisperModel load across multiple transcriptions!
        assert len(events["init_calls"]) == 1
        assert len(events["transcribe_calls"]) == 2
        for call in events["transcribe_calls"]:
            assert call["language"] == "en"
            assert call["vad_filter"] is True
            assert call["condition_on_previous_text"] is False

    # After closing, transcribing raises cleanly.
    with pytest.raises(RuntimeError):
        eng.transcribe(clip1)


def test_fake_engine_via_parameter_and_registry(tmp_path, monkeypatch):
    class StubEngine:
        name = "stub"
        model = "stub-v1"

        def __init__(self):
            self.closed = False
            self.seen = []

        def transcribe(self, path):
            self.seen.append(str(path))
            return {"text": "  Olá   mundo  ", "language": "pt", "seconds": 12.4}

        def close(self):
            self.closed = True

    stub = StubEngine()
    assert voice_engine.status(engine=stub) == {
        "engine": "stub",
        "model": "stub-v1",
        "ok": True,
        "why": "ok",
    }
    with voice_engine.open_engine(engine=stub) as opened:
        assert (opened.name, opened.model) == ("stub", "stub-v1")
        out = opened.transcribe(tmp_path / "a.opus")
        assert out == {"text": "Olá mundo", "language": "pt", "seconds": 12}
    assert stub.closed is True

    # Registry (`ENGINES`) entry works by name too.
    monkeypatch.setitem(
        voice_engine.ENGINES,
        "registered-stub",
        voice_engine.EngineSpec(
            status=lambda m: {"engine": "registered-stub", "model": m or "m0", "ok": True, "why": "ok"},
            open=lambda m: StubEngine(),
        ),
    )
    assert voice_engine.status(engine="registered-stub")["ok"] is True
    with voice_engine.open_engine(engine="registered-stub") as reg_eng:
        assert reg_eng.transcribe(tmp_path / "b.opus")["text"] == "Olá mundo"


def test_the_language_of_the_screens_never_decides_the_language_heard(isolated_settings):
    """Someone may read the program in English and talk in Portuguese: the archive's languages
    come first, and with nothing heard to tell them apart no language is guessed."""
    settings.save({"language": "en", "data_languages": ["pt", "en"]})
    assert voice_engine.owner_languages() == ("pt", "en")
    settings.save({"language": "en", "data_languages": ["pt"]})
    assert voice_engine.owner_languages() == ("pt", "en")
    settings.save({"language": "fr", "data_languages": ["it", "es"]})
    assert voice_engine.owner_languages() == ("it", "es", "fr")

    pick = voice_engine._pick_owner_language
    assert pick({"cy": 0.5, "en": 0.2, "pt": 0.1}, ("pt", "en")) == "en"
    assert pick({"cy": 0.9}, ("pt", "en")) is None        # nothing about the owner's languages
    assert pick({}, ("pt", "en")) is None                  # nothing heard
    assert pick({}, ("pt",)) == "pt"                       # only one possible: no need to listen


def test_installed_models_rejects_partial_directory_and_honors_voice_model_preference(
    tmp_path, monkeypatch, isolated_settings
):
    complete_small = tmp_path / "snap-small"
    complete_small.mkdir()
    (complete_small / "model.bin").write_bytes(b"ct2-weights")

    complete_tiny = tmp_path / "snap-tiny"
    complete_tiny.mkdir()
    (complete_tiny / "model.bin").write_bytes(b"ct2-tiny")

    # Half-downloaded snapshot: config.json exists, model.bin is missing or 0 bytes!
    partial_turbo = tmp_path / "snap-turbo"
    partial_turbo.mkdir()
    (partial_turbo / "config.json").write_text("{}")

    empty_bin_base = tmp_path / "snap-base"
    empty_bin_base.mkdir()
    (empty_bin_base / "model.bin").write_bytes(b"")

    mapping = {
        "large-v3-turbo": str(partial_turbo),
        "small": str(complete_small),
        "base": str(empty_bin_base),
        "tiny": str(complete_tiny),
    }

    def fake_download_model(name: str, *, local_files_only: bool = False, cache_dir: str | None = None):
        assert local_files_only is True
        if name not in mapping:
            raise FileNotFoundError(name)
        return mapping[name]

    fake_fw = types.ModuleType("faster_whisper")
    fake_fw.WhisperModel = lambda model_path, **kw: SimpleNamespace(
        model_path=model_path,
        feature_extractor=SimpleNamespace(sampling_rate=16000),
        transcribe=lambda *a, **k: ([], SimpleNamespace(duration=1.0, language="pt")),
    )
    fake_fw.utils = SimpleNamespace(download_model=fake_download_model)
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_fw)

    # Partial `large-v3-turbo` and 0-byte `base` are rejected; only `small` and `tiny` count!
    assert voice_engine.installed_models() == ["small", "tiny"]
    assert voice_engine.status() == {"engine": "faster-whisper", "model": "small", "ok": True, "why": "ok"}
    assert voice_engine.status("large-v3-turbo")["why"] == "no_model"
    assert voice_engine.status("base")["why"] == "no_model"

    # Setting `voice_model = "tiny"` switches the default model without breaking explicit `model="small"`.
    settings.save({"voice_model": "tiny"})
    assert voice_engine.status()["model"] == "tiny"
    assert voice_engine.status("small")["model"] == "small"
    with voice_engine.open_engine() as eng:
        assert eng.model == "tiny"

    # If the configured `voice_model` (e.g. `medium` or `large-v3-turbo`) was removed from disk
    # while `small` and `tiny` remain installed, `status()` and `open_engine()` fall back to the
    # best installed model (`small`) and report `why == "fallback_model"`!
    for gone in ("medium", "large-v3", "large-v3-turbo"):
        settings.save({"voice_model": gone})
        st_fb = voice_engine.status()
        assert st_fb == {
            "engine": "faster-whisper",
            "model": "small",
            "ok": True,
            "why": "fallback_model",
            "missing_model": gone,
        }
        # Explicit lookup for the missing model still answers `no_model`.
        assert voice_engine.status(gone)["why"] == "no_model"
        with voice_engine.open_engine() as fb_eng:
            assert fb_eng.model == "small"


def test_status_reports_no_engine_when_vad_asset_or_onnxruntime_missing(tmp_path, monkeypatch):
    assets_dir = tmp_path / "assets"
    assets_dir.mkdir()
    fake_fw = types.ModuleType("faster_whisper")
    fake_fw.utils = SimpleNamespace(
        get_assets_path=lambda: str(assets_dir),
        download_model=lambda name, **kw: str(tmp_path / name),
    )
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_fw)
    monkeypatch.setitem(sys.modules, "onnxruntime", types.ModuleType("onnxruntime"))

    # Missing silero_vad_v6.onnx -> reported as no_engine before any model runs.
    assert voice_engine.status()["why"] == "no_engine"

    # Present silero_vad_v6.onnx, but onnxruntime missing -> also no_engine.
    (assets_dir / "silero_vad_v6.onnx").write_bytes(b"onnx")
    monkeypatch.delitem(sys.modules, "onnxruntime", raising=False)
    real_import = builtins.__import__

    def block_ort(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "onnxruntime" or name.startswith("onnxruntime."):
            raise ModuleNotFoundError("No module named 'onnxruntime'")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", block_ort)
    assert voice_engine.status()["why"] == "no_engine"


def test_installer_voice_guard_in_release_workflow_spec_and_check_app(monkeypatch):
    import importlib.util
    from pathlib import Path
    import re

    repo_root = Path(__file__).resolve().parents[1]

    # 1. `.github/workflows/release.yml` sets `SAUDADE_EXPECT_VOICE: "1"` in Build and both Check steps.
    workflow_text = (repo_root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    for step_name in (
        "Build the app",
        "Check the built app (macOS)",
        "Check the built app (Windows)",
    ):
        pattern = rf"- name: {re.escape(step_name)}\n(?:        .*\n)+"
        m = re.search(pattern, workflow_text)
        assert m is not None, f"missing workflow step {step_name!r}"
        assert 'SAUDADE_EXPECT_VOICE: "1"' in m.group(0), f"{step_name!r} lacks SAUDADE_EXPECT_VOICE"

    # 2. `packaging/saudade.spec` fails when `SAUDADE_EXPECT_VOICE=1` and `faster_whisper` is absent.
    spec_path = repo_root / "packaging" / "saudade.spec"
    spec_code = compile(spec_path.read_text(encoding="utf-8"), str(spec_path), "exec")

    fake_hooks = types.ModuleType("PyInstaller.utils.hooks")
    fake_hooks.collect_data_files = lambda *a, **kw: []
    fake_hooks.collect_dynamic_libs = lambda *a, **kw: []
    fake_hooks.collect_submodules = lambda *a, **kw: []
    fake_hooks.copy_metadata = lambda *a, **kw: []
    fake_pyi = types.ModuleType("PyInstaller")
    fake_pyi_utils = types.ModuleType("PyInstaller.utils")
    monkeypatch.setitem(sys.modules, "PyInstaller", fake_pyi)
    monkeypatch.setitem(sys.modules, "PyInstaller.utils", fake_pyi_utils)
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", fake_hooks)
    # On Windows the recipe also builds the version resource of the program.
    fake_win32 = types.ModuleType("PyInstaller.utils.win32")
    fake_versioninfo = types.ModuleType("PyInstaller.utils.win32.versioninfo")
    for name in ("FixedFileInfo", "StringFileInfo", "StringStruct", "StringTable",
                 "VarFileInfo", "VarStruct", "VSVersionInfo"):
        setattr(fake_versioninfo, name, lambda *a, **kw: SimpleNamespace())
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.win32", fake_win32)
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.win32.versioninfo", fake_versioninfo)

    real_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a, **kw: None if name == "faster_whisper" else real_find_spec(name, *a, **kw),
    )

    def make_spec_ns():
        return {
            "SPECPATH": str(spec_path.parent),
            "Analysis": lambda *a, **kw: SimpleNamespace(pure=[], scripts=[], binaries=[], datas=[]),
            "PYZ": lambda *a, **kw: SimpleNamespace(),
            "EXE": lambda *a, **kw: SimpleNamespace(),
            "COLLECT": lambda *a, **kw: SimpleNamespace(),
            "BUNDLE": lambda *a, **kw: SimpleNamespace(),
        }

    # Without SAUDADE_EXPECT_VOICE, building from source without faster_whisper still succeeds.
    monkeypatch.delenv("SAUDADE_EXPECT_VOICE", raising=False)
    exec(spec_code, make_spec_ns())

    # With SAUDADE_EXPECT_VOICE=1, missing faster_whisper aborts the build!
    monkeypatch.setenv("SAUDADE_EXPECT_VOICE", "1")
    with pytest.raises(SystemExit, match="faster_whisper"):
        exec(spec_code, make_spec_ns())

    # 3. `packaging/check_app.py` requires `why == "no_model"` when `SAUDADE_EXPECT_VOICE=1`,
    #    even if `faster_whisper` were missing from the test runner environment.
    check_path = repo_root / "packaging" / "check_app.py"
    mod_spec = importlib.util.spec_from_file_location("_check_app_test", check_path)
    assert mod_spec is not None and mod_spec.loader is not None
    check_mod = importlib.util.module_from_spec(mod_spec)
    mod_spec.loader.exec_module(check_mod)

    assert check_mod.expect_voice_engine({"SAUDADE_EXPECT_VOICE": "1"}, find_spec=lambda _: None) is True
    assert check_mod.expect_voice_engine({}, find_spec=lambda _: None) is False
    assert check_mod.voice_status_ok({"engine": {"why": "no_engine"}}, expect_voice=True) is False
    assert check_mod.voice_status_ok({"engine": {"why": "ok"}}, expect_voice=True) is False
    assert check_mod.voice_status_ok({"engine": {"why": "no_model"}}, expect_voice=True) is True
    assert check_mod.voice_status_ok({"engine": {"why": "no_engine"}}, expect_voice=False) is True


def test_non_importerror_on_engine_load_and_versioned_silero_vad_assets(tmp_path, monkeypatch):
    import functools

    # 1. Windows `ctypes.CDLL` inside `ctranslate2` raising `OSError` -> `no_engine` with code, never exception text!
    monkeypatch.delitem(sys.modules, "faster_whisper", raising=False)
    monkeypatch.delitem(sys.modules, "faster_whisper.utils", raising=False)
    real_import = builtins.__import__

    def dll_fail_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "faster_whisper" or name.startswith("faster_whisper."):
            raise OSError("WinError 126: The specified module C:\\secret\\ct2.dll could not be found")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", dll_fail_import)
    st_dll = voice_engine.status()
    assert st_dll == {
        "engine": "faster-whisper",
        "model": None,
        "ok": False,
        "why": "no_engine",
        "reason": "load_failed",
    }
    assert "WinError" not in repr(st_dll) and "secret" not in repr(st_dll)
    assert voice_engine.installed_models() == []
    with pytest.raises(voice_engine.EngineUnavailableError) as exc_info:
        voice_engine.open_engine()
    assert exc_info.value.why == "no_engine" and exc_info.value.reason == "load_failed"
    monkeypatch.setattr(builtins, "__import__", real_import)

    # 2. `onnxruntime` raising `OSError` -> `no_engine` with `reason == "vad_load_failed"`.
    assets_dir = tmp_path / "assets"
    assets_dir.mkdir()
    (assets_dir / "silero_vad_v7.onnx").write_bytes(b"onnx-v7")
    snap_small = tmp_path / "snap-small"
    snap_small.mkdir()
    (snap_small / "model.bin").write_bytes(b"weights")

    fake_fw = types.ModuleType("faster_whisper")
    fake_fw.utils = SimpleNamespace(
        get_assets_path=lambda: str(assets_dir),
        download_model=lambda name, **kw: str(snap_small) if name == "small" else (_ for _ in ()).throw(FileNotFoundError(name)),
    )
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_fw)
    monkeypatch.delitem(sys.modules, "onnxruntime", raising=False)

    def ort_dll_fail(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "onnxruntime" or name.startswith("onnxruntime."):
            raise OSError("WinError 1114: onnxruntime DLL init routine failed")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", ort_dll_fail)
    st_ort = voice_engine.status()
    assert st_ort["why"] == "no_engine" and st_ort["reason"] == "vad_load_failed"
    monkeypatch.setattr(builtins, "__import__", real_import)

    # 3. With `onnxruntime` working, `silero_vad_v7.onnx` (not hardcoded v6!) is accepted!
    monkeypatch.setitem(sys.modules, "onnxruntime", types.ModuleType("onnxruntime"))
    assert voice_engine.status() == {"engine": "faster-whisper", "model": "small", "ok": True, "why": "ok"}

    # 4. `faster-whisper 1.1.x` style (`@lru_cache def get_vad_model()` referencing v5 encoder + decoder):
    #    asks the package's `vad.get_vad_model` and checks those exact files!
    (assets_dir / "silero_vad_v7.onnx").unlink()

    @functools.lru_cache
    def fake_v11_get_vad_model():
        enc = os.path.join(str(assets_dir), "silero_encoder_v5.onnx")
        dec = os.path.join(str(assets_dir), "silero_decoder_v5.onnx")
        return (enc, dec)

    fake_fw.vad = SimpleNamespace(get_vad_model=fake_v11_get_vad_model)
    (assets_dir / "silero_encoder_v5.onnx").write_bytes(b"enc-v5")
    # Missing decoder -> still `missing_vad_asset`
    st_half = voice_engine.status()
    assert st_half["why"] == "no_engine" and st_half["reason"] == "missing_vad_asset"

    # Both v5 encoder + decoder present (and NO v6 file) -> `ok`!
    (assets_dir / "silero_decoder_v5.onnx").write_bytes(b"dec-v5")
    assert voice_engine.status() == {"engine": "faster-whisper", "model": "small", "ok": True, "why": "ok"}

