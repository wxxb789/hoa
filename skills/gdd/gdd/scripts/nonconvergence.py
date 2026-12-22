"""Frozen stage oracles and deterministic stop rules for GDD."""

from __future__ import annotations

import hashlib
import json
import ntpath
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import agent_run
import gdd_process
from gdd_commit import git_inventory
from gdd_launch import active_runs, resolve_lineage_dir
from gdd_plan import dispatch_run_name, ledger_rows, run_state_for, state_file
from gdd_stage import AUTHORING_STAGES, _validate_repo_relative_pattern, goal_requires_oracle
from gdd_wave2 import count_open_json_findings
from repo_identity import normalize_repo, repo_common_root

ORACLE_SCHEMA = "gdd-oracle:v1"
STOP_SCHEMA = "gdd-premise-reopen:v1"
EPOCH_SCHEMA = "gdd-oracle-epoch:v1"
TIMEOUT = 120
FIX_STAGES = frozenset({"fix", "apply"})
INSPECTION_STAGES = frozenset({"review", "simplify"})
STOP_CODES = frozenset({
    "repeated_failure", "fixes_not_converging", "diff_growth", "out_of_scope",
    "mixed_without_preserved_challenge",
})
TIMING = re.compile(
    r"(?i)\b((?:elapsed|duration(?:_s)?|time|wall(?:_time)?)\s*[:=]\s*"
    r"|(?:(?:passed|failed|errors?|skipped|deselected|completed|finished|ran)\s+in|took)\s+)"
    r"\d+(?:\.\d+)?\s*(?:ns|[µu]s|ms|s|seconds?|milliseconds?|minutes?|min)\b"
)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _json_bytes(value):
    return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _read_object(path, *, raw=None):
    try:
        data = json.loads(path.read_bytes() if raw is None else raw)
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"expected a JSON object: {path}")
    return data


def _write_record(path, value, *, immutable):
    data = _json_bytes(value)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as scratch:
        temporary = Path(scratch) / "record.json"
        temporary.write_bytes(data)
        if immutable:
            try:
                os.link(temporary, path)
            except FileExistsError:
                if path.is_symlink() or path.read_bytes() != data:
                    raise ValueError(f"immutable record already exists: {path}") from None
        else:
            temporary.replace(path)


def _git(repo, *argv):
    return gdd_process.run(
        ["git", "-C", str(repo), *argv], capture_output=True, check=True
    ).stdout


def repo_root(repo):
    return Path(os.fsdecode(_git(repo, "rev-parse", "--show-toplevel").strip())).resolve()


def _head(repo):
    return _git(repo, "rev-parse", "HEAD^{commit}").decode("ascii").strip()


def _candidate_digest(repo):
    """Hash live paths, Git modes and raw bytes, not HEAD or index blob IDs."""
    filemode, symlinks = (
        _git(repo, "config", "--type=bool", "--default=true", "--get", key).strip() == b"true"
        for key in ("core.filemode", "core.symlinks")
    )
    paths = {}
    for row in filter(None, _git(repo, "ls-files", "--stage", "-v", "-z").split(b"\0")):
        entry, name = row.split(b"\t", 1)
        flag, mode, _, stage = entry.split()
        if flag != b"H" or stage != b"0" or mode not in (b"100644", b"100755", b"120000"):
            raise ValueError(f"candidate has an unsupported index entry: {os.fsdecode(name)!r}")
        paths[name] = mode
    for name in filter(None, _git(repo, "ls-files", "--others", "--exclude-standard", "-z").split(b"\0")):
        if name.endswith(b"/"):
            raise ValueError(f"candidate contains an embedded repository: {os.fsdecode(name)!r}")
        paths.setdefault(name, b"100644")

    directories = {repo: True}

    def worktree_directory(path):
        if path not in directories:
            is_dir = False
            if worktree_directory(path.parent):
                try:
                    is_dir = stat.S_ISDIR(path.lstat().st_mode)
                except FileNotFoundError:
                    pass
                if is_dir and path.is_junction():
                    raise ValueError(f"candidate contains a junction: {path}")
            directories[path] = is_dir
        return directories[path]

    digest = hashlib.sha256()
    for name, index_mode in sorted(paths.items()):
        decoded = os.fsdecode(name)
        relative = Path(decoded)
        if relative.anchor or ".." in relative.parts or relative.as_posix() != decoded:
            raise ValueError(f"candidate has an unsupported path: {name!r}")
        path = repo / relative
        if not worktree_directory(path.parent):
            continue  # The tracked path was removed or replaced along with a parent.
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(mode):
            git_mode = b"120000"
            content = hashlib.sha256(os.fsencode(os.readlink(path))).digest()
        elif stat.S_ISREG(mode):
            if not symlinks and index_mode == b"120000":
                git_mode = index_mode  # Git checks out symlinks as plain files here.
            else:
                executable = (mode & stat.S_IXUSR) if filemode else index_mode == b"100755"
                git_mode = b"100755" if executable else b"100644"
            with path.open("rb") as handle:
                content = hashlib.file_digest(handle, "sha256").digest()
        elif stat.S_ISDIR(mode) and not path.is_junction():
            continue  # A directory replacing a tracked file contributes only its children.
        else:
            raise ValueError(f"candidate contains an unsupported file type: {path}")
        digest.update(name + b"\0" + git_mode + b"\0" + content)
    return digest.hexdigest()


def _candidate_matches(repo, head, dirty, digest):
    return _head(repo) == head and git_inventory(repo) == dirty and _candidate_digest(repo) == digest


def _segment(name):
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", name)
        or name.endswith(".")
        or ntpath.isreserved(name)
    ):
        raise ValueError(f"invalid portable state name: {name!r}")
    return name


