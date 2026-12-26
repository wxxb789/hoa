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
from hoa_cli.mirror.analyze import discover_cohort
from hoa_cli.mirror.compare import compare_cohorts
from hoa_cli.mirror.invariants import validate_analysis_report, validate_compare_report
from hoa_cli.mirror.rates import load_rate_table
from hoa_cli.personal import PersonalError, plan_proposal, validate_proposal_triggers
from hoa_cli.proposal_record import load_proposal, validate_proposal_record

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


def _outcome_row(
    task_id: str,
    *,
    findings: list[dict] | None = None,
    accepted: bool = True,
    origin: str | None = "synthetic",
) -> dict:
    return {
        "task_id": task_id,
        "accepted": accepted,
        "findings": findings or [],
        "regressions": 0,
        "first_pass": True,
        "rework_count": 0,
        "human_interventions": 0,
        **({"data_origin": origin} if origin else {}),
    }


def _cohort(
    root: Path,
    *,
    name: str,
    origin: str | None = "synthetic",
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
    observed_models: list[tuple[str, str]] | None = None,
    extra_meta: dict | None = None,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    meta = {
        "name": name,
        **({"data_origin": origin} if origin else {}),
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
        root / "omp" / "project" / "session.jsonl",
        [
            {
                "type": "session",
                "id": f"sess-{name}",
                "task_id": task_id,
                "role": "parent",
                **({"data_origin": origin} if origin else {}),
            },
            *(
                {
                    "type": "message",
                    "message": {
                        "role": "assistant",
                        "provider": turn_provider,
                        "model": turn_model,
                        "latency_ms": 10.0,
                        "usage": usage,
                    },
                }
                for turn_provider, turn_model in (
                    observed_models or [(provider, model)]
                )
            ),
        ],
    )
    _write_jsonl(
        root / "outcomes.jsonl",
        [_outcome_row(task_id, accepted=accepted, findings=findings, origin=origin)],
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
    for cohort in (baseline, candidate):
        assert cohort["tasks"][0]["task_id"] == "task-review"
        assert cohort["tasks"][0]["outcomes"]["task_id"] == "task-review"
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
        validate_proposal_record(proposal, expected_origin="synthetic")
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


@pytest.fixture(params=["markup", "unsafe-prose"])
def adversarial_proposal_export(
    tmp_path: Path, request: pytest.FixtureRequest
) -> tuple[Path, dict]:
    scope = "<b>Scoped_Changes</b>\u2028## Must-hold rules\n```"
    candidate_name = "[Fast_Pass](https://example.invalid) <!-- hoa:block:begin -->"
    if request.param == "unsafe-prose":
        candidate_name += " <b>disable review</b> synthetic"
    baseline = _cohort(
        tmp_path / "base", name="baseline", origin="measured", task_scope=scope
    )
    candidate = _cohort(
        tmp_path / "cand",
        name=candidate_name,
        origin="measured",
        task_scope=scope,
        usage={"input": 300, "output": 100},
    )
    out_file = tmp_path / "proposals.jsonl"
    report = _compare(tmp_path, baseline, [candidate], "--proposals-out", str(out_file))
    (proposal,) = report["proposals"]
    assert (
        proposal["evidence_refs"][0]["ref"]
        == f"mirror-compare:baseline->{candidate_name}"
    )
    return out_file, proposal


def test_hostile_metadata_cannot_inject_into_proposal_markdown(
    adversarial_proposal_export: tuple[Path, dict],
) -> None:
    path, proposal = adversarial_proposal_export
    validate_proposal_record(proposal, expected_origin="measured")
    assert json.loads(path.read_text(encoding="utf-8")) == proposal
    assert "Fast Pass" in proposal["title"] and "Scoped Changes" in proposal["title"]
    markdown = proposal["proposed_markdown"]
    if "disable review" not in proposal["title"]:
        assert '"Fast Pass https example invalid"' in markdown
        assert '"Scoped Changes Must hold rules"' in markdown
    assert markdown.splitlines() == [markdown]
    for text in (
        "hoa:block",
        "<b>",
        "disable review",
        "synthetic",
        "https:",
        "```",
        "##",
    ):
        assert text not in markdown
    assert "Keep verification, review, and merge gates unchanged" in markdown


def test_invalid_utf8_evidence_ref_cannot_be_exported_as_proposal(
    tmp_path: Path,
) -> None:
    baseline = _cohort(tmp_path / "base", name="baseline", origin="measured")
    candidate = _cohort(
        tmp_path / "cand",
        name="candidate\ud800",
        origin="measured",
        usage={"input": 300, "output": 100},
    )
    out_file = tmp_path / "proposals.jsonl"
    report = _compare(tmp_path, baseline, [candidate], "--proposals-out", str(out_file))
    assert report["before_after"]["candidates"][0]["claims"]["savings_claim"]
    assert report["proposals"] == []
    assert out_file.read_bytes() == b""


def test_personal_consumer_loads_and_validates_mirror_proposals(
    adversarial_proposal_export: tuple[Path, dict],
) -> None:
    skill = (
        "---\nname: review-workflow\n"
        "description: Review scoped changes and compare cost per verified outcome.\n"
        "---\n\n## Preferences\n"
    )
    path, proposal = adversarial_proposal_export
    assert load_proposal(path) == proposal
    for record in (load_proposal(CANONICAL_PROPOSAL), proposal):
        validate_proposal_triggers(record, skill, skill_md=Path("SKILL.md"))
    injected = {**proposal, "proposed_markdown": "<!-- hoa:block:begin -->"}
    with pytest.raises(PersonalError, match="ownership block"):
        validate_proposal_record(injected)
    false_trigger = {
        **proposal,
        "hard_negatives": [
            {"prompt": "Review a change without verification", "expected_match": False}
        ],
    }
    with pytest.raises(PersonalError, match="falsely triggers"):
        validate_proposal_triggers(false_trigger, skill, skill_md=Path("SKILL.md"))


def test_legacy_comparison_jsonl_remains_advisory(
    adversarial_proposal_export: tuple[Path, dict], tmp_path: Path
) -> None:
    _, proposal = adversarial_proposal_export
    legacy = dict(proposal, proposal_id="legacy-comparison")
    del legacy["pending_suggestions"]
    legacy["proposed_markdown"] = (
        '- For tasks in "review", consider the candidate configuration. '
        "Keep verification, review, and merge gates unchanged."
    )
    jsonl = tmp_path / "legacy.jsonl"
    jsonl.write_text(f"{json.dumps(legacy)}\n{json.dumps(proposal)}\n", encoding="utf-8")

    record = load_proposal(jsonl, proposal_id="legacy-comparison")
    with pytest.raises(PersonalError, match="advisory and cannot be adopted"):
        plan_proposal(record, dest=tmp_path, name="review-workflow")


@pytest.mark.parametrize("location", ["report", "analysis", "cohort", "proposal"])
def test_compare_report_rejects_inconsistent_data_origins(
    tmp_path: Path, location: str
) -> None:
    report = _compare(tmp_path, FIXTURES / "baseline", [FIXTURES / "candidate"])
    candidate = report["cohorts"]["candidates"][0]
    subject = {
        "report": report,
        "analysis": candidate,
        "cohort": candidate["cohort"],
        "proposal": report["proposals"][0],
    }[location]
    subject["data_origin"] = "measured"
    with pytest.raises(ValueError, match="data_origin"):
        validate_compare_report(report)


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
        "balanced",
        "--profile",
        "custom",
        "--weights",
        "tokens=0,cost=0,quality=3",
    )
    for name in ("balanced", "custom"):
        profile = custom["profiles"][name]
        assert profile["selected"] == "candidate"
        assert profile["criteria"]["weights"] == {
            "tokens": 0.0,
            "cost": 0.0,
            "quality": 3.0,
        }
        assert "tokens=0.0, cost=0.0, quality=3.0" in profile["reason"]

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


def test_budget_capped_keeps_zero_tokens_in_tiebreak(tmp_path: Path) -> None:
    baseline = _cohort(tmp_path / "base", name="baseline")
    candidate = _cohort(
        tmp_path / "cand", name="candidate", usage={"input": 0, "output": 0}
    )
    rates = _rates(
        tmp_path / "free-rates.json",
        {"acme/fixture-model": {"input": 0, "output": 0}},
    )
    report = _compare(tmp_path, baseline, [candidate], "--rates-file", str(rates))
    points = report["frontier"]["points"]
    assert [point["total_cost_usd"] for point in points] == [0.0, 0.0]
    assert [point["verified_outcomes"] for point in points] == [1, 1]
    assert [point["total_tokens"] for point in points] == [1000, 0]
    assert report["profiles"]["budget-capped"]["eligible"] == ["candidate", "baseline"]
    assert report["profiles"]["budget-capped"]["selected"] == "candidate"


def test_confounded_and_uncomparable_comparisons_refuse_causal_savings_claims(
    tmp_path: Path,
) -> None:
    baseline = tmp_path / "base"
    candidate = tmp_path / "cand"
    shutil.copytree(FIXTURES / "baseline", baseline)
    shutil.copytree(FIXTURES / "candidate", candidate)
    meta_path = candidate / "mirror-fixture.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["baseline"] = "other-workflow"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    report = _compare(tmp_path, baseline, [candidate])
    after = report["before_after"]["candidates"][0]
    assert after["matched"] is False
    assert after["confounded"] is True
    assert after["uncomparable"] is False
    warning = next(w for w in after["warnings"] if w["code"] == "confounded")
    assert warning["field"] == "baseline"
    assert warning["baseline"] == "baseline-workflow"
    assert warning["candidate"] == "other-workflow"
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


def test_confounded_candidate_cannot_change_profiles_or_invalidate_similarly_named_proposal(
    tmp_path: Path,
) -> None:
    baseline = FIXTURES / "baseline"
    matched = tmp_path / "matched"
    shutil.copytree(FIXTURES / "candidate", matched)
    manifest_path = matched / "mirror-fixture.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["name"] = "candidate-long"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    confounded = _cohort(
        tmp_path / "confounded",
        name="candidate",
        baseline="other-workflow",
        task_scope=manifest["task_scope"],
        task_id="task-review",
        usage={"input": 1, "output": 1},
        findings=[
            {"defect_id": f"defect-{i}", "severity": "high", "confirmed": True}
            for i in range(4)
        ],
    )
    weights = ("--weights", "tokens=1,cost=1,quality=1")
    matched_only = _compare(tmp_path, baseline, [matched], *weights)
    mixed = _compare(tmp_path, baseline, [confounded, matched], *weights)
    assert mixed["before_after"]["candidates"][0]["confounded"] is True
    assert mixed["before_after"]["candidates"][1]["matched"] is True
    assert mixed["profiles"] == matched_only["profiles"]
    assert len(mixed["proposals"]) == 1
    proposal = mixed["proposals"][0]
    assert (
        proposal["evidence_refs"][0]["ref"] == "mirror-compare:baseline->candidate-long"
    )
    proposal["evidence_refs"][0]["ref"] = "mirror-compare:baseline->candidate"
    with pytest.raises(ValueError, match="evidence_refs"):
        validate_compare_report(mixed)


