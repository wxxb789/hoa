"""`gdd.py stage --resume-run`: what each route is launched with, and every way it is refused."""

from __future__ import annotations

import json
import os
import subprocess
import unittest
from dataclasses import dataclass, field

import agent_run
import gdd_process
from gdd_test_support import route_fixture
from test_gdd import STUB, dead_pid, read, write
from test_run_plan import RunPlanCase

SESSION = "00000000-0000-7000-8000-0000000000aa"
# Route -> the argv slices that continue SESSION with the settings of the run it belongs to.
RESUME_ARGV: dict[str, tuple[tuple[str, ...], ...]] = {
    "claude": (("--resume", SESSION), ("--model", "m1")),
    "codex": (("exec", "resume"), (SESSION, "-"), ("-m", "m1")),
    "copilot": (("--resume", SESSION), ("--model", "m1")),
    "dsh": (("--session-id", SESSION),),
    "omo": (("--session", SESSION), ("--model", "m1")),
    "omp": (("-r", SESSION), ("--model", "m1"), ("--profile", "p1")),
    "opencode": (("-s", SESSION), ("-m", "m1")),
    "pi": (("--session", SESSION), ("--model", "m1")),
}
NO_RESUME_ROUTE = (
    "from agent_run import Route\n"
    'ROUTE = Route("noresume", "stdin", lambda a, e: [], lambda a, e: None, "marker", bool)\n'
)


def contains(argv: list[str], part: tuple[str, ...]) -> bool:
    return any(tuple(argv[start : start + len(part)]) == part for start in range(len(argv)))


def run_dir_of(done: subprocess.CompletedProcess[str]) -> str:
    return next(line.removeprefix("run_dir: ") for line in done.stdout.splitlines() if line.startswith("run_dir: "))


def refusal_of(done: subprocess.CompletedProcess[str]) -> tuple[int, str, str]:
    refusal = json.loads(done.stderr.splitlines()[-1])
    return done.returncode, refusal["code"], refusal["run"]


@dataclass(frozen=True)
class Case:
    """One `--resume-run` of the run `name`, after its dispatch row and the ledger rows `later`."""

    code: str | None  # the refusal; None: the resume is accepted
    name: str
    state: dict[str, object] | None = field(default_factory=dict)  # state.json keys; None: no run
    args: tuple[str, ...] = ()
    stage: str = "implement"  # of the dispatch row
    goal: str = "0001"  # of the dispatch row
    lineage: str = ""  # lineage.json content
    later: tuple[tuple[str, str], ...] = ()  # (stage, note)


class ResumeCase(RunPlanCase):
    def interrupted(
        self,
        name: str,
        state: dict[str, object] | None = None,
        *,
        stage: str = "implement",
        goal: str = "0001",
    ) -> str:
        """A recorded dispatch whose run ended `failed`; `state` overrides its state.json keys."""
        keys: dict[str, object] = {"agent": "omp", "session_id": SESSION, **(state or {})}
        run_dir = self.craft_usage_run(
            name, state=str(keys.pop("state", "failed")), exit_code=1,
            cwd=str(keys.pop("cwd", self.repo)), extra=keys,
        )
        self.append_dispatch(stage, name, goal=goal)
        return run_dir


class RouteArgvTests(ResumeCase):
    def test_each_route_continues_the_session_with_its_own_flag(self) -> None:
        installed = agent_run.discover_routes(agent_run.SKILLS_ROOT)
        self.assertEqual(set(RESUME_ARGV), set(installed))
        for route, parts in RESUME_ARGV.items():
            with self.subTest(route=route):
                name = f"workrepo-0001-implement-{route}"
                prior = self.interrupted(name, {"agent": route, "model": None if route == "dsh" else "m1"})
                if route == "omp":  # the profile is read from the argv the runner recorded
                    write(os.path.join(prior, "run.json"), json.dumps({"argv": ["omp", "--profile", "p1"]}))
                done = self.stage(
                    "implement", "--resume-run", name, "--over-budget",
                    env={f"{route.upper()}_BIN": STUB, "STUB_FIXTURE": route_fixture(route)},
                )
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                run_dir = run_dir_of(done)
                argv = json.loads(read(os.path.join(run_dir, "run.json")))["argv"]
                for part in parts:
                    self.assertTrue(contains(argv, part), (part, argv))
                state = self.wait_finalized(run_dir)
                self.assertEqual((state["agent"], state["resumed_from"]), (route, SESSION), state)


