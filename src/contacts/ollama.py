"""Shared Ollama helpers: host selection, private-network check, no-proxy HTTP, model safety,
always-thinking detection, outbound logging for remote hosts, and non-empty replies.

By default, Saudade talks only to `http://127.0.0.1:11434` on this computer. When the user
explicitly accepts another machine on a private network (setting `ollama_host`), every request
goes through `urlopen()`, which rewrites the `http://127.0.0.1:11434` prefix via `at()` and
bypasses system HTTP proxies (`ProxyHandler({})`). Public internet addresses and `:cloud`
model tags are always refused.

Some local models always produce a reasoning trace and silently ignore `think: false`
(`/api/show` lists thinking levels such as `low`, `medium`, `high` without `false`). With a
tight `num_predict`, they spend the whole token budget thinking and return an empty message.
This module probes `/api/show` once per model tag, caches the result in memory, switches only
those models to `think: "low"` with extra token headroom, reads `evaluate.noul` logprobs at
the first answer token after the reasoning trace, and rejects empty model replies everywhere.
For models that accept `think: false`, requests stay byte-for-byte identical.
"""

from __future__ import annotations

import contextlib
import contextvars
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .i18n import t

LOCAL = "http://127.0.0.1:11434"
DEFAULT_PORT = 11434
CHAT_URL = f"{LOCAL}/api/chat"
SHOW_URL = f"{LOCAL}/api/show"
LOADED_URL = f"{LOCAL}/api/ps"
UNLOAD_URL = f"{LOCAL}/api/generate"
PULL_URL = f"{LOCAL}/api/pull"
UNLOAD_WAIT = 60         # seconds: a model still answering another request leaves when it ends
THINK_HEADROOM = 1024
MAX_CTX = 24576          # the largest context any step asks for (stories, roles)
ENV_SHELL_TIMEOUT = 4

_OFF_LEVELS = frozenset({"false", "none", "off", "0", "no"})
_EOS_TOKENS = frozenset({
    "<|im_end|>", "<|eot_id|>", "<|end|>", "<|return|>",
    "<end_of_turn>", "</s>", "<|endoftext|>",
})
_UNSPECIFIED_HOSTS = frozenset({"0.0.0.0", "::", ""})
_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_CTRL_OR_SPACE = re.compile(r"[\x00-\x20\x7f]")
_SHELL_MARKERS = re.compile(r"__S__(.*?)__E__", re.S)

# Set by the test suite (and inherited by every process it starts): a request that would
# really leave for an Ollama on its standard port is refused before the network. A test's
# stand-in (`_open`, a patched `urlopen`, a pretend server on another port) is not touched.
# So no test depends on, wakes up or loads the models of whoever runs the suite.
NO_REAL_ENV = "CONTACTS_NO_REAL_OLLAMA"
_STDLIB_URLOPEN = urllib.request.urlopen
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_DEFAULT_OPEN = _NO_PROXY_OPENER.open
_open = _DEFAULT_OPEN    # tests replace `ollama._open` so no real network call happens

_lock = threading.Lock()
_think_cache: dict[str, bool | str] = {}
_private_cache: set[tuple[str, int]] = set()
_env_cached: bool = False
_env_value: str | None = None


class EmptyResponse(ValueError):
    """Raised when a model returns an empty reply or exhausts tokens while thinking."""


class HostError(ValueError):
    """Raised when an Ollama host address is invalid, unresolvable, non-HTTP, or public."""

    def __init__(self, message: str, code: str = "invalid_host"):
        super().__init__(message)
        self.code = code


def _format_base(scheme: str, host: str, port: int) -> str:
    host_l = host.lower()
    if ":" in host_l and not host_l.startswith("["):
        return f"{scheme}://[{host_l}]:{port}"
    return f"{scheme}://{host_l}:{port}"


