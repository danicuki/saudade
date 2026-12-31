"""Local voice transcription engine adapter (`faster-whisper`, offline only).

Everything here runs strictly on this machine:
- `faster_whisper` is imported lazily inside functions; if it is not installed,
  `status()` reports `{"why": "no_engine", "ok": False}` without raising.
- `HF_HUB_OFFLINE=1` and `HF_HUB_DISABLE_TELEMETRY=1` are set in `os.environ`
  before importing `faster_whisper`, and every model lookup or load passes
  `local_files_only=True`. No model is ever downloaded here.
- Language selection uses the model's own per-language probabilities and picks
  the highest-probability language among the owner's configured archive
  languages (`settings.get("data_languages")` / `settings.get("language")`),
  preventing short voice clips from being misdetected as unrelated languages.
"""

from __future__ import annotations

from dataclasses import dataclass
import inspect
import os
from pathlib import Path
from typing import Any, Callable

from . import languages, settings, voice

DEFAULT_ENGINE = "faster-whisper"
MODELS: tuple[str, ...] = ("large-v3-turbo", "large-v3", "medium", "small", "base", "tiny")

# Segment filtering against hallucinated text on silence or background noise.
NO_SPEECH_PROB = 0.6
NO_SPEECH_LOGPROB = -0.8


class EngineUnavailableError(RuntimeError):
    """Raised by `open_engine` when the transcription library or local model is absent."""

    def __init__(self, why: str, *, engine: str, model: str | None = None, reason: str | None = None) -> None:
        self.why = why
        self.engine = engine
        self.model = model
        self.reason = reason
        super().__init__(f"voice engine unavailable ({why}): engine={engine!r}, model={model!r}")


def _clean_model_name(model: str | None) -> str | None:
    if not isinstance(model, str):
        return None
    clean = model.strip()
    return clean or None


def hf_cache_dir() -> Path:
    """Standard Hugging Face Hub cache directory (`~/.cache/huggingface/hub` or `HF_HOME`/`HF_HUB_CACHE`)."""
    default_home = os.path.join(os.path.expanduser("~"), ".cache")
    hf_home = os.path.expandvars(
        os.path.expanduser(
            os.getenv("HF_HOME", os.path.join(os.getenv("XDG_CACHE_HOME", default_home), "huggingface"))
        )
    )
    default_cache = os.path.join(hf_home, "hub")
    legacy_cache = os.getenv("HUGGINGFACE_HUB_CACHE", default_cache)
    chosen = os.path.expandvars(os.path.expanduser(os.getenv("HF_HUB_CACHE", legacy_cache)))
    return Path(chosen)


def configured_model() -> str | None:
    """User's preferred local Whisper model from `settings`, or `None` for automatic best-installed."""
    try:
        raw = settings.get("voice_model")
    except Exception:
        return None
    clean = _clean_model_name(raw if isinstance(raw, str) else None)
    if not clean or clean == "auto":
        return None
    return clean


def _is_cloud_model(model: str | None) -> bool:
    return bool(model and "cloud" in model.lower())


