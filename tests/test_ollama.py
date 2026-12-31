"""Local Ollama helper: always-thinking models (`think: "low"`), logprobs after reasoning,
empty-response rejection, and byte-for-byte request invariance for models accepting `false`."""

from __future__ import annotations

import io
import json
import math
import urllib.error
import urllib.request

import pytest

from contacts import evaluate, memoria, ollama, topics


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture(autouse=True)
def _clean_ollama_cache():
    ollama.reset_cache()
    yield
    ollama.reset_cache()


def test_models_accepting_false_keep_requests_byte_for_byte_identical(monkeypatch):
    calls: list[tuple[str, bytes]] = []

    def fake_urlopen(request, timeout=0):
        calls.append((request.full_url, request.data))
        if request.full_url.endswith("/api/show"):
            # Either no thinking block or explicit "false" level: model accepts think=False.
            payload = json.loads(request.data)
            if payload["model"] == "flex-think:latest":
                return _Resp(json.dumps({"thinking": {"levels": ["false", "low", "high"]}}).encode())
            return _Resp(b"{}")
        req = json.loads(request.data)
        if req.get("logprobs"):
            return _Resp(json.dumps({
                "message": {"role": "assistant", "content": "sim"},
                "logprobs": [{"token": "sim", "top_logprobs": [
                    {"token": "sim", "logprob": math.log(0.8)},
                    {"token": "não", "logprob": math.log(0.2)},
                ]}],
            }).encode())
        if "format" in req:
            return _Resp(json.dumps({"message": {"content": '{"ok": true}'}}).encode())
        return _Resp(json.dumps({"message": {"content": "  texto limpo  "}}).encode())

    monkeypatch.setattr(ollama, "_open", fake_urlopen)

    # 1. topics.chat
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    assert topics.chat("gemma-local:latest", msgs, num_predict=400, num_ctx=8192, temperature=0.2) == "texto limpo"
    # Cached /api/show on second call: no second /api/show request.
    assert topics.chat("gemma-local:latest", msgs, num_predict=400, num_ctx=8192, temperature=0.2) == "texto limpo"
    show_calls = [u for u, _ in calls if u.endswith("/api/show")]
    chat_calls = [b for u, b in calls if u.endswith("/api/chat")]
    assert len(show_calls) == 1
    expected_chat = json.dumps({
        "model": "gemma-local:latest", "stream": False, "think": False, "messages": msgs,
        "options": {"temperature": 0.2, "num_predict": 400, "num_ctx": 8192},
    }).encode()
    assert chat_calls[0] == expected_chat == chat_calls[1]

    # 2. evaluate.noul (model advertising ["false", "low", "high"] still gets exact think: False)
    calls.clear()
    p = evaluate.noul("flex-think:latest", "estado", "pergunta?", num_ctx=12288)
    assert p == pytest.approx(0.8)
    noul_body = next(b for u, b in calls if u.endswith("/api/chat"))
    expected_noul = json.dumps({
        "model": "flex-think:latest", "stream": False, "think": False, "logprobs": True, "top_logprobs": 20,
        "options": {"temperature": 0, "num_predict": 1, "num_ctx": 12288},
        "messages": [{"role": "system", "content": evaluate.NOUL_SYSTEM},
                     {"role": "user", "content": "CORRESPONDÊNCIA:\nestado\n\nPERGUNTA: pergunta?\nRESPOSTA:"}],
    }).encode()
    assert noul_body == expected_noul
    # A small batch only when asked for: many questions about one text.
    calls.clear()
    evaluate.noul("flex-think:latest", "estado", "pergunta?", num_ctx=12288, batch=evaluate.SAME_TEXT_BATCH)
    evaluate.still_true("flex-think:latest", "estado", "socio", None, "2026-12-30")
    sent = [json.loads(b)["options"].get("num_batch") for u, b in calls if u.endswith("/api/chat")]
    assert sent == [evaluate.SAME_TEXT_BATCH] * 2

    # 3. memoria.ollama_json
    calls.clear()
    schema = {"type": "object"}
    assert memoria.ollama_json("gemma-local:latest", msgs, schema, num_ctx=16384, num_predict=700) == {"ok": True}
    json_body = next(b for u, b in calls if u.endswith("/api/chat"))
    expected_json = json.dumps({
        "model": "gemma-local:latest", "stream": False, "think": False, "format": schema, "messages": msgs,
        "options": {"temperature": 0, "num_ctx": 16384, "num_predict": 700},
    }).encode()
    assert json_body == expected_json