class RefusalTests(ResumeCase):
    def test_a_run_that_cannot_be_resumed_is_refused_by_code_and_launches_nothing(self) -> None:
        skills = os.path.join(self.tmp, "skills")
        write(os.path.join(skills, "gdd-route-noresume", "scripts", "route.py"), NO_RESUME_ROUTE)
        pid, identity = dead_pid(self.children)
        launcher = os.path.join(self.tmp, "launcher.py")
        write(launcher, "raise SystemExit('must not run')\n")
        cases = [
            Case(None, "ended-failed"),
            Case(None, "ended-killed", {"state": "killed"}),
            Case(None, "ended-stale", {"state": "running", "pid": pid, "pid_identity": identity}),
            # Neither a record nor a later read-only run replaces the attempt.
            Case(None, "noted-since", later=(
                ("blocked", "reconciled by hand"), ("implement", "exit=1"), ("verify", "partial"),
                ("commit", "exit=0"), ("review", "run=a-reader"),
            )),
            # Only rows after the latest attempt count: a run dispatched after a PR row stays resumable.
            Case(None, "same-name", later=(
                ("implement", "run=between"), ("pr", "pr=7"), ("implement", "run=same-name"),
            )),
            Case("other_worktree", "elsewhere", {"cwd": self.tmp}),
            Case("external_owner", "adapter", {"execution_owner": "external"}),
            Case("not_resumable_state", "finished", {"state": "done"}),
            Case("not_resumable_state", "live", {"state": "running"}),
            Case("agent_alive", "agent-left", {"agent_pid": os.getpid()}),
            Case("no_session", "sessionless", {"session_id": ""}),
            Case("route_mismatch", "wrong-agent", args=("--agent", "claude")),
            Case("route_without_resume", "no-resume", {"agent": "noresume"}),
            Case("route_without_resume", "uninstalled", {"agent": "gone"}),
            Case("route_without_resume", "routeless", {"agent": ""}),
            Case("custom_launcher", "adapter-launcher", args=("--launcher", launcher)),
            Case("unknown_run", "never-ran", None),
            Case("not_owned", "other-goal", goal="0002"),
            Case("not_owned", "other-stage", stage="review"),
            Case("not_owned", "foreign-lineage", lineage='{"goal": "0002"}'),
            Case("unreadable_lineage", "torn-lineage", lineage="{"),
            Case("already_resumed", "consumed", later=(("implement", "run=its-successor resume_run=consumed"),)),
            Case("superseded", "redispatched", later=(("implement", "run=a-fresh-run"),)),
            Case("superseded", "overwritten", later=(("fix", "run=a-later-writer"),)),
            *(
                Case("superseded", f"closed-by-{row}", later=((row, "pr=7"),))
                for row in ("gates", "pr", "babysit", "merge", "done")
            ),
        ]
        ledger = os.path.join(self.state_home, "hoa", "gdd", "ledger.tsv")
        for case in cases:
            with self.subTest(case=case.name):
                if os.path.exists(ledger):
                    os.remove(ledger)  # each case reads only its own rows
                if case.state is not None:
                    run_dir = self.interrupted(case.name, case.state, stage=case.stage, goal=case.goal)
                    if case.lineage:
                        write(os.path.join(run_dir, "lineage.json"), case.lineage)
                for stage, note in case.later:
                    self.append_row(stage, note)
                before = len(self.run_dirs()), self.ledger()
                done = self.stage(
                    "implement", "--resume-run", case.name, "--dry-run", "--force", "--over-budget", *case.args,
                    env={"GDD_SKILLS_ROOT": skills},
                )
                if case.code is None:
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                else:
                    self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
                    self.assertEqual(refusal_of(done), (3, case.code, case.name), done.stderr)
                self.assertEqual((len(self.run_dirs()), self.ledger()), before)


