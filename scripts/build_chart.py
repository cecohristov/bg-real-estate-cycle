#!/usr/bin/env python3
"""Build interactive HTML and Markdown/Mermaid charts from data/index_history.json."""

from __future__ import annotations

import argparse
import html
import json
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from fetch_news import is_bulgaria_focused  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

PROJECT_ROOT = SCRIPT_DIR.parent
DEFAULT_INPUT = PROJECT_ROOT / "data" / "index_history.json"
DEFAULT_LATEST_NEWS = PROJECT_ROOT / "data" / "latest_news.json"
DEFAULT_IMOT_DROPS = PROJECT_ROOT / "data" / "imot_drops.json"
DEFAULT_HTML_OUTPUT = PROJECT_ROOT / "reports" / "index_chart.html"
DEFAULT_DOCS_OUTPUT = PROJECT_ROOT / "docs" / "index.html"
DEFAULT_MD_OUTPUT = PROJECT_ROOT / "reports" / "history_index.md"


def short_month_label(month_str: str) -> str:
    """Format `YYYY-MM` as compact `YY-MM` for tight x-axes."""
    parts = month_str.split("-")
    if len(parts) == 2 and len(parts[0]) == 4:
        return f"{parts[0][2:]}-{parts[1]}"
    return month_str


def sanitize_cell(text: str) -> str:
    """Escape pipe characters and newlines for clean Markdown table cells."""
    return " ".join((text or "").replace("|", "/").split())


def format_index_val(value: float | int | None) -> str:
    """Format an optional index value cleanly."""
    if value is None:
        return "—"
    return f"{float(value):.1f}"


def compute_kpis(months: list[dict]) -> dict:
    """Compute summary KPI values across the monthly series."""
    media_vals = [float(m["media_index"]) for m in months if m.get("media_index") is not None]
    social_vals = [float(m["social_index"]) for m in months if m.get("social_index") is not None]
    latest = months[-1] if months else {}
    latest_media = latest.get("media_index")
    prev_3m_media = months[-4].get("media_index") if len(months) >= 4 else None

    delta_3m: float | None = None
    if latest_media is not None and prev_3m_media is not None:
        delta_3m = round(float(latest_media) - float(prev_3m_media), 2)

    return {
        "latest_month": latest.get("month", "—"),
        "latest_media": latest_media,
        "latest_social": latest.get("social_index"),
        "latest_phase": latest.get("phase", "—"),
        "min_media": min(media_vals) if media_vals else None,
        "max_media": max(media_vals) if media_vals else None,
        "delta_3m": delta_3m,
        "total_media_articles": sum(int(m.get("media_count") or 0) for m in months),
        "total_social_posts": sum(int(m.get("social_count") or 0) for m in months),
        "social_months_covered": len(social_vals),
    }


def render_mermaid_chart(months: list[dict]) -> str:
    """Generate a validated Mermaid xychart-beta block for the monthly index."""
    valid_months = [m for m in months if m.get("media_index") is not None]
    if not valid_months:
        return "_Няма достатъчно данни за графика._"

    x_labels = [f'"{short_month_label(m["month"])}"' for m in valid_months]
    media_series = [f"{float(m['media_index']):.1f}" for m in valid_months]

    assert len(x_labels) == len(media_series), "Mermaid x-axis and media series length mismatch"

    lines = [
        "```mermaid",
        "xychart-beta",
        '    title "Индекс на имотния цикъл (модел на Мински 1.0 - 5.0)"',
        f"    x-axis [{', '.join(x_labels)}]",
        '    y-axis "Индекс (Мински)" 1 --> 5',
        f"    line [{', '.join(media_series)}]",
    ]

    all_social_present = all(m.get("social_index") is not None for m in valid_months)
    if all_social_present:
        social_series = [f"{float(m['social_index']):.1f}" for m in valid_months]
        assert len(x_labels) == len(social_series), "Mermaid social series length mismatch"
        lines.append(f"    line [{', '.join(social_series)}]")

    lines.append("```")
    return "\n".join(lines)


def render_imot_markdown_section(imot_drops: dict | None) -> str:
    """Build a compact Markdown summary table for the latest imot.bg price-drop snapshot."""
    history = (imot_drops or {}).get("history") or []
    if not history:
        return ""
    latest = history[-1]
    bg = latest.get("bg") or {}
    avg_pct = f"{bg['avg_drop_pct']:.2f}%" if bg.get("avg_drop_pct") is not None else "—"
    return "\n".join(
        [
            "## Imot.bg — Имоти с падащи цени",
            "",
            "| Дата | България (общо) | Ср. намаление | София | Пловдив | Варна | Бургас |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
            f"| {latest.get('date', '—')} | {bg.get('count', '—')} | {avg_pct} | "
            f"{(latest.get('sofia') or {}).get('count', '—')} | "
            f"{(latest.get('plovdiv') or {}).get('count', '—')} | "
            f"{(latest.get('varna') or {}).get('count', '—')} | "
            f"{(latest.get('burgas') or {}).get('count', '—')} |",
            "",
        ]
    )