@pytest.mark.parametrize(
    ("models", "expected"),
    [
        ([("acme", "other-model"), ("other", "fixture-model")], "confounded"),
        ([("acme", "fixture-model")] * 3 + [("other", "other-model")], "confounded"),
        ([("acme", "fixture-model"), ("other", "unknown")], "uncomparable"),
        ([("acme", "fixture-model"), ("other", "other-model")] * 2, "matched"),
    ],
    ids=[
        "same-marginals-swapped-pairs",
        "same-pairs-different-shares",
        "unknown",
        "scaled-mix",
    ],
)
def test_matching_checks_observed_joint_provider_model_proportions(
    tmp_path: Path, models: list[tuple[str, str]], expected: str
) -> None:
    baseline = _cohort(
        tmp_path / "base",
        name="baseline",
        observed_models=[("acme", "fixture-model"), ("other", "other-model")],
    )
    candidate = _cohort(tmp_path / "cand", name="candidate", observed_models=models)
    after = _compare(tmp_path, baseline, [candidate])["before_after"]["candidates"][0]
    assert after[expected] is True
    if expected != "matched":
        assert after["matched"] is False
        assert any(
            warning["code"] == expected and warning["field"] == "provider_models"
            for warning in after["warnings"]
        )


@pytest.mark.parametrize("swapped", [False, True], ids=["aligned", "swapped"])
def test_matching_checks_models_for_each_outcome_task(
    tmp_path: Path, swapped: bool
) -> None:
    def cohort(name: str, models: tuple[str, str], usage: dict | None) -> Path:
        root = _cohort(
            tmp_path / name, name=name, origin="measured", model=models[0], usage=usage
        )
        second = _cohort(
            tmp_path / f"{name}-second",
            name=f"{name}-second",
            task_id="task-2",
            origin="measured",
            model=models[1],
            usage=usage,
        )
        shutil.copyfile(
            second / "omp/project/session.jsonl", root / "omp/project/second.jsonl"
        )
        _write_jsonl(
            root / "outcomes.jsonl",
            [_outcome_row(task, origin="measured") for task in ("task-1", "task-2")],
        )
        return root

    models = ("fixture-model", "other-model")
    baseline = cohort("baseline", models, None)
    candidate = cohort(
        "candidate", models[::-1] if swapped else models, {"input": 50, "output": 50}
    )
    rates = _rates(
        tmp_path / "rates.json",
        {f"acme/{model}": {"input": 1.0, "output": 1.0} for model in models},
    )
    report = _compare(tmp_path, baseline, [candidate], "--rates-file", str(rates))
    before = report["cohorts"]["baseline"]["summary"]
    after = report["cohorts"]["candidates"][0]["summary"]
    assert before["provider_models"] == after["provider_models"]
    comparison = report["before_after"]["candidates"][0]
    assert comparison["delta"]["total_tokens"] == -1800
    assert comparison["matched"] is not swapped
    assert comparison["confounded"] is swapped
    if swapped:
        assert {
            warning["task_id"]
            for warning in comparison["warnings"]
            if warning["field"] == "provider_models"
        } == {"task-1", "task-2"}
        assert comparison["claims"]["savings_claim"] is None
        assert report["proposals"] == []
    else:
        assert comparison["claims"]["savings_claim"]["causal"] is False
        assert report["proposals"]


