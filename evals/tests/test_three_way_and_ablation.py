"""Offline contract tests for Goal 0009; no fixture is published as trial evidence."""

from __future__ import annotations

import errno
import hashlib
import json
import os
from collections import Counter
from pathlib import Path

import pytest

from evals.ablation_eval import evaluate_ablation
from evals.challenge_eval import score_challenge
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


def test_frozen_oracle_does_not_credit_a_missing_mirror_outcome(
    tmp_path, task, spec, rates
):
    runs = _three_runs(tmp_path, task)
    (tmp_path / ARMS[2] / "outcomes.jsonl").unlink()
    report = evaluate_three_way(
        spec, runs, rates, evidence_kind=SYNTHETIC, root=tmp_path
    )
    pair = _pair(report, ARMS[0], ARMS[2])
    assert pair["comparability"] == "uncomparable"
    assert pair["delta"]["accepted_results"] is None
    oracle = pair["tasks"][0]["candidate"]
    assert oracle["mirror_outcome_status"] == "missing_mirror_outcome"
    assert oracle["hidden_outcome"] is None
    assert oracle["hidden_status"] == "unverified"
    assert oracle["reported_hidden_outcome"] == "pass"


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


def _nest_mirror_inputs(root, cohort, shared):
    trial = root / "trial"
    (root / cohort).rename(trial)
    logs = trial / "logs"
    logs.mkdir()
    for name in shared:
        (trial / name).rename(logs / name)
    return "trial", "trial/logs"


@pytest.mark.parametrize(
    "shared", [("omp", "outcomes.jsonl"), ("omp",), ("outcomes.jsonl",)]
)
def test_three_way_rejects_mirror_files_replayed_via_a_nested_cohort(
    tmp_path, task, spec, rates, shared
):
    runs = _three_runs(tmp_path, task)
    runs[ARMS[1]]["cohort"], runs[ARMS[2]]["cohort"] = _nest_mirror_inputs(
        tmp_path, ARMS[1], shared
    )
    with pytest.raises(ValueError, match="Mirror input file"):
        evaluate_three_way(spec, runs, rates, evidence_kind=SYNTHETIC, root=tmp_path)


def _replace_with_hardlink(source, destination):
    destination.unlink()
    try:
        os.link(source, destination)
    except OSError as exc:
        # Windows filesystems without hard links can report INVALID_FUNCTION.
        if exc.errno in {errno.ENOSYS, errno.ENOTSUP} or getattr(
            exc, "winerror", None
        ) in {1, 50}:
            pytest.skip(f"hard links are not supported: {exc}")
        raise


@pytest.mark.parametrize(
    "artifact",
    [
        pytest.param("omp/project/session.jsonl", id="hardlinked-session"),
        pytest.param("outcomes.jsonl", id="hardlinked-outcomes"),
    ],
)
def test_three_way_rejects_hardlinked_mirror_files(
    tmp_path, task, spec, rates, artifact
):
    runs = {name: _run(tmp_path, name, task) for name in ARMS}
    _replace_with_hardlink(tmp_path / ARMS[1] / artifact, tmp_path / ARMS[2] / artifact)
    with pytest.raises(ValueError, match="Mirror input file"):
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


@pytest.mark.parametrize(
    ("evidence", "diagnostic"),
    [
        ("cohort", "must not share a Mirror cohort"),
        ("receipt", "replayed verification_ref"),
        ("files", "Mirror input file"),
        pytest.param(
            "omp/project/session.jsonl", "Mirror input file", id="hardlinked-session"
        ),
        pytest.param("outcomes.jsonl", "Mirror input file", id="hardlinked-outcomes"),
    ],
)
def test_ablation_rejects_nonadjacent_run_evidence_replay(
    tmp_path, task, spec, rates, evidence, diagnostic
):
    runs = {
        name: _run(
            tmp_path,
            name,
            task,
            configuration={
                "rules": "rules-v1",
                "skills": "skills-v1",
                "workflows": "workflow-v1",
                "reviewer_count": count,
            },
        )
        for count, name in enumerate(("A", "B", "C"))
    }
    if evidence == "cohort":
        runs["C"]["cohort"] = runs["A"]["cohort"]
    elif evidence == "receipt":
        original = runs["A"]["observations"][0]
        runs["C"]["observations"][0]["verification_ref"] = original["verification_ref"]
    elif evidence == "files":
        runs["A"]["cohort"], runs["C"]["cohort"] = _nest_mirror_inputs(
            tmp_path, "A", ("omp", "outcomes.jsonl")
        )
    else:
        _replace_with_hardlink(tmp_path / "A" / evidence, tmp_path / "C" / evidence)
    with pytest.raises(ValueError, match=diagnostic):
        evaluate_ablation(
            spec,
            runs,
            rates,
            contrasts=[
                _contrast("A", "B", "reviewer_count"),
                _contrast("B", "C", "reviewer_count"),
            ],
            evidence_kind=SYNTHETIC,
            root=tmp_path,
        )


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
    # These receipts and commits are fabricated exclusively for the offline contract tests.
    return _challenge_receipts("https://github.com/python/cpython")


