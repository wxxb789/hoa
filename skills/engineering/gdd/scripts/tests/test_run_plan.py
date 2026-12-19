"""Run-plan tests for gdd.py: setup, accounting, caps, notes, routes and status (offline)."""
import json
import os
import re
import sys
import time
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, SCRIPTS)
import gdd_process
import agent_run
from gdd_test_support import finalized, route_fixture, run_python_cli, wait_for_json
from test_gdd import DELIVERY, GddCase, read, write

GDD = os.path.join(SCRIPTS, "gdd.py")
REFERENCES = os.path.normpath(os.path.join(SCRIPTS, os.pardir, "references"))


class RunPlanCase(GddCase):
    def plan_path(self, goal="0001"):
        return os.path.join(self.state_home, "hoa", "gdd", "tasks", f"workrepo-{goal}", "run-plan.json")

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
        run_dir = os.path.join(self.state_home, "hoa", "gdd", "runs", "2024-01-01", name)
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
        write(os.path.join(self.tmp, "config", "hoa", "skills.toml"),
              f"[gdd]\nrun_plan_defaults = {json.dumps(defaults_path)}\n")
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
        write(os.path.join(self.tmp, "config", "hoa", "skills.toml"), '[gdd]\nprofile = "cfg-prof"\n')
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
        expected_model = self.run_state().get("observed_model") or "default"
        self.assertIn(f"model={expected_model}", note)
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
        os.remove(os.path.join(self.state_home, "hoa", "gdd", "ledger.tsv"))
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


if __name__ == "__main__":
    unittest.main()

