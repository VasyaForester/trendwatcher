"""TBSF-рейтинг arXiv и отдельный рейтинг событий AI Security TI.

PoC-балл не подмешивается в сигналы и ленту: здесь только выборка статей.
"""

from datetime import timedelta
import json
import re

from sqlalchemy import select

from ..db import Document, utcnow
from ..relevance.classifier import classify_document
from ..relevance.editorial import editorial_reject_reason
from ..tbsf.arxiv_text import is_arxiv_url
from ..tbsf.config_loader import load_rubric
from ..tbsf.diversity import select_diverse

CURRENT_TBSF = "2.0.0"

_INCIDENT_RX = re.compile(
    r"breach|incident|compromis|exfiltrat|0-click|zero-day|exploited in the wild|in the wild",
    re.I,
)
_FRAMEWORK_RX = re.compile(r"\bowasp\b|\bnist\b|\bdasf\b|mitre atlas|taxonomy|framework", re.I)
_VULN_RX = re.compile(r"\bcve-\d{4}-\d+\b", re.I)


# Блок TBSF на сайте: только свежие статьи, список сменяется каждую неделю.
TBSF_TOP_DAYS = 7


def _detail(doc: Document) -> dict:
    raw = getattr(doc, "tbsf_detail_json", None) or ""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _paper_row(doc: Document) -> dict:
    detail = _detail(doc)
    return {
        **doc.to_dict(),
        "score_type": "tbsf",
        "score": doc.tbsf_score,
        "score_label": doc.tbsf_level or "⚪",
        "corroboration": 0,
        "poc_families": detail.get("poc_families") or [],
        "poc_family_labels": detail.get("poc_family_labels") or [],
        "poc_mechanism": detail.get("poc_mechanism") or "",
        "poc_score_breakdown": detail.get("poc_score_breakdown") or {},
        "evidence_coverage": detail.get("evidence_coverage") or {},
        "artifact_checks": detail.get("artifact_checks") or {},
        "poc_hypothesis": detail.get("poc_hypothesis") or "unknown",
        "poc_requirements": detail.get("poc_requirements") or [],
        "poc_observable_result": detail.get("poc_observable_result") or "unknown",
        "poc_missing_requirements": detail.get("poc_missing_requirements") or [],
        "priority_category": detail.get("priority_category") or doc.poc_status or "",
        "new_attack_discovery": bool(detail.get("new_attack_discovery")),
        "analysis_status": detail.get("analysis_status") or "",
    }


def _current_papers(session, days: int) -> list[dict]:
    """Только оценки действующей рубрики. Старый tbsf_score без версии не смешиваем."""
    since = utcnow() - timedelta(days=days)
    docs = session.scalars(
        select(Document).where(
            Document.published_at >= since,
            Document.source_type == "research",
        )
    ).all()
    rows = []
    for doc in docs:
        if not is_arxiv_url(doc.url) or doc.tbsf_score is None:
            continue
        if (getattr(doc, "tbsf_rubric_version", None) or "") != CURRENT_TBSF:
            continue
        rows.append(_paper_row(doc))
    return rows


def _diversity():
    cfg = (load_rubric().raw.get("diversity") or {})
    return int(cfg.get("max_per_mechanism", 2)), int(cfg.get("near_score", 12))


def top_events(session, days: int = TBSF_TOP_DAYS, limit: int = 10) -> list[dict]:
    """10 статей действующей рубрики в окне, по убыванию Priority Score."""
    rows = [
        row for row in _current_papers(session, days)
        if row.get("poc_status") not in {"OUT_OF_SCOPE", "INSUFFICIENT_EVIDENCE"}
    ]
    rows.sort(key=lambda row: (row.get("tbsf_score") or 0, row.get("published_at") or ""), reverse=True)
    return rows[:limit]


def scout_papers(session, days: int = TBSF_TOP_DAYS, limit: int = 8) -> list[dict]:
    """Разведка: высокий research value, но PoC ещё не готов. Балл TBSF не растёт."""
    per_mech, near = _diversity()
    floor = int((load_rubric().raw.get("scout") or {}).get("research_value_min", 45))
    rows = [
        row for row in _current_papers(session, days)
        if row.get("poc_status") in {"exploratory", "not_poc"}
        and (row.get("research_value_score") or 0) >= floor
    ]
    return select_diverse(
        rows,
        limit,
        max_per_mechanism=per_mech,
        near_score=near,
        score_key="research_value_score",
    )


def _ti_score(doc: Document) -> tuple[int, list[str]]:
    text = f"{doc.title or ''}\n{doc.summary or ''}"
    score = 8
    reasons: list[str] = []
    if _INCIDENT_RX.search(text):
        score += 30
        reasons.append("incident_or_exploitation")
    if _VULN_RX.search(text):
        score += 22
        reasons.append("vulnerability")
    if _FRAMEWORK_RX.search(text):
        score += 18
        reasons.append("framework_or_standard")
    if doc.source_type in {"standards", "vulnerability"} or (doc.trust or 0) >= 0.85:
        score += 12
        reasons.append("authoritative_source")
    if is_arxiv_url(doc.url or "") and not reasons:
        score -= 6
    return score, reasons


def ti_events(session, days: int = 45, limit: int = 12) -> list[dict]:
    """События TI: инцидент, уязвимость или фреймворк, не только arXiv."""
    since = utcnow() - timedelta(days=days)
    docs = session.scalars(select(Document).where(Document.published_at >= since)).all()
    best: dict[str, tuple[int, list[str], Document]] = {}
    for doc in docs:
        if editorial_reject_reason(
            doc.title or "",
            doc.summary or "",
            source_name=doc.source_name or "",
            source_id=doc.source_id or "",
            url=doc.url or "",
        ):
            continue
        rel = classify_document(doc, use_llm=False)
        if not rel.in_feed():
            continue
        score, reasons = _ti_score(doc)
        if score < 20 or not reasons:
            continue
        key = (getattr(doc, "event_key", None) or "").strip() or (doc.url or "")
        current = best.get(key)
        if current is None or score > current[0]:
            best[key] = (score, reasons, doc)
    ranked = sorted(best.values(), key=lambda row: (row[0], row[2].published_at), reverse=True)
    out = []
    for score, reasons, doc in ranked[:limit]:
        out.append(
            {
                **doc.to_dict(),
                "score_type": "ti",
                "score": score,
                "score_label": "",
                "score_reasons": reasons,
                "event_key": getattr(doc, "event_key", "") or "",
                "corroboration": 0,
            }
        )
    return out
