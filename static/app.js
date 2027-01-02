// Topic feed front end. Vanilla JS, no build step.
// Every piece of third-party text goes in via textContent; links are checked to be http(s).
// The only innerHTML use is for the fixed icon strings defined below.

const $ = (id) => document.getElementById(id);
const PLATFORMS = {
  youtube: { label: "YouTube", color: "var(--yt)" },
  mastodon: { label: "Mastodon", color: "var(--md)" },
  hackernews: { label: "Hacker News", color: "var(--hn)" },
  devto: { label: "DEV", color: "var(--dev)" },
};
const SUGGESTIONS = ["latest AI updates", "#LLM", "#OpenAI", "#MachineLearning", "#Python", "#Startups", "#Cricket"];
const POLL_MS = 2 * 60 * 1000;
const STATE_LABEL = { ok: "Live", not_configured: "Off", quota: "Quota", rate_limited: "Limited", unavailable: "Down", error: "Error" };

const ICONS = {
  search: '<circle cx="11" cy="11" r="7.5"/><path d="m20.5 20.5-4.2-4.2"/>',
  x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  refresh: '<path d="M3 12a9 9 0 0 1 9-9 9.8 9.8 0 0 1 6.7 2.7L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.8 9.8 0 0 1-6.7-2.7L3 16"/><path d="M8 16H3v5"/>',
  ext: '<path d="M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
  heart: '<path d="M19 14c1.5-1.5 3-3.2 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.8 0-3 .5-4.5 2-1.5-1.5-2.7-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4 3 5.5l7 7Z"/>',
  reply: '<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"/>',
  boost: '<path d="m17 2 4 4-4 4"/><path d="M3 11v-1a4 4 0 0 1 4-4h14"/><path d="m7 22-4-4 4-4"/><path d="M21 13v1a4 4 0 0 1-4 4H3"/>',
  up: '<path d="m5 12 7-7 7 7"/><path d="M12 19V5"/>',
  link: '<path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7"/><path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7"/>',
  play: '<path d="M7 4.5v15a1 1 0 0 0 1.5.9l12-7.5a1 1 0 0 0 0-1.8l-12-7.5A1 1 0 0 0 7 4.5Z"/>',
  alert: '<path d="m21.7 18-8-14a2 2 0 0 0-3.5 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.7-3Z"/><path d="M12 9v4M12 17h.01"/>',
  info: '<circle cx="12" cy="12" r="9.5"/><path d="M12 16v-4M12 8h.01"/>',
  wifi: '<path d="M12 20h.01M2 8.8a15 15 0 0 1 20 0M5 12.9a10 10 0 0 1 14 0M8.5 16.4a5 5 0 0 1 7 0"/>',
  layers: '<path d="m12.8 2.2 8.6 3.9a1 1 0 0 1 0 1.8l-8.6 3.9a2 2 0 0 1-1.6 0L2.6 7.9a1 1 0 0 1 0-1.8l8.6-3.9a2 2 0 0 1 1.6 0Z"/><path d="m22 17.6-9.2 4.2a2 2 0 0 1-1.6 0L2 17.6M22 12.6l-9.2 4.2a2 2 0 0 1-1.6 0L2 12.6"/>',
  spark: '<path d="M12 3v4M12 17v4M3 12h4M17 12h4M6 6l2.5 2.5M15.5 15.5 18 18M6 18l2.5-2.5M15.5 8.5 18 6"/>',
  chat: '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2Z"/>',
};
function icon(name) {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24");
  s.setAttribute("class", "i");
  s.setAttribute("aria-hidden", "true");
  s.innerHTML = ICONS[name];
  return s;
}
document.querySelectorAll("[data-icon]").forEach((e) => e.appendChild(icon(e.dataset.icon)));

const state = { tags: [], filter: "all", items: [], sources: [], topics: [], days: "7", lang: "en" };
let inflight = null;
let seq = 0;
let pollTimer = null;
let pending = null;   // newer items found by background polling, waiting for the user to show them

