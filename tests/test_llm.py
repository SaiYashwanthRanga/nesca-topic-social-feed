import json

import httpx
import pytest

from app import llm
from app.core import Topic


def test_expansion_is_validated():
    data = {"topics": [
        {"label": "AI", "phrase": "AI", "hashtags": ["#AI", "LLM", "ai", "bad tag!"], "dev_tags": ["ai", "Machine Learning"],
         "about": "Artificial intelligence news"},
        {"label": "IPL cricket", "phrase": "", "hashtags": [], "dev_tags": [], "about": ""},   # unusable -> rules
    ]}
    a, b = llm.topics_from_llm(["latest AI updates", "ipl"], data)
    assert (a.hashtag, a.hashtags, a.dev_tags, a.expanded) == ("ai", ["llm", "badtag"], ["ai", "machinelearning"], True)
    assert b.expanded is False and b.hashtag == "ipl"


@pytest.fixture
def openai(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    llm._expand_cache.clear()
    llm._verdicts.clear()
    sent = []

    def client(payload):
        def handler(request):
            sent.append(json.loads(request.content))
            if payload is None:
                return httpx.Response(500)
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}]})
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client, sent


ITEMS = [{"id": f"x:{n}", "platform": "mastodon", "title": "", "text": t} for n, t in
         enumerate(["New open-source LLM beats GPT-4o", "Tô aí na praia #ai", "Paper: diffusion models"])]
TOPICS = [Topic(raw="AI", phrase="AI", hashtag="ai", about="Artificial intelligence", expanded=True)]


async def test_filter_drops_off_topic_and_caches(openai):
    client, sent = openai
    c = client({"drop": [{"n": 1, "reason": "Portuguese aí, not AI"}]})
    kept, removed = await llm.filter_relevant(c, TOPICS, ITEMS)
    assert [i["id"] for i in kept] == ["x:0", "x:2"] and removed == 1
    kept, _ = await llm.filter_relevant(c, TOPICS, ITEMS)     # polling: no second call for the same posts
    assert len(sent) == 1 and len(kept) == 2
    assert sent[0]["temperature"] == 0 and sent[0]["response_format"]["json_schema"]["strict"] is True


async def test_filter_failure_keeps_everything(openai):
    client, _ = openai
    kept, removed = await llm.filter_relevant(client(None), TOPICS, ITEMS)
    assert kept == ITEMS and removed == 0


async def test_no_key_means_no_ai():
    assert await llm.expand_topics(httpx.AsyncClient(), ["AI"]) is None
    assert await llm.filter_relevant(httpx.AsyncClient(), TOPICS, ITEMS) == (ITEMS, 0)
