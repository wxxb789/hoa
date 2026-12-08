"""Shared source selection and numbered, tolerant transcript decoding."""

import json
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .redact import RegexPatterns, _dir_allowed, _modified_since


@dataclass(frozen=True, slots=True)
class Scope:
    allow: re.Pattern[str] | None = None
    deny: re.Pattern[str] | None = None
    models: tuple[re.Pattern[str], ...] = ()
    providers: tuple[re.Pattern[str], ...] = ()
    since: datetime | None = None
    redact: RegexPatterns = ()
    extra_high_signal: RegexPatterns = ()
    min_lines: int = 2

    def allows(self, *names: str) -> bool:
        return _dir_allowed(names, self.allow, self.deny)

    def agent_matches(self, meta: dict) -> bool:
        if not self.models and not self.providers:
            return True
        for provider, model in meta.get("model_turns") or ():
            if self.models and (not model or not any(pattern.search(model) for pattern in self.models)):
                continue
            if self.providers and (not provider or not any(pattern.search(provider) for pattern in self.providers)):
                continue
            return True
        return False

    def modified_since(self, path: Path) -> bool:
        return _modified_since(path, self.since)


type EmitSession = Callable[[str, str, str, str, dict, list[dict]], bool]
type ParseSteps = Callable[[Path, RegexPatterns | None, RegexPatterns], tuple[dict, list[dict]]]


def json_object(raw: object) -> dict:
    if isinstance(raw, (str, bytes)):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def numbered_records(path: Path) -> Iterator[tuple[int, dict]]:
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line, raw in enumerate(stream, start=1):
            yield line, json_object(raw)


def project_dirs(root: Path, scope: Scope) -> tuple[dict, list[Path]]:
    if not root.exists():
        return {"root": str(root), "status": "not-found"}, []
    included = []
    skipped = 0
    for path in sorted(p for p in root.iterdir() if p.is_dir()):
        if scope.allows(path.name):
            included.append(path)
        else:
            skipped += 1
    return {
        "root": str(root), "status": "available", "included_dirs": len(included), "skipped_dirs": skipped,
    }, included


def compile_patterns(patterns: str | Iterable[str] | None) -> tuple[re.Pattern[str], ...]:
    if patterns is None:
        return ()
    raw = (patterns,) if isinstance(patterns, str) else tuple(patterns)
    return tuple(re.compile(pattern) for pattern in raw if pattern)


def project_logs(
    project: Path, scope: Scope, parse: ParseSteps, *, nested: bool = False, exclude: frozenset[str] = frozenset(),
) -> Iterator[tuple[Path, dict, list[dict]]]:
    candidates = project.rglob("*.jsonl") if nested else project.glob("*.jsonl")
    paths = [path for path in candidates if path.is_file() and path.name not in exclude]
    for path in sorted(paths):
        if scope.modified_since(path):
            meta, steps = parse(path, scope.redact, scope.extra_high_signal)
            if meta["raw_lines"] > scope.min_lines and steps:
                yield path, meta, steps
