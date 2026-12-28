"""anchor_check fails closed when a judge returns no finite score for an anchor."""

import unittest

from hoa_cli.decisions import ReplayDecisionJudge
from hoa_cli.rubrics.mining import anchor_check

STAGE = {
    "mech_question": "kind",
    "score_question": "strength",
    "routine_labels": ["routine"],
    "novel_label": "workflow",
    "questions": [
        {"name": "kind", "type": "choice", "choices": [{"value": "workflow"}, {"value": "routine"}]},
        {"name": "strength", "type": "score", "levels": ["0", "1", "2", "3"]},
    ],
}


def _answers(kind: str, score: object) -> dict:
    return {"ok": True, "answers": {
        "kind": {"type": "choice", "value": kind, "probabilities": {kind: 1.0}},
        "strength": {"type": "score", "value": score},
    }}


class AnchorScoresTest(unittest.TestCase):
    def test_an_anchor_without_a_finite_score_fails_the_check_instead_of_crashing(self) -> None:
        for score in (None, "3", float("nan")):
            with self.subTest(score=score):
                judged = {"x": _answers("workflow", score), "y": _answers("routine", 0)}
                anchors = [{"id": "p", "text": "x", "expected": True},
                           {"id": "n", "text": "y", "expected": False}]
                judge = ReplayDecisionJudge(lambda _questions, text: judged[str(text)])
                report = anchor_check(STAGE, STAGE, anchors, judge)
                self.assertFalse(report["passed"])
                self.assertEqual(report["candidate"]["failed_anchors"], ["p"])
                self.assertIsNone(report["candidate"]["worst_case_gap"])


if __name__ == "__main__":
    unittest.main()
