"""Tests for `hoa spec list|compose` and bundled portable stack overlays."""

from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from hoa_cli.cli import main as hoa_main
from hoa_cli.spec.compose import (
    SpecComposeError,
    available_stack_overlays,
    bundled_stacks_dir,
    compose_spec,
    detect_repo_stacks,
    load_profiles,
    normalize_stack_name,
)


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = hoa_main(argv)
    return rc, out.getvalue(), err.getvalue()


def test_bundled_stacks_present_and_sanitized() -> None:
    expected = ["dotnet", "elixir", "go", "k8s-win", "python", "rust", "typescript"]
    assert available_stack_overlays() == expected
    forbidden = (
        "tokens.css",
        "RUNNER~1",
        "corporate feed",
        "corporate feeds",
        "packagefeed" + "proxy",
    )
    for stem in expected:
        text = (bundled_stacks_dir() / f"{stem}.md").read_text(encoding="utf-8")
        assert text.strip()
        assert len(text.encode("utf-8")) <= 1250
        for bad in forbidden:
            assert bad.lower() not in text.lower(), f"{stem}.md leaked {bad!r}"


def test_stack_alias_normalization_and_validation() -> None:
    assert normalize_stack_name("ts") == "typescript"
    assert normalize_stack_name("js") == "typescript"
    assert normalize_stack_name("prompts/stacks/ts.md") == "typescript"
    assert normalize_stack_name("stacks/python.local.md") == "python"
    with pytest.raises(SpecComposeError):
        normalize_stack_name("../secret")
    with pytest.raises(SpecComposeError):
        normalize_stack_name("a/b")


def test_auto_stack_detects_root_harness_and_depth_two_only(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".harness").mkdir(parents=True)
    (repo / ".harness" / "pyproject.toml").write_text(
        "[project]\nname='h'\n", encoding="utf-8"
    )
    (repo / ".harness" / "check.ts").write_text("export {};\n", encoding="utf-8")
    (repo / "src" / "svc").mkdir(parents=True)
    (repo / "src" / "svc" / "go.mod").write_text(
        "module example.com/svc\n", encoding="utf-8"
    )
    (repo / "src" / "svc" / "app.csproj").write_text("<Project />\n", encoding="utf-8")
    # Depth 3 should be ignored by bounded depth-2 scan
    (repo / "a" / "b" / "c").mkdir(parents=True)
    (repo / "a" / "b" / "c" / "Cargo.toml").write_text(
        "[package]\nname='deep'\n", encoding="utf-8"
    )
    # Skipped dirs should be ignored
    (repo / "node_modules" / "pkg").mkdir(parents=True)
    (repo / "node_modules" / "pkg" / "mix.exs").write_text(
        "defmodule M do end\n", encoding="utf-8"
    )

    assert detect_repo_stacks(repo) == ("dotnet", "go", "python", "typescript")


def test_compose_spec_prefix_order_extra_stack_and_lf_output(tmp_path: Path) -> None:
    mods = tmp_path / "modules"
    mods.mkdir()
    (mods / "base.md").write_text("# Base\r\nRule 1.\r\n", encoding="utf-8")
    (mods / "extra.md").write_text("# Extra\nRule 2.\n", encoding="utf-8")

    extra_stacks = tmp_path / "extra-stacks"
    extra_stacks.mkdir()
    (extra_stacks / "typescript.local.md").write_text(
        "- Local TS rule.\n", encoding="utf-8"
    )
    (extra_stacks / "custom.md").write_text(
        "# Stack Overlay: Custom\n- Custom rule.\n", encoding="utf-8"
    )

    profile_file = tmp_path / "profiles.toml"
    profile_file.write_text('[profiles]\ncode = ["base", "extra"]\n', encoding="utf-8")
    profiles = load_profiles(profile_file=profile_file)
    assert profiles == {"code": ("base", "extra")}

    rendered = compose_spec(
        module_dirs=[mods],
        profile="code",
        profiles=profiles,
        stacks=["ts", "custom"],
        extra_stack_dirs=[extra_stacks],
        task_text="Implement feature X.\r\n",
    )
    assert "\r" not in rendered
    assert "<!-- hoa:module=base -->" in rendered
    assert "<!-- hoa:module=extra -->" in rendered
    assert "<!-- hoa:stack=typescript -->" in rendered
    assert "- Local TS rule." in rendered
    assert "<!-- hoa:stack=custom -->" in rendered
    assert rendered.index("<!-- hoa:module=base -->") < rendered.index(
        "<!-- hoa:module=extra -->"
    )
    assert rendered.index("<!-- hoa:module=extra -->") < rendered.index(
        "<!-- hoa:stack=typescript -->"
    )
    assert rendered.index("<!-- hoa:stack=typescript -->") < rendered.index(
        "Implement feature X."
    )

    # Cache stability: identical prefix with different task text shares exact byte prefix
    rendered_b = compose_spec(
        module_dirs=[mods],
        profile="code",
        profiles=profiles,
        stacks=["typescript", "custom"],
        extra_stack_dirs=[extra_stacks],
        task_text="Implement feature Y.",
    )
    sep = "\n\n---\n\nImplement feature "
    assert rendered.split(sep)[0] == rendered_b.split(sep)[0]


