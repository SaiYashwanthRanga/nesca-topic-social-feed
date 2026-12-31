"""Shared pieces: the unified feed item, topic normalisation and a cache that can serve stale data."""

import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any

USER_AGENT = "NescaTopicFeedPrototype/0.1"

# Words that describe *recency* or *format*, not the topic itself.
# "latest AI updates" -> the topic is "AI"; recency is handled by sorting and time windows.
STOPWORDS = {
    "latest", "new", "newest", "recent", "updates", "update", "news", "today", "this", "week", "month",
    "the", "a", "an", "and", "or", "of", "for", "on", "in", "about", "to", "with", "top", "best", "trending",
}


@dataclass
class Topic:
    raw: str                 # what the user typed, e.g. "latest AI updates"
    phrase: str              # cleaned phrase for full-text search engines, e.g. "AI"
    hashtag: str             # single tag for hashtag-only platforms, e.g. "ai"
    hashtags: list[str] = field(default_factory=list)   # extra Mastodon tags (AI expansion)
    dev_tags: list[str] = field(default_factory=list)   # dev.to tags (AI expansion)
    label: str = ""          # clean display title, e.g. "AI"
    about: str = ""          # what a relevant post is about (used by the relevance filter)
    expanded: bool = False   # True when the AI layer produced these terms

    @property
    def all_hashtags(self) -> list[str]:
        return [self.hashtag, *self.hashtags]


def normalise_topics(inputs: list[str], limit: int = 5) -> list[Topic]:
    topics, seen = [], set()
    for raw in inputs:
        raw = raw.strip().lstrip("#").strip()
        if not raw:
            continue
        # CamelCase hashtags like "MachineLearning" -> "Machine Learning" for text search.
        spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", raw)
        words = re.findall(r"[A-Za-z0-9+#.]+", spaced)
        significant = [w for w in words if w.lower() not in STOPWORDS] or words
        phrase = " ".join(significant)
        hashtag = re.sub(r"[^a-z0-9]", "", "".join(significant).lower())
        if not hashtag or hashtag in seen:
            continue
        seen.add(hashtag)
        topics.append(Topic(raw=raw, phrase=phrase, hashtag=hashtag))
        if len(topics) >= limit:
            break
    return topics


@dataclass
class FeedItem:
    id: str                          # "<platform>:<native id>"
    platform: str                    # youtube | mastodon | hackernews | devto
    kind: str                        # video | post | article | link
    url: str                         # link to the original content
    author: str
    published_at: str                # ISO 8601, UTC
    title: str = ""
    text: str = ""
    author_url: str | None = None
    avatar: str | None = None
    thumbnail: str | None = None
    images: list[str] = field(default_factory=list)
    video_id: str | None = None      # YouTube only, for an inline player
    stats: dict[str, int] = field(default_factory=dict)
    discussion_url: str | None = None  # e.g. the HN comments page for a link post
    matched: str = ""                # which topic pulled this item in

    def to_dict(self) -> dict:
        return asdict(self)


class SourceError(Exception):
    """A source failed in a way the UI should explain. `code` drives the badge."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code   # not_configured | rate_limited | quota | unavailable | error


class StaleCache:
    """TTL cache that keeps expired entries around as a fallback.

    Fresh hit -> serve it. Source fails -> serve the stale copy (flagged) rather
    than an empty column. That is the main defence against free-tier limits.
    """

    def __init__(self, ttl: int, keep_stale: int = 3600, max_items: int = 300):
        self.ttl, self.keep_stale, self.max_items = ttl, keep_stale, max_items
        self._data: dict[str, tuple[float, Any]] = {}

    def get(self, key: str, allow_stale: bool = False) -> Any | None:
        hit = self._data.get(key)
        if not hit:
            return None
        age = time.time() - hit[0]
        if age <= self.ttl or (allow_stale and age <= self.keep_stale):
            return hit[1]
        return None

    def age(self, key: str) -> float | None:
        hit = self._data.get(key)
        return time.time() - hit[0] if hit else None

    def set(self, key: str, value: Any) -> None:
        if len(self._data) >= self.max_items:
            self._data.pop(min(self._data, key=lambda k: self._data[k][0]), None)
        self._data[key] = (time.time(), value)
