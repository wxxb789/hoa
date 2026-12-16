"""Run-plan resume advice, view, status, and duration tests for gdd.py (offline)."""
import json
import os
import unittest
from unittest import mock

import agent_run
import gdd_process
from gdd_test_support import remove_tree, run_python_cli
from test_gdd import DELIVERY, dead_pid, read, write
from test_run_plan import GDD, InProcessRunPlanCase, RunPlanCase


class ResumeAdviceTests(RunPlanCase):
    """Every terminal non-done `wait` outcome is reconciled, never resumed raw."""
    OMP_SESSION = "00000000-0000-7000-8000-000000000001"  # the session id in omp.ok.ndjson

    def assert_policy(self, ended, session_id):
        self.assertIn("attempt is recorded", ended.stderr)
        self.assertIn("reconciles the run's partial work first (phase 7)", ended.stderr)
        self.assertIn("a further attempt is a new gdd.py stage dispatch that spends a round", ended.stderr)
        self.assertIn("--over-budget with the owner's approval", ended.stderr)
        for stream in (ended.stdout, ended.stderr):
            self.assertNotIn("--resume", stream)
            self.assertNotIn("start --name", stream)
            self.assertNotIn(session_id, stream)

    def wait_stub(self, exit_code, observed, *, plan):
        if plan:
            self.setup({})
        done = self.stage("implement", "--wait", env={"STUB_EXIT": str(exit_code)})
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"wait: run ended in {observed} (exit={exit_code}) instead of done", done.stderr)
        self.assertNotIn("ce-work", done.stderr)
        state = self.run_state()
        self.assertEqual(state["session_id"], self.OMP_SESSION)
        self.assert_policy(done, self.OMP_SESSION)

    def test_wait_failed_with_and_without_a_plan_uses_one_policy(self):
        self.wait_stub(1, "failed", plan=False)
        self.wait_stub(1, "failed", plan=True)

    def test_wait_killed_with_and_without_a_plan_uses_one_policy(self):
        self.wait_stub(143, "killed", plan=False)
        self.wait_stub(143, "killed", plan=True)

    def test_wait_failure_for_a_review_stage_omits_the_ce_work_rule(self):
        done = self.stage("review", "--base", self.base, "--wait", env={"STUB_EXIT": "1"})
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("wait: run ended in failed (exit=1) instead of done", done.stderr)
        self.assertNotIn("ce-work", done.stderr)
        self.assert_policy(done, self.OMP_SESSION)

    def static_launcher(self):
        """A launcher double that materializes STATIC_RUN_STATE as the run's state.json."""
        path = os.path.join(self.tmp, "static-run.py")
        write(path, "\n".join([
            "import json, os, sys",
            "name = sys.argv[sys.argv.index('--name') + 1]",
            "run_dir = os.path.join(os.environ['GDD_RUN_ROOT'], '2026-03-01', name)",
            "os.makedirs(run_dir, exist_ok=True)",
            "state = json.loads(os.environ['STATIC_RUN_STATE'])",
            "state.update(name=name, cwd=os.environ['STATIC_RUN_CWD'])",
            "with open(os.path.join(run_dir, 'state.json'), 'w', encoding='utf-8') as handle:",
            "    json.dump(state, handle)",
            "print('started:', name)",
            "print('run dir:', run_dir)",
        ]) + "\n")
        return path

    def wait_static(self, payload, observed, *, plan):
        if plan:
            self.setup({})
        done = self.stage("implement", "--wait", env={
            "GDD_LAUNCHER": self.static_launcher(),
            "STATIC_RUN_STATE": json.dumps(payload),
            "STATIC_RUN_CWD": self.repo,
        })
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(f"wait: run ended in {observed} (exit=-) instead of done", done.stderr)
        self.assertNotIn("ce-work", done.stderr)
        self.assert_policy(done, payload["session_id"])

    def test_wait_stale_with_and_without_a_plan_uses_one_policy(self):
        pid, recorded = dead_pid(self.children)
        payload = {"agent": "omp", "state": "running", "exit": None,
                   "started": "2026-03-01T00:00:00+00:00", "ended": None, "duration_s": None,
                   "session_id": "static-stale-session", "pid": pid, "pid_identity": recorded}
        self.wait_static(payload, "stale", plan=False)
        self.wait_static(payload, "stale", plan=True)

    def test_wait_unknown_with_and_without_a_plan_uses_one_policy(self):
        payload = {"agent": "omp", "state": "unknown", "exit": None,
                   "started": "2026-03-01T00:00:00+00:00", "ended": None, "duration_s": None,
                   "session_id": "static-unknown-session"}
        self.wait_static(payload, "unknown", plan=False)
        self.wait_static(payload, "unknown", plan=True)

    def test_wait_timeout_never_prints_a_raw_resume(self):
        import gdd

        for plan in (False, True):
            with self.subTest(plan=plan):
                if plan:
                    self.setup({})
                remove_tree(os.path.join(self.state_home, "hoa", "gdd", "runs"))
                payload = {"agent": "omp", "state": "running", "exit": None,
                           "started": "2026-03-01T00:00:00+00:00", "ended": None,
                           "duration_s": None, "session_id": "static-timeout-session",
                           "pid": os.getpid(), "pid_identity": agent_run.identity(os.getpid())}
                ticks = iter([0.0, 21601.0])
                with mock.patch.object(gdd.time, "time",
                                       side_effect=lambda: next(ticks, 21601.0)), \
                     mock.patch.object(gdd.time, "sleep"):
                    done = run_python_cli(
                        GDD, "stage", "--repo", self.repo, "--goal", "0001",
                        "--stage", "implement", "--wait",
                        env={**self.env, "GDD_LAUNCHER": self.static_launcher(),
                             "STATIC_RUN_STATE": json.dumps(payload),
                             "STATIC_RUN_CWD": self.repo},
                        main=gdd.main,
                    )
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("wait: run still not finished after 6h:", done.stderr)
                for stream in (done.stdout, done.stderr):
                    self.assertNotIn("--resume", stream)
                    self.assertNotIn("start --name", stream)
                    self.assertNotIn(payload["session_id"], stream)


