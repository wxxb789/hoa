"""Offline CLI contracts for temporal evaluation, replay, and autonomy."""

import json
from datetime import datetime
from itertools import combinations

import pytest

from hoa_cli.cli import main
from hoa_cli.decisions import ReplayDecisionJudge
from hoa_cli.io import read_jsonl, write_jsonl
from hoa_cli.rubrics import hillclimb_commands


@pytest.fixture
def cli(tmp_path, capsys):
    def run(command, *, status=0, **flags):
        args = ["hillclimb", command]
        for key, value in flags.items():
            if isinstance(value, list):
                path = tmp_path / f"{key}.jsonl"
                write_jsonl(path, value)
                value = path
            elif isinstance(value, dict):
                path = tmp_path / f"{key}.json"
                path.write_bytes(json.dumps(value).encode("utf-8"))
                value = path
            args.extend(("--" + key.replace("_", "-"), str(value)))
        actual = main(args)
        out, err = capsys.readouterr()
        assert actual == status, (out, err)
        if status:
            assert not out
            return err
        assert not err
        return json.loads(out)

    return run


def row(item, day, *, group=None, expected=False, **fields):
    return {
        "id": item,
        "text": f"Example {item}",
        "expected": expected,
        "group_id": group or item,
        "timestamp": f"2026-01-{day:02d}T00:00:00Z",
        **fields,
    }


def duplicate_key_file(path, value, key, first, *, following=()):
    key_token = f"{json.dumps(key)}:"
    payload = json.dumps(value).replace(
        key_token, f"{key_token} {json.dumps(first)}, {key_token}", 1
    )
    path.write_text(
        "\n" + payload + "\n" + "".join(json.dumps(item) + "\n" for item in following),
        encoding="utf-8",
    )
    return path


def test_temporal_split_rejects_duplicate_keys_without_changing_default_split(
    cli, tmp_path
):
    source = duplicate_key_file(
        tmp_path / "source.jsonl",
        row("a", 1),
        "group_id",
        "shadow",
        following=[row("b", 2)],
    )
    paths = {f"{name}_out": tmp_path / f"{name}.jsonl" for name in ("train", "holdout")}
    err = cli("split", strategy="temporal-group", input=source, status=2, **paths)
    assert "duplicate" in err and "group_id" in err and "source.jsonl:2" in err
    assert not any(path.exists() for path in paths.values())

    assert cli("split", input=source, **paths) == {"train_count": 1, "holdout_count": 1}


def test_temporal_group_split_uses_legal_cuts_and_is_order_independent(cli, tmp_path):
    rows = [
        row("a-late", 3, group="a"),
        row("f", 6),
        row("b", 2),
        row("d", 4),
        row("a-early", 1, group="a"),
        row("e", 5),
    ]
    paths = {
        f"{name}_out": tmp_path / f"{name}.jsonl"
        for name in ("train", "dev", "holdout")
    }
    for data in (rows, rows[::-1]):
        result = cli(
            "split",
            strategy="temporal-group",
            input=data,
            holdout_ratio=1 / 3,
            dev_ratio=1 / 6,
            **paths,
        )
        assert result == {"train_count": 3, "dev_count": 1, "holdout_count": 2}
        windows = [read_jsonl(path) for path in paths.values()]
        assert [[record["id"] for record in window] for window in windows] == [
            ["a-early", "b", "a-late"],
            ["d"],
            ["e", "f"],
        ]
        for left, right in zip(windows, windows[1:]):
            assert {r["group_id"] for r in left}.isdisjoint(
                r["group_id"] for r in right
            )
            assert max(datetime.fromisoformat(r["timestamp"]) for r in left) < min(
                datetime.fromisoformat(r["timestamp"]) for r in right
            )


