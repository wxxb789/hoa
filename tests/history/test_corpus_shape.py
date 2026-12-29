"""The corpus holds each input once and each fact once.

- No two committed input files have the same bytes: a case that needs another case's file
  borrows it (``case.json`` ``borrow``) instead of committing a copy.
- No fact is claimed twice: two cases that replay the same inputs may not pin the same value at
  the same address (with different inputs, the same address names different data).
- Every case proves something: a claim, or (with ``"proves": "runs"``) that its input runs to
  the exit codes in ``case.json`` without a crash, which the replay test checks for every case.
- Every borrowed file exists.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from pathlib import Path

import corpus_runner as cr


def owned_inputs() -> list[Path]:
    return [
        p
        for case in cr.cases()
        for p in sorted(case.rglob("*"))
        if p.is_file() and p.name not in ("case.json", "claims.json")
    ]


def duplicate_inputs(paths: list[Path]) -> list[list[str]]:
    by_hash: dict[str, list[str]] = defaultdict(list)
    for path in paths:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        by_hash[digest].append(path.relative_to(cr.CORPUS).as_posix())
    return [names for names in by_hash.values() if len(names) > 1]


def repeated_claims(
    claimed: dict[str, dict[str, object]], sources: dict[str, frozenset[str]]
) -> list[tuple[str, list[str]]]:
    """An (address, value) pinned by cases that replay the same inputs is one fact twice."""
    seen: dict[tuple[str, str, frozenset[str]], list[str]] = defaultdict(list)
    for case, facts in claimed.items():
        for address, value in facts.items():
            seen[(address, repr(value), sources[case])].append(case)
    return [(key[0], cases) for key, cases in seen.items() if len(cases) > 1]


def _sources(case: Path) -> frozenset[str]:
    return frozenset(
        hashlib.sha256(p.read_bytes()).hexdigest() for p in cr.input_files(case)
    )


def test_no_input_file_is_committed_twice() -> None:
    assert duplicate_inputs(owned_inputs()) == []


def test_no_fact_is_claimed_twice() -> None:
    cases = cr.cases()
    claimed = {c.relative_to(cr.CORPUS).as_posix(): cr.claims(c) for c in cases}
    sources = {c.relative_to(cr.CORPUS).as_posix(): _sources(c) for c in cases}
    assert repeated_claims(claimed, sources) == []


def test_every_case_proves_something_and_borrows_what_exists() -> None:
    for case in cr.cases():
        spec = cr.load(case)
        assert cr.claims(case) or spec.get("proves") == "runs", case.name
        for source in spec.get("borrow", {}).values():
            assert cr.CORPUS.joinpath(*source.split("/")).is_file(), source