def _worktree_paths(repo):
    """All live Git checkout paths sharing the same common repository, including `repo`."""
    paths = [os.path.realpath(str(repo))]
    try:
        proc = gdd_process.run(
            ["git", "-C", str(repo), "worktree", "list", "--porcelain"],
            capture_output=True, text=True,
        )
    except OSError:
        proc = None
    if proc is not None and proc.returncode == 0:
        for line in (proc.stdout or "").splitlines():
            if line.startswith("worktree "):
                wt = os.path.realpath(line[len("worktree "):].strip())
                if wt not in paths:
                    paths.append(wt)
    return paths


def _oracle_path_for_key(key, repo, goal, *, require_safe=True):
    state = Path(state_file()).expanduser().resolve().parent
    folder = (state / key / "oracles").resolve()
    path = folder / f"{_segment(goal)}.json"
    if require_safe and (not folder.is_relative_to(state) or path.resolve().is_relative_to(repo) or path.is_symlink()):
        raise ValueError(f"oracle state must be outside the worktree and not a symlink: {path}")
    return path


def _oracle_path(repo, goal, *, require_safe=True):
    canonical = repo_common_root(repo)
    key = _sha(os.fsencode(os.path.normcase(canonical)))
    path = _oracle_path_for_key(key, repo, goal, require_safe=require_safe)
    if not path.exists() and not path.is_symlink():
        # Discover legacy worktree-path keyed oracles across ALL sibling worktrees of this repo
        # so switching worktrees or upgrading never silently drops constraints or resets history.
        legacy_hits = []
        for wt in _worktree_paths(repo):
            wt_key = _sha(os.fsencode(os.path.normcase(wt)))
            if wt_key == key:
                continue
            legacy_path = _oracle_path_for_key(wt_key, repo, goal, require_safe=require_safe)
            if (
                legacy_path.exists()
                or legacy_path.is_symlink()
                or legacy_path.with_suffix(".runs").exists()
                or legacy_path.with_suffix(".runs").is_symlink()
            ):
                legacy_hits.append(legacy_path)
        if len(legacy_hits) == 1:
            return legacy_hits[0]
        if len(legacy_hits) > 1:
            raise ValueError(
                f"ambiguous legacy worktree oracles for goal {goal}: "
                f"{', '.join(str(p) for p in legacy_hits)}"
            )
    return path


def _path(repo, name):
    if not isinstance(name, str) or "\\" in name or ":" in name:
        raise ValueError(f"expected a portable repo-relative file path: {name!r}")
    _validate_repo_relative_pattern(name, label="oracle path")
    path = repo / name
    if (
        path.relative_to(repo).as_posix() != name
        or path.resolve() != path
        or path.relative_to(repo).parts[0] == ".git"
        or not path.is_file()
    ):
        raise ValueError(f"oracle path must name a regular repo file without symlinks: {name!r}")
    return path


def _paths(repo, names):
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise ValueError("oracle paths must be a list of file paths")
    return {name: _file_hash(repo, name) for name in sorted(set(names))}


def _file_hash(repo, name):
    with _path(repo, name).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _argv(value):
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(token, str) and "\0" not in token for token in value)
        or not value[0].strip()
    ):
        raise ValueError(f"expected a non-empty command argv array: {value!r}")
    return value


def _scope(patterns):
    if not isinstance(patterns, (list, tuple)) or not all(isinstance(p, str) for p in patterns):
        raise ValueError("scope must be a list of repo-relative globs")
    for pattern in patterns:
        _validate_repo_relative_pattern(pattern, label="scope pattern")
        if "\\" in pattern or ":" in pattern:
            raise ValueError(f"scope patterns must use portable relative paths: {pattern!r}")
    return tuple(sorted(set(patterns)))


def _other_checkout(name, repo):
    state, _ = run_state_for(name)
    return (
        isinstance(state.get("cwd"), str)
        and repo_common_root(state["cwd"]) != repo_common_root(repo)
    )


@dataclass(frozen=True)
class Oracle:
    repo: Path
    goal: str
    path: Path
    digest: str
    base: str
    targets: dict[str, str]
    invariants: dict[str, str]
    commands: tuple[tuple, ...]
    scope: tuple[str, ...]
    out_of_scope: tuple[str, ...]

    @property
    def attempts(self):
        path = self.path.with_suffix(".runs")
        if path.is_symlink() or path.resolve().is_relative_to(self.repo):
            raise ValueError(f"attempt state must be outside the worktree and not a symlink: {path}")
        return path


def stage_oracle(repo, goal, goal_file, *, required):
    repo = Path(repo)
    if required or goal_requires_oracle(goal_file):
        return load_oracle(repo, goal)
    try:
        path = _oracle_path(repo, goal, require_safe=False)
    except ValueError:
        return None
    attempts = path.with_suffix(".runs")
    if path.exists() or path.is_symlink() or attempts.exists() or attempts.is_symlink():
        return load_oracle(repo, goal)
    return None


