import pytest
from fastapi.testclient import TestClient

from app import gateway, llm, main, summary
from app.core import normalise_topics

from .test_feed import fake_sources, item

EXPANSION = {"topics": [{"label": "AI", "phrase": "AI", "hashtags": ["ai", "llm"], "dev_tags": ["ai"], "about": "AI news"}]}
POSTS = [{"id": f"devto:{n}", "platform": "devto", "author": f"A{n}", "url": f"https://dev.to/{n}", "title": t, "text": ""}
         for n, t in enumerate(["Model X cuts memory use by 40 percent", "A beginner guide to neural networks",
                           "Why I stopped using agents"])]


async def test_cost_is_measured_and_expansion_reused(openai):
    client, sent = openai
    c = client(EXPANSION)
    assert (await llm.expand_topics(c, ["AI"]))[0].hashtags == ["llm"]
    assert (await llm.expand_topics(c, ["ai"]))[0].expanded and len(sent) == 1
    assert llm.known_topics(["AI"])[0].expanded
    usd, calls = gateway.spent_today()
    assert calls == 1 and usd == pytest.approx((1000 * 0.15 + 100 * 0.60) / 1e6)


async def test_budget_and_visitor_limits(openai, monkeypatch):
    client, sent = openai
    c = client(EXPANSION)
    monkeypatch.setenv("LLM_CALLS_PER_VISITOR_HOUR", "1")
    assert await llm.expand_topics(c, ["one"], "a") and await llm.expand_topics(c, ["two"], "a") is None
    assert await llm.expand_topics(c, ["two"], "b")
    monkeypatch.setenv("LLM_DAILY_BUDGET_USD", "0")
    assert await llm.expand_topics(c, ["three"], "c") is None and len(sent) == 2


def test_first_paint_and_polling_are_free(openai, monkeypatch):
    client, sent = openai
    fake_sources(monkeypatch, youtube=[item("youtube", 1, "2026-12-29T10:00:00Z")], mastodon=[], hackernews=[], devto=[])
    main._cache._data.clear()
    with TestClient(main.app) as web:
        main.app.state.http = client({**EXPANSION, "drop": [{"n": 0, "reason": "spam"}]})
        first = web.get("/api/feed", params={"tags": "AI"}).json()
        assert sent == [] and len(first["items"]) == 1 and first["ai"]["pending"] is True
        second = web.get("/api/feed", params={"tags": "AI", "ai": True}).json()
        assert len(sent) == 2 and second["items"] == [] and second["ai"]["filtered_out"] == 1
        again = web.get("/api/feed", params={"tags": "AI"}).json()      # the next visitor gets the tidy feed for free
        assert len(sent) == 2 and again["items"] == [] and again["ai"]["pending"] is False
        assert web.get("/api/usage").json()["llm_calls_today"] == 2


async def test_summary_lines_must_be_backed_by_posts(openai):
    client, sent = openai
    c = client({"points": [
        {"text": "Model X uses 40 percent less memory. (1)", "posts": [1]},
        {"text": "Model X uses 75 percent less memory.", "posts": [1]},      # number not in the post
        {"text": "Something nobody posted.", "posts": [99]},                 # no such post
        {"text": "No source at all.", "posts": []}]})
    got = await summary.brief(c, normalise_topics(["AI"]), POSTS, "scope", "v")
    assert [p["text"] for p in got["points"]] == ["Model X uses 40 percent less memory."]
    assert got["points"][0]["sources"][0]["url"] == "https://dev.to/0"
    await summary.brief(c, normalise_topics(["AI"]), POSTS, "scope", "v")
    assert len(sent) == 1


async def test_summary_without_ai_or_enough_posts(openai):
    client, sent = openai
    assert await summary.brief(client({}), normalise_topics(["AI"]), POSTS[:2], "s", "v") is None and sent == []
    assert await summary.brief(client(None), normalise_topics(["AI"]), POSTS, "s", "v") is None


def test_summary_takes_turns_between_platforms():
    many = [{**POSTS[0], "id": str(n), "platform": "mastodon"} for n in range(50)] + POSTS
    assert sum(p["platform"] == "devto" for p in summary.choose(many)) == 3