@pytest.mark.parametrize(
    "rows,reason",
    [
        ([row("a1", 1, group="a"), row("b", 2), row("a2", 3, group="a")], "cutoffs"),
        ([row("a", 1), row("b", 2, timestamp="2026-01-01T01:00:00+01:00")], "cutoffs"),
        ([row("a", 1), row("b", 2, group_id=None)], "group_id"),
        ([row("a", 1), row("b", 2, timestamp=None)], "timestamp"),
        ([row("a", 1), row("b", 2, timestamp="2026-01-02T00:00:00")], "timestamp"),
    ],
)
def test_temporal_split_rejects_unsplittable_or_unverifiable_rows(
    cli, tmp_path, rows, reason
):
    train, holdout = tmp_path / "train.jsonl", tmp_path / "holdout.jsonl"
    err = cli(
        "split",
        strategy="temporal-group",
        input=rows,
        train_out=train,
        holdout_out=holdout,
        status=2,
    )
    assert reason in err
    assert not train.exists() and not holdout.exists()


def test_temporal_split_does_not_replace_outputs_when_a_window_cannot_be_serialized(
    cli, tmp_path
):
    source = tmp_path / "input.jsonl"
    source.write_bytes(
        (
            json.dumps(row("past", 1))
            + "\n"
            + json.dumps(row("future", 2, unused=float("nan")))
            + "\n"
        ).encode()
    )
    train, holdout = tmp_path / "train.jsonl", tmp_path / "holdout.jsonl"
    train.write_bytes(b"old train\n")
    holdout.write_bytes(b"old holdout\n")
    cli(
        "split",
        strategy="temporal-group",
        input=source,
        train_out=train,
        holdout_out=holdout,
        status=2,
    )
    assert train.read_bytes() == b"old train\n"
    assert holdout.read_bytes() == b"old holdout\n"


@pytest.mark.parametrize("existing", [True, False], ids=["directory", "nested-output"])
def test_temporal_split_rejects_directory_output_before_writing_other_windows(
    cli, tmp_path, existing
):
    train = tmp_path / "train.jsonl"
    train.write_bytes(b"old train\n")
    holdout = tmp_path / "holdout-target"
    if existing:
        holdout.mkdir()
    dev = (tmp_path if existing else holdout) / "not-staged" / "dev.jsonl"
    err = cli(
        "split",
        strategy="temporal-group",
        input=[row("past", 1), row("middle", 2), row("future", 3)],
        train_out=train,
        dev_out=dev,
        holdout_out=holdout,
        dev_ratio=0.25,
        status=2,
    )
    assert "directory" in err and holdout.name in err
    assert train.read_bytes() == b"old train\n"
    assert holdout.is_dir() is existing and not dev.parent.exists()


@pytest.mark.parametrize(
    "holdout",
    [
        row("private-row", 9, group="early"),
        row("private-row", 1),
        row("private-row", 7),
        row("private-row", 9, timestamp=None),
        row("private-row", 9, group_id=None),
    ],
)
def test_blind_holdout_rejects_group_and_future_leaks_before_scoring(
    cli, monkeypatch, rubric, holdout
):
    attempts = []
    monkeypatch.setattr(hillclimb_commands, "_judge", attempts.append)
    err = cli(
        "eval-holdout",
        strategy="temporal-group",
        train=[row("early", 2)],
        dev=[row("middle", 7)],
        dataset=[holdout],
        rubric=rubric,
        status=2,
    )
    assert not attempts
    assert "no holdout diagnostics disclosed" in err and "private-row" not in err


