"""Три исхода до записи в БД: include, review, reject.

Reject не стирает след: ограниченный журнал в data/archive/reject_sample.jsonl.
Review сохраняется в БД, но в публичную ленту попадает только после classify().
"""

from __future__ import annotations

import hashlib
import json

from ..config import DATA_DIR
import re

from ..enrichment.doc_type import is_top_source
from ..enrichment.tagger import is_ai_related
from .classifier import (
    _PRODUCT_NOISE,
    _RECALL_HINT,
    _SURFACE_HINT,
    is_cheap_reject,
    is_relevance_candidate,
)
from .materiality import _GENERIC_RX, assess, passes_materiality, supported_language

_ATTACKISH_RX = re.compile(
    r"exploit|vulnerabilit|proof of concept|\bpoc\b|exfiltrat|bypass|0-click|zero-day|sandbox escape",
    re.I,
)
_AIISH_RX = re.compile(
    r"\b(ai|llm|gpt|model|agent|mcp|skill|prompt|guardrail|owasp|nist)\b",
    re.I,
)

REJECT_LOG = DATA_DIR / "archive" / "reject_sample.jsonl"
MAX_REJECT_LINES = 2000


def triage_document(
    text: str,
    *,
    role: str,
    source_name: str = "",
    source_id: str = "",
    tags: list[str] | None = None,
    filter_ai: bool = True,
) -> tuple[str, str]:
    if not filter_ai:
        return "include", "source_unfiltered"
    if not supported_language(text):
        return "reject", "language"
    top = is_top_source(source_id)
    product = bool(_PRODUCT_NOISE.search(text or ""))
    candidate = is_relevance_candidate(
        text, tags, source_name=source_name, source_id=source_id
    )
    # Top-источник не выбрасываем по словарю. Анонс модели по-прежнему шум.
    if product or (is_cheap_reject(text) and not candidate and not top):
        return "reject", "obvious_noise"
    material = passes_materiality(
        text, role=role, source_name=source_name, source_id=source_id
    )
    if candidate and material:
        return "include", "confirmed"
    if top and not product:
        return "review", "top_source"
    borderline = bool(
        _SURFACE_HINT.search(text or "")
        or (_ATTACKISH_RX.search(text or "") and _AIISH_RX.search(text or ""))
        or (role in {"primary", "expert"} and is_ai_related(text))
        or (
            is_ai_related(text)
            and _RECALL_HINT.search(text or "")
            and not _GENERIC_RX.search(text or "")
        )
    )
    if candidate or borderline:
        return "review", "borderline"
    return "reject", "off_topic"


def log_reject(
    *,
    url: str,
    title: str,
    summary: str,
    source_id: str,
    role: str,
    reason: str,
    published_at: str = "",
) -> None:
    """Primary, expert и top пишем всегда. Discovery — каждая вторая запись."""
    if role not in {"primary", "expert"} and not is_top_source(source_id):
        digest = hashlib.sha256((url or title).encode("utf-8")).hexdigest()
        if int(digest[:2], 16) % 2 != 0:
            return
    verdict = assess(
        f"{title}\n{summary}", role=role or "expert", source_id=source_id
    )
    REJECT_LOG.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "url": url,
        "title": (title or "")[:180],
        "snippet": (summary or "")[:240],
        "source_id": source_id,
        "role": role,
        "reason": reason,
        "published_at": published_at,
        "topic_relevance": round(verdict.topic_relevance, 2),
        "concreteness": round(verdict.concreteness, 2),
        "classes": list(verdict.classes),
    }
    lines: list[str] = []
    if REJECT_LOG.is_file():
        lines = REJECT_LOG.read_text(encoding="utf-8").splitlines()
    lines.append(json.dumps(row, ensure_ascii=False))
    REJECT_LOG.write_text("\n".join(lines[-MAX_REJECT_LINES:]) + "\n", encoding="utf-8")
