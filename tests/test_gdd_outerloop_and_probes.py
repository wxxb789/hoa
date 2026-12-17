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
GDD_SCRIPTS = REPO_ROOT / "skills" / "engineering" / "gdd" / "scripts"
if str(GDD_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(GDD_SCRIPTS))

import freeze_gate  # noqa: E402
import gdd_stage  # noqa: E402
import probe_mandate  # noqa: E402


def _load_land_queue():
    spec = importlib.util.spec_from_file_location("land_queue_wave1b", GDD_SCRIPTS / "land-queue.py")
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
            if any("gdd.py" in str(a) for a in argv):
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
            if any("gdd.py" in str(a) for a in argv):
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

    def test_frozen_rejects_open_findings_dirty_tree_active_writer_behind_base_and_failed_gate(self) -> None:
        # 1. Open findings
        with mock.patch.object(freeze_gate.gdd_launch, "active_runs", return_value=[]):
            r_find = freeze_gate.evaluate_freeze(self.repo, open_findings=2, fetch=False)
        self.assertFalse(r_find["frozen"])
        self.assertFalse(r_find["checks"]["open_findings"]["pass"])

        # 2. Active writer lock
        with mock.patch.object(freeze_gate.gdd_launch, "active_runs", return_value=[("run-1", {})]):
            r_lock = freeze_gate.evaluate_freeze(self.repo, open_findings=0, fetch=False)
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

        # 4. Dirty worktree
        (self.repo / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
        with mock.patch.object(freeze_gate.gdd_launch, "active_runs", return_value=[]):
            r_dirty = freeze_gate.evaluate_freeze(self.repo, open_findings=0, fetch=False)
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
            r_behind = freeze_gate.evaluate_freeze(self.repo, open_findings=0, fetch=False)
        self.assertFalse(r_behind["frozen"])
        self.assertFalse(r_behind["checks"]["up_to_date_with_base"]["pass"])


class ProbeMandatePilotTests(unittest.TestCase):
    def test_unrelated_diff_incurs_zero_overhead(self) -> None:
        diff = (
            "diff --git a/README.md b/README.md\n"
            "--- a/README.md\n"
            "+++ b/README.md\n"
            "@@ -1,2 +1,3 @@\n"
            " # Title\n"
            "+Added one prose line.\n"
        )
        report = probe_mandate.select_probes_from_diff(diff)
        self.assertFalse(report["triggered"])
        self.assertEqual(report["triggered_classes"], [])
        self.assertEqual(report["probes"], [])
        self.assertEqual(probe_mandate.format_review_probe_block(report), "")

    def test_c1_c2_c6_triggers_and_review_injection(self) -> None:
        # C1: PR #309 style assertion / fixture table modification in existing test file
        diff_c1 = (
            "diff --git a/daemon/internal/authority/cgroup_test.go b/daemon/internal/authority/cgroup_test.go\n"
            "--- a/daemon/internal/authority/cgroup_test.go\n"
            "+++ b/daemon/internal/authority/cgroup_test.go\n"
            "@@ -40,4 +40,5 @@\n"
            "-    assert.True(t, postCreateCheck(true, true))\n"
            "+    assert.True(t, postCreateCheck(true, false))\n"
            "+    assert.True(t, postCreateCheck(false, true))\n"
        )
        rep_c1 = probe_mandate.select_probes_from_diff(diff_c1)
        self.assertTrue(rep_c1["triggered"])
        self.assertEqual(rep_c1["triggered_classes"], ["C1"])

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

        # C6: queue / merge / runner state machine change
        diff_c6 = (
            "diff --git a/skills/engineering/gdd/scripts/land-queue.py b/skills/engineering/gdd/scripts/land-queue.py\n"
            "--- a/skills/engineering/gdd/scripts/land-queue.py\n"
            "+++ b/skills/engineering/gdd/scripts/land-queue.py\n"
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
            injected = gdd_stage.inject_probe_report("review", base_prompt, str(rpath))
            self.assertIn("Diff-triggered probe mandate", injected)
            self.assertIn("C1", injected)
            # Non-review stages remain byte-identical.
            self.assertEqual(gdd_stage.inject_probe_report("implement", base_prompt, str(rpath)), base_prompt)

            # Untriggered report leaves review prompt byte-identical (zero overhead).
            untrig = Path(td) / "untrig.json"
            untrig.write_text(json.dumps({"triggered": False, "probes": []}), encoding="utf-8")
            self.assertEqual(gdd_stage.inject_probe_report("review", base_prompt, str(untrig)), base_prompt)

    def test_pr309_m8_missed_pin_regression_is_caught_by_c1_proof(self) -> None:
        """Regression modeled on PR #309 M8:
        Splitting (true, true) into two single-field inputs failed entry validation on the
        new bytes, leaving the post-create `|| -> !=` mutant (M8) green on head (rc == 0)
        even though 7 other mutants still passed. C1 mechanical proof must catch both the
        invalid input precondition and the surviving M8 mutant.
        """
        # Case A: M8 kills base (rc=1) but survives on head (rc=0) -> caught as regression.
        m8_regression = probe_mandate.evaluate_c1_mutant_proof(
            guarantee="post-create cgroup authority check rejects mismatched dual flags",
            valid_input_verified=True,
            base_normal_rc=0,
            base_mutant_rc=1,
            head_normal_rc=0,
            head_mutant_rc=0,
            named_test_row="TestPostCreateAuthority/dual_flag_pin",
        )
        self.assertFalse(m8_regression["passed"])
        self.assertTrue(any("REGRESSION" in p for p in m8_regression["problems"]))

        # Case B: Input rejected by Validate() before reaching mutated predicate -> rejected.
        invalid_precond = probe_mandate.evaluate_c1_mutant_proof(
            guarantee="post-create cgroup authority check",
            valid_input_verified=False,
            base_normal_rc=0,
            base_mutant_rc=1,
            head_normal_rc=0,
            head_mutant_rc=1,
            named_test_row="TestPostCreateAuthority/single_flag",
        )
        self.assertFalse(invalid_precond["passed"])
        self.assertTrue(any("entry precondition" in p for p in invalid_precond["problems"]))

        # Case C: Build/setup failure does NOT count as killing mutant.
        setup_fail = probe_mandate.evaluate_c1_mutant_proof(
            guarantee="post-create cgroup authority check",
            valid_input_verified=True,
            base_normal_rc=0,
            base_mutant_rc=1,
            head_normal_rc=0,
            head_mutant_rc=1,
            named_test_row="TestPostCreateAuthority/dual_flag_pin",
            failure_phase="setup",
        )
        self.assertFalse(setup_fail["passed"])

        # Case D: Restored valid (true, true) pin kills M8 on both base and head at assertion phase.
        m8_restored = probe_mandate.evaluate_c1_mutant_proof(
            guarantee="post-create cgroup authority check rejects mismatched dual flags",
            valid_input_verified=True,
            base_normal_rc=0,
            base_mutant_rc=1,
            head_normal_rc=0,
            head_mutant_rc=1,
            named_test_row="TestPostCreateAuthority/dual_flag_pin",
            failure_phase="assertion",
        )
        self.assertTrue(m8_restored["passed"], m8_restored["problems"])


if __name__ == "__main__":
    unittest.main()
