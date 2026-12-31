"""DEV Community (dev.to) via its public Forem API.

Why: the read endpoints are public and documented, need no key, and return
articles with cover images and author details. Trade-off: tag-based, and tags
are single lowercase words ("machinelearning", not "machine learning").
"""

import asyncio
from datetime import datetime, timedelta, timezone

import httpx

from ..core import USER_AGENT, FeedItem, SourceError, Topic

API = "https://dev.to/api/articles/latest"
NAME = "DEV Community"


async def _one(client: httpx.AsyncClient, topic: Topic, tag: str, cutoff: datetime) -> list[FeedItem]:
    resp = await client.get(API, params={"tag": tag, "per_page": 20},
                            headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.forem.api-v1+json"},
                            timeout=10)
    if resp.status_code == 429:
        raise SourceError("rate_limited", "DEV is rate-limiting requests.")
    resp.raise_for_status()
    items = []
    for a in resp.json():
        published = a.get("published_timestamp") or a.get("published_at") or ""
        try:
            if datetime.fromisoformat(published.replace("Z", "+00:00")) < cutoff:
                continue
        except ValueError:
            pass
        user = a.get("user", {})
        items.append(FeedItem(
            id=f"devto:{a['id']}", platform="devto", kind="article", url=a.get("url", ""),
            title=a.get("title", ""), text=a.get("description", ""),
            author=user.get("name") or user.get("username") or "DEV author",
            author_url=f"https://dev.to/{user.get('username')}" if user.get("username") else None,
            avatar=user.get("profile_image_90"), published_at=published,
            thumbnail=a.get("cover_image") or None,
            stats={"reactions": a.get("public_reactions_count") or a.get("positive_reactions_count") or 0,
                   "comments": a.get("comments_count") or 0},
            matched=topic.raw,
        ))
    return items


async def fetch(client: httpx.AsyncClient, topics: list[Topic], days: int, lang: str | None) -> list[FeedItem]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    # AI expansion gives real DEV tags ("machinelearning"), or none for non-tech topics (skip DEV then).
    jobs = [(t, tag) for t in topics for tag in (t.dev_tags if t.expanded else [t.hashtag])[:2]]
    if not jobs:
        return []
    results = await asyncio.gather(*(_one(client, t, tag, cutoff) for t, tag in jobs), return_exceptions=True)
    items = [i for r in results if not isinstance(r, Exception) for i in r]
    errors = [r for r in results if isinstance(r, Exception)]
    if not items and errors:
        raise errors[0] if isinstance(errors[0], SourceError) else SourceError("error", "DEV search failed.")
    return items
