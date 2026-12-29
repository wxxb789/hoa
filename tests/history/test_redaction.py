"""Frame stripping: every recorded input yields its recorded output, and the stripper is a pure
deletion that is idempotent and linear on adversarial input.

``corpus-redact/cases.jsonl`` holds one case per line: ``frames`` (``codex`` or ``omp``),
``text`` and ``want``. A long text is written as parts, where ``[unit, n]`` repeats ``unit``.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal, TypedDict

import pytest

from hoa_cli.history.redact import strip_codex_frames, strip_omp_reminders

type Part = str | list[str | int]  # a literal, or [unit, times]
type Text = str | list[Part]


class Case(TypedDict):
    frames: Literal["codex", "omp"]
    text: Text
    want: Text


STRIP: dict[str, Callable[[str], str]] = {
    "codex": strip_codex_frames,
    "omp": strip_omp_reminders,
}
CASES: list[Case] = [
    json.loads(line)
    for line in (Path(__file__).parent / "corpus-redact" / "cases.jsonl")
    .read_text(encoding="utf-8")
    .split("\n")
    if line
]
# Seconds per million input characters: a quadratic rescan of the large cases takes minutes.
LINEAR_BUDGET = 20.0


def expand(text: Text) -> str:
    if isinstance(text, str):
        return text
    return "".join(
        part if isinstance(part, str) else str(part[0]) * int(part[1]) for part in text
    )


def removal_only(kept: str, source: str) -> bool:
    remaining = iter(source)
    return all(char in remaining for char in kept)


@pytest.mark.parametrize(
    "case", CASES, ids=lambda c: f"{c['frames']}-{len(expand(c['text']))}"
)
def test_frames_strip_to_the_recorded_output(case: Case) -> None:
    strip = STRIP[case["frames"]]
    text = expand(case["text"])
    started = time.perf_counter()
    got = strip(text)
    elapsed = time.perf_counter() - started
    assert got == expand(case["want"])
    assert strip(got) == got  # idempotent
    if len(text) <= 20_000:
        assert removal_only(got, text)  # deletes frames, never rewrites what it keeps
    assert elapsed <= max(1.0, LINEAR_BUDGET * len(text) / 1e6)
