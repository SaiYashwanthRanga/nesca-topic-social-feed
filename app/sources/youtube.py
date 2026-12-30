"""YouTube via the official YouTube Data API v3.

Why: it is the only permitted way to search YouTube programmatically. It is
free with a Google Cloud API key (10,000 quota units/day). A search costs 100
units, so roughly 100 uncached searches a day, which is why results are cached
for 15 minutes and the source is skipped (not failed) when no key is set.
Scraping youtube.com search pages would break YouTube's Terms of Service.
"""

import os
from datetime import datetime, timedelta, timezone

import httpx

from ..core import FeedItem, SourceError, Topic

API = "https://www.googleapis.com/youtube/v3/search"
NAME = "YouTube"


async def fetch(client: httpx.AsyncClient, topics: list[Topic], days: int, lang: str | None) -> list[FeedItem]:
    key = os.getenv("YOUTUBE_API_KEY")
    if not key:
        raise SourceError("not_configured", "Add a free YOUTUBE_API_KEY to .env to include YouTube videos.")
    after = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    # One call for all topics: YouTube treats "|" as OR, which saves quota (100 units per call).
    params = {
        "part": "snippet", "type": "video", "maxResults": 20, "order": "relevance",
        "q": " | ".join(t.phrase for t in topics), "publishedAfter": after,
        "safeSearch": "moderate", "key": key,
    }
    if lang:
        params["relevanceLanguage"] = lang
    resp = await client.get(API, params=params, timeout=10)
    if resp.status_code in (400, 403):
        reasons = {e.get("reason") for e in resp.json().get("error", {}).get("errors", [])}
        if reasons & {"quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded"}:
            raise SourceError("quota", "YouTube's free daily quota is used up. It resets at midnight Pacific time.")
        raise SourceError("error", "YouTube rejected the API key. Check YOUTUBE_API_KEY.")
    resp.raise_for_status()

    items = []
    for row in resp.json().get("items", []):
        vid = row.get("id", {}).get("videoId")
        sn = row.get("snippet", {})
        if not vid:
            continue
        thumbs = sn.get("thumbnails", {})
        thumb = (thumbs.get("high") or thumbs.get("medium") or thumbs.get("default") or {}).get("url")
        items.append(FeedItem(
            id=f"youtube:{vid}", platform="youtube", kind="video",
            url=f"https://www.youtube.com/watch?v={vid}",
            title=_unescape(sn.get("title", "")), text=_unescape(sn.get("description", "")),
            author=sn.get("channelTitle", "YouTube channel"),
            author_url=f"https://www.youtube.com/channel/{sn.get('channelId')}" if sn.get("channelId") else None,
            published_at=sn.get("publishedAt", ""), thumbnail=thumb, video_id=vid,
            matched=_which(topics, sn),
        ))
    return items


def _unescape(s: str) -> str:
    import html
    return html.unescape(s)


def _which(topics: list[Topic], sn: dict) -> str:
    hay = f"{sn.get('title', '')} {sn.get('description', '')}".lower()
    return next((t.raw for t in topics if t.phrase.lower() in hay), topics[0].raw)