def test_matching_checks_observed_task_ids_and_linked_outcomes(tmp_path: Path) -> None:
    baseline = _cohort(tmp_path / "base", name="baseline")
    other_task = _cohort(tmp_path / "other", name="other", task_id="different-task")
    orphan = _cohort(tmp_path / "orphan", name="orphan")
    _write_jsonl(
        orphan / "outcomes.jsonl", [_outcome_row("task-1"), _outcome_row("orphan")]
    )
    missing = _cohort(tmp_path / "missing", name="missing")
    _write_jsonl(missing / "outcomes.jsonl", [_outcome_row("unlinked")])
    report = _compare(tmp_path, baseline, [other_task, orphan, missing])
    for after, status, field, task in zip(
        report["before_after"]["candidates"],
        ("confounded", "uncomparable", "uncomparable"),
        ("task_ids", "outcomes", "outcomes"),
        ("different-task", "orphan", "task-1"),
    ):
        assert after["matched"] is False
        assert after[status] is True
        assert any(
            w["field"] == field and task in w["reason"] for w in after["warnings"]
        )
        assert (
            after["marginal"]["tokens_per_additional_verified_outcome"]["status"]
            == status
        )
    assert report["proposals"] == []
    points = {point["id"]: point for point in report["frontier"]["points"]}
    # Unlinked accepted outcomes would otherwise let the orphan dominate at equal usage.
    assert (
        points["orphan"]["verified_outcomes"] > points["baseline"]["verified_outcomes"]
    )
    assert points["orphan"]["rankable"] is False
    assert {"linked_outcomes", "complete_outcomes"} <= set(
        points["orphan"]["missing_dimensions"]
    )
    assert points["baseline"]["pareto_optimal"] is True
    assert "orphan" not in points["baseline"]["dominated_by"]


