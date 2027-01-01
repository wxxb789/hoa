# Goal 0035 — The native PEP 723 parser no longer carries the alerted `rsa` crate

Status: provisional — revalidate before activation
Cycle Budget: 2-4h (max 24h full cycle)
Prerequisite: none
Core Design: [`docs/core-design.md`](../core-design.md)

## Purpose & Intended Advance

There is a security alert on the `rsa` crate in `.harness/pep723-native`. What the repository shows
at `8234ed9e`:

- `Cargo.lock` pins `rsa` 0.9.10. The only newer stable release in a crate index cached on 2026-12-30
  is 0.10.0. If that is the alert's patched version, the next point says why it cannot be used yet.
- `uv-scripts` 0.0.110 reaches `uv-auth` 0.0.110 through other `uv` crates. `uv-auth` depends on
  `reqsign` 0.20, whose `reqsign-core`, `reqsign-google` and `reqsign-azure-storage` require
  `rsa ^0.9.2`. So 0.10.0 cannot be selected.
- The same index has no `uv-auth` past 0.0.110. In the `reqsign` 0.21 line the service crates no
  longer require `rsa`; signing sits behind an optional `reqsign-crypto-rustcrypto`, whose own
  dependencies were not cached.
- The parser is an unpublished local tool. It reads Python source from stdin and asks uv to parse the
  script header; it signs nothing and opens no connection. That the `rsa` code is never called is an
  inference from this, not a measurement.
- The alert's advisory identifier and its patched range are not recorded in the repository.

## Provisional Acceptance Basis

- `Cargo.lock`, read with a TOML parser, lists no `rsa` package, or only versions outside the
  advisory's range.
- `cargo fetch --locked` and `cargo build --frozen` succeed, and the `pep723-imports` check passes.
- Must-fail control: restoring the base `Cargo.lock` makes the first check report the alerted
  version again.

## Revalidate before activation

- Which advisory the alert is, and whether any release is listed as patched.
- Whether a `uv` release has moved off `reqsign` 0.20, and whether the new chain still reaches `rsa`.
- If neither helps, the owner's choice: dismiss the alert because the code is not used (an owner
  action with no code change), or replace the `uv-scripts` dependency, which is there so that uv's
  own rule decides what a header is.