def build_markdown_report(data: dict, imot_drops: dict | None = None) -> str:
    """Build the Markdown report containing executive summary, Mermaid chart, and table."""
    months: list[dict] = data.get("months", [])
    kpis = compute_kpis(months)
    all_social_present = bool(months) and all(m.get("social_index") is not None for m in months)

    delta_str = "—"
    if kpis["delta_3m"] is not None:
        sign = "+" if kpis["delta_3m"] > 0 else ""
        delta_str = f"{sign}{kpis['delta_3m']:.1f}"

    range_str = (
        f"{kpis['min_media']:.1f} – {kpis['max_media']:.1f}"
        if kpis["min_media"] is not None and kpis["max_media"] is not None
        else "—"
    )

    chart_note = (
        "Синята линия показва **медийния/брокерския индекс**, а втората линия — **социалния индекс (Reddit)**."
        if all_social_present
        else (
            "Линията показва **медийния/брокерския индекс** по месеци "
            f"(социалният индекс е наличен за {kpis['social_months_covered']} от {len(months)} месеца "
            "и се визуализира директно в интерактивната графика `reports/index_chart.html` и в таблицата по-долу)."
        )
    )

    table_rows = [
        "| Месец | Медиен индекс | Социален индекс | Фаза (Мински) | Статии / Постове | Водещ сигнал |",
        "| :--- | :---: | :---: | :--- | :---: | :--- |",
    ]
    for m in months:
        signal = sanitize_cell(m.get("summary") or m.get("top_headline") or "—")
        counts = f"{int(m.get('media_count') or 0)} / {int(m.get('social_count') or 0)}"
        table_rows.append(
            f"| {m['month']} | {format_index_val(m.get('media_index'))} | "
            f"{format_index_val(m.get('social_index'))} | {sanitize_cell(m.get('phase', '—'))} | "
            f"{counts} | {signal} |"
        )

    sections = [
        "# Исторически индекс на имотния цикъл (България)",
        "",
        f"> **Генериран на:** {data.get('generated_at', '—')} | "
        f"**Анализирани месеца:** {len(months)} | "
        f"**Общо новини / постове:** {kpis['total_media_articles']} / {kpis['total_social_posts']}",
        "",
        "## Ключови показатели",
        "",
        f"- **Последен месец ({kpis['latest_month']}):** Медиен индекс **{format_index_val(kpis['latest_media'])} / 5.0**, "
        f"Социален индекс **{format_index_val(kpis['latest_social'])} / 5.0** ({kpis['latest_phase']})",
        f"- **Диапазон за периода:** **{range_str}** (скала 1.0 – 5.0 по Хаймън Мински)",
        f"- **3-месечна промяна (Delta):** **{delta_str}**",
        "- **Интерактивна версия с hover детайли:** `reports/index_chart.html`",
        "",
        "## Графика на цикъла (Mermaid)",
        "",
        chart_note,
        "",
        render_mermaid_chart(months),
        "",
        "## Месечна динамика и дивергенция (Медии vs. Социални мрежи)",
        "",
        "\n".join(table_rows),
        "",
    ]
    imot_md = render_imot_markdown_section(imot_drops)
    if imot_md:
        sections.append(imot_md)
    return "\n".join(sections)


def render_latest_news_section(latest_news: list[dict] | None) -> str:
    """Render an HTML card for the latest Bulgarian real-estate articles."""
    if not latest_news:
        return ""

    items_html: list[str] = []
    for article in latest_news[:12]:
        title = html.escape(str(article.get("title") or "Без заглавие"))
        source = html.escape(str(article.get("source") or "Неизвестен източник"))
        pub_raw = str(article.get("published") or "")[:10]
        pub = html.escape(pub_raw) if pub_raw else "—"
        url = str(article.get("url") or "").strip()
        if url.startswith(("https://", "http://")):
            title_node = f'<a href="{html.escape(url)}" target="_blank" rel="noopener noreferrer">{title}</a>'
        else:
            title_node = title
        items_html.append(
            f'<li><div class="news-title">{title_node}</div>'
            f'<div class="news-meta">{source} • {pub}</div></li>'
        )

    return f"""
    <section class="card">
      <div class="table-controls">
        <strong>Последни български новини тази седмица</strong>
        <span class="meta-pill">Автоматично извлечени чрез RSS</span>
      </div>
      <ul class="news-list">
        {"".join(items_html)}
      </ul>
    </section>"""


def render_imot_section(imot_drops: dict | None) -> str:
    """Render the imot.bg daily price-drop pulse card with stats, SVG chart container, and samples."""
    history = (imot_drops or {}).get("history") or []
    if not history:
        return ""

    latest = history[-1]
    bg = latest.get("bg") or {}
    sofia = latest.get("sofia") or {}
    plovdiv = latest.get("plovdiv") or {}
    varna = latest.get("varna") or {}
    burgas = latest.get("burgas") or {}

    def fmt_city(city: dict) -> str:
        cnt = city.get("count")
        avg = city.get("avg_drop_pct")
        cnt_str = str(cnt) if cnt is not None else "—"
        avg_str = f" ({avg:.2f}%)" if avg is not None else ""
        return html.escape(f"{cnt_str}{avg_str}")

    samples_html = ""
    samples = (imot_drops or {}).get("latest_samples") or []
    if samples:
        cards = []
        for s in samples[:6]:
            title = html.escape(str(s.get("title") or ""))
            old_p = html.escape(str(s.get("old_price") or ""))
            new_p = html.escape(str(s.get("new_price") or ""))
            pct = s.get("drop_pct")
            pct_str = f"{pct:.2f}%" if pct is not None else ""
            cards.append(
                f'<li><div class="news-title">{title}</div>'
                f'<div class="news-meta">{old_p} → <strong>{new_p}</strong> '
                f'<span class="drop-pct">{html.escape(pct_str)}</span></div></li>'
            )
        samples_html = f'<ul class="news-list" style="margin-top:12px;">{"".join(cards)}</ul>'

    chart_hint = (
        "Ежедневен тренд (България и София)"
        if len(history) >= 2
        else "Разпределение по градове днес (ежедневният тренд се трупа всяка вечер в 20:30 UTC)"
    )

    return f"""
    <section class="card">
      <div class="table-controls">
        <div>
          <strong>Imot.bg — Имоти с падащи цени (ежедневен пулс)</strong>
          <div class="meta-pill">{html.escape(chart_hint)} • Последна снимка: {html.escape(str(latest.get("date", "—")))}</div>
        </div>
        <a class="btn" style="text-decoration:none;" href="https://www.imot.bg/imoti-s-padashti-ceni" target="_blank" rel="noopener noreferrer">Виж в imot.bg</a>
      </div>
      <div class="imot-stats">
        <div class="imot-stat"><span class="imot-lbl">България днес</span><strong>{fmt_city(bg)}</strong></div>
        <div class="imot-stat"><span class="imot-lbl">София</span><strong>{fmt_city(sofia)}</strong></div>
        <div class="imot-stat"><span class="imot-lbl">Пловдив</span><strong>{fmt_city(plovdiv)}</strong></div>
        <div class="imot-stat"><span class="imot-lbl">Варна</span><strong>{fmt_city(varna)}</strong></div>
        <div class="imot-stat"><span class="imot-lbl">Бургас</span><strong>{fmt_city(burgas)}</strong></div>
      </div>
      <div class="chart-wrap" id="imotWrap">
        <svg id="imotChart" viewBox="0 0 1040 240" aria-label="Imot.bg имоти с падащи цени"></svg>
      </div>
      {samples_html}
    </section>"""


