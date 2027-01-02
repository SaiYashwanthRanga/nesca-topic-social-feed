# Discover: topic-based social feed (NESCA Round 1, Scenario 2)

[![CI](https://github.com/SaiYashwanthRanga/nesca-topic-social-feed/actions/workflows/ci.yml/badge.svg)](https://github.com/SaiYashwanthRanga/nesca-topic-social-feed/actions/workflows/ci.yml)

**Live demo:** https://nesca-topic-social-feed.onrender.com (free hosting: the first load after a quiet spell takes 30–60 s to wake up)

Enter keywords or #tags ("latest AI updates", "#LLM") and get **one scrollable feed of
real, recent posts** from several platforms. Each card shows the original creator, the
platform, the publication time and a link to the original.

| Platform | Content | Access method | Key needed? |
|---|---|---|---|
| **YouTube** | videos (inline player) | official YouTube Data API v3 | free API key (optional) |
| **Mastodon** | posts with images and videos | public hashtag-timeline API | no |
| **Hacker News** | links and discussions | official Algolia HN Search API | no |
| **DEV Community** | articles with cover images | public Forem API | no |

The feed works out of the box with **3 platforms and no keys**. Adding a free YouTube key
makes it 4.

## Run it (about 2 minutes)

Requires Python 3.10+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # optional: paste a YOUTUBE_API_KEY
uvicorn app.main:app --port 8002
```

Open http://localhost:8002. Tests (offline): `pip install -r requirements-dev.txt && pytest`

**Free YouTube key (about 3 minutes, no billing):** console.cloud.google.com → new project →
*APIs & Services → Library* → enable **YouTube Data API v3** → *Credentials → Create API key*.


## AI layer (optional, `OPENAI_API_KEY`)

The feed appears first, from plain keyword search. gpt-4o-mini then improves it in the background
(`app/llm.py`, strict JSON schema, temperature 0, saved answers, safe fallback):

1. **Topic expansion:** each topic becomes a clean text phrase (YouTube, Hacker News), 2-4 *specific*
   Mastodon hashtags and valid DEV tags (skipped for non-tech topics). Broad umbrella tags are
   banned in the prompt because they pulled in noise.
2. **Relevance filter:** the model reads titles and snippets and returns a **drop list with
   reasons** (different meaning of the word, passing mention, spam). A drop list rather than a
   keep list: models omit items from long lists, and an omission must mean "keep". In testing the
   keep-list version hid 67 of 97 AI posts; the drop-list version hides about 7.
   Posts are judged in parallel batches and verdicts are saved per post.
3. **Catch me up** (`app/summary.py`, on tap): a 3-5 point briefing written only from posts in the feed.
   Each line must cite real posts, and a line with a number its posts don't contain is dropped.
   This catches invented sources and figures, not every possible misreading, so the page says to check.

If the reader has already scrolled or started a video, improvements wait behind a button instead of moving the feed.

### Keeping the LLM cheap (`app/gateway.py`)

- First paint and the 2-minute background checks never call the LLM.
- Topic expansions and verdicts are saved and shared between visitors; briefings are reused for 15 minutes.
- `LLM_DAILY_BUDGET_USD` (default $0.10) and an hourly limit per visitor. At either limit the plain feed carries on.
- `/api/usage` shows today's spend, measured from returned token counts.
- On free hosting the counter and saved answers reset when the service restarts, so also set a limit in the OpenAI account.

## User journey

1. **Topic discovery**: type keywords or #tags (Enter or comma adds a chip, Backspace removes one),
   or tap a suggestion. Up to 5 topics.
2. **Multiple sources**: the backend queries all platforms in parallel.
3. **Unified feed**: one list sorted newest first, with a platform filter (All / YouTube /
   Mastodon / Hacker News / DEV) showing per-platform counts.
4. **Real, recent content**: creator, platform, relative time (exact time on hover), "View original".
5. **Dynamic updates**: changing tags, time window (24 h, 3 d, 7 d, 30 d) or language re-runs the
   feed immediately and cancels outdated requests. Every 2 minutes it checks for new posts in the
   background and shows a "↑ N new posts" pill instead of moving the feed under the reader.

## How it works

```
browser (static/app.js)
   │  /api/feed?tags=…&days=7&lang=en
   ▼
FastAPI (app/main.py)
   ├─ first request: free; second request (ai=true): expand topics, judge new posts
   ├─ core.normalise_topics   "latest AI updates" → phrase "AI", hashtag "ai"
   ├─ asyncio.gather over sources, each with a 12 s timeout:
   │     youtube.py   one search call for all topics (q = "A | B"), 15-min cache
   │     mastodon.py  /timelines/tag/{tag}?any[]=…, HTML → plain text, skips CW/sensitive
   │     hackernews.py  search_by_date, points > 2, per topic
   │     devto.py     /articles/latest?tag=…, per topic
   ├─ dedupe by URL, sort by real timestamp
   └─ per-source status → UI badges and notices
```

### Why these platforms (and not others)

The brief asks for a permitted approach that respects each source's terms. I tested the options:

- **YouTube**: the Data API is the only permitted way to search. Free quota is 10,000
  units/day and a search costs 100, so about 100 uncached searches/day. I batch all topics
  into one call and cache for 15 minutes.
- **Instagram / Facebook**: hashtag search needs a Meta Business account, app review and a
  linked Instagram Business profile. That can't be granted for a prototype in days, and
  scraping breaks Meta's terms, so I left them out.
- **Reddit**: unauthenticated JSON now returns **403**, and API access needs an approved app
  under the 2023 terms. Left out.
- **Bluesky**: public search (`searchPosts`) returned **403** without auth when tested. An
  app-password login would work and is the next source I would add.
- **Mastodon, Hacker News, DEV**: documented public read APIs, no key, permissive terms.

## Resilience

- **Per-source isolation**: one platform timing out, failing or hitting a quota never
  breaks the feed. Its filter chip greys out and a notice explains why.
- **Stale-while-error cache**: if a source fails but returned results in the last hour,
  those are shown and labelled, which turns free-tier limits into a minor degradation.
- **Missing YouTube key**: reported as "not configured" with setup instructions, not as an error.
- **Safety**: third-party HTML (Mastodon) is reduced to plain text on the server; all text is
  rendered with `textContent`; images use `referrerpolicy=no-referrer`; YouTube embeds use
  `youtube-nocookie.com` and load only on click.

## Limitations and next steps

- Without an OpenAI key, multi-word topics are simply joined for hashtag platforms ("machine learning" →
  #machinelearning).
- YouTube always searches the typed keywords, not the AI's wording, to avoid spending its quota twice.
- No relevance ranking yet, only time and a platform filter. Next: engagement-weighted ranking
  and de-duplication of the same story across platforms (embedding similarity).
- At scale: a background ingestion worker per topic (instead of fetch-on-request), Redis,
  user accounts with saved topics, and OAuth-based sources (Bluesky, Reddit, Meta) once approved.
