"""Hacker News via the official Algolia search API (hn.algolia.com).

Why: free, no key, documented for public use, full-text search with a time
filter. Trade-off: link posts with no media; we drop 1–2 point posts to cut
spam, which hides the very newest stories until they get a couple of upvotes.
"""

import asyncio
import time

import httpx

from ..core import FeedItem, SourceError, Topic
from .mastodon import html_to_text

API = "https://hn.algolia.com/api/v1/search_by_date"
NAME = "Hacker News"


async def _one(client: httpx.AsyncClient, topic: Topic, since: int) -> list[FeedItem]:
    resp = await client.get(API, params={
        "query": topic.phrase, "tags": "story", "hitsPerPage": 20,
        "numericFilters": f"created_at_i>{since},points>2",
    }, timeout=10)
    if resp.status_code == 429:
        raise SourceError("rate_limited", "Hacker News search is rate-limiting requests.")
    resp.raise_for_status()
    items = []
    for h in resp.json().get("hits", []):
        discussion = f"https://news.ycombinator.com/item?id={h['objectID']}"
        items.append(FeedItem(
            id=f"hackernews:{h['objectID']}", platform="hackernews", kind="link",
            url=h.get("url") or discussion, title=h.get("title") or "",
            text=html_to_text(h.get("story_text") or "")[:400],
            author=h.get("author", "HN user"), author_url=f"https://news.ycombinator.com/user?id={h.get('author')}",
            published_at=h.get("created_at", ""),
            stats={"points": h.get("points") or 0, "comments": h.get("num_comments") or 0},
            discussion_url=discussion, matched=topic.raw,
        ))
    return items


async def fetch(client: httpx.AsyncClient, topics: list[Topic], days: int, lang: str | None) -> list[FeedItem]:
    since = int(time.time()) - days * 86400
    results = await asyncio.gather(*(_one(client, t, since) for t in topics), return_exceptions=True)
    items = [i for r in results if not isinstance(r, Exception) for i in r]
    errors = [r for r in results if isinstance(r, Exception)]
    if not items and errors:
        raise errors[0] if isinstance(errors[0], SourceError) else SourceError("error", "Hacker News search failed.")
    return items
