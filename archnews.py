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
    max_per_topic: int
    max_per_source: int
    max_age_days: int
    ai_enabled: bool
    photo_px: int
    keep_photos_days: int
    ai_model: str
    ai_effort: str
    sources: list[dict]
    rules: dict
    password: str = ""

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
            max_stories=int(g.get("max_stories", 12)),
            max_per_topic=int(g.get("max_per_topic", 4)),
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
            password=os.environ.get("SITE_PASSWORD") or str(c.get("website", {}).get("password", "")),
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
"""


def db_open(out: Path) -> sqlite3.Connection:
    out.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(out / "news.db")
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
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
    return con.execute("SELECT 1 FROM stories WHERE url=? OR title_key=?", (url, title_key(title))).fetchone() is not None


# ---------------------------------------------------------------- collecting

@dataclass
class Candidate:
    url: str
    title: str
    text: str
    source: str
    published: dt.datetime
    weight: float = 1.0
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
            if pub < cutoff:
                continue
            text = clean(e.get("summary", "") or e.get("description", ""))
            out.append(Candidate(url=link.split("#")[0], title=title, text=text, source=name,
                                 published=pub, weight=float(src.get("weight", 1.0))))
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
    c.category = best or "Projects & precedents"
    score = len(best_hits) * 0.5
    boost_tags = []
    for b in rules.get("boost", {}).values():
        h = matches(blob, b.get("words", []))
        if h:
            score += float(b.get("score", 1.0))
            boost_tags += h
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
    for c in sorted(cands, key=lambda x: (x.score, x.published), reverse=True):
        if len(picked) >= cfg.max_stories:
            break
        if per_topic.get(c.category, 0) >= cfg.max_per_topic or per_source.get(c.source, 0) >= cfg.max_per_source:
            continue
        picked.append(c)
        per_topic[c.category] = per_topic.get(c.category, 0) + 1
        per_source[c.source] = per_source.get(c.source, 0) + 1
    return picked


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
    (out / "data.js").write_text(
        "window.NEWS = " + json.dumps(data, ensure_ascii=False) + ";\nwindow.NEWS_UPDATED = " + json.dumps(stamp) + ";\n",
        encoding="utf-8")
    (out / "news.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    shutil.copyfile(HERE / "template" / "index.html", out / "index.html")
    cols = ["date", "when", "category", "region", "source", "title", "summary", "tags", "url", "image", "id", "added"]
    with open(out / "master.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(data)
    if cfg.password:
        build_locked(out, data, stamp, cfg.password)
    if new_ids:
        (out / "daily").mkdir(exist_ok=True)
        day = [d for d in data if d["id"] in set(new_ids)]
        (out / "daily" / f"{today}.json").write_text(json.dumps(day, ensure_ascii=False, indent=1), encoding="utf-8")


def build_locked(out: Path, data: list, stamp: str, password: str) -> None:
    """Builds web/: the password-page copy of the site for publishing. The news is encrypted with the password."""
    import base64
    import os
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    web = HERE / "web"
    if web.exists():
        shutil.rmtree(web)
    web.mkdir()
    salt, iv, iters = os.urandom(16), os.urandom(12), 200_000
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=iters).derive(password.encode())
    plain = json.dumps({"news": data, "updated": stamp}, ensure_ascii=False).encode()
    box = AESGCM(key).encrypt(iv, plain, None)
    enc = lambda b: base64.b64encode(b).decode()
    locked = {"salt": enc(salt), "iv": enc(iv), "iter": iters, "data": enc(box)}
    (web / "data.js").write_text("window.NEWS_LOCKED = " + json.dumps(locked) + ";\n", encoding="utf-8")
    shutil.copyfile(HERE / "template" / "index.html", web / "index.html")
    if (out / "photos").exists():
        shutil.copytree(out / "photos", web / "photos")
    (web / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")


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
    cands = [c for c in fetch_feeds(cfg, now) if not known(con, c.url, c.title)]
    seen, uniq = set(), []
    for c in cands:  # same story from two feeds
        k = title_key(c.title)
        if k not in seen:
            seen.add(k)
            uniq.append(c)
    for c in uniq:
        classify(c, cfg.rules)
    kept = [c for c in uniq if not excluded(c, cfg.rules)]
    print(f"{len(uniq)} new candidates, {len(uniq) - len(kept)} left out by the exclude rules.")

    picked = None
    if cfg.ai_enabled and kept:
        shortlist = sorted(kept, key=lambda x: x.score, reverse=True)[:60]
        picked = ai_pick(shortlist, cfg)
        if picked is not None:
            picked = balance(picked, cfg)
    if picked is None:
        picked = balance(kept, cfg)

    print(f"Picked {len(picked)} stories:")
    for c in picked:
        print(f"  - [{c.category}] {c.title} ({c.source})")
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
            "INSERT INTO stories (id,url,title,title_key,summary,date,when_text,added,category,region,source,tags,image,image_note,score)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, c.url, c.title, title_key(c.title), c.summary, local.strftime("%Y-%m-%d"),
             f"{local.day} {local:%b %Y}", today, c.category, c.region, c.source, ", ".join(c.tags),
             c.image, c.image_note, c.score))
        con.commit()
        new_ids.append(sid)
        time.sleep(0.5)  # be polite to the sites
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
