"""Generate README screenshots and the animated tour from an isolated English demo database.

    uv run --no-sync python tools/readme_media.py

Builds a fresh synthetic demo database (tests/demo.py, English owner and interface) in a
temporary scratch folder — never reading or writing data/ or sources/ — starts the local web
server on 127.0.0.1, drives headless Chromium via tests/cdp.py, and writes compressed WebP
screenshots plus docs/media/tour.webp and docs/media/tour.mp4. Prints only file names and sizes.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import io
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "docs" / "media"

DESKTOP_W, DESKTOP_H, DESKTOP_DPR = 1280, 800, 2
MOBILE_W, MOBILE_H, MOBILE_DPR = 390, 844, 2
TOUR_FPS = 12
TOUR_WEBP_W = 960


def _forbidden_roots() -> list[Path]:
    """Private data folders that this tool must never touch under any circumstances."""
    roots = [
        (ROOT / "data").resolve(),
        (ROOT / "sources").resolve(),
    ]
    primary = (ROOT.parent / "email-history").resolve()
    roots.append((primary / "data").resolve())
    roots.append((primary / "sources").resolve())
    return roots


def assert_scratch_path(target: Path, scratch: Path, label: str = "database") -> None:
    """Refuse to run if `target` is inside any data/ or sources/ directory or outside `scratch`."""
    resolved = Path(target).resolve()
    scratch_resolved = Path(scratch).resolve()
    for bad in _forbidden_roots():
        if resolved == bad or bad in resolved.parents:
            raise RuntimeError(f"refusing to touch private path for {label}: {resolved}")
    if "data" in resolved.parts or "sources" in resolved.parts:
        raise RuntimeError(f"refusing path containing data/ or sources/ for {label}: {resolved}")
    if scratch_resolved not in resolved.parents and resolved != scratch_resolved:
        raise RuntimeError(f"{label} path {resolved} is outside scratch folder {scratch_resolved}")


def _check_caller_env() -> None:
    """Reject invocations where CONTACTS_DB/CONFIG/MEMORIA_DB were pointed at data/ or sources/."""
    for var in ("CONTACTS_DB", "CONTACTS_CONFIG", "CONTACTS_MEMORIA_DB"):
        val = os.environ.get(var)
        if not val:
            continue
        resolved = Path(val).resolve()
        for bad in _forbidden_roots():
            if resolved == bad or bad in resolved.parents:
                raise RuntimeError(f"refusing to run with {var} inside {bad}: {resolved}")
        if "data" in resolved.parts or "sources" in resolved.parts:
            raise RuntimeError(f"refusing to run with {var} under data/ or sources/: {resolved}")


TOUR_OVERLAY_JS = """
(() => {
  if (document.getElementById('__tour-layer')) return;
  const style = document.createElement('style');
  style.id = '__tour-style';
  style.textContent = `
    #__tour-layer {
      position: fixed;
      inset: 0;
      pointer-events: none;
      z-index: 2147483647;
      overflow: hidden;
    }
    #__tour-cursor {
      position: absolute;
      left: 0;
      top: 0;
      width: 26px;
      height: 26px;
      transform-origin: 2px 2px;
      filter: drop-shadow(0 2px 5px rgba(31, 27, 24, 0.30));
      will-change: transform;
    }
    #__tour-ripple {
      position: absolute;
      left: 0;
      top: 0;
      width: 44px;
      height: 44px;
      margin-left: -22px;
      margin-top: -22px;
      border-radius: 9999px;
      border: 2.4px solid #c44725;
      background: rgba(196, 71, 37, 0.16);
      opacity: 0;
      transform: translate3d(-100px, -100px, 0) scale(0.2);
      will-change: transform, opacity;
    }
  `;
  document.head.appendChild(style);
  const layer = document.createElement('div');
  layer.id = '__tour-layer';
  layer.innerHTML = `
    <div id="__tour-ripple"></div>
    <svg id="__tour-cursor" viewBox="0 0 26 26" aria-hidden="true">
      <path d="M2.2 1.8L2.2 20.4L7.1 15.7L10.9 23.4L14.2 21.8L10.4 14.1L17.4 14.1Z"
            fill="#1f1b18" stroke="#fffaf6" stroke-width="1.8" stroke-linejoin="round"/>
    </svg>
  `;
  document.body.appendChild(layer);
  window.__tour = {
    x: 640,
    y: 400,
    setCursor(x, y, scale = 1) {
      this.x = x;
      this.y = y;
      const c = document.getElementById('__tour-cursor');
      if (c) c.style.transform = `translate3d(${x.toFixed(1)}px, ${y.toFixed(1)}px, 0) scale(${scale.toFixed(3)})`;
    },
    setRipple(x, y, progress) {
      const r = document.getElementById('__tour-ripple');
      if (!r) return;
      if (progress <= 0 || progress >= 1) {
        r.style.opacity = '0';
        return;
      }
      const s = 0.22 + 0.98 * progress;
      const alpha = Math.pow(1 - progress, 1.35) * 0.92;
      r.style.opacity = alpha.toFixed(3);
      r.style.transform = `translate3d(${x.toFixed(1)}px, ${y.toFixed(1)}px, 0) scale(${s.toFixed(3)})`;
    },
    hide() {
      const l = document.getElementById('__tour-layer');
      if (l) l.style.display = 'none';
    },
    show() {
      const l = document.getElementById('__tour-layer');
      if (l) l.style.display = 'block';
    }
  };
  window.__tour.setCursor(640, 400, 1);
})();
"""


def ease_in_out(t: float) -> float:
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    return 4 * t * t * t if t < 0.5 else 1 - ((-2 * t + 2) ** 3) / 2


def api_get(browser, path: str):
    return browser.run(f"fetch({json.dumps(path)}).then(r => r.json())")


def wait_settled(browser, extra_condition: str = "true", timeout: float = 20.0) -> None:
    """Wait until the current view, fonts, lazy avatar tiles, and async sub-cards are settled."""
    browser.wait(
        f"!document.querySelector('#view .loading, #drawer .loading, .spin')"
        f" && !document.querySelector('.error-box, #toast.bad')"
        f" && document.querySelector('#view .page')"
        f" && ({extra_condition})",
        timeout=timeout,
    )
    browser.run("""(async () => {
        document.querySelectorAll('img[loading="lazy"]').forEach(i => { i.loading = 'eager'; });
        if (document.fonts && document.fonts.ready) await document.fonts.ready;
    })()""")
    browser.wait("[...document.images].every(i => i.complete)", timeout=timeout)
    browser.run("""(() => {
        document.querySelectorAll('.avatar-photo img').forEach(img => {
            if (img.complete && img.naturalWidth > 0) {
                img.closest('.avatar-photo')?.classList.add('is-loaded');
            }
        });
    })()""")
    browser.run("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


def capture_viewport_png(browser, dest_png: Path) -> None:
    data = browser.call("Page.captureScreenshot", format="png", captureBeyondViewport=False)["data"]
    dest_png.write_bytes(base64.b64decode(data))


def encode_webp(src_png: Path, dest_webp: Path, target_width: int | None = None, max_kb: int = 380) -> None:
    """Convert a 2x Retina PNG screenshot into a sharp, compact WebP (< max_kb KB)."""
    resize_args = ["-filter", "Lanczos", "-resize", f"{target_width}x"] if target_width else []
    # Try lossless WebP first: flat UI surfaces and text stay pixel-exact and usually < 250 KB.
    subprocess.run(
        ["magick", str(src_png), *resize_args, "-define", "webp:lossless=true", "-define", "webp:method=6", str(dest_webp)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    if dest_webp.stat().st_size <= max_kb * 1024:
        return
    # Near-lossless keeps sharp text edges while shrinking dense anti-aliased canvas graphs.
    for near in (60, 40):
        subprocess.run(
            ["magick", str(src_png), *resize_args, "-define", f"webp:near-lossless={near}",
             "-define", "webp:method=6", str(dest_webp)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if dest_webp.stat().st_size <= max_kb * 1024:
            return
    # Final fallback: high-quality sharp-YUV WebP.
    subprocess.run(
        ["magick", str(src_png), *resize_args, "-quality", "90",
         "-define", "webp:use-sharp-yuv=true", "-define", "webp:method=6", str(dest_webp)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def pick_best_profile_uid(browser) -> str:
    """Choose a ranked person with rich multi-year correspondence, story, reachability, and recent threads."""
    rows = api_get(browser, "/api/people?size=40&circle=ranking")["rows"]
    best_uid = rows[0]["uid"]
    best_score = -1
    for row in rows[:30]:
        uid = row["uid"]
        d = api_get(browser, f"/api/person/{uid}")
        prev = api_get(browser, f"/api/person/{uid}/preview?n=6")
        story_obj = d.get("story") or {}
        has_story = bool(story_obj.get("text")) and not story_obj.get("unsupported")
        n_years = len(d.get("timeline") or [])
        n_channels = len(row.get("channels") or [])
        n_recent = len(prev.get("items") or [])
        n_circles = len((d.get("web") or {}).get("circles") or [])
        roles = [r.get("tag") for r in (d.get("roles") or [])]
        # Prefer someone with a multi-era arc (e.g. former business partner / cooled-off friend) and story.
        arc_bonus = 14 if ("socio" in roles or (row.get("peak") or 0) > (row.get("today") or 0) + 15) else 0
        val = (
            (35 if has_story else 0)
            + min(n_years, 16) * 2
            + min(n_channels, 4) * 4
            + min(n_recent, 5) * 3
            + min(n_circles, 3) * 3
            + min(len(roles), 2) * 4
            + (8 if row.get("has_photo") else 0)
            + arc_bonus
        )
        if val > best_score:
            best_score = val
            best_uid = uid
    return best_uid


def pick_best_circle_key(browser, top_level_only: bool = False) -> str:
    circles = api_get(browser, "/api/circles").get("circles") or []
    candidates = []
    for c in circles:
        candidates.append((c, True))
        if not top_level_only:
            for sub in c.get("subs") or []:
                candidates.append((sub, False))
    best_key = circles[0]["key"]
    best_score = -1
    for c, is_top in candidates:
        name = c.get("name") or ""
        detail = api_get(browser, f"/api/circles/{c['key']}")
        n_years = len(detail.get("years") or [])
        n_emails = len(detail.get("emails") or [])
        sources = detail.get("sources") or []
        clean_sources = sum(1 for s in sources if "@" not in (s.get("title") or ""))
        active = (c.get("n_close") or 0) * 3 + (c.get("n_present") or 0) * 2
        human_name_bonus = 25 if ("@" not in name and name) else -40
        sub_bonus = 10 if (not is_top and (c.get("size") or 0) >= 30) else 0
        val = human_name_bonus + sub_bonus + min(c.get("size") or 0, 40) + n_years * 2 + min(n_emails, 15) + active + clean_sources * 4
        if val > best_score:
            best_score = val
            best_key = c["key"]
    return best_key


def pick_best_review_pair_id(browser) -> int | None:
    data = api_get(browser, "/api/review/matches?limit=40")
    items = data.get("items") or []
    best_id = None
    best_score = -1
    for item in items:
        a, b = item.get("a") or {}, item.get("b") or {}
        ma = (a.get("n_mail") or 0) + (a.get("n_chat") or 0)
        mb = (b.get("n_mail") or 0) + (b.get("n_chat") or 0)
        both_active = 50 if (ma > 0 and mb > 0) else 0
        has_facts = min(len(item.get("facts") or []), 4) * 5
        compact = 12 if (len(a.get("identities") or []) <= 3 and len(b.get("identities") or []) <= 3) else 0
        val = both_active + has_facts + compact
        if val > best_score:
            best_score = val
            best_id = item.get("id")
    return best_id


def pick_best_ties_person(browser) -> dict:
    graph = api_get(browser, "/api/lacos")
    nodes = graph.get("nodes") or []
    names = [n.get("name") or "" for n in nodes]
    best = nodes[0]
    best_score = -1
    for n in nodes[:40]:
        name = n.get("name") or ""
        if not name or sum(name.lower() in m.lower() for m in names) != 1:
            continue
        detail = api_get(browser, f"/api/lacos/pessoa/{n['uid']}")
        ties_list = detail.get("ties") or []
        if len(ties_list) < 3:
            continue
        val = min(len(ties_list), 8) * 4 + (8 if (detail.get("owner") or {}).get("more_tied") else 4)
        if val > best_score:
            best_score = val
            best = n
    return best


def scroll_profile_for_best_view(browser) -> None:
    """Scroll cleanly to frame Our story + Over the years + Topics & Facts with zero clipped headings."""
    browser.run("""(() => {
        window.scrollTo(0, 0);
        const yearsCard = document.querySelector('#years')?.closest('.card');
        if (!yearsCard) return;
        // Find Our story card right above Over the years (when present and non-empty).
        const prev = yearsCard.previousElementSibling;
        const anchor = (prev && prev.classList.contains('card') && !prev.classList.contains('story-empty'))
            ? prev : yearsCard;
        const rect = anchor.getBoundingClientRect();
        window.scrollTo(0, Math.max(0, window.scrollY + rect.top - 18));
    })()""")
    browser.run("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


def scroll_review_pair_into_view(browser) -> float:
    """Return target scrollY that frames both side cards and the Same/Different verdict buttons cleanly."""
    return float(browser.run("""(() => {
        const pair = document.querySelector('.pair');
        const btn = document.querySelector('[data-same="1"]');
        const skip = document.querySelector('[data-skip]');
        if (!pair || !btn) return 0;
        const pairTop = window.scrollY + pair.getBoundingClientRect().top;
        const lowBottom = window.scrollY + (skip || btn).getBoundingClientRect().bottom;
        // Keep the top of Person A / Person B visible while ensuring verdict buttons sit inside the viewport.
        const needForButtons = Math.max(0, lowBottom - window.innerHeight + 36);
        return Math.min(pairTop - 16, Math.max(0, needForButtons));
    })()""") or 0.0)


class TourRecorder:
    """Deterministic frame-stepped recorder (12 fps) with smooth cursor glides, click ripples, and scrolls."""

    def __init__(self, browser, frames_dir: Path, fps: int = TOUR_FPS) -> None:
        self.browser = browser
        self.frames_dir = frames_dir
        self.fps = fps
        self.frame_idx = 0
        self.last_png: Path | None = None
        self.x = 640.0
        self.y = 420.0

    def ensure_overlay(self) -> None:
        self.browser.run(TOUR_OVERLAY_JS)
        self.browser.run(f"window.__tour.show(); window.__tour.setCursor({self.x}, {self.y}, 1); window.__tour.setRipple(0, 0, 0);")

    def snap(self) -> Path:
        self.frame_idx += 1
        out = self.frames_dir / f"frame_{self.frame_idx:04d}.png"
        capture_viewport_png(self.browser, out)
        self.last_png = out
        return out

    def hold(self, seconds: float) -> None:
        n_frames = max(1, round(seconds * self.fps))
        first = self.snap()
        for _ in range(n_frames - 1):
            self.frame_idx += 1
            dup = self.frames_dir / f"frame_{self.frame_idx:04d}.png"
            os.link(first, dup)
            self.last_png = dup

    def target_center(self, selector: str) -> tuple[float, float]:
        box = self.browser.run(f"""(() => {{
            const el = document.querySelector({json.dumps(selector)});
            if (!el) return null;
            const r = el.getBoundingClientRect();
            return {{ x: r.left + Math.min(r.width * 0.48, Math.max(16, r.width - 14)), y: r.top + r.height * 0.52 }};
        }})()""")
        if not box:
            raise RuntimeError(f"tour target not found: {selector}")
        return float(box["x"]), float(box["y"])

    def move_to(self, tx: float, ty: float, duration: float = 0.55, dispatch_hover: bool = False) -> None:
        self.ensure_overlay()
        n = max(2, round(duration * self.fps))
        x0, y0 = self.x, self.y
        dx, dy = tx - x0, ty - y0
        # Slight perpendicular curve so cursor motion looks human rather than robotic.
        dist = math.hypot(dx, dy)
        arc = min(22.0, dist * 0.07)
        nx, ny = (-dy / dist, dx / dist) if dist > 1 else (0.0, 0.0)
        for step in range(1, n + 1):
            u = step / n
            e = ease_in_out(u)
            bend = math.sin(math.pi * u) * arc
            cx = x0 + dx * e + nx * bend
            cy = y0 + dy * e + ny * bend
            self.browser.run(f"window.__tour.setCursor({cx:.2f}, {cy:.2f}, 1)")
            if dispatch_hover:
                self.browser.call("Input.dispatchMouseEvent", type="mouseMoved", x=round(cx), y=round(cy))
            self.snap()
        self.x, self.y = tx, ty

    def move_to_selector(self, selector: str, duration: float = 0.55, dispatch_hover: bool = False) -> tuple[float, float]:
        tx, ty = self.target_center(selector)
        self.move_to(tx, ty, duration=duration, dispatch_hover=dispatch_hover)
        return tx, ty

    def click_current(self, action_fn=None) -> None:
        """Animate a crisp press + expanding warm ripple while executing `action_fn` cleanly."""
        self.ensure_overlay()
        cx, cy = self.x, self.y
        # Frame 1: cursor press + initial ripple ring before navigation/update.
        self.browser.run(f"window.__tour.setCursor({cx:.2f}, {cy:.2f}, 0.88); window.__tour.setRipple({cx:.2f}, {cy:.2f}, 0.22);")
        self.snap()
        if action_fn is not None:
            action_fn()
            self.ensure_overlay()
        # Frames 2..5: cursor release + expanding ripple over the settled target state (no loading flash).
        for scale, prog in ((0.96, 0.46), (1.0, 0.70), (1.0, 0.90), (1.0, 1.0)):
            self.browser.run(f"window.__tour.setCursor({cx:.2f}, {cy:.2f}, {scale}); window.__tour.setRipple({cx:.2f}, {cy:.2f}, {prog});")
            self.snap()

    def smooth_scroll(self, target_y: float, duration: float = 1.25) -> None:
        self.ensure_overlay()
        y0 = float(self.browser.run("window.scrollY") or 0.0)
        n = max(3, round(duration * self.fps))
        for step in range(1, n + 1):
            e = ease_in_out(step / n)
            y = y0 + (target_y - y0) * e
            self.browser.run(f"window.scrollTo(0, {y:.1f})")
            self.snap()

    def type_into(self, selector: str, text: str, chars_per_frame: int = 3) -> None:
        self.ensure_overlay()
        pos = 0
        while pos < len(text):
            pos = min(len(text), pos + chars_per_frame)
            part = text[:pos]
            self.browser.run(f"""(() => {{
                const el = document.querySelector({json.dumps(selector)});
                if (!el) return;
                el.focus();
                el.value = {json.dumps(part)};
                el.dispatchEvent(new Event('input', {{ bubbles: true }}));
            }})()""")
            self.snap()


def capture_static_screenshots(base: str, key: str, out_dir: Path, raw_dir: Path, cdp_mod) -> list[Path]:
    written: list[Path] = []
    browser = cdp_mod.Browser(DESKTOP_W, DESKTOP_H)
    try:
        browser.call(
            "Emulation.setDeviceMetricsOverride",
            width=DESKTOP_W, height=DESKTOP_H, deviceScaleFactor=DESKTOP_DPR, mobile=False,
        )
        browser.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "light"}])
        browser.go(f"{base}/?t={key}")
        wait_settled(browser, "!document.querySelector('#home-reconnect-slot') && !!document.querySelector('#home-reconnect')")

        def shoot(name: str) -> None:
            raw_png = raw_dir / f"{name}.png"
            dest_webp = out_dir / f"{name}.webp"
            capture_viewport_png(browser, raw_png)
            encode_webp(raw_png, dest_webp, target_width=1920)
            written.append(dest_webp)

        # 1. Home (hero, light theme)
        browser.run("window.scrollTo(0, 0)")
        wait_settled(browser, "!!document.querySelector('#home-reconnect')")
        shoot("home-light")

        # 2. Home (hero, dark theme)
        browser.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "dark"}])
        browser.run("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        wait_settled(browser, "!!document.querySelector('#home-reconnect')")
        shoot("home-dark")
        browser.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "light"}])
        browser.run("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")

        # 3. People
        browser.run("location.hash = '#/pessoas'")
        wait_settled(browser, "document.querySelectorAll('table.data tbody tr').length >= 8")
        browser.run("window.scrollTo(0, 0)")
        shoot("people")

        # 4. Person's Profile (header, how to reach, recent conversations, Over the years in view)
        profile_uid = pick_best_profile_uid(browser)
        browser.run(f"location.hash = {json.dumps(f'#/p/{profile_uid}')}")
        wait_settled(
            browser,
            "document.querySelector('.dossier-head h1')"
            " && document.querySelector('#recent-wrap')?.children.length > 0"
            " && document.querySelector('#years svg')",
        )
        scroll_profile_for_best_view(browser)
        wait_settled(browser, "document.querySelector('#years svg')")
        shoot("profile")

        # 5. Map
        browser.run("location.hash = '#/mapa'")
        wait_settled(browser, "document.querySelector('#canvas')?.width > 0")
        browser.run("window.scrollTo(0, 0)")
        shoot("map")

        # 6. Circles (a circle's detail)
        circle_key = pick_best_circle_key(browser)
        browser.run(f"location.hash = {json.dumps(f'#/circulos/{circle_key}')}")
        wait_settled(browser, "document.querySelector('.circle-top h1') && document.querySelectorAll('table.data tbody tr').length >= 3")
        browser.run("window.scrollTo(0, 0)")
        shoot("circles")

        # 7. Ties (the graph with a person found)
        ties_person = pick_best_ties_person(browser)
        browser.run("location.hash = '#/lacos'")
        wait_settled(browser, "document.querySelector('#ties-canvas')?.width > 0")
        browser.wait("""(() => {
            const c = document.querySelector('#ties-canvas');
            if (!c || !c.width || !c.height) return false;
            const d = c.getContext('2d').getImageData(0, 0, Math.min(400, c.width), Math.min(400, c.height)).data;
            for (let i = 3; i < d.length; i += 16) if (d[i] > 0) return true;
            return false;
        })()""")
        browser.run(f"""(() => {{
            const f = document.querySelector('#ties-find');
            f.value = {json.dumps(ties_person['name'])};
            f.dispatchEvent(new Event('input', {{ bubbles: true }}));
        }})()""")
        browser.wait("!document.querySelector('#ties-found').hidden")
        browser.run("document.querySelector('#ties-find').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))")
        wait_settled(browser, "document.querySelector('#ties-panel .ties-list')")
        browser.run("window.scrollTo(0, 0)")
        shoot("ties")

        # 8. Review (same-person pairs, with both sides' groups and recent messages loaded)
        best_pair = pick_best_review_pair_id(browser)
        review_hash = f"#/revisar/duplicatas?par={best_pair}" if best_pair else "#/revisar/duplicatas"
        browser.run(f"location.hash = {json.dumps(review_hash)}")
        sides_js = "document.querySelectorAll('.side-card .glance')"
        wait_settled(
            browser,
            f"document.querySelector('[data-same=\"1\"]') && {sides_js}.length === 2"
            f" && [...{sides_js}].every(g => !g.textContent.toLowerCase().includes('loading') && !g.textContent.toLowerCase().includes('carregando'))",
        )
        browser.run("window.scrollTo(0, 0)")
        rev_y = scroll_review_pair_into_view(browser)
        browser.run(f"window.scrollTo(0, {rev_y:.1f})")
        browser.run("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        shoot("review")

        # 9. Outreach (a campaign with drafts)
        campaigns = api_get(browser, "/api/campaigns").get("items") or []
        art_cid = next((c["id"] for c in campaigns if c.get("kind") == "artigo"), campaigns[0]["id"])
        browser.run(f"location.hash = {json.dumps(f'#/divulgar/{art_cid}')}")
        wait_settled(browser, "document.querySelectorAll('textarea.draft').length >= 1")
        # Scroll so the campaign header/progress or tier header and open personal drafts are cleanly framed.
        browser.run("""(() => {
            window.scrollTo(0, 0);
            const firstPersonDraft = document.querySelector('[data-uid] textarea.draft')?.closest('[data-uid]');
            if (firstPersonDraft) {
                const r = firstPersonDraft.getBoundingClientRect();
                if (r.bottom > window.innerHeight - 16) {
                    const tier = firstPersonDraft.closest('.tier') || firstPersonDraft;
                    const tr = tier.getBoundingClientRect();
                    window.scrollTo(0, Math.max(0, tr.top - 18));
                }
            }
        })()""")
        browser.run("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        shoot("outreach")

        # 10. Ask (a structural question answered deterministically by SQL rules, with its answer table)
        ask_q = "Who haven't I spoken to in more than 1 year?"
        browser.run(f"location.hash = {json.dumps('#/perguntar?q=' + ask_q.replace(' ', '%20') + '&go=1')}")
        wait_settled(
            browser,
            "document.querySelector('#ask-out .answer') && document.querySelectorAll('#ask-people tbody tr').length >= 5",
            timeout=30.0,
        )
        browser.run("window.scrollTo(0, 0)")
        shoot("ask")
    finally:
        browser.close()

    # 11. Phone-width (390 px) shot of a person's Profile (header, temperature ring, closeness stats, How to reach)
    mobile = cdp_mod.Browser(MOBILE_W, MOBILE_H)
    try:
        mobile.call(
            "Emulation.setDeviceMetricsOverride",
            width=MOBILE_W, height=MOBILE_H, deviceScaleFactor=MOBILE_DPR, mobile=True,
        )
        mobile.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "light"}])
        mobile.go(f"{base}/?t={key}")
        wait_settled(mobile, "!document.querySelector('#home-reconnect-slot')")
        mobile.run(f"location.hash = {json.dumps(f'#/p/{profile_uid}')}")
        wait_settled(
            mobile,
            "document.querySelector('.dossier-head h1')"
            " && document.querySelector('#recent-wrap')?.children.length > 0"
            " && document.querySelector('#years svg')",
        )
        mobile.run("window.scrollTo(0, 0)")
        overflow = mobile.run("document.documentElement.scrollWidth > window.innerWidth")
        if overflow:
            raise RuntimeError("horizontal overflow detected at 390 px phone viewport")
        raw_mobile = raw_dir / "mobile.png"
        dest_mobile = out_dir / "mobile.webp"
        capture_viewport_png(mobile, raw_mobile)
        encode_webp(raw_mobile, dest_mobile, target_width=780)
        written.append(dest_mobile)
    finally:
        mobile.close()

    return written


def record_tour(base: str, key: str, out_dir: Path, frames_dir: Path, cdp_mod) -> list[Path]:
    """Record the ~35 s scripted tour and encode docs/media/tour.webp and docs/media/tour.mp4."""
    browser = cdp_mod.Browser(DESKTOP_W, DESKTOP_H)
    try:
        browser.call(
            "Emulation.setDeviceMetricsOverride",
            width=DESKTOP_W, height=DESKTOP_H, deviceScaleFactor=1, mobile=False,
        )
        browser.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "light"}])
        browser.go(f"{base}/?t={key}")
        wait_settled(browser, "!document.querySelector('#home-reconnect-slot') && !!document.querySelector('#home-reconnect')")
        browser.run("window.scrollTo(0, 0)")

        circle_key = pick_best_circle_key(browser)
        ties_person = pick_best_ties_person(browser)

        rec = TourRecorder(browser, frames_dir, fps=TOUR_FPS)
        rec.ensure_overlay()

        # Scene 1: Home -> open someone from "Who to reconnect with" (~3.5 s)
        rec.hold(1.6)
        rec.move_to_selector("#home-reconnect .reconnect-row:first-child [data-reconnect-open]", duration=0.65)
        rec.hold(0.25)

        def open_reconnect_profile():
            browser.run("document.querySelector('#home-reconnect .reconnect-row:first-child [data-reconnect-open]').click()")
            wait_settled(
                browser,
                "document.querySelector('.dossier-head h1')"
                " && document.querySelector('#recent-wrap')?.children.length > 0"
                " && document.querySelector('#years svg')",
            )

        rec.click_current(open_reconnect_profile)

        # Scene 2: Their profile -> scroll through (~5.3 s)
        rec.hold(1.3)
        years_y = float(browser.run("""(() => {
            const yearsCard = document.querySelector('#years')?.closest('.card');
            if (!yearsCard) return 380;
            const prev = yearsCard.previousElementSibling;
            const anchor = (prev && prev.classList.contains('card') && !prev.classList.contains('story-empty'))
                ? prev : yearsCard;
            return Math.max(240, window.scrollY + anchor.getBoundingClientRect().top - 18);
        })()"""))
        rec.smooth_scroll(years_y, duration=1.35)
        rec.hold(1.4)

        # Navigate to People via left rail
        rec.move_to_selector('#nav a[href="#/pessoas"]', duration=0.6)

        def open_people():
            browser.run('document.querySelector(\'#nav a[href="#/pessoas"]\').click()')
            wait_settled(browser, "document.querySelectorAll('table.data tbody tr').length >= 8")
            browser.run("window.scrollTo(0, 0)")

        rec.click_current(open_people)

        # Scene 3: People -> click "Cooled off" filter (~4.1 s)
        rec.hold(0.8)
        rec.move_to_selector('#saved-views [data-view="esfriaram"]', duration=0.55)

        def filter_cooled_off():
            browser.run('document.querySelector(\'#saved-views [data-view="esfriaram"]\').click()')
            wait_settled(
                browser,
                'document.querySelector(\'#saved-views [data-view="esfriaram"]\')?.classList.contains("on")'
                " && document.querySelectorAll('table.data tbody tr').length >= 3",
            )

        rec.click_current(filter_cooled_off)
        rec.hold(1.7)

        # Scene 4: Map (~3.8 s)
        rec.move_to_selector('#nav a[href="#/mapa"]', duration=0.55)

        def open_map():
            browser.run('document.querySelector(\'#nav a[href="#/mapa"]\').click()')
            wait_settled(browser, "document.querySelector('#canvas')?.width > 0")
            browser.run("window.scrollTo(0, 0)")

        rec.click_current(open_map)
        rec.hold(1.1)
        if browser.run("!!document.querySelector('#legend button[data-role=\"amigo\"]')"):
            rec.move_to_selector('#legend button[data-role="amigo"]', duration=0.55)
            rec.click_current(lambda: browser.run('document.querySelector(\'#legend button[data-role="amigo"]\').click()'))
            rec.hold(1.2)
        else:
            rec.hold(1.7)

        # Scene 5: Circles -> open a circle (~4.4 s)
        rec.move_to_selector('#nav a[href="#/circulos"]', duration=0.55)

        def open_circles():
            browser.run('document.querySelector(\'#nav a[href="#/circulos"]\').click()')
            wait_settled(browser, "document.querySelectorAll('.circle-card').length >= 2")
            browser.run("window.scrollTo(0, 0)")

        rec.click_current(open_circles)
        rec.hold(1.1)
        circle_sel = f'.circle-card[data-key="{circle_key}"] a.circle-name, a.circle-chip[href="#/circulos/{circle_key}"]'
        if not browser.run(f"!!document.querySelector({json.dumps(circle_sel)})"):
            circle_sel = ".circle-card a.circle-name"
        rec.move_to_selector(circle_sel, duration=0.55)

        def open_one_circle():
            browser.run(f"document.querySelector({json.dumps(circle_sel)}).click()")
            wait_settled(browser, "document.querySelector('.circle-top h1') && document.querySelectorAll('table.data tbody tr').length >= 2")
            browser.run("window.scrollTo(0, 0)")

        rec.click_current(open_one_circle)
        rec.hold(1.5)

        # Scene 6: Ties -> search a person (~4.8 s)
        rec.move_to_selector('#nav a[href="#/lacos"]', duration=0.55)

        def open_ties():
            browser.run('document.querySelector(\'#nav a[href="#/lacos"]\').click()')
            wait_settled(browser, "document.querySelector('#ties-canvas')?.width > 0")
            browser.run("window.scrollTo(0, 0)")

        rec.click_current(open_ties)
        rec.hold(0.9)
        rec.move_to_selector("#ties-find", duration=0.5)
        rec.click_current(lambda: browser.run("document.querySelector('#ties-find')?.focus()"))
        rec.type_into("#ties-find", ties_person["name"], chars_per_frame=3)
        browser.wait("!document.querySelector('#ties-found').hidden")
        rec.hold(0.3)

        def select_ties_person():
            browser.run("document.querySelector('#ties-find').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))")
            wait_settled(browser, "document.querySelector('#ties-panel .ties-list')")

        rec.click_current(select_ties_person)
        rec.hold(1.6)

        # Scene 7: Ask a question (~4.9 s)
        rec.move_to_selector('#nav a[href="#/perguntar"]', duration=0.55)

        def open_ask():
            browser.run('document.querySelector(\'#nav a[href="#/perguntar"]\').click()')
            wait_settled(browser, "!!document.querySelector('#ask-q')")
            browser.run("window.scrollTo(0, 0)")

        rec.click_current(open_ask)
        rec.hold(0.5)
        rec.move_to_selector("#ask-q", duration=0.45)
        rec.click_current(lambda: browser.run("document.querySelector('#ask-q')?.focus()"))
        rec.type_into("#ask-q", "Who haven't I spoken to in more than 1 year?", chars_per_frame=4)
        rec.move_to_selector("#ask-go", duration=0.45)

        def submit_ask():
            browser.run("document.querySelector('#ask-go').click()")
            wait_settled(
                browser,
                "document.querySelector('#ask-out .answer') && document.querySelectorAll('#ask-people tbody tr').length >= 5",
                timeout=30.0,
            )

        rec.click_current(submit_ask)
        rec.hold(1.8)

        # Scene 8: Review a duplicate pair (~4.4 s)
        rec.move_to_selector('#nav a[href="#/revisar"]', duration=0.55)

        def open_review():
            browser.run('document.querySelector(\'#nav a[href="#/revisar"]\').click()')
            sides_js = "document.querySelectorAll('.side-card .glance')"
            wait_settled(
                browser,
                f"document.querySelector('[data-same=\"1\"]') && {sides_js}.length === 2"
                f" && [...{sides_js}].every(g => !g.textContent.toLowerCase().includes('loading') && !g.textContent.toLowerCase().includes('carregando'))",
            )
            browser.run("window.scrollTo(0, 0)")

        rec.click_current(open_review)
        rec.hold(0.7)
        rev_y = scroll_review_pair_into_view(browser)
        if rev_y > 12:
            rec.smooth_scroll(rev_y, duration=0.65)
        rec.hold(1.1)
        rec.move_to_selector('[data-same="1"]', duration=0.55)

        def confirm_same_person():
            browser.run('document.querySelector(\'[data-same="1"]\').click()')
            sides_js = "document.querySelectorAll('.side-card .glance')"
            wait_settled(
                browser,
                f"document.querySelector('.session-progress')?.textContent.includes('1')"
                f" && {sides_js}.length === 2"
                f" && [...{sides_js}].every(g => !g.textContent.toLowerCase().includes('loading') && !g.textContent.toLowerCase().includes('carregando'))",
            )
            next_y = scroll_review_pair_into_view(browser)
            browser.run(f"window.scrollTo(0, {next_y:.1f})")

        rec.click_current(confirm_same_person)
        rec.hold(1.5)
    finally:
        browser.close()

    tour_webp = out_dir / "tour.webp"
    tour_mp4 = out_dir / "tour.mp4"
    pattern = str(frames_dir / "frame_%04d.png")

    # Animated WebP (inline on GitHub, infinite loop, 960 px wide, < 8 MB).
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-framerate", str(TOUR_FPS), "-i", pattern,
            "-vf", f"scale={TOUR_WEBP_W}:-1:flags=lanczos",
            "-c:v", "libwebp_anim", "-lossless", "0", "-compression_level", "4",
            "-quality", "78", "-loop", "0",
            str(tour_webp),
        ],
        check=True,
    )
    if tour_webp.stat().st_size > 7_800_000:
        subprocess.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-framerate", str(TOUR_FPS), "-i", pattern,
                "-vf", f"scale={TOUR_WEBP_W}:-1:flags=lanczos",
                "-c:v", "libwebp_anim", "-lossless", "0", "-compression_level", "5",
                "-quality", "65", "-loop", "0",
                str(tour_webp),
            ],
            check=True,
        )

    # H.264 MP4 (1280x800 full-resolution, yuv420p, faststart).
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-framerate", str(TOUR_FPS), "-i", pattern,
            "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
            "-c:v", "libx264", "-preset", "slow", "-crf", "20",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(tour_mp4),
        ],
        check=True,
    )
    return [tour_webp, tour_mp4]


def format_size(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.2f} MB"
    return f"{num_bytes / 1024:.1f} KB"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate README screenshots and tour animation from an isolated synthetic demo database.",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output directory (default: docs/media)")
    args = parser.parse_args(argv)

    _check_caller_env()
    for tool in ("magick", "ffmpeg"):
        if not shutil.which(tool):
            raise SystemExit(f"missing required tool: {tool}")

    out_dir = args.out.resolve()
    for bad in _forbidden_roots():
        if out_dir == bad or bad in out_dir.parents:
            raise RuntimeError(f"refusing output directory inside {bad}: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="saudade-readme-media-") as tmp:
        scratch = Path(tmp).resolve()
        demo_db = scratch / "demo.db"
        config_path = scratch / "demo.config.json"
        memoria_path = scratch / "demo.memoria.db"
        raw_dir = scratch / "raw"
        frames_dir = scratch / "frames"
        raw_dir.mkdir()
        frames_dir.mkdir()

        assert_scratch_path(demo_db, scratch, "database")
        assert_scratch_path(config_path, scratch, "preferences")
        assert_scratch_path(memoria_path, scratch, "search index")

        # Point contacts paths at the scratch folder before importing any contacts module.
        os.environ["CONTACTS_DB"] = str(demo_db)
        os.environ["CONTACTS_CONFIG"] = str(config_path)
        os.environ["CONTACTS_MEMORIA_DB"] = str(memoria_path)

        sys.path.insert(0, str(ROOT / "src"))
        sys.path.insert(0, str(ROOT / "tests"))
        import cdp
        import demo

        if not cdp.chromium():
            raise SystemExit("Chromium not found on this machine")

        with contextlib.redirect_stdout(io.StringIO()):
            demo.generate(demo_db, n_people=160, quiet=True, lang="en")
            from contacts import circles, db, lists, memoria, paths, photos, relations, roles_estimate, settings, ties
            from contacts.web import server

            assert_scratch_path(db.DB, scratch, "db.DB")
            assert_scratch_path(paths.DB, scratch, "paths.DB")
            assert_scratch_path(settings.path(), scratch, "settings.path()")
            assert_scratch_path(memoria.path(), scratch, "memoria.path()")
            assert_scratch_path(photos.fotos_dir(), scratch, "photos.fotos_dir()")
            assert Path(db.DB).resolve() == demo_db, f"expected db.DB={demo_db}, got {db.DB}"

            settings.save({"language": "en", "interface_language": "en", "default_region": "GB"})
            con = db.connect()
            roles_estimate.build(con, quiet=True)
            relations.build(con, quiet=True)
            circles.build(con, name_with_model=False)
            for item in circles.listing(con).get("circles") or []:
                if "@" in (item.get("auto_name") or ""):
                    circles.set_override(con, item["key"], name="Alumni & Neighbors")
            ties.build(con)
            made = lists.create(con, "Volleyball & travel", ["volleyball", "travel"])
            for item in lists.suggestions(con, made["id"])["items"][:3]:
                lists.set_member(con, made["id"], item["pid"], True)
            prev_umask = os.umask(0o077)
            try:
                memoria.index(con, quiet=True)
            finally:
                os.umask(prev_umask)
            con.close()

        # Final safety assertion before starting the local server.
        assert_scratch_path(db.DB, scratch, "active server database")

        srv = server.make_server(0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            written = capture_static_screenshots(base, srv.key, out_dir, raw_dir, cdp)
            written.extend(record_tour(base, srv.key, out_dir, frames_dir, cdp))
        finally:
            srv.shutdown()
            srv.server_close()

    for path in written:
        path.chmod(0o644)
        print(f"{path.name}\t{format_size(path.stat().st_size)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
