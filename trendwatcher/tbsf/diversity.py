"""Мягкое разнообразие выдачи. Исходный балл статьи не меняется."""

from __future__ import annotations

from collections import Counter


def mechanism_of(paper: dict) -> str:
    return (
        paper.get("poc_mechanism")
        or (paper.get("poc_families") or ["unknown"])[0]
        or "unknown"
    )


def select_diverse(
    papers: list[dict],
    limit: int,
    *,
    max_per_mechanism: int = 2,
    near_score: int = 12,
    score_key: str = "tbsf_score",
) -> list[dict]:
    """Сначала разные механизмы, если они сопоставимы по баллу.

    Квота не выбрасывает статью: когда других механизмов не осталось,
    хвост добирается по исходному баллу.
    """
    remaining = sorted(papers, key=lambda p: p.get(score_key) or 0, reverse=True)
    selected: list[dict] = []
    counts: Counter[str] = Counter()

    def eligible(pool: list[dict]) -> list[tuple[int, dict]]:
        out = []
        for i, paper in enumerate(pool):
            if counts[mechanism_of(paper)] < max_per_mechanism:
                out.append((i, paper))
        return out

    while remaining and len(selected) < limit:
        options = eligible(remaining)
        if not options:
            break
        pick = options[0][0]
        best_score = options[0][1].get(score_key) or 0
        if selected:
            last = mechanism_of(selected[-1])
            for i, paper in options:
                mech = mechanism_of(paper)
                if mech == last:
                    continue
                if best_score - (paper.get(score_key) or 0) <= near_score:
                    pick = i
                    break
        chosen = remaining.pop(pick)
        counts[mechanism_of(chosen)] += 1
        selected.append(chosen)

    if len(selected) < limit:
        for paper in remaining:
            selected.append(paper)
            if len(selected) >= limit:
                break
    return selected