class ExactRepoMatchTests(RunPlanCase):
    def other_repo(self):
        other = os.path.join(self.tmp, "other-workrepo")
        os.makedirs(other, exist_ok=True)

        def run(*args):
            return gdd_process.run(["git", "-C", other, *args], env=self.env,
                                   capture_output=True, text=True, check=True)

        run("init", "-q", "-b", "main")
        write(os.path.join(other, "file.txt"), "x\n")
        run("add", "-A")
        run("commit", "-q", "-m", "init")
        return other

    def test_plan_governed_accounting_matches_the_repo_key_exactly(self):
        other = self.other_repo()
        self.append_row("implement", repo=other)
        self.append_row("implement", repo=other)
        # Without a plan, round counting keeps the legacy substring match.
        refused = self.stage("implement", "--dry-run")
        self.assertEqual(refused.returncode, 3, refused.stdout)
        self.assertIn("has already run 2x", refused.stderr)

        # With a plan, this repo's key is counted exactly: another repo's rows spend nothing.
        self.setup({"budgets": {"rounds": {"implement": 10}, "token_cap": 50}})
        self.craft_usage_run("other-workrepo-0001-implement", usage={"total_tokens": 100})
        self.append_dispatch("implement", "other-workrepo-0001-implement", repo=other)
        token_allowed = self.stage("implement", "--dry-run")
        self.assertEqual(token_allowed.returncode, 0, token_allowed.stderr)

        self.setup({"budgets": {"rounds": {"implement": 1}}})
        rounds_allowed = self.stage("implement", "--dry-run")
        self.assertEqual(rounds_allowed.returncode, 0, rounds_allowed.stderr)


