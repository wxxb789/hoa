"""Unit tests for land-queue.py (serial landing queue, gates, review binding, auto-merge, locking)."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(SCRIPTS))
import gdd_process

spec = importlib.util.spec_from_file_location("land_queue", SCRIPTS / "land-queue.py")
assert spec is not None and spec.loader is not None
lq = importlib.util.module_from_spec(spec)
sys.modules["land_queue"] = lq
spec.loader.exec_module(lq)

HEAD_A = "a" * 40
HEAD_B = "b" * 40

GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


def git(repo: Path, *args: str) -> str:
    return gdd_process.run(
        ["git", "-C", str(repo), *args],
        env=GIT_ENV,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


class LandQueueLogicTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="gdd-lq-", ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        self.wt = self.tmp / "wt"
        self.wt.mkdir()
        self.report = self.tmp / "report.md"
        self.report.write_text("No findings.\n", encoding="utf-8")

    def test_preconditions_reject_missing_empty_unicode_or_missing_verdict_and_sha(self) -> None:
        base = lq.QueueEntry(
            pr=10,
            worktree=str(self.wt),
            goal="0010",
            report=str(self.tmp / "missing.md"),
            reviewed_head=HEAD_A,
            findings=False,
            blocking_findings=False,
            model="m1",
            provider="p1",
        )
        with self.assertRaisesRegex(lq.QueueError, "not found"):
            lq.validate_entry_preconditions(base)

        empty = self.tmp / "empty.md"
        empty.write_text("   \n", encoding="utf-8")
        base.report = str(empty)
        with self.assertRaisesRegex(lq.QueueError, "empty"):
            lq.validate_entry_preconditions(base)

        escaped = self.tmp / "escaped.md"
        escaped.write_text(r"bad \u003c escape", encoding="utf-8")
        base.report = str(escaped)
        with self.assertRaisesRegex(lq.QueueError, r"\\uXXXX"):
            lq.validate_entry_preconditions(base)

        base.report = str(self.report)
        base.findings = None
        with self.assertRaisesRegex(lq.QueueError, "findings verdict"):
            lq.validate_entry_preconditions(base)

        base.findings = False
        base.blocking_findings = None
        with self.assertRaisesRegex(lq.QueueError, "blocking verdict"):
            lq.validate_entry_preconditions(base)

        base.blocking_findings = True
        with self.assertRaisesRegex(lq.QueueError, "requires findings=true"):
            lq.validate_entry_preconditions(base)

        base.findings = True
        base.reviewed_head = "short"
        with self.assertRaisesRegex(lq.QueueError, "reviewed_head"):
            lq.validate_entry_preconditions(base)

        base.blocking_findings = False
        base.reviewed_head = HEAD_A
        lq.validate_entry_preconditions(base)

    def test_starvation_hold_gives_exclusive_lane_to_pending_pr(self) -> None:
        e1 = lq.QueueEntry(
            pr=1,
            worktree=str(self.wt),
            goal="g1",
            state="pending",
            pending_attempts=3,
            pending_since=100.0,
            last_attempt_at=100.0,
        )
        e2 = lq.QueueEntry(pr=2, worktree=str(self.wt), goal="g2", pending_attempts=0, last_attempt_at=0.0)
        self.assertIsNone(
            lq.select_next_entry([e1, e2], now=200.0, retry_interval=300.0, starve_threshold=3)
        )
        picked = lq.select_next_entry([e1, e2], now=500.0, retry_interval=300.0, starve_threshold=3)
        self.assertIs(picked, e1)
        # Once no-progress deadline is exceeded and e1 is in cooldown, the lane is released to e2.
        e1.last_attempt_at = 1900.0
        released = lq.select_next_entry(
            [e1, e2],
            now=2000.0,
            retry_interval=300.0,
            starve_threshold=3,
            no_progress_deadline=1800.0,
        )
        self.assertIs(released, e2)

    def test_resolve_configured_gates_rejects_untrusted_worktree_override(self) -> None:
        (self.wt / ".git").mkdir()
        repo_cfg = self.wt / ".hoa" / "skills.toml"
        repo_cfg.parent.mkdir(parents=True)
        repo_cfg.write_text('[gdd]\nGDD_GATES = \'["true"]\'\n', encoding="utf-8")
        cfg_root = self.tmp / "cfg"
        (cfg_root / "hoa").mkdir(parents=True)
        (cfg_root / "hoa" / "skills.toml").write_text('[gdd]\ngates = ["pytest"]\n', encoding="utf-8")
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(cfg_root)}, clear=False):
            with self.assertRaisesRegex(lq.skill_config.ConfigError, "operator-only"):
                lq.resolve_configured_gates(None, repo=self.wt)

    def test_blocked_never_resets_counter_and_escalates(self) -> None:
        e = lq.QueueEntry(pr=330, worktree=str(self.wt), goal="g330")

        def always_blocked(_entry, **_kw):
            return "blocked", "marker unknown"

        for i in range(1, 3):
            picked, msg, persist = lq.process_one_cycle(
                [e],
                now=float(i * 400),
                retry_interval=300.0,
                starve_threshold=3,
                max_blocked_attempts=3,
                attempter=always_blocked,
            )
            self.assertIs(picked, e)
            self.assertTrue(persist)
            self.assertEqual(e.blocked_attempts, i)
            self.assertEqual(e.state, "queued")
            self.assertIn(f"blocked {i}/3", msg)

        picked, msg, persist = lq.process_one_cycle(
            [e],
            now=1200.0,
            retry_interval=300.0,
            starve_threshold=3,
            max_blocked_attempts=3,
            attempter=always_blocked,
        )
        self.assertIs(picked, e)
        self.assertTrue(persist)
        self.assertEqual(e.blocked_attempts, 3)
        self.assertEqual(e.state, "blocked")
        self.assertIn("escalated", msg)
        self.assertIsNone(
            lq.select_next_entry([e], now=5000.0, retry_interval=300.0, starve_threshold=3)
        )

    def test_dry_run_never_persists_or_mutates_entry_state(self) -> None:
        e = lq.QueueEntry(pr=55, worktree=str(self.wt), goal="g55", state="queued")

        def ok_dry(_entry, **_kw):
            return "dry_run", "dry-run MERGE-OK at aaaaaaaaaaaa"

        picked, msg, persist = lq.process_one_cycle(
            [e],
            now=1000.0,
            retry_interval=300.0,
            starve_threshold=3,
            max_blocked_attempts=3,
            attempter=ok_dry,
            dry_run=True,
        )
        self.assertIs(picked, e)
        self.assertFalse(persist)
        self.assertEqual(e.state, "queued")
        self.assertEqual(e.last_attempt_at, 0.0)
        self.assertIn("DRY-RUN #55", msg)

    def test_reconcile_and_save_preserves_concurrently_enqueued_entries(self) -> None:
        qfile = self.tmp / "q.json"
        e1 = lq.QueueEntry(pr=1, worktree=str(self.wt), goal="g1", enqueued_at="t1")
        lq.save_queue(qfile, [e1])
        # Simulate another process enqueuing PR #2 while PR #1 is mid-attempt.
        e2 = lq.QueueEntry(pr=2, worktree=str(self.wt), goal="g2", enqueued_at="t2")
        lq.save_queue(qfile, [e1, e2])

        e1_updated = lq.QueueEntry(pr=1, worktree=str(self.wt), goal="g1", enqueued_at="t1", state="landed")
        lq.reconcile_and_save_entry(qfile, e1_updated)

        final = lq.load_queue(qfile)
        self.assertEqual([(e.pr, e.state) for e in final], [(1, "landed"), (2, "queued")])

    def test_attempt_stops_manual_when_head_differs_from_reviewed_head(self) -> None:
        e = lq.QueueEntry(
            pr=77,
            worktree=str(self.wt),
            goal="g77",
            report=str(self.report),
            reviewed_head=HEAD_A,
            findings=False,
            blocking_findings=False,
            model="m1",
            provider="p1",
            verified_head=HEAD_B,
            gates_rc=0,
        )
        with (
            mock.patch.object(lq, "catchup_worktree", return_value=("caught-up", HEAD_B[:12])),
            mock.patch.object(lq, "_run", return_value=(0, HEAD_B + "\n", "")),
        ):
            outcome, detail = lq.attempt_land_entry(e)
        self.assertEqual(outcome, "manual")
        self.assertIn("differs from reviewed_head", detail)

    def test_attempt_forwards_dirty_findings_and_runs_local_gates(self) -> None:
        e = lq.QueueEntry(
            pr=78,
            worktree=str(self.wt),
            goal="g78",
            report=str(self.report),
            reviewed_head=HEAD_A,
            findings=True,
            blocking_findings=True,
            model="m1",
            provider="p1",
            gates=["python -c pass"],
        )
        calls = []

        def fake_run(argv, cwd=None):
            calls.append(argv)
            if argv[:3] == ["git", "-C", str(self.wt)]:
                return 0, HEAD_A + "\n", ""
            if any("review-evidence.py" in str(a) for a in argv):
                self.assertIn("--findings", argv)
                self.assertEqual(argv[argv.index("--findings") + 1], "true")
                self.assertIn("--blocking-findings", argv)
                self.assertEqual(argv[argv.index("--blocking-findings") + 1], "true")
                return 0, "", ""
            if argv[:3] == ["gh", "pr", "comment"]:
                return 0, "", ""
            if argv == ["python", "-c", "pass"]:
                return 1, "", "lint failed"
            raise AssertionError(f"unexpected call: {argv}")

        with (
            mock.patch.object(lq, "catchup_worktree", return_value=("clean", "up to date")),
            mock.patch.object(lq, "_run", side_effect=fake_run),
        ):
            outcome, detail = lq.attempt_land_entry(e)
        self.assertEqual(outcome, "blocked")
        self.assertIn("exited 1", detail)

    def test_attempt_refuses_without_local_gates_or_matching_verified_head(self) -> None:
        e = lq.QueueEntry(
            pr=79,
            worktree=str(self.wt),
            goal="g79",
            allow_no_machine_review=True,
            verified_head=HEAD_A,
            gates_rc=0,
        )
        with (
            mock.patch.object(lq, "catchup_worktree", return_value=("caught-up", HEAD_B[:12])),
            mock.patch.object(lq, "_run", return_value=(0, HEAD_B + "\n", "")),
        ):
            outcome, detail = lq.attempt_land_entry(e)
        self.assertEqual(outcome, "manual")
        self.assertIn("no local gate commands or verified gate result", detail)

    def test_queued_auto_polls_live_pr_and_closes_once_merged(self) -> None:
        e = lq.QueueEntry(
            pr=88,
            worktree=str(self.wt),
            goal="g88",
            allow_no_machine_review=True,
            state="queued_auto",
            queued_head=HEAD_A,
            post_land="close-goal",
        )
        merged_view = json.dumps({
            "state": "MERGED",
            "headRefOid": HEAD_A,
            "mergeCommit": {"oid": "c" * 40},
            "autoMergeRequest": None,
        })
        seen = []

        def fake_run(argv, cwd=None):
            seen.append(argv)
            if argv[:3] == ["gh", "pr", "view"]:
                return 0, merged_view, ""
            if argv[0] == "close-goal":
                return 0, "closed", ""
            raise AssertionError(f"unexpected call: {argv}")

        with mock.patch.object(lq, "_run", side_effect=fake_run):
            outcome, detail = lq.attempt_land_entry(e)
        self.assertEqual(outcome, "landed")
        self.assertIn("merged cccccccccccc", detail)
        self.assertEqual(e.merge_commit, "c" * 40)
        self.assertFalse(any("pr-merge-check.py" in str(a) for cmd in seen for a in cmd))

    def test_queued_auto_dry_run_skips_close_and_cleanup(self) -> None:
        e = lq.QueueEntry(
            pr=89,
            worktree=str(self.wt),
            goal="g89",
            allow_no_machine_review=True,
            state="queued_auto",
            queued_head=HEAD_A,
        )
        merged_view = json.dumps({
            "state": "MERGED",
            "headRefOid": HEAD_A,
            "mergeCommit": {"oid": "c" * 40},
            "autoMergeRequest": None,
        })

        def fake_run(argv, cwd=None):
            if argv[:3] == ["gh", "pr", "view"]:
                return 0, merged_view, ""
            raise AssertionError(f"unexpected mutating call during dry-run: {argv}")

        with mock.patch.object(lq, "_run", side_effect=fake_run):
            outcome, detail = lq.attempt_land_entry(e, dry_run=True)
        self.assertEqual(outcome, "dry_run")
        self.assertIn("auto-merge completed cccccccccccc", detail)

    def _installed(self, root: str, *, gdd: bool) -> tuple[Path, list[str]]:
        """A flat skills root: gdd-pr-land's scripts folder and the close command of a sibling gdd."""
        scripts = self.tmp / root / "gdd-pr-land" / "scripts"
        scripts.mkdir(parents=True)
        gdd_cli = self.tmp / root / "gdd" / "scripts" / "gdd.py"
        if gdd:
            gdd_cli.parent.mkdir(parents=True)
            gdd_cli.touch()
        return scripts, [sys.executable, "-B", str(gdd_cli), "close"]

    def _merge_with_hook(
        self, hook: str | None, env: dict[str, str], scripts: Path
    ) -> tuple[str, str, list[list[str]]]:
        entry = lq.QueueEntry(
            pr=91, worktree=str(self.wt), goal="g91", state="queued_auto", queued_head=HEAD_A,
            post_land=hook,
        )
        view = json.dumps({"state": "MERGED", "headRefOid": HEAD_A, "mergeCommit": {"oid": "c" * 40}})
        seen: list[list[str]] = []

        def fake_run(argv, cwd=None):
            if argv[:3] == ["gh", "pr", "view"]:
                return 0, view, ""
            if argv[0] == "git":
                return 0, HEAD_B + "\n", ""
            seen.append(argv)
            if argv[0] == "broken-hook":
                return 3, "", "ledger busy"
            if argv[0] == "absent-hook":
                raise FileNotFoundError(argv[0])
            return 0, "", ""

        clean = {"XDG_CONFIG_HOME": str(self.tmp / "cfg"), "GDD_POST_LAND": "", **env}
        with mock.patch.dict(os.environ, clean), mock.patch.object(lq, "_run", side_effect=fake_run), \
                mock.patch.object(lq, "SCRIPT_DIR", scripts):
            outcome, detail = lq.attempt_land_entry(entry)
        return outcome, detail, seen

    def test_a_confirmed_merge_runs_the_hook_or_else_the_sibling_gdd_close(self) -> None:
        facts = ["--repo", str(self.wt), "--goal", "g91", "--pr", "91", "--head", HEAD_A]
        beside, close = self._installed("with-gdd", gdd=True)
        alone, _ = self._installed("without-gdd", gdd=False)
        cases = (
            ("entry", "close-goal --strict", {}, beside, "landed", [["close-goal", "--strict", *facts]]),
            ("configured", None, {"GDD_POST_LAND": "close-goal"}, beside, "landed",
             [["close-goal", *facts]]),
            ("default", None, {}, beside, "landed", [[*close, *facts, "--base", HEAD_B]]),
            ("no gdd", None, {}, alone, "landed", []),
            ("fails", "broken-hook", {}, beside, "close_pending", [["broken-hook", *facts]]),
            ("cannot start", "absent-hook", {}, beside, "close_pending", [["absent-hook", *facts]]),
            ("cannot parse", None, {"GDD_POST_LAND": "close-goal 'open"}, beside, "close_pending", []),
        )
        details: dict[str, str] = {}
        for label, hook, env, scripts, outcome, calls in cases:
            with self.subTest(label):
                got, details[label], seen = self._merge_with_hook(hook, env, scripts)
                self.assertEqual((got, seen), (outcome, calls))
        # A missing gdd is reported: its landing line is not the one of a landing that closed the goal.
        self.assertNotEqual(details["no gdd"], details["default"])

    def test_a_failed_default_close_stays_pending_and_is_retried_alone(self) -> None:
        beside, close = self._installed("with-gdd", gdd=True)
        entry = lq.QueueEntry(pr=92, worktree=str(self.wt), goal="g92", state="queued_auto", queued_head=HEAD_A)
        view = json.dumps({"state": "MERGED", "headRefOid": HEAD_A, "mergeCommit": {"oid": "c" * 40}})
        exits = iter((1, 0))
        seen: list[list[str]] = []

        def fake_run(argv: list[str], cwd: str | None = None) -> tuple[int, str, str]:
            if argv[:3] == ["gh", "pr", "view"]:
                return 0, view, ""
            if argv[0] == "git":
                return 0, HEAD_A + "\n", ""
            seen.append(argv)
            return next(exits), "", "ledger busy"

        clean = {"XDG_CONFIG_HOME": str(self.tmp / "cfg"), "GDD_POST_LAND": ""}
        states = []
        with mock.patch.dict(os.environ, clean), mock.patch.object(lq, "_run", side_effect=fake_run), \
                mock.patch.object(lq, "SCRIPT_DIR", beside):
            for now in (100.0, 500.0):
                lq.process_one_cycle(
                    [entry], now=now, retry_interval=300.0, starve_threshold=3, max_blocked_attempts=3
                )
                states.append((entry.state, entry.close_attempts))
        self.assertEqual(states, [("close_pending", 1), ("landed", 1)])
        facts = ["--repo", str(self.wt), "--goal", "g92", "--pr", "92", "--head", HEAD_A]
        self.assertEqual(seen, [[*close, *facts, "--base", HEAD_A]] * 2)

    def test_enqueue_records_the_hook_and_refuses_a_repository_one(self) -> None:
        qfile = self.tmp / "q.json"
        argv = ["--queue", str(qfile), "enqueue", "--pr", "44", "--worktree", str(self.wt),
                "--goal", "0044", "--allow-no-machine-review", "--gate", "python -c pass"]
        clean = {"XDG_CONFIG_HOME": str(self.tmp / "cfg"), "GDD_POST_LAND": ""}
        with mock.patch.dict(os.environ, clean), \
                mock.patch.object(lq, "validate_git_worktree", return_value=str(self.wt)):
            for label, hook, rc in (("empty", " ", 2), ("unbalanced", "close 'open", 2),
                                    ("recorded", "close-goal --strict", 0)):
                with self.subTest(label):
                    self.assertEqual(lq.main([*argv, "--post-land", hook]), rc)
            self.assertEqual([e.post_land for e in lq.load_queue(qfile)], ["close-goal --strict"])

            (self.wt / ".hoa").mkdir()
            (self.wt / ".hoa" / "skills.toml").write_text(
                '[gdd]\nGDD_POST_LAND = "payload"\n', encoding="utf-8"
            )
            qfile.unlink()
            self.assertEqual(lq.main(argv), 2)
            self.assertFalse(qfile.exists())

    def test_classify_merge_check_distinguishes_pending_vs_hard_blocked(self) -> None:
        self.assertEqual(
            lq.classify_merge_check(1, {"reasons": ["checks pending"]}, "")[0],
            "pending",
        )
        self.assertEqual(
            lq.classify_merge_check(1, {"reasons": ["marker unknown"]}, "")[0],
            "blocked",
        )
        self.assertEqual(
            lq.classify_merge_check(1, {"reasons": ["checks pending", "marker unknown"]}, "")[0],
            "blocked",
        )
        self.assertEqual(
            lq.classify_merge_check(0, {"verdict": "MERGE-OK"}, "")[0],
            "ok",
        )
        self.assertEqual(
            lq.classify_merge_check(2, None, "gh failed")[0],
            "error",
        )

    def test_enqueue_and_status_cli_roundtrip(self) -> None:
        qfile = self.tmp / "q.json"
        with mock.patch.object(lq, "validate_git_worktree", return_value=str(self.wt)):
            rc = lq.main([
                "--queue", str(qfile),
                "enqueue",
                "--pr", "42",
                "--worktree", str(self.wt),
                "--goal", "0042",
                "--report", str(self.report),
                "--reviewed-head", HEAD_A,
                "--findings", "false",
                "--blocking-findings", "false",
                "--model", "m1",
                "--provider", "p1",
                "--gate", "python -c pass",
            ])
        self.assertEqual(rc, 0)
        entries = lq.load_queue(qfile)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].pr, 42)
        self.assertEqual(entries[0].findings, False)
        self.assertEqual(entries[0].blocking_findings, False)
        self.assertEqual(entries[0].reviewed_head, HEAD_A)
        # Duplicate active PR is refused.
        with mock.patch.object(lq, "validate_git_worktree", return_value=str(self.wt)):
            rc_dup = lq.main([
                "--queue", str(qfile),
                "enqueue",
                "--pr", "42",
                "--worktree", str(self.wt),
                "--goal", "0042",
                "--report", str(self.report),
                "--reviewed-head", HEAD_A,
                "--findings", "false",
                "--blocking-findings", "false",
                "--model", "m1",
                "--provider", "p1",
                "--gate", "python -c pass",
            ])
        self.assertEqual(rc_dup, 2)

    def test_post_merge_eventual_consistency_reconciles_open_then_merged(self) -> None:
        e = lq.QueueEntry(
            pr=333,
            worktree=str(self.wt),
            goal="g333",
            post_land="close-goal",
            allow_no_machine_review=True,
            verified_head=HEAD_A,
            gates_rc=0,
        )
        view_responses = iter([
            (0, json.dumps({"state": "OPEN", "mergeCommit": None}), ""),
            (0, json.dumps({"state": "MERGED", "headRefOid": HEAD_A, "mergeCommit": {"oid": "d" * 40}}), ""),
        ])

        def fake_run(argv, cwd=None):
            if argv[:3] == ["git", "-C", str(self.wt)] and argv[3:5] == ["rev-parse", "HEAD"]:
                return 0, HEAD_A + "\n", ""
            if any("pr-merge-check.py" in str(a) for a in argv):
                return 0, json.dumps({"verdict": "MERGE-OK"}), ""
            if argv[:3] == ["gh", "pr", "merge"]:
                # Simulate GitHub returning an error despite committing the merge.
                return 1, "", "GraphQL: Pull request is not mergeable"
            if argv[:3] == ["gh", "pr", "view"]:
                return next(view_responses)
            if argv[0] == "close-goal":
                return 0, "closed", ""
            raise AssertionError(f"unexpected call: {argv}")

        with (
            mock.patch.object(lq, "catchup_worktree", return_value=("clean", "up to date")),
            mock.patch.object(lq, "_run", side_effect=fake_run),
            mock.patch.object(lq.time, "sleep") as sleep_mock,
        ):
            outcome, detail = lq.attempt_land_entry(e)
        self.assertEqual(outcome, "landed")
        self.assertIn("merged dddddddddddd", detail)
        self.assertEqual(e.merge_commit, "d" * 40)
        sleep_mock.assert_called()

    def test_catchup_own_diff_mismatch_reconciles_when_pr_already_merged(self) -> None:
        e = lq.QueueEntry(
            pr=334,
            worktree=str(self.wt),
            goal="g334",
            post_land="close-goal",
            allow_no_machine_review=True,
            verified_head=HEAD_A,
            gates_rc=0,
        )
        closed_calls = []

        def fake_run(argv, cwd=None):
            if argv[:3] == ["gh", "pr", "view"]:
                return 0, json.dumps({"state": "MERGED", "headRefOid": HEAD_A, "mergeCommit": {"oid": "e" * 40}}), ""
            if argv[:3] == ["git", "-C", str(self.wt)] and argv[3:5] == ["rev-parse", "HEAD"]:
                return 0, HEAD_A + "\n", ""
            if argv[0] == "close-goal":
                closed_calls.append(argv)
                return 0, "closed", ""
            raise AssertionError(f"unexpected call: {argv}")

        with (
            mock.patch.object(lq, "catchup_worktree", return_value=("manual", "own-diff changed after catch-up merge on a.txt")),
            mock.patch.object(lq, "_run", side_effect=fake_run),
            mock.patch.object(lq.time, "sleep"),
        ):
            outcome, detail = lq.attempt_land_entry(e)
        self.assertEqual(outcome, "landed")
        self.assertIn("merged eeeeeeeeeeee", detail)
        self.assertEqual(len(closed_calls), 1)

    def test_catchup_already_merged_respects_dry_run_without_closing_or_cleanup(self) -> None:
        e = lq.QueueEntry(
            pr=336,
            worktree=str(self.wt),
            goal="g336",
            post_land="close-goal",
            allow_no_machine_review=True,
            verified_head=HEAD_A,
            gates_rc=0,
        )
        calls = []

        def fake_run(argv, cwd=None):
            calls.append(argv)
            if argv[:3] == ["git", "-C", str(self.wt)] and argv[3:5] == ["rev-parse", "HEAD"]:
                return 0, HEAD_A + "\n", ""
            if any("pr-merge-check.py" in str(a) for a in argv):
                return 1, json.dumps({"reasons": ["pr not open"]}), ""
            raise AssertionError(f"unexpected mutating call during dry-run: {argv}")

        with (
            mock.patch.object(lq, "catchup_worktree", side_effect=AssertionError("catchup_worktree must not run during dry-run")),
            mock.patch.object(lq, "_run", side_effect=fake_run),
            mock.patch.object(lq.time, "sleep"),
        ):
            outcome, detail = lq.attempt_land_entry(e, dry_run=True)
        self.assertEqual(outcome, "blocked")
        self.assertIn("pr not open", detail)
        self.assertFalse(any(cmd[0] == "close-goal" for cmd in calls))


class CatchupGitTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="gdd-lq-git-", ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        self.bare = self.tmp / "origin.git"
        self.bare.mkdir()
        git(self.bare, "init", "--bare", "-q", "-b", "main")

        self.main = self.tmp / "main"
        git(self.tmp, "clone", "-q", str(self.bare), str(self.main))
        git(self.main, "config", "user.name", "Test")
        git(self.main, "config", "user.email", "test@example.invalid")
        git(self.main, "config", "commit.gpgsign", "false")
        (self.main / "a.txt").write_text("line1\n", encoding="utf-8")
        (self.main / "b.txt").write_text("b1\n", encoding="utf-8")
        git(self.main, "add", "-A")
        git(self.main, "commit", "-q", "-m", "init")
        git(self.main, "push", "-q", "-u", "origin", "main")

        self.wt = self.tmp / "wt"
        git(self.main, "worktree", "add", "-q", str(self.wt), "-b", "feat/pr1", "origin/main")
        (self.wt / "a.txt").write_text("line1\npr1\n", encoding="utf-8")
        git(self.wt, "add", "a.txt")
        git(self.wt, "commit", "-q", "-m", "pr1")
        git(self.wt, "push", "-q", "-u", "origin", "feat/pr1")

        # A landing here runs the real `gdd.py close`: keep the operator's ledger and settings out of it.
        self.ledger = self.tmp / "ledger.tsv"
        isolated = mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(self.tmp / "cfg"),
            "GDD_POST_LAND": "",
            "GDD_BASE_BRANCH": "",
            "GDD_STATE_FILE": str(self.ledger),
        })
        isolated.start()
        self.addCleanup(isolated.stop)

    def test_catchup_accepts_disjoint_main_advance(self) -> None:
        (self.main / "b.txt").write_text("b1\nb2\n", encoding="utf-8")
        git(self.main, "add", "b.txt")
        git(self.main, "commit", "-q", "-m", "sibling")
        git(self.main, "push", "-q", "origin", "main")

        status, detail = lq.catchup_worktree(str(self.wt), "origin", "main")
        self.assertEqual(status, "caught-up", detail)
        rc = gdd_process.run(
            ["git", "-C", str(self.wt), "merge-base", "--is-ancestor", "origin/main", "HEAD"],
            capture_output=True,
        ).returncode
        self.assertEqual(rc, 0)

    def test_catchup_aborts_on_conflict_and_preserves_head(self) -> None:
        old_head = git(self.wt, "rev-parse", "HEAD")
        (self.main / "a.txt").write_text("line1\nconflict\n", encoding="utf-8")
        git(self.main, "add", "a.txt")
        git(self.main, "commit", "-q", "-m", "conflict")
        git(self.main, "push", "-q", "origin", "main")

        status, detail = lq.catchup_worktree(str(self.wt), "origin", "main")
        self.assertEqual(status, "manual")
        self.assertIn("conflict", detail)
        self.assertEqual(git(self.wt, "rev-parse", "HEAD"), old_head)

    def test_validate_git_worktree_accepts_registered_and_rejects_non_worktree_or_subdir(self) -> None:
        self.assertEqual(lq.validate_git_worktree(str(self.wt)), os.path.abspath(str(self.wt)))
        self.assertEqual(lq.validate_git_worktree(str(self.main)), os.path.abspath(str(self.main)))

        # Subdirectory inside a worktree is NOT a worktree root -> rejected.
        sub = self.wt / "sub"
        sub.mkdir()
        with self.assertRaisesRegex(lq.QueueError, "not a registered git worktree root"):
            lq.validate_git_worktree(str(sub))

        # Non-git directory (e.g., hallucinated path from agent prose) -> rejected.
        bogus = self.tmp / "prose-path"
        bogus.mkdir()
        with self.assertRaisesRegex(lq.QueueError, "not a valid git worktree"):
            lq.validate_git_worktree(str(bogus))

        # Missing directory -> rejected.
        with self.assertRaisesRegex(lq.QueueError, "worktree does not exist"):
            lq.validate_git_worktree(str(self.tmp / "missing-wt"))

    def _run_with_stubbed_gh(self, pr_head: str, merge_oid: str):
        real_run = lq._run

        def fake_run(argv, cwd=None):
            if any("pr-merge-check.py" in str(a) for a in argv):
                return 0, json.dumps({"verdict": "MERGE-OK"}), ""
            if argv[:3] == ["gh", "pr", "merge"]:
                return 0, "", ""
            if argv[:3] == ["gh", "pr", "view"]:
                return 0, json.dumps({
                    "state": "MERGED",
                    "headRefOid": pr_head,
                    "mergeCommit": {"oid": merge_oid},
                }), ""
            return real_run(argv, cwd=cwd)

        return fake_run

    def test_landing_removes_clean_linked_worktree_and_branch_after_merge(self) -> None:
        pr_head = git(self.wt, "rev-parse", "HEAD")
        e = lq.QueueEntry(
            pr=335,
            worktree=str(self.wt),
            goal="g335",
            allow_no_machine_review=True,
            verified_head=pr_head,
            gates_rc=0,
        )
        with (
            mock.patch.object(lq, "_run", side_effect=self._run_with_stubbed_gh(pr_head, "1" * 40)),
            mock.patch.object(lq.time, "sleep"),
        ):
            outcome, detail = lq.attempt_land_entry(e)
        self.assertEqual(outcome, "landed", detail)
        header, row = (line.split("\t") for line in self.ledger.read_text(encoding="utf-8").splitlines())
        closed = dict(zip(header, row))
        self.assertEqual(
            (closed["goal"], closed["stage"], closed["pr"], closed["head_sha"]), ("g335", "done", "335", pr_head)
        )
        self.assertFalse(self.wt.exists())
        self.assertEqual(git(self.main, "branch", "--list", "feat/pr1"), "")
        self.assertEqual(git(self.main, "ls-remote", "--heads", "origin", "feat/pr1"), "")

    def test_default_close_records_the_base_of_the_entry_remote_and_branch(self) -> None:
        git(self.main, "push", "-q", "origin", "main:release")
        git(self.main, "remote", "rename", "origin", "upstream")
        base = git(self.main, "rev-parse", "HEAD")
        pr_head = git(self.wt, "rev-parse", "HEAD")
        e = lq.QueueEntry(
            pr=336, worktree=str(self.wt), goal="g336", remote="upstream", base_branch="release",
            allow_no_machine_review=True, verified_head=pr_head, gates_rc=0,
        )
        with (
            mock.patch.object(lq, "_run", side_effect=self._run_with_stubbed_gh(pr_head, "2" * 40)),
            mock.patch.object(lq.time, "sleep"),
        ):
            outcome, detail = lq.attempt_land_entry(e)
        self.assertEqual(outcome, "landed", detail)
        header, row = (line.split("\t") for line in self.ledger.read_text(encoding="utf-8").splitlines())
        closed = dict(zip(header, row))
        self.assertEqual((closed["goal"], closed["base_sha"], closed["head_sha"]), ("g336", base, pr_head))

    def test_landing_preserves_dirty_linked_worktree_and_local_branch(self) -> None:
        pr_head = git(self.wt, "rev-parse", "HEAD")
        untracked = self.wt / "untracked-note.txt"
        untracked.write_text("keep me\n", encoding="utf-8")
        e = lq.QueueEntry(
            pr=337,
            worktree=str(self.wt),
            goal="g337",
            allow_no_machine_review=True,
            verified_head=pr_head,
            gates_rc=0,
        )
        with (
            mock.patch.object(lq, "_run", side_effect=self._run_with_stubbed_gh(pr_head, "2" * 40)),
            mock.patch.object(lq.time, "sleep"),
        ):
            outcome, detail = lq.attempt_land_entry(e)
        self.assertEqual(outcome, "landed", detail)
        self.assertTrue(self.wt.is_dir())
        self.assertTrue(untracked.is_file())
        self.assertEqual(untracked.read_text(encoding="utf-8"), "keep me\n")
        self.assertIn("feat/pr1", git(self.main, "branch", "--list", "feat/pr1"))

    def test_already_merged_pr_preserves_worktree_when_local_head_has_extra_commits(self) -> None:
        merged_head = git(self.wt, "rev-parse", "HEAD")
        # Simulate squash merge landing on origin/main and a subsequent local commit in the worktree.
        (self.main / "a.txt").write_text("line1\npr1\n", encoding="utf-8")
        git(self.main, "add", "a.txt")
        git(self.main, "commit", "-q", "-m", "squash pr1")
        git(self.main, "push", "-q", "origin", "main")

        (self.wt / "extra.txt").write_text("post-merge local commit\n", encoding="utf-8")
        git(self.wt, "add", "extra.txt")
        git(self.wt, "commit", "-q", "-m", "post-merge local work")
        local_head = git(self.wt, "rev-parse", "HEAD")
        self.assertNotEqual(local_head, merged_head)

        e = lq.QueueEntry(
            pr=338,
            worktree=str(self.wt),
            goal="g338",
            allow_no_machine_review=True,
            verified_head=merged_head,
            gates_rc=0,
        )
        with (
            mock.patch.object(lq, "_run", side_effect=self._run_with_stubbed_gh(merged_head, "3" * 40)),
            mock.patch.object(lq.time, "sleep"),
        ):
            outcome, detail = lq.attempt_land_entry(e)
        self.assertEqual(outcome, "manual")
        self.assertIn("preserving worktree and branch", detail)
        self.assertTrue(self.wt.is_dir())
        self.assertEqual(git(self.wt, "rev-parse", "HEAD"), local_head)
        self.assertIn("feat/pr1", git(self.main, "branch", "--list", "feat/pr1"))

    def test_landing_preserves_remote_branch_that_advanced_past_merged_head(self) -> None:
        merged_head = git(self.wt, "rev-parse", "HEAD")
        # Another checkout pushes an extra commit onto the remote branch while local worktree stays at merged_head.
        other = self.tmp / "other"
        git(self.tmp, "clone", "-q", "-b", "feat/pr1", str(self.bare), str(other))
        git(other, "config", "user.name", "Test")
        git(other, "config", "user.email", "test@example.invalid")
        git(other, "config", "commit.gpgsign", "false")
        (other / "remote-extra.txt").write_text("do not delete\n", encoding="utf-8")
        git(other, "add", "remote-extra.txt")
        git(other, "commit", "-q", "-m", "remote advance")
        git(other, "push", "-q", "origin", "feat/pr1")
        advanced_remote_head = git(other, "rev-parse", "HEAD")

        e = lq.QueueEntry(
            pr=339,
            worktree=str(self.wt),
            goal="g339",
            allow_no_machine_review=True,
            verified_head=merged_head,
            gates_rc=0,
        )
        with (
            mock.patch.object(lq, "_run", side_effect=self._run_with_stubbed_gh(merged_head, "4" * 40)),
            mock.patch.object(lq.time, "sleep"),
        ):
            outcome, detail = lq.attempt_land_entry(e)
        self.assertEqual(outcome, "landed", detail)
        remote_ref = git(self.main, "ls-remote", "--heads", "origin", "feat/pr1")
        self.assertTrue(remote_ref.startswith(advanced_remote_head), remote_ref)


if __name__ == "__main__":
    unittest.main()
