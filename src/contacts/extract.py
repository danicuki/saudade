"""Pull the mbox (and Gmail settings) out of a Google Takeout zip.

Uses Python's zipfile because Info-ZIP's unzip 6.0 rejects large Zip64 Takeout
archives as "zip bombs". Member paths from the archive are never used as
destination paths: only known files are written, under fixed names.
"""

from __future__ import annotations

import contextlib
import contextvars
import time
import zipfile
from collections.abc import Callable
from pathlib import Path

from . import paths, surface
from .i18n import N_, t
from .paths import MBOX, ROOT, SOURCES, TAKEOUT

CHUNK = 16 * 1024 * 1024
_ROOT_AT_IMPORT = ROOT
_TAKEOUT_AT_IMPORT = TAKEOUT
_MBOX_AT_IMPORT = MBOX
_SOURCES_AT_IMPORT = SOURCES
_PROGRESS: contextvars.ContextVar[Callable[[int, int], None] | None] = contextvars.ContextVar(
    "extract_progress", default=None
)


def _root_dir() -> Path:
    return Path(ROOT if ROOT != _ROOT_AT_IMPORT else paths.ROOT)


def _takeout_dir() -> Path:
    return Path(TAKEOUT if TAKEOUT != _TAKEOUT_AT_IMPORT else paths.TAKEOUT)


def _mbox_path() -> Path:
    return Path(MBOX if MBOX != _MBOX_AT_IMPORT else paths.MBOX)


def _sources_dir() -> Path:
    return Path(SOURCES if SOURCES != _SOURCES_AT_IMPORT else paths.SOURCES)


@contextlib.contextmanager
def using_progress(on_progress: Callable[[int, int], None] | None):
    token = _PROGRESS.set(on_progress)
    try:
        yield
    finally:
        _PROGRESS.reset(token)


def find_zip() -> Path:
    """The Takeout zip, in the project folder or in data/takeout/."""
    root = _root_dir()
    takeout = _takeout_dir()
    zips = sorted({*root.glob("*takeout*.zip"), *takeout.glob("*.zip")})
    if not zips:
        raise SystemExit(t("Nenhum zip de Takeout encontrado em {root} nem em {takeout}", root=root, takeout=takeout))
    if len(zips) > 1:
        raise SystemExit(surface.say(
            terminal=N_("Mais de um zip de Takeout encontrado; passe o caminho com --zip"),
            screen=N_(
                "Há mais de um arquivo .zip do Gmail guardado para a mesma conta: envie o arquivo certo de novo "
                "em Fontes → Adicionar dados, e ele fica no lugar dos outros."
            ),
        ))
    return zips[0]


def _copy(
    z: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    target: Path,
    on_bytes: Callable[[int], None] | None = None,
) -> None:
    if target.exists() and target.stat().st_size == info.file_size:
        print("  " + t("já extraído: {name}", name=target.name))
        if on_bytes:
            on_bytes(info.file_size)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".part")
    done, started, next_report = 0, time.monotonic(), 1 << 30
    with z.open(info) as src, open(tmp, "wb") as dst:
        while chunk := src.read(CHUNK):
            dst.write(chunk)
            done += len(chunk)
            if on_bytes:
                on_bytes(len(chunk))
            if done >= next_report:
                pct = 100 * done / max(info.file_size, 1)
                print(f"  {target.name}: {done / 2**30:.0f} GB ({pct:.0f}%)", flush=True)
                next_report += 1 << 30
    tmp.replace(target)   # over an older, shorter extraction too (rename refuses that on Windows)
    secs = time.monotonic() - started
    print("  " + t("extraído: {name} ({gb} GB em {secs}s)",
                   name=target.name, gb=f"{done / 2**30:.2f}", secs=f"{secs:.0f}"))


def _one_mbox(z: zipfile.ZipFile) -> zipfile.ZipInfo:
    # A zip made on a Mac carries "__MACOSX/._<name>" copies of each file's metadata: not mail.
    mboxes = [i for i in z.infolist() if i.filename.endswith(".mbox") and not i.filename.startswith("__MACOSX/")
              and not Path(i.filename).name.startswith("._")]
    if len(mboxes) != 1:
        raise SystemExit(t("Esperava 1 arquivo .mbox no zip, encontrei {n}", n=len(mboxes)))
    return mboxes[0]


def account_zips() -> list[tuple[Path, Path]]:
    """Other Gmail accounts: each `sources/gmail-<conta>/` holds that account's Takeout zip
    (the whole export or just the mail), extracted to data/takeout/gmail-<conta>.mbox."""
    sources = _sources_dir()
    takeout = _takeout_dir()
    out = []
    for folder in sorted(p for p in sources.glob("gmail-*") if p.is_dir()):
        zips = sorted(folder.glob("*.zip"))
        if len(zips) > 1:
            raise SystemExit(t("Mais de um zip em {folder}: deixe só o da conta", folder=folder))
        if zips:
            out.append((zips[0], takeout / f"{folder.name}.mbox"))
    return out


def extract(zip_path: Path | None = None, *, on_progress: Callable[[int, int], None] | None = None) -> Path:
    """The first account's mbox (the Takeout zip in the project folder or data/takeout/), and
    every other account's from sources/gmail-<conta>/."""
    cb = on_progress if on_progress is not None else _PROGRESS.get()
    takeout = _takeout_dir()
    mbox = _mbox_path()
    takeout.mkdir(parents=True, exist_ok=True)
    primary = zip_path or (find_zip() if not mbox.exists() else None)
    accounts = account_zips()

    total_bytes = 0
    if cb is not None:
        if primary is not None:
            with zipfile.ZipFile(primary) as z:
                info = _one_mbox(z)
                total_bytes += info.file_size
                for other in z.infolist():
                    if "/User Settings/" in other.filename and other.filename.endswith(".json"):
                        total_bytes += other.file_size
        for source, _ in accounts:
            try:
                with zipfile.ZipFile(source) as z:
                    total_bytes += _one_mbox(z).file_size
            except zipfile.BadZipFile:
                pass
        cb(0, total_bytes)

    done_bytes = 0

    def advance(n: int) -> None:
        nonlocal done_bytes
        done_bytes += n
        if cb is not None:
            cb(min(done_bytes, total_bytes) if total_bytes else done_bytes, total_bytes)

    if primary is not None:
        with zipfile.ZipFile(primary) as z:
            info = _one_mbox(z)
            for other in z.infolist():
                if "/User Settings/" in other.filename and other.filename.endswith(".json"):
                    _copy(z, other, takeout / "settings" / Path(other.filename).name, on_bytes=advance if cb else None)
            _copy(z, info, mbox, on_bytes=advance if cb else None)
    else:
        print("  " + t("já extraído: {name}", name=mbox.name))
    for source, target in accounts:
        try:
            with zipfile.ZipFile(source) as z:
                _copy(z, _one_mbox(z), target, on_bytes=advance if cb else None)
        except zipfile.BadZipFile:
            raise SystemExit(t("{name} não é um zip completo (o download ou a cópia terminou?)",
                               name=source.name)) from None
    if cb is not None:
        cb(total_bytes, total_bytes)
    return mbox