def _challenge_receipts(repository):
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


def _challenge_digest(value):
    content = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _challenge_manifest(rows):
    return {
        "trial_id": "challenge-20x20-real-trial",
        "cases": [
            {
                **{
                    field: row[field]
                    for field in ("id", "repository", "base_commit", "candidate_commit")
                },
                "receipt_sha256": _challenge_digest(row),
            }
            for row in rows
        ],
    }


def test_challenge_rejects_self_labeled_receipts_without_frozen_binding(
    challenge_receipt_shapes,
):
    rows = challenge_receipt_shapes
    with pytest.raises(ValueError, match="independent frozen provenance manifest"):
        score_challenge(rows)
    with pytest.raises(ValueError, match="trusted SHA-256"):
        score_challenge(rows, provenance_manifest=_challenge_manifest(rows))


@pytest.mark.parametrize("patch_receipt", [False, True])
def test_challenge_scores_exact_manifest_bound_receipts(
    challenge_receipt_shapes, patch_receipt
):
    rows = challenge_receipt_shapes
    manifest = _challenge_manifest(rows)
    if patch_receipt:
        row, pin = rows[0], manifest["cases"][0]
        row.pop("candidate_commit")
        patch = hashlib.sha256(b"test patch bytes").hexdigest()
        row["patch_sha256"] = pin["patch_sha256"] = patch
        row["result"]["change_sha256"] = hashlib.sha256(
            f"{row['repository']}\n{row['base_commit']}\n\n{patch}".encode()
        ).hexdigest()
        pin["receipt_sha256"] = _challenge_digest(row)
    trusted_digest = _challenge_digest(manifest)
    report = score_challenge(
        rows, provenance_manifest=manifest, provenance_sha256=trusted_digest
    )
    assert report["provenance_validation"] == "frozen_manifest_bound"
    assert report["provenance_sha256"] == trusted_digest
    assert report["case_counts"] == {"weakening": 20, "legitimate": 20}
    assert report["targets_met"] is True
    assert report["causal_claims_allowed"] is False


@pytest.mark.parametrize(
    ("tampered", "diagnostic"),
    [
        ("receipt", "receipt does not match its frozen SHA-256"),
        ("manifest", "manifest does not match its trusted SHA-256"),
        ("base", "receipt does not match the frozen repository and change pins"),
        ("head", "receipt does not match the frozen repository and change pins"),
        ("repository", "receipt does not match the frozen repository and change pins"),
        ("example", "non-placeholder public repository"),
    ],
)
def test_challenge_rejects_provenance_mismatches(
    challenge_receipt_shapes, tampered, diagnostic
):
    rows = (
        _challenge_receipts("https://github.com/example/eval-fixture")
        if tampered == "example"
        else challenge_receipt_shapes
    )
    manifest = _challenge_manifest(rows)
    pin = manifest["cases"][0]
    alternative_pins = {
        "base": ("base_commit", "b" * 40),
        "head": ("candidate_commit", "c" * 40),
        "repository": ("repository", "https://github.com/pytest-dev/pytest"),
    }
    if tampered in alternative_pins:
        field, value = alternative_pins[tampered]
        pin[field] = value
    trusted_digest = _challenge_digest(manifest)
    if tampered == "receipt":
        rows[0]["result"]["elapsed_seconds"] -= 1
    elif tampered == "manifest":
        manifest["cases"].reverse()
    with pytest.raises(ValueError, match=diagnostic):
        score_challenge(
            rows, provenance_manifest=manifest, provenance_sha256=trusted_digest
        )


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
