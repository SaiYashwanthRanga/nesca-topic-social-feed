"""Optional AI layer for the feed (enabled by OPENAI_API_KEY).

Two jobs, both with strict JSON schemas, temperature 0 and a safe fallback:

1. expand_topics: people type "latest AI updates" or "IPL", but each platform
   searches differently. Mastodon only matches exact hashtags, DEV only its own
   tag list, Hacker News and YouTube free text. The model turns each topic into
   the right search terms per platform (several hashtags, valid DEV tags, a
   precise text phrase).
2. filter_relevant: keyword search is noisy ("#ai" also matches Portuguese "aí",
   "Java" the island, crypto spam). The model reads titles and snippets and keeps
   only posts that are really about the topic.

If the key is missing, the call fails or times out, the rules-based topics and
the unfiltered feed are used, so the AI layer can only make results better.
"""

import json
import os
import re

import httpx

from .core import Topic, normalise_topics

API = "https://api.openai.com/v1/chat/completions"
MAX_SCORED = 80          # posts per relevance call (keeps latency and cost bounded)

EXPAND_PROMPT = """You prepare social-media searches. For each topic the user typed, return search terms \
tuned for four platforms. Return only the JSON the schema asks for, one entry per topic, same order.

For each topic:
- label: the topic as a short, clean title ("latest AI updates" -> "AI"; "ipl" -> "IPL cricket").
  Words about recency ("latest", "news", "updates", "today") are not part of the topic.
- phrase: 1-3 words for full-text search on YouTube and Hacker News: the most common, unambiguous name
  of the subject itself ("AI", "IPL cricket", "Rust programming language"). Fix typos. Never add
  recency or format words such as "news", "latest", "updates", "video".
- hashtags: 2-4 Mastodon hashtags without "#", lowercase, letters and digits only, most popular first.
  Each must be SPECIFIC to this topic: ["ai", "artificialintelligence", "llm"], ["rustlang", "rust"],
  ["ipl", "ipl2027"], ["climatechange", "climatecrisis"]. Never use broad umbrella tags that mostly
  carry other subjects ("programming", "coding", "tech", "sports", "news", "environment", "ml").
- dev_tags: 1-2 tags as used on dev.to (lowercase letters/digits only, e.g. "ai", "machinelearning",
  "javascript", "webdev"). Use [] if the topic has nothing to do with software or technology.
- about: one sentence describing what a relevant post is about, used later to judge relevance.
"""

EXPAND_SCHEMA = {
    "name": "topic_expansion", "strict": True,
    "schema": {"type": "object", "additionalProperties": False, "required": ["topics"], "properties": {
        "topics": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["label", "phrase", "hashtags", "dev_tags", "about"],
            "properties": {
                "label": {"type": "string"}, "phrase": {"type": "string"},
                "hashtags": {"type": "array", "items": {"type": "string"}},
                "dev_tags": {"type": "array", "items": {"type": "string"}},
                "about": {"type": "string"},
            }}}}},
}

FILTER_PROMPT = """You are the relevance filter for a topic-based social feed. The user follows these topics:
{topics}

You get numbered posts (platform, title, snippet). Return ONLY the posts to DROP, each with a short reason. \
Every post you do not list is kept, so list a post only when you are confident it should go. Drop a post when:
- the keyword appears with a different meaning (e.g. Portuguese "aí" for #ai, Java the island for Java code,
  Apple fruit for Apple Inc.),
- the topic is only a passing mention, an unrelated hashtag stuffed at the end, or the post is spam,
  a giveaway, a crypto pump or pure advertising with no information.
Posts that are on topic are kept even if short, informal, opinionated or in another language.
When unsure, do not list the post."""

FILTER_SCHEMA = {
    "name": "relevance", "strict": True,
    "schema": {"type": "object", "additionalProperties": False, "required": ["drop"], "properties": {
        "drop": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["n", "reason"],
            "properties": {"n": {"type": "integer"}, "reason": {"type": "string"}}}}}},
}

_expand_cache: dict[str, list[Topic]] = {}
_verdicts: dict[str, bool] = {}   # "<topics key>|<item id>" -> relevant?


