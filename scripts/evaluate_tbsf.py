"""Сравнение TBSF 3.2 и 4.0 на размеченной выборке.

Неразмеченные строки (reviewed=false) в метрики не входят.
Веса 4.0 — стартовые, этот скрипт их не подбирает.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from trendwatcher.tbsf.artifacts import ArtifactCheck
from trendwatcher.tbsf.diversity import select_diverse
from trendwatcher.tbsf.poc import PocScorer
from trendwatcher.tbsf.service import score_research_paper_v32

GOLD = ROOT / "tests" / "tbsf" / "poc_gold.jsonl"


def load_rows() -> list[dict]:
    return [json.loads(line) for line in GOLD.read_text(encoding="utf-8").splitlines() if line.strip()]


def score_row(row: dict, version: str) -> dict:
    published = None
    if row.get("published_days_ago") is not None:
        published = datetime.now() - timedelta(days=int(row["published_days_ago"]))
    if version == "3.2.0":
        return score_research_paper_v32(row["title"], row.get("text") or "", published)
    artifact = ArtifactCheck(**row["artifact"]) if row.get("artifact") else None
    return PocScorer().evaluate(
        row["title"],
        row.get("text") or "",
        published,
        has_full_text=bool(row.get("text")),
        artifact=artifact,
    )


def precision_at(ranked: list[dict], k: int) -> float | None:
    head = ranked[:k]
    if not head:
        return None
    return sum(1 for row in head if row["poc_fit"]) / len(head)


def recall_at(ranked: list[dict], k: int, positives: int) -> float | None:
    if not positives:
        return None
    hit = sum(1 for row in ranked[:k] if row["poc_fit"])
    return hit / positives


def report(version: str, ranked: list[dict]) -> dict:
    positives = [row for row in ranked if row["poc_fit"]]
    priority = [row for row in ranked if row["result"]["tbsf_score"] >= 70]
    verified = [
        row for row in ranked[:10]
        if row["result"].get("artifact_status") == "verified"
    ]
    diverse = select_diverse(
        [{**row["result"], "id": row["id"], "poc_fit": row["poc_fit"]} for row in ranked],
        10,
    )
    families = []
    for row in diverse:
        families.extend(row.get("poc_families") or [])
    return {
        "version": version,
        "precision_at_5": precision_at(ranked, 5),
        "precision_at_10": precision_at(ranked, 10),
        "recall_at_10": recall_at(ranked, 10, len(positives)),
        "priority_poc_share": (
            sum(1 for row in priority if row["poc_fit"]) / len(priority) if priority else None
        ),
        "top10_verified_share": len(verified) / min(10, len(ranked)),
        "top10_families": sorted(set(families)),
        "family_counts": dict(Counter(families)),
        "order": [
            {
                "id": row["id"],
                "score": row["result"]["tbsf_score"],
                "poc_fit": row["poc_fit"],
                "status": row["result"].get("poc_status"),
                "vector": row["result"].get("tbsf_vector"),
            }
            for row in ranked
        ],
    }


def main() -> None:
    reviewed = [row for row in load_rows() if row.get("reviewed")]
    skipped = [row["id"] for row in load_rows() if not row.get("reviewed")]
    out = {"skipped_unreviewed": skipped, "n_reviewed": len(reviewed), "versions": []}
    for version in ("3.2.0", "4.0.0"):
        scored = []
        for row in reviewed:
            result = score_row(row, version)
            scored.append({**row, "result": result})
        scored.sort(key=lambda row: row["result"]["tbsf_score"], reverse=True)
        out["versions"].append(report(version, scored))
    json.dump(out, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
