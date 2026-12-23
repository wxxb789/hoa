# Environment isolation, dependency states, and structural pins

Detailed discipline for §7–§15 of `mechanical-gate-design`.

## §7 Protocol command resolution

- Resolve helper scripts through the project's configuration chain rather than assuming bare names
  on `PATH` or `${VAR:-default}` env-only expansion that ignores config files.
- Quote resolved paths in generated commands so paths with spaces survive on Windows and POSIX.

## §8 Contract-faithful strictness

- **Separate integrity from live business values.** CI and merge gates block only on code, schema,
  fixtures, secret scans, and structural integrity. Assertions over live operational datasets
  (financial holdings, live metrics) belong in frozen-fixture tests or advisory alert channels —
  delete assertions that have neither a fixture nor an actionable remediation.
- **Compare parsed content when writers normalize formatting.** Keep byte equality only for
  idempotency (two consecutive runs of the same input). Where byte equality is the contract, specify
  `encoding="utf-8"` and `newline="\n"` explicitly so CRLF/LF translation does not split CI legs.
- **Compute anchors before normalization.** When comparing against a baseline after substituting
  dynamic IDs/timestamps, measure byte counts and digests on raw bytes first, narrow substitutions
  to exact structured fields, and fail on unsubstituted leftovers.
- **Capture each step's baseline immediately before the step** and discover targets dynamically with
  the same enumerator the tool uses.

## §9 Deterministic capacity gates

- Compute pool/queue/budget counts in the deterministic pre-step that builds the prompt and emit an
  explicit token (`AT_LIMIT` / `ROOM: <n>`).
- Parse the defining section strictly (skip header/separator rows; fail loudly if the heading is
  missing rather than returning 0).
- Keep the counted human-owned table outside the producer's write scope; write candidates to a
  separate file and land the prompt branch in the same edit as the token.

## §10 Required-step promotion

- Rewrite any required step whose raw status is not `PASS` (`SKIP`, `BOUNDARY`, `N/A`, unknown name)
  to `FAIL` *before* computing the gate's final exit status.
- When replacing a hand-written step list with dynamic discovery, map every old step to a new
  schedule and prove fault detection with injected syntax/test errors before deleting the old list.
- Report partial runs explicitly (`PASS (partial: <steps>)`) and prove required-step promotion with
  a test case where *only* the required step skips while every other step passes.

## §11 Environment isolation

- Assign a short gate-owned temporary directory (avoids Unix socket `sun_path` ~108-byte failures
  under long caller `TMPDIR`).
- Pass explicit toolchain state paths when isolating `HOME`/`XDG_*` so version-manager shims do not
  fail trust checks, and resolve interpreters by absolute path.
- When narrowing `PATH` to a stub directory in tests, stub *every* tool the code path probes (not
  just the subject) and include a dedicated forced-absence test case.
- Guard platform-specific `mock.patch.object` calls (`hasattr` / `create=True`) before touching
  OS-only symbols (`os.killpg`, `os.fork`) so skips execute before setup fails.
- Replace runtime-inherited bounds (recursion limit, path cap, fd cap) with explicit constants
  checked pre-operation, and prove identical verdicts under default and raised runtime limits.
- Inject explicit roots (`--home`, temp dirs) into tests; a gate green locally and red on every CI
  runner is usually reading ambient `$HOME` state.

## §12 Third-state external dependencies (`never-ran`)

- Classify external checks into `passed`, `ran-and-failed`, and `never-ran` (zero steps executed,
  sub-second duration, no runner assigned, quota/billing/availability annotation). Confirm scope
  against a sibling target on the same account.
- Keep `never-ran` blocking by default. Allow an override only in the caller (never baked into a
  shared gate), bound to live re-read preconditions and exact error evidence, self-expiring once the
  outage clears, disclosed in the machine-readable verdict, and paired with a head-bound substitute
  check.

## §13 Scoped silencers

- Store temporary pauses as re-read data at the shared choke point (not a single caller flag),
  resolved to canonical target paths (dereferencing symlinks).
- Prove in pairs against a throwaway tree: switch absent -> finding appears; switch present ->
  named source silenced while neighbor findings still report in full; switch removed -> original
  finding returns.
- Audit against the live tree before landing to confirm no unrelated defect was swallowed.

## §14 Exit status vs parsed summary counts

- Check process exit status independently of the producer's parsed verdict: a nonzero exit
  invalidates the batch even if every item reports success.
- Reject conflicting terminal states for the same item; a skip is not a passing execution.
- Order outer runner deadlines strictly above inner component deadlines, enforce a total budget
  across N batches (not just per batch), and catch outer timeout to emit a named `FAIL` verdict.

## §15 Structural pins over documents

- Parse workflows, manifests, and configs under [native validation evidence](native-validation.md).
  Accept equivalent formatting when the consumer does; reject unsupported semantics explicitly.
- Model the consumer's actual semantics (e.g. `exclude` before `include`, ordered branch negation
  `[main, '!main']`, literal quotes inside plain YAML scalars) or explicitly refuse unmodeled
  features in the pin's docstring.
- Test both positive accepting branches and one rejecting case per refusal class.
- When pinning forbidden content in structured data (JSON/YAML), scan decoded keys and string values
  recursively so Unicode/escape spellings cannot bypass raw-text scans.
- Prefer generating synchronized docs from config + a staleness check over building a complex
  hand-written semantics emulator; when a pin outgrows the rule it protects, escalate the trade-off
  to the owner and disclose any uncheckable residue explicitly.
