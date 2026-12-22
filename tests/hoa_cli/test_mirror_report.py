"""HTML/text reports, workspace artifact paths, overhead proof, and invariant controls."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest

from hoa_cli.cli import main
from hoa_cli.mirror.invariants import validate_analysis_report, validate_compare_report

pytest.register_assert_rewrite("tests.hoa_cli._mirror_import_guard")

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "mirror" / "canonical-synthetic"


@pytest.fixture(autouse=True)
def _isolated_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


def _run(
    argv: list[str], *, expected: int = 0, extra_env: dict[str, str] | None = None
) -> tuple[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("HOA_")}
    if extra_env:
        env.update(extra_env)
    out, err = io.StringIO(), io.StringIO()
    with (
        patch.dict(os.environ, env, clear=True),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        status = main(argv)
    assert status == expected, err.getvalue()
    return out.getvalue(), err.getvalue()


def _tree_digest(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _compare_args(cohorts: Path = FIXTURES, *, rates: Path | None = None) -> list[str]:
    return [
        "mirror",
        "compare",
        "--baseline",
        str(cohorts / "baseline"),
        "--candidate",
        str(cohorts / "candidate"),
        "--rates-file",
        str(rates or cohorts / "rates.json"),
    ]


def _symlink(alias: Path, target: Path, *, directory: bool = False) -> None:
    try:
        alias.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        if not directory or os.name != "nt":
            pytest.skip(f"symlinks unavailable: {exc}")
        result = subprocess.run(
            ["cmd", "/d", "/c", "mklink", "/J", str(alias), str(target)],
            capture_output=True,
            timeout=5,
            check=False,
        )
        if result.returncode != 0:
            pytest.skip(f"directory junctions unavailable: {result.stderr!r}")


def test_html_bundle_location_self_contained_escaping_and_text_view(
    tmp_path: Path,
) -> None:
    cache = tmp_path / "cache"
    bundle = "mirror-synthetic-report"
    out, _ = _run(
        [
            "mirror",
            "compare",
            "--baseline",
            str(FIXTURES / "baseline"),
            "--candidate",
            str(FIXTURES / "candidate"),
            "--rates-file",
            str(FIXTURES / "rates.json"),
            "--html",
            "--bundle",
            bundle,
        ],
        extra_env={"XDG_CACHE_HOME": str(cache)},
    )
    report = json.loads(out)
    artifact = report["artifact"]
    html_path = Path(artifact["html_path"])
    data_path = Path(artifact["data_path"])
    repo_name = REPO_ROOT.name
    expected_root = cache / "hoa" / "scratch" / repo_name / bundle / "artifacts"
    assert html_path == expected_root / bundle / f"{bundle}.html"
    assert data_path == expected_root / bundle / f"_{bundle}.json"
    assert html_path.is_file() and data_path.is_file()
    assert not (REPO_ROOT / ".tmp-artifacts" / bundle).exists()
    assert data_path.read_text(encoding="utf-8").strip()
    html = html_path.read_text(encoding="utf-8")
    assert "SYNTHETIC" in html
    assert "NOT PERSONAL MEASURED EVIDENCE" in html
    assert "<style>" in html
    assert "http://" not in html and "https://" not in html
    assert "<script src=" not in html and 'rel="stylesheet"' not in html
    assert "Baseline" in html and "Candidate" in html
    assert "Pareto" in html or "Frontier" in html
    assert "modality" not in html  # raw JSON keys are not leaked as prose
    assert "4500" in html
    assert "balanced" in html and "strict-quality" in html and "budget-capped" in html

    # Escaping: hostile cohort metadata must not inject HTML or raw JSON script tags.
    hostile_base = tmp_path / "hostile-base"
    hostile_cand = tmp_path / "hostile-cand"
    shutil.copytree(FIXTURES / "baseline", hostile_base)
    shutil.copytree(FIXTURES / "candidate", hostile_cand)
    meta_path = hostile_cand / "mirror-fixture.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["name"] = "cand<script>alert(1)</script>"
    meta["task_scope"] = "<b>scope</b>"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    hostile_out, _ = _run(
        [
            "mirror",
            "compare",
            "--baseline",
            str(hostile_base),
            "--candidate",
            str(hostile_cand),
            "--rates-file",
            str(FIXTURES / "rates.json"),
            "--html",
            "--bundle",
            "hostile-report",
            "--artifacts-dir",
            str(tmp_path / "artifacts"),
        ]
    )
    hostile_report = json.loads(hostile_out)
    hostile_html = Path(hostile_report["artifact"]["html_path"]).read_text(
        encoding="utf-8"
    )
    assert "<script>alert(1)</script>" not in hostile_html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in hostile_html
    assert "<b>scope</b>" not in hostile_html
    assert "&lt;b&gt;scope&lt;/b&gt;" in hostile_html

    # Concise terminal before/after output with data-origin banner.
    text, _ = _run(
        [
            "mirror",
            "compare",
            "--baseline",
            str(FIXTURES / "baseline"),
            "--candidate",
            str(FIXTURES / "candidate"),
            "--rates-file",
            str(FIXTURES / "rates.json"),
            "--format",
            "text",
        ]
    )
    assert "SYNTHETIC" in text
    assert "Baseline" in text and "Candidate" in text
    assert "10" in text and "4500" in text
    assert "Frontier" in text or "Pareto" in text
    assert "balanced" in text and "strict-quality" in text and "budget-capped" in text
    assert "verified" in text.lower()
    assert "confounded" not in text.lower()
    assert "Baseline distributions:" in text
    assert (
        "task_total_tokens: n=1 excluded_unknown=0 median=10000 IQR=0 p90=10000" in text
    )

    analyze_text, _ = _run(
        [
            "mirror",
            "analyze",
            "--logs-root",
            str(FIXTURES / "baseline"),
            "--rates-file",
            str(FIXTURES / "rates.json"),
            "--format",
            "text",
        ]
    )
    assert "SYNTHETIC" in analyze_text
    assert "input_tokens" in analyze_text or "input" in analyze_text
    assert "priced" in analyze_text and "unknown" in analyze_text
    assert "idle" in analyze_text.lower() and "analysis" in analyze_text.lower()
    assert (
        "task_total_tokens: n=1 excluded_unknown=0 median=1000 IQR=0 p90=1000"
        in analyze_text
    )
    assert "small sample (n=1): bootstrap CI unavailable" in analyze_text


def test_latency_distribution_does_not_count_partially_timed_tasks(
    tmp_path: Path,
) -> None:
    root = tmp_path / "omp"
    root.mkdir()
    for task, latencies in (("complete", (10, 20)), ("partial", (50, None))):
        rows = [{"type": "session", "id": task}]
        for latency in latencies:
            rows.append(
                {
                    "type": "message",
                    "message": {
                        "role": "assistant",
                        "usage": {"input": 6, "output": 4},
                        **({"latency_ms": latency} if latency is not None else {}),
                    },
                }
            )
        (root / f"{task}.jsonl").write_text(
            "\n".join(json.dumps(row) for row in rows), encoding="utf-8"
        )

    out, _ = _run(["mirror", "analyze", "--omp-root", str(root)])
    report = json.loads(out)
    latency = report["distributions"]["task_latency_ms"]
    assert (latency["n"], latency["excluded_unknown"], latency["median"]) == (1, 1, 30)
    assert report["summary"]["latency_ms"]["records_with_latency"] == 3


@pytest.mark.parametrize(
    "fault", ["unreadable-log", "corrupt-state", "invalid-utf8-state"]
)
def test_source_errors_do_not_report_complete_cost_or_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    cohort = tmp_path / "cohort"
    shutil.copytree(FIXTURES / "baseline", cohort)
    if fault == "unreadable-log":
        bad_path = cohort / "omp" / "unreadable.jsonl"
        bad_path.touch()
        original_open = Path.open

        def guarded_open(path, *args, **kwargs):
            if path == bad_path:
                raise PermissionError("fixture: unreadable log")
            return original_open(path, *args, **kwargs)

        monkeypatch.setattr(Path, "open", guarded_open)
    else:
        bad_path = cohort / "gdd-runs" / "bad" / "state.json"
        bad_path.parent.mkdir(parents=True)
        bad_path.write_bytes(b'{"state":' if fault == "corrupt-state" else b"\xff")

    out, _ = _run(
        [
            "mirror",
            "analyze",
            "--logs-root",
            str(cohort),
            "--rates-file",
            str(FIXTURES / "rates.json"),
        ]
    )
    report = json.loads(out)
    assert any(source["errors"] for source in report["sources"])
    summary = report["summary"]
    assert summary["turns_with_usage"] == summary["turns_total"] == 1
    assert summary["coverage"] == {"turns_pct": None, "sessions_pct": None}
    assert summary["cost"]["total_known_usd"] == pytest.approx(0.001)
    assert summary["cost"]["total_usd"] is None
    assert (
        report["outcomes"]["cost_per_accepted_result"]["status"] == "incomplete_usage"
    )


def test_artifact_root_inside_repo_or_tmp_artifacts_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(REPO_ROOT / "src")
    forbidden_inside = REPO_ROOT / ".mirror-artifacts-should-not-exist"
    _, err = _run(
        [
            "mirror",
            "analyze",
            "--logs-root",
            str(FIXTURES / "baseline"),
            "--rates-file",
            str(FIXTURES / "rates.json"),
            "--html",
            "--artifacts-dir",
            str(forbidden_inside),
        ],
        expected=2,
    )
    assert "working tree" in err.lower()
    assert not forbidden_inside.exists()

    forbidden_tmp = tmp_path / ".tmp-artifacts" / "bundle"
    _, err2 = _run(
        [
            "mirror",
            "analyze",
            "--logs-root",
            str(FIXTURES / "baseline"),
            "--rates-file",
            str(FIXTURES / "rates.json"),
            "--html",
            "--artifacts-dir",
            str(forbidden_tmp),
        ],
        expected=2,
    )
    assert ".tmp-artifacts" in err2
    assert not forbidden_tmp.exists()


@pytest.mark.parametrize("escape_at", ["bundle", "html", "backing-json"])
@pytest.mark.parametrize("into_checkout", [False, True])
def test_bundle_escape_refused_before_any_output_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, escape_at: str, into_checkout: bool
) -> None:
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "init", "--quiet", str(checkout)], check=True, timeout=5)
    subdir = checkout / "src"
    subdir.mkdir()
    monkeypatch.chdir(subdir)
    destination = (checkout if into_checkout else tmp_path) / "escaped"
    destination.mkdir()
    artifacts = tmp_path / "artifacts"
    bundle = artifacts / "mirror-compare"
    artifacts.mkdir()
    if escape_at == "bundle":
        _symlink(bundle, destination, directory=True)
    else:
        bundle.mkdir()
        filename = (
            "mirror-compare.html" if escape_at == "html" else "_mirror-compare.json"
        )
        target = destination / filename
        target.write_text("keep", encoding="utf-8")
        _symlink(bundle / filename, target)
    before = _tree_digest(destination)
    bundle_before = _tree_digest(bundle)
    proposals = tmp_path / "proposals" / "out.jsonl"
    _, err = _run(
        [
            *_compare_args(),
            "--html",
            "--artifacts-dir",
            str(artifacts),
            "--proposals-out",
            str(proposals),
        ],
        expected=2,
    )
    expected_error = "working tree" if into_checkout else "resolves outside"
    assert expected_error in err
    assert not proposals.parent.exists()
    assert _tree_digest(destination) == before
    assert _tree_digest(bundle) == bundle_before


@pytest.mark.parametrize("override", ["config", "scratch-env", "artifacts-env", "flag"])
def test_artifact_workspace_precedence_from_git_subdirectory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, override: str
) -> None:
    monkeypatch.chdir(REPO_ROOT / "src")
    config = tmp_path / "config" / "hoa"
    config.mkdir(parents=True)
    (config / "workspace.toml").write_text(
        'scratch_root = "{xdg_cache}/configured/{repo}/{slug}"\n'
        'artifacts_dir = "{scratch}/reports"\n',
        encoding="utf-8",
    )
    cache = tmp_path / "cache"
    env = {"XDG_CACHE_HOME": str(cache)}
    expected = cache / "configured" / REPO_ROOT.name / "test-bundle" / "reports"
    args = [*_compare_args(), "--html", "--bundle", "test-bundle"]
    if override != "config":
        env["HOA_SCRATCH_ROOT"] = "{xdg_cache}/scratch-override"
        expected = cache / "scratch-override" / "reports"
    if override in {"artifacts-env", "flag"}:
        env["HOA_ARTIFACTS_DIR"] = "{xdg_cache}/artifacts-override"
        expected = cache / "artifacts-override"
    if override == "flag":
        expected = tmp_path / "explicit"
        args.extend(["--artifacts-dir", str(expected)])
    stdout, _ = _run(args, extra_env=env)
    path = Path(json.loads(stdout)["artifact"]["html_path"])
    assert path == expected / "test-bundle" / "test-bundle.html"
    assert path.is_file()


def test_analysis_is_read_only_and_explicit_outputs_only_write_targets(
    tmp_path: Path,
) -> None:
    baseline_before = _tree_digest(FIXTURES / "baseline")
    candidate_before = _tree_digest(FIXTURES / "candidate")
    _run(
        [
            "mirror",
            "compare",
            "--baseline",
            str(FIXTURES / "baseline"),
            "--candidate",
            str(FIXTURES / "candidate"),
            "--rates-file",
            str(FIXTURES / "rates.json"),
        ]
    )
    assert _tree_digest(FIXTURES / "baseline") == baseline_before
    assert _tree_digest(FIXTURES / "candidate") == candidate_before
    target = tmp_path / "out.jsonl"
    _run(
        [
            "mirror",
            "compare",
            "--baseline",
            str(FIXTURES / "baseline"),
            "--candidate",
            str(FIXTURES / "candidate"),
            "--rates-file",
            str(FIXTURES / "rates.json"),
            "--proposals-out",
            str(target),
        ]
    )
    assert target.is_file()
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize(
    "relative",
    [
        "baseline/omp/project/session-baseline.jsonl",
        "baseline/ledger.tsv",
        "baseline/gdd-runs/run/state.json",
        "candidate/codex/state_5.sqlite",
        "candidate/outcomes.jsonl",
        "candidate/mirror-fixture.json",
        "candidate/rates.json",
        "rates.json",
    ],
)
def test_proposals_cannot_overwrite_any_analysis_input(
    tmp_path: Path, relative: str
) -> None:
    cohorts = tmp_path / "cohorts"
    shutil.copytree(FIXTURES, cohorts)
    source = cohorts / relative
    if relative.endswith("ledger.tsv"):
        source.write_text("\n", encoding="utf-8")
    if relative.endswith("state.json"):
        source.parent.mkdir(parents=True)
        source.write_text(
            '{"name":"run","agent":"codex","exit_code":0,"usage":{"input_tokens":10,"output_tokens":2}}\n',
            encoding="utf-8",
        )
    if relative.endswith(".sqlite"):
        source.parent.mkdir()
        with closing(sqlite3.connect(source)) as db:
            db.execute(
                "CREATE TABLE threads (id TEXT PRIMARY KEY, tokens_used INTEGER)"
            )
    if relative == "candidate/rates.json":
        shutil.copyfile(cohorts / "rates.json", source)
    original = source.read_bytes()
    artifacts = tmp_path / "artifacts"
    _, err = _run(
        [
            *_compare_args(cohorts),
            "--proposals-out",
            str(source),
            "--html",
            "--artifacts-dir",
            str(artifacts),
        ],
        expected=2,
    )
    assert "--proposals-out would overwrite an analysis input" in err
    assert source.read_bytes() == original
    assert not artifacts.exists()


@pytest.mark.parametrize("alias_kind", ["hardlink", "input-symlink", "output-symlink"])
def test_proposals_cannot_alias_analyzed_log_file(
    tmp_path: Path, alias_kind: str
) -> None:
    cohorts = tmp_path / "cohorts"
    shutil.copytree(FIXTURES, cohorts)
    log = cohorts / "baseline" / "omp" / "project" / "session-baseline.jsonl"
    output = tmp_path / "proposals.jsonl"
    original = log.read_bytes()
    if alias_kind == "hardlink":
        try:
            output.hardlink_to(log)
        except OSError as exc:
            pytest.skip(f"hardlinks unavailable: {exc}")
    elif alias_kind == "input-symlink":
        log.rename(output)
        _symlink(log, output)
    else:
        _symlink(output, log)
    _, err = _run([*_compare_args(cohorts), "--proposals-out", str(output)], expected=2)
    assert "--proposals-out would overwrite an analysis input" in err
    assert log.read_bytes() == output.read_bytes() == original


def test_proposals_cannot_collide_with_html_backing_output(tmp_path: Path) -> None:
    artifacts = tmp_path / "artifacts"
    backing = artifacts / "mirror-compare" / "_mirror-compare.json"
    _, err = _run(
        [
            *_compare_args(),
            "--proposals-out",
            str(backing),
            "--html",
            "--artifacts-dir",
            str(artifacts),
        ],
        expected=2,
    )
    assert "conflicts with --proposals-out" in err
    assert not artifacts.exists()


def test_manifest_override_cannot_erase_discovered_synthetic_origin(
    tmp_path: Path,
) -> None:
    baseline = tmp_path / "baseline"
    omp = baseline / "omp"
    omp.mkdir(parents=True)
    (omp / "session.jsonl").write_text(
        '{"type":"session","id":"example-session"}\n'
        '{"type":"message","message":{"role":"assistant","usage":{"input":10,"output":2}}}\n',
        encoding="utf-8",
    )
    (baseline / "mirror-fixture.json").write_text(
        '{"data_origin":"synthetic"}\n', encoding="utf-8"
    )
    manifest = tmp_path / "explicit.json"
    args = [
        "mirror",
        "analyze",
        "--logs-root",
        str(baseline),
        "--manifest",
        str(manifest),
        "--rates-file",
        str(FIXTURES / "rates.json"),
    ]
    manifest.write_text('{"data_origin":"measured"}\n', encoding="utf-8")
    _, err = _run(args, expected=2)
    assert "conflicting data_origin" in err and "synthetic" in err
    manifest.write_text('{"data_origin":null,"name":"renamed"}\n', encoding="utf-8")
    out, _ = _run(args)
    report = json.loads(out)
    assert report["data_origin"] == "synthetic"
    assert report["cohort"]["name"] == "renamed"


@pytest.mark.parametrize("unrelated_command", ["version", "deps-list"])
def test_unrelated_cli_subprocess_does_not_load_mirror_implementation(
    tmp_path: Path, unrelated_command: str
) -> None:
    code = """