class PlanPathTests(RunPlanCase):
    def test_unsafe_goal_segments_are_rejected_by_setup_but_legacy_for_stage(self):
        for goal in ("a/b", "a\\b", "..", ".", "C:/x", ""):
            with self.subTest(goal=goal):
                rejected = self.run_tool(GDD, "setup", "--repo", self.repo, "--goal", goal,
                                         "--plan-file", self.write_source({}))
                self.assertEqual(rejected.returncode, 2, rejected.stdout)
                self.assertIn("goal", rejected.stderr)
        # No plan file can exist for an unsafe segment, so stage lookup keeps origin/main's
        # behavior: render the legacy prompt instead of failing before the dispatch guards.
        rendered = self.run_tool(GDD, "stage", "--repo", self.repo, "--goal", "a/b",
                                 "--stage", "implement", "--dry-run",
                                 env={"GDD_DISPATCH_GUARDS": "off"})
        self.assertEqual(rendered.returncode, 0, rendered.stdout + rendered.stderr)
        self.assertNotIn("run plan", rendered.stderr)
        self.assertTrue(rendered.stdout.startswith("prompt: "), rendered.stdout)

    def test_status_with_an_unsafe_repo_selector_keeps_legacy_bytes(self):
        cmd = [DELIVERY, "show", "--repo", "../evil", "--goal", "0001",
               "--state-file", os.path.join(self.state_home, "hoa", "gdd", "ledger.tsv"),
               "--task-root", os.path.join(self.state_home, "hoa", "gdd", "tasks"),
               "--run-root", os.path.join(self.state_home, "hoa", "gdd", "runs")]
        direct = self.run_tool(*cmd)
        self.assertEqual(direct.returncode, 0, direct.stderr)
        status = self.run_tool(GDD, "status", "--repo", "../evil", "--goal", "0001")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(status.stdout, direct.stdout)
        self.assertNotIn("RUN PLAN", status.stdout)

    def test_a_linked_goal_directory_cannot_escape_the_task_root(self):
        outside = os.path.join(self.tmp, "outside-target")
        os.makedirs(outside)
        link = os.path.join(self.state_home, "hoa", "gdd", "tasks", "workrepo-0001")
        os.makedirs(os.path.dirname(link), exist_ok=True)
        reason = ""
        try:
            os.symlink(outside, link, target_is_directory=True)
        except OSError as exc:
            reason = str(exc)
            if os.name == "nt":
                created = gdd_process.run(["cmd", "/c", "mklink", "/J", link, outside],
                                          capture_output=True, text=True, env=self.env)
                reason = "" if created.returncode == 0 else f"{reason}; mklink /J: {created.stderr.strip()}"
        if reason:
            self.skipTest(f"cannot create a directory link on this platform: {reason}")
        rejected = self.setup_without_file()
        self.assertEqual(rejected.returncode, 2, rejected.stdout)
        self.assertIn("outside", rejected.stderr)
        self.assertFalse(os.path.exists(os.path.join(outside, "run-plan.json")))

    def test_plan_write_replaces_atomically_and_keeps_the_previous_file(self):
        import gdd

        path = self.plan_path()
        write(path, '{"notes": ["first"]}')

        def interrupted(value, handle, **kwargs):
            handle.write('{"notes": ["sec')  # a partial write, as an interrupted update would make
            raise RuntimeError("interrupted")

        with mock.patch.object(gdd.json, "dump", interrupted):
            with self.assertRaises(RuntimeError):
                gdd.write_run_plan(path, {"notes": ["second"]})
        self.assertEqual(read(path), '{"notes": ["first"]}')
        leftovers = [name for name in os.listdir(os.path.dirname(path))
                     if name.startswith(".run-plan.json.")]
        self.assertEqual(leftovers, [])