def test_always_thinking_model_uses_low_headroom_and_reads_token_after_reasoning(monkeypatch):
    seen_chat: list[dict] = []
    show_hits = 0

    def fake_urlopen(request, timeout=0):
        nonlocal show_hits
        if request.full_url.endswith("/api/show"):
            show_hits += 1
            return _Resp(json.dumps({"thinking": {"levels": ["low", "medium", "high"]}}).encode())
        req = json.loads(request.data)
        seen_chat.append(req)
        if req.get("logprobs"):
            # Reasoning mentions "sim" first, then concludes "não" after </think>.
            return _Resp(json.dumps({
                "message": {
                    "role": "assistant",
                    "thinking": "O trecho menciona sim, mas não há parentesco.",
                    "content": "não",
                },
                "logprobs": [
                    {"token": "<think>", "top_logprobs": [{"token": "<think>", "logprob": -0.01}]},
                    {"token": "sim", "top_logprobs": [
                        {"token": "sim", "logprob": math.log(0.95)},
                        {"token": "não", "logprob": math.log(0.05)},
                    ]},
                    {"token": "</think>", "top_logprobs": [{"token": "</think>", "logprob": -0.01}]},
                    {"token": "\n\n", "top_logprobs": [{"token": "\n\n", "logprob": -0.01}]},
                    {"token": "não", "top_logprobs": [
                        {"token": "sim", "logprob": math.log(0.1)},
                        {"token": "não", "logprob": math.log(0.9)},
                    ]},
                ],
            }).encode())
        if "format" in req:
            return _Resp(json.dumps({
                "message": {"thinking": "curto", "content": '{"acao": "nao_encontrei"}'},
            }).encode())
        return _Resp(json.dumps({
            "message": {"thinking": "pensando...", "content": "História apoiada nos fatos."},
        }).encode())

    monkeypatch.setattr(ollama, "_open", fake_urlopen)

    p = evaluate.noul("reasoner:20b", "trecho", "é parente?")
    assert p == pytest.approx(0.1)  # read from "não" after </think>, NOT "sim" inside thinking!
    assert seen_chat[0]["think"] == "low"
    assert seen_chat[0]["options"]["num_predict"] == 1 + ollama.THINK_HEADROOM

    out = topics.chat("reasoner:20b", [{"role": "user", "content": "oi"}], num_predict=300)
    assert out == "História apoiada nos fatos."
    assert seen_chat[1]["think"] == "low"
    assert seen_chat[1]["options"]["num_predict"] == 300 + ollama.THINK_HEADROOM

    js = memoria.ollama_json("reasoner:20b", [{"role": "user", "content": "oi"}], {"type": "object"}, num_predict=500)
    assert js == {"acao": "nao_encontrei"}
    assert seen_chat[2]["think"] == "low"
    assert seen_chat[2]["options"]["num_predict"] == 500 + ollama.THINK_HEADROOM
    assert show_hits == 1  # cached in memory across noul, topics.chat, and memoria.ollama_json