def build_html_dashboard(
    data: dict,
    latest_news: list[dict] | None = None,
    imot_drops: dict | None = None,
) -> str:
    """Build a self-contained, zero-CDN interactive HTML dashboard with inline SVG chart."""
    months: list[dict] = data.get("months", [])
    kpis = compute_kpis(months)

    # Embed safely in <script> by escaping '</' to prevent premature closing.
    safe_json = json.dumps(months, ensure_ascii=False).replace("</", "<\\/")
    imot_history = (imot_drops or {}).get("history") or []
    safe_imot_json = json.dumps(imot_history, ensure_ascii=False).replace("</", "<\\/")
    imot_section_html = render_imot_section(imot_drops)

    delta_str = "—"
    if kpis["delta_3m"] is not None:
        sign = "+" if kpis["delta_3m"] > 0 else ""
        delta_str = f"{sign}{kpis['delta_3m']:.1f}"

    range_str = (
        f"{kpis['min_media']:.1f} – {kpis['max_media']:.1f}"
        if kpis["min_media"] is not None and kpis["max_media"] is not None
        else "—"
    )

    generated_at = html.escape(str(data.get("generated_at", "—")))
    latest_phase = html.escape(str(kpis["latest_phase"]))
    latest_month = html.escape(str(kpis["latest_month"]))
    latest_news_html = render_latest_news_section(latest_news)

    return f"""<!DOCTYPE html>
<html lang="bg">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Индекс на имотния цикъл (България) — Модел на Мински</title>
  <style>
    :root {{
      --bg: #0f172a;
      --panel: #1e293b;
      --panel-alt: #263348;
      --border: #334155;
      --text: #e2e8f0;
      --muted: #94a3b8;
      --media: #38bdf8;
      --social: #f59e0b;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
      padding: 24px;
    }}
    .container {{ max-width: 1200px; margin: 0 auto; }}
    header {{ margin-bottom: 20px; }}
    h1 {{ margin: 0 0 6px; font-size: 1.65rem; font-weight: 700; }}
    .subtitle {{ color: var(--muted); font-size: 0.92rem; }}
    .kpis {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
      gap: 14px;
      margin-bottom: 20px;
    }}
    .kpi {{
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 14px 16px;
    }}
    .kpi-label {{ color: var(--muted); font-size: 0.8rem; text-transform: uppercase; letter-spacing: 0.04em; }}
    .kpi-value {{ font-size: 1.5rem; font-weight: 700; margin-top: 4px; }}
    .kpi-sub {{ color: var(--muted); font-size: 0.82rem; margin-top: 2px; }}
    .card {{
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 18px;
      margin-bottom: 20px;
      position: relative;
    }}
    .legend {{
      display: flex;
      flex-wrap: wrap;
      gap: 16px;
      align-items: center;
      margin-bottom: 12px;
      font-size: 0.88rem;
    }}
    .legend-item {{ display: inline-flex; align-items: center; gap: 7px; }}
    .swatch {{ width: 14px; height: 4px; border-radius: 2px; display: inline-block; }}
    .band-chip {{ padding: 2px 8px; border-radius: 999px; font-size: 0.78rem; border: 1px solid var(--border); }}
    .chart-wrap {{ position: relative; width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; }}
    .table-wrap {{ width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; }}
    svg {{ width: 100%; height: auto; display: block; }}
    #cycleChart {{ min-width: 680px; }}
    #imotChart {{ min-width: 520px; }}
    .mobile-hint {{ display: none; color: var(--muted); font-size: 0.78rem; margin-top: 6px; }}
    @media (max-width: 640px) {{
      body {{ padding: 12px; }}
      .card {{ padding: 14px; }}
      .mobile-hint {{ display: block; }}
    }}
    .tooltip {{
      position: fixed;
      pointer-events: none;
      background: #0b1120;
      border: 1px solid #475569;
      border-radius: 8px;
      padding: 10px 12px;
      max-width: 360px;
      font-size: 0.84rem;
      box-shadow: 0 10px 25px rgba(0, 0, 0, 0.45);
      display: none;
      z-index: 100;
    }}
    .tooltip h4 {{ margin: 0 0 6px; font-size: 0.95rem; color: #f8fafc; }}
    .tooltip p {{ margin: 4px 0; color: #cbd5e1; }}
    .tooltip .meta {{ color: var(--muted); font-size: 0.78rem; }}
    .table-controls {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; gap: 10px; flex-wrap: wrap; }}
    .btn {{
      background: var(--panel-alt);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 6px 10px;
      font-size: 0.82rem;
      cursor: pointer;
    }}
    .btn:hover {{ border-color: var(--media); }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; }}
    th, td {{ text-align: left; padding: 9px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }}
    th {{ color: var(--muted); font-weight: 600; font-size: 0.8rem; text-transform: uppercase; }}
    tr:hover td {{ background: rgba(56, 189, 248, 0.06); }}
    .badge {{
      display: inline-block;
      padding: 2px 7px;
      border-radius: 6px;
      font-weight: 600;
      font-size: 0.82rem;
      background: rgba(56, 189, 248, 0.14);
      color: #7dd3fc;
    }}
    .badge-social {{ background: rgba(245, 158, 11, 0.16); color: #fcd34d; }}
    .auto-badge {{
      display: inline-block;
      margin-top: 8px;
      padding: 3px 10px;
      border-radius: 999px;
      font-size: 0.78rem;
      background: rgba(34, 197, 94, 0.14);
      color: #86efac;
      border: 1px solid rgba(34, 197, 94, 0.35);
    }}
    .meta-pill {{ color: var(--muted); font-size: 0.8rem; }}
    .news-list {{ list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(auto-fit, minmax(290px, 1fr)); gap: 10px; }}
    .news-list li {{ background: var(--panel-alt); border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; }}
    .news-title a {{ color: #e2e8f0; text-decoration: none; font-weight: 500; }}
    .news-title a:hover {{ color: var(--media); text-decoration: underline; }}
    .news-meta {{ color: var(--muted); font-size: 0.78rem; margin-top: 4px; }}
    .imot-stats {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; margin-bottom: 12px; }}
    .imot-stat {{ background: var(--panel-alt); border: 1px solid var(--border); border-radius: 8px; padding: 8px 11px; }}
    .imot-lbl {{ display: block; color: var(--muted); font-size: 0.76rem; margin-bottom: 2px; }}
    .drop-pct {{ color: #fca5a5; font-weight: 600; margin-left: 4px; }}
  </style>
</head>
<body>
  <div class="container">
    <header>
      <h1>Индекс на имотния цикъл в България (24-месечна траектория)</h1>
      <div class="subtitle">Методология: Хаймън Мински (1.0–5.0) + брокерска реторика + БГ форуми и Reddit • Обновено: {generated_at}</div>
      <span class="auto-badge">Автоматично седмично обновяване чрез GitHub Actions (всяка неделя)</span>
    </header>

    <section class="kpis">
      <div class="kpi">
        <div class="kpi-label">Текуща оценка ({latest_month})</div>
        <div class="kpi-value">{format_index_val(kpis["latest_media"])} / 5.0</div>
        <div class="kpi-sub">{latest_phase}</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">24-месечен диапазон</div>
        <div class="kpi-value">{range_str}</div>
        <div class="kpi-sub">Медиен/брокерски индекс</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">3-месечна промяна (Delta)</div>
        <div class="kpi-value">{delta_str}</div>
        <div class="kpi-sub">Спрямо преди 3 месеца</div>
      </div>
      <div class="kpi">
        <div class="kpi-label">Анализирана база</div>
        <div class="kpi-value">{kpis["total_media_articles"]} / {kpis["total_social_posts"]}</div>
        <div class="kpi-sub">Медийни заглавия / Reddit постове</div>
      </div>
    </section>

    <section class="card">
      <div class="legend">
        <span class="legend-item"><span class="swatch" style="background:#38bdf8;"></span> Медиен/брокерски индекс</span>
        <span class="legend-item"><span class="swatch" style="background:#f59e0b;"></span> Социален индекс (Reddit)</span>
        <span class="band-chip" style="background:rgba(34,197,94,0.12); color:#86efac;">1.0–2.0 Изместване / Ранен бум</span>
        <span class="band-chip" style="background:rgba(234,179,8,0.12); color:#fde047;">2.0–3.0 Бум</span>
        <span class="band-chip" style="background:rgba(249,115,22,0.14); color:#fdba74;">3.0–4.0 Еуфория / Късен бум</span>
        <span class="band-chip" style="background:rgba(239,68,68,0.14); color:#fca5a5;">4.0–5.0 Връх / Стагнация → Паника</span>
      </div>
      <div class="chart-wrap" id="cycleWrap">
        <svg id="cycleChart" viewBox="0 0 1040 420" aria-label="Графика на индекса"></svg>
      </div>
      <div class="mobile-hint">← Плъзнете наляво за по-стари месеци</div>
    </section>
    {imot_section_html}

    <section class="card">
      <div class="table-controls">
        <strong>Месечни данни и дивергенция (Медии vs. Социални мрежи)</strong>
        <div>
          <button class="btn" onclick="sortTable('month')">Сортирай по месец</button>
          <button class="btn" onclick="sortTable('media_index')">По медиен индекс</button>
          <button class="btn" onclick="sortTable('social_index')">По социален индекс</button>
        </div>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Месец</th>
              <th>Медиен</th>
              <th>Социален</th>
              <th>Фаза (Мински)</th>
              <th>Източници</th>
              <th>Резюме и водещо заглавие</th>
            </tr>
          </thead>
          <tbody id="tableBody"></tbody>
        </table>
      </div>
    </section>
    {latest_news_html}
  </div>

  <div id="tooltip" class="tooltip"></div>

  <script>
    const DATA = {safe_json};
    const svg = document.getElementById("cycleChart");
    const tooltip = document.getElementById("tooltip");
    const NS = "http://www.w3.org/2000/svg";

    function el(tag, attrs = {{}}, text = null) {{
      const node = document.createElementNS(NS, tag);
      for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
      if (text !== null) node.textContent = text;
      return node;
    }}

    function drawChart() {{
      const W = 1040, H = 420;
      const pad = {{ top: 20, right: 24, bottom: 52, left: 48 }};
      const cw = W - pad.left - pad.right;
      const ch = H - pad.top - pad.bottom;

      const yScale = (val) => pad.top + ((5.0 - val) / 4.0) * ch;
      const xScale = (idx) =>
        DATA.length <= 1 ? pad.left + cw / 2 : pad.left + (idx / (DATA.length - 1)) * cw;

      const bands = [
        {{ from: 4.0, to: 5.0, color: "rgba(239,68,68,0.14)", label: "Етап 4–5: Връх / Паника" }},
        {{ from: 3.0, to: 4.0, color: "rgba(249,115,22,0.11)", label: "Етап 3–4: Еуфория / Късен цикъл" }},
        {{ from: 2.0, to: 3.0, color: "rgba(234,179,8,0.09)", label: "Етап 2–3: Бум" }},
        {{ from: 1.0, to: 2.0, color: "rgba(34,197,94,0.09)", label: "Етап 1–2: Изместване" }}
      ];

      bands.forEach((b) => {{
        const yTop = yScale(b.to);
        const yBot = yScale(b.from);
        svg.appendChild(el("rect", {{ x: pad.left, y: yTop, width: cw, height: yBot - yTop, fill: b.color }}));
        svg.appendChild(el("text", {{ x: pad.left + 8, y: yTop + 15, fill: "#94a3b8", "font-size": 11 }}, b.label));
      }});

      [1, 2, 3, 4, 5].forEach((tick) => {{
        const y = yScale(tick);
        svg.appendChild(el("line", {{ x1: pad.left, y1: y, x2: W - pad.right, y2: y, stroke: "#334155", "stroke-dasharray": "3,4" }}));
        svg.appendChild(el("text", {{ x: pad.left - 10, y: y + 4, fill: "#94a3b8", "font-size": 12, "text-anchor": "end" }}, tick.toFixed(1)));
      }});

      DATA.forEach((d, i) => {{
        const x = xScale(i);
        if (i % 2 === 0 || i === DATA.length - 1) {{
          const lbl = d.month.length === 7 ? d.month.slice(2) : d.month;
          svg.appendChild(el("text", {{ x, y: H - 20, fill: "#94a3b8", "font-size": 11, "text-anchor": "middle" }}, lbl));
        }}
      }});

      const mediaPts = DATA.map((d, i) => d.media_index != null ? `${{xScale(i)}},${{yScale(d.media_index)}}` : null).filter(Boolean);
      if (mediaPts.length > 1) {{
        svg.appendChild(el("polyline", {{ fill: "none", stroke: "#38bdf8", "stroke-width": 3, "stroke-linejoin": "round", points: mediaPts.join(" ") }}));
      }}

      // Draw connected segments across consecutive or sparse social points with dashed line
      const socialPts = DATA.map((d, i) => d.social_index != null ? `${{xScale(i)}},${{yScale(d.social_index)}}` : null).filter(Boolean);
      if (socialPts.length > 1) {{
        svg.appendChild(el("polyline", {{ fill: "none", stroke: "#f59e0b", "stroke-width": 2.4, "stroke-dasharray": "6,4", points: socialPts.join(" ") }}));
      }}

      DATA.forEach((d, i) => {{
        const x = xScale(i);
        if (d.media_index != null) {{
          const c = el("circle", {{ cx: x, cy: yScale(d.media_index), r: 5, fill: "#38bdf8", stroke: "#0f172a", "stroke-width": 2, style: "cursor:pointer" }});
          c.addEventListener("mouseenter", (e) => showTooltip(e, d));
          c.addEventListener("mousemove", moveTooltip);
          c.addEventListener("mouseleave", hideTooltip);
          svg.appendChild(c);
        }}
        if (d.social_index != null) {{
          const s = el("circle", {{ cx: x, cy: yScale(d.social_index), r: 5, fill: "#f59e0b", stroke: "#0f172a", "stroke-width": 2, style: "cursor:pointer" }});
          s.addEventListener("mouseenter", (e) => showTooltip(e, d));
          s.addEventListener("mousemove", moveTooltip);
          s.addEventListener("mouseleave", hideTooltip);
          svg.appendChild(s);
        }}
      }});
    }}

    function esc(s) {{
      return String(s ?? "").replace(/[&<>"']/g, (c) => ({{ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }}[c]));
    }}

    function showTooltip(evt, d) {{
      const socialStr = d.social_index != null ? `${{Number(d.social_index).toFixed(1)}} / 5.0` : "няма данни";
      tooltip.innerHTML = `
        <h4>${{esc(d.month)}} — ${{esc(d.phase || "—")}}</h4>
        <p><strong>Медиен индекс:</strong> ${{d.media_index != null ? Number(d.media_index).toFixed(1) : "—"}} / 5.0 (${{d.media_count || 0}} статии)</p>
        <p><strong>Социален индекс:</strong> ${{socialStr}} (${{d.social_count || 0}} поста)</p>
        <p>${{esc(d.summary || "")}}</p>
        ${{d.top_headline ? `<p class="meta">Новина: ${{esc(d.top_headline)}}</p>` : ""}}
        ${{d.social_highlight ? `<p class="meta">Reddit: ${{esc(d.social_highlight)}}</p>` : ""}}
      `;
      tooltip.style.display = "block";
      moveTooltip(evt);
    }}

    function moveTooltip(evt) {{
      const x = Math.min(window.innerWidth - 380, evt.clientX + 14);
      const y = Math.min(window.innerHeight - 220, evt.clientY + 14);
      tooltip.style.left = Math.max(10, x) + "px";
      tooltip.style.top = Math.max(10, y) + "px";
    }}

    function hideTooltip() {{
      tooltip.style.display = "none";
    }}

    let sortDir = -1;
    let lastField = "month";
    function sortTable(field) {{
      if (lastField === field) sortDir *= -1;
      else {{ lastField = field; sortDir = -1; }}
      const rows = [...DATA].sort((a, b) => {{
        const va = a[field] ?? -1;
        const vb = b[field] ?? -1;
        if (va < vb) return -1 * sortDir;
        if (va > vb) return 1 * sortDir;
        return 0;
      }});
      renderTable(rows);
    }}

    function renderTable(rows) {{
      const tbody = document.getElementById("tableBody");
      tbody.innerHTML = rows.map((d) => `
        <tr>
          <td><strong>${{esc(d.month)}}</strong></td>
          <td><span class="badge">${{d.media_index != null ? Number(d.media_index).toFixed(1) : "—"}}</span></td>
          <td><span class="badge badge-social">${{d.social_index != null ? Number(d.social_index).toFixed(1) : "—"}}</span></td>
          <td>${{esc(d.phase || "—")}}</td>
          <td>${{d.media_count || 0}} ст. / ${{d.social_count || 0}} п.</td>
          <td>
            <div>${{esc(d.summary || "—")}}</div>
            ${{d.top_headline ? `<div class="meta">Водещо: ${{esc(d.top_headline)}}</div>` : ""}}
          </td>
        </tr>
      `).join("");
    }}

    drawChart();
    renderTable([...DATA].reverse());
    const cycleWrap = document.getElementById("cycleWrap");
    if (cycleWrap) cycleWrap.scrollLeft = cycleWrap.scrollWidth;

    const IMOT_DATA = {safe_imot_json};
    function drawImotChart() {{
      const imotSvg = document.getElementById("imotChart");
      if (!imotSvg || !IMOT_DATA.length) return;
      const W = 1040, H = 240;

      if (IMOT_DATA.length === 1) {{
        const snap = IMOT_DATA[0];
        const bgTotal = (snap.bg && snap.bg.count) || 0;
        const sf = (snap.sofia && snap.sofia.count) || 0;
        const pl = (snap.plovdiv && snap.plovdiv.count) || 0;
        const vn = (snap.varna && snap.varna.count) || 0;
        const bgCity = (snap.burgas && snap.burgas.count) || 0;
        const rest = Math.max(0, bgTotal - (sf + pl + vn + bgCity));
        const bars = [
          {{ label: "София", count: sf, color: "#f59e0b", avg: snap.sofia && snap.sofia.avg_drop_pct }},
          {{ label: "Пловдив", count: pl, color: "#38bdf8", avg: snap.plovdiv && snap.plovdiv.avg_drop_pct }},
          {{ label: "Варна", count: vn, color: "#a78bfa", avg: snap.varna && snap.varna.avg_drop_pct }},
          {{ label: "Бургас", count: bgCity, color: "#34d399", avg: snap.burgas && snap.burgas.avg_drop_pct }},
          {{ label: "Други градове/области", count: rest, color: "#64748b", avg: null }}
        ];
        const maxVal = Math.max(1, ...bars.map((b) => b.count));
        const padL = 175, padR = 120, barW = W - padL - padR;
        bars.forEach((b, i) => {{
          const y = 22 + i * 42;
          const w = (b.count / maxVal) * barW;
          imotSvg.appendChild(el("text", {{ x: padL - 10, y: y + 17, fill: "#cbd5e1", "font-size": 12, "text-anchor": "end" }}, b.label));
          imotSvg.appendChild(el("rect", {{ x: padL, y, width: barW, height: 24, rx: 5, fill: "#0f172a" }}));
          imotSvg.appendChild(el("rect", {{ x: padL, y, width: Math.max(3, w), height: 24, rx: 5, fill: b.color }}));
          const lbl = b.avg != null ? `${{b.count}} (ср. ${{b.avg.toFixed(2)}}%)` : `${{b.count}}`;
          imotSvg.appendChild(el("text", {{ x: padL + Math.max(3, w) + 8, y: y + 17, fill: "#e2e8f0", "font-size": 12 }}, lbl));
        }});
        return;
      }}

      const pad = {{ top: 20, right: 24, bottom: 38, left: 54 }};
      const cw = W - pad.left - pad.right;
      const ch = H - pad.top - pad.bottom;
      const vals = IMOT_DATA.flatMap((d) => [d.bg && d.bg.count, d.sofia && d.sofia.count]).filter((v) => v != null);
      const maxY = Math.max(10, Math.ceil(Math.max(...vals) * 1.15));
      const yS = (v) => pad.top + ((maxY - v) / maxY) * ch;
      const xS = (i) => IMOT_DATA.length <= 1 ? pad.left + cw / 2 : pad.left + (i / (IMOT_DATA.length - 1)) * cw;

      [0, 0.25, 0.5, 0.75, 1].forEach((f) => {{
        const val = Math.round(maxY * f);
        const y = yS(val);
        imotSvg.appendChild(el("line", {{ x1: pad.left, y1: y, x2: W - pad.right, y2: y, stroke: "#334155", "stroke-dasharray": "3,4" }}));
        imotSvg.appendChild(el("text", {{ x: pad.left - 8, y: y + 4, fill: "#94a3b8", "font-size": 11, "text-anchor": "end" }}, val));
      }});

      const bgPts = IMOT_DATA.map((d, i) => d.bg && d.bg.count != null ? `${{xS(i)}},${{yS(d.bg.count)}}` : null).filter(Boolean);
      const sfPts = IMOT_DATA.map((d, i) => d.sofia && d.sofia.count != null ? `${{xS(i)}},${{yS(d.sofia.count)}}` : null).filter(Boolean);
      if (bgPts.length > 1) imotSvg.appendChild(el("polyline", {{ fill: "none", stroke: "#f87171", "stroke-width": 2.8, points: bgPts.join(" ") }}));
      if (sfPts.length > 1) imotSvg.appendChild(el("polyline", {{ fill: "none", stroke: "#f59e0b", "stroke-width": 2.2, points: sfPts.join(" ") }}));

      const step = Math.max(1, Math.ceil(IMOT_DATA.length / 10));
      IMOT_DATA.forEach((d, i) => {{
        const x = xS(i);
        if (i % step === 0 || i === IMOT_DATA.length - 1) {{
          imotSvg.appendChild(el("text", {{ x, y: H - 12, fill: "#94a3b8", "font-size": 11, "text-anchor": "middle" }}, d.date.slice(5)));
        }}
        if (d.bg && d.bg.count != null) {{
          const pt = el("circle", {{ cx: x, cy: yS(d.bg.count), r: 4.5, fill: "#f87171", stroke: "#0f172a", "stroke-width": 1.8, style: "cursor:pointer" }});
          pt.addEventListener("mouseenter", (e) => {{
            const sf = d.sofia ? d.sofia.count : "—";
            const pl = d.plovdiv ? d.plovdiv.count : "—";
            const vn = d.varna ? d.varna.count : "—";
            const bgc = d.burgas ? d.burgas.count : "—";
            const avg = d.bg.avg_drop_pct != null ? `${{d.bg.avg_drop_pct.toFixed(2)}}%` : "—";
            tooltip.innerHTML = `
              <h4>Imot.bg — ${{esc(d.date)}}</h4>
              <p><strong>България общо:</strong> ${{d.bg.count}} имота (ср. ${{avg}})</p>
              <p>София: ${{sf}} • Пловдив: ${{pl}} • Варна: ${{vn}} • Бургас: ${{bgc}}</p>
            `;
            tooltip.style.display = "block";
            moveTooltip(e);
          }});
          pt.addEventListener("mousemove", moveTooltip);
          pt.addEventListener("mouseleave", hideTooltip);
          imotSvg.appendChild(pt);
        }}
      }});
    }}
    drawImotChart();
    const imotWrap = document.getElementById("imotWrap");
    if (imotWrap && IMOT_DATA.length >= 2) imotWrap.scrollLeft = imotWrap.scrollWidth;
  </script>
</body>
</html>
"""