@pytest.mark.parametrize(
    "source", ["train", "dev", "dataset", "anchors", "anchors_jsonl", "rubric"]
)
def test_blind_temporal_eval_rejects_duplicate_evidence_before_scoring(
    cli, tmp_path, monkeypatch, rubric, source
):
    attempts = []
    monkeypatch.setattr(hillclimb_commands, "_judge", attempts.append)
    args = {
        "train": [row("early", 2)],
        "dev": [row("middle", 7)],
        "dataset": [row("future", 9)],
        "rubric": rubric,
    }
    flag = "anchors" if source == "anchors_jsonl" else source
    if flag in ("train", "dev", "dataset"):
        args[flag] = duplicate_key_file(
            tmp_path / f"{flag}.jsonl", args[flag][0], "group_id", "private-group"
        )
    else:
        anchors = [row("anchor-negative", 1), row("anchor-positive", 1, expected=True)]
        if source == "anchors_jsonl":
            args[flag] = duplicate_key_file(
                tmp_path / "anchors.jsonl",
                anchors[0],
                "group_id",
                "private-group",
                following=anchors[1:],
            )
        else:
            value = (
                {"anchors": anchors}
                if flag == "anchors"
                else {**rubric, "anchors": anchors}
            )
            args[flag] = duplicate_key_file(
                tmp_path / f"{flag}.json", value, "group_id", "private-group"
            )
    err = cli("eval-holdout", strategy="temporal-group", status=2, **args)
    assert not attempts
    assert "no holdout diagnostics disclosed" in err and "private-group" not in err


@pytest.fixture
def rubric():
    return {
        "questions": [
            {
                "name": "mechanism",
                "type": "choice",
                "instructions": "Classify",
                "choices": [
                    {"value": "routine", "description": "Routine"},
                    {"value": "novel", "description": "Novel"},
                ],
            },
            {
                "name": "strength",
                "type": "score",
                "instructions": "Rate",
                "levels": [
                    {"label": "absent"},
                    {"label": "strong"},
                ],
            },
        ],
        "mech_question": "mechanism",
        "score_question": "strength",
        "routine_labels": ["routine"],
        "novel_label": "novel",
    }


def test_temporal_holdout_rejects_anchor_group_leakage(cli, monkeypatch, rubric):
    attempts = []
    monkeypatch.setattr(hillclimb_commands, "_judge", attempts.append)
    cli(
        "eval-holdout",
        strategy="temporal-group",
        rubric=rubric,
        train=[row("train", 1, expected="routine")],
        dataset=[row("held-out", 3, expected="routine")],
        anchors=[row("anchor", 2, group="held-out", expected="routine")],
        status=2,
    )
    assert not attempts


def test_eval_exports_complete_discovery_data_but_blind_holdout_remains_aggregate(
    cli, tmp_path, monkeypatch, rubric
):
    def score(questions, state):
        if state == "Example abstain":
            return {"answers": {"mechanism": {"type": "refusal"}}}
        return {
            "answers": {
                "mechanism": {"type": "choice", "value": "novel"},
                "strength": {"type": "score", "value": 1},
            }
        }

    monkeypatch.setattr(hillclimb_commands, "_judge", lambda _: ReplayDecisionJudge(score))
    path = tmp_path / "evaluated.jsonl"
    train = [
        row("correct", 1, expected="novel", surface="cli"),
        row("abstain", 2, expected="routine"),
    ]
    cli("eval", rubric=rubric, dataset=train, max_errors=0, predictions_out=path)
    assert read_jsonl(path) == [
        {**train[0], "predicted": "novel", "ood": True},
        {**train[1], "predicted": None, "ood": False},
    ]
    holdout = [row("future", 3, expected="routine")]
    result = cli(
        "eval-holdout",
        strategy="temporal-group",
        train=train,
        dataset=holdout,
        rubric=rubric,
    )
    assert result["accuracy"] == 0
    assert "error_samples" not in result and "future" not in json.dumps(result)
    forbidden = tmp_path / "forbidden.jsonl"
    cli(
        "eval",
        mode="holdout",
        dataset=holdout,
        rubric=rubric,
        predictions_out=forbidden,
        status=2,
    )
    assert not forbidden.exists()