class ShimGuardTests(RunPlanCase):
    @unittest.skipUnless(os.name == "nt", "the batch-shim guard is Windows-only")
    def test_plan_model_through_a_cmd_shim_is_rejected_before_spawn(self):
        launcher = os.path.join(self.tmp, "fake-launcher.cmd")
        write(launcher, "@echo off\necho started: %1\n")
        self.setup({"roles": {"implement": {"model": "bad%model"}}})
        refused = self.stage("implement", env={"GDD_LAUNCHER": launcher})
        self.assertEqual(refused.returncode, 3, refused.stdout)
        self.assertIn("shim", refused.stderr)
        self.assertEqual(self.run_dirs(), [])


class LedgerViewTests(RunPlanCase):
    def test_setup_rows_never_replace_an_earlier_actionable_checkpoint(self):
        appended = self.run_tool(DELIVERY, "append", "--repo", self.repo, "--goal", "0001",
                                 "--stage", "implement", "--base", self.base, "--head", self.head,
                                 "--next", "review")
        self.assertEqual(appended.returncode, 0, appended.stderr)
        done = self.setup_without_file()
        self.assertEqual(done.returncode, 0, done.stderr)
        show = self.run_tool(DELIVERY, "show", "--repo", self.repo, "--goal", "0001",
                             "--state-file", os.path.join(self.state_home, "hoa", "gdd", "ledger.tsv"),
                             "--task-root", os.path.join(self.state_home, "hoa", "gdd", "tasks"),
                             "--run-root", os.path.join(self.state_home, "hoa", "gdd", "runs"))
        self.assertEqual(show.returncode, 0, show.stderr)
        latest, _, history = show.stdout.partition("HISTORY")
        self.assertIn("stage: implement", latest)
        self.assertIn("next_action: review", latest)
        self.assertNotIn("stage: setup", latest)
        self.assertIn("setup", history)
        listing = self.run_tool(DELIVERY, "list",
                                "--state-file", os.path.join(self.state_home, "hoa", "gdd", "ledger.tsv"))
        self.assertEqual(listing.returncode, 0, listing.stderr)
        self.assertIn(" implement ", listing.stdout)
        self.assertNotIn(" setup ", listing.stdout)


class StatusTests(RunPlanCase):
    def legacy_show(self):
        return self.run_tool(DELIVERY, "show", "--repo", self.repo, "--goal", "0001",
                             "--state-file", os.path.join(self.state_home, "hoa", "gdd", "ledger.tsv"),
                             "--task-root", os.path.join(self.state_home, "hoa", "gdd", "tasks"),
                             "--run-root", os.path.join(self.state_home, "hoa", "gdd", "runs"))

    def test_status_without_a_plan_matches_main_show_bytes(self):
        self.append_implement()
        row = self.ledger()[-1]
        # The bytes origin/main's cmd_status passed through for one implement row.
        expected = "\n".join([
            "LATEST",
            f"ts: {row['ts']}",
            "repo: workrepo",
            "goal: 0001",
            "stage: implement",
            f"base_sha: {self.base}",
            f"head_sha: {self.head}",
            "pr: -",
            "gates: -",
            "rounds_simplify: -",
            "rounds_review: -",
            "findings: -",
            "next_action: -",
            "note: -",
            "",
            "HISTORY",
            f"{row['ts']} implement {self.head[:7]} - -",
            "",
        ])
        status = self.run_tool(GDD, "status", "--repo", self.repo, "--goal", "0001")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertTrue(status.stdout.startswith(expected + "\nLIVE\n"), status.stdout)
        self.assertNotIn("RUN PLAN", status.stdout)
        direct = self.legacy_show()
        self.assertEqual(direct.returncode, 0, direct.stderr)
        self.assertEqual(status.stdout, direct.stdout)

    def test_status_with_an_empty_plan_shows_the_path_and_default_caps(self):
        self.setup_without_file()
        out = self.status()
        self.assertIn("RUN PLAN", out)
        self.assertIn(f"plan: {self.plan_path()}", out)
        self.assertIn("implement: rounds=0/2 tokens=0 unknown=0", out)
        self.assertNotIn("no run plan", out)

    def test_status_reports_launcher_usage_and_links_the_goal_total_to_the_cap(self):
        self.setup({"roles": {"implement": {"model": "m1"}},
                    "budgets": {"rounds": {"implement": 3}, "token_cap": 100}})
        self.craft_usage_run("workrepo-0001-implement", usage={"total_tokens": 60})
        self.append_dispatch("implement", "workrepo-0001-implement")
        self.append_dispatch("review", "workrepo-0001-review")  # no state.json: unknown
        out = self.status()
        self.assertIn(f"plan: {self.plan_path()}", out)
        self.assertIn('"token_cap": 100', out)
        self.assertIn("implement: rounds=1/3 tokens=60 unknown=0", out)
        self.assertIn("review: rounds=1/2 tokens=0 unknown=1", out)
        self.assertIn("tokens: 60 used, 1 unknown (cap 100)", out)

    def test_status_normalizes_a_tilde_repo_like_delivery_state(self):
        self.setup({"budgets": {"rounds": {"implement": 3}}})
        env = {"HOME": self.tmp, "USERPROFILE": self.tmp}
        done = self.run_tool(GDD, "status", "--repo", "~/workrepo", "--goal", "0001", env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f"plan: {self.plan_path()}", done.stdout)


