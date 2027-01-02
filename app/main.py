"""Topic-based social feed: API + static web app.

Run:  uvicorn app.main:app --reload --port 8002
"""

import asyncio
import hashlib
import os
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import gateway, llm, summary
from .core import SourceError, StaleCache, normalise_topics
from .sources import devto, hackernews, mastodon, youtube

STATIC = Path(__file__).resolve().parent.parent / "static"
SOURCES = {"youtube": youtube, "mastodon": mastodon, "hackernews": hackernews, "devto": devto}
SOURCE_TIMEOUT = 12            # one slow platform must not hold the whole feed hostage
RETRY_AFTER = 60               # after a failure, do not make readers wait for that search again this soon
FIRST_PAINT_TIMEOUT = 4        # the first view waits even less; slow platforms join a moment later
CACHE_TTL = {"youtube": 15 * 60}  # YouTube quota is the scarcest resource
DEFAULT_TTL = 3 * 60

_cache = StaleCache(ttl=DEFAULT_TTL)
_failed: dict[str, tuple[float, SourceError]] = {}
_running: dict[str, asyncio.Task] = {}   # fetches in progress, shared by everyone asking for the same thing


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


def _key(name: str, topics, days: int, lang: str | None) -> str:
    terms = "|".join(f"{','.join(t.all_hashtags)}/{t.phrase}/{','.join(t.dev_tags)}" for t in topics)
    return f"{name}:{days}:{lang}:{terms}"


async def _fetch(name: str, key: str, topics, days: int, lang: str | None) -> list[dict]:
    """One live fetch. The outcome is remembered either way, even if nobody is waiting for it any more."""
    label = SOURCES[name].NAME
    try:
        items = await asyncio.wait_for(SOURCES[name].fetch(app.state.http, topics, days, lang), SOURCE_TIMEOUT)
        data = [i.to_dict() for i in items]
    except SourceError as exc:
        failure = exc
    except asyncio.TimeoutError:
        failure = SourceError("unavailable", f"{label} took too long to respond.")
    except (httpx.HTTPError, ValueError) as exc:
        failure = SourceError("error", f"{label} request failed ({exc.__class__.__name__}).")
    else:
        _cache.set(key, data)
        _failed.pop(key, None)
        return data
    finally:
        _running.pop(key, None)
    if len(_failed) > 500:
        _failed.clear()
    _failed[key] = (time.monotonic(), failure)
    raise failure


async def _run_source(name: str, topics, days: int, lang: str | None, force: bool, plain=None,
                      wait: float = SOURCE_TIMEOUT) -> tuple[dict, list[dict]]:
    module = SOURCES[name]
    key = _key(name, topics, days, lang)
    ttl = CACHE_TTL.get(name, DEFAULT_TTL)
    status = {"id": name, "name": module.NAME, "state": "ok", "message": "", "count": 0, "cached": False, "late": False}

    fresh = _cache.get(key)
    age = _cache.age(key)
    if fresh is not None and age is not None and age <= ttl and not (force and age > 30):
        status.update(count=len(fresh), cached=True)
        return status, fresh

    try:
        failed = _failed.get(key)
        if failed and not force and time.monotonic() - failed[0] < RETRY_AFTER:
            raise SourceError(failed[1].code, str(failed[1]))
        task = _running.get(key)
        if task is None:
            task = _running[key] = asyncio.create_task(_fetch(name, key, topics, days, lang))
            task.add_done_callback(lambda t: t.cancelled() or t.exception())    # a late failure has nobody waiting
        # asyncio.wait leaves the fetch running when we stop waiting, so it can still fill the cache
        done, _ = await asyncio.wait({task}, timeout=wait)
        if done:
            data = task.result()
            status["count"] = len(data)
            return status, data
        status.update(state="unavailable", message=f"{module.NAME} is responding slowly.", late=True)
    except SourceError as exc:
        status.update(state=exc.code, message=str(exc))

    # The AI's wording failed, but the plain search worked moments ago: keep those posts.
    if plain is not None and (kept := _cache.get(_key(name, plain, days, lang))) is not None:
        status.update(state="ok", message="", count=len(kept), cached=True)
        return status, kept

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


def visitor(request: Request) -> str:
    """Who is asking, for rate limiting only. Render puts the real address in X-Forwarded-For."""
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return forwarded or (request.client.host if request.client else "unknown")