def test_load_profiles_from_xdg_skills_toml_and_formats(tmp_path: Path) -> None:
    xdg = tmp_path / "xdg"
    (xdg / "hoa").mkdir(parents=True)
    (xdg / "hoa" / "skills.toml").write_text(
        '[spec.profiles]\nworker = ["m1", "m2", "m1"]\n',
        encoding="utf-8",
    )
    assert load_profiles(env={"XDG_CONFIG_HOME": str(xdg)}) == {"worker": ("m1", "m2")}

    json_prof = tmp_path / "p.json"
    json_prof.write_text(json.dumps({"profiles": {"p1": ["a"]}}), encoding="utf-8")
    assert load_profiles(profile_file=json_prof) == {"p1": ("a",)}

    yaml_prof = tmp_path / "p.yaml"
    yaml_prof.write_text("profiles:\n  p2:\n    - b\n", encoding="utf-8")
    assert load_profiles(profile_file=yaml_prof) == {"p2": ("b",)}


def test_cli_spec_list_and_compose_end_to_end(tmp_path: Path) -> None:
    repo = tmp_path / "app"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname='app'\n", encoding="utf-8")

    task_file = tmp_path / "task.md"
    task_file.write_text("Fix parser edge case.\n", encoding="utf-8")
    out_file = tmp_path / "out" / "spec.md"

    rc, out, err = _run_cli(["spec", "list", "--json"])
    assert rc == 0, err
    listed = json.loads(out)
    assert "typescript" in listed["stacks"]
    assert listed["stack_aliases"]["ts"] == "typescript"

    rc, out, err = _run_cli(
        [
            "spec",
            "compose",
            "--auto-stack",
            str(repo),
            "--stack",
            "ts",
            "--spec-file",
            str(task_file),
            "--output",
            str(out_file),
        ]
    )
    assert rc == 0, err
    written = out_file.read_bytes().decode("utf-8")
    assert "\r" not in written
    assert "<!-- hoa:stack=python -->" in written
    assert "<!-- hoa:stack=typescript -->" in written
    assert written.endswith("Fix parser edge case.\n")

    # Conflicting --spec-file and --task fails closed with exit 2
    rc_bad, _, err_bad = _run_cli(
        [
            "spec",
            "compose",
            "--stack",
            "python",
            "--spec-file",
            str(task_file),
            "--task",
            "hi",
        ]
    )
    assert rc_bad == 2
    assert "either --spec-file or --task" in err_bad

    # Unknown profile fails closed with exit 2 (no hardcoded cockpit profiles in hoa)
    rc_unk, _, err_unk = _run_cli(["spec", "compose", "--profile", "pme-ops"])
    assert rc_unk == 2
    assert "Unknown spec profile" in err_unk


def test_load_profiles_handles_utf8_bom_and_fails_closed_on_malformed_spec(
    tmp_path: Path,
) -> None:
    # UTF-8 BOM in TOML, JSON, YAML profile files & Markdown task/module files
    bom_toml = tmp_path / "bom.toml"
    bom_toml.write_bytes(b'\xef\xbb\xbf[profiles]\np1 = ["m1"]\n')
    assert load_profiles(profile_file=bom_toml) == {"p1": ("m1",)}

    bom_json = tmp_path / "bom.json"
    bom_json.write_bytes(b'\xef\xbb\xbf{"profiles": {"p2": ["m2"]}}')
    assert load_profiles(profile_file=bom_json) == {"p2": ("m2",)}

    mods = tmp_path / "mods"
    mods.mkdir()
    (mods / "m1.md").write_bytes(b"\xef\xbb\xbf# Module One\n")
    task = tmp_path / "task.md"
    task.write_bytes(b"\xef\xbb\xbfDo BOM task.\n")
    rc, out, err = _run_cli(
        [
            "spec",
            "compose",
            "--module-dir",
            str(mods),
            "--profile-file",
            str(bom_toml),
            "--profile",
            "p1",
            "--spec-file",
            str(task),
        ]
    )
    assert rc == 0, err
    assert "\ufeff" not in out
    assert "# Module One" in out
    assert "Do BOM task." in out

    # Malformed non-mapping `spec` in skills.toml fails closed
    xdg_bad_spec = tmp_path / "xdg_bad_spec"
    (xdg_bad_spec / "hoa").mkdir(parents=True)
    (xdg_bad_spec / "hoa" / "skills.toml").write_text(
        'spec = "bad"\n', encoding="utf-8"
    )
    with pytest.raises(SpecComposeError, match="'spec' section must be a mapping"):
        load_profiles(env={"XDG_CONFIG_HOME": str(xdg_bad_spec)})

    # Malformed non-mapping `[spec].profiles` fails closed with clear message
    xdg_bad_prof = tmp_path / "xdg_bad_prof"
    (xdg_bad_prof / "hoa").mkdir(parents=True)
    (xdg_bad_prof / "hoa" / "skills.toml").write_text(
        '[spec]\nprofiles = "bad"\n', encoding="utf-8"
    )
    with pytest.raises(SpecComposeError, match="profiles section must be a mapping"):
        load_profiles(env={"XDG_CONFIG_HOME": str(xdg_bad_prof)})

    # Malformed top-level `profiles = "bad"` in profile file fails closed cleanly
    bad_prof = tmp_path / "bad_prof.toml"
    bad_prof.write_text('profiles = "bad"\n', encoding="utf-8")
    with pytest.raises(SpecComposeError, match="profiles section must be a mapping"):
        load_profiles(profile_file=bad_prof)
