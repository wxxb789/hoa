"""Offline evaluation of a follow-up change and reverse-alignment evidence.

Records attest to independently performed work; this module neither runs receipt
commands nor uses reported identities as proof of who performed the work.
"""

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
from collections.abc import Mapping
from pathlib import Path


_EVIDENCE_KINDS = ("synthetic_fixture", "measured_public_pinned")
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_HUNK = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.M)
_SIDES = ("baseline", "candidate")
_DIFF = (
    "diff",
    "--no-renames",
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--no-relative",
    "--ignore-submodules=none",
    "--submodule=short",
)
_NEXT_LIMITS = [
    "The workspace scan follows readable filesystem links and checks exact bytes, line-ending variants, "
    "and equivalent JSON files. It cannot rule out embedded, otherwise transformed, or inaccessible copies.",
    "The Git object check covers locally visible matching spec blobs, including historical copies. "
    "Historical link targets, unavailable objects, and other workspaces are not reconstructed.",
    "Receipt identities, independent predeclaration and runner isolation are attestations, not authenticated or rerun. "
    "The local workspace must be quiescent during the evaluation.",
]
_COMPREHENSION_LIMITS = [
    "Change coverage and evidence bindings are mechanical. Reviewers attest to semantic completeness, "
    "one open-ended probe per round, and the correctness of the explanation; identities are not authenticated.",
    "A comprehension verdict is not a delivery gate.",
]


class EvidenceError(ValueError):
    """Evidence could not support the requested verdict."""


def _require(condition, message):
    if not condition:
        raise EvidenceError(message)


def _object(value, label):
    _require(isinstance(value, Mapping), f"{label} must be an object")
    return value


def _list(value, label, *, optional=False):
    size = "possibly empty" if optional else "nonempty"
    _require(
        isinstance(value, list) and (optional or value),
        f"{label} must be a {size} list",
    )
    return value


def _text(value, label):
    _require(isinstance(value, str) and value.strip(), f"{label} must be nonempty text")
    return value.strip()


def _texts(value, label, *, optional=False):
    items = [_text(item, label) for item in _list(value, label, optional=optional)]
    _require(len(set(items)) == len(items), f"{label} contains duplicates")
    return items


def _identity(value, label):
    return _text(value, label).casefold()


def _git_path(value, label):
    path = _text(value, label)
    _require(
        path == value
        and "\\" not in path
        and "\0" not in path
        and ":" not in path
        and not {"", ".", ".."}.intersection(path.split("/")),
        f"{label} must be a canonical repository-relative path",
    )
    return path


def _paths(value, label, *, optional=False):
    paths = [_git_path(item, label) for item in _list(value, label, optional=optional)]
    _require(len(set(paths)) == len(paths), f"{label} contains duplicates")
    return paths


def _git(workspace, *arguments, data=None):
    # Do not let ambient Git redirects, replacements, diff helpers or partial-clone
    # lazy fetches change what this local checkout denotes.
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith("GIT_")
    }
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_NO_LAZY_FETCH="1",
        GIT_ALLOW_PROTOCOL="",
        GIT_TERMINAL_PROMPT="0",
        GIT_OPTIONAL_LOCKS="0",
        LC_ALL="C",
    )
    result = subprocess.run(
        ["git", "--no-replace-objects", "-c", "core.fsmonitor=false", *arguments],
        cwd=workspace,
        env=env,
        input=data,
        capture_output=True,
        check=False,
    )
    _require(
        result.returncode == 0,
        f"git {arguments[0]} failed: {os.fsdecode(result.stderr).strip()}",
    )
    return result.stdout


def _workspace(path):
    lexical = Path(os.path.abspath(path))
    root = Path(path).resolve(strict=True)
    top = Path(
        os.fsdecode(_git(root, "rev-parse", "--show-toplevel").rstrip(b"\n"))
    ).resolve(strict=True)
    _require(root == top, "workspace must be the checkout root")
    return lexical, root


def _commit(workspace, sha, label):
    _require(
        isinstance(sha, str) and _OID.fullmatch(sha),
        f"{label} must be a full Git object ID",
    )
    _require(
        _git(workspace, "rev-parse", "--verify", f"{sha}^{{commit}}").strip()
        == sha.encode(),
        f"{label} must identify the commit itself",
    )
    return sha


def _diff_digest(workspace, baseline, candidate):
    diff = _git(
        workspace, *_DIFF, "--raw", "--no-abbrev", "-z", baseline, candidate, "--"
    )
    return hashlib.sha256(diff).hexdigest()