def test_noul_handles_harmony_gemma_and_tagless_thinking_formats():
    # Harmony / GPT-OSS channel tokens
    harmony = {
        "message": {"thinking": "sim talvez", "content": "não"},
        "logprobs": [
            {"token": "<|channel|>", "top_logprobs": [{"token": "<|channel|>", "logprob": 0.0}]},
            {"token": "analysis", "top_logprobs": [{"token": "analysis", "logprob": 0.0}]},
            {"token": "<|message|>", "top_logprobs": [{"token": "<|message|>", "logprob": 0.0}]},
            {"token": "sim", "top_logprobs": [{"token": "sim", "logprob": 0.0}]},
            {"token": "<|end|>", "top_logprobs": [{"token": "<|end|>", "logprob": 0.0}]},
            {"token": "<|start|>", "top_logprobs": [{"token": "<|start|>", "logprob": 0.0}]},
            {"token": "assistant", "top_logprobs": [{"token": "assistant", "logprob": 0.0}]},
            {"token": "<|channel|>", "top_logprobs": [{"token": "<|channel|>", "logprob": 0.0}]},
            {"token": "final", "top_logprobs": [{"token": "final", "logprob": 0.0}]},
            {"token": "<|message|>", "top_logprobs": [{"token": "<|message|>", "logprob": 0.0}]},
            {"token": "não", "top_logprobs": [{"token": "não", "logprob": math.log(0.8)},
                                              {"token": "sim", "logprob": math.log(0.2)}]},
        ],
    }
    assert ollama.first_answer_logprobs(harmony)[0]["token"] == "não"

    # Gemma 4 <|thought|>...<|thought|>
    gemma = {
        "message": {"thinking": "não parece", "content": "sim"},
        "logprobs": [
            {"token": "<|thought|>", "top_logprobs": [{"token": "<|thought|>", "logprob": 0.0}]},
            {"token": "não", "top_logprobs": [{"token": "não", "logprob": 0.0}]},
            {"token": "<|thought|>", "top_logprobs": [{"token": "<|thought|>", "logprob": 0.0}]},
            {"token": "sim", "top_logprobs": [{"token": "sim", "logprob": math.log(0.9)}]},
        ],
    }
    assert ollama.first_answer_logprobs(gemma)[0]["token"] == "sim"

    # Tagless logprobs where Ollama already stripped special markers
    tagless = {
        "message": {"thinking": "pensando sobre sim ou não", "content": "sim"},
        "logprobs": [
            {"token": "pensando", "top_logprobs": [{"token": "pensando", "logprob": -0.1}]},
            {"token": " sobre", "top_logprobs": [{"token": " sobre", "logprob": -0.1}]},
            {"token": " sim", "top_logprobs": [{"token": "não", "logprob": -0.1}]},
            {"token": " ou", "top_logprobs": [{"token": " ou", "logprob": -0.1}]},
            {"token": " não", "top_logprobs": [{"token": "não", "logprob": -0.1}]},
            {"token": "sim", "top_logprobs": [{"token": "sim", "logprob": -0.05}]},
        ],
    }
    assert ollama.first_answer_logprobs(tagless)[0]["token"] == "sim"


def test_empty_model_replies_raise_instead_of_returning_half_or_empty_text(monkeypatch):
    def make_urlopen(chat_payload: dict):
        def fake(request, timeout=0):
            if request.full_url.endswith("/api/show"):
                return _Resp(json.dumps({"thinking": {"levels": ["low", "medium", "high"]}}).encode())
            return _Resp(json.dumps(chat_payload).encode())
        return fake

    # 1. Spent all tokens thinking: content is empty -> noul, topics.chat, ollama_json ALL fail!
    exhausted = {
        "message": {"role": "assistant", "thinking": "pensando sem parar...", "content": "   "},
        "logprobs": [
            {"token": "<think>", "top_logprobs": [{"token": "<think>", "logprob": -0.01}]},
            {"token": "pensando", "top_logprobs": [{"token": "pensando", "logprob": -0.1}]},
        ],
    }
    monkeypatch.setattr(ollama, "_open", make_urlopen(exhausted))
    with pytest.raises(ollama.EmptyResponse):
        evaluate.noul("reasoner:20b", "trecho", "pergunta?")
    with pytest.raises(ollama.EmptyResponse):
        topics.chat("reasoner:20b", [{"role": "user", "content": "oi"}])
    with pytest.raises(ollama.EmptyResponse):
        memoria.ollama_json("reasoner:20b", [{"role": "user", "content": "oi"}], {"type": "object"})

    # 2. Unclosed <think> in logprobs even without message dict -> fails, never 0.5!
    unclosed_only = {
        "logprobs": [
            {"token": "<think>", "top_logprobs": [{"token": "<think>", "logprob": -0.01}]},
            {"token": "talvez", "top_logprobs": [{"token": "talvez", "logprob": -0.1}]},
        ],
    }
    monkeypatch.setattr(ollama, "_open", make_urlopen(unclosed_only))
    with pytest.raises(ollama.EmptyResponse):
        evaluate.noul("reasoner:20b", "trecho", "pergunta?")