def load_latest_bulgarian_news(latest_news_path: Path | None) -> list[dict]:
    """Load and Bulgaria-filter latest weekly articles if the JSON file exists."""
    if latest_news_path is None or not latest_news_path.exists():
        return []
    payload = json.loads(latest_news_path.read_text(encoding="utf-8"))
    articles = payload.get("articles", [])
    return [
        a for a in articles
        if is_bulgaria_focused(str(a.get("title") or ""), str(a.get("text") or ""))
    ]


def load_json_if_exists(path: Path | None) -> dict | None:
    """Load a JSON file if it exists, otherwise return None."""
    if path is None or not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def build_charts(
    input_path: Path,
    html_output: Path,
    md_output: Path,
    docs_output: Path | None = None,
    latest_news_path: Path | None = None,
    imot_drops_path: Path | None = None,
) -> None:
    """Read index_history.json and write HTML (reports + docs) and Markdown/Mermaid outputs."""
    data = json.loads(input_path.read_text(encoding="utf-8"))
    latest_news = load_latest_bulgarian_news(latest_news_path)
    imot_drops = load_json_if_exists(imot_drops_path)
    html_content = build_html_dashboard(data, latest_news=latest_news, imot_drops=imot_drops)
    md_content = build_markdown_report(data, imot_drops=imot_drops)

    html_output.parent.mkdir(parents=True, exist_ok=True)
    md_output.parent.mkdir(parents=True, exist_ok=True)
    html_output.write_text(html_content, encoding="utf-8")
    md_output.write_text(md_content, encoding="utf-8")

    if docs_output is not None:
        docs_output.parent.mkdir(parents=True, exist_ok=True)
        docs_output.write_text(html_content, encoding="utf-8")


