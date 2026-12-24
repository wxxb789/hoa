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
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

import agent_run
import gdd_process
from gdd_commit import git_inventory
from gdd_launch import active_runs, resolve_lineage_dir
from gdd_plan import dispatch_run_name, ledger_rows, run_state_for, state_file
from gdd_stage import AUTHORING_STAGES, _validate_repo_relative_pattern, goal_requires_oracle
from gdd_wave2 import count_open_json_findings
from repo_identity import normalize_repo, repo_common_root, repo_worktree_paths

ORACLE_SCHEMA = "gdd-oracle:v1"
STOP_SCHEMA = "gdd-premise-reopen:v1"
EPOCH_SCHEMA = "gdd-oracle-epoch:v1"
GATE_EVIDENCE_SCHEMA = "gdd-oracle-gate-evidence:v1"
GATE_DIAGNOSTICS_SCHEMA = "gdd-gate-diagnostics:v1"
EXECUTOR_GATE_SCHEMA = "gdd-executor-gates:v1"
EXECUTOR_GATE_PRODUCERS = ("commit", "freeze")
OBSERVATION_SCHEMA = "gdd-oracle-observation:v2"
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


def _keyed_oracle_path(state, root, filename):
    return state / _sha(os.fsencode(os.path.normcase(root))) / "oracles" / filename


def _oracle_path(repo, goal, *, common=None):
    state = Path(state_file()).expanduser().resolve().parent
    return _keyed_oracle_path(state, common if common is not None else repo_common_root(repo), f"{_segment(goal)}.json")