def evaluated_window(prefix, day, *, drift=False):
    return [
        row(
            f"{prefix}-fp1",
            day,
            predicted=not drift,
            surface="parser",
            files=["src/shape.py"],
            diff_additions=12,
            diff_deletions=1,
            retry_count=2,
            error_taxonomy="Input.Variant",
        ),
        row(
            f"{prefix}-fp2",
            day,
            predicted=not drift,
            surface="parser",
            ood=True,
            missing_oracle=True,
        ),
        row(f"{prefix}-control", day, predicted=False, surface="parser"),
        row(f"{prefix}-fn", day, expected=True, predicted=False, surface="other"),
        row(f"{prefix}-abstain", day, expected=True, predicted=None, surface="other"),
        row(f"{prefix}-ood-clean", day, predicted=False, ood=True, surface="other"),
        *[
            row(f"{prefix}-clean-{n}", day, predicted=False, surface="other")
            for n in range(5)
        ],
    ]


def hypothesis(report, feature, value, *, target="hypotheses"):
    return next(
        h
        for h in report[target]
        if h["predicate"] == {"feature": feature, "value": value}
    )


@pytest.mark.parametrize("window", ["train", "dev", "holdout"])
def test_discover_rejects_duplicate_keys_in_any_window(cli, tmp_path, window):
    windows = {
        name: [row(name, day, predicted=False)]
        for day, name in enumerate(("train", "dev", "holdout"), 1)
    }
    windows[window] = duplicate_key_file(
        tmp_path / f"{window}.jsonl", windows[window][0], "predicted", True
    )
    err = cli("discover", status=2, **windows)
    assert "duplicate" in err and "predicted" in err and f"{window}.jsonl:2" in err


@pytest.mark.parametrize("future", ["stable", "one_group", "no_enrichment"])
def test_discover_mines_ood_clusters_without_any_classification_errors(cli, future):
    def window(prefix, day):
        return [
            row(
                f"{prefix}-ood-a",
                day,
                predicted=False,
                ood=True,
                files=["data/a.json"],
                text="Schema variant",
            ),
            row(
                f"{prefix}-ood-b",
                day,
                expected=True,
                predicted=True,
                ood=True,
                files=["data/b.json"],
                text="Schema alternate",
            ),
            row(
                f"{prefix}-control",
                day,
                predicted=False,
                ood=False,
                files=["data/c.json"],
                text="Schema standard",
            ),
            row(
                f"{prefix}-other",
                day,
                predicted=False,
                files=["main.py"],
                text="Routine edit",
            ),
        ]

    train, dev, holdout = [
        window(prefix, day) for day, prefix in enumerate(("train", "dev", "future"), 1)
    ]
    if future == "one_group":
        holdout[1]["group_id"] = holdout[0]["group_id"]
    elif future == "no_enrichment":
        holdout[0]["ood"] = holdout[1]["ood"] = False
        holdout[-1]["ood"] = True
    report = cli("discover", train=train, dev=dev, holdout=holdout, max_hypotheses=2)

    assert not report["hypotheses"]
    for residuals in report["residuals"].values():
        assert residuals["errors"] == residuals["ood_error"] == 0
    for feature, value in (("file_extension", ".json"), ("text_token", "schema")):
        signal = hypothesis(report, feature, value, target="ood_hypotheses")
        assert [item["id"] for item in signal["examples"]] == [
            "train-ood-a",
            "train-ood-b",
        ]
        assert [item["id"] for item in signal["counterexamples"]] == ["train-control"]
        assert signal["windows"]["dev"]["matched_ood_groups"] == 2
        later = signal["windows"]["holdout"]
        assert (
            signal["status"],
            later["matched_ood"],
            later["matched_ood_groups"],
        ) == {
            "stable": ("supported", 2, 2),
            "one_group": ("unsupported", 2, 1),
            "no_enrichment": ("overfitted", 0, 0),
        }[future]
    assert "future-ood" not in json.dumps(report) and "dev-ood" not in json.dumps(
        report
    )