class InvalidPlanTests(RunPlanCase):
    def test_invalid_plan_names_the_offending_key_path(self):
        cases = [
            ({"rolez": {}}, "rolez"),
            ({"roles": {"implemnt": {"model": "m"}}}, "roles.implemnt"),
            ({"roles": {"implement": {"agnt": "x"}}}, "roles.implement.agnt"),
            ({"roles": {"implement": {"model": 7}}}, "roles.implement.model"),
            ({"budgets": {"rounds": {"implement": "2"}}}, "budgets.rounds.implement"),
            ({"budgets": {"token_cap": "many"}}, "budgets.token_cap"),
            ({"notes": "n"}, "notes"),
        ]
        for plan, path in cases:
            with self.subTest(path=path):
                rejected = self.setup(plan)
                self.assertEqual(rejected.returncode, 2, rejected.stdout)
                self.assertIn(path, rejected.stderr)
                self.assertFalse(os.path.exists(self.plan_path()))

    def test_stage_refuses_a_hand_edited_invalid_plan(self):
        write(self.plan_path(), json.dumps({"roles": {"implement": {"agnt": "x"}}}))
        refused = self.stage("implement", "--dry-run")
        self.assertEqual(refused.returncode, 2, refused.stdout)
        self.assertIn("roles.implement.agnt", refused.stderr)

    def test_zero_rounds_zero_durations_and_bad_role_values_are_rejected_by_key(self):
        cases = [
            ({"budgets": {"rounds": {"implement": 0}}}, "budgets.rounds.implement"),
            ({"budgets": {"max_time": 0}}, "budgets.max_time"),
            ({"budgets": {"max_time": "soon"}}, "budgets.max_time"),
            ({"roles": {"implement": {"max_time": "0m"}}}, "roles.implement.max_time"),
            ({"roles": {"implement": {"agent": "om p"}}}, "roles.implement.agent"),
            ({"roles": {"implement": {"model": "a=b"}}}, "roles.implement.model"),
            ({"roles": {"implement": {"thinking": "hi there"}}}, "roles.implement.thinking"),
        ]
        for plan, path in cases:
            with self.subTest(path=path):
                rejected = self.setup(plan)
                self.assertEqual(rejected.returncode, 2, rejected.stdout)
                self.assertIn(path, rejected.stderr)
                self.assertFalse(os.path.exists(self.plan_path()))

    def test_null_caps_and_valid_durations_are_accepted(self):
        done = self.setup({"roles": {"review": {"max_time": "7m"}},
                           "budgets": {"rounds": {"implement": None}, "max_time": "0.5h",
                                       "token_cap": None}})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