def _stat(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _safe_state(path, roots, *, directory):
    entry = _stat(path)
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (
        entry is not None and (not expected(entry.st_mode) or directory and path.is_junction())
        or roots and any(
            candidate.is_relative_to(root) for candidate in (path, path.resolve()) for root in roots
        )
    ):
        raise ValueError(f"oracle state must be outside the repository and worktrees, without symlinks: {path}")
    return entry is not None


def _safe_state_parent(path, roots):
    state, key, oracles = reversed(path.parents[:3])
    if any(state.is_relative_to(root) for root in roots):
        raise ValueError(f"oracle state must be outside the repository and worktrees: {state}")
    _safe_state(key, roots, directory=True)
    _safe_state(oracles, roots, directory=True)


@dataclass(frozen=True)
class _OracleLocation:
    repo: Path
    common: Path
    worktrees: tuple[Path, ...]
    path: Path

    @property
    def roots(self):
        return (self.common, *self.worktrees)

    @property
    def lock(self):
        return self.path.with_suffix(".lock")

    def find(self, *, locked=False):
        state = self.path.parents[2]
        roots = self.roots
        found = {}
        seen = set()
        for root in roots:
            path = _keyed_oracle_path(state, root, self.path.name)
            if path in seen:
                continue
            seen.add(path)
            _safe_state_parent(path, roots)
            if path == self.path and not locked and _stat(self.lock) is not None:
                raise ValueError(f"oracle state update in progress: {self.lock}")
            if any(_stat(entry) is not None for entry in _oracle_payloads(path)):
                found[path] = root
        if len(found) > 1:
            raise ValueError(f"ambiguous oracle state: {', '.join(map(str, found))}")
        if not found:
            return None
        path, root = next(iter(found.items()))
        raw, attempts, sidecar = _oracle_payloads(path)
        _safe_state(raw, roots, directory=False)
        _safe_state(attempts, roots, directory=True)
        if _safe_state(sidecar, roots, directory=False) and path != self.path:
            raise ValueError(f"unexpected oracle migration sidecar at a legacy key: {sidecar}")
        return path, root

    @contextmanager
    def transaction(self):
        _safe_state_parent(self.path, self.roots)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.lock.mkdir()
        except FileExistsError:
            raise ValueError(f"oracle state update in progress: {self.lock}") from None
        try:
            yield
        finally:
            self.lock.rmdir()


def _oracle_payloads(path):
    return path, path.with_suffix(".runs"), path.with_suffix(".migration")


def _oracle_location(repo, goal):
    repo = Path(repo).resolve()
    common = Path(repo_common_root(repo))
    return _OracleLocation(repo, common, tuple(repo_worktree_paths(repo)), _oracle_path(repo, goal, common=common))


def _relative_path(name):
    if not isinstance(name, str) or "\\" in name or ":" in name:
        raise ValueError(f"expected a portable repo-relative file path: {name!r}")
    _validate_repo_relative_pattern(name, label="oracle path")
    path = PurePosixPath(name)
    if path.as_posix() != name or not path.parts or path.parts[0] == ".git":
        raise ValueError(f"expected a portable repo-relative file path: {name!r}")
    return path


def _path(repo, name):
    path = repo / _relative_path(name)
    if path.resolve() != path or not path.is_file():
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


def _argv_values(argv):
    for token in argv:
        yield token
        option, equals, value = token.partition("=")
        if equals and value and option.startswith("-") and "/" not in option and "\\" not in option:
            yield value
        if len(token) > 2 and token[0] == "-" and token[1].isascii() and token[1].isalpha():
            yield token[2:]


def _checkout_paths(repo, value):
    if os.name == "nt":
        windows = PureWindowsPath(value)
        if windows.drive and not windows.root and windows.drive.lower() == repo.drive.lower():
            # Bind drive-relative paths to the verifier's cwd, not the caller's.
            value = value[len(windows.drive):]
    path = repo / value
    yield path
    if os.name == "nt" and path.drive.startswith(("\\\\?\\", "\\\\.\\")):
        conventional = str(path)[4:]
        if conventional[:4].upper() == "UNC\\":
            conventional = "\\\\" + conventional[4:]
        if PureWindowsPath(conventional).is_absolute():
            yield Path(conventional)
    # A foreign slash spelling can still name a local path; retain native case rules.
    elif os.name != "nt" and "\\" in value:
        windows = PureWindowsPath(value)
        if not windows.drive:
            yield repo / windows.as_posix()


def _lexical_path(path):
    absolute = Path(os.path.abspath(path))
    return Path("/", *absolute.parts[1:]) if absolute.anchor == "//" else absolute


def _check_command(repo, argv, worktrees):
    # A linked worktree can live inside another checkout; the deepest root owns its files.
    roots = sorted(set(worktrees) | {repo}, key=lambda root: len(root.parts), reverse=True)
    if len(roots) < 2:
        return
    for value in _argv_values(argv):
        if not value:
            continue
        for path in _checkout_paths(repo, value):
            for candidate in (_lexical_path(path), path.resolve()):
                owner = next((root for root in roots if candidate.is_relative_to(root)), None)
                if owner is not None and owner != repo:
                    raise ValueError(f"oracle command references another worktree: {value!r} ({owner})")


def _scope(patterns):
    if not isinstance(patterns, (list, tuple)) or not all(isinstance(p, str) for p in patterns):
        raise ValueError("scope must be a list of repo-relative globs")
    for pattern in patterns:
        _validate_repo_relative_pattern(pattern, label="scope pattern")
        if "\\" in pattern or ":" in pattern:
            raise ValueError(f"scope patterns must use portable relative paths: {pattern!r}")
    return tuple(sorted(set(patterns)))


def _other_repository(name, common, checkouts, known):
    state, _ = run_state_for(name)
    cwd = state.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return False
    cwd = Path(cwd).expanduser()
    if _lexical_path(cwd) in checkouts:
        return False
    path = cwd.resolve()
    if path not in known:
        known[path] = path not in checkouts and Path(repo_common_root(path)) != common
    return known[path]


def _repo_names(common, checkouts):
    return frozenset((common.name, *(path.name for path in checkouts)))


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
    common: Path
    origin: Path
    checkouts: tuple[Path, ...]

    @property
    def attempts(self):
        path = self.path.with_suffix(".runs")
        roots = (self.common, *self.checkouts)
        _safe_state_parent(path, roots)
        _safe_state(path, roots, directory=True)
        return path


def stage_oracle(repo, goal, goal_file, *, required):
    if required or goal_requires_oracle(goal_file):
        return load_oracle(repo, goal)
    try:
        goal = _segment(goal)
    except ValueError:
        return None
    location = _oracle_location(repo, goal)
    found = location.find()
    return _load_oracle(location, goal, found) if found is not None else None


def load_oracle(repo, goal):
    location = _oracle_location(repo, _segment(goal))
    return _load_oracle(location, goal, location.find())


def _absolute_root(value):
    if isinstance(value, str) and "\0" not in value:
        path = Path(value)
        if path.is_absolute() and path == Path(os.path.abspath(path)):
            return path
    return None


def _migration_record(oracle):
    return {
        "oracle_sha256": oracle.digest,
        "migrated_from_repo": str(oracle.origin),
        "repo_common_root": str(oracle.common),
    }


def _read_oracle(location, goal, found, *, check_commands=True):
    if found is None:
        raise ValueError(f"oracle freeze required before authoring: run oracle-freeze for {goal} ({location.path})")
    path, keyed_root = found
    if not path.is_file():
        raise ValueError(f"oracle state exists without a frozen payload: {path}")
    raw = path.read_bytes()
    data = _read_object(path, raw=raw)
    origin = _absolute_root(data.get("repo"))
    legacy = path != location.path
    has_common = "repo_common_root" in data
    if (
        data.get("schema") != ORACLE_SCHEMA or data.get("goal") != goal or origin is None
        or legacy and (origin != keyed_root or origin not in location.worktrees or has_common)
        or has_common and _absolute_root(data["repo_common_root"]) != location.common
    ):
        raise ValueError(f"oracle identity mismatch: {path}")
    if legacy and (not origin.is_dir() or Path(repo_common_root(origin)) != location.common):
        raise ValueError(f"legacy oracle source is not in the same repository: {origin}")
    targets, invariants = data.get("targets"), data.get("invariants")
    if not targets or not all(
        isinstance(paths, dict) and all(
            isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) for digest in paths.values()
        ) for paths in (targets, invariants)
    ):
        raise ValueError(f"invalid oracle path hashes: {path}")
    for name in targets.keys() | invariants.keys():
        _relative_path(name)
    base = data.get("frozen_head")
    if not isinstance(base, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base):
        raise ValueError(f"invalid frozen head: {path}")
    if not isinstance(data.get("invariant_commands"), list):
        raise ValueError(f"invalid invariant commands: {path}")
    commands = (("oracle", tuple(_argv(data.get("verifier")))),) + tuple(
        ("invariant", tuple(_argv(argv))) for argv in data["invariant_commands"]
    )
    checkouts = tuple(sorted({*location.worktrees, origin}))
    oracle = Oracle(
        location.repo, goal, location.path, _sha(raw), base, targets, invariants, commands,
        _scope(data.get("scope")), _scope(data.get("out_of_scope")),
        location.common, origin, checkouts,
    )
    sidecar = path.with_suffix(".migration")
    if sidecar.is_file():
        try:
            proof = _read_object(sidecar)
        except ValueError as error:
            raise ValueError(f"invalid oracle migration sidecar: {error}") from error
        if has_common or origin == location.common or proof != _migration_record(oracle):
            raise ValueError(f"invalid oracle migration sidecar: {sidecar}")
    elif not legacy and not has_common and origin != location.common:
        raise ValueError(f"oracle migration sidecar required: {sidecar}")
    if check_commands:
        for _, argv in commands:
            _check_command(oracle.repo, argv, checkouts)
    return oracle


