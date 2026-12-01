"""Текст статьи для повторной классификации.

Качаем только страницы, которые короткий RSS-анонс уже оставил на review.
Ошибка сети — это отсутствие текста, а не повод считать материал пустым.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re

from ..config import DATA_DIR
from .common import http_get, strip_html

log = logging.getLogger("trendwatcher.article_text")

MAX_CHARS = 8000
_CACHE = DATA_DIR / "article_cache"
_budget = 70
_reserve = 30

_DROP = re.compile(
    r"<(script|style|noscript|svg|iframe|nav|footer|form)\b[^>]*>.*?</\1>",
    re.I | re.S,
)
_ARTICLE = re.compile(r"<article\b[^>]*>(.*?)</article>", re.I | re.S)
_MAIN = re.compile(r"<main\b[^>]*>(.*?)</main>", re.I | re.S)
_P = re.compile(r"<p\b[^>]*>(.*?)</p>", re.I | re.S)
_TAG = re.compile(r"<[^>]+>")
_SKIP_URL = re.compile(r"arxiv\.org|\.pdf($|\?)|nvd\.nist\.gov", re.I)


def reset_article_budget(limit: int | None = None) -> None:
    global _budget
    env = os.environ.get("ARTICLE_TEXT_BUDGET", "")
    _budget = limit if limit is not None else int(env or 70)


def budget_left() -> int:
    return _budget


def extract_article_text(html: str, limit: int = MAX_CHARS) -> str:
    """Достаёт абзацы из article/main. Без внешнего парсера и без исполнения страницы."""
    raw = _DROP.sub(" ", html or "")
    match = _ARTICLE.search(raw) or _MAIN.search(raw)
    block = match.group(1) if match else raw
    parts = [_TAG.sub(" ", part) for part in _P.findall(block)]
    text = strip_html(" ".join(parts) if parts else block)
    return text[:limit]


def _cache_path(url: str):
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    return _CACHE / f"{digest}.txt"


def fetch_article_text(url: str, *, priority: str = "normal", timeout: float = 12.0) -> str | None:
    """Возвращает текст, пустую строку если страница без статьи, None если запрос не удался."""
    global _budget
    target = (url or "").strip()
    if not target or _SKIP_URL.search(target):
        return None
    cached = _cache_path(target)
    if cached.is_file():
        try:
            return cached.read_text(encoding="utf-8")[:MAX_CHARS]
        except OSError:
            return None
    if priority != "high" and _budget <= _reserve:
        return None
    if _budget <= 0:
        return None
    _budget -= 1
    try:
        resp = http_get(target, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 — сеть не должна ронять сбор
        log.info("article text unavailable %s: %s", target, exc)
        return None
    kind = (resp.headers.get("content-type") or "").lower()
    if kind and "html" not in kind and "text/" not in kind:
        return None
    text = extract_article_text(resp.text)
    if len(text) < 200:
        return ""
    try:
        _CACHE.mkdir(parents=True, exist_ok=True)
        cached.write_text(text, encoding="utf-8")
    except OSError:
        log.info("article cache skipped for %s", target)
    return text
