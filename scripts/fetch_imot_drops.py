#!/usr/bin/env python3
"""Fetch daily Bulgaria & city price-drop counts from imot.bg."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from fetch_news import REQUEST_TIMEOUT, USER_AGENT  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

PROJECT_ROOT = SCRIPT_DIR.parent
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "imot_drops.json"
POLITE_DELAY_SECONDS = 0.5

IMOT_TARGETS: tuple[tuple[str, str, str], ...] = (
    ("bg", "България", "https://www.imot.bg/imoti-s-padashti-ceni"),
    ("sofia", "София", "https://www.imot.bg/imoti-s-padashti-ceni/grad-sofiya"),
    ("plovdiv", "Пловдив", "https://www.imot.bg/imoti-s-padashti-ceni/grad-plovdiv"),
    ("varna", "Варна", "https://www.imot.bg/imoti-s-padashti-ceni/grad-varna"),
    ("burgas", "Бургас", "https://www.imot.bg/imoti-s-padashti-ceni/grad-burgas"),
)

COUNT_RE = re.compile(r"(?:Днес има|На тази дата е имало)\s+(\d+)\s+имот[а]?\s+с\s+понижение", re.I)
PCT_RE = re.compile(r"(-\d+(?:\.\d+)?)%")
TIMESTAMP_LINE_RE = re.compile(r"^\d{2}\.\d{2}\.\d{4},\s*\d{2}:\d{2}$")
BG_MONTHS = {
    "януари": 1,
    "февруари": 2,
    "март": 3,
    "април": 4,
    "май": 5,
    "юни": 6,
    "юли": 7,
    "август": 8,
    "септември": 9,
    "октомври": 10,
    "ноември": 11,
    "декември": 12,
}
DATE_HEADER_RE = re.compile(
    r"(\d{1,2})\s+(януари|февруари|март|април|май|юни|юли|август|септември|октомври|ноември|декември)\s+(20\d{2})\s*г\.",
    re.I,
)


def get_bulgaria_now() -> datetime:
    """Return current timezone-aware datetime in Europe/Sofia (UTC+2 fallback)."""
    if ZoneInfo is not None:
        try:
            return datetime.now(ZoneInfo("Europe/Sofia"))
        except Exception:
            pass
    return datetime.now(timezone(timedelta(hours=2)))


def parse_bulgarian_date(text: str) -> str | None:
    """Extract `YYYY-MM-DD` from a Bulgarian header like `2 декември 2026 г.`."""
    match = DATE_HEADER_RE.search(text)
    if not match:
        return None
    day = int(match.group(1))
    month = BG_MONTHS.get(match.group(2).lower())
    year = int(match.group(3))
    if month is None:
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def parse_price_drop_page(html_text: str, extract_samples: bool = False) -> dict:
    """Parse date, count, avg/max % drop, and optional listing samples from imot.bg HTML."""
    soup = BeautifulSoup(html_text, "lxml")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    lines = [line.strip() for line in soup.get_text("\n").splitlines() if line.strip()]
    joined = " ".join(lines)

    page_date = parse_bulgarian_date(joined)
    count_match = COUNT_RE.search(joined)
    count = int(count_match.group(1)) if count_match else None

    pct_values = [float(val) for val in PCT_RE.findall(joined)]
    avg_drop_pct = round(sum(pct_values) / len(pct_values), 2) if pct_values else None
    max_drop_pct = round(min(pct_values), 2) if pct_values else None

    result: dict = {
        "page_date": page_date,
        "count": count,
        "avg_drop_pct": avg_drop_pct,
        "max_drop_pct": max_drop_pct,
        "sample_size": len(pct_values),
    }
    if extract_samples:
        result["samples"] = extract_listing_samples(lines, limit=6)
    return result


def extract_listing_samples(lines: list[str], limit: int = 6) -> list[dict]:
    """Extract top listing price-drop cards cleanly from normalized page lines."""
    samples: list[dict] = []
    idx = 0
    while idx < len(lines) and len(samples) < limit:
        if TIMESTAMP_LINE_RE.match(lines[idx]):
            window = lines[idx + 1 : idx + 10]
            pct = None
            arrow_idx = None
            for offset, item in enumerate(window):
                if item == "→" and arrow_idx is None:
                    arrow_idx = offset
                pct_m = PCT_RE.fullmatch(item)
                if pct_m:
                    pct = float(pct_m.group(1))
                    break
            if len(window) >= 4 and arrow_idx is not None and arrow_idx >= 2 and arrow_idx + 1 < len(window):
                title = window[0]
                old_price = window[arrow_idx - 1]
                new_price = window[arrow_idx + 1]
                if title and old_price and new_price:
                    samples.append(
                        {
                            "title": title,
                            "old_price": old_price,
                            "new_price": new_price,
                            "drop_pct": pct,
                        }
                    )
        idx += 1
    return samples


def collect_imot_drops(now: datetime | None = None) -> dict | None:
    """Fetch Bulgaria and major-city price-drop counts from imot.bg."""
    current = now or get_bulgaria_now()
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "bg,en;q=0.8"})

    snapshot: dict = {
        "date": current.strftime("%Y-%m-%d"),
        "fetched_at": current.isoformat(),
    }

    for idx, (key, label, url) in enumerate(IMOT_TARGETS):
        if idx > 0:
            time.sleep(POLITE_DELAY_SECONDS)
        try:
            resp = session.get(url, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            resp.encoding = "windows-1251"
            parsed = parse_price_drop_page(resp.text, extract_samples=(key == "bg"))
            if parsed["count"] is None:
                print(f"[WARN] imot.bg ({label}): не е намерен брояч на страницата", file=sys.stderr)
                if key == "bg":
                    return None
                continue
            snapshot[key] = {
                "count": parsed["count"],
                "avg_drop_pct": parsed["avg_drop_pct"],
                "max_drop_pct": parsed["max_drop_pct"],
            }
            if key == "bg":
                if parsed.get("page_date"):
                    snapshot["date"] = parsed["page_date"]
                snapshot["latest_samples"] = parsed.get("samples", [])
            print(
                f"[OK] imot.bg {label}: {parsed['count']} имота "
                f"(ср. {parsed['avg_drop_pct']}%)"
            )
        except requests.RequestException as exc:
            print(f"[WARN] imot.bg ({label}): грешка ({exc})", file=sys.stderr)
            if key == "bg":
                return None

    return snapshot


def upsert_imot_history(output_path: Path, snapshot: dict | None) -> dict:
    """Upsert today's snapshot into data/imot_drops.json without losing past days."""
    if output_path.exists():
        payload = json.loads(output_path.read_text(encoding="utf-8"))
    else:
        payload = {
            "source": "imot.bg/imoti-s-padashti-ceni",
            "updated_at": None,
            "latest_samples": [],
            "history": [],
        }

    if snapshot is None:
        return payload

    samples = snapshot.get("latest_samples", [])
    history_entry = {
        k: v
        for k, v in snapshot.items()
        if k != "latest_samples"
    }

    history: list[dict] = payload.get("history", [])
    replaced = False
    for idx, existing in enumerate(history):
        if existing.get("date") == history_entry["date"]:
            history[idx] = history_entry
            replaced = True
            break
    if not replaced:
        history.append(history_entry)

    history.sort(key=lambda entry: entry.get("date", ""))
    payload["source"] = "imot.bg/imoti-s-padashti-ceni"
    payload["updated_at"] = snapshot["fetched_at"]
    if samples:
        payload["latest_samples"] = samples
    payload["history"] = history

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return payload


