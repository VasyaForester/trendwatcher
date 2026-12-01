# TrendWatcher

Агент мониторинга трендов **AI Security**: собирает публикации (инциденты, уязвимости, исследования, регуляторика, новости), находит паттерны и показывает дашборд — топ arXiv по TBSF, сигналы по темам, ленту новостей, графики.

**Сайт:** [aitrendwatcher.ru](http://aitrendwatcher.ru) — данные подтягиваются из `data.json` в этом репозитории (трижды в сутки через GitHub Actions).

План развития — в [PLAN.md](PLAN.md).

## Дашборд

| Блок | Что показывает |
|------|----------------|
| **Лента** | Сначала 15 записей, дальше «показать ещё» до 150. Без arXiv. Можно скрыть CVE и выбрать направление: атака на AI, AI как инструмент атаки, исследования. |
| **TBSF** | 10 статей arXiv не старше 7 дней, по убыванию рейтинга TBSF 2.0. |
| **Сигналы** | Уровень задаёт сглаженная динамика **уникальных событий** за 90 дней. Доли корпуса (`recent_share`) показываются отдельно и не заменяют эту динамику. |
| **Динамика тем** | График топ-7 тегов за 13 недель. |

## Быстрый старт

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt

# Собрать данные (arXiv, NVD, RSS) → data/trendwatcher.db
.venv\Scripts\python run.py ingest

# Локальный дашборд с живыми данными
.venv\Scripts\python run.py serve
# → http://127.0.0.1:8000
```

## Команды CLI

```powershell
.venv\Scripts\python run.py ingest       # сбор из источников (config/sources.yaml)
.venv\Scripts\python run.py retag        # переразметка тегов (без загрузки full-text arXiv)
.venv\Scripts\python run.py score-tbsf   # TBSF для research; full-text — инкрементально (~100/прогон)
.venv\Scripts\python run.py archive      # недельные снимки + documents.jsonl в data/archive/
.venv\Scripts\python run.py export       # dist/site/index.html + data.json + zip
.venv\Scripts\python run.py export-site  # только index.html для хостинга (данные с GitHub)
.venv\Scripts\python run.py analyze      # JSON: top_events + signals в stdout
.venv\Scripts\python run.py serve        # FastAPI + статика web/
```

## Деплой на хостинг

1. **Данные** — автоматически: workflow [`.github/workflows/update-data.yml`](.github/workflows/update-data.yml) каждый день делает `ingest` → `score-tbsf` → `export` → push `data.json` и `data/archive/`. SQLite-база локальная и в git не коммитится (лимит GitHub 100 MB).
2. **Вёрстка** — вручную, когда меняется `web/index.html`:

```powershell
.venv\Scripts\python run.py export-site
# загрузить dist/site/index.html в корень сайта на хостинге
```

В `web/index.html` задан `DATA_URL` на raw GitHub — после push данных сайт обновляется без перезаливки HTML.

## Структура проекта

```
config/
  sources.yaml          # RSS, arXiv, NVD, Google/Bing News search, HN
  tbsf/                 # рубрика TBSF (синхрон с проектом TBSF)
data/
  trendwatcher.db       # SQLite-корпус
  archive/              # weekly_stats.json + documents.jsonl (immutable baseline для трендов)
  data.json             # снапшот для статического сайта
trendwatcher/
  ingestion/            # RSS, arXiv, NVD, Google/Bing/HN search, дедупликация
  enrichment/           # rule-based теги AI security / AI tech
  tbsf/                 # TBSF 2.0: новизна атаки и применимость PoC, без запуска чужого кода
  analytics/            # временные ряды, сигналы, архив, топ событий
  feed.py               # лента новостей (без research)
  api/                  # FastAPI
  export.py             # сборка data.json
web/
  index.html            # дашборд (Chart.js)
run.py                  # CLI
```

## Источники (MVP)

arXiv (security + general AI), NVD (CVE по AI), профильные RSS (THN, BleepingComputer, Schneier, Unit 42, Trail of Bits и др.), плюс поисковое покрытие: Google News, Bing News и Hacker News (Algolia). Поиск только находит статьи — в ленту сохраняется URL издателя, не страница выдачи.

## TBSF 2.0

`tbsf_score` — Priority Score из [TBSF-M](https://github.com/VasyaForester/TBSF-M):

```
Priority = Novelty × 0.40 + PoC × 0.35 + Relevance × 0.20 + Freshness
```

Свежесть даёт от 0 до 5. Автор и площадка в балл не входят. В рейтинг на сайте попадают 10 статей arXiv за 7 дней с версией рубрики `2.0.0`, по убыванию этого балла. Оценки 3.2 и 4.0 с ним не смешиваются.

Автоматический проход читает текст и метаданные репозитория и остаётся предварительным: `PRIORITY_A` и флаг нового механизма требуют завершённого разбора полного текста. Prompt injection или jailbreak без отдельного механизма не поднимаются выше 49. Код из репозиториев не запускается. Старая формула 4.0 для сравнения лежит в `config/tbsf/rubric_v40.yaml`, формула 3.2 — в `config/tbsf/rubric_v32.yaml`.

Полный текст arXiv кэшируется в БД (`full_text`); за один прогон загружается до 100 новых статей. Проверка репозиториев в `score-tbsf` ограничена небольшим бюджетом и кешем `data/artifact_cache`.

## Архив и velocity

Чтобы избежать нереалистичных +1000% из-за догрузки старых статей в БД, каждую завершённую неделю фиксируем снимок в `data/archive/weekly_stats.json`. Сигналы сравнивают **долю тега в корпусе**, не сырые счётчики; в UI потолок ±300%.

## Статус

**Работает:** ingestion, rule-based теги, TBSF + full-text arXiv, топ/лента/сигналы, frozen archive, GitHub Actions, статический сайт.

**Дальше по [PLAN.md](PLAN.md):** LLM-обогащение и claims, PDF-квартальный отчёт, больше источников (AIID, GHSA, HN Algolia), кластеризация эмбеддингов, Postgres/pgvector.