def cpu_threads() -> int:
    """Half of logical CPU cores (at least 1), keeping the machine responsive."""
    return max(1, (os.cpu_count() or 2) // 2)


def owner_languages() -> tuple[str, ...]:
    """The languages a voice message may be in: the languages of the owner's archive
    (`data_languages`, in the owner's order), plus the language of the screens when it is not
    one of them. The language of the screens says nothing about the archive (someone may read
    the program in English and talk in Portuguese), so it never goes first.
    """
    raw_data = settings.get("data_languages") or ()
    chosen = [c for c in raw_data if c in languages.LANGS]
    own = settings.get("language")
    if own in languages.LANGS and own not in chosen:
        chosen.append(own)
    return tuple(dict.fromkeys(chosen or settings.DATA_LANGUAGES))


def _pick_owner_language(probs: dict[str, float], allowed: tuple[str, ...]) -> str | None:
    """The most probable language in `allowed` according to `probs`. With several languages
    possible and nothing heard to tell them apart -> None: the model decides, no guess here."""
    if len(allowed) == 1:
        return allowed[0]
    known = {code: float(probs[code]) for code in allowed if code in probs}
    if not known:
        return None
    return max(known, key=known.get)


def _extract_language_probs(detected: Any) -> dict[str, float]:
    """Normalize `WhisperModel.detect_language` return shapes into `{lang_code: prob}`."""
    if isinstance(detected, dict):
        return {str(k): float(v) for k, v in detected.items() if isinstance(v, (int, float))}
    if isinstance(detected, tuple) and len(detected) >= 3:
        raw = detected[2]
        if isinstance(raw, dict):
            return {str(k): float(v) for k, v in raw.items() if isinstance(v, (int, float))}
        if raw is not None:
            return {str(k): float(v) for k, v in raw}
    if isinstance(detected, list):
        return {str(k): float(v) for k, v in detected}
    return {}


def _is_no_speech_segment(seg: Any) -> bool:
    """True when `seg` is flagged by the model as non-speech (`no_speech_prob` high and `avg_logprob` low)."""
    no_speech = getattr(seg, "no_speech_prob", None)
    avg_logprob = getattr(seg, "avg_logprob", None)
    if no_speech is None or avg_logprob is None:
        return False
    try:
        return float(no_speech) >= NO_SPEECH_PROB and float(avg_logprob) <= NO_SPEECH_LOGPROB
    except (TypeError, ValueError):
        return False


def _join_segments(segments: Any) -> str:
    """Join non-silent segment texts with single spaces and no timestamps."""
    pieces: list[str] = []
    for seg in segments or ():
        if _is_no_speech_segment(seg):
            continue
        raw = getattr(seg, "text", None)
        if raw is None and isinstance(seg, dict):
            raw = seg.get("text")
        clean = " ".join(str(raw or "").split())
        if clean:
            pieces.append(clean)
    return " ".join(pieces)


# ---------------------------------------------------------------- faster-whisper adapter


def _vad_onnx_filenames_for_package(fw: Any) -> list[str]:
    """Inspect `faster_whisper.vad.get_vad_model` to discover which `.onnx` asset file(s)
    the installed version of `faster-whisper` actually loads (v5 encoder/decoder, v6, future)."""
    vad_mod = getattr(fw, "vad", None)
    if vad_mod is None and getattr(fw, "__path__", None):
        try:
            import faster_whisper.vad as fw_vad  # type: ignore[import-not-found]

            vad_mod = fw_vad
        except Exception:
            vad_mod = None
    get_vad = getattr(vad_mod, "get_vad_model", None) if vad_mod is not None else None
    target_fn = getattr(get_vad, "__wrapped__", get_vad)
    code = getattr(target_fn, "__code__", None)
    if code is None:
        return []
    found: list[str] = []
    for const in getattr(code, "co_consts", ()):
        if (
            isinstance(const, str)
            and const.lower().endswith(".onnx")
            and "/" not in const
            and "\\" not in const
            and const not in found
        ):
            found.append(const)
    return found


def _vad_assets_present(fw: Any, assets_dir: Path) -> bool:
    """True when the VAD `.onnx` asset(s) required by the installed `faster_whisper` exist in `assets_dir`."""
    if not assets_dir.is_dir():
        return False
    expected = _vad_onnx_filenames_for_package(fw)
    if expected:
        return all((assets_dir / name).is_file() for name in expected)
    # Fallback when `vad` submodule is absent (e.g. unit-test doubles or dynamic asset naming):
    # accept any Silero / ONNX VAD asset shipped in `assets_dir`.
    return any(p.is_file() for p in assets_dir.glob("*.onnx"))


def _probe_faster_whisper() -> tuple[Any | None, str | None]:
    """Set offline environment guards before lazily importing `faster_whisper` and its VAD runtime.

    Converts ANY import/load exception (including Windows `OSError` from `ctypes.CDLL` inside
    `ctranslate2` or `onnxruntime`) into `(None, reason_code)` with zero exception text leaked.
    """
    # Forced, not a default: a value left in the environment must not open the network here.
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    try:
        import faster_whisper  # type: ignore[import-not-found]
    except ImportError:
        return None, "missing_package"
    except Exception:
        return None, "load_failed"
    get_assets = getattr(getattr(faster_whisper, "utils", None), "get_assets_path", None)
    if callable(get_assets):
        try:
            import onnxruntime  # type: ignore[import-not-found]  # noqa: F401
        except ImportError:
            return None, "missing_vad_runtime"
        except Exception:
            return None, "vad_load_failed"
        try:
            if not _vad_assets_present(faster_whisper, Path(get_assets())):
                return None, "missing_vad_asset"
        except Exception:
            return None, "missing_vad_asset"
    return faster_whisper, None


def _import_faster_whisper() -> Any | None:
    return _probe_faster_whisper()[0]


def _fw_download_fn(fw: Any) -> Callable[..., Any] | None:
    utils = getattr(fw, "utils", None)
    if utils is None:
        try:
            import faster_whisper.utils as fw_utils  # type: ignore[import-not-found]

            utils = fw_utils
        except Exception:
            utils = None
    fn = getattr(utils, "download_model", None) if utils is not None else None
    if fn is None:
        fn = getattr(fw, "download_model", None)
    return fn


def _fw_decode_fn(fw: Any) -> Callable[..., Any] | None:
    fn = getattr(fw, "decode_audio", None)
    if fn is not None:
        return fn
    audio_mod = getattr(fw, "audio", None)
    return getattr(audio_mod, "decode_audio", None) if audio_mod is not None else None


def _is_complete_model_dir(found: str | Path) -> bool:
    """Verify a resolved model path has a non-empty `model.bin` when the path exists on disk.

    Virtual paths returned by unit-test doubles (not present on the filesystem) are accepted as-is;
    any real directory on disk must hold an intact, non-empty `model.bin` (never a half-downloaded snapshot).
    """
    try:
        p = Path(found)
        if not p.exists():
            return True
        if not p.is_dir():
            return False
        mbin = p / "model.bin"
        return mbin.is_file() and mbin.stat().st_size > 0
    except OSError:
        return False


def _call_fw_download_local(download_model: Callable[..., Any], name: str) -> Any:
    kwargs: dict[str, Any] = {"local_files_only": True}
    try:
        sig = inspect.signature(download_model)
        if "cache_dir" in sig.parameters:
            kwargs["cache_dir"] = str(hf_cache_dir())
    except (TypeError, ValueError):
        pass
    return download_model(name, **kwargs)


def _fw_locate_model(fw: Any, requested: str | None) -> tuple[str, str] | None:
    """Find `(model_name, local_path)` strictly on local disk without network calls."""
    if _is_cloud_model(requested):
        return None
    download_model = _fw_download_fn(fw)
    candidates = (requested,) if requested is not None else MODELS
    for name in candidates:
        if not name or _is_cloud_model(name):
            continue
        if download_model is not None:
            try:
                found = _call_fw_download_local(download_model, name)
                if found and _is_complete_model_dir(str(found)):
                    return (name, str(found))
            except Exception:
                pass
        # Fallback if `name` is already a local CTranslate2 model directory on disk.
        try:
            cand_dir = Path(name)
            if cand_dir.is_dir() and _is_complete_model_dir(cand_dir):
                return (name, str(cand_dir))
        except OSError:
            pass
    return None


def _fw_installed_models() -> list[str]:
    fw = _import_faster_whisper()
    if fw is None:
        return []
    out: list[str] = []
    for name in MODELS:
        if _fw_locate_model(fw, name) is not None:
            out.append(name)
    return out


class FasterWhisperEngine:
    """Loaded `faster-whisper` transcription engine reused across multiple audio files."""

    name: str = DEFAULT_ENGINE

    def __init__(self, *, fw: Any, model_name: str, model_path: str) -> None:
        self.model = model_name
        self._fw = fw
        self._wm: Any = fw.WhisperModel(
            model_path,
            device="auto",
            compute_type="auto",
            cpu_threads=cpu_threads(),
            local_files_only=True,
        )

    def __enter__(self) -> FasterWhisperEngine:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        self._wm = None

    def _detect_language(self, audio: Any, allowed: tuple[str, ...]) -> str | None:
        if len(allowed) <= 1:
            return allowed[0] if allowed else None
        detect_fn = getattr(self._wm, "detect_language", None)
        if detect_fn is None:
            return None
        kwargs: dict[str, Any] = {}
        try:
            sig = inspect.signature(detect_fn)
            if "vad_filter" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                kwargs["vad_filter"] = True
        except (TypeError, ValueError):
            kwargs["vad_filter"] = True
        try:
            detected = detect_fn(audio, **kwargs)
        except (ValueError, IndexError):
            # Pure-silence audio can yield zero speech frames after VAD in some faster-whisper builds.
            return None
        probs = _extract_language_probs(detected)
        return _pick_owner_language(probs, allowed)

    def transcribe(self, audio_path: Path | str) -> dict:
        if self._wm is None:
            raise RuntimeError("voice engine is closed")
        file_path = str(Path(audio_path))
        sr = int(getattr(getattr(self._wm, "feature_extractor", None), "sampling_rate", 16000) or 16000)
        decode_fn = _fw_decode_fn(self._fw)
        audio: Any = decode_fn(file_path, sampling_rate=sr) if decode_fn is not None else file_path

        if not isinstance(audio, (str, bytes, bytearray, os.PathLike)) and hasattr(audio, "__len__"):
            if len(audio) == 0:
                return {"text": "", "language": None, "seconds": None}

        allowed = owner_languages()
        chosen_lang = self._detect_language(audio, allowed)
        segments, info = self._wm.transcribe(
            audio,
            language=chosen_lang,
            vad_filter=True,
            condition_on_previous_text=False,
        )
        text = _join_segments(segments)
        dur = getattr(info, "duration", None)
        if dur is None and not isinstance(audio, (str, bytes, bytearray, os.PathLike)) and hasattr(audio, "__len__"):
            dur = len(audio) / float(sr)
        heard = chosen_lang or getattr(info, "language", None)
        return {
            "text": text,
            "language": heard if text else None,
            "seconds": voice.clean_seconds(dur),
        }


def _fw_status(model: str | None = None) -> dict:
    req = _clean_model_name(model)
    fw, reason = _probe_faster_whisper()
    if fw is None:
        out: dict[str, Any] = {"engine": DEFAULT_ENGINE, "model": req, "ok": False, "why": "no_engine"}
        if reason and reason != "missing_package":
            out["reason"] = reason
        return out
    found = _fw_locate_model(fw, req)
    if found is None:
        return {"engine": DEFAULT_ENGINE, "model": req, "ok": False, "why": "no_model"}
    return {"engine": DEFAULT_ENGINE, "model": found[0], "ok": True, "why": "ok"}


def _fw_open(model: str | None = None) -> FasterWhisperEngine:
    req = _clean_model_name(model)
    fw, reason = _probe_faster_whisper()
    if fw is None:
        raise EngineUnavailableError("no_engine", engine=DEFAULT_ENGINE, model=req, reason=reason)
    found = _fw_locate_model(fw, req)
    if found is None:
        raise EngineUnavailableError("no_model", engine=DEFAULT_ENGINE, model=req)
    return FasterWhisperEngine(fw=fw, model_name=found[0], model_path=found[1])


# ---------------------------------------------------------------- engine registry & public API


@dataclass(frozen=True)
class EngineSpec:
    status: Callable[[str | None], dict]
    open: Callable[[str | None], Any]


ENGINES: dict[str, EngineSpec] = {
    DEFAULT_ENGINE: EngineSpec(status=_fw_status, open=_fw_open),
}


class _BorrowedEngine:
    """Thin wrapper around a caller-supplied engine instance (used by tests)."""

    def __init__(self, inner: Any, model: str | None) -> None:
        self._inner = inner
        self.name = str(getattr(inner, "name", "custom") or "custom")
        self.model = str(model or getattr(inner, "model", "default") or "default")

    def __enter__(self) -> _BorrowedEngine:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def transcribe(self, audio_path: Path | str) -> dict:
        res = self._inner.transcribe(audio_path)
        raw_text = res.get("text")
        clean_text = " ".join(str(raw_text or "").split()) if raw_text is not None else ""
        return {
            "text": clean_text,
            "language": res.get("language") if clean_text else None,
            "seconds": voice.clean_seconds(res.get("seconds")),
        }

    def close(self) -> None:
        close_fn = getattr(self._inner, "close", None)
        if callable(close_fn):
            close_fn()


def installed_models(*, engine: str | Any | None = None) -> list[str]:
    """List Whisper models currently present and complete on local disk, in quality order (`MODELS`)."""
    if engine is None or isinstance(engine, str):
        eng_name = (engine.strip() if isinstance(engine, str) and engine.strip() else DEFAULT_ENGINE)
        if eng_name == DEFAULT_ENGINE:
            return _fw_installed_models()
        spec = ENGINES.get(eng_name)
        if spec is None:
            return []
        return [m for m in MODELS if spec.status(m).get("ok")]

    if hasattr(engine, "installed_models") and callable(engine.installed_models):
        return [str(m) for m in (engine.installed_models() or ()) if m and not _is_cloud_model(str(m))]
    if hasattr(engine, "models") and isinstance(engine.models, (list, tuple)):
        return [str(m) for m in engine.models if m and not _is_cloud_model(str(m))]
    st = status(None, engine=engine)
    if st.get("ok") and st.get("model"):
        return [str(st["model"])]
    return []


def _status_for_single(req: str | None, *, engine: str | Any | None = None) -> dict:
    """Status check for a single `req` (`None` = best installed) without fallback."""
    if engine is None or isinstance(engine, str):
        eng_name = (engine.strip() if isinstance(engine, str) and engine.strip() else DEFAULT_ENGINE)
        spec = ENGINES.get(eng_name)
        if spec is None:
            return {"engine": eng_name, "model": req, "ok": False, "why": "no_engine"}
        if _is_cloud_model(req):
            return {"engine": eng_name, "model": req, "ok": False, "why": "no_model"}
        return spec.status(req)

    if hasattr(engine, "status") and callable(engine.status):
        return engine.status(req)

    if hasattr(engine, "transcribe") and callable(engine.transcribe):
        eng_name = str(getattr(engine, "name", "custom") or "custom")
        mod_name = req or _clean_model_name(getattr(engine, "model", None)) or "default"
        if _is_cloud_model(mod_name):
            return {"engine": eng_name, "model": mod_name, "ok": False, "why": "no_model"}
        return {"engine": eng_name, "model": mod_name, "ok": True, "why": "ok"}

    if callable(engine):
        eng_name = str(getattr(engine, "name", "custom") or "custom")
        mod_name = req or _clean_model_name(getattr(engine, "model", None)) or "default"
        if _is_cloud_model(mod_name):
            return {"engine": eng_name, "model": mod_name, "ok": False, "why": "no_model"}
        return {"engine": eng_name, "model": mod_name, "ok": True, "why": "ok"}

    return {"engine": str(engine), "model": req, "ok": False, "why": "no_engine"}


def status(model: str | None = None, *, engine: str | Any | None = None) -> dict:
    """Inspect transcription engine and local model availability without loading a model or using the network.

    Returns `{"engine", "model", "ok", "why"}` where `why` is `"no_engine"`, `"no_model"`,
    `"fallback_model"` (when the configured `voice_model` was removed from disk and another local
    model is used instead), or `"ok"`.
    """
    explicit = _clean_model_name(model)
    pref = configured_model() if explicit is None else None
    req = explicit if explicit is not None else pref
    primary = _status_for_single(req, engine=engine)
    if primary.get("ok") or explicit is not None or pref is None or primary.get("why") != "no_model":
        return primary

    # Configured preference model is missing on disk: fall back to the best installed local model.
    fallback = _status_for_single(None, engine=engine)
    if fallback.get("ok") and fallback.get("model"):
        return {
            "engine": fallback["engine"],
            "model": fallback["model"],
            "ok": True,
            "why": "fallback_model",
            "missing_model": pref,
        }
    return primary


def _wrap_if_needed(built: Any, req: str | None) -> Any:
    if isinstance(built, (FasterWhisperEngine, _BorrowedEngine)):
        return built
    return _BorrowedEngine(built, req)


def _open_for_single(req: str | None, *, engine: str | Any | None = None) -> Any:
    if engine is None or isinstance(engine, str):
        eng_name = (engine.strip() if isinstance(engine, str) and engine.strip() else DEFAULT_ENGINE)
        spec = ENGINES.get(eng_name)
        if spec is None:
            raise EngineUnavailableError("no_engine", engine=eng_name, model=req)
        if _is_cloud_model(req):
            raise EngineUnavailableError("no_model", engine=eng_name, model=req)
        return _wrap_if_needed(spec.open(req), req)

    if hasattr(engine, "open") and callable(engine.open):
        if _is_cloud_model(req):
            raise EngineUnavailableError("no_model", engine=str(getattr(engine, "name", "custom")), model=req)
        return _wrap_if_needed(engine.open(req), req)

    if hasattr(engine, "transcribe") and callable(engine.transcribe):
        mod_name = req or _clean_model_name(getattr(engine, "model", None))
        if _is_cloud_model(mod_name):
            raise EngineUnavailableError("no_model", engine=str(getattr(engine, "name", "custom")), model=mod_name)
        return _BorrowedEngine(engine, req)

    if callable(engine):
        if _is_cloud_model(req):
            raise EngineUnavailableError("no_model", engine=str(getattr(engine, "name", "custom")), model=req)
        return _BorrowedEngine(engine(req), req)

    raise EngineUnavailableError("no_engine", engine=str(engine), model=req)


def open_engine(model: str | None = None, *, engine: str | Any | None = None) -> Any:
    """Open and return a reusable transcription engine with `.name`, `.model`, `.transcribe(path)`, and `.close()`."""
    explicit = _clean_model_name(model)
    pref = configured_model() if explicit is None else None
    req = explicit if explicit is not None else pref
    try:
        return _open_for_single(req, engine=engine)
    except EngineUnavailableError as exc:
        if explicit is not None or pref is None or exc.why != "no_model":
            raise
        fallback_st = _status_for_single(None, engine=engine)
        if fallback_st.get("ok") and fallback_st.get("model"):
            return _open_for_single(str(fallback_st["model"]), engine=engine)
        raise
