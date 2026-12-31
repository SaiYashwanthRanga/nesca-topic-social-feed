import pytest


@pytest.fixture(autouse=True)
def no_real_llm(monkeypatch):
    """Tests never call OpenAI, even if a developer's .env has a key. LLM tests opt in with a mock."""
    monkeypatch.setenv("OPENAI_API_KEY", "")
