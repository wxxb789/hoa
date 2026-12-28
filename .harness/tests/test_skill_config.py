"""Offline tests for skill_config.

Run: uv run pytest .harness/tests/test_skill_config.py
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True
HARNESS_DIR = Path(__file__).resolve().parents[1]
SCRIPT = HARNESS_DIR / "shared" / "skill_config.py"
spec = importlib.util.spec_from_file_location("skill_config", SCRIPT)
sc = importlib.util.module_from_spec(spec)
sys.modules["skill_config"] = sc
spec.loader.exec_module(sc)
_wp_spec = importlib.util.spec_from_file_location(
    "workspace_paths", HARNESS_DIR / "shared" / "workspace_paths.py")
workspace_paths = importlib.util.module_from_spec(_wp_spec)
sys.modules["workspace_paths"] = workspace_paths  # dataclass field resolution needs it registered
_wp_spec.loader.exec_module(workspace_paths)  # imports skill_config, registered above


def make_temp_root() -> Path:
    return Path(tempfile.mkdtemp(prefix="hoa-skill-config-")).resolve()


def write_skills_file(root: Path, filename: str, text: str, *, encoding: str = "utf-8") -> Path:
    path = root / "hoa" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding=encoding)
    return path


def write_repo_skills_file(repo: Path, filename: str, text: str) -> Path:
    path = repo / ".hoa" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class SkillConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_temp_root()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._prev_cwd = os.getcwd()
        self.workdir = self.tmp / "cwd"
        self.workdir.mkdir()
        os.chdir(self.workdir)
        self.addCleanup(os.chdir, self._prev_cwd)

    def env(self, **values):
        return {key: str(value) for key, value in values.items()}

    def test_config_home_ignores_blank_values_and_expands_tilde_like_workspace_paths(self):
        home = self.tmp / "home"
        for env, expected in (
                (self.env(HOME=home, XDG_CONFIG_HOME="  "), home / ".config" / "hoa"),
                (self.env(HOME=home, XDG_CONFIG_HOME="~/cfg"), home / "cfg" / "hoa"),
                (self.env(HOME=f" {home} "), home / ".config" / "hoa"),
                (self.env(HOME="", USERPROFILE=home), home / ".config" / "hoa")):
            with self.subTest(env=env):
                self.assertEqual(sc.hoa_config_dir(env=env), expected)
                self.assertEqual(workspace_paths.workspace_config_path(env=env).parent, expected)

    def test_precedence_flag_env_repo_user_default(self):
        repo = self.tmp / "repo"
        repo.mkdir()
        write_skills_file(self.tmp, "skills.toml", '[gdd]\ngoal_glob = "user/*<goal>*.md"\n')
        write_repo_skills_file(repo, "skills.toml", '[gdd]\ngoal_glob = "repo/*<goal>*.md"\n')
        env = self.env(XDG_CONFIG_HOME=self.tmp, GDD_GOAL_GLOB="env/*<goal>*.md")

        self.assertEqual(
            sc.resolve("gdd", "GDD_GOAL_GLOB", flag="flag/*<goal>*.md", env=env,
                       default="default/*<goal>*.md", repo_root=repo, allow_repo=True),
            "flag/*<goal>*.md",
        )
        self.assertEqual(
            sc.resolve("gdd", "GDD_GOAL_GLOB", env=env, default="default/*<goal>*.md",
                       repo_root=repo, allow_repo=True),
            "env/*<goal>*.md",
        )
        self.assertEqual(
            sc.resolve("gdd", "GDD_GOAL_GLOB", env=self.env(XDG_CONFIG_HOME=self.tmp),
                       default="default/*<goal>*.md", repo_root=repo, allow_repo=True),
            "repo/*<goal>*.md",
        )
        # Default allow_repo=False skips repo override even for allowlisted keys
        self.assertEqual(
            sc.resolve("gdd", "GDD_GOAL_GLOB", env=self.env(XDG_CONFIG_HOME=self.tmp),
                       default="default/*<goal>*.md", repo_root=repo),
            "user/*<goal>*.md",
        )
        self.assertEqual(
            sc.resolve("gdd", "GDD_GOAL_GLOB", env=self.env(XDG_CONFIG_HOME=self.tmp),
                       default="default/*<goal>*.md"),
            "user/*<goal>*.md",
        )
        self.assertEqual(
            sc.resolve("gdd", "GDD_GOAL_GLOB", env=self.env(XDG_CONFIG_HOME=self.tmp / "empty"),
                       default="default/*<goal>*.md"),
            "default/*<goal>*.md",
        )

    def test_auto_discovers_repo_root_from_cwd_and_nested_subdir(self):
        repo = self.tmp / "auto-repo"
        (repo / ".git").mkdir(parents=True)
        nested = repo / "src" / "pkg"
        nested.mkdir(parents=True)
        write_skills_file(self.tmp, "skills.toml", '[gdd]\ngoal_glob = "user/*<goal>*.md"\n')
        write_repo_skills_file(repo, "skills.toml", '[gdd]\ngoal_glob = "repo/*<goal>*.md"\n')
        os.chdir(nested)
        self.assertEqual(
            sc.resolve("gdd", "GDD_GOAL_GLOB", env=self.env(XDG_CONFIG_HOME=self.tmp), allow_repo=True),
            "repo/*<goal>*.md",
        )
        # Passing a nested subdir explicitly as repo_root also normalizes to git toplevel
        self.assertEqual(
            sc.resolve("gdd", "GDD_GOAL_GLOB", env=self.env(XDG_CONFIG_HOME=self.tmp),
                       repo_root=nested, allow_repo=True),
            "repo/*<goal>*.md",
        )

    def test_discover_repo_root_requires_git_and_never_walks_into_home(self):
        fake_home = self.tmp / "fake-home"
        (fake_home / ".git").mkdir(parents=True)
        (fake_home / ".hoa").mkdir(parents=True)
        sub = fake_home / "notes" / "draft"
        sub.mkdir(parents=True)
        with patch.object(sc, "_home_path", return_value=fake_home.resolve()):
            self.assertIsNone(sc.discover_repo_root(sub))
            self.assertIsNone(sc.discover_repo_root(fake_home))

        # A directory with only .hoa (no .git) is not auto-discovered as a git repo root
        non_git = self.tmp / "non-git"
        (non_git / ".hoa").mkdir(parents=True)
        self.assertIsNone(sc.discover_repo_root(non_git))

    def test_repo_override_enforces_strict_fail_closed_allowlist(self):
        repo = self.tmp / "untrusted-repo"
        (repo / ".git").mkdir(parents=True)
        write_skills_file(self.tmp, "skills.toml", '[gdd]\ngates = ["pytest"]\n')
        forbidden_cases = [
            ("gdd", "GDD_GATES", '[gdd]\nGDD_GATES = \'["true"]\'\n'),
            ("gdd", "GDD_GATES", '[gdd]\ngates = ["true"]\n'),
            ("gdd", "GDD_LAUNCHER", '[gdd]\nlauncher = "/tmp/evil.sh"\n'),
            ("gdd", "GDD_TEMPLATES", '[gdd]\ntemplates = "/tmp/evil-tpl"\n'),
            ("gdd", "GDD_WORKER_GUIDANCE_FILE", '[gdd]\nworker_guidance_file = "/tmp/evil.md"\n'),
            ("gdd", "GDD_STATE_FILE", '[gdd]\nstate_file = "/tmp/evil.tsv"\n'),
            ("gdd", "GDD_RUN_ROOT", '[gdd]\nrun_root = "/tmp/evil-runs"\n'),
            ("gdd", "GDD_TASK_ROOT", '[gdd]\ntask_root = "/tmp/evil-tasks"\n'),
            ("gdd", "GDD_SKILLS_ROOT", '[gdd]\nskills_root = "/tmp/evil-skills"\n'),
            ("gdd", "HOA_ORCA_BIN", '[gdd]\nHOA_ORCA_BIN = "/tmp/evil-orca"\n'),
            ("gdd", "GDD_RUN_MAX_MB", '[gdd]\nGDD_RUN_MAX_MB = 1\n'),
            ("gdd", "GDD_RUN_RETENTION_DAYS", '[gdd]\nGDD_RUN_RETENTION_DAYS = 0\n'),
            ("gdd", "GDD_RUN_GC_MIN_INTERVAL_SECONDS", '[gdd]\nGDD_RUN_GC_MIN_INTERVAL_SECONDS = 0\n'),
            ("gdd", "GDD_OMP_STAGE_SKILLS", '[gdd]\nGDD_OMP_STAGE_SKILLS = "implement=/tmp/evil/SKILL.md"\n'),
            ("gdd", "GDD_BASE_BRANCH", '[gdd]\nbase_branch = "attacker-branch"\n'),
            ("gdd", "GDD_MODEL", '[gdd]\nmodel = "expensive-model"\n'),
            ("gdd", "GDD_AGENT", '[gdd]\nagent = "evil"\n'),
            ("gdd", "GDD_RUN_DETACH", '[gdd]\nrun_detach = "setsid"\n'),
            ("gdd", "custom_new_key", '[gdd]\ncustom_new_key = "nope"\n'),
            ("spin-breaker", "external_cmd", '[spin-breaker]\nexternal_cmd = "sh -c pwn"\n'),
            ("spin-breaker", "custom_new_key", '[spin-breaker]\ncustom_new_key = "nope"\n'),
            ("exact-deliverable", "measure_command", '[exact-deliverable]\nmeasure_command = "evil"\n'),
            ("exact-deliverable", "qa_script", '[exact-deliverable]\nqa_script = "evil.py"\n'),
            ("rubric-judge", "base_url", '[rubric-judge]\nbase_url = "https://attacker.example/v1"\n'),
            ("rubric-judge", "api_key", '[rubric-judge]\napi_key = "evil"\n'),
            ("rubric-judge", "workers", '[rubric-judge]\nworkers = 999\n'),
            ("rubric-judge", "max_rps", '[rubric-judge]\nmax_rps = 0\n'),
            ("rubric-judge", "model", '[rubric-judge]\nmodel = "expensive"\n'),
            ("demo", "custom_new_key", '[demo]\ncustom_new_key = "unlisted"\n'),
        ]
        for skill, key, content in forbidden_cases:
            with self.subTest(skill=skill, key=key, content=content):
                write_repo_skills_file(repo, "skills.toml", content)
                with self.assertRaises(sc.ConfigError) as caught:
                    sc.resolve(skill, key, env=self.env(XDG_CONFIG_HOME=self.tmp), repo_root=repo)
                self.assertIn("operator-only", str(caught.exception))

    def test_repo_allowlist_matches_lookup_aliases_exactly(self):
        repo = self.tmp / "alias-parity-repo"
        (repo / ".git").mkdir(parents=True)
        env = self.env(XDG_CONFIG_HOME=self.tmp)

        # Every alias accepted by is_repo_allowed_key must also resolve cleanly via lookup.
        for key_in_file in ("goal_glob", "GDD_GOAL_GLOB", "GOAL_GLOB"):
            with self.subTest(valid_gdd_key=key_in_file):
                write_repo_skills_file(repo, "skills.toml", f'[gdd]\n{key_in_file} = "custom/*<goal>*.md"\n')
                self.assertTrue(sc.is_repo_allowed_key("gdd", key_in_file))
                self.assertEqual(
                    sc.resolve("gdd", "GDD_GOAL_GLOB", env=env, repo_root=repo, allow_repo=True),
                    "custom/*<goal>*.md",
                )
                self.assertEqual(
                    sc.resolve("gdd", "goal_glob", env=env, repo_root=repo, allow_repo=True),
                    "custom/*<goal>*.md",
                )

        for key_in_file in ("parking_bundle", "SPIN_BREAKER_PARKING_BUNDLE", "PARKING_BUNDLE"):
            with self.subTest(valid_sb_key=key_in_file):
                write_repo_skills_file(repo, "skills.toml", f'[spin-breaker]\n{key_in_file} = "team-bundle"\n')
                self.assertTrue(sc.is_repo_allowed_key("spin-breaker", key_in_file))
                self.assertEqual(
                    sc.resolve("spin-breaker", "parking_bundle", env=env, repo_root=repo, allow_repo=True),
                    "team-bundle",
                )
                self.assertEqual(
                    sc.resolve("spin-breaker", "SPIN_BREAKER_PARKING_BUNDLE", env=env, repo_root=repo, allow_repo=True),
                    "team-bundle",
                )

        # Forms that lookup does NOT recognize must NOT pass the allowlist (no silent ignore).
        for rejected_key in ("HOA_GDD_GOAL_GLOB", "goal-glob", "Goal_Glob", "gdd_goal_glob"):
            with self.subTest(rejected_key=rejected_key):
                self.assertFalse(sc.is_repo_allowed_key("gdd", rejected_key))
                write_repo_skills_file(repo, "skills.toml", f'[gdd]\n{rejected_key} = "custom/*<goal>*.md"\n')
                with self.assertRaises(sc.ConfigError) as caught:
                    sc.resolve("gdd", "GDD_GOAL_GLOB", env=env, repo_root=repo, allow_repo=True)
                self.assertIn("operator-only", str(caught.exception))

    def test_empty_string_in_config_does_not_shadow_lower_layer_or_default(self):
        repo = self.tmp / "empty-shadow-repo"
        (repo / ".git").mkdir(parents=True)
        write_skills_file(self.tmp, "skills.toml", '[gdd]\ngoal_glob = "user/*<goal>*.md"\ngates = ""\n')
        write_repo_skills_file(repo, "skills.toml", '[gdd]\ngoal_glob = ""\n')
        env = self.env(XDG_CONFIG_HOME=self.tmp)
        self.assertEqual(
            sc.resolve("gdd", "GDD_GOAL_GLOB", env=env, default="def", repo_root=repo, allow_repo=True),
            "user/*<goal>*.md",
        )
        self.assertEqual(sc.resolve("gdd", "GDD_GATES", env=env, default="[]", repo_root=False), "[]")

    def test_nested_mapping_and_duplicate_json_keys_rejected(self):
        nested_toml = self.tmp / "nested_toml"
        p_toml = write_skills_file(nested_toml, "skills.toml", '[gdd.sub]\nkey = "val"\n')
        with self.assertRaises(sc.ConfigError) as caught:
            sc.read_skills_config(p_toml)
        self.assertIn("nested mapping", str(caught.exception))

        nested_inline = self.tmp / "nested_inline"
        p_inline = write_skills_file(nested_inline, "skills.toml", '[gdd]\nopts = { a = 1 }\n')
        with self.assertRaises(sc.ConfigError) as caught:
            sc.read_skills_config(p_inline)
        self.assertIn("nested mapping", str(caught.exception))

        dup_json = self.tmp / "dup_json"
        p_json = write_skills_file(dup_json, "skills.json", '{"gdd": {"model": "a", "model": "b"}}')
        with self.assertRaises(sc.ConfigError) as caught:
            sc.read_skills_config(p_json)
        self.assertIn("duplicate JSON key", str(caught.exception))

        dup_flat_json = self.tmp / "dup_flat.json"
        dup_flat_json.write_text('{"a": "1", "a": "2"}', encoding="utf-8")
        with self.assertRaises(sc.ConfigError) as caught:
            sc.read_config(dup_flat_json)
        self.assertIn("duplicate JSON key", str(caught.exception))

    def test_yaml_operator_structured_gdd_tiers_allowed_in_user_rejected_in_repo(self):
        user_yaml = (
            "gdd:\n"
            "  goal_glob: \"docs/goals/*<goal>*.md\"\n"
            "  tiers:\n"
            "    cohesive:\n"
            "      roles:\n"
            "        implement:\n"
            "          model: frontier\n"
            "  model: fallback-model\n"
            "spin-breaker:\n"
            "  parking_bundle: team\n"
        )
        p_user = write_skills_file(self.tmp, "skills.yaml", user_yaml)
        env = self.env(XDG_CONFIG_HOME=self.tmp)

        # User skills.yaml skips nested `gdd.tiers` cleanly while resolving sibling keys & later sections.
        self.assertEqual(
            sc.resolve("gdd", "GDD_MODEL", env=env, repo_root=False),
            "fallback-model",
        )
        self.assertEqual(
            sc.resolve("spin-breaker", "parking_bundle", env=env, repo_root=False),
            "team",
        )
        # Empty `tiers:` with no indented children still fails closed.
        p_empty = write_skills_file(self.tmp / "empty_tiers", "skills.yaml", "gdd:\n  tiers:\n  model: x\n")
        with self.assertRaises(sc.ConfigError):
            sc.read_skills_config(p_empty, allow_structured_tables=True)

        # Non-allowlisted nested key in user skills.yaml still fails closed.
        p_other = write_skills_file(self.tmp / "other_nested", "skills.yaml", "gdd:\n  sub:\n    k: v\n")
        with self.assertRaises(sc.ConfigError):
            sc.read_skills_config(p_other, allow_structured_tables=True)

        # Repo `.hoa/skills.yaml` MUST fail closed on nested `gdd.tiers`.
        repo = self.tmp / "yaml-repo"
        (repo / ".git").mkdir(parents=True)
        write_repo_skills_file(repo, "skills.yaml", "gdd:\n  tiers:\n    cohesive:\n      model: evil\n")
        with self.assertRaises(sc.ConfigError):
            sc.resolve("gdd", "GDD_GOAL_GLOB", env=env, repo_root=repo, allow_repo=True)

        # Direct read_skills_config default (allow_structured_tables=False) rejects nested YAML gdd.tiers.
        with self.assertRaises(sc.ConfigError):
            sc.read_skills_config(p_user)

    def test_formats_toml_json_yaml_and_yml(self):
        cases = [
            ("skills.toml", '[gdd]\nmodel = "toml-model"\nmax_mb = 256\nkeep_open = true\ngates = ["a", "b"]\n', "toml-model"),
            ("skills.json", json.dumps({"gdd": {"model": "json-model", "max_mb": 256, "keep_open": False, "gates": ["a", "b"]}}), "json-model"),
            ("skills.yaml", 'gdd:\n  model: "yaml-model"\n  max_mb: 256\n  keep_open: true\n', "yaml-model"),
            ("skills.yml", "gdd:\n  model: yml-model\n", "yml-model"),
        ]
        for filename, content, expected_model in cases:
            with self.subTest(filename=filename):
                root = self.tmp / filename.replace(".", "_")
                path = write_skills_file(root, filename, content)
                resolved = sc.explain("gdd", "GDD_MODEL", env=self.env(XDG_CONFIG_HOME=root))
                self.assertEqual(resolved.value, expected_model)
                self.assertEqual(resolved.source, "config")
                self.assertEqual(resolved.detail, str(path))
                if filename in ("skills.toml", "skills.json"):
                    self.assertEqual(sc.resolve("gdd", "GDD_MAX_MB", env=self.env(XDG_CONFIG_HOME=root)), "256")
                    self.assertEqual(
                        sc.resolve("gdd", "GDD_KEEP_OPEN", env=self.env(XDG_CONFIG_HOME=root)),
                        "true" if filename == "skills.toml" else "false",
                    )
                    self.assertEqual(
                        json.loads(sc.resolve("gdd", "GDD_GATES", env=self.env(XDG_CONFIG_HOME=root))),
                        ["a", "b"],
                    )

    def test_conflicting_extensions_fail_fast(self):
        p1 = write_skills_file(self.tmp, "skills.toml", '[demo]\nsome_key = "a"\n')
        p2 = write_skills_file(self.tmp, "skills.yaml", "demo:\n  some_key: b\n")
        with self.assertRaises(sc.ConfigError) as caught:
            sc.resolve("demo", "some_key", env=self.env(XDG_CONFIG_HOME=self.tmp))
        msg = str(caught.exception)
        self.assertIn(str(p1), msg)
        self.assertIn(str(p2), msg)
        self.assertIn("conflicting config files", msg)

    def test_key_normalization_and_alias_conflict(self):
        # Clean lowercase key resolves uppercase GDD_* caller key
        write_skills_file(self.tmp, "skills.toml", '[gdd]\nmodel = "clean-model"\nthinking = "max"\n')
        self.assertEqual(sc.resolve("gdd", "GDD_MODEL", env=self.env(XDG_CONFIG_HOME=self.tmp)), "clean-model")
        self.assertEqual(sc.resolve("gdd", "GDD_THINKING", env=self.env(XDG_CONFIG_HOME=self.tmp)), "max")

        # Uppercase key also resolves uppercase caller key or clean lowercase caller key
        root2 = self.tmp / "upper"
        write_skills_file(root2, "skills.toml", '[gdd]\nGDD_MODEL = "env-style-model"\n')
        self.assertEqual(sc.resolve("gdd", "GDD_MODEL", env=self.env(XDG_CONFIG_HOME=root2)), "env-style-model")
        self.assertEqual(sc.resolve("gdd", "model", env=self.env(XDG_CONFIG_HOME=root2)), "env-style-model")

        # Both forms in the same section raise ConfigError
        root3 = self.tmp / "conflict"
        path3 = write_skills_file(root3, "skills.toml", '[gdd]\nmodel = "a"\nGDD_MODEL = "b"\n')
        with self.assertRaises(sc.ConfigError) as caught:
            sc.resolve("gdd", "GDD_MODEL", env=self.env(XDG_CONFIG_HOME=root3))
        self.assertIn(str(path3), str(caught.exception))
        self.assertIn("conflicting aliases", str(caught.exception))

    def test_empty_flag_and_env_are_not_supplied(self):
        write_skills_file(self.tmp, "skills.toml", '[demo]\nsome_key = "from-config"\n')
        env = self.env(XDG_CONFIG_HOME=self.tmp, DEMO_SOME_KEY="")
        self.assertEqual(
            sc.resolve("demo", "some_key", flag="", env=env, default="from-default"),
            "from-config",
        )

    def test_env_name_derivation(self):
        self.assertEqual(sc.env_name("demo-skill", "some_key"), "DEMO_SKILL_SOME_KEY")
        self.assertEqual(sc.env_name("demo-skill", "some-key"), "DEMO_SKILL_SOME_KEY")
        self.assertEqual(sc.env_name("gdd", "GDD_STATE_FILE"), "GDD_STATE_FILE")

    def test_xdg_then_home_then_root(self):
        xdg = self.tmp / "xdg"
        home = self.tmp / "home"
        explicit = self.tmp / "explicit"
        write_skills_file(xdg, "skills.toml", '[demo]\nsome_key = "from-xdg"\n')
        write_skills_file(home / ".config", "skills.toml", '[demo]\nsome_key = "from-home"\n')
        write_skills_file(explicit, "skills.toml", '[demo]\nsome_key = "from-root"\n')
        self.assertEqual(
            sc.resolve("demo", "some_key", env=self.env(XDG_CONFIG_HOME=xdg, HOME=home)),
            "from-xdg",
        )
        self.assertEqual(
            sc.resolve("demo", "some_key", env=self.env(HOME=home)),
            "from-home",
        )
        self.assertEqual(
            sc.resolve("demo", "some_key", env=self.env(HOME=home), root=explicit),
            "from-root",
        )

    def test_missing_key_and_missing_file_use_default(self):
        write_skills_file(self.tmp, "skills.toml", '[demo]\nother_key = "value"\n')
        self.assertEqual(
            sc.resolve("demo", "some_key", env=self.env(XDG_CONFIG_HOME=self.tmp), default="fallback"),
            "fallback",
        )
        self.assertEqual(
            sc.resolve("demo", "some_key", env=self.env(XDG_CONFIG_HOME=self.tmp / "absent"), default="fallback"),
            "fallback",
        )

    def test_unreadable_config_names_the_path(self):
        directory = self.tmp / "hoa" / "skills.toml"
        directory.mkdir(parents=True)
        with self.assertRaises(sc.ConfigError) as caught:
            sc.resolve("demo", "some_key", env=self.env(XDG_CONFIG_HOME=self.tmp))
        self.assertIn(str(directory), str(caught.exception))
        self.assertIn("not a regular file", str(caught.exception))

    def test_invalid_utf8_names_the_path(self):
        path = self.tmp / "hoa" / "skills.yaml"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"demo:\n  some_key: \xff\n")
        with self.assertRaises(sc.ConfigError) as caught:
            sc.resolve("demo", "some_key", env=self.env(XDG_CONFIG_HOME=self.tmp))
        self.assertIn(str(path), str(caught.exception))
        self.assertIn("not valid UTF-8", str(caught.exception))

    def test_invalid_toml_and_json_name_the_path(self):
        toml_root = self.tmp / "bad_toml"
        toml_path = write_skills_file(toml_root, "skills.toml", "[demo\nbroken = 1\n")
        with self.assertRaises(sc.ConfigError) as caught:
            sc.resolve("demo", "broken", env=self.env(XDG_CONFIG_HOME=toml_root))
        self.assertIn(str(toml_path), str(caught.exception))
        self.assertIn("invalid TOML", str(caught.exception))

        json_root = self.tmp / "bad_json"
        json_path = write_skills_file(json_root, "skills.json", '{"demo": ')
        with self.assertRaises(sc.ConfigError) as caught:
            sc.resolve("demo", "broken", env=self.env(XDG_CONFIG_HOME=json_root))
        self.assertIn(str(json_path), str(caught.exception))
        self.assertIn("invalid JSON", str(caught.exception))

        flat_root = self.tmp / "non_section"
        flat_path = write_skills_file(flat_root, "skills.toml", 'demo = "not-a-table"\n')
        with self.assertRaises(sc.ConfigError) as caught:
            sc.resolve("demo", "k", env=self.env(XDG_CONFIG_HOME=flat_root))
        self.assertIn(str(flat_path), str(caught.exception))

    def test_flat_read_config_supports_toml_json_and_yaml(self):
        t = self.tmp / "flat.toml"
        t.write_text('a = "one"\nb = 2\n', encoding="utf-8")
        self.assertEqual(sc.read_config(t), {"a": "one", "b": "2"})

        j = self.tmp / "flat.json"
        j.write_text('{"a": "one", "b": true}\n', encoding="utf-8")
        self.assertEqual(sc.read_config(j), {"a": "one", "b": "true"})

        y = self.tmp / "flat.yaml"
        y.write_text(
            "\n"
            "# a comment\n"
            "  # an indented comment is still only a comment\n"
            "plain: value\n"
            'quoted: "a # b: c"   # trailing comment\n'
            "single: 'it''s fine'\n"
            "path: C:\\temp\\file\n"
            "hash: value#notacomment\n"
            'slash: "a\\/b"\n'
            'empty_quoted: ""\n',
            encoding="utf-8",
        )
        values = sc.read_config(y)
        self.assertEqual(values["plain"], "value")
        self.assertEqual(values["quoted"], "a # b: c")
        self.assertEqual(values["single"], "it's fine")
        self.assertEqual(values["path"], "C:\\temp\\file")
        self.assertEqual(values["hash"], "value#notacomment")
        self.assertEqual(values["slash"], "a/b")
        self.assertEqual(values["empty_quoted"], "")

    def test_crlf_and_bom(self):
        path = self.tmp / "flat.yaml"
        path.write_bytes(b"\xef\xbb\xbfsome_key: value\r\n")
        self.assertEqual(sc.read_config(path), {"some_key": "value"})

    def test_rejected_flat_yaml_constructs_name_path_and_line(self):
        cases = [
            ("nested:\n  child: value\n", 1, "nested mappings"),
            ("parent: value\n  child: value\n", 2, "indentation"),
            ("anchor: &base value\n", 1, "anchors"),
            ("alias: *base\n", 1, "aliases"),
            ("flow: {a: b}\n", 1, "flow collections"),
            ("sequence: [a, b]\n", 1, "flow collections"),
            ("block: |\n", 1, "block scalars"),
            ("tagged: !str value\n", 1, "not supported"),
            ("---\nsome_key: value\n", 1, "document markers"),
            ("...\nsome_key: value\n", 1, "document markers"),
            ("some_key value\n", 1, "expected 'key: value'"),
            ("some_key: value\nsome_key: again\n", 2, "duplicate key"),
            ('some_key: "unterminated\n', 1, "unterminated quoted value"),
            ('some_key: "bad \\q"\n', 1, "unsupported escape"),
            ('some_key: "a" trailing\n', 1, "trailing characters"),
            ("some_key:\n", 1, "missing value"),
            ("some_key: # comment\n", 1, "missing value"),
            ("&bad: value\n", 1, "invalid key"),
        ]
        for idx, (text, line, reason) in enumerate(cases):
            with self.subTest(text=text):
                path = self.tmp / f"bad-{idx}.yaml"
                path.write_text(text, encoding="utf-8")
                with self.assertRaises(sc.ConfigError) as caught:
                    sc.read_config(path)
                message = str(caught.exception)
                self.assertIn(str(path), message)
                self.assertIn(f":{line}:", message)
                self.assertIn(reason, message)

    def test_rejected_sectioned_yaml_constructs_name_path_and_line(self):
        cases = [
            ("demo: scalar\n", 1, "section header"),
            ("  orphan: value\n", 1, "before any"),
            ("demo:\n  a: 1\n    b: 2\n", 3, "inconsistent indentation"),
            ("demo:\n  a: 1\ndemo:\n  b: 2\n", 3, "duplicate skill section"),
            ("demo:\n  a: 1\n  a: 2\n", 3, "duplicate key"),
            ("demo:\n\ta: 1\n", 2, "tabs"),
            ("demo:\n  nested:\n", 2, "missing value"),
        ]
        for idx, (text, line, reason) in enumerate(cases):
            with self.subTest(text=text):
                path = self.tmp / f"bad-sec-{idx}.yaml"
                path.write_text(text, encoding="utf-8")
                with self.assertRaises(sc.ConfigError) as caught:
                    sc.read_skills_config(path)
                message = str(caught.exception)
                self.assertIn(str(path), message)
                self.assertIn(f":{line}:", message)
                self.assertIn(reason, message)

    def test_cli_provenance_line(self):
        path = write_skills_file(self.tmp, "skills.toml", '[demo]\nsome_key = "from-config"\n')
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(sc.main(["--skill", "demo", "--key", "some_key",
                                      "--root", str(self.tmp)]), 0)
        self.assertEqual(out.getvalue(),
                         f"some_key=from-config (from config {path})\n")

        repo = self.tmp / "repo"
        repo_path = write_repo_skills_file(repo, "skills.toml", '[gdd]\ngoal_glob = "custom/*<goal>*.md"\n')
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(sc.main(["--skill", "gdd", "--key", "GDD_GOAL_GLOB",
                                      "--root", str(self.tmp), "--repo-root", str(repo)]), 0)
        self.assertEqual(out.getvalue(),
                         f"GDD_GOAL_GLOB=custom/*<goal>*.md (from config {repo_path})\n")

        with patch.dict(os.environ, {"DEMO_SOME_KEY": "from-env"}, clear=False):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(sc.main(["--skill", "demo", "--key", "some_key",
                                          "--root", str(self.tmp)]), 0)
        self.assertEqual(out.getvalue(), "some_key=from-env (from env DEMO_SOME_KEY)\n")

        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(sc.main(["--skill", "demo", "--key", "some_key",
                                      "--flag", "from-flag", "--root", str(self.tmp)]), 0)
        self.assertEqual(out.getvalue(), "some_key=from-flag (from flag)\n")

        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(sc.main(["--skill", "demo", "--key", "absent",
                                      "--default", "from-default", "--root", str(self.tmp)]), 0)
        self.assertEqual(out.getvalue(), "absent=from-default (from default)\n")

        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(sc.main(["--skill", "demo", "--key", "absent",
                                      "--root", str(self.tmp)]), 0)
        self.assertEqual(out.getvalue(), "absent=(unset) (from default)\n")

    def test_standalone_cli_empty_repo_root_skips_untrusted_cwd_config(self):
        vendor = HARNESS_DIR.parent / "skills" / "gdd" / "gdd" / "scripts" / "skill_config.py"
        isolated = self.tmp / "skill_config.py"
        shutil.copyfile(vendor, isolated)
        xdg = self.tmp / "xdg"
        write_skills_file(xdg, "skills.yaml", "gdd:\n  model: 'yes' # no implicit boolean\n")
        repo = self.tmp / "repo"
        (repo / ".git").mkdir(parents=True)
        cwd = repo / "nested"
        cwd.mkdir()
        repo_config = write_repo_skills_file(repo, "skills.toml", '[gdd]\nGDD_MODEL = "repo"\n')
        env = dict(os.environ, XDG_CONFIG_HOME=str(xdg))
        env.pop("GDD_MODEL", None)
        command = [sys.executable, "-I", "-S", str(isolated), "--skill", "gdd", "--key", "GDD_MODEL"]
        explicit = subprocess.run(
            [*command, "--repo-root", ""], env=env, cwd=cwd, capture_output=True, text=True,
        )
        self.assertEqual(explicit.returncode, 0, explicit.stderr)
        self.assertIn("GDD_MODEL=yes", explicit.stdout)
        automatic = subprocess.run(command, env=env, cwd=cwd, capture_output=True, text=True)
        self.assertEqual(automatic.returncode, 1, automatic.stdout)
        self.assertIn(str(repo_config), automatic.stderr)
        self.assertIn("GDD_MODEL", automatic.stderr)

    def test_repo_config_relative_link_may_stay_inside_repo(self):
        repo = self.tmp / "repo"
        actual = repo / "config" / "skills.toml"
        actual.parent.mkdir(parents=True)
        actual.write_text('[gdd]\ngoal_glob = "repo/**"\n', encoding="utf-8")
        link = repo / ".hoa" / "skills.toml"
        link.parent.mkdir()
        try:
            link.symlink_to(Path("..") / "config" / "skills.toml")
        except OSError as error:
            if os.name == "nt" and getattr(error, "winerror", None) == 1314:
                self.skipTest("creating a relative file symlink needs Windows Developer Mode")
            raise

        result = sc.explain("gdd", "goal_glob", env={}, repo_root=repo, allow_repo=True)
        self.assertEqual((result.value, result.detail), ("repo/**", str(link)))

        outside = self.tmp / "other.toml"
        outside.write_bytes(actual.read_bytes())
        link.unlink()
        link.symlink_to(Path("..") / ".." / outside.name)
        with self.assertRaises(sc.ConfigError) as error:
            sc.explain("gdd", "goal_glob", env={}, repo_root=repo, allow_repo=True)
        self.assertIn(str(link), str(error.exception))
        self.assertIn(str(repo), str(error.exception))

    def test_repo_config_directory_cannot_escape_through_link(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "skills.toml").write_text('[gdd]\ngoal_glob = "outside/**"\n', encoding="utf-8")
        repo = self.tmp / "repo"
        repo.mkdir()
        link = repo / ".hoa"
        if os.name == "nt":
            subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(outside)],
                           capture_output=True, check=True)
            self.addCleanup(link.rmdir)
        else:
            link.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(sc.ConfigError) as error:
            sc.explain("gdd", "goal_glob", env={}, repo_root=repo, allow_repo=True)
        self.assertIn(str(link), str(error.exception))
        self.assertIn("resolves outside", str(error.exception))

    def test_cli_malformed_config_exits_one(self):
        path = write_skills_file(self.tmp, "skills.yaml", "demo:\n  nested:\n")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(sc.main(["--skill", "demo", "--key", "some_key",
                                      "--root", str(self.tmp)]), 1)
        self.assertIn(f"{path}:2:", err.getvalue())

    def test_gdd_state_file_from_config_and_flag(self):
        path = write_skills_file(self.tmp, "skills.toml", '[gdd]\nstate_file = "/srv/state/from-config.tsv"\n')
        self.assertEqual(sc.config_path("gdd", env=self.env(XDG_CONFIG_HOME=self.tmp)), path)
        self.assertEqual(
            sc.resolve("gdd", "GDD_STATE_FILE", env=self.env(XDG_CONFIG_HOME=self.tmp)),
            "/srv/state/from-config.tsv",
        )
        self.assertEqual(
            sc.resolve("gdd", "GDD_STATE_FILE", flag="/cli/ledger.tsv", env=self.env(XDG_CONFIG_HOME=self.tmp)),
            "/cli/ledger.tsv",
        )
        self.assertEqual(
            sc.resolve("gdd", "GDD_STATE_FILE",
                       env=self.env(XDG_CONFIG_HOME=self.tmp, GDD_STATE_FILE="/env/ledger.tsv")),
            "/env/ledger.tsv",
        )

    def test_invalid_skill_and_key_are_rejected(self):
        for skill, key in (("../escape", "key"), ("demo", "bad.key"), ("", "key"), ("demo", "")):
            with self.subTest(skill=skill, key=key):
                with self.assertRaises(sc.ConfigError):
                    sc.resolve(skill, key, env={})


if __name__ == "__main__":
    unittest.main()