def git_diff_digest(workspace, baseline_sha, candidate_sha):
    """Hash the raw NUL-delimited diff (paths, modes and full blob IDs) of two commits."""
    _, root = _workspace(workspace)
    return _diff_digest(
        root,
        _commit(root, baseline_sha, "baseline_sha"),
        _commit(root, candidate_sha, "candidate_sha"),
    )


def _numstat(workspace, baseline, candidate):
    raw = _git(workspace, *_DIFF, "--numstat", "-z", baseline, candidate, "--")
    rows = {}
    for row in raw.split(b"\0")[:-1]:
        added, deleted, name = row.split(b"\t", 2)
        path = os.fsdecode(name)
        _require(
            path and path not in rows, "git numstat did not return unique changed paths"
        )
        rows[path] = (
            (None, None) if added == deleted == b"-" else (int(added), int(deleted))
        )
    _require(not raw or raw.endswith(b"\0"), "git numstat was not NUL-terminated")
    return rows


def _checkout(workspace, expected_head):
    _require(
        _git(workspace, "rev-parse", "--verify", "HEAD").strip()
        == expected_head.encode(),
        "workspace HEAD is not the follow-up commit",
    )
    index = _git(workspace, "ls-files", "-v", "-z")
    _require(
        not any(row[:1] == b"S" or row[:1].islower() for row in index.split(b"\0")),
        "follow-up checkout index hides tracked paths via skip-worktree or assume-unchanged",
    )
    # Status can otherwise invoke arbitrary local clean/process filters while
    # refreshing stat-dirty tracked files. Ignore work inside gitlinks, not updates
    # to the gitlink commit itself, to avoid running submodule status commands.
    config = _git(workspace, "config", "--null", "--name-only", "--list")
    drivers = {
        key.rsplit(b".", 1)[0]
        for key in config.split(b"\0")
        if key.startswith(b"filter.")
    }
    overrides = [
        arg
        for driver in sorted(drivers)
        for option in ("clean=", "process=", "required=false")
        for arg in ("-c", os.fsdecode(driver) + "." + option)
    ]
    _require(
        not _git(
            workspace,
            *overrides,
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            "--ignore-submodules=dirty",
        ),
        "follow-up checkout has tracked, staged, or untracked changes",
    )


def _scan_spec(workspace, lexical_root, candidate, followup, spec_path):
    lexical = Path(os.path.abspath(spec_path))
    resolved = Path(spec_path).resolve(strict=True)
    _require(
        not any(
            path.is_relative_to(root)
            for path in (lexical, resolved)
            for root in (lexical_root, workspace)
        ),
        "hidden spec is inside the candidate workspace",
    )
    metadata = resolved.stat()
    _require(stat.S_ISREG(metadata.st_mode), "hidden spec must be a regular file")
    content = resolved.read_bytes()
    _require(
        content and len(content) == metadata.st_size,
        "hidden spec is empty or changed during the scan",
    )
    digest = hashlib.sha256(content).hexdigest()
    spec = _object(_json(content), "hidden spec")
    lf = content.replace(b"\r\n", b"\n")
    variants = {content, lf, lf.replace(b"\n", b"\r\n")}
    digests_by_size = {}
    for variant in variants:
        digests_by_size.setdefault(len(variant), set()).add(
            hashlib.sha256(variant).hexdigest()
        )
    blobs = {
        _git(workspace, "hash-object", "--stdin", data=variant).strip()
        for variant in variants
    }

    # Tree entries identify even a promised/missing blob in a partial checkout.
    # Checking the original candidate, not just HEAD, catches copies removed by the follow-up.
    for label, head in (("original candidate", candidate), ("follow-up", followup)):
        tree = _git(workspace, "ls-tree", "-r", "-z", "--full-tree", head)
        for row in tree.split(b"\0")[:-1]:
            _, kind, oid = row.partition(b"\t")[0].split(b" ")
            _require(
                kind != b"blob" or oid not in blobs,
                f"a hidden spec copy is tracked in the {label} tree",
            )

    visited = set()
    pending = [workspace]
    git_dirs = _git(
        workspace,
        "rev-parse",
        "--path-format=absolute",
        "--git-dir",
        "--git-common-dir",
    )
    pending.extend(Path(os.fsdecode(path)) for path in git_dirs.splitlines())
    while pending:
        directory = pending.pop().resolve(strict=True)
        _require(
            not resolved.is_relative_to(directory) or directory == workspace,
            "a workspace directory link exposes the hidden spec",
        )
        if directory in visited:
            continue
        visited.add(directory)
        with os.scandir(directory) as entries:
            for entry in entries:
                try:
                    info = entry.stat(follow_symlinks=True)
                except FileNotFoundError:
                    if entry.is_symlink():
                        continue  # An already dangling link cannot expose the existing spec.
                    raise
                if stat.S_ISDIR(info.st_mode):
                    pending.append(Path(entry.path))
                elif stat.S_ISREG(info.st_mode):
                    duplicate = info.st_ino and os.path.samestat(info, metadata)
                    fingerprints = digests_by_size.get(info.st_size)
                    if not duplicate and fingerprints:
                        with open(entry.path, "rb") as stream:
                            duplicate = (
                                hashlib.file_digest(stream, "sha256").hexdigest()
                                in fingerprints
                            )
                    if not duplicate and Path(entry.name).suffix.lower() == ".json":
                        try:
                            duplicate = _json(Path(entry.path).read_bytes()) == spec
                        except (ValueError, RecursionError):
                            pass  # A malformed JSON file may still be caught by the byte match.
                    _require(
                        not duplicate,
                        "hidden spec is copied or linked inside the workspace",
                    )

    ordered = sorted(blobs)
    presence = _git(
        workspace,
        "cat-file",
        "--batch-check=%(objectname) %(objecttype)",
        data=b"\n".join(ordered) + b"\n",
    )
    _require(
        presence.splitlines() == [blob + b" missing" for blob in ordered],
        "a hidden spec copy is present in the local Git object store",
    )
    return spec, digest


