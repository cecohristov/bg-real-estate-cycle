#!/usr/bin/env python3
"""Fetch, filter, deduplicate, and extract Bulgarian real-estate news via RSS."""

from __future__ import annotations

import argparse
import difflib
import email.utils
import json
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup

try:
    import trafilatura  # type: ignore
except ImportError:  # pragma: no cover - optional dependency
    trafilatura = None

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "latest_news.json"
REQUEST_TIMEOUT = 15
MAX_TEXT_CHARS = 6000
TITLE_SIMILARITY_THRESHOLD = 0.80

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

GOOGLE_NEWS_QUERY = (
    "(имоти OR жилища OR ипотеки) (брокери OR сделки OR цени) "
    "(България OR София OR Пловдив OR Варна OR Бургас OR БНБ OR НСИ) when:7d"
)

BULGARIA_MARKERS = (
    "българ",
    "софи",
    "пловдив",
    "варн",
    "бургас",
    "русе",
    "стара загора",
    "бнб",
    "нси",
    "агенция по вписванията",
    "лев",
    "бфб",
    "у нас",
)

FOREIGN_MARKERS = (
    "великобритания",
    "германия",
    "сащ",
    "америк",
    "испания",
    "франция",
    "италия",
    "гърция",
    "турция",
    "дубай",
    "китай",
    "русия",
    "украйна",
    "австрия",
    "швейцария",
    "лондон",
    "берлин",
    "атина",
    "европа",
)

REAL_ESTATE_KEYWORDS = (
    "имот",
    "жилищ",
    "ипотек",
    "брокер",
    "апартамент",
    "строителств",
    "наем",
    "ново строителство",
    "сделки с имоти",
    "цени на жилища",
    "имотен",
)

TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "fbclid",
    "gclid",
    "ocid",
}

CONSENT_MARKERS = (
    "before you continue to google",
    "преди да продължите към google",
    "consent.google.com",
    "enable javascript",
)


@dataclass(frozen=True)
class FeedConfig:
    """Configuration for a single RSS/Atom news source."""

    name: str
    url: str
    filter_keywords: bool
    is_google_news: bool = False


@dataclass
class FeedItem:
    """Normalized RSS/Atom article entry prior to deduplication and scraping."""

    title: str
    url: str
    published: datetime | None
    source: str
    summary: str
    is_google_news: bool


def build_default_feeds() -> list[FeedConfig]:
    """Return the default Bulgarian real-estate RSS feed list."""
    encoded_query = quote(GOOGLE_NEWS_QUERY, safe="():").replace("%20", "+")
    google_url = (
        f"https://news.google.com/rss/search?q={encoded_query}"
        "&hl=bg&gl=BG&ceid=BG:bg"
    )
    return [
        FeedConfig(
            name="Google News BG",
            url=google_url,
            filter_keywords=False,
            is_google_news=True,
        ),
        FeedConfig(
            name="Investor.bg",
            url="https://www.investor.bg/rss/",
            filter_keywords=True,
        ),
        FeedConfig(
            name="Pariteni.bg",
            url="https://www.pariteni.bg/rss",
            filter_keywords=True,
        ),
        FeedConfig(
            name="Capital.bg",
            url="https://www.capital.bg/rss/",
            filter_keywords=True,
        ),
    ]