// ---------- tags ----------
$("tagForm").addEventListener("submit", (e) => {
  e.preventDefault();
  addTags($("tagInput").value);
  $("tagInput").value = "";
});
$("tagInput").addEventListener("keydown", (e) => {
  if (e.key === "Backspace" && !e.target.value && state.tags.length) removeTag(state.tags.length - 1);
  if (e.key === ",") { e.preventDefault(); $("tagForm").requestSubmit(); }
});

function addTags(text) {
  const fresh = text.split(",").map((t) => t.trim()).filter(Boolean)
    .filter((t) => !state.tags.some((x) => x.toLowerCase() === t.toLowerCase()));
  if (!fresh.length) return;
  state.tags = [...state.tags, ...fresh].slice(-5);   // the API caps at 5 topics to protect rate limits
  renderTags();
  load();
}
function removeTag(i) {
  state.tags.splice(i, 1);
  renderTags();
  load();
}
function renderTags() {
  $("tagList").replaceChildren(...state.tags.map((t, i) => {
    const s = el("span", "tag", t);
    const x = el("button");
    x.type = "button";
    x.setAttribute("aria-label", `Remove ${t}`);
    x.appendChild(icon("x"));
    x.onclick = () => removeTag(i);
    s.appendChild(x);
    return s;
  }));
  const options = SUGGESTIONS.filter((s) => !state.tags.some((t) => t.toLowerCase() === s.toLowerCase())).slice(0, 5);
  $("suggest").replaceChildren(el("span", "", "Try"), ...options.map((s) => {
    const b = el("button", "", s);
    b.type = "button";
    b.onclick = () => addTags(s);
    return b;
  }));
}

$("days").addEventListener("change", (e) => { state.days = e.target.value; load(); });
$("lang").addEventListener("change", (e) => { state.lang = e.target.value; load(); });
$("refreshBtn").addEventListener("click", () => load({ refresh: true }));
$("newBanner").addEventListener("click", showPending);

// ---------- loading ----------
function feedUrl({ refresh = false, ai = false } = {}) {
  const p = new URLSearchParams();
  state.tags.forEach((t) => p.append("tags", t));
  p.set("days", state.days);
  p.set("lang", state.lang);
  if (refresh) p.set("refresh", "true");
  if (ai) p.set("ai", "true");
  return `/api/feed?${p}`;
}

async function load({ refresh = false } = {}) {
  syncUrl();
  clearInterval(pollTimer);
  pending = null;
  $("newBanner").hidden = true;
  state.summary = null;
  renderCatchup();
  if (!state.tags.length) {
    inflight?.abort();
    seq++; state.improving = false; state.ai = null;
    state.items = []; state.sources = []; state.topics = [];
    renderFilters(); renderRail();
    $("feed").replaceChildren(emptyState("Start with a topic", "Add a keyword or #tag above, or pick a suggestion. Posts from every platform appear here, newest first."));
    $("status").replaceChildren();
    return;
  }
  inflight?.abort();             // a new tag cancels the previous request
  inflight = new AbortController();
  const my = ++seq;
  state.improving = false;
  $("refreshBtn").disabled = true;
  $("feed").replaceChildren(...Array.from({ length: 3 }, () => el("li", "skeleton")));
  $("status").replaceChildren(note(`Gathering recent posts on ${state.tags.join(", ")} from 4 platforms…`, "info", "layers"));
  try {
    const r = await fetch(feedUrl({ refresh }), { signal: inflight.signal });
    const d = await r.json();
    if (my !== seq) return;
    if (!r.ok) throw new Error(d.error || `Feed failed (HTTP ${r.status}).`);
    apply(d);
    render(true);
    pollTimer = setInterval(poll, POLL_MS);
    if (d.ai?.pending) improve(my);
    loadCost();
  } catch (err) {
    if (err.name === "AbortError" || my !== seq) return;
    $("feed").replaceChildren();
    const n = note(err instanceof TypeError ? "You seem to be offline. Check your connection." : err.message, "err", "wifi");
    const b = el("button", "retry", "Try again");
    b.type = "button";
    b.onclick = () => load();
    n.appendChild(b);
    $("status").replaceChildren(n);
  } finally {
    if (my === seq) $("refreshBtn").disabled = false;
  }
}
function apply(d) {
  state.items = d.items;
  state.sources = d.sources;
  state.topics = d.topics;
  state.ai = d.ai || null;
  state.generatedAt = d.generated_at;
  if (state.filter !== "all" && !state.items.some((i) => i.platform === state.filter)) state.filter = "all";
}

