# Phase 1 — branch and dispatch

## Delivery-pipeline cost gate — once per chain, before the first feature goal

A chain starts only on a pipeline that can carry it. Before the first `implement` dispatch, read the
required CI workflow's completed runs (`gh run list --workflow <ci-workflow> --status completed
--limit 50 --json conclusion,event,headBranch,startedAt,updatedAt`): the failed + cancelled share
across them, and the median wall clock of the completed push runs whose `headBranch` is the base. If
the median exceeds `ci_budget` or the waste exceeds `ci_waste`, CI is the first goal: fix it before
feature goals. Read both thresholds with the same resolver as every gdd value
(`uv run scripts/skill_config.py --skill gdd --key ci_budget`, then `ci_waste`); their defaults are
in [SKILL.md](../../SKILL.md#configuration). Record the measured numbers in the dispatch line.

## Branch and dispatch

0. Read the contract before anything else: every "Done when" clause and negative control in the goal
   file is binding, the accepted design doc owns the mechanism (do not reopen a decided dependency),
   and the shipped predecessor's completion record tells you what already exists, its residual limits,
   and which behaviours are deliberate non-goals.
1. `git fetch origin --prune`, fast-forward `main`, branch `feat/<kebab-outcome>` **from
   `origin/main`**, never from a stale local main. Report the base SHA every time.
2. Before launching `implement`, `gdd.py stage` snapshots a clean tree when no baseline exists;
   `--dry-run` only reports that it would.
   On a dirty tree without a baseline it refuses. Review the dirt, resolve the scope tool with
   `uv run scripts/gdd.py scope`, then explicitly run
   `uv run "<scope-tool>" snapshot --repo <path> --label <goal>` to record the approved baseline.
   A goal contract that ships in its implementation PR is committed on the branch **after** this
   snapshot: snapshot the clean branch at `origin/main`, commit the contract, then dispatch. A
   contract committed first becomes the baseline, and `gdd.py commit` refuses with
   `BASELINE_MISMATCH`. The increment that adds the contract closes it in place (set `Status:
   completed`; gdd treats that as not-ready); moving a contract added in the same range is refused
   (`SEAL_FAILED` / transient `SCOPE_DRIFT`), so archive it in a later goal's branch.
   Report the count of pre-existing dirty paths in the dispatch line — they are not part of this
   increment. Refuse to dispatch on a dirty submodule or nested repository; resolve it first.
3. Dispatch one implementation run carrying the goal file, the repo's contract docs, the most recent
   comparable increment as the shape reference, the gates as one runnable command with an explicit
   working directory when the repo supports it, and no push. The contract's accepted plan is reused
   by path, not replanned. Use `uv run scripts/gdd.py stage` so prompt,
   run name and ledger row come from one template, and settle the goal's run plan once before the
   first dispatch (`gdd.py setup`; roles, budgets and owner notes — see [Run plan](#run-plan)).

## Run plan

Before the first dispatch, run `uv run scripts/gdd.py setup --repo <path> --goal <id> [--tier <name>] [--plan-file <json>]`.
`GDD_RUN_PLAN_DEFAULTS` (or operator-only `[gdd]` `tiers` in `~/.config/hoa/skills.*`) may declare named
tier presets (for example `cohesive` and `sliced`) bundling `roles`, `budgets`, optional
`worker_guidance_file`, and optional `auto_stack` (`GDD_AUTO_STACK=1` attaches `hoa`'s portable stack
overlays for `--repo` on authoring stages; default off = zero overhead). When `--tier` is omitted and
the goal file declares `Sizing: <tier>` matching an operator-defined tier, `setup` selects that tier;
when `tiers` is unconfigured, setup stays 100% backward-compatible with flat plans.
Ask the owner once, in one round, only for what `GDD_RUN_PLAN_DEFAULTS` does not give:
- the role map per agent stage: route (`agent`), `model`, `thinking`, `max_time` — ask only for fields the chosen
  route carries (list below);
- budgets: `rounds` per stage, plan-wide `max_time`, optional `token_cap`;
- `notes`.

Do not re-ask mid-run. Change the plan only on the owner's request, by re-running setup. Setup validates the plan
and names the offending key: `max_time` accepts the launcher's duration grammar (`90`, `90s`, `0.5h`); a numeric
value is forwarded in plain decimal (`30.5`, never `1e-05`) and judged in that form; zero, overflow and non-finite
values are refused. Rounds must be a positive integer or null (null means the default 2x), `token_cap` a
non-negative integer or null, and `agent`/`model`/`thinking` must not contain whitespace or `=` so the completion
note stays parseable.

`gdd.py stage` resolves each field in this order: flag, role, environment, default; for max time the order is
flag, `roles.<stage>.max_time`, `budgets.max_time`, `GDD_MAX_TIME`, default. It appends the notes to every prompt
under `## Owner notes (run plan)`. It refuses past a stage's round cap or the plan's `token_cap`; `--over-budget`
overrides for one dispatch.

