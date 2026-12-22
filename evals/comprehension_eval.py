"""Evaluate comprehension of decisions in a pinned change."""

import hashlib
import json
import os
import re
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

_directory = Path(__file__).resolve().parent
_package = sys.modules.get(__package__) if __package__ else None
_package_file = getattr(_package, "__file__", None)
# A dotted run name is not proof of package ownership. Mixed namespace paths
# can also resolve relative imports to a different checkout.
if (
    {Path(location).resolve() for location in getattr(_package, "__path__", ())}
    == {_directory}
    and (_package_file is None or Path(_package_file).resolve().parent == _directory)
):
    from . import _change_evidence as _evidence
else:
    _path = _directory / "_change_evidence.py"
    _name = "_hoa_evals_evidence_" + hashlib.sha256(os.fsencode(_path)).hexdigest()
    _evidence = sys.modules.get(_name)
    if _evidence is None:
        _spec = spec_from_file_location(_name, _path)
        _evidence = module_from_spec(_spec)
        _spec.loader.exec_module(_evidence)
        _evidence = sys.modules.setdefault(_name, _evidence)

_DIFF = _evidence._DIFF
_EVIDENCE_KINDS = _evidence._EVIDENCE_KINDS
EvidenceError = _evidence.EvidenceError
_commit = _evidence._commit
_git = _evidence._git
_git_path = _evidence._git_path
_identity = _evidence._identity
_list = _evidence._list
_object = _evidence._object
_raw_diff = _evidence._raw_diff
_report = _evidence._report
_require = _evidence._require
_text = _evidence._text
_workspace = _evidence._workspace


_HUNK = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.M)
_SIDES = ("baseline", "candidate")
_COMPREHENSION_LIMITS = [
    "Change coverage and evidence bindings are mechanical. Reviewers attest to semantic completeness, "
    "one open-ended probe per round, and the correctness of the explanation; identities are not authenticated.",
    "A comprehension verdict is not a delivery gate.",
]


def _id(value, label):
    _require(
        _text(value, label) == value, f"{label} must not have surrounding whitespace"
    )
    return value


def _changed_blobs(diff):
    fields = diff.split(b"\0")
    _require(not fields.pop(), "git raw diff was not NUL-terminated")
    entries = iter(fields)
    paths = {}
    for metadata, path in zip(entries, entries, strict=True):
        before_mode, after_mode, before, after, _ = metadata[1:].split()
        # Absent sides and gitlinks have no blob.
        paths[os.fsdecode(path)] = tuple(
            oid
            for mode, oid in ((before_mode, before), (after_mode, after))
            if mode not in (b"000000", b"160000")
        )
    return paths


def _binding(record, binding, label):
    _require(
        record.get("evidence_kind") == binding["evidence_kind"],
        f"{label} evidence_kind does not match evaluation",
    )
    _require(
        all(record.get(key) == value for key, value in binding.items()),
        f"{label} is not bound to the exact baseline, candidate and diff",
    )


def _changed_hunks(workspace, baseline, candidate, path, blobs):
    # Attributes must not hide changed lines or force a binary blob into text coverage.
    for oid in blobs:
        content = _git(workspace, "cat-file", "blob", oid.decode("ascii"))
        if b"\0" in content:
            return []
        try:
            content.decode("utf-8")
        except UnicodeDecodeError:
            return []
    patch = _git(
        workspace,
        *_DIFF,
        "--text",
        "--unified=0",
        "--inter-hunk-context=0",
        "--no-indent-heuristic",
        "--diff-algorithm=myers",
        baseline,
        candidate,
        "--",
        ":(literal)" + path,
    )
    hunks = []
    for hunk in _HUNK.finditer(patch):
        before, removed, after, added = hunk.groups()
        hunks.append(
            {
                "baseline": range(int(before), int(before) + int(removed or b"1")),
                "candidate": range(int(after), int(after) + int(added or b"1")),
            }
        )
    return hunks


def _anchor_hunk(anchor, hunks, label):
    path = _git_path(anchor.get("path"), f"{label} path")
    _require(path in hunks, f"{label} is not in the diff: {path}")
    side, line = anchor.get("side"), anchor.get("line")
    if not hunks[path]:
        _require(
            side == "file" and line is None,
            f"{label} requires a file-level anchor: {path}",
        )
        return path, 0
    if side in _SIDES and type(line) is int and line > 0:
        for index, hunk in enumerate(hunks[path], start=1):
            if line in hunk[side]:
                return path, index
    raise EvidenceError(f"{label} is not a changed line: {path}")