def test_discover_tests_residual_clusters_on_future_rows_without_disclosing_them(cli):
    train, dev, holdout = [
        evaluated_window(prefix, day)
        for prefix, day in (("train", 1), ("dev", 2), ("future", 3))
    ]
    result = cli(
        "discover",
        train=train,
        dev=dev,
        holdout=holdout,
        max_hypotheses=16,
        max_examples=1,
    )
    residuals = result["residuals"]["holdout"]
    assert {
        k: residuals[k]
        for k in ("false_positive", "false_negative", "abstention", "ood_error")
    } == {
        "false_positive": 2,
        "false_negative": 1,
        "abstention": 1,
        "ood_error": 1,
    }
    signal = hypothesis(result, "surface", "parser")
    assert signal["status"] == "supported"
    assert [example["id"] for example in signal["examples"]] == ["train-fp1"]
    assert [example["id"] for example in signal["counterexamples"]] == ["train-control"]
    assert signal["windows"]["holdout"]["counterexample_rate"] == pytest.approx(1 / 3)
    assert signal["windows"]["holdout"]["residual_modes"]["false_positive"] == 2
    assert "future-fp" not in json.dumps(result) and "dev-fp" not in json.dumps(result)
    assert result == cli(
        "discover",
        train=train[::-1],
        dev=dev[::-1],
        holdout=holdout[::-1],
        max_hypotheses=16,
        max_examples=1,
    )


def test_discover_refuses_spurious_and_temporally_unstable_hypotheses(cli):
    train, holdout = (
        evaluated_window("train", 1),
        evaluated_window("future", 3, drift=True),
    )
    report = cli("discover", train=train, holdout=holdout, max_hypotheses=16)
    assert hypothesis(report, "surface", "parser")["status"] == "overfitted"
    assert (
        hypothesis(report, "surface", "parser")["windows"]["holdout"]["matched_errors"]
        == 0
    )
    for prefix, rows in (("train", train), ("future", holdout)):
        rows.append(
            row(
                f"{prefix}-extra-control",
                1 if prefix == "train" else 3,
                predicted=False,
                surface="parser",
            )
        )
    report = cli("discover", train=train, holdout=holdout, max_hypotheses=16)
    signal = hypothesis(report, "surface", "parser")
    assert signal["status"] in {"unsupported", "overfitted"}
    assert signal["windows"]["train"]["counterexample_rate"] == 0.5
    assert "temporal leakage" in cli("discover", train=holdout, holdout=train, status=2)


def test_discover_does_not_count_repeat_errors_from_one_group_as_independent_support(
    cli,
):
    train, holdout = evaluated_window("train", 1), evaluated_window("future", 3)
    holdout[1]["group_id"] = holdout[0]["group_id"]
    signal = hypothesis(
        cli("discover", train=train, holdout=holdout, max_hypotheses=16),
        "surface",
        "parser",
    )
    assert signal["windows"]["holdout"]["matched_errors"] == 2
    assert signal["windows"]["holdout"]["matched_error_groups"] == 1
    assert signal["status"] != "supported"


def test_discover_new_future_features_cannot_change_training_candidate_selection(cli):
    train, holdout = evaluated_window("train", 1), evaluated_window("future", 3)
    before = cli("discover", train=train, holdout=holdout, max_hypotheses=1)
    for record in holdout[:2]:
        record.update(surface="future-only", retry_count=12)
    after = cli("discover", train=train, holdout=holdout, max_hypotheses=1)
    for target in ("hypotheses", "ood_hypotheses"):
        (prior,) = before[target]
        (later,) = after[target]
        assert (prior["predicate"], prior["examples"]) == (
            later["predicate"],
            later["examples"],
        )
    assert (
        hypothesis(after, "surface", "parser")["windows"]["holdout"]["matched_errors"]
        == 0
    )