def _move_absent(source, destination):
    if _stat(destination) is not None:
        raise ValueError(f"oracle migration will not overwrite state: {destination}")
    os.replace(source, destination)


def _migrate_oracle(source, oracle):
    raw, attempts, _ = _oracle_payloads(source)
    target, target_attempts, sidecar = _oracle_payloads(oracle.path)
    moved = []
    writing_sidecar = False
    record = _migration_record(oracle)
    try:
        for old, new in ((raw, target), (attempts, target_attempts)):
            if old == raw or _stat(old) is not None:
                _move_absent(old, new)
                moved.append((old, new))
        writing_sidecar = True
        _write_record(sidecar, record, immutable=True)
    except (OSError, ValueError) as error:
        rollback_errors = []
        if writing_sidecar:
            try:
                entry = _stat(sidecar)
                if entry is not None and stat.S_ISREG(entry.st_mode) and sidecar.read_bytes() == _json_bytes(record):
                    sidecar.unlink()
            except OSError as exc:
                rollback_errors.append(exc)
        for old, new in reversed(moved):
            try:
                _move_absent(new, old)
            except (OSError, ValueError) as exc:
                rollback_errors.append(exc)
        if rollback_errors:
            detail = "; ".join(map(str, rollback_errors))
            raise ValueError(f"oracle migration rollback failed: {detail}") from error
        raise


def _load_oracle(location, goal, found):
    if found is None or found[0] == location.path:
        return _read_oracle(location, goal, found)
    with location.transaction():
        found = location.find(locked=True)
        oracle = _read_oracle(location, goal, found)
        source, _ = found
        if source != oracle.path:
            _migrate_oracle(source, oracle)
        return oracle


