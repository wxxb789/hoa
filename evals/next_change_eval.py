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
    "and equivalent JSON regardless of filename. Unreadable files prevent a verdict.",
    "Both pinned trees are scanned for equivalent JSON; unavailable blobs prevent a verdict. The local "
    "object store is also checked for exact and line-ending variants. Embedded or otherwise transformed "
    "copies, historical link targets, and other workspaces are not reconstructed.",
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


def _id(value, label):
    _require(
        _text(value, label) == value, f"{label} must not have surrounding whitespace"
    )
    return value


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


def _git_invocation(workspace, *arguments):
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
    return ["git", "--no-replace-objects", "-c", "core.fsmonitor=false", *arguments], {
        "cwd": workspace,
        "env": env,
    }


def _git(workspace, *arguments, data=None):
    command, options = _git_invocation(workspace, *arguments)
    result = subprocess.run(
        command,
        **options,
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


def _raw_diff(workspace, baseline, candidate):
    return _git(
        workspace, *_DIFF, "--raw", "--no-abbrev", "-z", baseline, candidate, "--"
    )


def git_diff_digest(workspace, baseline_sha, candidate_sha):
    """Hash the raw NUL-delimited diff (paths, modes and full blob IDs) of two commits."""
    _, root = _workspace(workspace)
    diff = _raw_diff(
        root,
        _commit(root, baseline_sha, "baseline_sha"),
        _commit(root, candidate_sha, "candidate_sha"),
    )
    return hashlib.sha256(diff).hexdigest()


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


def _equivalent_spec(content, variants, spec):
    if content in variants:
        return True
    try:
        # A permissive reader can recover the spec even from duplicate-key JSON.
        return json.loads(content) == spec
    except (json.JSONDecodeError, UnicodeDecodeError):
        return False


def _scan_spec_trees(workspace, candidate, followup, exact_blobs, variants, spec):
    blobs = {}
    for label, head in (("original candidate", candidate), ("follow-up", followup)):
        tree = _git(workspace, "ls-tree", "-r", "-z", "--full-tree", head)
        entries = tree.split(b"\0")
        _require(not entries.pop(), f"git ls-tree was not NUL-terminated for {label}")
        for row in entries:
            _, kind, oid = row.partition(b"\t")[0].split(b" ")
            if kind == b"blob":
                _require(
                    oid not in exact_blobs,
                    f"a hidden spec copy is tracked in the {label} tree",
                )
                blobs.setdefault(oid, label)

    # Keep one Git process, reading one blob at a time rather than buffering both trees.
    command, options = _git_invocation(workspace, "cat-file", "--batch")
    with subprocess.Popen(
        command,
        **options,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as batch:
        try:
            for oid, label in blobs.items():
                batch.stdin.write(oid + b"\n")
                batch.stdin.flush()
                header = batch.stdout.readline().split()
                unavailable = f"cannot read blob {oid.decode()} from the {label} tree"
                _require(
                    len(header) == 3
                    and header[:2] == [oid, b"blob"]
                    and header[2].isdigit(),
                    unavailable,
                )
                size = int(header[2])
                content = batch.stdout.read(size)
                _require(
                    len(content) == size and batch.stdout.read(1) == b"\n", unavailable
                )
                _require(
                    not _equivalent_spec(content, variants, spec),
                    f"a hidden spec copy is tracked in the {label} tree",
                )
            batch.stdin.close()
            _require(
                batch.wait() == 0, "git cat-file failed while scanning pinned trees"
            )
        except BaseException:
            batch.kill()
            raise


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
    variants = (content, lf, lf.replace(b"\n", b"\r\n"))
    blobs = {
        _git(workspace, "hash-object", "--stdin", data=variant).strip()
        for variant in set(variants)
    }
    _scan_spec_trees(workspace, candidate, followup, blobs, variants, spec)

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
                    message = "hidden spec is copied or linked inside the workspace"
                    _require(
                        not info.st_ino or not os.path.samestat(info, metadata), message
                    )
                    content = Path(entry.path).read_bytes()
                    _require(
                        len(content) == info.st_size,
                        f"workspace file changed during the scan: {entry.path}",
                    )
                    _require(not _equivalent_spec(content, variants, spec), message)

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
        "comprehension",
        help="verify decisions, disclosures and probe evidence",
        description=(
            "Verify decisions, disclosures and probe evidence. Answer attestations "
            "need the answer_context_sha256 from comprehension_answer_digest()."
        ),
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
