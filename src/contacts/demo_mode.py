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
import secrets
import shutil
import stat
import sys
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
    if real_root is None and active():
        return Path(paths.ROOT).resolve()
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

REMOVE_TRIES = 20      # times a folder in use is tried again before the error is shown
REMOVE_WAIT = 0.25     # seconds between those tries


def _unlock_and_retry(func, path, _exc) -> None:
    with contextlib.suppress(OSError):
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
    func(path)


def remove_tree(path: Path) -> None:
    """Delete a file or a whole folder. On Windows a file that some part of the program has
    not finished closing cannot be deleted yet: wait a moment for it, a few times, before
    giving up."""
    import gc

    for attempt in range(REMOVE_TRIES):
        try:
            if path.is_symlink() or path.is_file():
                path.unlink(missing_ok=True)
            elif path.is_dir():
                shutil.rmtree(path, onexc=_unlock_and_retry)
            return
        except PermissionError:
            if attempt == REMOVE_TRIES - 1:
                raise
            gc.collect()
            time.sleep(REMOVE_WAIT)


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
            from . import db, settings

            prev_root, prev_real, prev_demo = paths.ROOT, paths.REAL_ROOT, paths.DEMO_MODE
            prev_db, prev_cfg = Path(paths.DB), Path(paths.CONFIG)
            prev_own_env = {f"CONTACTS_{n}": os.environ.get(f"CONTACTS_{n}") for n in paths.OWN_BASE_NAMES}
            try:
                _sample_worker(str(staging), chosen_lang, n_people, None)
            finally:
                paths.activate_root(prev_root, demo=prev_demo, real_root=prev_real)
                for env_k, env_v in prev_own_env.items():
                    if env_v is not None:
                        os.environ[env_k] = env_v
                    else:
                        os.environ.pop(env_k, None)
                paths.DB = db.DB = prev_db
                paths.CONFIG = prev_cfg
                settings._PATH_CACHE.clear()
            result_meta = json.loads((staging / META_FILE).read_text(encoding="utf-8"))

        _swap_staging_into_demo(staging, target)
        return result_meta
    except BaseException:
        remove_tree(staging)
        raise


# How many times a disguised base is drawn before giving up. Every draw is checked in full; a
# draw that fails the check is deleted, never kept, and the next one starts from nothing.
DRAWS = 3


def _compact_generated(staging: Path) -> None:
    """Rewrite every generated database without the pages freed along the way and without a
    pending journal, so that what the final check reads value by value is all the file holds."""
    import sqlite3

    for path in sorted(staging.rglob("*.db")):
        con = sqlite3.connect(path, isolation_level=None)
        try:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            con.execute("VACUUM")
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            con.close()


def _verify_zero_leaks(real_db: Path, real_cfg: Path | None, staging: Path) -> None:
    """Re-open `real_db` read-only and verify zero byte-level leaks across `staging`."""
    from . import db, shape as shape_mod

    ro_check = db.read_only(real_db)
    try:
        n_leaks = shape_mod.leaks(ro_check, staging, config_path=real_cfg)
    finally:
        ro_check.close()
    if n_leaks > 0:
        remove_tree(staging)
        raise shape_mod.ShapeLeakError(n_leaks)


