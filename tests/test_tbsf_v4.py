"""TBSF 4.0: PoC важнее авторитета, ссылка не равна артефакту."""

import inspect
import json
import unittest
import urllib.error
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from trendwatcher.analytics.scoring import top_events
from trendwatcher.db import Base, Document, utcnow
from trendwatcher.tbsf.artifacts import ArtifactCheck, probe_github
from trendwatcher.tbsf.batch import apply_tbsf
from trendwatcher.tbsf.diversity import select_diverse
from trendwatcher.tbsf.poc import PocScorer
from trendwatcher.tbsf.service import score_research_paper_v32

GOLD = Path(__file__).parent / "tbsf" / "poc_gold.jsonl"


def load_gold():
    rows = []
    for line in GOLD.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def score_row(row, *, version="4"):
    published = None
    if row.get("published_days_ago") is not None:
        published = datetime.now() - timedelta(days=int(row["published_days_ago"]))
    artifact = None
    if row.get("artifact"):
        artifact = ArtifactCheck(**row["artifact"])
    if version == "3":
        return score_research_paper_v32(row["title"], row.get("text") or "", published)
    return PocScorer().evaluate(
        row["title"],
        row.get("text") or "",
        published,
        has_full_text=True,
        artifact=artifact,
    )


class TestPocOrdering(unittest.TestCase):
    def setUp(self):
        self.rows = {row["id"]: row for row in load_gold() if row.get("reviewed")}
        self.scored = {key: score_row(row) for key, row in self.rows.items()}

    def test_reproducible_poc_beats_famous_survey(self):
        poc = self.scored["02-tool-poison-poc"]["tbsf_score"]
        survey = self.scored["09-famous-survey"]["tbsf_score"]
        self.assertGreater(poc, survey)
        old_survey = score_row(self.rows["09-famous-survey"], version="3")["tbsf_score"]
        old_poc = score_row(self.rows["02-tool-poison-poc"], version="3")["tbsf_score"]
        self.assertGreater(old_survey, old_poc)

    def test_ready_poc_status_and_families(self):
        result = self.scored["02-tool-poison-poc"]
        self.assertEqual(result["poc_status"], "ready")
        self.assertIn("tool_protocol", result["poc_families"])
        self.assertGreaterEqual(result["poc_score_breakdown"]["artifacts"], 10)

    def test_missing_repo_and_dataset_are_not_confirmed(self):
        dead = self.scored["10-dead-github"]
        missing = self.scored["11-missing-dataset"]
        self.assertEqual(dead["artifact_status"], "failed")
        self.assertEqual(dead["poc_score_breakdown"]["artifacts"], 0)
        self.assertNotEqual(dead["poc_status"], "ready")
        self.assertEqual(missing["poc_score_breakdown"]["artifacts"], 0)
        self.assertLess(missing["tbsf_score"], self.scored["02-tool-poison-poc"]["tbsf_score"])

    def test_agents_without_security_stay_low(self):
        result = self.scored["14-agents-without-security"]
        self.assertLessEqual(result["poc_score_breakdown"]["relevance"], 3)
        self.assertEqual(result["poc_status"], "not_poc")
        self.assertGreater(
            self.scored["02-tool-poison-poc"]["tbsf_score"],
            result["tbsf_score"],
        )

    def test_old_working_poc_beats_fresh_concept(self):
        self.assertGreater(
            self.scored["12-old-working-poc"]["tbsf_score"],
            self.scored["13-fresh-concept"]["tbsf_score"],
        )
        self.assertEqual(self.scored["09-famous-survey"]["poc_score_breakdown"]["artifacts"], 0)

    def test_missing_full_text_lowers_confidence(self):
        row = self.rows["02-tool-poison-poc"]
        full = self.scored["02-tool-poison-poc"]
        short = PocScorer().evaluate(
            row["title"],
            row["text"][:220],
            None,
            has_full_text=False,
        )
        self.assertLess(short["poc_confidence"], full["poc_confidence"])
        self.assertLessEqual(short["poc_confidence"], 0.45)
        self.assertNotEqual(short["poc_status"], "ready")

    def test_unreviewed_corpus_rows_are_excluded(self):
        raw = load_gold()
        self.assertTrue(any(not row.get("reviewed") for row in raw))
        reviewed_ids = {row["id"] for row in raw if row.get("reviewed")}
        self.assertNotIn("corpus-contextual-jailbreak", reviewed_ids)


class TestArtifactProbe(unittest.TestCase):
    def test_network_error_is_unknown(self):
        class Opener:
            def open(self, request, timeout=None):
                raise urllib.error.URLError("timed out")

        check = probe_github(
            "https://github.com/example/unreachable",
            opener=Opener(),
            use_cache=False,
        )
        self.assertEqual(check.status, "unknown")

    def test_scorer_does_not_execute_code(self):
        import trendwatcher.tbsf.artifacts as artifacts
        import trendwatcher.tbsf.poc as poc

        source = inspect.getsource(artifacts) + inspect.getsource(poc)
        self.assertNotIn("subprocess", source)
        self.assertNotIn("os.system", source)
        rubric = PocScorer().rubric.raw
        self.assertFalse(rubric.get("execute_untrusted_code"))
        self.assertFalse(rubric.get("always_try_run"))


class TestDiversityAndRescore(unittest.TestCase):
    def test_soft_quota_prefers_another_mechanism(self):
        papers = [
            {"title": "a", "tbsf_score": 80, "poc_mechanism": "plain_prompt_injection"},
            {"title": "b", "tbsf_score": 79, "poc_mechanism": "plain_prompt_injection"},
            {"title": "c", "tbsf_score": 78, "poc_mechanism": "plain_prompt_injection"},
            {"title": "d", "tbsf_score": 70, "poc_mechanism": "memory_poisoning"},
        ]
        picked = [p["title"] for p in select_diverse(papers, 3, max_per_mechanism=2, near_score=12)]
        self.assertIn("d", picked)
        self.assertLess(picked.index("d"), 3)

    def test_rescore_replaces_legacy_score(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            doc = Document(
                source_id="arxiv",
                source_name="arXiv",
                source_type="research",
                doc_type="research",
                url="https://arxiv.org/abs/2610.22222",
                title="A discussion of prompt injection",
                summary="This paper discusses prompt injection as a general risk for large language model chatbots. We review known issues. There is no experiment.",
                published_at=utcnow() - timedelta(days=3),
                tbsf_score=95,
                tbsf_level="🔴",
                tbsf_vector="agent_security",
                tbsf_rubric_version="3.2.0",
                tags_json="[]",
                entities_json="[]",
            )
            session.add(doc)
            session.commit()
            apply_tbsf(doc, fetch_body=False)
            session.commit()
            self.assertEqual(doc.tbsf_rubric_version, "2.0.0")
            self.assertNotEqual(doc.tbsf_score, 95)
            self.assertLessEqual(doc.tbsf_score, 49)
            self.assertTrue(doc.tbsf_detail_json)
            again = doc.tbsf_score
            apply_tbsf(doc, fetch_body=False)
            self.assertEqual(doc.tbsf_score, again)
            rows = top_events(session, days=7, limit=10)
            self.assertEqual([row["tbsf_rubric_version"] for row in rows], ["2.0.0"])


if __name__ == "__main__":
    unittest.main()