def _active_worktree_runs(repo):
    return any(active_runs(str(worktree)) for worktree in repo_worktree_paths(repo))


def freeze_oracle(repo, goal, verifier, targets, *, manifest=None, scope=(), out_of_scope=()):
    location = _oracle_location(repo, _segment(goal))
    repo, path = location.repo, location.path
    if _active_worktree_runs(repo):
        raise ValueError(f"cannot freeze an oracle while a writer is active in {repo}")
    found = location.find()
    existing = _read_oracle(location, goal, found, check_commands=False) if found is not None else None
    if existing is not None and existing.origin != repo:
        raise ValueError(f"immutable record already exists: {path}")
    known = {}
    if existing is None and any(
        stage == "implement" and (name := dispatch_run_name(note))
        and not _other_repository(name, location.common, location.worktrees, known)
        for stage, note in ledger_rows(
            state_file(), location.common.name, goal, repos=_repo_names(location.common, location.worktrees),
        )
    ):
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
        "repo_common_root": str(location.common),
        "goal": goal,
        "frozen_head": head,
        "verifier": _argv(verifier),
        "targets": target_hashes,
        "invariants": invariant_hashes,
        "invariant_commands": [_argv(argv) for argv in commands],
        "scope": _scope(scope),
        "out_of_scope": _scope(out_of_scope),
    }
    frozen_commands = (("oracle", tuple(data["verifier"])),) + tuple(
        ("invariant", tuple(argv)) for argv in data["invariant_commands"]
    )
    if existing is not None and (
        existing.base != head or existing.commands != frozen_commands
        or existing.targets != target_hashes or existing.invariants != invariant_hashes
        or existing.scope != data["scope"] or existing.out_of_scope != data["out_of_scope"]
    ):
        raise ValueError(f"immutable record already exists: {path}")
    for _, argv in frozen_commands:
        _check_command(repo, argv, location.worktrees)
    if existing is not None:
        if found[0] != path:
            existing = _load_oracle(location, goal, found)
        digest = existing.digest
    else:
        with location.transaction():
            if location.find(locked=True) is not None:
                raise ValueError(f"oracle state changed during freeze: {path}")
            _write_record(path, data, immutable=True)
        digest = _sha(_json_bytes(data))
    return {"status": "FROZEN", "path": str(path), "head_sha": head, "oracle_sha256": digest}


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


def _gate_failure(entry):
    return entry[0] in ("oracle:gate", "executor:gate")


def _failure_units(entries):
    # A gate contributes one unit regardless of how many defect IDs it emits.
    return {entry[:2] if _gate_failure(entry) else entry for entry in entries}


