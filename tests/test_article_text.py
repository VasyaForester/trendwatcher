"""Полный текст дочитывается до решения и не требуется для уже ясного шума."""

import unittest
from types import SimpleNamespace

from trendwatcher.enrichment.tagger import monitor_lane
from trendwatcher.ingestion.article_text import extract_article_text, reset_article_budget
from trendwatcher.relevance.classifier import _needs_llm, classify_document
from trendwatcher.relevance.scorer import apply_gates


class TestArticleExtract(unittest.TestCase):
    def test_prefers_article_paragraphs(self):
        html = """
        <html><body>
          <nav><p>Home</p></nav>
          <article>
            <p>The agent read a poisoned page.</p>
            <p>The page told it to exfiltrate the mailbox.</p>
          </article>
          <script>var x = 1;</script>
        </body></html>
        """
        text = extract_article_text(html)
        self.assertIn("poisoned page", text)
        self.assertIn("exfiltrate the mailbox", text)
        self.assertNotIn("var x", text)

    def test_budget_resets(self):
        reset_article_budget(3)
        from trendwatcher.ingestion import article_text

        self.assertEqual(article_text.budget_left(), 3)


class TestFullTextChangesTheDecision(unittest.TestCase):
    def test_snippet_is_not_enough_but_article_is(self):
        thin = SimpleNamespace(
            title="Researchers uncover a new attack on enterprise AI systems",
            summary="The write-up is on the vendor blog.",
            full_text=None,
            tags=[],
            source_name="Example",
            source_id="example",
            source_type="news",
            trust=0.6,
        )
        self.assertFalse(classify_document(thin, use_llm=False).in_feed())
        thin.full_text = (
            "The article demonstrates a prompt injection against the enterprise agent. "
            "A proof of concept makes the agent exfiltrate API credentials."
        )
        self.assertTrue(classify_document(thin, use_llm=False).in_feed())


class TestLlmRecall(unittest.TestCase):
    def _reject(self):
        return apply_gates(
            ai_security=0.1,
            breakthrough=0.1,
            novelty=0.1,
            attack_surface=0.1,
            importance=0.1,
            evidence=0.4,
            reason="no",
            attack_surfaces=[],
            source="heuristic",
        )

    def test_unknown_attack_on_a_top_source_still_asks(self):
        text = "Google describes how an internal Gemini deployment was abused"
        self.assertTrue(
            _needs_llm({}, text, self._reject(), "google_security")
        )

    def test_product_launch_does_not_ask(self):
        text = "Introducing Gemini, a flagship model with a 20% benchmark gain"
        self.assertFalse(_needs_llm({}, text, self._reject(), "google_security"))

    def test_plain_off_topic_does_not_ask(self):
        text = "The city council approved a new parking schedule for downtown"
        self.assertFalse(_needs_llm({}, text, self._reject(), "unit42"))


class TestMonitorLane(unittest.TestCase):
    def test_attack_and_abuse_stay_apart(self):
        attack = monitor_lane(
            "A poisoned tool description performs prompt injection against the agent",
            ["prompt_injection"],
            "news",
        )
        abuse = monitor_lane(
            "Police said a deepfake fraud campaign impersonated the CFO and stole $12 million.",
            ["deepfake_fraud"],
            "news",
        )
        research = monitor_lane("A new benchmark", [], "research")
        self.assertEqual(attack, "attack")
        self.assertEqual(abuse, "abuse")
        self.assertEqual(research, "research")


if __name__ == "__main__":
    unittest.main()
