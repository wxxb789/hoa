"""`gdd.py` stage slots: what a binding attaches to a stage prompt, and what it refuses."""

from __future__ import annotations

import json
import os
from unittest import mock

from gdd_slots import SlotProblem, goal_slots
from test_gdd import GDD, GddCase, read, write

SKILLS = ("impl", "rv", "env-rv", "plan-rv", "flag-rv", "ap", "fx", "lf", "ctx", "sec", "lic", "sca", "sbom")

# (stage, [gdd.stages] body, a refused-merge fix, the (slot, skill) pairs the prompt gains, in order)
EVERY_FIX = "fix = 'fx'\nland-fix = 'lf'\npre_seal = ['sec']\n"
ATTACHED: tuple[tuple[str, str, bool, tuple[tuple[str, str], ...]], ...] = (
    ("implement", "implement = 'impl'\nreview = 'rv'\n", False, (("implement", "impl"),)),
    ("review", "review = 'rv'\n", False, (("review", "rv"),)),
    ("review", "pre_review = ['ctx']\nreview = 'rv'\npre_seal = ['sec', 'lic', 'sec']\n", False,
     (("pre_review", "ctx"), ("review", "rv"), ("pre_seal", "sec"), ("pre_seal", "lic"))),
    ("review", "pre_seal = ['sec']\n", False, (("pre_seal", "sec"),)),
    ("simplify", "review = 'rv'\npre_review = ['ctx']\npre_seal = ['sec']\n", False, ()),
    ("apply", "apply = 'ap'\n", False, (("apply", "ap"),)),
    ("fix", EVERY_FIX, False, (("fix", "fx"), ("pre_seal", "sec"))),
    ("fix", EVERY_FIX, True, (("land-fix", "lf"), ("pre_seal", "sec"))),
    ("fix", "fix = 'fx'\n", True, (("fix", "fx"),)),
)

# (user [gdd.stages] body or "", environment, extra args, the refused key, the reason)
REFUSED: tuple[tuple[str, dict[str, str], tuple[str, ...], str, str], ...] = (
    ("review = 'absent-skill'", {}, (), "stages.review", "skill_missing"),
    ("pre_seal = ['sec', 'absent-skill']", {}, (), "stages.pre_seal", "skill_missing"),
    ("review = '../skills-root/rv'", {}, (), "stages.review", "skill_missing"),
    ("review = 'not-utf8'", {}, (), "stages.review", "skill_unreadable"),
    ("deploy = 'rv'", {}, (), "stages.deploy", "unknown_slot"),
    ("gates = 'rv'", {}, (), "stages.gates", "unknown_slot"),  # no skill stands in for a check
    ("review = false", {}, (), "stages.review", "not_a_skill_name"),
    ("review = ''", {}, (), "stages.review", "not_a_skill_name"),
    ("pre_seal = []", {}, (), "stages.pre_seal", "not_a_skill_name"),
    ("pre_seal = 'sec'", {}, (), "stages.pre_seal", "not_a_skill_name"),
    ("", {"GDD_STAGES": '["rv"]'}, (), "stages", "not_a_table"),
    ("", {"GDD_STAGES": "{"}, (), "stages", "config"),
    ("", {"GDD_STAGES": '{"pre_seal": ["sec"], "pre_seal": ["lic"]}'}, (), "stages", "config"),
    # A table and a string in one file: neither may silently win.
    ("review = 'rv'\n[gdd]\nGDD_STAGES = '{\"fix\": \"fx\"}'", {}, (), "stages", "config"),
    ("", {"GDD_STAGES": '{"review": "absent-skill"}'}, (), "stages.review", "skill_missing"),
    ("", {}, ("--bind", "review=rv", "--bind", "review=impl"), "stages.review", "not_a_skill_name"),
    ("", {}, ("--bind", "review"), "stages.review", "not_a_skill_name"),
)


