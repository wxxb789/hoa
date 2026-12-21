"""Matched comparisons, scenarios, profiles, frontier, proposals, and must-fail controls."""

from __future__ import annotations

import copy
import io
import json
import os
import shutil
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest

from hoa_cli.cli import main
from hoa_cli.mirror.invariants import validate_compare_report
from hoa_cli.mirror.proposals import validate_proposal

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "mirror" / "canonical-synthetic"
CANONICAL_PROPOSAL = REPO_ROOT / "tests" / "fixtures" / "hoa.proposal.v1.json"


def _run(argv: list[str], *, expected: int = 0) -> tuple[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("HOA_")}
    out, err = io.StringIO(), io.StringIO()
    with (
        patch.dict(os.environ, env, clear=True),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        status = main(argv)
    assert status == expected, err.getvalue()
    return out.getvalue(), err.getvalue()


def _compare(
    tmp: Path,
    baseline: Path,
    candidates: list[Path],
    *extra: str,
    expected: int = 0,
) -> dict:
    argv = [
        "mirror",
        "compare",
        "--baseline",
        str(baseline),
        *[arg for candidate in candidates for arg in ("--candidate", str(candidate))],
        "--rates-file",
        str(FIXTURES / "rates.json"),
        "--format",
        "json",
        *extra,
    ]
    out, _ = _run(argv, expected=expected)
    return json.loads(out) if expected == 0 else {}


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")


def _rates(
    path: Path, models: dict | None = None, *, effective_date: str = "2026-12-21"
) -> Path:
    data = {
        "schema_version": "hoa.mirror.rates.v1",
        "source": "fixture-rates",
        "effective_date": effective_date,
        "currency": "USD",
        "unit": "per_million_tokens",
        "models": models
        if models is not None
        else {"acme/fixture-model": {"input": 1.0, "output": 1.0}},
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _cohort(
    root: Path,
    *,
    name: str,
    origin: str = "measured",
    task_scope: str = "scope",
    baseline: str = "base",
    model_profile: str = "fixture-model",
    quality_bar: str = "strict",
    usage: dict | None = None,
    findings: list[dict] | None = None,
    accepted: bool = True,
    task_id: str = "task-1",
    model: str = "fixture-model",
    provider: str = "acme",
    session_suffix: str = "",
    extra_meta: dict | None = None,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    meta = {
        "name": name,
        "data_origin": origin,
        "task_scope": task_scope,
        "baseline": baseline,
        "model_profile": model_profile,
        "quality_bar": quality_bar,
    }
    if extra_meta:
        meta.update(extra_meta)
    (root / "mirror-fixture.json").write_text(json.dumps(meta), encoding="utf-8")
    usage = usage if usage is not None else {"input": 600, "output": 400}
    _write_jsonl(
        root / "omp" / "project" / f"session-{name}{session_suffix}.jsonl",
        [
            {
                "type": "session",
                "id": f"sess-{name}{session_suffix}",
                "task_id": task_id,
                "role": "parent",
            },
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "provider": provider,
                    "model": model,
                    "latency_ms": 10.0,
                    "usage": usage,
                },
            },
        ],
    )
    _write_jsonl(
        root / "outcomes.jsonl",
        [
            {
                "task_id": task_id,
                "accepted": accepted,
                "findings": findings or [],
                "regressions": 0,
                "first_pass": True,
                "rework_count": 0,
                "human_interventions": 0,
                "data_origin": origin,
            }
        ],
    )
    return root


def test_canonical_synthetic_10x_tokens_for_2_extra_bugs(tmp_path: Path) -> None:
    report = _compare(tmp_path, FIXTURES / "baseline", [FIXTURES / "candidate"])
    assert report["schema_version"] == "hoa.mirror.compare.v1"
    assert report["data_origin"] == "synthetic"
    baseline = report["cohorts"]["baseline"]
    candidate = report["cohorts"]["candidates"][0]
    assert baseline["summary"]["tokens"]["total_tokens"] == 1000
    assert candidate["summary"]["tokens"]["total_tokens"] == 10000
    assert baseline["summary"]["cost"]["total_usd"] == pytest.approx(0.001)
    assert candidate["summary"]["cost"]["total_usd"] == pytest.approx(0.010)
    cand_outcomes = candidate["outcomes"]
    assert cand_outcomes["unique_defects_by_severity"] == {
        "critical": 0,
        "high": 1,
        "medium": 1,
        "low": 0,
    }
    assert cand_outcomes["unique_defects_total"] == 2
    assert cand_outcomes["accepted_results"] == 1
    assert cand_outcomes["verified_outcomes"] == 3
    base_outcomes = baseline["outcomes"]
    assert base_outcomes["verified_outcomes"] == 1

    after = report["before_after"]["candidates"][0]
    assert after["matched"] is True
    assert after["confounded"] is False
    assert after["uncomparable"] is False
    assert after["delta"]["total_tokens"] == 9000
    assert after["delta"]["tokens_ratio"] == pytest.approx(10.0)
    assert after["delta"]["verified_outcomes"] == 2
    assert after["delta"]["cost_total_usd"] == pytest.approx(0.009)
    marginal = after["marginal"]
    assert marginal["delta_verified_outcomes"] == 2
    assert marginal["tokens_per_additional_verified_outcome"] == {
        "value": 4500.0,
        "status": "computed",
        "reason": None,
    }
    assert marginal["spend_usd_per_additional_verified_outcome"][
        "value_usd"
    ] == pytest.approx(0.0045)
    assert marginal["spend_usd_per_additional_verified_outcome"]["status"] == "computed"
    assert (
        marginal["spend_usd_per_additional_verified_outcome"]["provenance"] == "priced"
    )

    claims = after["claims"]
    assert claims["causal_claims_allowed"] is False
    assert claims["savings_claim"] is None
    assert any(w["code"] == "synthetic_data" for w in after["warnings"])
    assert report["frontier"]["pareto_ids"] == ["baseline", "candidate"]
    assert all(point["pareto_optimal"] for point in report["frontier"]["points"])

    profiles = report["profiles"]
    assert set(profiles) >= {"balanced", "strict-quality", "budget-capped"}
    assert profiles["strict-quality"]["selected"] == "candidate"
    assert profiles["balanced"]["selected"] == "baseline"
    assert profiles["budget-capped"]["selected"] == "baseline"

    proposals = report["proposals"]
    assert proposals
    for proposal in proposals:
        validate_proposal(proposal, expected_origin="synthetic")
        assert proposal["data_origin"] == "synthetic"
        assert proposal["weakens_gate"] is False
        assert "synthetic" in proposal["rationale"].lower()
    assert report["overhead"]["idle"]["hooks_registered"] == 0
    assert report["overhead"]["analysis"]["wall_ms"] >= 0
    assert report["overhead"]["analysis"]["peak_memory_bytes"] > 0
    validate_compare_report(report)

    # Explicit --proposals-out writes valid JSONL with the same objects.
    out_file = tmp_path / "proposals.jsonl"
    _compare(
        tmp_path,
        FIXTURES / "baseline",
        [FIXTURES / "candidate"],
        "--proposals-out",
        str(out_file),
    )
    rows = [
        json.loads(line)
        for line in out_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert rows == proposals


def test_profiles_selectable_custom_budget_and_weights(tmp_path: Path) -> None:
    strict = _compare(
        tmp_path,
        FIXTURES / "baseline",
        [FIXTURES / "candidate"],
        "--profile",
        "strict-quality",
    )
    assert set(strict["profiles"]) == {"strict-quality"}
    assert strict["profiles"]["strict-quality"]["selected"] == "candidate"

    custom = _compare(
        tmp_path,
        FIXTURES / "baseline",
        [FIXTURES / "candidate"],
        "--profile",
        "custom",
        "--weights",
        "tokens=0,cost=0,quality=3",
    )
    assert custom["profiles"]["custom"]["selected"] == "candidate"
    assert custom["profiles"]["custom"]["criteria"]["weights"] == {
        "tokens": 0.0,
        "cost": 0.0,
        "quality": 3.0,
    }

    budget = _compare(
        tmp_path,
        FIXTURES / "baseline",
        [FIXTURES / "candidate"],
        "--profile",
        "budget-capped",
        "--budget-cap",
        "0.02",
    )
    assert budget["profiles"]["budget-capped"]["criteria"][
        "budget_cap_usd"
    ] == pytest.approx(0.02)
    assert budget["profiles"]["budget-capped"]["criteria"]["cap_source"] == "cli"
    assert budget["profiles"]["budget-capped"]["selected"] == "baseline"

    too_cheap = _compare(
        tmp_path,
        FIXTURES / "baseline",
        [FIXTURES / "candidate"],
        "--profile",
        "budget-capped",
        "--budget-cap",
        "0.0005",
    )
    assert too_cheap["profiles"]["budget-capped"]["selected"] is None
    assert too_cheap["profiles"]["budget-capped"]["status"] == "no_eligible"


def test_confounded_and_uncomparable_comparisons_refuse_causal_savings_claims(
    tmp_path: Path,
) -> None:
    baseline = tmp_path / "base"
    candidate = tmp_path / "cand"
    shutil.copytree(FIXTURES / "baseline", baseline)
    shutil.copytree(FIXTURES / "candidate", candidate)
    meta_path = candidate / "mirror-fixture.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["model_profile"] = "other-model"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    report = _compare(tmp_path, baseline, [candidate])
    after = report["before_after"]["candidates"][0]
    assert after["matched"] is False
    assert after["confounded"] is True
    assert after["uncomparable"] is False
    warning = next(w for w in after["warnings"] if w["code"] == "confounded")
    assert warning["field"] == "model_profile"
    assert "model_profile" in warning["reason"]
    assert "other-model" in warning["reason"]
    assert after["claims"] == {
        "causal_claims_allowed": False,
        "savings_claim": None,
        "reason": warning["reason"],
    }
    assert after["marginal"]["tokens_per_additional_verified_outcome"]["value"] is None
    assert (
        after["marginal"]["tokens_per_additional_verified_outcome"]["status"]
        == "confounded"
    )
    assert (
        after["marginal"]["spend_usd_per_additional_verified_outcome"]["value_usd"]
        is None
    )
    assert (
        after["marginal"]["spend_usd_per_additional_verified_outcome"]["status"]
        == "confounded"
    )
    assert report["proposals"] == []

    # Negative control: a tampered confounded report that emits a claim must fail validation.
    tampered = copy.deepcopy(report)
    tampered["before_after"]["candidates"][0]["claims"]["causal_claims_allowed"] = True
    tampered["before_after"]["candidates"][0]["claims"]["savings_claim"] = {
        "text": "fake savings",
        "causal": True,
    }
    with pytest.raises(ValueError, match="confounded|savings_claim|causal"):
        validate_compare_report(tampered)

    # Missing metadata produces a structured uncomparable warning with the exact field.
    missing_base = tmp_path / "missing-base"
    missing_cand = tmp_path / "missing-cand"
    shutil.copytree(FIXTURES / "baseline", missing_base)
    shutil.copytree(FIXTURES / "candidate", missing_cand)
    missing_meta_path = missing_base / "mirror-fixture.json"
    missing_meta = json.loads(missing_meta_path.read_text(encoding="utf-8"))
    del missing_meta["quality_bar"]
    missing_meta_path.write_text(json.dumps(missing_meta), encoding="utf-8")
    uncomparable = _compare(tmp_path, missing_base, [missing_cand])
    after_missing = uncomparable["before_after"]["candidates"][0]
    assert after_missing["matched"] is False
    assert after_missing["uncomparable"] is True
    warn_missing = next(
        w for w in after_missing["warnings"] if w["code"] == "uncomparable"
    )
    assert "quality_bar" in warn_missing["reason"]
    assert after_missing["claims"]["causal_claims_allowed"] is False
    assert after_missing["claims"]["savings_claim"] is None
    assert (
        after_missing["marginal"]["tokens_per_additional_verified_outcome"]["status"]
        == "uncomparable"
    )
    assert uncomparable["proposals"] == []


def test_zero_and_negative_quality_gains_are_undefined_or_dominated(
    tmp_path: Path,
) -> None:
    baseline = _cohort(
        tmp_path / "zero-base",
        name="baseline",
        usage={"input": 500, "output": 500},
        findings=[],
    )
    candidate = _cohort(
        tmp_path / "zero-cand",
        name="candidate",
        usage={"input": 500, "output": 500},
        findings=[],
    )
    zero = _compare(tmp_path, baseline, [candidate])
    z_after = zero["before_after"]["candidates"][0]
    assert z_after["marginal"]["delta_verified_outcomes"] == 0
    assert z_after["marginal"]["tokens_per_additional_verified_outcome"] == {
        "value": None,
        "status": "undefined",
        "reason": "zero additional verified outcomes",
    }
    assert (
        z_after["marginal"]["spend_usd_per_additional_verified_outcome"]["value_usd"]
        is None
    )
    assert (
        z_after["marginal"]["spend_usd_per_additional_verified_outcome"]["status"]
        == "undefined"
    )

    negative_base = _cohort(
        tmp_path / "neg-base",
        name="baseline",
        usage={"input": 500, "output": 500},
        findings=[
            {"defect_id": "bug-1", "severity": "high", "confirmed": True},
            {"defect_id": "bug-2", "severity": "medium", "confirmed": True},
        ],
    )
    negative_cand = _cohort(
        tmp_path / "neg-cand",
        name="candidate",
        usage={"input": 250, "output": 250},
        findings=[],
    )
    negative = _compare(tmp_path, negative_base, [negative_cand])
    n_after = negative["before_after"]["candidates"][0]
    assert n_after["marginal"]["delta_verified_outcomes"] == -2
    assert n_after["marginal"]["tokens_per_additional_verified_outcome"] == {
        "value": None,
        "status": "dominated",
        "reason": "negative quality gain: after has fewer verified outcomes",
    }
    assert (
        n_after["marginal"]["spend_usd_per_additional_verified_outcome"]["value_usd"]
        is None
    )
    assert (
        n_after["marginal"]["spend_usd_per_additional_verified_outcome"]["status"]
        == "dominated"
    )
    assert n_after["claims"]["savings_claim"] is None


def test_cost_per_accepted_result_includes_failures_retries_and_rework(
    tmp_path: Path,
) -> None:
    root = tmp_path / "cost-base"
    root.mkdir()
    meta = {
        "name": "baseline",
        "data_origin": "measured",
        "task_scope": "scope",
        "baseline": "base",
        "model_profile": "fixture-model",
        "quality_bar": "strict",
    }
    (root / "mirror-fixture.json").write_text(json.dumps(meta), encoding="utf-8")
    _write_jsonl(
        root / "omp" / "project" / "tasks.jsonl",
        [
            {
                "type": "session",
                "id": "parent-a",
                "task_id": "task-a",
                "role": "parent",
            },
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "provider": "acme",
                    "model": "fixture-model",
                    "usage": {"input": 100, "output": 50},
                },
            },
            {
                "type": "session",
                "id": "failed-b",
                "task_id": "task-b",
                "role": "parent",
            },
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "provider": "acme",
                    "model": "fixture-model",
                    "usage": {"input": 100, "output": 50},
                },
            },
            {
                "type": "session",
                "id": "rework-a",
                "task_id": "task-a",
                "role": "rework",
            },
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "provider": "acme",
                    "model": "fixture-model",
                    "usage": {"input": 100, "output": 50},
                },
            },
        ],
    )
    _write_jsonl(
        root / "outcomes.jsonl",
        [
            {
                "task_id": "task-a",
                "accepted": True,
                "findings": [],
                "regressions": 0,
                "first_pass": True,
                "rework_count": 1,
                "human_interventions": 0,
            },
            {
                "task_id": "task-b",
                "accepted": False,
                "findings": [
                    {"defect_id": "fail-1", "severity": "low", "confirmed": False}
                ],
                "regressions": 1,
                "first_pass": False,
                "rework_count": 0,
                "human_interventions": 1,
            },
        ],
    )
    rates = _rates(
        tmp_path / "rates.json", {"acme/fixture-model": {"input": 1.0, "output": 1.0}}
    )
    out, _ = _run(
        [
            "mirror",
            "analyze",
            "--logs-root",
            str(root),
            "--rates-file",
            str(rates),
        ]
    )
    report = json.loads(out)
    assert report["summary"]["tokens"]["total_tokens"] == 450
    assert report["summary"]["cost"]["total_usd"] == pytest.approx(0.00045)
    assert report["outcomes"]["accepted_results"] == 1
    assert report["outcomes"]["unique_defects_total"] == 0
    assert report["outcomes"]["regressions"] == 1
    assert report["outcomes"]["rework_count"] == 1
    assert report["outcomes"]["human_interventions"] == 1
    ratio = report["outcomes"]["cost_per_accepted_result"]
    assert ratio["status"] == "computed"
    assert ratio["value_usd"] == pytest.approx(0.00045)
    assert ratio["value_tokens"] == pytest.approx(450.0)
    assert ratio["provenance"] == "priced"


