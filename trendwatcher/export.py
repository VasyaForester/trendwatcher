"""Экспорт статического сайта: index.html + data.json со снапшотом аналитики.

Результат не требует backend — подходит для GitHub Pages, S3, nginx и т.п.
Фильтрация ленты выполняется на клиенте по выгруженному массиву документов.
"""

import json
import shutil
from datetime import timedelta

from sqlalchemy import func, select

from .analytics.scoring import TBSF_TOP_DAYS, scout_papers, ti_events, top_events
from .ingestion.health import public_report
from .analytics.signals import classify_signals
from .analytics.timeseries import weekly_tag_counts
from .analytics.archive import update_archive
from .config import PROJECT_ROOT
from .db import Document, get_session, init_db, utcnow
from .enrichment.candidates import load_trend_candidates
from .feed import build_feed
from .synthesis.narrative import build_trend_brief

# В файл для сайта попадают 15 записей. Более широкий набор нужен только обзору трендов.
FEED_LIMIT = 15
FEED_BRIEF_POOL = 600


def build_snapshot(session, feed_limit: int = FEED_LIMIT) -> dict:
    total = session.scalar(select(func.count(Document.id)))
    by_type = dict(
        session.execute(
            select(Document.source_type, func.count(Document.id)).group_by(
                Document.source_type
            )
        ).all()
    )
    last_week = session.scalar(
        select(func.count(Document.id)).where(
            Document.published_at >= utcnow() - timedelta(days=7)
        )
    )
    feed_pool = build_feed(session, limit=max(feed_limit, FEED_BRIEF_POOL))
    feed = feed_pool[:feed_limit]
    papers = top_events(session, days=TBSF_TOP_DAYS, limit=10)
    scouting = scout_papers(session, days=TBSF_TOP_DAYS, limit=8)
    # Обзор за квартал смотрит шире окна блока и не меняет PoC-балл.
    brief_papers = top_events(session, days=30, limit=10)
    events = ti_events(session, days=45, limit=12)
    signals = classify_signals(session)
    trends = weekly_tag_counts(session, weeks=13)
    archive = update_archive(session)
    trend_brief = build_trend_brief(signals, brief_papers, feed_pool)
    return {
        "generated_at": utcnow().isoformat(),
        "archive": archive,
        "stats": {
            "total_documents": total,
            "by_source_type": by_type,
            "last_week": last_week,
        },
        "top_events": events,
        "tbsf_window_days": TBSF_TOP_DAYS,
        "tbsf_rubric_version": "2.0.0",
        "tbsf_top": papers,
        "tbsf_scout": scouting,
        "ingestion": public_report(),
        "trends": {"weeks": trends["weeks"], "series": trends["series"]},
        "signals": signals,
        "feed": feed,
        "trend_brief": trend_brief,
        "trend_candidates": load_trend_candidates(session),
    }


def export_hosting() -> str:
    """Архив для загрузки на хостинг: только index.html.

    Данные подтягиваются с GitHub (DATA_URL в index.html), сервер не нужен.
    """
    site_dir = PROJECT_ROOT / "dist" / "site"
    if site_dir.exists():
        shutil.rmtree(site_dir)
    site_dir.mkdir(parents=True)
    shutil.copy(PROJECT_ROOT / "web" / "index.html", site_dir / "index.html")

    stamp = utcnow().strftime("%Y-%m-%d")
    zip_path = shutil.make_archive(
        str(PROJECT_ROOT / "dist" / f"TrendWatcher_site_{stamp}"), "zip", site_dir
    )
    return zip_path


def export_site() -> tuple[str, str]:
    """Собирает dist/site и zip-архив. Возвращает (путь к site, путь к zip)."""
    init_db()
    site_dir = PROJECT_ROOT / "dist" / "site"
    if site_dir.exists():
        shutil.rmtree(site_dir)
    site_dir.mkdir(parents=True)

    shutil.copy(PROJECT_ROOT / "web" / "index.html", site_dir / "index.html")
    with get_session() as session:
        snapshot = build_snapshot(session)
    with open(site_dir / "data.json", "w", encoding="utf-8") as f:
        json.dump(snapshot, f, ensure_ascii=False, default=str)

    stamp = utcnow().strftime("%Y-%m-%d")
    zip_path = shutil.make_archive(
        str(PROJECT_ROOT / "dist" / f"TrendWatcher_static_{stamp}"), "zip", site_dir
    )
    return str(site_dir), zip_path