def normalize_host(raw: str) -> str | None:
    """Normalize a raw host string (`host`, `host:port`, `http://host:port`) to `scheme://host:port`,
    or `None` when empty, malformed, or pointing at `0.0.0.0` / `::` (unspecified bind-all).
    Explicit non-`http` schemes are preserved so `check_private()` can report `invalid_scheme`."""
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    while s.endswith("/"):
        s = s[:-1]
    if not s or _CTRL_OR_SPACE.search(s):
        return None
    if s.startswith(":") and s[1:].isdigit():
        # Go/Ollama `:11434` shorthand means `0.0.0.0:11434` (bind on this computer).
        return None

    if "://" in s:
        parts = urllib.parse.urlsplit(s)
        scheme = parts.scheme.lower()
        if not scheme or not parts.hostname or parts.username or parts.password:
            return None
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            return None
        try:
            port = parts.port
        except ValueError:
            return None
        if port is None:
            port = 443 if scheme == "https" else DEFAULT_PORT
        return _format_base(scheme, parts.hostname, port)

    # Bare IPv6 address without brackets or port (e.g. `::1` or `fd00::1`).
    if s.count(":") >= 2 and not s.startswith("["):
        try:
            ipaddress.IPv6Address(s.split("%")[0])
            return _format_base("http", s.split("%")[0], DEFAULT_PORT)
        except ValueError:
            return None

    parts = urllib.parse.urlsplit(f"http://{s}")
    if not parts.hostname or parts.username or parts.password:
        return None
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    return _format_base("http", parts.hostname, port or DEFAULT_PORT)


def _points_to_this_computer(norm: str | None) -> bool:
    """True when `norm` means Ollama on this computer (`0.0.0.0`, `::`, or loopback on 11434)."""
    if not norm:
        return True
    parts = urllib.parse.urlsplit(norm)
    host = (parts.hostname or "").lower()
    if host in _UNSPECIFIED_HOSTS:
        return True
    try:
        port = parts.port or DEFAULT_PORT
    except ValueError:
        return False
    return parts.scheme.lower() == "http" and port == DEFAULT_PORT and host in _LOCAL_HOSTS


