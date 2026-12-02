"""Unit tests for land-queue.py (serial landing queue, catch-up invariant, starvation & escalation)."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(SCRIPTS))
import gdd_process
from gdd_test_support import remove_tree

spec = importlib.util.spec_from_file_location("land_queue", SCRIPTS / "land-queue.py")
assert spec is not None and spec.loader is not None
lq = importlib.util.module_from_spec(spec)
sys.modules["land_queue"] = lq
spec.loader.exec_module(lq)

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
        self.tmp = Path(tempfile.mkdtemp(prefix="gdd-lq-"))
        self.addCleanup(remove_tree, str(self.tmp))
        self.wt = self.tmp / "wt"
        self.wt.mkdir()
        self.report = self.tmp / "report.md"
        self.report.write_text("No findings.\n", encoding="utf-8")

    def test_preconditions_reject_missing_empty_or_raw_unicode_report(self) -> None:
        base = lq.QueueEntry(
            pr=10,
            worktree=str(self.wt),
            goal="0010",
            report=str(self.tmp / "missing.md"),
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
        lq.validate_entry_preconditions(base)

    def test_starvation_hold_gives_exclusive_lane_to_pending_pr(self) -> None:
        e1 = lq.QueueEntry(pr=1, worktree=str(self.wt), goal="g1", pending_attempts=3, last_attempt_at=100.0)
        e2 = lq.QueueEntry(pr=2, worktree=str(self.wt), goal="g2", pending_attempts=0, last_attempt_at=0.0)
        # While e1 is in cooldown, e2 must NOT jump the line because e1 holds the lane.
        self.assertIsNone(
            lq.select_next_entry([e1, e2], now=200.0, retry_interval=300.0, starve_threshold=3)
        )
        # Once cooldown passes, e1 is selected.
        picked = lq.select_next_entry([e1, e2], now=500.0, retry_interval=300.0, starve_threshold=3)
        self.assertIs(picked, e1)

    def test_blocked_never_resets_counter_and_escalates(self) -> None:
        e = lq.QueueEntry(pr=330, worktree=str(self.wt), goal="g330")

        def always_blocked(_entry, **_kw):
            return "blocked", "marker unknown"

        for i in range(1, 3):
            picked, msg = lq.process_one_cycle(
                [e],
                now=float(i * 400),
                retry_interval=300.0,
                starve_threshold=3,
                max_blocked_attempts=3,
                attempter=always_blocked,
            )
            self.assertIs(picked, e)
            self.assertEqual(e.blocked_attempts, i)
            self.assertEqual(e.state, "queued")
            self.assertIn(f"blocked {i}/3", msg)

        picked, msg = lq.process_one_cycle(
            [e],
            now=1200.0,
            retry_interval=300.0,
            starve_threshold=3,
            max_blocked_attempts=3,
            attempter=always_blocked,
        )
        self.assertIs(picked, e)
        self.assertEqual(e.blocked_attempts, 3)
        self.assertEqual(e.state, "blocked")
        self.assertIn("escalated", msg)
        # Escalated entry is terminal and never picked again.
        self.assertIsNone(
            lq.select_next_entry([e], now=5000.0, retry_interval=300.0, starve_threshold=3)
        )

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
        rc = lq.main([
            "--queue", str(qfile),
            "enqueue",
            "--pr", "42",
            "--worktree", str(self.wt),
            "--goal", "0042",
            "--report", str(self.report),
            "--model", "m1",
            "--provider", "p1",
        ])
        self.assertEqual(rc, 0)
        entries = lq.load_queue(qfile)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].pr, 42)
        # Duplicate active PR is refused.
        rc_dup = lq.main([
            "--queue", str(qfile),
            "enqueue",
            "--pr", "42",
            "--worktree", str(self.wt),
            "--goal", "0042",
            "--report", str(self.report),
            "--model", "m1",
            "--provider", "p1",
        ])
        self.assertEqual(rc_dup, 2)


class CatchupGitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="gdd-lq-git-"))
        self.addCleanup(remove_tree, str(self.tmp))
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


if __name__ == "__main__":
    unittest.main()