def stop_reasons(history, *, net_loc=0, out_of_scope=(), mixed=False, preserved=False, initial_net_loc=None):
    """Return mechanical stop reasons; unknown observations never count as zero."""
    reasons = []
    if len(history) >= 2:
        before, after = history[-2:]
        prior = set(map(_canonicalize_failure_entry, before.get("failures") or ()))
        if after["stage"] in INSPECTION_STAGES and before["stage"] != after["stage"]:
            # A fix's green gates do not close findings on behalf of the next reviewer.
            inspection = next((row for row in reversed(history) if row is not after and row["stage"] == after["stage"]), {})
            prior.update(map(_canonicalize_failure_entry, inspection.get("failures") or ()))
        repeated = sorted(prior & set(map(_canonicalize_failure_entry, after.get("failures") or ())))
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
        # Compare full identities across the round, but only for gates with
        # attributed outcomes on both sides. IDs decide whether a gate defect
        # persisted or was replaced; their number is not progress evidence.
        comparable = before.get("known_gate_slots", frozenset()) & followup.get("known_gate_slots", frozenset())
        old_set, new_set = (
            {entry for entry in map(_canonicalize_failure_entry, row.get("failures") or ())
             if not _gate_failure(entry) or entry[1] in comparable}
            for row in (before, followup)
        )
        removed, added = old_set - new_set, new_set - old_set
        additions = (
            removed and added and (
                len(_failure_units(new_set)) >= len(_failure_units(old_set))
                or not {entry[:2] for entry in removed if _gate_failure(entry)}.isdisjoint(
                    entry[:2] for entry in added if _gate_failure(entry)
                )
            )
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
                **({"gate_coverage": row["gate_coverage"]} if row.get("gate_coverage", "complete") != "complete" else {}),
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


def _frozen_drift_reasons(oracle):
    return [
        {"code": "frozen_oracle_drift" if kind == "verifier" else "frozen_invariant_drift", "paths": paths}
        for kind, paths in _drift(oracle).items()
    ]


def _tree_reasons(oracle, history, stage, challenge, *, prior_implementation, head, dirty, changed, initial_net_loc):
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
    reasons.extend(_frozen_drift_reasons(oracle))
    return reasons


def _failure_ids(value):
    if not isinstance(value, list) or not value or not all(
        isinstance(item, str) and item and item.strip() == item for item in value
    ) or len(set(value)) != len(value):
        return None
    return value


def _gate_diagnostics(stdout):
    # Gates opt in with the typed object on stdout, not logs or counts.
    if not stdout or len(stdout) > 65536:
        return None

    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate diagnostics key")
        return result

    try:
        data = json.loads(stdout, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) != {"schema", "failure_ids"} or data["schema"] != GATE_DIAGNOSTICS_SCHEMA:
        return None
    return _failure_ids(data["failure_ids"])


def _executor_gate_id(producer, argv):
    return f"{producer}:{_sha(_json_bytes(argv))}"


def _executor_gate_path(directory, producer, name):
    return directory / f"gate-{producer}-{_segment(name)}.json"


def _operator_binding(repo, goal, head):
    goal = _segment(goal)
    repo = Path(repo).resolve()
    common = Path(repo_common_root(repo))
    path = _oracle_path(repo, goal, common=common)
    if not path.is_file():
        return None
    # Use already-canonical state only. Oracle stage/verify owns migration.
    location = _OracleLocation(repo, common, tuple(repo_worktree_paths(repo)), path)
    found = location.find()
    if found is None or found[0] != path:
        return None
    oracle = _read_oracle(location, goal, found)
    attempts = _dispatch_attempts(oracle, common.name)
    if len(attempts) <= _epoch_start(attempts, _active_epoch(oracle)):
        return None
    name, dispatch, record = attempts[-1]
    if (record.get("worktree") != str(repo)
        or _attempt_state(record["run_dir"])[1] not in ("done", "failed", "killed", "stale")
        or _head(repo) != head or git_inventory(repo)):
        return None
    return oracle, name, dispatch.parent, _candidate_digest(repo)


@contextmanager
def capture_operator_gates(repo, goal, producer, head, gate_count, *, bind=True):
    """Collect gate results from the executor, publishing only on an unchanged candidate."""
    binding = None
    if bind and goal and head:
        try:
            binding = _operator_binding(repo, goal, head)
        except (OSError, ValueError, subprocess.CalledProcessError):
            # Evidence availability does not grant or revoke commit or freeze authority.
            pass
    if binding is None:
        yield None
        return

    oracle, name, directory, candidate = binding
    evidence = {
        "schema": EXECUTOR_GATE_SCHEMA, "producer": producer, "cwd": str(oracle.repo), "head_sha": head,
        "run_name": name, "oracle_sha256": oracle.digest, "candidate_sha256": candidate,
        "gate_count": gate_count, "gates": [],
    }
    try:
        yield evidence
    finally:
        try:
            if _candidate_matches(oracle.repo, head, [], candidate):
                _write_record(_executor_gate_path(directory, producer, name), evidence, immutable=False)
            else:
                evidence.clear()
        except (OSError, ValueError, subprocess.CalledProcessError):
            evidence.clear()


def record_operator_gate(evidence, argv, proc=None, *, execution_argv=None):
    if evidence is None:
        return
    rc = proc.returncode if proc is not None else None
    ids = _gate_diagnostics(proc.stdout) if rc else None
    evidence["gates"].append({
        "gate_id": _executor_gate_id(evidence["producer"], argv) if argv is not None else None,
        "argv": argv, "exit_code": rc,
        "coverage": "pass" if rc == 0 else "typed" if ids is not None else "unavailable",
        "failure_ids": ids,
        **({"execution_argv": execution_argv} if execution_argv != argv and execution_argv is not None else {}),
    })


def verify_tree(oracle, head, dirty, candidate, *, run_name=None):
    """Execute frozen argv on live results. Only an unchanged clean HEAD can get a receipt."""
    commands = []
    failures = []
    drift = _drift(oracle)
    if not drift:
        checkouts = (*oracle.checkouts, *repo_worktree_paths(oracle.repo))
        for index, (kind, argv) in enumerate(oracle.commands):
            _check_command(oracle.repo, argv, checkouts)
            ids = None
            try:
                proc = gdd_process.run(argv, cwd=oracle.repo, capture_output=True, timeout=TIMEOUT)
                exit_code = proc.returncode
                signature = "nonzero_exit" if exit_code else None
                output = (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()[-2000:]
                if run_name is not None and exit_code:
                    ids = _gate_diagnostics(proc.stdout)
            except (OSError, subprocess.TimeoutExpired) as exc:
                exit_code = None
                signature = "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "launch_error"
                output = str(exc)
            commands.append({"kind": kind, "argv": list(argv), "exit_code": exit_code, "signature": signature, "output": output})
            if run_name is not None and exit_code != 0:
                failures.append({"gate_id": f"{kind}:{index}", "index": index, "argv": list(argv),
                                 "exit_code": exit_code, "coverage": "typed" if ids is not None else "unavailable",
                                 "failure_ids": ids})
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
        **({"gate_evidence": {
            "schema": GATE_EVIDENCE_SCHEMA, "run_name": run_name,
            "oracle_sha256": oracle.digest, "candidate_sha256": candidate,
            "cwd": str(oracle.repo), "failures": failures,
        }} if stable and failures else {}),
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
        "worktree": str(oracle.repo),
        "stage": stage,
        "open_before": count_open_json_findings(findings),
    }
    _write_record(_attempt_path(oracle, name), record, immutable=True)


def _normalize_diagnostic(text):
    return TIMING.sub(lambda match: f"{match[1].rstrip()} <time>", " ".join(text.split()))


def _strip_line_col(location):
    drive, location = ntpath.splitdrive(location.strip().replace("\\", "/"))
    remaining = location.rstrip(":")
    for _ in range(2):
        path, _, number = remaining.rpartition(":")
        if not path or not number.isdecimal():
            break
        location = remaining = path
    return drive + (str(PurePosixPath(location)) if location else "")


def _finding_family(row):
    return ("result:finding", _strip_line_col(row["location"]), _normalize_diagnostic(row["claim"]))


def _canonicalize_failure_entry(entry):
    if len(entry) in (3, 5) and entry[0] == "result:finding":
        return (entry[0], _strip_line_col(entry[-2]), _normalize_diagnostic(entry[-1]))
    return tuple(entry)


def _produced_gate_failures(oracle, name, candidate, verification, worktree):
    """Return attributed defects and the slots whose outcome is known."""
    if (not isinstance(verification, dict) or not verification.get("tree_stable")
        or candidate is None or verification.get("candidate_sha256") != candidate
        or verification.get("oracle_sha256") != oracle.digest):
        return set(), frozenset()
    if verification.get("status") in ("VERIFIED", "PENDING_COMMIT"):
        return set(), frozenset(f"{kind}:{i}" for i, (kind, _) in enumerate(oracle.commands))
    evidence = verification.get("gate_evidence")
    if (not isinstance(evidence, dict) or not isinstance(worktree, str) or not Path(worktree).is_absolute()
        or any(evidence.get(key) != expected for key, expected in (
            ("schema", GATE_EVIDENCE_SCHEMA), ("run_name", name), ("candidate_sha256", candidate),
            ("oracle_sha256", oracle.digest), ("cwd", worktree),
        ))):
        return set(), frozenset()
    rows = evidence.get("failures")
    commands = verification.get("commands")
    if not isinstance(rows, list) or not isinstance(commands, list) or len(commands) != len(oracle.commands):
        return set(), frozenset()
    by_slot = {}
    for row in rows:
        if not isinstance(row, dict) or type(row.get("index")) is not int:
            return set(), frozenset()
        index = row["index"]
        if index in by_slot or not 0 <= index < len(oracle.commands):
            return set(), frozenset()
        by_slot[index] = row
    observed = set()
    known = set()
    for index, ((kind, argv), command) in enumerate(zip(oracle.commands, commands, strict=True)):
        gate_id = f"{kind}:{index}"
        invocation = list(argv)
        if not isinstance(command, dict) or command.get("argv") != invocation or command.get("kind") != kind:
            continue
        rc = command.get("exit_code")
        if type(rc) is not int:
            continue
        row = by_slot.get(index)
        if rc == 0 and row is None:
            known.add(gate_id)
        elif (rc != 0 and row is not None and row.get("gate_id") == gate_id
              and row.get("argv") == invocation and row.get("exit_code") == rc
              and row.get("coverage") == "typed" and (ids := _failure_ids(row.get("failure_ids"))) is not None):
            observed.update(("oracle:gate", gate_id, failure_id) for failure_id in ids)
            known.add(gate_id)
    return observed, frozenset(known)


def _operator_gate_failures(oracle, name, candidate, worktree):
    failures, known, incomplete = set(), set(), False
    if candidate is None or worktree is None:
        return failures, known, incomplete
    directory = oracle.attempts
    for producer in EXECUTOR_GATE_PRODUCERS:
        path = _executor_gate_path(directory, producer, name)
        if not os.path.lexists(path):
            continue
        try:
            evidence = {} if path.is_symlink() or not path.is_file() else _read_object(path)
        except ValueError:
            evidence = {}
        rows, count = evidence.get("gates"), evidence.get("gate_count")
        if any(evidence.get(key) != expected for key, expected in (
            ("schema", EXECUTOR_GATE_SCHEMA), ("producer", producer), ("run_name", name),
            ("oracle_sha256", oracle.digest), ("candidate_sha256", candidate), ("cwd", worktree),
        )) or not isinstance(rows, list) or type(count) is not int or count < max(1, len(rows)):
            incomplete = True
            continue
        incomplete |= len(rows) != count
        # Repeated identical argv in one batch is one gate; only its last execution counts.
        latest = {}
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(argv := row.get("argv"), list)
                or not argv or not all(isinstance(token, str) for token in argv)
                or (gate_id := _executor_gate_id(producer, argv)) != row.get("gate_id")):
                incomplete = True
                continue
            latest[gate_id] = row
        for gate_id, row in latest.items():
            rc, coverage = row.get("exit_code"), row.get("coverage")
            if type(rc) is int and rc == 0 and coverage == "pass" and row.get("failure_ids") is None:
                known.add(gate_id)
            elif type(rc) is int and rc != 0 and coverage == "typed" and (ids := _failure_ids(row.get("failure_ids"))) is not None:
                known.add(gate_id)
                failures.update(("executor:gate", gate_id, failure) for failure in ids)
            else:
                incomplete = True
    return failures, known, incomplete


