"""Tests for land-queue.py 6 outerloop fixes, FROZEN Bind pre-gate, and diff-triggered probe mandate."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
GDD_SCRIPTS = REPO_ROOT / "skills" / "change-delivery" / "gdd" / "scripts"
PR_LAND_SCRIPTS = REPO_ROOT / "skills" / "change-delivery" / "gdd-pr-land" / "scripts"
for _scripts in (GDD_SCRIPTS, PR_LAND_SCRIPTS):
    if str(_scripts) not in sys.path:
        sys.path.insert(0, str(_scripts))

import freeze_gate  # noqa: E402
import gdd_stage  # noqa: E402
import probe_mandate  # noqa: E402


def _load_land_queue():
    spec = importlib.util.spec_from_file_location("land_queue_wave1b", PR_LAND_SCRIPTS / "land-queue.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["land_queue_wave1b"] = mod
    spec.loader.exec_module(mod)
    return mod


lq = _load_land_queue()

HEAD_A = "a" * 40
HEAD_B = "b" * 40
MERGE_OID = "c" * 40

GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        env=GIT_ENV,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


class LandQueueOuterloopFixesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="hoa-lq-fixes-")
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        self.wt = self.tmp / "wt"
        self.wt.mkdir()
        self.report = self.tmp / "report.md"
        self.report.write_text("No findings.\n", encoding="utf-8")

    # Bug 1: Separate `no checks` and `base behind` from genuine `checks pending`
    def test_bug1_separates_no_checks_and_base_behind_from_pending_lock(self) -> None:
        self.assertEqual(lq.classify_merge_check(1, {"reasons": ["checks pending"]}, "")[0], "pending")
        self.assertEqual(lq.classify_merge_check(1, {"reasons": ["no checks"]}, "")[0], "no_checks")
        self.assertEqual(lq.classify_merge_check(1, {"reasons": ["base behind"]}, "")[0], "base_behind")
        # Mixed retryable reasons stay retryable instead of hard blocked.
        self.assertEqual(
            lq.classify_merge_check(1, {"reasons": ["base behind", "checks pending"]}, "")[0],
            "pending",
        )
        self.assertEqual(
            lq.classify_merge_check(1, {"reasons": ["base behind", "no checks"]}, "")[0],
            "base_behind",
        )
        self.assertEqual(
            lq.classify_merge_check(1, {"reasons": ["checks pending", "marker unknown"]}, "")[0],
            "blocked",
        )

        # Repeated `no_checks` and `base_behind` must NOT increment pending_attempts or lock out e2.
        e1 = lq.QueueEntry(pr=101, worktree=str(self.wt), goal="g101")
        e2 = lq.QueueEntry(pr=102, worktree=str(self.wt), goal="g102")

        picked, msg, _ = lq.process_one_cycle(
            [e1, e2],
            now=100.0,
            retry_interval=300.0,
            starve_threshold=3,
            max_blocked_attempts=3,
            attempter=lambda _e, **_kw: ("no_checks", "no checks"),
        )
        self.assertIs(picked, e1)
        self.assertEqual(e1.pending_attempts, 0)
        self.assertEqual(e1.blocked_attempts, 1)
        self.assertIn("no_checks", msg)

        # Next cycle while e1 is in cooldown still picks e2 (no exclusive starvation lock).
        next_entry = lq.select_next_entry([e1, e2], now=150.0, retry_interval=300.0, starve_threshold=3)
        self.assertIs(next_entry, e2)

        # Same for `base_behind`.
        e3 = lq.QueueEntry(pr=103, worktree=str(self.wt), goal="g103")
        lq.process_one_cycle(
            [e3],
            now=100.0,
            retry_interval=300.0,
            starve_threshold=3,
            max_blocked_attempts=3,
            attempter=lambda _e, **_kw: ("base_behind", "base behind"),
        )
        self.assertEqual(e3.pending_attempts, 0)
        self.assertEqual(e3.blocked_attempts, 1)

    def test_p2_close_pending_bounded_and_no_dead_closed_state(self) -> None:
        self.assertNotIn("closed", lq.TERMINAL_STATES)
        e = lq.QueueEntry(
            pr=502,
            worktree=str(self.wt),
            goal="g502",
            state="close_pending",
            merge_commit=MERGE_OID,
            merged_head=HEAD_A,
            allow_no_machine_review=True,
        )
        for attempt in range(1, 3):
            lq.process_one_cycle(
                [e],
                now=float(attempt * 400),
                retry_interval=300.0,
                starve_threshold=3,
                max_blocked_attempts=3,
                attempter=lambda _e, **_kw: ("close_pending", "ledger busy"),
            )
            self.assertEqual(e.state, "close_pending")
            self.assertEqual(e.close_attempts, attempt)
        # Third failure exhausts max_blocked_attempts and transitions to terminal failed.
        _, line, _ = lq.process_one_cycle(
            [e],
            now=1200.0,
            retry_interval=300.0,
            starve_threshold=3,
            max_blocked_attempts=3,
            attempter=lambda _e, **_kw: ("close_pending", "ledger busy"),
        )
        self.assertEqual(e.state, "failed")
        self.assertEqual(e.close_attempts, 3)
        self.assertIn("exhausted", line)

    def test_p2_pending_since_resets_on_head_change_and_no_checks_grace_after_head_change(self) -> None:
        e = lq.QueueEntry(
            pr=503,
            worktree=str(self.wt),
            goal="g503",
            allow_no_machine_review=True,
            gates=["pytest -q"],
            last_evaluated_head=HEAD_A,
            pending_since=100.0,
            pending_attempts=3,
        )
        current_head = HEAD_B
        merge_reasons = ["no checks"]

        def fake_run(argv, cwd=None):
            if argv[:3] == ["git", "-C", str(self.wt)] and argv[3:5] == ["rev-parse", "HEAD"]:
                return 0, current_head + "\n", ""
            if argv == ["pytest", "-q"]:
                return 0, "ok", ""
            if any("pr-merge-check.py" in str(a) for a in argv):
                return 1, json.dumps({"reasons": merge_reasons}), ""
            raise AssertionError(f"unexpected call: {argv}")

        with (
            mock.patch.object(lq, "catchup_worktree", return_value=("clean", "up to date")),
            mock.patch.object(lq, "_run", side_effect=fake_run),
        ):
            # HEAD changed A -> B: pending_since resets, and first no_checks gets a grace pass (blocked_attempts stays 0).
            _, msg1, _ = lq.process_one_cycle(
                [e], now=5000.0, retry_interval=300.0, starve_threshold=3, max_blocked_attempts=3
            )
            self.assertEqual(e.last_evaluated_head, HEAD_B)
            self.assertEqual(e.pending_since, 0.0)
            self.assertEqual(e.blocked_attempts, 0)
            self.assertIn("grace", msg1)

            # Second no_checks on the same HEAD_B burns blocked_attempts.
            lq.process_one_cycle(
                [e], now=5500.0, retry_interval=300.0, starve_threshold=3, max_blocked_attempts=3
            )
            self.assertEqual(e.blocked_attempts, 1)

            # Long pending CI beyond deadline releases lane hold without marking entry blocked.
            merge_reasons[:] = ["checks pending"]
            e.pending_since = 100.0
            _, msg_long, _ = lq.process_one_cycle(
                [e],
                now=6000.0,
                retry_interval=300.0,
                starve_threshold=3,
                max_blocked_attempts=3,
                no_progress_deadline=1800.0,
            )
            self.assertEqual(e.state, "pending")
            self.assertIn("lane hold released", msg_long)
    # Bug 2: Cache passing local gate receipts per (head_sha, gate_config_hash, context)
    def test_bug2_caches_local_gate_receipt_across_ci_poll_retries(self) -> None:
        e = lq.QueueEntry(
            pr=201,
            worktree=str(self.wt),
            goal="g201",
            allow_no_machine_review=True,
            gates=["pytest -q"],
        )
        gate_runs = 0

        def fake_run(argv, cwd=None):
            nonlocal gate_runs
            if argv[:3] == ["git", "-C", str(self.wt)] and argv[3:5] == ["rev-parse", "HEAD"]:
                return 0, HEAD_A + "\n", ""
            if argv == ["pytest", "-q"]:
                gate_runs += 1
                return 0, "1 passed", ""
            if any("pr-merge-check.py" in str(a) for a in argv):
                return 1, json.dumps({"reasons": ["checks pending"]}), ""
            raise AssertionError(f"unexpected call: {argv}")

        with (
            mock.patch.object(lq, "catchup_worktree", return_value=("clean", "up to date")),
            mock.patch.object(lq, "_run", side_effect=fake_run),
        ):
            # Poll 1 executes local gates and caches receipt.
            o1, _ = lq.attempt_land_entry(e)
            self.assertEqual(o1, "pending")
            self.assertEqual(gate_runs, 1)
            self.assertEqual(e.gate_receipt_head, HEAD_A)

            # Poll 2 on same HEAD and same gate config reuses cached receipt (0 additional gate runs).
            o2, _ = lq.attempt_land_entry(e)
            self.assertEqual(o2, "pending")
            self.assertEqual(gate_runs, 1)

            # Changing gate config invalidates cache and re-runs gates.
            e.gates = ["pytest -q -x"]
            def fake_run_v2(argv, cwd=None):
                nonlocal gate_runs
                if argv == ["pytest", "-q", "-x"]:
                    gate_runs += 1
                    return 0, "1 passed", ""
                return fake_run(argv, cwd=cwd)

            with mock.patch.object(lq, "_run", side_effect=fake_run_v2):
                o3, _ = lq.attempt_land_entry(e)
                self.assertEqual(o3, "pending")
                self.assertEqual(gate_runs, 2)

    # Bug 3: Forbid silent HEAD inference on enqueue / validation
    def test_bug3_forbids_silent_head_inference_for_reviewed_and_verified_head(self) -> None:
        qfile = self.tmp / "q.json"
        with mock.patch.object(lq, "validate_git_worktree", return_value=str(self.wt)):
            # Missing --reviewed-head with --report must fail loudly (exit 2).
            rc1 = lq.main([
                "--queue", str(qfile),
                "enqueue",
                "--pr", "301",
                "--worktree", str(self.wt),
                "--goal", "g301",
                "--report", str(self.report),
                "--findings", "false",
                "--blocking-findings", "false",
                "--model", "m1",
                "--provider", "p1",
                "--gate", "pytest",
            ])
            self.assertEqual(rc1, 2)

            # Missing --verified-head with --gates-rc must fail loudly (exit 2).
            rc2 = lq.main([
                "--queue", str(qfile),
                "enqueue",
                "--pr", "302",
                "--worktree", str(self.wt),
                "--goal", "g302",
                "--allow-no-machine-review",
                "--gates-rc", "0",
            ])
            self.assertEqual(rc2, 2)

        # Direct precondition check also rejects gates_rc without verified_head.
        bad = lq.QueueEntry(
            pr=303,
            worktree=str(self.wt),
            goal="g303",
            allow_no_machine_review=True,
            gates_rc=0,
            verified_head=None,
        )
        with self.assertRaisesRegex(lq.QueueError, "verified_head is required"):
            lq.validate_entry_preconditions(bad)

    # Bug 4: Strict read-only --dry-run (never calls catchup_worktree / merge / push / comment)
    def test_bug4_dry_run_is_strictly_read_only_and_skips_catchup(self) -> None:
        e = lq.QueueEntry(
            pr=401,
            worktree=str(self.wt),
            goal="g401",
            report=str(self.report),
            reviewed_head=HEAD_A,
            findings=False,
            blocking_findings=False,
            model="m1",
            provider="p1",
            verified_head=HEAD_A,
            gates_rc=0,
        )
        calls: list[list[str]] = []

        def fake_run(argv, cwd=None):
            calls.append(argv)
            if argv[:3] == ["git", "-C", str(self.wt)] and argv[3:5] == ["rev-parse", "HEAD"]:
                return 0, HEAD_A + "\n", ""
            if any("pr-merge-check.py" in str(a) for a in argv):
                self.assertNotIn("--auto", argv)
                return 0, json.dumps({"verdict": "MERGE-OK"}), ""
            raise AssertionError(f"mutating command called under --dry-run: {argv}")

        with (
            mock.patch.object(
                lq,
                "catchup_worktree",
                side_effect=AssertionError("catchup_worktree must NOT run in --dry-run"),
            ),
            mock.patch.object(lq, "_run", side_effect=fake_run),
        ):
            outcome, detail = lq.attempt_land_entry(e, dry_run=True, auto_merge=True)
        self.assertEqual(outcome, "dry_run")
        self.assertIn("MERGE-OK", detail)
        self.assertIsNone(e.marker_posted_head)
        self.assertFalse(any(argv[:3] == ["gh", "pr", "merge"] for argv in calls))
        self.assertFalse(any(argv[:3] == ["gh", "pr", "comment"] for argv in calls))

    # Bug 5: Recoverable MERGED -> CLOSE_PENDING -> CLOSED (landed) transition
    def test_bug5_recoverable_close_pending_retries_close_only_without_remerge(self) -> None:
        e = lq.QueueEntry(
            pr=501,
            worktree=str(self.wt),
            goal="g501",
            post_land="close-goal",
            allow_no_machine_review=True,
            verified_head=HEAD_A,
            gates_rc=0,
        )
        merge_calls = 0
        close_calls = 0

        def fake_run_first(argv, cwd=None):
            nonlocal merge_calls, close_calls
            if argv[:3] == ["git", "-C", str(self.wt)] and argv[3:5] == ["rev-parse", "HEAD"]:
                return 0, HEAD_A + "\n", ""
            if any("pr-merge-check.py" in str(a) for a in argv):
                return 0, json.dumps({"verdict": "MERGE-OK"}), ""
            if argv[:3] == ["gh", "pr", "merge"]:
                merge_calls += 1
                return 0, "", ""
            if argv[:3] == ["gh", "pr", "view"]:
                return 0, json.dumps({"state": "MERGED", "headRefOid": HEAD_A, "mergeCommit": {"oid": MERGE_OID}}), ""
            if argv[0] == "close-goal":
                close_calls += 1
                return 1, "", "transient ledger lock error"
            raise AssertionError(f"unexpected call: {argv}")

        with (
            mock.patch.object(lq, "catchup_worktree", return_value=("clean", "up to date")),
            mock.patch.object(lq, "_run", side_effect=fake_run_first),
            mock.patch.object(lq.time, "sleep"),
        ):
            picked, line, persist = lq.process_one_cycle(
                [e], now=100.0, retry_interval=300.0, starve_threshold=3, max_blocked_attempts=3
            )
        self.assertIs(picked, e)
        self.assertTrue(persist)
        self.assertEqual(e.state, "close_pending")
        self.assertEqual(e.merge_commit, MERGE_OID)
        self.assertEqual(e.merged_head, HEAD_A)
        self.assertEqual(e.close_attempts, 1)
        self.assertEqual(merge_calls, 1)
        self.assertIn("CLOSE-PENDING", line)

        # Second cycle retries ONLY gdd close + cleanup; NEVER calls catchup_worktree or gh pr merge.
        def fake_run_retry(argv, cwd=None):
            nonlocal close_calls
            if argv[:3] == ["git", "-C", str(self.wt)] and argv[3:5] == ["rev-parse", "HEAD"]:
                return 0, HEAD_A + "\n", ""
            if argv[0] == "close-goal":
                close_calls += 1
                return 0, "closed", ""
            raise AssertionError(f"unexpected non-close call during close_pending recovery: {argv}")

        with (
            mock.patch.object(lq, "catchup_worktree", side_effect=AssertionError("must not catchup")),
            mock.patch.object(lq, "_run", side_effect=fake_run_retry),
        ):
            picked2, line2, persist2 = lq.process_one_cycle(
                [e], now=500.0, retry_interval=300.0, starve_threshold=3, max_blocked_attempts=3
            )
        self.assertIs(picked2, e)
        self.assertTrue(persist2)
        self.assertEqual(e.state, "landed")
        self.assertEqual(merge_calls, 1)
        self.assertEqual(close_calls, 2)
        self.assertIn("LANDED", line2)

    # Bug 6: Fail-closed classify_merge_check on rc=0 with missing/malformed/invalid verdict
    def test_bug6_classify_merge_check_fails_closed_on_exit0_without_valid_verdict(self) -> None:
        self.assertEqual(lq.classify_merge_check(0, None, "")[0], "error")
        self.assertEqual(lq.classify_merge_check(0, None, "not json")[0], "error")
        self.assertEqual(lq.classify_merge_check(0, {}, "")[0], "error")
        self.assertEqual(lq.classify_merge_check(0, {"verdict": ""}, "")[0], "error")
        self.assertEqual(lq.classify_merge_check(0, {"verdict": "BLOCKED"}, "")[0], "error")
        self.assertEqual(lq.classify_merge_check(0, {"verdict": "UNKNOWN"}, "")[0], "error")
        self.assertEqual(lq.classify_merge_check(0, {"verdict": "MERGE-OK"}, ""), ("ok", "MERGE-OK"))
        self.assertEqual(lq.classify_merge_check(0, {"verdict": "MERGE-QUEUED"}, ""), ("ok", "MERGE-QUEUED"))


class FrozenBindPreGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="hoa-freeze-")
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "f.txt").write_text("v1\n", encoding="utf-8")
        _git(self.repo, "add", "f.txt")
        _git(self.repo, "commit", "-q", "-m", "init")
        base_sha = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "update-ref", "refs/remotes/origin/main", base_sha)
        (self.repo / "f.txt").write_text("v2\n", encoding="utf-8")
        _git(self.repo, "add", "f.txt")
        _git(self.repo, "commit", "-q", "-m", "work")

    def test_frozen_passes_when_all_preconditions_met_and_writes_out_of_branch_receipt(self) -> None:
        findings_json = self.tmp / "findings.json"
        findings_json.write_text(
            json.dumps({"findings": [{"id": "F1", "status": "fixed"}]}), encoding="utf-8"
        )
        receipt_dir = self.tmp / "receipts"
        py_cmd = sys.executable.replace("\\", "/")
        with mock.patch.object(freeze_gate.gdd_launch, "active_runs", return_value=[]):
            res = freeze_gate.evaluate_freeze(
                self.repo,
                goal="0112",
                findings_file=findings_json,
                fast_gates=[f"{py_cmd} -c pass"],
                fetch=False,
            )
        self.assertTrue(res["frozen"], res["reasons"])
        self.assertEqual(res["checks"]["open_findings"]["count"], 0)
        self.assertTrue(res["checks"]["clean_worktree"]["pass"])
        self.assertTrue(res["checks"]["no_active_writer"]["pass"])
        self.assertTrue(res["checks"]["up_to_date_with_base"]["pass"])
        self.assertTrue(res["checks"]["fast_gates"]["pass"])

        written = freeze_gate.write_immutable_receipt(res, repo=self.repo, receipt_dir=receipt_dir)
        self.assertTrue(written.is_file())
        self.assertFalse(written.resolve().is_relative_to(self.repo.resolve()))
        # Idempotent re-write of identical bytes succeeds.
        self.assertEqual(
            freeze_gate.write_immutable_receipt(res, repo=self.repo, receipt_dir=receipt_dir),
            written,
        )
        # Writing inside the git working tree is refused (status-free out-of-branch contract).
        with self.assertRaisesRegex(freeze_gate.FreezeError, "outside git working tree"):
            freeze_gate.write_immutable_receipt(res, repo=self.repo, receipt_dir=self.repo / "docs")

        # Even when --repo points at a subdirectory, receipt check compares against git toplevel.
        sub = self.repo / "sub"
        sub.mkdir()
        with self.assertRaisesRegex(freeze_gate.FreezeError, "outside git working tree"):
            freeze_gate.write_immutable_receipt(res, repo=sub, receipt_dir=self.repo / "other")
        sub.rmdir()

    def test_frozen_fails_closed_without_findings_or_gates_and_rechecks_post_gate_dirt(self) -> None:
        # 0. Missing both --findings-file and --open-findings fails closed (never defaults to 0).
        with mock.patch.object(freeze_gate.gdd_launch, "active_runs", return_value=[]):
            with self.assertRaisesRegex(freeze_gate.FreezeError, "review findings evidence is required"):
                freeze_gate.evaluate_freeze(self.repo, no_fast_gates=True, fetch=False)

        # 1. Empty fast gates without --no-fast-gates fails NOT-FROZEN.
        with (
            mock.patch.object(freeze_gate.gdd_launch, "active_runs", return_value=[]),
            mock.patch.object(freeze_gate.gdd_plan, "configured_gates", return_value=[]),
        ):
            r_no_gates = freeze_gate.evaluate_freeze(self.repo, open_findings=0, fetch=False)
        self.assertFalse(r_no_gates["frozen"])
        self.assertFalse(r_no_gates["checks"]["fast_gates"]["pass"])
        self.assertFalse(r_no_gates["checks"]["fast_gates"]["skipped"])

        # 2. Explicit --no-fast-gates succeeds and records skipped=True in receipt.
        with mock.patch.object(freeze_gate.gdd_launch, "active_runs", return_value=[]):
            r_skip = freeze_gate.evaluate_freeze(
                self.repo, open_findings=0, no_fast_gates=True, fetch=False
            )
        self.assertTrue(r_skip["frozen"], r_skip["reasons"])
        self.assertTrue(r_skip["checks"]["fast_gates"]["skipped"])

        # 2b. Combining --no-fast-gates with --fast-gate is rejected as mutually exclusive.
        with mock.patch.object(freeze_gate.gdd_launch, "active_runs", return_value=[]):
            with self.assertRaisesRegex(freeze_gate.FreezeError, "cannot be combined"):
                freeze_gate.evaluate_freeze(
                    self.repo, open_findings=0, fast_gates=["true"], no_fast_gates=True, fetch=False
                )

        # 3. Fast gate that creates an untracked file fails post-gate cleanliness check.
        py_cmd = sys.executable.replace("\\", "/")
        dirty_cmd = f"{py_cmd} -c \"open('gate_artifact.tmp', 'w').write('x')\""
        with mock.patch.object(freeze_gate.gdd_launch, "active_runs", return_value=[]):
            r_post_dirty = freeze_gate.evaluate_freeze(
                self.repo, open_findings=0, fast_gates=[dirty_cmd], fetch=False
            )
        self.assertFalse(r_post_dirty["frozen"])
        self.assertFalse(r_post_dirty["checks"]["clean_worktree"]["pass"])
        self.assertTrue(any("dirtied during fast gates" in r for r in r_post_dirty["reasons"]))
        (self.repo / "gate_artifact.tmp").unlink()

    def test_frozen_rejects_open_findings_dirty_tree_active_writer_behind_base_and_failed_gate(self) -> None:
        # 1. Open findings
        with mock.patch.object(freeze_gate.gdd_launch, "active_runs", return_value=[]):
            r_find = freeze_gate.evaluate_freeze(self.repo, open_findings=2, no_fast_gates=True, fetch=False)
        self.assertFalse(r_find["frozen"])
        self.assertFalse(r_find["checks"]["open_findings"]["pass"])

        # 2. Active writer lock
        with mock.patch.object(freeze_gate.gdd_launch, "active_runs", return_value=[("run-1", {})]):
            r_lock = freeze_gate.evaluate_freeze(self.repo, open_findings=0, no_fast_gates=True, fetch=False)
        self.assertFalse(r_lock["frozen"])
        self.assertFalse(r_lock["checks"]["no_active_writer"]["pass"])

        # 3. Failing fast gate
        py_cmd = sys.executable.replace("\\", "/")
        with mock.patch.object(freeze_gate.gdd_launch, "active_runs", return_value=[]):
            r_gate = freeze_gate.evaluate_freeze(
                self.repo, open_findings=0, fast_gates=[f"{py_cmd} -c 'raise SystemExit(1)'"], fetch=False
            )
        self.assertFalse(r_gate["frozen"])
        self.assertFalse(r_gate["checks"]["fast_gates"]["pass"])
        self.assertNotIn("gate_evidence", r_gate)

        # 4. Dirty worktree
        (self.repo / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
        with mock.patch.object(freeze_gate.gdd_launch, "active_runs", return_value=[]):
            r_dirty = freeze_gate.evaluate_freeze(self.repo, open_findings=0, no_fast_gates=True, fetch=False)
        self.assertFalse(r_dirty["frozen"])
        self.assertFalse(r_dirty["checks"]["clean_worktree"]["pass"])
        (self.repo / "dirty.txt").unlink()

        # 5. Head behind origin/main
        head_before = _git(self.repo, "rev-parse", "HEAD")
        (self.repo / "ahead.txt").write_text("main moved\n", encoding="utf-8")
        _git(self.repo, "add", "ahead.txt")
        _git(self.repo, "commit", "-q", "-m", "main advance")
        new_main = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "update-ref", "refs/remotes/origin/main", new_main)
        _git(self.repo, "reset", "--hard", "-q", head_before)
        with mock.patch.object(freeze_gate.gdd_launch, "active_runs", return_value=[]):
            r_behind = freeze_gate.evaluate_freeze(self.repo, open_findings=0, no_fast_gates=True, fetch=False)
        self.assertFalse(r_behind["frozen"])
        self.assertFalse(r_behind["checks"]["up_to_date_with_base"]["pass"])

    def test_frozen_counts_only_open_p0_p1_findings(self) -> None:
        findings_json = self.tmp / "severity-findings.json"
        findings_json.write_text(
            json.dumps({
                "findings": [
                    {"id": "F1", "severity": "P1", "status": "open"},
                    {"id": "F2", "severity": "P2", "status": "open"},
                    {"id": "F3", "severity": "P3", "status": "open"},
                    {"id": "F4", "severity": "P2", "status": "resolved"},
                    {"id": "F5", "status": "open"},
                ]
            }),
            encoding="utf-8",
        )
        count, source = freeze_gate.count_open_findings(findings_json, None)
        self.assertEqual((count, source), (2, str(findings_json)))


class ProbeMandatePilotTests(unittest.TestCase):
    def test_unrelated_diff_incurs_zero_overhead(self) -> None:
        diff = (
            "diff --git a/README.md b/README.md\n"
            "--- a/README.md\n"
            "+++ b/README.md\n"
            "@@ -1,2 +1,3 @@\n"
            " # Title\n"
            "+Added one prose line.\n"
            "diff --git a/docs/configuration.md b/docs/configuration.md\n"
            "--- a/docs/configuration.md\n"
            "+++ b/docs/configuration.md\n"
            "@@ -1,2 +1,3 @@\n"
            "+Updated config documentation.\n"
            "diff --git a/pnpm-lock.yaml b/pnpm-lock.yaml\n"
            "--- a/pnpm-lock.yaml\n"
            "+++ b/pnpm-lock.yaml\n"
            "@@ -1,2 +1,3 @@\n"
            "+lockfileVersion: '9.0'\n"
        )
        report = probe_mandate.select_probes_from_diff(diff)
        self.assertFalse(report["triggered"])
        self.assertEqual(report["triggered_classes"], [])
        self.assertEqual(report["probes"], [])
        self.assertEqual(probe_mandate.format_review_probe_block(report), "")

    def test_c1_c2_c6_triggers_and_review_injection(self) -> None:
        # C1: Assertion modification in an existing test file
        diff_c1 = (
            "diff --git a/pkg/policy/guard_test.go b/pkg/policy/guard_test.go\n"
            "--- a/pkg/policy/guard_test.go\n"
            "+++ b/pkg/policy/guard_test.go\n"
            "@@ -40,4 +40,5 @@\n"
            "-    assert.True(t, postCreateCheck(true, true))\n"
            "+    assert.True(t, postCreateCheck(true, false))\n"
            "+    assert.True(t, postCreateCheck(false, true))\n"
        )
        rep_c1 = probe_mandate.select_probes_from_diff(diff_c1, head_sha=HEAD_A)
        self.assertTrue(rep_c1["triggered"])
        self.assertEqual(rep_c1["triggered_classes"], ["C1"])

        # C1 also triggers on fixture/golden oracle edits lacking assert/expect keywords
        diff_fixture = (
            "diff --git a/tests/fixtures/expected_verdict.json b/tests/fixtures/expected_verdict.json\n"
            "--- a/tests/fixtures/expected_verdict.json\n"
            "+++ b/tests/fixtures/expected_verdict.json\n"
            "@@ -1,3 +1,3 @@\n"
            '-  "allow": false\n'
            '+  "allow": true\n'
        )
        self.assertEqual(probe_mandate.select_probes_from_diff(diff_fixture)["triggered_classes"], ["C1"])

        # C1 triggers on table-driven test row modifications without assert keywords
        diff_table = (
            "diff --git a/pkg/policy/table_test.go b/pkg/policy/table_test.go\n"
            "--- a/pkg/policy/table_test.go\n"
            "+++ b/pkg/policy/table_test.go\n"
            "@@ -10,3 +10,3 @@\n"
            '-    {name: "dual-flag", input: "ab", code: 2},\n'
            '+    {name: "single-flag", input: "a", code: 2},\n'
        )
        self.assertEqual(probe_mandate.select_probes_from_diff(diff_table)["triggered_classes"], ["C1"])

        # C2: parser / config / static guard change
        diff_c2 = (
            "diff --git a/.harness/checks/check_frontmatter.py b/.harness/checks/check_frontmatter.py\n"
            "--- a/.harness/checks/check_frontmatter.py\n"
            "+++ b/.harness/checks/check_frontmatter.py\n"
            "@@ -10,2 +10,3 @@\n"
            "+    data = yaml.safe_load(raw)\n"
        )
        rep_c2 = probe_mandate.select_probes_from_diff(diff_c2)
        self.assertEqual(rep_c2["triggered_classes"], ["C2"])

        # C6: queue / merge / runner / state-machine change (both GDD and generic repos)
        diff_c6 = (
            "diff --git a/src/service/merge_queue.py b/src/service/merge_queue.py\n"
            "--- a/src/service/merge_queue.py\n"
            "+++ b/src/service/merge_queue.py\n"
            "@@ -1,2 +1,3 @@\n"
            "+    entry.state = 'close_pending'\n"
        )
        rep_c6 = probe_mandate.select_probes_from_diff(diff_c6)
        self.assertIn("C6", rep_c6["triggered_classes"])

        # Review stage prompt injection attaches triggered report without touching authoring stages.
        with tempfile.TemporaryDirectory(prefix="hoa-probe-inj-") as td:
            rpath = Path(td) / "probe.json"
            rpath.write_text(json.dumps(rep_c1), encoding="utf-8")
            base_prompt = "# Review\n\nBody.\n"
            injected = gdd_stage.inject_probe_report(
                "review", base_prompt, str(rpath), expected_head=HEAD_A
            )
            self.assertIn("Diff-triggered probe mandate", injected)
            self.assertIn("C1", injected)
            # Stale probe report (head_sha mismatch) is rejected fail-closed.
            with self.assertRaisesRegex(ValueError, "does not match review head"):
                gdd_stage.inject_probe_report(
                    "review", base_prompt, str(rpath), expected_head=HEAD_B
                )
            # Non-review stages remain byte-identical.
            self.assertEqual(gdd_stage.inject_probe_report("implement", base_prompt, str(rpath)), base_prompt)

            # Untriggered report leaves review prompt byte-identical (zero overhead).
            untrig = Path(td) / "untrig.json"
            untrig.write_text(
                json.dumps({"triggered": False, "probes": [], "head_sha": HEAD_A}), encoding="utf-8"
            )
            self.assertEqual(
                gdd_stage.inject_probe_report("review", base_prompt, str(untrig), expected_head=HEAD_A),
                base_prompt,
            )

    def test_c1_mutant_proof_catches_missed_regression_pin_and_cli_verifies(self) -> None:
        """Regression test for weakened assertion refactors:
        Splitting a dual-flag pin (true, true) into two single-field inputs can fail entry
        validation on the new bytes, leaving a predicate mutant green on head (rc == 0).
        C1 mechanical proof and `--verify-c1` CLI must catch invalid preconditions,
        non-assertion failure phases, and surviving mutants.
        """
        # Case A: Mutant kills base (rc=1) but survives on head (rc=0) -> caught as regression.
        regression = probe_mandate.evaluate_c1_mutant_proof(
            guarantee="dual-flag policy guard rejects mismatched flags",
            valid_input_verified=True,
            base_normal_rc=0,
            base_mutant_rc=1,
            head_normal_rc=0,
            head_mutant_rc=0,
            named_test_row="TestDualFlagPolicy/dual_flag_pin",
        )
        self.assertFalse(regression["passed"])
        self.assertTrue(any("REGRESSION" in p for p in regression["problems"]))

        # Case B: Input rejected by Validate() before reaching mutated predicate -> rejected.
        invalid_precond = probe_mandate.evaluate_c1_mutant_proof(
            guarantee="dual-flag policy guard",
            valid_input_verified=False,
            base_normal_rc=0,
            base_mutant_rc=1,
            head_normal_rc=0,
            head_mutant_rc=1,
            named_test_row="TestDualFlagPolicy/single_flag",
        )
        self.assertFalse(invalid_precond["passed"])
        self.assertTrue(any("entry precondition" in p for p in invalid_precond["problems"]))

        # Case C: Build/setup failure does NOT count as killing mutant.
        setup_fail = probe_mandate.evaluate_c1_mutant_proof(
            guarantee="dual-flag policy guard",
            valid_input_verified=True,
            base_normal_rc=0,
            base_mutant_rc=1,
            head_normal_rc=0,
            head_mutant_rc=1,
            named_test_row="TestDualFlagPolicy/dual_flag_pin",
            failure_phase="setup",
        )
        self.assertFalse(setup_fail["passed"])

        # Case D: Restored valid (true, true) pin kills mutant on both base and head at assertion phase.
        restored = probe_mandate.evaluate_c1_mutant_proof(
            guarantee="dual-flag policy guard rejects mismatched flags",
            valid_input_verified=True,
            base_normal_rc=0,
            base_mutant_rc=1,
            head_normal_rc=0,
            head_mutant_rc=1,
            named_test_row="TestDualFlagPolicy/dual_flag_pin",
            failure_phase="assertion",
        )
        self.assertTrue(restored["passed"], restored["problems"])

        # CLI --verify-c1 returns 0 on passing proof and 1 on failing proof.
        with tempfile.TemporaryDirectory(prefix="hoa-c1-cli-") as td:
            ok_file = Path(td) / "ok.json"
            ok_file.write_text(json.dumps({
                "guarantee": "dual-flag policy guard rejects mismatched flags",
                "valid_input_verified": True,
                "base_normal_rc": 0,
                "base_mutant_rc": 1,
                "head_normal_rc": 0,
                "head_mutant_rc": 1,
                "named_test_row": "TestDualFlagPolicy/dual_flag_pin",
                "failure_phase": "assertion",
            }), encoding="utf-8")
            bad_file = Path(td) / "bad.json"
            bad_file.write_text(json.dumps({
                "guarantee": "dual-flag policy guard rejects mismatched flags",
                "valid_input_verified": True,
                "base_normal_rc": 0,
                "base_mutant_rc": 1,
                "head_normal_rc": 0,
                "head_mutant_rc": 0,
                "named_test_row": "TestDualFlagPolicy/dual_flag_pin",
                "failure_phase": "assertion",
            }), encoding="utf-8")
            self.assertEqual(probe_mandate.main(["--verify-c1", str(ok_file)]), 0)
            self.assertEqual(probe_mandate.main(["--verify-c1", str(bad_file)]), 1)

    def test_verify_c1_proof_file_strict_types_and_required_failure_phase(self) -> None:
        base_valid = {
            "guarantee": "dual-flag policy guard rejects mismatched flags",
            "valid_input_verified": True,
            "base_normal_rc": 0,
            "base_mutant_rc": 1,
            "head_normal_rc": 0,
            "head_mutant_rc": 1,
            "named_test_row": "TestDualFlagPolicy/dual_flag_pin",
            "failure_phase": "assertion",
        }
        with tempfile.TemporaryDirectory(prefix="hoa-c1-strict-") as td:
            p = Path(td) / "proof.json"

            # String "false" for valid_input_verified must NOT be coerced as truthy.
            p.write_text(json.dumps({**base_valid, "valid_input_verified": "false"}), encoding="utf-8")
            ok, results = probe_mandate.verify_c1_proof_file(p)
            self.assertFalse(ok)
            self.assertTrue(any("entry precondition" in msg for msg in results[0]["problems"]))
            self.assertEqual(probe_mandate.main(["--verify-c1", str(p)]), 1)

            # Missing failure_phase must NOT default to "assertion".
            no_phase = {k: v for k, v in base_valid.items() if k != "failure_phase"}
            p.write_text(json.dumps(no_phase), encoding="utf-8")
            ok, results = probe_mandate.verify_c1_proof_file(p)
            self.assertFalse(ok)
            self.assertTrue(any("failure phase" in msg for msg in results[0]["problems"]))
            self.assertEqual(probe_mandate.main(["--verify-c1", str(p)]), 1)

            # Boolean or string *_rc fields must be rejected (ValueError / exit 2).
            for bad_rc in (True, "0"):
                p.write_text(json.dumps({**base_valid, "base_normal_rc": bad_rc}), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "must be an int"):
                    probe_mandate.verify_c1_proof_file(p)
                self.assertEqual(probe_mandate.main(["--verify-c1", str(p)]), 2)

    def test_verify_c1_needs_distinct_red_evidence_per_mutant(self) -> None:
        def row(test: str, **extra: str) -> dict[str, object]:
            return {
                "guarantee": "rejects empty token",
                "valid_input_verified": True,
                "base_normal_rc": 0,
                "base_mutant_rc": 1,
                "head_normal_rc": 0,
                "head_mutant_rc": 1,
                "named_test_row": test,
                "failure_phase": "assertion",
                **extra,
            }

        red_a = row("test_a", red_output="FAILED test_a - AssertionError", mutant_id="m1")
        red_b = row("test_b", red_output="FAILED test_b - AssertionError", mutant_id="m2")
        copied = {"red_log_sha256": "c" * 64}
        # Each refused case changes one thing in an accepted one; the result is each row's verdict.
        cases = [
            ("single row", [row("test_a")], [True]),
            ("distinct logs and mutants", [red_a, red_b], [True, True]),
            ("red log without the named row", [row("test_a", red_output="FAILED other")], [False]),
            ("one red log for two mutants",
             [row("test_a", mutant_id="m1", **copied), row("test_b", mutant_id="m2", **copied)],
             [True, False]),
            ("one mutant id twice", [red_a, {**red_b, "mutant_id": "m1"}], [True, False]),
            ("no red evidence", [row("test_a", mutant_id="m1"), row("test_b", mutant_id="m2")], [False, False]),
            ("no mutant id", [row("test_a", **copied), row("test_b", red_log_sha256="d" * 64)], [False, False]),
        ]
        with tempfile.TemporaryDirectory(prefix="hoa-c1-batch-") as td:
            proof = Path(td) / "proof.json"
            for name, rows, passed in cases:
                with self.subTest(name):
                    proof.write_text(json.dumps(rows), encoding="utf-8")
                    accepted, results = probe_mandate.verify_c1_proof_file(proof)
                    self.assertEqual((accepted, [result["passed"] for result in results]), (all(passed), passed))

    def test_load_git_diff_uses_three_dot_merge_base_range(self) -> None:
        with mock.patch.object(
            probe_mandate.gdd_process,
            "run",
            return_value=subprocess.CompletedProcess(["git"], 0, stdout="", stderr=""),
        ) as run_mock:
            probe_mandate.load_git_diff("/tmp/repo", "origin/main", "HEAD")
        argv = run_mock.call_args[0][0]
        self.assertIn("origin/main...HEAD", argv)


if __name__ == "__main__":
    unittest.main()