Token accounting reads exactly the run's launcher `state.json` by the `run=<name>` its dispatch row records: under a
plan each dispatch names its run `<repo>-<goal>-<stage>-a<n>-<6 lowercase hex chars>`; only the repo part is shortened
to fit the launcher's 48-character sanitize, and a name any retained run dir (live or archived) already uses is
never handed out, so an attempt number reused after a ledger reset cannot alias an older run dir. Only a run in a recognized terminal state
(`done`, `failed`, `killed`, or a stale `running`) is summed; a running, missing, unknown-state, malformed or
all-zero-usage state is listed as `unknown` and never summed — the bundled launcher writes an all-zero accumulator
even when it saw no usage event, and no state field distinguishes that placeholder from a reported zero. When
`budgets.token_cap` is configured, any nonzero `unknown` count fails closed (exit 3) unless `--over-budget` is passed.
The built-in [Copilot route](../routes/copilot.md) can report premium requests and durations, but does not
fold token counts. Copilot usage is therefore `unknown` for `budgets.token_cap`.
A completion note labels the route as executed and model/thinking as `req:<value>` unless the state marks them
observed (`<key>_observed: true`); the bundled launcher records its request arguments, not the provider's
effective settings. `gdd.py status` prints the plan, the goal-wide known/unknown total beside the cap, and
per-stage usage; with no plan file it prints the legacy ledger view and dispatch notes unchanged.

Run-plan limits are deliberate and operator-owned: one operator dispatches per goal at a time, and `GDD_TASK_ROOT`
must be owner-only. The tool takes no reservation, so concurrent dispatches of one goal can still race the round
cap. A dispatch interrupted between the launcher spawn and its ledger append is not accounted; the operator
reconciles it from `GDD_RUN_ROOT`. Completion-row notes and metadata are for display only — accounting never
reads them.

Roles fields per route: `agent` (the route selector) and `max_time` are accepted by every bundled route;
`model` and `thinking` by claude, codex, copilot, omo, omp and pi; opencode takes `thinking` only together with
`model`; `profile` by omp (`GDD_PROFILE` from env/config applies only to omp, while explicit `--profile` or
`roles.<stage>.profile` fails clearly on non-omp routes); dsh rejects `model`, `thinking`, and `profile`. Setup
does not resolve the route, so a field the route cannot carry is refused by the launcher at dispatch.

Opt-in failover and escalation policies (default unset = zero overhead):
- **Same-worktree failover (`roles.<stage>.fallback_roles` + `gdd.py stage --failover-from <run_name>`):**
  When an incomplete run terminates in a provider quota / rate-limit / transient 402/429/5xx failure,
  `--failover-from <run_name>` verifies the prior run's failed/quota state, reports uncommitted worktree
  changes, selects the next entry in `fallback_roles` (or explicit `--agent`/`--model`), records
  `failover_from=<run_name>` in ledger & `lineage.json`, and does not spend an extra semantic round cap
  on `implement`/`fix`.
- **Finding-density / non-convergence escalation (`budgets.escalate_finding_threshold`,
  `budgets.escalate_after_rounds`, `roles.<stage>.escalation_role`):** When `gdd.py stage --stage fix`
  sees open structured JSON findings `>= escalate_finding_threshold` or prior `fix`/`review` rounds
  `>= escalate_after_rounds`, it switches automatically to `escalation_role` (recording `escalated=true`
  in ledger & `lineage.json`) or emits a clear stderr advisory when `escalation_role` is unconfigured.

## Dispatch tooling

```text
uv run scripts/gdd.py stage --repo <path> --goal <id> --stage <stage> [--findings FILE] [--base SHA] [--launcher CMD] [--dry-run] [--wait]
```

Renders the stage prompt from `references/stage-templates/<stage>.md`, refuses to ship an unresolved
placeholder, refuses a second run in the same worktree, launches through the configured launcher, and
records the ledger row only after the launch actually started. Templates are the single source of
prompt text — never keep prompt copies elsewhere.