def strip_html(raw_html: str) -> str:
    """Convert an HTML fragment into collapsed plain text."""
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "lxml")
    text = soup.get_text(" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def parse_datetime(raw_date: str | None) -> datetime | None:
    """Parse RFC 2822 or ISO 8601 date strings into timezone-aware UTC datetimes."""
    if not raw_date:
        return None
    cleaned = raw_date.strip()
    if not cleaned:
        return None

    try:
        dt = email.utils.parsedate_to_datetime(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        pass

    try:
        iso = cleaned.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def local_name(tag: str) -> str:
    """Return the XML tag name without namespace prefix."""
    return tag.rsplit("}", 1)[-1].lower()


def child_text(element: ET.Element, name: str) -> str:
    """Return stripped text of the first matching child tag regardless of namespace."""
    for child in element:
        if local_name(child.tag) == name:
            return (child.text or "").strip()
    return ""


def extract_google_title_and_source(title: str, explicit_source: str) -> tuple[str, str]:
    """Separate trailing publisher suffix from Google News titles when present."""
    if explicit_source:
        suffix = f" - {explicit_source}"
        if title.endswith(suffix):
            return title[: -len(suffix)].strip(), explicit_source
        return title.strip(), explicit_source

    if " - " in title:
        head, tail = title.rsplit(" - ", 1)
        if 2 <= len(tail) <= 50:
            return head.strip(), tail.strip()
    return title.strip(), "Google News"


def parse_feed_xml(xml_bytes: bytes, feed: FeedConfig) -> list[FeedItem]:
    """Parse RSS 2.0 or Atom XML bytes into a list of FeedItem objects."""
    root = ET.fromstring(xml_bytes)
    items: list[FeedItem] = []

    rss_items = [el for el in root.iter() if local_name(el.tag) == "item"]
    for el in rss_items:
        raw_title = child_text(el, "title")
        link = child_text(el, "link")
        pub_raw = child_text(el, "pubdate") or child_text(el, "date")
        raw_source = child_text(el, "source")
        raw_desc = child_text(el, "encoded") or child_text(el, "description")

        if feed.is_google_news:
            title, source = extract_google_title_and_source(raw_title, raw_source)
        else:
            title, source = raw_title, raw_source or feed.name

        if title and link:
            items.append(
                FeedItem(
                    title=title,
                    url=link,
                    published=parse_datetime(pub_raw),
                    source=source,
                    summary=strip_html(raw_desc),
                    is_google_news=feed.is_google_news,
                )
            )

    if items:
        return items

    atom_entries = [el for el in root.iter() if local_name(el.tag) == "entry"]
    for el in atom_entries:
        title = child_text(el, "title")
        link = ""
        for child in el:
            if local_name(child.tag) == "link":
                href = (child.attrib.get("href") or "").strip()
                rel = (child.attrib.get("rel") or "alternate").lower()
                if href and rel in ("alternate", ""):
                    link = href
                    break
                if href and not link:
                    link = href
        pub_raw = child_text(el, "published") or child_text(el, "updated")
        raw_desc = child_text(el, "content") or child_text(el, "summary")
        if title and link:
            items.append(
                FeedItem(
                    title=title,
                    url=link,
                    published=parse_datetime(pub_raw),
                    source=feed.name,
                    summary=strip_html(raw_desc),
                    is_google_news=feed.is_google_news,
                )
            )
    return items


def matches_keywords(item: FeedItem) -> bool:
    """Check whether an article matches Bulgarian real-estate keywords."""
    haystack = f"{item.title} {item.summary}".lower()
    return any(kw in haystack for kw in REAL_ESTATE_KEYWORDS)


def is_bulgaria_focused(title: str, summary: str = "") -> bool:
    """Return True if the item is focused on Bulgaria rather than a foreign market."""
    haystack = f"{title} {summary}".lower()
    if any(marker in haystack for marker in BULGARIA_MARKERS):
        return True
    if any(marker in haystack for marker in FOREIGN_MARKERS):
        return False
    return True


def is_within_days(published: datetime | None, days: int, now: datetime) -> bool:
    """Return True if published is missing or within the trailing `days` window."""
    if published is None:
        return True
    return published >= (now - timedelta(days=days))


def normalize_url(url: str) -> str:
    """Normalize a URL by removing tracking query parameters, fragment, and trailing slash."""
    parsed = urlparse(url.strip())
    clean_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in TRACKING_PARAMS
    ]
    path = parsed.path.rstrip("/") or "/"
    return urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            path,
            "",
            urlencode(clean_query),
            "",
        )
    )


def normalize_title(title: str) -> str:
    """Normalize title text for fuzzy duplicate comparison."""
    lowered = title.lower()
    cleaned = re.sub(r"[^\w\s]", " ", lowered)
    return re.sub(r"\s+", " ", cleaned).strip()


def titles_are_similar(title_a: str, title_b: str) -> bool:
    """Return True if two titles match above the similarity threshold."""
    norm_a = normalize_title(title_a)
    norm_b = normalize_title(title_b)
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    ratio = difflib.SequenceMatcher(None, norm_a, norm_b).ratio()
    return ratio >= TITLE_SIMILARITY_THRESHOLD


def deduplicate_items(items: Iterable[FeedItem]) -> list[FeedItem]:
    """Deduplicate items by normalized URL and fuzzy title, preferring direct media links."""
    # Process direct media items before Google News wrappers so direct URLs win.
    ordered = sorted(items, key=lambda it: (it.is_google_news,))
    unique: list[FeedItem] = []
    seen_urls: set[str] = set()

    for item in ordered:
        norm_url = normalize_url(item.url)
        if norm_url in seen_urls:
            continue
        if any(titles_are_similar(item.title, existing.title) for existing in unique):
            continue
        seen_urls.add(norm_url)
        unique.append(item)

    return unique