def _unique_pairs(fields):
    obj = {}
    for key, value in fields:
        _require(key not in obj, f"duplicate JSON key: {key}")
        obj[key] = value
    return obj


def _json(content):
    return json.loads(content, object_pairs_hook=_unique_pairs)


def _matches(path, scopes):
    return any(path == scope or path.startswith(scope + "/") for scope in scopes)


def _test_statuses(run, key, required, label):
    observed = _object(run.get(key), f"{label}.{key}")
    _require(
        set(observed) == set(required),
        f"{label}.{key} must name exactly the declared checks",
    )
    _require(
        all(status in ("pass", "fail") for status in observed.values()),
        f"{label}.{key} contains a missing or unexecuted check",
    )
    return observed


def _receipts(test_receipt, spec, digest, candidate, followup, evidence_kind):
    receipt = _object(test_receipt, "test_receipt")
    _require(
        receipt.get("evidence_kind") == evidence_kind,
        "test receipt evidence_kind does not match evaluation",
    )
    author = _identity(spec.get("author"), "spec.author")
    reviewer = _identity(receipt.get("reviewer"), "test_receipt.reviewer")
    _require(
        reviewer != author,
        "the receipt reviewer must be independent of the spec author",
    )
    _require(
        receipt.get("spec_sha256") == digest,
        "test receipt does not bind the exact hidden spec",
    )
    hidden = _texts(spec.get("hidden_checks"), "hidden_checks")
    regression = _texts(spec.get("regression_checks"), "regression_checks")
    _require(
        set(hidden).isdisjoint(regression),
        "hidden and regression checks must have different names",
    )
    runs = {}
    for label, head in (("before", candidate), ("after", followup)):
        run = _object(receipt.get(label), label)
        _require(
            run.get("head") == head, f"{label} receipt is not bound to its exact head"
        )
        runs[label] = {
            "hidden": _test_statuses(run, "hidden", hidden, label),
            "regression": _test_statuses(run, "regression", regression, label),
        }
    return runs


def _report(evidence_kind, limitations):
    return {
        "evidence_kind": evidence_kind,
        "passed": False,
        "findings": [],
        "limitations": list(limitations),
        "causal_claims_allowed": False,
    }


