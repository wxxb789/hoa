# Goal 0020 — Retire Cursor support

Status: completed
Cycle Budget: 1-2h (max 24h full cycle)
Prerequisite: none
Design: [`docs/plans/2026-12-27-session-log-decoders-design.md`](../../plans/2026-12-27-session-log-decoders-design.md)

## Purpose & Intended Advance

HOA parses a "Cursor usage JSONL" format that has no upstream source. Its tests are hand-written
rows shaped like OMP's. Cursor's documented CLI stream is stdout-only and carries no token usage.
Remove the support so that HOA makes no claim it cannot back. Support can return when a sourced
on-disk format exists.

## Material Scope & Non-Goals

- In scope:
  - `parse_cursor_root`, the `--cursor-root` flag, the `cursor` source in usage discovery, and the
    `<cohort>/cursor` layout entry.
  - Their tests.
  - Current docs that list Cursor as a supported **Host**: `docs/mirror.md` and
    `docs/core-design.md`, plus a `CHANGELOG.md` entry for the change.
- Non-goals:
  - Other **Hosts**.
  - `history/cursor.py`, which holds the mining cursor state file and is unrelated to the Cursor
    **Host**.

## Done when

1. **Observable pass condition:** `hoa mirror analyze --cursor-root <dir>` exits as an unknown
   argument. A cohort with a `cursor/` directory is analyzed with that directory ignored and
   reported as unsupported. No current doc lists Cursor as a supported **Host**; dated records
   (`CHANGELOG.md`, `docs/plans/`, `docs/evidence/`, `docs/goals/archive/`) stay as written.
2. **Judging artifacts:**
   - A CLI test covers both behaviours above.
   - `git grep -n "parse_cursor_root\|--cursor-root" -- src` returns nothing.
   - `uv run --locked python .harness/check.py` passes.
3. **Must-fail controls:**
   - Restoring the flag fails the CLI test.
   - Silently ignoring the `cursor/` directory, without reporting it as unsupported, fails the
     test.
4. **Stop & report rules:**
   - Stop if any other module or skill consumes Cursor usage records. Report the caller.
   - Stop at 24h active; report active time and external wait separately.
