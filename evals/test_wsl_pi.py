import base64
import json
import os
import subprocess
from argparse import Namespace
from pathlib import PurePosixPath

import pytest

from evals import run_necessity_eval as runner
from evals import wsl_pi


@pytest.mark.parametrize("arm", ["none", "terse", "skill"])
def test_trial_transfers_only_fixture_treatment_events_and_rubric_files(tmp_path, arm):
    root = tmp_path / "trial"
    work = root / "work"
    work.mkdir(parents=True)
    (work / "fixture.txt").write_bytes(b"fixture\x00")
    (work / "deleted.txt").write_text("stale", encoding="utf-8")
    agent = root / "home/.pi/agent"
    skills = agent / "skills"
    skills.mkdir(parents=True)
    (agent / "auth.json").write_text("must not travel", encoding="utf-8")
    if arm == "skill":
        (skills / "test").mkdir()
        (skills / "test/SKILL.md").write_bytes(b"instructions")
    event = '{"type":"message_end"}\n'

    def process(command, **kwargs):
        assert command == [
            "C:/Windows/System32/wsl.exe", "--distribution", "Test Ubuntu", "--user", "root",
            "--cd", "/", "--exec", "/usr/bin/unshare", "--mount", "--propagation", "private", "--",
            "/usr/bin/python3", "-I", "/opt/hoa-pi-sandbox/wsl_pi.py", "--trial",
        ]
        assert kwargs["cwd"] == tmp_path
        assert kwargs["timeout"] == 53
        wire = json.loads(kwargs["input"])
        assert (wire["args"], wire["prompt"], wire["timeout"]) == (["--offline"], "prompt", 23)
        assert wire["outputs"] == ["deleted.txt", "nested/report.txt"]
        assert wire["generation"] == "generation-1"
        expected = {"work/deleted.txt": b"stale", "work/fixture.txt": b"fixture\x00"}
        if arm == "skill":
            expected["home/.pi/agent/skills/test/SKILL.md"] = b"instructions"
        assert {k: base64.b64decode(v) for k, v in wire["files"].items()} == expected
        result = {"events": event, "exit": 0, "timed_out": False, "outputs": {"nested/report.txt": "cmVwb3J0"}}
        return subprocess.CompletedProcess(command, 0, json.dumps(result))

    sandbox = wsl_pi.WslPi(process, "C:/Windows/System32/wsl.exe", "Test Ubuntu", tmp_path,
                           generation="generation-1")
    proc = sandbox.run(root, [wsl_pi.PI, "--offline"], "prompt", {"deleted.txt", "nested/report.txt"}, 23)
    assert proc.stdout == event and proc.returncode == 0
    assert (work / "nested/report.txt").read_bytes() == b"report"
    assert not (work / "deleted.txt").exists()


def test_provisioning_digest_binds_the_checked_configuration():
    config = {"files": {}, "env": {}, "model": "example-provider/example-model", "secrets": ["private-key"]}
    digest = wsl_pi.provisioning(config)
    assert digest == wsl_pi.provisioning(dict(reversed(list(config.items()))))
    assert digest != wsl_pi.provisioning({**config, "model": "example-provider/other-model"})
    assert digest != wsl_pi.provisioning({**config, "secrets": ["rotated-key"]})


def test_trial_requires_a_provisioning_generation(tmp_path):
    sandbox = wsl_pi.WslPi(lambda *_args, **_kwargs: pytest.fail("launched an unchecked trial"),
                           "wsl.exe", "Ubuntu", tmp_path)
    with pytest.raises(OSError, match="not preflighted"):
        sandbox.run(tmp_path, [wsl_pi.PI], "prompt", set(), 10)


