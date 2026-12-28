"""Demo mode lifecycle, folder management (`<home>/demo/`), and sandbox guards.

Two demonstration bases can live (one at a time) inside `<real_root>/demo/`:
- `sample`: the showcase synthetic archive (`demo.generate(..., showcase=True)`),
  reading nothing from the user's real database;
- `disguised`: a synthetic archive generated strictly from the numerical/categorical
  `shape.json` of the user's database (Part 2).

While demo mode is active (`paths.DEMO_MODE` is True), `paths.ROOT` points to
`<real_root>/demo/` with its own `data/contacts.db`, `data/config.json`,
`data/memoria.db`, `data/fotos/`, and `data/contacts.db.web.key`. The real database
and its key are never read or opened by a server running in demo mode.
"""

from __future__ import annotations

import contextlib
import json
import multiprocessing
import os
import shutil
import stat
import time
from pathlib import Path

from . import i18n, paths
from .i18n import N_, t

META_FILE = "demo.json"
SHAPE_FILE = "shape.json"

STEP_LABELS = {
    "people": N_("Gerando pessoas e círculos inventados…"),
    "messages": N_("Escrevendo conversas e e-mails de exemplo…"),
    "building_people": N_("Reunindo identidades e calculando proximidade…"),
    "roles_and_circles": N_("Calculando círculos, papéis e empresas…"),
    "stories_and_topics": N_("Escrevendo histórias e temas…"),
    "search_index": N_("Montando índice de busca por palavras…"),
    "extract_shape": N_("Lendo o formato numérico da sua base…"),
    "check_leaks": N_("Verificando garantias de privacidade…"),
    "done": N_("Pronto."),
}


def active() -> bool:
    """True when this process is serving `<real_root>/demo/` in demonstration mode."""
    return bool(paths.DEMO_MODE)


def demo_folder(real_root: Path | None = None) -> Path:
    base = Path(real_root).resolve() if real_root is not None else Path(paths.REAL_ROOT).resolve()
    return base / "demo"