def run_self_test() -> int:
    """Offline smoke test generating both outputs into a temp directory."""
    sample_data = {
        "generated_at": "2026-12-01T22:00:00+00:00",
        "methodology": "Minsky 5-stage + BG real-estate indicators",
        "months": [
            {
                "month": "2025-01",
                "media_index": 3.2,
                "social_index": None,
                "phase": "Етап 3 — Еуфория",
                "media_count": 15,
                "social_count": 0,
                "summary": "Ускорение на сделките преди еврозоната.",
                "top_headline": "Ръст на ипотеките в началото на годината",
                "social_highlight": None,
            },
            {
                "month": "2025-06",
                "media_index": 3.5,
                "social_index": 3.8,
                "phase": "Етап 3 — Късна еуфория",
                "media_count": 15,
                "social_count": 4,
                "summary": "Медиите остават оптимистични, форумите са скептични.",
                "top_headline": "Силно второ тримесечие за новото строителство",
                "social_highlight": "Дискусия за надценени двустайни в София",
            },
            {
                "month": "2026-12",
                "media_index": 3.8,
                "social_index": 4.1,
                "phase": "Етап 4 — Връх / Стагнация",
                "media_count": 15,
                "social_count": 6,
                "summary": "Фокус върху ДДС и регулация.",
                "top_headline": "Новите правила за ДДС при имотите",
                "social_highlight": "Спад на интереса към инвестиционни покупки",
            },
        ],
    }

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        in_file = tmp / "index_history.json"
        news_file = tmp / "latest_news.json"
        imot_file = tmp / "imot_drops.json"
        html_file = tmp / "index_chart.html"
        docs_file = tmp / "docs" / "index.html"
        md_file = tmp / "history_index.md"
        in_file.write_text(json.dumps(sample_data, ensure_ascii=False), encoding="utf-8")
        imot_file.write_text(
            json.dumps(
                {
                    "source": "imot.bg/imoti-s-padashti-ceni",
                    "latest_samples": [
                        {
                            "title": "2-СТАЕН, град София, Павлово",
                            "old_price": "175000 €",
                            "new_price": "170000 €",
                            "drop_pct": -2.85,
                        }
                    ],
                    "history": [
                        {
                            "date": "2026-12-01",
                            "bg": {"count": 380, "avg_drop_pct": -5.1},
                            "sofia": {"count": 135, "avg_drop_pct": -4.6},
                            "plovdiv": {"count": 50, "avg_drop_pct": -5.0},
                            "varna": {"count": 45, "avg_drop_pct": -5.5},
                            "burgas": {"count": 7, "avg_drop_pct": -5.8},
                        },
                        {
                            "date": "2026-12-02",
                            "bg": {"count": 398, "avg_drop_pct": -5.71},
                            "sofia": {"count": 141, "avg_drop_pct": -4.78},
                            "plovdiv": {"count": 53, "avg_drop_pct": -5.31},
                            "varna": {"count": 49, "avg_drop_pct": -5.77},
                            "burgas": {"count": 8, "avg_drop_pct": -6.05},
                        },
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        news_file.write_text(
            json.dumps(
                {
                    "articles": [
                        {
                            "title": "3000 евро за кв. м в София",
                            "source": "Труд",
                            "published": "2026-12-01",
                            "url": "https://example.com/bg",
                            "text": "София имоти",
                        },
                        {
                            "title": "Цените на жилищата във Великобритания замръзнаха",
                            "source": "Fakti.bg",
                            "published": "2026-12-01",
                            "url": "https://example.com/uk",
                            "text": "Великобритания",
                        },
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        build_charts(
            in_file,
            html_file,
            md_file,
            docs_output=docs_file,
            latest_news_path=news_file,
            imot_drops_path=imot_file,
        )
        html_text = html_file.read_text(encoding="utf-8")
        docs_text = docs_file.read_text(encoding="utf-8")
        md_text = md_file.read_text(encoding="utf-8")

        assert "<svg id=\"cycleChart\"" in html_text
        assert "<svg id=\"imotChart\"" in html_text
        assert "DATA = [" in html_text
        assert "IMOT_DATA = [" in docs_text
        assert "3000 евро за кв. м в София" in docs_text
        assert "Великобритания" not in docs_text
        assert "Imot.bg — Имоти с падащи цени" in md_text
        assert "xychart-beta" in md_text
        assert 'x-axis ["25-01", "25-06", "26-12"]' in md_text
        assert "line [3.2, 3.5, 3.8]" in md_text

    print("Self-test passed: HTML/SVG dashboard, imot.bg section, docs/index.html, and Mermaid report verified.")
    return 0


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Генерира интерактивна HTML графика и Markdown/Mermaid отчет от data/index_history.json."
    )
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT, help="Входен JSON файл с индекса")
    parser.add_argument("--latest-news", type=Path, default=DEFAULT_LATEST_NEWS, help="Седмичен JSON с новини")
    parser.add_argument("--imot-drops", type=Path, default=DEFAULT_IMOT_DROPS, help="JSON с имоти с падащи цени")
    parser.add_argument("--html-output", type=Path, default=DEFAULT_HTML_OUTPUT, help="Изходен HTML файл")
    parser.add_argument("--docs-output", type=Path, default=DEFAULT_DOCS_OUTPUT, help="Изходен HTML файл за GitHub Pages")
    parser.add_argument("--md-output", type=Path, default=DEFAULT_MD_OUTPUT, help="Изходен Markdown файл")
    parser.add_argument("--self-test", action="store_true", help="Офлайн тест с примерни данни")
    return parser.parse_args()


def main() -> int:
    """Entry point."""
    args = parse_args()
    if args.self_test:
        return run_self_test()

    build_charts(
        args.input,
        args.html_output,
        args.md_output,
        docs_output=args.docs_output,
        latest_news_path=args.latest_news,
        imot_drops_path=args.imot_drops,
    )
    print(
        f"Генерирани графики:\n- {args.html_output}\n- {args.docs_output}\n- {args.md_output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
