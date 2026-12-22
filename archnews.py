#!/usr/bin/env python3
"""Architecture News: collect, pick and publish architecture stories on your own computer.

Usage:
    python archnews.py              # run once: fetch feeds, pick stories, rebuild the dashboard
    python archnews.py --dry-run    # show what would be picked, change nothing
    python archnews.py --import FILE [--photos DIR]   # import stories from an earlier news.json
    python archnews.py --rebuild    # rebuild the dashboard page from the database only

Settings live in config.toml, picking rules in rules.toml, and the picking principles
(used when AI is on) in principles.md. See README.md.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import html
import io
import os
import json
import re
import shutil
import sqlite3
import sys
import time
try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 and older
    import tomli as tomllib
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

import feedparser
import requests
from PIL import Image

HERE = Path(__file__).resolve().parent
UA = "Mozilla/5.0 (compatible; ArchitectureNews/1.0; personal news reader)"
RECENT_DAYS = 14  # days of stories loaded with the page; older ones load on request

TOPICS = ["Projects & precedents", "Ideas & concepts", "Competitions & awards",
          "Sustainability & materials", "Industry & policy"]
REGIONS = {
    "UK": ["uk", "london", "england", "scotland", "wales", "northern ireland", "british", "manchester", "birmingham",
           "glasgow", "edinburgh", "liverpool", "bristol", "leeds", "cambridge", "oxford"],
    "Asia-Pacific": ["taiwan", "taipei", "japan", "tokyo", "osaka", "kyoto", "korea", "seoul", "hong kong", "china",
                     "shanghai", "beijing", "shenzhen", "singapore", "india", "australia", "sydney", "melbourne",
                     "vietnam", "thailand", "bangkok", "indonesia", "new zealand"],
    "Europe": ["france", "paris", "germany", "berlin", "spain", "madrid", "barcelona", "italy", "milan", "rome",
               "netherlands", "amsterdam", "rotterdam", "denmark", "copenhagen", "norway", "oslo", "sweden",
               "stockholm", "finland", "helsinki", "switzerland", "zurich", "basel", "belgium", "brussels", "austria",
               "vienna", "portugal", "lisbon", "porto", "ireland", "dublin", "poland", "czech", "greece", "lithuania"],
    "North America": ["usa", "u.s.", "united states", "new york", "los angeles", "chicago", "texas", "houston",
                      "california", "canada", "toronto", "vancouver", "montreal", "mexico"],
    "Latin America": ["brazil", "são paulo", "sao paulo", "chile", "santiago", "argentina", "colombia", "peru"],
    "Middle East": ["saudi", "riyadh", "dubai", "abu dhabi", "uae", "qatar", "doha", "israel", "jordan", "oman"],
    "Africa": ["africa", "nigeria", "lagos", "kenya", "nairobi", "rwanda", "ghana", "egypt", "uganda", "morocco"],
}
BAD_IMAGE_HINTS = ("logo", "og-default", "default-og", "/og/flat/", "placeholder", "avatar", "favicon", "sprite")


# ---------------------------------------------------------------- settings

def load_toml(name: str) -> dict:
    with open(HERE / name, "rb") as f:
        return tomllib.load(f)


@dataclass
class Settings:
    out: Path
    tz: ZoneInfo
    min_stories: int
    max_stories: int
    min_score: float
    max_per_topic: int
    topic_max: dict
    max_per_source: int
    max_age_days: int
    ai_enabled: bool
    photo_px: int
    keep_photos_days: int
    ai_model: str
    ai_effort: str
    sources: list[dict]
    rules: dict
    popular: list = field(default_factory=list)

    @classmethod
    def load(cls) -> "Settings":
        c = load_toml("config.toml")
        g = c.get("general", {})
        out = Path(str(g.get("output_dir", "site"))).expanduser()
        if not out.is_absolute():
            out = HERE / out
        ai = c.get("ai", {})
        return cls(
            out=out,
            tz=ZoneInfo(g.get("timezone", "Europe/London")),
            min_stories=int(g.get("min_stories", 5)),
            max_stories=int(g.get("max_stories", 10)),
            min_score=float(g.get("min_score", 1.0)),
            max_per_topic=int(g.get("max_per_topic", 4)),
            topic_max={k: int(v) for k, v in c.get("topic_max", {}).items()},
            max_per_source=int(g.get("max_per_source", 3)),
            max_age_days=int(g.get("max_age_days", 3)),
            ai_enabled=(bool(os.environ.get("ANTHROPIC_API_KEY")) if str(ai.get("enabled", "auto")).lower() == "auto"
                        else bool(ai.get("enabled"))),
            photo_px=int(g.get("photo_max_px", 900)),
            keep_photos_days=int(g.get("keep_photos_days", 365)),
            ai_model=str(ai.get("model", "claude-opus-5-6")),
            ai_effort=str(ai.get("effort", "medium")),
            sources=c.get("sources", []),
            rules=load_toml("rules.toml"),
            popular=c.get("popular", []),
        )


# ---------------------------------------------------------------- database

SCHEMA = """
CREATE TABLE IF NOT EXISTS stories (
  id TEXT PRIMARY KEY,
  url TEXT UNIQUE NOT NULL,
  title TEXT NOT NULL,
  title_key TEXT NOT NULL,
  summary TEXT,
  date TEXT,
  when_text TEXT,
  added TEXT,
  category TEXT,
  region TEXT,
  source TEXT,
  tags TEXT,
  image TEXT,
  image_note TEXT,
  score REAL
);
CREATE INDEX IF NOT EXISTS idx_title_key ON stories(title_key);
CREATE TABLE IF NOT EXISTS skipped (url TEXT PRIMARY KEY, title_key TEXT, day TEXT);
"""


def db_open(out: Path) -> sqlite3.Connection:
    out.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(out / "news.db")
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    have = {r[1] for r in con.execute("PRAGMA table_info(stories)")}
    for col, typ in (("buzz", "REAL DEFAULT 0"), ("buzz_note", "TEXT DEFAULT ''"), ("buzz_day", "TEXT DEFAULT ''")):
        if col not in have:
            con.execute(f"ALTER TABLE stories ADD COLUMN {col} {typ}")
    con.commit()
    return con


def title_key(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()[:120]


def next_id(con: sqlite3.Connection) -> str:
    n = 0
    for (i,) in con.execute("SELECT id FROM stories"):
        m = re.match(r"n(\d+)$", i or "")
        if m:
            n = max(n, int(m.group(1)))
    return f"n{n + 1:02d}"


def known(con: sqlite3.Connection, url: str, title: str) -> bool:
    k = title_key(title)
    return (con.execute("SELECT 1 FROM stories WHERE url=? OR title_key=?", (url, k)).fetchone() is not None
            or con.execute("SELECT 1 FROM skipped WHERE url=? OR title_key=?", (url, k)).fetchone() is not None)


# ---------------------------------------------------------------- collecting

@dataclass
class Candidate:
    url: str
    title: str
    text: str
    source: str
    published: dt.datetime
    weight: float = 1.0
    topic: str = ""          # set by a source that always belongs to one topic
    buzz: float = 0.0        # estimated popularity today
    buzz_note: str = ""
    score: float = 0.0
    category: str = ""
    region: str = "Global"
    tags: list[str] = field(default_factory=list)
    summary: str = ""
    image: str = ""
    image_note: str = ""


def clean(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def fetch_feeds(cfg: Settings, now: dt.datetime) -> list[Candidate]:
    out: list[Candidate] = []
    cutoff = now - dt.timedelta(days=cfg.max_age_days)
    for src in cfg.sources:
        name, url = src.get("name", "?"), src.get("url", "")
        src_cutoff = now - dt.timedelta(days=int(src.get("max_age_days", cfg.max_age_days)))
        try:
            r = requests.get(url, headers={"User-Agent": UA}, timeout=30)
            r.raise_for_status()
            feed = feedparser.parse(r.content)
        except Exception as e:  # one bad feed never stops the run
            print(f"  ! {name}: could not read feed ({e.__class__.__name__}: {e})")
            continue
        count = 0
        for e in feed.entries:
            link = e.get("link") or ""
            title = clean(e.get("title", ""))
            if not link.startswith("http") or not title:
                continue
            t = e.get("published_parsed") or e.get("updated_parsed")
            pub = dt.datetime(*t[:6], tzinfo=dt.timezone.utc) if t else now
            if pub < src_cutoff:
                continue
            text = clean(e.get("summary", "") or e.get("description", ""))
            out.append(Candidate(url=link.split("#")[0], title=title, text=text, source=name,
                                 published=pub, weight=float(src.get("weight", 1.0)),
                                 topic=str(src.get("topic", ""))))
            count += 1
        print(f"  {name}: {count} recent items")
    return out


# ---------------------------------------------------------------- rule-based picking

def matches(text: str, words: list[str]) -> list[str]:
    t = f" {text.lower()} "
    hits = []
    for w in words:
        w2 = w.lower()
        if re.search(r"(?<![a-z0-9])" + re.escape(w2.strip()) + r"(?![a-z0-9])", t):
            hits.append(w.strip())
    return hits


def classify(c: Candidate, rules: dict) -> None:
    blob = f"{c.title} {c.text}"
    best, best_hits = "", []
    for topic in TOPICS:
        hits = matches(blob, rules.get("topics", {}).get(topic, {}).get("words", []))
        # title words count double
        hits += matches(c.title, rules.get("topics", {}).get(topic, {}).get("words", []))
        if len(hits) > len(best_hits):
            best, best_hits = topic, hits
    if c.topic in TOPICS:
        best = c.topic
        best_hits = best_hits or matches(blob, rules.get("topics", {}).get(best, {}).get("words", []))
    c.category = best or "Projects & precedents"
    score = len(best_hits) * 0.5
    boost_tags = []
    for b in rules.get("boost", {}).values():
        h = matches(blob, b.get("words", []))
        if h:
            score += float(b.get("score", 1.0))
            boost_tags += h
    if c.topic:
        score += 1.0  # a source chosen for one topic is relevant by definition
    c.score = score * c.weight
    for region, words in REGIONS.items():
        if matches(blob, words):
            c.region = region
            break
    skip = {w.lower() for w in rules.get("tags", {}).get("skip", [])}
    seen, tags = set(), []
    for w in best_hits + boost_tags:
        k = w.lower()
        if k not in seen and len(k) > 2 and k not in skip:
            seen.add(k)
            tags.append(k)
    c.tags = tags[:4] or [c.category.split(" ")[0].lower()]


def excluded(c: Candidate, rules: dict) -> bool:
    return bool(matches(f"{c.title} {c.text[:400]}", rules.get("exclude", {}).get("words", [])))


def balance(cands: list[Candidate], cfg: Settings) -> list[Candidate]:
    picked: list[Candidate] = []
    per_topic: dict[str, int] = {}
    per_source: dict[str, int] = {}
    ranked = sorted(cands, key=lambda x: (x.score, x.published), reverse=True)
    # First the best story of each topic, so every topic with news gets a place; then the rest by score.
    firsts = [next((c for c in ranked if c.category == t), None) for t in TOPICS]
    ranked = [c for c in firsts if c] + [c for c in ranked if c not in firsts]
    for c in ranked:
        if len(picked) >= cfg.max_stories:
            break
        if per_topic.get(c.category, 0) >= cfg.topic_max.get(c.category, cfg.max_per_topic) or per_source.get(c.source, 0) >= cfg.max_per_source:
            continue
        picked.append(c)
        per_topic[c.category] = per_topic.get(c.category, 0) + 1
        per_source[c.source] = per_source.get(c.source, 0) + 1
    return picked


# ---------------------------------------------------------------- what people are reading
# No site shares its visitor numbers, so "most viewed" is estimated from two public signals:
# 1. the sites' own "most read" lists (config.toml [[popular]]), and
# 2. how many different sites are covering the same story today.

STOP = set("""a an the and or of in on at to for with from by as is are was were be its it this that new
how why what who into over after about their his her our your up out off than more most first
architects architect architecture design designs designed studio building buildings""".split())


def norm_url(u: str) -> str:
    u = u.split("#")[0].split("?")[0].rstrip("/")
    return re.sub(r"^https?://(www\.)?", "", u).lower()


def sig_words(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", title.lower()) if len(w) > 3 and w not in STOP}


def most_read(cfg: Settings) -> dict[str, tuple[int, str]]:
    """Reads each site's 'most read' list. Returns {normalised url: (rank, site name)}."""
    out: dict[str, tuple[int, str]] = {}
    for p in cfg.popular:
        name, url, marker = p.get("name", "?"), p.get("url", ""), p.get("marker", "")
        try:
            r = requests.get(url, headers={"User-Agent": UA}, timeout=30)
            r.raise_for_status()
            page = r.text
            i = page.find(marker) if marker else 0
            if i < 0:
                print(f"  ! {name}: most-read list not found on the page")
                continue
            links = re.findall(p.get("link_pattern", r'href="(https?://[^"]+)"'), page[i:i + int(p.get("window", 6000))])
            rank = 0
            for link in links:
                k = norm_url(link)
                if k not in out:
                    out[k] = (rank, name)
                    rank += 1
                if rank >= int(p.get("top", 10)):
                    break
            print(f"  {name}: {rank} most-read stories")
        except Exception as e:
            print(f"  ! {name}: could not read the most-read list ({e.__class__.__name__})")
    return out


