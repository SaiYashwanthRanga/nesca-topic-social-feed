"""Mastodon (the fediverse) via public hashtag timelines.

Why: GET /api/v1/timelines/tag/:hashtag is a documented, unauthenticated public
endpoint, so it is permitted without an account. It returns real posts with
images and videos. Trade-off: it matches hashtags, not free text, and only
covers posts known to the chosen instance (mastodon.social by default, the
largest server, which federates posts from many others).
"""

import os
import re
from html import unescape
from html.parser import HTMLParser

import httpx

from ..core import USER_AGENT, FeedItem, SourceError, Topic

INSTANCE = os.getenv("MASTODON_INSTANCE", "https://mastodon.social")
NAME = "Mastodon"


class _TextOnly(HTMLParser):
    """Mastodon content is HTML. We keep only text, so no third-party markup reaches the page."""

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("br", "p") and self.parts:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def html_to_text(html: str) -> str:
    p = _TextOnly()
    p.feed(html or "")
    return re.sub(r"\n{3,}", "\n\n", unescape("".join(p.parts))).strip()


async def fetch(client: httpx.AsyncClient, topics: list[Topic], days: int, lang: str | None) -> list[FeedItem]:
    wanted = list(dict.fromkeys(tag for t in topics for tag in t.all_hashtags))[:8]
    first, *rest = wanted
    params: list[tuple[str, str | int]] = [("limit", 40)] + [("any[]", tag) for tag in rest]
    resp = await client.get(f"{INSTANCE}/api/v1/timelines/tag/{first}", params=params,
                            headers={"User-Agent": USER_AGENT}, timeout=10)
    if resp.status_code == 429:
        raise SourceError("rate_limited", "Mastodon is rate-limiting requests (300 per 5 minutes). Showing cached posts if any.")
    if resp.status_code in (401, 403):
        raise SourceError("unavailable", f"{INSTANCE} does not allow public hashtag timelines.")
    resp.raise_for_status()

    items = []
    for s in resp.json():
        s = s.get("reblog") or s
        if s.get("sensitive") or s.get("visibility") != "public":
            continue  # respect content warnings and non-public posts
        if lang and s.get("language") not in (lang, None):
            continue
        acct = s.get("account", {})
        media = s.get("media_attachments", [])
        images = [m.get("preview_url") for m in media if m.get("type") in ("image", "gifv", "video") and m.get("preview_url")]
        has_video = any(m.get("type") in ("video", "gifv") for m in media)
        tags = {t.get("name", "").lower() for t in s.get("tags", [])}
        items.append(FeedItem(
            id=f"mastodon:{s['id']}", platform="mastodon", kind="video" if has_video else "post",
            url=s.get("url") or s.get("uri"), text=html_to_text(s.get("content", ""))[:600],
            author=acct.get("display_name") or acct.get("username") or "Mastodon user",
            author_url=acct.get("url"), avatar=acct.get("avatar_static"),
            published_at=s.get("created_at", ""), images=images[:4],
            stats={"likes": s.get("favourites_count", 0), "boosts": s.get("reblogs_count", 0),
                   "replies": s.get("replies_count", 0)},
            matched=next((t.raw for t in topics if set(t.all_hashtags) & set(tags)), topics[0].raw),
        ))
    return items
