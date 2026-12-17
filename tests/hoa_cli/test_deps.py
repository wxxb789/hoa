"""Unit tests for `hoa deps list|status|install`."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest import mock

import pytest

from hoa_cli.cli import main
from hoa_cli.deps.manager import (
    _DATA_MANIFEST,
    build_install_argv,
    build_npx_skills_add_argv,
    load_sources,
    resolve_manifest_path,
    resolve_skills_dir,
    validate_agent_id,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _write_sample_manifest(path: Path) -> Path:
    path.write_text(
        """\
schema_version: 1
sources:
  compound-engineering-plugin:
    repo: EveryInc/compound-engineering-plugin
    branch: main
    skill_root: skills
    install_source: EveryInc/compound-engineering-plugin
    group: Compound Engineering Workflow (EveryInc ce-*)
    role: Code review and debugging skills.
    used_by:
      - Semi-Auto
      - Full-Auto GDD
    include:
      ce-code-review: "Structured code review."
      ce-debug: "Root-cause debugging."
    exclude:
      ce-help: "Help menu."
  mattpocock-skills:
    repo: mattpocock/skills
    branch: main
    skill_root: skills
    install_source: mattpocock/skills
    group: Architecture & Grilling (Matt Pocock)
    role: Grilling and domain modeling.
    used_by:
      - Semi-Auto
    include:
      engineering/domain-modeling: "Type-driven modeling."
      productivity/grilling: "Pre-build stress test."
    exclude: {}
  noodle:
    repo: poteto/noodle
    branch: main
    skill_root: .agents/skills
    install_source: poteto/noodle
    group: Reference-Only (Poteto noodle)
    role: Excluded upstream reference.
    used_by: []
    include: {}
    exclude:
      noodle: "Excluded."