async def _collect(raw: list[str], topics, days: int, lang: str, force: bool,
                   wait: float = SOURCE_TIMEOUT) -> tuple[list[dict], list[dict]]:
    """All platforms in parallel -> (source statuses, deduplicated posts, newest first)."""
    language = None if lang == "any" else lang
    # YouTube always searches the plain keywords: its quota allows ~100 searches a day, and
    # searching again with the AI's wording would spend it twice on the same topic.
    plain = normalise_topics(raw)
    results = await asyncio.gather(*(_run_source(n, plain if n == "youtube" else topics, days, language, force, plain, wait)
                                     for n in SOURCES))
    statuses, items, seen = [], [], set()
    for status, data in results:
        statuses.append(status)
        for item in data:
            if item["url"] and item["url"] not in seen:   # same link shared on two platforms -> show once
                seen.add(item["url"])
                items.append(item)
    items.sort(key=lambda i: _ts(i["published_at"]), reverse=True)
    return statuses, items


@app.get("/api/feed")
async def feed(request: Request,
               tags: list[str] = Query(default=[], max_length=10),
               q: str | None = Query(None, max_length=200),
               days: int = Query(7, ge=1, le=30),
               lang: str = Query("en", max_length=5),
               refresh: bool = False,
               ai: bool = False):
    """Without `ai`: instant and free (keyword search plus anything the AI already worked out).
    With `ai=true`: expand the topics and judge new posts. The page asks for the first, shows it, then the second."""
    # Accept either repeated ?tags= or one comma-separated ?q= string.
    raw = [t[:80] for t in [*tags, *(q or "").split(",")]]
    who, client = visitor(request), app.state.http
    smart = await llm.expand_topics(client, raw, who) if ai else llm.known_topics(raw)
    topics = smart or normalise_topics(raw)
    if not topics:
        return JSONResponse({"error": "Add at least one keyword or #tag, e.g. “latest AI updates”."}, status_code=400)
    statuses, items = await _collect(raw, topics, days, lang, refresh, SOURCE_TIMEOUT if ai else FIRST_PAINT_TIMEOUT)
    if ai:
        await llm.filter_relevant(client, topics, items, who)
    items, removed, unjudged = llm.apply_known(topics, items)
    return {
        "topics": [t.__dict__ for t in topics],
        "ai": {"enabled": llm.enabled(), "expanded": any(t.expanded for t in topics), "filtered_out": removed,
               # worth a second request: AI work to do, or a platform that was too slow for the first view
               "pending": not ai and (any(s["late"] for s in statuses)
                                      or (gateway.within_budget() and bool(unjudged or not smart)))},
        "items": items,
        "sources": statuses,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/summary")
async def catch_up(request: Request, tags: list[str] = Query(default=[], max_length=10),
                   days: int = Query(7, ge=1, le=30), lang: str = Query("en", max_length=5)):
    """The "Catch me up" briefing. It collects the posts itself, so its facts never come from the browser."""
    raw = [t[:80] for t in tags]
    topics = llm.known_topics(raw) or normalise_topics(raw)
    if not topics:
        return JSONResponse({"error": "Add a topic first."}, status_code=400)
    _, items = await _collect(raw, topics, days, lang, False)
    items = llm.apply_known(topics, items)[0]
    scope = f"{'|'.join(t.raw.lower() for t in topics)}:{days}:{lang}"
    result = await summary.brief(app.state.http, topics, items, scope, visitor(request))
    return result or JSONResponse({"error": "There isn't a summary right now. The feed below is complete."}, status_code=503)


@app.get("/api/usage")
async def usage():
    return gateway.usage()


@app.get("/api/health")
async def health():
    return {"ok": True, "youtube_configured": bool(os.getenv("YOUTUBE_API_KEY")), "llm_configured": llm.enabled()}


@app.get("/")
async def index():
    """The page, with a fingerprint on each script and style link, so a new page never runs an old saved script."""
    def stamp(link: re.Match) -> str:
        file = STATIC / link[1]
        return f"{link[0]}?v={hashlib.sha256(file.read_bytes()).hexdigest()[:10]}" if file.is_file() else link[0]
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(re.sub(r"/static/([\w.-]+\.(?:js|css))", stamp, page))


@app.middleware("http")
async def check_for_updates(request: Request, call_next):
    """Browsers may keep the page and its files, but must ask whether they changed (usually a tiny 304 reply)."""
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


app.mount("/static", StaticFiles(directory=STATIC), name="static")