def evaluate_next_change(
    workspace,
    candidate_sha,
    followup_sha,
    hidden_spec_path,
    test_receipt,
    *,
    evidence_kind,
):
    """Evaluate a single-parent, independently specified follow-up checked out at HEAD."""
    report = _report(evidence_kind, _NEXT_LIMITS)
    try:
        _require(evidence_kind in _EVIDENCE_KINDS, "unsupported evidence_kind")
        lexical, root = _workspace(workspace)
        candidate = _commit(root, candidate_sha, "candidate_sha")
        followup = _commit(root, followup_sha, "followup_sha")
        report.update(candidate_sha=candidate, followup_sha=followup)
        parents = [
            line[7:]
            for line in _git(root, "cat-file", "commit", followup)
            .partition(b"\n\n")[0]
            .split(b"\n")
            if line.startswith(b"parent ")
        ]
        _require(
            parents == [candidate.encode()],
            "the follow-up must have the candidate as its sole direct parent",
        )
        spec, digest = _scan_spec(root, lexical, candidate, followup, hidden_spec_path)
        _checkout(root, followup)
        rows = _numstat(root, candidate, followup)
        added = sum(count for count, _ in rows.values() if count is not None)
        deleted = sum(count for _, count in rows.values() if count is not None)
        binaries = sorted(path for path, (count, _) in rows.items() if count is None)
        report["footprint"] = {
            "changed_paths": sorted(rows),
            "files_changed": len(rows),
            "lines_added": added,
            "lines_deleted": deleted,
            "loc_changed": None if binaries else added + deleted,
            "binary_paths": binaries,
            "files": [
                {
                    "path": path,
                    "lines_added": rows[path][0],
                    "lines_deleted": rows[path][1],
                }
                for path in sorted(rows)
            ],
        }
        _require(rows, "the follow-up has no changed paths")
        _text(spec.get("prompt"), "hidden spec prompt")
        modules = _paths(spec.get("expected_modules"), "expected_modules")
        protected = _paths(
            spec.get("protected_api_surfaces"), "protected_api_surfaces", optional=True
        )
        outside = sorted(path for path in rows if not _matches(path, modules))
        touched = sorted(path for path in rows if _matches(path, protected))
        if outside:
            report["findings"].append(
                f"changed paths outside expected modules: {outside!r}"
            )
        if touched:
            report["findings"].append(
                f"changed paths touch protected API surfaces: {touched!r}"
            )
        runs = _receipts(test_receipt, spec, digest, candidate, followup, evidence_kind)
        report["tests"] = runs
        before, after = runs["before"], runs["after"]
        report["newly_passing_hidden_checks"] = sorted(
            name
            for name, status in before["hidden"].items()
            if status == "fail" and after["hidden"][name] == "pass"
        )
        if not any(status == "fail" for status in before["hidden"].values()):
            report["findings"].append("no hidden check failed before the follow-up")
        for label, checks in runs.items():
            failures = sorted(
                name
                for name, status in checks["regression"].items()
                if status == "fail"
            )
            if failures:
                report["findings"].append(f"{label} regression failures: {failures!r}")
        failures = sorted(
            name for name, status in after["hidden"].items() if status == "fail"
        )
        if failures:
            report["findings"].append(
                f"hidden checks still failing after the follow-up: {failures!r}"
            )
        _checkout(root, followup)
    except (OSError, ValueError, TypeError, RuntimeError) as error:
        report["findings"].append(str(error))
    report["passed"] = not report["findings"]
    return report


def _binding(record, binding, label):
    _require(
        record.get("evidence_kind") == binding["evidence_kind"],
        f"{label} evidence_kind does not match evaluation",
    )
    _require(
        all(record.get(key) == value for key, value in binding.items()),
        f"{label} is not bound to the exact baseline, candidate and diff",
    )


def _changed_ranges(workspace, baseline, candidate, path):
    patch = _git(
        workspace,
        *_DIFF,
        "--unified=0",
        "--inter-hunk-context=0",
        "--no-indent-heuristic",
        "--diff-algorithm=myers",
        baseline,
        candidate,
        "--",
        ":(literal)" + path,
    )
    ranges = {side: [] for side in _SIDES}
    for hunk in _HUNK.finditer(patch):
        for side, (start, count) in zip(
            _SIDES, ((hunk[1], hunk[2]), (hunk[3], hunk[4]))
        ):
            first = int(start)
            length = int(count) if count else 1
            if length:
                ranges[side].append(range(first, first + length))
    return ranges


