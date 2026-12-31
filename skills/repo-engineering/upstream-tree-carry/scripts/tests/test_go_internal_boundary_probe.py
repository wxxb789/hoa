"""Unit tests for skills/repo-engineering/upstream-tree-carry/scripts/go_internal_boundary_probe.py."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "go_internal_boundary_probe.py"


def _load():
    spec = importlib.util.spec_from_file_location(
        "go_internal_boundary_probe_mod", SCRIPT
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_scaffold_probe_tree_creates_positive_and_negative_controls(tmp_path: Path):
    mod = _load()
    checks = mod.scaffold_probe_tree(
        tmp_path, carry_module="example.org/demo", go_version="1.23"
    )
    assert len(checks) == 3

    # Positive control A: sibling subpath module
    label_a, dir_a, want_a, text_a = checks[0]
    assert want_a == 0 and text_a is None and "sibling" in label_a
    go_mod_a = (dir_a / "go.mod").read_text(encoding="utf-8")
    assert "module example.org/demo/ours" in go_mod_a
    assert "replace example.org/demo => ../carry" in go_mod_a
    assert "go 1.23" in go_mod_a

    # Negative control C: unrelated module path must be refused
    _, dir_c, want_c, text_c = checks[2]
    assert want_c == 1 and text_c == "use of internal package"
    go_mod_c = (dir_c / "go.mod").read_text(encoding="utf-8")
    assert "module example.com/unrelated" in go_mod_c


def test_main_returns_exit_2_when_go_missing(monkeypatch, capsys):
    mod = _load()
    monkeypatch.setattr(mod.shutil, "which", lambda _name: None)
    assert mod.main([]) == 2
    assert "no `go` on PATH" in capsys.readouterr().err


def test_carry_module_env_falls_back_when_blank(monkeypatch):
    mod = _load()
    monkeypatch.setenv("HOA_GO_CARRY_MODULE", "   ")
    args = mod.build_parser().parse_args([])
    assert args.carry_module == mod.DEFAULT_CARRY_MODULE
    monkeypatch.setenv("HOA_GO_CARRY_MODULE", "  example.org/custom  ")
    args2 = mod.build_parser().parse_args([])
    assert args2.carry_module == "example.org/custom"
