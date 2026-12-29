"""Replay a corpus case: lay its input tree out in a temporary root, run each step through the
``hoa`` CLI, and collect a normalized observation (exit code, stdout, stderr, files written).

A case is a directory ``corpus/<group>/<case>/`` holding ``case.json`` and ``input/`` (the tree
before step 1), plus ``before-<n>/`` for files a later step adds or replaces. The golden
observation lives beside it in ``expected.json``. Paths inside every file and argument use the
placeholders ``{root}`` (the case's working tree) and ``{xdg}`` (its config home); outputs also
fold the installed package directory to ``{package}``. ``{gh-token-<c>}`` in an input expands to a
GitHub-token-shaped secret.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
from collections.abc import Generator
from contextlib import (
    ExitStack,
    closing,
    contextmanager,
    redirect_stderr,
    redirect_stdout,
)
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal, NotRequired, TypedDict

import hoa_cli
from hoa_cli._cli_dispatch import DispatchParser, dispatch
from hoa_cli.cli import _build_parser

CORPUS = Path(__file__).resolve().parent / "corpus"
SHARED = Path(__file__).resolve().parents[1] / "hoa_cli" / "fixtures"
# The installed hoa_cli package: bundled data (the default rate table) is reported by path.
PACKAGE = Path(hoa_cli.__file__).resolve().parent
SHARED_FILES = Path(__file__).resolve().parent / "shared"
TEXT_SUFFIXES = frozenset({".json", ".jsonl", ".txt", ".tsv", ".md"})
# Timing and memory figures differ run to run; everything else must be reproducible.
# A run stamps its own start time and each file's mtime; those read as ``<now>``/``<mtime>``.
VOLATILE_KEYS = frozenset({"wall_ms", "peak_memory_bytes"})
_ISO = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:\d{2}|Z)?"
)


class Step(TypedDict):
    argv: list[str]
    rc: int
    env: NotRequired[dict[str, str]]
    lock: NotRequired[list[str]]
    delete: NotRequired[list[str]]
    # Moves a laid-out path to a name the corpus can't hold portably (spaces, '#').
    rename: NotRequired[dict[str, str]]
    mtime_ns: NotRequired[dict[str, int]]


class Case(TypedDict):
    steps: list[Step]
    # Directories under tests/hoa_cli/fixtures copied to {root}/<name>.
    shared: NotRequired[list[str]]
    # Files under tests/history/shared copied to {root}/<name>.
    files: NotRequired[list[str]]
    redact: NotRequired[list[str]]


class Observed(TypedDict):
    rc: int
    stdout: object
    stderr: str
    files: dict[str, object]


Placement = Literal["root", "xdg"]


@dataclass(slots=True)
class Sandbox:
    """One replay's filesystem: ``{root}`` and ``{xdg}`` as real directories."""

    base: Path
    root: Path = field(init=False)
    xdg: Path = field(init=False)

    def __post_init__(self) -> None:
        self.root = self.base / "root"
        self.xdg = self.base / "xdg"
        self.root.mkdir(parents=True)
        self.xdg.mkdir()

    def expand(self, text: str) -> str:
        return text.replace("{root}", str(self.root)).replace("{xdg}", str(self.xdg))

    def path(self, placeholder: str) -> Path:
        return Path(self.expand(placeholder))

    def collapse(self, text: str) -> str:
        for real, name in (
            (self.root, "{root}"),
            (self.xdg, "{xdg}"),
            (PACKAGE, "{package}"),
        ):
            for form in (json.dumps(str(real))[1:-1], str(real), real.as_posix()):
                text = text.replace(form, name)
        return re.sub(r"\{(root|xdg|package)\}(?:\\\\|\\|/)\S*", _slashes, text)

    def lay_out(self, tree: Path) -> list[Path]:
        """Copy a tree in. ``<name>.sql`` builds a database; ``<name>.append`` grows an
        existing file the way a live writer appends records."""
        written = []
        for source in sorted(p for p in tree.rglob("*") if p.is_file()):
            placement, *rest = source.relative_to(tree).parts
            target = getattr(self, placement).joinpath(*rest)
            append = target.suffix == ".append"
            target = target.with_suffix("") if append else target
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.name.endswith(".sql"):
                continue
            data = source.read_bytes()
            if target.suffix in TEXT_SUFFIXES:
                # Bytes, not text: a case may hold deliberately invalid UTF-8. In JSON the
                # path is a string value, so its backslashes are escaped.
                quote = target.suffix in (".json", ".jsonl")
                for name, real in (("{root}", self.root), ("{xdg}", self.xdg)):
                    text = json.dumps(str(real))[1:-1] if quote else str(real)
                    data = data.replace(name.encode(), text.encode("utf-8"))
                data = plant_tokens(data)
            if append:
                with target.open("ab") as stream:
                    stream.write(data)
            else:
                target.write_bytes(data)
            written.append(target)
        for seed in sorted(tree.rglob("*.sql")):
            if not seed.name.endswith(".wal.sql"):
                written.append(self._build_db(tree, seed))
        return written

    def _build_db(self, tree: Path, seed: Path) -> Path:
        """Build a database from its SQL seed (``<db>.sql``). A ``<db>.wal.sql`` beside it is
        written as uncheckpointed WAL frames: a live writer's changes not yet in the file."""
        placement, *rest = seed.relative_to(tree).parts
        db = getattr(self, placement).joinpath(*rest).with_suffix("")
        db.parent.mkdir(parents=True, exist_ok=True)
        db.unlink(missing_ok=True)
        with closing(sqlite3.connect(db)) as con:
            con.executescript(self._sql(seed))
        pending = seed.with_name(seed.name.removesuffix(".sql") + ".wal.sql")
        if pending.is_file():
            with closing(sqlite3.connect(db)) as con:
                con.execute("PRAGMA wal_autocheckpoint=0")
                con.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
                con.executescript(self._sql(pending))
        return db

    def _sql(self, seed: Path) -> str:
        root = str(self.root).replace("'", "''")
        text = seed.read_text(encoding="utf-8").replace("{root}", root)
        return plant_tokens(text.encode("utf-8")).decode("utf-8")


