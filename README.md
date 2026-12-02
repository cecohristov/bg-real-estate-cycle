# Агент за анализ на имотния цикъл (България)

Малък Antigravity проект за седмично събиране на имотни новини чрез RSS и критичен анализ по модела на Хаймън Мински.

## Структура на проекта

```text
real-estate-agent/
├── .agent/
│   ├── rules/
│   │   └── bubble_analyst.md      # Методология (Мински + брокерски речник)
│   ├── skills/
│   │   └── weekly-scan/SKILL.md   # Skill за автоматично откриване от Antigravity
│   └── workflows/
│       └── weekly_scan.md         # Команда /weekly_scan
├── scripts/
│   ├── fetch_news.py              # Събира актуалните български статии през RSS
│   ├── backfill_history.py        # Извлича исторически заглавия по месеци (12–24 м.)
│   ├── fetch_social.py            # Събира дискусии от BG форуми и Reddit (r/bulgaria, r/Sofia)
│   └── build_chart.py             # Генерира HTML + Mermaid/Markdown графики
├── data/
│   ├── latest_news.json           # Извлечените текстове за текущата седмица (само БГ)
│   ├── latest_social.json         # Актуалните социални/форумни дискусии за седмицата
│   ├── history/                   # Месечни кеширани новини (YYYY-MM.json)
│   ├── history_summary.json       # Обобщени заглавия по месеци
│   ├── social_history.json        # Месечни социални/форумни дискусии
│   └── index_history.json         # Изчисленият месечен индекс (1.0–5.0)
├── reports/
│   ├── YYYY-MM-DD.md              # Седмичен архив на анализите (памет на агента)
│   ├── index_chart.html           # Интерактивна офлайн графика (SVG + JS)
│   └── history_index.md           # Markdown отчет с Mermaid графика и таблица
└── requirements.txt
```

## Бърз старт в Antigravity

1. Отвори папката `real-estate-agent/` в Antigravity.
2. За да стартираш седмичния анализ, напиши `/weekly_scan` (или помоли агента да направи седмичното сканиране).
3. Скриптовете могат да се стартират и самостоятелно от терминала:

```bash
python scripts/fetch_news.py --days 7 --limit 15
python scripts/fetch_social.py --mode weekly
python scripts/backfill_history.py --months 24
python scripts/fetch_social.py --mode history --months 24
python scripts/build_chart.py
```

Опции на `scripts/fetch_news.py`:
- `--days` — прозорец в дни назад (по подразбиране `7`)
- `--limit` — максимален брой статии в `data/latest_news.json` (по подразбиране `15`)
- `--output` — път до изходния JSON файл (по подразбиране `data/latest_news.json`)
- `--self-test` — офлайн тест на парсването, филтрирането (само за България) и дедупликацията

Исторически индекс и български социални настроения:
- `scripts/backfill_history.py --months 24` — събира месечни заглавия от Google News BG за последните 24 месеца (`data/history/` + `data/history_summary.json`), филтрирани строго за България.
- `scripts/fetch_social.py --mode history --months 24` — събира публични дискусии от `r/bulgaria`, `r/Sofia` и отворени български форуми (`forum.investor.bg`, `bg-mamma.com`, `hardwarebg.com/forum`, доколкото са публично достъпни без регистрация).
- `scripts/build_chart.py` — генерира интерактивната страница `reports/index_chart.html`, сайта `docs/index.html` и Markdown отчета `reports/history_index.md` от `data/index_history.json` и `data/imot_drops.json`.
- `scripts/fetch_imot_drops.py` — събира ежедневната бройка и среден % спад на обявите в секция „Имоти с падащи цени“ на `imot.bg` (`data/imot_drops.json`).
- `scripts/weekly_pipeline.py` — седмичен пайплайн без API ключ (събира новини, социални постове и `imot.bg` падащи цени, изчислява индекса на Мински и обновява сайта; поддържа и `--imot-only` за ежедневно обновяване).

## Автоматичен уебсайт (GitHub Pages + GitHub Actions)

Проектът е готов за публикуване като безплатен уебсайт (`docs/index.html`), който се обновява автоматично чрез `.github/workflows/weekly_update.yml` (всяка вечер в `20:30 UTC` за `imot.bg` падащите цени и всяка неделя за пълния Мински анализ):

1. Създайте ново празно хранилище в GitHub (например `bg-real-estate-cycle`).
2. Свържете локалната папка и качете кода:

```bash
git remote add origin https://github.com/<ВАШИЯТ_ПРОФИЛ>/bg-real-estate-cycle.git
git push -u origin main
```

3. В GitHub отворете **Settings → Pages → Build and deployment**:
   - **Source:** `Deploy from a branch`
   - **Branch:** `main` и папка `/docs` → **Save**.

След ~1 минута сайтът ще е достъпен на `https://<ВАШИЯТ_ПРОФИЛ>.github.io/bg-real-estate-cycle/`, а от таба **Actions** можете да пуснете обновяване и ръчно по всяко време чрез **Run workflow**.

## Автоматизация в Antigravity

- **В Antigravity:** Използвай `/weekly_scan` за детайлен AI анализ или `/schedule` за локално планиране.
