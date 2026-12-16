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


def make_temp_root() -> Path:
    return Path(tempfile.mkdtemp(prefix="hoa-skill-config-"))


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

    def env(self, **values):
        return {key: str(value) for key, value in values.items()}

    def test_precedence_flag_env_repo_user_default(self):
        repo = self.tmp / "repo"
        repo.mkdir()
        write_skills_file(self.tmp, "skills.toml", '[demo]\nsome_key = "from-user"\n')
        write_repo_skills_file(repo, "skills.toml", '[demo]\nsome_key = "from-repo"\n')
        env = self.env(XDG_CONFIG_HOME=self.tmp, DEMO_SOME_KEY="from-env")

        self.assertEqual(
            sc.resolve("demo", "some_key", flag="from-flag", env=env, default="from-default", repo_root=repo),
            "from-flag",
        )
        self.assertEqual(
            sc.resolve("demo", "some_key", env=env, default="from-default", repo_root=repo),
            "from-env",
        )
        self.assertEqual(
            sc.resolve("demo", "some_key", env=self.env(XDG_CONFIG_HOME=self.tmp),
                       default="from-default", repo_root=repo),
            "from-repo",
        )
        self.assertEqual(
            sc.resolve("demo", "some_key", env=self.env(XDG_CONFIG_HOME=self.tmp),
                       default="from-default"),
            "from-user",
        )
        self.assertEqual(
            sc.resolve("demo", "some_key", env=self.env(XDG_CONFIG_HOME=self.tmp / "empty"),
                       default="from-default"),
            "from-default",
        )

    def test_auto_discovers_repo_root_from_cwd_and_nested_subdir(self):
        repo = self.tmp / "auto-repo"
        nested = repo / "src" / "pkg"
        nested.mkdir(parents=True)
        write_skills_file(self.tmp, "skills.toml", '[gdd]\ngates = ["user-gate"]\n')
        write_repo_skills_file(repo, "skills.toml", '[gdd]\ngates = ["repo-gate"]\n')
        prev_cwd = os.getcwd()
        try:
            os.chdir(nested)
            self.assertEqual(
                json.loads(sc.resolve("gdd", "GDD_GATES", env=self.env(XDG_CONFIG_HOME=self.tmp))),
                ["repo-gate"],
            )
        finally:
            os.chdir(prev_cwd)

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
        repo_path = write_repo_skills_file(repo, "skills.toml", '[demo]\nsome_key = "from-repo"\n')
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(sc.main(["--skill", "demo", "--key", "some_key",
                                      "--root", str(self.tmp), "--repo-root", str(repo)]), 0)
        self.assertEqual(out.getvalue(),
                         f"some_key=from-repo (from config {repo_path})\n")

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
