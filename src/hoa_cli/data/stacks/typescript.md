# Stack Overlay: TypeScript / JS / Web

- Reuse existing CommonMark/AST parsers, validators, and normalizers rather than hand-rolled fence/delimiter regexes; verify sibling plugin ordering and tight sanitizer allowlists.
- Verify every referenced CSS custom property exists in the project's design-token stylesheet; defer `setPointerCapture` until after drag threshold so child feature clicks are not swallowed.
- Assert synchronous DOM/lifecycle invariants (`beforeprint`, teardown, idempotent cleanup) in the same tick rather than awaiting async `close` events.
- Test extreme numeric/zoom/coordinate bounds and live interactive event flows, not only static snapshots.
- Regenerate `bun.lock` / `pnpm-lock.yaml` / `package-lock.json` against public npm (`--registry=https://registry.npmjs.org`) with zero private/non-public registry URLs or `sha1-` hashes.