def _crowded_ollama(monkeypatch, loaded, room=1):
    """A pretend Ollama with room for `room` models: a chat with one more answers 500, as the real one
    does when a model cannot start -> (models in memory, unload requests, chats asked)."""
    memory, unloaded, chats = set(loaded), [], []

    class Reply(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout=0):
        url = request if isinstance(request, str) else request.full_url
        body = {} if isinstance(request, str) else json.loads(request.data)
        if url == ollama.LOADED_URL:
            return Reply(json.dumps({"models": [{"model": m} for m in sorted(memory)]}).encode())
        if url == ollama.UNLOAD_URL:
            assert body["keep_alive"] == 0
            unloaded.append(body["model"])
            memory.discard(body["model"])
            return Reply(b"{}")
        if url == ollama.SHOW_URL:
            return Reply(b"{}")
        chats.append(body["model"])
        if len(memory - {body["model"]}) >= room:
            raise urllib.error.HTTPError(url, 500, "out of memory", None, io.BytesIO(b"{}"))
        memory.add(body["model"])
        return Reply(json.dumps({"message": {"content": "oi"}}).encode())

    monkeypatch.setattr(ollama, "_open", fake_urlopen)
    return memory, unloaded, chats


def test_a_model_that_does_not_fit_makes_room_and_tries_again(monkeypatch):
    from contacts import tags

    memory, unloaded, chats = _crowded_ollama(monkeypatch, [tags.MODEL])
    assert topics.chat("writer:1b", [{"role": "user", "content": "oi"}]) == "oi"
    assert unloaded == [tags.MODEL] and chats == ["writer:1b"] * 2 and memory == {"writer:1b"}


def test_a_model_of_another_program_is_never_unloaded(monkeypatch):
    memory, unloaded, chats = _crowded_ollama(monkeypatch, ["someone-elses:7b"])
    with pytest.raises(urllib.error.HTTPError):
        topics.chat("writer:1b", [{"role": "user", "content": "oi"}])
    assert unloaded == [] and chats == ["writer:1b"] and memory == {"someone-elses:7b"}


def test_a_request_keeps_the_context_size_its_model_is_loaded_with(monkeypatch):
    """Ollama loads the whole model again for another size, so two steps with different sizes made
    each other wait for a load on every request."""
    loaded, asked = {}, []

    class Reply(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout=0):
        url = request if isinstance(request, str) else request.full_url
        if url == ollama.LOADED_URL:
            return Reply(json.dumps(loaded).encode())
        if url == ollama.CHAT_URL:
            asked.append(json.loads(request.data)["options"]["num_ctx"])
        return Reply(json.dumps({"message": {"content": "oi"}}).encode())

    monkeypatch.setattr(ollama, "_open", fake_urlopen)

    def size(models, want=8192):
        loaded.clear()
        loaded.update(models)
        assert topics.chat("writer:1b", [{"role": "user", "content": "oi"}], num_ctx=want) == "oi"
        return asked[-1]

    assert size({"models": [{"model": "writer:1b", "context_length": 16384}]}) == 16384
    assert size({"models": [{"model": "writer:1b", "context_length": 4096}]}) == 8192          # too small: loads again
    assert size({"models": [{"model": "other:1b", "context_length": 16384}]}) == 8192
    assert size({"models": [{"model": "writer:1b", "context_length": 262144}]}) == 8192        # not a size of ours
    assert size({"models": [{"model": "writer:1b"}]}) == size({}) == size({"models": None}) == 8192   # an older Ollama
    assert len(asked) == 7
