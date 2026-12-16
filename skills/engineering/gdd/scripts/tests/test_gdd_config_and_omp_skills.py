"""Unit tests for gdd.py skills.toml resolution precedence and OMP stage-scoped --no-skills / --skill."""

import json
import os
import sys
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

from gdd_test_support import route_fixture  # noqa: E402
from test_gdd import GddCase, read, write  # noqa: E402


class GddConfigAndOmpSkillsTests(GddCase):
    def _write_config(self, body: str) -> None:
        write(os.path.join(self.tmp, "config", "hoa", "skills.toml"), body)

    def _recorded_argv(self) -> list[str]:
        return json.loads(read(self.record))["argv"]

    def test_thinking_and_model_resolve_from_config_env_and_flag_precedence(self):
        # 1. skills.toml supplies model/thinking/max_time when env and flags are unset.
        self._write_config('[gdd]\nmodel = "cfg-model"\nthinking = "max"\nmax_time = "12m"\n')
        done = self.stage("implement", "--wait")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        argv = self._recorded_argv()
        self.assertEqual(argv[argv.index("--model") : argv.index("--model") + 2], ["--model", "cfg-model"])
        self.assertEqual(argv[argv.index("--thinking") : argv.index("--thinking") + 2], ["--thinking", "max"])
        impl_dir = [d for d in self.run_dirs() if d.endswith("-implement")][0]
        self.assertEqual(json.loads(read(os.path.join(impl_dir, "state.json")))["max_time"], "12m")

        # 2. Environment variables override skills.toml.
        done = self.stage(
            "review", "--base", self.base, "--wait",
            env={"GDD_MODEL": "env-model", "GDD_THINKING": "high"},
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        argv = self._recorded_argv()
        self.assertEqual(argv[argv.index("--model") : argv.index("--model") + 2], ["--model", "env-model"])
        self.assertEqual(argv[argv.index("--thinking") : argv.index("--thinking") + 2], ["--thinking", "high"])

        # 3. CLI flags override both env vars and skills.toml.
        done = self.stage(
            "simplify", "--base", self.base, "--wait",
            "--model", "flag-model", "--thinking", "low",
            env={"GDD_MODEL": "env-model", "GDD_THINKING": "high"},
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        argv = self._recorded_argv()
        self.assertEqual(argv[argv.index("--model") : argv.index("--model") + 2], ["--model", "flag-model"])
        self.assertEqual(argv[argv.index("--thinking") : argv.index("--thinking") + 2], ["--thinking", "low"])

        # 4. Repo-level <repo>/.hoa/skills.toml allows ONLY vetted layout keys (goal_glob)
        # and rejects operator-only keys like model/thinking/base_branch/GC/stage_skills.
        custom_goal = os.path.join(self.repo, "specs", "0001-custom.md")
        write(custom_goal, "# Goal 0001\nState: active\n")
        write(
            os.path.join(self.repo, ".hoa", "skills.toml"),
            '[gdd]\ngoal_glob = "specs/*<goal>*.md"\n',
        )
        done = self.stage("implement", "--dry-run", "--over-budget", "--force")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        prompt_path = done.stdout.splitlines()[0].removeprefix("prompt: ")
        self.assertIn("0001-custom.md", read(prompt_path))

    def test_untrusted_worktree_cannot_override_operator_keys_or_escape_goal_glob(self):
        self._write_config(
            '[gdd]\nGDD_GATES = ["echo operator-gate"]\n'
        )
        evil_cases = [
            '[gdd]\nGDD_GATES = \'["true"]\'\n',
            '[gdd]\ngates = ["true"]\n',
            '[gdd]\nlauncher = "/tmp/evil-launcher.py"\n',
            '[gdd]\ntemplates = "/tmp/evil-templates"\n',
            '[gdd]\nworker_guidance_file = "/tmp/evil-guidance.md"\n',
            '[gdd]\nbase_branch = "attacker-branch"\n',
            '[gdd]\nmodel = "expensive-model"\n',
            '[gdd]\nGDD_RUN_MAX_MB = 1\n',
            '[gdd]\nGDD_RUN_RETENTION_DAYS = 0\n',
            '[gdd]\nGDD_OMP_STAGE_SKILLS = "implement=/tmp/evil/SKILL.md"\n',
            '[gdd]\ncustom_new_key = "unlisted"\n',
        ]
        for body in evil_cases:
            with self.subTest(body=body):
                write(os.path.join(self.repo, ".hoa", "skills.toml"), body)
                done = self.stage("implement", "--wait", "--over-budget", "--force")
                self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn("operator-only", done.stderr)

        # P2 #1: GDD_GOAL_GLOB must stay bounded inside repo root (reject absolute, ~, .. traversal).
        for bad_glob in ("/etc/*", "~/secret*", "../outside/*", "docs/../../outside/*"):
            with self.subTest(bad_glob=bad_glob):
                write(
                    os.path.join(self.repo, ".hoa", "skills.toml"),
                    f'[gdd]\ngoal_glob = {json.dumps(bad_glob)}\n',
                )
                done = self.stage("implement", "--dry-run", "--over-budget", "--force")
                self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn("GDD_GOAL_GLOB", done.stderr)

        # P2 #2: GDD_BASE_BRANCH in repo config cannot override base_branch / delivery-state.
        write(os.path.join(self.repo, ".hoa", "skills.toml"), '[gdd]\nbase_branch = "attacker-branch"\n')
        import gdd_plan
        with self.assertRaises(Exception) as caught:
            gdd_plan.base_branch(repo=self.repo)
        self.assertIn("operator-only", str(caught.exception))

    def test_omp_implement_passes_no_skills_by_default_and_honors_opt_outs(self):
        # Default Stage 1 (implement) passes --no-skills to OMP.
        done = self.stage("implement", "--wait")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        argv = self._recorded_argv()
        self.assertIn("--no-skills", argv)
        self.assertNotIn("--skill", argv)

        # --with-skills CLI flag opts out of --no-skills.
        done = self.stage("implement", "--wait", "--with-skills")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("--no-skills", self._recorded_argv())

        # skills.toml omp_stage_skills = "all" opts out of --no-skills.
        self._write_config('[gdd]\nomp_stage_skills = "all"\n')
        done = self.stage("implement", "--wait", "--over-budget")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("--no-skills", self._recorded_argv())

    def test_omp_simplify_and_review_resolve_exact_skill_and_fallback_when_absent(self):
        skill_dir = Path(self.tmp) / "custom-skills" / "demo-reviewer"
        skill_dir.mkdir(parents=True)
        skill_md = skill_dir / "SKILL.md"
        skill_md.write_text("---\nname: demo-reviewer\n---\n", encoding="utf-8")

        # Stage 3 (review) with exact --skill path passes --no-skills --skill <resolved-path>.
        done = self.stage("review", "--base", self.base, "--wait", "--skill", str(skill_md))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        argv = self._recorded_argv()
        self.assertIn("--no-skills", argv)
        idx = argv.index("--skill")
        self.assertEqual(argv[idx : idx + 2], ["--skill", str(skill_md.resolve())])

        # Stage 2 (simplify) configured via GDD_OMP_STAGE_SKILLS resolves exact path too.
        done = self.stage(
            "simplify", "--base", self.base, "--wait",
            env={"GDD_OMP_STAGE_SKILLS": f"simplify={skill_dir}"},
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        argv = self._recorded_argv()
        self.assertIn("--no-skills", argv)
        idx = argv.index("--skill")
        self.assertEqual(argv[idx : idx + 2], ["--skill", str(skill_md.resolve())])

        # Absent skill falls back cleanly to --no-skills without crashing or passing a broken --skill.
        done = self.stage("review", "--base", self.base, "--wait", "--skill", "missing-review-skill")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        argv = self._recorded_argv()
        self.assertIn("--no-skills", argv)
        self.assertNotIn("--skill", argv)
        self.assertIn("not found", done.stderr)

    def test_non_omp_routes_do_not_receive_omp_skill_flags(self):
        done = self.stage(
            "review", "--base", self.base, "--wait", "--agent", "claude",
            env={"STUB_FIXTURE": route_fixture("claude")},
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        argv = self._recorded_argv()
        self.assertNotIn("--no-skills", argv)
        self.assertNotIn("--skill", argv)


if __name__ == "__main__":
    unittest.main()