def buzz_for(title: str, url: str, source: str, everything: list, popular: dict) -> tuple[float, str]:
    score, notes = 0.0, []
    hit = popular.get(norm_url(url))
    if hit:
        score += 10 - hit[0] * 0.5
        notes.append(f"Most read on {hit[1]}")
    mine = sig_words(title)
    others = set()
    for c in everything:
        if c.source == source or not mine:
            continue
        theirs = sig_words(c.title)
        shared = mine & theirs
        if len(shared) >= 3 or (len(shared) >= 2 and len(shared) / max(1, min(len(mine), len(theirs))) >= 0.5):
            others.add(c.source)
    if others:
        score += 3 * len(others)
        notes.append(f"Covered by {len(others) + 1} sites")
    return score, " · ".join(notes)


# ---------------------------------------------------------------- AI picking (optional)

def ai_pick(cands: list[Candidate], cfg: Settings) -> list[Candidate] | None:
    """Ask Claude to apply principles.md. Returns None if AI is unavailable, so the rules result is used."""
    try:
        import anthropic
        from pydantic import BaseModel
    except ImportError:
        print("  ! AI is on but the 'anthropic' package is not installed; using rules.")
        return None

    class Pick(BaseModel):
        index: int
        category: str
        region: str
        summary: str
        tags: list[str]

    class Picks(BaseModel):
        picks: list[Pick]

    principles = (HERE / "principles.md").read_text(encoding="utf-8")
    listing = "\n".join(
        f"[{i}] {c.source} | {c.published:%Y-%m-%d} | {c.title}\n    {c.text[:500]}" for i, c in enumerate(cands)
    )
    prompt = (
        "You pick the day's stories for a personal architecture news dashboard.\n\n"
        f"<principles>\n{principles}\n</principles>\n\n"
        f"Topics (category must be exactly one of): {', '.join(TOPICS)}.\n"
        "Regions: UK, Europe, North America, Latin America, Asia-Pacific, Middle East, Africa, Global.\n"
        f"Pick between {cfg.min_stories} and {cfg.max_stories} stories from the candidates below, following the principles "
        "(fewer is fine on a slow day). For each, give its [index], category, region, a 1 to 2 sentence English summary "
        "based only on the text given (what happened, who, where, one fact or number), and 2 to 4 lowercase tags with the "
        "single most telling keyword first.\n\n"
        f"<candidates>\n{listing}\n</candidates>"
    )
    try:
        client = anthropic.Anthropic()
        kwargs = dict(model=cfg.ai_model, max_tokens=16000,
                      output_config={"effort": cfg.ai_effort},
                      messages=[{"role": "user", "content": prompt}], output_format=Picks)
        try:
            # Server-side fallback: if the request is declined, the API retries it on a fallback model.
            resp = client.beta.messages.parse(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
        except TypeError:
            resp = client.messages.parse(**kwargs)
        if resp.stop_reason != "end_turn" or resp.parsed_output is None:
            print(f"  ! AI returned no usable picks ({resp.stop_reason}); using rules.")
            return None
        out = []
        for p in resp.parsed_output.picks:
            if 0 <= p.index < len(cands):
                c = cands[p.index]
                c.category = p.category if p.category in TOPICS else c.category
                c.region = p.region or c.region
                c.summary = p.summary.strip()
                c.tags = [t.strip().lower() for t in p.tags if t.strip()][:4] or c.tags
                c.score += 100  # keep AI order ahead of rules order
                out.append(c)
        print(f"  AI picked {len(out)} stories with {cfg.ai_model}")
        return out
    except Exception as e:
        print(f"  ! AI step failed ({e.__class__.__name__}: {e}); using rules.")
        return None


# ---------------------------------------------------------------- article page: summary and photo

def article_meta(url: str) -> tuple[str, str, str]:
    """Return (final_url, og:description, og:image) of the article page itself."""
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=30)
        r.raise_for_status()
    except Exception:
        return url, "", ""
    page = r.text

    def meta(prop: str) -> str:
        for pat in (rf'<meta[^>]+(?:property|name)=["\']{prop}["\'][^>]*content=["\']([^"\']+)',
                    rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\']{prop}["\']'):
            m = re.search(pat, page, re.I)
            if m:
                return html.unescape(m.group(1)).strip()
        return ""

    return r.url, meta("og:description") or meta("description"), meta("og:image")


