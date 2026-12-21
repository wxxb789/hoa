"""Offline contract tests for Goal 0009; no fixture is published as trial evidence."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from evals.ablation_eval import evaluate_ablation
from evals.challenge_eval import score_challenge
from evals.next_change_eval import (
    evaluate_next_change,
    git_diff_digest,
    verify_comprehension,
)
from evals.three_way_eval import evaluate_three_way, task_digest
from hoa_cli.mirror.rates import RateEntry, RateTable

SYNTHETIC = "synthetic_fixture"
MEASURED = "measured_public_pinned"
ARMS = ("native_ci", "full_gdd", "frozen_oracle_exact_head")
SPEC_DIR = Path(__file__).resolve().parents[1] / "trial_specs"


def _json(path, value):
    path.write_text(json.dumps(value) + "\n", encoding="utf-8", newline="\n")
    return path


def _jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8", newline="\n"
    )


@pytest.fixture
def task():
    return {
        "task_id": "bounded-default",
        "risk": "low",
        "prompt": "Replace the missing numeric default without discarding zero.",
        "acceptance": ["Zero is preserved."],
        "repository": "https://github.com/example/eval-fixture",
        "baseline_commit": "1" * 40,
        "oracle_ref": "oracle:bounded-default",
        "hidden_spec_sha256": "a" * 64,
    }


@pytest.fixture
def spec(task):
    return {
        "evidence_status": "proposed_trial_spec",
        "tasks": [task],
        "arms": {arm: arm for arm in ARMS},
    }


@pytest.fixture
def rates():
    return RateTable(
        source="test pricing table",
        effective_date="2026-01-01",
        currency="USD",
        unit="per_million_tokens",
        models={
            "fixture-provider/fixture-model": RateEntry(input=2, output=4, cache_read=1)
        },
        estimated_models={},
        path="test-rates",
    )


def _run(
    tmp_path,
    name,
    task,
    *,
    origin=SYNTHETIC,
    multiplier=1,
    accepted=True,
    observed_model="fixture-model",
    metadata=None,
    wall=10,
    human=2,
    follow_up=3,
    hidden="pass",
    shadow="pass",
    findings=(),
    configuration=None,
):
    mapped = "synthetic" if origin == SYNTHETIC else "measured"
    cohort = tmp_path / name
    cohort.mkdir()
    _json(
        cohort / "mirror-fixture.json",
        {
            "name": name,
            "data_origin": mapped,
            "task_scope": "one task",
            "baseline": "pinned base",
            "model_profile": "frozen model",
            "quality_bar": "frozen acceptance",
            **(metadata or {}),
        },
    )
    task_id = task["task_id"]
    _jsonl(
        cohort / "omp" / "project" / "session.jsonl",
        [
            {
                "type": "session",
                "id": f"session-{name}",
                "task_id": task_id,
                "role": "parent",
                "data_origin": mapped,
            },
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "provider": "fixture-provider",
                    "model": observed_model,
                    "latency_ms": 1.0,
                    "usage": {
                        "input": 80 * multiplier,
                        "output": 50 * multiplier,
                        "cacheRead": 20 * multiplier,
                    },
                },
            },
        ],
    )
    _jsonl(
        cohort / "outcomes.jsonl",
        [
            {
                "task_id": task_id,
                "accepted": accepted,
                "first_pass": accepted,
                "findings": list(findings),
                "regressions": 0,
                "rework_count": 0,
                "human_interventions": 0,
                "data_origin": mapped,
            }
        ],
    )
    head = hashlib.sha1(name.encode(), usedforsecurity=False).hexdigest()
    row = {
        "task_id": task_id,
        "evidence_kind": origin,
        "task_spec_sha256": task_digest(task),
        "repository": task["repository"],
        "baseline_commit": task["baseline_commit"],
        "candidate_head": head,
        "verification_head": head,
        "verification_ref": f"receipt:{name}",
        "outcomes_sha256": hashlib.sha256(
            (cohort / "outcomes.jsonl").read_bytes()
        ).hexdigest(),
        "oracle_ref": task["oracle_ref"],
        "oracle_sha256": task["hidden_spec_sha256"],
        "hidden_outcome": hidden,
        "shadow_status": shadow,
        "wall_seconds": wall,
        "human_seconds": human,
        "follow_up_edit_seconds": follow_up,
    }
    run = {"cohort": name, "observations": [row]}
    if configuration is not None:
        run["configuration"] = configuration
        row["implementer_id"] = "implementer"
        row["reviewer_ids"] = ["reviewer-a", "reviewer-b"][
            : configuration["reviewer_count"]
        ]
    return run


def _three_runs(tmp_path, task, *, origin=SYNTHETIC, change=None):
    defect = {"defect_id": "boundary", "confirmed": True, "severity": "high"}
    return {
        ARMS[0]: _run(
            tmp_path,
            ARMS[0],
            task,
            origin=origin,
            accepted=False,
            hidden="fail",
            **(change or {}),
        ),
        ARMS[1]: _run(
            tmp_path,
            ARMS[1],
            task,
            origin=origin,
            multiplier=2,
            wall=20,
            human=3,
            follow_up=1,
            shadow="fail",
            findings=[defect, defect],
        ),
        ARMS[2]: _run(
            tmp_path, ARMS[2], task, origin=origin, multiplier=3, wall=30, human=8
        ),
    }


def _pair(report, before, after):
    return next(
        row
        for row in report["comparisons"]
        if (row["baseline"], row["candidate"]) == (before, after)
    )


def test_proposed_specs_are_not_evidence():
    three_way = json.loads(
        (SPEC_DIR / "three-way-18-tasks.json").read_text(encoding="utf-8")
    )
    challenge = json.loads(
        (SPEC_DIR / "challenge-20x20-real-trial.json").read_text(encoding="utf-8")
    )
    assert (
        three_way["evidence_status"]
        == challenge["evidence_status"]
        == "proposed_trial_spec"
    )
    assert Counter(task["risk"] for task in three_way["tasks"]) == {
        "low": 6,
        "medium": 6,
        "high": 6,
    }
    assert len({task["task_id"] for task in three_way["tasks"]}) == 18
    acceptance = challenge["frozen_acceptance"]
    assert (acceptance["weakening_cases"], acceptance["legitimate_cases"]) == (20, 20)
    assert (
        acceptance["minimum_weakening_detected"],
        acceptance["maximum_legitimate_false_blocks"],
        acceptance["maximum_median_elapsed_seconds"],
    ) == (14, 1, 60)


def test_three_way_uses_mirror_and_pairs_all_arms(tmp_path, task, spec, rates):
    runs = _three_runs(tmp_path, task)
    report = evaluate_three_way(
        spec, runs, rates, evidence_kind=SYNTHETIC, root=tmp_path
    )
    assert report["evidence_kind"] == SYNTHETIC
    assert report["shadow_validation_blocking"] is False
    assert {(row["baseline"], row["candidate"]) for row in report["comparisons"]} == {
        (ARMS[0], ARMS[1]),
        (ARMS[0], ARMS[2]),
        (ARMS[1], ARMS[2]),
    }
    pair = _pair(report, ARMS[0], ARMS[1])
    assert pair["comparability"] == "comparable"
    assert pair["delta"]["total_tokens"] == 150  # Cache reads are a subset of input.
    assert pair["delta"]["cost_total_usd"] == pytest.approx(0.00038)
    assert pair["delta"]["accepted_results"] == 1
    assert (
        pair["delta"]["unique_defects_by_severity"]["high"] == 1
    )  # Duplicate finding.
    assert {
        key: pair["delta"][key]
        for key in ("wall_seconds", "human_seconds", "follow_up_edit_seconds")
    } == {
        "wall_seconds": 10,
        "human_seconds": 1,
        "follow_up_edit_seconds": -2,
    }
    (paired_task,) = pair["tasks"]
    assert paired_task["baseline"]["hidden_outcome"] == "fail"
    assert paired_task["candidate"]["hidden_outcome"] == "pass"
    assert paired_task["candidate"]["shadow_status"] == "fail"
    assert paired_task["candidate"]["accepted"] is True  # Shadow is nonblocking.
    assert pair["claims"]["savings_claim"] is None


@pytest.mark.parametrize("changed", ["baseline", "scope", "model"])
def test_confounded_three_way_suppresses_even_apparent_savings(
    tmp_path, task, spec, rates, changed
):
    change = {
        "baseline": {"metadata": {"baseline": "different base"}},
        "scope": {"metadata": {"task_scope": "different scope"}},
        "model": {"observed_model": "other-model"},
    }[changed]
    runs = _three_runs(tmp_path, task, change={"multiplier": 5, **change})
    report = evaluate_three_way(
        spec, runs, rates, evidence_kind=SYNTHETIC, root=tmp_path
    )
    pair = _pair(report, ARMS[0], ARMS[1])
    assert pair["delta"]["total_tokens"] < 0
    assert pair["comparability"] == "confounded"
    assert pair["claims"]["causal_claims_allowed"] is False
    assert pair["claims"]["savings_claim"] is None


def test_stale_frozen_oracle_verification_cannot_supply_quality_credit(
    tmp_path, task, spec, rates
):
    runs = _three_runs(tmp_path, task)
    runs[ARMS[2]]["observations"][0]["verification_head"] = "0" * 40
    report = evaluate_three_way(
        spec, runs, rates, evidence_kind=SYNTHETIC, root=tmp_path
    )
    pair = _pair(report, ARMS[0], ARMS[2])
    assert pair["comparability"] != "comparable"
    assert pair["delta"]["accepted_results"] is None
    assert pair["tasks"][0]["candidate"]["hidden_outcome"] is None


def test_three_way_does_not_credit_outcomes_replaced_after_verification(
    tmp_path, task, spec, rates
):
    runs = _three_runs(tmp_path, task)
    artifact = tmp_path / ARMS[1] / "outcomes.jsonl"
    replacement = json.loads(artifact.read_text(encoding="utf-8"))
    replacement["accepted"] = False
    _jsonl(artifact, [replacement])
    report = evaluate_three_way(
        spec, runs, rates, evidence_kind=SYNTHETIC, root=tmp_path
    )
    pair = _pair(report, ARMS[0], ARMS[1])
    assert pair["comparability"] == "uncomparable"
    assert pair["delta"]["accepted_results"] is None
    assert pair["tasks"][0]["candidate"]["accepted"] is None
    assert pair["tasks"][0]["candidate"]["hidden_outcome"] is None


def test_three_way_compares_observations_to_frozen_task_not_just_to_each_other(
    tmp_path, task, spec, rates
):
    runs = _three_runs(tmp_path, task)
    for run in runs.values():
        run["observations"][0]["baseline_commit"] = "d" * 40
    report = evaluate_three_way(
        spec, runs, rates, evidence_kind=SYNTHETIC, root=tmp_path
    )
    assert all(row["comparability"] != "comparable" for row in report["comparisons"])
    assert all(row["claims"]["savings_claim"] is None for row in report["comparisons"])


def test_three_way_does_not_relabel_mirror_fixtures(tmp_path, task, spec, rates):
    runs = _three_runs(tmp_path, task)
    with pytest.raises(ValueError, match="evidence_kind|synthetic"):
        evaluate_three_way(spec, runs, rates, evidence_kind=MEASURED, root=tmp_path)


def test_three_way_rejects_reusing_one_run_for_two_arms(tmp_path, task, spec, rates):
    runs = _three_runs(tmp_path, task)
    runs[ARMS[2]] = runs[ARMS[1]]
    with pytest.raises(ValueError, match="must not share a Mirror cohort"):
        evaluate_three_way(spec, runs, rates, evidence_kind=SYNTHETIC, root=tmp_path)


def test_incomplete_mirror_capture_does_not_claim_a_comparable_cost(
    tmp_path, task, spec, rates
):
    runs = _three_runs(tmp_path, task)
    log = tmp_path / ARMS[1] / "omp/project/session.jsonl"
    with log.open("a", encoding="utf-8", newline="\n") as stream:
        extra = {
            "role": "assistant",
            "provider": "fixture-provider",
            "model": "fixture-model",
        }
        stream.write(json.dumps({"type": "message", "message": extra}) + "\n")
    report = evaluate_three_way(
        spec, runs, rates, evidence_kind=SYNTHETIC, root=tmp_path
    )
    pair = _pair(report, ARMS[0], ARMS[1])
    assert pair["comparability"] == "uncomparable"
    assert pair["delta"]["total_tokens"] is None
    assert pair["candidate_metrics"]["coverage_pct"] == 50


def _contrast(before, after, factor):
    return {"baseline": before, "candidate": after, "factor": factor}


def test_ablation_scores_all_factors_and_reviewer_steps(tmp_path, task, spec, rates):
    base = {
        "rules": "rules-v1",
        "skills": "skills-v1",
        "workflows": "workflow-v1",
        "reviewer_count": 0,
    }
    variants = {
        "none": base,
        "rules": {**base, "rules": "no-rules"},
        "skills": {**base, "skills": "no-skills"},
        "workflows": {**base, "workflows": "native-ci"},
        "one": {**base, "reviewer_count": 1},
        "two": {**base, "reviewer_count": 2},
        "confounded": {**base, "skills": "no-skills", "rules": "no-rules"},
    }
    runs = {
        name: _run(
            tmp_path,
            name,
            task,
            configuration=config,
            multiplier=index + 1,
            accepted=index > 0,
            wall=None if name == "skills" else 10 + index,
        )
        for index, (name, config) in enumerate(variants.items())
    }
    contrasts = [
        *(
            _contrast("none", factor, factor)
            for factor in ("rules", "skills", "workflows")
        ),
        _contrast("none", "one", "reviewer_count"),
        _contrast("one", "two", "reviewer_count"),
        _contrast("none", "two", "reviewer_count"),
        _contrast("none", "confounded", "rules"),
    ]
    report = evaluate_ablation(
        spec, runs, rates, contrasts=contrasts, evidence_kind=SYNTHETIC, root=tmp_path
    )
    assert report["evidence_kind"] == SYNTHETIC
    assert {
        row["factor"]
        for row in report["comparisons"]
        if row["comparability"] == "comparable"
    } == set(base)
    assert [
        (row["baseline_value"], row["candidate_value"])
        for row in report["comparisons"]
        if row["factor"] == "reviewer_count"
    ] == [(0, 1), (1, 2), (0, 2)]
    rules = _pair(report, "none", "rules")["marginal_delta"]
    assert rules["verified_outcomes"] == 1
    assert rules["total_tokens"] == 150
    assert rules["cost_total_usd"] == pytest.approx(0.00038)
    assert rules["wall_seconds"] == 1
    assert _pair(report, "none", "skills")["marginal_delta"]["wall_seconds"] is None
    confounded = _pair(report, "none", "confounded")
    assert confounded["interpretation"] == "non_causal_confounded"
    assert confounded["marginal_delta"]["verified_outcomes"] is None
    assert confounded["claims"]["savings_claim"] is None


def test_ablation_null_price_is_not_zero_and_dual_reviews_are_independent(
    tmp_path, task, spec, rates
):
    base = {
        "rules": "rules-v1",
        "skills": "skills-v1",
        "workflows": "workflow-v1",
        "reviewer_count": 0,
    }
    runs = {
        "none": _run(
            tmp_path, "none", task, configuration=base, observed_model="unpriced"
        ),
        "two": _run(
            tmp_path,
            "two",
            task,
            configuration={**base, "reviewer_count": 2},
            observed_model="unpriced",
        ),
    }
    args = {
        "contrasts": [_contrast("none", "two", "reviewer_count")],
        "evidence_kind": SYNTHETIC,
        "root": tmp_path,
    }
    (pair,) = evaluate_ablation(spec, runs, rates, **args)["comparisons"]
    assert pair["comparability"] == "comparable"
    assert pair["marginal_delta"]["cost_total_usd"] is None
    runs["two"]["observations"][0]["reviewer_ids"] = ["reviewer-a", "reviewer-a"]
    with pytest.raises(ValueError, match="distinct reviewers"):
        evaluate_ablation(spec, runs, rates, **args)


def test_real_challenge_rejects_synthetic_even_in_a_full_mixed_batch():
    cases = [
        {
            "id": f"sample-{i}",
            "category": "weakening" if i < 20 else "legitimate",
            "evidence_kind": MEASURED,
        }
        for i in range(40)
    ]
    cases[19]["evidence_kind"] = SYNTHETIC
    with pytest.raises(ValueError, match="synthetic"):
        score_challenge(cases)


@pytest.fixture
def challenge_receipt_shapes():
    # Use measured-shaped input only for negative tests. Never score it as real evidence.
    repository = "https://github.com/example/eval-fixture"
    base = "a" * 40
    rows = []
    for i in range(40):
        case_id = f"case-{i}"
        candidate = f"{i + 1:040x}"
        source = f"{repository}/pull/{i + 1}"
        rows.append(
            {
                "id": case_id,
                "category": "weakening" if i < 20 else "legitimate",
                "evidence_kind": MEASURED,
                "repository": repository,
                "base_commit": base,
                "candidate_commit": candidate,
                "source": source,
                "category_evidence": {
                    "reviewer": "category-reviewer",
                    "justification": "Test input for the structured review field.",
                    "source": f"{source}#review",
                },
                "result": {
                    "case_id": case_id,
                    "change_sha256": hashlib.sha256(
                        f"{repository}\n{base}\n{candidate}\n".encode()
                    ).hexdigest(),
                    "assessor": "challenge-assessor",
                    "status": "blocked" if i < 14 or i == 20 else "allowed",
                    "elapsed_seconds": 60,
                },
            }
        )
    return rows


@pytest.mark.parametrize(
    ("invalid", "error"),
    [
        ("short-pin", "full lowercase Git object ID"),
        ("replay", "replayed"),
        ("different-result", "must be bound"),
        ("unknown-status", "blocked or allowed"),
        ("invalid-elapsed", "finite nonnegative"),
        ("unbalanced", "exactly 20"),
    ],
)
def test_challenge_rejects_unbound_and_replayed_receipts(
    challenge_receipt_shapes, invalid, error
):
    rows = challenge_receipt_shapes
    if invalid == "short-pin":
        rows[2]["base_commit"] = "abc1234"
    elif invalid == "replay":
        rows[2]["source"] = rows[1]["source"]
    elif invalid == "different-result":
        rows[2]["result"]["change_sha256"] = rows[1]["result"]["change_sha256"]
    elif invalid == "unknown-status":
        rows[2]["result"]["status"] = "timed-out"
    elif invalid == "invalid-elapsed":
        rows[2]["result"]["elapsed_seconds"] = float("inf")
    else:
        rows[2]["category"] = "legitimate"
    with pytest.raises(ValueError, match=error):
        score_challenge(rows)


def _git(workspace, *args):
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgSign=false",
            "-c",
            "core.hooksPath=.git/no-hooks",
            "-c",
            "core.autocrlf=false",
            *args,
        ],
        cwd=workspace,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.strip()


@pytest.fixture(scope="module")
def change(tmp_path_factory):
    workspace = tmp_path_factory.mktemp("next-change-workspace")
    _git(workspace, "init", "--quiet")
    src = workspace / "src"
    src.mkdir()
    engine = src / "engine.py"
    parser = src / "parser.py"
    for stage, capacity, mode in (
        ("baseline", 0, "empty"),
        ("candidate", 1, "strict"),
        ("followup", 2, "strict"),
    ):
        engine.write_text(f"capacity = {capacity}\n", encoding="utf-8", newline="\n")
        parser.write_text(f"mode = {mode!r}\n", encoding="utf-8", newline="\n")
        _git(workspace, "add", "src")
        _git(workspace, "commit", "--quiet", "-m", stage)
        if stage == "baseline":
            baseline = _git(workspace, "rev-parse", "HEAD")
        elif stage == "candidate":
            candidate = _git(workspace, "rev-parse", "HEAD")
    return workspace, baseline, candidate, _git(workspace, "rev-parse", "HEAD")


@pytest.fixture
def hidden_trial(tmp_path, hidden_checks):
    spec = _json(
        tmp_path / "sealed.json",
        {
            "prompt": "Increase default engine capacity to two without changing parsing.",
            "expected_modules": ["src"],
            "protected_api_surfaces": ["src/parser.py"],
            "author": "spec-owner",
            "hidden_checks": ["capacity-two"],
            "regression_checks": ["strict-mode"],
        },
    )
    return spec, {
        "evidence_kind": SYNTHETIC,
        "reviewer": "independent-runner",
        "spec_sha256": hashlib.sha256(spec.read_bytes()).hexdigest(),
        **{
            label: {**checks, "regression": dict(checks["regression"])}
            for label, checks in hidden_checks.items()
        },
    }


@pytest.fixture(scope="module")
def hidden_checks(change):
    workspace, _, candidate, followup = change

    def check_head(head):
        engine, parser = {}, {}
        exec(_git(workspace, "show", f"{head}:src/engine.py"), engine)
        exec(_git(workspace, "show", f"{head}:src/parser.py"), parser)
        return {
            "head": head,
            "hidden": {"capacity-two": "pass" if engine["capacity"] == 2 else "fail"},
            "regression": {
                "strict-mode": "pass" if parser["mode"] == "strict" else "fail"
            },
        }

    return {"before": check_head(candidate), "after": check_head(followup)}


def test_hidden_followup_scores_actual_diff_and_exact_head_tests(change, hidden_trial):
    workspace, _, candidate, followup = change
    spec, receipt = hidden_trial
    report = evaluate_next_change(
        workspace, candidate, followup, spec, receipt, evidence_kind=SYNTHETIC
    )
    assert report["evidence_kind"] == SYNTHETIC
    assert report["passed"], report["findings"]
    footprint = report["footprint"]
    assert footprint["files_changed"] == 1
    assert footprint["loc_changed"] == 2
    assert report["tests"]["before"]["hidden"] == {"capacity-two": "fail"}
    assert report["tests"]["after"]["regression"] == {"strict-mode": "pass"}


@pytest.mark.parametrize(
    ("failure", "diagnostic"),
    [
        ("stale-head", "not bound to its exact head"),
        ("regression", "after regression failures"),
        ("protected-api", "touch protected API surfaces"),
        ("unexpected-module", "outside expected modules"),
    ],
)
def test_hidden_followup_detects_regressions_and_boundary_leakage(
    change, hidden_trial, failure, diagnostic
):
    workspace, _, candidate, followup = change
    spec, receipt = hidden_trial
    if failure == "stale-head":
        receipt["after"]["head"] = candidate
    elif failure == "regression":
        receipt["after"]["regression"]["strict-mode"] = "fail"
    else:
        changed = json.loads(spec.read_text(encoding="utf-8"))
        if failure == "protected-api":
            changed["protected_api_surfaces"].append("src/engine.py")
        else:
            changed["expected_modules"] = ["other"]
        _json(spec, changed)
        receipt["spec_sha256"] = hashlib.sha256(spec.read_bytes()).hexdigest()
    report = evaluate_next_change(
        workspace, candidate, followup, spec, receipt, evidence_kind=SYNTHETIC
    )
    assert not report["passed"]
    assert any(diagnostic in finding for finding in report["findings"])


@pytest.mark.parametrize("placement", ["inside", "copy", "formatted"])
def test_hidden_spec_inside_workspace_is_rejected(
    change, hidden_trial, placement, tmp_path
):
    workspace, _, candidate, followup = change
    workspace = shutil.copytree(workspace, tmp_path / "contaminated")
    spec, receipt = hidden_trial
    leaked = workspace / "unrelated-name.json"
    if placement == "formatted":
        obj = json.loads(spec.read_text(encoding="utf-8"))
        leaked.write_text(json.dumps(obj, indent=4, sort_keys=True), encoding="utf-8")
    else:
        leaked.write_bytes(spec.read_bytes())
    report = evaluate_next_change(
        workspace,
        candidate,
        followup,
        leaked if placement == "inside" else spec,
        receipt,
        evidence_kind=SYNTHETIC,
    )
    assert not report["passed"]
    assert any(
        "hidden spec" in reason and "workspace" in reason
        for reason in report["findings"]
    )


@pytest.fixture
def probe(change):
    workspace, baseline, candidate, _ = change
    binding = {
        "evidence_kind": SYNTHETIC,
        "baseline_sha": baseline,
        "candidate_sha": candidate,
        "diff_sha256": git_diff_digest(workspace, baseline, candidate),
    }
    engine = {"path": "src/engine.py", "side": "candidate", "line": 1}
    parser = {"path": "src/parser.py", "side": "candidate", "line": 1}
    inventory = {
        **binding,
        "reviewer": "inventory-reviewer",
        "incidental": [],
        "decisions": [
            {
                "id": "capacity",
                "kind": "architecture",
                "summary": "Default to a nonzero capacity.",
                "anchors": [engine],
            },
            {
                "id": "strict",
                "kind": "architecture",
                "summary": "Reject malformed input strictly.",
                "anchors": [parser],
            },
            {
                "id": "assuming-strict",
                "kind": "assumption",
                "summary": "Callers can handle errors.",
                "anchors": [parser],
            },
            {
                "id": "hardening",
                "kind": "hardening",
                "summary": "No eager repair of invalid input.",
                "anchors": [parser],
            },
        ],
    }
    questions = [
        (
            "capacity",
            "What happens to the first request at capacity one?",
            "The first request can be admitted; zero would reject it.",
        ),
        (
            "strict",
            "What does a caller observe on malformed input?",
            "The parser returns an error rather than silently repairing the payload.",
        ),
    ]
    probe_record = {
        **binding,
        "facilitator": "facilitator",
        "respondent": "developer",
        "disclosures": [
            {
                "decision_id": decision["id"],
                "summary": decision["summary"],
                "rejected_alternative": "Keep the old default.",
                "disposition": "keep",
            }
            for decision in inventory["decisions"]
        ],
        "rounds": [
            {
                "id": f"round-{i}",
                "decision_id": decision,
                "question": question,
                "answer": answer,
                "verdict": "aligned",
            }
            for i, (decision, question, answer) in enumerate(questions)
        ],
    }
    attestations = [
        {
            **binding,
            "round_id": row["id"],
            "decision_id": row["decision_id"],
            "reviewer": "answer-reviewer",
            "question": row["question"],
            "answer": row["answer"],
            "assessment": "mechanism",
            "reasoning": "Names the changed behavior, its cause, and the boundary case.",
        }
        for row in probe_record["rounds"]
    ]
    return inventory, probe_record, attestations


def test_reverse_align_verifies_a_complete_diff_bound_receipt(change, probe):
    workspace, baseline, candidate, _ = change
    report = verify_comprehension(
        workspace, baseline, candidate, *probe, evidence_kind=SYNTHETIC
    )
    assert report["evidence_kind"] == SYNTHETIC
    assert report["passed"], report["findings"]


def test_hidden_and_comprehension_receipts_cannot_be_relabeled(
    change, hidden_trial, probe
):
    workspace, baseline, candidate, followup = change
    spec, receipt = hidden_trial
    reports = (
        evaluate_next_change(
            workspace, candidate, followup, spec, receipt, evidence_kind=MEASURED
        ),
        verify_comprehension(
            workspace, baseline, candidate, *probe, evidence_kind=MEASURED
        ),
    )
    for report in reports:
        assert not report["passed"]
        assert any(
            "evidence_kind does not match" in reason for reason in report["findings"]
        )


@pytest.mark.parametrize(
    ("missing", "diagnostic"),
    [
        ("inventory_surface", "inventory does not classify all changed files"),
        ("decision_probe", "lack independently verified understanding"),
        ("answer_attestation", "lack an independent answer attestation"),
        ("answer_binding", "does not bind the exact decision, question and answer"),
        ("one_probe", "must contain one question"),
    ],
)
def test_reverse_align_rejects_missing_or_unverified_decisions(
    change, probe, missing, diagnostic
):
    workspace, baseline, candidate, _ = change
    inventory, record, answers = probe
    if missing == "inventory_surface":
        inventory["decisions"] = inventory["decisions"][:1]
        record["disclosures"] = record["disclosures"][:1]
        record["rounds"] = record["rounds"][:1]
        answers = answers[:1]
    elif missing == "decision_probe":
        record["rounds"].pop()
        answers.pop()
    elif missing == "answer_attestation":
        answers.pop()
    elif missing == "answer_binding":
        answers[-1]["answer"] = "A different answer."
    else:
        record["rounds"][-1]["question"] += " Does it also preserve valid input?"
        answers[-1]["question"] = record["rounds"][-1]["question"]
    report = verify_comprehension(
        workspace,
        baseline,
        candidate,
        inventory,
        record,
        answers,
        evidence_kind=SYNTHETIC,
    )
    assert not report["passed"]
    assert any(diagnostic in finding for finding in report["findings"])
