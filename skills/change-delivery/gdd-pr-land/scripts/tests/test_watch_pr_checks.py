#!/usr/bin/env python3
"""Verify the read-only watcher against scripted JSON GitHub CLI results."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import gdd_process

WATCHER = SCRIPTS / "watch-pr-checks.py"
LINK = "https://example.invalid/actions/runs/11/job/1"

GH_STUB = r'''#!/usr/bin/env python3
import json
import os
import pathlib
import sys

state = pathlib.Path(os.environ["STUB_GH_DIR"])
args = sys.argv[1:]
log = state / "calls.jsonl"
index = len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0
with log.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\n")
if args[:2] != ["pr", "view"]:
    sys.exit(3)
responses = json.loads((state / "responses.json").read_text(encoding="utf-8"))
response = responses[min(index, len(responses) - 1)]
print(response["stdout"], end="")
print(response.get("stderr", ""), end="", file=sys.stderr)
sys.exit(response.get("returncode", 0))
'''


def check(conclusion="SUCCESS", *, status="COMPLETED", **fields):
    return {
        "__typename": "CheckRun", "status": status, "conclusion": conclusion,
        "name": "build", "detailsUrl": LINK, **fields,
    }


class WatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = tempfile.TemporaryDirectory(prefix="watch-pr.seed.", ignore_cleanup_errors=True)
        cls.addClassCleanup(scratch.cleanup)
        cls.seed = Path(scratch.name)
        for args in (
            ["init", "-q", "--template="],
            ["-c", "user.email=t@example.invalid", "-c", "user.name=t",
             "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "seed"],
        ):
            gdd_process.run(["git", "-C", str(cls.seed), *args], capture_output=True,
                            text=True, check=True)
        cls.head = gdd_process.run(
            ["git", "-C", str(cls.seed), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()

    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="watch-pr.", ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        stub = self.tmp / "gh.py"
        stub.write_text(GH_STUB, encoding="utf-8")
        if os.name == "nt":
            self.gh = self.tmp / "gh.cmd"
            self.gh.write_text(f'@echo off\r\n"{sys.executable}" "{stub}" %*\r\n', encoding="utf-8")
        else:
            self.gh = self.tmp / "gh"
            self.gh.write_text(GH_STUB, encoding="utf-8")
            self.gh.chmod(0o755)
        self.repo = self.tmp / "repo"
        shutil.copytree(self.seed, self.repo)

    def snapshot(self, *rows, **fields):
        return {"stdout": json.dumps({
            "headRefOid": self.head, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
            "statusCheckRollup": rows, "url": "https://example.invalid/pull/7", **fields,
        }, indent=2)}

    def watch(self, *responses, **env):
        calls_path = self.tmp / "calls.jsonl"
        calls_path.unlink(missing_ok=True)
        (self.tmp / "responses.json").write_text(json.dumps(responses), encoding="utf-8")
        process = gdd_process.run(
            [sys.executable, str(WATCHER), "7", "--max-polls", "4", "--logfile",
             str(self.tmp / "watch.log")], cwd=self.repo, capture_output=True,
            text=True, timeout=20, env=dict(os.environ, **{
                "GH_BIN": str(self.gh), "STUB_GH_DIR": str(self.tmp),
                "WATCH_POLL_SECONDS": "0.01", **env,
            }),
        )
        calls = [json.loads(line) for line in calls_path.read_text(encoding="utf-8").splitlines()]
        return process, calls

    def assert_read_only(self, calls, count):
        self.assertEqual(calls, [["pr", "view", "--json",
                                 "headRefOid,mergeable,mergeStateStatus,statusCheckRollup,url",
                                 "--", "7"]] * count)

    def test_empty_pending_and_behind_never_pass_before_clean_rollup(self):
        success = check(name="pending-migrations")
        process, calls = self.watch(
            self.snapshot(),
            self.snapshot(check(None, status="IN_PROGRESS")),
            self.snapshot(success, mergeStateStatus="BEHIND"),
            self.snapshot(success, check("SKIPPED"), check("NEUTRAL"),
                          {"__typename": "StatusContext", "state": "SUCCESS"}),
        )
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assert_read_only(calls, 4)
        self.assertIn("no checks registered yet", process.stdout)
        self.assertIn("checks pending", process.stdout)
        self.assertIn("checks passed; PR mergeable=MERGEABLE state=BEHIND", process.stdout)

    def test_short_failure_startup_failure_and_other_failures_are_never_retried(self):
        for row in (
            check("FAILURE", startedAt="2026-01-01T00:00:00Z",
                  completedAt="2026-01-01T00:00:03Z", steps=[{"name": "test"}]),
            check("STARTUP_FAILURE", steps=[], name="invalid-workflow"),
            check("FAILURE", steps=[], description="spending limit exceeded"),
            check("CANCELLED"),
            {"__typename": "StatusContext", "state": "ERROR", "context": "external", "targetUrl": LINK},
        ):
            with self.subTest(row=row):
                process, calls = self.watch(self.snapshot(row), self.snapshot(check()))
                self.assertEqual(process.returncode, 1, process.stdout + process.stderr)
                self.assert_read_only(calls, 1)

    def test_failure_links_are_reported_with_safe_import_path_and_ascii_stdout(self):
        process, calls = self.watch(
            self.snapshot(check("STARTUP_FAILURE", name="b\u00e9sic")),
            PYTHONSAFEPATH="1", PYTHONIOENCODING="ascii",
        )
        self.assertEqual(process.returncode, 1, process.stdout + process.stderr)
        self.assert_read_only(calls, 1)
        self.assertIn(f"STARTUP_FAILURE - {LINK}; cause not established", process.stdout)

    def test_unreadable_evidence_and_moved_or_abbreviated_head_block(self):
        for response in (
            self.snapshot(check(), headRefOid=self.head[:7]),
            self.snapshot(check(), headRefOid="0" * len(self.head)),
            self.snapshot(check(), statusCheckRollup=None),
            self.snapshot(check(), None),
            self.snapshot(check(None)),
            self.snapshot(check(), mergeStateStatus=None),
            {"stdout": "{malformed"},
            {**self.snapshot(check()), "returncode": 1, "stderr": "no checks reported"},
        ):
            with self.subTest(response=response):
                process, calls = self.watch(response, self.snapshot(check()))
                self.assertEqual(process.returncode, 2, process.stdout + process.stderr)
                self.assert_read_only(calls, 1)

    def test_empty_or_pending_rollup_hits_the_poll_budget(self):
        for response in (self.snapshot(), self.snapshot(check(None, status="QUEUED"))):
            with self.subTest(response=response):
                process, calls = self.watch(response)
                self.assertEqual(process.returncode, 2, process.stdout + process.stderr)
                self.assert_read_only(calls, 4)

    def test_invalid_budget_and_old_positional_cli_are_rejected(self):
        for argv in (["7", "--max-polls", "0"], ["7", "--max-polls", "later"], ["7", "2", "4"]):
            with self.subTest(argv=argv):
                process = gdd_process.run([sys.executable, str(WATCHER), *argv], capture_output=True,
                                          text=True, timeout=10)
                self.assertEqual(process.returncode, 3, process.stdout + process.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
