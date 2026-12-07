"""Run-plan tests for gdd.py: setup, accounting, caps, notes, routes and status (offline)."""
import json
import os
import re
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, SCRIPTS)
import gdd_process
import agent_run
from gdd_test_support import finalized, remove_tree, route_fixture, run_python_cli, wait_for_json
from test_gdd import DELIVERY, GddCase, dead_pid, read, write

GDD = os.path.join(SCRIPTS, "gdd.py")
REFERENCES = os.path.normpath(os.path.join(SCRIPTS, os.pardir, "references"))


class RunPlanCase(GddCase):
    def plan_path(self, goal="0001"):
        return os.path.join(self.state_home, "gdd", "tasks", f"workrepo-{goal}", "run-plan.json")

    def write_source(self, plan):
        source = os.path.join(self.tmp, "plan-source.json")
        write(source, plan if isinstance(plan, str) else json.dumps(plan))
        return source

    def setup(self, plan, *, env=None):
        return self.run_tool(GDD, "setup", "--repo", self.repo, "--goal", "0001",
                             "--plan-file", self.write_source(plan), env=env)

    def setup_without_file(self, *args, env=None):
        return self.run_tool(GDD, "setup", "--repo", self.repo, "--goal", "0001", *args, env=env)

    def append_row(self, stage, note=None, *, repo=None, goal="0001"):
        args = [DELIVERY, "append", "--repo", repo or self.repo, "--goal", goal,
                "--stage", stage, "--base", self.base, "--head", self.head]
        if note is not None:
            args += ["--note", note]
        done = self.run_tool(*args)
        self.assertEqual(done.returncode, 0, done.stderr)

    def append_implement(self):
        self.append_row("implement")

    def append_dispatch(self, stage, run_name, *, repo=None, goal="0001"):
        self.append_row(stage, f"run={run_name}", repo=repo, goal=goal)

    def craft_usage_run(self, name, *, usage=None, state="done", exit_code=0, cwd=None, extra=None):
        run_dir = os.path.join(self.state_home, "gdd", "runs", "2024-01-01", name)
        payload = {
            "name": name, "agent": "omp", "state": state,
            "exit": None if state == "running" else exit_code,
            "cwd": cwd or self.tmp,
            "started": "2024-01-01T00:00:00+00:00",
            "ended": None if state == "running" else "2024-01-01T00:01:00+00:00",
            "duration_s": None if state == "running" else 60,
        }
        if usage is not None:
            payload["usage"] = usage
        payload.update(extra or {})
        write(os.path.join(run_dir, "state.json"), json.dumps(payload))
        return run_dir

    def status(self):
        done = self.run_tool(GDD, "status", "--repo", self.repo, "--goal", "0001")
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def wait_finalized(self, run_dir):
        return wait_for_json(os.path.join(run_dir, "state.json"),
                             lambda value: finalized(run_dir, value), time.monotonic() + 30)

    def run_state(self, stage="implement"):
        candidates = [d for d in self.run_dirs()
                      if ".prev-" not in os.path.basename(d)
                      and re.search(rf"-{re.escape(stage)}(-a\d+-[0-9a-f]{{6}})?$",
                                    os.path.basename(d))]
        latest = max(candidates, key=lambda d: os.path.getmtime(os.path.join(d, "state.json")))
        return json.loads(read(os.path.join(latest, "state.json")))


