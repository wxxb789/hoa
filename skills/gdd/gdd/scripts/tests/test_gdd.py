"""Contract tests for gdd.py and delivery-state.py, launching through agent_run.py and the stub agent."""
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, SCRIPTS)
import gdd_process
import agent_run
import gdd_stage
import stage_result
from gdd_test_support import run_python_cli
from gdd_test_support import (check_locks, cleanup_child, exited, finalized, ready, remove_tree, route_fixture,
                              stop_headless, wait_for_json)
GDD = os.path.join(SCRIPTS, "gdd.py")
DELIVERY = os.path.join(SCRIPTS, "delivery-state.py")
STUB = os.path.join(HERE, "stub_agent.py")
OK_FIXTURE = route_fixture("omp")
GIT_IDENTITY = dict(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                    GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")


def read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def read_bytes(path):
    with open(path, "rb") as handle:
        return handle.read()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def dead_pid(children):
    proc = gdd_process.popen(
        [sys.executable, "-c", 'import sys; print("READY", flush=True); sys.exit(sys.stdin.readline() != "RELEASE\\n")'],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    children.append(proc)
    ready(proc)
    recorded = agent_run.identity(proc.pid)
    proc.communicate("RELEASE\n", timeout=5)
    assert proc.returncode == 0 and exited(proc.pid, recorded), (proc.pid, recorded, proc.returncode)
    return proc.pid, recorded


def git(repo, env, *args):
    return gdd_process.run(["git", "-C", repo, *args], env=env, capture_output=True, text=True,
                           check=True).stdout.strip()


def commit(repo, env, message):
    git(repo, env, "add", "-A")
    git(repo, env, "commit", "-q", "-m", message)
    return git(repo, env, "rev-parse", "HEAD")


class GddCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed = tempfile.mkdtemp(prefix="gdd-seed-")
        cls.addClassCleanup(remove_tree, cls.seed)
        env = {**os.environ, **GIT_IDENTITY}
        git(cls.seed, env, "init", "-q", "-b", "main", "--template=")
        write(os.path.join(cls.seed, "docs", "goals", "0001-first.md"), "# Goal 0001\nState: active\n")
        cls.base = commit(cls.seed, env, "contract")
        git(cls.seed, env, "update-ref", "refs/remotes/origin/main", cls.base)
        write(os.path.join(cls.seed, "a.txt"), "a\n")
        cls.head = commit(cls.seed, env, "work")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gdd-test-")
        self.addCleanup(remove_tree, self.tmp)
        self.addCleanup(check_locks, self.tmp)
        self.addCleanup(stop_headless, self.tmp)
        self.children = []
        self.addCleanup(cleanup_child, self.children)
        self.state_home = os.path.join(self.tmp, "state")
        self.record = os.path.join(self.tmp, "record.json")
        drop = ("GDD_", "STUB_", "DSH_", "OMP_", "PASEO_", "ORCA_", "HOA_ORCA_", "XDG_")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
        # A detached auto-GC child cannot be joined, and it writes into the root while teardown deletes it.
        self.env.update(GDD_RUN_MAX_MB="off", XDG_STATE_HOME=self.state_home,
                        XDG_CONFIG_HOME=os.path.join(self.tmp, "config"),
                        GDD_RUN_DETACH="windows" if os.name == "nt" else "setsid",
                        OMP_BIN=STUB, DSH_BIN=STUB, CLAUDE_BIN=STUB, STUB_FIXTURE=OK_FIXTURE, STUB_RECORD=self.record,
                        PYTHONDONTWRITEBYTECODE="1", **GIT_IDENTITY)
        self.repo = os.path.realpath(os.path.join(self.tmp, "workrepo"))
        shutil.copytree(self.seed, self.repo)

    def commit(self, message):
        return commit(self.repo, self.env, message)

    def run_tool(self, script, *args, env=None, cwd=None):
        """The script's CLI in this process; tests whose subject is the process itself spawn their own."""
        return run_python_cli(script, *args, env={**self.env, **(env or {})}, cwd=cwd)

    def stage(self, stage, *args, env=None):
        self.record = os.path.join(self.tmp, f"record-{uuid.uuid4().hex}.json")
        return self.run_tool(GDD, "stage", "--repo", self.repo, "--goal", "0001", "--stage", stage, *args,
                             env={"STUB_RECORD": self.record, **(env or {})})

    def ledger(self, path=None):
        path = path or os.path.join(self.state_home, "hoa", "gdd", "ledger.tsv")
        lines = read(path).splitlines() if os.path.exists(path) else []
        header = lines[0].split("\t") if lines else []
        return [dict(zip(header, line.split("\t"))) for line in lines[1:]]

    def run_dirs(self, root=None):
        return glob.glob(os.path.join(root or os.path.join(self.state_home, "hoa", "gdd", "runs"), "*", "*"))

    def craft_run(self, name, *, date="2000-01-01", pid=None, pid_identity=None, **state):
        run_dir = os.path.join(self.state_home, "hoa", "gdd", "runs", date, name)
        write(os.path.join(run_dir, "state.json"), json.dumps(
            {"name": name, "agent": "omp", "state": "running", "exit": None, "cwd": self.repo,
             "started": datetime.now(timezone.utc).isoformat(), "pid": pid, "pid_identity": pid_identity,
             "agent_pid": None, **state}))
        return run_dir


class LedgerAndRenderTests(GddCase):
    def test_ledger_append_show_and_invalid_stage(self):
        ledger = os.path.join(self.tmp, "ledger.tsv")
        appended = self.run_tool(DELIVERY, "append", "--repo", self.repo, "--goal", "0001", "--stage", "implement",
                                 "--base", self.base, "--head", self.head, "--next", "review", "--state-file", ledger)
        self.assertEqual(appended.returncode, 0, appended.stderr)
        show = self.run_tool(DELIVERY, "show", "--repo", self.repo, "--goal", "0001", "--state-file", ledger,
                             "--task-root", os.path.join(self.tmp, "tasks"), "--run-root", os.path.join(self.tmp, "r"))
        self.assertEqual(show.returncode, 0, show.stderr)
        for line in ("stage: implement", "next_action: review", "ahead_of_origin_main: 1", "behind_origin_main: 0",
                     "base_is_origin_main: yes", "last_run: none (no attributable runs for this repo and goal)"):
            self.assertIn(line, show.stdout.splitlines())
        bad = self.run_tool(DELIVERY, "append", "--repo", self.repo, "--goal", "0001", "--stage", "bogus",
                            "--state-file", ledger)
        self.assertEqual(bad.returncode, 2)
        self.assertEqual(self.stage("bogus").returncode, 2)

    def test_mechanical_stage_rejected_without_git_repo_by_default(self):
        result = self.run_tool(GDD, "stage", "--repo", self.tmp, "--goal", "0001", "--stage", "gates")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("mechanical", result.stderr)

    def test_dry_run_uses_xdg_defaults_and_findings_are_required(self):
        dry = self.stage("implement", "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        prompt = dry.stdout.splitlines()[0].removeprefix("prompt: ")
        self.assertTrue(prompt.startswith(os.path.join(self.state_home, "hoa", "gdd", "tasks")), prompt)
        self.assertIn(self.head, read(prompt))
        self.assertIn("0001-first.md", read(prompt))
        missing = self.stage("apply", "--dry-run")
        self.assertEqual(missing.returncode, 2)
        self.assertIn("--findings is required", missing.stderr)
        findings = os.path.join(self.tmp, "findings.md")
        write(findings, "F1 - FIX: sample\n")
        for ignored_stage in ("implement", "review", "simplify"):
            with self.subTest(stage=ignored_stage):
                rejected = self.stage(ignored_stage, "--findings", findings, "--dry-run")
                self.assertEqual(rejected.returncode, 2)
                self.assertIn("--findings is only consumed by apply/fix", rejected.stderr)
        self.assertEqual(self.run_dirs(), [])

    def test_worker_guidance_unset_is_byte_identical_across_all_stages(self):
        findings = os.path.join(self.tmp, "findings.md")
        write(findings, "1 | FIX | a.txt:1 | sample | fix\n")
        templates_dir = os.path.normpath(os.path.join(SCRIPTS, "..", "references", "stage-templates"))
        with mock.patch.dict(os.environ, self.env, clear=True):
            goal_file = gdd_stage.resolve_goal_file(self.repo, "0001")
        for stage_name, extra in (
            ("implement", ()),
            ("apply", ("--base", self.base, "--findings", findings)),
            ("fix", ("--base", self.base, "--findings", findings)),
            ("review", ("--base", self.base)),
            ("simplify", ("--base", self.base)),
        ):
            with self.subTest(stage=stage_name):
                date_before = datetime.now().strftime("%Y-%m-%d")
                unset = self.stage(stage_name, *extra, "--dry-run")
                self.assertEqual(unset.returncode, 0, unset.stderr)
                unset_prompt = unset.stdout.splitlines()[0].removeprefix("prompt: ")
                blank_env = self.stage(
                    stage_name, *extra, "--dry-run", env={"GDD_WORKER_GUIDANCE_FILE": ""}
                )
                self.assertEqual(blank_env.returncode, 0, blank_env.stderr)
                blank_prompt = blank_env.stdout.splitlines()[0].removeprefix("prompt: ")
                date_after = datetime.now().strftime("%Y-%m-%d")
                expected_bytes = {
                    gdd_stage.render_template(
                        read(os.path.join(templates_dir, f"{stage_name}.md")),
                        {
                            "REPO_PATH": self.repo,
                            "REPO_NAME": os.path.basename(self.repo),
                            "GOAL": "0001",
                            "GOAL_FILE": goal_file,
                            "BASE_SHA": self.base,
                            "HEAD_SHA": self.head,
                            "GATES": "-",
                            "FINDINGS_FILE": os.path.abspath(findings) if stage_name in ("apply", "fix") else "-",
                            "DATE": day,
                            "RESULT_SCHEMA": stage_result.SCHEMA,
                        },
                    ).replace("\n", os.linesep).encode("utf-8")
                    for day in (date_before, date_after)
                }
                self.assertIn(read_bytes(unset_prompt), expected_bytes)
                self.assertEqual(
                    read_bytes(unset_prompt),
                    read_bytes(blank_prompt),
                )
                self.assertNotIn("Operator worker guidance", read(unset_prompt))
                self.assertNotIn("operator worker guidance", read(unset_prompt))

    def test_worker_guidance_resolves_from_config_env_and_cli_override(self):
        cfg_guide = os.path.realpath(os.path.join(self.tmp, "cfg-guidance.md"))
        env_guide = os.path.realpath(os.path.join(self.tmp, "env-guidance.md"))
        cli_guide = os.path.realpath(os.path.join(self.tmp, "cli-guidance.md"))
        write(cfg_guide, "# Config guidance\n")
        write(env_guide, "# Env guidance\n")
        write(cli_guide, "# CLI guidance\n")
        write(
            os.path.join(self.tmp, "config", "hoa", "skills.toml"),
            f"[gdd]\nworker_guidance_file = {json.dumps(cfg_guide)}\n",
        )

        # Config file supplies guidance for implement.
        from_cfg = self.stage("implement", "--dry-run")
        self.assertEqual(from_cfg.returncode, 0, from_cfg.stderr)
        cfg_prompt = read(from_cfg.stdout.splitlines()[0].removeprefix("prompt: "))
        self.assertIn(f"Read first: operator worker guidance at `{cfg_guide}`", cfg_prompt)
        self.assertNotIn(env_guide, cfg_prompt)

        # Environment variable beats config file.
        from_env = self.stage(
            "implement", "--dry-run", env={"GDD_WORKER_GUIDANCE_FILE": env_guide}
        )
        self.assertEqual(from_env.returncode, 0, from_env.stderr)
        env_prompt = read(from_env.stdout.splitlines()[0].removeprefix("prompt: "))
        self.assertIn(f"Read first: operator worker guidance at `{env_guide}`", env_prompt)
        self.assertNotIn(cfg_guide, env_prompt)

        # CLI flag beats environment variable and config file.
        from_cli = self.stage(
            "implement",
            "--dry-run",
            "--guidance-file",
            cli_guide,
            env={"GDD_WORKER_GUIDANCE_FILE": env_guide},
        )
        self.assertEqual(from_cli.returncode, 0, from_cli.stderr)
        cli_prompt = read(from_cli.stdout.splitlines()[0].removeprefix("prompt: "))
        self.assertIn(f"Read first: operator worker guidance at `{cli_guide}`", cli_prompt)
        self.assertNotIn(env_guide, cli_prompt)
        self.assertNotIn(cfg_guide, cli_prompt)

        # Relative env/config path resolves against the repo root and canonicalizes.
        repo_guide = os.path.join(self.repo, "docs", "worker-guide.md")
        write(repo_guide, "# Repo guidance\n")
        self.commit("add guidance fixture")
        from_rel = self.stage(
            "implement",
            "--dry-run",
            env={"GDD_WORKER_GUIDANCE_FILE": os.path.join("docs", "worker-guide.md")},
        )
        self.assertEqual(from_rel.returncode, 0, from_rel.stderr)
        rel_prompt = read(from_rel.stdout.splitlines()[0].removeprefix("prompt: "))
        self.assertIn(
            f"Read first: operator worker guidance at `{os.path.realpath(repo_guide)}`",
            rel_prompt,
        )

        # Symlink canonicalizes to its real target; dangling symlink fails closed.
        link_path = os.path.join(self.tmp, "guide-link.md")
        dangling_path = os.path.join(self.tmp, "dangling-link.md")
        try:
            os.symlink(cli_guide, link_path)
            os.symlink(os.path.join(self.tmp, "missing-target.md"), dangling_path)
        except OSError:
            pass  # Windows without Developer Mode/symlink privilege
        else:
            from_link = self.stage("implement", "--dry-run", "--guidance-file", link_path)
            self.assertEqual(from_link.returncode, 0, from_link.stderr)
            link_prompt = read(from_link.stdout.splitlines()[0].removeprefix("prompt: "))
            self.assertIn(
                f"Read first: operator worker guidance at `{cli_guide}`",
                link_prompt,
            )
            bad_link = self.stage("implement", "--dry-run", "--guidance-file", dangling_path)
            self.assertEqual(bad_link.returncode, 2)
            self.assertIn("does not exist", bad_link.stderr)

    def test_worker_guidance_formatting_crlf_fences_and_backticks(self):
        guide = "/tmp/my`guide.md"
        crlf_tpl = "# Tpl\r\n\r\n```md\r\n## Read first (in this order)\r\n1. fake\r\n```\r\n\r\n## Instruction\r\nDo work.\r\n"
        out = gdd_stage.inject_worker_guidance("apply", crlf_tpl, guide)
        self.assertNotIn("\n", out.replace("\r\n", ""))
        self.assertIn("``/tmp/my`guide.md``", out)
        self.assertLess(out.index("```\r\n\r\n## Read first"), out.index("## Instruction"))
        # Any fenced/unclosed/quoted blocks inside Read first stay intact below the injected pointer.
        fenced_rf = (
            "## Read first (in this order)\n\n"
            "1. contract\n\n"
            "```\n9. sample\n```\n\n"
            "## Instruction\nWork.\n"
        )
        out_rf = gdd_stage.inject_worker_guidance("implement", fenced_rf, "/tmp/guide.md")
        self.assertIn("\nRead first: operator worker guidance at `/tmp/guide.md`", out_rf)
        self.assertLess(out_rf.index("Read first: operator worker guidance"), out_rf.index("1. contract"))
        self.assertIn("1. contract\n\n```\n9. sample\n```", out_rf)
        # HTML comment containing a fake Read first heading must be ignored.
        commented_rf = (
            "<!--\n## Read first (in this order)\n-->\n\n"
            "## Read first (in this order)\n\n    sample\n"
        )
        out_comment = gdd_stage.inject_worker_guidance("implement", commented_rf, "/tmp/guide.md")
        self.assertGreater(out_comment.index("Read first: operator worker guidance"), out_comment.index("-->"))
        self.assertLess(out_comment.index("Read first: operator worker guidance"), out_comment.index("    sample"))
        # Indented code example before real Read first must not hijack injection.
        indented_rf = (
            "# Tpl\n\n \t## Read first (in this order)\n    9. Example\n\n"
            "## Read first (in this order)\n\n1. Contract\n\n## Instruction\nWork.\n"
        )
        out_ind = gdd_stage.inject_worker_guidance("implement", indented_rf, "/tmp/guide.md")
        self.assertGreater(out_ind.index("Read first: operator worker guidance"), out_ind.index("    9. Example"))
        self.assertLess(out_ind.index("Read first: operator worker guidance"), out_ind.index("1. Contract"))
        # Fallback prepend when template has no "## " headings.
        plain = "# Minimal\nDo work.\n"
        out_plain = gdd_stage.inject_worker_guidance("fix", plain, "/tmp/guide.md")
        self.assertTrue(out_plain.startswith("## Read first\n\nRead first: operator worker guidance at `/tmp/guide.md`"))

    def test_worker_guidance_stage_filtering_authoring_vs_readonly(self):
        guide = os.path.realpath(os.path.join(self.tmp, "worker-guidance.md"))
        write(guide, "# Worker guidance\n")
        findings = os.path.join(self.tmp, "findings.md")
        write(findings, "1 | FIX | a.txt:1 | sample | fix\n")
        env = {"GDD_WORKER_GUIDANCE_FILE": guide}

        # Authoring stages inject the guidance pointer.
        for stage_name, extra in (
            ("implement", ()),
            ("apply", ("--base", self.base, "--findings", findings)),
            ("fix", ("--base", self.base, "--findings", findings)),
        ):
            with self.subTest(authoring=stage_name):
                done = self.stage(stage_name, *extra, "--dry-run", env=env)
                self.assertEqual(done.returncode, 0, done.stderr)
                prompt_text = read(done.stdout.splitlines()[0].removeprefix("prompt: "))
                self.assertIn(guide, prompt_text)
                self.assertIn("## Read first", prompt_text)
                if stage_name in ("apply", "fix"):
                    self.assertLess(
                        prompt_text.index("## Read first"),
                        prompt_text.index("## Instruction"),
                    )

        # Read-only stages stay byte-identical even when GDD_WORKER_GUIDANCE_FILE is set.
        for stage_name in ("review", "simplify"):
            with self.subTest(readonly=stage_name):
                without = self.stage(stage_name, "--base", self.base, "--dry-run")
                with_env = self.stage(
                    stage_name, "--base", self.base, "--dry-run", env=env
                )
                self.assertEqual(without.returncode, 0, without.stderr)
                self.assertEqual(with_env.returncode, 0, with_env.stderr)
                without_path = without.stdout.splitlines()[0].removeprefix("prompt: ")
                with_env_path = with_env.stdout.splitlines()[0].removeprefix("prompt: ")
                self.assertEqual(
                    read_bytes(without_path),
                    read_bytes(with_env_path),
                )
                self.assertNotIn(guide, read(with_env_path))
                # Explicit --guidance-file on a read-only stage fails clearly.
                rejected = self.stage(
                    stage_name,
                    "--base",
                    self.base,
                    "--guidance-file",
                    guide,
                    "--dry-run",
                )
                self.assertEqual(rejected.returncode, 2)
                self.assertIn("--guidance-file is only consumed by authoring stages", rejected.stderr)

    def test_worker_guidance_missing_or_invalid_path_fails_closed(self):
        missing = os.path.join(self.tmp, "does-not-exist.md")
        as_dir = os.path.join(self.tmp, "guidance-dir")
        os.makedirs(as_dir)

        # Missing file via env var fails closed on authoring stage.
        bad_env = self.stage(
            "implement", "--dry-run", env={"GDD_WORKER_GUIDANCE_FILE": missing}
        )
        self.assertEqual(bad_env.returncode, 2)
        self.assertIn("GDD_WORKER_GUIDANCE_FILE", bad_env.stderr)
        self.assertIn("does not exist", bad_env.stderr)

        # Missing file via skills.toml fails closed on authoring stage.
        write(
            os.path.join(self.tmp, "config", "hoa", "skills.toml"),
            f"[gdd]\nworker_guidance_file = {json.dumps(missing)}\n",
        )
        bad_cfg = self.stage("implement", "--dry-run")
        self.assertEqual(bad_cfg.returncode, 2)
        self.assertIn("GDD_WORKER_GUIDANCE_FILE", bad_cfg.stderr)
        self.assertIn("skills.toml", bad_cfg.stderr)

        # Whitespace-only env var fails closed rather than silently disabling skills.toml.
        ws_env = self.stage(
            "implement", "--dry-run", env={"GDD_WORKER_GUIDANCE_FILE": "   "}
        )
        self.assertEqual(ws_env.returncode, 2)
        self.assertIn("must not be whitespace-only", ws_env.stderr)

        # Unreadable regular file fails closed.
        existing = os.path.realpath(os.path.join(self.tmp, "unreadable.md"))
        write(existing, "# Secret\n")
        with mock.patch("builtins.open", side_effect=PermissionError("denied")):
            with self.assertRaises(ValueError) as ctx:
                gdd_stage.resolve_guidance_file(flag=existing)
        self.assertIn("is not readable", str(ctx.exception))

        # Newline-bearing path and Windows drive-relative path fail closed.
        with self.assertRaises(ValueError) as ctx:
            gdd_stage.resolve_guidance_file(flag="/tmp/bad\npath.md")
        self.assertIn("newline", str(ctx.exception))
        if os.name == "nt":
            for bad_win in ("C:guide.md", r"\guide.md"):
                with self.assertRaises(ValueError) as ctx:
                    gdd_stage.resolve_guidance_file(flag=bad_win)
                self.assertIn("drive-relative", str(ctx.exception))

        # Directory path via CLI flag fails closed with clear message.
        bad_dir = self.stage("implement", "--dry-run", "--guidance-file", as_dir)
        self.assertEqual(bad_dir.returncode, 2)
        self.assertIn("--guidance-file", bad_dir.stderr)
        self.assertIn("points to a directory", bad_dir.stderr)

        # Blank CLI flag fails closed instead of silently falling back to config.
        blank_flag = self.stage("implement", "--dry-run", "--guidance-file", "   ")
        self.assertEqual(blank_flag.returncode, 2)
        self.assertIn("--guidance-file must not be blank", blank_flag.stderr)

        # Read-only stages do not fail on ambient GDD_WORKER_GUIDANCE_FILE.
        ro = self.stage("review", "--base", self.base, "--dry-run")
        self.assertEqual(ro.returncode, 0, ro.stderr)

    def test_probe_report_rejected_on_non_review_stages(self):
        probe_path = os.path.join(self.tmp, "probe.json")
        write(probe_path, json.dumps({"head_sha": self.head, "triggered": False}))
        for stage_name in ("implement", "simplify"):
            with self.subTest(stage=stage_name):
                rejected = self.stage(
                    stage_name,
                    "--base",
                    self.base,
                    "--dry-run",
                    "--probe-report",
                    probe_path,
                )
                self.assertEqual(rejected.returncode, 2)
                self.assertIn("--probe-report is only consumed by the read-only review stage", rejected.stderr)
        findings = os.path.join(self.tmp, "findings.txt")
        write(findings, "1 | FIX | a.py:1 | fix it\n")
        for stage_name in ("apply", "fix"):
            with self.subTest(stage=stage_name):
                rejected = self.stage(
                    stage_name,
                    "--base",
                    self.base,
                    "--findings",
                    findings,
                    "--dry-run",
                    "--probe-report",
                    probe_path,
                )
                self.assertEqual(rejected.returncode, 2)
                self.assertIn("--probe-report is only consumed by the read-only review stage", rejected.stderr)

    def test_dispatch_guards(self):
        write(os.path.join(self.repo, "dirty.txt"), "x\n")
        cases = [
            (("implement",), "worktree is dirty"),
            (("review", "--base", self.head, "--head", "HEAD"), "base == head"),
        ]
        for args, message in cases:
            with self.subTest(message=message):
                refused = self.stage(*args, "--dry-run")
                self.assertEqual(refused.returncode, 3, refused.stdout)
                self.assertIn(message, refused.stderr)
        self.assertEqual(self.stage("implement", "--dry-run", "--force").returncode, 0)
        os.remove(os.path.join(self.repo, "dirty.txt"))
        for header, message in (("State: draft", "declares state 'draft'"), (None, "is archived")):
            with self.subTest(message=message):
                goal = os.path.join(self.repo, "docs", "goals", "0001-first.md")
                if header:
                    write(goal, f"# Goal 0001\n{header}\n")
                else:
                    os.makedirs(os.path.join(self.repo, "docs", "goals", "archive"), exist_ok=True)
                    os.replace(goal, os.path.join(self.repo, "docs", "goals", "archive", "0001-first.md"))
                self.commit(message)
                refused = self.stage("implement", "--dry-run")
                self.assertEqual(refused.returncode, 3, refused.stdout)
                self.assertIn(message, refused.stderr)


class LaunchTests(GddCase):
    def test_stage_wait_through_agent_run(self):
        done = self.stage("implement", "--wait")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("finished: state=done", done.stdout)
        self.assertIn("answer: ", done.stdout)
        self.assertEqual(done.stdout.rstrip().splitlines()[-2:], ["done", "result: missing"])
        rows = self.ledger()
        self.assertEqual([(r["stage"], r["next_action"]) for r in rows], [("implement", "implement"), ("implement", "-")])
        self.assertTrue(rows[1]["note"].startswith("exit=0 "), rows[1])
        state = json.loads(read(os.path.join(self.run_dirs()[0], "state.json")))
        self.assertEqual((state["agent"], state["state"], state["cwd"]), ("omp", "done", self.repo))

    def test_stage_result_reaches_the_agent_and_the_ledger(self):
        env = {"GDD_AGENT": "claude", "STUB_FIXTURE": route_fixture("claude")}
        done = self.stage("implement", "--wait", env=env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(done.stdout.rstrip().splitlines()[-1], "result: DONE")
        self.assertTrue(self.ledger()[-1]["note"].endswith(" verdict=DONE"), self.ledger()[-1])
        record = json.loads(read(self.record))
        schema = os.path.join(os.path.dirname(SCRIPTS), "references", "stage-result.schema.json")
        self.assertEqual(json.loads(record["argv"][record["argv"].index("--json-schema") + 1]), json.loads(read(schema)))
        self.assertIn(f"`{schema}`", record["stdin"])  # the template names the schema for prompt-instructed agents

    def test_model_thinking_max_time_pass_through_without_defaults(self):
        self.assertEqual(self.stage("implement", "--wait").returncode, 0)
        argv = json.loads(read(self.record))["argv"]
        self.assertFalse({"--model", "--thinking"} & set(argv), argv)
        self.assertIsNone(json.loads(read(os.path.join(self.run_dirs()[0], "state.json")))["max_time"])
        flags = {"GDD_MODEL": "m1", "GDD_THINKING": "high", "GDD_MAX_TIME": "5m"}
        done = self.stage("review", "--base", self.base, "--wait", env=flags)
        self.assertEqual(done.returncode, 0, done.stderr)
        argv = json.loads(read(self.record))["argv"]
        self.assertEqual(argv[argv.index("--model"):argv.index("--model") + 4], ["--model", "m1", "--thinking", "high"])
        review = [d for d in self.run_dirs() if d.endswith("-review")][0]
        self.assertEqual(json.loads(read(os.path.join(review, "state.json")))["max_time"], "5m")

    def test_config_file_run_root_and_agent_reach_the_launcher(self):
        root = os.path.join(self.tmp, "configured-runs")
        guide = os.path.realpath(os.path.join(self.tmp, "launched-guidance.md"))
        write(guide, "# Guidance\n")
        write(
            os.path.join(self.tmp, "config", "hoa", "skills.toml"),
            f"[gdd]\nrun_root = {json.dumps(root)}\nagent = \"dsh\"\nworker_guidance_file = {json.dumps(guide)}\n",
        )
        done = self.stage("implement", "--wait", env={"STUB_FIXTURE": route_fixture("dsh")})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        [run_dir] = self.run_dirs(root)
        self.assertEqual(json.loads(read(os.path.join(run_dir, "state.json")))["agent"], "dsh")
        stdin_prompt = json.loads(read(self.record))["stdin"]
        self.assertEqual(stdin_prompt.split("\n")[0], "# Stage template — implement")
        self.assertIn(f"Read first: operator worker guidance at `{guide}`", stdin_prompt)

    def test_profile_resolves_from_config_env_and_flag_and_skips_non_omp_routes(self):
        # Config file supplies GDD_PROFILE for omp (including default omitted agent).
        write(os.path.join(self.tmp, "config", "hoa", "skills.toml"), '[gdd]\nprofile = "personal"\n')
        done = self.stage("implement", "--wait")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        argv = json.loads(read(self.record))["argv"]
        self.assertEqual(argv[argv.index("--profile"):argv.index("--profile") + 2], ["--profile", "personal"])

        # Environment variable beats config file.
        done = self.stage("review", "--base", self.base, "--wait", env={"GDD_PROFILE": "work"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        argv = json.loads(read(self.record))["argv"]
        self.assertEqual(argv[argv.index("--profile"):argv.index("--profile") + 2], ["--profile", "work"])

        # CLI flag beats environment variable and config file.
        done = self.stage("simplify", "--base", self.base, "--wait", "--profile", "cli-prof",
                          env={"GDD_PROFILE": "work"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        argv = json.loads(read(self.record))["argv"]
        self.assertEqual(argv[argv.index("--profile"):argv.index("--profile") + 2], ["--profile", "cli-prof"])

        # Ambient GDD_PROFILE from config/env must NOT crash non-omp routes.
        done = self.stage("review", "--base", self.base, "--wait", "--agent", "claude",
                          env={"GDD_PROFILE": "work", "STUB_FIXTURE": route_fixture("claude")})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        argv = json.loads(read(self.record))["argv"]
        self.assertNotIn("--profile", argv)

        # Explicit --profile passed to a non-omp route fails clearly at the launcher.
        failed = self.stage("simplify", "--base", self.base, "--agent", "claude", "--profile", "work",
                            env={"STUB_FIXTURE": route_fixture("claude")})
        self.assertEqual(failed.returncode, 3)
        self.assertIn("OMP compatibility flags", failed.stderr)

        # Ambient GDD_PROFILE from config/env is skipped for non-bundled launchers (e.g. Paseo).
        custom_launcher = os.path.join(self.tmp, "paseo-like.py")
        custom_args = os.path.join(self.tmp, "paseo-like-args.json")
        write(custom_launcher, "\n".join([
            "import json, os, sys",
            "from datetime import datetime",
            f"with open({custom_args!r}, 'w', encoding='utf-8') as f: json.dump(sys.argv[1:], f)",
            "name = sys.argv[sys.argv.index('--name') + 1]",
            "run_dir = os.path.join(os.environ['GDD_RUN_ROOT'], datetime.now().strftime('%Y-%m-%d'), name)",
            "os.makedirs(run_dir, exist_ok=True)",
            "with open(os.path.join(run_dir, 'state.json'), 'w', encoding='utf-8') as f:",
            "    json.dump({'name': name, 'state': 'done', 'exit': 0, 'cwd': os.getcwd(),",
            "               'started': '2024-01-01T00:00:00+00:00', 'ended': '2024-01-01T00:01:00+00:00',",
            "               'duration_s': 1.0}, f)",
            "print(f'started: {name}')",
            "print(f'run dir: {run_dir}')",
        ]) + "\n")
        done = self.stage("implement", "--wait", "--force", "--launcher", custom_launcher,
                          env={"GDD_PROFILE": "work"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("--profile", json.loads(read(custom_args)))

    def test_report_only_stage_keeps_the_supplied_head(self):
        write(os.path.join(self.repo, "b.txt"), "b\n")
        moved = self.commit("moved on")
        done = self.stage("review", "--base", self.base, "--head", self.head, "--wait")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.ledger()[-1]["head_sha"], self.head)
        done = self.stage("implement", "--wait")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.ledger()[-1]["head_sha"], moved)  # authoring stage: the post-run HEAD

    def test_failed_launch_records_one_blocked_row_and_no_run_dir(self):
        failed = self.stage("implement", env={"OMP_BIN": os.path.join(self.tmp, "missing-omp")})
        self.assertEqual(failed.returncode, 3)
        self.assertIn("launch failed: agent_run: start: agent binary not found", failed.stderr)
        rows = self.ledger()
        self.assertEqual([r["stage"] for r in rows], ["blocked"])
        self.assertIn("launch-failed:", rows[0]["note"])
        self.assertEqual(self.run_dirs(), [])

    def test_live_run_blocks_and_stale_run_does_not(self):
        name = "workrepo-0001-implement"
        date = datetime.now().strftime("%Y-%m-%d")
        self.craft_run(name, date=date, pid=os.getpid(), pid_identity=agent_run.identity(os.getpid()))
        refused = self.stage("implement")
        self.assertEqual(refused.returncode, 3)
        self.assertIn("still active", refused.stderr)
        old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        pid, recorded = dead_pid(self.children)
        history = self.craft_run(name, pid=pid, pid_identity=recorded, started="2000-01-01T00:00:00+00:00")
        history_state = read(os.path.join(history, "state.json"))
        stale = self.craft_run(name, date=date, pid=pid, pid_identity=recorded, started=old)
        write(os.path.join(stale, "lineage.json"), json.dumps({"goal": "0001", "stage": "implement"}))
        original = agent_run.read_state(stale)
        show = self.run_tool(GDD, "status", "--repo", self.repo, "--goal", "0001")
        self.assertEqual(show.returncode, 0, show.stderr)
        self.assertIn("last_run: workrepo-0001-implement stale exit=- dur=-", show.stdout.splitlines())
        done = self.stage("implement", "--wait")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        real_run = os.path.dirname(next(path for path in glob.glob(os.path.join(self.tmp, "**", "run.json"),
                                                                  recursive=True)))
        self.assertEqual(wait_for_json(os.path.join(real_run, "state.json"), bool, time.monotonic() + 5)["state"],
                         "done")
        if real_run == stale:
            stale, = glob.glob(stale + ".prev-*")
        self.assertTrue(os.path.isdir(history))
        self.assertEqual(read(os.path.join(history, "state.json")), history_state)
        self.assertTrue(os.path.isdir(stale))
        saved = agent_run.read_state(stale)
        self.assertEqual({key: saved[key] for key in original}, {**original, "state": "failed", "exit": -1})
        self.assertEqual((saved["state"], saved["exit"], saved["stale_recovered"]), ("failed", -1, True))
        self.assertTrue(finalized(stale, saved))

    def test_custom_launcher_without_pids_keeps_its_recorded_state(self):
        old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        run_dir = self.craft_run("workrepo-0001-implement", started=old)
        state = json.loads(read(os.path.join(run_dir, "state.json")))
        write(os.path.join(run_dir, "state.json"), json.dumps({k: v for k, v in state.items() if "pid" not in k}))
        refused = self.stage("implement")
        self.assertEqual(refused.returncode, 3, refused.stdout)
        self.assertIn("still active", refused.stderr)


class LineageTests(GddCase):
    def lineage(self, run_dir):
        return json.loads(read(os.path.join(run_dir, "lineage.json")))

    def test_lineage_sidecar_records_goal_and_stage(self):
        done = self.stage("implement", "--wait")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        [run_dir] = self.run_dirs()
        self.assertEqual(self.lineage(run_dir), {"goal": "0001", "stage": "implement"})

    def test_inherited_paseo_environment_is_ignored_by_core(self):
        done = self.stage("implement", "--wait", env={"PASEO_AGENT_ID": "selftest-parent.01"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        [run_dir] = self.run_dirs()
        self.assertEqual(self.lineage(run_dir), {"goal": "0001", "stage": "implement"},
                         "a headless dispatch must not read PASEO_AGENT_ID")

    def test_lineage_sidecar_keeps_fields_a_launcher_wrote(self):
        # A native adapter writes its own fields (Paseo's `parentAgentId`); the
        # dispatcher merges goal and stage without probing that adapter's environment.
        launcher = os.path.join(self.tmp, "lineage-launcher.py")
        write(launcher, "\n".join([
            "import json, os, sys",
            "from datetime import datetime",
            "name = sys.argv[sys.argv.index('--name') + 1]",
            "run_dir = os.path.join(os.environ['GDD_RUN_ROOT'], datetime.now().strftime('%Y-%m-%d'), name)",
            "os.makedirs(run_dir, exist_ok=True)",
            "state = {'name': name, 'state': 'done', 'exit': 0, 'cwd': os.getcwd(),",
            "         'started': '2024-01-01T00:00:00+00:00', 'ended': '2024-01-01T00:01:00+00:00',",
            "         'duration_s': 1.0}",
            "with open(os.path.join(run_dir, 'state.json'), 'w', encoding='utf-8') as f:",
            "    json.dump(state, f)",
            "with open(os.path.join(run_dir, 'lineage.json'), 'w', encoding='utf-8') as f:",
            "    json.dump({'parentAgentId': 'adapter-parent'}, f)",
            "print(f'started: {name}')",
            "print(f'run dir: {run_dir}')",
        ]) + "\n")
        done = self.stage("implement", "--wait", "--launcher", launcher)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        [run_dir] = self.run_dirs()
        self.assertEqual(self.lineage(run_dir), {"goal": "0001", "stage": "implement",
                                                 "parentAgentId": "adapter-parent"})

    def test_lineage_never_reads_an_orchestrator_environment(self):
        import gdd

        seen = []

        class Probe(dict):
            def get(self, key, default=None):
                seen.append(key)
                return super().get(key, default)

        root = os.path.join(self.tmp, "probe-runs")
        name = "workrepo-0001-implement"
        target = os.path.join(root, "2024-02-29", name)
        os.makedirs(target)
        with mock.patch.object(os, "environ", Probe(os.environ)):
            gdd.write_lineage_sidecar(root, name, target, "0001", "implement")
        self.assertEqual(json.loads(read(os.path.join(target, "lineage.json"))),
                         {"goal": "0001", "stage": "implement"})
        self.assertEqual([key for key in seen if key.startswith(("PASEO_", "ORCA_", "HOA_ORCA_"))], [],
                         "core must not probe an orchestrator's environment")

    def test_lineage_sidecar_outside_run_root_warns_and_still_records(self):
        outside = os.path.join(self.tmp, "outside", "workrepo-0001-implement")
        launcher = os.path.join(self.tmp, "outside-run.py")
        write(launcher, "\n".join([
            "import os",
            "import sys",
            "",
            f"run_dir = {outside!r}",
            "os.makedirs(run_dir, exist_ok=True)",
            'name = sys.argv[sys.argv.index("--name") + 1]',
            'print("started:", name)',
            'print("run dir:", run_dir)',
        ]) + "\n")
        dispatched = self.stage("implement", env={"GDD_LAUNCHER": launcher})
        self.assertEqual(dispatched.returncode, 0, dispatched.stdout + dispatched.stderr)
        self.assertIn("lineage sidecar not written", dispatched.stderr)
        self.assertEqual([(r["stage"], r["next_action"]) for r in self.ledger()],
                         [("implement", "implement")])
        self.assertEqual(self.run_dirs(), [])
        self.assertFalse(os.path.exists(os.path.join(outside, "lineage.json")))

    def test_lineage_payload_bounds_match_the_observer(self):
        import gdd

        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(gdd.lineage_payload(" 0001 ", " simplify "), {"goal": "0001", "stage": "simplify"})
            for goal in ("", "x" * 257):
                with self.assertRaises(ValueError):
                    gdd.lineage_payload(goal, "simplify")
            # 128 astral codepoints are 256 UTF-16 units: exactly the observer's bound.
            self.assertEqual(gdd.lineage_payload("\U0001F600" * 128, "simplify")["goal"], "\U0001F600" * 128)
            # 256 codepoints but 257 UTF-16 units: the observer's TypeScript .length rejects it.
            with self.assertRaises(ValueError):
                gdd.lineage_payload("x" * 255 + "\U0001F600", "simplify")

    def test_lineage_dir_must_be_the_canonical_run_dir(self):
        import gdd

        root = os.path.join(self.tmp, "runs")
        name = "workrepo-0001-implement"
        good = os.path.join(root, "2024-02-29", name)
        os.makedirs(good)
        self.assertTrue(os.path.samefile(gdd.resolve_lineage_dir(root, name, good), good))
        outside = os.path.join(self.tmp, "outside", name)
        for label, run_dir in (
            ("missing date level", os.path.join(root, name)),
            ("different run name", os.path.join(root, "2024-02-29", "other-run")),
            ("non-date level", os.path.join(root, "2024-2-9", name)),
            ("outside the root", outside),
            ("deeper than <date>/<name>", os.path.join(good, "nested")),
            ("missing directory", os.path.join(root, "2024-02-30", name)),
        ):
            with self.subTest(label=label):
                with self.assertRaises(ValueError):
                    gdd.resolve_lineage_dir(root, name, run_dir)
        self.assertFalse(os.path.exists(outside))


class WaitTests(GddCase):
    def test_external_unknown_waits_only_while_its_monitor_lives(self):
        import gdd

        run_dir = os.path.join(self.tmp, "runs", "2024-02-29", "workrepo-0001-implement")
        os.makedirs(run_dir)
        live = {"name": "stage", "execution_owner": "external", "state": "unknown",
                "pid": os.getpid(), "pid_identity": agent_run.identity(os.getpid())}
        self.assertTrue(gdd.still_running(run_dir, live))
        self.assertFalse(gdd.still_running(run_dir, {**live, "pid": 999999999}))
        self.assertTrue(gdd.still_running(run_dir, {"name": "stage", "execution_owner": "external",
                                                    "state": "running"}))
        self.assertFalse(gdd.still_running(run_dir, {"name": "stage", "state": "unknown"}))


class LastRunAttributionTests(GddCase):
    """LIVE `last_run:` is attributed by exact goal lineage, cwd and start instant."""

    def show(self, *, repo=True, env=None):
        command = [DELIVERY, "show", "--goal", "0001",
                   "--state-file", os.path.join(self.state_home, "hoa", "gdd", "ledger.tsv"),
                   "--task-root", os.path.join(self.state_home, "hoa", "gdd", "tasks"),
                   "--run-root", os.path.join(self.state_home, "hoa", "gdd", "runs")]
        if repo:
            command += ["--repo", self.repo if repo is True else repo]
        done = self.run_tool(*command, env=env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done

    def last_run_line(self, done):
        lines = [line for line in done.stdout.splitlines() if line.startswith("last_run:")]
        self.assertEqual(len(lines), 1, done.stdout)
        return lines[0]

    def attribute_run(self, name, *, date="2026-03-01", goal="0001", stage="implement",
                      started="2026-03-01T00:00:00+00:00", state="done", exit_code=0,
                      cwd=None, recorded_name=None, lineage="default", **extra):
        run_dir = os.path.join(self.state_home, "hoa", "gdd", "runs", date, name)
        payload = {"name": name if recorded_name is None else recorded_name,
                   "agent": "omp", "state": state, "exit": exit_code,
                   "cwd": self.repo if cwd is None else cwd, "started": started,
                   "ended": None, "duration_s": 60}
        payload.update(extra)
        write(os.path.join(run_dir, "state.json"), json.dumps(payload))
        if lineage == "default":
            lineage = {"goal": goal, "stage": stage}
        if lineage is not None:
            write(os.path.join(run_dir, "lineage.json"),
                  lineage if isinstance(lineage, str) else json.dumps(lineage))
        return run_dir

    def test_last_run_uses_the_exact_goal_not_a_name_substring(self):
        self.attribute_run("workrepo-0001-implement", date="2026-03-01")
        self.attribute_run("workrepo-00010-implement", date="2026-03-02", goal="00010",
                           started="2026-03-02T00:00:00+00:00")
        self.assertEqual(self.last_run_line(self.show()),
                         "last_run: workrepo-0001-implement done exit=0 dur=60")

    def test_last_run_does_not_fall_back_to_a_similar_goal(self):
        self.attribute_run("workrepo-00010-implement", goal="00010")
        self.assertEqual(self.last_run_line(self.show()),
                         "last_run: none (no attributable runs for this repo and goal)")

    def test_last_run_skips_another_worktree(self):
        other = os.path.join(self.tmp, "other-worktree")
        os.makedirs(other)
        self.attribute_run("workrepo-0001-implement", date="2026-03-01")
        self.attribute_run("workrepo-0001-review", date="2026-03-02", stage="review",
                           started="2026-03-02T00:00:00+00:00", cwd=other)
        self.assertEqual(self.last_run_line(self.show()),
                         "last_run: workrepo-0001-implement done exit=0 dur=60")

    def test_last_run_orders_by_started_instant_not_state_mtime(self):
        older = self.attribute_run("workrepo-0001-implement", date="2026-03-01",
                                   started="2026-03-01T00:00:00+00:00")
        newer = self.attribute_run("workrepo-0001-review", date="2026-03-02", stage="review",
                                   started="2026-03-02T00:00:00+00:00")
        os.utime(os.path.join(older, "state.json"), (2_000_000_000, 2_000_000_000))
        os.utime(os.path.join(newer, "state.json"), (1_000_000_000, 1_000_000_000))
        self.assertEqual(self.last_run_line(self.show()),
                         "last_run: workrepo-0001-review done exit=0 dur=60")

    def test_last_run_breaks_a_start_tie_by_date_then_name(self):
        started = "2026-03-01T00:00:00+00:00"
        self.attribute_run("workrepo-0001-implement", date="2026-03-01", started=started)
        self.attribute_run("workrepo-0001-review", date="2026-03-01", stage="review", started=started)
        self.assertEqual(self.last_run_line(self.show()),
                         "last_run: workrepo-0001-review done exit=0 dur=60")
        self.attribute_run("workrepo-0001-implement", date="2026-03-02", started=started,
                           exit_code=7)
        self.assertEqual(self.last_run_line(self.show()),
                         "last_run: workrepo-0001-implement done exit=7 dur=60")

    def test_last_run_skips_malformed_and_archived_records(self):
        self.attribute_run("workrepo-0001-implement", date="2026-03-01")
        baseline = "last_run: workrepo-0001-implement done exit=0 dur=60"
        cases = [
            ("malformed-lineage", self.attribute_run("workrepo-0001-bad-lineage",
                                                      date="2026-03-02", lineage="{")),
            ("non-object-lineage", self.attribute_run("workrepo-0001-list-lineage",
                                                       date="2026-03-02", lineage="[1]")),
            ("other-goal-lineage", self.attribute_run("workrepo-0001-other-goal",
                                                       date="2026-03-02", goal="0002")),
            ("non-agent-stage-lineage", self.attribute_run("workrepo-0001-other-stage",
                                                            date="2026-03-02", stage="merge")),
            ("missing-lineage", self.attribute_run("workrepo-0001-no-lineage",
                                                    date="2026-03-02", lineage=None)),
            ("mismatched-state-name", self.attribute_run("workrepo-0001-name-mismatch",
                                                          date="2026-03-02",
                                                          recorded_name="elsewhere")),
            ("missing-state-name", self.attribute_run("workrepo-0001-no-name",
                                                       date="2026-03-02", recorded_name="")),
            ("naive-started", self.attribute_run("workrepo-0001-naive-time",
                                                  date="2026-03-02", started="2026-03-02T00:00:00")),
            ("malformed-started", self.attribute_run("workrepo-0001-bad-time",
                                                      date="2026-03-02", started="not-a-time")),
            ("missing-started", self.attribute_run("workrepo-0001-no-time",
                                                    date="2026-03-02", started=None)),
            ("mismatched-cwd", self.attribute_run("workrepo-0001-bad-cwd", date="2026-03-02",
                                                   cwd=os.path.join(self.tmp, "elsewhere"))),
            ("archived", self.attribute_run("workrepo-0001-archive.prev-1234",
                                             date="2026-03-02")),
        ]
        malformed_state = os.path.join(self.state_home, "hoa", "gdd", "runs", "2026-03-02",
                                       "workrepo-0001-bad-state")
        write(os.path.join(malformed_state, "state.json"), "{")
        cases.append(("malformed-state", malformed_state))
        for label, run_dir in cases:
            with self.subTest(label=label):
                self.assertEqual(self.last_run_line(self.show()), baseline)
            remove_tree(run_dir)

    def test_last_run_reports_observed_state_and_maps_others_to_unknown(self):
        pid, recorded = dead_pid(self.children)
        cases = [
            ("done", "done", 0, {}),
            ("failed", "failed", 1, {}),
            ("killed", "killed", 143, {}),
            ("running", "running", None, {}),
            ("weird", "unknown", 0, {}),
            ("running-stale", "stale", None, {"pid": pid, "pid_identity": recorded}),
        ]
        for index, (label, expected, code, extra) in enumerate(cases):
            name = f"workrepo-0001-{label}"
            self.attribute_run(name, started=f"2026-03-0{index + 1}T00:00:00+00:00",
                               state="running" if label == "running-stale" else label,
                               exit_code=code, **extra)
            shown = "-" if code is None else code
            self.assertEqual(self.last_run_line(self.show()),
                             f"last_run: {name} {expected} exit={shown} dur=60")

    def test_last_run_none_and_unknown_lines(self):
        self.assertEqual(self.last_run_line(self.show()),
                         "last_run: none (no attributable runs for this repo and goal)")
        missing = os.path.join(self.tmp, "missing-repo")
        self.assertEqual(self.last_run_line(self.show(repo=missing)),
                         "last_run: unknown (repo path unavailable)")
        self.assertEqual(self.last_run_line(self.show(repo=False)),
                         "last_run: unknown (repo path unavailable)")

    def test_last_run_line_reaches_status_and_state_md(self):
        setup = self.run_tool(GDD, "setup", "--repo", self.repo, "--goal", "0001")
        self.assertEqual(setup.returncode, 0, setup.stderr)
        self.attribute_run("workrepo-0001-implement", date="2026-03-01")
        line = self.last_run_line(self.show())
        self.assertEqual(line, "last_run: workrepo-0001-implement done exit=0 dur=60")
        state_md = os.path.join(self.state_home, "hoa", "gdd", "tasks",
                                datetime.now().strftime("%Y-%m-%d"), "workrepo-0001", "state.md")
        self.assertIn(line, read(state_md).splitlines())
        status = self.run_tool(GDD, "status", "--repo", self.repo, "--goal", "0001")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn(line, status.stdout.splitlines())


class CycleBudgetTests(GddCase):
    def cycle_budget_problems(self, raw=None, *, force=False, stage="implement", active_seconds=None):
        return gdd_stage.dispatch_problems(
            stage, "docs/goals/0001-first.md", "ready", [], self.base, self.head, False,
            force=force, cycle_budget_raw=raw, cycle_budget=gdd_stage.parse_cycle_budget(raw),
            active_cycle_seconds=active_seconds,
        )

    def assert_hard_dispatch_refusal(self, result):
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("dispatch refused", result.stderr)
        self.assertIn("cannot be bypassed with --force", result.stderr)
        self.assertNotIn("use --force to override", result.stderr)

    def test_cycle_budget_duration_and_rationale_grammar(self):
        for raw, hours, rationale in (
            ("2-4h (max 24h full cycle)", 4, None),
            ("8-16h (justified: atomic migration)", 16, "atomic migration"),
            ("16h (justified: 跨模块原子迁移; max 24h full cycle)", 16, "跨模块原子迁移"),
            ("16h (justified: atomic schema migration, cannot split)", 16, "atomic schema migration, cannot split"),
            ("1d", 24, None),
            ("1d 8h", 32, None),
            ("1d8h", 32, None),
            ("24h 30m", 24.5, None),
            ("24h30m", 24.5, None),
            ("12h - 1d 4h", 28, None),
            ("90m", 1.5, None),
            ("1.5d", 36, None),
            (" 25 TO 30H ", 30, None),
        ):
            with self.subTest(raw=raw):
                budget = gdd_stage.parse_cycle_budget(raw)
                self.assertIsNotNone(budget)
                self.assertEqual(budget.hours, hours)
                self.assertEqual(budget.justification, rationale)
                self.assertEqual(gdd_stage.parse_cycle_budget_hours(raw), hours)

    def test_cycle_budget_malformed_values_are_hard_refusals(self):
        for raw in (
            "", "unbounded", "(36h)", "4h + 24h", "4h + (24h review/CI budget)",
            "4h + (18h–22h review/CI budget) (justified: atomic migration)",
            "6h + (20h because integration)", "10-4h", "0h", "2h 2h", "30m 2h", "4h (20h extra)",
            "4h trailing junk", "4h * 2", "4h / 2", "4h (max 24h full cycle",
            "16h (justified: atomic migration (schema))", "1h 1d", "1d 1d",
            "4h (max 25h full cycle)", "16h (justified: atomic migration, max 25h full cycle)",
            "16h (unjustified)",
        ):
            with self.subTest(raw=raw):
                self.assertIsNone(gdd_stage.parse_cycle_budget(raw))
                self.assertIsNone(gdd_stage.parse_cycle_budget_hours(raw))
                for force in (False, True):
                    with self.subTest(force=force):
                        problems = self.cycle_budget_problems(raw, force=force)
                        self.assertEqual(len(problems), 1, problems)
                        self.assertIsInstance(problems[0], gdd_stage.HardDispatchProblem)

    def test_cycle_budget_header_aliases_and_line_limit(self):
        path = os.path.join(self.tmp, "goal.md")
        prefix = "# Goal 0001\n" + "\n" * 13
        for header, raw, hours in (
            ("*Cycle Budget*: 36h", "36h", 36.0),
            ("***Cycle Budget***: 36h", "36h", 36.0),
            ("*Cycle Budget:* 36h", "36h", 36.0),
            ("***Cycle Budget:*** 36h", "36h", 36.0),
            ("*Cycle Budget: 36h*", "36h", 36.0),
            ("***Cycle Budget: 36h***", "36h", 36.0),
            ("**Cycle Budget:** 2h", "2h", 2),
            ("**Cycle Budget: ** 4h", "4h", 4.0),
            ("**Cycle Budget: ** **4h**", "4h", 4.0),
            ("**Cycle Budget:** **2h**", "2h", 2),
            ("**Cycle Budget: 2h**", "2h", 2),
            ("**Cycle Budget: **2h**", "2h", 2),
            ("- **Cycle Budget**: **2h**", "2h", 2),
            ("* Cycle Budget: *2h*", "2h", 2),
            ("*Cycle Budget:* ***2h***", "2h", 2),
            ("Cycle Budget: 2h*", "2h*", None),
            ("Cycle Budget: *2h**", "*2h**", None),
            ("Cycle Budget: ****2h****", "****2h****", None),
            ("## Estimated_Cycle: 3h", "3h", 3),
            ("Full-Cycle: 4h", "4h", 4),
            ("Cycle Budget: \n2h", "", None),
            ("\nCycle Budget: 2h", None, None),
        ):
            with self.subTest(header=header):
                write(path, prefix + header + "\n")
                actual_raw, budget = gdd_stage.goal_cycle_budget_spec(path)
                self.assertEqual(actual_raw, raw)
                self.assertEqual(None if budget is None else budget.hours, hours)
                self.assertEqual(gdd_stage.goal_cycle_budget_hours(path), hours)
                if hours == 36.0:
                    problems = gdd_stage.dispatch_problems(
                        "implement", path, "ready", [], self.base, self.head, False,
                        force=True, cycle_budget_raw=actual_raw, cycle_budget=budget,
                    )
                    self.assertEqual(len(problems), 1, problems)
                    self.assertIsInstance(problems[0], gdd_stage.HardDispatchProblem)

    def test_cycle_budget_legacy_hours_keeps_hard_cap_without_justification_advisory(self):
        args = ("implement", "docs/goals/0001.md", "ready", [], "a", "b", False)
        self.assertEqual(gdd_stage.dispatch_problems(*args, cycle_budget_hours=12.0), [])

        hard = gdd_stage.dispatch_problems(*args, cycle_budget_hours=25.0, force=True)
        self.assertEqual(len(hard), 1, hard)
        self.assertIsInstance(hard[0], gdd_stage.HardDispatchProblem)
        self.assertIn("exceeds 24h max", hard[0])

        advisory = gdd_stage.dispatch_problems(*args, cycle_budget=gdd_stage.parse_cycle_budget("12h"))
        self.assertEqual(len(advisory), 1, advisory)
        self.assertNotIsInstance(advisory[0], gdd_stage.HardDispatchProblem)
        self.assertIn("justification", advisory[0])

    def test_cycle_budget_rationale_advisory_and_inclusive_limits(self):
        for raw in (
            "8h", "24h", "16h", "16h (max 24h full cycle)", "16h (reason: none)",
            "16h (reason: none, max 24h full cycle)", "16h (justified: <tbd>)",
        ):
            with self.subTest(raw=raw):
                problems = self.cycle_budget_problems(raw)
                self.assertEqual(len(problems), 1, problems)
                self.assertNotIsInstance(problems[0], gdd_stage.HardDispatchProblem)
                self.assertEqual(self.cycle_budget_problems(raw, force=True), [])

        for raw in (
            None, "7.99h", "8h (justified: atomic migration)", "24h (justified: atomic schema migration)",
            "16h (justified: atomic schema migration)",
            "16h (justified: 跨模块原子迁移; max 24h full cycle)",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(self.cycle_budget_problems(raw), [])

    def test_cycle_budget_cli_hard_refusals_and_ready_dispatch(self):
        oversized = {"0091": ("36h", 36), "0092": ("1d8h", 32), "0093": ("24h30m", 24.5)}
        malformed = {"0094": "\n2h", "0095": "4h + (24h review/CI budget)"}
        contracts = {goal: ("ready", raw) for goal, (raw, _) in oversized.items()}
        contracts.update({goal: ("ready", raw) for goal, raw in malformed.items()})
        contracts.update({
            "0096": ("provisional — revalidate before activation", "2-4h"),
            "0097": ("ready", "2-4h (max 24h full cycle)"),
        })
        for goal, (status, raw) in contracts.items():
            path = os.path.join(self.repo, "docs", "goals", f"{goal}-budget.md")
            write(path, f"# Goal {goal}\nStatus: {status}\nCycle Budget: {raw}\n")
        self.commit("add cycle budget contracts")

        def dispatch(goal, *args):
            return self.run_tool(GDD, "stage", "--repo", self.repo, "--goal", goal, "--stage", "implement",
                                 "--dry-run", *args)

        for goal in (*oversized, *malformed):
            for flags in ((), ("--force",)):
                with self.subTest(goal=goal, flags=flags):
                    refused = dispatch(goal, *flags)
                    self.assert_hard_dispatch_refusal(refused)
                    if goal in oversized:
                        _, hours = oversized[goal]
                        self.assertIn(f"predicts {hours:g}h full cycle", refused.stderr)
                        self.assertIn("exceeds 24h max", refused.stderr)
                    else:
                        self.assertIn("unparseable Cycle Budget", refused.stderr)
                        self.assertNotIn("24h cap", refused.stderr)

        refused = dispatch("0096")
        self.assertEqual(refused.returncode, 3, refused.stderr)
        self.assertIn("provisional", refused.stderr)
        ready_goal = dispatch("0097")
        self.assertEqual(ready_goal.returncode, 0, ready_goal.stderr)

    def test_cycle_budget_active_elapsed_limit_applies_at_24h_for_all_delivery_stages(self):
        limit = 24 * 3600
        for stage in ("implement", "verify", "simplify", "apply", "review", "fix"):
            for force in (False, True):
                with self.subTest(stage=stage, force=force):
                    self.assertEqual(self.cycle_budget_problems(stage=stage, force=force, active_seconds=limit - 1), [])
                    problems = self.cycle_budget_problems(stage=stage, force=force, active_seconds=limit)
                    self.assertEqual(len(problems), 1, problems)
                    self.assertIsInstance(problems[0], gdd_stage.HardDispatchProblem)

    def test_dispatch_separates_active_elapsed_from_external_wait(self):
        ledger = os.path.join(self.state_home, "hoa", "gdd", "ledger.tsv")
        now = datetime.now(timezone.utc)
        repo_key = os.path.basename(self.repo)

        def started_row(repo, goal, age, note):
            ts = (now - timedelta(hours=age)).isoformat()
            return (f"{ts}\t{repo}\t{goal}\timplement\t{self.base}\t{self.head}"
                    f"\t-\t-\t-\t-\t-\timplement\t{note}\n")

        header = "ts\trepo\tgoal\tstage\tbase_sha\thead_sha\tpr\tgates\trounds_simplify\trounds_review\tfindings\tnext_action\tnote\n"
        unrelated = started_row("other-repo", "0001", 50, "other repo") + started_row(repo_key, "0002", 50, "other goal")
        write(ledger, header + unrelated + started_row(repo_key, "0001", 26, "started"))
        default = self.stage("implement", "--dry-run")
        self.assertEqual(default.returncode, 0, default.stderr)

        timing = {"GDD_CYCLE_TIMING": "1"}
        for stage, flags in (("implement", ()), ("implement", ("--force",)), ("verify", ("--force",))):
            with self.subTest(stage=stage, flags=flags):
                refused = self.stage(stage, "--dry-run", *flags, env=timing)
                self.assert_hard_dispatch_refusal(refused)
                self.assertIn("OVER_24H_REPLAN", refused.stderr)

        cfg_file = os.path.join(self.env["XDG_CONFIG_HOME"], "hoa", "skills.toml")
        write(cfg_file, "[gdd]\ncycle_timing = true\n")
        self.assert_hard_dispatch_refusal(self.stage("implement", "--dry-run"))
        opted_out = self.stage("implement", "--dry-run", env={"GDD_CYCLE_TIMING": "off"})
        self.assertEqual(opted_out.returncode, 0, opted_out.stderr)

        write(ledger, header + unrelated + started_row(repo_key, "0001", 26, "started external_wait=4h"))
        corrected = self.stage("implement", "--dry-run", env=timing)
        self.assertEqual(corrected.returncode, 0, corrected.stderr)
        mechanical = self.stage("verify", "--dry-run", env=timing)
        self.assertEqual(mechanical.returncode, 2, mechanical.stderr)
        self.assertIn("mechanical", mechanical.stderr)

    def test_worktree_upgrade_preserves_active_time_rounds_tokens_and_run_plan(self):
        home = os.path.join(self.tmp, "home")
        os.makedirs(home)
        self.env.update(HOME=home, USERPROFILE=home)
        goal = "0099"
        write(os.path.join(self.repo, "docs", "goals", f"{goal}-handoff.md"),
              f"# Goal {goal}\nStatus: ready\nCycle Budget: 4h\n")
        self.commit("add handoff goal")
        worktree = os.path.join(self.tmp, "handoff-wt")
        git(self.repo, self.env, "worktree", "add", "--detach", worktree)

        state = os.path.join(self.state_home, "hoa", "gdd")
        plan_path = os.path.join(state, "tasks", f"handoff-wt-{goal}", "run-plan.json")
        write(plan_path, json.dumps({"budgets": {"rounds": {"implement": 1}, "token_cap": 44}}))
        now = datetime.now(timezone.utc)
        rows = ["ts\trepo\tgoal\tstage\tbase_sha\thead_sha\tpr\tgates\trounds_simplify\trounds_review\tfindings\tnext_action\tnote"]
        rows.append(f"{(now - timedelta(hours=50)).isoformat()}\tother-repo\t{goal}\timplement"
                    "\t-\t-\t-\t-\t-\t-\t-\treview\texternal_wait=50h")
        for attempt, age, tokens in ((1, 26, 18), (2, 1, 26)):
            name = f"handoff-wt-{goal}-implement-a{attempt}"
            self.craft_run(name, state="done", exit=0, cwd=worktree, usage={"total_tokens": tokens})
            rows.append(f"{(now - timedelta(hours=age)).isoformat()}\thandoff-wt\t{goal}\timplement"
                        f"\t-\t-\t-\t-\t-\t-\t-\treview\trun={name}")
        write(os.path.join(state, "ledger.tsv"), "\n".join(rows) + "\n")

        def gdd(command, *flags, **settings):
            return self.run_tool(GDD, command, "--repo", worktree, "--goal", goal, *flags, env=settings)

        timed = gdd("stage", "--stage", "implement", "--dry-run", "--force", GDD_CYCLE_TIMING="1")
        self.assert_hard_dispatch_refusal(timed)
        self.assertIn("OVER_24H_REPLAN", timed.stderr)

        shown = gdd("status", "--cycle-timing")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        for expected in ("OVER_24H_REPLAN", f"plan: {os.path.realpath(plan_path)}",
                         "implement: rounds=2/1 tokens=44 unknown=0"):
            self.assertIn(expected, shown.stdout)
        self.assertNotIn("external_wait=50h", shown.stdout)

        capped = gdd("stage", "--stage", "implement", "--dry-run")
        self.assertEqual(capped.returncode, 3, capped.stderr)
        self.assertIn("already run 2x for this goal (cap 1)", capped.stderr)
        token_capped = gdd("stage", "--stage", "review", "--dry-run")
        self.assertEqual(token_capped.returncode, 3, token_capped.stderr)
        self.assertIn("token cap 44 reached (44 used, 0 unknown)", token_capped.stderr)

        rows.append(f"{now.isoformat()}\tworkrepo\t{goal}\tcommit"
                    "\t-\t-\t-\t-\t-\t-\t-\t-\texternal_wait=1h")
        write(os.path.join(state, "ledger.tsv"), "\n".join(rows) + "\n")
        inferred = self.run_tool(DELIVERY, "show", "--goal", goal, "--cycle-timing",
                                 env={"GDD_REPO_ROOT": self.tmp})
        self.assertEqual(inferred.returncode, 0, inferred.stderr)
        timing = next(line for line in inferred.stdout.splitlines() if line.startswith("cycle_timing:"))
        self.assertIn("external_wait=1.00h", timing)
        self.assertIn("OVER_24H_REPLAN", timing)

    def test_worktree_run_plan_refuses_ambiguous_legacy_only_lookup(self):
        home = os.path.join(self.tmp, "home")
        os.makedirs(home)
        self.env.update(HOME=home, USERPROFILE=home)
        task_root = os.path.join(self.state_home, "hoa", "gdd", "tasks")
        for name, cap in (("handoff-a", 2), ("handoff-b", 3)):
            worktree = os.path.join(self.tmp, name)
            git(self.repo, self.env, "worktree", "add", "--detach", worktree)
            write(os.path.join(task_root, f"{name}-0001", "run-plan.json"),
                  json.dumps({"budgets": {"rounds": {"implement": cap}}}))

        refused = self.stage("implement", "--dry-run")
        self.assertNotEqual(refused.returncode, 0, refused.stdout)
        self.assertIn("ambiguous legacy run plans", refused.stderr)

        canonical = os.path.join(task_root, "workrepo-0001", "run-plan.json")
        write(canonical, json.dumps({"budgets": {"rounds": {"implement": 4}}}))
        shown = self.run_tool(GDD, "status", "--repo", self.repo, "--goal", "0001")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertIn(f"plan: {os.path.realpath(canonical)}", shown.stdout)
        self.assertIn("implement: rounds=0/4", shown.stdout)

    def test_delivery_state_separates_active_elapsed_from_external_wait(self):
        ledger = os.path.join(self.state_home, "hoa", "gdd", "ledger.tsv")
        os.makedirs(os.path.dirname(ledger), exist_ok=True)
        repo_key = os.path.basename(self.repo)
        # Finished goal stops the clock at `done` (does not drift with current wall time).
        with open(ledger, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("ts\trepo\tgoal\tstage\tbase_sha\thead_sha\tpr\tgates\trounds_simplify\trounds_review\tfindings\tnext_action\tnote\n")
            handle.write(f"2026-12-20T00:00:00+00:00\t{repo_key}\t0091\timplement\t-\t-\t-\t-\t-\t-\t-\treview\tstart\n")
            handle.write(f"2026-12-21T04:00:00+00:00\t{repo_key}\t0091\tdone\t-\t-\t-\t-\t-\t-\t-\tdone\twaiting external_wait=25h\n")
        # Default output has zero cycle_timing noise (strictly opt-in).
        default_shown = self.run_tool(DELIVERY, "show", "--repo", self.repo, "--goal", "0091", "--state-file", ledger)
        self.assertEqual(default_shown.returncode, 0, default_shown.stderr)
        self.assertNotIn("cycle_timing:", default_shown.stdout)

        shown = self.run_tool(DELIVERY, "show", "--repo", self.repo, "--goal", "0091", "--state-file", ledger, "--cycle-timing")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertIn("cycle_timing: active=3.00h external_wait=25.00h wall=28.00h", shown.stdout)
        self.assertNotIn("OVER_24H_REPLAN", shown.stdout)

        # Ongoing goal with a single old dispatch row advances to live current time and flags OVER_24H_REPLAN.
        old_start = (datetime.now(timezone.utc) - timedelta(hours=26)).isoformat()
        with open(ledger, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"{old_start}\t{repo_key}\t0092\timplement\t-\t-\t-\t-\t-\t-\t-\timplement\tin-flight\n")
        shown2 = self.run_tool(DELIVERY, "show", "--repo", self.repo, "--goal", "0092", "--state-file", ledger, "--cycle-timing")
        self.assertEqual(shown2.returncode, 0, shown2.stderr)
        self.assertIn("OVER_24H_REPLAN", shown2.stdout)

        # Without --repo, cycle timing scopes strictly to the resolved repo (never mixes another repo's timestamps).
        with open(ledger, "a", encoding="utf-8", newline="\n") as handle:
            handle.write("2026-12-10T00:00:00+00:00\tother-repo\t0093\timplement\t-\t-\t-\t-\t-\t-\t-\treview\trun=other-repo-0093-implement-a1\n")
            handle.write("2026-12-10T01:00:00+00:00\tother-repo\t0093\tdone\t-\t-\t-\t-\t-\t-\t-\tdone\tfinished\n")
            handle.write(f"2026-12-09T00:00:00+00:00\t{repo_key}\t0093\tsetup\t-\t-\t-\t-\t-\t-\t-\t-\tplan=pre-created\n")
            handle.write(f"2026-12-12T00:00:00+00:00\t{repo_key}\t0093\timplement\t-\t-\t-\t-\t-\t-\t-\treview\tstart\n")
            handle.write(f"2026-12-12T01:00:00+00:00\t{repo_key}\t0093\tdone\t-\t-\t-\t-\t-\t-\t-\tdone\tfinished\n")
        scoped = self.run_tool(DELIVERY, "show", "--goal", "0093", "--state-file", ledger, "--cycle-timing")
        self.assertEqual(scoped.returncode, 0, scoped.stderr)
        self.assertIn("cycle_timing: active=1.00h external_wait=0s wall=1.00h", scoped.stdout)
        self.assertNotIn("OVER_24H_REPLAN", scoped.stdout)

        # Setup-only history reports 0s (delivery has not started).
        with open(ledger, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"2026-12-01T00:00:00+00:00\t{repo_key}\t0094\tsetup\t-\t-\t-\t-\t-\t-\t-\t-\tplan=only\n")
        setup_only = self.run_tool(DELIVERY, "show", "--repo", self.repo, "--goal", "0094", "--state-file", ledger, "--cycle-timing")
        self.assertEqual(setup_only.returncode, 0, setup_only.stderr)
        self.assertIn("cycle_timing: active=0s external_wait=0s wall=0s", setup_only.stdout)
        self.assertNotIn("OVER_24H_REPLAN", setup_only.stdout)

        # Post-done bookkeeping (`commit` recorded after `done` — even same-second with
        # `external_wait=...`, later timestamp, or clock-skewed earlier timestamp) MUST NOT
        # alter completed cycle start, end, or active duration.
        with open(ledger, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"2026-12-20T12:00:00+00:00\t{repo_key}\t0095\timplement\t-\t-\t-\t-\t-\t-\t-\treview\tstart\n")
            handle.write(f"2026-12-21T13:00:00+00:00\t{repo_key}\t0095\tdone\t-\t-\t-\t-\t-\t-\t-\tdone\tfinished\n")
            handle.write(f"2026-12-21T13:00:00+00:00\t{repo_key}\t0095\tcommit\t-\t-\t-\t-\t-\t-\t-\t-\tsame-sec external_wait=2h\n")
            handle.write(f"2026-12-20T10:00:00+00:00\t{repo_key}\t0095\tcommit\t-\t-\t-\t-\t-\t-\t-\t-\tearlier-skew-record\n")
            handle.write(f"2026-12-22T10:00:00+00:00\t{repo_key}\t0095\tcommit\t-\t-\t-\t-\t-\t-\t-\t-\tlate-record external_wait=3h\n")
        late_book = self.run_tool(DELIVERY, "show", "--repo", self.repo, "--goal", "0095", "--state-file", ledger, "--cycle-timing")
        self.assertEqual(late_book.returncode, 0, late_book.stderr)
        self.assertIn("cycle_timing: active=25.00h external_wait=0s wall=25.00h OVER_24H_REPLAN", late_book.stdout)

        # A corrected terminal row sets LATEST and the end, even with an earlier timestamp.
        with open(ledger, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"2026-12-20T00:00:00+00:00\t{repo_key}\t0096\timplement\t-\t-\t-\t-\t-\t-\t-\treview\tstart\n")
            handle.write(f"2026-12-21T01:00:00+00:00\t{repo_key}\t0096\tdone\t-\t-\t-\t-\t-\t-\t-\tdone\tfinished\n")
            handle.write(f"2026-12-20T23:00:00+00:00\t{repo_key}\t0096\tdone\t-\t-\t-\t-\t-\t-\t-\tdone\tcorrected\n")
        corrected = self.run_tool(DELIVERY, "show", "--repo", self.repo, "--goal", "0096", "--state-file", ledger, "--cycle-timing")
        self.assertEqual(corrected.returncode, 0, corrected.stderr)
        self.assertIn("cycle_timing: active=23.00h external_wait=0s wall=23.00h", corrected.stdout)
        self.assertNotIn("OVER_24H_REPLAN", corrected.stdout)

        # If the last completion has no valid clock reading, use the latest valid delivery timestamp.
        with open(ledger, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"2026-12-21T02:00:00+00:00\t{repo_key}\t0096\tverify\t-\t-\t-\t-\t-\t-\t-\treview\tverified\n")
            handle.write(f"-\t{repo_key}\t0096\tdone\t-\t-\t-\t-\t-\t-\t-\tdone\tfinished\n")
        fallback = self.run_tool(DELIVERY, "show", "--repo", self.repo, "--goal", "0096", "--state-file", ledger, "--cycle-timing")
        self.assertEqual(fallback.returncode, 0, fallback.stderr)
        self.assertIn("cycle_timing: active=26.00h external_wait=0s wall=26.00h OVER_24H_REPLAN", fallback.stdout)

        # Operator config (`${XDG_CONFIG_HOME}/hoa/skills.toml`) enables cycle timing through gdd.py status,
        # while repo-level `.hoa/skills.toml` MUST fail closed on operator-only `cycle_timing`.
        cfg_dir = os.path.join(self.env["XDG_CONFIG_HOME"], "hoa")
        os.makedirs(cfg_dir, exist_ok=True)
        cfg_file = os.path.join(cfg_dir, "skills.toml")
        git(self.repo, self.env, "update-ref", "refs/remotes/origin/comparison", self.head)
        write(cfg_file, '[gdd]\ncycle_timing = true\nbase_branch = "comparison"\n')
        try:
            via_status = self.run_tool(GDD, "status", "--repo", self.repo, "--goal", "0095")
            self.assertEqual(via_status.returncode, 0, via_status.stderr)
            self.assertIn("cycle_timing: active=25.00h external_wait=0s wall=25.00h OVER_24H_REPLAN", via_status.stdout)
            self.assertIn("ahead_of_origin_main: 0", via_status.stdout)

            for setting, enabled in (("true", True), ("false", False)):
                with self.subTest(cycle_timing=setting):
                    write(cfg_file, f"[gdd]\ncycle_timing = {setting}\n")
                    via_show = self.run_tool(
                        DELIVERY, "show", "--repo", self.repo, "--goal", "0095", "--state-file", ledger,
                    )
                    self.assertEqual(via_show.returncode, 0, via_show.stderr)
                    self.assertEqual("cycle_timing:" in via_show.stdout, enabled)
        finally:
            os.remove(cfg_file)

        repo_hoa_cfg = os.path.join(self.repo, ".hoa", "skills.toml")
        write(repo_hoa_cfg, "[gdd]\ncycle_timing = true\n")
        try:
            repo_rejected = self.run_tool(DELIVERY, "show", "--repo", self.repo, "--goal", "0095", "--state-file", ledger)
            self.assertNotEqual(repo_rejected.returncode, 0)
            self.assertIn("key 'cycle_timing'", repo_rejected.stderr)
            status_rejected = self.run_tool(GDD, "status", "--repo", self.repo, "--goal", "0095")
            self.assertNotEqual(status_rejected.returncode, 0)
            self.assertIn("key 'cycle_timing'", status_rejected.stderr)

            other_root = os.path.join(self.tmp, "other-repos")
            other_repo = os.path.join(other_root, "other-repo")
            os.makedirs(other_repo, exist_ok=True)
            with open(ledger, "a", encoding="utf-8", newline="\n") as handle:
                handle.write("2026-12-10T01:00:00+00:00\tother-repo\t0097\tdone\t-\t-\t-\t-\t-\t-\t-\tdone\tfinished\n")

            # Without `--repo`, viewing another repo's goal from a cwd with forbidden repo config
            # MUST NOT fail due to the unrelated cwd repository.
            other_ok = self.run_tool(
                DELIVERY, "show", "--goal", "0097", "--state-file", ledger,
                cwd=self.repo, env={"GDD_REPO_ROOT": other_root},
            )
            self.assertEqual(other_ok.returncode, 0, other_ok.stderr)

            inferred_rejected = self.run_tool(
                DELIVERY, "show", "--goal", "0095", "--state-file", ledger,
                cwd=other_repo, env={"GDD_REPO_ROOT": self.tmp},
            )
            self.assertNotEqual(inferred_rejected.returncode, 0)
            self.assertIn("key 'cycle_timing'", inferred_rejected.stderr)

            # Bare `--repo other-repo` resolved via GDD_REPO_ROOT from an unrelated cwd repo with
            # forbidden repo config MUST inspect other-repo (not cwd).
            bare_ok = self.run_tool(
                DELIVERY, "show", "--repo", "other-repo", "--goal", "0093", "--state-file", ledger,
                env={"GDD_REPO_ROOT": other_root}, cwd=self.repo,
            )
            self.assertEqual(bare_ok.returncode, 0, bare_ok.stderr)

            # Status must keep the same scope when it loads the plan and accounts for its runs.
            write(os.path.join(self.state_home, "hoa", "gdd", "tasks", "other-repo-0093", "run-plan.json"),
                  '{"budgets": {"token_cap": 1000}}\n')
            self.craft_run("other-repo-0093-implement-a1", cwd=other_repo, state="done", exit=0,
                           usage={"total_tokens": 42})
            for selector in (other_repo, "other-repo"):
                with self.subTest(repo=selector):
                    status_ok = self.run_tool(
                        GDD, "status", "--repo", selector, "--goal", "0093",
                        cwd=self.repo, env={"GDD_REPO_ROOT": other_root},
                    )
                    self.assertEqual(status_ok.returncode, 0, status_ok.stderr)
                    self.assertIn("tokens: 42 used, 0 unknown (cap 1000)", status_ok.stdout)
        finally:
            os.remove(repo_hoa_cfg)


if __name__ == "__main__":
    unittest.main()