def run_self_test() -> int:
    """Offline smoke test for imot.bg HTML parsing and history upsert."""
    sample_html = """<!DOCTYPE html>
    <html><head><meta charset="windows-1251"></head><body>
      <div>2 декември 2026 г.</div>
      <div>На тази дата е имало <strong>398</strong> имота с понижение в цената:</div>
      <div>02.12.2026, 23:29</div>
      <div>2-СТАЕН, град София, Павлово</div>
      <div>175000 €</div>
      <div>→</div>
      <div>170000 €</div>
      <div>История на цената</div>
      <div>-2.85%</div>
      <div>02.12.2026, 22:10</div>
      <div>3-СТАЕН, град Пловдив, Център</div>
      <div>200000 €</div>
      <div>→</div>
      <div>184000 €</div>
      <div>-8.00%</div>
    </body></html>
    """
    parsed = parse_price_drop_page(sample_html, extract_samples=True)
    assert parsed["page_date"] == "2026-12-02", f"Expected page_date 2026-12-02, got {parsed['page_date']}"
    assert parsed["count"] == 398, f"Expected count 398, got {parsed['count']}"
    assert parsed["avg_drop_pct"] == -5.43 or parsed["avg_drop_pct"] == -5.42, (
        f"Unexpected avg_drop_pct: {parsed['avg_drop_pct']}"
    )
    assert parsed["max_drop_pct"] == -8.0, f"Unexpected max_drop_pct: {parsed['max_drop_pct']}"
    assert len(parsed["samples"]) == 2, f"Expected 2 samples, got {len(parsed['samples'])}"
    assert parsed["samples"][0]["title"] == "2-СТАЕН, град София, Павлово"
    assert parsed["samples"][0]["drop_pct"] == -2.85

    with tempfile.TemporaryDirectory() as tmpdir:
        out_file = Path(tmpdir) / "imot_drops.json"
        snap1 = {
            "date": "2026-12-01",
            "fetched_at": "2026-12-01T22:30:00+02:00",
            "bg": {"count": 380, "avg_drop_pct": -5.1, "max_drop_pct": -15.0},
            "sofia": {"count": 135, "avg_drop_pct": -4.6, "max_drop_pct": -12.0},
            "latest_samples": parsed["samples"],
        }
        snap2 = {
            "date": "2026-12-02",
            "fetched_at": "2026-12-02T22:30:00+02:00",
            "bg": {"count": 398, "avg_drop_pct": -5.42, "max_drop_pct": -8.0},
            "sofia": {"count": 141, "avg_drop_pct": -4.78, "max_drop_pct": -10.0},
            "latest_samples": parsed["samples"],
        }
        upsert_imot_history(out_file, snap1)
        data = upsert_imot_history(out_file, snap2)
        assert len(data["history"]) == 2
        assert data["history"][1]["bg"]["count"] == 398

    print("Self-test passed: imot.bg parsing, sample extraction, and history upsert verified.")
    return 0


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Събира броя имоти с падащи цени от imot.bg и ги записва в data/imot_drops.json."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"Изходен JSON файл (по подразбиране: {DEFAULT_OUTPUT})",
    )
    parser.add_argument("--self-test", action="store_true", help="Офлайн тест с примерен HTML")
    return parser.parse_args()


def main() -> int:
    """Entry point."""
    args = parse_args()
    if args.self_test:
        return run_self_test()

    snapshot = collect_imot_drops()
    if snapshot is None:
        print("[WARN] Неуспешно извличане от imot.bg; запазваме съществуващата история.", file=sys.stderr)
        return 1

    payload = upsert_imot_history(args.output, snapshot)
    print(f"Записана снимка за {snapshot['date']} (общо {len(payload['history'])} дни) в {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