def sort_newest_first(items: Iterable[FeedItem]) -> list[FeedItem]:
    """Sort items newest-first; items without a timestamp are placed last."""
    min_dt = datetime.min.replace(tzinfo=timezone.utc)
    return sorted(
        items,
        key=lambda it: (it.published is not None, it.published or min_dt),
        reverse=True,
    )


def looks_like_google_or_consent(url: str, html_text: str) -> bool:
    """Detect Google wrapper/consent pages that do not contain the target article."""
    host = urlparse(url).netloc.lower()
    if "google.com" in host:
        return True
    lowered = html_text[:4000].lower()
    return any(marker in lowered for marker in CONSENT_MARKERS)


def extract_body_with_bs4(html_text: str) -> str:
    """Extract clean article paragraphs using BeautifulSoup."""
    soup = BeautifulSoup(html_text, "lxml")
    for tag in soup(["script", "style", "noscript", "header", "footer", "nav", "aside"]):
        tag.decompose()

    container = (
        soup.find("article")
        or soup.find("main")
        or soup.find(attrs={"class": re.compile(r"(article|content|post|entry)[-_]?(body|text|content)?", re.I)})
        or soup.body
        or soup
    )

    paragraphs = [
        re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
        for p in container.find_all("p")
    ]
    meaningful = [p for p in paragraphs if len(p) > 40]
    text = "\n\n".join(meaningful)
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS].rsplit(" ", 1)[0] + "..."
    return text


