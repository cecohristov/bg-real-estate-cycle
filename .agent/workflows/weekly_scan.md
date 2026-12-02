---
description: Седмичен критичен анализ на имотния пазар в България по модела на Мински
---

# Седмично сканиране на имотния цикъл (`/weekly_scan`)

Изпълни следните стъпки последователно:

1. Изпълни `python scripts/fetch_news.py`, за да обновиш `data/latest_news.json`, и `python scripts/fetch_social.py --mode weekly`, за да обновиш `data/latest_social.json`.
2. Прочети последния хронологично файл в папката `reports/` (изключвайки `history_index.md` и `index_chart.html`, ако има такива), за да вземеш базовата линия.
3. Анализирай всички статии в `data/latest_news.json` и дискусиите в `data/latest_social.json`, като стриктно спазваш правилата в `.agent/rules/bubble_analyst.md`.
4. Запиши новия отчет в `reports/YYYY-MM-DD.md` (с днешната дата), добави или обнови текущия месец в `data/index_history.json`, изпълни `python scripts/build_chart.py`, за да обновиш графиките, и изведи кратко резюме в чата с най-важната промяна за седмицата.