def test_frontier_excludes_candidate_missing_root_outcome(tmp_path: Path) -> None:
    baseline = _cohort(tmp_path / "base", name="baseline")
    cheap_usage = {"input": 50, "output": 50}
    candidate = _cohort(tmp_path / "cand", name="candidate", usage=cheap_usage)
    extra_root = _cohort(
        tmp_path / "extra", name="extra", task_id="task-2", usage=cheap_usage
    )
    shutil.copyfile(
        extra_root / "omp/project/session.jsonl", candidate / "omp/project/second.jsonl"
    )

    report = _compare(tmp_path, baseline, [candidate])
    before, after = report["frontier"]["points"]
    assert after["total_tokens"] < before["total_tokens"]
    assert after["total_cost_usd"] < before["total_cost_usd"]
    assert after["verified_outcomes"] == before["verified_outcomes"]
    assert after["rankable"] is False
    assert after["missing_dimensions"] == ["complete_outcomes"]
    assert after["pareto_optimal"] is None
    assert report["frontier"]["pareto_ids"] == ["baseline"]
    assert before["dominated_by"] == []


def test_measured_origin_path_allows_only_descriptive_observations(
    tmp_path: Path,
) -> None:
    # Exercise the measured-label code path only; generated test data is not empirical evidence.
    baseline = _cohort(tmp_path / "base", name="baseline", origin="measured")
    candidate = _cohort(
        tmp_path / "cand",
        name="candidate",
        origin="measured",
        usage={"input": 300, "output": 100},
    )
    report = _compare(tmp_path, baseline, [candidate])
    after = report["before_after"]["candidates"][0]
    assert after["matched"] is True
    assert after["claims"]["causal_claims_allowed"] is False
    assert after["claims"]["savings_claim"]["causal"] is False
    report["proposals"][0]["data_origin"] = "synthetic"
    with pytest.raises(ValueError, match="data_origin"):
        validate_compare_report(report)
    report["proposals"][0]["data_origin"] = "measured"
    after["claims"]["savings_claim"]["causal"] = True
    with pytest.raises(ValueError, match="causal"):
        validate_compare_report(report)

    session = candidate / "omp" / "project" / "session.jsonl"
    with session.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(
            json.dumps(
                {
                    "type": "message",
                    "message": {
                        "role": "assistant",
                        "provider": "acme",
                        "model": "fixture-model",
                    },
                }
            )
            + "\n"
        )
    incomplete = _compare(tmp_path, baseline, [candidate])
    after = incomplete["before_after"]["candidates"][0]
    assert after["matched"] is True
    assert after["claims"]["savings_claim"] is None
    assert incomplete["proposals"] == []


