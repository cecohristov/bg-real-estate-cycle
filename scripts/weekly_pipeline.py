#!/usr/bin/env python3
"""Zero-API-key weekly pipeline: fetch BG news + social, score Minsky index, rebuild charts & website."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from build_chart import build_charts  # noqa: E402
from fetch_imot_drops import (  # noqa: E402
    DEFAULT_OUTPUT as DEFAULT_IMOT_DROPS,
    collect_imot_drops,
    upsert_imot_history,
)
from fetch_news import build_default_feeds, collect_news, is_bulgaria_focused  # noqa: E402
from fetch_social import build_weekly_payload, collect_social_posts  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

PROJECT_ROOT = SCRIPT_DIR.parent
DEFAULT_LATEST_NEWS = PROJECT_ROOT / "data" / "latest_news.json"
DEFAULT_LATEST_SOCIAL = PROJECT_ROOT / "data" / "latest_social.json"
DEFAULT_INDEX_HISTORY = PROJECT_ROOT / "data" / "index_history.json"
DEFAULT_HTML_OUTPUT = PROJECT_ROOT / "reports" / "index_chart.html"
DEFAULT_DOCS_OUTPUT = PROJECT_ROOT / "docs" / "index.html"
DEFAULT_MD_OUTPUT = PROJECT_ROOT / "reports" / "history_index.md"
DEFAULT_NOJEKYLL = PROJECT_ROOT / "docs" / ".nojekyll"

# Ordered from most specific / higher-stage phrases to shorter substrings;
# matched phrases are masked out so compound phrases are not double-counted.
SIGNAL_RULES: tuple[tuple[str, float, float, str], ...] = (
    # Panic / correction (4.6 - 4.9)
    ("балонът се спука", 4.9, 1.5, "сигнали за спукване на балона"),
    ("рязък спад на цените", 4.8, 1.5, "рязък спад на цените"),
    ("масови разпродажби", 4.8, 1.4, "масови разпродажби"),
    ("необслужвани кредити", 4.7, 1.3, "ръст на необслужваните кредити"),
    ("големи отстъпки", 4.6, 1.2, "големи ценови отстъпки"),
    ("спукване", 4.7, 1.3, "дискусии за спукване"),
    ("паника", 4.8, 1.3, "пазарна паника"),
    ("срив", 4.7, 1.3, "срив на активността"),
    # Peak / stagnation (4.0 - 4.4)
    ("край на еуфорията", 4.2, 1.4, "край на еуфорията"),
    ("предлагането изпреварва", 4.2, 1.3, "предлагането изпреварва търсенето"),
    ("коригират цените", 4.3, 1.3, "корекция на офертните цени"),
    ("спад на сделките", 4.2, 1.3, "спад в броя сделки"),
    ("по-малко сделки", 4.1, 1.2, "по-малко сключени сделки"),
    ("повече огледи", 4.1, 1.1, "удължено време за продажба"),
    ("прегряване", 4.1, 1.2, "предупреждения за прегряване"),
    ("охлаждане", 4.1, 1.2, "охлаждане на пазара"),
    ("надценени", 4.1, 1.1, "застой при надценените имоти"),
    ("регулация", 4.1, 1.0, "регулаторен натиск"),
    ("отстъпки", 4.3, 1.2, "договаряне с отстъпки"),
    ("отстъпка", 4.2, 1.1, "продажби с отстъпка"),
    ("наемателите", 4.1, 1.0, "натиск на наемния пазар"),
    ("забавя", 4.0, 1.0, "забавяне на темпа"),
    ("плато", 4.0, 1.1, "навлизане в ценово плато"),
    ("застой", 4.2, 1.1, "пазарен застой"),
    ("ддс", 4.1, 1.0, "данъчни промени (ДДС)"),
    ("спад", 4.2, 0.9, "спад в показателите"),
    # Euphoria (3.3 - 3.7)
    ("чупи рекорди", 3.6, 1.3, "рекордни нива"),
    ("двуцифрен ръст", 3.5, 1.2, "двуцифрен ценови ръст"),
    ("10 000 евро", 3.7, 1.2, "екстремни ценови прагове"),
    ("3000 евро", 3.6, 1.1, "високи цени на кв. м"),
    ("рекорден", 3.5, 1.1, "рекорден пазар"),
    ("еуфория", 3.6, 1.2, "еуфорични очаквания"),
    ("рекорд", 3.5, 1.0, "ценови рекорди"),
    ("скок", 3.4, 1.0, "ценови скок"),
    ("бум", 3.4, 1.0, "имотен бум"),
    ("лукс", 3.4, 0.9, "фокус върху лукса"),
    # Boom / expansion (2.5 - 3.0)
    ("инвестиционен интерес", 2.8, 1.0, "засилен инвестиционен интерес"),
    ("ръст на сделките", 2.7, 1.1, "ръст на сделките"),
    ("евтини ипотеки", 2.8, 1.1, "евтино ипотечно кредитиране"),
    ("повече сделки", 2.7, 1.0, "активен обем сделки"),
    ("силно търсене", 2.8, 1.0, "силно търсене"),
    ("ниски лихви", 2.7, 1.0, "ниски лихви"),
)


def phase_for_score(score: float) -> str:
    """Map numeric Minsky score (1.0 - 5.0) to a Bulgarian stage label."""
    if score < 2.0:
        return "Етап 1 — Изместване / Ранен импулс"
    if score < 3.0:
        return "Етап 2 — Бум / Кредитно разширяване"
    if score < 3.7:
        return "Етап 3 — Еуфория"
    if score < 4.4:
        return "Етап 4 — Връх / Стагнация"
    return "Етап 4–5 — Предкорекция / Натиск за спад"


def score_texts(
    items: list[dict],
    prev_score: float | None = None,
) -> tuple[float | None, str, str]:
    """Compute a deterministic Minsky score (1.0–5.0), phase, and summary from items."""
    if not items:
        return None, "Няма данни", "Няма достатъчно актуални записи за автоматична оценка."

    weighted_sum = 0.0
    total_weight = 0.0
    theme_counts: dict[str, int] = {}

    for item in items:
        raw_text = f"{item.get('title') or ''} {item.get('text') or ''}".lower()
        masked = raw_text
        for phrase, target_score, weight, label in SIGNAL_RULES:
            if phrase in masked:
                weighted_sum += target_score * weight
                total_weight += weight
                theme_counts[label] = theme_counts.get(label, 0) + 1
                masked = masked.replace(phrase, " " * len(phrase))

    if total_weight == 0.0:
        raw_score = prev_score if prev_score is not None else 3.5
    else:
        raw_score = weighted_sum / total_weight

    if prev_score is not None and total_weight > 0.0:
        blended = 0.7 * raw_score + 0.3 * prev_score
    else:
        blended = raw_score

    final_score = round(min(5.0, max(1.0, blended)), 1)
    phase = phase_for_score(final_score)

    if theme_counts:
        top_themes = sorted(theme_counts.items(), key=lambda kv: kv[1], reverse=True)[:3]
        themes_text = ", ".join(name for name, _ in top_themes)
        summary = f"Автоматичен индекс по водещи сигнали: {themes_text}."
    else:
        summary = "Неутрален поток без ясно изразени крайни сигнали по Мински."

    return final_score, phase, summary


def update_index_history(
    index_path: Path,
    month_label: str,
    bg_news: list[dict],
    social_posts: list[dict],
    now: datetime,
) -> dict:
    """Upsert the current month's automated Minsky scores into data/index_history.json."""
    if index_path.exists():
        history = json.loads(index_path.read_text(encoding="utf-8"))
    else:
        history = {
            "generated_at": now.isoformat(),
            "methodology": "Модел на Хаймън Мински (1.0–5.0) + брокерски червени флагове (само България)",
            "months": [],
        }

    months: list[dict] = history.get("months", [])
    previous_media_scores = [
        float(m["media_index"])
        for m in months
        if m.get("month") != month_label and m.get("media_index") is not None
    ]
    previous_social_scores = [
        float(m["social_index"])
        for m in months
        if m.get("month") != month_label and m.get("social_index") is not None
    ]

    prev_media = previous_media_scores[-1] if previous_media_scores else None
    prev_social = previous_social_scores[-1] if previous_social_scores else None

    media_score, media_phase, media_summary = score_texts(bg_news, prev_score=prev_media)
    social_score, _, _ = score_texts(social_posts, prev_score=prev_social)

    if media_score is None and prev_media is not None:
        media_score = prev_media
        media_phase = phase_for_score(media_score)

    top_headline = bg_news[0].get("title") if bg_news else None
    social_highlight = (
        f"{social_posts[0].get('source', 'Форум')}: {social_posts[0].get('title', '')}"
        if social_posts
        else None
    )

    entry = {
        "month": month_label,
        "media_index": media_score,
        "social_index": social_score,
        "phase": media_phase,
        "media_count": len(bg_news),
        "social_count": len(social_posts),
        "summary": media_summary,
        "top_headline": top_headline,
        "social_highlight": social_highlight,
    }

    replaced = False
    for idx, existing in enumerate(months):
        if existing.get("month") == month_label:
            months[idx] = entry
            replaced = True
            break
    if not replaced:
        months.append(entry)

    months.sort(key=lambda m: m.get("month", ""))
    history["generated_at"] = now.isoformat()
    history["months"] = months

    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(
        json.dumps(history, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return history


def ensure_nojekyll(path: Path) -> None:
    """Create empty .nojekyll file for GitHub Pages."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text("", encoding="utf-8")


def run_pipeline(
    days: int = 7,
    limit: int = 15,
    offline: bool = False,
    rebuild_only: bool = False,
    imot_only: bool = False,
) -> int:
    """Run the full weekly fetch, imot.bg snapshot, score, and website-generation pipeline."""
    now = datetime.now(timezone.utc)
    month_label = now.strftime("%Y-%m")

    if imot_only:
        try:
            snapshot = collect_imot_drops()
            if snapshot is not None:
                upsert_imot_history(DEFAULT_IMOT_DROPS, snapshot)
        except Exception as exc:  # pragma: no cover - defensive guard
            print(f"[WARN] imot.bg snapshot skipped: {exc}", file=sys.stderr)
    elif not rebuild_only:
        if not offline:
            news_payload = collect_news(build_default_feeds(), days=days, limit=limit, now=now)
            DEFAULT_LATEST_NEWS.parent.mkdir(parents=True, exist_ok=True)
            DEFAULT_LATEST_NEWS.write_text(
                json.dumps(news_payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

            posts, sources_status = collect_social_posts("weekly", now=now)
            social_payload = build_weekly_payload(posts, sources_status, days=max(days, 14), now=now)
            DEFAULT_LATEST_SOCIAL.parent.mkdir(parents=True, exist_ok=True)
            DEFAULT_LATEST_SOCIAL.write_text(
                json.dumps(social_payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

            try:
                snapshot = collect_imot_drops()
                if snapshot is not None:
                    upsert_imot_history(DEFAULT_IMOT_DROPS, snapshot)
            except Exception as exc:  # pragma: no cover - defensive guard
                print(f"[WARN] imot.bg snapshot skipped: {exc}", file=sys.stderr)
        else:
            news_payload = (
                json.loads(DEFAULT_LATEST_NEWS.read_text(encoding="utf-8"))
                if DEFAULT_LATEST_NEWS.exists()
                else {"articles": []}
            )
            social_payload = (
                json.loads(DEFAULT_LATEST_SOCIAL.read_text(encoding="utf-8"))
                if DEFAULT_LATEST_SOCIAL.exists()
                else {"posts": []}
            )

        bg_news = [
            a for a in news_payload.get("articles", [])
            if is_bulgaria_focused(str(a.get("title") or ""), str(a.get("text") or ""))
        ]
        social_posts = social_payload.get("posts", [])
        update_index_history(DEFAULT_INDEX_HISTORY, month_label, bg_news, social_posts, now)

    ensure_nojekyll(DEFAULT_NOJEKYLL)
    build_charts(
        DEFAULT_INDEX_HISTORY,
        DEFAULT_HTML_OUTPUT,
        DEFAULT_MD_OUTPUT,
        docs_output=DEFAULT_DOCS_OUTPUT,
        latest_news_path=DEFAULT_LATEST_NEWS,
        imot_drops_path=DEFAULT_IMOT_DROPS,
    )
    print(
        f"Готово: обновени {DEFAULT_DOCS_OUTPUT}, {DEFAULT_HTML_OUTPUT} и {DEFAULT_MD_OUTPUT}"
    )
    return 0


def run_self_test() -> int:
    """Offline unit test verifying deterministic scoring and chart generation."""
    euphoria_items = [
        {"title": "Имотният пазар чупи рекорди с двуцифрен ръст в София"},
        {"title": "Еуфория и бум при новите жилища за 3000 евро на квадрат"},
    ]
    stagnation_items = [
        {"title": "Край на еуфорията: охлаждане и 18% спад на сделките в България"},
        {"title": "Надценените имоти са в застой, продавачите дават отстъпки"},
    ]
    panic_items = [
        {"title": "Срив на сделките и паника: балонът се спука след масови разпродажби"},
        {"title": "Рязък спад на цените и големи отстъпки при имотите в София"},
    ]

    euph_score, _, _ = score_texts(euphoria_items)
    stag_score, _, _ = score_texts(stagnation_items)
    panic_score, _, _ = score_texts(panic_items)

    assert euph_score is not None and 3.0 <= euph_score <= 3.8, f"Unexpected euphoria score: {euph_score}"
    assert stag_score is not None and 3.9 <= stag_score <= 4.5, f"Unexpected stagnation score: {stag_score}"
    assert panic_score is not None and panic_score >= 4.4, f"Unexpected panic score: {panic_score}"

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        index_path = tmp / "index_history.json"
        news_path = tmp / "latest_news.json"
        html_path = tmp / "reports" / "index_chart.html"
        docs_path = tmp / "docs" / "index.html"
        md_path = tmp / "reports" / "history_index.md"

        news_path.write_text(
            json.dumps({"articles": stagnation_items}, ensure_ascii=False),
            encoding="utf-8",
        )
        now = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
        update_index_history(index_path, "2026-12", stagnation_items, [], now)
        build_charts(
            index_path,
            html_path,
            md_path,
            docs_output=docs_path,
            latest_news_path=news_path,
        )
        assert docs_path.exists() and "<svg id=\"cycleChart\"" in docs_path.read_text(encoding="utf-8")
        assert md_path.exists() and "xychart-beta" in md_path.read_text(encoding="utf-8")

    print(
        f"Self-test passed: euphoria={euph_score}, stagnation={stag_score}, panic={panic_score}, charts built."
    )
    return 0


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Седмичен пайплайн без API ключ: новини + социални мрежи + индекс на Мински + сайт."
    )
    parser.add_argument("--days", type=int, default=7, help="Прозорец в дни назад (по подразбиране: 7)")
    parser.add_argument("--limit", type=int, default=15, help="Макс. брой новини (по подразбиране: 15)")
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Използва наличните data/*.json файлове без интернет заявки и преизчислява текущия месец",
    )
    parser.add_argument(
        "--rebuild-only",
        action="store_true",
        help="Само регенерира HTML и Markdown графиките от текущия data/index_history.json",
    )
    parser.add_argument(
        "--imot-only",
        action="store_true",
        help="Обновява само ежедневния пулс от imot.bg и регенерира сайта",
    )
    parser.add_argument("--self-test", action="store_true", help="Офлайн тест на формулата и графиките")
    return parser.parse_args()


def main() -> int:
    """Entry point."""
    args = parse_args()
    if args.self_test:
        return run_self_test()
    return run_pipeline(
        days=args.days,
        limit=args.limit,
        offline=args.offline,
        rebuild_only=args.rebuild_only,
        imot_only=args.imot_only,
    )


if __name__ == "__main__":
    raise SystemExit(main())
