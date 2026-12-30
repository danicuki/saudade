# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller recipe for the desktop app. From the repository root, with the `desktop`
dependency group installed:

    uv run --group desktop pyinstaller packaging/saudade.spec --noconfirm

Output: dist/Saudade/ (the app's folder: the windowed program `Saudade` and the terminal one
`saudade-cli` side by side) and, on macOS, dist/Saudade.app. See docs/DESKTOP.md.
"""
import importlib.util
import os
import sys
import tomllib
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
    copy_metadata,
)

ROOT = Path(SPECPATH).parent
PACKAGE = ROOT / "src" / "contacts"
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
ICONS = ROOT / "packaging" / "icons"
MAC = sys.platform == "darwin"
WINDOWS = sys.platform == "win32"

# What the program reads from beside its own modules: the pages, the English catalogs and any
# other file of the package that is not Python.
datas = [(str(path), str(Path("contacts") / path.relative_to(PACKAGE).parent))
         for path in PACKAGE.rglob("*")
         if path.is_file() and path.suffix not in (".py", ".pyc") and "__pycache__" not in path.parts]
datas += copy_metadata("saudade")   # the version the app shows

# Modules reached by name at run time (optional features, the routes each API file registers,
# and phonenumbers' lazily imported carrier/prefix/geocoder tables).
hidden = (
    collect_submodules("contacts")
    + collect_submodules("phonenumbers.data")
    + collect_submodules("phonenumbers.geodata")
    + ["phonenumbers.geocoder"]
)

excludes = ["tkinter", "pytest", "_pytest", "IPython", "matplotlib", "PyQt5", "PyQt6", "PySide2", "PySide6",
            "laya", "torch", "hf_xet"]

binaries = []
has_faster_whisper = importlib.util.find_spec("faster_whisper") is not None
if os.environ.get("SAUDADE_EXPECT_VOICE") == "1" and not has_faster_whisper:
    raise SystemExit("SAUDADE_EXPECT_VOICE=1 requires faster_whisper in the build environment")
if has_faster_whisper:
    datas += collect_data_files("faster_whisper")   # Silero VAD ONNX assets used by vad_filter=True
    for dist_name in ("faster-whisper", "huggingface-hub", "tokenizers", "tqdm"):
        datas += copy_metadata(dist_name)
    binaries += collect_dynamic_libs("ctranslate2")
    binaries += collect_dynamic_libs("onnxruntime")
    hidden += collect_submodules("faster_whisper")
    hidden += collect_submodules(
        "ctranslate2",
        filter=lambda name: not name.startswith(("ctranslate2.converters", "ctranslate2.specs")),
    )
    hidden += collect_submodules(
        "huggingface_hub",
        filter=lambda name: not name.startswith((
            "huggingface_hub.cli",
            "huggingface_hub.commands",
            "huggingface_hub.fastai",
            "huggingface_hub.keras",
        )),
    )
    hidden += ["av", "onnxruntime", "tokenizers"]


# UTF-8 everywhere: on Windows Python would otherwise read and write text in the system's old
# code page, and thirty years of mail are not written in one.
options = [("X utf8", None, "OPTION")]

icon = None
if WINDOWS:
    icon = str(ICONS / "saudade.ico")
elif MAC and (ROOT / "build" / "saudade.icns").is_file():   # made by packaging/macos/icns.sh
    icon = str(ROOT / "build" / "saudade.icns")

version_file = None
if WINDOWS:
    from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable,
                                                     VarFileInfo, VarStruct, VSVersionInfo)

    numbers = tuple(int(part) for part in (VERSION.split("+")[0].split(".") + ["0", "0", "0"])[:4] if part.isdigit())
    numbers = (numbers + (0, 0, 0, 0))[:4]
    version_file = VSVersionInfo(
        ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[StringFileInfo([StringTable("040904B0", [
            StringStruct("ProductName", "Saudade"),
            StringStruct("FileDescription", "Saudade"),
            StringStruct("FileVersion", VERSION),
            StringStruct("ProductVersion", VERSION),
            StringStruct("LegalCopyright", "AGPL-3.0-or-later"),
            StringStruct("OriginalFilename", "Saudade.exe"),
        ])]), VarFileInfo([VarStruct("Translation", [1033, 1200])])])

# One analysis for the two programs: they are the same code behind two doors.
both = Analysis([str(ROOT / "packaging" / "launch.py"), str(ROOT / "packaging" / "launch_cli.py")],
                pathex=[str(ROOT / "src")], binaries=binaries, datas=datas, hiddenimports=hidden,
                excludes=excludes, noarchive=False)
pyz = PYZ(both.pure)


def scripts_of(entry: str) -> list:
    """The start-up scripts of one program: the shared run-time hooks and its own entry."""
    other = {"launch", "launch_cli"} - {entry}
    return [script for script in both.scripts if script[0] not in other]


app_exe = EXE(pyz, scripts_of("launch"), options, exclude_binaries=True, name="Saudade", console=False,
              icon=icon, version=version_file, upx=False, disable_windowed_traceback=True)
cli_exe = EXE(pyz, scripts_of("launch_cli"), options, exclude_binaries=True, name="saudade-cli", console=True,
              icon=icon, version=version_file, upx=False)
folder = COLLECT(app_exe, cli_exe, both.binaries, both.datas, name="Saudade", upx=False)

if MAC:
    BUNDLE(folder, name="Saudade.app", icon=icon, bundle_identifier="org.saudade.app", version=VERSION,
           info_plist={
               "CFBundleDisplayName": "Saudade",
               "CFBundleShortVersionString": VERSION,
               "CFBundleVersion": VERSION,
               "NSHighResolutionCapable": True,
               "NSRequiresAquaSystemAppearance": False,
               "LSMinimumSystemVersion": "12.0",
               "LSApplicationCategoryType": "public.app-category.productivity",
               "LSMultipleInstancesProhibited": True,
               "NSHumanReadableCopyright": "Free software, AGPL-3.0-or-later",
               # The window shows pages served by this same program on 127.0.0.1, over plain http.
               "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
               # Shown by macOS the first time the app reaches a machine on the local network,
               # which happens only after the person accepts using their own Ollama elsewhere.
               "NSLocalNetworkUsageDescription": (
                   "Saudade reaches an Ollama server on your own private network only when you "
                   "choose that option."
               ),
           })
