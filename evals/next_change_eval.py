"""Offline evaluation of a follow-up change and reverse-alignment evidence.

Records attest to independently performed work; this module neither runs receipt
commands nor uses reported identities as proof of who performed the work.
"""

import argparse
import hashlib
import json
import os
import stat
import subprocess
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
    from . import comprehension_eval as _comprehension
else:
    _path = _directory / "comprehension_eval.py"
    _name = "_hoa_evals_comprehension_" + hashlib.sha256(os.fsencode(_path)).hexdigest()
    _comprehension = sys.modules.get(_name)
    if _comprehension is None:
        _spec = spec_from_file_location(_name, _path)
        _comprehension = module_from_spec(_spec)
        _spec.loader.exec_module(_comprehension)
        _comprehension = sys.modules.setdefault(_name, _comprehension)
    # Use the same evidence module as the comprehension functions we re-export.
    _evidence = _comprehension._evidence

_DIFF = _evidence._DIFF
_EVIDENCE_KINDS = _evidence._EVIDENCE_KINDS
EvidenceError = _evidence.EvidenceError
_commit = _evidence._commit
_git = _evidence._git
_git_invocation = _evidence._git_invocation
_git_path = _evidence._git_path
_identity = _evidence._identity
_list = _evidence._list
_object = _evidence._object
_raw_diff = _evidence._raw_diff
_report = _evidence._report
_require = _evidence._require
_text = _evidence._text
_workspace = _evidence._workspace

_COMPREHENSION_LIMITS = _comprehension._COMPREHENSION_LIMITS
comprehension_answer_digest = _comprehension.comprehension_answer_digest
verify_comprehension = _comprehension.verify_comprehension


_NEXT_LIMITS = [
    "The workspace scan follows readable filesystem links and checks exact bytes, line-ending variants, "
    "and equivalent JSON regardless of filename. Unreadable files prevent a verdict.",
    "Both pinned trees are scanned for equivalent JSON; unavailable blobs prevent a verdict. The local "
    "object store is also checked for exact and line-ending variants. Embedded or otherwise transformed "
    "copies, historical link targets, and other workspaces are not reconstructed.",
    "Receipt identities, independent predeclaration and runner isolation are attestations, not authenticated or rerun. "
    "The local workspace must be quiescent during the evaluation.",
]


def _texts(value, label, *, optional=False):
    items = [_text(item, label) for item in _list(value, label, optional=optional)]
    _require(len(set(items)) == len(items), f"{label} contains duplicates")
    return items


def _paths(value, label, *, optional=False):
    paths = [_git_path(item, label) for item in _list(value, label, optional=optional)]
    _require(len(set(paths)) == len(paths), f"{label} contains duplicates")
    return paths


def git_diff_digest(workspace, baseline_sha, candidate_sha):
    """Hash the raw NUL-delimited diff (paths, modes and full blob IDs) of two commits."""
    _, root = _workspace(workspace)
    diff = _raw_diff(
        root,
        _commit(root, baseline_sha, "baseline_sha"),
        _commit(root, candidate_sha, "candidate_sha"),
    )
    return hashlib.sha256(diff).hexdigest()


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
