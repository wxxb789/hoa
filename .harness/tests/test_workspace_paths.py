"""Unit tests for .harness/shared/workspace_paths.py."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parents[1]
ROOT = HARNESS_DIR.parent
SCRIPT = HARNESS_DIR / "shared" / "workspace_paths.py"


class WorkspacePathsTests(unittest.TestCase):
    def run_cli(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("HOA_", "XDG_"))
        }
        if env:
            clean_env.update(env)
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            text=True,
            env=clean_env,
            check=False,
        )

    def test_defaults_and_template_expansion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "my-repo"
            repo.mkdir()
            cache = root / "cache"
            state = root / "state"
            cfg = root / "cfg"

            proc = self.run_cli(
                "--repo",
                str(repo),
                "--slug",
                "pr-42",
                "--config-root",
                str(cfg),
                "--json",
                env={"XDG_CACHE_HOME": str(cache), "XDG_STATE_HOME": str(state)},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(Path(data["scratch"]["value"]), cache / "hoa" / "scratch" / "my-repo" / "pr-42")
            self.assertEqual(Path(data["artifacts"]["value"]), cache / "hoa" / "scratch" / "my-repo" / "pr-42" / "artifacts")
            self.assertEqual(Path(data["worktree"]["value"]), root / ".wt" / "my-repo" / "pr-42")
            self.assertEqual(Path(data["state"]["value"]), state / "hoa" / "gdd")
            self.assertEqual(data["scratch"]["source"], "default")

    def test_precedence_flag_over_env_over_config_over_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "demo"
            repo.mkdir()
            cfg = root / "cfg"
            (cfg / "hoa").mkdir(parents=True)
            (cfg / "hoa" / "workspace.toml").write_text(
                'scratch_root = "{repo_parent}/from-config/{slug}"\n'
                'worktree_root = "{repo_parent}/wt-config/{slug}"\n',
                encoding="utf-8",
            )

            # Config wins over default
            p1 = self.run_cli("--repo", str(repo), "--slug", "t1", "--config-root", str(cfg), "--json")
            self.assertEqual(p1.returncode, 0, p1.stderr)
            d1 = json.loads(p1.stdout)
            self.assertEqual(Path(d1["scratch"]["value"]), root / "from-config" / "t1")
            self.assertEqual(d1["scratch"]["source"], "config")

            # Env wins over config
            p2 = self.run_cli(
                "--repo",
                str(repo),
                "--slug",
                "t1",
                "--config-root",
                str(cfg),
                "--json",
                env={"HOA_SCRATCH_ROOT": "{repo_parent}/from-env/{slug}"},
            )
            self.assertEqual(p2.returncode, 0, p2.stderr)
            d2 = json.loads(p2.stdout)
            self.assertEqual(Path(d2["scratch"]["value"]), root / "from-env" / "t1")
            self.assertEqual(d2["scratch"]["source"], "env")
            self.assertEqual(d2["scratch"]["detail"], "HOA_SCRATCH_ROOT")

            # Flag wins over env
            p3 = self.run_cli(
                "--repo",
                str(repo),
                "--slug",
                "t1",
                "--config-root",
                str(cfg),
                "--scratch-root",
                "{repo_parent}/from-flag/{slug}",
                "--json",
                env={"HOA_SCRATCH_ROOT": "{repo_parent}/from-env/{slug}"},
            )
            self.assertEqual(p3.returncode, 0, p3.stderr)
            d3 = json.loads(p3.stdout)
            self.assertEqual(Path(d3["scratch"]["value"]), root / "from-flag" / "t1")
            self.assertEqual(d3["scratch"]["source"], "flag")

    def test_explain_and_single_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "demo"
            repo.mkdir()
            proc = self.run_cli(
                "--repo",
                str(repo),
                "--slug",
                "s1",
                "--config-root",
                str(root / "cfg"),
                "--key",
                "worktree",
                "--explain",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("worktree=", proc.stdout)
            self.assertIn("(default)", proc.stdout)

    def test_unknown_template_variable_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "demo"
            repo.mkdir()
            proc = self.run_cli(
                "--repo",
                str(repo),
                "--scratch-root",
                "{no_such_var}/x",
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("unknown template variable", proc.stderr)

    def test_workspace_formats_and_conflict_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "demo"
            repo.mkdir()

            for name, content in (
                ("workspace.toml", 'scratch_root = "{repo_parent}/toml/{slug}"\n'),
                ("workspace.json", json.dumps({"scratch_root": "{repo_parent}/json/{slug}"})),
                ("workspace.yaml", 'scratch_root: "{repo_parent}/yaml/{slug}"\n'),
                ("workspace.yml", 'scratch_root: "{repo_parent}/yml/{slug}"\n'),
            ):
                cfg = root / f"cfg-{name}"
                (cfg / "hoa").mkdir(parents=True)
                (cfg / "hoa" / name).write_text(content, encoding="utf-8")
                proc = self.run_cli("--repo", str(repo), "--slug", "s1", "--config-root", str(cfg), "--json")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                data = json.loads(proc.stdout)
                ext = name.split(".")[1]
                self.assertEqual(Path(data["scratch"]["value"]), root / ext / "s1")

            # Duplicate formats in same dir fail fast
            dup_cfg = root / "cfg-dup"
            (dup_cfg / "hoa").mkdir(parents=True)
            (dup_cfg / "hoa" / "workspace.toml").write_text('scratch_root = "{repo_parent}/a/{slug}"\n', encoding="utf-8")
            (dup_cfg / "hoa" / "workspace.yaml").write_text('scratch_root: "{repo_parent}/b/{slug}"\n', encoding="utf-8")
            proc = self.run_cli("--repo", str(repo), "--slug", "s1", "--config-root", str(dup_cfg))
            self.assertEqual(proc.returncode, 2)
            self.assertIn("conflicting config files", proc.stderr)

    def test_env_isolation_and_windows_cache_state_separation(self) -> None:
        sys.path.insert(0, str(HARNESS_DIR / "shared"))
        import workspace_paths  # noqa: E402

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "demo"
            repo.mkdir()
            fake_home = root / "fake-home"
            local_app = root / "local-app"

            # Injected HOME is respected without reading process Path.home()
            cfg_home = workspace_paths.workspace_config_path(env={"HOME": str(fake_home)})
            self.assertEqual(cfg_home, fake_home / ".config" / "hoa" / "workspace.toml")

            # Injected USERPROFILE fallback is respected when HOME is absent
            cfg_up = workspace_paths.workspace_config_path(env={"USERPROFILE": str(fake_home)})
            self.assertEqual(cfg_up, fake_home / ".config" / "hoa" / "workspace.toml")

            # On Windows with LOCALAPPDATA, cache uses LOCALAPPDATA/cache while state stays under
            # HOME/.local/state (matching GDD's transport.md contract across all platforms).
            resolved = workspace_paths.resolve_all(
                repo=repo,
                slug="s1",
                env={"HOME": str(fake_home), "LOCALAPPDATA": str(local_app)},
                config_root=root / "cfg",
            )
            if os.name == "nt":
                self.assertEqual(
                    Path(resolved["scratch"].value),
                    local_app / "cache" / "hoa" / "scratch" / "demo" / "s1",
                )
                self.assertEqual(
                    Path(resolved["state"].value),
                    fake_home / ".local" / "state" / "hoa" / "gdd",
                )
            else:
                self.assertEqual(
                    Path(resolved["scratch"].value),
                    fake_home / ".cache" / "hoa" / "scratch" / "demo" / "s1",
                )
                self.assertEqual(
                    Path(resolved["state"].value),
                    fake_home / ".local" / "state" / "hoa" / "gdd",
                )


if __name__ == "__main__":
    unittest.main()