def _observed_failures(result, *, terminal_ok):
    findings = {_finding_family(row) for row in result.get("findings", [])}
    return sorted(findings) if findings or terminal_ok and result.get("verdict") in ("DONE", "APPROVE") else None


def _observation_view(oracle, name, row, worktree):
    raw = row.get("failures")
    findings = {_canonicalize_failure_entry(entry) for entry in raw or () if entry and entry[0] == "result:finding"}
    # Schema presence is a controller-owned migration fact. Worker artifacts
    # may remain attached for display but cannot set coverage or comparability.
    if "schema" not in row:
        coverage = "legacy/unattributed"
        gates, known = set(), frozenset()
    else:
        current = row["schema"] == OBSERVATION_SCHEMA
        candidate = row.get("candidate_sha256")
        gates, known = _produced_gate_failures(oracle, name, candidate, row.get("verification"), worktree) if current else (set(), frozenset())
        coverage = "complete" if current and len(known) == len(oracle.commands) else "unavailable"
        if current:
            extra, known_extra, incomplete = _operator_gate_failures(oracle, name, candidate, worktree)
            gates.update(extra)
            known |= known_extra
            if incomplete:
                coverage = "unavailable"
    failures = findings | gates
    return {**row, "gate_coverage": coverage, "known_gate_slots": known,
            "failures": sorted(failures) if failures or raw == [] and coverage == "complete" else None}


