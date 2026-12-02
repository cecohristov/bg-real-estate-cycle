#!/usr/bin/env python3
"""Backfill monthly Bulgarian real-estate headlines via Google News RSS."""

from __future__ import annotations

import argparse
import json
import sys
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import quote

import requests

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from fetch_news import (  # noqa: E402
    REQUEST_TIMEOUT,
    USER_AGENT,
    FeedConfig,
    FeedItem,
    deduplicate_items,
    is_bulgaria_focused,
    parse_feed_xml,
    sort_newest_first,
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

PROJECT_ROOT = SCRIPT_DIR.parent
DEFAULT_HISTORY_DIR = PROJECT_ROOT / "data" / "history"
DEFAULT_SUMMARY_FILE = PROJECT_ROOT / "data" / "history_summary.json"
BASE_QUERY = (
    "(имоти OR жилища OR ипотеки) (брокери OR сделки OR цени) "
    "(България OR София OR Пловдив OR Варна OR Бургас OR БНБ OR НСИ)"
)
POLITE_DELAY_SECONDS = 0.6


def add_months(year: int, month: int, offset: int) -> tuple[int, int]:
    """Shift a (year, month) pair by `offset` calendar months."""
    total = (year * 12 + (month - 1)) + offset
    new_year, new_month_zero = divmod(total, 12)
    return new_year, new_month_zero + 1


def compute_month_ranges(
    months: int,
    anchor: date | None = None,
) -> list[tuple[str, str, str]]:
    """Return `(YYYY-MM, start_date, end_date)` tuples for the trailing `months` months."""
    if months < 1:
        raise ValueError("months must be >= 1")
    ref = anchor or datetime.now(timezone.utc).date()
    ranges: list[tuple[str, str, str]] = []
    for offset in range(-(months - 1), 1):
        y, m = add_months(ref.year, ref.month, offset)
        ny, nm = add_months(y, m, 1)
        label = f"{y:04d}-{m:02d}"
        start_str = f"{y:04d}-{m:02d}-01"
        end_str = f"{ny:04d}-{nm:02d}-01"
        ranges.append((label, start_str, end_str))
    return ranges


def build_monthly_google_rss_url(start_date: str, end_date: str) -> str:
    """Construct the Google News BG RSS URL bounded to `[start_date, end_date)`."""
    query = f"{BASE_QUERY} after:{start_date} before:{end_date}"
    encoded = quote(query, safe="():").replace("%20", "+")
    return f"https://news.google.com/rss/search?q={encoded}&hl=bg&gl=BG&ceid=BG:bg"


def fetch_with_retry(session: requests.Session, url: str) -> bytes:
    """Fetch URL bytes, retrying once on HTTP 429 or 5xx responses."""
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            resp = session.get(url, timeout=REQUEST_TIMEOUT)
            if resp.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                time.sleep(2.0)
                continue
            resp.raise_for_status()
            return resp.content
        except requests.RequestException as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(1.5)
                continue
            raise
    raise RuntimeError(f"Unexpected retry fallthrough: {last_exc}")


def serialize_items(items: list[FeedItem]) -> list[dict]:
    """Convert FeedItem instances to JSON-serializable headline dicts."""
    return [
        {
            "title": item.title,
            "source": item.source,
            "published": item.published.isoformat() if item.published else None,
            "url": item.url,
        }
        for item in items
    ]


def backfill_months(
    months: int,
    per_month: int,
    history_dir: Path,
    summary_file: Path,
    force: bool = False,
    anchor: date | None = None,
) -> dict:
    """Fetch and cache monthly headlines for the trailing `months` calendar months."""
    history_dir.mkdir(parents=True, exist_ok=True)
    summary_file.parent.mkdir(parents=True, exist_ok=True)

    ref_date = anchor or datetime.now(timezone.utc).date()
    current_month_label = f"{ref_date.year:04d}-{ref_date.month:02d}"
    ranges = compute_month_ranges(months, anchor=ref_date)

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "bg,en;q=0.8"})

    summary_months: list[dict] = []
    made_network_request = False

    for month_label, start_date, end_date in ranges:
        month_file = history_dir / f"{month_label}.json"
        use_cache = month_file.exists() and not force and month_label != current_month_label

        if use_cache:
            cached = json.loads(month_file.read_text(encoding="utf-8"))
            headlines = cached.get("articles", [])[:per_month]
            summary_months.append(
                {
                    "month": month_label,
                    "article_count": len(headlines),
                    "status": "cached",
                    "headlines": [
                        {
                            "title": h.get("title", ""),
                            "source": h.get("source", ""),
                            "published": h.get("published"),
                        }
                        for h in headlines
                    ],
                }
            )
            print(f"[CACHE] {month_label}: {len(headlines)} заглавия")
            continue

        if made_network_request:
            time.sleep(POLITE_DELAY_SECONDS)

        url = build_monthly_google_rss_url(start_date, end_date)
        feed = FeedConfig(
            name=f"Google News BG ({month_label})",
            url=url,
            filter_keywords=False,
            is_google_news=True,
        )
        made_network_request = True

        try:
            xml_bytes = fetch_with_retry(session, url)
            parsed = [
                it
                for it in parse_feed_xml(xml_bytes, feed)
                if is_bulgaria_focused(it.title, it.summary)
            ]
            deduped = sort_newest_first(deduplicate_items(parsed))[:per_month]
            articles = serialize_items(deduped)
            month_payload = {
                "month": month_label,
                "start_date": start_date,
                "end_date": end_date,
                "fetched_at": datetime.now(timezone.utc).isoformat(),
                "article_count": len(articles),
                "articles": articles,
            }
            month_file.write_text(
                json.dumps(month_payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            summary_months.append(
                {
                    "month": month_label,
                    "article_count": len(articles),
                    "status": "ok",
                    "headlines": [
                        {
                            "title": a["title"],
                            "source": a["source"],
                            "published": a["published"],
                        }
                        for a in articles
                    ],
                }
            )
            print(f"[OK] {month_label}: {len(articles)} заглавия")
        except (requests.RequestException, ET.ParseError) as exc:
            summary_months.append(
                {
                    "month": month_label,
                    "article_count": 0,
                    "status": "error",
                    "error": str(exc),
                    "headlines": [],
                }
            )
            print(f"[WARN] {month_label}: грешка ({exc})", file=sys.stderr)

    summary_payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "months_requested": months,
        "months": summary_months,
    }
    summary_file.write_text(
        json.dumps(summary_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return summary_payload


def run_self_test() -> int:
    """Offline smoke test for month range calculation, URL construction, and XML parsing."""
    ranges = compute_month_ranges(24, anchor=date(2026, 12, 1))
    assert len(ranges) == 24, f"Expected 24 months, got {len(ranges)}"
    assert ranges[0] == ("2025-01", "2025-01-01", "2025-02-01"), f"Unexpected first range: {ranges[0]}"
    assert ranges[-1] == ("2026-12", "2026-12-01", "2027-01-01"), f"Unexpected last range: {ranges[-1]}"

    url = build_monthly_google_rss_url("2025-06-01", "2025-07-01")
    assert "after:2025-06-01" in url and "before:2025-07-01" in url
    assert "hl=bg&gl=BG&ceid=BG:bg" in url

    sample_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Google News</title>
      <item>
        <title>Цените на жилищата в София растат с 14% - Investor.bg</title>
        <link>https://news.google.com/rss/articles/Test1</link>
        <pubDate>Thu, 12 Jun 2025 10:00:00 +0300</pubDate>
        <source>Investor.bg</source>
      </item>
      <item>
        <title>Цените на жилищата в София растат с 14% - Investor.bg</title>
        <link>https://news.google.com/rss/articles/Test2</link>
        <pubDate>Thu, 12 Jun 2025 11:00:00 +0300</pubDate>
        <source>Investor.bg</source>
      </item>
      <item>
        <title>Цените на жилищата в Германия се забавят - Fakti.bg</title>
        <link>https://news.google.com/rss/articles/Test3</link>
        <pubDate>Thu, 12 Jun 2025 12:00:00 +0300</pubDate>
        <source>Fakti.bg</source>
      </item>
    </channel></rss>
    """.encode("utf-8")
    feed = FeedConfig("Test", url, filter_keywords=False, is_google_news=True)
    parsed = [it for it in parse_feed_xml(sample_xml, feed) if is_bulgaria_focused(it.title, it.summary)]
    deduped = sort_newest_first(deduplicate_items(parsed))
    assert len(deduped) == 1, f"Expected 1 deduped BG-only item, got {len(deduped)}"
    serialized = serialize_items(deduped)
    assert serialized[0]["source"] == "Investor.bg"
    print("Self-test passed: 24-month range, bounded RSS URL, deduplication, and serialization verified.")
    return 0


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Събира исторически месечни заглавия за имотния пазар в България през Google News RSS."
    )
    parser.add_argument("--months", type=int, default=24, help="Брой месеци назад (по подразбиране: 24)")
    parser.add_argument("--per-month", type=int, default=15, help="Макс. заглавия на месец (по подразбиране: 15)")
    parser.add_argument("--history-dir", type=Path, default=DEFAULT_HISTORY_DIR, help="Директория за месечните файлове")
    parser.add_argument("--summary-file", type=Path, default=DEFAULT_SUMMARY_FILE, help="Общ файл със заглавия")
    parser.add_argument("--force", action="store_true", help="Презаписва кешираните минали месеци")
    parser.add_argument("--self-test", action="store_true", help="Офлайн тест без мрежови заявки")
    return parser.parse_args()


def main() -> int:
    """Entry point."""
    args = parse_args()
    if args.self_test:
        return run_self_test()

    summary = backfill_months(
        months=args.months,
        per_month=args.per_month,
        history_dir=args.history_dir,
        summary_file=args.summary_file,
        force=args.force,
    )
    total = sum(m["article_count"] for m in summary["months"])
    print(f"Готово: {total} заглавия за {len(summary['months'])} месеца в {args.summary_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
