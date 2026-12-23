# Portable `.harness/` Contract Standard

Reference contract for self-contained repository-local harness code (checks, lint guards, drift
checkers, docs integrity, CI runners, and verification scripts). Each repository owns its own
harness and converges on this contract without introducing a runtime dependency on another
repository's harness.

## 1. Layout Tiers & `scripts/` Role Split

Two tiers keep small repositories lightweight while giving multi-check repositories uniform structure:

- **Tier A — Small harness (`< 3` checks and `< 2` CI jobs)**: `.harness/check.<ext>`, optional
  single check module, `.harness/tests/` (or sibling `check.test.<ext>`), `.harness/README.md`, and
  one root alias. No `lib/`, `checks/`, `waivers/`, `--group`, or CI-parity proof required.
- **Tier B — Multi-check harness (`>= 3` checks)**:

```text
<repo>/
  .harness/
    README.md          # commands, groups, statuses, waivers, CI wiring (<= 80 lines)
    check.<ext>        # runner: root resolution, registry, dispatch, report, exit code
    checks/<id>.<ext>  # one module per check, uniform interface (or cohesive runner for 3-4 checks)
    lib/               # shared plumbing: process, paths, walker, report
    waivers/           # committed exceptions, empty by default
    tests/             # harness self-tests (or sibling test project for .NET)
  <root alias>         # one command, native to the toolchain (§2)
```

- Inside `.harness/`, prefer `checks/`, `lib/`, `tests/`, `waivers/` over ad-hoc `gates/`,
  `helpers/`, `utils/`, or `common/`.
- Ignore `.harness/.venv/`, `__pycache__/`, `node_modules/`, and build artifacts. Commit a lockfile
  when the harness has third-party dependencies; a zero-dependency runtime commits none and states so
  in `.harness/README.md`.
- **Three-way `scripts/` role split**:
  1. **Repo harness & automation** (gates, lints, drift checks, E2E harnesses, release smoke scripts,
     CI runners) lives in `.harness/`.
  2. **Product build / release scripts** stay outside `.harness/` (`scripts/` or `build/`).
  3. **Published runtime / shipped package scripts** are product code and MUST NOT move into
     `.harness/` unless the package contract explicitly changes.
- **Path exceptions that stay at tool-mandated roots**: `.github/**`, root `build.fsx` thin
  dispatcher (`<= 40` lines into `.harness/`), `package.json` `scripts` aliases, and root tool
  configs (`pyproject.toml`, `ruff.toml`, `mise.toml`, `global.json`).

## 2. Single Entrypoint & Packaging Exclusion

Exactly one command tells a human, agent, or CI whether the tree passes. The root alias is a single
pointer, never a shell `&&` chain:

- **JS/TS ecosystem**: TypeScript + Bun (`bun run .harness/check.ts`, strict `tsc --noEmit`, tests
  via `bun test`). Keep `pnpm` (or the repo's package manager) for app installs/builds while running
  harness automation on Bun-native APIs (`Bun.spawn`, `Bun.which`, `Bun.YAML.parse`, `Bun.Glob`).
- **Python (`uv`)**: repo-local `.harness/check.py` via `uv run --locked --project <repo> python <repo>/.harness/check.py`
  (or PEP 723 `--script` invocation for zero-dependency single-file runners).
- **.NET (F#)**: thin root `build.fsx` dispatching into `.harness/*.fs` (`<IsPackable>false</IsPackable>`).
- **No second composition**: CI calls the single entrypoint (optionally with `--group <name>`) and
  never restates individual checks as raw workflow steps.
- **Packaging exclusion proof**: every publishable repo (npm/pnpm package, NuGet package, Python
  wheel, static site) MUST prove in its harness or tests that `.harness/` is absent from built
  artifacts.

## 3. Runner Contract & Real-YAML CI-Parity Proof

`check.<ext>` owns, in order:

1. **Resolve repo root from its own file** (`__file__`, `import.meta.dir`, `__SOURCE_DIRECTORY__`) —
   never from `cwd` or a required env var. Must pass from repo root, any subdirectory, and OS `$TEMP`.
2. **Parse arguments**: no args = default checks; `--group <name>` = job subset; `--list` = check IDs
   and groups; `--json` = machine output (§6). Unknown group or extra args: usage to stderr, exit `2`,
   run nothing.
3. **Execute checks in declared order**, timing each (serial by default; internal concurrency owned
   by the check).
4. **Report (§6) and exit**: `0` pass, `1` check failure, `2` usage or harness setup error.

**CI-Parity Proof (Tier B)**: every repo with `>= 2` CI jobs or `>= 3` checks MUST ship an automated
proof (runner preflight or self-test) using a **real YAML parser** (`PyYAML`, `Bun.YAML.parse`,
`YamlDotNet` — never regex) asserting that CI invokes the harness entrypoint without restating
individual check steps and that every CI-targeted group is wired into a workflow job.

## 4. Check Module Contract

Each check defines a stable kebab-case `id`, an imperative one-line `title`, and a `run(ctx) -> Result`
entrypoint:

- Never spawn a shell (`shell=True`, `sh -c`) or re-implement subprocess plumbing inside checks; share
  plumbing in `lib/`.
- Walk files via one shared working-tree walker (tracked + untracked-non-ignored, existing only).
- Missing external tools return `SKIP`/`BOUNDARY` with an explicit reason — never silent `PASS` or
  an uncaught traceback.

## 5. Verdict Contract (4 Statuses)

| Status | Meaning | Counts as pass? |
|---|---|---|
| `PASS` | Ran, invariant holds | Yes |
| `FAIL` | Ran, invariant violated | No |
| `SKIP` | Could not run here (missing tool, wrong OS) | Only if optional |
| `BOUNDARY` | Disclosed platform limit | Only if optional |

- **All checks are required by default**: any non-`PASS` on a required check rewrites to `FAIL`.
- **No silent partial or empty pass**: optional `SKIP`/`BOUNDARY` emits `GATE: PASS (partial: <ids>)`,
  never bare `GATE: PASS`. Zero executed checks fails closed (exit `1` or `2`).

## 6. Output, Exit Codes & `--json` Schema

```text
== <title>
PASS  <title> (<detail>) [0.4s]
FAIL  <title> (<detail>) [1.2s]
  <bounded failure lines>
SKIP  <title> (<reason>) [0.0s]

Timing (slowest first):
  1.2s  <id>
  0.4s  <id>
<n> passed, <n> failed, <n> skipped
GATE: PASS | GATE: PASS (partial: a, b) | GATE: FAIL
```

- Exit codes: `0` pass, `1` check failure, `2` usage/setup error. Bound failure output, normalize
  CRLF to LF, and emit `path:line: message` file diagnostics.
- `--json` (required when consumed by automation) emits one stdout JSON object with identical exit
  codes:
  `{"schema_version": 1, "ok": bool, "partial": [ids], "checks": [{"id", "status", "detail", "ms"}]}`.

## 7. Waivers & Ratchets

- Commit waivers inside `.harness/waivers/` (empty by default, typed, with a `reason` per entry).
- **Fail closed on staleness**: a waiver entry matching zero live findings fails the check so dead
  waivers cannot widen the gate.
- Keep ratcheted thresholds (LOC, file size, coverage) committed in-repo.

## 8. Size, Parser & Dependency-Hygiene Invariants

- **Hand-written source cap (`<= 1,000` LOC)**: split along deep-module seams (`lib/`, `checks/`)
  before crossing the cap. Declare generated paths with Git's `linguist-generated` attribute and
  carried paths with the importer's typed `.harness/upstream-manifest.toml` inventory. Source
  comments and directory names do not establish an exemption.
- **Real parsers only**: use real AST/format parsers (`ast`, `ts.createSourceFile`, `go/parser`,
  `ast-grep`, `tomllib`, `json`, `PyYAML`, `Bun.YAML.parse`, `markdown-it-py`, `Xml`/`ElementTree`)
  for checks, doc link/path audits, and CI-parity proofs. Ban complex regexes over YAML, JSON,
  Markdown, or source code.
- **Single dependency path & public lockfile hygiene**: declare harness dependencies once (no dual
  `requirements.txt` + `pyproject.toml`). Guard tracked lockfiles and package manifests (`uv.lock`,
  `pnpm-lock.yaml`, `bun.lock`, `package-lock.json`, `yarn.lock`, `packages.lock.json`, `Cargo.lock`)
  against private/non-public registry feeds and legacy `sha1-` integrity hashes (see
  `hoa harness scan-lockfiles` and `hoa harness loc-scan`).
- **Live Markdown doc link/path checks (Tier B)**: parse Markdown with a real parser, validate
  relative links/anchors/repo paths, and skip append-only historical directories.

## 9. Self-Tests & Producer Realism

- Every check/guard MUST ship at least one must-fail negative fixture proving it catches real defects.
- Test runner plumbing: CWD-independent root resolution (including from `$TEMP`), `--list`, `--json`
  schema, unknown group exit `2`, required-set rewriting, empty-instrument failure, waiver staleness,
  and CI parity.
- Use standard test runners (`pytest`/`unittest`, `bun test`, `dotnet test`) with parallel execution;
  test parsers against real producer output.

## 10. Cross-Platform & Windows Rules

1. **No shell spawning**: pass argv arrays only; chunk large file lists well below 32,767 chars.
2. **Full `PATHEXT` resolution**: resolve executables via `shutil.which` / `Bun.which`; refuse
   `.cmd`/`.bat` batch shims in harness checks where shell-free argv quoting is required.
3. **Subprocess deadline & pipe-inheritance hang**: redirect child stdio to OS temp files, poll
   `Popen.wait()` in `0.25s` slices so Windows CPython delivers Ctrl-C, and on timeout/interrupt
   kill the entire process tree (`taskkill /PID <pid> /T /F`, POSIX `killpg`) before reading capped
   output. Never pair `timeout=` with inherited pipes.
4. **MSBuild / Roslyn node-reuse hangs (`.NET`)**: pass `-nr:false -p:UseSharedCompilation=false` on
   Windows `dotnet build`/`publish`/`pack` (never `-nr:false` on `dotnet test`).
5. **Windows 8.3 short paths**: canonicalize paths before comparisons and test under short-path `$TEMP`.
6. **`CREATE_NO_WINDOW`**: pass `CREATE_NO_WINDOW` (not `DETACHED_PROCESS`) when spawning console
   children on Windows.
7. **LF enforcement**: normalize `\r\n` to `\n` and verify tracked text files via `git ls-files --eol`.
8. **Portable temp paths**: never hardcode `/tmp`, `<(...)`, or `/dev/fd`; always use OS temp dirs
   (`mktemp -d`, `tempfile.TemporaryDirectory`, `t.TempDir()`) — never repo-internal `.tmp` dirs.
9. **Secret scanning**: use `gitleaks` with a committed `.gitleaks.toml` and SHA-256 verified pinned
   CI installs; stage tracked + untracked-non-ignored files and fail closed on empty staging or
   missing binary under `CI=true`.

## 11. GitHub Actions Hygiene

- Top-level `permissions: { contents: read }` on every workflow; elevate write/OIDC permissions only on
  narrow publish/deploy jobs.
- Safe `concurrency:` with `cancel-in-progress: ${{ github.event_name == 'pull_request' }}` (never
  unconditionally cancel `main`, release, deploy, or scheduled runs).
- Explicit `timeout-minutes:` on every job and 100% 40-char commit-SHA-pinned third-party actions.
- Keep workflows thin: install toolchains/caches/pinned tools, then invoke one `.harness/` entrypoint.