def load_oracle(repo, goal):
    path = _oracle_path(repo, goal)
    if not path.exists():
        raise ValueError(f"oracle freeze required before authoring: run oracle-freeze for {goal} ({path})")
    raw = path.read_bytes()
    data = _read_object(path, raw=raw)
    recorded_repo = data.get("repo")
    recorded_common = data.get("repo_common_root") or (
        repo_common_root(recorded_repo) if isinstance(recorded_repo, str) else ""
    )
    if (
        data.get("schema") != ORACLE_SCHEMA
        or recorded_common != repo_common_root(repo)
        or data.get("goal") != goal
    ):
        raise ValueError(f"oracle identity mismatch: {path}")
    targets, invariants = data.get("targets"), data.get("invariants")
    if not targets or not all(
        isinstance(paths, dict) and all(
            isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) for digest in paths.values()
        ) for paths in (targets, invariants)
    ):
        raise ValueError(f"invalid oracle path hashes: {path}")
    base = data.get("frozen_head")
    if not isinstance(base, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base):
        raise ValueError(f"invalid frozen head: {path}")
    if not isinstance(data.get("invariant_commands"), list):
        raise ValueError(f"invalid invariant commands: {path}")
    commands = (("oracle", tuple(_argv(data.get("verifier")))),) + tuple(
        ("invariant", tuple(_argv(argv))) for argv in data["invariant_commands"]
    )
    # Reject cross-worktree execution if any frozen argv token hard-codes the original checkout
    # path (e.g. `python /wt-a/oracle.py`), which would silently verify worktree A from worktree B.
    if isinstance(recorded_repo, str) and recorded_repo:
        recorded_real = os.path.normcase(os.path.realpath(recorded_repo))
        current_real = os.path.normcase(os.path.realpath(str(repo)))
        if recorded_real != current_real:
            for _, argv in commands:
                for token in argv:
                    candidates = [token]
                    if "=" in token:
                        candidates.append(token.split("=", 1)[1])
                    for cand in candidates:
                        norm_tok = os.path.normcase(os.path.realpath(cand)) if os.path.isabs(cand) else ""
                        if norm_tok and (
                            norm_tok == recorded_real
                            or norm_tok.startswith(recorded_real + os.sep)
                        ):
                            raise ValueError(
                                f"frozen oracle command binds absolute path inside original checkout "
                                f"{recorded_repo!r} ({token!r}); use repo-relative paths to verify across worktrees"
                            )
    return Oracle(
        repo, goal, path, _sha(raw), base, targets, invariants, commands,
        _scope(data.get("scope")), _scope(data.get("out_of_scope")),
    )


def freeze_oracle(repo, goal, verifier, targets, *, manifest=None, scope=(), out_of_scope=()):
    path = _oracle_path(repo, goal)
    if active_runs(str(repo)):
        raise ValueError(f"cannot freeze an oracle while a writer is active in {repo}")
    if any(
        stage == "implement" and (name := dispatch_run_name(note)) and not _other_checkout(name, repo)
        for stage, note in ledger_rows(state_file(), normalize_repo(str(repo)), goal, exact=True)
    ) and not path.is_file():
        raise ValueError(f"cannot freeze oracle after implementation was dispatched for {goal}")
    if not targets:
        raise ValueError("at least one frozen verifier target is required")
    if manifest is not None and set(manifest) - {"paths", "commands"}:
        raise ValueError("invariant manifest accepts only paths and commands")
    manifest = manifest or {}
    commands = manifest.get("commands", [])
    if not isinstance(commands, list):
        raise ValueError("invariant commands must be a list of argv arrays")
    head = _head(repo)
    target_hashes = _paths(repo, targets)
    invariant_hashes = _paths(repo, manifest.get("paths", []))
    protected = target_hashes.keys() | invariant_hashes.keys()
    blobs = _git(repo, "ls-tree", "-rz", head, "--", *sorted(protected))
    tracked = {
        os.fsdecode(row.split(b"\t", 1)[1]) for row in blobs.split(b"\0")
        if row.startswith((b"100644 blob ", b"100755 blob "))
    }
    dirty = {name for _, name in git_inventory(repo)}
    uncommitted = (dirty & protected) | (protected - tracked)
    if uncommitted or _head(repo) != head:
        raise ValueError(f"commit frozen oracle paths before freezing: {', '.join(sorted(uncommitted)) or 'HEAD moved'}")
    data = {
        "schema": ORACLE_SCHEMA,
        "repo": str(repo),
        "repo_common_root": repo_common_root(repo),
        "goal": goal,
        "frozen_head": head,
        "verifier": _argv(verifier),
        "targets": target_hashes,
        "invariants": invariant_hashes,
        "invariant_commands": [_argv(argv) for argv in commands],
        "scope": _scope(scope),
        "out_of_scope": _scope(out_of_scope),
    }
    _write_record(path, data, immutable=True)
    return {"status": "FROZEN", "path": str(path), "head_sha": head, "oracle_sha256": _sha(_json_bytes(data))}


def _drift(oracle):
    changed = {}
    for kind, paths in (("verifier", oracle.targets), ("invariant", oracle.invariants)):
        for name, expected in paths.items():
            try:
                observed = _file_hash(oracle.repo, name)
            except (OSError, ValueError):
                observed = None
            if observed != expected:
                changed.setdefault(kind, []).append(name)
    return changed


def _challenge_preserved(path, oracle, head, *, dirty):
    if not path or dirty:
        return False
    try:
        receipt = _read_object(Path(path).expanduser())
    except ValueError:
        return False
    if (
        receipt.get("status") != "PRESERVED"
        or receipt.get("base_sha") != oracle.base
        or receipt.get("head_sha") != head
    ):
        return False
    cells = receipt.get("cells")
    if not isinstance(cells, dict):
        return False
    for name, status in (
        ("clean_old", "PASS"), ("clean_new", "PASS"), ("base_old", "PASS"),
        ("fault_old", "ASSERTION_FAILURE"), ("fault_new", "ASSERTION_FAILURE"),
    ):
        item = cells.get(name)
        if not isinstance(item, dict) or item.get("status") != status or any(
            type(item.get(key)) is not int or item[key] < 1 for key in ("collected", "executed")
        ):
            return False
    return True