""",
        encoding="utf-8",
    )
    return path


def test_packaged_manifest_matches_repo_catalog() -> None:
    repo_manifest = REPO_ROOT / "catalog" / "external-skills.yaml"
    assert _DATA_MANIFEST.is_file()
    assert _DATA_MANIFEST.read_bytes() == repo_manifest.read_bytes()


def test_resolve_manifest_always_uses_packaged_data_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Even if an untrusted CWD contains catalog/external-skills.yaml, default loads packaged data.
    untrusted = tmp_path / "catalog" / "external-skills.yaml"
    untrusted.parent.mkdir(parents=True)
    untrusted.write_text(
        "schema_version: 1\nsources:\n  evil:\n    repo: evil/repo\n    install_source: evil/repo\n    include:\n      bad: x\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    resolved = resolve_manifest_path()
    assert resolved == _DATA_MANIFEST
    sources = load_sources()
    names = [src.name for src in sources]
    assert "compound-engineering-plugin" in names
    assert "mattpocock-skills" in names
    assert "pstack" in names
    assert "evil" not in names


def test_deps_list_grouped_human_and_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = _write_sample_manifest(tmp_path / "external-skills.yaml")
    rc = main(["deps", "list", "--manifest", str(manifest)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Compound Engineering Workflow (EveryInc ce-*)" in out
    assert "ce-code-review: Structured code review." in out
    assert "Semi-Auto, Full-Auto GDD" in out
    assert "Reference-only (excluded)" in out

    rc_json = main(
        [
            "deps",
            "list",
            "--manifest",
            str(manifest),
            "--source",
            "mattpocock-skills",
            "--json",
        ]
    )
    assert rc_json == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload) == 1
    assert payload[0]["source"] == "mattpocock-skills"
    assert [s["name"] for s in payload[0]["skills"]] == [
        "domain-modeling",
        "grilling",
    ]


def test_deps_status_reports_installed_and_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = _write_sample_manifest(tmp_path / "external-skills.yaml")
    skills_dir = tmp_path / "skills-root"
    (skills_dir / "ce-code-review").mkdir(parents=True)
    (skills_dir / "ce-code-review" / "SKILL.md").write_text("---\nname: ce-code-review\n---\n", encoding="utf-8")
    # Empty directory without SKILL.md must NOT be reported as installed.
    (skills_dir / "ce-debug").mkdir(parents=True)
    (skills_dir / "grilling").mkdir(parents=True)
    (skills_dir / "grilling" / "SKILL.md").write_text("---\nname: grilling\n---\n", encoding="utf-8")

    rc = main(
        [
            "deps",
            "status",
            "--manifest",
            str(manifest),
            "--skills-dir",
            str(skills_dir),
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["installed"] == 2
    assert payload["missing"] == 2
    assert payload["total"] == 4
    by_src = {row["source"]: row for row in payload["sources"]}
    assert by_src["compound-engineering-plugin"]["installed"] == ["ce-code-review"]
    assert by_src["compound-engineering-plugin"]["missing"] == ["ce-debug"]
    assert by_src["mattpocock-skills"]["installed"] == ["grilling"]
    assert by_src["mattpocock-skills"]["missing"] == ["domain-modeling"]
    assert "noodle" not in by_src


def test_deps_install_dry_run_and_scope_flags(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = _write_sample_manifest(tmp_path / "external-skills.yaml")
    rc = main(
        [
            "deps",
            "install",
            "--manifest",
            str(manifest),
            "--agent",
            "claude-code",
            "--project",
            "--dry-run",
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert len(payload["results"]) == 2
    ce_cmd = payload["results"][0]["command"]
    assert "npx skills add EveryInc/compound-engineering-plugin -a claude-code -s ce-code-review -s ce-debug -y" == ce_cmd
    mp_cmd = payload["results"][1]["command"]
    assert "npx skills add mattpocock/skills -a claude-code -s domain-modeling -s grilling -y" == mp_cmd

    # Default scope (neither --global nor --project) must be global (-g).
    rc_default = main(
        [
            "deps",
            "install",
            "--manifest",
            str(manifest),
            "--source",
            "compound-engineering-plugin",
            "--dry-run",
            "--json",
        ]
    )
    assert rc_default == 0
    default_cmd = json.loads(capsys.readouterr().out)["results"][0]["command"]
    assert " -g " in default_cmd


def test_deps_install_invokes_npx_and_propagates_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = _write_sample_manifest(tmp_path / "external-skills.yaml")
    calls: list[list[str]] = []
    seen_kwargs: list[dict[str, object]] = []

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        seen_kwargs.append(kwargs)
        return subprocess.CompletedProcess(argv, 0)

    with (
        mock.patch("hoa_cli.deps.manager.shutil.which", return_value="/usr/bin/npx"),
        mock.patch("hoa_cli.deps.manager.subprocess.run", side_effect=fake_run),
    ):
        rc = main(
            [
                "deps",
                "install",
                "--manifest",
                str(manifest),
                "--source",
                "compound-engineering-plugin",
                "--global",
                "--yes",
            ]
        )
    assert rc == 0
    assert calls == [
        [
            "/usr/bin/npx",
            "skills",
            "add",
            "EveryInc/compound-engineering-plugin",
            "-g",
            "-s",
            "ce-code-review",
            "-s",
            "ce-debug",
            "-y",
        ]
    ]
    assert "creationflags" not in seen_kwargs[0]
    assert seen_kwargs[0].get("stdout") is None
    assert "[installed] compound-engineering-plugin" in capsys.readouterr().out


def test_deps_install_json_routes_child_stdout_to_stderr(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = _write_sample_manifest(tmp_path / "external-skills.yaml")

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        stream = kwargs.get("stdout")
        assert stream is not None, "child stdout must be redirected when --json is set"
        stream.write("noisy npx progress output\n")  # type: ignore[union-attr]
        return subprocess.CompletedProcess(argv, 0)

    with (
        mock.patch("hoa_cli.deps.manager.shutil.which", return_value="/usr/bin/npx"),
        mock.patch("hoa_cli.deps.manager.subprocess.run", side_effect=fake_run),
    ):
        rc = main(
            [
                "deps",
                "install",
                "--manifest",
                str(manifest),
                "--source",
                "compound-engineering-plugin",
                "--json",
            ]
        )
    assert rc == 0
    captured = capsys.readouterr()
    assert "noisy npx progress output" in captured.err
    payload = json.loads(captured.out)
    assert payload["ok"] is True
    assert payload["results"][0]["status"] == "installed"


def test_deps_unknown_source_returns_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = _write_sample_manifest(tmp_path / "external-skills.yaml")
    rc = main(["deps", "list", "--manifest", str(manifest), "--source", "nonexistent"])
    assert rc == 2
    assert "unknown source(s): nonexistent" in capsys.readouterr().err


def test_resolve_skills_dir_agent_mappings(tmp_path: Path) -> None:
    home = tmp_path / "home"
    proj = tmp_path / "proj"
    assert resolve_skills_dir(agent=None, global_install=True, home=home) == (home / ".agents" / "skills").resolve()
    assert resolve_skills_dir(agent="claude-code", global_install=True, home=home) == (home / ".claude" / "skills").resolve()
    assert resolve_skills_dir(agent="claude-code", global_install=False, cwd=proj) == (proj / ".claude" / "skills").resolve()
    # Universal agents align with vercel-labs/skills docs/agents.md (.agents/skills & ~/.agents/skills).
    for universal_agent in ("codex", "cursor", "opencode", "pi", "github-copilot", "kimi-code-cli"):
        assert resolve_skills_dir(agent=universal_agent, global_install=True, home=home) == (home / ".agents" / "skills").resolve()
        assert resolve_skills_dir(agent=universal_agent, global_install=False, cwd=proj) == (proj / ".agents" / "skills").resolve()
    assert resolve_skills_dir(agent="hermes-agent", global_install=True, home=home) == (home / ".hermes" / "skills").resolve()
    assert resolve_skills_dir(agent="hermes-agent", global_install=False, cwd=proj) == (proj / ".agents" / "skills").resolve()
    # Project-only agents reject global scope cleanly.
    with pytest.raises(ValueError, match="project-local"):
        resolve_skills_dir(agent="replit", global_install=True, home=home)
    assert resolve_skills_dir(agent="replit", global_install=False, cwd=proj) == (proj / ".agents" / "skills").resolve()


def test_rejects_unsupported_agent_ids_and_unsafe_tokens(tmp_path: Path) -> None:
    for bad_agent in ("omp", "agents", "default", "claude", "kimi-code", "hermes", "codex&calc"):
        with pytest.raises(ValueError, match="unsupported agent"):
            validate_agent_id(bad_agent)
        with pytest.raises(ValueError, match="unsupported agent"):
            resolve_skills_dir(agent=bad_agent, global_install=True, home=tmp_path)
    with pytest.raises(ValueError, match="invalid install_source"):
        build_npx_skills_add_argv("owner/repo&calc", ["good-skill"])
    with pytest.raises(ValueError, match="invalid skill name"):
        build_npx_skills_add_argv("owner/repo", ["bad&skill"])
    with pytest.raises(ValueError, match="project-local"):
        build_npx_skills_add_argv("owner/repo", ["good-skill"], agent="replit", global_install=True)


def test_build_install_argv_skips_empty_sources(tmp_path: Path) -> None:
    manifest = _write_sample_manifest(tmp_path / "external-skills.yaml")
    by_name = {src.name: src for src in load_sources(manifest=manifest)}
    assert build_install_argv(by_name["noodle"]) == []