class NoPlanByteTests(RunPlanCase):
    def test_no_plan_dispatch_row_note_records_run_name(self):
        done = self.stage("implement")  # no --wait: only the dispatch row lands
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        dispatch = [row for row in self.ledger() if row["stage"] == "implement"][-1]
        self.assertEqual((dispatch["next_action"], dispatch["note"]),
                         ("implement", "run=workrepo-0001-implement"))
    def test_no_plan_completion_note_matches_main(self):
        done = self.stage("implement", "--wait")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        state = json.loads(read(os.path.join(self.run_dirs()[0], "state.json")))
        expected = (
            f"exit={state['exit']} "
            f"dur={state['duration_s']} "
            f"head={self.head[:7]}"
        )
        self.assertEqual(self.ledger()[-1]["note"], expected)
        self.assertNotIn("role=", self.ledger()[-1]["note"])

    def test_a_plan_adds_the_run_note_and_the_completion_metadata(self):
        self.setup({})
        done = self.stage("implement", "--wait")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        dispatch = [row for row in self.ledger()
                    if row["stage"] == "implement" and row["note"].startswith("run=")]
        self.assertEqual(len(dispatch), 1)
        completion = self.ledger()[-1]["note"]
        self.assertIn(" role=implement ", completion)
        self.assertIn(" tokens=", completion)


class UsageTruthTests(InProcessRunPlanCase):
    def test_an_all_zero_accumulator_is_unknown(self):
        self.setup({"budgets": {"token_cap": 10}})
        self.craft_usage_run("zero-a", usage={"total_tokens": 0})
        self.craft_usage_run("zero-b", usage={"input_tokens": 0, "output_tokens": 0})
        self.append_dispatch("implement", "zero-a")
        self.append_dispatch("implement", "zero-b")
        out = self.status()
        self.assertIn("tokens: 0 used, 2 unknown (cap 10)", out)

    def test_only_recognized_terminal_states_are_summed(self):
        self.setup({"budgets": {"token_cap": 100}})
        self.craft_usage_run("done-1", usage={"total_tokens": 1}, state="done")
        self.craft_usage_run("failed-2", usage={"total_tokens": 2}, state="failed", exit_code=1)
        self.craft_usage_run("killed-4", usage={"total_tokens": 4}, state="killed", exit_code=143)
        pid, recorded = dead_pid(self.children)
        self.craft_usage_run("stale-8", usage={"total_tokens": 8}, state="running", extra={
            "started": "2000-01-01T00:00:00+00:00", "pid": pid, "pid_identity": recorded})
        self.craft_usage_run("running-100", usage={"total_tokens": 100}, state="running")
        self.craft_usage_run("unknown-200", usage={"total_tokens": 200}, state="unknown")
        self.craft_usage_run("weird-400", usage={"total_tokens": 400}, state="weird")
        missing = self.craft_usage_run("missing-state", usage={"total_tokens": 800})
        write(os.path.join(missing, "state.json"), json.dumps({"name": "missing-state"}))
        for name in ("done-1", "failed-2", "killed-4", "stale-8", "running-100",
                     "unknown-200", "weird-400", "missing-state"):
            self.append_dispatch("implement", name)
        out = self.status()
        self.assertIn("tokens: 15 used, 4 unknown (cap 100)", out)