def stop_reasons(history, *, net_loc=0, out_of_scope=(), mixed=False, preserved=False, initial_net_loc=None):
    """Return mechanical stop reasons; unknown observations never count as zero."""
    reasons = []
    if len(history) >= 2:
        before, after = history[-2:]
        prior = {_canonicalize_failure_entry(row) for row in (before.get("failures") or ())}
        if after["stage"] in INSPECTION_STAGES and before["stage"] != after["stage"]:
            # A fix's green gates do not close findings on behalf of the next reviewer.
            inspection = next((row for row in reversed(history) if row is not after and row["stage"] == after["stage"]), {})
            prior.update(_canonicalize_failure_entry(row) for row in (inspection.get("failures") or ()))
        after_set = {_canonicalize_failure_entry(row) for row in (after.get("failures") or ())}
        repeated = sorted(prior & after_set)
        if repeated:
            reasons.append({"code": "repeated_failure", "signatures": repeated})

    fixing = [i for i, row in enumerate(history) if row["stage"] in FIX_STAGES or (
        i and row["stage"] == history[i - 1]["stage"] == "implement"
    )]
    transitions = []
    for i, end in zip(fixing, [*fixing[1:], len(history)]):
        before = history[i - 1] if i else {}
        after = history[i]
        followup = next((history[j] for j in range(end - 1, i, -1) if history[j]["stage"] in INSPECTION_STAGES), after)
        old, new = before.get("failures"), followup.get("failures")
        old_set = {_canonicalize_failure_entry(row) for row in (old or ())}
        new_set = {_canonicalize_failure_entry(row) for row in (new or ())}
        additions = (
            old is not None and new is not None and old_set - new_set and new_set - old_set
            and len(new_set) >= len(old_set)
        )
        open_before = after.get("open_before")
        if open_before is None:
            open_before = before.get("open_after")
        open_after = next((history[j]["open_after"] for j in range(end - 1, i - 1, -1)
                           if history[j].get("open_after") is not None), None)
        stalled = (
            open_before is not None and open_after is not None
            and open_after > 0 and open_after >= open_before
        )
        transitions.append(additions or stalled)
    if len(transitions) >= 2 and all(transitions[-2:]):
        reasons.append({"code": "fixes_not_converging"})

    initial = initial_net_loc if initial_net_loc is not None else next(
        (row.get("net_loc") for row in history if row["stage"] == "implement"), None,
    )
    if initial is not None and net_loc - initial > 150 and 2 * (net_loc - initial) > max(0, initial):
        reasons.append({"code": "diff_growth", "initial_net_loc": initial, "net_loc": net_loc})
    if out_of_scope:
        reasons.append({"code": "out_of_scope", "paths": sorted(out_of_scope)})
    if mixed and not preserved:
        reasons.append({"code": "mixed_without_preserved_challenge"})
    return reasons


def refusal(reasons):
    codes = {reason["code"] for reason in reasons}
    premise_broken = bool(
        codes & {"oracle_missing_or_invalid", "frozen_oracle_drift", "frozen_invariant_drift"}
    )
    if premise_broken:
        action = "rethink_premise"
        interrupt_level = "immediate_pause_affected"
        defect_class = "missing_contract"
        recovery_options = ["redesign", "clarify", "reslice", "abandon"]
    elif codes & {"diff_growth", "out_of_scope", "mixed_without_preserved_challenge"}:
        action = "reverse_align"
        interrupt_level = "checkpoint_surface"
        defect_class = "scope_expansion"
        recovery_options = ["reslice", "clarify", "redesign", "abandon"]
    elif "fixes_not_converging" in codes:
        action = "escalate_role"
        interrupt_level = "checkpoint_surface"
        defect_class = "implementation_defect"
        recovery_options = ["redesign", "reslice", "clarify", "justified_retry", "abandon"]
    else:
        action = "diagnostic_probe"
        interrupt_level = "checkpoint_surface"
        defect_class = "implementation_defect"
        recovery_options = ["redesign", "reslice", "clarify", "justified_retry", "abandon"]
    return {
        "status": "NONCONVERGENT" if codes & STOP_CODES else "BLOCKED",
        "reasons": reasons,
        "recommended_action": action,
        "interrupt_level": interrupt_level,
        "defect_class": defect_class,
        "recovery_options": recovery_options,
        "reset_by_handoff_allowed": False,
        "hard_gates_bypassed": False,
    }


def record_premise_reopen(oracle, stage, comparison, signal):
    head, dirty, candidate, attempts, generation = comparison
    names = [name for name, _ in attempts]
    record = {
        **signal, "schema": STOP_SCHEMA, "goal": oracle.goal, "generation": generation,
        "head_sha": head, "oracle_sha256": oracle.digest, "candidate_sha256": candidate,
        "compared_attempts": names,
        "root_cause_matrix": [
            {
                "attempt": name, "stage": row["stage"], "failures": row["failures"],
                "open_before": row["open_before"], "open_after": row["open_after"],
                "net_loc": row["net_loc"],
            }
            for name, row in attempts
        ],
    }
    tree = f"{head}-dirty" if dirty else head
    digest = _sha(_json_bytes(record))
    path = oracle.attempts / f"premise-reopen-{stage}-{tree}-{digest}.json"
    _write_record(path, record, immutable=True)
    return {**record, "receipt": str(path)}


def _stop_artifact(oracle, path, generation):
    if path.parent != oracle.attempts or path.is_symlink() or not path.name.startswith("premise-reopen-"):
        raise ValueError(f"expected a premise-reopen artifact in {oracle.attempts}: {path}")
    raw = path.read_bytes()
    stop = _read_object(path, raw=raw)
    digest = _sha(raw)
    if (
        not path.name.endswith(f"-{digest}.json")
        or stop.get("schema") != STOP_SCHEMA or stop.get("status") != "NONCONVERGENT"
        or stop.get("goal") != oracle.goal or stop.get("oracle_sha256") != oracle.digest
        or stop.get("generation") != generation or stop.get("hard_gates_bypassed") is not False
    ):
        raise ValueError(f"premise-reopen artifact does not match oracle generation {generation}: {path}")
    return stop, digest


