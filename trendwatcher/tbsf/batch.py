"""Пакетная TBSF-оценка research-документов в БД."""

import json

from sqlalchemy import select

from ..db import Document, utcnow
from .arxiv_text import (
    arxiv_id_from_url,
    fetch_fulltext,
    is_arxiv_url,
    read_fulltext_cache,
    scoring_text,
)
from .service import score_research_paper

FULLTEXT_DAYS = 35  # полный текст — для окна топ-событий (~30 дней)
MAX_FULLTEXT_FETCH = 100  # за один прогон (ingest/CI), остальное — инкрементально

_fulltext_budget = MAX_FULLTEXT_FETCH
_artifact_budget = 0
_DETAIL_KEYS = (
    "poc_families",
    "poc_family_labels",
    "poc_mechanism",
    "poc_score_breakdown",
    "evidence_coverage",
    "artifact_checks",
    "poc_hypothesis",
    "poc_requirements",
    "poc_observable_result",
    "poc_missing_requirements",
    "priority_category",
    "new_attack_discovery",
    "analysis_status",
)


def _reset_artifact_budget(budget: int) -> None:
    global _artifact_budget
    _artifact_budget = budget


def _clear_tbsf(doc: Document) -> None:
    doc.tbsf_score = None
    doc.tbsf_level = None
    doc.tbsf_vector = None
    doc.tbsf_rubric_version = None
    doc.poc_status = None
    doc.research_value_score = None
    doc.poc_confidence = None
    doc.artifact_status = None
    doc.artifact_url = None
    doc.tbsf_detail_json = None


def _reset_fulltext_budget(budget: int = MAX_FULLTEXT_FETCH) -> None:
    global _fulltext_budget
    _fulltext_budget = budget


def _ensure_fulltext(doc: Document) -> None:
    global _fulltext_budget
    if doc.full_text or not is_arxiv_url(doc.url):
        return
    if (utcnow() - doc.published_at).days > FULLTEXT_DAYS:
        return
    aid = arxiv_id_from_url(doc.url)
    if not aid:
        return
    # Кэш не тратит сетевой бюджет (важно для CI после restore без full_text в БД).
    cached = read_fulltext_cache(aid)
    if cached:
        doc.full_text = cached
        return
    if _fulltext_budget <= 0:
        return
    doc.full_text = fetch_fulltext(aid) or None
    _fulltext_budget -= 1


def apply_tbsf(doc: Document, fetch_body: bool = True, *, probe_artifacts: bool = False) -> None:
    global _artifact_budget
    if doc.source_type != "research":
        _clear_tbsf(doc)
        return
    if fetch_body:
        _ensure_fulltext(doc)
    text = scoring_text(doc.title, doc.summary, doc.full_text)
    network = False
    if probe_artifacts and _artifact_budget > 0 and "github.com" in (text or "").lower():
        network = True
        _artifact_budget -= 1
    result = score_research_paper(
        doc.title,
        text,
        doc.published_at,
        doc.url,
        has_full_text=bool(doc.full_text),
        network=network,
    )
    doc.tbsf_score = result["tbsf_score"]
    doc.tbsf_level = result["tbsf_level"]
    doc.tbsf_vector = (result.get("tbsf_vector") or None)
    doc.tbsf_rubric_version = result.get("tbsf_rubric_version")
    doc.poc_status = result.get("poc_status")
    doc.research_value_score = result.get("research_value_score")
    doc.poc_confidence = result.get("poc_confidence")
    doc.artifact_status = result.get("artifact_status")
    doc.artifact_url = (result.get("artifact_url") or None)
    doc.tbsf_detail_json = json.dumps(
        {key: result.get(key) for key in _DETAIL_KEYS},
        ensure_ascii=False,
    )


def rescore_all(session, fetch_fulltext: bool = True) -> int:
    if fetch_fulltext:
        _reset_fulltext_budget()
    docs = session.scalars(
        select(Document)
        .where(Document.source_type == "research")
        .order_by(Document.published_at.desc())
    ).all()
    total = len(docs)
    for i, doc in enumerate(docs, 1):
        apply_tbsf(doc, fetch_body=fetch_fulltext)
        if i % 25 == 0 or i == total:
            session.commit()
            print(f"  TBSF: {i}/{total}", flush=True)
    session.commit()
    return total


def rescore_recent(
    session,
    *,
    days: int = FULLTEXT_DAYS,
    budget: int = 250,
) -> int:
    """Пересчёт TBSF с full_text для свежего arXiv (окно блока TBSF)."""
    from datetime import timedelta

    _reset_fulltext_budget(budget)
    _reset_artifact_budget(min(20, budget))
    since = utcnow() - timedelta(days=days)
    docs = session.scalars(
        select(Document)
        .where(
            Document.source_type == "research",
            Document.published_at >= since,
        )
        .order_by(Document.published_at.desc())
    ).all()
    docs = list(docs)
    # Приоритет: arXiv без full_text (им нужен fetch), затем остальные по дате.
    docs.sort(
        key=lambda d: (
            0 if (is_arxiv_url(d.url) and not d.full_text) else 1,
            -(d.published_at.timestamp() if d.published_at else 0),
        )
    )
    total = len(docs)
    for i, doc in enumerate(docs, 1):
        apply_tbsf(doc, fetch_body=True, probe_artifacts=True)
        if i % 10 == 0 or i == total:
            session.commit()
            print(f"  TBSF recent: {i}/{total} (budget left={_fulltext_budget})", flush=True)
    session.commit()
    return total