import sys
import runpy

class RejectMirrorImplementation:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith('hoa_cli.mirror.') and fullname != 'hoa_cli.mirror.commands':
            raise RuntimeError(f'unrelated command imported {fullname}')

sys.meta_path.insert(0, RejectMirrorImplementation())
runpy.run_module('hoa_cli.cli', run_name='__main__')
"""
    if unrelated_command == "version":
        args = ["--version"]
    else:
        manifest = tmp_path / "external-skills.yaml"
        manifest.write_text("sources:\n  fixture-pack: {}\n", encoding="utf-8")
        args = ["deps", "list", "--manifest", str(manifest), "--json"]
    result = subprocess.run(
        [sys.executable, "-c", code, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    if unrelated_command == "version":
        from hoa_cli import __version__

        assert result.stdout.strip() == f"hoa {__version__}"
    else:
        assert [source["source"] for source in json.loads(result.stdout)] == [
            "fixture-pack"
        ]


def test_overhead_reported_separately_and_mirror_import_surface_has_no_active_side_effects() -> (
    None
):
    from tests.hoa_cli._mirror_import_guard import assert_mirror_import_surface

    out, _ = _run(
        [
            "mirror",
            "analyze",
            "--logs-root",
            str(FIXTURES / "baseline"),
            "--rates-file",
            str(FIXTURES / "rates.json"),
        ]
    )
    report = json.loads(out)
    overhead = report["overhead"]
    for counter in (
        "hooks_registered",
        "background_services",
        "prompt_tokens",
        "model_requests",
        "network_calls",
    ):
        assert overhead["idle"][counter] == 0
    analysis = overhead["analysis"]
    assert analysis["method"] == "tracemalloc.peak"
    assert isinstance(analysis["wall_ms"], (int, float)) and analysis["wall_ms"] >= 0
    assert (
        isinstance(analysis["peak_memory_bytes"], int)
        and analysis["peak_memory_bytes"] > 0
    )
    assert analysis["turns"] == 1

    assert_mirror_import_surface(REPO_ROOT)


@pytest.mark.parametrize(
    ("module", "source", "category", "offender"),
    [
        ("mirror/paths.py", source, category, offender)
        for source, category, offender in (
            ("runner = subprocess.run", "accesses", "subprocess"),
            ("def runner(): return subprocess.run", "accesses", "subprocess"),
            ("register(subprocess.run)", "accesses", "subprocess"),
            ("subprocess.run([])", "Git worktree lookup", "subprocess.run"),
            ("globals()['subprocess']", "calls", "globals"),
            ("globals().get('subprocess')", "calls", "globals"),
            ("locals()['subprocess']", "calls", "locals"),
            ("vars(owner)['subprocess']", "calls", "vars"),
            ("vars(owner).get('subprocess')", "calls", "vars"),
            ("lookup = globals; lookup()['subprocess']", "calls", "globals"),
            ("__all__ = ['subprocess']", "exports", "subprocess"),
            ("__all__ = names", "literal", "__all__"),
            ("__all__ = [name]", "string literals", "__all__"),
            ("if enabled: __all__ = ['public']", "uses", "__all__"),
            ("__all__ += ['subprocess']", "uses", "__all__"),
            ("__all__.append('subprocess')", "uses", "__all__"),
            ("__all__.extend(['subprocess'])", "uses", "__all__"),
            ("__all__.insert(0, 'subprocess')", "uses", "__all__"),
            ("__all__[:] = ['subprocess']", "uses", "__all__"),
            ("__all__[0] = 'subprocess'", "uses", "__all__"),
        )
    ] + [
        ("history/usage_discovered.py", source, category, offender)
        for source, category, offender in (
            ("from ..mirror.paths import subprocess as proc", "imports", "subprocess"),
            ("from ..mirror.paths import *", "imports", "*"),
            ("from os import system as run_command", "imports", "system"),
            ("import urllib.request", "imports", "urllib.request"),
            ("import os as o; o.system('unused')", "calls", "system"),
            ("fn = os.system; fn('unused')", "accesses", "system"),
            ("from ..mirror import paths as p; proc = p.subprocess", "accesses", "subprocess"),
            ("register(subprocess)", "accesses", "subprocess"),
            ("getattr(os, 'system')", "accesses", "system"),
            ("import builtins as b; b.getattr(os, 'system')", "imports", "builtins"),
            ("from builtins import getattr as lookup; lookup(os, 'system')", "imports", "builtins"),
            ("import builtins; getattr(builtins, 'globals')().get('subprocess')", "imports", "builtins"),
            ("getattr(owner, 'globals')", "accesses", "globals"),
            ("getattr(owner, 'locals')", "accesses", "locals"),
            ("getattr(owner, 'vars')", "accesses", "vars"),
            ("getattr(owner, 'eval')", "accesses", "eval"),
            ("getattr(owner, 'exec')", "accesses", "exec"),
            ("vars(owner)['urlopen']", "calls", "vars"),
            ("eval('1')", "calls", "eval"),
            ("exec('pass')", "calls", "exec"),
            ("__all__.extend(['public'])", "uses", "__all__"),
            ("from .helper import names as __all__", "imports", "__all__"),
            ("from .helper import __all__ as names", "imports", "__all__"),
            ("getattr(owner, '__all__')", "accesses", "__all__"),
            ("setattr(owner, '__all__', ['public'])", "accesses", "__all__"),
            ("delattr(owner, '__all__')", "accesses", "__all__"),
            ("__import__('socket')", "dynamic import", "__import__"),
            ("load = __import__; load(module_name)", "dynamic import", "__import__"),
            (
                "from .helper import __import__ as load; load(module_name)",
                "imports", "__import__",
            ),
            (
                "import importlib; importlib.import_module('urllib.request')",
                "imports", "importlib",
            ),
            (
                "import importlib as lib; lib.import_module(module_name)",
                "imports", "importlib",
            ),
            (
                "from importlib import import_module as load; load(module_name)",
                "imports", "importlib",
            ),
            ("loader = importlib", "accesses", "importlib"),
            ("getattr(importlib, 'import_module')('socket')", "accesses", "import_module"),
        )
    ] + [
        ("history/helper.py", "lookup = getattr; lookup(os, 'system')", "accesses", "system"),
        (
            "mirror/report.py", "from . import paths; paths.__all__.append('subprocess')",
            "accesses", "__all__",
        ),
    ],
)
def test_mirror_import_guard_rejects_active_side_effects_in_reachable_sources(
    tmp_path: Path, module: str, source: str, category: str, offender: str
) -> None:
    from tests.hoa_cli._mirror_import_guard import assert_mirror_import_surface

    package = tmp_path / "src" / "hoa_cli"
    (package / "history").mkdir(parents=True)
    (package / "mirror").mkdir()
    (package / "history/usage.py").touch()
    (package / "history/usage_discovered.py").write_text(
        "from . import helper\n", encoding="utf-8"
    )
    (package / "history/helper.py").write_text("import os\n", encoding="utf-8")
    (package / "mirror/paths.py").write_text("import subprocess\n", encoding="utf-8")
    with (package / module).open("a", encoding="utf-8") as file:
        file.write(source + "\n")
    with pytest.raises(AssertionError) as exc:
        assert_mirror_import_surface(tmp_path)
    diagnostic = str(exc.value).partition("\n")[0]
    assert category in diagnostic
    assert offender in diagnostic


@pytest.mark.parametrize(
    ("has_split", "missing"), [(False, "usage modules"), (True, "usage.py")]
)
def test_mirror_import_guard_requires_usage_facade(
    tmp_path: Path, has_split: bool, missing: str
) -> None:
    from tests.hoa_cli._mirror_import_guard import assert_mirror_import_surface

    history = tmp_path / "src" / "hoa_cli" / "history"
    history.mkdir(parents=True)
    if has_split:
        (history / "usage_discovered.py").touch()
    with pytest.raises(AssertionError) as exc:
        assert_mirror_import_surface(tmp_path)
    assert missing in str(exc.value)


def test_cache_and_reasoning_subsets_cannot_be_counted_twice(tmp_path: Path) -> None:
    log = tmp_path / "rollout.jsonl"
    rows = [
        {"type": "session_meta", "payload": {"id": "example-session"}},
        {
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {
                        "input_tokens": 100,
                        "cached_input_tokens": 20,
                        "output_tokens": 30,
                        "reasoning_output_tokens": 10,
                        "total_tokens": 130,
                    },
                },
            },
        },
    ]
    log.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    out, _ = _run(["mirror", "analyze", "--codex-root", str(tmp_path)])
    report = json.loads(out)
    tokens = report["summary"]["tokens"]
    assert (
        tokens["input_tokens"],
        tokens["output_tokens"],
        tokens["total_tokens"],
    ) == (100, 30, 130)
    assert (tokens["cache_read_tokens"], tokens["reasoning_tokens"]) == (20, 10)
    validate_analysis_report(report)
    for subset in ("cache_read_tokens", "reasoning_tokens"):
        tampered = copy.deepcopy(report)
        tampered["summary"]["tokens"]["total_tokens"] += tokens[subset]
        with pytest.raises(ValueError, match="total_tokens"):
            validate_analysis_report(tampered)


def test_invariants_and_must_fail_controls_for_reports() -> None:
    out, _ = _run(
        [
            "mirror",
            "analyze",
            "--logs-root",
            str(FIXTURES / "baseline"),
            "--rates-file",
            str(FIXTURES / "rates.json"),
        ]
    )
    analysis = json.loads(out)
    validate_analysis_report(analysis)

    # Role buckets must sum to the task total (no double counting or dropped attribution).
    task_tampered = copy.deepcopy(analysis)
    task_tampered["tasks"][0]["roles"]["parent"]["tokens"]["total_tokens"] += 10
    with pytest.raises(ValueError, match="role|token"):
        validate_analysis_report(task_tampered)

    # Coverage inconsistency fails validation.
    cov_tampered = copy.deepcopy(analysis)
    cov_tampered["summary"]["turns_with_usage"] = 5
    with pytest.raises(ValueError, match="coverage|turns_with_usage"):
        validate_analysis_report(cov_tampered)

    compare_out, _ = _run(
        [
            "mirror",
            "compare",
            "--baseline",
            str(FIXTURES / "baseline"),
            "--candidate",
            str(FIXTURES / "candidate"),
            "--rates-file",
            str(FIXTURES / "rates.json"),
        ]
    )
    comparison = json.loads(compare_out)
    validate_compare_report(comparison)

    # Synthetic data may never carry causal/savings claims.
    claim_tampered = copy.deepcopy(comparison)
    claim_tampered["before_after"]["candidates"][0]["claims"][
        "causal_claims_allowed"
    ] = True
    with pytest.raises(ValueError, match="synthetic|causal|savings"):
        validate_compare_report(claim_tampered)

    # Non-weakening proposal invariant: weakens_gate true fails validation.
    proposal_tampered = copy.deepcopy(comparison)
    proposal_tampered["proposals"][0]["weakens_gate"] = True
    with pytest.raises(ValueError, match="weakens_gate"):
        validate_compare_report(proposal_tampered)

    # A synthetic proposal labeled measured fails validation.
    label_tampered = copy.deepcopy(comparison)
    label_tampered["proposals"][0]["data_origin"] = "measured"
    with pytest.raises(ValueError, match="synthetic|data_origin"):
        validate_compare_report(label_tampered)


def test_text_preserves_nonzero_tiny_usd_in_distributions(tmp_path: Path) -> None:
    rates = json.loads((FIXTURES / "rates.json").read_text(encoding="utf-8"))
    for entry in rates["models"].values():
        entry.update(input=0.000001, output=0.000001)
    rates_path = tmp_path / "rates.json"
    rates_path.write_text(json.dumps(rates), encoding="utf-8")
    out, _ = _run([*_compare_args(rates=rates_path), "--format", "text"])
    distribution_lines = [line for line in out.splitlines() if "task_cost_usd:" in line]
    assert len(distribution_lines) == 2
    assert (
        "median=$1e-09" in distribution_lines[0]
        and "p90=$1e-09" in distribution_lines[0]
    )
    assert (
        "median=$1e-08" in distribution_lines[1]
        and "p90=$1e-08" in distribution_lines[1]
    )


def test_estimated_usd_prices_and_exact_task_distribution(tmp_path: Path) -> None:
    omp = tmp_path / "omp"
    omp.mkdir()
    for index, input_tokens in enumerate((70, 70, 270, 370, 370)):
        rows = (
            {"type": "session", "id": f"task-{index}"},
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "provider": "acme",
                    "model": "family-example",
                    "usage": {"input": input_tokens, "output": 30},
                },
            },
        )
        (omp / f"task-{index}.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )
    rates = json.loads((FIXTURES / "rates.json").read_text(encoding="utf-8"))
    rates.update(
        currency="usd", estimated_models={"acme/family-*": {"input": 1, "output": 2}}
    )
    rates_path = tmp_path / "rates.json"
    rates_path.write_text(json.dumps(rates), encoding="utf-8")
    args = [
        "mirror",
        "analyze",
        "--omp-root",
        str(omp),
        "--rates-file",
        str(rates_path),
        "--data-origin",
        "synthetic",
    ]
    out, _ = _run(args)
    report = json.loads(out)
    cost = report["summary"]["cost"]
    assert cost["priced"]["usd"] is None and cost["unknown"]["records"] == 0
    assert cost["estimated"] == {
        "usd": 0.00145,
        "records": 5,
        "source": rates["source"],
        "effective_date": rates["effective_date"],
    }
    assert cost["complete"] and cost["provenance"] == "estimated"
    assert cost["total_usd"] == 0.00145
    dist = report["distributions"]["task_total_tokens"]
    assert (
        dist["n"],
        dist["median"],
        dist["q1"],
        dist["q3"],
        dist["iqr"],
        dist["p90"],
    ) == (
        5,
        300,
        100,
        400,
        300,
        400,
    )
    assert (dist["ci_low"], dist["ci_high"], dist["uncertainty_warning"]) == (
        100,
        400,
        None,
    )
    spend = report["distributions"]["task_cost_usd"]
    assert (
        spend["median"],
        spend["iqr"],
        spend["p90"],
        spend["ci_low"],
        spend["ci_high"],
    ) == (
        0.00033,
        0.0003,
        0.00043,
        0.00013,
        0.00043,
    )

    rates["currency"] = "EUR"
    rates_path.write_text(json.dumps(rates), encoding="utf-8")
    _, err = _run(args, expected=2)
    assert "currency must be 'USD', got 'EUR'" in err


def test_rates_config_resolution_and_invalid_rate_table_diagnostics(
    tmp_path: Path,
) -> None:
    rates = tmp_path / "rates.json"
    rates.write_text(
        json.dumps(
            {
                "schema_version": "hoa.mirror.rates.v1",
                "source": "config-rates",
                "effective_date": "2026-12-21",
                "currency": "USD",
                "unit": "per_million_tokens",
                "models": {"acme/fixture-model": {"input": 2.0, "output": 2.0}},
            }
        ),
        encoding="utf-8",
    )
    out, _ = _run(
        [
            "mirror",
            "analyze",
            "--logs-root",
            str(FIXTURES / "baseline"),
            "--format",
            "json",
        ],
        extra_env={"HOA_MIRROR_RATES_FILE": str(rates)},
    )
    report = json.loads(out)
    assert report["summary"]["cost"]["priced"]["source"] == "config-rates"
    assert report["summary"]["cost"]["priced"]["effective_date"] == "2026-12-21"
    assert report["summary"]["cost"]["total_usd"] == pytest.approx(0.002)

    bad = tmp_path / "bad-rates.json"
    bad.write_text(
        json.dumps({"schema_version": "hoa.mirror.rates.v1", "models": {}}),
        encoding="utf-8",
    )
    _, err = _run(
        [
            "mirror",
            "analyze",
            "--logs-root",
            str(FIXTURES / "baseline"),
            "--rates-file",
            str(bad),
        ],
        expected=2,
    )
    assert "source" in err
    assert "effective_date" in err

    bad_date = tmp_path / "bad-date.json"
    bad_date.write_text(
        json.dumps(
            {
                "schema_version": "hoa.mirror.rates.v1",
                "source": "x",
                "effective_date": "not-a-date",
                "unit": "per_million_tokens",
                "models": {},
            }
        ),
        encoding="utf-8",
    )
    _, err2 = _run(
        [
            "mirror",
            "analyze",
            "--logs-root",
            str(FIXTURES / "baseline"),
            "--rates-file",
            str(bad_date),
        ],
        expected=2,
    )
    assert "effective_date" in err2