class SetupTests(RunPlanCase):
    def test_setup_writes_the_plan_and_appends_a_setup_row(self):
        plan = {"roles": {"implement": {"model": "m1"}}, "notes": ["first"]}
        done = self.setup(plan)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(read(self.plan_path())), plan)
        rows = self.ledger()
        self.assertEqual([(r["stage"], r["base_sha"], r["head_sha"]) for r in rows],
                         [("setup", "-", "-")])
        self.assertIn(self.plan_path(), rows[0]["note"])

        done = self.setup({"notes": ["second"]})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(read(self.plan_path())), {"notes": ["second"]})
        self.assertEqual([r["stage"] for r in self.ledger()], ["setup", "setup"])

    def test_setup_without_inputs_writes_an_empty_plan(self):
        done = self.setup_without_file()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(read(self.plan_path())), {})

    def test_defaults_file_merges_under_the_plan_file(self):
        defaults = {"roles": {"implement": {"model": "dm", "thinking": "dt"},
                              "review": {"model": "rm"}},
                    "budgets": {"rounds": {"implement": 3}, "max_time": 900, "token_cap": 100},
                    "notes": ["default note"]}
        defaults_path = os.path.join(self.tmp, "defaults.json")
        write(defaults_path, json.dumps(defaults))
        write(os.path.join(self.tmp, "config", "gdd", "config.yaml"),
              f"GDD_RUN_PLAN_DEFAULTS: {json.dumps(defaults_path)}\n")
        done = self.setup({"roles": {"implement": {"model": "pm"}},
                           "budgets": {"rounds": {"review": 1}},
                           "notes": ["file note"]})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(read(self.plan_path())), {
            "roles": {"implement": {"model": "pm", "thinking": "dt"}, "review": {"model": "rm"}},
            "budgets": {"rounds": {"implement": 3, "review": 1}, "max_time": 900, "token_cap": 100},
            "notes": ["file note"],
        })


class InProcessRunPlanCase(RunPlanCase):
    def run_tool(self, script, *args, env=None):
        return run_python_cli(script, *args, env={**self.env, **(env or {})})


class DispatchCLITests(RunPlanCase):
    def test_plan_beats_environment_per_field(self):
        self.setup({"roles": {"implement": {"agent": "claude", "model": "plan-model",
                                            "thinking": "plan-think", "max_time": "7m"}}})
        done = self.stage("implement", "--wait", env={
            "GDD_AGENT": "omp", "GDD_MODEL": "env-model", "GDD_THINKING": "env-think",
            "GDD_MAX_TIME": "9m", "STUB_FIXTURE": route_fixture("claude")})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        state = self.run_state()
        self.assertEqual((state["agent"], state["model"], state["thinking"], state["max_time"]),
                         ("claude", "plan-model", "plan-think", "7m"))
        if os.name == "nt":
            self.assertTrue(state["spawn"]["creationflags"] & gdd_process.NO_WINDOW, state["spawn"])

    def test_detached_run_usage_over_cap_refuses_the_next_stage(self):
        self.setup({"budgets": {"token_cap": 1}})
        dispatched = self.stage("implement")
        self.assertEqual(dispatched.returncode, 0, dispatched.stdout + dispatched.stderr)
        [run_dir] = self.run_dirs()
        state = self.wait_finalized(run_dir)
        self.assertGreater(state["usage"]["total_tokens"], 1)
        refused = self.stage("review")
        self.assertEqual(refused.returncode, 3, refused.stdout)
        self.assertIn("token cap 1", refused.stderr)
        self.assertIn(f"{state['usage']['total_tokens']} used", refused.stderr)
        self.assertIn("--over-budget", refused.stderr)
        forced = self.stage("review", "--dry-run", "--over-budget")
        self.assertEqual(forced.returncode, 0, forced.stderr)


