"""Pull the mbox (and Gmail settings) out of a Google Takeout zip.

Uses Python's zipfile because Info-ZIP's unzip 6.0 rejects large Zip64 Takeout
archives as "zip bombs". Member paths from the archive are never used as
destination paths: only known files are written, under fixed names.
"""

from __future__ import annotations

import time
import zipfile
from pathlib import Path

from .i18n import t
from .paths import MBOX, ROOT, SOURCES, TAKEOUT

CHUNK = 16 * 1024 * 1024


def find_zip() -> Path:
    """The Takeout zip, in the project folder or in data/takeout/."""
    zips = sorted({*ROOT.glob("*takeout*.zip"), *TAKEOUT.glob("*.zip")})
    if not zips:
        raise SystemExit(t("Nenhum zip de Takeout encontrado em {root} nem em {takeout}", root=ROOT, takeout=TAKEOUT))
    if len(zips) > 1:
        raise SystemExit(t("Mais de um zip de Takeout encontrado; passe o caminho com --zip"))
    return zips[0]


def _copy(z: zipfile.ZipFile, info: zipfile.ZipInfo, target: Path) -> None:
    if target.exists() and target.stat().st_size == info.file_size:
        print("  " + t("já extraído: {name}", name=target.name))
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".part")
    done, started, next_report = 0, time.monotonic(), 1 << 30
    with z.open(info) as src, open(tmp, "wb") as dst:
        while chunk := src.read(CHUNK):
            dst.write(chunk)
            done += len(chunk)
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
    out = []
    for folder in sorted(p for p in SOURCES.glob("gmail-*") if p.is_dir()):
        zips = sorted(folder.glob("*.zip"))
        if len(zips) > 1:
            raise SystemExit(t("Mais de um zip em {folder}: deixe só o da conta", folder=folder))
        if zips:
            out.append((zips[0], TAKEOUT / f"{folder.name}.mbox"))
    return out


def extract(zip_path: Path | None = None) -> Path:
    """The first account's mbox (the Takeout zip in the project folder or data/takeout/), and
    every other account's from sources/gmail-<conta>/."""
    TAKEOUT.mkdir(parents=True, exist_ok=True)
    if zip_path or not MBOX.exists():
        zip_path = zip_path or find_zip()
        with zipfile.ZipFile(zip_path) as z:
            info = _one_mbox(z)
            for other in z.infolist():
                if "/User Settings/" in other.filename and other.filename.endswith(".json"):
                    _copy(z, other, TAKEOUT / "settings" / Path(other.filename).name)
            _copy(z, info, MBOX)
    else:
        print("  " + t("já extraído: {name}", name=MBOX.name))
    for source, target in account_zips():
        try:
            with zipfile.ZipFile(source) as z:
                _copy(z, _one_mbox(z), target)
        except zipfile.BadZipFile:
            raise SystemExit(t("{name} não é um zip completo (o download ou a cópia terminou?)",
                               name=source.name)) from None
    return MBOX