def _disguised_worker(
    real_db_str: str,
    real_cfg_str: str,
    staging_str: str,
    seed: int,
    max_people: int,
    max_messages: int,
    queue,
    local_progress=None,
) -> None:
    """Child process entry point: extracts `shape.json` + salted `avoid` read-only, closes the
    real database, generates the invented base inside `staging_str`, and scans every file byte
    for leaks before succeeding."""
    from . import db, demo, relations, shape as shape_mod

    def _emit_prog(done: int, total: int, code: str) -> None:
        if queue is not None:
            with contextlib.suppress(Exception):
                queue.put(("progress", done, total, code))
        elif local_progress is not None:
            label_key = STEP_LABELS.get(code, STEP_LABELS["people"])
            local_progress(done, total, t(label_key))

    staging = Path(staging_str).resolve()
    real_db = Path(real_db_str).resolve()
    real_cfg = Path(real_cfg_str).resolve() if real_cfg_str else None
    try:
        _emit_prog(0, 8, "extract_shape")
        if not real_db.is_file():
            raise shape_mod.ShapeTooSmallError(0, shape_mod.MIN_PEOPLE)

        (staging / "data").mkdir(parents=True, exist_ok=True)
        (staging / "sources").mkdir(parents=True, exist_ok=True)
        shape_path = staging / SHAPE_FILE

        # 1. Open real DB strictly read-only, extract shape, write & re-read shape.json, build salted `avoid`, then CLOSE!
        ro_con = db.read_only(real_db)
        try:
            if not shape_mod.has_real_data(ro_con):
                raise shape_mod.ShapeTooSmallError(0, shape_mod.MIN_PEOPLE)
            extracted = shape_mod.extract(ro_con, max_people=max_people, config_path=real_cfg)
            shape_path.write_text(json.dumps(extracted, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            checked = shape_mod.check(json.loads(shape_path.read_text(encoding="utf-8")))
            avoid = shape_mod.build_avoid(ro_con, config_path=real_cfg)
        finally:
            ro_con.close()

        # 2. Switch process paths strictly into `staging` before generating anything.
        paths.activate_root(staging, demo=True, real_root=staging.parent)
        shape_text = shape_path.read_text(encoding="utf-8")

        def _gen_prog(step_idx: int, _step_tot: int, code: str) -> None:
            if code != "done":
                _emit_prog(min(6, 1 + int(step_idx)), 8, code)

        meta: dict = {}
        for draw in range(DRAWS):
            if draw:
                # The base just drawn was thrown away (something in it looked like something
                # real, or no free name was left): start from an empty folder and draw again.
                remove_tree(staging)
                (staging / "data").mkdir(parents=True, exist_ok=True)
                (staging / "sources").mkdir(parents=True, exist_ok=True)
                shape_path.write_text(shape_text, encoding="utf-8")
            relations._READY.clear()
            try:
                stats = demo.generate_from_shape(
                    staging / "data" / "contacts.db",
                    checked,
                    seed=seed + draw * 7919,
                    avoid=avoid,
                    max_people=max_people,
                    max_messages=max_messages,
                    quiet=True,
                    on_progress=None if draw else _gen_prog,
                )
                _write_fresh_demo_config(staging, stats["lang"], stats["region"])
                meta = {
                    "kind": "disguised",
                    "lang": stats["lang"],
                    "built_at": int(time.time()),
                    "people": stats["people"],
                    "messages": stats["messages"],
                    "scaled": stats["scaled"],
                }
                (staging / META_FILE).write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

                # 3. Re-open real DB read-only ONLY for the final leak scan over `staging`.
                _emit_prog(7, 8, "check_leaks")
                _compact_generated(staging)
                _verify_zero_leaks(real_db, real_cfg, staging)
                break
            except (shape_mod.ShapeLeakError, shape_mod.ShapeExhaustedError):
                if draw == DRAWS - 1:
                    raise

        _emit_prog(8, 8, "done")
        if queue is not None:
            queue.put(("done", meta))
    except shape_mod.ShapeTooSmallError as exc:
        remove_tree(staging)
        if queue is not None:
            with contextlib.suppress(Exception):
                queue.put(("too_small", exc.n_people, exc.minimum))
            sys.exit(2)
        raise
    except shape_mod.ShapeLeakError as exc:
        remove_tree(staging)
        if queue is not None:
            with contextlib.suppress(Exception):
                queue.put(("leak", exc.count))
            sys.exit(2)
        raise
    except shape_mod.ShapeExhaustedError as exc:
        remove_tree(staging)
        if queue is not None:
            with contextlib.suppress(Exception):
                queue.put(("exhausted", exc.kind))
            sys.exit(2)
        raise
    except BaseException as exc:
        remove_tree(staging)
        if queue is not None:
            with contextlib.suppress(Exception):
                queue.put(("error", type(exc).__name__))
        raise


def resolve_real_base(
    real_root: Path | None = None,
    *,
    real_db: Path | None = None,
    real_config: Path | None = None,
) -> tuple[Path, Path, Path]:
    """Return `(real_root, real_db, real_config)` honoring custom `CONTACTS_DB` / `CONTACTS_CONFIG`."""
    from . import db

    base = Path(real_root).resolve() if real_root is not None else Path(paths.REAL_ROOT).resolve()
    if real_db is not None:
        src_db = Path(real_db).resolve()
    elif not active() and (
        os.environ.get("CONTACTS_DB")
        or real_root is None
        or Path(paths.REAL_ROOT).resolve() == base
    ):
        src_db = Path(db.DB).resolve()
    elif active() and os.environ.get("CONTACTS_REAL_DB"):
        src_db = Path(os.environ["CONTACTS_REAL_DB"]).resolve()
    else:
        src_db = (base / "data" / "contacts.db").resolve()

    if real_config is not None:
        src_cfg = Path(real_config).resolve()
    elif not active() and os.environ.get("CONTACTS_CONFIG"):
        src_cfg = Path(os.environ["CONTACTS_CONFIG"]).resolve()
    elif active() and os.environ.get("CONTACTS_REAL_CONFIG"):
        src_cfg = Path(os.environ["CONTACTS_REAL_CONFIG"]).resolve()
    elif not active() and Path(db.DB).resolve() == src_db:
        src_cfg = Path(paths.CONFIG).resolve()
    else:
        src_cfg = paths.config_for(src_db).resolve()

    return base, src_db, src_cfg


def build_disguised(
    real_root: Path | None = None,
    *,
    real_db: Path | None = None,
    real_config: Path | None = None,
    seed: int | None = None,
    max_people: int | None = None,
    max_messages: int | None = None,
    on_progress=None,
    in_subprocess: bool = True,
) -> dict:
    """Build `<real_root>/demo/` from the numeric `shape.json` of the active real database."""
    from . import db, settings, shape as shape_mod

    base, src_db, src_cfg = resolve_real_base(real_root, real_db=real_db, real_config=real_config)
    base.mkdir(parents=True, exist_ok=True)
    chosen_seed = int(seed) if seed is not None else (secrets.randbelow(1_000_000) + 1)
    cap_people = int(max_people) if max_people is not None else shape_mod.DEFAULT_MAX_PEOPLE
    cap_messages = int(max_messages) if max_messages is not None else shape_mod.DEFAULT_MAX_MESSAGES

    target = base / "demo"
    staging = base / "demo.building"
    remove_tree(staging)

    try:
        if in_subprocess:
            ctx = multiprocessing.get_context("spawn")
            queue = ctx.Queue()
            proc = ctx.Process(
                target=_disguised_worker,
                args=(
                    str(src_db),
                    str(src_cfg) if src_cfg else "",
                    str(staging),
                    chosen_seed,
                    cap_people,
                    cap_messages,
                    queue,
                ),
            )
            proc.start()
            result_meta: dict | None = None
            err_item: tuple | None = None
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
                elif item[0] in ("too_small", "leak", "exhausted", "error"):
                    err_item = item
            proc.join()
            queue.close()
            if err_item is not None:
                if err_item[0] == "too_small":
                    raise shape_mod.ShapeTooSmallError(err_item[1], err_item[2])
                if err_item[0] == "leak":
                    raise shape_mod.ShapeLeakError(err_item[1])
                if err_item[0] == "exhausted":
                    raise shape_mod.ShapeExhaustedError(err_item[1])
                raise RuntimeError(f"disguised demo build failed ({err_item[1]})")
            if proc.exitcode != 0 or result_meta is None:
                raise RuntimeError(f"disguised demo build failed (exit {proc.exitcode})")
        else:
            prev_root, prev_real, prev_demo = paths.ROOT, paths.REAL_ROOT, paths.DEMO_MODE
            prev_db, prev_cfg = Path(paths.DB), Path(paths.CONFIG)
            prev_own_env = {f"CONTACTS_{n}": os.environ.get(f"CONTACTS_{n}") for n in paths.OWN_BASE_NAMES}
            try:
                _disguised_worker(
                    str(src_db),
                    str(src_cfg) if src_cfg else "",
                    str(staging),
                    chosen_seed,
                    cap_people,
                    cap_messages,
                    None,
                    local_progress=on_progress,
                )
            finally:
                paths.activate_root(prev_root, demo=prev_demo, real_root=prev_real)
                for env_k, env_v in prev_own_env.items():
                    if env_v is not None:
                        os.environ[env_k] = env_v
                    else:
                        os.environ.pop(env_k, None)
                paths.DB = db.DB = prev_db
                paths.CONFIG = prev_cfg
                settings._PATH_CACHE.clear()
            result_meta = json.loads((staging / META_FILE).read_text(encoding="utf-8"))

        _swap_staging_into_demo(staging, target)
        return result_meta
    except BaseException:
        remove_tree(staging)
        raise
