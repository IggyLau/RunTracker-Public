"""Talk to the local language model (Ollama on this machine) for the Lab's Ask box.

Only the question and the metric catalog (query.system_prompt) are sent, never any
data. Off unless LLM_URL is set.

warm() loads the model and has it read the system prompt ahead of time, so the first
real question doesn't wait ~10-20 s for that. It must send exactly the same model,
options and system prompt as ask(), or Ollama can't reuse the work.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from ...core import config
from . import query

log = logging.getLogger("lab.llm")
NUM_CTX = 8192          # prompt ~3.3k tokens + answer + one retry; Ollama's own default may be only 4k
WARM_EVERY_S = 600      # page loads within this window don't warm again (model stays 15 min)
PASSES = 3              # a fresh model caches the prompt on the 3rd read
WARM_QUESTIONS = ("Does heat slow me down?", "Do long runs make my heart rate drift?",
                  "Does running late cost me sleep?", "Do big weeks lower my HRV?",
                  "Which cadence is best at easy pace?", "Does a short night slow my easy run?")
CACHED_PREFILL_S = 1.0  # a pass this fast means the prompt came from the cache
_lock = threading.Lock()
ASK_LOCK = threading.Lock()  # held while a real question is being answered
_state: dict[str, Any] = {"last": 0.0, "busy": False, "ok": None}


def enabled() -> bool:
    return bool(config.LLM_URL)


def preload_enabled() -> bool:
    return enabled() and config.LLM_PRELOAD


def _chat(messages: list[dict], max_tokens: int | None = None, timeout: float = 120) -> dict:
    body: dict[str, Any] = {
        "model": config.LLM_MODEL, "stream": False, "think": False, "keep_alive": config.LLM_KEEP_ALIVE,
        "options": {"temperature": 0, "num_ctx": NUM_CTX},
        "messages": [{"role": "system", "content": query.system_prompt()}] + messages,
    }
    if max_tokens is not None:
        body["options"]["num_predict"] = max_tokens
    req = urllib.request.Request(config.LLM_URL.rstrip("/") + "/api/chat", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (URL comes from our own settings)
        return json.load(r)


def _unload() -> None:
    """Ask Ollama to drop the model from memory (the next request reloads it)."""
    body = json.dumps({"model": config.LLM_MODEL, "keep_alive": 0}).encode()
    req = urllib.request.Request(config.LLM_URL.rstrip("/") + "/api/generate", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60):  # noqa: S310
        pass


def _passes() -> bool:
    """Read the prompt with different short questions until one comes back fast."""
    for q in WARM_QUESTIONS[:PASSES]:
        r = _chat([{"role": "user", "content": q}], max_tokens=1, timeout=300)
        _state["passes"] = _state.get("passes", 0) + 1
        if r.get("prompt_eval_duration", 0) / 1e9 < CACHED_PREFILL_S:
            return True
    return False


def _warm_now() -> None:
    try:
        # Qwen3.5's linear-attention layers can't be rewound, so Ollama snapshots the
        # model's state where it has seen two requests diverge. Different short
        # questions make that point the end of the system prompt, so the 3rd read is
        # served from the snapshot. After the model has run for a while, Ollama
        # (0.40.19) stops forming snapshots until it is reloaded, so if no pass is fast,
        # reload it once and warm again (unless a real question is being answered).
        cached = _passes()
        if not cached and ASK_LOCK.acquire(blocking=False):
            try:
                _unload()
                _state["reloaded"] = True
                cached = _passes()
            finally:
                ASK_LOCK.release()
        _state["ok"] = cached
    except (OSError, urllib.error.URLError, ValueError) as e:
        _state["ok"] = False
        log.warning("model warm-up failed: %s", e)
    finally:
        _state["busy"] = False


def warm() -> bool:
    """Start warming in the background. Returns True if a warm-up was started."""
    if not preload_enabled():
        return False
    with _lock:
        now = time.monotonic()
        if _state["busy"] or now - _state["last"] < WARM_EVERY_S:
            return False
        _state["busy"], _state["last"], _state["passes"] = True, now, 0
    threading.Thread(target=_warm_now, name="llm-warm", daemon=True).start()
    return True


def ask(question: str) -> dict[str, Any]:
    """Question → checked Lab state (query.to_state result). One retry if the checker
    rejects the first answer. Raises query.QueryError if both fail."""
    question = question.strip()[:500]
    msgs = [{"role": "user", "content": question}]
    text = _chat(msgs)["message"]["content"]
    try:
        return query.to_state(query.parse(text))
    except query.QueryError as e:
        msgs += [{"role": "assistant", "content": text},
                 {"role": "user", "content": f"That was rejected: {e}. Fix it and answer with the JSON object only."}]
        return query.to_state(query.parse(_chat(msgs)["message"]["content"]))