// Second step: the posts are already on screen; the AI now widens the search and hides off-topic ones.
async function improve(my) {
  state.improving = true;
  render(false, true);
  let d = null;
  try {
    const r = await fetch(feedUrl({ ai: true }), { signal: inflight.signal });
    if (r.ok) d = await r.json();
  } catch { /* the plain feed stays */ }
  if (my !== seq) return;
  state.improving = false;
  // Never move posts under someone who is reading or watching: offer the update instead.
  const busy = window.scrollY > 200 || document.querySelector(".media iframe");
  if (d && busy) { pending = d; offerPending(); render(false, true); }
  else { if (d) apply(d); render(false); }
  loadCost();
}
function offerPending() {
  const known = new Set(state.items.map((i) => i.id));
  const fresh = pending.items.filter((i) => !known.has(i.id)).length;
  const kept = new Set(pending.items.map((i) => i.id));
  if (!fresh && state.items.every((i) => kept.has(i.id))) { pending = null; return; }
  const b = $("newBanner");
  b.replaceChildren(icon("up"), fresh ? `${fresh} new post${fresh === 1 ? "" : "s"}` : "Show tidied feed");
  b.hidden = false;
}

// Background refresh: look for new posts without moving the feed under the reader.
async function poll() {
  if (document.hidden || !state.tags.length) return;
  try {
    const my = seq;
    const d = await (await fetch(feedUrl())).json();      // free: no AI until someone opens the new posts
    if (!d.items || my !== seq || state.improving) return;
    const known = new Set(state.items.map((i) => i.id));
    const fresh = d.items.filter((i) => !known.has(i.id));
    if (fresh.length) {
      pending = d;
      offerPending();
    }
  } catch { /* silent: the next poll tries again */ }
}
function showPending() {
  if (!pending) return;
  const more = pending.ai?.pending;
  apply(pending);
  pending = null;
  $("newBanner").hidden = true;
  render(true);
  window.scrollTo({ top: 0 });
  if (more) improve(seq);
}

// ---------- rendering ----------
function render(animate, headOnly = false) {
  renderFilters();
  renderRail();
  const live = state.sources.filter((s) => s.count);
  const summary = el("div", "summary");
  summary.append(el("b", "", String(state.items.length)), ` posts from `, el("b", "", String(live.length)), ` platform${live.length === 1 ? "" : "s"} · updated ${timeAgo(state.generatedAt)}`);
  const notes = state.sources.filter((s) => s.state !== "ok" && s.state !== "not_configured").map((s) => note(`${s.name}: ${s.message}`, "warn", "alert"));
  if (state.improving) { const s = el("span", "tidying"); s.append(icon("spark"), "AI is removing off-topic posts"); summary.append(s); }
  $("status").replaceChildren(summary, ...notes);
  renderCatchup();
  if (headOnly) return;

  const shown = state.filter === "all" ? state.items : state.items.filter((i) => i.platform === state.filter);
  $("feed").replaceChildren(...(shown.length
    ? shown.map((item, i) => card(item, animate ? i : -1))
    : [emptyState("Nothing recent matched", "Try a broader topic, another tag, or a longer time window.")]));
}