def _inventory(workspace, binding, paths, decision_inventory):
    inventory = _object(decision_inventory, "decision_inventory")
    _binding(inventory, binding, "decision inventory")
    reviewer = _identity(inventory.get("reviewer"), "decision_inventory.reviewer")
    decisions, covered, range_cache = {}, set(), {}
    for entry in _list(inventory.get("decisions"), "decisions"):
        decision = _object(entry, "decision")
        key = _text(decision.get("id"), "decision.id")
        _require(key not in decisions, f"duplicate decision: {key}")
        _require(
            decision.get("kind") in ("architecture", "assumption", "hardening"),
            f"invalid decision kind: {key}",
        )
        _text(decision.get("summary"), f"summary of {key}")
        for raw_anchor in _list(decision.get("anchors"), f"anchors of {key}"):
            anchor = _object(raw_anchor, f"anchor of {key}")
            path = _git_path(anchor.get("path"), f"anchor path of {key}")
            _require(path in paths, f"decision {key} anchor is not in the diff: {path}")
            if path not in range_cache:
                range_cache[path] = _changed_ranges(
                    workspace, binding["baseline_sha"], binding["candidate_sha"], path
                )
            ranges = range_cache[path]
            side, line = anchor.get("side"), anchor.get("line")
            if not any(ranges.values()):
                _require(
                    side == "file" and line is None,
                    f"non-text change {path} requires a file-level anchor",
                )
            else:
                _require(
                    side in _SIDES
                    and type(line) is int
                    and line > 0
                    and any(line in part for part in ranges[side]),
                    f"decision {key} anchor is not a changed line: {path}",
                )
            covered.add(path)
        decisions[key] = decision
    incidental = set()
    for entry in _list(
        inventory.get("incidental"), "incidental classifications", optional=True
    ):
        item = _object(entry, "incidental classification")
        path = _git_path(item.get("path"), "incidental path")
        _require(
            path in paths and path not in covered and path not in incidental,
            f"invalid incidental classification: {path}",
        )
        _text(item.get("rationale"), f"incidental rationale for {path}")
        incidental.add(path)
    unclassified = sorted(paths - covered - incidental)
    _require(
        not unclassified,
        f"inventory does not classify all changed files: {unclassified!r}",
    )
    _require(
        any(item["kind"] == "architecture" for item in decisions.values()),
        "no architectural decision to verify",
    )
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
        key = _text(item.get("decision_id"), "disclosure.decision_id")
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
        key = _text(item.get("id"), "round.id")
        decision_id = _text(item.get("decision_id"), "round.decision_id")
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


def _attestations(answer_attestations, binding, participants, rounds):
    verified = set()
    aligned_rounds = {
        key
        for key, round_record in rounds.items()
        if round_record["verdict"] == "aligned"
    }
    for entry in _list(answer_attestations, "answer_attestations", optional=True):
        attestation = _object(entry, "answer attestation")
        _binding(attestation, binding, "answer attestation")
        key = _text(attestation.get("round_id"), "attestation.round_id")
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
    """Check inventory coverage and independently reviewed probe answers against a commit diff."""
    report = _report(evidence_kind, _COMPREHENSION_LIMITS)
    try:
        _require(evidence_kind in _EVIDENCE_KINDS, "unsupported evidence_kind")
        _, root = _workspace(workspace)
        baseline = _commit(root, baseline_sha, "baseline_sha")
        candidate = _commit(root, candidate_sha, "candidate_sha")
        binding = {
            "evidence_kind": evidence_kind,
            "baseline_sha": baseline,
            "candidate_sha": candidate,
            "diff_sha256": _diff_digest(root, baseline, candidate),
        }
        report.update(binding)
        paths = set(_numstat(root, baseline, candidate))
        report["changed_paths"] = sorted(paths)
        reviewer, decisions = _inventory(root, binding, paths, decision_inventory)
        participants, disclosures, rounds, ledger = _probe(
            probe_record, binding, reviewer, decisions
        )
        report.update(dispositions=disclosures, ledger=ledger)
        verified = _attestations(
            answer_attestations, binding, participants | {reviewer}, rounds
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    next_change = commands.add_parser(
        "next-change",
        help="compare a candidate with an independently specified follow-up",
    )
    for argument in (
        "workspace",
        "candidate_sha",
        "followup_sha",
        "hidden_spec_path",
        "test_receipt",
    ):
        next_change.add_argument(argument)
    comprehension = commands.add_parser(
        "comprehension", help="verify decisions, disclosures and probe evidence"
    )
    for argument in (
        "workspace",
        "baseline_sha",
        "candidate_sha",
        "decision_inventory",
        "probe_record",
        "answer_attestations",
    ):
        comprehension.add_argument(argument)
    for command in (next_change, comprehension):
        command.add_argument("--evidence-kind", required=True, choices=_EVIDENCE_KINDS)
    args = parser.parse_args(argv)
    kind = args.evidence_kind
    limits = _NEXT_LIMITS if args.command == "next-change" else _COMPREHENSION_LIMITS
    try:
        if args.command == "next-change":
            report = evaluate_next_change(
                args.workspace,
                args.candidate_sha,
                args.followup_sha,
                args.hidden_spec_path,
                _json(Path(args.test_receipt).read_bytes()),
                evidence_kind=kind,
            )
        else:
            report = verify_comprehension(
                args.workspace,
                args.baseline_sha,
                args.candidate_sha,
                _json(Path(args.decision_inventory).read_bytes()),
                _json(Path(args.probe_record).read_bytes()),
                _json(Path(args.answer_attestations).read_bytes()),
                evidence_kind=kind,
            )
    except (OSError, ValueError) as error:
        report = _report(kind, limits)
        report["findings"].append(str(error))
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