class SlotCase(GddCase):
    def setUp(self) -> None:
        super().setUp()
        self.skills = os.path.join(self.tmp, "skills-root")
        home = os.path.join(self.tmp, "home")  # keep the operator's own skills out of the lookup
        self.env.update(GDD_SKILLS_ROOT=self.skills, HOME=home, USERPROFILE=home)
        self.findings = os.path.join(self.tmp, "findings.md")
        write(self.findings, "1 | FIX | a.txt:1 | sample | fix\n")
        for name in SKILLS:
            write(os.path.join(self.skills, name, "SKILL.md"), f"---\nname: {name}\n---\nBODY:{name}\n")
        os.makedirs(os.path.join(self.skills, "a-category", "not-utf8"))
        with open(os.path.join(self.skills, "a-category", "not-utf8", "SKILL.md"), "wb") as handle:
            handle.write(b"\xff\xfe")

    def user_config(self, body: str, name: str = "skills.toml") -> str:
        path = os.path.join(self.tmp, "config", "hoa", name)
        write(path, body)
        return path

    def prompt(self, stage: str, *args: str, env: dict[str, str] | None = None) -> str:
        done = self.stage(stage, *args, "--dry-run", env=env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return read(done.stdout.splitlines()[0].removeprefix("prompt: "))

    def assert_attached(self, prompt: str, plain: str, expected: tuple[tuple[str, str], ...]) -> None:
        """The stage's own contract stays byte for byte, then the bound skills follow in order."""
        if not expected:
            self.assertEqual(prompt, plain)
            return
        self.assertEqual(prompt[: len(plain)], plain)
        tail = prompt[len(plain):].splitlines()
        self.assertEqual(
            [line for line in tail if line.startswith("<slot-skill ")],
            [f'<slot-skill slot="{slot}" name="{name}" '
             f'dir="{os.path.realpath(os.path.join(self.skills, name))}">' for slot, name in expected],
        )
        self.assertEqual([line for line in tail if line.startswith("BODY:")],
                         [f"BODY:{name}" for _, name in expected])

    def refusal(self, stderr: str) -> tuple[str, str, str]:
        problem = json.loads(stderr.splitlines()[-1])
        return problem["failure"], problem["key"], problem["reason"]


class AttachTests(SlotCase):
    def test_a_binding_adds_its_skill_after_the_unchanged_stage_prompt(self) -> None:
        plain: dict[str, str] = {}  # each stage's unbound prompt, rendered once
        for stage, body, land, expected in ATTACHED:
            with self.subTest(stage=stage, body=body, land=land):
                findings = ("--findings", self.findings) if stage in ("apply", "fix") else ()
                config = self.user_config(f"[gdd.stages]\n{body}")
                bound = self.prompt(stage, *findings, *(("--land",) if land else ()))
                os.remove(config)
                if stage not in plain:
                    plain[stage] = self.prompt(stage, *findings)
                self.assert_attached(bound, plain[stage], expected)

    def test_each_higher_layer_replaces_a_stage_skill_and_only_adds_hook_skills(self) -> None:
        plain = self.prompt("review")
        self.user_config('[gdd]\nstages = \'{"review": "rv", "pre_seal": ["sec"]}\'\n')
        self.assert_attached(self.prompt("review"), plain, (("review", "rv"), ("pre_seal", "sec")))
        env = {"GDD_STAGES": '{"review": "env-rv", "pre_seal": ["lic"]}'}
        self.assert_attached(self.prompt("review", env=env), plain,
                             (("review", "env-rv"), ("pre_seal", "sec"), ("pre_seal", "lic")))
        defaults, plan = os.path.join(self.tmp, "defaults.json"), os.path.join(self.tmp, "plan.json")
        write(defaults, json.dumps({"stages": {"pre_seal": ["sca"]}}))
        write(plan, json.dumps({"stages": {"review": "plan-rv", "pre_seal": ["sbom"]}}))
        done = self.run_tool(GDD, "setup", "--repo", self.repo, "--goal", "0001", "--plan-file", plan,
                             env={"GDD_RUN_PLAN_DEFAULTS": defaults})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        hooks = tuple(("pre_seal", name) for name in ("sec", "lic", "sca", "sbom"))
        self.assert_attached(self.prompt("review", env=env), plain, (("review", "plan-rv"), *hooks))
        flagged = self.prompt("review", "--bind", "review=flag-rv", "--bind", "pre_seal=ctx", env=env)
        self.assert_attached(flagged, plain, (("review", "flag-rv"), *hooks, ("pre_seal", "ctx")))

    def test_json_and_yaml_user_config_bind_as_toml_does(self) -> None:
        plain = self.prompt("review")
        for name, body in (
            ("skills.json", json.dumps({"gdd": {"stages": {"review": "rv"}}})),
            ("skills.yaml", "gdd:\n  stages: '{\"review\": \"rv\"}'\n"),
        ):
            with self.subTest(name=name):
                config = self.user_config(body, name)
                bound = self.prompt("review")
                os.remove(config)
                self.assert_attached(bound, plain, (("review", "rv"),))

    def test_land_marks_a_fix_and_nothing_else(self) -> None:
        done = self.stage("review", "--land", "--dry-run")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)


