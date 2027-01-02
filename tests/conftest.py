import json

import httpx
import pytest

from app import gateway, main, summary


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """Tests never call OpenAI, even if a developer's .env has a key, and never share saved answers."""
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("LLM_DAILY_BUDGET_USD", "0.10")
    monkeypatch.setattr(gateway, "STATE", str(tmp_path / "state.db"))
    monkeypatch.setattr(gateway, "_db", None)
    gateway._visitors.clear()
    summary.recent._data.clear()
    main._failed.clear()
    main._running.clear()


@pytest.fixture
def openai(monkeypatch):
    """A fake OpenAI: (client factory, recorded requests)."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    sent = []

    def client(payload):
        def handler(request):
            sent.append(json.loads(request.content))
            if payload is None:
                return httpx.Response(500)
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}],
                                             "usage": {"prompt_tokens": 1000, "completion_tokens": 100}})
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client, sent