# A planted secret is written ``{gh-token-<c>}`` so no token-shaped string is ever committed;
# replay expands it to a GitHub-token-shaped value that redaction must remove.
_TOKEN = re.compile(rb"\{gh-token-([a-z])\}")


def plant_tokens(data: bytes) -> bytes:
    return _TOKEN.sub(lambda m: b"ghp" + b"_" + m.group(1) * 28, data)


def _slashes(match: re.Match[str]) -> str:
    return re.sub(r"\\\\|\\", "/", match.group(0))


def load(case_dir: Path) -> Case:
    return json.loads((case_dir / "case.json").read_text(encoding="utf-8"))


def cases(group: str | None = None) -> list[Path]:
    pattern = f"{group}/*/case.json" if group else "*/*/case.json"
    return sorted(p.parent for p in CORPUS.glob(pattern))


@contextmanager
def held(dbs: list[Path]) -> Generator[None]:
    """Hold an exclusive lock on each database, as a live writer would, without changing it."""
    with ExitStack() as stack:
        for db in dbs:
            con = stack.enter_context(
                closing(sqlite3.connect(db, isolation_level=None))
            )
            con.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
            con.execute("PRAGMA locking_mode=EXCLUSIVE")
            con.execute("BEGIN EXCLUSIVE")
            stack.callback(con.execute, "ROLLBACK")
        yield


@contextmanager
def environ(env: dict[str, str]) -> Generator[None]:
    """Make ``os.environ`` equal ``env`` for the block, touching only the keys that differ."""
    saved = dict(os.environ)
    for key in saved.keys() - env.keys():
        del os.environ[key]
    os.environ.update({k: v for k, v in env.items() if saved.get(k) != v})
    try:
        yield
    finally:
        for key in os.environ.keys() - saved.keys():
            del os.environ[key]
        os.environ.update({k: v for k, v in saved.items() if os.environ.get(k) != v})


# Building the parser costs more than most steps; argparse keeps no state between parses.
PARSER, GROUPS = _build_parser(DispatchParser)