def read_info(folder: Path | None = None) -> dict | None:
    """Read `<demo>/demo.json` if a valid demo database is present there; else None."""
    target = Path(paths.ROOT) if (folder is None and active()) else (Path(folder) if folder is not None else demo_folder())
    db_file = target / "data" / "contacts.db"
    meta_file = target / META_FILE
    if not db_file.is_file():
        return None
    info: dict = {"kind": "sample", "lang": "pt", "built_at": None, "people": None, "scaled": None}
    if meta_file.is_file():
        with contextlib.suppress(OSError, ValueError, TypeError):
            loaded = json.loads(meta_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and loaded.get("kind") in ("sample", "disguised"):
                info.update(loaded)
    return info


def current_kind() -> str:
    """'sample' or 'disguised' when active (defaults to 'sample')."""
    info = read_info() if active() else None
    return info["kind"] if info and info.get("kind") in ("sample", "disguised") else "sample"


def can_switch_automatically(in_desktop: bool = False) -> bool:
    """Desktop app switches on every OS; terminal server uses `os.execv` on Unix/macOS."""
    return bool(in_desktop or os.name != "nt")


def meta_state(*, in_desktop: bool = False) -> bool | dict:
    """Payload for `GET /api/meta` -> `demo`: False in normal mode, truthy dict in demo mode."""
    if not active():
        return False
    info = read_info() or {"kind": "sample", "scaled": None}
    return {
        "active": True,
        "kind": info.get("kind") or "sample",
        "scaled": info.get("scaled"),
        "can_switch": can_switch_automatically(in_desktop),
    }


# ------------------------------------------------------------------ sandbox guards

def outbound_error() -> str:
    if current_kind() == "disguised":
        return t("Estes são seus dados disfarçados: consultas a serviços externos ficam desligadas na demonstração.")
    return t("Isto são dados de exemplo: consultas a serviços externos ficam desligadas na demonstração.")


def campaign_send_error() -> str:
    if current_kind() == "disguised":
        return t("Estes são seus dados disfarçados: o envio de mensagens e a exportação de campanhas ficam desligados na demonstração.")
    return t("Isto são dados de exemplo: o envio de mensagens e a exportação de campanhas ficam desligados na demonstração.")


def import_error() -> str:
    if current_kind() == "disguised":
        return t("Estes são seus dados disfarçados: a importação de arquivos fica desligada na demonstração. Volte aos seus dados para trazer arquivos.")
    return t("Isto são dados de exemplo: a importação de arquivos fica desligada na demonstração. Volte aos seus dados para trazer arquivos.")


def network_settings_error() -> str:
    if current_kind() == "disguised":
        return t("Estes são seus dados disfarçados: consultas online, outros endereços da interface e Ollama externo ficam desligados na demonstração.")
    return t("Isto são dados de exemplo: consultas online, outros endereços da interface e Ollama externo ficam desligados na demonstração.")


# ------------------------------------------------------------------ building `<real_root>/demo/`

def _unlock_and_retry(func, path, _exc) -> None:
    with contextlib.suppress(OSError):
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
    func(path)


def remove_tree(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path, onexc=_unlock_and_retry)


def _write_fresh_demo_config(demo_root: Path, lang: str, region: str) -> None:
    """Write brand-new preferences for the demo base (no API keys, no ollama_host, no web_hosts)."""
    cfg_dir = demo_root / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg = {
        "language": lang,
        "interface_language": lang,
        "default_region": region,
        "data_languages": [lang] if lang in ("pt", "en", "it", "es") else ["pt", "en"],
    }
    cfg_path = cfg_dir / "config.json"
    cfg_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if os.name != "nt":
        with contextlib.suppress(OSError):
            os.chmod(cfg_path, 0o600)


def _sample_worker(staging_str: str, lang: str, n_people: int | None, queue) -> None:
    """Child process entry point: builds the showcase demo strictly inside `staging_str`."""
    try:
        staging = Path(staging_str).resolve()
        (staging / "data").mkdir(parents=True, exist_ok=True)
        (staging / "sources").mkdir(parents=True, exist_ok=True)
        paths.activate_root(staging, demo=True, real_root=staging.parent)
        from . import demo
        from .demo_showcase import SHOWCASE_PEOPLE

        def _prog(done: int, total: int, code: str) -> None:
            if queue is not None:
                with contextlib.suppress(Exception):
                    queue.put(("progress", done, total, code))

        target_n = SHOWCASE_PEOPLE if n_people is None else n_people
        stats = demo.generate(
            staging / "data" / "contacts.db",
            n_people=target_n,
            quiet=True,
            lang=lang,
            showcase=True,
            on_progress=_prog,
        )
        _write_fresh_demo_config(staging, lang, demo.REGION.get(lang, "BR"))
        meta = {
            "kind": "sample",
            "lang": lang,
            "built_at": int(time.time()),
            "people": stats["people"],
            "scaled": None,
        }
        (staging / META_FILE).write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if queue is not None:
            queue.put(("done", meta))
    except BaseException as exc:
        if queue is not None:
            with contextlib.suppress(Exception):
                queue.put(("error", f"{type(exc).__name__}: {exc}"))
        raise


def _swap_staging_into_demo(staging: Path, target: Path) -> None:
    """Replace `target` (`<real_root>/demo`) with `staging`, preserving any existing demo web key."""
    old_key = target / "data" / "contacts.db.web.key"
    saved_key: bytes | None = None
    if old_key.is_file():
        with contextlib.suppress(OSError):
            saved_key = old_key.read_bytes()
    if saved_key:
        new_key = staging / "data" / "contacts.db.web.key"
        new_key.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            new_key.write_bytes(saved_key)
        else:
            new_key.unlink(missing_ok=True)
            with os.fdopen(os.open(new_key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                f.write(saved_key)
    remove_tree(target)
    os.replace(staging, target)


def build_sample(real_root: Path | None = None, *, lang: str | None = None,
                 n_people: int | None = None, on_progress=None, in_subprocess: bool = True) -> dict:
    """Build the showcase sample database in `<real_root>/demo/` without touching real `data/`."""
    base = Path(real_root).resolve() if real_root is not None else Path(paths.REAL_ROOT).resolve()
    base.mkdir(parents=True, exist_ok=True)
    chosen_lang = lang if lang in ("pt", "en") else ("en" if i18n.current() == "en" else "pt")
    target = base / "demo"
    staging = base / "demo.building"
    remove_tree(staging)

    try:
        if in_subprocess:
            ctx = multiprocessing.get_context("spawn")
            queue = ctx.Queue()
            proc = ctx.Process(target=_sample_worker, args=(str(staging), chosen_lang, n_people, queue))
            proc.start()
            result_meta: dict | None = None
            err_msg: str | None = None
            while proc.is_alive() or not queue.empty():
                try:
                    item = queue.get(timeout=0.15)
                except Exception:
                    continue
                if item[0] == "progress" and on_progress is not None:
                    _, done, total, code = item
                    label_key = STEP_LABELS.get(code, STEP_LABELS["people"])
                    on_progress(done, total, t(label_key))
                elif item[0] == "done":
                    result_meta = item[1]
                elif item[0] == "error":
                    err_msg = item[1]
            proc.join()
            queue.close()
            if proc.exitcode != 0 or result_meta is None:
                raise RuntimeError(err_msg or f"demo build failed (exit {proc.exitcode})")
        else:
            # In-process fallback (only for isolated tests that restore `paths` themselves).
            prev_root, prev_real, prev_demo = paths.ROOT, paths.REAL_ROOT, paths.DEMO_MODE
            try:
                _sample_worker(str(staging), chosen_lang, n_people, None)
            finally:
                paths.activate_root(prev_root, demo=prev_demo, real_root=prev_real)
            result_meta = json.loads((staging / META_FILE).read_text(encoding="utf-8"))

        _swap_staging_into_demo(staging, target)
        return result_meta
    except BaseException:
        remove_tree(staging)
        raise