def _inventory(workspace, binding, changed_blobs, decision_inventory):
    inventory = _object(decision_inventory, "decision_inventory")
    _binding(inventory, binding, "decision inventory")
    reviewer = _identity(inventory.get("reviewer"), "decision_inventory.reviewer")
    decisions, architecture, incidental = {}, set(), set()
    hunks = {
        path: _changed_hunks(
            workspace, binding["baseline_sha"], binding["candidate_sha"], path, blobs
        )
        for path, blobs in sorted(changed_blobs.items())
    }
    for entry in _list(inventory.get("decisions"), "decisions"):
        decision = _object(entry, "decision")
        key = _id(decision.get("id"), "decision.id")
        _require(key not in decisions, f"duplicate decision: {key}")
        _require(
            decision.get("kind") in ("architecture", "assumption", "hardening"),
            f"invalid decision kind: {key}",
        )
        _text(decision.get("summary"), f"summary of {key}")
        for raw_anchor in _list(decision.get("anchors"), f"anchors of {key}"):
            label = f"anchor of {key}"
            hunk = _anchor_hunk(_object(raw_anchor, label), hunks, label)
            if decision["kind"] == "architecture":
                architecture.add(hunk)
        decisions[key] = decision
    for entry in _list(
        inventory.get("incidental"), "incidental classifications", optional=True
    ):
        item = _object(entry, "incidental classification")
        hunk = _anchor_hunk(item, hunks, "incidental anchor")
        _require(
            hunk not in architecture and hunk not in incidental,
            f"duplicate or architectural incidental classification: {hunk!r}",
        )
        _text(item.get("rationale"), f"incidental rationale for {hunk!r}")
        incidental.add(hunk)
    unclassified = sorted(
        (path, index)
        for path, parts in hunks.items()
        for index in (range(1, len(parts) + 1) if parts else (0,))
        if (path, index) not in architecture and (path, index) not in incidental
    )
    _require(
        not unclassified,
        "inventory does not classify all changed hunks (path, hunk; 0 means no lines): "
        f"{unclassified!r}",
    )
    _require(architecture, "no architectural decision to verify")
    return reviewer, decisions


def _probe(record, binding, inventory_reviewer, decisions):
    probe = _object(record, "probe_record")
    _binding(probe, binding, "probe record")
    facilitator = _identity(probe.get("facilitator"), "probe_record.facilitator")
    respondent = _identity(probe.get("respondent"), "probe_record.respondent")
    participants = {facilitator, respondent}
    _require(
        len(participants) == 2 and inventory_reviewer not in participants,
        "inventory reviewer, probe facilitator and human respondent must be independent",
    )
    disclosures = {}
    for entry in _list(probe.get("disclosures"), "disclosures"):
        item = _object(entry, "disclosure")
        key = _id(item.get("decision_id"), "disclosure.decision_id")
        _require(
            key in decisions and key not in disclosures,
            f"invalid or duplicate disclosure: {key}",
        )
        _require(
            item.get("summary") == decisions[key]["summary"],
            f"disclosure does not match inventory decision: {key}",
        )
        _text(item.get("rejected_alternative"), f"rejected alternative for {key}")
        disposition = item.get("disposition")
        _require(
            disposition in ("keep", "defer", "cut"),
            f"missing human disposition for {key}",
        )
        disclosures[key] = disposition
    omitted = sorted(decisions.keys() - disclosures.keys())
    _require(not omitted, f"probe omits inventory decisions: {omitted!r}")

    rounds = {}
    debt = []
    for entry in _list(probe.get("rounds"), "rounds"):
        item = _object(entry, "probe round")
        key = _id(item.get("id"), "round.id")
        decision_id = _id(item.get("decision_id"), "round.decision_id")
        _require(
            key not in rounds and decision_id in decisions,
            f"unknown decision or duplicate probe round: {key}",
        )
        question = _text(item.get("question"), f"question in {key}")
        _require(
            question.endswith("?")
            and question.count("?") == 1
            and len(question.splitlines()) == 1
            and "questions" not in item,
            f"round {key} must contain one question",
        )
        _text(item.get("answer"), f"answer in {key}")
        verdict = item.get("verdict")
        _require(
            verdict in ("aligned", "gap", "deferred", "assumption_overridden"),
            f"invalid ledger verdict in {key}",
        )
        if verdict != "aligned":
            scope = _git_path(item.get("scope"), f"scope in {key}")
            _require(
                any(
                    anchor["path"] == scope
                    for anchor in decisions[decision_id]["anchors"]
                ),
                f"round {key} debt or override scope does not match its decision",
            )
            reason = _text(item.get("reason"), f"reason in {key}")
            if verdict == "assumption_overridden":
                _require(
                    disclosures[decision_id] in ("defer", "cut"),
                    f"round {key} has no human override",
                )
            debt.append(
                {
                    "decision_id": decision_id,
                    "scope": scope,
                    "verdict": verdict,
                    "reason": reason,
                }
            )
        rounds[key] = item
    return participants, disclosures, rounds, debt