def run_step(box: Sandbox, step: Step) -> tuple[int, str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("HOA_")}
    env["XDG_CONFIG_HOME"] = str(box.xdg)
    env.update({k: box.expand(v) for k, v in step.get("env", {}).items()})
    out, err = io.StringIO(), io.StringIO()
    argv = [box.expand(a) for a in step["argv"]]
    with (
        held([box.path(p) for p in step.get("lock", [])]),
        environ(env),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        try:
            rc = dispatch(PARSER, argv, groups=GROUPS)
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else 2
    return rc, out.getvalue(), err.getvalue()


@dataclass(frozen=True, slots=True)
class Clock:
    """The wall-clock window one step ran in: a timestamp inside it is the run's own."""

    start: datetime
    end: datetime

    def now(self, text: str) -> bool:
        try:
            stamp = datetime.fromisoformat(text)
        except ValueError:
            return False
        stamp = stamp if stamp.tzinfo else stamp.astimezone()
        return self.start - _SLACK <= stamp <= self.end + _SLACK


_SLACK = timedelta(seconds=2)


def _normalize(value: object, clock: Clock) -> object:
    if isinstance(value, dict):
        return {k: _field(k, v, clock) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize(v, clock) for v in value]
    if isinstance(value, str) and _ISO.fullmatch(value) and clock.now(value):
        return "<now>"
    return value


def _field(key: str, value: object, clock: Clock) -> object:
    if key in VOLATILE_KEYS and value is not None:
        return "<volatile>"
    if key == "mtime_ns" and isinstance(value, int) and value:
        return "<mtime>"
    return _normalize(value, clock)


# argparse's usage block lists every command; a golden keeps only the ``error:`` line.
_USAGE = re.compile(r"^usage: .*?(?=^\S+: error: )", re.MULTILINE | re.DOTALL)


def _without_usage(err: str) -> str:
    return _USAGE.sub("", err)


def _decode(box: Sandbox, text: str, clock: Clock, *, rows: bool = False) -> object:
    """JSON as data, JSON Lines (``rows``) as a list of records, anything else as text."""
    text = box.collapse(text)
    try:
        if rows:
            return [
                _normalize(json.loads(line), clock)
                for line in text.split("\n")
                if line.strip()
            ]
        return _normalize(json.loads(text), clock)
    except ValueError:
        pass
    if not rows:
        try:
            return [
                _normalize(json.loads(line), clock)
                for line in text.split("\n")
                if line.strip()
            ]
        except ValueError:
            pass
    return text


def snapshot(box: Sandbox) -> dict[str, tuple[bytes, int]]:
    """Every file's bytes and mtime: a step that rewrites a file with the same bytes wrote it."""
    return {
        p.relative_to(box.base).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in sorted(box.base.rglob("*"))
        if p.is_file()
    }


def observe(
    box: Sandbox,
    before: dict[str, tuple[bytes, int]],
    clock: Clock,
    rc: int,
    out: str,
    err: str,
) -> Observed:
    """Exit code, stdout, stderr and every file the step created, changed or deleted. A SQLite
    sidecar that already existed changes on any read, so only its creation counts; SQLite
    removing its own sidecars on close is not a deletion."""
    files: dict[str, object] = {}
    after = snapshot(box)
    for rel in before.keys() - after.keys():
        if not rel.endswith(("-shm", "-wal", "-journal")):
            files["{" + rel.replace("/", "}/", 1)] = "<deleted>"
    for rel, (data, mtime) in after.items():
        if before.get(rel) == (data, mtime):
            continue
        name = "{" + rel.replace("/", "}/", 1)
        if rel.endswith(("-shm", "-wal")):
            if rel not in before:
                files[name] = "<created>"
            continue
        try:
            files[name] = _decode(
                box, data.decode("utf-8"), clock, rows=rel.endswith(".jsonl")
            )
        except UnicodeDecodeError:
            files[name] = f"<{len(data)} bytes>"
        if isinstance(files[name], str) and clock.now(str(files[name]).strip()):
            files[name] = "<now>"
    return {
        "rc": rc,
        "stdout": _decode(box, out, clock),
        "stderr": _without_usage(box.collapse(err)),
        "files": files,
    }


def seed(box: Sandbox, case: Case) -> None:
    """Copy in the shared fixtures a case names, before its own input."""
    for name in case.get("shared", []):
        shutil.copytree(SHARED / name, box.root / name)
    for name in case.get("files", []):
        shutil.copyfile(SHARED_FILES / name, box.root / name)


def replay(case_dir: Path, base: Path) -> list[Observed]:
    """Run every step of a case and return what each step observably did."""
    case = load(case_dir)
    box = Sandbox(base)
    seed(box, case)
    observed: list[Observed] = []
    for index, step in enumerate(case["steps"], 1):
        tree = case_dir / ("input" if index == 1 else f"before-{index}")
        if tree.is_dir():
            box.lay_out(tree)
        for source, target in step.get("rename", {}).items():
            box.path(source).rename(box.path(target))
        for gone in step.get("delete", []):
            box.path(gone).unlink(missing_ok=True)
        for placeholder, ns in step.get("mtime_ns", {}).items():
            os.utime(box.path(placeholder), ns=(ns, ns))
        before = snapshot(box)
        start = datetime.now().astimezone()
        rc, out, err = run_step(box, step)
        clock = Clock(start, datetime.now().astimezone())
        observed.append(observe(box, before, clock, rc, out, err))
    return observed


# Report prose and run metrics describe the tool, not the case; they stay out of goldens.
PROSE_KEYS = frozenset(
    {"limitations", "note", "token_schema", "overhead", "schema_version"}
)
LONG_TEXT = 160
MANY_ROWS = 4
STEP_BUDGET = 4_000


def _hash(value: object) -> str:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _canonical(value: object) -> object:
    """Drop prose keys; keep every other field, empty or null, since a field's presence is
    part of the contract (an opt-in extension must leave no key behind when off)."""
    if isinstance(value, dict):
        return {k: _canonical(v) for k, v in value.items() if k not in PROSE_KEYS}
    if isinstance(value, list):
        return [_canonical(v) for v in value]
    return value


def _sample(value: object) -> object:
    """Long text and long row lists keep their size, a hash of all of it, and an excerpt."""
    if isinstance(value, str) and len(value) > LONG_TEXT:
        return {
            "chars": len(value),
            "sha256": _hash(value),
            "head": value[: LONG_TEXT // 2],
        }
    if isinstance(value, list) and len(value) > MANY_ROWS:
        return {
            "rows": len(value),
            "sha256": _hash(value),
            "first": _sample(value[0]),
            "last": _sample(value[-1]),
        }
    if isinstance(value, dict):
        return {k: _sample(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sample(v) for v in value]
    return value


def _fold[T](value: T, budget: int) -> T:
    """Replace the largest nested parts by their hash until the value fits ``budget``."""
    while len(json.dumps(value)) > budget and isinstance(value, dict | list):
        items = (
            list(value.items()) if isinstance(value, dict) else list(enumerate(value))
        )
        key, part = max(items, key=lambda kv: len(json.dumps(kv[1])))
        if not isinstance(part, dict | list) or len(json.dumps(part)) < 200:
            break
        folded = _fold(part, budget // 2)
        if folded == part or len(json.dumps(folded)) >= len(json.dumps(part)):
            folded = {"sha256": _hash(part), "bytes": len(json.dumps(part))}
        value[key] = folded  # type: ignore[index]
    return value


def digest(observed: list[Observed]) -> list[dict[str, object]]:
    """The golden form of a replay: exit code and stderr verbatim, every output canonical and
    sampled, with a hash of the full canonical value so any change still shows."""
    steps: list[dict[str, object]] = []
    for step in observed:
        stdout = _canonical(step["stdout"])
        files: dict[str, object] = {}
        for name, value in step["files"].items():
            value = _canonical(value)
            files[name] = "=stdout" if value == stdout and stdout else _sample(value)
        out = {
            "rc": step["rc"],
            "stderr": step["stderr"],
            "stdout": _sample(stdout),
            "files": files,
        }
        steps.append(
            _fold(out, STEP_BUDGET) | {"sha256": _hash([stdout, sorted(step["files"])])}
        )
    return steps


def golden(case_dir: Path) -> list[dict[str, object]] | None:
    path = case_dir / "expected.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def write_golden(case_dir: Path, observed: list[Observed]) -> None:
    text = (
        json.dumps(digest(observed), indent=1, ensure_ascii=False, sort_keys=True)
        + "\n"
    )
    (case_dir / "expected.json").write_text(text, encoding="utf-8", newline="\n")
