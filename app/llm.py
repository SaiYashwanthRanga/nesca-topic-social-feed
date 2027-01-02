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

import asyncio
import json
import re

import httpx

from . import gateway
from .core import Topic, normalise_topics

MAX_SCORED = 120         # newest posts judged per load (bounds the cost)
BATCH = 40               # smaller batches run in parallel, so the wait is shorter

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

You get numbered posts (platform, title, snippet). Return ONLY the posts to DROP, each with its reason. \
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
            "properties": {"n": {"type": "integer"},
                           "reason": {"type": "string", "enum": ["other_meaning", "passing_mention", "spam"]}}}}}},
}

def enabled() -> bool:
    return gateway.enabled()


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


def _expand_key(rules: list[Topic]) -> str:
    return "expand:" + "|".join(t.raw.lower() for t in rules)


def known_topics(raw: list[str]) -> list[Topic] | None:
    """An expansion someone already paid for, or None. Free, so the first paint can use it."""
    rules = normalise_topics(raw)
    data = gateway.saved(_expand_key(rules)) if enabled() and rules else None
    return topics_from_llm([t.raw for t in rules], data) if data else None


async def expand_topics(client: httpx.AsyncClient, raw: list[str], visitor: str = "local") -> list[Topic] | None:
    rules = normalise_topics(raw)
    if not enabled() or not rules:
        return None
    try:
        data = await gateway.ask(client, EXPAND_PROMPT, json.dumps([t.raw for t in rules]), EXPAND_SCHEMA,
                                 visitor=visitor, key=_expand_key(rules), max_tokens=700, timeout=8)
        return topics_from_llm([t.raw for t in rules], data)
    except (gateway.Refused, AttributeError, TypeError):
        return None


def _snippet(item: dict) -> str:
    text = " ".join(f"{item.get('title', '')} {item.get('text', '')}".split())
    return text[:180]


def _verdict_key(topics: list[Topic], item: dict) -> str:
    return "|".join(sorted(t.raw.lower() for t in topics)) + f"|{item['id']}"


def apply_known(topics: list[Topic], items: list[dict]) -> tuple[list[dict], int, list[dict]]:
    """Hide posts already judged off-topic. Returns (kept, hidden count, posts never judged). Free."""
    if not enabled() or not items:
        return items, 0, []
    known = gateway.verdicts([_verdict_key(topics, it) for it in items])
    kept = [it for it in items if known.get(_verdict_key(topics, it), True)]
    return kept, len(items) - len(kept), [it for it in items if _verdict_key(topics, it) not in known]


async def _judge(client: httpx.AsyncClient, topics: list[Topic], batch: list[dict], visitor: str) -> None:
    described = "\n".join(f"- {t.label or t.raw}: {t.about or t.phrase}" for t in topics)
    lines = "\n".join(f"{n}. [{it['platform']}] {_snippet(it)}" for n, it in enumerate(batch))
    try:
        data = await gateway.ask(client, FILTER_PROMPT.format(topics=described), lines, FILTER_SCHEMA,
                                 visitor=visitor, max_tokens=500)
    except gateway.Refused:
        return
    # "Drop list" rather than "keep list": models omit items from long lists, and an
    # omission should mean "keep", so a lazy answer can't silently empty the feed.
    drop = {d.get("n") for d in data.get("drop") or [] if isinstance(d, dict)}
    gateway.save_verdicts({_verdict_key(topics, it): n not in drop for n, it in enumerate(batch)})


async def filter_relevant(client: httpx.AsyncClient, topics: list[Topic], items: list[dict],
                          visitor: str = "local") -> tuple[list[dict], int]:
    """Judge the unjudged posts (in parallel batches), then hide the off-topic ones. On failure everything is kept."""
    todo = apply_known(topics, items)[2][:MAX_SCORED]
    await asyncio.gather(*(_judge(client, topics, todo[i:i + BATCH], visitor) for i in range(0, len(todo), BATCH)))
    kept, hidden, _ = apply_known(topics, items)
    return kept, hidden