def test_replay_distinguishes_verified_avoidance_benign_regressions_and_unknown_matches(
    cli,
):
    from hoa_cli.rubrics.replay import policy_digest

    baseline = {"match": {"surface": "protected"}, "threshold": 0.95, "action": "block"}
    candidate = {"match": {"surface": "protected"}, "threshold": 0.7, "action": "block"}

    def receipt(policy, item, action, accepted, loss, **fields):
        return {
            "policy_digest": policy_digest(policy),
            "evidence_ref": item,
            "action": action,
            "accepted": accepted,
            "loss_minutes": loss,
            "verified": True,
            **fields,
        }

    def episode(item, *, score=0.8, loss=10, **fields):
        return {
            "id": item,
            "features": {"surface": "protected", "score": score},
            "data_origin": "measured",
            "comparable": True,
            "baseline_outcome": receipt(
                baseline,
                f"{item}/before",
                "block" if score >= 0.95 else "allow",
                loss == 0,
                loss,
            ),
            "candidate_outcome": receipt(
                candidate, f"{item}/after", "block", True, 2, no_regression=True
            ),
            **fields,
        }

    episodes = [
        episode("verified"),
        episode("unverified", baseline_outcome=None),
        episode("same-action", score=0.99, loss=0),
        episode("confounded", loss=0, confounded=True),
        episode("benign-missing", loss=0, candidate_outcome=None),
        episode(
            "benign-paired",
            loss=0,
            candidate_outcome=receipt(
                candidate, "benign-paired/after", "block", True, 0, no_regression=True
            ),
        ),
        episode(
            "wrong-policy",
            candidate_outcome=receipt(
                baseline, "wrong-receipt", "block", True, 0, no_regression=True
            ),
        ),
        episode(
            "no-quality-proof",
            candidate_outcome=receipt(candidate, "no-proof", "block", True, 0),
        ),
        episode(
            "wrong-action",
            candidate_outcome=receipt(
                candidate, "wrong-action/after", "review", True, 0, no_regression=True
            ),
        ),
        episode(
            "shared",
            candidate_outcome=receipt(
                candidate, "shared/before", "block", True, 0, no_regression=True
            ),
        ),
        episode(
            "lower-quality",
            baseline_outcome=receipt(
                baseline, "lower-quality/before", "allow", False, 10, quality=0.8
            ),
            candidate_outcome=receipt(
                candidate,
                "lower-quality/after",
                "block",
                True,
                0,
                quality=0.7,
                no_regression=True,
            ),
        ),
        episode(
            "not-accepted",
            candidate_outcome=receipt(
                candidate, "rejected", "block", False, 0, no_regression=True
            ),
        ),
        episode("synthetic", data_origin="synthetic"),
        episode("score-below-threshold", score=0.2),
    ]
    report = cli("replay", episodes=episodes, baseline=baseline, candidate=candidate)
    assert report["surface_matches"] == 12
    assert "same-action" in report["surface_matches_episode_ids"]
    assert "same-action" not in report["action_deltas_episode_ids"]
    assert report["verified_avoided_losses"] == 1
    assert report["verified_avoided_losses_episode_ids"] == ["verified"]
    assert report["false_positive_regressions_episode_ids"] == ["benign-paired"]
    assert report["potential_false_blocks_episode_ids"] == ["benign-missing"]
    assert report["neutral_changes_episode_ids"] == ["lower-quality", "not-accepted"]
    assert {"unverified", "confounded", "wrong-policy", "no-quality-proof"}.issubset(
        report["unverifiable_matches_episode_ids"]
    )
    assert "benign-missing" in report["unverifiable_action_deltas_episode_ids"]
    verdicts = (
        "verified_avoided_losses",
        "false_positive_regressions",
        "unverifiable_matches",
        "potential_false_blocks",
        "neutral_changes",
    )
    for partition in report["by_data_origin"].values():
        ids = [set(partition[f"{verdict}_episode_ids"]) for verdict in verdicts]
        assert "same-action" not in set().union(*ids)
        assert all(not (left & right) for left, right in combinations(ids, 2))
    assert report["by_data_origin"]["synthetic"][
        "verified_avoided_losses_episode_ids"
    ] == ["synthetic"]
    assert report["observed_savings"]["bounds_minutes"] == {"lower": 0, "upper": 8}
    assert report["observed_savings"]["excluded_pair_count"] == 7
    assert report["evidence_exclusions"]["candidate_observed_action_mismatch"][
        "episode_ids"
    ] == ["wrong-action"]
    assert report["evidence_exclusions"]["shared_evidence_ref"]["episode_ids"] == [
        "shared"
    ]


