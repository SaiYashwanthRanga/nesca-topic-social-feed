import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.core import FeedItem, SourceError
from app.sources import youtube

YT_OK = {"items": [{"id": {"videoId": "abc123"}, "snippet": {
    "title": "AI news &amp; tools", "description": "This week in AI", "channelTitle": "Chan",
    "channelId": "UC1", "publishedAt": "2026-12-29T10:00:00Z",
    "thumbnails": {"high": {"url": "https://i.ytimg.com/vi/abc123/hqdefault.jpg"}}}}]}


def item(platform, n, ts, url=None):
    return FeedItem(id=f"{platform}:{n}", platform=platform, kind="post", url=url or f"https://{platform}.test/{n}",
                    author="a", published_at=ts)


@pytest.fixture
def client(monkeypatch):
    main._cache._data.clear()
    with TestClient(main.app) as c:
        yield c


def fake_sources(monkeypatch, **behaviours):
    for name, behaviour in behaviours.items():
        async def fetch(client, topics, days, lang, _b=behaviour):
            if isinstance(_b, Exception):
                raise _b
            return _b
        monkeypatch.setattr(main.SOURCES[name], "fetch", fetch)


def test_merges_sorts_and_dedupes(client, monkeypatch):
    fake_sources(monkeypatch,
                 youtube=[item("youtube", 1, "2026-12-29T10:00:00Z")],
                 mastodon=[item("mastodon", 1, "2026-12-30T07:00:00.123Z"), item("mastodon", 2, "2026-12-28T00:00:00Z", url="https://same.link")],
                 hackernews=[item("hackernews", 1, "2026-12-29T12:00:00Z", url="https://same.link")],
                 devto=[])
    d = client.get("/api/feed", params={"q": "latest AI updates"}).json()
    # same.link appears twice: kept once (first source wins), then sorted newest first
    assert [i["id"] for i in d["items"]] == ["mastodon:1", "youtube:1", "mastodon:2"]
    assert all(s["state"] == "ok" for s in d["sources"])


def test_one_source_failing_does_not_break_feed(client, monkeypatch):
    fake_sources(monkeypatch,
                 youtube=SourceError("quota", "quota used"),
                 mastodon=httpx.ConnectError("boom"),
                 hackernews=[item("hackernews", 1, "2026-12-29T12:00:00Z")],
                 devto=[item("devto", 1, "2026-12-29T11:00:00Z")])
    d = client.get("/api/feed", params={"tags": ["AI"]}).json()
    states = {s["id"]: s["state"] for s in d["sources"]}
    assert states == {"youtube": "quota", "mastodon": "error", "hackernews": "ok", "devto": "ok"}
    assert len(d["items"]) == 2


def test_serves_stale_cache_when_source_fails(client, monkeypatch):
    fake_sources(monkeypatch, youtube=[], hackernews=[], devto=[], mastodon=[item("mastodon", 1, "2026-12-30T07:00:00Z")])
    client.get("/api/feed", params={"q": "AI"})
    key = next(k for k in main._cache._data if k.startswith("mastodon"))
    ts, val = main._cache._data[key]
    main._cache._data[key] = (ts - 600, val)               # expire it
    fake_sources(monkeypatch, mastodon=SourceError("rate_limited", "slow down."))
    d = client.get("/api/feed", params={"q": "AI"}).json()
    m = next(s for s in d["sources"] if s["id"] == "mastodon")
    assert m["state"] == "rate_limited" and m["cached"] and len(d["items"]) == 1


def test_requires_a_topic(client):
    assert client.get("/api/feed").status_code == 400


async def test_youtube_parsing_and_quota(monkeypatch):
    monkeypatch.setenv("YOUTUBE_API_KEY", "test")
    from app.core import normalise_topics
    topics = normalise_topics(["AI"])
    ok = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=YT_OK)))
    [v] = await youtube.fetch(ok, topics, 7, "en")
    assert v.title == "AI news & tools" and v.video_id == "abc123" and v.url.endswith("abc123")
    quota = {"error": {"errors": [{"reason": "quotaExceeded"}]}}
    bad = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(403, json=quota)))
    with pytest.raises(SourceError) as e:
        await youtube.fetch(bad, topics, 7, "en")
    assert e.value.code == "quota"


async def test_youtube_without_key_is_skipped(monkeypatch):
    monkeypatch.delenv("YOUTUBE_API_KEY", raising=False)
    with pytest.raises(SourceError) as e:
        await youtube.fetch(None, [], 7, None)
    assert e.value.code == "not_configured"


async def test_failed_ai_search_keeps_the_plain_results(monkeypatch):
    from app.core import Topic, normalise_topics
    main._cache._data.clear()
    main.app.state.http = None
    plain, smart = normalise_topics(["space"]), [Topic(raw="space", phrase="space", hashtag="nasa", expanded=True)]
    fake_sources(monkeypatch, mastodon=[item("mastodon", 1, "2026-12-30T07:00:00Z")])
    await main._run_source("mastodon", plain, 7, "en", False)
    fake_sources(monkeypatch, mastodon=httpx.ReadTimeout("slow"))
    status, items = await main._run_source("mastodon", smart, 7, "en", False, plain)
    assert status["state"] == "ok" and len(items) == 1


async def test_slow_source_does_not_delay_first_view_and_still_arrives(monkeypatch):
    import asyncio

    from app.core import normalise_topics
    main._cache._data.clear()
    main.app.state.http = None
    calls = []

    async def slow(client, topics, days, lang):
        calls.append(1)
        await asyncio.sleep(0.1)
        return [item("mastodon", 1, "2026-12-30T07:00:00Z")]
    monkeypatch.setattr(main.SOURCES["mastodon"], "fetch", slow)
    topics = normalise_topics(["space"])
    status, items = await main._run_source("mastodon", topics, 7, "en", False, wait=0.01)
    assert status["state"] == "unavailable" and items == []
    status, items = await main._run_source("mastodon", topics, 7, "en", False)     # joins the same fetch
    assert status["state"] == "ok" and len(items) == 1 and len(calls) == 1


async def test_failed_source_is_not_retried_at_once(monkeypatch):
    from app.core import normalise_topics
    main._cache._data.clear()
    main.app.state.http = None
    calls = []

    async def broken(client, topics, days, lang):
        calls.append(1)
        raise httpx.ReadTimeout("slow")
    monkeypatch.setattr(main.SOURCES["hackernews"], "fetch", broken)
    topics = normalise_topics(["space"])
    for _ in range(3):
        status, _items = await main._run_source("hackernews", topics, 7, "en", False)
        assert status["state"] == "error" and not status["late"]
    assert len(calls) == 1
    await main._run_source("hackernews", topics, 7, "en", True)     # the refresh button does try again
    assert len(calls) == 2
