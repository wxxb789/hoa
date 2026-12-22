"""Git and evidence primitives shared by the offline change evaluations."""

import os
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path


_EVIDENCE_KINDS = ("synthetic_fixture", "measured_public_pinned")
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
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


def _report(evidence_kind, limitations):
    return {
        "evidence_kind": evidence_kind,
        "passed": False,
        "findings": [],
        "limitations": list(limitations),
        "causal_claims_allowed": False,
    }
