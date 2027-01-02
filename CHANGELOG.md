# Changelog

The release workflow writes each version's section from the `changes/` fragments. Each skill counts
its own iterations in `metadata.revision`; `project.version` in `pyproject.toml` versions the
`hoa-cli` package and the generated plugin manifests, not the skills. Earlier entries retain the
retired project `VERSION` numbers and historical per-skill versions.

## 0.3.0 - 2027-01-02

- Pull requests add a `changes/` fragment instead of bumping versions and revisions; a manually started release does the bumps through a release pull request. `gdd-pr-land` removes `restack.py` and its `GDD_BASE_BRANCH`, `GDD_GENERATORS`, `GDD_SHIPPED_PATHS` and `GDD_UNION_PATHS` settings for restack.

## 2027-01-02

- `gdd`: the v2 kernel, its types and the store no longer import `agent_run`, `nonconvergence` or
  `gdd_plan`; the constants and path helpers they share now live on the kernel side. No behaviour
  change.

## 2026-12-31

- **Breaking for `gdd`:** `--failover-from`, run-plan tiers (`--tier`, `tiers`, `GDD_TIERS`),
  finding- and round-count escalation (`budgets.escalate_*`, `escalation_role`) and auto-stack overlays
  (`GDD_AUTO_STACK`, `auto_stack`) are removed, and `gdd.py stage --resume-run <run>` now continues a
  failed or interrupted run in its Host session and worktree. Drop the removed keys from your run plans
  (rerun `gdd.py setup` for stored ones) and any `gdd` `tiers` table from `skills.*`, which otherwise
  fails with a `ConfigError` in other skills and some `hoa` commands too.
- The `gdd` skill package no longer carries the test suite's Windows no-window guard. It moved to
  `.harness/pytest/nowindow/`, and a pytest plugin that `pytest.ini` loads replaces the root
  `conftest.py`.