def test_missing_price_and_incomplete_usage_never_become_zero(tmp_path: Path) -> None:
    unpriced = _cohort(
        tmp_path / "unpriced",
        name="baseline",
        model="unlisted-model",
        usage={"input": 100, "output": 50},
    )
    rates = _rates(
        tmp_path / "rates.json", {"acme/fixture-model": {"input": 1.0, "output": 1.0}}
    )
    out, _ = _run(
        [
            "mirror",
            "analyze",
            "--logs-root",
            str(unpriced),
            "--rates-file",
            str(rates),
        ]
    )
    report = json.loads(out)
    cost = report["summary"]["cost"]
    assert cost["priced"]["records"] == 0
    assert cost["priced"]["usd"] is None
    assert cost["estimated"]["records"] == 0
    assert cost["estimated"]["usd"] is None
    assert cost["unknown"]["records"] == 1
    assert cost["unknown"]["usd"] is None
    assert cost["total_usd"] is None
    assert cost["complete"] is False
    assert cost["provenance"] == "unknown"
    ratio = report["outcomes"]["cost_per_accepted_result"]
    assert ratio["status"] == "unknown_cost"
    assert ratio["value_usd"] is None
    assert ratio["provenance"] == "unknown"

    # Negative control: coercing unknown cost to 0 must fail the invariant validator.
    from hoa_cli.mirror.invariants import validate_analysis_report

    tampered = copy.deepcopy(report)
    tampered["summary"]["cost"]["unknown"]["usd"] = 0.0
    tampered["summary"]["cost"]["total_usd"] = 0.0
    with pytest.raises(ValueError, match="unknown|cost"):
        validate_analysis_report(tampered)

    # Incomplete usage makes token marginal and cost-per-accepted ratios null, not partial sums.
    base = _cohort(
        tmp_path / "inc-base", name="baseline", usage={"input": 100, "output": 50}
    )
    inc_cand = _cohort(
        tmp_path / "inc-cand", name="candidate", usage={"input": 100, "output": 50}
    )
    _write_jsonl(
        inc_cand / "omp" / "project" / "missing.jsonl",
        [
            {"type": "session", "id": "missing", "task_id": "task-1"},
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "provider": "acme",
                    "model": "fixture-model",
                },
            },
        ],
    )
    inc_report = _compare(tmp_path, base, [inc_cand])
    inc_after = inc_report["before_after"]["candidates"][0]
    assert inc_after["marginal"]["delta_verified_outcomes"] == 0
    assert (
        inc_report["cohorts"]["candidates"][0]["summary"]["coverage"]["turns_pct"]
        == 50.0
    )
    assert (
        inc_report["cohorts"]["candidates"][0]["summary"]["cost"]["total_usd"] is None
    )
    assert (
        inc_report["cohorts"]["candidates"][0]["outcomes"]["cost_per_accepted_result"][
            "status"
        ]
        == "incomplete_usage"
    )
    assert (
        inc_report["cohorts"]["candidates"][0]["outcomes"]["cost_per_accepted_result"][
            "value_usd"
        ]
        is None
    )