def comprehension_answer_digest(probe_record, decision, probe_round):
    """Produce ``answer_context_sha256`` for an answer attestation.

    Pass the probe record, the inventory decision it refers to, and that round.
    The respondent uses the same case-insensitive identity as review independence.
    The digest binds evidence fields but cannot authenticate a reviewer.
    """
    payload = {
        "schema": "comprehension-answer-v1",
        "binding": {
            key: probe_record[key]
            for key in ("evidence_kind", "baseline_sha", "candidate_sha", "diff_sha256")
        },
        "respondent": _identity(
            probe_record.get("respondent"), "probe_record.respondent"
        ),
        "decision": {
            key: decision[key] for key in ("id", "kind", "summary", "anchors")
        },
        "round": {
            key: probe_round[key] for key in ("id", "decision_id", "question", "answer")
        },
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _attestations(
    answer_attestations, binding, participants, probe_record, rounds, decisions
):
    verified = set()
    aligned_rounds = {
        key
        for key, round_record in rounds.items()
        if round_record["verdict"] == "aligned"
    }
    for entry in _list(answer_attestations, "answer_attestations", optional=True):
        attestation = _object(entry, "answer attestation")
        _binding(attestation, binding, "answer attestation")
        key = _id(attestation.get("round_id"), "attestation.round_id")
        _id(attestation.get("decision_id"), "attestation.decision_id")
        _require(
            key in aligned_rounds and key not in verified,
            f"unexpected or duplicate answer attestation: {key}",
        )
        reviewer = _identity(attestation.get("reviewer"), f"reviewer for {key}")
        _require(
            reviewer not in participants, f"answer reviewer is not independent in {key}"
        )
        probe = rounds[key]
        _require(
            all(
                attestation.get(field) == probe[field]
                for field in ("decision_id", "question", "answer")
            ),
            f"attestation does not bind the exact decision, question and answer in {key}",
        )
        _require(
            attestation.get("answer_context_sha256")
            == comprehension_answer_digest(
                probe_record, decisions[probe["decision_id"]], probe
            ),
            f"answer context digest does not match in {key}",
        )
        _require(
            attestation.get("assessment") == "mechanism",
            f"answer in {key} is not verified at mechanism depth",
        )
        reasoning = _text(attestation.get("reasoning"), f"review reasoning for {key}")
        _require(
            reasoning.casefold()
            not in {
                "pass",
                "passed",
                "verified",
                "aligned",
                "mechanism",
                probe["answer"].strip().casefold(),
            },
            f"answer review merely asserts a verdict in {key}",
        )
        verified.add(key)
    missing = sorted(aligned_rounds - verified)
    _require(
        not missing,
        f"aligned rounds lack an independent answer attestation: {missing!r}",
    )
    return verified


def verify_comprehension(
    workspace,
    baseline_sha,
    candidate_sha,
    decision_inventory,
    probe_record,
    answer_attestations,
    *,
    evidence_kind,
):
    """Check pinned diff hunk coverage and independently reviewed probe answers.

    Incidental entries carry path, side, line and rationale. A no-line change
    instead uses side ``file`` with no line, as for decision anchors.
    """
    report = _report(evidence_kind, _COMPREHENSION_LIMITS)
    try:
        _require(evidence_kind in _EVIDENCE_KINDS, "unsupported evidence_kind")
        _, root = _workspace(workspace)
        baseline = _commit(root, baseline_sha, "baseline_sha")
        candidate = _commit(root, candidate_sha, "candidate_sha")
        diff = _raw_diff(root, baseline, candidate)
        binding = {
            "evidence_kind": evidence_kind,
            "baseline_sha": baseline,
            "candidate_sha": candidate,
            "diff_sha256": hashlib.sha256(diff).hexdigest(),
        }
        report.update(binding)
        changed_blobs = _changed_blobs(diff)
        report["changed_paths"] = sorted(changed_blobs)
        reviewer, decisions = _inventory(
            root, binding, changed_blobs, decision_inventory
        )
        participants, disclosures, rounds, ledger = _probe(
            probe_record, binding, reviewer, decisions
        )
        report.update(dispositions=disclosures, ledger=ledger)
        verified = _attestations(
            answer_attestations,
            binding,
            participants | {reviewer},
            probe_record,
            rounds,
            decisions,
        )
        # A later unresolved probe is not closed by an earlier successful round.
        understood = set()
        for key, record in rounds.items():
            decision = record["decision_id"]
            if key in verified:
                understood.add(decision)
            elif record["verdict"] in ("deferred", "gap"):
                understood.discard(decision)
        report["verified_decisions"] = sorted(understood)
        # A disposition does not erase architectural code still in the pinned diff.
        missing = sorted(
            key
            for key, decision in decisions.items()
            if decision["kind"] == "architecture" and key not in understood
        )
        _require(
            not missing,
            f"architectural decisions lack independently verified understanding: {missing!r}",
        )
    except (OSError, ValueError, TypeError, RuntimeError) as error:
        report["findings"].append(str(error))
    report["passed"] = not report["findings"]
    return report