def test_boundary_failure_prevents_all_trials(monkeypatch, tmp_path):
    calls = []
    payloads = []

    def process(command, **_kwargs):
        calls.append(command[-1])
        payloads.append(json.loads(_kwargs["input"]))
        return subprocess.CompletedProcess(command, 78, "", "must not echo private diagnostics")

    monkeypatch.setattr(runner, "run_process", process)
    monkeypatch.setattr(runner, "pi_provider", lambda *_args: ({}, (), ()))
    monkeypatch.setattr(runner, "trial", lambda *_args: pytest.fail("launched a trial after a boundary failure"))
    args = Namespace(task=runner.EVALS / "tasks/set-b/ghc-search.json", runtime="pi", mode="natural",
                     pi_provider="example-provider", model="example-provider/example-model",
                     thresholds=runner.EVALS / "necessity-thresholds.json", results=tmp_path,
                     wsl_pi=wsl_pi.WslPi(process, "wsl.exe", "Ubuntu", tmp_path))
    with pytest.raises(OSError, match=wsl_pi.BOUNDARY):
        runner.run_eval(args)
    assert calls == ["--check"]
    assert payloads == [{"secrets": [], "model": "example-provider/example-model"}]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("operation", ["--check", "--trial"])
def test_boundary_failure_prevents_pi_launch(monkeypatch, operation):
    def fail(_uid):
        raise PermissionError(wsl_pi.BOUNDARY)

    monkeypatch.setattr(wsl_pi, "boundary", fail)
    monkeypatch.setattr(subprocess, "check_output", lambda *_a, **_kw: pytest.fail("started Pi"))
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: pytest.fail("started Pi"))
    with pytest.raises(PermissionError, match=wsl_pi.BOUNDARY):
        wsl_pi.inside(operation, 1001)


def test_linux_trace_paths_classify_installed_and_external_reads():
    work = PurePosixPath("/trial/work")
    installed = PurePosixPath("/trial/home/.pi/agent/skills/ghc-search/SKILL.md")
    for path, expected in {
        "~/.pi/agent/skills/ghc-search/SKILL.md": "installed-copy-read",
        "/mnt/d/work/hoa/skills/research-writing/ghc-search/SKILL.md": "host-skill-read",
        "C:/Users/operator/.agents/skills/ghc-search/SKILL.md": "host-skill-read",
        "/trial/work/fixture.md": None,
    }.items():
        real, literal = runner.trace_path(path, work)
        assert runner.skill_read(real, literal, work, installed) == expected