class DurationTests(RunPlanCase):
    def test_the_validator_matches_the_launcher_grammar(self):
        import gdd

        for value in ("90", "90s", "0.5h", " 7m ", "0.00001"):
            with self.subTest(value=value):
                self.assertEqual(gdd.duration_seconds(value), agent_run.max_time_seconds(value))
        self.assertEqual(gdd.duration_seconds(900), 900.0)
        # A number is judged in the plain decimal form it is forwarded as, which the launcher accepts.
        for value, forwarded in ((0.5, "0.5"), (0.00001, "0.00001"), (30.5, "30.5"), (900.0, "900")):
            with self.subTest(value=value):
                self.assertEqual(gdd.forwarded_duration(value), forwarded)
                self.assertEqual(gdd.duration_seconds(value), agent_run.max_time_seconds(forwarded))
        for value in (0, -1, True, 0.0, 1e-400, float("inf"), float("nan"), 10**400,
                      "0m", "soon", "1e3", "9" * 320 + "h"):
            with self.subTest(value=value):
                self.assertIsNone(gdd.duration_seconds(value))

    def test_setup_rejects_unforwardable_or_overflowing_durations_by_key(self):
        cases = [
            ({"roles": {"review": {"max_time": 0.0}}}, "roles.review.max_time"),
            ({"roles": {"implement": {"max_time": float("nan")}}}, "roles.implement.max_time"),
            ({"budgets": {"max_time": 10**400}}, "budgets.max_time"),
            ({"budgets": {"max_time": float("inf")}}, "budgets.max_time"),
            ({"budgets": {"max_time": "9" * 320 + "h"}}, "budgets.max_time"),
        ]
        for plan, path in cases:
            with self.subTest(path=path):
                rejected = self.setup(plan)
                self.assertEqual(rejected.returncode, 2, rejected.stdout)
                self.assertIn(path, rejected.stderr)
                self.assertFalse(os.path.exists(self.plan_path()))

    def test_a_whole_number_of_seconds_is_forwarded_as_an_integer(self):
        self.setup({"budgets": {"max_time": 900.0}})
        done = self.stage("implement", "--wait")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        [run_dir] = [d for d in self.run_dirs() if ".prev-" not in os.path.basename(d)]
        state = json.loads(read(os.path.join(run_dir, "state.json")))
        # The launcher records the forwarded --max-time: the integer form, not "900.0".
        self.assertEqual(state["max_time"], "900")

    def test_a_fractional_number_of_seconds_is_forwarded_in_plain_decimal(self):
        self.setup({"budgets": {"max_time": 30.5}})
        done = self.stage("implement", "--wait")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        [run_dir] = [d for d in self.run_dirs() if ".prev-" not in os.path.basename(d)]
        state = json.loads(read(os.path.join(run_dir, "state.json")))
        self.assertEqual(state["max_time"], "30.5")


class GoalOnlyShowTests(RunPlanCase):
    def other_repo(self):
        other = os.path.join(self.tmp, "otherrepo")
        os.makedirs(other, exist_ok=True)

        def run(*args):
            return gdd_process.run(["git", "-C", other, *args], env=self.env,
                                   capture_output=True, text=True, check=True)

        run("init", "-q", "-b", "main")
        write(os.path.join(other, "file.txt"), "x\n")
        run("add", "-A")
        run("commit", "-q", "-m", "init")
        return other

    def test_goal_only_show_derives_live_and_state_path_from_the_latest_row(self):
        other = self.other_repo()
        self.append_row("implement", repo=self.repo, goal="0001")
        appended = self.run_tool(DELIVERY, "append", "--repo", other, "--goal", "0001",
                                 "--stage", "setup")
        self.assertEqual(appended.returncode, 0, appended.stderr)
        show = self.run_tool(DELIVERY, "show", "--goal", "0001",
                             "--state-file", os.path.join(self.state_home, "hoa", "gdd", "ledger.tsv"),
                             "--task-root", os.path.join(self.state_home, "hoa", "gdd", "tasks"),
                             "--run-root", os.path.join(self.state_home, "hoa", "gdd", "runs"),
                             env={"GDD_REPO_ROOT": self.tmp})
        self.assertEqual(show.returncode, 0, show.stderr)
        latest, _, rest = show.stdout.partition("HISTORY")
        live = rest.partition("LIVE")[2]
        self.assertIn("stage: implement", latest)
        self.assertIn(f"head: {self.head[:7]}", live)
        state_line = show.stdout.split("state_md: ")[-1].strip()
        self.assertIn("workrepo-0001", state_line)
        self.assertNotIn("otherrepo-0001", show.stdout)


if __name__ == "__main__":
    unittest.main()