class PrecedenceTests(InProcessRunPlanCase):
    def test_flag_beats_plan_then_no_plan_falls_back_to_defaults(self):
        self.setup({"roles": {"implement": {"agent": "dsh", "model": "plan-model",
                                            "thinking": "plan-think", "max_time": "7m"}}})
        done = self.stage("implement", "--wait", "--agent", "omp", "--model", "flag-model",
                          "--thinking", "flag-think", "--max-time", "11m", env={
                              "GDD_MODEL": "env-model", "GDD_THINKING": "env-think",
                              "GDD_MAX_TIME": "9m", "STUB_FIXTURE": route_fixture("omp")})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        state = self.run_state()
        self.assertEqual((state["agent"], state["model"], state["thinking"], state["max_time"]),
                         ("omp", "flag-model", "flag-think", "11m"))

        os.remove(self.plan_path())
        done = self.stage("implement", "--wait")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        state = self.run_state()
        self.assertEqual((state["agent"], state["model"], state["thinking"], state["max_time"]),
                         ("omp", None, None, None))
        self.assertNotIn("--model", json.loads(read(self.record))["argv"])

    def test_budget_max_time_falls_back_below_the_role_and_above_env(self):
        self.setup({"budgets": {"max_time": 900}, "roles": {"review": {"max_time": "7m"}}})
        done = self.stage("implement", "--wait", env={"GDD_MAX_TIME": "9m"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.run_state()["max_time"], "900")

        done = self.stage("review", "--base", self.base, "--wait", env={"GDD_MAX_TIME": "9m"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.run_state("review")["max_time"], "7m")

    def test_role_profile_precedence_and_non_omp_rejection(self):
        self.setup({"roles": {
            "implement": {"agent": "omp", "profile": "plan-prof"},
            "review": {"agent": "claude", "profile": "bad-prof"},
        }})
        # Role profile beats GDD_PROFILE env and config.
        write(os.path.join(self.tmp, "config", "gdd", "config.yaml"), "GDD_PROFILE: cfg-prof\n")
        done = self.stage("implement", "--wait", env={"GDD_PROFILE": "env-prof"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        argv = json.loads(read(self.record))["argv"]
        self.assertEqual(argv[argv.index("--profile"):argv.index("--profile") + 2], ["--profile", "plan-prof"])

        # Explicit --profile beats role profile.
        done = self.stage("implement", "--wait", "--profile", "flag-prof", env={"GDD_PROFILE": "env-prof"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        argv = json.loads(read(self.record))["argv"]
        self.assertEqual(argv[argv.index("--profile"):argv.index("--profile") + 2], ["--profile", "flag-prof"])

        # Explicit role.profile on a non-omp route fails clearly rather than silently dropping it.
        failed = self.stage("review", "--base", self.base, env={"STUB_FIXTURE": route_fixture("claude")})
        self.assertEqual(failed.returncode, 3)
        self.assertIn("OMP compatibility flags", failed.stderr)


class NotesTests(RunPlanCase):
    def prompt_of(self, env=None):
        dry = self.stage("implement", "--dry-run", env=env)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        return read(dry.stdout.splitlines()[0].removeprefix("prompt: "))

    def expected_implement_prompt(self):
        text = read(os.path.join(REFERENCES, "stage-templates", "implement.md"))
        variables = {
            "REPO_PATH": self.repo,
            "REPO_NAME": "workrepo",
            "GOAL": "0001",
            "GOAL_FILE": os.path.join(self.repo, "docs/goals", "0001-first.md"),
            "BASE_SHA": self.base,
            "HEAD_SHA": self.head,
            "GATES": "-",
            "FINDINGS_FILE": "-",
            "RESULT_SCHEMA": os.path.join(REFERENCES, "stage-result.schema.json"),
        }
        for key, value in variables.items():
            text = text.replace("${" + key + "}", value)
        return text

    def test_notes_are_appended_verbatim_and_absent_without_a_plan(self):
        expected = self.expected_implement_prompt()
        self.assertEqual(self.prompt_of(), expected)

        self.setup({"roles": {"implement": {"model": "m"}}})
        self.assertEqual(self.prompt_of(), expected)  # a plan without notes changes nothing

        notes = ["Do not touch the ledger parser.", "Keep ${GOAL} verbatim."]
        self.setup({"roles": {"implement": {"model": "m"}}, "notes": notes})
        prompt = self.prompt_of()
        head, _, section = prompt.partition("## Owner notes (run plan)")
        self.assertEqual(head.rstrip("\n"), expected.rstrip("\n"))
        self.assertEqual(section.strip().splitlines(), [f"- {note}" for note in notes])

    def test_multiline_note_bytes_are_appended_without_newline_translation(self):
        self.setup({"notes": ["line1\r\nline2", "line3"]})
        dry = self.stage("implement", "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        prompt = dry.stdout.splitlines()[0].removeprefix("prompt: ")
        raw = Path(prompt).read_bytes()
        suffix = b"\n\n## Owner notes (run plan)\n\n- line1\r\nline2\n- line3\n"
        self.assertTrue(raw.endswith(suffix), raw[-len(suffix):])
        self.assertNotIn(b"\r\r", raw)
        head = raw[:-len(suffix)].decode("utf-8").replace("\r\n", "\n")
        self.assertEqual(head, self.expected_implement_prompt().rstrip("\n"))


class RoundCapTests(RunPlanCase):
    def test_plan_round_cap_refuses_and_over_budget_overrides(self):
        self.append_implement()
        self.append_implement()
        self.setup({"budgets": {"rounds": {"implement": 3}}})
        allowed = self.stage("implement", "--dry-run")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)  # the default cap 2 would refuse

        self.setup({"budgets": {"rounds": {"implement": 1}}})
        refused = self.stage("implement", "--dry-run")
        self.assertEqual(refused.returncode, 3, refused.stdout)
        self.assertIn("has already run 2x for this goal (cap 1)", refused.stderr)
        self.assertIn("--over-budget", refused.stderr)
        allowed = self.stage("implement", "--dry-run", "--over-budget")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)

    def test_a_null_round_cap_still_enforces_the_default(self):
        self.setup({"budgets": {"rounds": {"implement": None}}})
        self.append_implement()
        self.append_implement()
        refused = self.stage("implement", "--dry-run")
        self.assertEqual(refused.returncode, 3, refused.stdout)
        self.assertIn("cap 2", refused.stderr)


class UsageNoteTests(InProcessRunPlanCase):
    def reported_launcher(self, name, *, state=None):
        launcher = os.path.join(self.tmp, name)
        payload = {"name": "workrepo-0001-implement", "state": "done", "exit": 0,
                   "cwd": self.repo, "started": "2024-01-01T00:00:00+00:00",
                   "ended": "2024-01-01T00:01:00+00:00", "duration_s": 3.5}
        payload.update(state or {})
        write(launcher, (
            "import json, os\n"
            "from datetime import datetime\n"
            "root = os.environ['GDD_RUN_ROOT']\n"
            "name = 'workrepo-0001-implement'\n"
            "run_dir = os.path.join(root, datetime.now().strftime('%Y-%m-%d'), name)\n"
            "os.makedirs(run_dir, exist_ok=True)\n"
            "with open(os.path.join(run_dir, 'state.json'), 'w', encoding='utf-8') as handle:\n"
            f"    json.dump({payload!r}, handle)\n"
            "print('started:', name)\n"
            "print('run dir:', run_dir)\n"
        ))
        return launcher

    def test_completion_note_records_usage_fields(self):
        self.setup({})
        done = self.stage("implement", "--wait")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        note = self.ledger()[-1]["note"]
        self.assertTrue(note.startswith("exit=0 "), note)
        self.assertIn("role=implement", note)
        self.assertIn("route=omp", note)
        self.assertIn("model=default", note)
        self.assertIn("thinking=default", note)
        match = re.search(r"wall=([0-9.]+)s tokens=([0-9]+)", note)
        self.assertIsNotNone(match, note)
        self.assertEqual(int(match.group(2)), self.run_state()["usage"]["total_tokens"])

    def test_completion_note_reports_unknown_without_usage(self):
        self.setup({})
        launcher = self.reported_launcher("no-usage-launcher.py")
        done = self.stage("implement", "--wait", env={"GDD_LAUNCHER": launcher})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        note = self.ledger()[-1]["note"]
        self.assertIn("wall=3.5s tokens=unknown", note)
        self.assertNotIn("tokens=0", note)

    def test_completion_note_prefers_state_fields_marked_observed(self):
        self.setup({})
        launcher = self.reported_launcher("reported-launcher.py", state={
            "agent": "actual-agent", "model": "actual-model", "thinking": "actual-thinking",
            "model_observed": True, "thinking_observed": True,
            "usage": {"total_tokens": 7}})
        done = self.stage("implement", "--wait", "--agent", "omp", "--model", "requested-model",
                          "--thinking", "requested-thinking", env={"GDD_LAUNCHER": launcher})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        note = self.ledger()[-1]["note"]
        self.assertIn("route=actual-agent", note)
        self.assertIn("model=actual-model", note)
        self.assertIn("thinking=actual-thinking", note)
        self.assertIn("tokens=7", note)

    def test_completion_note_labels_unmarked_state_model_as_requested(self):
        # The bundled launcher fills model/thinking from its request arguments, so an
        # unmarked state value is not evidence of what the provider actually resolved.
        self.setup({})
        launcher = self.reported_launcher("unmarked-launcher.py", state={
            "agent": "actual-agent", "model": "actual-model", "thinking": "actual-thinking",
            "usage": {"total_tokens": 7}})
        done = self.stage("implement", "--wait", "--model", "requested-model",
                          "--thinking", "requested-thinking", env={"GDD_LAUNCHER": launcher})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        note = self.ledger()[-1]["note"]
        self.assertIn("route=actual-agent", note)
        self.assertIn("model=req:requested-model", note)
        self.assertIn("thinking=req:requested-thinking", note)
        self.assertNotIn("model=actual-model", note)

    def test_completion_note_marks_requested_values_the_launcher_did_not_report(self):
        self.setup({})
        launcher = self.reported_launcher("silent-launcher.py", state={"usage": {"total_tokens": 7}})
        done = self.stage("implement", "--wait", "--agent", "omp", "--model", "requested-model",
                          "--thinking", "requested-thinking", env={"GDD_LAUNCHER": launcher})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        note = self.ledger()[-1]["note"]
        self.assertIn("route=req:omp", note)
        self.assertIn("model=req:requested-model", note)
        self.assertIn("thinking=req:requested-thinking", note)


class UsageAccountingTests(InProcessRunPlanCase):
    def test_failed_attempt_usage_counts_toward_the_cap(self):
        self.setup({"budgets": {"token_cap": 1}})
        dispatched = self.stage("implement", env={"STUB_EXIT": "1"})
        self.assertEqual(dispatched.returncode, 0, dispatched.stdout + dispatched.stderr)
        [run_dir] = self.run_dirs()
        state = self.wait_finalized(run_dir)
        self.assertEqual(state["state"], "failed")
        self.assertGreater(state["usage"]["total_tokens"], 1)
        refused = self.stage("review", "--dry-run")
        self.assertEqual(refused.returncode, 3, refused.stdout)
        self.assertIn("token cap 1", refused.stderr)

    def test_running_and_legacy_rows_stay_unknown_and_fail_closed_under_token_cap(self):
        self.setup({"budgets": {"token_cap": 10}})
        self.craft_usage_run("workrepo-0001-implement", usage={"total_tokens": 100}, state="running")
        self.append_dispatch("implement", "workrepo-0001-implement")
        self.append_row("implement")  # legacy: no run= reference
        out = self.status()
        self.assertIn("tokens: 0 used, 2 unknown (cap 10)", out)
        refused = self.stage("review", "--dry-run")
        self.assertEqual(refused.returncode, 3, refused.stderr)
        self.assertIn("2 attempt(s) with unknown token usage", refused.stderr)
        allowed = self.stage("review", "--dry-run", "--over-budget")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
    def test_completion_rows_are_display_only_not_accounted(self):
        self.setup({"budgets": {"token_cap": 10}})
        self.append_row("implement", "exit=0 tokens=999")
        self.append_row("verify", "exit=0 tokens=777")  # a mechanical stage is never counted
        out = self.status()
        self.assertIn("tokens: 0 used, 0 unknown (cap 10)", out)
        allowed = self.stage("implement", "--dry-run")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)

    def test_malformed_usage_is_unknown_and_fails_closed_under_token_cap(self):
        self.setup({"budgets": {"token_cap": 10}})
        self.craft_usage_run("a", usage={"total_tokens": -5})       # negative
        self.craft_usage_run("b", usage={"total_tokens": 1.5})      # fractional
        self.craft_usage_run("c", usage={"total_tokens": "9"})      # not a number
        self.craft_usage_run("d", usage={"input_tokens": 3, "output_tokens": 4,
                                         "cache_read_tokens": 1000})
        self.craft_usage_run("e", usage={"input_tokens": 3, "cache_read_tokens": 1000})
        for name in ("a", "b", "c", "d", "e"):
            self.append_dispatch("implement", name)
        out = self.status()
        self.assertIn("tokens: 7 used, 4 unknown (cap 10)", out)
        refused = self.stage("review", "--dry-run")
        self.assertEqual(refused.returncode, 3, refused.stderr)
        self.assertIn("4 attempt(s) with unknown token usage", refused.stderr)
        allowed = self.stage("review", "--dry-run", "--over-budget")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)

class AttemptNameTests(InProcessRunPlanCase):
    ATTEMPT_NAME = re.compile(r"^(?P<stem>.+)-a(?P<attempt>\d+)-(?P<ident>[0-9a-f]{6})$")

    def dispatched(self, output):
        name = re.search(r"(?m)^run: (\S+)$", output)
        run_dir = re.search(r"(?m)^run_dir: (.+)$", output)
        self.assertIsNotNone(name, output)
        self.assertIsNotNone(run_dir, output)
        return name.group(1), run_dir.group(1).strip()

    def attempt_parts(self, name):
        match = self.ATTEMPT_NAME.fullmatch(name)
        self.assertIsNotNone(match, name)
        return match.groupdict()

    def patch_usage(self, run_dir, tokens):
        state_path = os.path.join(run_dir, "state.json")
        state = json.loads(read(state_path))
        state["usage"] = {"total_tokens": tokens}
        write(state_path, json.dumps(state))

    def test_plan_run_name_shortens_the_repo_and_keeps_goal_and_suffix(self):
        import gdd

        long_repo = "r" * 34
        first = gdd.plan_run_name(long_repo, "0001", "implement", 1, "aaaaaa")
        second = gdd.plan_run_name(long_repo, "0002", "implement", 2, "bbbbbb")
        limit = len(agent_run.sanitize("x" * 4096))
        self.assertEqual(first, agent_run.sanitize(first), first)
        self.assertEqual(second, agent_run.sanitize(second), second)
        self.assertLessEqual(len(first), limit)
        # delivery-state.py show finds a goal's runs by name, so the goal must survive whole.
        self.assertTrue(first.endswith("-0001-implement-a1-aaaaaa"), first)
        self.assertTrue(second.endswith("-0002-implement-a2-bbbbbb"), second)

    def test_a_run_name_already_on_disk_is_never_handed_out(self):
        import gdd

        root = os.path.join(self.tmp, "runs-probe")
        taken = gdd.plan_run_name("workrepo", "0001", "implement", 1, "aaaaaa")
        # A live run on one day and an archived one on another both block the name.
        os.makedirs(os.path.join(root, "2026-11-20", taken + ".prev-1"))
        os.makedirs(os.path.join(root, "2026-11-21", gdd.plan_run_name("workrepo", "0001", "implement", 1, "bbbbbb")))
        ids = iter(["aaaaaa", "bbbbbb", "cccccc"])
        name = gdd.unused_plan_run_name(root, "workrepo", "0001", "implement", 1, new_id=lambda: next(ids))
        self.assertTrue(name.endswith("-a1-cccccc"), name)

    def test_two_dispatches_of_a_stage_use_their_own_names_and_state(self):
        self.setup({"budgets": {"rounds": {"implement": 10}, "token_cap": 100000}})
        first = self.stage("implement", "--wait")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        first_name, first_dir = self.dispatched(first.stdout)
        second = self.stage("implement", "--wait")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        second_name, second_dir = self.dispatched(second.stdout)
        first_parts, second_parts = self.attempt_parts(first_name), self.attempt_parts(second_name)
        self.assertEqual(first_parts["stem"], "workrepo-0001-implement")
        self.assertEqual((first_parts["attempt"], second_parts["attempt"]), ("1", "2"))
        self.assertNotEqual(first_parts["ident"], second_parts["ident"])
        dispatch_notes = [row["note"] for row in self.ledger()
                          if row["stage"] == "implement" and row["note"].startswith("run=")]
        self.assertEqual(dispatch_notes, [f"run={first_name}", f"run={second_name}"])
        self.assertTrue(os.path.isdir(first_dir), first_dir)
        self.assertTrue(os.path.isdir(second_dir), second_dir)

        self.patch_usage(first_dir, 11)
        self.patch_usage(second_dir, 22)
        out = self.status()
        self.assertIn("implement: rounds=2/10 tokens=33 unknown=0", out)
        self.assertIn("tokens: 33 used, 0 unknown (cap 100000)", out)

    def test_a_ledger_reset_cannot_alias_an_old_run_dir(self):
        self.setup({"budgets": {"rounds": {"implement": 10}}})
        first = self.stage("implement", "--wait")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        first_name, first_dir = self.dispatched(first.stdout)
        self.assertEqual(self.attempt_parts(first_name)["attempt"], "1")
        # Simulate a lost or hand-edited ledger: the round count starts over. The random
        # identity must keep the new a1 attempt out of the old attempt's run dir.
        os.remove(os.path.join(self.state_home, "gdd", "ledger.tsv"))
        second = self.stage("implement", "--wait")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        second_name, second_dir = self.dispatched(second.stdout)
        self.assertEqual(self.attempt_parts(second_name)["attempt"], "1")
        self.assertNotEqual(first_name, second_name)
        self.assertNotEqual(first_dir, second_dir)
        self.assertTrue(os.path.isdir(first_dir), first_dir)
        self.assertTrue(os.path.isdir(second_dir), second_dir)

    def test_the_token_cap_counts_both_attempts(self):
        self.setup({"budgets": {"rounds": {"implement": 10}, "token_cap": 100000}})
        first = self.stage("implement", "--wait")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        first_name, first_dir = self.dispatched(first.stdout)
        second = self.stage("implement", "--wait")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        second_name, second_dir = self.dispatched(second.stdout)
        self.assertNotEqual(first_name, second_name)

        self.patch_usage(first_dir, 11)
        self.patch_usage(second_dir, 22)
        self.setup({"budgets": {"rounds": {"implement": 10}, "token_cap": 30}})
        refused = self.stage("implement", "--dry-run")
        self.assertEqual(refused.returncode, 3, refused.stdout)
        self.assertIn("token cap 30 reached (33 used, 0 unknown)", refused.stderr)

    def test_token_cap_fails_closed_when_prior_attempt_usage_is_unknown(self):
        self.setup({"budgets": {"rounds": {"implement": 10}, "token_cap": 1000}})
        first = self.stage("implement", "--wait")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        _, first_dir = self.dispatched(first.stdout)
        self.patch_usage(first_dir, 0)
        refused = self.stage("implement", "--dry-run")
        self.assertEqual(refused.returncode, 3, refused.stdout)
        self.assertIn("unknown token usage", refused.stderr)
        override = self.stage("implement", "--dry-run", "--over-budget")
        self.assertEqual(override.returncode, 0, override.stdout + override.stderr)

    def test_apply_and_fix_default_to_two_round_cap(self):
        os.makedirs(self.state_home, exist_ok=True)
        findings = os.path.join(self.state_home, "findings.md")
        with open(findings, "w", encoding="utf-8") as handle:
            handle.write("finding 1\n")
        self.setup({"budgets": {"rounds": {"apply": None, "fix": None}}})
        for stage_name in ("apply", "fix"):
            with self.subTest(stage=stage_name):
                for _ in range(2):
                    done = self.stage(stage_name, "--wait", "--findings", findings)
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                refused = self.stage(stage_name, "--dry-run", "--findings", findings)
                self.assertEqual(refused.returncode, 3, refused.stdout)
                self.assertIn(f"{stage_name} has already run 2x", refused.stderr)
                override = self.stage(stage_name, "--dry-run", "--findings", findings, "--over-budget")
                self.assertEqual(override.returncode, 0, override.stdout + override.stderr)

    def test_without_a_plan_the_run_name_is_unchanged(self):
        for _ in range(2):
            done = self.stage("implement", "--wait")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            name, _ = self.dispatched(done.stdout)
            self.assertEqual(name, "workrepo-0001-implement")
        # Every stage dispatch records run=<run_name> even without a plan.
        notes = [row["note"] for row in self.ledger()
                 if row["stage"] == "implement" and not row["note"].startswith("exit=")]
        self.assertEqual(notes, ["run=workrepo-0001-implement", "run=workrepo-0001-implement"])
        self.assertTrue(any(".prev-" in os.path.basename(d) for d in self.run_dirs()))
        self.assertNotIn("RUN PLAN", self.status())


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
        self.assertEqual(done.stderr.count("a delegated ce-work run is never resumed"), 1)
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
        self.assertEqual(done.stderr.count("a delegated ce-work run is never resumed"), 1)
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
                remove_tree(os.path.join(self.state_home, "gdd", "runs"))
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
               "--state-file", os.path.join(self.state_home, "gdd", "ledger.tsv"),
               "--task-root", os.path.join(self.state_home, "gdd", "tasks"),
               "--run-root", os.path.join(self.state_home, "gdd", "runs")]
        direct = self.run_tool(*cmd)
        self.assertEqual(direct.returncode, 0, direct.stderr)
        status = self.run_tool(GDD, "status", "--repo", "../evil", "--goal", "0001")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(status.stdout, direct.stdout)
        self.assertNotIn("RUN PLAN", status.stdout)

    def test_a_linked_goal_directory_cannot_escape_the_task_root(self):
        outside = os.path.join(self.tmp, "outside-target")
        os.makedirs(outside)
        link = os.path.join(self.state_home, "gdd", "tasks", "workrepo-0001")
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
                             "--state-file", os.path.join(self.state_home, "gdd", "ledger.tsv"),
                             "--task-root", os.path.join(self.state_home, "gdd", "tasks"),
                             "--run-root", os.path.join(self.state_home, "gdd", "runs"))
        self.assertEqual(show.returncode, 0, show.stderr)
        latest, _, history = show.stdout.partition("HISTORY")
        self.assertIn("stage: implement", latest)
        self.assertIn("next_action: review", latest)
        self.assertNotIn("stage: setup", latest)
        self.assertIn("setup", history)
        listing = self.run_tool(DELIVERY, "list",
                                "--state-file", os.path.join(self.state_home, "gdd", "ledger.tsv"))
        self.assertEqual(listing.returncode, 0, listing.stderr)
        self.assertIn(" implement ", listing.stdout)
        self.assertNotIn(" setup ", listing.stdout)


class StatusTests(RunPlanCase):
    def legacy_show(self):
        return self.run_tool(DELIVERY, "show", "--repo", self.repo, "--goal", "0001",
                             "--state-file", os.path.join(self.state_home, "gdd", "ledger.tsv"),
                             "--task-root", os.path.join(self.state_home, "gdd", "tasks"),
                             "--run-root", os.path.join(self.state_home, "gdd", "runs"))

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
                             "--state-file", os.path.join(self.state_home, "gdd", "ledger.tsv"),
                             "--task-root", os.path.join(self.state_home, "gdd", "tasks"),
                             "--run-root", os.path.join(self.state_home, "gdd", "runs"),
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
