# Goal 0037 — `gdd.py` fits the 1,000-line cap

Status: provisional — revalidate before activation
Cycle Budget: 2-4h (max 24h full cycle)
Prerequisite: none
Core Design: [`docs/core-design.md`](../core-design.md)

## Purpose & Intended Advance

[`TODO.md`](../../TODO.md) dates the runner splits 2027-02. At `8234ed9e`,
`skills/change-delivery/gdd/scripts/gdd.py` is 1,090 lines (1,238 after `ruff format`).

## Provisional Acceptance Basis

- The module and every file split from it are at most 1,000 lines, split by behaviour, and
  `.harness/file_size_allow.toml` has no entry for it.
- The verbs, flags, output and exit codes are unchanged, and light verbs still import neither the
  runner, the nonconvergence engine nor the freeze gate.
- The GDD suites pass on Linux and Windows CI.
- Must-fail controls: a light verb that imports a heavy module turns `test_light_imports.py` red;
  deleting the allowlist entry while the module is over the cap fails `file-size` with `over-cap`.

## Revalidate before activation

- How far the GDD v2 work (`gdd_kernel.py`, #388) has replaced the stage dispatcher. Split only what
  stays.
- Whether the removal of replaced code already brings the module under the cap.
