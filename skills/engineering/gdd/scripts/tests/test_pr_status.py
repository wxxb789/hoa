"""Unit tests for skills/engineering/gdd/scripts/pr-status.py and pr-merge-check.py enhancements."""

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

    def test_opt_in_bot_login_parses_state_and_quota(self) -> None:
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
        self.assertIn("botReview", summary)
        self.assertTrue(summary["botReview"]["quotaLimited"])
        self.assertEqual(summary["botReview"]["state"]["code_review"]["status"], "completed")
        table = PR_STATUS.format_table(summary)
        self.assertIn("BotReview: login=review-bot", table)
        self.assertIn("quotaLimited=true", table)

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

    def test_billing_blocked_run_validation_strict_guards(self) -> None:
        valid_run = {
            "id": 101,
            "app": {"slug": "github-actions"},
            "started_at": "2026-12-01T10:00:00+00:00",
            "completed_at": "2026-12-01T10:00:04+00:00",
        }
        valid_ann = [
            {
                "path": ".github",
                "message": "The job was not started because recent account payments have failed or your spending limit needs to be increased.",
            }
        ]
        valid_job = {"runner_id": 0, "steps": []}

        ok, _ = PR_MERGE.is_billing_blocked_run(valid_run, valid_ann, valid_job)
        self.assertTrue(ok)

        # Exceeds 15s runtime -> rejected
        slow_run = dict(valid_run, completed_at="2026-12-01T10:00:30+00:00")
        ok, detail = PR_MERGE.is_billing_blocked_run(slow_run, valid_ann, valid_job)
        self.assertFalse(ok)
        self.assertIn("exceeds", detail)

        # Non-empty steps -> real job ran -> rejected
        ok, detail = PR_MERGE.is_billing_blocked_run(valid_run, valid_ann, {"runner_id": 0, "steps": [{"name": "test"}]})
        self.assertFalse(ok)
        self.assertIn("non-empty steps", detail)

        # Non-platform annotation path -> code/test failure -> rejected
        ok, detail = PR_MERGE.is_billing_blocked_run(
            valid_run,
            [{"path": "src/app.py", "message": "spending limit exceeded"}],
            valid_job,
        )
        self.assertFalse(ok)
        self.assertIn("code/test annotation", detail)

        # Non-billing annotation -> rejected
        ok, _ = PR_MERGE.is_billing_blocked_run(
            valid_run,
            [{"path": ".github", "message": "Process completed with exit code 1."}],
            valid_job,
        )
        self.assertFalse(ok)

    def test_billing_blocked_cli_requires_verified_head_and_zero_gates_rc(self) -> None:
        head = "a" * 40
        err = io.StringIO()
        with patch.object(sys, "argv", ["pr-merge-check.py", "7", "--billing-blocked-local-verified", "--gates-rc", "0"]), redirect_stderr(err):
            self.assertEqual(PR_MERGE.main(), 2)
        self.assertIn("--verified-head", err.getvalue())

        err2 = io.StringIO()
        with patch.object(sys, "argv", ["pr-merge-check.py", "7", "--billing-blocked-local-verified", "--verified-head", head, "--gates-rc", "1"]), redirect_stderr(err2):
            self.assertEqual(PR_MERGE.main(), 2)
        self.assertIn("--gates-rc 0", err2.getvalue())

    def test_verify_billing_blocked_ci_never_bypasses_pending_checks(self) -> None:
        ok, detail = PR_MERGE.verify_billing_blocked_ci(
            "o",
            "r",
            "a" * 40,
            ".",
            {"total": 2, "ok": 0, "pending": 1, "failing": 1},
            head_verified=True,
            gates_rc=0,
        )
        self.assertFalse(ok)
        self.assertEqual(detail, "checks pending")

    def test_billing_blocked_rejects_missing_app_and_reversed_timestamps(self) -> None:
        valid_ann = [
            {
                "path": ".github",
                "message": "The job was not started because recent account payments have failed.",
            }
        ]
        valid_job = {"runner_id": 0, "steps": []}

        # Missing/null app or null slug must fail closed
        for bad_app in (None, {}, {"slug": None}, {"slug": "other-ci"}):
            run = {
                "id": 102,
                "app": bad_app,
                "started_at": "2026-12-01T10:00:00+00:00",
                "completed_at": "2026-12-01T10:00:04+00:00",
            }
            ok, detail = PR_MERGE.is_billing_blocked_run(run, valid_ann, valid_job)
            self.assertFalse(ok, f"expected reject for app={bad_app!r}")
            self.assertIn("non-Actions check app", detail)

        # Reversed timestamps (completed_at < started_at) must fail closed
        reversed_run = {
            "id": 103,
            "app": {"slug": "github-actions"},
            "started_at": "2026-12-01T10:00:10+00:00",
            "completed_at": "2026-12-01T10:00:05+00:00",
        }
        ok, detail = PR_MERGE.is_billing_blocked_run(reversed_run, valid_ann, valid_job)
        self.assertFalse(ok)
        self.assertIn("timestamps", detail)

    def test_verify_billing_blocked_ci_blocks_status_context_startup_failure_and_paginated_annotations(self) -> None:
        head = "a" * 40
        billing_run = {
            "id": 1001,
            "name": "test",
            "status": "completed",
            "conclusion": "failure",
            "app": {"slug": "github-actions"},
            "started_at": "2026-12-01T10:00:00+00:00",
            "completed_at": "2026-12-01T10:00:03+00:00",
        }
        billing_ann = [
            {
                "path": ".github",
                "message": "The job was not started because recent account payments have failed.",
            }
        ]
        billing_job = {"runner_id": 0, "steps": []}

        def run_with_mocks(statuses, check_runs, annotations_pages, checks_summary):
            def fake_sh(cmd, cwd=None):
                joined = " ".join(cmd)
                if f"/commits/{head}/status" in joined:
                    return json.dumps([{"statuses": statuses}])
                if f"/commits/{head}/check-runs" in joined:
                    return json.dumps([{"check_runs": check_runs}])
                if "/annotations" in joined:
                    self.assertIn("--paginate", cmd)
                    self.assertIn("--slurp", cmd)
                    return json.dumps(annotations_pages)
                raise AssertionError(f"unexpected sh: {cmd}")

            def fake_sh_raw(cmd, cwd=None):
                if "/actions/jobs/" in " ".join(cmd):
                    return 0, json.dumps(billing_job), ""
                raise AssertionError(f"unexpected sh_raw: {cmd}")

            with patch.object(PR_MERGE, "sh", side_effect=fake_sh), patch.object(
                PR_MERGE, "sh_raw", side_effect=fake_sh_raw
            ):
                return PR_MERGE.verify_billing_blocked_ci(
                    "o", "r", head, ".", checks_summary, head_verified=True, gates_rc=0
                )

        # 1. Failing external StatusContext + 1 billing-blocked check-run -> BLOCKED
        ok, detail = run_with_mocks(
            statuses=[{"context": "external-ci", "state": "failure"}],
            check_runs=[billing_run],
            annotations_pages=[billing_ann],
            checks_summary={"total": 2, "ok": 0, "pending": 0, "failing": 2},
        )
        self.assertFalse(ok)
        self.assertIn("StatusContext", detail)

        # 2. startup_failure check-run alongside billing-blocked check-run -> BLOCKED
        startup_fail = dict(billing_run, id=1002, name="lint", conclusion="startup_failure")
        ok, detail = run_with_mocks(
            statuses=[],
            check_runs=[billing_run, startup_fail],
            annotations_pages=[[{"path": ".github", "message": "Invalid workflow file"}]],
            checks_summary={"total": 2, "ok": 0, "pending": 0, "failing": 2},
        )
        self.assertFalse(ok)

        # 3. Non-completed check-run on head -> BLOCKED
        in_progress = dict(billing_run, id=1003, name="build", status="in_progress", conclusion=None)
        ok, detail = run_with_mocks(
            statuses=[],
            check_runs=[billing_run, in_progress],
            annotations_pages=[billing_ann],
            checks_summary={"total": 2, "ok": 0, "pending": 0, "failing": 1},
        )
        self.assertFalse(ok)
        self.assertIn("not completed", detail)

        # 4. Count mismatch (check-runs=1 vs rollup failing=2) -> BLOCKED
        ok, detail = run_with_mocks(
            statuses=[],
            check_runs=[billing_run],
            annotations_pages=[billing_ann],
            checks_summary={"total": 2, "ok": 0, "pending": 0, "failing": 2},
        )
        self.assertFalse(ok)
        self.assertIn("count mismatch", detail)

        # 5. Page 2 code/test annotation hides behind page 1 billing annotation -> BLOCKED
        ok, detail = run_with_mocks(
            statuses=[],
            check_runs=[billing_run],
            annotations_pages=[billing_ann, [{"path": "src/app.py", "message": "AssertionError"}]],
            checks_summary={"total": 1, "ok": 0, "pending": 0, "failing": 1},
        )
        self.assertFalse(ok)
        self.assertIn("code/test annotation", detail)

        # 6. Exact parity + clean StatusContext + paginated billing annotations -> PASS
        ok, detail = run_with_mocks(
            statuses=[{"context": "external-ci", "state": "success"}],
            check_runs=[billing_run],
            annotations_pages=[billing_ann],
            checks_summary={"total": 2, "ok": 1, "pending": 0, "failing": 1},
        )
        self.assertTrue(ok, detail)
        self.assertIn("1 billing-blocked", detail)

    def test_print_human_displays_billing_override(self) -> None:
        facts = {
            "pr_state": {"state": "OPEN", "draft": False, "open": True},
            "head": {"remote": "a" * 40, "verified": "a" * 40, "mode": "verified", "match": True},
            "checks": {"total": 1, "ok": 0, "pending": 0, "failing": 1, "pass": True},
            "billing_blocked_override": {"verified": True, "detail": "1 billing-blocked check-run(s) verified on aaaaaaa"},
            "gates": {"status": "PASS", "rc": 0, "ts": "2026-12-01T10:00:00+00:00"},
            "verdict": "MERGE-OK",
        }
        out = io.StringIO()
        with redirect_stdout(out):
            PR_MERGE.print_human(facts, [])
        self.assertIn("billing_override: verified (1 billing-blocked check-run(s) verified on aaaaaaa)", out.getvalue())


if __name__ == "__main__":
    unittest.main()