def _probe_env_raw() -> str | None:
    """Read `OLLAMA_HOST` text without touching DNS or the network:
    1. `os.environ['OLLAMA_HOST']`
    2. on macOS, `launchctl getenv OLLAMA_HOST`
    3. on macOS and Linux inside the desktop window (`desktop_api.SHELL`), the user's login shell."""
    direct = os.environ.get("OLLAMA_HOST")
    if direct is not None and direct.strip():
        return direct.strip()

    if sys.platform == "darwin":
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            proc = subprocess.run(
                ["launchctl", "getenv", "OLLAMA_HOST"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=ENV_SHELL_TIMEOUT,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout and proc.stdout.strip():
                return proc.stdout.strip()

    if sys.platform in ("darwin", "linux"):
        from .web import desktop_api

        if desktop_api.SHELL is not None:
            shell = (os.environ.get("SHELL") or "").strip()
            if shell:
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    proc = subprocess.run(
                        [shell, "-l", "-i", "-c", 'printf \'__S__%s__E__\' "$OLLAMA_HOST"'],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        errors="replace",
                        timeout=ENV_SHELL_TIMEOUT,
                        check=False,
                        start_new_session=(os.name != "nt"),
                    )
                    matches = [m for m in _SHELL_MARKERS.findall(proc.stdout or "") if m != "%s"]
                    if matches and matches[-1].strip():
                        return matches[-1].strip()
    return None


def env_host() -> str | None:
    """Normalized `http://host:port` when the computer's environment points `OLLAMA_HOST` at
    another machine, or `None` when unset or pointing at this computer. Probed once per run."""
    global _env_cached, _env_value
    with _lock:
        if _env_cached:
            return _env_value
    raw = _probe_env_raw()
    norm = normalize_host(raw) if raw else None
    result = None if _points_to_this_computer(norm) else norm
    with _lock:
        _env_cached = True
        _env_value = result
    return result


def check_private(base_url: str) -> None:
    """Verify that `base_url` is an `http://` URL whose hostname resolves exclusively to
    non-global (private, loopback, link-local, Tailscale 100.64/10, ULA fc00::/7) addresses.
    Successful checks are cached in memory per `(host, port)` for the rest of the process."""
    if not isinstance(base_url, str) or not base_url.strip() or _CTRL_OR_SPACE.search(base_url.strip()):
        raise HostError(t("Endereço do Ollama inválido: {address}.", address=str(base_url or "")), code="invalid_host")
    cleaned = base_url.strip()
    while cleaned.endswith("/"):
        cleaned = cleaned[:-1]
    parts = urllib.parse.urlsplit(cleaned)
    scheme = parts.scheme.lower()
    if scheme != "http":
        raise HostError(
            t("O endereço do Ollama precisa usar http:// ({address}).", address=cleaned),
            code="invalid_scheme",
        )
    if (
        not parts.hostname
        or parts.username
        or parts.password
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise HostError(t("Endereço do Ollama inválido: {address}.", address=cleaned), code="invalid_host")
    try:
        port = parts.port or DEFAULT_PORT
    except ValueError:
        raise HostError(t("Endereço do Ollama inválido: {address}.", address=cleaned), code="invalid_host") from None
    host = parts.hostname.lower()
    if host in _UNSPECIFIED_HOSTS or not (1 <= port <= 65535):
        raise HostError(t("Endereço do Ollama inválido: {address}.", address=cleaned), code="invalid_host")

    cache_key = (host, port)
    with _lock:
        if cache_key in _private_cache:
            return

    try:
        infos = socket.getaddrinfo(parts.hostname, None)
    except (socket.gaierror, OSError):
        raise HostError(
            t("Não foi possível resolver o endereço '{host}'.", host=parts.hostname),
            code="unresolvable_host",
        ) from None
    if not infos:
        raise HostError(
            t("Não foi possível resolver o endereço '{host}'.", host=parts.hostname),
            code="unresolvable_host",
        )

    checked_any = False
    for info in infos:
        sockaddr = info[4] if len(info) > 4 else None
        if not sockaddr:
            continue
        raw_ip = str(sockaddr[0]).split("%")[0]
        try:
            addr = ipaddress.ip_address(raw_ip)
        except ValueError:
            raise HostError(t("Endereço do Ollama inválido: {address}.", address=cleaned), code="invalid_host") from None
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        if addr.is_global or addr.is_multicast or addr.is_unspecified:
            raise HostError(
                t("O endereço '{host}' aponta para a internet pública; o Saudade só aceita máquinas da sua rede privada.",
                  host=parts.hostname),
                code="public_host",
            )
        checked_any = True

    if not checked_any:
        raise HostError(
            t("Não foi possível resolver o endereço '{host}'.", host=parts.hostname),
            code="unresolvable_host",
        )
    with _lock:
        _private_cache.add(cache_key)


def base() -> str:
    """Active Ollama base URL: `LOCAL` by default, or the saved `ollama_host` setting when valid
    and private. Never touches DNS or the network when `ollama_host` is empty."""
    from . import settings

    raw = settings.get("ollama_host")
    if not isinstance(raw, str) or not raw.strip():
        return LOCAL
    norm = normalize_host(raw)
    if not norm or norm == LOCAL:
        return LOCAL
    try:
        check_private(norm)
    except ValueError:
        return LOCAL
    return norm


def is_remote() -> bool:
    """True when the active Ollama base points somewhere other than `LOCAL`."""
    return base() != LOCAL


def address(target_base: str | None = None) -> str:
    """Human-readable `host:port` without the leading `http://`."""
    b = target_base or base()
    return b[len("http://"):] if b.startswith("http://") else b


def at(url: str) -> str:
    """Rewrite `http://127.0.0.1:11434` prefix of `url` to `base()`; return `url` unchanged when local."""
    b = base()
    if b == LOCAL:
        return url
    if url == LOCAL:
        return b
    if url.startswith(LOCAL + "/"):
        return b + url[len(LOCAL):]
    return url


# ---------------------------------------------------------------- outbound logging & HTTP


class _StepLog:
    """One `outbound_log` entry per remote-Ollama step/job execution."""

    def __init__(self, step: str, target_base: str, con=None) -> None:
        self.step = step
        self.target_base = target_base
        self.ext_con = con
        self.row: int | None = None
        self._lock = threading.Lock()

    def _with_con(self, fn):
        if self.ext_con is not None:
            return fn(self.ext_con)
        from . import db

        own = db.connect()
        try:
            return fn(own)
        finally:
            own.close()

    def ensure_logged(self, own_connection: bool = False) -> None:
        """Write the step's line once. `own_connection`: the caller is another thread, which
        must not write through the connection the step was given."""
        with self._lock:
            if self.row is not None:
                return
            from . import enrich

            what = f"{self.step} ({self.target_base})"

            def _insert(c):
                enrich.ensure_schema(c)
                return enrich.log_outbound(c, "ollama", what)

            if own_connection and self.ext_con is not None:
                from . import db

                own = db.connect()
                try:
                    self.row = _insert(own)
                finally:
                    own.close()
            else:
                self.row = self._with_con(_insert)

    def finish(self, status: str) -> None:
        with self._lock:
            row = self.row
        if row is None:
            return
        from . import enrich

        with contextlib.suppress(Exception):
            self._with_con(lambda c: enrich.log_status(c, row, status))


_step_ctx: contextvars.ContextVar[_StepLog | None] = contextvars.ContextVar("ollama_step_log", default=None)
# Steps open right now, in any thread. A step's worker threads (a thread pool) do not see
# `_step_ctx`; they find their step here.
_open_steps: list[_StepLog] = []


@contextlib.contextmanager
def logged_step(step: str, con=None, *, lazy: bool = False):
    """Record one `outbound_log` row (`provider='ollama'`) for this step/job when a remote
    Ollama is active. Nested steps share the outer step's row; local runs record nothing."""
    target_base = base()
    if target_base == LOCAL or _step_ctx.get() is not None:
        yield
        return
    state = _StepLog(step=step, target_base=target_base, con=con)
    if not lazy:
        state.ensure_logged()
    token = _step_ctx.set(state)
    with _lock:
        _open_steps.append(state)
    status = "ok"
    try:
        yield
    except SystemExit as exc:
        if exc.code not in (0, None):
            status = "erro: SystemExit"
        raise
    except BaseException as exc:
        status = f"erro: {type(exc).__name__}"
        raise
    finally:
        _step_ctx.reset(token)
        with _lock:
            _open_steps.remove(state)
        state.finish(status)


def mark_step_used() -> None:
    """Ensure the active `logged_step(..., lazy=True)` records its `outbound_log` entry now."""
    if (step_state := _step_ctx.get()) is not None:
        step_state.ensure_logged()


# Requests that carry what the person wrote or received (a prompt, a text to embed). Asking
# which models a machine has carries nothing of the person's.
_CONTENT_PATHS = ("/api/chat", "/api/generate", "/api/embed", "/api/embeddings")
_logged_outside: set[str] = set()


def _log_outside_a_step(url: str) -> None:
    """The safety net under `logged_step`: content never leaves for another machine without a
    line in `outbound_log`, written before the request. A worker thread of an open step makes
    sure that step's line exists. A caller nobody wrapped in a step gets one line of its own
    per run of the program and per machine."""
    target_base = base()
    if target_base == LOCAL or not url.startswith(target_base + "/"):
        return
    if urllib.parse.urlsplit(url).path not in _CONTENT_PATHS:
        return
    with _lock:
        open_step = next((s for s in reversed(_open_steps) if s.target_base == target_base), None)
        if open_step is None:
            if target_base in _logged_outside:
                return
            _logged_outside.add(target_base)
    if open_step is not None:
        open_step.ensure_logged(own_connection=True)
        return
    _StepLog(step="chamada avulsa", target_base=target_base).ensure_logged()


def urlopen(req_or_url: urllib.request.Request | str, timeout: float = 10, *, rewrite: bool = True):
    """Single no-proxy HTTP entry point for every Ollama call, rewriting `LOCAL` via `at()`."""
    if isinstance(req_or_url, str):
        target: urllib.request.Request | str = at(req_or_url) if rewrite else req_or_url
    else:
        new_url = at(req_or_url.full_url) if rewrite else req_or_url.full_url
        if new_url == req_or_url.full_url:
            target = req_or_url
        else:
            cloned = urllib.request.Request(
                new_url,
                data=req_or_url.data,
                headers=dict(req_or_url.headers),
                origin_req_host=req_or_url.origin_req_host,
                unverifiable=req_or_url.unverifiable,
                method=getattr(req_or_url, "method", None),
            )
            for hk, hv in req_or_url.unredirected_hdrs.items():
                cloned.add_unredirected_header(hk, hv)
            target = cloned

    if rewrite and (step_state := _step_ctx.get()) is not None:
        step_state.ensure_logged()
    elif rewrite:
        _log_outside_a_step(target if isinstance(target, str) else target.full_url)

    if _open is not _DEFAULT_OPEN:
        open_fn = _open
    elif urllib.request.urlopen is not _STDLIB_URLOPEN:
        open_fn = urllib.request.urlopen
    else:
        open_fn = _DEFAULT_OPEN
        if os.environ.get(NO_REAL_ENV) and _standard_port(target if isinstance(target, str) else target.full_url):
            raise urllib.error.URLError(f"{NO_REAL_ENV} is set: no real Ollama is contacted in this run")
    return open_fn(target, timeout=timeout)


def _standard_port(url: str) -> bool:
    try:
        return (urllib.parse.urlsplit(url).port or 80) == DEFAULT_PORT
    except ValueError:
        return False


def check_local(model: str) -> None:
    """Refuse any model tag routed to cloud servers (`:cloud`)."""
    if "cloud" in model.lower():
        raise SystemExit(t("Modelo '{model}' roda fora desta máquina; recusado.", model=model))


def _loaded() -> set[str]:
    with urlopen(LOADED_URL, timeout=10) as response:
        return {m.get("model") or m.get("name") for m in json.load(response).get("models", [])} - {None}


def _same_context(request: urllib.request.Request) -> urllib.request.Request:
    """The request asking for the context size its model is already loaded with, when that is enough.
    Ollama loads the whole model again for any other size: a question asked during an update (each
    with its own size) made both wait half a minute per request."""
    try:
        body = json.loads(request.data)
        want = body["options"]["num_ctx"]
        with urlopen(LOADED_URL, timeout=3) as response:
            loaded = json.load(response)["models"]
        have = next(m["context_length"] for m in loaded if body["model"] in (m.get("model"), m.get("name")))
        if not want < have <= MAX_CTX:
            return request
        body["options"]["num_ctx"] = have
        return urllib.request.Request(request.full_url, json.dumps(body).encode(), dict(request.headers))
    except Exception:      # an older Ollama, or none: the request goes as it was, and says what is wrong
        return request


def make_room(keep: str) -> bool:
    """Unload the other models Saudade itself uses, never one another program loaded -> whether
    any of them was in memory."""
    from . import campaigns, memoria, pipeline

    def tag(name: str) -> str:
        return name if ":" in name else f"{name}:latest"

    ours = {tag(m) for m in (*pipeline.gpu_models(), campaigns.DRAFT_MODEL, memoria.ANSWER_MODEL)} - {tag(keep)}
    try:
        leaving = {m for m in _loaded() if tag(m) in ours}
        for model in leaving:
            body = json.dumps({"model": model, "keep_alive": 0}).encode()
            request = urllib.request.Request(UNLOAD_URL, body, {"Content-Type": "application/json"})
            with urlopen(request, timeout=UNLOAD_WAIT):
                pass
        deadline = time.monotonic() + UNLOAD_WAIT
        while leaving & _loaded() and time.monotonic() < deadline:
            time.sleep(0.5)
    except (OSError, ValueError):
        return False
    return bool(leaving)


def open_model(request: urllib.request.Request, timeout: float):
    """`urlopen` for a request to a model. Ollama answers 500 when a model does not fit beside
    the ones already loaded (roles, notes and stories each have their own): make room, try once more."""
    request = _same_context(request)
    try:
        return urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code != 500 or not make_room(json.loads(request.data)["model"]):
            raise
        return urlopen(request, timeout=timeout)


def reset_cache() -> None:
    """Clear cached `/api/show` capabilities, private-host DNS checks, and `env_host()` probe."""
    global _env_cached, _env_value
    with _lock:
        _think_cache.clear()
        _private_cache.clear()
        _logged_outside.clear()
        _env_cached = False
        _env_value = None


def _extract_levels(info: dict) -> list[str]:
    """Extract advertised thinking levels from an Ollama `/api/show` payload, if any."""
    raw = None
    for candidate in (
        info.get("thinking"),
        (info.get("details") or {}).get("thinking") if isinstance(info.get("details"), dict) else None,
        info.get("thinking_levels"),
    ):
        if isinstance(candidate, dict):
            raw = candidate.get("levels") or candidate.get("values")
        elif isinstance(candidate, (list, tuple, str)):
            raw = candidate
        if raw:
            break
    if isinstance(raw, str):
        items = [x for x in re.split(r"[,\s]+", raw) if x]
    elif isinstance(raw, (list, tuple)):
        items = [str(x) for x in raw]
    else:
        return []
    return [s for item in items if (s := item.strip().lower())]


def think_mode(model: str) -> bool | str:
    """`False` when `model` accepts `think: false`; `'low'` (or its lowest level) when
    `/api/show` lists thinking levels without `false`."""
    cache_key = f"{base()}|{model}"
    with _lock:
        if cache_key in _think_cache:
            return _think_cache[cache_key]
    body = json.dumps({"model": model}).encode()
    request = urllib.request.Request(SHOW_URL, body, {"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=10) as response:
            info = json.load(response)
    except (OSError, ValueError):
        # Do not cache transient connection failures: `/api/chat` will report the error, and a
        # later call after Ollama starts will probe `/api/show` cleanly.
        return False
    mode: bool | str = False
    if isinstance(info, dict):
        levels = _extract_levels(info)
        if levels and not (_OFF_LEVELS & set(levels)):
            mode = "low" if "low" in levels else levels[0]
        with _lock:
            _think_cache[cache_key] = mode
    return mode


def think_options(model: str, num_predict: int) -> tuple[bool | str, int]:
    """-> `(think_field, effective_num_predict)`. Byte-identical `(False, num_predict)` unless
    the model always reasons."""
    mode = think_mode(model)
    if mode is False:
        return False, num_predict
    return mode, num_predict + THINK_HEADROOM


def require_text(data: object) -> str:
    """Non-empty stripped `message.content` from `/api/chat`, or raise `EmptyResponse`."""
    if not isinstance(data, dict) or not isinstance(data.get("message"), dict):
        raise EmptyResponse("resposta inválida do modelo local")
    content = (data["message"].get("content") or "").strip()
    if not content:
        raise EmptyResponse("resposta vazia do modelo local")
    return content


def _after_explicit_thinking(tokens: list[str]) -> tuple[int | None, bool]:
    """-> `(index_after_closing_tag, unclosed_thinking)` for Qwen/DeepSeek (`<think>...</think>`),
    Gemma 4 (`<|thought|>...<|thought|>`), and Harmony/GPT-OSS (`<|channel|>analysis...final<|message|>`)."""
    after: int | None = None
    unclosed = False
    gemma_open = False
    n = len(tokens)
    i = 0
    while i < n:
        s = tokens[i].strip()
        if s in ("<think>", "<thought>"):
            unclosed = True
        elif s in ("</think>", "</thought>"):
            unclosed = False
            after = i + 1
        elif s == "<|thought|>":
            if not gemma_open:
                gemma_open = True
                unclosed = True
            else:
                gemma_open = False
                unclosed = False
                after = i + 1
        elif s == "<|channel|>" and i + 1 < n:
            chan = tokens[i + 1].strip().lower()
            if chan in ("analysis", "thinking", "thought"):
                unclosed = True
                i += 2
                continue
            if chan == "final":
                unclosed = False
                j = i + 2
                if j < n and tokens[j].strip() == "<|message|>":
                    j += 1
                after = j
                i = j
                continue
        i += 1
    return after, unclosed


def first_answer_logprobs(data: object) -> list[dict]:
    """Return `top_logprobs` of the first answer token AFTER any reasoning trace.
    Raises `EmptyResponse` if the model returned empty content or ran out of tokens thinking."""
    if not isinstance(data, dict):
        raise EmptyResponse("resposta inválida do modelo local")
    has_msg = isinstance(data.get("message"), dict)
    msg = data["message"] if has_msg else {}
    if has_msg and "content" in msg and not str(msg.get("content") or "").strip():
        raise EmptyResponse("resposta vazia do modelo local")
    thinking = str(msg.get("thinking") or "")
    content = str(msg.get("content") or "")

    entries = data.get("logprobs")
    if not isinstance(entries, list) or not entries or not all(isinstance(e, dict) for e in entries):
        raise EmptyResponse("sem logprobs na resposta do modelo local")

    tokens = [str(e.get("token") or "") for e in entries]
    after, unclosed = _after_explicit_thinking(tokens)
    if unclosed:
        raise EmptyResponse("modelo esgotou os tokens raciocinando")

    idx: int | None = None
    if after is not None:
        j = after
        while j < len(entries) and "token" in entries[j]:
            s = tokens[j].strip()
            if not s or s in _EOS_TOKENS:
                j += 1
                continue
            break
        if j >= len(entries):
            raise EmptyResponse("resposta vazia depois do raciocínio")
        idx = j
    elif thinking.strip():
        # No tag tokens in `logprobs`, only raw thinking tokens followed by content tokens.
        end = len(entries)
        while end > 0 and "token" in entries[end - 1]:
            s = tokens[end - 1].strip()
            if not s or s in _EOS_TOKENS:
                end -= 1
                continue
            break
        want_content = content.strip()
        want_think_compact = "".join(thinking.split())
        if want_content and end > 0:
            acc = ""
            for k in range(end - 1, -1, -1):
                acc = tokens[k] + acc
                if acc.strip() == want_content:
                    prefix_compact = "".join("".join(tokens[:k]).split())
                    if len(prefix_compact) >= len(want_think_compact) or k > 0:
                        j = k
                        while j < end and "token" in entries[j] and not tokens[j].strip():
                            j += 1
                        if j < end:
                            idx = j
                            break
        if idx is None:
            seen_compact = 0
            j = 0
            while j < end and seen_compact < len(want_think_compact):
                seen_compact += len("".join(tokens[j].split()))
                j += 1
            while j < end and "token" in entries[j] and not tokens[j].strip():
                j += 1
            if j >= end:
                raise EmptyResponse("resposta vazia depois do raciocínio")
            idx = j
    else:
        j = 0
        while j < len(entries) and "token" in entries[j] and tokens[j] != "" and not tokens[j].strip():
            j += 1
        if j >= len(entries) or ("token" in entries[j] and tokens[j].strip() in _EOS_TOKENS):
            raise EmptyResponse("resposta vazia do modelo local")
        idx = j

    top = entries[idx].get("top_logprobs")
    if not isinstance(top, list) or not top:
        raise EmptyResponse("sem top_logprobs na resposta do modelo local")
    return top
