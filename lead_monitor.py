#!/usr/bin/env python3
"""
Lead Monitor — watches Reddit, Hacker News, and Stack Overflow for public posts
matching your keywords, and sends you a digest. No login/scraping — official
free APIs only. You review matches and engage manually.

Setup:
  pip install requests
  Set environment variables (or edit CONFIG below):
    KEYWORDS          comma-separated, e.g. "n8n automation,need a developer,full stack help"
    SUBREDDITS        comma-separated, e.g. "n8n,automation,SaaS,startups,forhire"
    WEBHOOK_URL        Discord or Slack incoming webhook URL (optional)
    SMTP_* (optional)  if you want email instead of a webhook

Run manually:  python lead_monitor.py
Run on schedule: cron, e.g.  0 * * * *  python3 /path/to/lead_monitor.py
                 or GitHub Actions on a schedule trigger (free for public/private repos
                 within usage limits).
"""

import os
import json
import time
import requests
from pathlib import Path
from datetime import datetime, timezone

# ---------------- CONFIG ----------------
KEYWORDS = [k.strip() for k in os.environ.get(
    "KEYWORDS",
    "n8n automation,need a developer,looking for a developer,full stack developer,"
    "website help,automation help,need an automation engineer,app development help,"
    "need a website built,looking for a full stack developer,need help with n8n,"
    "workflow automation help,need a technical cofounder,MVP developer needed"
).split(",") if k.strip()]

SUBREDDITS = [s.strip() for s in os.environ.get(
    "SUBREDDITS",
    "n8n,automation,SaaS,startups,forhire,Entrepreneur,smallbusiness,"
    "webdev,web_design,nocode,indiehackers,SideProject"
).split(",") if s.strip()]

WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "")  # Discord or Slack-compatible webhook
SEEN_FILE = Path(__file__).parent / "seen_ids.json"
MAX_AGE_HOURS = int(os.environ.get("MAX_AGE_HOURS", "24"))  # only alert on recent posts

HEADERS = {"User-Agent": "lead-monitor-script/1.0"}


# ---------------- STATE (dedup) ----------------
def load_seen():
    if SEEN_FILE.exists():
        try:
            return set(json.loads(SEEN_FILE.read_text()))
        except Exception:
            return set()
    return set()


def save_seen(seen):
    # keep the file from growing forever — cap at last 5000 ids
    SEEN_FILE.write_text(json.dumps(list(seen)[-5000:]))


# ---------------- SOURCES ----------------
def search_reddit(keyword, subreddit):
    """Reddit's public search JSON endpoint — no auth needed for read-only search."""
    url = f"https://www.reddit.com/r/{subreddit}/search.json"
    params = {"q": keyword, "restrict_sr": 1, "sort": "new", "limit": 10, "t": "week"}
    try:
        r = requests.get(url, headers=HEADERS, params=params, timeout=15)
        r.raise_for_status()
        results = []
        for post in r.json().get("data", {}).get("children", []):
            d = post["data"]
            results.append({
                "source": f"Reddit r/{subreddit}",
                "title": d.get("title", ""),
                "url": f"https://reddit.com{d.get('permalink', '')}",
                "created_utc": d.get("created_utc", 0),
                "keyword": keyword,
                "id": d.get("id", ""),
            })
        return results
    except Exception as e:
        print(f"  [reddit] error for {subreddit}/{keyword}: {e}")
        return []


def search_hackernews(keyword):
    """HN Algolia search API — free, no auth."""
    url = "https://hn.algolia.com/api/v1/search_by_date"
    params = {"query": keyword, "tags": "story", "hitsPerPage": 10}
    try:
        r = requests.get(url, params=params, timeout=15)
        r.raise_for_status()
        results = []
        for hit in r.json().get("hits", []):
            results.append({
                "source": "Hacker News",
                "title": hit.get("title", ""),
                "url": hit.get("url") or f"https://news.ycombinator.com/item?id={hit.get('objectID')}",
                "created_utc": hit.get("created_at_i", 0),
                "keyword": keyword,
                "id": f"hn_{hit.get('objectID')}",
            })
        return results
    except Exception as e:
        print(f"  [hn] error for {keyword}: {e}")
        return []


def search_stackoverflow(keyword):
    """Stack Exchange API — free tier, no auth needed for basic search."""
    url = "https://api.stackexchange.com/2.3/search/advanced"
    params = {
        "order": "desc", "sort": "creation", "q": keyword,
        "site": "stackoverflow", "pagesize": 10,
    }
    try:
        r = requests.get(url, params=params, timeout=15)
        r.raise_for_status()
        results = []
        for item in r.json().get("items", []):
            results.append({
                "source": "Stack Overflow",
                "title": item.get("title", ""),
                "url": item.get("link", ""),
                "created_utc": item.get("creation_date", 0),
                "keyword": keyword,
                "id": f"so_{item.get('question_id')}",
            })
        return results
    except Exception as e:
        print(f"  [stackoverflow] error for {keyword}: {e}")
        return []


# ---------------- NOTIFY ----------------
def send_digest(matches):
    if not matches:
        print("No new matches this run.")
        return

    lines = [f"**{len(matches)} new potential leads found:**\n"]
    for m in matches:
        age = datetime.fromtimestamp(m["created_utc"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        lines.append(f"• [{m['source']}] {m['title']}\n  {m['url']}\n  matched: \"{m['keyword']}\" | posted: {age}\n")
    text = "\n".join(lines)

    print(text)

    if WEBHOOK_URL:
        try:
            # Works for Discord webhooks directly; for Slack, payload key is "text"
            payload = {"content": text[:1900]} if "discord.com" in WEBHOOK_URL else {"text": text[:3000]}
            requests.post(WEBHOOK_URL, json=payload, timeout=10)
        except Exception as e:
            print(f"  [webhook] failed to send: {e}")


# ---------------- MAIN ----------------
def main():
    seen = load_seen()
    all_matches = []
    cutoff = time.time() - MAX_AGE_HOURS * 3600

    print("Searching Reddit...")
    for kw in KEYWORDS:
        for sub in SUBREDDITS:
            all_matches.extend(search_reddit(kw, sub))
            time.sleep(1)  # be polite to the API

    print("Searching Hacker News...")
    for kw in KEYWORDS:
        all_matches.extend(search_hackernews(kw))
        time.sleep(0.5)

    print("Searching Stack Overflow...")
    for kw in KEYWORDS:
        all_matches.extend(search_stackoverflow(kw))
        time.sleep(0.5)

    # filter: new + recent only
    new_matches = []
    for m in all_matches:
        if m["id"] in seen:
            continue
        if m["created_utc"] and m["created_utc"] < cutoff:
            continue
        seen.add(m["id"])
        new_matches.append(m)

    save_seen(seen)
    send_digest(new_matches)


if __name__ == "__main__":
    main()
