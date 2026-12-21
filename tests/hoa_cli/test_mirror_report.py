"""HTML/text reports, workspace artifact paths, overhead proof, and invariant controls."""

from __future__ import annotations

import ast
import copy
import hashlib
import io
import json
import os
import shutil
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest

from hoa_cli.cli import main
from hoa_cli.mirror.invariants import validate_analysis_report, validate_compare_report

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "mirror" / "canonical-synthetic"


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
    repo_name = Path.cwd().name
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


def test_artifact_root_inside_repo_or_tmp_artifacts_refused(tmp_path: Path) -> None:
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


def test_overhead_reported_separately_and_mirror_import_surface_has_no_active_side_effects() -> (
    None
):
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
    assert overhead["idle"] == {
        "hooks_registered": 0,
        "background_services": 0,
        "prompt_tokens": 0,
        "model_requests": 0,
        "network_calls": 0,
        "note": "Mirror is passive and CLI-invoked only; unused means not imported or run (zero hooks, services, prompt tokens, model requests, or network calls).",
    }
    analysis = overhead["analysis"]
    assert analysis["method"] == "tracemalloc.peak"
    assert isinstance(analysis["wall_ms"], (int, float)) and analysis["wall_ms"] >= 0
    assert (
        isinstance(analysis["peak_memory_bytes"], int)
        and analysis["peak_memory_bytes"] > 0
    )
    assert analysis["turns"] == 1

    # Static import/call surface: no network, subprocess, hooks, or background threads in the new code.
    files = sorted((REPO_ROOT / "src" / "hoa_cli" / "mirror").glob("*.py"))
    files.append(REPO_ROOT / "src" / "hoa_cli" / "history" / "usage.py")
    forbidden_modules = {
        "socket",
        "ssl",
        "urllib",
        "http",
        "requests",
        "httpx",
        "subprocess",
        "threading",
        "multiprocessing",
        "concurrent",
        "asyncio",
        "webbrowser",
    }
    forbidden_calls = {"Popen", "urlopen", "create_connection", "Thread"}
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top not in forbidden_modules, (
                        f"{path.name} imports {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                assert top not in forbidden_modules, (
                    f"{path.name} imports from {node.module}"
                )
            elif isinstance(node, ast.Call):
                func = node.func
                name = (
                    func.attr
                    if isinstance(func, ast.Attribute)
                    else getattr(func, "id", "")
                )
                assert name not in forbidden_calls, f"{path.name} calls {name}"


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

    # (a) Double-counted tokens violate total_tokens = input + output.
    tampered = copy.deepcopy(analysis)
    tokens = tampered["summary"]["tokens"]
    tokens["total_tokens"] = (
        tokens["input_tokens"]
        + tokens["output_tokens"]
        + (tokens["cache_read_tokens"] or 0)
        + (tokens["cache_write_tokens"] or 0)
        + (tokens["reasoning_tokens"] or 0)
    ) + 1
    with pytest.raises(ValueError, match="total_tokens"):
        validate_analysis_report(tampered)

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