@pytest.mark.skipif(os.name == "nt", reason="artifact read runs inside Linux")
def test_artifact_copy_never_follows_links_or_reads_special_files(monkeypatch, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(wsl_pi, "TRIAL", tmp_path)
    (work / "regular.txt").write_bytes(b"safe")
    (work / "link.txt").symlink_to(work / "regular.txt")
    (work / "dirlink").symlink_to(work, target_is_directory=True)
    os.mkfifo(work / "pipe")
    (work / "oversize.txt").write_bytes(b"x" * 65537)
    assert base64.b64decode(wsl_pi.copy_artifact("regular.txt")) == b"safe"
    for path in ("link.txt", "dirlink/regular.txt", "pipe", "oversize.txt", "../regular.txt"):
        assert wsl_pi.copy_artifact(path) is None


def test_probe_drives_discovers_env_and_accepts_stdin_forwarded_mapping(monkeypatch):
    monkeypatch.delenv("HOA_WSL_PROBE_DRIVES", raising=False)
    monkeypatch.setenv("HOA_WSL_PROBE_FILE", "/mnt/d/example/repo/README.md")
    drives = wsl_pi.probe_drives()
    assert drives["/mnt/c"] == "/mnt/c/Windows/win.ini"
    assert drives["/mnt/d"] == "/mnt/d/example/repo/README.md"

    # Simulate isolated bwrap --clearenv environment where __file__ is /supervisor.py
    # and probe drives arrive strictly via stdin JSON rather than process env or argv.
    monkeypatch.delenv("HOA_WSL_PROBE_FILE", raising=False)
    monkeypatch.setattr(wsl_pi, "__file__", "/supervisor.py")
    isolated_drives = wsl_pi.probe_drives(extra_files=drives)
    assert isolated_drives["/mnt/c"] == "/mnt/c/Windows/win.ini"
    assert isolated_drives["/mnt/d"] == "/mnt/d/example/repo/README.md"


def test_supervise_passes_probe_drives_via_stdin_never_env_or_argv(monkeypatch, tmp_path):
    import io
    import sys
    import types

    install_dir = tmp_path / "install"
    install_dir.mkdir()
    pw_dir = tmp_path / "home"
    pw_dir.mkdir()
    probe_path = "/mnt/d/host/private-repo/README.md"
    config = {
        "files": {"settings.json": {"ok": True}},
        "env": {"API_KEY": "redacted"},
        "model": "example-provider/example-model",
        "secrets": [],
        "probe_files": [probe_path],
    }
    (install_dir / "provider.json").write_text(json.dumps(config), encoding="utf-8")

    fake_pwd = types.SimpleNamespace(
        getpwnam=lambda _user: types.SimpleNamespace(pw_uid=1001, pw_gid=1001, pw_dir=str(pw_dir))
    )
    monkeypatch.setitem(sys.modules, "pwd", fake_pwd)
    monkeypatch.setattr(wsl_pi.os, "getgrouplist", lambda _u, _g: [1001], raising=False)
    monkeypatch.setattr(wsl_pi.os, "chown", lambda *_a, **_kw: None, raising=False)
    monkeypatch.setattr(wsl_pi, "INSTALL", install_dir)
    monkeypatch.setattr(wsl_pi, "system_mounts", lambda: iter(()))
    monkeypatch.setattr(wsl_pi.shutil, "copyfile", lambda _src, dst: wsl_pi.Path(dst).write_text("nameserver 1.1.1.1\n", encoding="utf-8"))

    captured = []

    def fake_run(cmd, **kwargs):
        captured.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"version": "1.0.0"}))

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(
        wsl_pi.sys,
        "stdin",
        io.StringIO(json.dumps({"secrets": [], "model": "example-provider/example-model"})),
    )

    result = wsl_pi.supervise("--check")
    assert result["version"] == "1.0.0"
    assert len(captured) == 1
    cmd, kwargs = captured[0]
    assert "HOA_WSL_PROBE_DRIVES" not in cmd
    assert all(probe_path not in str(arg) for arg in cmd)
    assert kwargs.get("env") is None
    stdin_payload = json.loads(kwargs["input"])
    assert stdin_payload["probe_drives"]["/mnt/d"] == probe_path

    # Confirm inside() consumes probe_drives from stdin and passes them to boundary().
    seen_boundary = []
    monkeypatch.setattr(wsl_pi, "boundary", lambda uid, drives=None: (seen_boundary.append((uid, drives)), ["ok"])[1])
    monkeypatch.setattr(wsl_pi.sys, "stdin", io.StringIO(kwargs["input"]))
    probe_res = wsl_pi.inside("--probe", 1001)
    assert probe_res == {"uid": 1001, "drives": ["ok"]}
    assert seen_boundary == [(1001, stdin_payload["probe_drives"])]


def test_inside_strips_probe_env_from_pi_child_process(monkeypatch):
    import io

    seen_envs = []
    monkeypatch.setattr(wsl_pi, "boundary", lambda _uid: {"/mnt/c": "blocked"})
    monkeypatch.setenv("HOA_WSL_PROBE_DRIVES", json.dumps({"/mnt/d": "/mnt/d/host/secret/README.md"}))
    monkeypatch.setenv("HOA_WSL_PROBE_FILE", "/mnt/d/host/secret/README.md")
    monkeypatch.setenv("KEEP_ME", "yes")

    def fake_check_output(cmd, **kwargs):
        seen_envs.append(("check", kwargs.get("env")))
        return "1.0.0\n"

    def fake_run(cmd, **kwargs):
        seen_envs.append(("trial", kwargs.get("env")))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "check_output", fake_check_output)
    monkeypatch.setattr(subprocess, "run", fake_run)

    assert wsl_pi.inside("--check", 1001) == {"version": "1.0.0"}

    wire = {
        "args": ["--offline"],
        "prompt": "hello",
        "env": {"FROM_REQUEST": "1", "HOA_WSL_PROBE_DRIVES": "leaked-via-request"},
        "timeout": 5,
        "outputs": [],
    }
    monkeypatch.setattr(wsl_pi.sys, "stdin", io.StringIO(json.dumps(wire)))
    result = wsl_pi.inside("--trial", 1001)
    assert result["exit"] == 0
    assert len(seen_envs) == 2
    for label, child_env in seen_envs:
        assert child_env is not None, label
        assert "HOA_WSL_PROBE_DRIVES" not in child_env, label
        assert "HOA_WSL_PROBE_FILE" not in child_env, label
        assert child_env["KEEP_ME"] == "yes", label
    assert seen_envs[1][1]["FROM_REQUEST"] == "1"
