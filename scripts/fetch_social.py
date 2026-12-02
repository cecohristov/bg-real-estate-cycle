#!/usr/bin/env python3
"""Collect Bulgarian real-estate discussions from Reddit (r/bulgaria, r/Sofia) and public BG forums."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote_plus, urljoin

import requests
from bs4 import BeautifulSoup

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from fetch_news import (  # noqa: E402
    REAL_ESTATE_KEYWORDS,
    REQUEST_TIMEOUT,
    USER_AGENT,
    child_text,
    is_bulgaria_focused,
    local_name,
    normalize_url,
    parse_datetime,
    strip_html,
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

PROJECT_ROOT = SCRIPT_DIR.parent
DEFAULT_WEEKLY_OUTPUT = PROJECT_ROOT / "data" / "latest_social.json"
DEFAULT_HISTORY_OUTPUT = PROJECT_ROOT / "data" / "social_history.json"

REDDIT_USER_AGENT = "python:bg-real-estate-cycle-agent:v1.0 (personal research)"
SUBREDDITS = ("bulgaria", "Sofia")
SEARCH_QUERIES = (
    "имоти OR жилища OR ипотека OR апартамент OR балон",
    "наем OR брокер OR строителство",
)
MAX_SELFTEXT_CHARS = 500
POLITE_DELAY_SECONDS = 0.8

ANTIBOT_MARKERS = (
    "cloudflare",
    "attention required",
    "verify you are human",
    "just a moment",
    "cf-browser-verification",
    "g-recaptcha",
    "hcaptcha",
)


@dataclass(frozen=True)
class ForumConfig:
    """Configuration for a publicly accessible Bulgarian forum feed or topic listing."""

    name: str
    url: str
    filter_keywords: bool
    link_pattern: str


FORUM_SOURCES = (
    ForumConfig(
        name="Investor.bg Forum",
        url="https://forum.investor.bg/forum/недвижими-имоти",
        filter_keywords=False,
        link_pattern=r"forum\.investor\.bg/.+",
    ),
    ForumConfig(
        name="BG-Mamma",
        url="https://www.bg-mamma.com/?board=108.0",
        filter_keywords=True,
        link_pattern=r"topic=\d+",
    ),
    ForumConfig(
        name="HardwareBG",
        url="https://hardwarebg.com/forum/external.php?type=RSS2",
        filter_keywords=True,
        link_pattern=r"showthread\.php",
    ),
)


@dataclass
class SocialPost:
    """Normalized public social-media or forum discussion post."""

    post_id: str
    title: str
    published: datetime | None
    source: str
    score: int
    num_comments: int
    url: str
    text: str

    def to_dict(self) -> dict:
        """Return a JSON-serializable representation."""
        return {
            "id": self.post_id,
            "title": self.title,
            "published": self.published.isoformat() if self.published else None,
            "source": self.source,
            "score": self.score,
            "num_comments": self.num_comments,
            "url": self.url,
            "text": self.text,
        }


def truncate_text(text: str, max_chars: int = MAX_SELFTEXT_CHARS) -> str:
    """Collapse whitespace and truncate long post bodies."""
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[:max_chars].rsplit(" ", 1)[0] + "..."


def matches_real_estate_topic(title: str, text: str = "") -> bool:
    """Return True if text mentions Bulgarian real-estate keywords."""
    haystack = f"{title} {text}".lower()
    return any(kw in haystack for kw in REAL_ESTATE_KEYWORDS)


def is_antibot_or_login_gate(html_text: str) -> bool:
    """Detect anti-bot challenge pages without attempting any bypass."""
    lowered = html_text[:5000].lower()
    return any(marker in lowered for marker in ANTIBOT_MARKERS)


def parse_reddit_json(payload: dict, subreddit: str) -> list[SocialPost]:
    """Parse Reddit search.json payload into SocialPost items."""
    posts: list[SocialPost] = []
    children = payload.get("data", {}).get("children", [])
    for child in children:
        data = child.get("data", {})
        post_id = str(data.get("id") or "")
        title = (data.get("title") or "").strip()
        permalink = (data.get("permalink") or "").strip()
        url = (
            f"https://www.reddit.com{permalink}"
            if permalink.startswith("/")
            else str(data.get("url") or "")
        )
        created_utc = data.get("created_utc")
        published = (
            datetime.fromtimestamp(float(created_utc), tz=timezone.utc)
            if created_utc is not None
            else None
        )
        body = truncate_text(str(data.get("selftext") or ""))
        if not title or not url or not is_bulgaria_focused(title, body):
            continue
        posts.append(
            SocialPost(
                post_id=post_id or normalize_url(url),
                title=title,
                published=published,
                source=f"Reddit r/{data.get('subreddit') or subreddit}",
                score=int(data.get("score") or 0),
                num_comments=int(data.get("num_comments") or 0),
                url=url,
                text=body,
            )
        )
    return posts


def parse_reddit_rss(xml_bytes: bytes, subreddit: str) -> list[SocialPost]:
    """Fallback parser for Reddit Atom search.rss feeds."""
    root = ET.fromstring(xml_bytes)
    posts: list[SocialPost] = []
    for entry in (el for el in root.iter() if local_name(el.tag) == "entry"):
        post_id = child_text(entry, "id")
        title = child_text(entry, "title")
        pub_raw = child_text(entry, "published") or child_text(entry, "updated")
        content_raw = child_text(entry, "content") or child_text(entry, "summary")
        url = ""
        for child in entry:
            if local_name(child.tag) == "link":
                href = (child.attrib.get("href") or "").strip()
                if href:
                    url = href
                    break
        body = truncate_text(strip_html(content_raw))
        if not title or not url or not is_bulgaria_focused(title, body):
            continue
        posts.append(
            SocialPost(
                post_id=post_id or normalize_url(url),
                title=title,
                published=parse_datetime(pub_raw),
                source=f"Reddit r/{subreddit}",
                score=0,
                num_comments=0,
                url=url,
                text=body,
            )
        )
    return posts


def parse_forum_rss(xml_bytes: bytes, forum: ForumConfig) -> list[SocialPost]:
    """Parse RSS 2.0 or Atom XML from a public Bulgarian forum."""
    root = ET.fromstring(xml_bytes)
    posts: list[SocialPost] = []
    for item in (el for el in root.iter() if local_name(el.tag) in ("item", "entry")):
        title = child_text(item, "title")
        link = child_text(item, "link")
        if not link:
            for child in item:
                if local_name(child.tag) == "link":
                    link = (child.attrib.get("href") or "").strip()
                    if link:
                        break
        pub_raw = (
            child_text(item, "pubdate")
            or child_text(item, "published")
            or child_text(item, "updated")
        )
        desc_raw = (
            child_text(item, "description")
            or child_text(item, "content")
            or child_text(item, "summary")
        )
        body = truncate_text(strip_html(desc_raw))
        if not title or not link:
            continue
        if forum.filter_keywords and not matches_real_estate_topic(title, body):
            continue
        if not is_bulgaria_focused(title, body):
            continue
        posts.append(
            SocialPost(
                post_id=normalize_url(link),
                title=title,
                published=parse_datetime(pub_raw),
                source=forum.name,
                score=0,
                num_comments=0,
                url=link,
                text=body,
            )
        )
    return posts


def parse_forum_html(
    html_text: str,
    forum: ForumConfig,
    fallback_date: datetime | None = None,
) -> list[SocialPost]:
    """Extract topic links and titles from a public Bulgarian forum index page."""
    soup = BeautifulSoup(html_text, "lxml")
    pattern = re.compile(forum.link_pattern, re.I)
    seen_hrefs: set[str] = set()
    posts: list[SocialPost] = []

    for anchor in soup.find_all("a", href=True):
        href = urljoin(forum.url, anchor["href"].strip())
        title = " ".join(anchor.get_text(" ", strip=True).split())
        if len(title) < 12 or not pattern.search(href):
            continue
        norm_href = normalize_url(href)
        if norm_href in seen_hrefs:
            continue
        seen_hrefs.add(norm_href)
        if forum.filter_keywords and not matches_real_estate_topic(title):
            continue
        if not is_bulgaria_focused(title):
            continue
        posts.append(
            SocialPost(
                post_id=norm_href,
                title=title,
                published=fallback_date,
                source=forum.name,
                score=0,
                num_comments=0,
                url=href,
                text="",
            )
        )
        if len(posts) >= 30:
            break
    return posts


def deduplicate_posts(posts: list[SocialPost]) -> list[SocialPost]:
    """Deduplicate social posts by normalized URL and post ID, preferring richer metadata."""
    ordered = sorted(posts, key=lambda p: (p.score + p.num_comments), reverse=True)
    seen_keys: set[str] = set()
    unique: list[SocialPost] = []
    for post in ordered:
        url_key = normalize_url(post.url)
        id_key = post.post_id.strip()
        if url_key in seen_keys or (id_key and id_key in seen_keys):
            continue
        seen_keys.add(url_key)
        if id_key:
            seen_keys.add(id_key)
        unique.append(post)
    return sorted(
        unique,
        key=lambda p: p.published or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )


def fetch_subreddit_query(
    session: requests.Session,
    subreddit: str,
    query: str,
    sort: str,
    time_filter: str | None = None,
) -> tuple[list[SocialPost], dict]:
    """Query Reddit search.json and fall back to search.rss if needed."""
    encoded_q = quote_plus(query)
    t_param = f"&t={time_filter}" if time_filter else ""
    json_url = (
        f"https://www.reddit.com/r/{subreddit}/search.json"
        f"?q={encoded_q}&restrict_sr=1&sort={sort}{t_param}&limit=100"
    )
    try:
        resp = session.get(json_url, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        posts = parse_reddit_json(resp.json(), subreddit)
        return posts, {
            "source": f"Reddit r/{subreddit}",
            "sort": sort,
            "query": query,
            "method": "json",
            "status": "ok",
            "count": len(posts),
        }
    except (requests.RequestException, ValueError) as json_exc:
        rss_url = (
            f"https://www.reddit.com/r/{subreddit}/search.rss"
            f"?q={encoded_q}&restrict_sr=1&sort={sort}{t_param}&limit=100"
        )
        try:
            rss_resp = session.get(rss_url, timeout=REQUEST_TIMEOUT)
            rss_resp.raise_for_status()
            posts = parse_reddit_rss(rss_resp.content, subreddit)
            return posts, {
                "source": f"Reddit r/{subreddit}",
                "sort": sort,
                "query": query,
                "method": "rss_fallback",
                "status": "ok",
                "count": len(posts),
            }
        except (requests.RequestException, ET.ParseError) as rss_exc:
            return [], {
                "source": f"Reddit r/{subreddit}",
                "sort": sort,
                "query": query,
                "method": "failed",
                "status": "error",
                "error": f"JSON: {json_exc}; RSS: {rss_exc}",
            }


def fetch_public_forum(
    session: requests.Session,
    forum: ForumConfig,
    now: datetime,
) -> tuple[list[SocialPost], dict]:
    """Fetch a public Bulgarian forum feed/page cleanly, skipping if blocked."""
    try:
        resp = session.get(forum.url, timeout=REQUEST_TIMEOUT)
        if resp.status_code in (401, 403, 429):
            return [], {
                "source": forum.name,
                "url": forum.url,
                "status": "blocked",
                "error": f"HTTP {resp.status_code}",
            }
        resp.raise_for_status()
        resp.encoding = resp.apparent_encoding or resp.encoding or "utf-8"
        body_text = resp.text
        if is_antibot_or_login_gate(body_text):
            return [], {
                "source": forum.name,
                "url": forum.url,
                "status": "blocked",
                "error": "Anti-bot / verification gate detected",
            }
        stripped = body_text.lstrip()
        if stripped.startswith("<?xml") or "<rss" in stripped[:300].lower() or "<feed" in stripped[:300].lower():
            posts = parse_forum_rss(resp.content, forum)
            method = "rss"
        else:
            posts = parse_forum_html(body_text, forum, fallback_date=now)
            method = "html"
        return posts, {
            "source": forum.name,
            "url": forum.url,
            "method": method,
            "status": "ok",
            "count": len(posts),
        }
    except (requests.RequestException, ET.ParseError) as exc:
        return [], {
            "source": forum.name,
            "url": forum.url,
            "status": "error",
            "error": str(exc),
        }


def month_window_labels(months: int, anchor: date | None = None) -> list[str]:
    """Return ordered list of `YYYY-MM` labels for the trailing `months` months."""
    ref = anchor or datetime.now(timezone.utc).date()
    labels: list[str] = []
    for offset in range(-(months - 1), 1):
        total = (ref.year * 12 + (ref.month - 1)) + offset
        y, m0 = divmod(total, 12)
        labels.append(f"{y:04d}-{m0 + 1:02d}")
    return labels


def collect_social_posts(mode: str, now: datetime | None = None) -> tuple[list[SocialPost], list[dict]]:
    """Collect posts across Reddit BG subreddits and public Bulgarian forums."""
    current = now or datetime.now(timezone.utc)
    reddit_session = requests.Session()
    reddit_session.headers.update({"User-Agent": REDDIT_USER_AGENT, "Accept-Language": "bg,en;q=0.8"})

    forum_session = requests.Session()
    forum_session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "bg,en;q=0.8"})

    sorts: list[tuple[str, str | None]] = [("new", None)]
    if mode == "history":
        sorts.append(("top", "all"))

    all_posts: list[SocialPost] = []
    sources_status: list[dict] = []
    first_call = True

    for subreddit in SUBREDDITS:
        for query in SEARCH_QUERIES:
            for sort, time_filter in sorts:
                if not first_call:
                    time.sleep(POLITE_DELAY_SECONDS)
                first_call = False
                posts, status = fetch_subreddit_query(
                    reddit_session, subreddit, query, sort=sort, time_filter=time_filter
                )
                all_posts.extend(posts)
                sources_status.append(status)
                if status["status"] == "ok":
                    print(
                        f"[OK] {status['source']} ({sort}, {status['method']}): "
                        f"{status['count']} поста"
                    )
                else:
                    print(
                        f"[WARN] {status['source']} ({sort}): {status['error']}",
                        file=sys.stderr,
                    )

    for forum in FORUM_SOURCES:
        time.sleep(POLITE_DELAY_SECONDS)
        posts, status = fetch_public_forum(forum_session, forum, current)
        all_posts.extend(posts)
        sources_status.append(status)
        if status["status"] == "ok":
            print(f"[OK] {forum.name} ({status['method']}): {status['count']} теми")
        else:
            print(f"[INFO] {forum.name}: {status['status']} ({status['error']})")

    return deduplicate_posts(all_posts), sources_status


def build_weekly_payload(
    posts: list[SocialPost],
    sources_status: list[dict],
    days: int,
    now: datetime | None = None,
) -> dict:
    """Filter deduplicated posts to the trailing `days` window for weekly output."""
    current = now or datetime.now(timezone.utc)
    cutoff = current - timedelta(days=days)
    recent = [p for p in posts if p.published is None or p.published >= cutoff]
    return {
        "fetched_at": current.isoformat(),
        "mode": "weekly",
        "days_window": days,
        "total_posts": len(recent),
        "sources_status": sources_status,
        "posts": [p.to_dict() for p in recent],
    }


def build_history_payload(
    posts: list[SocialPost],
    sources_status: list[dict],
    months: int,
    now: datetime | None = None,
) -> dict:
    """Group deduplicated posts by `YYYY-MM` across the trailing `months` calendar months."""
    current = now or datetime.now(timezone.utc)
    labels = month_window_labels(months, anchor=current.date())
    allowed = set(labels)
    grouped: dict[str, list[dict]] = defaultdict(list)

    for post in posts:
        if post.published is None:
            continue
        month_key = post.published.strftime("%Y-%m")
        if month_key in allowed:
            grouped[month_key].append(post.to_dict())

    by_month = {label: grouped.get(label, []) for label in labels}
    total_in_window = sum(len(v) for v in by_month.values())
    return {
        "fetched_at": current.isoformat(),
        "mode": "history",
        "months_window": months,
        "total_posts": total_in_window,
        "sources_status": sources_status,
        "by_month": by_month,
    }


def run_self_test() -> int:
    """Offline smoke test for Reddit + Bulgarian forum parsing, BG filtering, and monthly grouping."""
    sample_json = {
        "data": {
            "children": [
                {
                    "data": {
                        "id": "abc123",
                        "title": "Има ли смисъл да се купува апартамент в София сега?",
                        "permalink": "/r/bulgaria/comments/abc123/test/",
                        "created_utc": datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc).timestamp(),
                        "subreddit": "bulgaria",
                        "score": 84,
                        "num_comments": 112,
                        "selftext": "Цените са високи, а брокерите казват, че ще стават още по-високи.",
                    }
                },
                {
                    "data": {
                        "id": "for999",
                        "title": "Цените на жилищата в Германия падат ли?",
                        "permalink": "/r/bulgaria/comments/for999/de/",
                        "created_utc": datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc).timestamp(),
                        "subreddit": "bulgaria",
                        "score": 5,
                        "num_comments": 2,
                        "selftext": "Въпрос за Берлин.",
                    }
                },
            ]
        }
    }
    sample_forum_rss = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>HardwareBG</title>
      <item>
        <title>Имотен балон в София и лихви по ипотеки 2026</title>
        <link>https://hardwarebg.com/forum/showthread.php?t=12345</link>
        <pubDate>Tue, 01 Dec 2026 10:00:00 +0200</pubDate>
        <description>Дълга дискусия за цените в София.</description>
      </item>
      <item>
        <title>Избор на нова видеокарта RTX</title>
        <link>https://hardwarebg.com/forum/showthread.php?t=99999</link>
        <pubDate>Tue, 01 Dec 2026 09:00:00 +0200</pubDate>
        <description>Хардуерна тема.</description>
      </item>
    </channel></rss>
    """.encode("utf-8")

    json_posts = parse_reddit_json(sample_json, "bulgaria")
    assert len(json_posts) == 1, f"Expected 1 BG-filtered Reddit post, got {len(json_posts)}"

    hw_forum = FORUM_SOURCES[2]
    forum_posts = parse_forum_rss(sample_forum_rss, hw_forum)
    assert len(forum_posts) == 1, f"Expected 1 keyword-filtered forum post, got {len(forum_posts)}"
    assert forum_posts[0].source == "HardwareBG"

    deduped = deduplicate_posts(json_posts + forum_posts)
    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    hist = build_history_payload(deduped, [], months=24, now=now)
    assert len(hist["by_month"]) == 24
    assert len(hist["by_month"]["2026-11"]) == 1
    assert len(hist["by_month"]["2026-12"]) == 1
    assert hist["total_posts"] == 2
    print("Self-test passed: Reddit + BG forum parsing, BG-only filter, and 24-month grouping verified.")
    return 0


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Събира публични български дискусии за имоти от Reddit и отворени BG форуми."
    )
    parser.add_argument(
        "--mode",
        choices=("weekly", "history"),
        default="weekly",
        help="Режим: weekly (последните дни) или history (групиране по месеци)",
    )
    parser.add_argument("--days", type=int, default=14, help="Дни назад за weekly режим (по подразбиране: 14)")
    parser.add_argument("--months", type=int, default=24, help="Месеци назад за history режим (по подразбиране: 24)")
    parser.add_argument("--output", type=Path, default=None, help="Път до изходния JSON файл")
    parser.add_argument("--self-test", action="store_true", help="Офлайн тест без мрежови заявки")
    return parser.parse_args()


def main() -> int:
    """Entry point."""
    args = parse_args()
    if args.self_test:
        return run_self_test()

    posts, sources_status = collect_social_posts(args.mode)
    if args.mode == "history":
        output_path = args.output or DEFAULT_HISTORY_OUTPUT
        payload = build_history_payload(posts, sources_status, months=args.months)
    else:
        output_path = args.output or DEFAULT_WEEKLY_OUTPUT
        payload = build_weekly_payload(posts, sources_status, days=args.days)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Записани {payload['total_posts']} социални поста в {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