def enabled() -> bool:
    return bool(os.getenv("OPENAI_API_KEY"))


async def _ask(client: httpx.AsyncClient, system: str, user: str, schema: dict, timeout: float) -> dict:
    resp = await client.post(
        API, headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"}, timeout=timeout,
        json={"model": os.getenv("OPENAI_MODEL", "gpt-4o-mini"), "temperature": 0,
              "response_format": {"type": "json_schema", "json_schema": schema},
              "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
    resp.raise_for_status()
    return json.loads(resp.json()["choices"][0]["message"]["content"])


def _clean_tag(tag: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(tag).lower())[:40]


def topics_from_llm(raw: list[str], data: dict) -> list[Topic]:
    """Validate the model's answer; fall back to rules for any topic it got wrong."""
    rules = normalise_topics(raw)
    entries = data.get("topics") or []
    out, seen = [], set()
    for i, base in enumerate(rules):
        e = entries[i] if i < len(entries) and isinstance(entries[i], dict) else {}
        tags = [t for t in dict.fromkeys(map(_clean_tag, e.get("hashtags") or [])) if t][:4]
        phrase = re.sub(r"[^\w\s+#.\-]", "", str(e.get("phrase") or "")).strip()[:60]
        if not tags or not phrase:
            out.append(base)
            continue
        primary = tags[0]
        if primary in seen:
            continue
        seen.add(primary)
        out.append(Topic(
            raw=base.raw, phrase=phrase, hashtag=primary, hashtags=tags[1:],
            dev_tags=[t for t in dict.fromkeys(map(_clean_tag, e.get("dev_tags") or [])) if t][:2],
            label=str(e.get("label") or base.raw)[:40], about=str(e.get("about") or "")[:200], expanded=True))
    return out


async def expand_topics(client: httpx.AsyncClient, raw: list[str]) -> list[Topic] | None:
    if not enabled():
        return None
    rules = normalise_topics(raw)
    if not rules:
        return None
    key = "|".join(t.raw.lower() for t in rules)
    if key in _expand_cache:
        return _expand_cache[key]
    try:
        data = await _ask(client, EXPAND_PROMPT, json.dumps([t.raw for t in rules]), EXPAND_SCHEMA, timeout=8)
    except Exception:
        return None
    topics = topics_from_llm([t.raw for t in rules], data)
    if len(_expand_cache) > 300:
        _expand_cache.clear()
    _expand_cache[key] = topics
    return topics


def _snippet(item: dict) -> str:
    text = " ".join(f"{item.get('title', '')} {item.get('text', '')}".split())
    return text[:220]


async def filter_relevant(client: httpx.AsyncClient, topics: list[Topic], items: list[dict]) -> tuple[list[dict], int]:
    """Returns (kept items, number removed). Never raises: on failure everything is kept."""
    if not enabled() or not items:
        return items, 0
    tkey = "|".join(t.hashtag for t in topics)
    todo = [it for it in items if f"{tkey}|{it['id']}" not in _verdicts][:MAX_SCORED]
    if todo:
        described = "\n".join(f"- {t.label or t.raw}: {t.about or t.phrase}" for t in topics)
        lines = "\n".join(f"{n}. [{it['platform']}] {_snippet(it)}" for n, it in enumerate(todo))
        try:
            data = await _ask(client, FILTER_PROMPT.format(topics=described), lines, FILTER_SCHEMA, timeout=12)
            # "Drop list" rather than "keep list": models omit items from long lists, and an
            # omission should mean "keep", so a lazy answer can't silently empty the feed.
            drop = {d.get("n") for d in data.get("drop", []) if isinstance(d, dict)}
            for n, it in enumerate(todo):
                _verdicts[f"{tkey}|{it['id']}"] = n not in drop
        except Exception:
            return items, 0
        if len(_verdicts) > 20000:
            _verdicts.clear()
    kept = [it for it in items if _verdicts.get(f"{tkey}|{it['id']}", True)]
    return kept, len(items) - len(kept)
