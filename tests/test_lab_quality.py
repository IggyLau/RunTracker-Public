"""Key numbers behind the Lab's Ask box that must not drift.

1. Known-answer checks for the metrics people ask about (sleep debt, ran_day).
2. The prompt fits the context window with room to spare, and is the same every
   time on a given day (otherwise Ollama's prompt cache can never hit).
3. warm() and ask() send the same model, options and system prompt: the warm-up is
   useless if they differ in any byte before the question.
"""
import json
from datetime import date, timedelta

from app.core import config
from app.modules.lab import llm, metrics, query

# ------------------------------------------------------------------ 1. known answers
def _nights(d0: date, mins: list[int]) -> dict[str, dict]:
    return {(d0 + timedelta(days=i)).isoformat(): {"sleep_min": m} for i, m in enumerate(mins)}


def test_sleep_debt_known_answer():
    d = date(2026, 11, 28)
    h = _nights(d - timedelta(days=28), [420] * 26 + [360, 390, 420])  # D-2, D-1, D
    b = metrics.baselines(h, d)
    assert b["debt3"] == 90           # (420-360) + (420-390) + (420-420)
    assert b["sleep_vs"] == 0         # last night equals the usual 7 h


def test_sleep_debt_scales_up_when_one_night_is_missing_and_needs_a_baseline():
    d = date(2026, 11, 28)
    h = _nights(d - timedelta(days=28), [420] * 28 + [360])  # ... D-1, D
    del h[(d - timedelta(days=1)).isoformat()]           # D-1 not tracked
    assert metrics.baselines(h, d)["debt3"] == 90        # (0 + 60) over 2 nights, x 3/2
    few = _nights(d - timedelta(days=5), [420] * 6)       # under 7 nights of history
    assert metrics.baselines(few, d)["debt3"] is None


# ------------------------------------------------------------------ 2. prompt
def test_prompt_fits_the_context_window_with_room():
    p = query.system_prompt(date(2026, 11, 28))
    est_tokens = len(p) / 3.2                                 # measured 10.7k chars ≈ 3.2k tokens
    assert est_tokens + 150 + 600 < llm.NUM_CTX * 0.6         # answer + one retry, 40% headroom
    assert len(p) < 14_000, "prompt grew: every cold question gets slower (≈1.4 s per 1k chars on 9B)"


def test_prompt_is_identical_for_the_same_day():
    assert query.system_prompt(date(2026, 11, 28)) == query.system_prompt(date(2026, 11, 28))


# ------------------------------------------------------------------ 3. warm-up = ask
def test_warm_and_ask_share_everything_before_the_question(monkeypatch):
    sent = []

    class Resp:
        def __init__(self, body):
            self.body = body
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self):
            return self.body

    def fake_urlopen(req, timeout=0):
        body = json.loads(req.data)
        sent.append(body)
        content = json.dumps(query.EXAMPLES[0][1])
        return Resp(json.dumps({"message": {"content": content}, "prompt_eval_duration": 1e8}).encode())

    monkeypatch.setattr(config, "LLM_URL", "http://ollama:11434")
    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    llm._warm_now()
    llm.ask("Does a short night slow my next easy run?")
    warm, ask = sent[0], sent[-1]
    strip = lambda b: {**b, "messages": b["messages"][:1],
                       "options": {k: v for k, v in b["options"].items() if k != "num_predict"}}
    assert strip(warm) == strip(ask)
    assert warm["options"]["num_predict"] == 1 and "num_predict" not in ask["options"]
    assert ask["options"]["num_ctx"] == llm.NUM_CTX and ask["think"] is False
