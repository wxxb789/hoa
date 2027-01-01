"""Unit tests for skills/change-delivery/gdd-pr-land/scripts/pr-status.py and pr-merge-check.py enhancements."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load_script(name: str, filename: str):
    path = SCRIPTS / filename
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


PR_STATUS = _load_script("gdd_pr_status", "pr-status.py")
PR_MERGE = _load_script("gdd_pr_merge_check_ext", "pr-merge-check.py")


def _sample_graphql_payload(
    *,
    checks=None,
    threads=None,
    comments=None,
    checks_truncated=False,
    threads_truncated=False,
    comments_truncated=False,
):
    return {
        "data": {
            "repository": {
                "pullRequest": {
                    "state": "OPEN",
                    "isDraft": False,
                    "mergeable": "MERGEABLE",
                    "baseRefName": "main",
                    "headRefOid": "a" * 40,
                    "commits": {
                        "nodes": [
                            {
                                "commit": {
                                    "statusCheckRollup": {
                                        "contexts": {
                                            "pageInfo": {"hasNextPage": checks_truncated},
                                            "nodes": checks if checks is not None else [
                                                {
                                                    "__typename": "CheckRun",
                                                    "name": "test",
                                                    "status": "COMPLETED",
                                                    "conclusion": "SUCCESS",
                                                },
                                                {
                                                    "__typename": "StatusContext",
                                                    "context": "lint",
                                                    "state": "PENDING",
                                                },
                                            ],
                                        }
                                    }
                                }
                            }
                        ]
                    },
                    "reviewThreads": {
                        "pageInfo": {"hasNextPage": threads_truncated},
                        "nodes": threads if threads is not None else [
                            {
                                "id": "T1",
                                "isResolved": False,
                                "path": "src/a.py",
                                "line": 42,
                                "comments": {
                                    "nodes": [
                                        {"author": {"login": "reviewer"}, "body": "Fix null check"}
                                    ]
                                },
                            },
                            {
                                "id": "T2",
                                "isResolved": True,
                                "path": "src/b.py",
                                "line": 10,
                                "comments": {"nodes": []},
                            },
                        ],
                    },
                    "comments": {
                        "pageInfo": {"hasPreviousPage": comments_truncated},
                        "nodes": comments if comments is not None else [],
                    },
                }
            }
        }
    }


class PrStatusTests(unittest.TestCase):
    def test_parse_target_accepts_spec_and_flags_and_rejects_invalid(self) -> None:
        self.assertEqual(PR_STATUS.parse_target("octo/repo#42", None, None), ("octo", "repo", 42))
        self.assertEqual(PR_STATUS.parse_target(None, "octo/repo", 7), ("octo", "repo", 7))
        with self.assertRaises(PR_STATUS.PrStatusError):
            PR_STATUS.parse_target("octo/repo#42", "octo/repo", 42)
        with self.assertRaises(PR_STATUS.PrStatusError):
            PR_STATUS.parse_target("bad-spec", None, None)
        with self.assertRaises(PR_STATUS.PrStatusError):
            PR_STATUS.parse_target(None, "octo/repo", 0)

    def test_zero_overhead_omits_bot_review_by_default(self) -> None:
        payload = _sample_graphql_payload()
        summary = PR_STATUS.parse_pr_status(payload)
        self.assertNotIn("botReview", summary)
        self.assertEqual(summary["checks"]["total"], 2)
        self.assertEqual(summary["checks"]["passed"], 1)
        self.assertEqual(summary["checks"]["pending"], 1)
        self.assertEqual(summary["unresolvedThreads"]["count"], 1)
        table = PR_STATUS.format_table(summary)
        self.assertNotIn("BotReview:", table)

    def test_opt_in_bot_login_ignores_prose_quota_claims(self) -> None:
        comments = [
            {
                "author": {"login": "review-bot"},
                "body": '<!-- bot-review-state:v1 {"code_review": {"status": "completed", "commit_sha": "abcdef1234567"}} -->',
                "url": "https://example.invalid/c/1",
                "createdAt": "2026-12-01T10:00:00+00:00",
                "updatedAt": "2026-12-01T10:00:00+00:00",
            },
            {
                "author": {"login": "review-bot"},
                "body": "You have reached your usage limits for code reviews.",
                "url": "https://example.invalid/c/2",
                "createdAt": "2026-12-01T11:00:00+00:00",
                "updatedAt": "2026-12-01T11:00:00+00:00",
            },
        ]
        summary = PR_STATUS.parse_pr_status(
            _sample_graphql_payload(comments=comments), bot_login="review-bot"
        )
        review = summary["botReview"]
        self.assertNotIn("quotaLimited", review)
        self.assertEqual(review["state"]["code_review"]["status"], "completed")
        self.assertEqual(review["commentUrl"], comments[0]["url"])
        review = PR_STATUS.parse_pr_status(
            _sample_graphql_payload(comments=comments[1:]), bot_login="review-bot"
        )["botReview"]
        self.assertIsNone(review["state"])
        self.assertNotIn("quotaLimited", review)
        self.assertEqual(review["commentUrl"], comments[1]["url"])

    def test_main_cli_json_and_table(self) -> None:
        payload = _sample_graphql_payload()
        fake = SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")
        with patch.object(PR_STATUS.gdd_process, "run", return_value=fake) as mock_run:
            out = io.StringIO()
            with redirect_stdout(out):
                rc = PR_STATUS.main(["octo/repo#12"])
            self.assertEqual(rc, 0)
            parsed = json.loads(out.getvalue())
            self.assertEqual(parsed["state"], "OPEN")
            self.assertNotIn("botReview", parsed)
            # Without --bot-login, includeComments must be false (zero wire comment fetch)
            called_cmd = mock_run.call_args[0][0]
            self.assertIn("includeComments=false", called_cmd)

            out2 = io.StringIO()
            with redirect_stdout(out2):
                rc2 = PR_STATUS.main(["--repo", "octo/repo", "--pr", "12", "--bot-login", "review-bot", "--table"])
            self.assertEqual(rc2, 0)
            self.assertIn("Threads:   1 unresolved", out2.getvalue())
            called_cmd2 = mock_run.call_args[0][0]
            self.assertIn("includeComments=true", called_cmd2)


class PrMergeCheckSafeguardTests(unittest.TestCase):
    def test_supports_auto_merge_requires_thread_resolution_in_ruleset_or_classic(self) -> None:
        def fake_sh(responses):
            def _run(cmd, cwd=None):
                joined = " ".join(cmd)
                for key, val in responses.items():
                    if key in joined:
                        return json.dumps(val)
                raise PR_MERGE.GateError(f"unexpected cmd: {joined}")
            return _run

        # Ruleset has required_status_checks ONLY (no required_review_thread_resolution) -> False
        resp_missing_threads = {
            "repos/o/r -q .allow_auto_merge": True,
            "/rules/branches/main": [
                [{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "test"}]}}]
            ],
            "/branches/main/protection": {},
        }
        with patch.object(PR_MERGE, "sh", side_effect=fake_sh(resp_missing_threads)):
            self.assertFalse(PR_MERGE.supports_auto_merge(".", "o/r", "main"))

        # Ruleset has BOTH required_status_checks AND required_review_thread_resolution -> True
        resp_both = {
            "repos/o/r -q .allow_auto_merge": True,
            "/rules/branches/main": [
                [
                    {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "test"}]}},
                    {"type": "pull_request", "parameters": {"required_review_thread_resolution": True}},
                ]
            ],
        }
        with patch.object(PR_MERGE, "sh", side_effect=fake_sh(resp_both)):
            self.assertTrue(PR_MERGE.supports_auto_merge(".", "o/r", "main"))

        # Classic branch protection supplies both checks and conversation resolution -> True
        resp_classic = {
            "repos/o/r -q .allow_auto_merge": True,
            "/rules/branches/main": [],
            "/branches/main/protection": {
                "required_status_checks": {"contexts": ["test"]},
                "required_conversation_resolution": {"enabled": True},
            },
        }
        with patch.object(PR_MERGE, "sh", side_effect=fake_sh(resp_classic)):
            self.assertTrue(PR_MERGE.supports_auto_merge(".", "o/r", "main"))

    def test_retired_billing_flag_does_not_reach_the_gate(self) -> None:
        args = ["pr-merge-check.py", "7", "--verified-head", "a" * 40, "--gates-rc", "0",
                "--billing-blocked-local-verified"]
        with patch.object(sys, "argv", args), redirect_stderr(io.StringIO()), \
             patch.object(PR_MERGE.gdd_process, "run") as run, self.assertRaises(SystemExit) as raised:
            PR_MERGE.main()
        self.assertEqual(raised.exception.code, 2)
        run.assert_not_called()


class CrossModelGateTests(unittest.TestCase):
    def test_pr_merge_check_cross_model_gate_rejects_self_review_and_passes_distinct_models(self) -> None:
        # Off by default -> zero overhead (returns None, []).
        facts_off, reasons_off = PR_MERGE.evaluate_cross_model({"model": "alpha-model"}, None, require_cross_model=False)
        self.assertIsNone(facts_off)
        self.assertEqual(reasons_off, [])

        # Same model (even with provider prefix or effort suffix) -> blocked as self-review.
        facts_same, reasons_same = PR_MERGE.evaluate_cross_model(
            {"model": "prov-x/alpha-model:high"}, "alpha-model", require_cross_model=True,
        )
        self.assertFalse(facts_same["pass"])
        self.assertEqual(reasons_same, ["self-review"])

        # Distinct models -> passes cleanly.
        facts_diff, reasons_diff = PR_MERGE.evaluate_cross_model(
            {"model": "reviewer-model-v2"}, "author-model-v1", require_cross_model=True,
        )
        self.assertTrue(facts_diff["pass"])
        self.assertEqual(reasons_diff, [])

        # P2-3: @upstream suffix (either order with :effort) and req: prefix still detect self-review.
        for review_m, author_m in (
            ("prov/model-a@upstream:high", "model-a"),
            ("prov/model-a:high@upstream", "model-a"),
            ("req:model-a", "model-a"),
            ("req:prov/model-a@route1:medium", "prov2/model-a@route2:low"),
        ):
            facts_m, reasons_m = PR_MERGE.evaluate_cross_model(
                {"model": review_m}, author_m, require_cross_model=True,
            )
            self.assertFalse(facts_m["pass"], (review_m, author_m))
            self.assertEqual(reasons_m, ["self-review"], (review_m, author_m))

        # Empty / punctuation-only model strings must fail closed instead of matching each other.
        facts_empty_a, reasons_empty_a = PR_MERGE.evaluate_cross_model(
            {"model": "reviewer-v1"}, "req::high", require_cross_model=True,
        )
        self.assertFalse(facts_empty_a["pass"])
        self.assertEqual(reasons_empty_a, ["cross-model author missing"])

        facts_empty_r, reasons_empty_r = PR_MERGE.evaluate_cross_model(
            {"model": "@upstream"}, "author-v1", require_cross_model=True,
        )
        self.assertFalse(facts_empty_r["pass"])
        self.assertEqual(reasons_empty_r, ["cross-model review missing"])

        # --require-cross-model without --author-model fails closed.
        facts_no_author, reasons_no_author = PR_MERGE.evaluate_cross_model(
            {"model": "reviewer-v1"}, None, require_cross_model=True,
        )
        self.assertFalse(facts_no_author["pass"])
        self.assertEqual(reasons_no_author, ["cross-model author missing"])


if __name__ == "__main__":
    unittest.main()
