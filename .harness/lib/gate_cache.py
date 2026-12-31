"""Content-addressed memo of passing gate results for the local fast gate.

A result is reused only when every input it can read is byte-identical to a run that passed. Keys
are content ids from `snapshot.Snapshot`: a check is keyed by the whole working tree and the real
index (or by the blobs under its declared `inputs`), a test file by the blobs of every file it can
reach and the names of every path it can list (`affected.inputs`). The checkers' own sources are
files in the tree, so editing a checker changes every key that covers it. The interpreter and the
environment that steers Python, pytest and this repository's code are part of every key. Nothing
expires by time.

Only passes are stored: a failure always re-runs, so a fixed file is seen at once and a cache hit can
never hide a finding. CI and `check.py --full` never read or write the cache.

Location: `${XDG_CACHE_HOME:-~/.cache}/hoa/check/` (Windows: `%LOCALAPPDATA%/cache/hoa/check/`).
`HOA_CHECK_CACHE_DIR` overrides it; set it to an empty string to turn the cache off. Deleting the
directory is always safe.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path

import affected

CACHE_ENV = "HOA_CHECK_CACHE_DIR"
PYCACHE_ENV = "PYTHONPYCACHEPREFIX"
# Environment the checks and tests read; a change to any of it is a new key. These names, and every
# variable in the namespaces that steer the interpreter (`PYTHONPATH`, `PYTHONWARNINGS`), pytest
# (`PYTEST_ADDOPTS`, `PYTEST_PLUGINS`), config lookup (`XDG_CONFIG_HOME`) and this repository's code
# (`HOA_*`, `GDD_*`). Where results and bytecode are stored changes no outcome and is not keyed.
KEYED_ENV = (
    "CI",
    "GITHUB_EVENT_NAME",
    "PR_BASE_SHA",
    "PR_HEAD_SHA",
    "PUSH_BEFORE",
    "PUSH_AFTER",
    "CARGO_TARGET_DIR",
    "PATH",
    "HOME",
    "USERPROFILE",
)
KEYED_PREFIXES = ("PYTHON", "PYTEST_", "XDG_", "HOA_", "GDD_")
UNKEYED_ENV = (CACHE_ENV, PYCACHE_ENV)


def _refs_file() -> str:
    """The parse memo's name. The memo holds what `affected.references` returned, so the name carries
    that module's bytes: after a rule changes, every source is parsed again."""
    source = Path(affected.__file__).read_bytes()
    return f"refs-{hashlib.sha256(source).hexdigest()[:16]}.json"


def cache_dir(env: Mapping[str, str] | None = None) -> Path | None:
    environ = os.environ if env is None else env
    if CACHE_ENV in environ:
        configured = environ[CACHE_ENV].strip()
        return Path(configured).expanduser() if configured else None
    from hoa_cli._skill_config import xdg_cache_home

    return xdg_cache_home(environ) / "hoa" / "check"


def digest(parts: Iterable[str]) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(part.encode("utf-8", "surrogateescape"))
        h.update(b"\0")
    return h.hexdigest()


def environment_key(env: Mapping[str, str] | None = None) -> str:
    """The interpreter and the keyed environment: shared by every key of one run."""
    environ = os.environ if env is None else env
    keyed = sorted(
        f"{name}={value}"
        for name, value in environ.items()
        if name not in UNKEYED_ENV
        and (name in KEYED_ENV or name.startswith(KEYED_PREFIXES))
    )
    return digest([sys.executable, sys.version, *keyed])


def blobs_key(blobs: Mapping[str, str], paths: Iterable[str]) -> str:
    """One id for `paths` and their content; a path that is absent counts as absent, not equal."""
    return digest(f"{p}={blobs.get(p, '-')}" for p in sorted(set(paths)))


class GateCache:
    def __init__(self, directory: Path | None) -> None:
        self.directory = directory
        self.refs_file = _refs_file()

    def _path(self, key: str) -> Path | None:
        return (
            None
            if self.directory is None
            else self.directory / "pass" / key[:2] / f"{key}.json"
        )

    def passed(self, key: str) -> str | None:
        """The detail stored with a pass for exactly this key, else None."""
        path = self._path(key)
        if path is None:
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            return None
        if (
            not isinstance(data, dict)
            or data.get("key") != key
            or not isinstance(data.get("detail"), str)
        ):
            return None
        return data["detail"]

    def record(self, key: str, detail: str) -> None:
        path = self._path(key)
        if path is not None:
            _write(path, json.dumps({"key": key, "detail": detail}))

    def load_refs(self) -> dict[str, affected.Refs | None]:
        if self.directory is None:
            return {}
        try:
            data = json.loads(
                (self.directory / self.refs_file).read_text(encoding="utf-8")
            )
        except OSError, ValueError:
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            k: (v[0], v[1]) if isinstance(v, list) and len(v) == 2 else None
            for k, v in data.items()
        }

    def save_refs(self, refs: Mapping[str, affected.Refs | None]) -> None:
        if self.directory is not None:
            _write(
                self.directory / self.refs_file, json.dumps(refs, separators=(",", ":"))
            )


def _write(path: Path, text: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass  # A cache that cannot be written only costs a re-run next time.