// ---------- catch me up ----------
function renderCatchup() {
  const box = $("catchup");
  box.hidden = !(state.ai?.enabled && state.items.length >= 3 && state.tags.length);
  if (box.hidden) return;
  const s = state.summary;
  if (!s || s.error) {
    const b = el("button", "catchbtn");
    b.type = "button";
    b.append(icon("spark"), "Catch me up");
    b.onclick = catchUp;
    box.replaceChildren(b, el("span", "catchhint", s?.error || "A short summary of these posts, with links"));
    return;
  }
  if (s.loading) { box.replaceChildren(note("Reading the latest posts…", "info", "spark")); return; }
  const list = el("ol");
  s.points.forEach((p) => {
    const li = el("li");
    li.append(el("p", "", p.text));
    const src = el("div", "cites");
    p.sources.forEach((c) => {
      const link = a("", c.url, "cite");
      const dot = el("span", "dot"); dot.style.background = PLATFORMS[c.platform]?.color;
      link.append(dot, el("span", "", c.author));
      link.setAttribute("aria-label", `Open ${c.author}'s post on ${PLATFORMS[c.platform]?.label || c.platform}`);
      src.append(link);
    });
    li.append(src);
    list.append(li);
  });
  const card = el("section", "brief");
  card.append(el("h2", "", "What people are saying"), list,
    el("p", "fine", `Written by AI from ${s.considered} recent posts. It can be wrong, so open the posts to check.`));
  box.replaceChildren(card);
}
async function catchUp() {
  const my = seq;
  state.summary = { loading: true };
  renderCatchup();
  const p = new URLSearchParams({ days: state.days, lang: state.lang });
  state.tags.forEach((t) => p.append("tags", t));
  let result;
  try {
    const r = await fetch(`/api/summary?${p}`);
    const d = await r.json();
    result = r.ok ? d : { error: d.error || "There isn't a summary right now." };
  } catch { result = { error: "You seem to be offline. Try again." }; }
  if (my !== seq) return;
  state.summary = result;
  renderCatchup();
  loadCost();
}
async function loadCost() {
  try {
    const u = await (await fetch("/api/usage")).json();
    $("cost").textContent = u.llm_calls_today ? `AI cost today: $${u.today_usd.toFixed(4)} of $${u.daily_budget_usd.toFixed(2)}` : "";
  } catch { /* not important */ }
}

function renderFilters() {
  const all = filterBtn("all", "All", state.items.length, null, true);
  const per = Object.entries(PLATFORMS).map(([id, p]) => {
    const s = state.sources.find((x) => x.id === id);
    const count = state.items.filter((i) => i.platform === id).length;
    const b = filterBtn(id, p.label, count, p.color, count > 0);
    if (s && s.message) b.title = s.message;
    return b;
  });
  $("filters").replaceChildren(all, ...per);
}
function filterBtn(id, label, count, color, enabled) {
  const b = el("button", `filter${state.filter === id ? " active" : ""}`);
  b.type = "button";
  b.setAttribute("role", "tab");
  b.setAttribute("aria-selected", String(state.filter === id));
  if (color) { const d = el("span", "dot"); d.style.background = color; b.appendChild(d); }
  b.append(label, el("span", "n", enabled ? String(count) : "0"));
  b.disabled = !enabled && id !== "all";
  b.onclick = () => { state.filter = id; render(false); };
  return b;
}