def save_photo(img_url: str, out: Path, sid: str, px: int = 900) -> str:
    """Download the article's own photo, resize, and return its relative path ('' if unusable)."""
    if not img_url or any(h in img_url.lower() for h in BAD_IMAGE_HINTS):
        return ""
    try:
        r = requests.get(img_url, headers={"User-Agent": UA}, timeout=30)
        r.raise_for_status()
        im = Image.open(io.BytesIO(r.content)).convert("RGB")
        if im.width < 400 or im.height < 250:  # icons and logos
            return ""
        im.thumbnail((px, px))
        (out / "photos").mkdir(parents=True, exist_ok=True)
        im.save(out / "photos" / f"{sid}.jpg", quality=72, optimize=True)
        return f"photos/{sid}.jpg"
    except Exception:
        return ""


# ---------------------------------------------------------------- publishing

def rows(con: sqlite3.Connection) -> list[dict]:
    out = []
    for r in con.execute("SELECT * FROM stories ORDER BY date DESC, added DESC, id DESC"):
        d = dict(r)
        d["when"] = d.pop("when_text") or d.get("date")
        d.pop("title_key", None)
        d.pop("score", None)
        out.append(d)
    return out


def publish(con: sqlite3.Connection, cfg: Settings, today: str, new_ids: list[str]) -> None:
    out = cfg.out
    data = rows(con)
    stamp = dt.datetime.now(cfg.tz).strftime("%-d %b %Y, %H:%M") if sys.platform != "win32" \
        else dt.datetime.now(cfg.tz).strftime("%d %b %Y, %H:%M")
    # The page loads only the last RECENT_DAYS days (data.js). The full archive (archive.js) loads only
    # when you ask for it: "All dates", search, or Starred. This keeps the page light as the archive grows.
    since = (dt.datetime.now(cfg.tz) - dt.timedelta(days=RECENT_DAYS)).strftime("%Y-%m-%d")
    recent = [d for d in data if max(d.get("added") or "", d.get("date") or "") >= since]
    (out / "data.js").write_text(
        "window.NEWS = " + json.dumps(recent, ensure_ascii=False) + ";\nwindow.NEWS_UPDATED = " + json.dumps(stamp)
        + ";\nwindow.NEWS_TOTAL = " + str(len(data)) + ";\n", encoding="utf-8")
    (out / "archive.js").write_text("window.NEWS_ALL = " + json.dumps(data, ensure_ascii=False) + ";\n", encoding="utf-8")
    # One small file per day for the Archive panel: archive/<day>.js, loaded when you tap that date.
    days: dict[str, list] = {}
    for d in data:
        days.setdefault(d.get("added") or d.get("date") or "unknown", []).append(d)
    (out / "archive").mkdir(exist_ok=True)
    for day, items in days.items():
        f = out / "archive" / f"{day}.js"
        body = "window.NEWS_DAY = " + json.dumps(items, ensure_ascii=False) + ";\n"
        if not f.exists() or f.read_text(encoding="utf-8") != body:
            f.write_text(body, encoding="utf-8")
    with open(out / "data.js", "a", encoding="utf-8") as f:
        f.write("window.NEWS_DAYS = " + json.dumps(sorted(([k, len(v)] for k, v in days.items()), reverse=True)) + ";\n")
    (out / "news.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    shutil.copyfile(HERE / "template" / "index.html", out / "index.html")
    if (HERE / "template" / "app").exists():  # app icon and home-screen settings
        shutil.copytree(HERE / "template" / "app", out / "app", dirs_exist_ok=True)
    cols = ["date", "when", "category", "region", "source", "title", "summary", "tags", "url", "image", "id", "added"]
    with open(out / "master.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(data)
    if new_ids:
        (out / "daily").mkdir(exist_ok=True)
        day = [d for d in data if d["id"] in set(new_ids)]
        (out / "daily" / f"{today}.json").write_text(json.dumps(day, ensure_ascii=False, indent=1), encoding="utf-8")


def prune_photos(con: sqlite3.Connection, cfg: Settings, now: dt.datetime) -> None:
    """Photos older than keep_photos_days are removed to keep the folder small; those stories show a tile."""
    if cfg.keep_photos_days <= 0:
        return
    cutoff = (now - dt.timedelta(days=cfg.keep_photos_days)).strftime("%Y-%m-%d")
    for r in con.execute("SELECT id, image FROM stories WHERE image != '' AND added < ?", (cutoff,)).fetchall():
        p = cfg.out / r["image"]
        if p.exists():
            p.unlink()
        con.execute("UPDATE stories SET image='', image_note='' WHERE id=?", (r["id"],))
    con.commit()


# ---------------------------------------------------------------- commands

def run(cfg: Settings, dry: bool) -> int:
    now = dt.datetime.now(dt.timezone.utc)
    today = now.astimezone(cfg.tz).strftime("%Y-%m-%d")
    con = db_open(cfg.out)
    print(f"Architecture News, {today}")
    print("Reading feeds...")
    everything = fetch_feeds(cfg, now)
    popular = most_read(cfg)
    cands = [c for c in everything if not known(con, c.url, c.title)]
    seen, uniq = set(), []
    for c in cands:  # same story from two feeds
        k = title_key(c.title)
        if k not in seen:
            seen.add(k)
            uniq.append(c)
    for c in uniq:
        classify(c, cfg.rules)
        c.buzz, c.buzz_note = buzz_for(c.title, c.url, c.source, everything, popular)
        c.score += c.buzz
    kept = [c for c in uniq if not excluded(c, cfg.rules)]
    print(f"{len(uniq)} new candidates, {len(uniq) - len(kept)} left out by the exclude rules.")
    # With AI on, Claude sees every candidate and judges quality itself; min_score applies to keyword picking.
    weak = [c for c in kept if c.score < cfg.min_score]
    strong = [c for c in kept if c.score >= cfg.min_score]
    if not cfg.ai_enabled:
        kept = strong
    if weak and not cfg.ai_enabled:
        print(f"{len(weak)} left out for scoring under min_score ({cfg.min_score}).")
    # The daily limit counts stories already added earlier today, so extra runs don't pile up.
    done_today = con.execute("SELECT COUNT(*) FROM stories WHERE added=?", (today,)).fetchone()[0]
    room = max(0, cfg.max_stories - done_today)
    if done_today:
        print(f"{done_today} stories already added today; room for {room} more.")

    picked = None
    if cfg.ai_enabled and kept:
        shortlist = sorted(kept, key=lambda x: x.score, reverse=True)[:60]
        picked = ai_pick(shortlist, cfg)
        if picked is not None:
            picked = balance(picked, cfg)
    if picked is None:
        picked = balance(strong, cfg)

    picked = picked[:room]
    print(f"Picked {len(picked)} stories:")
    for c in picked:
        print(f"  - [{c.category}] {c.title} ({c.source})" + (f"  [{c.buzz_note}]" if c.buzz_note else ""))
    if dry:
        return 0

    new_ids = []
    for c in picked:
        sid = next_id(con)
        final_url, desc, og_img = article_meta(c.url)
        c.url = final_url or c.url
        if known(con, c.url, c.title):
            continue
        if not c.summary:
            c.summary = (desc or c.text)[:320].rsplit(" ", 1)[0] + ("…" if len(desc or c.text) > 320 else "")
        c.image = save_photo(og_img, cfg.out, sid, cfg.photo_px)
        c.image_note = f"Photo from the story on {c.source}" if c.image else ""
        local = c.published.astimezone(cfg.tz)
        con.execute(
            "INSERT INTO stories (id,url,title,title_key,summary,date,when_text,added,category,region,source,tags,image,image_note,score,"
            "buzz,buzz_note,buzz_day) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, c.url, c.title, title_key(c.title), c.summary, local.strftime("%Y-%m-%d"),
             f"{local.day} {local:%b %Y}", today, c.category, c.region, c.source, ", ".join(c.tags),
             c.image, c.image_note, c.score, c.buzz, c.buzz_note, today if c.buzz else ""))
        con.commit()
        new_ids.append(sid)
        time.sleep(0.5)  # be polite to the sites
    # Stories saved on earlier days can still be today's most read.
    recent = (now - dt.timedelta(days=7)).astimezone(cfg.tz).strftime("%Y-%m-%d")
    for r in con.execute("SELECT id, url, title, source FROM stories WHERE added >= ?", (recent,)).fetchall():
        if r["id"] in new_ids:
            continue
        b, note = buzz_for(r["title"], r["url"], r["source"], everything, popular)
        if b:
            con.execute("UPDATE stories SET buzz=?, buzz_note=?, buzz_day=? WHERE id=?", (b, note, today, r["id"]))
    con.commit()
    prune_photos(con, cfg, now)
    publish(con, cfg, today, new_ids)
    print(f"Added {len(new_ids)} stories. Dashboard: {cfg.out / 'index.html'}")
    return 0


def import_json(cfg: Settings, path: Path, photos: Path | None) -> int:
    con = db_open(cfg.out)
    data = json.loads(path.read_text(encoding="utf-8"))
    n = 0
    for d in data:
        if known(con, d["url"], d["title"]):
            continue
        sid = d.get("id") or next_id(con)
        if con.execute("SELECT 1 FROM stories WHERE id=?", (sid,)).fetchone():
            sid = next_id(con)
        image = ""
        note = d.get("image_note", "")
        if photos and note and not note.startswith("Related"):
            src = photos / f"{d.get('id')}.jpg"
            if src.exists():
                (cfg.out / "photos").mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, cfg.out / "photos" / f"{sid}.jpg")
                image = f"photos/{sid}.jpg"
        con.execute(
            "INSERT INTO stories (id,url,title,title_key,summary,date,when_text,added,category,region,source,tags,image,image_note,score)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, d["url"], d["title"], title_key(d["title"]), d.get("summary", ""), d.get("date", ""),
             d.get("when", ""), d.get("added", ""), d.get("category", ""), d.get("region", ""), d.get("source", ""),
             d.get("tags", ""), image, note if image else "", 0))
        n += 1
    con.commit()
    publish(con, cfg, dt.datetime.now(cfg.tz).strftime("%Y-%m-%d"), [])
    print(f"Imported {n} stories into {cfg.out / 'news.db'}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="show the picks without saving anything")
    ap.add_argument("--import", dest="imp", type=Path, help="import stories from a news.json file")
    ap.add_argument("--photos", type=Path, help="folder of photos named <id>.jpg, used with --import")
    ap.add_argument("--rebuild", action="store_true", help="rebuild the dashboard page from the database")
    a = ap.parse_args()
    cfg = Settings.load()
    if a.imp:
        return import_json(cfg, a.imp, a.photos)
    if a.rebuild:
        con = db_open(cfg.out)
        publish(con, cfg, dt.datetime.now(cfg.tz).strftime("%Y-%m-%d"), [])
        print(f"Rebuilt {cfg.out / 'index.html'}")
        return 0
    return run(cfg, a.dry_run)


if __name__ == "__main__":
    sys.exit(main())