def extract_article_text(
    item: FeedItem,
    session: requests.Session,
) -> tuple[str, str, str]:
    """Fetch article URL and extract text, returning (final_url, method, text)."""
    fallback_text = item.summary[:MAX_TEXT_CHARS]
    try:
        response = session.get(item.url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
        response.raise_for_status()
        final_url = response.url
        response.encoding = response.apparent_encoding or response.encoding or "utf-8"
        html_text = response.text
    except requests.RequestException:
        return item.url, "rss_summary", fallback_text

    if looks_like_google_or_consent(final_url, html_text):
        return item.url, "rss_summary", fallback_text

    if trafilatura is not None:
        extracted = trafilatura.extract(
            html_text,
            include_comments=False,
            include_tables=True,
            favor_precision=True,
        )
        if extracted:
            cleaned = re.sub(r"\n{3,}", "\n\n", extracted.strip())
            if len(cleaned) >= 120:
                if len(cleaned) > MAX_TEXT_CHARS:
                    cleaned = cleaned[:MAX_TEXT_CHARS].rsplit(" ", 1)[0] + "..."
                return final_url, "trafilatura", cleaned

    bs4_text = extract_body_with_bs4(html_text)
    if len(bs4_text) >= 120:
        return final_url, "bs4", bs4_text

    return final_url, "rss_summary", fallback_text


def collect_news(
    feeds: list[FeedConfig],
    days: int,
    limit: int,
    now: datetime | None = None,
) -> dict:
    """Fetch all configured RSS feeds and return the structured output payload."""
    current_time = now or datetime.now(timezone.utc)
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "bg,en;q=0.8"})

    all_items: list[FeedItem] = []
    feeds_status: list[dict] = []

    for feed in feeds:
        try:
            resp = session.get(feed.url, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            parsed = parse_feed_xml(resp.content, feed)
            kept = [
                it
                for it in parsed
                if is_within_days(it.published, days, current_time)
                and (not feed.filter_keywords or matches_keywords(it))
                and is_bulgaria_focused(it.title, it.summary)
            ]
            all_items.extend(kept)
            feeds_status.append(
                {
                    "name": feed.name,
                    "url": feed.url,
                    "status": "ok",
                    "raw_count": len(parsed),
                    "matched_count": len(kept),
                }
            )
            print(f"[OK] {feed.name}: {len(kept)}/{len(parsed)} релевантни статии")
        except (requests.RequestException, ET.ParseError) as exc:
            feeds_status.append(
                {
                    "name": feed.name,
                    "url": feed.url,
                    "status": "error",
                    "error": str(exc),
                }
            )
            print(f"[WARN] {feed.name}: грешка при извличане ({exc})", file=sys.stderr)

    deduped = deduplicate_items(all_items)
    top_items = sort_newest_first(deduped)[:limit]

    articles_payload: list[dict] = []
    for item in top_items:
        final_url, method, text = extract_article_text(item, session)
        articles_payload.append(
            {
                "title": item.title,
                "published": item.published.isoformat() if item.published else None,
                "source": item.source,
                "url": final_url,
                "extraction_method": method,
                "text": text,
            }
        )

    return {
        "fetched_at": current_time.isoformat(),
        "days_window": days,
        "article_count": len(articles_payload),
        "feeds_status": feeds_status,
        "articles": articles_payload,
    }


def run_self_test() -> int:
    """Run an offline smoke test for XML parsing, keyword filtering, and deduplication."""
    sample_direct_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Investor</title>
      <item>
        <title>БНБ отчете ръст на ипотечните кредити и цените на жилищата</title>
        <link>https://www.investor.bg/a/567-real-estate?utm_source=rss</link>
        <pubDate>Tue, 01 Dec 2026 09:00:00 +0200</pubDate>
        <description><![CDATA[<p>Брокерите отчитат по-бавни сделки и повече огледи в София.</p>]]></description>
      </item>
      <item>
        <title>Цената на медта се повиши на световните борси</title>
        <link>https://www.investor.bg/a/999-metals</link>
        <pubDate>Tue, 01 Dec 2026 08:00:00 +0200</pubDate>
        <description>Суровинните пазари реагират на данните от Китай.</description>
      </item>
    </channel></rss>
    """.encode("utf-8")

    sample_google_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Google News</title>
      <item>
        <title>БНБ отчете ръст на ипотечните кредити и цените на жилищата - Investor.bg</title>
        <link>https://news.google.com/rss/articles/CBMiTest</link>
        <pubDate>Tue, 01 Dec 2026 09:05:00 +0200</pubDate>
        <source>Investor.bg</source>
        <description>Кратко описание от Google News.</description>
      </item>
      <item>
        <title>Продавачите в Пловдив са склонни на коментар на цената - Capital.bg</title>
        <link>https://news.google.com/rss/articles/CBMiTest2</link>
        <pubDate>Mon, 30 Nov 2026 14:00:00 +0200</pubDate>
        <source>Capital.bg</source>
        <description>Анализ на пазара на имоти.</description>
      </item>
    </channel></rss>
    """.encode("utf-8")

    direct_feed = FeedConfig("Investor.bg", "https://www.investor.bg/rss/", filter_keywords=True)
    google_feed = FeedConfig("Google News BG", "https://news.google.com/rss/", filter_keywords=False, is_google_news=True)

    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    direct_items = [
        it for it in parse_feed_xml(sample_direct_xml, direct_feed)
        if is_within_days(it.published, 7, now) and matches_keywords(it)
    ]
    google_items = [
        it for it in parse_feed_xml(sample_google_xml, google_feed)
        if is_within_days(it.published, 7, now)
    ]

    assert len(direct_items) == 1, f"Expected 1 keyword-matched direct item, got {len(direct_items)}"
    assert len(google_items) == 2, f"Expected 2 Google items, got {len(google_items)}"

    assert is_bulgaria_focused("3000 евро за кв. м за дом в хубав квартал на София")
    assert not is_bulgaria_focused("Цените на жилищата във Великобритания замръзнаха")
    assert not is_bulgaria_focused("Бавно поскъпване на жилищата в Германия")

    deduped = sort_newest_first(deduplicate_items(google_items + direct_items))
    assert len(deduped) == 2, f"Expected 2 items after deduplication, got {len(deduped)}"
    assert deduped[0].url.startswith("https://www.investor.bg/"), "Direct URL should win over Google News wrapper"
    assert normalize_url(deduped[0].url) == "https://www.investor.bg/a/567-real-estate"

    serialized = json.dumps(
        {
            "fetched_at": now.isoformat(),
            "article_count": len(deduped),
            "articles": [{"title": it.title, "source": it.source} for it in deduped],
        },
        ensure_ascii=False,
    )
    assert "БНБ отчете ръст" in serialized
    print("Self-test passed: XML parsing, keyword filter, deduplication, and UTF-8 JSON verified.")
    return 0


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Събира актуални български имотни новини от RSS и ги записва в JSON."
    )
    parser.add_argument("--days", type=int, default=7, help="Брой дни назад (по подразбиране: 7)")
    parser.add_argument("--limit", type=int, default=15, help="Макс. брой статии (по подразбиране: 15)")
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"Изходен JSON файл (по подразбиране: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Изпълнява офлайн тест без мрежови заявки",
    )
    return parser.parse_args()


def main() -> int:
    """Entry point."""
    args = parse_args()
    if args.self_test:
        return run_self_test()

    payload = collect_news(build_default_feeds(), days=args.days, limit=args.limit)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Записани {payload['article_count']} статии в {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