class RefusalTests(SlotCase):
    def test_an_invalid_binding_is_refused_by_key_before_any_run(self) -> None:
        for body, env, extra, key, reason in REFUSED:
            with self.subTest(body=body, env=env, extra=extra):
                config = self.user_config(f"[gdd.stages]\n{body}\n")
                done = self.stage("review", "--base", self.base, "--wait", *extra, env=env)
                os.remove(config)
                self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
                self.assertEqual(self.refusal(done.stderr), ("contract_invalid", key, reason))
        self.assertEqual((self.run_dirs(), self.ledger()), ([], []))

    def test_a_binding_from_the_repository_or_a_dropped_yaml_table_fails_closed(self) -> None:
        cases = (
            (os.path.join(self.repo, ".hoa", "skills.toml"), "[gdd.stages]\nreview = 'rv'\n"),
            (os.path.join(self.repo, ".hoa", "skills.toml"), '[gdd]\nstages = \'{"review": "rv"}\'\n'),
            (os.path.join(self.tmp, "config", "hoa", "skills.yaml"), "gdd:\n  stages:\n    review: rv\n"),
        )
        for path, body in cases:
            with self.subTest(path=os.path.basename(path), body=body):
                write(path, body)
                with mock.patch.dict(os.environ, self.env, clear=True):
                    problem = goal_slots(self.repo)
                done = self.stage("review", "--base", self.base, "--wait")
                os.remove(path)
                assert isinstance(problem, SlotProblem), problem
                self.assertEqual((problem.failure, problem.key, problem.reason),
                                 ("contract_invalid", "stages", "config"))
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertEqual(self.run_dirs(), [])

    def test_setup_writes_no_plan_for_a_binding_it_cannot_hold(self) -> None:
        plan = os.path.join(self.tmp, "plan.json")
        target = os.path.join(self.state_home, "hoa", "gdd", "tasks", "workrepo-0001", "run-plan.json")
        for stages, code in (({"review": "absent-skill"}, 3), ({"review": ["rv"]}, 2), ({"deploy": "rv"}, 2)):
            with self.subTest(stages=stages):
                write(plan, json.dumps({"stages": stages}))
                done = self.run_tool(GDD, "setup", "--repo", self.repo, "--goal", "0001", "--plan-file", plan)
                self.assertEqual(done.returncode, code, done.stdout + done.stderr)
                if code == 3:
                    self.assertEqual(self.refusal(done.stderr),
                                     ("contract_invalid", "stages.review", "skill_missing"))
                self.assertFalse(os.path.exists(target))