class ResumeDispatchTests(ResumeCase):
    def test_a_failed_run_continues_once_and_spends_a_round(self) -> None:
        dispatched = self.stage("implement", env={"STUB_EXIT": "1"})
        self.assertEqual(dispatched.returncode, 0, dispatched.stdout + dispatched.stderr)
        failed = self.wait_finalized(run_dir_of(dispatched))
        self.assertEqual(failed["state"], "failed")
        name = failed["name"]
        write(os.path.join(self.repo, "partial.txt"), "half\n")
        self.assertEqual(self.stage("implement").returncode, 3)  # a fresh run does not start on the dirt

        done = self.stage("implement", "--resume-run", name, "--wait")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        run_dir = run_dir_of(done)
        resumed = json.loads(read(os.path.join(run_dir, "state.json")))
        self.assertNotEqual(resumed["name"], name)
        self.assertEqual(resumed["resumed_from"], failed["session_id"])
        self.assertEqual(
            json.loads(read(os.path.join(run_dir, "lineage.json"))),
            {"goal": "0001", "stage": "implement", "resume_run": name},
        )
        self.assertEqual(
            [row["note"] for row in self.ledger() if row["note"].startswith("run=")],
            [f"run={name}", f"run={resumed['name']} resume_run={name}"],
        )
        prompt = read(os.path.join(run_dir, "prompt.md"))
        self.assertIn(name, prompt)
        self.assertIn(json.dumps("partial.txt"), prompt)

        again = self.stage("implement", "--resume-run", name, "--over-budget")
        self.assertEqual(refusal_of(again), (3, "already_resumed", name))
        # Two dispatches are the default implement cap, so the resume spent a round.
        self.assertEqual(self.stage("implement", "--dry-run", "--force").returncode, 3)
        self.assertEqual(self.stage("implement", "--dry-run", "--force", "--over-budget").returncode, 0)

    def test_resume_keeps_every_guard_but_its_own_dirt_and_completed_contract(self) -> None:
        goal = os.path.join(self.repo, "docs", "goals", "0001-first.md")
        self.interrupted("implementing")
        self.interrupted("reviewing", stage="review")
        for status, fresh, resumed in (("completed", 3, 0), ("superseded", 3, 3)):
            with self.subTest(status=status):
                write(goal, f"# Goal 0001\nStatus: {status}\n")
                self.commit(status)
                dry = ("--dry-run", "--over-budget")
                self.assertEqual(self.stage("implement", *dry).returncode, fresh)
                self.assertEqual(self.stage("implement", *dry, "--resume-run", "implementing").returncode, resumed)

        write(goal, "# Goal 0001\nStatus: ready\n")
        self.commit("ready")
        archived = os.path.join(self.repo, "docs", "goals", "archive", "0001-first.md")
        os.makedirs(os.path.dirname(archived))
        os.replace(goal, archived)
        self.commit("archived")
        for resume_args, code in (((), 3), (("--resume-run", "implementing"), 0)):
            with self.subTest(status="archived", resume=bool(resume_args)):
                done = self.stage("implement", "--dry-run", "--over-budget", *resume_args)
                self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        os.replace(archived, goal)
        self.commit("restored")
        resume = ("implement", "--resume-run", "implementing", "--dry-run", "--over-budget")
        write(os.path.join(self.repo, "a.txt"), "dirty before the baseline\n")
        # Without a baseline nothing tells the run's partial work from anyone else's.
        self.assertEqual(self.stage(*resume).returncode, 3)
        scope = os.path.join(agent_run.SCRIPT_DIR, "worktree-scope.py")
        snapshot = gdd_process.run(
            [agent_run.interpreter(), scope, "snapshot", "--repo", self.repo, "--label", "0001"],
            capture_output=True, text=True, env=self.env,
        )
        self.assertEqual(snapshot.returncode, 0, snapshot.stdout + snapshot.stderr)
        partial = os.path.join(self.repo, "partial.txt")
        write(partial, "half\n")  # the interrupted run's own work
        self.assertEqual(self.stage(*resume).returncode, 0)
        # A path that was dirty before the baseline and changed since is not the run's own partial work.
        write(os.path.join(self.repo, "a.txt"), "changed since the baseline\n")
        self.assertEqual(self.stage(*resume).returncode, 3)

        # An inspection stage reads a committed range, so its resume still refuses a dirty tree.
        write(os.path.join(self.repo, "a.txt"), "dirty before the baseline\n")
        os.remove(partial)
        review = ("review", "--base", self.base, "--resume-run", "reviewing", "--dry-run", "--over-budget")
        self.assertEqual(self.stage(*review).returncode, 0)
        write(partial, "unsealed\n")
        self.assertEqual(self.stage(*review).returncode, 3)


if __name__ == "__main__":
    unittest.main()