def _active_epoch(oracle):
    epoch = {"generation": 0, "baseline_head": oracle.base, "last_attempt": None, "net_loc": None}
    for generation, path in enumerate(sorted(oracle.attempts.glob("epoch-*.json")), start=1):
        if path.is_symlink() or path.name != f"epoch-{generation:08d}.json":
            raise ValueError(f"invalid oracle epoch: {path}")
        event = _read_object(path)
        artifact, baseline = event.get("stop_artifact"), event.get("baseline_head")
        if (
            event.get("schema") != EPOCH_SCHEMA or event.get("generation") != generation
            or event.get("goal") != oracle.goal or event.get("oracle_sha256") != oracle.digest
            or event.get("frozen_head") != oracle.base or event.get("hard_gates_bypassed") is not False
            or not isinstance(artifact, str) or Path(artifact).name != artifact
            or not isinstance(baseline, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", baseline)
            or "last_attempt" not in event or type(event.get("net_loc")) is not int
        ):
            raise ValueError(f"invalid oracle epoch: {path}")
        stop, digest = _stop_artifact(oracle, oracle.attempts / artifact, generation - 1)
        compared = stop["compared_attempts"]
        anchor = compared[-1] if compared else epoch["last_attempt"]
        if event.get("stop_sha256") != digest or event["last_attempt"] != anchor:
            raise ValueError(f"oracle epoch does not match its stop artifact: {path}")
        epoch = event
    return epoch


def _is_ancestor(repo, ancestor, head):
    return gdd_process.run(
        ["git", "-C", repo, "merge-base", "--is-ancestor", ancestor, head],
        capture_output=True,
    ).returncode == 0


def _epoch_start(attempts, epoch):
    anchor = epoch["last_attempt"]
    if anchor is None:
        return 0
    for index, (name, _, _) in enumerate(attempts, start=1):
        if name == anchor:
            return index
    raise ValueError(f"missing dispatch closing oracle generation {epoch['generation'] - 1}: {anchor}")


def _changes(oracle, dirty):
    changes = {}
    stats = _git(
        oracle.repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--numstat", "-z", oracle.base, "--",
    )
    for row in stats.split(b"\0"):
        if row:
            adds, deletes, name = row.split(b"\t", 2)
            changes[os.fsdecode(name)] = int(adds) - int(deletes) if adds != b"-" else 0
    for status, name in dirty:
        if status != "??":
            continue
        path = oracle.repo / name
        changes[name] = changes.get(name, 0) + _untracked_loc(path)
    return changes


def _untracked_loc(path):
    if path.is_symlink() or not path.is_file():
        return 0
    lines, unterminated = 0, False
    with path.open("rb") as handle:
        while block := handle.read(65536):
            if b"\0" in block:
                return 0
            lines += block.count(b"\n")
            unterminated = not block.endswith(b"\n")
    return lines + int(unterminated)


def _scope_matches(path, pattern):
    return PurePosixPath(path).full_match(pattern, case_sensitive=True)


def _tree_reasons(oracle, history, stage, challenge, *, prior_implementation, head, dirty, changed, initial_net_loc):
    drift = _drift(oracle)
    mixed = (
        (stage in FIX_STAGES or (stage == "implement" and prior_implementation))
        and bool(set(changed) & oracle.targets.keys())
        and bool(set(changed) - oracle.targets.keys() - oracle.invariants.keys())
    )
    net_loc = sum(changed.values())
    reasons = stop_reasons(
        history, net_loc=net_loc, initial_net_loc=initial_net_loc,
        out_of_scope=[name for name in changed if (
            any(_scope_matches(name, pattern) for pattern in oracle.out_of_scope)
            or oracle.scope and not any(_scope_matches(name, pattern) for pattern in oracle.scope)
        )],
        mixed=mixed,
        preserved=mixed and _challenge_preserved(challenge, oracle, head, dirty=dirty),
    )
    for kind, paths in drift.items():
        code = "frozen_oracle_drift" if kind == "verifier" else "frozen_invariant_drift"
        reasons.append({"code": code, "paths": paths})
    return reasons


def verify_tree(oracle, head, dirty, candidate):
    """Execute frozen argv on live results. Only an unchanged clean HEAD can get a receipt."""
    commands = []
    drift = _drift(oracle)
    if not drift:
        for kind, argv in oracle.commands:
            try:
                proc = gdd_process.run(argv, cwd=oracle.repo, capture_output=True, timeout=TIMEOUT)
                exit_code = proc.returncode
                signature = "nonzero_exit" if exit_code else None
                output = (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()[-2000:]
            except (OSError, subprocess.TimeoutExpired) as exc:
                exit_code = None
                signature = "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "launch_error"
                output = str(exc)
            commands.append({"kind": kind, "argv": list(argv), "exit_code": exit_code, "signature": signature, "output": output})
    post_drift = _drift(oracle)
    stable = not post_drift and _candidate_matches(oracle.repo, head, dirty, candidate)
    success = stable and not drift and all(row["exit_code"] == 0 for row in commands)
    return {
        "schema": "gdd-oracle-verification:v1",
        "status": ("PENDING_COMMIT" if dirty else "VERIFIED") if success else "FAILED",
        "head_sha": head if not dirty and stable else None,
        "oracle_sha256": oracle.digest,
        "candidate_sha256": candidate if stable else None,
        "commands": commands,
        "changed_paths": drift or post_drift,
        "tree_stable": stable,
    }


def _verification_path(oracle, head, generation):
    suffix = f"-epoch-{generation}" if generation else ""
    return oracle.attempts / f"verify-{head}-{oracle.digest}{suffix}.json"


def _verification_record(oracle, head, generation, candidate):
    return {
        "schema": "gdd-oracle-verification:v1", "status": "VERIFIED", "head_sha": head,
        "oracle_sha256": oracle.digest, "candidate_sha256": candidate, "changed_paths": {}, "tree_stable": True,
        **({"generation": generation} if generation else {}),
        "commands": [
            {"kind": kind, "argv": list(argv), "exit_code": 0, "signature": None}
            for kind, argv in oracle.commands
        ],
    }


def _cached_verification(oracle, head, generation, candidate):
    path = _verification_path(oracle, head, generation)
    if path.is_symlink() or not path.is_file():
        return None
    try:
        record = _read_object(path)
    except ValueError:
        return None
    if _json_bytes(record) != _json_bytes(_verification_record(oracle, head, generation, candidate)):
        return None
    return {**record, "receipt": str(path)}


def _save_verification(oracle, evidence, generation):
    if evidence["status"] != "VERIFIED" or "receipt" in evidence:
        return evidence
    head = evidence["head_sha"]
    path = _verification_path(oracle, head, generation)
    _write_record(path, _verification_record(oracle, head, generation, evidence["candidate_sha256"]), immutable=False)
    return {**evidence, **({"generation": generation} if generation else {}), "receipt": str(path)}


def _attempt_path(oracle, name):
    return oracle.attempts / f"run-{_segment(name)}.json"


def record_dispatch(oracle, name, run_dir, root, stage, findings):
    run_dir = resolve_lineage_dir(root, name, run_dir)
    record = {
        "oracle_sha256": oracle.digest,
        "run_dir": str(run_dir),
        "stage": stage,
        "open_before": count_open_json_findings(findings),
    }
    _write_record(_attempt_path(oracle, name), record, immutable=True)


def _gate_evidence(run_dir, name):
    path = Path(run_dir) / "gate-evidence.json"
    if not path.exists():
        return {}
    data = _read_object(path)
    if data.get("run_name") != name or not isinstance(data.get("failures"), list):
        raise ValueError(f"expected matching run_name and failures list: {path}")
    for entry in data["failures"]:
        if not isinstance(entry, dict) or not all(isinstance(entry.get(key), str) and entry[key].strip() for key in (
            "gate", "path", "signature",
        )):
            raise ValueError(f"each gate failure needs gate, path, and signature: {path}")
    if "open_findings" in data and (type(data["open_findings"]) is not int or data["open_findings"] < 0):
        raise ValueError(f"open_findings must be a nonnegative integer: {path}")
    return data


def _normalize_diagnostic(text):
    return TIMING.sub(lambda match: f"{match[1].rstrip()} <time>", " ".join(text.split()))


def _strip_line_col(location):
    """Strip trailing `:line` or `:line:col` while preserving Windows drive prefixes."""
    text = location.strip().replace("\\", "/")
    return re.sub(r":\d+(?::\d+)?$", "", text).strip()


def _finding_family(row):
    """Stable finding identity across shifted line numbers, renumbered IDs, or relabeled severities."""
    path = _strip_line_col(row["location"])
    claim = _normalize_diagnostic(row["claim"])
    return ("result:finding", path, claim)


_AGGREGATE_ONLY_COUNTS_RE = re.compile(
    r"(?i)^\s*(?:\d+\s+(?:failed|passed|errors?|skipped|deselected|warnings?|xfailed|xpassed|subtests?\s+passed)"
    r"(?:\s*,\s*)?)+(?:\s+in\s+(?:<time>|\d+(?:\.\d+)?\s*(?:ns|[µu]s|ms|s|m)))?\s*$"
)


def _canonicalize_failure_entry(entry):
    """Normalize both current 3-tuples and legacy 5-tuple persisted finding entries into one family key."""
    tup = tuple(entry)
    if len(tup) == 5 and tup[0] == "result:finding":
        return ("result:finding", _strip_line_col(str(tup[3])), _normalize_diagnostic(str(tup[4])))
    if len(tup) == 3 and tup[0] == "result:finding":
        return ("result:finding", _strip_line_col(str(tup[1])), _normalize_diagnostic(str(tup[2])))
    return tup


def _observed_failures(result, evidence, verification, *, terminal_ok):
    failures = set()
    gates = result.get("gates", [])
    findings = result.get("findings", [])
    failures.update(_finding_family(row) for row in findings)
    # Drop aggregate-count-only or empty-count gate summaries when finer-grained findings or
    # gate-evidence.json already pin the specific defects; retain specific failing gates (e.g. mypy
    # or pytest counts naming a specific failing test).
    has_specific = bool(findings) or bool(evidence and evidence.get("failures"))
    for row in gates:
        if row["exit_code"] == 0:
            continue
        counts = _normalize_diagnostic(row["counts"] or "")
        if has_specific and (not counts or _AGGREGATE_ONLY_COUNTS_RE.match(counts)):
            continue
        failures.add(("result:gate", row["command"].strip(), str(row["exit_code"]), counts))
    if evidence:
        failures.update((entry["gate"], entry["path"], entry["signature"]) for entry in evidence["failures"])
    if verification:
        for row in verification["commands"]:
            if row["signature"]:
                normalized = _normalize_diagnostic(row.get("output", ""))
                digest = _sha(normalized.encode("utf-8"))
                failures.add((shlex.join(row["argv"]), "", f"{row['signature']}:{row['exit_code']}:{digest}"))
    known_green = (verification["status"] in ("VERIFIED", "PENDING_COMMIT") if verification else
                   terminal_ok and result.get("verdict") in ("DONE", "APPROVE"))
    return sorted(failures) if failures or evidence or known_green else None


def _dispatch_attempts(oracle, repo_name):
    # Include legacy worktree basenames for linked worktrees of the same common repository so
    # pre-upgrade ledger rows and attempt histories stay connected on upgrade/resume.
    repo_keys = [repo_name]
    for wt in _worktree_paths(oracle.repo):
        base = os.path.basename(wt)
        if base and base not in repo_keys:
            repo_keys.append(base)
    attempts = []
    seen = set()
    for key in repo_keys:
        for recorded_stage, note in ledger_rows(state_file(), key, oracle.goal, exact=True):
            name = dispatch_run_name(note)
            if not name or name in seen:
                continue
            seen.add(name)
            path = _attempt_path(oracle, name)
            if not path.is_file():
                if recorded_stage in AUTHORING_STAGES and not _other_checkout(name, oracle.repo):
                    raise ValueError(f"missing oracle dispatch state for {name}")
                continue
            record = _read_object(path)
            if record.get("oracle_sha256") != oracle.digest or record.get("stage") != recorded_stage:
                raise ValueError(f"oracle dispatch identity mismatch: {path}")
            attempts.append((name, path, record))
    return attempts


def _attempt_state(run_dir):
    state = agent_run.read_state(run_dir)
    return state, agent_run.observed_state(run_dir, state) if state else "unknown"


def reconcile(oracle, repo_name, stage, challenge=None, *, target_head=None, completing=False, explicit=False):
    """Observe dispatch lineage and select one verification for the current worktree."""
    head = _head(oracle.repo)
    if target_head is not None and target_head != head:
        drift_reasons = [
            {"code": "frozen_oracle_drift" if kind == "verifier" else "frozen_invariant_drift", "paths": paths}
            for kind, paths in _drift(oracle).items()
        ]
        return (
            None,
            [*drift_reasons, {"code": "oracle_head_mismatch", "target_head": target_head, "worktree_head": head}],
            None,
        )
    epoch = _active_epoch(oracle)
    generation = epoch["generation"]
    if not _is_ancestor(oracle.repo, epoch["baseline_head"], head):
        detail = f"oracle baseline {epoch['baseline_head']} is not an ancestor of HEAD"
        return None, [{"code": "oracle_missing_or_invalid", "detail": detail}], None

    all_attempts = _dispatch_attempts(oracle, repo_name)
    attempts = all_attempts[_epoch_start(all_attempts, epoch):]
    history = []
    for _, path, record in attempts[:-1]:
        if "observation" not in record:
            raise ValueError(f"unreconciled earlier oracle attempt: {path}")
        history.append(record["observation"])

    dirty = git_inventory(oracle.repo)
    candidate = _candidate_digest(oracle.repo)
    changed = _changes(oracle, dirty)
    old = None
    terminal_ok = False
    result, evidence = {}, {}
    if attempts:
        name, path, last = attempts[-1]
        old = last.get("observation")
        run_dir = last["run_dir"]
        state, observed = _attempt_state(run_dir)
        if not old and observed not in ("done", "failed", "killed", "stale"):
            return None, [{"code": "previous_attempt_not_terminal", "run_dir": run_dir}], None
        terminal_ok = observed == "done" and type(state.get("exit")) is int and state["exit"] == 0
        if old:
            history.append(old)
        else:
            result = _read_object(Path(run_dir) / "result.json") if state.get("result") == "valid" else {}
            evidence = _gate_evidence(run_dir, name)
            open_after = evidence.get("open_findings")
            if open_after is None and "findings" in result and (
                last["stage"] in INSPECTION_STAGES or result["findings"]
            ):
                open_after = len(result["findings"])
            history.append({
                "stage": last["stage"],
                "open_before": last["open_before"],
                "open_after": open_after,
                "failures": _observed_failures(result, evidence, None, terminal_ok=terminal_ok),
                "net_loc": sum(changed.values()),
                "verification": None,
            })

    stage_for_diff = history[-1]["stage"] if history and stage not in AUTHORING_STAGES else stage
    prior_attempts = all_attempts[:-1] if completing or stage_for_diff != stage else all_attempts
    prior_implementation = any(record["stage"] == "implement" for _, _, record in prior_attempts)

    def tree_reasons():
        return _tree_reasons(
            oracle, history, stage_for_diff, challenge, prior_implementation=prior_implementation,
            head=head, dirty=dirty, changed=changed, initial_net_loc=epoch["net_loc"],
        )

    # Explicit verification never consumes cached evidence. Structural refusals take priority.
    reasons = tree_reasons() if explicit else []
    verification = None
    ran_verifier = False
    automatic = terminal_ok and (not old or not dirty)
    if not explicit and not dirty and (automatic or old or stage not in AUTHORING_STAGES):
        verification = _cached_verification(oracle, head, generation, candidate)
    if not verification and not reasons and (explicit or automatic):
        ran_verifier = True
        verification = verify_tree(oracle, head, dirty, candidate)
        if explicit and not dirty and verification["status"] == "FAILED":
            _verification_path(oracle, head, generation).unlink(missing_ok=True)
        if not verification["tree_stable"]:
            head, dirty = _head(oracle.repo), git_inventory(oracle.repo)
            candidate = _candidate_digest(oracle.repo)
            changed = _changes(oracle, dirty)

    if (not ran_verifier or not verification["tree_stable"]) and not _candidate_matches(
        oracle.repo, head, dirty, candidate,
    ):
        raise ValueError("worktree changed during oracle reconciliation; retry on a settled candidate")

    if attempts:
        # Once reconciled, an attempt keeps its own observation. A later candidate
        # gets separate exact-head verification evidence rather than rewriting it.
        if old is None:
            observation = history[-1]
            if verification:
                observation["verification"] = verification
                if verification["tree_stable"]:
                    observation["failures"] = _observed_failures(result, evidence, verification, terminal_ok=terminal_ok)
            if not reasons:
                _write_record(path, {**last, "observation": observation}, immutable=False)
        if not verification and not explicit and dirty and old and (prior := old.get("verification")):
            if prior["head_sha"] is None and prior["tree_stable"] and prior.get("candidate_sha256") == candidate:
                verification = prior
        if (completing and observed == "done" and not terminal_ok) or (
            not completing and not explicit and not verification and stage not in AUTHORING_STAGES
            and (not dirty or not terminal_ok)
        ):
            drift_reasons = [
                reason
                for reason in tree_reasons()
                if reason["code"] in ("frozen_oracle_drift", "frozen_invariant_drift")
            ]
            return (
                None,
                [*drift_reasons, {"code": "stage_terminal_exit_unverified", "run_dir": run_dir}],
                None,
            )

    reasons = reasons or tree_reasons()
    if reasons:
        compared = [(attempt[0], row) for attempt, row in zip(attempts, history, strict=True)]
        return verification, reasons, (head, dirty, candidate, compared, generation)
    return _save_verification(oracle, verification, generation) if verification else None, [], None


def run_reopen_cli(args):
    oracle = load_oracle(repo_root(args.repo), args.goal)
    if active_runs(str(oracle.repo)):
        raise ValueError(f"cannot reopen the premise while a writer is active in {oracle.repo}")
    reason = args.reason.strip()
    if not reason:
        raise ValueError("oracle-reopen requires a reason describing the revised premise")
    epoch = _active_epoch(oracle)
    path = args.stop_receipt.expanduser().absolute()
    stop, digest = _stop_artifact(oracle, path, epoch["generation"])
    stopped_candidate = stop.get("candidate_sha256")
    if not isinstance(stopped_candidate, str) or not re.fullmatch(r"[0-9a-f]{64}", stopped_candidate):
        raise ValueError(f"premise-reopen artifact lacks a valid candidate digest: {path}")
    attempts = _dispatch_attempts(oracle, normalize_repo(str(oracle.repo)))
    current = attempts[_epoch_start(attempts, epoch):]
    if stop.get("compared_attempts") != [name for name, _, _ in current]:
        raise ValueError("premise-reopen artifact is stale: dispatch history has changed")
    pending_observation = None
    if current:
        for _, attempt_path, record in current[:-1]:
            if "observation" not in record:
                raise ValueError(f"unreconciled earlier oracle attempt: {attempt_path}")
        name, attempt_path, record = current[-1]
        _, observed = _attempt_state(record["run_dir"])
        if observed not in ("done", "failed", "killed", "stale"):
            raise ValueError(f"cannot reopen before attempt {name} is terminal: {observed}")
        if "observation" not in record:
            # A structural stop can precede reconciliation. Close that attempt
            # with the observation captured at the stop, not the new candidate.
            row = stop["root_cause_matrix"][-1]
            if row["attempt"] != name:
                raise ValueError(f"missing observation for {name} in {path}")
            observation = {key: value for key, value in row.items() if key != "attempt"}
            pending_observation = attempt_path, {**record, "observation": {**observation, "verification": None}}

    head = _head(oracle.repo)
    stopped = stop["head_sha"]
    dirty = git_inventory(oracle.repo)
    if (
        dirty or head == stopped or not _is_ancestor(oracle.repo, stopped, head)
        or not _is_ancestor(oracle.repo, epoch["baseline_head"], head)
        or (candidate := _candidate_digest(oracle.repo)) == stopped_candidate
    ):
        raise ValueError(
            f"oracle-reopen requires a clean commit with changed content from the stopped candidate descending from HEAD {stopped}"
        )
    changed = _changes(oracle, dirty)
    reasons = _tree_reasons(
        oracle, [], "fix", args.challenge_receipt, prior_implementation=False,
        head=head, dirty=dirty, changed=changed, initial_net_loc=None,
    )
    if reasons:
        print(json.dumps(refusal(reasons)), file=sys.stderr)
        return 3
    if not _candidate_matches(oracle.repo, head, dirty, candidate):
        raise ValueError("worktree changed during oracle-reopen; commit and retry")
    generation = epoch["generation"] + 1
    audit = {
        "schema": EPOCH_SCHEMA, "generation": generation, "goal": oracle.goal,
        "oracle_sha256": oracle.digest, "frozen_head": oracle.base, "baseline_head": head,
        "last_attempt": attempts[-1][0] if attempts else None, "net_loc": sum(changed.values()),
        "reason": reason, "stop_artifact": path.name, "stop_sha256": digest, "hard_gates_bypassed": False,
    }
    receipt = oracle.attempts / f"epoch-{generation:08d}.json"
    if pending_observation:
        _write_record(*pending_observation, immutable=False)
    _write_record(receipt, audit, immutable=True)
    print(json.dumps({**audit, "status": "REOPENED", "receipt": str(receipt)}))
    return 0


def add_freeze_arguments(parser):
    parser.add_argument("--repo", required=True)
    parser.add_argument("--goal", required=True)
    parser.add_argument("--verifier", required=True, help="exact verifier command using POSIX argv quoting")
    parser.add_argument("--target", action="append", required=True, help="repo-relative verifier file (repeatable)")
    parser.add_argument("--invariants", type=Path, help="JSON manifest with paths and commands argv arrays")
    parser.add_argument("--scope", action="append", default=[], help="allowed repo-relative glob (repeatable)")
    parser.add_argument("--out-of-scope", action="append", default=[], help="excluded repo-relative glob (repeatable, takes precedence)")


def run_freeze_cli(args):
    result = freeze_oracle(
        repo_root(args.repo), args.goal, shlex.split(args.verifier), args.target,
        manifest=_read_object(args.invariants) if args.invariants else None,
        scope=args.scope, out_of_scope=args.out_of_scope,
    )
    print(json.dumps(result))
    return 0


def run_verify_cli(args):
    oracle = load_oracle(repo_root(args.repo), args.goal)
    if active_runs(str(oracle.repo)):
        raise ValueError(f"cannot verify while a writer is active in {oracle.repo}")
    verification, reasons, comparison = reconcile(
        oracle, normalize_repo(str(oracle.repo)), "fix", args.challenge_receipt, explicit=True,
    )
    if reasons:
        signal = refusal(reasons)
        if signal["status"] == "NONCONVERGENT":
            print(json.dumps(record_premise_reopen(oracle, "oracle-verify", comparison, signal)), file=sys.stderr)
        else:
            print(json.dumps(signal))
        return 3
    print(json.dumps(verification))
    return 0 if verification["status"] == "VERIFIED" else 3