- **Every skill now ships hidden, including `north-star`, `define-goal`, `gdd`, `hoa-skill-create`,
  `spec-convergence` and `verification-probes`:** install them all and
  [invoke one by name](README.md#invoke-a-skill-by-name). To have the model pick one up again, run
  `hoa personal discover --source skills --dest <skills-root> --enable <skill>` from a checkout,
  pointing at the folder that holds the installed files.
- `gdd`: a malformed stdout line no longer stops the run's reader, and `kill` now fails while the recorded
  agent is still alive. `commit` resolves a relative `PATH` entry for a gate against `--repo`, not the
  caller's directory.
- `gdd-consolidate`'s batch audit now reports the right file and line for debt markers on lines
  starting with `++` and in files whose names git quotes, counts what merge commits bring in, and no
  longer calls an existing module area new.
- **Breaking for pack users: six functional categories replace the five old ones.** The packs are
  now `hoa-change-delivery`, `hoa-repo-engineering`, `hoa-verification`, `hoa-research-writing`,
  `hoa-practice-reflection` and `hoa-agent-equipment`; `hoa` is still the full catalog. 38 of 44
  packages moved to `skills/<category>/`; skill names are unchanged. The tests that decide a
  category are in [`rules/skill-categories.md`](rules/skill-categories.md).
  - Claude Code: `hoa-gdd`, `hoa-engineering`, `hoa-productivity` and `hoa-skill-authoring` are
    removed, because each one's skills now live in more than one pack. Run
    `/plugin marketplace update hoa`: Claude Code drops their `enabledPlugins` keys and shows
    `Removed from the "hoa" marketplace`. Then:
    - Install the new packs that hold the skills you use, with `/plugin install <pack>@hoa`:
      - `hoa-gdd`: `north-star`, `define-goal`, `gdd` to `hoa-change-delivery`; `gdd-consolidate`
        to `hoa-repo-engineering`.
      - `hoa-engineering`: `accept-handoff`, `bench-evidence`, `inference-latency`,
        `mechanical-gate-design`, `secret-leak-audit`, `ssh-access-forensics`,
        `verification-probes`, `web-perf-audit` to `hoa-verification`; `dotnet-repo-workflow`,
        `git-auto-sync`, `harness-engineering`, `site-media`, `upstream-tree-carry` to
        `hoa-repo-engineering`; `privileged-host-handoff`, `release-verify`, `tmux-agent-control`
        to `hoa-change-delivery`.
      - `hoa-productivity`: `reverse-align`, `revise-candidate`, `spec-convergence`, `spin-breaker`
        to `hoa-change-delivery`; `rubric-judge`, `rubric-tune` to `hoa-verification`;
        `agent-contract`, `harness-parity` to `hoa-agent-equipment`; `exact-deliverable` to
        `hoa-research-writing`.
      - `hoa-research-writing`: `report-claim-audit` to `hoa-verification`; the other six stay.
      - `hoa-skill-authoring`: `hoa-skill-create`, `hoa-skill-review`, `hoa-skill-port`,
        `hoa-skill-curate`, `hoa-skill-audit` to `hoa-agent-equipment`; `hoa-mine`, `hoa-retro`,
        `hoa-reckon` to `hoa-practice-reflection`.
    - Uninstall each removed pack you had, one `claude plugin uninstall <pack>@hoa` per pack.
      Until then it stays listed as disabled at 0.1.0, and re-enabling it reports success but
      loads nothing (observed in Claude Code 2.1.358).
    - Update what you keep. `hoa-research-writing` has the same name but new members
      (`report-claim-audit` left, `exact-deliverable` joined): run
      `claude plugin update hoa-research-writing@hoa`. Full-catalog users run
      `claude plugin update hoa@hoa`. `project.version` goes from 0.1.0 to 0.2.0 because an
      installed plugin refreshes only when its version changes.
    - Skill commands from a category pack take the new pack's namespace: `/hoa-gdd:gdd` is now
      `/hoa-change-delivery:gdd`.
  - `npx skills`: run `npx skills update`. It finds each moved skill by its unique name and
    rewrites that skill's path in the lock. Until then, `hoa-skill-curate`'s upstream freshness
    check reports moved skills as `ERR`, because it builds raw URLs from the old paths.
  - Gemini CLI: reinstall with the new `--path skills/<category>` paths.
  - Pi: `pi.skills` in `package.json` lists the six new directories.
  - Source checkouts: no action is needed. The checks now skip leftover git-ignored files, such
    as `__pycache__`, under the old category folders.
  - `gdd-consolidate` now bundles `gdd_process.py` and names gdd's `probe_mandate.py` and
    `pr-merge-check.py` as optional reference tools, because a declared dependency may not cross
    categories. gdd's worktree-scope fallback no longer hard-codes a category, and the
    annotation-debt ratchet follows git renames against the PR base.
  - Why: `hoa-mine`, `hoa-retro` and `hoa-reckon` create no skills; they sat in `skill-authoring`
    only because a naming rule was read as a category. The old gdd, engineering and productivity
    packs mixed jobs: 7 of the 10 skills now in change delivery are not GDD-specific. The model
    reads a category in its pack's Claude Code namespace, and a person reads it in `/plugin` and
    in Gemini install paths, so a wrong one misdescribes a skill to both. In a blind check of
    the final wording, readers from three model families (Claude Sonnet 5.6, GPT 6.2 Sol,
    Gemini 4 Neon) got each skill's name, description and index summary. Given the tests without
    their examples or the pack descriptions, 131 of 132 votes matched the intended category;
    given both, 132 of 132. No reader needed the tie-break order.
- `check-revisions` now also fails a pull request that changes anything shipped to plugin users
  (`skills/` or a file `generate_manifests.py` writes) unless `project.version` is above origin/main's, so
  Claude Code refreshes installed packs. `generate_manifests.py` also writes
  `src/hoa_cli/__init__.py`, so one run updates every version-bearing file after a bump.

## 2026-12-30

- **`north-star` replaces `core-design`:** one entry skill turns a vague idea, for any kind of
  project, into a short design document and the first goals, or rethinks an existing project's
  design. Instead of prescribing a process, it gives the model the outcome a great starting point
  has (resources known or marked unknown, open decisions labelled with options, a first scope that
  fits the resources, reuse or not building considered, goals a third party can judge with a
  counterexample each, ordered priorities, and the person's register) and leaves the method to it.
  - Why: a blinded benchmark on 20 simulated users (10 development, 10 sealed held-out cases;
    any project type; Claude Sonnet 5.6 arms) compared plain prompting, three external
    brainstorming skill sets, the old `core-design`, and four ways of adding the checklist. Giving
    the checklist upfront was the only arm above the plain-prompting noise floor: +0.70
    [+0.30, +1.00] on the sealed cases (GPT 6.3 Astra judge) and +0.72 [+0.33, +1.00] when Gemini 4
    Carbon re-judged the same comparisons; every other arm, including the old `core-design`
    (-0.15), stayed within ±0.25 of plain prompting. Its checklist overlaps the judges' rubric, a
    risk the owner accepted.
  - The packaged skill matches that arm. On the 10 development cases (20 sessions per arm), the
    shipped skill scored +0.68 [+0.38, +0.90] against plain prompting. V3, the winning arm, re-run
    the same day scored +0.53 [+0.10, +0.88]; the paired difference was +0.15 [-0.17, +0.50].
    Mean session cost was $0.30 for the skill and $0.32 for V3. V3's first development run scored
    +0.82, so the same arm moves by about 0.3 between runs. The first draft's safe-failure rule
    said to mark a missing fact as unknown or assumed and never to invent a budget or a deadline.
    Four of its 20 plans said their scope's fit "cannot be confirmed", and its pass rate on the
    checklist's fit item was 70% against V3's 95%. The shipped rule asks for a working
    assumption, labelled as assumed, with the first scope fitted to it; the fit item then passed
    in 90–95% of plans over two judge passes. One item still passed less often than in V3:
    open decisions labelled with options, 53% against 72% averaged over two judge passes, a
    paired difference of -0.20 [-0.45, +0.03].
  - Routing (`evals/trigger-cases.json`, 27 cases): a whole initiative whose contents and done
    state are still open now routes to `north-star` (the case was renamed from
    `route-boundaryless-goal-to-spec-first`). A new case keeps an undecided change to an existing
    command on `spec-convergence`, with `north-star` as a distractor. The included pstack
    `create-verification-skill` had a catalog reason that described a different skill. It now
    states what the skill does: it generates a skill that drives the app the way a user does. With
    the wrong reason, the judge sent a direct skill-creation request there. With the corrected
    reason, three judge runs passed 26 of 27 cases. The one miss
    (`no-trigger-simple-direct-bugfix` → `ce-debug`) also fails on `main`.
  - Output: the named path, else the project's convention, else `docs/core-design.md` and
    `docs/goals/0001-*.md` under the project root. GDD's goal fields (`Status:`, `Cycle Budget:`)
    stay with `define-goal` and are added only when GDD runs the goals.
  - `core-design` is retired (`.harness/retired_skills.toml`); its living-design and prototyping
    references moved into `north-star`, and the challenge reference was dropped (the checklist's
    reuse and open-decision items cover it). The default visible base is still six skills.
  - `north-star` declares `define-goal` in `skill-dependencies.toml`, so its generated
    `npx skills add` row installs both. It names `define-goal` instead of Read-linking it,
    because a Read link from a capability that a personal entry loads breaks one-level
    composition. `hoa personal init` and `update` now also follow declared dependencies when
    staging a capability's closure; before, they followed only Read links. The shared declaration
    reader is vendored into `src/hoa_cli/`.
- **gdd and define-goal cut delivery overhead (#341):** a goal chain starts by pricing the delivery
  pipeline — recent CI durations and the failed + cancelled share against `ci_budget` (default 30m)
  and `ci_waste` (default 30%) — and fixes CI before feature goals when either is over; generated
  evidence (mutation logs and similar) is produced and verified by the gate authority — CI, or
  `gdd.py commit` when CI is light — and kept outside the branch, while the repo keeps the command
  and the verdict and retention lives in the profile's evidence conventions; a goal contract ships
  with its implementation and gets that PR's review, a separate contract PR needing a named risk;
  red main stops the line before any other merge; `land-queue.py` is the default once more than one
  lane is active; and the cheap pre-push gate passing on the tree is the condition for a push. The
  contract-with-implementation rule names the snapshot-first order that avoids `BASELINE_MISMATCH`
  and the in-place close that avoids same-range archive drift. gdd revision 89, define-goal
  revision 15.

## 2026-12-29

- **`check.py` runs only what changed:** outside CI and without `--full`, the gate keys every result
  by git blob ids of its inputs (one `git hash-object --no-filters` addresses the whole working tree)
  and reuses a pass for byte-identical inputs. Test files re-run only when a file they can reach
  changed, from a dependency graph over imports, named files, `sys.path`-loaded modules and
  `conftest.py`; tests that scan whole directories are listed with the globs they read. The graph was
  checked against a full-suite run that logged every file each test opened (zero misses). Checks run
  concurrently. The runner uses `argparse` and one declarative registry; `--full` and CI run every
  check and every test with no cache, as before. Locally, `secrets` (gitleaks) is CI-only.
  - A stored pass always comes from the bytes on disk. Neither git's index stat cache nor
    Python's bytecode cache trusts a file by its size and whole-second modification time, and no
    git attribute conversion or clean filter applies: every file is hashed raw, and each run,
    including the gate's own imports of its checkers, compiles into its own `PYTHONPYCACHEPREFIX`.
    Before this, a same-size edit within one second could run the old code and store its pass
    under the new bytes.
  - A test check stores passes for its affected files only when the whole narrowed run passed: a
    failing run can stop early (`-x`) and its report credits an inherited case to the defining file.
    A run with history bounds (`PR_BASE_SHA`, `PUSH_BEFORE`, ...) keys on the commits they resolve
    to, so a commit that adds and then removes a leak is scanned.
  - Keys also cover pytest's configuration files above each test, and every `PYTHON*`,
    `PYTEST_*`, `XDG_*`, `HOA_*` and `GDD_*` variable (plus `PATH`, `HOME`, `USERPROFILE`), so
    `PYTEST_ADDOPTS` selecting a subset never counts as the full run. Code that reads or lists
    whole directory trees is registered in `affected.SCANS` and `affected.LISTS`.
- **gdd CLI tests run `gdd.py` and `delivery-state.py` in-process:** `GddCase.run_tool`, the
  nonconvergence `gdd()` helper and the commit tests' CLI calls go through `run_python_cli`, which runs
  the script's real `__main__` path with the same argv, environment, working directory, exit code and
  streams. It now mirrors the interpreter for `sys.exit("message")` and uncaught exceptions. Real
  processes stay where the process is the subject (concurrent ledger appends, detach, signals,
  stub-agent streaming). Old and new were run side by side over 334 CLI calls: same exit codes, same
  output apart from per-run temp names, ids and timings. `test_gdd.py` spends 410 s instead of 741 s in
  CLI calls; the nonconvergence suite is unchanged, because its time is in the git commands gdd runs.
  gdd revision 87.
- **`gdd.py --help` and light verbs skip the heavy modules on Python 3.15:** `gdd.py`,
  `agent_run.py` and `land-queue.py` declare `__lazy_modules__` (PEP 810), so the runner, the
  nonconvergence engine and the freeze gate load only when a verb uses them; the `freeze` and
  `oracle-freeze` flags are added when that subcommand is parsed. `gdd.py --help` drops from about
  0.64 s to 0.32 s on a loaded Windows box. Older interpreters ignore the attribute. A new
  `lazy-imports` CI job on 3.15 runs `test_light_imports.py`, which fails when one of those modules
  is imported eagerly again; `requires-python` stays at 3.14. gdd revision 86.
- **History corpus states each fact once:** goldens become claims. A case's `claims.json` names
  only the facts it exists to prove, as flat addresses such as
  `s1.file:{root}/out/spans.jsonl[id=agy:conv-min@L0-1].project` (a record list is addressed by
  its first unique id key). Properties every case shares (exit codes, no traceback, manifest
  equals stdout, no planted secret in any output) are checked once per replay instead of being
  re-pinned in each case. A case with no output claim says `"proves": "runs"`. An input file is
  committed once; another case borrows it through `case.json` `borrow`. `test_corpus_shape.py`
  fails on a byte-identical input committed twice, on a fact claimed twice over the same inputs,
  and on a case that proves nothing. A whole-suite run over the 818 mutants the old corpus killed
  kills all 818, and every one of the 83 cases is the only case that kills some mutant, fails some
  real-defect replay, or reaches some arc. Test data drops from 14,089 to 1,854 lines. The runner
  ignores `.coverage*` files and points a step's `COVERAGE_FILE` outside the sandbox, so a claim
  reads the same with coverage on or off.
- **The merge-gate mutation harness runs in about 27 s:** it timed out past its 300 s limit on a
  loaded Windows box. The verdict matrix isolated each cell's environment with
  `patch.dict(os.environ, ..., clear=True)`, which rewrote every variable through `putenv` twice per
  cell; it now sets and restores only the keys the cell controls. Mutants run in a process pool, and
  a mutant stops at its first violated cell (a clean module still runs every cell, so the call log
  stays complete). Still 75 mutants, 0 survived; a no-op mutant still survives and fails the run.
  gdd revision 85.

- **Review-bot evidence in the gdd merge gate:** `pr-merge-check.py` accepts a listed review bot's
  exact-head review as machine review, beside the `machine-review-state:v1` marker. List the login
  with `--bot-review-author` (env `GDD_BOT_REVIEW_AUTHORS`, or `[gdd] bot_review_authors`; default
  none, so nothing changes until an operator opts in). `scripts/bot_review.py` reads the Codex
  GitHub app's summary state and receipts from structured fields only, never their prose. The bot
  passes only when its newest state and newest receipt both name the head with no findings. The
  newest live source (marker or bot) decides, and a block wins a tie. An unparsable marker keeps
  its comment's time. `--require-cross-model` validates the selected evidence, so a bot-selected
  review (which names no model) fails it closed. Each listed bot is judged on its own state and
  receipt, and any bot's block blocks; at a timestamp tie an unreadable artifact outranks a clean
  one. The verdict matrix gains 42 bot cells (313 cells). The mutation harness gains 27 fail-open
  mutants over the adapter and its wiring (75 total, 0 survived). gdd revision 84.

- **History tests as a contract corpus:** the 16 test files for `src/hoa_cli/history` (history,
  session events, mirror usage, redaction, OMP eval telemetry; 10,254 formatted lines) become
  `tests/history/`: 770 lines of code that replay 123 case directories and 93 redaction frames.
  - `corpus/<group>/<case>/` holds `case.json` (CLI steps, expected exit codes, optional `env`,
    `lock`, `delete`, `rename`, `mtime_ns`), an `input/` tree and `expected.json`. SQLite stores
    are SQL seeds built at test time (`<db>.wal.sql` adds uncheckpointed WAL frames); a busy store
    is a real exclusive lock. A golden is a canonical digest: long text and row lists keep their
    size, a hash and an excerpt, and each step carries a hash of the full output. Add a case by
    adding a directory; regenerate goldens only on purpose with `HOA_UPDATE_GOLDEN=1`.
  - `test_invariants.py` checks every case under generated variants: a cursor resumed at up to
    six cut points reports the sessions of one full scan, a re-run rewrites the same files, and
    damaged or empty logs (`.zst` included) end with the case's exit code and no traceback. The
    golden replay also asserts that no secret planted in a case's input reaches any output; a
    planted token is committed as `{gh-token-<c>}` and expanded at replay, so the public tree
    holds no token-shaped string.
  - Over 1,000 seeded mutants the new suite kills 818 (the old one 760, none lost); it catches
    all ten review-fix regressions replayed from recent history (the old suite caught six).
  - `compile_patterns` no longer accepts `None`: its only caller passes a tuple.

- **One Session identity; schema-only tool errors (Goal 0021):** mining span ids, usage records,
  `mirror analyze` task sessions, Mirror profile evidence, and the rubric bridge all name a
  **Session** `{host}:{native_session_id}` (`claude`, `codex`, `omp`, `pi`, `agy`). A **Subagent
  Session** that shares its parent's native id adds `:agent:{agentId}`.
  `hoa_cli.history.session_events.session_key` owns the format.
  - Mining ids drop the project segment (`codex:{project}:{tid}` → `codex:{tid}`); OMP/Pi use the
    header `id` instead of the file path, and an OMP/Pi `parent_session` is the parent's key, not
    a path. GDD `state.json` keeps the Host's native id (it is a resume handle); `mirror analyze`
    joins it on the native part.
  - Tool errors come only from schema fields: `EXIT_ERR_RE` and every text heuristic built on it
    are deleted, so output that merely contains "Exit code 1" is no longer a failure.
  - **Rescan once:** existing span ids, `skeletons.jsonl`/`spans.jsonl`, outcome
    `join_key.session_id` values, and evolve baselines name sessions the old way. The mining
    cursor version is now 3, so an old cursor fails with `unsupported cursor version`; delete it
    and rerun `hoa history extract` (and regenerate any profile used as an evolve baseline).

- **Typed skill scripts, part 2 (annotation debt):** `spin_breaker`, `inventory`, `ghc_search`, and
  gdd's `stage_result`, `repo_identity`, `pr_merge_report`, `gdd_wave2`, `machine_review` and
  `watch-pr-checks`, plus `writing`'s `zh_draft_check`, are fully annotated and leave the
  `ruff.toml` waivers (148 -> 138 files). `stage_result.record` returns a `Recorded` `TypedDict`
  whose `result` is `Literal["valid", "invalid", "missing"]`; `repo_identity` takes
  `str | os.PathLike[str]` paths; evidence and board validators take `object` and narrow it, with
  `nonempty_text` a `TypeGuard[str]`. Behaviour is unchanged. Revisions: `spin-breaker` 13 -> 14,
  `hoa-skill-audit` 3 -> 4, `ghc-search` 13 -> 14, `gdd` 82 -> 83, `writing` 14 -> 15.

- **Codex decoders (Goal 0018):** `hoa_cli.history.codex_log` reads Codex rollouts into **Session
  Events**; `history extract`, `mirror analyze`, and `mirror profile --session` share it. Behaviour
  changes:
  - `rollout-*.jsonl.zst` is read (stdlib `compression.zstd`) by every consumer; older Codex
    history was invisible before.
  - Only the first `session_meta` describes the thread. A subagent rollout's later
    `session_meta` is the inherited parent prefix; the parent is
    `source.subagent.thread_spawn.parent_thread_id`.
  - With paginated history, tool events and user input come from `item_completed` only; a tool
    error is `status: failed`, a non-zero `exit_code`, or an MCP `isError`. The `EXIT_ERR_RE`
    output heuristic is gone; pre-pagination outputs read the exit-code header.
  - The `codex exec --json` stdout parsers in usage and Mirror profile, and the rollout ↔ exec
    reconciliation, are deleted. A stdout capture is reported `unsupported`.
  - `mirror analyze` reports Codex `session_facts`.

- **Typed gdd routes and skill scripts (annotation debt):** the eight gdd route modules, `land-queue`,
  `review-evidence`, `review-receipt`, `gdd-consolidate`'s `batch_audit`, and five `writing` scripts
  are fully annotated and leave both debt lists (`ruff.toml` waivers 164 -> 148 files, `ty` baseline
  694 -> 688). The route contract now names its shapes: `agent_run.Event` (one decoded Host event)
  and the `agent_run.Acc` / `Usage` `TypedDict`s (the run summary a route folds into; `ty` now
  rejects a misspelled or mistyped summary key), `agent_run.add_usage` sums a turn's usage key by
  key, and `agent_run.obj(event, key)` replaces fifteen copies of "the object at this key, or an empty one". Revisions: `gdd` 81 -> 82,
  `gdd-consolidate` 6 -> 7, `writing` 13 -> 14.

- **`skill_config` tests generated, not enumerated (tests):** `.harness/tests/test_skill_config.py`
  checks the layer order (flag -> env -> repo -> user -> default) against a small reference model
  over 6,750 combinations of layer state, key spelling and file format; round-trips seeded random
  sections through TOML, JSON, YAML and YML with comments, CRLF and a BOM; and keeps every rejected
  input in one table. 1,031 -> 737 formatted lines; on all 544 seeded mutants of `skill_config.py`
  it kills 455 where the old file killed 447 (none lost), and reaches 17 more branch arcs.
- **Anchor check fails closed on an unscored anchor (bug found by `ty`):** `hoa mine anchor-check`
  crashed with `TypeError: unsupported operand type(s) for +: 'int' and 'NoneType'` when the judge
  returned an anchor's score head as anything but a finite number, because `composite_score` returns
  `None` there and `_anchor_scores` summed it. Such an anchor is now listed under `failed_anchors`,
  which fails the check.

- **`hoa mirror analyze` usage tests table-driven (tests):** the 2,527-line
  `tests/hoa_cli/test_mirror_usage.py` becomes `test_mirror_usage_codex.py` (Codex rollouts, exec
  streams, SQLite, reconciliation) and `test_mirror_usage.py` (OMP, Pi, Claude, AGY, GDD
  attribution, root overlap), 1,726 formatted lines in all. Log rows come from one set of builders
  in `tests/hoa_cli/mirror_usage_support.py` instead of nested JSON literals. All 104 cases stay;
  the covered arcs are unchanged and no seeded mutant the old file killed survives the new one.

- **`hoa personal` tests split by behavior (tests):** the 3,879-line `tests/hoa_cli/test_personal.py`
  becomes five files under 1000 lines each (catalog/init/update, proposals, third-party graph,
  filesystem safety, recovery) sharing `tests/hoa_cli/personal_support.py`. Nineteen tests whose
  covered arcs and mutant kills are all held by other tests are deleted; every remaining test is
  fully annotated. No arc that only these tests covered is lost.

- **Harness CLI tests table-driven (tests):** `tests/hoa_cli/test_harness_cmd.py` (1,201 lines) becomes
  `test_harness_cmd.py` for `loc-scan` (575) and `test_scan_lockfiles.py` (485), with one fixture
  builder and case tables instead of near-identical functions. Same covered lines and arcs in
  `hoa_cli.harness`, same mutant kill set, fully annotated; both entries leave the size allowlist
  and the annotation debt list.

- **Typed eval runners (annotation debt):** six `evals/` scripts are fully annotated and leave both
  debt lists (`ruff.toml` waivers 174 -> 168 files, `ty` baseline 718 -> 713). The sibling loader
  raises `ImportError` naming the file when Python cannot build a spec for it, where it used to fail
  with an `AttributeError` on `None`. The eval task fixtures under `evals/tasks/fixtures/` stay on
  the debt list: they are material an agent under test reads, so editing them changes the task.

- **Claude Code decoder and Subagent Sessions (Goal 0016):** `hoa_cli.history.claude_log` reads
  Claude Code session records into **Session Events**; `history extract`, `mirror analyze`, and
  `mirror profile --session` read Claude through it. Behaviour changes:
  - Every `<session>/subagents/**/agent-<id>.jsonl` is mined as a **Subagent Session**
    `claude:<project>:<session>:agent:<id>` (the old `journal.jsonl` failure heuristic matched none).
    Its parent is the main session, or the subagent whose tool call has the `.meta.json`
    `toolUseId`; workflow agents belong to the session that started the run. Usage keys
    subagents the same way.
  - A user turn is a `user` record without `isMeta`/`isCompactSummary`, whose `origin` is absent or
    `human`, with text not starting `<` or `[Request interrupted by user`; `queued_command`
    attachments count. Task notifications and compaction summaries no longer count.
  - A `<synthetic>` API-error stub is not a model turn: it no longer leaves a usage-less record
    that made the session's spend unknown.
  - Tool errors are `is_error` only (no `EXIT_ERR_RE`); `isApiErrorMessage` is an assistant error;
    the `<synthetic>` model is not a model.
  - Usage keeps the last record per `message.id`. A `stream-json` stdout capture (`system/init`,
    `result`) is reported `unsupported` and its `result` usage and cost are no longer read; the
    `isSynthetic`/`isReplay` branches are gone.

- **Typed harness modules (annotation debt):** eleven `.harness` modules (and the three vendored
  copies of `worktree-scope.py` / `findings.py`) are fully annotated and leave both debt lists.
  The type checker found a real crash in the findings validator (`findings.py check`): a finding
  without an `id` was reported as missing, then crashed `load` with `KeyError: 'id'` (two such rows)
  or stored under the key `None`. It now reports the missing id and skips the row. Revisions:
  `accept-handoff` 4 -> 5, `gdd` 80 -> 81, `hoa-retro` 3 -> 4.

- **Typed `hoa_cli` modules (annotation debt):** ten `src/hoa_cli` modules are fully annotated and
  leave both debt lists (`ruff.toml` waivers 198 -> 188, `ty` baseline 758 -> 745). Shapes that
  hid behind untyped values now have names: the adoption triple in `personal.evolve_commands`,
  the per-round severity maps in `reflex.sentinel`, and the write status attached to a failed
  Personal write (`personal.mutation.attach_status` / `write_status`, read by the CLI instead of a
  bare `getattr`). No behaviour change.

- **Type checker gate (harness):** `ty` 1.5.0 (dev dependency) checks every Python file git does
  not ignore, in CI through the new `type-check` check, configured under `[tool.ty]` in
  `pyproject.toml` (Python 3.14, all platforms, each skill's `scripts/` folder on the search
  path). The 758 errors it reports today are recorded in `.harness/ty-baseline.json`. A new error
  fails the check, and so does a baseline entry for an error that no longer occurs, so the
  baseline only shrinks. After fixing errors, run
  `uv run --locked python -m ty check --update-baseline`.

- **1000-line cap on code files (harness):** the new `file-size` core check runs `hoa harness loc-scan`
  over the repository and fails on any tracked code file, tests included, over 1000 lines. Current
  offenders are declared in `.harness/file_size_allow.toml` with a reason and a `due` date:
  three GDD runner modules and thirteen test files. A listed file that drops back under the cap
  fails the check until its entry is removed.

- **Type hints required (harness):** Ruff now enforces the `ANN` rules, so every new or edited
  Python function needs parameter and return annotations, and `Any` in a signature needs a
  `# noqa: ANN401` with a reason. The 198 files that predate the rule are listed under
  `[lint.per-file-ignores]` in `ruff.toml`. The new `type-hint-debt` check keeps that list
  honest and shrinking: it runs Ruff's `ANN` rules with no configuration and no `# noqa` over every
  tracked Python file (only `# noqa: ANN401` keeps its effect), so nothing can hide a missing
  annotation, and fails when a file has findings but no entry, an entry names a clean or untracked
  file, or a pull request adds an entry.

- **GDD stops saving Host stdout (Goal 0024):** run directories no longer get `events.ndjson` or
  `events.1.ndjson`; every Host keeps its own session history. Removed: the shared runner's stdout
  copy and its rotation, `GDD_RUN_EVENTS_MAX_BYTES`, the `events_bytes`, `events_bytes_total`,
  `events_truncated`, and `events_dropped_bytes` state fields, and the crash refold. A reader that
  settles a run whose runner died now keeps the counters, `session_id`, and telemetry from the
  last progress tick, marks the counters partial once any event had arrived, and writes an empty `answer.md` (it used to
  rebuild the answer from the saved stream; the Host's session still holds it). Recovery no
  longer needs the route, so an uninstalled route cannot block it. The Orca and Paseo adapters
  stop writing status-change lines; their `tail` prints the run's state from `state.json`.
  Setting `GDD_RUN_EVENTS_MAX_BYTES` now prints a retired warning. Stall detection in the docs polls
  `state.json`'s `last_event_at`. Existing run directories keep their files. `gdd` revision 79 -> 80,
  `verification-probes` 5 -> 6.

- **The Paseo `gdd-observer` reads the live view from `state.json` (Goal 0023):** run counters,
  the open tool, the last event time, the observed model, and the activity list now come from
  `state.json`, which the runner updates on every progress tick. The observer no longer opens
  `events.ndjson`, `events.1.ndjson`, or `events.stats.json`, and ignores the `events_*` state
  fields; its ~400-line stdout fold (`server/events.ts`) and the event-log tailer are deleted. The
  model card shows the one observed model instead of a per-model message list, and the activity
  limit setting now defaults to 20 and reads any larger saved value as 50, the most `state.json`
  holds. Runs that finished before Goal 0022 show counters and the answer but no activity.

- **GDD live run view in `state.json` (Goal 0022):** the shared runner's stdout fold now also writes `current_tool` (the open tool call's name and intent or main argument), `last_event_at`, and `activity` (the last 50 events, each with its kind, time, and a summary of at most 160 characters) into `state.json` on every 2 s progress write and at finalize. `current_tool` is set on routes whose stream reports a tool's start and end (Claude, Codex, DSH, OMP, Pi, Omo); OpenCode and Copilot calls appear in `activity` only. `tail SLUG [N]` now prints these entries from `state.json` and works without `events.ndjson`; it shows at most the last 50 events, and a run started before this change has no `activity` (`tail` reports that). Tool-call summaries now name the tool and its argument instead of the event's text. `events.ndjson` is still written. The runner clears `current_tool` at every finalize, including stale recovery. `gdd` revision 78 -> 79.

- **OMP and Pi decoders (Goal 0019):** `hoa_cli.history.omp_log` reads OMP and Pi session entries
  into **Session Events**, and `history extract`, `mirror analyze`, and `mirror profile --session`
  read both formats through it. Behaviour changes:
  - A user turn is a `user` message whose `attribution` is absent or `"user"` and that is not
    `synthetic`; agent-attributed and synthetic user messages no longer count.
  - A tool error is `toolResult.isError` only; the `EXIT_ERR_RE` text heuristic no longer applies.
  - Usage adds OMP `model_usage` and Pi `usage` / `compaction` / `branch_summary` entries;
    `reasoningTokens` / `reasoning` is reported but already inside output. The `message.id` dedupe
    (a field the schema lacks) is gone: a fork's entries copied from its parent (same entry id and
    timestamp) are skipped in the fork, so the parent counts them once.
  - A session is a subagent only when it sits in `<session>/` beside `<session>.jsonl`; a
    `parentSession` header alone marks a fork, not a subagent.
  - A `message_end` stdout capture is reported `unsupported: <format> stdout capture is not a session
    log` and not counted.
  - Mirror profile ends a tool-retry run at a branch switch in the `parentId` tree, not at every
    `parentId` that differs from the previous entry; usage-journal entries no longer split runs.
    Profiles report user turns, tool calls, and tool errors for OMP and Pi sessions.

- **Session Event seam, Antigravity first (Goal 0015):** a new decoder
  (`hoa_cli.history.agy_log`) reads each Antigravity transcript record into **Session Events**
  (`hoa_cli.history.session_events`), and `history extract`, `history show --format readable`,
  `mirror analyze`, and `mirror profile --session` all read Antigravity through it. Behaviour
  changes:
  - Only `brain/<id>/.system_generated/logs/transcript_full.jsonl` is read. Usage no longer counts
    `transcript.jsonl`, the chunk copies, or `history.jsonl` (one session used to count four or five
    times), and mining no longer reads the truncated `transcript.jsonl`.
  - Usage reads the top-level `input_tokens` / `cache_read_tokens` / `output_tokens` integers on
    `PLANNER_RESPONSE` (it used to look for a nested `usage` dict and found none), with cache
    added to input. The usage session id is the conversation id.
  - Step status follows the upstream enum: `ERROR` is a failure; `CANCELED`, `INTERRUPTED`, and
    `HALTED` are interruptions. `FAILED`, `ABORTED`, `CANCELLED`, `exit_code`, `error`, and the
    `EXIT_ERR_RE` text heuristic no longer mark Antigravity errors.
  - Tool results pair with calls by record order through one shared aggregation (`ToolPairs`).
  - `mirror profile --session` accepts an Antigravity transcript and reports user turns, tool calls,
    tool errors, tokens, and tool-retry signals. Skeletons and usage sources gain `tool_calls`,
    `session_facts`, and `unsupported: antigravity lacks subagent link`.

- **Python 3.14 floor:** `requires-python`, every PEP 723 header, Ruff's `target-version`, and every
  CI job move from 3.13 to 3.14, so Codex's compressed `.jsonl.zst` rollouts can be read with stdlib
  `compression.zstd`. `check_pep723_imports` now fails a PEP 723 header whose `requires-python`
  floor is below the project's. Ruff's 3.14 target rewrites `except (A, B):` as `except A, B:`.
  Revisions: `accept-handoff` 3 -> 4, `inference-latency` 5 -> 6, `secret-leak-audit` 3 -> 4,
  `upstream-tree-carry` 4 -> 5, `verification-probes` 4 -> 5, `gdd` 77 -> 78, `gdd-consolidate`
  5 -> 6, `agent-contract` 3 -> 4, `spin-breaker` 12 -> 13, `ghc-search` 12 -> 13, `writing`
  12 -> 13, `hoa-retro` 2 -> 3, `hoa-skill-audit` 2 -> 3, `hoa-skill-curate` 13 -> 14.

## 2026-12-28

- **One home/XDG resolver:** `skill_config` now owns the home and XDG directory rules, and `workspace_paths` and `hoa mirror` read them from it. `skills.toml` and `decision.toml` are now found the same way `workspace.toml` already was: a blank `XDG_CONFIG_HOME` or `HOME` counts as unset, surrounding spaces are ignored, and a leading `~` in `XDG_CONFIG_HOME` expands to the home directory instead of a literal `~` directory. `gdd` revision 76 -> 77, `inference-latency` 4 -> 5, `spin-breaker` 11 -> 12 (vendored `skill_config.py` / `workspace_paths.py`).

- **Catalog rules in one module (harness):** `.harness/lib/catalog.py` now owns the catalog note
  rule, the retired-skill registry reader, the strict external-skills manifest reader, and the
  sibling dependency graph. `check_frontmatter` reports an invalid `retired_skills.toml` or
  `external-skills.yaml` (bad TOML or YAML, duplicate keys, a retired name that is still a skill,
  an entry without a replacement and reason) as a finding where it used to crash or pass, and
  rejects a `name` padded with spaces. The trigger-eval gate rejects a manifest with duplicate
  keys. For a skill without `metadata.summary`, `llms.txt` now uses the same first sentence as
  `index.md` (keeping its final punctuation and any `;`); every current skill sets `summary`, so
  no generated file changes.

- **Rubric answers and strict JSON (#329):** scored rubric rows are read only from each answer's
  `value`. `hoa mine` `filter-spans`, `select-survivors`, `residuals`, `disagreements`, `contrast`,
  `digest`, and `bridge-retro` exit 2 on an answer without `value` and name `path:line` and the
  legacy key found; re-run `hoa mine judge` to regenerate older scored files. `hoa mine judge`
  writes `value` for choice and score answers. Strict JSON readers also reject numbers that
  overflow to a non-finite float, such as `1e999`; `hoa hillclimb` strict reads and `hoa personal`
  proposal files now reject NaN and Infinity as well. The `hoa decide` privacy preflight exits 2
  on JSON-looking record text containing `1e999` instead of skipping the `local_only` check.
  `hoa history enrich` rejects hard-linked and symlinked output aliases.

- **Review gate follow-up:** `hoa mirror profile` triage and `hoa decide export-outcomes`
  recommendations now key on blocking review findings (`has_blocking_findings`), matching the merge
  gate threshold: P2/P3 findings are advisory and do not request owner reconciliation. Legacy
  receipts without `has_blocking_findings` keep findings blocking in `mirror` and stay review-flagged
  in outcome export. Outcome review facts now include `has_blocking_findings`, so previously exported
  review records receive new identifiers once.

## 2026-12-27

- **Pre-merge review gate (owner policy):** independent exact-head review evidence now blocks merge
  only on unresolved P0/P1 findings; P2 findings are non-blocking (fix only when cheap and in scope,
  otherwise record a PR comment or follow-up issue and resolve the thread with that disposition).
  The re-review loop caps at 5 rounds before asking the owner. `review-evidence.py` and
  `land-queue.py` require an explicit `--blocking-findings true|false` verdict alongside
  `--findings`, `pr-merge-check.py` checks `has_blocking_findings: false`, and the FROZEN gate counts
  only open P0/P1 findings; queued land-queue entries created before this change lack
  `blocking_findings` and must be re-enqueued; `gdd` revision 75 -> 76.

- `hoa mirror analyze` / `hoa mirror compare`: retire the unsourced Cursor usage source (Goal 0020).
  `--cursor-root` is now an unknown argument and a cohort `cursor/` directory is no longer parsed;
  the report names it in an `unsupported_source` warning instead. Support can return once Cursor
  has a sourced on-disk usage format.

## 2026-12-21

- `hoa mirror analyze` / `hoa mirror compare`: add a passive, local read-only cost–quality Mirror
  over existing OMP/Pi, Claude Code, Codex (rollout + SQLite), Cursor, Agy, GDD ledger/run state,
  and verified-outcome records. It normalizes canonical token buckets without double-counting cache/
  reasoning subsets or cumulative snapshots, attributes roles/stages/retries/review/rework, prices
  via a pinned local rate table (`priced` / `estimated` / `unknown`, missing data stays `null`),
  computes matched-cohort marginal tokens/spend per additional verified outcome, distributions with
  sample size and uncertainty warnings, a Pareto frontier, selectable preference/budget profiles,
  and schema-valid `hoa.proposal.v1` reflection proposals (`weakens_gate: false`). Adds JSON/text/
  self-contained HTML bundle output under the configured `artifacts_dir` with measured idle/analysis
  overhead reporting; synthetic fixtures carry visible labels and refuse causal/savings claims.
- **Default-lean personal skill base & user-owned composer (Goal 0001):**
  - Hid 38 non-base HOA skills with `disable-model-invocation: true` + `agents/openai.yaml`
    (`allow_implicit_invocation: false`); the default model-visible base is 5 entry skills
    (`define-goal`, `gdd`, `hoa-skill-create`, `spec-convergence`, `verification-probes`),
    reducing visible description characters from 10,013 to 1,278. Regenerated indexes (now with a
    Visibility column), plugin manifests, `llms.txt`, and READMEs.
  - Added `hoa personal init|discover|update|rollback|check|route|propose|validate|apply` under
    `src/hoa_cli/personal/`: flat-sibling owned entry-skill composition, ownership block markers
    and content hashes, idempotent preview/apply updates with `--adopt`, byte-identical rollback
    snapshots, graph/closure/visibility/host-policy checks, composed routing, and fail-closed
    `hoa.proposal.v1` validation/adoption with recurrence metadata.
  - Trimmed `evals/trigger-cases.json` to 22 cases covering the 5 visible base skills, visible
    external skills, and `none` (hidden HOA skills as distractors only), removed the stale
    56-case `evals/baseline.json` pending a live `--record`, and added the Goal 0001 plan and
    evidence record.

## 2026-12-20

- **Breaking — 5-category reorganization, `gdd-route-*` consolidation, and 19 skill renames (51 → 43 skills):**
  - Added dedicated `skills/gdd/` category (`define-goal`, `gdd`, `gdd-consolidate`) and generated the `hoa-gdd` opt-in pack in `.claude-plugin/marketplace.json` and `package.json`.
  - Folded all 8 standalone `gdd-route-{cc,codex,copilot,dsh,omo,omp,opencode,pi}` packages into `skills/gdd/gdd/` (`scripts/routes/<agent>.py`, `references/routes/<agent>.md`, `scripts/omp-run.sh`, and route tests/fixtures) so installing `gdd` alone supports all 8 CLIs out of the box while retaining optional custom sibling `gdd-route-*/scripts/route.py` overrides via `GDD_SKILLS_ROOT`.
  - Shortened 19 verbose skill names to concise kebab-case identifiers (`accept-handoff`, `agent-contract`, `bench-evidence`, `claim-boundary`, `exact-deliverable`, `git-auto-sync`, `harness-parity`, `hoa-mine`, `hoa-reckon`, `hoa-retro`, `hoa-skill-audit`, `inference-latency`, `merge-research`, `release-verify`, `reverse-align`, `revise-candidate`, `site-media`, `sourced-analysis`, `web-perf-audit`), registered all 27 retired/folded names in `.harness/retired_skills.toml`, and updated chained replacements so none point at retired skills.
  - Sharpened visible skill descriptions across HOA and co-installed external packs (`mattpocock/skills`, `ce-*`, `pstack`) within the 12,000-byte Turn-1 listing budget (10,568 bytes across 36 visible skills) and recorded a live 56/56 `evals/baseline.json`.

## 2026-12-16

- **External references & automated external skill dependencies:** migrated all 27
  `ref/` git submodules out of `wxxb789/hoa` into the standalone manifest-driven
  [`wxxb789/awesome-skills`](https://github.com/wxxb789/awesome-skills) repository
  (removing `.gitmodules`, `ref/`, and `ref-sync.yml`). Reorganized
  `catalog/external-skills.yaml` without local submodule fields, added
  `hoa deps list|status|install` backed by vendored package data
  (`src/hoa_cli/data/external-skills.yaml`), updated
  `.harness/checks/check_external_skills.py` to check upstream drift via GitHub API
  (or an optional local `--awesome-skills-dir`), and added the scheduled
  `.github/workflows/external-skills-drift.yml` check.

- **Breaking — unified HOA configuration & state layout (zero legacy shims):**
  consolidate all user skill configuration under `${XDG_CONFIG_HOME:-~/.config}/hoa/`
  in one sectioned `skills.toml` (also supporting `.json`, `.yaml`, `.yml`, plus
  `workspace.{toml,json,yaml,yml}` and `decision.{toml,json,yaml,yml}`) instead of
  per-skill `~/.config/<skill>/config.yaml`; duplicate formats for the same stem in
  one directory fail fast with `ConfigError`. Move repository hygiene allowlists
  from `<repo>/.hoa-hygiene-allow` to `<repo>/.hoa/hygiene-allow` and add optional
  `<repo>/.hoa/skills.{toml,json,yaml,yml}` overrides for safe non-executable
  project settings (rejecting operator-only gate, launcher, external-command,
  state/path, endpoint, and credential keys with `ConfigError`). Move default GDD
  runtime state paths from `~/.local/state/gdd/` (and `~/gdd/`) to
  `${XDG_STATE_HOME:-~/.local/state}/hoa/gdd/`.

## 2026-12-08

- `hoa history enrich`: add external outcome enrichment (`--spans`,
  `--outcomes`, `--out`, optional `--skeletons` / `--skeletons-out`, and
  `--redact-regex`) joining platform-agnostic PR review, CI, and orchestration
  verdicts by multi-field AND `join_key` (`session_id`, `branch`, `pr`,
  `commit`, `task_id`, `repo`, `project`) onto each matched session's final
  settlement span with redacted `[EXTERNAL_OUTCOME]` blocks, structured
  `external_outcomes` metadata, and negative-outcome `has_pivot` promotion.
  `hoa-practice-mine` (rev 10 -> 11) adds the end-to-end Model-Specific
  Delegation Audit reference (`references/delegation-audit.md`).
- `hoa decide`: add concurrent batch JSONL mode (`--input-jsonl`,
  `--output-jsonl`, `--cache-dir`, `--concurrency`, `--text-field`,
  `--id-field`, optional `--max-chars` with no default truncation) backed by
  `decisions.client.evaluate_batch`, preserving pass-through metadata and
  emitting `calibration_profile` summary diagnostics. `rubric-judge`
  (rev 6 -> 7) documents batch JSONL scoring.
- `hoa mine contrast`: add offline focal-vs-control relative-risk contrast over
  two scored JSONL cohorts with explicit, manifest-derived, or unique-session
  denominator normalization, per-100-session and optional per-1k-turn rates,
  relative risk with 95% log-RR confidence intervals (handling zero-control
  buckets cleanly), `enrichment_class` triage, and JSON/Markdown output.
  `hoa-practice-mine` (rev 9 -> 10) documents cohort contrast.
- `hoa history extract`: add repeatable `--strip-prefix-regex` for user prompt
  wrapper stripping, `brief_excerpt` extraction with `--attach-brief` and
  `--brief-chars` (default `2400`), silent-failure pivots (`settlement` on the
  final assistant turn and `long_read_streak` via `--long-read-streak`, default
  `25`), and a JSON v2 line-offset incremental cursor (`--cursor-file *.json`)
  that extracts resumed JSONL appends from `lines + 1`, reuses cached briefs,
  resets on truncation/rotation, and preserves plain-timestamp cursor
  compatibility. `hoa-practice-mine` (rev 8 -> 9) documents these options.
- `hoa history extract`: add a native Pi adapter (`--pi-root`, shared JSONL
  parser), recursive OMP subagent discovery (nested `<session-dir>/*.jsonl`,
  `changes.jsonl` excluded, `is_subagent` and `parent_session` retained),
  structured `models` / `providers` / `stop_anomalies` metadata on skeletons and
  spans with abnormal assistant stops marked as pivots, and `--model-regex` /
  `--provider-regex` session filters. `hoa-practice-mine` (rev 7 -> 8) documents
  the Pi adapter and the new filters.
- Evaluations: `run_necessity_eval.py` and `setup_pi_wsl.py` take the Pi provider
  and model from `--pi-provider` / `--model` or `HOA_EVAL_PI_PROVIDER` /
  `HOA_EVAL_PI_MODEL`, inferring the provider from `<provider>/<model>`; the
  hard-coded provider, model, and localhost baseline endpoint are gone from the
  public surface.
- README: add a 60-second quick start; `docs/gdd.md` documents local-first
  headless delivery, the opt-in native Orca adapter and its `HOA_ORCA_*`
  settings, and route selection across Claude Code, Codex, Copilot, DeepSeek
  Harness, Omo, OpenCode, OMP, and Pi.
- `hoa` decisions: add native Google Gemini Decisions (`gemini-decisions`,
  `POST /v1beta/decisions`, `x-goog-api-key`) and TypeSafe System One
  (`systemone`, `POST /v1/systemone`, Bearer) wire protocols with the shared
  `noul`/`choice`/`score` question and answer-map normalization, keep OpenAI
  `decisions` and explicit `chat-completions`, and surface Gemini HTTP 400
  safety blocks as per-question refusals.
- `hoa` configuration: add `provider` shortcuts (`openai`, `gemini`, `typesafe`)
  that fill base URL, API, model, and the vendor credential variable while every
  explicit flag, environment value, or config value still wins; provider defaults
  outrank stale shared defaults but not skill-scoped values; require an API
  key for non-loopback endpoints instead of sending `dummy`, keep loopback
  gateways unauthenticated, read a vendor credential variable only when the base
  URL is the provider default, and never reuse a shared `HOA_DECISION_API_KEY`
  across providers.
- `hoa decide --check`: print endpoint provenance (`provider`, `base_url`,
  `model`, `api`, auth source without the secret) and optionally run a
  one-predicate live probe with measured latency (`--probe`; offline is the
  default, `--dry-run` explicit).
- Clean cutover to the `HOA_` environment convention: `HOA_RUBRIC_JUDGE_*`,
  `HOA_RUBRIC_TUNE_*`, `HOA_PRACTICE_MINE_*`, `HOA_EVALS_*`, and shared
  `HOA_DECISION_*` plus `$XDG_CONFIG_HOME/hoa/decision.yaml`. Remove the
  `GHC_DECISIONS_*`, `RUBRIC_HILLCLIMB_*`, and `SESSION_HISTORY_MINING_*`
  fallbacks and the unprefixed `RUBRIC_JUDGE_*` / `RUBRIC_TUNE_*` / `EVALS_*`
  names. `hoa-practice-mine` keeps its strict isolation (no shared decision
  fallback) while accepting provider shortcuts.
- `rubric-judge` (rev 5 -> 6), `rubric-tune` (rev 3 -> 4), `hoa-practice-mine`
  (rev 6 -> 7): document the native backends, provider shortcuts, `--check`,
  credential requirement, and the `HOA_` lookup order.

## 2026-12-02

- `gdd` (rev 39 -> 40) & `gdd-route-cc` (rev 1 -> 2): absorb observed model receipt tracking into `agent_run.py` / `gdd-route-cc` (`observed_provider`, `observed_model`, `observed_api`, `model_observed: true` in `state.json`), add `--exclude-model` reviewer-independence enforcement to `review-receipt.py` and `review-evidence.py`, and add a portable stdlib serial landing queue (`scripts/land-queue.py`) with catch-up own-diff verification, starvation hold, and bounded `BLOCKED` escalation.
- `gdd` (rev 38 -> 39) & `gdd-route-pi` (rev 6 -> 7): codify field-mined multi-project dispatch, review, and failure-mode guardrails (pre-dispatch path walk & live probe, `GDD_GOAL_GLOB` vs `--findings FIX` contract resolution, effective route verification, write-capable worker git env isolation, draft freeze & consumer-producer alignment during review, pipe-hang / unchecked-exit / `BLOCKED` retry-reset traps, live census over inbox-only checks, and flake-misattribution / brief-item acceptance checks).

## 2026-11-27

- Rename and align the rubric and practice-mining skill families: `ghc-decisions` -> `rubric-judge`, `rubric-hillclimb` -> `rubric-tune`, and `session-history-mining` -> `hoa-practice-mine` (moved to `skills/skill-authoring/` alongside `hoa-practice-retro`). Legacy env-var prefixes remain supported as fallbacks.
- Upgrade `hoa history` and `hoa mine`: stream `skeletons.jsonl`/`spans.jsonl` during extraction, add `--include-memories` (redacted Claude project memories + scope-filtered Codex `memories_1.sqlite`), `--cursor-file` incremental watermarks, `--min-lines` probe pre-filtering, default content-hash deduplication of branched spans (`--no-dedup-spans`), `--format readable` on `hoa history show`, parameterized/strict L0 pruning (`--strict`, `--min-anomaly`, `--min-durability`, `--min-correction`, `--max-clean`), `project`/`runtime` metadata on residual pools, and `hoa mine baseline` for automatic `l3-novelty` rule baseline assembly.
- `hoa-practice-retro` (rev 4 -> 5): chain optionally to sibling `../hoa-practice-mine/SKILL.md` when a decision-model endpoint is configured.

## 2026-11-26

- gdd, gdd-route-pi, delegated-work-acceptance: add field-mined guardrails for evidence validity (trust-boundary hashes vs. self-satisfying ritual, parser over regex, tree-derived audit lists, excluding receipt dirs from subject digests), parallel worktree hygiene (private build targets, no `git stash`, event-growth stall checks, absolute paths for nested/isolated subagents), and review/fix convergence (call-chain scoping, error-path matrices, class-level fixes, vacuity sweeps, prior disposition tables, large-diff stream stall bounds).

## 2026-11-25

- gdd (#173): add a scope-sealed `gdd.py commit` command with per-path purposes, gates and exact-OID push; guard stage dispatch against pending changes relative to the baseline and serialize ledger appends.
- delegated-work-acceptance: `worktree-scope.py` `diff`, `seal` and `verify` now pass `--no-renames` (and `--no-replace-objects`) like the index seal, so a committed rename or merge-delete no longer reports a false `SCOPE_DRIFT removed <source>`.

## 2026-11-23

- hoa-skill-create: absorb more of nuwa-skill v2. New `references/distilled-package.md` (package layout with research notes and holdout kept out of the install, card and index fields, third-person runtime rules with first person as an opt-in for public or deceased subjects, a pre-delivery integrity check); `distill-material.md` gains collection tracks, increment and holdout tightening, and refresh or re-distill; `evaluate.md` gains distilled-skill scoring and a symptom-to-layer repair map.
- evidence-boundary-discipline: three more absence rows (not queried, preview only, missing from a newer export). evidence-backed-analytical-writing: report conflicting authoritative figures side by side, and reconcile driver contributions to the total change (knowledge-work-plugins).
- Absorb three more ref patterns: colleague-skill's work-playbook variant (hoa-skill-create `distill-material.md`), yao-open-prompts' caller-literal protection list (`evolve.md`), and knowledge-work-plugins' comparison traps (evidence-backed-analytical-writing step 3).
- Stop `npx skills add` from cloning `ref/`: the skills CLI runs `git submodule update --init --recursive --depth 1` after every clone, so every submodule now sets `update = none`; check one out with `git submodule update --init --checkout --depth 1 ref/<name>`.
- Replace the daily Dependabot submodule PRs and their auto-merge workflow with `ref-sync.yml`, which pushes upstream-head pointers straight to `main` through a ruleset-bypassing deploy key.
- Absorb and remove twelve `ref/` submodules (38 → 26): humanizer, Humanizer-zh, say-it-human and shuorenhua become writing's `references/ai-tells.md` plus four tech-doc rules in `tutorial.md`; i-have-adhd becomes `prompts/adhd-operator-standing-rules.md`; nuwa-skill and caveman's eval design become hoa-skill-create's `references/distill-material.md` and two `evaluate.md` paragraphs; dexter's falsifier rule joins evidence-backed-analytical-writing; yao-open-prompts, colleague-skill, zhengxi-views, knowledge-work-plugins and baoyu-design drop to link-only rows. Add the missing rows for pstack and academic-research-skills.

## 2026-11-22

- Install the Windows no-window guard from a root `conftest.py`, so the whole test suite and its Python children run guarded without setting `PYTHONPATH`.
- delegated-work-acceptance: size the independent review to the change; new gate or policy logic gets a reviewer who asks which guard can be deleted with the suite still green.

## 2026-11-21

- Move all 45 curated skills into five source-only category directories (`skills/<category>/<name>/`); installs and names stay flat, the frontmatter gate owns the layout, the link gate enforces same-category `../` references, and `check-revisions` recognizes an exact package move.
- Gate `scripts/`, `evals/`, and `skills/` with pinned Ruff (`uvx ruff@0.17.5`) on correctness and cleanup rules, and fix all 20 baseline findings.
- Stop `gdd.py stage --wait` advising a raw launcher resume: a terminal non-`done` outcome records the
  attempt, points at operator reconciliation (phase 7) and a new capped `gdd.py stage` dispatch, prints
  no launcher command, `--resume` or session id on any path, and names the delegated ce-work no-resume
  rule for `implement`; attribute the LIVE `last_run:` line by exact goal lineage, cwd and start instant,
  with explicit `none`/`unknown` lines, instead of name substring and state mtime.

- Run the Python suite in parallel and reduce repeated interpreter and Git startup in GDD and necessity eval tests.
- gdd-route-pi: paste a spec pre-review's replacement text into the brief verbatim, test every prose
  invariant on each output path, and check new files' line endings on Windows.
- Bind `worktree-scope.py` to the shipped commit: `seal --index` stores the staged index as a
  separate `commit_seal` of per-path Git mode and full OID without touching the legacy `diff`/`seal`
  receipts, `verify --commit <rev>` checks one resolved commit and every path its history touches
  with no disk reads, and gdd phase 5 verifies and pushes that exact SHA instead of enumerating
  committed history by hand.

- Land the `unfettered-skills/` landing-zone checker (`scripts/check_unfettered.py`): the path-isolation write rule, the snapshot sensitive scan, candidate shape and name-collision checks, a CI event-mode step before the static gates, and its CLI tests. Apply the independent review: every diagnostic renders paths through one byte-aware redactor so no matched value or part of one is echoed, IP and e-mail candidates are validated whole, tree entries make empty candidate and curated directories visible while gitlinks stay opaque, a candidate-free snapshot no longer reads the retirement registry, and the writer preflight checks the committed candidate against its publication base.
- Document the two-tier landing-zone policy: AGENTS.md scopes portability, composition, naming and retirement to the curated `skills/` catalog, names `SKILL.md` as required with README and support paths allowed, and states the discovery limit including recursive fallback; `prompts/hermes-skill-naming.md` has the writer commit the candidate first, check it with `check_unfettered.py --base` against the publication base, and notes that CI is post-push and net-change only; `hoa-skill-port` gains the landing-zone promotion procedure.
- Consolidate duplicate merge-gate and routing baseline tests, and reuse isolated Git fixture setup.
- gdd-route-pi: pair DeepSeek with an independent reviewer for multi-brief features, review the spec's
  failure modes before the first brief, and name where overflow goes under a size cap.
- Delegate gdd's fresh `implement` stage to a runtime-offered `ce-work mode:return-to-caller` only
  when it takes an explicit plan path or bounded statement, can carry the verbatim gate and working
  directory as separate caller context, and will run natively or on an operator-authorized route;
  decide eligibility before invoking, never install, and never fall back after the call. Unit commits
  and a mid-loop simplification are accepted; the stage must show the recorded goal branch, descent
  from the recorded base, in-scope paths across every commit plus the uncommitted inventory, a
  complete summary with a recovery pointer, and the exact gate run, else stop and keep state.
- Apply the delegation review's operator procedure: audit every changed path commit by commit over
  the recorded base and verify the seal on the clean shipping commit; reconcile a failed or
  interrupted run as one ledger row naming the archived result, outer handle, run/summary pointer,
  recorded base and observed HEAD, with both layers and partial writes inspected before recovery —
  no auto-resume, force-dispatch, fallback or phase advance, and any authorized new dispatch still
  counts against the cap. Phase 5 seals and verifies the whole branch, so `ce-work`'s commits are
  covered like every other path.
- Add a per-goal gdd run plan: `setup` merges `GDD_RUN_PLAN_DEFAULTS` under the goal's plan once, `stage`
  resolves flag > plan role > environment (max time also checks `budgets.max_time`) and enforces round and
  token caps, and `status` prints the plan with per-role usage. Token use is summed only from a dispatched run's
  launcher `state.json` in a recognized terminal state, looked up by the exact
  `<repo>-<goal>-<stage>-a<n>-<6 hex>` name the dispatch row records, so detached, failed and stale attempts
  count while running, missing, unknown-state, malformed and all-zero-usage attempts stay `unknown`; completion
  notes label the route as executed and model/thinking as `req:<value>` unless the launcher state marks them
  observed.
  With no plan, ledger notes and `status` bytes stay origin/main's, and the batch-shim check runs on the final
  argument vector before spawn, deliberately refusing an unsafe legacy shim launch.
  The dsh route accepts neither `model` nor `thinking`; opencode takes `thinking` only with `model`.
- Reuse the runtime's read-only `ce-code-review mode:agent` in gdd's fresh review stage when the
  runtime offers it: gdd's exact base/head, local-only, a complete receipt with a matching range or
  gdd's own report-only fallback, findings mapped into the existing review result. The receipt does
  not replace the head-bound machine-review marker at merge.
- Make the gdd `implement` and `fix` stage prompts proof-first: reuse the accepted plan by path,
  observe the expected failure or baseline before changing behaviour, record the green command, exit
  code and clause it proves in the existing report, and hand gates as one runnable command.
- Make the gdd simplify/apply pass conditional: skip it for a documentation-only, mechanical, or
  sub-threshold diff and record the skip and its reason in the ledger; a contract or profile may set
  the threshold or require the pass, and correctness review still runs.
- Reuse PR drafting without `ce-commit-push-pr`'s publishing tail: gdd may take a description-only,
  print-only draft built from the sealed diff plus its verified clause, evidence and limits, with
  `pr-body.md` as the fallback. Branch, remote and PR probes run fresh, one argv call each, and a
  probe error means unknown, never "no PR"; commits stay explicit-path, the seal is verified
  before push, and gdd owns publication and its own CI watcher.
- Hide console windows on Windows for git and agent subprocesses in delegated-work-acceptance,
  agent-operating-contract-evolution and hoa-practice-retro.
- Add brief-shaping guidance for bounded DeepSeek jobs to `gdd-route-pi`.
- Record the first sandboxed Pi natural-mode screen in `evals/results/2026-11-21-pi-sandbox-natural.md`.
- Record the offending path (`contamination_paths`) for catalog and host-skill reads in necessity trial traces.
- Add confirmed notes on directing DeepSeek workers to `gdd-route-pi`: time budget, filesystem isolation, runnable gate.
- Add the `no-mistakes` arm to the [B8 orchestration case study](evals/results/2026-11-20-b8-orchestration.md):
  passing fix, review stage never ran (provider 403).
- Add a [manual skill description distinctiveness measurement](evals/README.md#measure-description-distinctiveness)
  with offline BM25 and TF-IDF, optional LLM routing, and the development and public regression sets.
- Shorten the Hermes operational verification, context loading, Kanban and
  updater skills while keeping evidence checks and pinning upstream mechanics.
- Make the tmux watcher verify pane identity, harness state, composer readback
  and both send results; test it against an isolated stub.
- Make scheduled Git sync fail visibly and verify branch, operation state and
  publication scope before reporting success.
- Add hidden Omo and GitHub Copilot CLI routes (1) with JSON event folding
  and session resume; gdd (18) launches both without Windows batch shims.
- Require explicit scope for durable agent-contract edits and verify coverage and behavior.
- Verify harness settings per installed version and profile; keep mutable keys in a dated reference.
- Focus harness engineering on live obligations, I/O boundaries, and fail-closed acceptance.
- Keep OMP's default route and recovery checks while deferring shared transport details to GDD.
- Focus the .NET workflow on repository gates, locked NuGet restore, and Roslyn references.
- Shorten `evidence-backed-analytical-writing` around an evidence map and share the dated-source
  audit with `evidence-boundary-discipline`; move logistics and report recipes to references.
- Keep publisher-specific guidance in `writing` channel references and treat style measurements
  as diagnostics rather than universal quotas.
- Make `review-revision-candidates` verify both the approved edit scope and the patch against its
  pinned base without modifying the rejected candidate.
- Separate provenance, drift, activity, and authorized retirement in `hoa-skill-curate`.
- Keep `hoa-skill-port` focused on portability and destination validation; require separate
  authority for a live runtime swap or publication.
- Retire `discord-rich-message` and `structural-validity-gates` without replacements.
- Fold `cross-agent-repair-routing` into `delegated-work-acceptance` and
  `project-phase-closeout` into `report-claim-audit`.
- Replace `ai-coding-agent-delegation` with lightweight delegation in `gdd`:
  isolated CLI handoffs stop at independent acceptance, without a stage ledger or merge.
- Harden the gdd CE integration per the independent review: require a clean checkout at the
  dispatched head, a no-peer-capable invocation before the diff is sent, a settled receipt whose
  scope evidence matches, and both dual-axis verdicts.
- Gate the settled tree in Phase 2 and the shipping commit in Phase 5 with per-finding before/after
  evidence; count the whole verified increment, including removals and executable tests, for the
  simplify threshold; record the simplify skip with base, head and next action; re-prove freshness
  before measuring and after probes; require print-only drafting from the sealed input; and
  paraphrase the CE-derived simplify and probe passages with public attribution.

## 2026-11-20

- Keep Pi necessity trial homes, agent profiles, and session paths inside each trial,
  with natural skill discovery limited to the isolated installation.
- See [2026-11-21](#2026-11-21) for the Omo and GitHub Copilot follow-up to the GDD route split below.
- Rewrite all 37 model-visible skill descriptions for clearer routing; see the
  [held-out measurement](evals/results/2026-11-20-description-distinctiveness.md).
- Keep recommendations based on recent work in `hoa-skill-curate` only; keep `hoa-skill-set-audit` report-only.
- Hide `gdd-route-dsh` from model routing, leaving OMP as the only model-visible GDD route.
- Remove the `ghc-search` proxy health-check example; the script reports unreachable endpoints.
- Record the B8 orchestration case study (native Paseo against gdd on one real goal) in
  `evals/results/2026-11-20-b8-orchestration.md`.
- Give Pi necessity trials a 3000-second default timeout, ten times the other runtimes, for DeepSeek's long thinking.
- Default necessity screening to Pi with Tencent LiteLLM DeepSeek V4.1 Flash Fast and max thinking.
  Reuse the gdd Pi route with isolated provider config, tool-trace load checks, and cache usage reporting.
- Reduce `hoa-repo-reckoning` to an explicit-only, read-only prompt shortcut after two behavioral
  acceptance losses. Remove its panel and fallback tasks; `hoa-practice-retro` reads only its own
  ledgers. See [the measurement](evals/results/2026-11-20-ws4-reckoning.md).
- Point gdd installs at a `gdd-route-*` row in the generated install guide: the `gdd` row alone has no route.
- Record the first necessity screening of 17 subjects (haiku, forced, N=3) with schema 3 reruns of the eight
  task sets the old contamination rule invalidated; summary in `evals/results/2026-11-20-screen/README.md`.
- Record the necessity follow-up: a Codex `gpt-6.2-sol` re-check (all arms at ceiling) and a natural-trigger run in
  which three of four forced-mode winners were never selected; summary in `evals/results/2026-11-20-followup.md`.
- Keep necessity eval controls valid when they only search for skills or fail to load one.
  Record probe counts and classify successful loads or external skill reads without storing paths.
- Make both READMEs installation-first hubs for the repository's independent parts. Move architecture,
  contribution, GDD transport, and library details into paired English and Simplified Chinese guides.
- Add necessity tasks for 17 subjects in two sets: set A (first authoring pass) and a harder set B under
  `evals/tasks/set-b/`, authored without access to any results and frozen before any model run (tree `34c1f567635a`).
- Fix necessity eval contamination checks to exempt fixture paths, recover JSON answers from
  wrapped replies, and stop scheduling trials at an optional cumulative token cap.
- Update GDD Observer to the Paseo 0.16.1 SDK and keep its React dependencies aligned with the host.
- Compare no skill, frozen terse guidance, and a full skill in the necessity runner. Add forced
  and natural activation modes, isolated Codex trials, and threshold-based verdicts.
- Update GDD Observer to the Paseo 0.16 SDK and matching React runtime dependencies while retaining
  bounded RPC polling and Node.js 20.19.4 support.
- Group daily reference submodule updates in Dependabot and auto-merge them after required CI checks pass.
- gdd (16) discovers installed headless routes at runtime. Upgrading users must add their selected
  route explicitly, in the same host and scope as gdd. Set `GDD_SKILLS_ROOT` when a resolved runner
  path cannot see the host's routes. New runs snapshot their route so uninstall does not lose output.
- gdd-route-omp and gdd-route-dsh (5) now ship their own runner definitions and route tests.
- Add hidden gdd routes (1) for Codex, Claude Code (`gdd-route-cc`), Pi, and OpenCode. Codex launches without
  sandbox or approvals and disables optional integrations by default, while keeping user config.

## 2026-11-19

- Restore Dependabot checkouts and group weekly Actions and GDD Observer dependency updates.
- GDD Observer moves to vitest 4 with a regenerated lockfile whose every entry carries sha512 integrity;
  the corporate-feed gate now also rejects `sha1-` integrity in tracked `package-lock.json` files.
- Add confusable trigger cases for evidence and verification, and distinguish unresolved spec
  decisions from writing numbered outcome goals.
- Route direct verification, research consolidation, candidate revision, and delegated acceptance
  requests to entries. Reject visible mechanisms with no reference from another skill.
- Add isolated Claude Code necessity evaluations with repeatable outcome rubrics and record the
  first paired trial and quick, single-context WS4 fallback pilot.
- Redact host paths and credentials from necessity-eval results, and replace the pilot artifacts
  with runs that identify the exact runner commit.
- Target Hermes for `hermes-ops-claim-verification` and regenerate both catalogs.
- Document the required CI matrix and separate nightly Windows stress workflow in both READMEs.
- Refresh maintenance anchors and cover the intermittent Paseo historical-outcome test in the
  bounded Windows stress run.
- Use `uv run` in Python script usage examples and regeneration diagnostics.
- Remove gdd's human-table merge-check fallback; manual CI requires structured check evidence,
  and both merge paths require the exact verified head.
- Slim the gdd shared runner, Paseo adapter, transport reference, and overlapping contract tests
  while retaining platform detachment, process ownership, and stage outcome rules.
- Restore the DSH transport instructions and regression coverage for runner identity,
  lifecycle diagnostics, and Paseo start output.
- gdd starts its own detached runner and the Paseo watcher on the base interpreter, so on Windows the
  recorded pid names the running process rather than a venv launcher; this fixes the intermittent
  Paseo historical-outcome failure. User-supplied `.py` agents and launchers keep the caller's venv.

- The README and the generated index tell users who do not run Hermes to skip the `hermes-*` skills, and
  the index carries an install-everything-but-Hermes command; `generate_index.py` fails if any other
  skill starts linking to a `hermes-*` skill.
- Use the public npm registry for GDD Observer and reject corporate package-feed hosts in CI.
- Remove completed records, unused skill-method fixtures and the redundant proxy catalog entry; repair relative links and track deferred maintenance in TODO.md.
- Recommend shallow clones for reference submodules without changing pins or update behavior.
- Keep the upstream `improve-codebase-architecture` skill out of the generated uninstall command.
- Verify gdd detachment and teardown against a private tmux server on Ubuntu CI, and exercise
  simultaneous Paseo refresh-claim takeovers after an abrupt holder exit.
- Queue gdd squash merges through GitHub auto-merge when the PR base has required checks; keep
  head-bound review and local gates, and fall back to the verified manual path otherwise.
- Share overlapping GDD Observer scans and send revision deltas, bound tail and PID caches, and
  stop polling the hidden list in compact detail.
- Verify GDD Observer on Windows, macOS, and Linux in CI, bound its persisted settings, and show
  recorded dispatch lineage (GDD goal/stage and initiating Paseo agent) in the run detail.
- Renamed the optional Paseo plugin to `gdd-observer`, ported the current observer into HOA, and
  kept **GDD runs** in the sidebar footer as its only run-browser entry.
- delegated-work-acceptance: the worktree-scope tests write fixture files as exact bytes, so the
  dirty-path digest test passes on Windows (text mode had turned `\n` into `\r\n`).
- Raise the supported Python floor to 3.13: every PEP 723 `requires-python` declares `>=3.13`
  (it ranged from 3.6 to 3.11 and none of those were tested), CI and the Windows stress job run
  3.13, and the gdd test cleanup drops its pre-3.12 `shutil.rmtree(onerror=...)` fallback.
- uv is the only way scripts run: every entry point's shebang is `#!/usr/bin/env -S uv run --script`
  (gdd's runner, dispatcher, merge check and adapters lose their `python3` exception), repo tooling
  and evals carry PEP 723 blocks (PyYAML where imported), `omp-run.sh` starts the runner through uv
  (also found in `~/.local/bin` from a non-login shell), the troubleshooting reference no longer
  offers a bare `python3` fallback, and `check_skill_links.py` fails a skill script whose shebang
  bypasses uv or a skill launcher (`.sh`/`.ps1`) that calls a bare `python`. The shared runner drops
  the venv `uv run --script` activates before it starts the agent, so the agent's gates use the
  target repo's Python rather than uv's stdlib-only script environment.

## 2026-11-18

- Bound Windows stress rounds, retain failure diagnostics, and clean up round-owned processes.
  Verify descendant shutdown, stale-run preservation, PID reuse, and first terminal state; keep
  lifecycle cleanup compatible with Python 3.9-3.11 and lighten the Paseo stub.

- gdd (revision 7): harden lifecycle tests with atomic records, explicit readiness, identity-checked
  cleanup, and a nightly and manual Windows stress run.

- Rewrote the 31 model-visible descriptions over 350 characters to fit 350 (visible total 15,764 → 12,860
  characters), keeping each skill's triggers and nearest sibling boundary.
  `check_frontmatter.py` now rejects a model-visible description over 350; hidden skills keep
  the 1024-character spec cap.
- Renamed `kanban-workflows`, `ops-claim-verification`, and `generated-runtime-repairs` to
  `hermes-kanban`, `hermes-ops-claim-verification`, and `hermes-runtime-repairs`, respectively.

- Retired four stubs: `design-an-interface` (`codebase-design`), `arch-improvement-plan` and
  `notes-to-prd` (`ce-plan`), and `plan-to-issues` (`to-tickets`).
- Add the hidden `hermes-models-cutover` mechanism for reversible fleet route changes and live verification.
- Keep operating-contract gates at activation and move eval, review, and pitfall detail to references.
- Keep the deliverable acceptance spine at activation; load evidence, generation, and publishing details on demand.
- Front-load Hermes routing gates, remove a dead route, and chain fleet changes to `hermes-models-cutover`.
- Keep portability and release gates at activation and move runtime-swap and publishing detail to references.
- Keep Kanban ownership, dispatch, and review gates at activation; load discovery and goal-mode details on demand.
- Route read-only Hermes fleet checks and same-provider ID swaps at any scope through the cutover
  child without relaxing mutation authorization. Document shared installation and Hermes visibility.
- Restore operating-contract wording, traceable deliverable references, target-repo port gates and
  delegated publishing, and Kanban checkout and review recovery rules after the references split.
- Added the explicit-only `hoa-practice-retro` and `hoa-repo-reckoning` with a shared audit
  panel and findings ledger. Retired `hoa-introspect` and `hoa-introspect-distill` in favor of
  the practice retro, retaining the deterministic usage facets, citation floor and PII gate.
- Extended `hoa-skill-set-audit` with adversarial verification, necessity verdicts, the local
  180-day staleness rule and weekly recommendations shared with `hoa-skill-curate`.
- Added single-workflow protocol integrity to `hoa-skill-review` and narrowed
  `harness-engineering` to harness design and restructuring.
- Linked repeatable-work candidates to verified recurrence findings and required approval of a
  single named candidate before recording acceptance. Restored lightweight qualification for
  user-provided patterns in `hoa-skill-create`.
- Restored audit CLI regression coverage for unresolved Git markers, manifest ordering, file size,
  and unreadable sources. Documented the shared audit state namespace and retro config overrides.
- gdd: add a shared headless runner for OMP and DSH, with event fixtures and pytest coverage
  on Ubuntu, macOS and Windows.
- gdd: make the shared OMP and DSH runner the default (`GDD_AGENT` selects the CLI).
  Retire the separate OMP/DSH adapters, old tmux backend flag and shell watcher in favor of the shared
  runner and Python watcher. Runner and dispatch contracts run through pytest on Ubuntu,
  macOS and Windows.
- gdd: support Codex and Claude Code and record structured stage results. Codex and Claude
  validate the schema natively; other routes request JSON in the prompt. The runner records
  validation in state and saves valid results to `result.json`; `stage --wait` prints the verdict.
- gdd: keep the report in `answer.md` on native structured-result routes. Custom launchers
  must accept `--schema`; failed runs retain both the runner's reason and the agent's error.
- gdd: support Pi and OpenCode as headless routes, with recorded success and failure events.
- gdd, gdd-route-omp, gdd-route-dsh: use `GDD_RUN_ROOT` instead of `OMP_RUN_ROOT` or
  `DSH_RUN_ROOT`; rename the shared event, startup, stop and drain knobs from `OMP_RUN_*` /
  `DSH_RUN_*` to `GDD_RUN_*`. Retire `OMP_LEDGER` and `DSH_RUN_SETTLE_WAIT_SECONDS` without
  equivalents. Replace `OMP_RUN_BACKEND` with `GDD_RUN_DETACH`; tmux and Herdr are environment-only
  opt-ins, not values for the retired `--backend` selector.
- gdd: use `run.json`, `runner.log`, and rotated `events.1.ndjson`; the shared runner no longer
  writes `session.id`, `lock`, `run.sh` / `run.cmd`, `events.stats.json`, or a runner ledger.
  `tail` shows summaries, not raw NDJSON. Legacy task-local, `omp-runs`, and repo/goal layouts
  are no longer scanned or reserved; finish or stop those runs with the old launcher before upgrading.
- gdd-route-omp: exit 0 without a successful assistant `message_end` is no longer `done`.
  The optional POSIX `omp-run.sh` no longer searches PATH for the runner; `--profile P` is forwarded
  and `--backend` only warns (including `tmux`). DSH still accepts `--session-id` as a resume alias.
- gdd: trust recorded state from custom launchers that do not publish PID keys. Keep a Paseo refresh
  claim under a kernel lock released on holder exit. Refuse a second concurrent start on the same
  slug with exit 1 (`already starting`).
- gdd: prevent console flashes for the runner, dispatch, watcher, and helper subprocesses; enforce
  the Windows spawn flags in tests.
- gdd: detach through a one-shot macOS LaunchAgent or POSIX double fork when a Linux user unit
  is unavailable; record the effective mode and support explicit, unfocused tmux and Herdr runs.
- gdd: preserve literal systemd paths and the caller's setsid umask; reject reused PIDs,
  finalize stopped runs with zombie-only groups, and retry blocked progress writes. Publish
  terminal state before launchd bootout, keep supervisor paths out of Herdr shell input, and
  require tmux 3.2a or newer and the latest herdr for their opt-in modes. The observer uses runner
  counters or marks rotated event counts partial.
- gdd: keep PID checks independent of time zone and locale, treat legacy identities as unverified,
  preserve the dispatcher's umask in systemd units and LaunchAgent plists, retry progress publishes
  for up to about a second, and pin the Herdr pane to the dispatcher's Python executable.
- gdd: use the same Python selection for Herdr as other detach modes, reject interpreter paths
  that need shell quoting, and preserve the dispatcher umask on legacy launchctl submit.
  Load the no-window guard at Windows CI startup and correct the observer's event-log warning.

- Trigger evals now route on visible skills' frontmatter descriptions, accept `none` when no
  artifact fits, and include three no-trigger cases.

- Tests: `python -m pytest` (`pytest.ini`, 120 s per test) collects every `test_*.py` under
  `scripts/`, `evals/` and `skills/` with no registration. `ci.yml` runs each static gate (previously manifest
  suites), standalone check and the Paseo plugin as its own
  named step, with job/step timeouts and cancel-in-progress for pull requests.
- Removed the test discoverer (`scripts/run_all_tests.py`, `scripts/test_manifest.toml`,
  `scripts/test_run_all_tests.py`) and `scripts/test_catalog_measurement.py`.
- Removed the repo-wide `VERSION`, `version.py bump`/`check-bump` and the changelog gate
  (`scripts/check_changelog.py`). `version.py check-revisions` stays the per-skill PR gate.
- gdd (revision 4): the merge-time version gate in hoa is `check-revisions`.

## [0.1.71] — 2026-11-18

### Removed

- `scripts/install_host_skills.py` and its tests. `npx skills` is the one install route: install
  everything with `npx skills add wxxb789/hoa -g -s '*' -y`, update with `npx skills update -g -y`,
  and install single skills with the generated rows in `index.md`. The `--link` symlink route, the
  `--category` layout and the copy comparison go with it; hoa-skill-set-audit's `inventory.py`
  already diagnoses an installed set (`../` closure with lexical and physical status, duplicates).

### Changed

- `scripts/generate_index.py` reads `scripts/retired_skills.toml` itself (it was the installer's
  only other caller) and keeps the same validation: valid TOML, no current skill as a retired name,
  non-empty `replacement` and `reason`. `scripts/test_generate_index.py` covers the generated
  remove line and each rejection through the CLI.
- The generated retired-names paragraph and both READMEs give the measured `npx skills` 1.8.1
  upgrade path: `update` keeps a renamed or retired skill under its old name and never installs a
  new name, so after such a release run the generated `npx skills remove -g …` line (a no-op for
  names never installed; it matches names across sources, so check `npx skills ls -g` first) and
  re-run the add command. The READMEs add the author loop: `npx skills add <local checkout> -g -s
  <skill> -y`, re-run after each edit because `update` skips local sources, then reinstall from
  `wxxb789/hoa` after pushing.
- `AGENTS.md`, `rules/cross-platform-skills.md`, `rules/skill-composition.md` and
  `rules/skill-naming.md`: closure is delivered by the generated `npx skills` commands, kept current
  by `generate_index.py --check`, and diagnosed on a machine by hoa-skill-set-audit; the rename
  procedure is a registry entry, the regenerated remove line, and users re-running add. The
  measured `../` lexical/physical facts are unchanged.
- Generated `npx skills add` commands (rows and the section intro) end in `-y`, so an agent can run
  them without a prompt. The generated `npx skills remove` line keeps its confirmation: it matches
  names across sources, and several retired names (`writing-plans`, `systematic-debugging`) are common in other collections.

### Fixed

- hoa-skill-port (revision 3): the configuration paragraph no longer links the repo-level
  `skill_config.py` from inside the skill or names the shared directory as a skill-relative path;
  both broke in an installed copy, and `inventory.py` flagged the latter on a correct install.

## [0.1.70] — 2026-11-18

### Added

- `index.md` / `index.zh-CN.md` gain an Install section generated by `scripts/generate_index.py`:
  one `npx skills add wxxb789/hoa -g -s <skill> -s <dep>…` command per skill that has a transitive
  `../` closure (found with `check_skill_links.py`'s reference parser), and one
  `npx skills remove -g …` command generated from `scripts/retired_skills.toml`. Measured with
  `npx skills` 1.8.1, `-s <skill>` installs that skill alone and never its `../` siblings;
  `generate_index.py --check` fails when a link change leaves a command stale.
- `scripts/shared/configuration.md`: the configuration resolution order (CLI flag → environment
  variable → operator config file → documented default), vendored by `scripts/vendor_shared.py` to
  `references/configuration.md` in `ai-coding-agent-delegation`, `contract-bound-deliverables`,
  `evidence-boundary-discipline`, `gdd`, `git-auto-sync-pipelines`, `hoa-skill-curate`,
  `hoa-skill-port` and `spec-convergence`.

### Changed

- Fewer cross-skill dependencies. The eight skills above link their vendored configuration
  reference instead of `../hoa-skill-port/SKILL.md`, and `hoa-skill-port` (its SKILL.md and
  de-coupling checklist) reads the same file, so the rule has one source.
  `ops-claim-verification` and `structural-validity-gates` name `gdd`'s
  `references/bot-review-loop.md` as plain text instead of linking it. Kept, because the agent reads or runs them
  to do the task: `gdd` → `delegated-work-acceptance` (default `GDD_WORKTREE_SCOPE` script) and
  `gdd-route-dsh` (the DSH route's operating method), `gdd-route-dsh` → `gdd` (its adapter
  script and transport contract), `hoa-skill-set-audit` → `hoa-skill-create` (skill family
  integrity, read and followed). Added: `gdd-route-omp` → `gdd`, whose
  `scripts/omp-run.sh` only forwards to `gdd`'s launcher adapter; its SKILL.md now links that
  adapter, so the closure, the generated install command and `install_host_skills.py --check` see
  the dependency.
- Renamed `dsh-headless-gdd` → `gdd-route-dsh` and `omp-headless-orchestration` →
  `gdd-route-omp`, with no behaviour change: the `gdd-` prefix groups the two stage routes, and both
  stay usable on their own (each description now opens with when to use it and names `gdd` as one
  consumer; `gdd-route-dsh` stays `kind: mechanism`, `gdd-route-omp` stays `kind: entry`). Both old
  names are in `scripts/retired_skills.toml`, so the generated `npx skills remove -g` command and
  `install_host_skills.py --check` report the old copies; `/dsh-headless-gdd`,
  `/omp-headless-orchestration` and their `$`/`@` forms stop working.
  Paired routing eval (`evals/judge_trigger_evals.py`, `gemini-4-carbon`, effort `low`, before =
  the pre-rename tree, after = this tree): both `gdd` cases, with `route-explicit-gdd` as the
  positive control, picked `gdd` in every answered run; each side scored 19/20 on clean runs with
  the miss the recorded baseline has (`route-boundaryless-goal-to-spec-first` → `define-goal`).
- README: the default install is `npx skills add wxxb789/hoa -g -s '*'`; single skills use the
  generated command from the index, and existing installs remove retired names with the generated
  `npx skills remove -g` command.
- `install_host_skills.py --check` ignores `__pycache__` directories and `*.pyc` files on both sides
  when comparing a copy, so a byte-identical `npx skills` copy is no longer reported as drifted
  because the checkout holds git-ignored bytecode caches.

## [0.1.69] — 2026-11-18

### Added

- `rules/skill-composition.md`: hidden skills (`disable-model-invocation: true` plus
  `agents/openai.yaml` `allow_implicit_invocation: false` for Codex; hidden is never authorization
  and never a `must_pick`), and parents chaining to flat sibling children only through
  `Read ../<child>/SKILL.md`, one level deep, with must-hold rules kept in the parent.
- `rules/cross-platform-skills.md`: the `..` trap (Windows resolves it lexically, POSIX physically),
  installing a parent's whole `../` closure into one host root, forward-slash relative paths, stdlib
  Python with explicit UTF-8, and `uv run <path>` for skill scripts with a PEP 723 block in every
  entry point: measured with uv 0.13.9 (Windows) and 0.13.8 (Linux), a plain `uv run script.py`
  inside a user's project creates its `.venv` and installs its dependencies, while a script with
  the block (even `dependencies = []`) or `uv run --no-project` leaves the project untouched. uv is
  a prerequisite for skills with scripts; a missing uv is handled by an on-demand troubleshooting
  reference, never by auto-installing.
- `scripts/shared/troubleshooting.md`, vendored by `scripts/vendor_shared.py` (and covered by
  `gate:vendor-shared`) to `references/troubleshooting.md` in the nine skills whose docs run their
  own scripts with `uv run`: `agent-operating-contract-evolution`, `gdd`, `ghc-search`,
  `hermes-models`, `hoa-introspect`, `hoa-introspect-distill`, `hoa-skill-curate`,
  `hoa-skill-set-audit`, `writing`. Each SKILL.md gains one line telling the agent to read it only
  when a script command fails, replacing the inline "Without uv" fallback. When uv is missing the
  agent asks the user to approve the official installer command for their OS and never installs
  silently; if the user declines, only a script whose PEP 723 block lists no dependencies runs with
  `python3` (`python` on Windows). A uv download failure (offline, proxy, registry policy) is
  reported verbatim; the agent does not change indexes or proxies.
- `rules/skill-naming.md`: names are stable ids and the fallback routing signal, not a trigger
  lever; kebab-case equal to the directory, `<family>-<object>-<verb>` inside a family, one meaning
  per verb, banned vague words, `hoa-` only for the skill-library family, hidden-child naming, and
  the rename procedure. `prompts/hermes-skill-naming.md` cross-references it.
- `hoa-skill-set-audit` (hidden, `kind: entry`, report-only): audits the whole skill set a session
  is offered — overlap, shadowing, contradictions, same-name drift, visibility, `../` closure,
  listing budget — with a read-only `scripts/inventory.py` and per-host `references/hosts.md`.
- `hoa-skill-create` references: `compose.md` (split, hide, chain), `skill-family-integrity.md`
  (moved from curation), naming before writing, description caps and listing budgets, script
  interface conventions, imported-skill security review, paired A/B evaluation with a positive
  control, and evidence-led pruning with retired names.
- Checks kept under engineering restraint, each guarding a silent failure:
  `check_frontmatter.py` requires `disable-model-invocation` to be a kebab-case YAML boolean that
  agrees with `agents/openai.yaml`, and rejects a description over 1024 characters;
  `check_contract_graph.py` R10 rejects a hidden skill in `must_pick`; new
  `scripts/check_skill_links.py` (`gate:skill-links`) resolves every `../<name>/` reference relative
  to the file that holds it, requires every `uv run <path>.py` in skill Markdown to name a script
  with a PEP 723 block (else `uv run` mutates the user's project environment), including one nested
  in `$(...)` or chained after `&&`, requires `--no-project` on `uv run python`, and rejects a bare
  `python`/`python3` that runs a skill script (the recurring interpreter-name drift);
  `install_host_skills.py --check` reports a missing or split `../` closure and retired names still
  installed, and never deletes. The trigger judge leaves hidden
  skills out of its catalog. `scripts/test_manifest.toml` pins the link-checker and
  `hoa-skill-set-audit` inventory tests in the discovery floor.
- `scripts/retired_skills.toml`: the six earlier retired names, the three renames below, and the
  16 skills removed in #72 (`teams-cdp` and `m365-copilot-cdp` replaced by an MCP server; the 14
  Hermes-origin skills tracked upstream by Hermes), so `--check` reports stale host copies.

### Changed

- Renames into the `hoa-skill-<verb>` family, each with a retired entry: `hoa-skill-work` →
  `hoa-skill-create` (its description now opens with create, evolve or compose),
  `skill-library-curation` → `hoa-skill-curate`, `skill-porting-and-publishing` → `hoa-skill-port`
  (its config file moves to `$XDG_CONFIG_HOME/hoa-skill-port/config.yaml`). Links, anchors, sibling
  descriptions, trigger cases and skill-method cases follow; dated history keeps the old names.
  `evals/baseline.json` is re-recorded on the renamed catalog: 19/20 before and after the rename,
  same model and effort, the same case failing. Renamed directories restart at revision `"1"`, as `check-revisions`
  requires for a path new to the base; nine skills whose links changed move to `"2"`.
- Skill scripts run with `uv run`: the 14 `python`/`python3` commands that ran a skill script and
  the path-only commands (gdd's dispatch, ledger, scope and merge-gate commands,
  `dsh-headless-gdd`'s adapter commands, `writing`, `agent-operating-contract-evolution`,
  `hoa-skill-curate`) now spell `uv run <path>`; inline Python
  spells `uv run --no-project python` (`--with pyyaml` where it imports yaml). 25 entry points gain
  a PEP 723 block (four already had one) and 22 switch to the `#!/usr/bin/env -S uv run --script`
  shebang; gdd's `gdd.py`, `delivery-state.py`, `pr-merge-check.py` and launcher adapters keep
  `python3` because its selftest executes them in CI, where uv is absent, and `gdd.py` declares
  `>=3.9`, the newest minimum among the launchers it starts with its own interpreter. Eleven
  skills move to revision `"2"` for the `uv run` and description edits. `hermes-models` and
  `hoa-skill-curate` scripts declare PyYAML and say uv is required. `hoa-skill-create`'s script-interface conventions follow, including the on-demand troubleshooting reference.
- Descriptions over 500 characters trimmed with meaning and sibling routing kept: `hoa-skill-port`
  (703 → 499), `dsh-headless-gdd` (591 → 491), `hoa-introspect` (565 → 499),
  `ops-claim-verification` (530 → 487), `evidence-backed-analytical-writing` (529 → 498),
  `evidence-boundary-discipline` (512 → 487).
- `hoa-skill-curate` narrows to provenance, upstream freshness, the retirement rule and the
  execution procedure; whole-set overlap and pruning analysis moves to `hoa-skill-set-audit`.
- AGENTS.md: "Visibility" and "Naming" paragraphs under Composition contracts. README: R10, the
  new gate, and an install note that copy installs need the `../` closure in the same root, with the
  Windows linking mechanics.
- `install_host_skills.py --link` without `--category` now links flat at `<root>/<name>` instead of
  under the skill's first `metadata.areas` value, so a parent and its `../` siblings land in one
  directory; `--category` still places new links under one category and `--check` still accepts
  existing categorized entries. The area-based placement is removed.

### Removed

- Dropped by restraint: the description over-500 warning, the warning for links that climb above
  `skills/`, the retired registry's `schema` key, and tests that pinned help text, private
  functions or a named skill.

## [0.1.68] — 2026-11-18

### Added

- `omp-headless-orchestration/SKILL.md` pitfall 16: a lane dispatched inside the model endpoint's
  restart window fails with `ECONNREFUSED` — a suspected transport fault, not a model defect: confirm
  the window, retry once against the same route, then switch pool model or fall back to the primary
  route. A report-only stage can still exit 0 with an empty or truncated report, so `exit 0` plus a
  short report is a suspected failure to re-verify, not a completed stage.

## [0.1.67] — 2026-11-17

### Changed

- Versioning: `VERSION` stays the project version (patch bump per PR, `check-bump`); skills no longer
  mirror it. Each `SKILL.md` carries `metadata.revision` (reset to `"1"`), and the new
  `python scripts/version.py check-revisions` PR gate requires every changed skill directory to raise
  it. `version.py check`/`sync`/`check-merge` are gone; gdd's hoa merge gate is now
  `git fetch origin main && python scripts/version.py check-bump`.
- README: list skills with `npx skills add wxxb789/hoa --list` and install only the ones you need.
- AGENTS.md: "Hermes-evolved skills" (hermes- prefix for coupled skills; built-ins stay upstream) and
  "Engineering restraint" sections. New `prompts/hermes-skill-naming.md` brief for Hermes.
- `ref/`: 20 submodules moved to their upstream heads; `ref/baoyu-design` stays pinned (upstream
  repository is now empty).

### Removed

- Release machinery: the CI `release` job, `scripts/release.py` and its test. Existing tags stay.
- `teams-cdp` and `m365-copilot-cdp` (replaced by MCP), with the shared CDP package, Bun lockfiles
  and CI Bun provisioning.
- 14 Hermes-origin skills: design-md, grounded-citations, microsoft-office, rss-feeds,
  systematic-debugging, github-code-review, github-repo-management, ocr-and-documents,
  jupyter-live-kernel, find-nearby, whisper, writing-plans, subagent-driven-development,
  html-artifact. Their trigger cases are dropped and `evals/baseline.json` is re-recorded (19/20,
  same judge model).

## [0.1.66] — 2026-11-16

### Added

- `scripts/run_all_tests.py` discovers, isolates and settles every repository test suite from the
  data in `scripts/test_manifest.toml`: named entry-point patterns only, a reviewed discovery floor
  that turns a shrunken discovery set into a plan error, per-suite process groups with task-local
  TMPDIR/HOME/XDG roots and a timeout, and PASS/FAIL/ERROR/TIMEOUT/SKIP terminal states with a JSON
  result record.
- Tested assertion adapters stop a required suite from passing with zero executed checks: declared
  unittest suites reject `Ran 0 tests`, a missing summary and an all-skipped summary (`Ran N tests` is
  unittest's collection count, not execution), the custom-assertion suites must report a positive
  count, and a covered child settles from the parent output that claims to run it under the same
  counter-consistency rule as a scheduled suite — a line whose totals contradict the parent's PASS is
  ERROR, not PASS.
- The manifest declares the non-glob suites discovery cannot name: five static gates, three
  pull-request gates, the three Bun CDP packages, and the `paseo-plugins/gdd-run-observer` Vitest
  package with its own cwd, provisioning, typecheck and test commands.
- Coverage the old globs missed: `skills/ghc-search/scripts/test_ghc_search.py`, plus two Python
  suites that existed but were never wired into CI —
  `skills/delegated-work-acceptance/scripts/tests/test_worktree_scope.py` and
  `skills/gdd/scripts/tests/test_paseo_run_python.py`.

### Changed

- The CI test job installs the runtimes and dependencies, then calls the discoverer. The 34 hand-written
  test-job commands it replaces are reconciled entry by entry in `scripts/test_manifest.toml`, and were
  deleted only once `scripts/test_run_all_tests.py` reproduced every fault plan §4 item 8 requires red —
  a syntax error, a failing assertion, a hang, a missing runtime and an empty discovery set; the
  fault-to-detector mapping is in `docs/evidence/2026-11-14-catalog-refactor.md`.
- Per-suite scratch trees are created under `/tmp` whenever it can hold a directory (an inherited
  operator `TMPDIR` is consulted only where it cannot, and `--scratch` overrides the location); the
  default is outside the checkout, and a root whose worst-case tmux socket would exceed the 108-byte
  `sun_path` limit is reported as that suite's ERROR before it runs instead of failing later as a tmux
  mystery.
- Suite processes keep the shim toolchain's absolute state directories (`MISE_STATE_DIR`,
  `MISE_DATA_DIR`), so a mise-managed `bun` on `PATH` runs under the task-local `HOME` instead of
  refusing with "Config files … are not trusted" or re-installing the tool into the scratch tree.
- Teardown is observed, not assumed, and stops at the one process the run can prove is its own. The
  teardown terminates the process the runner spawned — TERM, a bounded grace, KILL, re-pinned
  through a pidfd at every round — and *reports, without touching*, everything else that command
  left behind: the members of the group it led, and the processes still holding its task-local
  scratch (identified by the cwd they were started in or the scratch paths in their environment,
  from `/proc`). The rule is deliberately narrow: the runner signals only the process it spawned,
  because that is the one process whose identity it recorded itself — a same-group member, a scratch
  holder or any descendant is named in the suite's record and left running, and the suite's teardown
  is `unverified` whenever such a process is found. Nothing is ever broadcast to a process group,
  and no signal goes through a bare pid or group number; the spawned process's identity (its pid and
  the start time `/proc/<pid>/stat` field 22 read at spawn) is pinned *at delivery* — pidfd opened,
  start time re-read and required to equal the record — so a pid someone else's reap recycled cannot
  receive the run's signal, a process that has already terminated takes no signal at all, and only a
  process that took a delivered SIGKILL and outlived the grace is recorded as a survivor. Ownership
  is an invariant the run maintains, not a fact sampled once: it puts its own `SIGCHLD` disposition
  in `SIG_DFL` before anything is spawned (an inherited `SIG_IGN` has the kernel reap a child —
  status and all — inside its own exit) and observes a command's exit without reaping it (`waitid`
  with `WNOWAIT`), which keeps the pid from being recycled while the teardown still needs it; the
  group is read before a command is reaped, so what a clean exit left behind is reported while the
  number is still that command's own. Where the proof cannot be held — no kernel probe, no
  established disposition, no pidfd, no `/proc`, an externally reaped child, a platform without the
  capability — nothing is signalled, nothing falls back to `Popen`'s cached `returncode` (which
  cannot see a reap) or to a bare pid or group number, and the record says teardown is unverified. A
  refused delivery waits out no kill grace and is never written as a survivor or as a delivery the
  log never made: the record is a rendering of the escalation's ordered attempts — `delivered`, every
  signal really sent with the identity pinned at delivery and whether it stopped the target, and
  `refused`, one note per round that sent nothing (a missing capability, an unresolvable signal name,
  an identity that could not be pinned, a target already gone) — so a round a later refusal
  interrupted stays delivered, and a delivery line in the suite's log and a delivery in the record
  are the same attempt — `scripts/test_run_all_tests.py` checks the log against the record, and the
  record against the signal the kernel accepted, for every run it drives. Every exit path — clean,
  timed out or signalled — carries the teardown record, limits included, into the settled outcome
  and the published result, so a limit is readable by whoever reads the run instead of vanishing
  with the helper that found it; and a command whose exit can no longer be waited for settles as an
  error rather than taking the discoverer down. Residual limit, stated plainly: the runner signals
  only the process it spawned, so whatever else a suite leaves behind outlives the run — on a host
  with no pidfd, no `/proc` or no established `SIGCHLD`
  disposition nothing is signalled at all, and each teardown records that limit. Both launcher suites
  declare the detached resource the report covers in `scripts/test_manifest.toml`.
- The suite `PATH` prepends the selected interpreter's own directory without resolving it: a POSIX
  virtual environment's `bin/python3` is a symlink to the base interpreter, and resolving it handed a
  suite's own `python3` the base interpreter instead of the environment that carries the repository
  dependencies. `scripts/test_run_all_tests.py` measures that against a real virtual environment.
- The merge with main accounts for the merge-gate suites its CI added: `test_verdict_matrix.py` is
  discovered and refined with a counter adapter (its `unittest.mock` import would otherwise make
  `auto` read it as a unittest suite its summary format is not), and `mutate_verdict_matrix.py`,
  which no discovery pattern names, is declared — both keep running in the discoverer's job.
- The DSH route's suite, `test_dsh_run_python.py`, arrives discovered: the `test*.py` pattern
  schedules it, its detached runner and agent processes are declared in the manifest, and its
  measured 94-126s wall time on the 4-core host makes the 300s timeout explicit.
- Bumped shared skill/catalog version from 0.1.65 to 0.1.66.

## [0.1.65] — 2026-11-15

### Added

- An opt-in DeepSeek Harness launcher, `skills/gdd/scripts/adapters/dsh-run.py`, implements the GDD
  launcher contract on `dsh --profile headless`. `start` spawns a detached runner that pipes the
  `--json` NDJSON stream through the shared `adapters/events-writer.py` bound, keeps `state.json`
  current, and refuses a second `start` for a live slug. Completion is `exit 0` **and** the last
  `final` event carrying `reason.kind == "completed"`; an `exit 0` whose last `final` is missing or not
  `completed`, a runner-level `error` and any other non-signal non-zero exit are `failed`, an
  unfinalized death is recovered as `failed`/`-1` with `stale_recovered: true`, and `kill` writes a
  generation-bound `stop` request the runner polls. A run whose runner is gone is ended by signalling
  each validated process instance through its own `pidfd` handle (TERM, then KILL) — never a bare pid or
  group id — and a platform without that primitive (macOS, Windows, Linux without pidfds) refuses to
  escalate: `kill` exits 1, the run stays `running`/`stopping`, and an operator ends the tree by hand.
  `--max-time` is
  the runner's own stop path (`killed`/`143`, `deadline_exceeded: true`); `--model`/`--thinking` are
  refused before a run directory exists because headless composes no agent presets. Ownership and
  recovery are strict: `start`/`_run` refuse a slug whose run is still live (a hand replay of `run.sh`
  cannot start a second agent), a `.`/`..` name or a slug directory that resolves out of its date bucket
  is refused before any write, discovery and recovery touch only runs whose `state.json` records
  `backend: dsh` (another route's run is listed read-only), a stop that leaves processes alive stays
  `running`/`stopping` with the survivors named instead of publishing `killed`, and a process group is
  only ever signalled per member, enumerated under a continuously verified live anchor — including when
  the group's leader has already exited. Every setting is environment-only: `DSH_BIN`,
  `DSH_RUN_ROOT`/`GDD_RUN_ROOT`, `DSH_RUN_PROFILE`, `DSH_PERMISSION_MODE`, `DSH_APPROVAL_POLICY`, the
  four timeouts (`DSH_RUN_START_GRACE_SECONDS`, `DSH_RUN_STOP_WAIT_SECONDS`,
  `DSH_RUN_SETTLE_WAIT_SECONDS`, `DSH_RUN_DRAIN_TIMEOUT_SECONDS`) and `DSH_RUN_EVENTS_MAX_BYTES`.
- The launcher's ownership and lifecycle are *provable*, not documented: two stable OS locks outside
  every replaceable run directory (a slug claim for starting, a per-slug lifecycle mutex for mutating)
  carry ownership, kernel-held and never taken by age or by a recorded pid; every mutation is bound to
  the immutable operation context (root, slug, run path, generation) and re-validated under the mutex
  immediately before it writes or signals, so a run that replaced the one an operation decided about
  refuses the write; the terminal verdict is one atomic `state.json` replacement written last (the
  `finalized` marker stays for the observer plugin and is never an authority); a stop request names the
  generation and a runner acts only on its own; and escalation signals only through a validated process
  handle (`pidfd`) with the group enumerated under a continuously verified anchor — a platform without
  that primitive (Linux without pidfds, macOS, Windows) refuses to escalate, `kill` exits 1 saying so,
  and the operator ends the tree by hand before re-running `kill` or `status`.
- `skills/dsh-headless-gdd/SKILL.md` is the `kind: mechanism` operating method for that route:
  launcher flags before app flags, one worktree per recorded session (the isolation unit is the
  worktree/session, so the *same* worktree never has two writers while several goals of one repository
  run in parallel in their own), resume of the same increment in the same cwd, the exit→state mapping
  restated with its conditions (including `exit 0` whose last `final` is not `completed` → `failed`),
  the two-condition completion rule with `tool_result.status == "completed"` read as "the tool
  returned", and the file-only recovery substrate (worktree, harness session log, run artifacts).
- `skills/gdd/scripts/tests/test_dsh_run_python.py` runs the adapter against a stub `dsh` on `PATH`
  that emits canned headless NDJSON, with no network or model: **123 tests** pin the completion rule, the
  exit mapping (including `exit 0` whose last `final` is not `completed` → `failed`), the `--max-time`
  deadline, the stop request and its identity-gated escalation, stale recovery, the bounded event
  accounting, argv/stdin passthrough, and every refusal (second start, live replay, bucket escape,
  foreign runs). The hardening rounds add the ownership and lifecycle rules — the mutex spanning a whole
  terminal publication, one lock object per slug across date buckets, generation-bound stops and
  publications, the single-commit order under injected death, fail-closed process identity and
  capability handling, the forced stop holding its mutex through the signal — each with a
  revert-the-rule mutation that fails the suite (the mutation rows, the fifteen-run stability series and
  the counts are recorded in `docs/evidence/2026-11-15-dsh-headless-launcher.md`). A momentary hold of
  the lifecycle mutex is waited out, not read as a refusal, and a committed stop whose tree has not
  vanished yet is waited out within a bound (`DSH_RUN_SETTLE_WAIT_SECONDS`); both are pinned by name.

### Changed

- `skills/gdd/references/transport.md` adds the DSH row to the route table, the DSH headless adapter
  section with the two route-specific rules (the run's cwd must be the worktree its session recorded;
  `--approval-policy never` is required for unattended runs), the DSH configuration table, and the
  route's stub-driven suite beside the OMP and Paseo suites. The route is selected with
  `GDD_LAUNCHER`, never by a reachability probe.
- Bumped the shared skill/catalog version from `0.1.64` to `0.1.65` through `scripts/version.py bump`,
  which mirrors every `skills/*/SKILL.md` `metadata.version` and regenerates both indexes.

## [0.1.64] — 2026-11-15

### Changed

- GDD phase 6 names when its CI clause is inapplicable: no `.github/workflows/*.yml|*.yaml` in the PR
  head tree and zero registered workflows, check runs or statuses on the head SHA, with the merge
  script's verdict exactly `verdict: BLOCKED: no checks`; the operator records `workflows: 0`,
  `checks: 0` beside the script's literal output. Red or pending checks, or workflows present but
  unreported, still block.

## [0.1.63] — 2026-11-15

### Added

- **Three PR-closeout failure modes the catalog was missing.** `gdd/references/run-failure-modes.md`: §6
  out-of-tree tools can silently review missing inputs; §7 gates run under a bare runtime die on a
  missing import and then get skipped; §8 a gate backgrounded inside its launcher unit must be awaited
  before the stage returns or moved outside the stage's teardown boundary.
  `omp-headless-orchestration/SKILL.md` pitfall 15: a "launched" verification is not evidence
  without an exit code.

## [0.1.62] — 2026-11-14

### Fixed

- **Round-17 review findings: the ignored-line report's order is pinned, and the diagnostic surface
  gets the one-shot systematic pass.** The round-16 fixture carried the ignored lines `required-a,
  required-b, required-a` — a palindrome — so a report that reverses its iteration order
  (`for line in reversed(lines):`) survived all 397 cells, the golden call log, the 94 evidence
  tests and the 68 selftest fixtures, with the same MERGE-OK and tally `1/1/0/0`. The fixture is now
  `required-a, required-b, required-a, required-c` — non-palindromic, the repeat kept — and both
  cells assert the exact four-line stderr list in order. Per the standing rule the one-round patch
  stopped there: the whole ignored-line diagnostic surface and the cell assertion mechanism that
  pins it were enumerated as eight properties and each is pinned by its own mutation —
  completeness (`ignored-line-diagnostic-truncated-to-the-first`, from round 16), ordering
  (`ignored-line-diagnostic-reversed`), duplicates (`ignored-line-diagnostic-deduplicated`),
  exactness (`ignored-line-diagnostic-extra-note`), no false positives
  (`ignored-lines-include-recognised-rows`), both paths
  (`ignored-line-diagnostic-only-under-the-opt-in`, `ignored-line-opt-in-warning-dropped`), silence
  when clean (`ignored-line-diagnostic-prints-when-clean`) and the comparison itself (below). The
  comparison is test-side, so no gate mutation can pin its strictness: the comparison is factored
  into one `stderr_problems()` and `comparator_self_check()` runs the de-duplicated, re-ordered and
  extra-line witness of every pinned stderr list through `main()`'s guards — a comparator weakened
  to set equality or containment, or a fixture that stops discriminating (no repeat, a palindrome),
  fails the guard by name while the matrix passes everything else, so neither can land silently.
  The catalogue grows to 90 mutations (58 anchored plus the 32 generated from the 16 declared
  vocabulary entries) and all 90 are caught; the class of gap is recorded under *Closed* in
  `tests/COVERAGE_BACKLOG.md` with the property-to-pin table. The matrix stays at its 397 cells (390
  verdict + 3 stream + 1 sh-trim + 3 boundary) over 9 declared dimensions,
  `test_review_evidence.py` stays at its 94 tests, and the selftest at its 68 fixtures.
- **Round-16 review finding: the ignored-line report is pinned to the whole list.** Both cells that
  drove a tab-less line through `main()` used a *one-line* fixture and asserted the diagnostic as
  substrings, so the reporting loop in `report_ignored_table_lines()` could stop at the first line —
  `for line in lines[:1]:`, or a de-duplicating rewrite — and survive the whole matrix: through
  `main()` on the opt-in path the fallback `(0, "build\tpass\nrequired-a\nrequired-b\n", "")`
  printed two diagnostics under the shipped gate and one under the mutant, both MERGE-OK with tally
  `1/1/0/0`, the second truncated row swallowed silently. The truncated fixture now carries three
  ignored tab-less lines — two distinct, one repeated — and both cells (the opt-in path and the
  default path) assert the **exact stderr line list**: every expected line, in order, repeats
  included, and no other line beside them (a non-ERROR cell that names none must print none), so a
  report that stops at the first line or de-duplicates fails. The mutation
  `ignored-line-diagnostic-truncated-to-the-first` is registered and
  is caught by these two cells (82 -> 83 mutations, 50 -> 51 anchored); the class of gap is
  recorded under *Closed* in `tests/COVERAGE_BACKLOG.md`. The matrix stays at its 397 cells (390
  verdict + 3 stream + 1 sh-trim + 3 boundary) over 9 declared dimensions, and
  `test_review_evidence.py` stays at its 94 tests.

- **Round-15 review findings: the row-retention contract is qualified, the ignored line is named, and
  the table opt-in is pinned against the evidence blockers.** `pr-merge-check.py` stated "only the
  exact header is skipped: every other line is a row", but the shipped parser also ignored a nonblank
  line **without a tab** — and a truncated row has exactly that shape — so the replicated run
  `(0, "build\tpass\nrequired\n", "")` with `--allow-table-only-checks` printed `1 total, 1 ok` and
  reported MERGE-OK with the `required` line gone without trace. The contract is now qualified where
  it is stated — the module docstring, the parser, Phase 6 and this entry: only tab-delimited lines
  other than the exact header are rows; a nonblank line without a tab is not a row, and the explicit
  opt-in accepts that parsing limitation. The skip is no longer silent: `ignored_table_lines()`
  collects every nonblank tab-less line of the table read and `report_ignored_table_lines()` prints
  one `pr-merge-check: ignored table line without a tab (not a row): '…'` diagnostic per line on
  stderr once the read has produced something to report — an operator error keeps its single stderr
  line — adding on the opt-in path that the ignored line could conceal a check. The merge decision
  is unchanged (observability, not a new gate); two cells drive the truncated fixture with and
  without the opt-in and assert the diagnostic beside the unchanged verdict, and the mutation that
  drops the diagnostic is registered. Separately, no cell enabled `--allow-table-only-checks`
  beside blocking *evidence* rather than a blocking *checks* read, so two mutants survived the whole
  matrix — `if not review["pass"] and not
  allow_table_only_checks:` and `if unresolved and not allow_table_only_checks:`, each reporting
  MERGE-OK over a green exit-0 fallback table while the shipped gate blocks with `review` /
  `threads`. Two cells now pair the opt-in with the page-2 marker and the page-2 unresolved thread;
  the two mutations are registered (79 -> 82 mutations, 47 -> 50 anchored), and the class of gap is
  recorded under *Closed* in `tests/COVERAGE_BACKLOG.md`. The matrix now runs 397 cells (390 verdict
  + 3 stream + 1 sh-trim + 3 boundary) over 9 declared dimensions, and `test_review_evidence.py`
  stays at its 94 tests.

- **Round-14 review findings: the table opt-in is pinned against the head/gate blockers, and the
  completeness guards count only executed reads.** `--allow-table-only-checks` decides only whether
  the *table* read is authoritative; every cell that enabled it supplied a matching verified head
  and `--gates-rc 0`, so a mutant that clears the reasons already accumulated at the `table_only = …`
  assignment — `if allow_table_only_checks: reasons = []` — survived all 391 cells (the total then),
  the golden call log, the 94 evidence tests and the selftest, turning a mismatched verified head or
  a failing local gate into MERGE-OK over a green table. Two cells now drive the opt-in beside
  `--verified-head MISMATCHED_HEAD` (BLOCKED `head mismatch, verified head missing`) and
  `--gates-rc 1` (BLOCKED `gates unverified`), and the mutation is registered (78 -> 79 mutations,
  46 -> 47 anchored). Separately, the two completeness guards read `cell.table_result[0]` for every
  cell, including the ones whose structured read succeeded and whose `TABLE_UNUSED = (0, "", "")`
  fixture was never consulted — so table-exit 0 (and its negative coverage) was supplied by cells
  whose table never ran. Both guards now count a table exit only when the cell's read actually ends
  on the table (`_table_consumed()`), and `guard_self_check()` runs the reviewer's reproduction —
  replace every *consumed* table exit 0 with a pending exit-8 table — requiring both guards to name
  the missing table exit 0. The matrix then ran 393 cells (386 verdict + 3 stream + 1 sh-trim + 3
  boundary) over 9 declared dimensions.

- **Round-13 review finding: the exit-code domain is declared once, and both read surfaces carry it.**
  The structured-exit dimension named `0, 1, 4, 8` while the table-exit one named `0, 1, 8, 2, 4,
  -15, 127` — the same `gh pr checks` domain written twice, so one copy fell behind and a category
  could be represented on one surface and missing from the other. Two mutants survived the whole
  matrix through that gap: `if returncode == 0:` read as `if returncode <= 0:` (trusting a
  signal-terminated read, exit -15) and as `if returncode in (0, 2):` (trusting a cancelled one,
  exit 2), each turning a structured `(-15, <passing array>, "")` / `(2, <passing array>, "")` over
  a non-green fallback from BLOCKED `checks pending` (2/1/1/0) into MERGE-OK (1/1/0/0). The domain
  is now declared **once** (`CHECK_RESULT_EXITS` + `OPERATOR_FAILURE_EXITS` = `EXIT_CATEGORIES`) and
  both the `structured-exit` and `table-exit` dimensions are driven from it, so a category cannot
  appear on one surface only; six generated cells — one per declared non-zero exit — hand the
  structured read a parseable **passing** array beside a parsing, pending fallback table, asserting
  the exact verdict and tally. The completeness guard gains a **cross-surface** check
  (`cross_surface_exit_problems()`) that fails by name on a category represented on one surface but
  missing from the other, alongside the per-dimension `dimension_problems()`. Both mutations are
  registered (76 -> 78 mutations, 44 -> 46 anchored); the matrix then ran 391 cells (384 verdict + 3
  stream + 1 sh-trim + 3 boundary) over 9 declared dimensions.

- **Round-11 review findings: the structured read's exit code is required, and the opt-in wording is
  corrected.** Every non-zero structured-read fixture paired its exit with *empty* stdout, so the
  cells could not tell "require exit 0" from "trust any parseable stdout": `if returncode == 0:` read
  as `if returncode == 0 or stdout:` survived all 379 cells (the total then), the golden call log,
  the 94 evidence tests and the selftest — a structured exit 4 whose stdout parsed reported MERGE-OK
  while the real gate fell back to the table and its operator error. Three cells now hand the
  structured read a non-zero exit *and* a parseable payload — a passing array (falling back to a table
  at exit 4 with `authentication failed`, exit 2 with the diagnostic preserved, and to an all-green
  `checks unreadable`), and, with `--allow-no-checks`, an empty array — and the mutation
  is registered (74 -> 75 mutations, 42 -> 43 anchored), so the matrix then ran 382 cells (375
  verdict + 3 stream + 1 sh-trim + 3 boundary). Separately, the *structured-only* wording of
  `--allow-no-checks` was wrong in Phase 6, the module docstring and this entry: alone the flag
  cannot authorise table-only evidence, but together with `--allow-table-only-checks` the table is
  authoritative and an empty one is accepted, so the documented boundary now matches the implemented
  and tested one.

- **Round-12 review finding: the check-result exits are covered, and the completeness of the cell
  dimensions is asserted.** Every round-11 non-zero structured-read fixture used exit **4** — not a
  check-result exit — so the narrower mutant `if returncode == 0 or (returncode in (1, 8) and
  stdout):`, trusting a parseable stdout only at the two exits `gh pr checks` uses for CI state,
  survived all 382 cells and the golden call log. Three cells now pair a structured exit **1** and
  **8** carrying a parseable payload (a passing array, and an empty one under `--allow-no-checks`)
  with a **non-green** fallback table, so the fallback verdict and its exact tally are asserted —
  BLOCKED `checks` (3/1/1/1) at exit 1, BLOCKED `checks pending` (2/1/1/0) at exit 8 — and the
  mutation is registered (75 -> 76 mutations, 43 -> 44 anchored). The class-closing fix is
  structural: every dimension the cells vary over — read source, structured exit code, table exit
  code, flag combinations, JSON shape, table shape, bucket, state, and the fixed
  `--verified-head`/`--gates-rc` pair — is declared as a constant list in the test file, and
  `dimension_problems()` asserts over the assembled `CELLS` that each declared value is represented
  by at least one cell — and by at least one *negative* (BLOCKED or ERROR) cell where the value has a
  verdict consequence — naming the missing value and dimension otherwise. Rounds 11 and 12 both
  slipped through as a value of a declared dimension (a structured exit code) that no cell
  represented; this turns that class into a loud failure. The matrix then ran 385 cells (378 verdict
  + 3 stream + 1 sh-trim + 3 boundary) over 9 declared dimensions.

- **Round-8 review finding: the subprocess boundary pins the repository it forwards.**
  Both boundary fakes accepted `cwd` and ignored it, and every `gh` argument was the same whichever
  directory was passed, so dropping `cwd=repo` at a call site — or replacing `cwd=cwd` inside
  `sh_raw()` with `cwd=None` — left all 376 cells (the matrix total then), the 94 review-evidence
  tests and the 68-fixture selftest green while the child inspected the caller's repository instead
  of the one `--repo` named, invalidating the evidence the gate exists to collect. The matrix gains a
  **boundary dimension** — `boundary-repo-gh-cwd` (`gh` must run in the working directory `--repo`
  names) and `boundary-repo-git-flag` (`git` must carry the same directory in argv as `-C <path>`),
  each driven from a directory distinct from the runner's against a fake that records what
  `subprocess.run()` actually received, and the fingerprint of the hole is that only the *boundary*
  cells flip.
  `RealSubprocessBoundaryTests` gains a recording run over the whole gate and a probe that runs a
  **real** child and asserts the directory it reports — one assertion that covers the forwarded
  directory, text mode and captured output at once. Both surviving mutations are registered in the
  catalogue (63 -> 65 mutations, 31 -> 33 anchored). This is the only relied-on obligation of that
  shape besides the repository: the gate passes no `env=` (its docstring states "Environment:
  none"), so no test pins an environment the gate does not use. The `gh` argv was **not** pinned:
  the cells branch on `cmd[:3]` and on the presence of `--json`, so a dropped `str(pr)` or a trimmed
  field list is invisible to them — round 9 closes that with the golden call log below.
- **Round-9 review findings: the whole forwarded call surface is pinned mechanically, not case by
  case.** Round 8 added the boundary dimension, but two holes of the same family remained, both
  invisible to every cell, every evidence test and the selftest. First, the boundary cells all drove
  a *successful* structured read, so the **table-fallback** call site
  (`sh_raw(["gh", "pr", "checks", str(pr)], cwd=repo)`) was never reached and dropping its `cwd=repo`
  survived the whole matrix — with the requested repository pending and the caller's green, the
  baseline blocked with `checks pending` while the mutant merged. Second, the disk assertions
  dispatched on prefixes (`cmd[:3] == ["gh", "pr", "checks"]`, `"--json" in cmd`) and on path
  membership (`repo in cmd`), so dropping `str(pr)` from the structured argv survived — real `gh`
  then reads the *current branch's* PR — as did `["git", "-C", repo, ...]` -> `["git", repo, ...]`,
  where the path is still in argv but Git no longer has a valid repository selection. The matrix now
  exercises the fallback read at the boundary (`boundary-repo-gh-fallback-cwd`), requires that call
  to have happened with the repository directory, asserts the **complete** check-command shape — the
  structured `gh pr checks <pr> --json name,state,bucket` or the fallback `gh pr checks <pr>`, for
  the requested PR — on both read surfaces, and asserts the adjacent `["-C", <repo>]` pair for every
  `git` call. The class is closed by construction with a **golden call log**: every
  `subprocess.run()` invocation the gate issues while a cell drives `main()` is recorded as
  `(argv, cwd, has_env)` — normalised only by folding the named repository onto `<repo>`; nothing the
  gate relies on is dropped — and the distinct set is compared with an **8-entry snapshot committed
  in the test file** (10 entries after round 10), one entry per distinct call with the reason it is
  there. Any change to a command, an argument, a flag, the PR number, the repository pair or a call's
  working directory, or any new call, fails with the added or removed entry spelled out, and the
  failure tells the operator to review the gate diff and update the snapshot deliberately — a blind
  paste-back would turn "the gate invokes something new" into "the test agrees with the mutation".
  `evaluate_with_calls()` runs the comparison, so the mutation harness exercises it per mutant as
  well: a mutation that trims the `gh pr view --json` field list, which no cell names, is caught by
  the log alone. Six mutations are registered (65 -> 71 mutations, 33 -> 39 anchored), and the matrix
  ran 376 cells after that round (one more boundary cell).
- **Round-10 review findings: the evidence reads' continuation pages and `sh()`'s trimming are
  pinned, and the unexercised paths become a work list.** Both evidence readers paginate, and every
  fake handed back a single terminal page — 100 comments then a stop, or `hasNextPage: false` — so
  neither continuation rule was exercised. `fetch_issue_comments()`'s `if len(batch) < 100: return`
  read as `<= 100` stops at a full page before the page 2 that carries the machine-review marker, and
  `fetch_review_threads()`'s `cursor = page.get("endCursor")` read as `None` stops the thread loop
  before the page 2 that carries an unresolved thread; each turns `BLOCKED` into `MERGE-OK` once the
  blocking evidence lives on page 2, and both survived all 376 cells, the golden log, the 94
  evidence tests and the selftest. The matrix now serves multi-page evidence (`comment_pages`,
  `thread_pages`) and drives two cells whose **page 2 is what changes the verdict** — a marker on
  comment page 2 and an unresolved thread on thread page 2 — and the golden call log grows to 10
  entries so it covers the comment page-2 read and the cursor-carrying GraphQL request. Separately,
  every fake fed the gate a child that printed exactly `feature`/`HEAD` with no trailing newline, so
  `sh()`'s `stdout.strip()` never had to remove anything and deleting it survived everything; a real
  child prints `feature\n`, which `resolve_head()` would compare against `headRefName` and report as
  `head not verified` for a branch that did verify. A new `ShCell` probe asserts the value `sh()`
  returns from newline-terminated output, against the literal. Three mutations are registered (71 ->
  74, 39 -> 42 anchored), and because four rounds each found an unexercised path rather than a
  defect, the increment also adds `tests/COVERAGE_BACKLOG.md`: an ordered work list of the paths in
  `pr-merge-check.py` these artefacts still do not pin — a GraphQL `errors` payload read as an empty
  thread list, a non-array comment page read as no comments, `main()`'s `--json` contract and usage
  exits, a `hasNextPage` page that returns no cursor, the composed human lines other than `checks:`
  and `verdict:`, the malformed `gh pr view` payload, the `--gates-note`/`--gates-rc` plumbing, a
  slash-less `gh repo view` name, and the unreachable `offline` parameter — each with the
  regression's effect on a verdict and the smallest fixture that would pin it.
- **Round-7 review findings: only a check-result exit is CI data, and both opt-ins together still
  cannot forgive a non-green read.** `gh pr checks` reports CI state through exactly two exit codes —
  1 (a check failed) and 8 (a check is pending). The table fallback accepted *every* non-zero exit as
  data once the parsed table was not all green, so an operator error — gh's documented 2
  (cancellation) and 4 (authentication), or a signal's negative code — was laundered into
  `verdict: BLOCKED: checks pending` (exit 1) with stderr discarded, hiding an interrupted or
  unauthorised read behind the gate's own exit-2 operator-error contract. `fetch_checks()` now
  accepts only `1`/`8` as table data and raises `GateError` (exit 2) for any other non-zero exit,
  preserving that exit code and the diagnostic in the one-line message. `--allow-table-only-checks`
  together with `--allow-no-checks` is still two narrow opt-ins, not a bypass: the matrix now pins
  both flags against non-green JSON **and** non-green table evidence, where a mutant that skipped the
  non-green branch when both flags were set previously reported MERGE-OK over a pending run. And
  because `gh` check names are not unique identifiers, the matrix pins row retention as a family —
  two rows that differ only by verdict, under a repeated name, an empty name, a whitespace-only name
  and a printed column name, in both orders and on both surfaces — where a mutant that indexed
  structured rows by name previously collapsed two rows into one and reported MERGE-OK over a failing
  run. All three mutations are registered in the catalogue.
- **The merge gate could not be run while CI was in flight.** `pr-merge-check.py` asked `gh pr
  checks --json name,state,conclusion`; gh 2.103 removed `conclusion` (`Unknown JSON field:
  "conclusion"`), so it failed and fell back to the table, whose non-zero exits — 8 while a check is
  pending, 1 when one failed — reached `sh()` and ended the gate at **exit 2**. `fetch_checks()` now
  reads `--json name,state,bucket`, mapping gh's grouping to the tool's vocabulary:
  `pass`/`skipping`/`neutral` ok, `fail`/`cancel` failures, anything else — including `pending` —
  pending. With `--json` gh exits 0, an unfinished run as a `"bucket":"pending"` row, so the bucket
  mapping is the mechanism for a pending run. The non-zero table branch is the `gh < 2.103`
  fallback, where a parsed table is data too: an unfinished run reports `checks: N total, M ok, P
  pending, F failing` and verdict `BLOCKED: checks pending`, so the operator re-runs. Unparseable
  output raises and exits 2. A malformed `--json` array — a non-object row beside a passing one, or
  only non-objects — also exits 2 rather than dropping the bad row: `--allow-no-checks` forgives a
  PR with zero check runs, never an unreadable list. The table fallback no longer skips rows by a
  `NAME` prefix — that dropped checks named e.g. `NAME-required` and could report MERGE-OK over a
  failing run; gh's column header is now recognized as exactly the five printed column names in
  print order (`NAME STATUS ELAPSED URL DESCRIPTION`), because matching them as an unordered set
  accepted `STATUS\tNAME` as a header and let a row whose verdict word was unknown *vanish* under an
  all-green remainder; and a comparison that stripped empty fields and uppercased before comparing
  made two more data rows indistinguishable from the header — `NAME\t\tSTATUS\tELAPSED\tURL\t
  DESCRIPTION` (an empty field) and `name\tstatus\telapsed\turl\tdescription` (lower case) — so the
  row vanished and only the passing remainder counted. The header comparison is now exact: the five
  printed column names, in print order, with the field count, the empty fields and the case
  preserved. Every other line — a permutation of the column names, a partial header, an empty-field
  row, a lower-cased row, a check named after a column — is a row, and a row whose verdict word is
  unknown blocks. Header recognition and the field split both read the **original** line: stripping
  the whole line first erased a field boundary, so a row carrying a leading empty field, and the
  five-column header carrying one extra trailing tab, collapsed onto the exact header and vanished,
  leaving an all-green remainder to report MERGE-OK. Only a whitespace-only line is now detected
  through a strip, and each data field is normalised on its own. The verdict words are one declared
  `CHECK_VOCABULARY` (`pass`/`skipping`/`neutral` ok, `fail`/`cancel` failures, `pending` pending,
  plus the words earlier revisions accepted) rather than two hand-kept maps, and
  `tests/gh_checks_fixtures.py` holds the `gh pr checks` table and
  `--json` output captured live from three open PRs — one with a pending run, one failing, one
  finished — so the vocabulary is read from the tool rather than remembered. A non-zero exit is also
  evidence the read was incomplete, so an *all-green* parsed table under one — a truncated row that
  vanished, or a command error beside passing rows — now exits 2 instead of reporting MERGE-OK; only
  a successful read of zero check runs is the empty state, and
  only `--allow-no-checks` accepts it. The class-closing rule ends the whole family of fail-opens
  this increment produced, all of which came from the human table fallback authorising a merge: a
  **table-only read may never produce MERGE-OK**. When the structured read did not produce the rows,
  the parsed table is *advisory* — a non-green row blocks as before, and an all-green or empty table
  blocks too, with reason `checks unreadable` and **exit 1** (a verdict about unverifiable evidence,
  not an operator error, so not exit 2). `--allow-table-only-checks`, named in the module docstring
  and in Phase 6, is the explicit opt-in that restores the table's authority for an operator whose
  gh cannot do `--json`; the default fails closed, and the opt-in bypasses neither the exact-header
  rule nor the unknown-verdict rule. The zero-check-runs block, `--allow-no-checks`, the marker
  schema and the `--gates-rc`/`--verified-head` clauses are untouched: pending is never green.
- **Tests**: `tests/test_review_evidence.py` gains `CheckFetchTests` and `CheckFetchCliTests` — the
  requested JSON fields, the surface label each read carries (`json` authoritative, `table`
  advisory), the bucket mapping (including an unknown bucket, which must stay pending even when the
  raw `state` reads `SUCCESS`), a pending table at exit 8 and at exit 1, unparseable output,
  malformed check rows at exit 2 with and without `--allow-no-checks`, the empty fallback table with
  a zero exit in all four flag combinations (table-only: neither flag and `--allow-no-checks` alone
  block `checks unreadable`, the table opt-in alone blocks `no checks`, and only both flags together
  merge), a missing gh binary at exit 2, the non-JSON and non-list-JSON fallbacks, a table-only green
  read blocking with `--allow-table-only-checks` restoring it, the opt-in unable to bypass the header
  or unknown-verdict rules, and `main()`'s exit code plus verdict for each — plus
  `RealSubprocessBoundaryTests`, which patches `subprocess.run()` only, keeping `sh()`/`sh_raw()`
  real: the exit code and both streams are forwarded verbatim, and a non-zero exit never becomes an
  empty-but-valid check list — 42 -> 94 test methods. The shipped `--selftest` gains the bucket
  vocabulary (a recognized raw state under an unknown bucket stays pending), its tally, the table
  rows whose names begin with `NAME`, the unordered and partial headers that used to vanish, the four
  header-shaped data rows a normalising comparison dropped (an empty middle field, a lower-cased
  row, a leading empty field and the header with a trailing one) with their tallies, the captured
  pending row, and one fixture per declared table verdict with the whole vocabulary's tally
  (30 -> 68 fixtures).
- **The check-fetch surface is pinned by two self-verifying artefacts** rather than hand-picked
  cases. `tests/test_verdict_matrix.py` declares, test-side and literally, the meaning of every
  vocabulary token (`DECLARED_VOCABULARY`) and asserts the gate's `CHECK_VOCABULARY` matches it token
  by token; the cells derive their expectations from that declaration, never from the gate, so a
  reclassified token — or a swap of two tokens' meanings, the shape that stayed invisible while the
  matrix read the artefact for what was correct — fails loudly. It enumerates the closed input space
  — JSON shape x fallback table shape x exit code x `--allow-no-checks` x the table-only opt-in,
  with all four combinations of the two opt-ins pinned for an empty table so neither can stand in for
  the other — and *generates* the rest: one cell per declared `CHECK_VOCABULARY` entry (on the table
  surface with and without the opt-in) and the bucket x state dimension from the raw state vocabulary
  gh reports, with each expectation computed from the invariants (fail closed; the bucket governs;
  pending and failing block; a table-only read may never authorise; the opt-out forgives a
  zero-check read, and the two opt-ins are independent — the table opt-in alone makes an empty
  table the zero-check state, which only `--allow-no-checks` forgives). Every cell drives `main()`
  with `subprocess.run()` mocked and compares
  the **complete** verdict line plus the printed `checks:` tally — and, where a cell names them,
  its exact stderr line list, no line beside them — so a failing read cannot pass as a
  pending one (`verdict: BLOCKED: checks` is a prefix of `verdict: BLOCKED: checks pending`) — 390
  verdict cells + 3 stream cells + 1 sh-trim cell + 3 boundary cells (397 cells) over 9 declared
  dimensions, plus
  the 10-entry golden call
  log that pins every `subprocess.run()` invocation the gate issues. `dimension_problems()` asserts
  that every value of every declared dimension is represented by at least one cell — and by at least
  one negative cell where the value has a verdict consequence — so a future dimension value cannot be
  silently unrepresented, and `cross_surface_exit_problems()` fails on an exit category the cells
  exercise on one read surface but not the other (round 13's gap, now a hard failure). The captured
  live output in
  `tests/gh_checks_fixtures.py` is a matrix input as well: a value gh prints that the declared
  vocabulary does not know fails the matrix instead of reaching the gate as an unknown token.
  `tests/mutate_verdict_matrix.py` applies 90 in-memory mutations of the module — 58 anchored plus
  two generated per declared vocabulary entry, reclassifying that token into every other
  classification — and requires each to flip at least one cell (or change the golden call log),
  naming the survivor loudly if one does. Both run in CI. The paths the artefacts still do not
  pin are queued, by consequence, in `tests/COVERAGE_BACKLOG.md`, which also keeps the gaps already
  found and closed.

## [0.1.61] — 2026-11-14

### Added

- A portable pinned-snapshot catalog measurement helper and regression tests distinguish
  trimmed SKILL.md bodies from complete files and exclude fenced pseudoheadings. The baseline
  split predicate selects 13 skills; sanitized evidence records input/report hashes and all findings.

### Changed

- Revised the catalog plan after simplify/code-review findings: withdraw the five false dead-path
  claims and retain them as scoped positive fixtures; correct test-presence, targets, registry,
  code-size and body-size measurements. Claims that kind is dead or runtime targets are enum drift
  are withdrawn; the plan cites the checker code that refutes them, without removing that code.
- Keep explicit kind/R2/R7 and role-aware routing, including the mechanism must_pick prohibition.
  Discovery uses named shell patterns, covered-child accounting, explicit Paseo/Vitest package
  reconciliation, tested result/skip protocols and complete fault evidence before deleting CI commands.
- Separate universal static syntax from safe bounded CLI-help remediation and dependency-tier
  behavior tests; preserve every split migration/refusal/install/rule-removal evidence requirement.
  Attribute audit conclusions instead of claiming unverified independence or host automation.
- Bumped shared skill/catalog version from 0.1.60 to 0.1.61 after integrating the machine-review PR.
  This is a corrected implementation plan, not execution of its future refactor phases.

## [0.1.60] — 2026-11-14

### Added

- GDD's `review-evidence.py` generates a PR comment from the exact completed UTF-8 report file,
  with explicit full head, model, provider, and findings flags. Shared `machine_review.py` embeds
  the entire report and hashes its original bytes without newline or Unicode normalization.
- Offline schema/mutation, Unicode/CRLF, hash-tamper, malformed JSON/type, newest-evidence,
  custom-marker, real CLI file roundtrip, and full merge-gate integration regressions run in CI.

### Changed

- `pr-merge-check.py` defaults to provider-independent `machine-review-state:v1` and requires
  completed, clean evidence with an exact full 40-hex current head, nonempty model/provider,
  nonempty UTF-8 report, and matching SHA256. Abbreviated SHAs and status/SHA-only evidence no
  longer pass. Custom markers retain the same schema; malformed newest evidence blocks older
  clean evidence, and the explicit no-review opt-out applies only when no selected marker exists.
- Restored the documented local-gates clause: absent `--gates-rc` now blocks instead of merely
  displaying `UNKNOWN` while allowing an otherwise green PR. CI, PR-state, verified-head, and
  unresolved-thread clauses remain independent of the machine-review verdict.
- Replaced stale hosted-bot request instructions with an explicitly provider/model-pinned
  headless review lane, configured Responses-route requirements for GPT-family endpoints,
  full-report evidence generation, exact PR-comment readback, head rechecks, and finding/thread
  dispositions. No login, credentials, services, runtime configuration, or model defaults are changed.
- Custom-token evidence starts directly with the token, avoiding heading/delimiter collisions.
  The reference lane rejects fuzzy-only registry matches and verifies actual resolved model/provider
  and Responses transport from a fresh runtime session receipt before stamping provenance.
- `review-receipt.py` validates explicit lane API IDs and transport independently of model spelling;
  all supported Responses adapters are accepted when declared, while namespaced models cannot bypass
  that requirement. Failed, aborted, truncated or incomplete final assistant receipts block the lane;
  Unicode separators inside JSON strings are preserved by LF-delimited receipt reading.
- Bumped the shared skill/catalog version from `0.1.59` to `0.1.60`.

## [0.1.59] — 2026-11-14

### Added

- An opt-in native Paseo launcher, `skills/gdd/scripts/adapters/paseo-run.py`, implements the GDD
  launcher contract with daemon-backed agents and a detached artifact monitor. Runs retain
  `backend: paseo`, `session_id` / `agent_id`, polled state, and answer artifacts. Missing state or
  agents, an unreachable daemon, and unknown daemon states never count as success.
- Optional `paseo-plugins/gdd-run-observer` source with clean-checkout install/test instructions,
  trust boundaries, disable/removal instructions, and an HOA integration guide. The read-only
  observer is not a launcher and is never auto-installed.

### Changed

- The native Paseo detached monitor retries refresh-claim contention indefinitely instead of
  exiting after 30 seconds while a permitted 60-second CLI call still holds the claim. Only
  terminal state or a finalized marker resolves its wait; contention preserves the published
  observation. A real 33-second stub regression covers monitor liveness, finalization, and the
  file-only reads used by `gdd.py stage --wait`.
- Unresolved native Paseo runs keep reserving their worktree through offline status refreshes
  and monitor loss without disguising `unknown` as `running`; confirmed terminal outcomes or
  deletion release the reservation. Headless run-state handling is unchanged.
- Observer metrics stay unavailable for lifecycle-only event streams instead of displaying
  invented zero turns, tool calls, and cost; the counter source reflects actual measurements.
- Observer native Paseo lifecycle rows retain the adapter's `at` timestamp and both `state` and
  `status` in the existing bounded `detail` field. Running, outage, failure, and completion
  transitions remain distinguishable and advance `lastEventAt` without changing the RPC schema.
- Observer counters recount retained events in the same list, follow, or detail scan after the
  launcher atomically replaces `events.ndjson`, instead of briefly returning null metrics.
- Preserved native Paseo cwd provenance failures across refreshes until inspect verifies the
  requested directory. Observer counters now share per-run in-flight updates, retain split NDJSON
  lines without rereading buffered bytes, and keep complete UTF-8 events in detail/follow tails.
- Documented explicit transport selection through `GDD_LAUNCHER`: bundled `omp-run.py` remains the
  default; `paseo-run.py` requires a reachable daemon, with no reachability-driven substitution.
  Native provider/thinking overrides leave daemon defaults intact when unset. CLI 0.15.4 answer
  retrieval uses `paseo logs <id> --filter assistant_message --tail 1`, deliberately without
  `--json` because logs returns rendered text, rather than inventing an inspect answer field.
- Added deterministic JSON-argv `PASEO_BIN` configuration for Windows multiline prompts; batch
  shims refuse unsafe prompts instead of truncating them. Native dispatch scrubs verified ambient
  caller/workspace identity variables so the explicit stage cwd controls placement.
- Native `kill` requires a confirmed hard-delete receipt, not a turn interrupt. It preserves
  cached answer text and appends deletion evidence without changing finalized outcomes.
- Recorded Windows/WSL aggregate verification (83 tests each, exit 0; three Windows skips and
  four WSL skips) and observer plugin tests (45 passed, one skipped, exit 0), plus a corrected Windows native
  multiline daemon smoke, separate from inherited headless evidence. Documented WSL tmux's
  native-filesystem temp-directory requirement after DrvFS rejected unsafe permissions.
- Bumped the shared skill/catalog version from `0.1.58` to `0.1.59`.

## 2026-11-14 — the X engine's default names a model the proxy still serves

An `x` search that passed no `--model` died with `HTTP 400 … the selected model could not
be resolved`: the built-in default `grok-4.5` is no longer among the models the proxy
serves, which now lists `grok-4.6` and `grok-4.7`. The default is `grok-4.7` now, and the
skill's default table and the per-engine default test say the same thing. The
`GHC_SEARCH_MODEL_X` override and the gpt engine are unchanged.

## 2026-11-14 — the delivery loop's launcher stops being bash-only

The launcher was `skills/gdd/scripts/adapters/omp-run.sh`: bash, `setsid` (or `tmux`) and a POSIX
`python3`. On Windows the loop could not run at all, and macOS ships no `setsid` either, so it needed
`--backend tmux` there. The contract now has a cross-platform implementation, and `gdd.py` defaults to it.

- **`skills/gdd/scripts/adapters/omp-run.py`** (new, stdlib Python 3): the whole contract — `start`,
  `list`, `status`, `result`, `answer`, `tail`, `kill` — with the same run-directory artifacts, the same
  bounded event log (`adapters/events-writer.py` is reused, not reimplemented), the same stale recovery
  (`failed`, exit `-1`, `stale_recovered: true`, idempotent, never over a `finalized` marker) and the
  same ledger row. Detachment is `start_new_session=True` on POSIX and
  `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP` on Windows.
- **The Windows console rule is measured, not asserted.** Same launcher, only the creation flags
  differing: with `DETACHED_PROCESS` the run has *no* console and the first console-subsystem process
  below it allocates a **visible** one (the flash, once per tool command); with `CREATE_NO_WINDOW` the
  run and its descendants share one console that has no window at all. `state.json` records both halves
  — `spawn` (the flags requested) and `detach` (what the run observed: console, console process count,
  window, window visibility on Windows; session/process-group leader and controlling terminal on POSIX)
  — and the suite asserts them against each other.
- **`kill` works where signals do not.** The adapter writes a `stop` control file the run polls, waits
  for the run's own finalizer, and only then escalates to a process-group TERM/KILL (POSIX) or
  `taskkill /T /F` (Windows). A stopped run ends as `killed` with exit `143` on both platforms, instead
  of only being discovered dead by the next `status`.
- **`skills/gdd/scripts/gdd.py`**: a `.py` launcher is spawned through the current interpreter on
  Windows — `CreateProcess` cannot execute a `.py` file at all — and with `CREATE_NO_WINDOW`, so a
  dispatch flashes nothing either. POSIX spawns exactly as before, and `DEFAULT_LAUNCHER` is the `.py`
  adapter.
- **`skills/gdd/scripts/tests/test_omp_run_python.py`** (new): stdlib `unittest`, so it runs where the
  bash suites cannot. A stub agent CLI emits OMP-style NDJSON; the suite covers start → settled run,
  answer extraction, the exit-code mapping, stale recovery (once), `kill` through the stop file, the
  event bound with a non-zero `events_dropped_bytes`, argument passthrough, the detachment evidence
  above, the Windows `os.replace` retry, and the `tmux` backend on an isolated socket. 34 tests by the
  end; the `tmux` one skips where tmux is absent. One drives `gdd.py stage --wait` through the bundled
  default launcher into a temp repo, so the dispatch path itself — not just the adapter — is pinned; the
  rest pin what an adversarial review found: a second `start` over a live claim, a finalizer that died
  before its marker, a forced stop recorded as `failed`, a tool that outlives the agent, and the event
  bound held under a live reader.
- **`skills/gdd/references/transport.md`**: a platform matrix with the evidence for every row, the
  adapter's own keys (`OMP_BIN`, `OMP_RUN_ROOT`, `OMP_LEDGER`, `OMP_RUN_EVENTS_MAX_BYTES`,
  `OMP_RUN_START_GRACE_SECONDS`, `OMP_RUN_DRAIN_TIMEOUT_SECONDS`, `OMP_RUN_STOP_WAIT_SECONDS`) and the
  two platform rules: one hidden console on Windows, and never a
  Windows launcher from inside a WSL2 distro — interop is asymmetric, so `start` warns when a distro is
  about to launch a `/mnt/<drive>/…` or `.exe`/`.cmd` agent.
- **`adapters/omp-run.sh` stays** the POSIX reference adapter, the one with the attachable `tmux`
  backend, and its two bash suites are unchanged. The forwarder in `omp-headless-orchestration`
  resolves the bundled `.py` adapter first so manual and dispatched runs still share one code path.
- Also: `os.replace` of `state.json` now retries on Windows (`WinError 5` when any process holds the
  file open — a plain `status` poll was enough to kill a starting run), the selftest exercises the
  bundled adapter's contract and its default in `gdd.py`, and CI runs the new suite.
- **`skills/gdd/scripts/watch-pr-checks.py`** (new, the loop's other bash-only tool): the CI poller
  ported with the same semantics — bounded polls, the under-60 s infra rerun, a `MERGEABLE CLEAN`
  requirement before it reports green, exit 0/1/2/3, every poll in `ci-watch-<head7>.log`. Its
  intervals are configuration now (`WATCH_POLL_SECONDS`, `WATCH_FAST_FAIL_SECONDS`,
  `WATCH_RERUN_WAIT_SECONDS`, `GH_BIN`) instead of literals, which is also what lets
  `scripts/tests/test_watch_pr_checks.py` drive the whole state machine against a scripted `gh` in
  seconds. `watch-pr-checks.sh` stays as the POSIX twin.

## 2026-11-13 — retired names stop being headings

`notes-to-prd`, `plan-to-issues` and `arch-improvement-plan` kept their pre-rename titles as the H1
(`# to-prd`, `# to-issues`, `# improve-codebase-architecture`), so a reader following the old name landed
on a document that still called itself that. The headings now match the skill names, which is what makes
a rename finished rather than merely staged.

The three host copies the same names came from are retired on the host side (backup kept).

## 2026-11-13 — batch 2 closes the port list: design-md, find-nearby, whisper

The rest of the A2 handover. `design-md` (Google's DESIGN.md token spec, with its starter template),
`find-nearby` (with `scripts/find_nearby.py`) and `whisper` (with `references/languages.md`) move into
the catalog under its schema; host-only companions in their prose are rephrased so nothing dangles.

The handover's ten items resolve as seven ports and three duplicates: `to-prd` and `to-issues` are the
older names of `notes-to-prd` and `plan-to-issues`, and `improve-codebase-architecture` is a 13-line
stub whose description `arch-improvement-plan` already carries.

## 2026-11-13 — four research skills join the catalog (A2 batch 1)

`official-document-verification`, `research-stream-consolidation`, `review-revision-candidates` and
`rss-feeds` were running from the host with hub-style frontmatter. Their bodies are now in the catalog
under its schema, and the references that pointed at skills nobody can install
(`research-control-record-repair`, `reddit-reading`, `blocked-page-recovery`) are rephrased.

Two of the ten skills in the same handover, `to-prd` and `to-issues`, are the older names of
`notes-to-prd` and `plan-to-issues` — not ports.

## 2026-11-13 — the round caps become mechanical, and a gate exit stops meaning "red"

`SKILL.md` said `implement`/`simplify`/`review` run at most twice. Nothing enforced it: `stage`
dispatched regardless, and the ledger's `rounds_simplify`/`rounds_review` columns were `-` in every
row of a 36-row ledger, so a new session could neither read the count nor be stopped by it.

- `budget_problem()` + `ledger_rounds()` (pure): `stage` counts the ledger rows for this repo+goal+stage
  and refuses the third run with exit 3; `--over-budget` is the explicit override, and every dispatch
  writes its own rounds value.
- `02-verify.md`: a non-zero gate exit does not say *why*. Three consumer repos flatten "tool missing",
  "process killed" and "code regressed" into the same `exit 1`. The phase now asks for prerequisite
  markers, signals/OOM and a toolchain `PATH` in the same subshell before a `fix` round is dispatched.
- `06-merge.md`: the merge gate is `<gdd-skill>/scripts/pr-merge-check.py`, not a repo-relative path
  that no consumer repo has.

## 2026-11-13 — three live host skills flow back into the catalog

`hermes-models`, `hermes-updates` and `hermes-context-file-loading` had been running from real
directories in the host for weeks while the catalog kept the earlier port. The host copies are the ones
edited daily (Chinese trigger tables, the routing-audit rules, several new failure cases), so the
catalog was quietly behind: `install_host_skills.py --check` reported all three as drifted and refused
to re-link them.

- Bodies now come from the host; the frontmatter schema stays hoa's (the checker owns it).
- `hermes-models` gains `references/fleet-cutover.md` and `scripts/audit-routing-inventory.py`; every
  changed reference (`config-drift*.md`, `custom-providers.md`, `delegation-routing.md`,
  `model-endpoint-matrix.md`, `model-switching.md`, `provider-metadata-audit.md`, `cases.md`,
  `install-layout.md`, `upgrade-*.md`, `maintenance-window-recovery.md`,
  `update-execution-and-runtime-state.md`, `auditing-instruction-files-workflow.md`) and its scripts
  and template come across too.
- Scanned for host-private literals before landing: no home paths, handles, ids or keys in any of the
  three.

## 2026-11-13 — the ledger gets its landing row, and the protocol loses two phantom commands

Field audit of four consumer repos (`anc`, `symmetry`, and two others) against
`~/.local/state/gdd/ledger.tsv`: 36 rows, **zero** `verify`/`review`/`gates`/`pr`/`merge`/`done`
entries, `pr`/`rounds_*`/`findings` columns empty throughout, and four goals whose recorded `head_sha`
was the tree *before* the final stage. More than 80% of merged PRs were absent from the ledger.

- **`gdd.py close --repo R --goal G --pr N`** (new): writes the landing row — `stage=done`, the PR, the
  merged head. It is the row the operator stopped writing by hand, which is why a new session read every
  shipped goal as still in `fix`. `07-ledger.md` now says to write it in the same breath as the merge.
- **`--wait` backfills the head**: an authoring stage (`implement`/`apply`/`fix`) now records the
  post-run `rev-parse HEAD` instead of the pre-run SHA (`note` gains `head=<sha7>`). Report-only stages
  keep the head they were given: the checkout may have moved on, and the reviewed SHA is the fact.
- **`gdd.py scope`** (new): prints the resolved `worktree-scope.py`, resolving `GDD_WORKTREE_SCOPE`
  through the same config chain as every other key — the phase docs call it, so a value in
  `$XDG_CONFIG_HOME/gdd/config.yaml` counts, not just an exported variable.
- **Dispatch gate** (new, pure and unit-tested): `implement` is refused when no contract resolves (it
  printed `-` and dispatched anyway), when the contract is archived, when its header says
  `Provisional`/`superseded`/`completed`, or when the worktree is dirty; `simplify`/`apply`/`review`/
  `fix` are refused when `base == head` (empty range). `--force` overrides; `GDD_DISPATCH_GUARDS=off`
  exists for the selftest fixtures.
- **Two phantom commands removed from the protocol**: `worktree-scope.py` is invoked as
  `${GDD_WORKTREE_SCOPE:-../delegated-work-acceptance/scripts/worktree-scope.py}` (a bare command made
  Phase 1 a `command not found` for anyone who installed `gdd` alone), and `python scripts/version.py
  check-merge` is now the profile-declared merge-time gate — it exists in `hoa` only, and writing it as
  universal made all four consumer repos silently skip Phase 6.
- **Tests**: `tests/test-dispatch-guards.py` (13 cases: empty/archived/provisional/dirty/empty-range/
  force/state-header) runs inside `run-gdd-selftest.sh`, which is now 86 cases.

## 2026-11-13 — the merge gate stops accepting "no checks"

- **`skills/gdd/scripts/pr-merge-check.py`**: `evaluate_checks()` returned `pass = pending == 0 and
  failing == 0`, so a PR with **zero check runs** — a `CONFLICTING` PR, for which GitHub dispatches no
  workflow at all — printed `MERGE-OK`. An empty list is now a block with reason `no checks`; accepting
  that state takes an explicit `--allow-no-checks`, for a repo that genuinely has no CI.
- **Same gate, two truncations**: `reviewThreads(first:100)` never followed `pageInfo`, so the 101st
  unresolved thread was invisible; issue comments came from `gh pr view --json comments`, which truncates
  on a large PR. Both are paginated now, and the bot marker's `commit_sha` goes through the file's own
  `same_sha()` (>= 7 chars) instead of `startswith`, which accepted a 4-character prefix.
- **Tests**: `--selftest` covers `evaluate_checks` (empty, pending, failing, all-green, allowed-by-flag)
  and `same_sha` (exact, 7-char, short prefix, empty) — 19 -> 28 cases. `.github/workflows/ci.yml` now
  runs `test-omp-run-setsid.sh`, the default launcher backend, which had no CI coverage at all.

## 2026-11-13 — `gdd` controller + phase playbooks, four standalone entries

- **Monolithic `gdd` controller**: `goal-driven-delivery` → **`gdd`** (controller, ≤120 lines), with
  per-stage detail in `references/phases/*.md` playbooks rather than separate stage/mechanism skills.
  `GDD_*` keys, `scripts/gdd.py`, the ledger and the state directory are unchanged; only the config
  file moves to `$XDG_CONFIG_HOME/gdd/config.yaml`.
- **Standalone non-family skills**: among the eight candidate ports, four were falsified as separate
  skills and removed after folding their net-new rules into `gdd/references/` (`agent-run-acceptance`,
  `repo-gate-execution`, `unattended-pipeline-recovery`, `mechanism-propagation`); four ship as
  independent `entry` skills outside any `gdd-*` family: `measurement-campaign-evidence`,
  `project-phase-closeout`, `structural-validity-gates`, and `package-release-verification`.
  `subagent-driven-development` keeps its original name (`stage`) and `SDD_*` configuration keys, with
  an explicit boundary note against `gdd`'s single-run, no-commit stage protocol.
- **Contract graph**: `define-goal` produces `goal-contract` (consumed by `gdd`); `external:` gained
  nothing.
- **Rules**: `generalization-rubric.md` now admits `controller` and `stage` when every repo-specific
  gate, launcher, review bot and approval boundary is configuration — the old "atomic mechanisms only"
  line contradicted the four-layer contract CI already enforces.
- **CI**: the loop's own tests run in CI now (`run-gdd-selftest.sh` 85/85, `test-omp-run-stale.sh`
  7/7). They were local-only, so a broken launcher path or a stale `SKILL` constant could merge green.
- **Evals**: two routing cases for `gdd` (`route-contract-increment-to-gdd`, `route-explicit-gdd`).
- **README**: catalog counts removed from prose, per `rules/generated-means-generated.md`.

## 2026-11-11 — the reference launcher gets a second backend

- **`skills/goal-driven-delivery/scripts/adapters/omp-run.sh`**: the launcher no longer hardcodes tmux.
  `OMP_RUN_BACKEND` (or `--backend`) picks `setsid` (default, survives a dropped session) or `tmux`, and the
  chosen backend is written to `state.json` so `poll` and `kill` act on what actually started the run.
  Resolves the "run has no lock file" and "kill the wrong process group" pair in one place.
- **`skills/goal-driven-delivery/scripts/tests/test-omp-run-setsid.sh`** (new): drives a stub CLI through
  both backends — start, running, finalize, kill — 7/7. Existing selftest 85/85 and the stale-lock test 7/7
  still pass, including the case where a run recorded a pid but never wrote a lock.
- **`skills/goal-driven-delivery/references/transport.md`**: documents the two backends and how a caller
  chooses one, so the contract is written down next to the code that implements it.

## 2026-11-11 — `notes-to-prd` joins the catalog

- **`skills/notes-to-prd/`** (new): turn notes or an idea into a structured PRD draft. Ported from a private runtime: no machine path, no bot
  name, no model id, and the capabilities it names are the general ones. Chinese note: 把笔记或想法转成结构化 PRD 草稿.
  Targets `runtime-agnostic`; areas `work-management`; kind `entry`.

## 2026-11-11 — `plan-to-issues` joins the catalog

- **`skills/plan-to-issues/`** (new): break a PRD or plan into issue-level tasks with titles, bodies and labels. Ported from a private runtime: no machine path, no bot
  name, no model id, and the capabilities it names are the general ones. Chinese note: 把 PRD 或计划拆成 issue 级任务：标题、正文、标签.
  Targets `runtime-agnostic`; areas `work-management`; kind `entry`.

## 2026-11-11 — `ocr-and-documents` joins the catalog

- **`skills/ocr-and-documents/`** (new): extract text from PDFs and scans with pymupdf or marker-pdf. Ported from a private runtime: no machine path, no bot
  name, no model id, and the capabilities it names are the general ones. Chinese note: 用 pymupdf 或 marker-pdf 从 PDF 与扫描件里抽文本.
  Targets `runtime-agnostic`; areas `work-management`; kind `mechanism`.

## 2026-11-11 — `jupyter-live-kernel` joins the catalog

- **`skills/jupyter-live-kernel/`** (new): iterate on Python inside a live Jupyter kernel instead of restarting scripts. Ported from a private runtime: no machine path, no bot
  name, no model id, and the capabilities it names are the general ones. Chinese note: 在活的 Jupyter kernel 里迭代 Python，而不是反复重启脚本.
  Targets `runtime-agnostic`; areas `software-development`; kind `mechanism`.

## 2026-11-11 — `arch-improvement-plan` joins the catalog

- **`skills/arch-improvement-plan/`** (new): incremental architecture improvement: find boundaries, plan the migration, emit PRD plus tasks. Ported from a private runtime: no machine path, no bot
  name, no model id, and the capabilities it names are the general ones. Chinese note: 增量架构改进：划边界、给迁移计划、产出 PRD 与任务.
  Targets `runtime-agnostic`; areas `software-development`; kind `entry`.

## 2026-11-11 — `github-repo-management` joins the catalog

- **`skills/github-repo-management/`** (new): clone, create and fork repositories; manage remotes and releases. Ported from a private runtime: no machine path, no bot
  name, no model id, and the capabilities it names are the general ones. Chinese note: 克隆、创建、fork 仓库；管理 remote 与 release.
  Targets `runtime-agnostic`; areas `software-development`; kind `mechanism`.

## 2026-11-11 — `github-code-review` joins the catalog

- **`skills/github-code-review/`** (new): review a pull request: read the diff, post inline comments through gh or the REST API. Ported from a private runtime: no machine path, no bot
  name, no model id, and the capabilities it names are the general ones. Chinese note: 评审 PR：读 diff，用 gh 或 REST 发行内评论.
  Targets `runtime-agnostic`; areas `software-development,work-management`; kind `mechanism`.

## 2026-11-11 — `design-an-interface` joins the catalog

- **`skills/design-an-interface/`** (new): sketch a software interface or public API: signatures, OpenAPI snippet, usage examples. Ported from a private runtime: no machine path, no bot
  name, no model id, and the capabilities it names are the general ones. Chinese note: 设计软件接口或公开 API：签名草稿、OpenAPI 片段、用法示例.
  Targets `runtime-agnostic`; areas `software-development`; kind `entry`.

## 2026-11-11 — a run that never wrote a lock read as running forever

- **`skills/goal-driven-delivery/scripts/gdd.py`, `scripts/delivery-state.py`**: `omp-run.sh` records
  `pid` and `tmux` in `state.json` but writes no `lock` file, so `read_lock()` found nothing, the
  recorded `state: running` was trusted as-is, and a run that had already died kept reporting
  `running` until the 6h deadline — blocking the next stage. `effective_state()` now falls back to the
  launcher identity in `state.json` (`recorded_lock()`), in both the CLI and the state reporter.
- **`scripts/tests/run-gdd-selftest.sh`**: new case for a run with a recorded pid and no lock file;
  it must read `stale lock`, not `running`. Both scripts carried the same gap, and the new test caught
  the second copy.

## 2026-11-11 — the same shell expansion, one file further

- **`skills/skill-library-curation/references/skills-cli-installs.md`**: the provenance snippet passed
  `${SKILLS_HUB:-~/.agents}` into a quoted heredoc, so Python received the literal string and
  `expanduser()` could not make it a path — the verification command raised `FileNotFoundError`. The
  snippet now reads `SKILLS_HUB` from `os.environ` with the same fallback as the script it documents.

## 2026-11-11 — a skill library path that is not one machine's path

- **`skills/skill-library-curation`**: the shared skill store was hardcoded to `~/.agents`, so the skill
  only told the truth on the machine that wrote it. `SKILLS_HUB` (store), `SKILLS_ROOT` (what the runtime
  loads) and `SKILL_RUNTIME_CONFIG` are now documented in a Configuration table that points at the porting
  contract instead of restating it.
- **`scripts/upstream-freshness-check.py`**: `DEFAULT_LOCK` reads `SKILLS_HUB` from the environment and
  falls back to `~/.agents`. The previous value was `os.path.expanduser("${SKILLS_HUB:-~/.agents}/...")` —
  a literal string, so the documented default never applied.
- **`references/skills-cli-installs.md`**: provenance paths follow the same key.

## 2026-11-11 — the failure modes of a long stage run

- **`skills/goal-driven-delivery/references/run-failure-modes.md`** (new) collects five rules, each from a
  run that actually failed: a test must never be able to kill the process under test (`tmux kill-server`
  killed the stage that ran it); a hermetic test can pass for the wrong reason when the developer's machine
  has the binary it promised to stub; a crashed run silently blocks the next stage and deleting its `lock`
  does not clear it — recover with `<adapter> result <run>`; catching a broken sink is not enough when the
  interpreter still exits non-zero into a `pipefail` pipeline; and a recorded measurement whose producer and
  validator disagree is not evidence.
- `SKILL.md` links the new reference from the phase section.

## 2026-11-11 — a run log with a ceiling

- **`skills/goal-driven-delivery/scripts/adapters/events-writer.py`** replaces `tee` in the
  launcher's event pipeline: stdin lines are passed to stdout unchanged (the terminal keeps the
  whole stream) and retained in `events.ndjson` under a bound. Under the cap the file is
  byte-identical to the input; over it the file keeps the first lines (≤ 64 KiB, the session event)
  plus the most recent lines, with exactly one
  `{"type":"truncated","dropped_bytes":N,"dropped_lines":M}` line at the splice point. A sidecar
  `events.stats.json` carries `total_bytes`, `dropped_bytes`, `dropped_lines`, `retained_bytes` and
  `session_id`; the session id is also written atomically to `session.id` as soon as the event
  arrives. `OMP_RUN_EVENTS_MAX_BYTES` sets the bound (default 8 MiB); unset, empty, non-integer or
  non-positive values warn on the run's `stderr.log` and use the default, never unbounded. The
  writer exits 0 on truncation, file failure or a broken terminal pipe, truncates its log on start
  like `tee` (a replay in the same run directory replaces the stream instead of mixing two), and
  the `start` hint uses `tail -F` because compaction replaces the inode.
- **`adapters/omp-run.sh`** copies the writer into each run directory, pipes the agent through it
  under `pipefail`, seeds `session.id` for `--resume`, and recovers the session id from that sidecar
  first (scanning the first 64 KiB of the log only when it is absent). `state.json` and `status`
  report `events_bytes` (retained), `events_bytes_total`, `events_truncated` and
  `events_dropped_bytes`; `events_bytes` is no longer mistaken for the stream length.
- **Generated `finalize.py`** skips the marker rather than counting it, takes the session id from
  `state.json` → `session.id` → the retained stream, and labels stream-derived counters
  (`tool_calls`, `turns`, `cost_usd`) partial via `tool_calls_partial`, `turns_partial`,
  `cost_partial` whenever the stream was truncated. Run directories without a sidecar finalize as
  before, with zero truncation and totals equal to the retained file.
- **`references/transport.md`** states the four `events_*` fields the launcher contract now
  requires and adds the adapter-testing rule: a stage run is itself hosted in tmux, so tests use a
  stub `tmux` or an isolated socket and never `kill-server` / kill a session they did not create.
- **`tests/run-gdd-selftest.sh`** adds 21 checks: under-cap byte-identity, a replay replacing the
  log, over-cap head + one marker + tail arithmetic, invalid-cap fallback, a closed-terminal case
  (the writer exits 0 with a bounded, valid file and no shutdown re-raise when the reader goes
  away mid-stream), and an end-to-end stub-agent/stub-tmux run covering `tail`, `status`, `finalize`,
  terminal completeness and session recovery when the session event lies beyond the 64 KiB log
  head. Every adapter invocation that can reach tmux carries the stub `PATH`. Selftest 83/83.
- **Measured.** A stub agent emitted 33,249,020 bytes (240,003 lines) into the default 8 MiB cap:
  the run retained 8,453,877 bytes, dropped 24,795,212 bytes in 179,171 lines, kept a 65,405-byte
  head whose first line is the session event, and wrote one marker
  `{"type":"truncated","dropped_bytes":24795212,"dropped_lines":179171}`; the run directory is
  8,475,959 bytes against 33,249,020 for today's `tee` log, and the first 33,249,020 bytes of the
  pane were byte-identical to the input (sha256 `6e924715…`). A direct writer run at cap 262,144 on
  2,749,019 input bytes retained 327,426 bytes (≤ cap + 65,405 head), dropped 2,421,660 bytes, and
  its `state.json` four `events_*` fields matched the sidecar.
- `VERSION` 0.1.33, mirrored into every `SKILL.md` by `python scripts/version.py bump`.

## 2026-11-11 — the eval judge runs on a configuration

- **`evals/judge_trigger_evals.py`** no longer hard-codes a judge model or reaches another skill's
  private gateway client. Endpoint, model, effort and the optional credential resolve through
  `scripts/skill_config.py`: CLI flag → environment variable → `$XDG_CONFIG_HOME/evals/config.yaml`
  (fallback `~/.config/evals/config.yaml`) → documented default. The wire protocol is a plain
  OpenAI-compatible `POST <base_url>/chat/completions`; effort is sent as `reasoning_effort`.
  With no endpoint/model configured the script exits 2, prints `base_url`, `model`, `effort` and
  the config-file path, and never guesses. A malformed config exits 2 naming `path:line`.
- **Baseline record.** `--record` writes `evals/baseline.json` (`case_count`, `model`, `effort`,
  `passed`, `total`, `judge_endpoint_host`, `generated_at`, `per_case`) atomically, only for the
  full case set; an existing record is replaced only with `--force`. Before writing, the proposed
  record is validated with the offline gate's own rules: a run whose picks include transport errors
  or non-catalog answers cannot be represented in the accepted schema, so nothing is written, the
  existing baseline is untouched, and the script exits 2 naming the offending cases. A
  wrong-but-catalog pick is recorded as the failure it is. `evals/run_trigger_evals.py`
  stays offline and now rejects a record whose ids are unknown, whose pick names no catalog
  artifact, whose recorded flag disagrees with `pick ∈ must_pick` recomputed against the current
  case set, whose `passed` is not the sum of its rows, or whose `case_count`/`total` do not
  describe the current suite. A missing record is reported and allowed until the first explicit
  `--record` run.
- Added **`evals/test_judge_trigger_evals.py`** (31 tests): precedence flag > env > config >
  default, the unconfigured exit-2 path, malformed config, an OpenAI-compatible
  chat-completions stub on `127.0.0.1`, non-catalog replies and per-case network failures, the
  baseline schema/overwrite rules, refusal to replace a baseline with an unrepresentable run, and
  every baseline inconsistency the CI gate rejects. CI runs it as a new gate; no test uses the
  network or a credential.
- **`README.md`** gains "How this repository is shaped": the four `kind` layers, the artifact
  surfaces with their counts, contract-graph rules R1–R9 with what each rejects, every CI gate
  command and what it protects, and how an eval case is graded — including the honest limit of a
  single-model judge. `README.zh-CN.md` mirrors the section.
- `VERSION` 0.1.32, mirrored into every `SKILL.md` by `python scripts/version.py bump`.

## 2026-11-11 — a mechanism, or no claim

- Added **`scripts/skill_config.py`**, the one implementation of the documented chain
  (flag → env var → `$XDG_CONFIG_HOME/<skill>/config.yaml`, fallback `~/.config` → default).
  It is stdlib only and parses a flat `key: value` subset; nested mappings, anchors/aliases,
  flow collections, block scalars and multi-document files are errors naming the path and line,
  never silent defaults. `resolve()` returns the value, `explain()` adds its provenance, and
  `python scripts/skill_config.py --skill <name> --key <KEY>` prints both.
- **goal-driven-delivery** resolves its six documented keys through that resolver:
  `GDD_STATE_FILE`, `GDD_TASK_ROOT`, `GDD_RUN_ROOT`, `GDD_LAUNCHER`, `GDD_TEMPLATES` and the
  previously unused `GDD_GOAL_GLOB`. Environment behaviour is unchanged (`GDD_STATE_FILE` still
  resolves to exactly its string), a config file now takes effect, a flag or env var still wins,
  and a malformed file exits 2 naming the path and line. The resolver is vendored beside `gdd.py`
  by `scripts/vendor_shared.py`, so an installed skill package stays self-contained.
- Contract graph **R9**: every artifact a skill produces is consumed by some skill or listed under
  `terminal:` in `scripts/contract_graph_registry.yaml` with a one-line reason; `external:`
  artifacts are exempt. The four dangling artifacts — `implementation`, `chain-plan`,
  `acceptance-verdict`, `scope-seal` — are terminal. The last two are not consumed by
  goal-driven-delivery as written: phase 5 runs `worktree-scope.py`, phase 6 runs
  `pr-merge-check.py`, and neither reads the acceptance skill's artifacts.
- The nine skills that restated the resolution chain now point at
  `skill-porting-and-publishing` § Configuration, which names the shared resolver once. The
  `AGENTS.md` composition contract now states the two-sided graph rule.

## 2026-11-11 — host install parity and catalog truth

- Added **`scripts/install_host_skills.py`**. `--root <host-skills-dir> --check` searches flat and
  one-level category layouts, names every skill that is absent, drifted, wrongly linked or present
  twice, and exits 1; `--link` creates only missing symlinks at the skill's first
  `metadata.areas` category (or `--category`), is idempotent, relinks a wrong link in place, and
  refuses to replace a real directory or a duplicated skill. The audit that motivated it found 8 of
  40 skills installed in no runtime.
- The generated catalog no longer has a second source of truth. The `NOTES` table is gone from
  `scripts/generate_index.py`; every one of its 49 notes moved unchanged into the artifact that
  owns it — `metadata.summary` / `metadata.summary_zh` for skills, `summary` / `summary_zh` in the
  `<!-- index: ... -->` comment for library artifacts. Missing summaries fall back to the first
  sentence of `description`, and a missing Chinese summary falls back to the English one. The
  `spec-convergence` row now describes the current one-root-per-round protocol.
- Added **`scripts/check_changelog.py --base <ref>`**: a changed `VERSION` without a changed
  `CHANGELOG.md` exits 1, and CI runs it in the pull-request job.
- Added **`scripts/check_frontmatter.py`**, which replaces the inline shell loop in CI and rejects a
  missing frontmatter, a name that does not match its directory, an empty description, or invalid
  catalog scalars.

## 2026-11-10 — cross-platform increments in goal-driven-delivery

- Added **goal-driven-delivery** `references/cross-platform-increments.md`
  and a pointer section in its controller. A Linux-only green is not evidence for a repo that ships on
  more than one OS: fixtures with `/tmp/...` literals, path substitution into serialised JSON, POSIX
  signals and mode bits each fail on Windows without failing locally, and a gate that reports a test
  name without its message costs one CI round trip per failure.

## 2026-11-06 — three skills retired to prompts

- Removed **my-ado-cppr**, **hoa-agent-retrieve**, and **git-worktree-workflow**. An A/B
  necessity eval at the DeepSeek Flash 4.1 bar found the bare model already did their
  tasks as well or better. The bundled engines also had defects: my-ado-cppr sent
  `--is-required` (az accepts `--required`) and then skipped work items and auto-complete,
  cut multi-line PR descriptions at the first newline, and wrongly called ADO labels
  unsupported; the hoa-agent-retrieve helper reported Codex, Gemini, and Claude assistant
  records as "available, 0 records".
- What a capable model cannot infer now lives in three one-shot prompts:
  `prompts/ado-commit-push-pr.md` (commit and PR conventions, defaults, az/gh pitfalls),
  `prompts/cross-agent-history-retrieval.md` (store catalog, coverage-manifest discipline,
  dedup, redaction, read-only access, the bundle hoa-introspect consumes), and
  `prompts/parallel-agent-worktrees.md` (layout, env/port isolation, fail-closed setup,
  safe cleanup, and what a helper script must guarantee).
- `gitwt` no longer ships here; its authoritative copy and regression tests live in the
  owner's chezmoi dotfiles. hoa-introspect and hoa-introspect-distill no longer route to a
  retrieval skill. CI, shared-script vendoring, and index notes drop the removed skills;
  trigger evals now route those requests to the new prompts.

## 2026-11-05 — define-goal verifiable goal files

- **define-goal:** numbered goal files (which replaced the v1.2.0 `/goal` payloads before
  0.1.0) now give each ready goal a standalone **Done when** section. It lists only what
  the receiving agent can show during its run, keeps user-supplied validators without added
  gates, and asks for a closing evidence report. Each file states its prerequisite, so one
  numbered series can mark goals that run earlier or in parallel. When the request assigns
  acceptance to someone else or to an event outside the feedback window, the agent goal ends
  at a verifiable handoff and the acceptance becomes an external-acceptance goal that is
  recorded, not run. Questions only the user can answer are asked together up front, and a
  goal stays provisional while one would change it. Users write their own goal commands;
  files carry no command text or size cap.
- The define-goal judge fixtures follow this contract: the board case uses a relative deadline
  and expects an agent goal plus external acceptance, and new cases cover revising a series
  already on disk (`setup` files, checked by `validate_fixtures.py`) and front-loaded questions.

## 0.1.0 — unified custom-skill versioning

- Start one release version for every custom skill under `skills/`; reference
  repositories and non-skill library artifacts retain their own versions. Custom
  skills use standard frontmatter `metadata.version`, without a duplicate HTML version.
- Move custom-skill catalog labels to `metadata.areas` / `metadata.targets`
  string fields. Reject legacy skill HTML index comments while preserving
  library metadata and ordinary report-template comments.
- Add version consistency/sync/bump tooling. Patch is the default increment;
  minor and major are explicit choices. Generated catalogs stay synchronized.
- Publish the initial `v0.1.0` and subsequent CI-approved main releases through
  serialized, stale-head-checked, atomic branch/tag updates. Local commands do
  not publish; existing repository protection and token permissions still apply.

## 2026-10-28 — desktop Teams and M365 Copilot automation

- Added **teams-cdp** for exact person/group discovery and authorized plain-text
  sending through the existing Teams profile. Native popouts, trusted multiline
  input, draft preservation, and fresh Sent receipts keep dispatch scoped.
- Group search waits for a changed conversation ID and the exact rendered title
  in one snapshot before returning a destination. An unchanged prior composer
  cannot certify the clicked result, even when its group name matches.
- Added **m365-copilot-cdp** for actual Chat and Code model selection, sending,
  and completed reply reading. It reuses one consent-approved connection,
  preserves profile settings with a durable rollback receipt, and rejects stale
  or cross-conversation completion evidence. Native dual-window parallelism is
  not established; the session runner remains sequential.

## 2026-09-25 — safer skill execution and goal activation

- **define-goal v1.2.0:** keep independently finishable `/goal` payloads
  separately activatable on one-active-goal runtimes. The usage note sits
  outside copyable goals; broader sampling and readiness rules were rejected
  after they regressed independently meaningful outcomes in weak-model trials.
- **my-ado-cppr v1.1.0:** default to committing staged changes only. Explicit
  file selections use literal Git pathspecs and cannot consume unrelated
  staged changes; reject empty, conflicting, and non-boolean staging plans
  before writes. Real-Git regression cases cover amend and deletions.
- **git-worktree-workflow v1.1.0:** configured post-create hooks must succeed
  before `gitwt` returns a ready worktree or launches an agent; each hook runs
  in an errexit-enabled Bash process so earlier command failures are not masked.
  Failed setup preserves partial files for manual recovery; `gitwt clean` also
  requires a valid ready private Git-admin marker, even with `--force`. Managed
  creation and removal share a lock. Copy conflicts fail closed, and hashed PORT
  values are documented as potentially colliding rather than guaranteed unique.
- **ghc-search v1.0.1:** quote installed script paths so searches and offline
  checks work when an installation directory contains spaces.

## 2026-09-25 — portable skill review and authoring

- Added `hoa-skill-review` for read-only skill audits, change reviews, and
  evidence-backed judgments, with targeted evaluation before expanding to
  multi-model or multi-variant comparisons.
- Added `hoa-skill-work` for directly requested skill creation and evolution.
  It keeps the existing `hoa-introspect-distill` approval flow limited to
  candidate qualification from repeatable work; direct-creation routing in the
  introspection/retrieval skills and trigger fixtures follows that boundary.
- Added routing fixtures and bilingual catalog notes for both skills.
- Inspected the installed Claude Code v2.1.282 Bun executable and first-party
  plugin scripts to separate native eval/skill/goal machinery from plugin and
  session-authored methods; recorded the source boundaries in `reflections/`.
  Added behavior fixtures for harness errors, comparable baselines, and
  held-out activation checks without making large eval matrices the default.

## 2026-09-24 — library seeding, test consolidation, ref pruning

- **Library folders are live:** every library folder (`agents/`,
  `orchestration/`, `rules/`, `prompts/`, `workflows/`, `mcps/`) now holds
  one exemplar with a provenance note — most adapted from a `ref/` row
  (first steals: ECC's skill-scout, looper's typed verification gates);
  `rules/generated-means-generated.md` and `mcps/ghc-proxy.md` document this
  repo's own incidents and local service instead. Second retro:
  `reflections/2026-09-23-first-steals.md`.
- **generate_index.py covers library folders:** library artifacts (a
  `<name>.md` or `<name>/README.md` with an `<!-- index: ... -->` comment)
  are indexed beside skills; index regenerated (13 artifacts).
- **Test consolidation:** same-branch parameter rows merged (my-ado-cppr
  alias tests, generate_index axis tests; 22 → 21 and 12 → 10), one
  downstream-duplicate drift test removed, one redundant distill fixture
  dropped (ambiguous vs group approval hit the same branch); 2 new library
  tests added. Suites: generate-index 12, ghc-search 14, my-ado-cppr 21,
  gitwt 19.
- **New evals:** `skills/define-goal/evals/validate_fixtures.py` (offline
  schema check for the judge fixtures, in CI) and `evals/` trigger evals —
  10 routing cases validated offline against the real catalog.
- **ref/ pruned:** 5 dead submodules removed (40 → 35) after a 5+ month
  staleness + redundancy audit; andrej-karpathy-skills kept as a link-only
  row. All remaining submodules refreshed to upstream heads.
- **Intake:** issue templates (bug report / skill request) and README
  "Reflect cadence" + "Request a skill" sections; roadmap Phase 4.
- **Fixes:** ghc-search SKILL.md no longer hard-codes its test count (it had
  drifted to 11 of 14).

## 2026-09-23 — code-review fixes (round 2)

From the ce-code-review pass (validator-confirmed finding plus
adversarial-codex residual risks):

- **generate_index.py:** quoted metadata values (`areas="..."`) now parse
  equal to unquoted; a skill directory missing `SKILL.md` is a hard error
  (was silently skipped by the glob); catalog notes fall back to the first
  sentence of the SKILL.md frontmatter description — `NOTES` is now an
  optional bilingual override, so a new skill generates without editing the
  generator.
- **vendor_shared.py:** destination symlinks are rejected in both check and
  write modes (a symlink passed content comparison but is not a
  self-contained copy); up-to-date consumers are no longer rewritten.
- **CI:** the SKILL.md frontmatter check now requires non-empty `name:`
  and `description:` values, not just the key prefix; the index-generator
  test suite runs in CI.
- **ghc-search:** env overrides (`GHC_SEARCH_*`) are read per call instead
  of at import (fixes a latent reload trap); env-vs-flag precedence and
  env endpoint are now covered by tests (11 → 14 tests).
- **my-ado-cppr:** the `github_pr` + `pr` plan-conflict case is tested
  (21 → 22 tests).
- **New suite:** `scripts/test_generate_index.py` — 12 round-trip tests
  covering parse, validation, fallback notes, and `--check` drift.

## 2026-09-23 — hardening pass

- **CI:** `.github/workflows/ci.yml` added — runs every skill's offline
  test/eval suite, the index drift check, the shared-script drift check,
  and a SKILL.md frontmatter sanity pass on every push/PR.
- **Index generation:** `index.md` / `index.zh-CN.md` are now generated by
  `scripts/generate_index.py` from each skill's `<!-- index: ... -->`
  comment (single source of truth; includes per-skill `version=`).
  Manual catalog edits are over.
- **ghc-search v1.0.0:** de-personalized (machine-specific description
  removed); `GHC_SEARCH_ENDPOINT` / `GHC_SEARCH_MODEL_GPT` /
  `GHC_SEARCH_MODEL_X` env overrides for proxy endpoint and default models.
- **git-worktree-workflow v1.0.0:** SKILL.md slimmed — the `gitwt` naming
  rationale moved to `references/naming.md`, which also documents the
  Windows Git-Bash-vs-WSL `bash` trap.
- **my-ado-cppr v1.0.0:** SKILL.md slimmed 413 → 133 lines — full
  probe/plan/apply-result schemas moved to `references/schemas.md`;
  offline tests expanded 2 → 21 (plan validation, provider resolution,
  result finalization, headline precedence, porcelain parsing).
- **Shared scripts:** `safety.py` unified under `scripts/shared/` with
  `scripts/vendor_shared.py` to vendor it into each consuming skill
  (plus a CI drift check).
- **Reflections:** first post — `reflections/2026-09-23-skills-first-split.md`.
- **ref/:** all 40 reference submodules refreshed to their upstream
  default-branch heads.