**Pre-dispatch hygiene and contract resolution:**
- `implement` resolves its contract from `GDD_GOAL_GLOB` (ignoring `--findings`); `apply` consumes `--findings` (`ACCEPT`/`SKIP`) and `fix` consumes `--findings` (`FIX`). Confirm the resolved contract path with `--dry-run` before launching.
- Optional worker guidance: set `GDD_WORKER_GUIDANCE_FILE` (env or `[gdd]` in `hoa/skills.toml` as `worker_guidance_file` / `GDD_WORKER_GUIDANCE_FILE`, relative paths resolve against the repo root) or pass `--guidance-file` on `gdd.py stage` (relative to cwd) to inject a validated `Read first` pointer into authoring prompts (`implement`, `apply`, `fix`); read-only stages ignore the env/config key and reject `--guidance-file`, unset leaves prompts byte-identical, and a missing/unreadable path fails closed.
- Before dispatching an implementation or expensive CI acceptance run, have a read-only scout pre-walk the code path from entry to stop point (`file:line` + required fixtures) and probe any external binary/platform behavior live at the pinned version.
- Verify the effective `provider/model` on the first run (or receipt) before fanning out a wave so silent config fallbacks do not route workers to an unintended model.
- For write-capable workers that test push or external-write tools, strip credentials and `insteadOf` rewrites in the launch environment (`GIT_CONFIG_GLOBAL` minimal file, `GIT_CONFIG_NOSYSTEM=1`, `GIT_TERMINAL_PROMPT=0`, `GCM_INTERACTIVE=never`); prose restrictions are not a sandbox.
- Delete stale worker scratch plans (e.g. `.plans/`) before reruns so a worker does not follow an obsolete plan instead of the current brief.

**A dispatch tool is only proven by dispatching.** A `--dry-run` self-test passes while the launch
path crashes on a typo, so any tool that starts runs needs (a) a hermetic launch test with a fake
launcher on `PATH` that writes a finished `state.json`, (b) a mutation check — revert each fix and
confirm the suite goes red — and (c) one real stage run before the pipeline depends on it. Expect the
first real uses to surface four or five defects (state that lies after a failure, a merge check that
returns green for an already-merged PR, a contract file that moved into the archive); fix them in
batched rounds rather than hand-patching the tool mid-run, and never let the operator's workaround
become the documented interface.

Delivery-specific transport rules: one headless run per stage = fresh context; never resume a previous
increment; parallel increments need `git worktree add` per branch; a fresh worktree has no build
outputs, so run the repo's build before any gate that reads compiled assemblies; never run two heavy
builds at once on a host sized for one. Launcher contract, artifacts, recovery and liveness:
[`references/transport.md`](../transport.md).

## Pitfalls this phase answers

- **A process killed by a signal has no established cause.** Record the launcher's termination
  result; require an OS resource event to attribute it to OOM. Check whether the partial tree can
  be resumed before dispatching a new increment.

## Support files

- `references/stage-templates/` — stage prompts rendered by `gdd.py`; the only copy of prompt text.
- `references/phase-prompts.md` — the variable table for those templates (no prompt bodies).
- `references/transport.md` — launcher contract, artifacts, recovery, liveness.
- `references/bot-review-loop.md` — model-pinned machine-review invocation, full report/hash
  evidence, comment readback, finding dispositions, thread IDs, retry authority.
- `references/pr-body.md` — the PR body shape for a goal increment (evidence table, non-adoptions,
  clause→evidence mapping).
- `references/evidence-fairness.md` — making a "cheaper/faster" claim survive review.
- `references/profiles/_template.md` — per-repo profile template.
- `scripts/` — `gdd.py` (dispatch), `delivery-state.py` (ledger/resume), `pr-merge-check.py`
  (merge gate), `review-evidence.py` (full report evidence generator), `watch-pr-checks.py`
  (bounded, read-only CI poller),
  `agent_run.py` (bundled cross-platform headless runner, one for every agent CLI),
  `adapters/{orca,paseo}-run.py` (opt-in orchestrator launchers), `tests/test_gdd.py` (dispatch and ledger),
  `tests/test_agent_run.py` (the runner suite that runs on any platform),
  `tests/test_watch_pr_checks.py` (the CI watcher's state machine, against a scripted `gh`).
