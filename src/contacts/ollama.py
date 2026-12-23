"""Shared local-Ollama helpers: model safety, always-thinking detection, and non-empty replies.

Some local models always produce a reasoning trace and silently ignore `think: false`
(`/api/show` lists thinking levels such as `low`, `medium`, `high` without `false`). With a
tight `num_predict`, they spend the whole token budget thinking and return an empty message.
This module probes `/api/show` once per model tag, caches the result in memory, switches only
those models to `think: "low"` with extra token headroom, reads `evaluate.noul` logprobs at
the first answer token after the reasoning trace, and rejects empty model replies everywhere.
For models that accept `think: false`, requests stay byte-for-byte identical.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request

from .i18n import t

CHAT_URL = "http://127.0.0.1:11434/api/chat"
SHOW_URL = "http://127.0.0.1:11434/api/show"
LOADED_URL = "http://127.0.0.1:11434/api/ps"
UNLOAD_URL = "http://127.0.0.1:11434/api/generate"
UNLOAD_WAIT = 60         # seconds: a model still answering another request leaves when it ends
THINK_HEADROOM = 1024

_OFF_LEVELS = frozenset({"false", "none", "off", "0", "no"})
_EOS_TOKENS = frozenset({
    "<|im_end|>", "<|eot_id|>", "<|end|>", "<|return|>",
    "<end_of_turn>", "</s>", "<|endoftext|>",
})

_lock = threading.Lock()
_think_cache: dict[str, bool | str] = {}


class EmptyResponse(ValueError):
    """Raised when a local model returns an empty reply or exhausts tokens while thinking."""


def check_local(model: str) -> None:
    """Refuse any model tag routed outside this machine (`:cloud`)."""
    if "cloud" in model.lower():
        raise SystemExit(t("Modelo '{model}' roda fora desta máquina; recusado.", model=model))


def _loaded() -> set[str]:
    with urllib.request.urlopen(LOADED_URL, timeout=10) as response:
        return {m.get("model") or m.get("name") for m in json.load(response).get("models", [])} - {None}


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
            with urllib.request.urlopen(request, timeout=UNLOAD_WAIT):
                pass
        deadline = time.monotonic() + UNLOAD_WAIT
        while leaving & _loaded() and time.monotonic() < deadline:
            time.sleep(0.5)
    except (OSError, ValueError):
        return False
    return bool(leaving)


def open_model(request: urllib.request.Request, timeout: float):
    """`urlopen` for a request to a local model. Ollama answers 500 when a model does not fit beside
    the ones already loaded (roles, notes and stories each have their own): make room, try once more."""
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code != 500 or not make_room(json.loads(request.data)["model"]):
            raise
        return urllib.request.urlopen(request, timeout=timeout)


def reset_cache() -> None:
    """Clear cached `/api/show` capabilities (used by tests)."""
    with _lock:
        _think_cache.clear()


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
    with _lock:
        if model in _think_cache:
            return _think_cache[model]
    body = json.dumps({"model": model}).encode()
    request = urllib.request.Request(SHOW_URL, body, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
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
            _think_cache[model] = mode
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
