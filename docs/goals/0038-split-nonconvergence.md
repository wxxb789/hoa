# Goal 0038 — `nonconvergence.py` fits the 1,000-line cap

Status: provisional — revalidate before activation
Cycle Budget: 4-8h (justified: the module writes the oracle and gate evidence a merge relies on; max 24h full cycle)
Prerequisite: 0031
Core Design: [`docs/core-design.md`](../core-design.md)

## Purpose & Intended Advance

[`TODO.md`](../../TODO.md) dates the runner splits 2027-02. At `8234ed9e`,
`skills/change-delivery/gdd/scripts/nonconvergence.py` is 1,560 lines (2,187 after `ruff format`). Its
tests are reshaped first, by Goal 0031.

## Provisional Acceptance Basis

- The module and every file split from it are at most 1,000 lines, split by behaviour, and
  `.harness/file_size_allow.toml` has no entry for it.
- Oracle files, receipts and refusal output are byte-compatible: an oracle frozen before the change
  verifies after it.
- The GDD suites pass on Linux and Windows CI, including `test_light_imports.py`.
- Must-fail controls: the two faults of Goal 0031, placed in the new files, still turn the suite red;
  deleting the allowlist entry while the module is over the cap fails `file-size` with `over-cap`.

## Revalidate before activation

- Whether GDD v2 still calls the module in this shape. `gdd_kernel.py` imports `stop_reasons` from it.
- One goal may be too large: 1,560 lines need at least two files and possibly three.