def test_replay_debits_regressions_when_threshold_stops_a_rule_from_firing(cli):
    from hoa_cli.rubrics.replay import policy_digest

    baseline = {"threshold": 0.5, "action": "review"}
    candidate = {"threshold": 0.8, "action": "review"}
    common = {"verified": True, "accepted": True, "quality": 0.9}
    episodes = [
        {
            "id": "regressed",
            "data_origin": "measured",
            "comparable": True,
            "features": {"score": 0.7},
            "baseline_outcome": {
                **common,
                "policy_digest": policy_digest(baseline),
                "action": "review",
                "loss_minutes": 0,
                "evidence_ref": "regressed/before",
            },
            "candidate_outcome": {
                **common,
                "policy_digest": policy_digest(candidate),
                "action": "allow",
                "loss_minutes": 6,
                "evidence_ref": "regressed/after",
            },
        },
        {
            "id": "missing-outcomes",
            "data_origin": "measured",
            "features": {"score": 0.7},
        },
    ]
    report = cli("replay", episodes=episodes, baseline=baseline, candidate=candidate)
    assert report["surface_matches"] == 0
    assert report["unverifiable_matches"] == 0
    assert report["unverifiable_action_deltas_episode_ids"] == ["missing-outcomes"]
    assert report["false_positive_regressions_episode_ids"] == ["regressed"]
    assert report["observed_savings"]["bounds_minutes"] == {"lower": -6, "upper": -6}


@pytest.mark.parametrize(
    "flag,key,first",
    [
        ("episodes", "verified", False),
        ("episodes", "confounded", True),
        ("baseline", "surface", "shadow"),
        ("candidate", "threshold", 0.95),
    ],
)
def test_replay_rejects_duplicate_json_keys_in_policies_and_receipts(
    cli, tmp_path, flag, key, first
):
    episode = {
        "id": "example",
        "features": {"surface": "formatting", "score": 0.8},
        "data_origin": "measured",
        "confounded": False,
        "candidate_outcome": {"verified": True},
    }
    args = {
        "episodes": [episode],
        "baseline": {"action": "allow", "match": {"surface": "formatting"}},
        "candidate": {"action": "review", "threshold": 0.5},
    }
    if flag == "episodes":
        args[flag] = duplicate_key_file(
            tmp_path / "episodes.jsonl", episode, key, first
        )
    else:
        args[flag] = duplicate_key_file(
            tmp_path / f"{flag}.json", args[flag], key, first
        )
    err = cli("replay", status=2, **args)
    assert "duplicate" in err and key in err and args[flag].name in err


def outcome(item, **fields):
    return {
        "id": str(item),
        "risk_class": "low",
        "scope": "formatting",
        "workflow": "editor",
        "verified": True,
        "evidence_ref": f"outcomes/{item}",
        "accepted": True,
        "regression": False,
        "reviewed": True,
        "review_yield": False,
        "comparable": True,
        "confounded": False,
        "data_origin": "measured",
        **fields,
    }


def caps(**fields):
    return {
        "max_autonomy_level": "bounded_auto_with_checks",
        "min_verified_sample_size": 3,
        "max_regression_rate": 0.1,
        "hard_gate_protected_scopes": [],
        **fields,
    }


