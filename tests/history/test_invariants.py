"""Properties every corpus case must keep, checked against generated variants of its input.

The corpus is the generator: each property re-runs a case's first ``history extract`` step under
a transformation (relocation, a JSON cursor split at every record, a damaged log) and compares
what comes out with the untouched replay. A new corpus case is covered by every property here.
"""

from __future__ import annotations

import os


from pathlib import Path

import pytest

import corpus_runner as cr

EXTRACTS = [
    c
    for c in cr.cases()
    if cr.load(c)["steps"][0]["argv"][:2] == ["history", "extract"]
]
CURSORLESS = [
    c for c in EXTRACTS if "--cursor-file" not in cr.load(c)["steps"][0]["argv"]
]


def case_id(path: Path) -> str:
    return path.relative_to(cr.CORPUS).as_posix()


MAX_RESUMES = 6


def first_step(
    case: Path, base: Path, step: cr.Step | None = None
) -> tuple[cr.Sandbox, cr.Observed]:
    """Lay out a case's input and run its first step (or ``step`` in its place)."""
    box = cr.Sandbox(base)
    cr.seed(box, cr.load(case))
    cr.lay_out_step(box, case, cr.load(case), 1)
    run = step or cr.load(case)["steps"][0]
    for placeholder, ns in run.get("mtime_ns", {}).items():
        os.utime(box.path(placeholder), ns=(ns, ns))
    return box, observe(box, run)


def observe(box: cr.Sandbox, step: cr.Step) -> cr.Observed:
    from datetime import datetime

    before = cr.snapshot(box)
    start = datetime.now().astimezone()
    rc, out, err = cr.run_step(box, step)
    return cr.observe(
        box, before, cr.Clock(start, datetime.now().astimezone()), rc, out, err
    )


def records(observed: cr.Observed, name: str) -> list[dict]:
    rows = [v for k, v in observed["files"].items() if k.endswith(f"/{name}")]
    return [row for value in rows if isinstance(value, list) for row in value]


def sessions(observed: cr.Observed) -> dict[str, dict]:
    """Skeleton facts per session, without the text the cursor windows on purpose."""
    keep = (
        "user_turns",
        "tool_calls",
        "tool_errors",
        "hook_errors",
        "parent_session",
        "is_subagent",
        "models",
    )
    return {
        sk["id"]: {k: sk.get(k) for k in keep}
        for sk in records(observed, "skeletons.jsonl")
    }


def logs(box: cr.Sandbox) -> list[Path]:
    return sorted(
        p
        for p in box.root.rglob("*.jsonl")
        if p.stat().st_size and "out" not in p.parts[-3:-1]
    )


@pytest.mark.parametrize("case", CURSORLESS, ids=case_id)
def test_a_second_extract_rewrites_the_same_files(case: Path, tmp_path: Path) -> None:
    """Re-running over the same tree, under a root with a space in it, ends with the same exit
    code and writes every output the first run wrote, byte for byte. Only SQLite sidecars the
    first run created may be absent."""
    step = cr.load(case)["steps"][0]
    box, first = first_step(case, tmp_path / "deeper path")
    again = observe(box, step)
    assert again["rc"] == first["rc"] == step["rc"], again["stderr"]
    outputs = {k: v for k, v in first["files"].items() if v != "<created>"}
    assert outputs, "an extract step writes its outputs"
    assert {k: again["files"].get(k) for k in outputs} == outputs


@pytest.mark.parametrize("case", CURSORLESS, ids=case_id)
def test_a_cursor_resume_at_every_record_equals_one_full_scan(
    case: Path, tmp_path: Path
) -> None:
    """Grow every log under a JSON cursor and resume after each growth: the sessions the runs
    report together are exactly the sessions of one full scan, with no cursorless run to fill gaps. Logs grow one record at a time; a log longer than
    ``MAX_RESUMES`` records grows in that many even chunks so every split shape is still hit."""
    step = cr.load(case)["steps"][0]
    _, full = first_step(case, tmp_path / "full")
    box = cr.Sandbox(tmp_path / "grow")
    cr.seed(box, cr.load(case))
    cr.lay_out_step(box, case, cr.load(case), 1)
    tails = {p: p.read_bytes().splitlines(keepends=True) for p in logs(box)}
    if not tails:
        pytest.skip("no JSONL log to grow")
    for path in tails:
        path.write_bytes(b"")
    argv = [*step["argv"], "--cursor-file", "{root}/grow-cursor.json"]
    out_at = argv.index("--out-dir") + 1
    depth = max(len(lines) for lines in tails.values())
    cuts = sorted(
        {max(1, round(depth * k / MAX_RESUMES)) for k in range(1, MAX_RESUMES + 1)}
    )
    seen: dict[str, dict] = {}
    for n in cuts:
        for path, lines in tails.items():
            path.write_bytes(b"".join(lines[:n]))
        for placeholder, ns in step.get("mtime_ns", {}).items():
            os.utime(
                box.path(placeholder), ns=(ns, ns)
            )  # growth keeps the case's clock
        argv[out_at] = f"{{root}}/grow-{n}"
        run = observe(box, {**step, "argv": list(argv)})
        assert run["rc"] == step["rc"], run["stderr"]
        for sid, facts in sessions(run).items():
            seen.setdefault(sid, facts)
    assert set(seen) == set(sessions(full))


def _damage(kind: str, data: bytes) -> bytes:
    """``mixed`` puts three faults in one log: an undecodable first line, a cut-off record
    and a line that is not JSON. ``empty`` leaves nothing at all."""
    if kind == "empty":
        return b""
    data = data.replace(b"\n", b"\xff\xfe\n", 1)
    return data[: max(1, len(data) * 2 // 3)] + b"\n{not json\n"


@pytest.mark.parametrize("kind", ["mixed", "empty"])
@pytest.mark.parametrize("case", EXTRACTS, ids=case_id)
def test_damaged_logs_degrade_without_a_crash(
    case: Path, kind: str, tmp_path: Path
) -> None:
    """Truncate, corrupt or empty every log (``.zst`` included): the run still finishes with
    the case's exit code, and a failure is a named diagnostic, never a traceback."""
    step = cr.load(case)["steps"][0]
    box = cr.Sandbox(tmp_path)
    cr.seed(box, cr.load(case))
    cr.lay_out_step(box, case, cr.load(case), 1)
    targets = [
        p
        for p in box.root.rglob("*")
        if p.is_file() and p.name.endswith((".jsonl", ".zst"))
    ]
    if not targets:
        pytest.skip("no log file to damage")
    for path in targets:
        path.write_bytes(_damage(kind, path.read_bytes()))
    run = observe(box, step)
    assert run["rc"] == step["rc"], run["stderr"]
    assert "Traceback" not in run["stderr"]