// Side rail: shows the system's reasoning (source health, topic translation). Useful to users and reviewers alike.
function renderRail() {
  $("sourceList").replaceChildren(...Object.entries(PLATFORMS).map(([id, p]) => {
    const s = state.sources.find((x) => x.id === id);
    const li = el("li", "src");
    const dot = el("span", "dot"); dot.style.background = p.color;
    li.append(dot, el("span", "nm", s?.name || p.label), el("span", "ct", s ? String(s.count) : "–"));
    const st = el("span", "st");
    if (s) {
      const kind = s.state === "ok" ? (s.cached ? "cached" : "ok") : s.state === "not_configured" ? "not_configured" : "warn";
      st.append(el("span", `state ${kind}`, s.state === "ok" && s.cached ? "Cached" : STATE_LABEL[s.state] || s.state));
      st.append(s.state === "ok" ? describeSource(id) : s.message);
    } else {
      st.append(describeSource(id));
    }
    li.append(st);
    return li;
  }));
  const rows = state.topics.map((t) => {
    const li = el("li");
    const head = el("div", "topic-head");
    head.append(el("span", "raw", t.raw));
    if (t.expanded) head.append(el("span", "ai-badge", "AI"));
    li.append(head);
    const line = (label, values) => {
      const d = el("div", "topic-line");
      d.append(el("span", "k", label), ...values.map((v) => el("code", "", v)));
      return d;
    };
    li.append(line("Text", [t.phrase]));
    li.append(line("Tags", [t.hashtag, ...(t.hashtags || [])].map((h) => `#${h}`)));
    if (t.expanded) li.append(line("DEV", t.dev_tags?.length ? t.dev_tags : ["skipped, not a tech topic"]));
    return li;
  });
  if (state.ai?.filtered_out) {
    const n = state.ai.filtered_out;
    rows.push(el("li", "ai-note", `AI relevance filter hid ${n} off-topic post${n === 1 ? "" : "s"}.`));
  } else if (state.topics.length && state.ai && !state.ai.enabled) {
    rows.push(el("li", "ai-note muted", "AI layer off (no OPENAI_API_KEY): keyword search only."));
  }
  $("topicList").replaceChildren(...(rows.length ? rows : [el("li", "", "Add a topic to see how it is searched.")]));
}
function describeSource(id) {
  return {
    youtube: "Official Data API, relevance within the time window",
    mastodon: "Public hashtag timelines, no account needed",
    hackernews: "Official Algolia search API",
    devto: "Public Forem API, by tag",
  }[id];
}

function card(item, i) {
  const li = el("li", i >= 0 ? "card reveal" : "card");
  if (i >= 0) li.style.setProperty("--i", Math.min(i, 8));
  const p = PLATFORMS[item.platform];

  // header: avatar, creator, platform · kind · time, view original
  const head = el("div", "head");
  head.appendChild(avatar(item));
  const who = el("div", "who");
  const name = a(item.author, item.author_url || item.url, "name");
  const meta = el("div", "meta");
  const plat = el("span", "plat");
  const dot = el("span", "dot"); dot.style.background = p.color;
  plat.append(dot, p.label);
  const when = el("time", "", timeAgo(item.published_at));
  when.dateTime = item.published_at;
  when.title = new Date(item.published_at).toLocaleString();
  meta.append(plat, el("span", "dotsep"), { video: "Video", post: "Post", article: "Article", link: "Story" }[item.kind], el("span", "dotsep"), when);
  who.append(name, meta);
  const orig = a("", item.url, "orig");
  orig.append("Original", icon("ext"));
  orig.setAttribute("aria-label", `View original on ${p.label}`);
  head.append(who, orig);
  li.appendChild(head);

  // media first for visual platforms
  if (item.platform === "youtube" && item.video_id) li.appendChild(ytPlayer(item));
  if (item.platform === "devto" && item.thumbnail) {
    const c = el("div", "cover");
    c.appendChild(img(item.thumbnail, ""));
    li.appendChild(c);
  }

  // text
  const body = el("div", "body");
  if (item.title) { const h = el("h2"); h.appendChild(a(item.title, item.url)); body.appendChild(h); }
  if (item.platform === "hackernews") {
    const d = el("div", "domain");
    d.append(icon("link"), hostname(item.url));
    body.appendChild(d);
  }
  if (item.text) {
    const t = el("p", "", item.text);
    if (item.platform === "youtube") t.style.webkitLineClamp = "2";
    body.appendChild(t);
  }
  li.appendChild(body);

  if (item.platform === "mastodon" && item.images.length) {
    const g = el("a", `gallery${item.images.length === 1 ? " one" : ""}`);
    g.href = item.url; g.target = "_blank"; g.rel = "noopener noreferrer";
    g.setAttribute("aria-label", "Open post media on Mastodon");
    item.images.forEach((src) => g.appendChild(img(src, "")));
    li.appendChild(g);
  }

  // footer: engagement + matched topic
  const foot = el("div", "foot");
  const ic = { likes: "heart", boosts: "boost", replies: "reply", points: "up", comments: "reply", reactions: "heart" };
  for (const [k, v] of Object.entries(item.stats || {})) {
    const s = el("span", "stat");
    s.title = k;
    s.append(icon(ic[k] || "heart"), compact(v));
    foot.appendChild(s);
  }
  if (item.discussion_url && item.discussion_url !== item.url) {
    const d = a("", item.discussion_url);
    d.append(icon("chat"), "Discussion");
    foot.appendChild(d);
  }
  foot.appendChild(el("span", "matched", item.matched));
  li.appendChild(foot);
  return li;
}

