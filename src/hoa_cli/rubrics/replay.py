"""Replay declarative rules against pre-action features and offline outcome receipts.

A policy is a JSON object with required ``action`` (``allow``, ``review``, or
``block``), optional ``match`` (AND of exact JSON feature equalities) and optional
numeric ``threshold`` (inclusive minimum for numeric ``features.score``). At
least one match term or a threshold is required. Nonmatches always allow;
missing features never match, including a missing feature tested against null.
``policy_digest`` hashes the policy as UTF-8 JSON with sorted keys, no ASCII
escaping, no insignificant whitespace, and no non-finite numbers.

Each episode has a unique string ``id``, a ``features`` object and explicit
``data_origin`` (``measured`` or ``synthetic``). Optional boolean ``confounded``
and ``comparable`` default false. Optional ``baseline_outcome`` and
``candidate_outcome`` are objects. A usable receipt has an exact ``policy_digest``,
a nonempty observation ``evidence_ref``, the evaluated ``action``, ``verified``
true, boolean ``accepted``, and nonnegative finite ``loss_minutes`` (rework
minutes). Missing receipt fields represent unknown evidence; invalid field types
are errors. A usable pair must be unconfounded, explicitly comparable, and use
distinct receipt references. A reference cannot be reused across episodes in
the same data origin. References are not dereferenced or authenticated.

Only an action change with a usable pair can earn
avoided-loss credit: the candidate must be accepted with strictly lower loss and
show no regression. That requires candidate ``no_regression`` true or two
``quality`` scores (same scale in [0, 1], higher better) showing no decrease;
an explicit false flag or a paired quality decrease vetoes credit. With a usable
pair, an action change is a regression if it newly blocks a benign baseline
(accepted, zero loss), or if the baseline was accepted and acceptance, loss,
or quality worsens or the candidate explicitly reports a regression. A new
block on a usable benign baseline is only a potential false block when the pair
is unusable and the episode is not confounded. Other adjudicated changes with
neither credit nor regression are neutral. Usable same-action pairs have no
verdict.

Top-level tallies cover measured episodes only; ``by_data_origin`` exposes both
partitions independently. Action deltas include changes to default allow as well
as matches. Verdicts are mutually exclusive. An excluded match that is not a
potential false block is unverifiable; evidence exclusions and unverifiable
action deltas are separate diagnostics. ``observed_savings`` covers only
adjudicated action changes. Both endpoints debit all observed rework increases
in the sample; the upper endpoint credits verified positive differences, while
the lower endpoint credits none. No bound includes excluded pairs or imputes
missing outcomes.
Bounds are null without adjudicated changes and are neither a population
interval nor causal proof.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from typing import Any, NamedTuple

_ACTIONS = {"allow", "review", "block"}
_ORIGINS = ("measured", "synthetic")
_CATEGORIES = (
    "surface_matches",
    "action_deltas",
    "verified_avoided_losses",
    "false_positive_regressions",
    "unverifiable_matches",
    "potential_false_blocks",
    "neutral_changes",
    "unverifiable_action_deltas",
)
_RECEIPT_FIELDS = (
    "policy_digest",
    "evidence_ref",
    "action",
    "verified",
    "accepted",
    "loss_minutes",
)


def _number(value: object, name: str) -> float:
    if type(value) in (int, float):
        try:
            number = float(value)
            if math.isfinite(number):
                return number
        except OverflowError:
            pass
    raise ValueError(f"{name} must be a finite number")


def _object(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError(f"{name} must be an object with string keys")
    return value


def _json_value(value: object, name: str) -> None:
    if value is None or type(value) in (str, bool):
        return
    if type(value) in (int, float):
        _number(value, name)
    elif isinstance(value, list):
        for item in value:
            _json_value(item, name)
    elif isinstance(value, dict):
        for item in _object(value, name).values():
            _json_value(item, name)
    else:
        raise ValueError(f"{name} must contain only JSON values")


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ValueError(
            f"{name} must be a nonempty string without surrounding whitespace"
        )
    return value


def _action(value: object, name: str) -> str:
    if not isinstance(value, str) or value not in _ACTIONS:
        raise ValueError(f"{name} must be allow, review, or block")
    return value


def _optional_booleans(obj: dict[str, Any], name: str, *keys: str) -> None:
    for key in keys:
        if key in obj and not isinstance(obj[key], bool):
            raise ValueError(f"{name}.{key} must be a boolean")


def _json_equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _json_equal(value, right[key]) for key, value in left.items()
        )
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _json_equal(a, b) for a, b in zip(left, right)
        )
    return left == right


@dataclass(frozen=True)
class _Policy:
    action: str
    terms: dict[str, Any]
    threshold: int | float | None
    digest: str

    def matches(self, features: dict[str, Any]) -> bool:
        if self.threshold is not None:
            score = features.get("score")
            if type(score) not in (int, float) or score < self.threshold:
                return False
        return all(
            key in features and _json_equal(features[key], value)
            for key, value in self.terms.items()
        )


def _policy(value: object, name: str) -> _Policy:
    obj = _object(value, name)
    if obj.keys() - {"action", "match", "threshold"}:
        raise ValueError(f"{name} has unsupported policy fields")
    action = _action(obj.get("action"), f"{name}.action")
    terms = _object(obj.get("match", {}), f"{name}.match")
    try:
        _json_value(terms, f"{name}.match")
        threshold = obj.get("threshold")
        if "threshold" in obj:
            _number(threshold, f"{name}.threshold")
        elif not terms:
            raise ValueError(f"{name} requires a match term or threshold")
        payload = json.dumps(
            obj,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    except (RecursionError, UnicodeError) as exc:
        raise ValueError(f"{name} is not a canonicalizable JSON policy") from exc
    return _Policy(action, terms, threshold, digest)


def policy_digest(policy: object) -> str:
    """Return the canonical SHA-256 digest of a validated replay policy."""
    return _policy(policy, "policy").digest


def _receipt(episode: dict[str, Any], key: str, name: str) -> dict[str, Any]:
    name = f"{name}.{key}"
    if episode.get(key) is None:
        return {}
    receipt = _object(episode[key], name)
    _optional_booleans(receipt, name, "verified", "accepted", "no_regression")
    for field_name in ("policy_digest", "evidence_ref"):
        if field_name in receipt:
            _text(receipt[field_name], f"{name}.{field_name}")
    if "action" in receipt:
        _action(receipt["action"], f"{name}.action")
    if (
        "loss_minutes" in receipt
        and _number(receipt["loss_minutes"], f"{name}.loss_minutes") < 0
    ):
        raise ValueError(f"{name}.loss_minutes must be nonnegative")
    if (
        "quality" in receipt
        and not 0 <= _number(receipt["quality"], f"{name}.quality") <= 1
    ):
        raise ValueError(f"{name}.quality must be in [0, 1]")
    return receipt


def _receipt_problem(
    receipt: dict[str, Any], policy: _Policy, action: str
) -> str | None:
    if not all(key in receipt for key in _RECEIPT_FIELDS):
        return "incomplete_receipt"
    if not receipt["verified"]:
        return "unverified_receipt"
    if receipt["policy_digest"] != policy.digest:
        return "policy_digest_mismatch"
    if receipt["action"] != action:
        return "observed_action_mismatch"
    return None


def _finite_sum(values: list[int | float]) -> float:
    try:
        return math.fsum(values)
    except OverflowError as exc:
        raise ValueError(
            "observed rework-minute totals exceed the finite numeric range"
        ) from exc


@dataclass
class _Partition:
    episodes: int = 0
    ids: dict[str, list[str]] = field(
        default_factory=lambda: {key: [] for key in _CATEGORIES}
    )
    exclusions: dict[str, list[str]] = field(default_factory=dict)
    adjudicated_pairs: int = 0
    credited: list[int | float] = field(default_factory=list)
    increases: list[int | float] = field(default_factory=list)

    def exclude(self, episode_id: str, reason: str, changed: bool) -> None:
        if changed:
            self.ids["unverifiable_action_deltas"].append(episode_id)
        self.exclusions.setdefault(reason, []).append(episode_id)

    def report(self) -> dict[str, Any]:
        savings = _finite_sum(self.credited)
        lower = _finite_sum(self.increases)
        changed_count = len(self.ids["action_deltas"])
        return {
            "episode_count": self.episodes,
            **{category: len(ids) for category, ids in self.ids.items()},
            **{f"{category}_episode_ids": ids for category, ids in self.ids.items()},
            "evidence_exclusions": {
                reason: {"count": len(ids), "episode_ids": ids}
                for reason, ids in self.exclusions.items()
            },
            "observed_savings": {
                "loss_unit": "rework_minutes",
                "bounds_minutes": {
                    "lower": lower,
                    "upper": _finite_sum([lower, savings]),
                }
                if self.adjudicated_pairs
                else None,
                "changed_action_count": changed_count,
                "adjudicated_pair_count": self.adjudicated_pairs,
                "excluded_pair_count": changed_count - self.adjudicated_pairs,
                "credited_pair_count": len(self.credited),
                "verified_savings_minutes": savings if self.adjudicated_pairs else None,
            },
        }


class _Decision(NamedTuple):
    action: str
    receipt: dict[str, Any]
    problem: str | None


def _record_result(
    report: _Partition,
    episode: dict[str, Any],
    before: _Decision,
    after: _Decision,
    matched: bool,
) -> None:
    episode_id = episode["id"]
    changed = before.action != after.action
    baseline, candidate = before.receipt, after.receipt
    new_benign_block = (
        changed
        and after.action == "block"
        and before.problem is None
        and baseline["accepted"]
        and baseline["loss_minutes"] == 0
    )
    problem = None
    if episode.get("confounded"):
        problem = "confounded"
    elif before.problem:
        problem = f"baseline_{before.problem}"
    elif after.problem:
        problem = f"candidate_{after.problem}"
    elif not episode.get("comparable"):
        problem = "comparability_not_established"
    elif baseline["evidence_ref"] == candidate["evidence_ref"]:
        problem = "shared_evidence_ref"

    verdict = None
    if problem is None and changed:
        quality_known = "quality" in baseline and "quality" in candidate
        quality_decreased = quality_known and candidate["quality"] < baseline["quality"]
        difference = baseline["loss_minutes"] - candidate["loss_minutes"]
        accepted = candidate["accepted"]
        no_regression = candidate.get("no_regression")
        regression = new_benign_block or (
            baseline["accepted"]
            and (
                quality_decreased
                or not accepted
                or difference < 0
                or no_regression is False
            )
        )
        improvement = (
            difference > 0
            and accepted
            and not quality_decreased
            and no_regression is not False
        )
        if improvement and not quality_known and no_regression is not True:
            problem = "no_regression_not_established"
        else:
            report.adjudicated_pairs += 1
            if difference < 0:
                report.increases.append(difference)
            if regression:
                verdict = "false_positive_regressions"
            elif improvement:
                report.credited.append(difference)
                verdict = "verified_avoided_losses"
            else:
                verdict = "neutral_changes"

    if problem is not None:
        report.exclude(episode_id, problem, changed)
        if new_benign_block and problem != "confounded":
            verdict = "potential_false_blocks"
        elif matched:
            verdict = "unverifiable_matches"
    if verdict is not None:
        report.ids[verdict].append(episode_id)


def replay(episodes: list[dict], baseline: object, candidate: object) -> dict:
    """Evaluate both policies and separate surface matches from evidence-backed results."""
    baseline_policy = _policy(baseline, "baseline")
    candidate_policy = _policy(candidate, "candidate")
    if not isinstance(episodes, list):
        raise ValueError("episodes must be a list")
    partitions = {origin: _Partition() for origin in _ORIGINS}
    seen: set[str] = set()
    references: dict[tuple[str, str], str] = {}
    for index, value in enumerate(episodes, 1):
        name = f"episode {index}"
        episode = _object(value, name)
        episode_id = _text(episode.get("id"), f"{name}.id")
        if episode_id in seen:
            raise ValueError(f"duplicate episode id: {episode_id}")
        seen.add(episode_id)
        origin = episode.get("data_origin")
        if origin not in _ORIGINS:
            raise ValueError(f"{name}.data_origin must be measured or synthetic")
        _optional_booleans(episode, name, "confounded", "comparable")
        features = _object(episode.get("features"), f"{name}.features")
        try:
            _json_value(features, f"{name}.features")
        except RecursionError as exc:
            raise ValueError(f"{name}.features is not a valid JSON object") from exc
        baseline_receipt = _receipt(episode, "baseline_outcome", name)
        candidate_receipt = _receipt(episode, "candidate_outcome", name)
        for receipt in (baseline_receipt, candidate_receipt):
            if ref := receipt.get("evidence_ref"):
                if references.setdefault((origin, ref), episode_id) != episode_id:
                    raise ValueError(
                        f"{name}: evidence_ref reused across episodes: {ref!r}"
                    )
        baseline_action = (
            baseline_policy.action if baseline_policy.matches(features) else "allow"
        )
        matches = candidate_policy.matches(features)
        candidate_action = candidate_policy.action if matches else "allow"
        report = partitions[origin]
        report.episodes += 1
        changed = baseline_action != candidate_action
        if changed:
            report.ids["action_deltas"].append(episode_id)
        if matches:
            report.ids["surface_matches"].append(episode_id)
        if changed or matches:
            _record_result(
                report,
                episode,
                _Decision(
                    baseline_action,
                    baseline_receipt,
                    _receipt_problem(
                        baseline_receipt, baseline_policy, baseline_action
                    ),
                ),
                _Decision(
                    candidate_action,
                    candidate_receipt,
                    _receipt_problem(
                        candidate_receipt, candidate_policy, candidate_action
                    ),
                ),
                matches,
            )

    by_origin = {origin: partition.report() for origin, partition in partitions.items()}
    return {
        "data_origin": "measured",
        **by_origin["measured"],
        "by_data_origin": by_origin,
    }