@pytest.mark.parametrize(
    "flag,key,first",
    [
        ("outcomes", "verified", False),
        ("outcomes", "confounded", True),
        ("caps", "max_autonomy_level", "advisory_only"),
    ],
)
def test_autonomy_rejects_duplicate_keys_in_outcomes_and_owner_caps(
    cli, tmp_path, flag, key, first
):
    rows = [outcome(n) for n in range(3)]
    args = {"outcomes": rows, "caps": caps()}
    if flag == "outcomes":
        args[flag] = duplicate_key_file(
            tmp_path / "outcomes.jsonl", rows[0], key, first, following=rows[1:]
        )
    else:
        args[flag] = duplicate_key_file(tmp_path / "caps.json", caps(), key, first)
    err = cli("autonomy", status=2, **args)
    assert "duplicate" in err and key in err and args[flag].name in err


@pytest.mark.parametrize("key", ["risk_class", "scope", "workflow"])
@pytest.mark.parametrize("value", [" padded", "padded\t"])
def test_autonomy_rejects_surrounding_whitespace_in_group_keys(cli, key, value):
    err = cli("autonomy", outcomes=[outcome(0, **{key: value})], caps=caps(), status=2)
    assert f"row 1.{key}" in err and "surrounding whitespace" in err


def test_autonomy_respects_owner_caps_and_protected_scope_hierarchy(cli):
    rows = [outcome(n) for n in range(3)] + [
        outcome(n, scope="release/signing") for n in range(3, 6)
    ]
    result = cli(
        "autonomy", outcomes=rows, caps=caps(hard_gate_protected_scopes=["release"])
    )
    recs = {rec["scope"]: rec for rec in result["recommendations"]}
    assert recs["formatting"]["level"] == "bounded_auto_with_checks"
    assert recs["release/signing"]["level"] == "assisted_with_review"
    limited = cli(
        "autonomy", outcomes=rows, caps=caps(max_autonomy_level="advisory_only")
    )
    for rec in [*recs.values(), *limited["recommendations"]]:
        assert rec["weakens_gate"] is False
    assert {r["level"] for r in limited["recommendations"]} == {"advisory_only"}


@pytest.mark.parametrize(
    "extra,status",
    [
        ([], "insufficient_evidence"),
        ([outcome(2), outcome(3, evidence_ref=None)], "insufficient_evidence"),
        ([outcome(2), outcome(3, confounded=True)], "insufficient_evidence"),
        ([outcome(2, data_origin="synthetic")], "insufficient_evidence"),
        ([outcome(2, evidence_ref="outcomes/0")], "insufficient_evidence"),
        ([outcome(2, accepted=False)], "insufficient_evidence"),
        ([outcome(2), outcome(3, regression=True)], "threshold_exceeded"),
    ],
)
def test_autonomy_never_promotes_sparse_confounded_or_regressing_groups(
    cli, extra, status
):
    report = cli("autonomy", outcomes=[outcome(0), outcome(1), *extra], caps=caps())
    (rec,) = report["recommendations"]
    assert rec["level"] == "advisory_only"
    assert rec["status"] == status and rec["weakens_gate"] is False


def test_autonomy_review_yield_prevents_bypassing_review(cli):
    rows = [outcome(0, review_yield=True), outcome(1), outcome(2)]
    (rec,) = cli("autonomy", outcomes=rows, caps=caps())["recommendations"]
    assert rec["level"] == "assisted_with_review"
    assert rec["weakens_gate"] is False


def test_autonomy_requires_an_explicit_cap_and_independent_review_sample(cli):
    rows = [outcome(n, reviewed=False) for n in range(3)]
    (rec,) = cli("autonomy", outcomes=rows, caps=caps())["recommendations"]
    assert rec["level"] == "assisted_with_review"
    limits = caps()
    del limits["max_autonomy_level"]
    assert "max_autonomy_level" in cli("autonomy", outcomes=rows, caps=limits, status=2)
    assert (
        "insufficient_evidence" == cli("autonomy", outcomes=[], caps=caps())["status"]
    )
