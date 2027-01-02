"""The only door to the paid LLM. Every call passes the same cost controls:

1. saved answers (SQLite): the same question is never paid for twice, by anyone
2. daily budget: when it is spent, the feed carries on with keyword search
3. per-visitor hourly limit: one person (or bot) cannot use up everyone's budget
4. capped output length on a small model

Costs are measured from the token counts the API returns and shown at /api/usage.
Settings are read at call time because .env is loaded when the app starts.
"""

import json
import os
import sqlite3
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path

import httpx

URL = "https://api.openai.com/v1/chat/completions"
STATE = str(Path(__file__).resolve().parent.parent / "data" / "state.db")
KEEP_ANSWERS_S = 30 * 86400
RESERVE = 0.002         # assumed cost of a call still in flight, so parallel calls cannot overshoot

_visitors: dict[str, deque] = defaultdict(deque)
_in_flight = 0
_db: sqlite3.Connection | None = None


class Refused(Exception):
    """No answer: AI is off, over a limit, or the call failed. Callers fall back to the plain feed."""


def _setting(name: str, default: float) -> float:
    try:
        return float(os.getenv(name) or default)
    except ValueError:
        return default


def daily_budget() -> float:
    return _setting("LLM_DAILY_BUDGET_USD", 0.10)


def db() -> sqlite3.Connection:
    global _db
    if _db is None:
        try:
            Path(STATE).parent.mkdir(parents=True, exist_ok=True)
            con = sqlite3.connect(STATE, check_same_thread=False, isolation_level=None)
            con.execute("create table if not exists answers(k text primary key, v text, at real)")
        except (OSError, sqlite3.Error):        # read-only disk: keep working from memory
            con = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
            con.execute("create table if not exists answers(k text primary key, v text, at real)")
        con.execute("create table if not exists spend(day text primary key, usd real, calls int)")
        con.execute("create table if not exists verdicts(k text primary key, keep int, at real)")
        for table in ("answers", "verdicts"):
            con.execute(f"delete from {table} where at < ?", (time.time() - KEEP_ANSWERS_S,))
        _db = con
    return _db


def enabled() -> bool:
    return bool(os.getenv("OPENAI_API_KEY"))


def saved(key: str) -> dict | None:
    row = db().execute("select v from answers where k=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def verdicts(keys: list[str]) -> dict[str, bool]:
    out: dict[str, bool] = {}
    for i in range(0, len(keys), 400):
        part = keys[i:i + 400]
        out |= {k: bool(v) for k, v in db().execute(
            f"select k, keep from verdicts where k in ({','.join('?' * len(part))})", part)}
    return out


def save_verdicts(found: dict[str, bool]) -> None:
    db().executemany("insert or replace into verdicts values(?,?,?)", [(k, int(v), time.time()) for k, v in found.items()])


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def spent_today() -> tuple[float, int]:
    return db().execute("select usd, calls from spend where day=?", (_today(),)).fetchone() or (0.0, 0)


def within_budget() -> bool:
    return enabled() and spent_today()[0] + (_in_flight + 1) * RESERVE <= daily_budget()


def _allow(visitor: str) -> bool:
    if not within_budget():
        return False
    if len(_visitors) > 5000:
        _visitors.clear()
    calls, now = _visitors[visitor], time.monotonic()
    while calls and now - calls[0] > 3600:
        calls.popleft()
    if len(calls) >= _setting("LLM_CALLS_PER_VISITOR_HOUR", 60):
        return False
    calls.append(now)
    return True


async def ask(client: httpx.AsyncClient, system: str, user: str, schema: dict, *, visitor: str = "local",
              key: str | None = None, max_tokens: int = 400, timeout: float = 12) -> dict:
    """The model's JSON answer. With a `key` the answer is saved and reused. Raises Refused otherwise."""
    global _in_flight
    if not enabled():
        raise Refused("AI is off")
    if key and (hit := saved(key)) is not None:
        return hit
    if not _allow(visitor):
        raise Refused("AI limit reached")
    _in_flight += 1
    try:
        resp = await client.post(
            URL, headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"}, timeout=timeout,
            json={"model": os.getenv("OPENAI_MODEL") or "gpt-4o-mini", "temperature": 0, "max_tokens": max_tokens,
                  "response_format": {"type": "json_schema", "json_schema": schema},
                  "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        resp.raise_for_status()
        body = resp.json()
        _charge(body.get("usage") or {})        # charge first: an unusable answer was still paid for
        data = json.loads(body["choices"][0]["message"]["content"])
        if not isinstance(data, dict):
            raise Refused("unexpected answer")
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise Refused(exc.__class__.__name__) from exc
    finally:
        _in_flight -= 1
    if key:
        db().execute("insert or replace into answers values(?,?,?)", (key, json.dumps(data), time.time()))
    return data


def _charge(usage: dict) -> None:
    """Prices are USD per million tokens; the defaults are gpt-4o-mini's."""
    prompt, out = usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
    hit = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
    usd = ((prompt - hit) * _setting("LLM_PRICE_INPUT", 0.15) + hit * _setting("LLM_PRICE_CACHED_INPUT", 0.075)
           + out * _setting("LLM_PRICE_OUTPUT", 0.60)) / 1e6
    db().execute("insert into spend values(?,?,1) on conflict(day) do update set usd=usd+excluded.usd, calls=calls+1",
                 (_today(), usd))


def usage() -> dict:
    usd, calls = spent_today()
    return {"today_usd": round(usd, 6), "daily_budget_usd": daily_budget(), "llm_calls_today": calls,
            "avg_call_usd": round(usd / calls, 6) if calls else None, "ai_available": within_budget()}