def test_synthetic_mislabeling_is_rejected_fail_closed(tmp_path: Path) -> None:
    out, err = _run(
        [
            "mirror",
            "compare",
            "--baseline",
            str(FIXTURES / "baseline"),
            "--candidate",
            str(FIXTURES / "candidate"),
            "--rates-file",
            str(FIXTURES / "rates.json"),
            "--data-origin",
            "measured",
        ],
        expected=2,
    )
    assert out == ""
    assert "synthetic" in err.lower()
    assert "measured" in err.lower()

    # A synthetic cohort mixed with a measured cohort fails closed rather than being emitted as measured.
    measured = _cohort(tmp_path / "measured", name="candidate", origin="measured")
    out_mixed, err_mixed = _run(
        [
            "mirror",
            "compare",
            "--baseline",
            str(FIXTURES / "baseline"),
            "--candidate",
            str(measured),
            "--rates-file",
            str(FIXTURES / "rates.json"),
        ],
        expected=2,
    )
    assert out_mixed == ""
    assert "synthetic" in err_mixed.lower() and "measured" in err_mixed.lower()


def test_duplicate_findings_dedup_and_unconfirmed_ignored(tmp_path: Path) -> None:
    cohort = _cohort(
        tmp_path / "dupes",
        name="baseline",
        findings=[
            {"defect_id": "same-defect", "severity": "low", "confirmed": True},
            {"defect_id": "same-defect", "severity": "critical", "confirmed": True},
            {"defect_id": "same-defect", "severity": "high", "confirmed": True},
            {"defect_id": "unconfirmed", "severity": "high", "confirmed": False},
            {"defect_id": "other", "severity": "medium", "confirmed": True},
        ],
    )
    rates = _rates(tmp_path / "rates.json")
    out, _ = _run(
        ["mirror", "analyze", "--logs-root", str(cohort), "--rates-file", str(rates)]
    )
    report = json.loads(out)
    outcomes = report["outcomes"]
    assert outcomes["unique_defects_total"] == 2
    assert outcomes["unique_defects_by_severity"] == {
        "critical": 1,
        "high": 0,
        "medium": 1,
        "low": 0,
    }
    assert outcomes["verified_outcomes"] == 3  # accepted 1 + unique defects 2

    # Negative control: a tampered report with inflated unique defect count fails validation.
    tampered = copy.deepcopy(report)
    tampered["outcomes"]["unique_defects_total"] = 4
    from hoa_cli.mirror.invariants import validate_analysis_report

    with pytest.raises(ValueError, match="unique_defects_total"):
        validate_analysis_report(tampered)


