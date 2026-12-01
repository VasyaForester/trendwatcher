"""TBSF-оценка исследований (arXiv) для TrendWatcher."""

from __future__ import annotations

import re
from datetime import date, datetime

from .scorer import DeterministicScorer, PaperInput, RepoInfo

_REPO_RX = re.compile(
    r"github\.com/[\w\-]+/[\w\-.]+"
    r"|gitlab\.com/[\w\-]+/[\w\-.]+"
    r"|huggingface\.co/[\w\-]+/[\w\-.]+",
    re.I,
)
_CODE_AVAILABLE_RX = re.compile(
    r"code (is )?(publicly )?available"
    r"|open[- ]source (code|implementation|release)"
    r"|our (code|implementation) (is|will be)"
    r"|artefacts? available"
    r"|artifact available",
    re.I,
)


def _repo_from_text(text: str) -> RepoInfo | None:
    """Эвристика по тексту: репозиторий / «code available» → частичный code-бонус."""
    has_link = bool(_REPO_RX.search(text))
    code_available = bool(_CODE_AVAILABLE_RX.search(text))
    if not has_link and not code_available:
        return None
    low = text.lower()
    license_name = None
    if re.search(r"\bmit license\b|licensed under mit", low):
        license_name = "MIT"
    elif re.search(r"apache[- ]2", low):
        license_name = "Apache-2.0"
    return RepoInfo(
        has_py=True,
        has_readme=has_link,
        has_deps=has_link
        and bool(re.search(r"requirements\.txt|pyproject\.toml|setup\.py|environment\.yml", low)),
        has_launch=has_link
        and bool(re.search(r"dockerfile|docker-compose|\.sh\b|makefile", low)),
        python_stack=bool(re.search(r"\bpython\b|pytorch|tensorflow|jupyter", low)),
        license=license_name,
        reproduction=bool(
            re.search(r"\breproduc|how to run|getting started|to reproduce\b", low)
        ),
        dataset_size=500 if re.search(r"dataset|benchmark|corpus", low) else 0,
        attack_types=3 if re.search(r"attack|jailbreak|injection|exploit", low) else 0,
    )


_ARTIFACT_STATUS = {
    "VERIFIED": "verified",
    "FOUND_NOT_VERIFIED": "found",
    "INACCESSIBLE": "unavailable",
    "NOT_FOUND": "absent",
}


def _repo_for_v2(summary: str, artifact):
    """Метаданные репозитория для P2/P5. Ссылка без списка файлов код не подтверждает."""
    from .artifacts import github_urls
    from .methodology import RepoInfo

    urls = github_urls(summary or "")
    url = (getattr(artifact, "url", None) or (urls[0] if urls else "")) if artifact or urls else ""
    if artifact is None:
        return None, url
    status = artifact.status or "absent"
    if status in {"unknown", "unavailable", "failed"}:
        return RepoInfo(broken_links=True), url
    if status != "verified":
        return None, url
    return RepoInfo(
        has_py=bool(artifact.has_code),
        has_ipynb=False,
        has_readme=bool(artifact.has_readme),
        has_deps=bool(artifact.has_deps),
        has_launch=bool(artifact.has_docker),
        license=artifact.license,
        dataset_size=1000 if artifact.has_data else 0,
        broken_links=False,
        execution_verified=False,
    ), url


def score_research_paper(
    title: str,
    summary: str,
    published_at: datetime | None,
    url: str = "",
    *,
    has_full_text: bool = False,
    artifact=None,
    network: bool = False,
) -> dict:
    """TBSF 2.0: Priority = Novelty×0.40 + PoC×0.35 + Relevance×0.20 + Freshness.

    Автоматический проход остаётся PROVISIONAL и не ставит PRIORITY_A.
    Код репозитория не запускается. `network` оставлен для совместимости вызова.
    """
    from .methodology import DeterministicScorer as MethodologyScorer
    from .methodology import PaperInput as MethodologyPaper

    del network  # проверка файлов приходит уже готовым artifact
    pub = published_at.date() if published_at else None
    repo, repo_url = _repo_for_v2(summary or "", artifact)
    paper = MethodologyPaper(
        title=title or "",
        text=summary or "",
        url=url or "",
        published=pub,
        repo=repo,
        repo_url=repo_url,
        full_text=bool(has_full_text),
    )
    result = MethodologyScorer().evaluate(paper, ref_date=date.today())
    report = result.report
    artifacts = report.get("artifacts") or {}
    attack = report.get("attack_analysis") or {}
    classification = report.get("classification") or {}
    vector = classification.get("primary_category") or ""
    return {
        "tbsf_score": result.priority,
        "tbsf_level": result.emoji,
        "tbsf_vector": vector[:32],
        "tbsf_rubric_version": "2.0.0",
        "poc_status": result.category,
        "research_value_score": result.novelty,
        "poc_confidence": result.confidence / 100,
        "artifact_status": _ARTIFACT_STATUS.get(artifacts.get("code_status") or "", "absent"),
        "artifact_url": artifacts.get("repository_url") or repo_url or "",
        "poc_families": [],
        "poc_family_labels": list((report.get("scope") or {}).get("target_components") or [])[:4],
        "poc_mechanism": classification.get("novelty_type") or "",
        "poc_score_breakdown": {
            "novelty": result.novelty,
            "poc": result.poc,
            "relevance": result.relevance,
            "freshness": result.freshness,
        },
        "evidence_coverage": {
            "limits": list(result.cap_notes)[:4],
            "uncertainties": list(result.uncertainties)[:3],
        },
        "artifact_checks": artifacts,
        "poc_hypothesis": attack.get("attack_mechanism") or "",
        "poc_requirements": [],
        "poc_observable_result": ", ".join(attack.get("demonstrated_impact") or []) or "unknown",
        "poc_missing_requirements": list(result.uncertainties)[:2],
        "priority_category": result.category,
        "new_attack_discovery": result.new_attack_discovery,
        "analysis_status": result.analysis_status,
    }


def score_research_paper_v32(
    title: str,
    summary: str,
    published_at: datetime | None,
    url: str = "",
) -> dict:
    """Старая формула 3.2.0. Автор и неподтверждённый GitHub входят в балл."""
    scorer = DeterministicScorer()
    pub = published_at.date() if published_at else None
    full_text = f"{title}\n{summary}"
    paper = PaperInput(
        title=title,
        text=summary,
        url=url,
        published=pub,
        venue_hint="arxiv",
        repo=_repo_from_text(full_text),
    )
    bd = scorer.evaluate(paper, ref_date=date.today())
    total = bd.total
    return {
        "tbsf_score": total,
        "tbsf_level": scorer.rating_emoji(total),
        "tbsf_vector": bd.topic_vector,
        "tbsf_rubric_version": "3.2.0",
    }
