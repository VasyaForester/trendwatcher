"""Лента новостей: без arXiv; только AI-security события; дедуп + разнообразие."""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from sqlalchemy import select

from .db import Document, utcnow
from .enrichment.doc_type import is_top_source
from .enrichment.tagger import monitor_lane
from .ingestion.dedup import normalize_url, title_fingerprint
from .relevance.classifier import LlmBudget, classify_document
from .relevance.editorial import editorial_reject_reason, story_key
from .tbsf.arxiv_text import is_arxiv_url

FEED_SCAN_LIMIT = 8000
# Только свежие новости: иначе round-robin тащит старые посты vendor-блогов.
FEED_MAX_AGE_DAYS = 45
# Доля CVE/vulnerability в выдаче — не больше четверти (иначе NVD забивает ленту).
MAX_CVE_SHARE = 0.25


def _feed_eligible(doc: Document, *, corpus_titles: list[str] | None = None, **kwargs) -> bool:
    rel = classify_document(doc, corpus_titles=corpus_titles, use_llm=False, **kwargs)
    return rel.in_feed()


def _is_cve_like(doc: Document) -> bool:
    if doc.source_type == "vulnerability" or doc.doc_type == "vulnerability":
        return True
    title = (doc.title or "").lstrip()
    return title.upper().startswith("CVE-")


def _round_robin_by_source(docs: list[Document]) -> list[Document]:
    """Чередует источники, внутри источника — свежие первыми."""
    buckets: dict[str, list[Document]] = defaultdict(list)
    for d in docs:
        key = d.source_id or d.source_name or "unknown"
        buckets[key].append(d)
    for key in buckets:
        buckets[key].sort(key=lambda x: x.published_at, reverse=True)

    out: list[Document] = []
    while buckets:
        for key in list(buckets.keys()):
            out.append(buckets[key].pop(0))
            if not buckets[key]:
                del buckets[key]
    return out


def diversify_feed(docs: list[Document], limit: int) -> list[Document]:
    """Смешивает новости/инциденты с CVE: квота CVE и round-robin по источникам."""
    if limit <= 0:
        return []
    cves = [d for d in docs if _is_cve_like(d)]
    others = [d for d in docs if not _is_cve_like(d)]
    cves.sort(key=lambda d: d.published_at, reverse=True)
    others = _round_robin_by_source(others)

    max_cves = max(1, int(limit * MAX_CVE_SHARE)) if cves else 0
    # Если не-CVE мало — не оставляем ленту пустой: можно чуть поднять потолок CVE.
    if len(others) < limit * 0.5:
        max_cves = max(max_cves, min(len(cves), limit - len(others)))

    result: list[Document] = []
    oi = ci = 0
    while len(result) < limit and (oi < len(others) or ci < min(len(cves), max_cves)):
        for _ in range(3):
            if oi < len(others) and len(result) < limit:
                result.append(others[oi])
                oi += 1
        if ci < len(cves) and ci < max_cves and len(result) < limit:
            result.append(cves[ci])
            ci += 1
        if oi >= len(others) and (ci >= min(len(cves), max_cves) or ci >= len(cves)):
            break
        # Только CVE остались
        if oi >= len(others):
            while ci < len(cves) and ci < max_cves and len(result) < limit:
                result.append(cves[ci])
                ci += 1
            break
    return result


def _one_copy_per_story(docs: list[Document]) -> list[Document]:
    """Один документ на CVE или инцидент. Предпочтение первичному источнику, затем более раннему."""
    best: dict[str, Document] = {}
    rest: list[Document] = []
    for doc in docs:
        key = story_key(doc.title or "", doc.summary or "")
        if not key:
            rest.append(doc)
            continue
        current = best.get(key)
        if current is None or _story_rank(doc) > _story_rank(current):
            best[key] = doc
    return rest + list(best.values())


def _story_rank(doc: Document) -> tuple:
    tier = {"vulnerability": 3, "standards": 3, "vendor": 2, "research": 2}.get(
        doc.source_type or "", 1
    )
    published = doc.published_at.timestamp() if doc.published_at else 0
    return (tier, -published)


def build_feed(session, limit: int = 600) -> list[dict]:
    cutoff = utcnow() - timedelta(days=FEED_MAX_AGE_DAYS)
    docs = session.scalars(
        select(Document)
        .where(Document.published_at >= cutoff)
        .order_by(Document.published_at.desc())
        .limit(FEED_SCAN_LIMIT)
    ).all()

    fresh: list[Document] = []
    for d in docs:
        if not (is_top_source(d.source_id) or d.doc_type == "top"):
            if d.source_type == "research" or is_arxiv_url(d.url):
                continue
        if d.published_at is None or d.published_at < cutoff:
            continue
        fresh.append(d)

    corpus_titles = [d.title or "" for d in fresh]
    budget = LlmBudget()
    eligible: list[Document] = []
    rel_by_obj: dict[int, object] = {}
    related: dict[str, list[str]] = defaultdict(list)
    for d in fresh:
        event_key = (getattr(d, "event_key", None) or "").strip()
        if event_key and d.source_name and d.source_name not in related[event_key]:
            related[event_key].append(d.source_name)
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    seen_events: set[str] = set()
    for d in fresh:
        rel = classify_document(d, corpus_titles=corpus_titles, llm_budget=budget)
        if not rel.in_feed():
            continue
        url_key = normalize_url(d.url)
        title_key = title_fingerprint(d.title)
        event_key = (getattr(d, "event_key", None) or "").strip()
        if url_key and url_key in seen_urls:
            continue
        if title_key and title_key in seen_titles:
            continue
        if event_key and event_key in seen_events:
            continue
        if editorial_reject_reason(
            d.title or "",
            d.summary or "",
            source_name=d.source_name or "",
            source_id=d.source_id or "",
            url=d.url or "",
        ):
            continue
        if url_key:
            seen_urls.add(url_key)
        if title_key:
            seen_titles.add(title_key)
        if event_key:
            seen_events.add(event_key)
        eligible.append(d)
        rel_by_obj[id(d)] = rel

    eligible = _one_copy_per_story(eligible)
    mixed = diversify_feed(eligible, limit)
    mixed.sort(key=lambda d: d.published_at, reverse=True)
    out: list[dict] = []
    for d in mixed:
        row = d.to_dict()
        rel = rel_by_obj.get(id(d))
        if rel is not None:
            row.update(rel.to_feed_fields())
        row["monitor_lane"] = monitor_lane(
            f"{d.title or ''}\n{d.summary or ''}\n{(getattr(d, 'full_text', None) or '')[:4000]}",
            d.tags,
            d.source_type or "",
        )
        event_key = (getattr(d, "event_key", None) or "").strip()
        row["event_key"] = event_key
        row["related_sources"] = related.get(event_key, [])
        out.append(row)
    return out