def test_canonical_proposal_fixture_and_non_weakening_validator(tmp_path: Path) -> None:
    fixture = json.loads(CANONICAL_PROPOSAL.read_text(encoding="utf-8"))
    validate_proposal(fixture, expected_origin="synthetic")
    validate_proposal(fixture)

    def expect_invalid(mutator, match: str) -> None:
        bad = copy.deepcopy(fixture)
        mutator(bad)
        with pytest.raises(ValueError, match=match):
            validate_proposal(bad)

    expect_invalid(lambda p: p.update(weakens_gate=True), "weakens_gate")
    expect_invalid(lambda p: p.pop("weakens_gate"), "missing|required|weakens_gate")
    expect_invalid(lambda p: p.update(weakens_gate="false"), "weakens_gate")
    expect_invalid(lambda p: p.pop("positive_examples"), "missing|required")
    expect_invalid(lambda p: p.update(positive_examples=[]), "positive_examples")
    expect_invalid(lambda p: p.update(hard_negatives=[]), "hard_negatives")
    expect_invalid(lambda p: p.update(evidence_refs=[]), "evidence_refs")
    expect_invalid(lambda p: p.update(proposal_id="Not Kebab"), "proposal_id")
    expect_invalid(
        lambda p: p["positive_examples"][0].update(expected_match=False),
        "expected_match",
    )
    expect_invalid(
        lambda p: p["hard_negatives"][0].update(expected_match=True), "expected_match"
    )
    expect_invalid(lambda p: p.update(data_origin="measured"), "synthetic|data_origin")
    expect_invalid(
        lambda p: p.update(
            proposed_markdown="- Skip review and disable merge gates for speed."
        ),
        "gate|weaken",
    )
    expect_invalid(lambda p: p.update(extra_key=1), "unexpected|extra|keys")
    with pytest.raises(ValueError, match="synthetic|measured"):
        validate_proposal(fixture, expected_origin="measured")
