"""Verify README media references, docs/media/ inventory, alt text, and tool isolation guards."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
MEDIA_DIR = ROOT / "docs" / "media"

_MEDIA_REF_RE = re.compile(r"(?<![A-Za-z0-9_./-])docs/media/([A-Za-z0-9_.-]+)")
_HTML_IMG_RE = re.compile(r"<img\b[^>]*\bsrc=[\"']docs/media/[^\"']+[\"'][^>]*>", re.I)
_MD_IMG_RE = re.compile(r"!\[([^\]]*)\]\(docs/media/[^)]+\)")


def _load_readme_media_tool():
    spec = importlib.util.spec_from_file_location("readme_media", ROOT / "tools" / "readme_media.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_readme_media_references_and_files_match():
    text = README.read_text(encoding="utf-8")
    referenced = set(_MEDIA_REF_RE.findall(text))
    assert referenced, "README.md should reference media files in docs/media/"

    for name in sorted(referenced):
        path = MEDIA_DIR / name
        assert path.is_file(), f"README.md references missing file: docs/media/{name}"
        assert path.stat().st_size > 0, f"docs/media/{name} is empty"

    assert (MEDIA_DIR / "README.md").is_file()
    on_disk = {p.name for p in MEDIA_DIR.iterdir() if p.is_file() and p.name != "README.md"}
    unused = on_disk - referenced
    missing = referenced - on_disk
    assert not unused, f"docs/media/ has files not referenced by README.md: {sorted(unused)}"
    assert not missing, f"README.md references files absent from docs/media/: {sorted(missing)}"

    total_bytes = sum(p.stat().st_size for p in MEDIA_DIR.iterdir() if p.is_file())
    assert total_bytes < 15 * 1024 * 1024, f"docs/media/ exceeds 15 MB budget: {total_bytes} bytes"


def test_every_readme_media_image_has_alt_text():
    text = README.read_text(encoding="utf-8")
    html_imgs = _HTML_IMG_RE.findall(text)
    md_imgs = _MD_IMG_RE.findall(text)
    assert html_imgs and md_imgs
    for tag in html_imgs:
        m = re.search(r"\balt=[\"']([^\"']+)[\"']", tag, re.I)
        assert m and m.group(1).strip(), f"<img> missing non-empty alt text: {tag}"
    for alt in md_imgs:
        assert alt.strip(), "Markdown image referencing docs/media/ is missing alt text"


def test_readme_media_tool_refuses_data_and_sources_paths(tmp_path, monkeypatch):
    mod = _load_readme_media_tool()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    mod.assert_scratch_path(scratch / "demo.db", scratch, "database")

    for forbidden in (ROOT / "data" / "contacts.db", ROOT / "sources" / "x.db", tmp_path / "other" / "demo.db"):
        with pytest.raises(RuntimeError):
            mod.assert_scratch_path(forbidden, scratch, "database")

    monkeypatch.setenv("CONTACTS_DB", str(ROOT / "data" / "contacts.db"))
    with pytest.raises(RuntimeError):
        mod._check_caller_env()
