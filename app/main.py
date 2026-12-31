"""Topic-based social feed: API + static web app.

Run:  uvicorn app.main:app --reload --port 8002
"""

import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import llm
from .core import SourceError, StaleCache, normalise_topics
from .sources import devto, hackernews, mastodon, youtube

STATIC = Path(__file__).resolve().parent.parent / "static"
SOURCES = {"youtube": youtube, "mastodon": mastodon, "hackernews": hackernews, "devto": devto}
SOURCE_TIMEOUT = 12            # one slow platform must not hold the whole feed hostage
CACHE_TTL = {"youtube": 15 * 60}  # YouTube quota is the scarcest resource
DEFAULT_TTL = 3 * 60

_cache = StaleCache(ttl=DEFAULT_TTL)


def _load_env_file():
    """Minimal .env loader so setup is just `cp .env.example .env`. Real env vars win."""
    env = Path(__file__).resolve().parent.parent / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    _load_env_file()
    app.state.http = httpx.AsyncClient(follow_redirects=True)
    yield
    await app.state.http.aclose()


app = FastAPI(title="Topic Feed", lifespan=lifespan)


async def _run_source(name: str, topics, days: int, lang: str | None, force: bool) -> tuple[dict, list[dict]]:
    module = SOURCES[name]
    terms = "|".join(f"{','.join(t.all_hashtags)}/{t.phrase}/{','.join(t.dev_tags)}" for t in topics)
    key = f"{name}:{days}:{lang}:{terms}"
    ttl = CACHE_TTL.get(name, DEFAULT_TTL)
    status = {"id": name, "name": module.NAME, "state": "ok", "message": "", "count": 0, "cached": False}

    fresh = _cache.get(key)
    age = _cache.age(key)
    if fresh is not None and age is not None and age <= ttl and not (force and age > 30):
        status.update(count=len(fresh), cached=True)
        return status, fresh

    try:
        items = await asyncio.wait_for(module.fetch(app.state.http, topics, days, lang), SOURCE_TIMEOUT)
        data = [i.to_dict() for i in items]
        _cache.set(key, data)
        status["count"] = len(data)
        return status, data
    except SourceError as exc:
        status.update(state=exc.code, message=str(exc))
    except asyncio.TimeoutError:
        status.update(state="unavailable", message=f"{module.NAME} took too long to respond.")
    except (httpx.HTTPError, ValueError) as exc:
        status.update(state="error", message=f"{module.NAME} request failed ({exc.__class__.__name__}).")

    stale = _cache.get(key, allow_stale=True)
    if stale is not None:      # better an older copy than an empty column
        status.update(count=len(stale), cached=True,
                      message=status["message"] + f" Showing results from {int((age or 0) // 60)} min ago.")
        return status, stale
    return status, []


def _ts(value: str) -> float:
    """Platforms format timestamps differently (with/without millis, Z or +00:00)."""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return 0.0


@app.get("/api/feed")
async def feed(tags: list[str] = Query(default=[], max_length=10),
               q: str | None = Query(None, max_length=200),
               days: int = Query(7, ge=1, le=30),
               lang: str = Query("en", max_length=5),
               refresh: bool = False):
    # Accept either repeated ?tags= or one comma-separated ?q= string.
    raw = list(tags) + ([s for s in (q or "").split(",")] if q else [])
    topics = await llm.expand_topics(app.state.http, raw) or normalise_topics(raw)
    if not topics:
        return JSONResponse({"error": "Add at least one keyword or #tag, e.g. “latest AI updates”."}, status_code=400)
    language = None if lang == "any" else lang

    results = await asyncio.gather(*(_run_source(n, topics, days, language, refresh) for n in SOURCES))
    statuses, items, seen = [], [], set()
    for status, data in results:
        statuses.append(status)
        for item in data:
            if item["url"] and item["url"] not in seen:   # same link shared on two platforms -> show once
                seen.add(item["url"])
                items.append(item)
    items.sort(key=lambda i: _ts(i["published_at"]), reverse=True)
    items, removed = await llm.filter_relevant(app.state.http, topics, items)
    return {
        "topics": [t.__dict__ for t in topics],
        "ai": {"enabled": llm.enabled(), "expanded": any(t.expanded for t in topics), "filtered_out": removed},
        "items": items,
        "sources": statuses,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/health")
async def health():
    return {"ok": True, "youtube_configured": bool(os.getenv("YOUTUBE_API_KEY")), "llm_configured": llm.enabled()}


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
