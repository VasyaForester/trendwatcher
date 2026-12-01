"""Блок TBSF: в выдаче только статьи не старше 7 дней."""

import unittest
from datetime import timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from trendwatcher.analytics.scoring import TBSF_TOP_DAYS, top_events
from trendwatcher.db import Base, Document, utcnow


def _paper(title: str, url: str, published_at, score: int) -> Document:
    return Document(
        source_id="arxiv",
        source_name="arXiv",
        source_type="research",
        doc_type="research",
        url=url,
        title=title,
        summary="",
        published_at=published_at,
        tbsf_score=score,
        tbsf_level="🟡",
        tbsf_vector="tool_protocol",
        tbsf_rubric_version="2.0.0",
        poc_status="RESERVE",
        tags_json="[]",
        entities_json="[]",
    )


class TestTbsfTopWindow(unittest.TestCase):
    def test_window_is_seven_days(self):
        self.assertEqual(TBSF_TOP_DAYS, 7)

    def test_drops_papers_older_than_window(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        now = utcnow()
        with Session(engine) as session:
            session.add_all([
                _paper(
                    "Fresh paper",
                    "https://arxiv.org/abs/2610.10001",
                    now - timedelta(days=2),
                    70,
                ),
                _paper(
                    "Old paper",
                    "https://arxiv.org/abs/2610.10002",
                    now - timedelta(days=8),
                    99,
                ),
            ])
            session.commit()
            rows = top_events(session, limit=15)
        self.assertEqual([row["title"] for row in rows], ["Fresh paper"])


if __name__ == "__main__":
    unittest.main()
