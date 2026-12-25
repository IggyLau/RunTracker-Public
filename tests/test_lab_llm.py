"""The Lab's local language model: warm-up on page load, and ask()."""
import threading

import pytest
from fastapi.testclient import TestClient

from app.core import config
from app.modules.lab import llm, query


@pytest.fixture()
def calls(monkeypatch):
    class Seen(list):
        pass
    seen, done = Seen(), threading.Event()

    def fake_chat(messages, max_tokens=None, timeout=120):
        seen.append((messages, max_tokens))
        cached = len(seen) >= 3                      # pretend the cache sticks on the 3rd read
        if cached:
            done.set()
        return {"message": {"content": "{}"}, "prompt_eval_duration": 0.1e9 if cached else 15e9}

    monkeypatch.setattr(llm, "_chat", fake_chat)
    monkeypatch.setattr(llm, "_state", {"last": 0.0, "busy": False, "ok": None})
    monkeypatch.setattr(llm, "_unload", lambda: seen.append(("unload", None)))
    monkeypatch.setattr(config, "LLM_URL", "http://host.docker.internal:11434")
    monkeypatch.setattr(config, "LLM_PRELOAD", True)
    seen.done = done
    return seen


@pytest.fixture()
def client(tmp_path, monkeypatch, auth_password_hash):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "APP_PASSWORD_HASH", auth_password_hash)
    from app.main import app
    return TestClient(app)


def test_warm_is_off_unless_configured(monkeypatch, calls):
    monkeypatch.setattr(config, "LLM_PRELOAD", False)
    assert llm.warm() is False
    monkeypatch.setattr(config, "LLM_PRELOAD", True)
    monkeypatch.setattr(config, "LLM_URL", None)
    assert llm.warm() is False
    assert calls == []


def test_warm_runs_once_per_minute_in_background(calls):
    assert llm.warm() is True
    assert calls.done.wait(5)
    assert calls.done.wait(5)
    llm_done = [mt for _, mt in calls]
    assert llm_done == [1, 1, 1]               # 1-token reads until a fast (cached) one, then stop
    assert len({m[0]["content"] for m, _ in calls}) == 3   # different questions each pass
    assert llm.warm() is False                 # a second page load right after doesn't warm again


def test_warm_failure_is_quiet(monkeypatch, calls):
    def boom(*a, **k):
        raise OSError("ollama not running")
    monkeypatch.setattr(llm, "_chat", boom)
    llm._warm_now()
    assert llm._state["ok"] is False and llm._state["busy"] is False


def test_ask_retries_once_with_the_reason(monkeypatch):
    good = query.EXAMPLES[0][1]
    answers = iter(['{"status": "ok", "level": "runs", "x": "shoe_type", "y": "pace"}', query.json.dumps(good)])
    sent = []
    monkeypatch.setattr(llm, "_chat", lambda m, **k: sent.append(m) or {"message": {"content": next(answers)}})
    assert llm.ask("Does a short night slow me?")["state"]["x"] == "sleep_vs"
    assert "shoe_type" in sent[1][-1]["content"]


def test_warm_route_needs_login_and_same_site(client, calls):
    assert client.post("/lab/warm").status_code == 401
    r = client.post("/lab/warm", auth=("u", "pw"), headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    r = client.post("/lab/warm", auth=("u", "pw"), headers={"Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200 and r.json()["enabled"] is True


def test_pages_ask_for_warm_up_only_when_preload_is_on(client, monkeypatch, calls):
    assert "/lab/warm" in client.get("/lab/", auth=("u", "pw")).text
    monkeypatch.setattr(config, "LLM_PRELOAD", False)
    assert "/lab/warm" not in client.get("/lab/", auth=("u", "pw")).text


# ------------------------------------------------------------------ /lab/ask
SAME = {"Sec-Fetch-Site": "same-origin"}


def test_ask_route_needs_login_same_site_and_setup(client, monkeypatch):
    assert client.post("/lab/ask", json={"question": "hi there"}).status_code == 401
    r = client.post("/lab/ask", json={"question": "hi there"}, auth=("u", "pw"), headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    monkeypatch.setattr(config, "LLM_URL", None)
    r = client.post("/lab/ask", json={"question": "hi there"}, auth=("u", "pw"), headers=SAME)
    assert r.status_code == 503 and "error" in r.json()


def test_ask_route_returns_lab_state(client, monkeypatch):
    monkeypatch.setattr(config, "LLM_URL", "http://ollama:11434")
    monkeypatch.setattr(llm, "ask", lambda q: query.to_state(query.EXAMPLES[0][1]))
    r = client.post("/lab/ask", json={"question": "Does a short night slow me?"}, auth=("u", "pw"), headers=SAME)
    assert r.status_code == 200 and r.json()["state"]["x"] == "sleep_vs"


def test_ask_route_limits_and_errors(client, monkeypatch):
    from app.modules.lab import routes as lab_routes
    monkeypatch.setattr(config, "LLM_URL", "http://ollama:11434")
    post = lambda q: client.post("/lab/ask", json={"question": q}, auth=("u", "pw"), headers=SAME)
    assert post("x").status_code == 400 and post("y" * 301).status_code == 400

    def bad(q):
        raise query.QueryError("nope")
    monkeypatch.setattr(llm, "ask", bad)
    assert post("does heat matter?").status_code == 422

    def down(q):
        raise OSError("connection refused")
    monkeypatch.setattr(llm, "ask", down)
    assert post("does heat matter?").status_code == 503

    assert lab_routes._asking.acquire()          # a question is already being answered
    try:
        assert post("does heat matter?").status_code == 429
    finally:
        lab_routes._asking.release()


def test_ask_box_only_shown_when_set_up(client, monkeypatch):
    monkeypatch.setattr(config, "LLM_URL", "http://ollama:11434")
    html = client.get("/lab/", auth=("u", "pw")).text
    assert 'id="ask"' in html and "MAX_SHOWN = 3" in html and "MAX_CARDS = 3" in html
    monkeypatch.setattr(config, "LLM_URL", None)
    assert 'id="ask"' not in client.get("/lab/", auth=("u", "pw")).text


def test_warm_reloads_the_model_once_if_the_cache_is_stuck(monkeypatch, calls):
    slow = {"message": {"content": "{}"}, "prompt_eval_duration": 15e9}
    monkeypatch.setattr(llm, "_chat", lambda m, **k: calls.append((m, 1)) or slow)
    llm._warm_now()
    kinds = ["unload" if c[0] == "unload" else "read" for c in calls]
    assert kinds == ["read"] * 3 + ["unload"] + ["read"] * 3
    assert llm._state["ok"] is False


def test_warm_never_reloads_while_a_question_is_answered(monkeypatch, calls):
    slow = {"message": {"content": "{}"}, "prompt_eval_duration": 15e9}
    monkeypatch.setattr(llm, "_chat", lambda m, **k: calls.append((m, 1)) or slow)
    with llm.ASK_LOCK:
        llm._warm_now()
    assert not any(c[0] == "unload" for c in calls)