def _dispatch_attempts(oracle, repo_name):
    attempts = []
    seen = set()
    known = {}
    directory = oracle.attempts
    for recorded_stage, note in ledger_rows(
        state_file(), repo_name, oracle.goal, repos=_repo_names(oracle.common, oracle.checkouts),
    ):
        name = dispatch_run_name(note)
        if not name or name in seen:
            continue
        seen.add(name)
        path = directory / f"run-{_segment(name)}.json"
        if path.is_symlink():
            raise ValueError(f"oracle dispatch state must not be a symlink: {path}")
        if not path.is_file():
            if recorded_stage in AUTHORING_STAGES and not _other_repository(
                name, oracle.common, oracle.checkouts, known,
            ):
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
        return None, [
            {"code": "oracle_head_mismatch", "target_head": target_head, "worktree_head": head},
            *_frozen_drift_reasons(oracle),
        ], None
    epoch = _active_epoch(oracle)
    generation = epoch["generation"]
    if not _is_ancestor(oracle.repo, epoch["baseline_head"], head):
        detail = f"oracle baseline {epoch['baseline_head']} is not an ancestor of HEAD"
        return None, [{"code": "oracle_missing_or_invalid", "detail": detail}], None

    all_attempts = _dispatch_attempts(oracle, repo_name)
    attempts = all_attempts[_epoch_start(all_attempts, epoch):]
    history = []
    for attempt_name, path, record in attempts[:-1]:
        if "observation" not in record:
            raise ValueError(f"unreconciled earlier oracle attempt: {path}")
        history.append(_observation_view(oracle, attempt_name, record["observation"], record.get("worktree")))

    dirty = git_inventory(oracle.repo)
    candidate = _candidate_digest(oracle.repo)
    changed = _changes(oracle, dirty)
    old = None
    terminal_ok = False
    result = {}
    observation = None
    if attempts:
        name, path, last = attempts[-1]
        old = last.get("observation")
        run_dir = last["run_dir"]
        worktree = last.get("worktree")
        state, observed = _attempt_state(run_dir)
        if not old and observed not in ("done", "failed", "killed", "stale"):
            return None, [
                {"code": "previous_attempt_not_terminal", "run_dir": run_dir},
                *_frozen_drift_reasons(oracle),
            ], None
        terminal_ok = observed == "done" and type(state.get("exit")) is int and state["exit"] == 0
        if old:
            history.append(_observation_view(oracle, name, old, worktree))
        else:
            result = _read_object(Path(run_dir) / "result.json") if state.get("result") == "valid" else {}
            open_after = None
            if "findings" in result and (
                last["stage"] in INSPECTION_STAGES or result["findings"]
            ):
                open_after = len(result["findings"])
            observation = {
                "schema": OBSERVATION_SCHEMA, "candidate_sha256": candidate,
                "stage": last["stage"],
                "open_before": last["open_before"],
                "open_after": open_after,
                "failures": _observed_failures(result, terminal_ok=terminal_ok),
                "net_loc": sum(changed.values()),
                "verification": None,
            }
            legacy = [gate for gate in result.get("gates", ()) if gate["exit_code"] != 0]
            if legacy:
                observation["legacy_gates"] = legacy
            if os.path.lexists(Path(run_dir) / "gate-evidence.json"):
                observation["legacy_sidecar"] = True
            history.append(_observation_view(oracle, name, observation, worktree))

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
        verification = verify_tree(oracle, head, dirty, candidate, run_name=name if observation is not None else None)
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
        if observation is not None:
            if verification and verification["tree_stable"]:
                observation["verification"] = verification
                if observation["failures"] is None and verification["status"] in ("VERIFIED", "PENDING_COMMIT"):
                    observation["failures"] = []
            history[-1] = _observation_view(oracle, name, observation, worktree)
            if not reasons:
                _write_record(path, {**last, "observation": observation}, immutable=False)
        if not verification and not explicit and dirty and old and (prior := old.get("verification")):
            if prior["head_sha"] is None and prior["tree_stable"] and prior.get("candidate_sha256") == candidate:
                verification = prior
        if (completing and observed == "done" and not terminal_ok) or (
            not completing and not explicit and not verification and stage not in AUTHORING_STAGES
            and (not dirty or not terminal_ok)
        ):
            return None, [
                {"code": "stage_terminal_exit_unverified", "run_dir": run_dir},
                *_frozen_drift_reasons(oracle),
            ], None

    reasons = reasons or tree_reasons()
    if reasons:
        compared = [(attempt[0], row) for attempt, row in zip(attempts, history, strict=True)]
        return verification, reasons, (head, dirty, candidate, compared, generation)
    return _save_verification(oracle, verification, generation) if verification else None, [], None


def run_reopen_cli(args):
    repo = repo_root(args.repo)
    if _active_worktree_runs(repo):
        raise ValueError(f"cannot reopen the premise while a writer is active in {repo}")
    oracle = load_oracle(repo, args.goal)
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
    repo = repo_root(args.repo)
    if _active_worktree_runs(repo):
        raise ValueError(f"cannot verify while a writer is active in {repo}")
    oracle = load_oracle(repo, args.goal)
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