// Thumbnail first; the real player loads only on click (faster feed, no autoplay, fewer trackers).
function ytPlayer(item) {
  const box = el("div", "media");
  box.appendChild(img(item.thumbnail, ""));
  const play = el("div", "play");
  const s = el("span");
  s.appendChild(icon("play"));
  play.appendChild(s);
  box.appendChild(play);
  box.setAttribute("role", "button");
  box.tabIndex = 0;
  box.setAttribute("aria-label", `Play video: ${item.title}`);
  const start = () => {
    const f = document.createElement("iframe");
    f.src = `https://www.youtube-nocookie.com/embed/${encodeURIComponent(item.video_id)}?autoplay=1&rel=0`;
    f.allow = "autoplay; encrypted-media; picture-in-picture";
    f.allowFullscreen = true;
    f.title = item.title;
    box.replaceChildren(f);
    box.onclick = null; box.onkeydown = null; box.removeAttribute("role"); box.tabIndex = -1;
  };
  box.onclick = start;
  box.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); start(); } };
  return box;
}

function avatar(item) {
  if (item.avatar && /^https:\/\//.test(item.avatar)) {
    const i = img(item.avatar, "");
    i.className = "avatar";
    i.onerror = () => i.replaceWith(initial(item));
    return i;
  }
  return initial(item);
}
function initial(item) {
  const d = el("div", "avatar", (item.author || "?").trim().charAt(0).toUpperCase());
  d.style.color = PLATFORMS[item.platform].color;
  return d;
}

// ---------- helpers ----------
function el(tag, cls = "", text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}
function note(text, cls, iconName) {
  const d = el("div", `note ${cls}`);
  d.append(icon(iconName), el("span", "", text));
  return d;
}
function emptyState(title, body) {
  const li = el("li", "empty");
  const art = el("div", "art");
  art.appendChild(icon("layers"));
  li.append(art, el("strong", "", title), body);
  return li;
}
function a(text, href, cls = "") {
  const e = el("a", cls, text);
  if (/^https?:\/\//i.test(href || "")) { e.href = href; e.target = "_blank"; e.rel = "noopener noreferrer"; }
  return e;
}
function img(src, alt) {
  const i = document.createElement("img");
  i.loading = "lazy"; i.decoding = "async"; i.alt = alt; i.referrerPolicy = "no-referrer";
  if (/^https:\/\//i.test(src || "")) i.src = src;
  i.onerror = () => i.remove();
  return i;
}
function hostname(u) { try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return ""; } }
function compact(n) { return n >= 10000 ? `${Math.round(n / 1000)}k` : n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n); }
function timeAgo(iso) {
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (!isFinite(s)) return "";
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}
function syncUrl() {
  const p = new URLSearchParams();
  if (state.tags.length) p.set("q", state.tags.join(","));
  if (state.days !== "7") p.set("days", state.days);
  history.replaceState(null, "", `${location.pathname}${p.toString() ? "?" + p : ""}`);
}

// ---------- boot ----------
(function boot() {
  const p = new URLSearchParams(location.search);
  state.tags = (p.get("q") ?? "latest AI updates").split(",").map((t) => t.trim()).filter(Boolean).slice(0, 5);
  if (p.get("days")) { state.days = p.get("days"); $("days").value = state.days; }
  renderTags();
  renderRail();
  load();
})();