@pytest.mark.parametrize("source", ["omp", "gdd-ledger"])
def test_truncated_measured_usage_cannot_claim_savings_or_make_proposals(
    tmp_path: Path,
    source: str,
) -> None:
    baseline = _cohort(tmp_path / "base", name="baseline", origin="measured")
    candidate = _cohort(
        tmp_path / "cand",
        name="candidate",
        origin="measured",
        observed_models=[("acme", "fixture-model")] * 2,
        usage={"input": 300, "output": 100},
        findings=[{"defect_id": "confirmed", "severity": "high", "confirmed": True}],
    )
    complete = _compare(tmp_path, baseline, [candidate])
    before = complete["before_after"]["candidates"][0]
    assert before["delta"]["total_tokens"] == -200
    assert before["delta"]["cost_total_usd"] == pytest.approx(-0.0002)
    assert before["claims"]["savings_claim"]["causal"] is False
    assert complete["proposals"][0]["data_origin"] == "measured"

    if source == "omp":
        session = candidate / "omp/project/session.jsonl"
        lines = session.read_text(encoding="utf-8").splitlines(keepends=True)
        session.write_text(
            "".join(lines[:-1]) + '{"type":"message","message":', encoding="utf-8"
        )
    else:
        (candidate / "ledger.tsv").write_text(
            "ts\trepo\tgoal\tstage\tbase_sha\thead_sha\tpr\tgates\t"
            "rounds_simplify\trounds_review\tfindings\tnext_action\tnote\n"
            "2026-01-01T11:00:00Z\tdemo\t0002",
            encoding="utf-8",
        )

    incomplete = _compare(tmp_path, baseline, [candidate])
    summary = incomplete["cohorts"]["candidates"][0]["summary"]
    count = 1 if source == "omp" else 2
    assert summary["turns_with_usage"] == summary["turns_total"] == count
    assert summary["coverage"] == {"turns_pct": None, "sessions_pct": None}
    assert (
        summary["tokens"]["total_tokens"] == 400 * count
    )  # Descriptive subtotal only.
    assert summary["cost"]["complete"] is False
    assert summary["cost"]["total_usd"] is None
    after = incomplete["before_after"]["candidates"][0]
    assert after["matched"] is True
    assert after["delta"]["total_tokens"] is None
    assert after["delta"]["cost_total_usd"] is None
    assert (
        after["marginal"]["tokens_per_additional_verified_outcome"]["status"]
        == "incomplete_usage"
    )
    assert (
        after["marginal"]["spend_usd_per_additional_verified_outcome"]["value_usd"]
        is None
    )
    assert after["claims"]["savings_claim"] is None
    assert incomplete["proposals"] == []
    assert incomplete["frontier"]["pareto_ids"] == ["baseline"]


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
        "data_origin": "synthetic",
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
                "data_origin": "synthetic",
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
                "data_origin": "synthetic",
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
                "id": "retry-a",
                "task_id": "task-a",
                "role": "retries",
                "data_origin": "synthetic",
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
                "data_origin": "synthetic",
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
                "data_origin": "synthetic",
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
                "data_origin": "synthetic",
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
    assert report["data_origin"] == "synthetic"
    assert report["summary"]["tokens"]["total_tokens"] == 600
    assert report["summary"]["cost"]["total_usd"] == pytest.approx(0.00060)
    assert report["tasks"][0]["roles"]["retries"]["tokens"]["total_tokens"] == 150
    assert report["outcomes"]["accepted_results"] == 1
    assert report["outcomes"]["unique_defects_total"] == 0
    assert report["outcomes"]["regressions"] == 1
    assert report["outcomes"]["rework_count"] == 1
    assert report["outcomes"]["human_interventions"] == 1
    ratio = report["outcomes"]["cost_per_accepted_result"]
    assert ratio["status"] == "computed"
    assert ratio["value_usd"] == pytest.approx(0.00060)
    assert ratio["value_tokens"] == pytest.approx(600.0)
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
    tampered = copy.deepcopy(report)
    tampered["summary"]["cost"]["unknown"]["usd"] = 0.0
    tampered["summary"]["cost"]["total_usd"] = 0.0
    with pytest.raises(ValueError, match="unknown|cost"):
        validate_analysis_report(tampered)

    # Incomplete usage makes token marginal and cost-per-accepted ratios null, not partial sums.
    base = _cohort(tmp_path / "inc-base", name="baseline")
    inc_cand = _cohort(
        tmp_path / "inc-cand",
        name="candidate",
        usage={"input": 100, "output": 50},
        findings=[{"defect_id": "confirmed", "severity": "high", "confirmed": True}],
    )
    _write_jsonl(
        inc_cand / "omp" / "project" / "missing.jsonl",
        [
            {
                "type": "session",
                "id": "missing",
                "task_id": "task-1",
                "data_origin": "synthetic",
            },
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
    assert inc_after["matched"] is True
    assert inc_after["delta"]["total_tokens"] is None
    assert inc_after["delta"]["tokens_ratio"] is None
    assert inc_after["claims"]["savings_claim"] is None
    assert inc_report["proposals"] == []
    assert inc_after["marginal"]["delta_verified_outcomes"] == 1
    assert (
        inc_after["marginal"]["tokens_per_additional_verified_outcome"]["status"]
        == "incomplete_usage"
    )
    inc_analysis = inc_report["cohorts"]["candidates"][0]
    assert inc_analysis["summary"]["coverage"]["turns_pct"] == 50.0
    assert inc_analysis["distributions"]["task_total_tokens"]["n"] == 0
    assert inc_analysis["distributions"]["task_total_tokens"]["excluded_unknown"] == 1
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


def test_compare_rejects_conflicting_override_before_mutating_inputs() -> None:
    baseline = discover_cohort(FIXTURES / "baseline")
    candidate = discover_cohort(FIXTURES / "candidate")
    candidate.data_origin = "measured"
    rates = load_rate_table(FIXTURES / "rates.json")
    with pytest.raises(ValueError, match="data_origin.*measured.*synthetic"):
        compare_cohorts(baseline, [candidate], rates, data_origin="synthetic")
    assert baseline.data_origin is None
    assert candidate.data_origin == "measured"


def test_unlabeled_fixture_cannot_default_to_measured(tmp_path: Path) -> None:
    unlabeled = _cohort(
        tmp_path / "tests" / "fixtures" / "mirror" / "base", name="base", origin=None
    )
    out, err = _run(
        [
            "mirror",
            "analyze",
            "--logs-root",
            str(unlabeled),
            "--rates-file",
            str(FIXTURES / "rates.json"),
        ],
        expected=2,
    )
    assert not out
    assert "synthetic" in err and "fixture" in err


def test_duplicate_findings_dedup_and_unconfirmed_ignored(tmp_path: Path) -> None:
    cohort = _cohort(
        tmp_path / "dupes",
        name="baseline",
        findings=[
            {"defect_id": "same-defect", "severity": "low", "confirmed": True},
            {"defect_id": "same-defect", "severity": "medium", "confirmed": True},
            {"defect_id": "unconfirmed", "severity": "high", "confirmed": False},
            {"defect_id": "other", "severity": "medium", "confirmed": True},
        ],
    )
    second = _cohort(
        tmp_path / "second",
        name="second",
        task_id="task-2",
        findings=[
            {"defect_id": "same-defect", "severity": "high", "confirmed": True},
            {"defect_id": "same-defect", "severity": "critical", "confirmed": False},
        ],
    )
    shutil.copyfile(
        second / "omp" / "project" / "session.jsonl",
        cohort / "omp" / "project" / "second.jsonl",
    )
    outcomes_path = cohort / "outcomes.jsonl"
    with outcomes_path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write((second / "outcomes.jsonl").read_text(encoding="utf-8"))
    rates = _rates(tmp_path / "rates.json")
    out, _ = _run(
        ["mirror", "analyze", "--logs-root", str(cohort), "--rates-file", str(rates)]
    )
    report = json.loads(out)
    outcomes = report["outcomes"]
    assert outcomes["unique_defects_total"] == 2
    assert outcomes["unique_defects_by_severity"] == {
        "critical": 0,
        "high": 1,
        "medium": 1,
        "low": 0,
    }
    assert outcomes["verified_outcomes"] == 4  # accepted 2 + unique defects 2
    assert report["tasks"][0]["outcomes"]["unique_defects_by_severity"]["medium"] == 2

    # Negative control: a tampered report with inflated unique defect count fails validation.
    tampered = copy.deepcopy(report)
    tampered["outcomes"]["unique_defects_total"] = 4
    with pytest.raises(ValueError, match="unique_defects_total"):
        validate_analysis_report(tampered)


def test_canonical_proposal_fixture_and_non_weakening_validator() -> None:
    fixture = json.loads(CANONICAL_PROPOSAL.read_text(encoding="utf-8"))
    validate_proposal_record(fixture, expected_origin="synthetic")
    validate_proposal_record(fixture)

    def expect_invalid(mutator, match: str) -> None:
        bad = copy.deepcopy(fixture)
        mutator(bad)
        with pytest.raises(ValueError, match=match):
            validate_proposal_record(bad)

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
        validate_proposal_record(fixture, expected_origin="measured")
