# Goals

Each goal contract defines one increment and its pass condition. Archived contracts are linked
from [`archive/`](archive/) with only their relative link depth adjusted. The table points to
completion evidence in Git history, `evals/results/`, or `docs/evidence/`.

| Goal | State | Evidence |
|---|---|---|
| [0001 — personal skill base, default-lean discovery & composed user entry skill](archive/0001-personal-skill-base-and-composition.md) | archived 2026-12-21 | [`evals/results/2026-12-21-personal-skill-base.md`](../../evals/results/2026-12-21-personal-skill-base.md) |
| [0002 — passive cost–quality Mirror, attribution & tradeoff frontier](archive/0002-passive-cost-quality-mirror.md) | archived 2026-12-21 | [`docs/evidence/2026-12-21-0002-passive-cost-quality-mirror.md`](../evidence/2026-12-21-0002-passive-cost-quality-mirror.md) |
| [0003 — pipeline defect fixes, usage/cache/WAL & mine-to-retro bridge](archive/0003-pipeline-fixes-and-mine-retro-bridge.md) | archived 2026-12-22 | PR #266 (`39822b0`) |
| [0004 — Reflect passive profiler, folded attention triage, Learn & closed Evolve loop](archive/0004-mirror-learn-and-skill-evolution.md) | archived 2026-12-22 | PR #272 (`7d1512e`) |
| [0005 — on-demand Reflex abstention selection, Failure Distillation & Sentinel guard](archive/0005-reflex-and-sentinel.md) | archived 2026-12-22 | PR #270 (`60e1525`) |
| [0006 — evaluated Decision Packs, adaptive cascade vs dual-run shadow & outcome export](archive/0006-decision-packs-and-adaptive-cascade.md) | archived 2026-12-22 | PR #268 (`932d8ab`) |
| [0007 — Discover residuals, temporal-group split, Time Machine replay & autonomy caps](archive/0007-discover-radar-evolve-time-machine.md) | archived 2026-12-22 | PR #269 (`3d5810c`) |
| 0008 — standalone Challenge engine & GDD 2.0 verification / nonconvergence loop | completed 2026-12-22 | PR #267 (`1a9a2f1`) |
| 0009 — reproducible three-way eval, ablation, Challenge trial scorer & next-change maintainability | completed 2026-12-22 | PR #271 (`2770e13`) |
| 0010 — final architecture consolidation & code simplification campaign | completed 2026-12-22 | PR #274 (`83c1b03`), PR #275 (`80557a1`), and [Learn↔Reflex integration and docs seal](../core-design.md#32-learn-journal-retrieval) |
| [0011 — portable `core-design` skill & catalog integration](archive/0011-core-design-skill.md) | archived 2026-12-22 | PR #278 (`8151953`) |
| [0012 — verification-first rolling-wave `define-goal` & 1-day cycle guards](archive/0012-verification-first-define-goal.md) | archived 2026-12-22 | PR #279 (`c30b437`) |
| [0013 — mode-driven GDD (`Explore`/`Design`/`Deliver`/`Learn`), signal interrupts & neighbor ownership](archive/0013-mode-driven-gdd-and-ownership.md) | archived 2026-12-22 | PR #280 (`fd00590`) |
| [0014 — fresh-context behavioral trials, prototype iteration & isolated install smoke](archive/0014-behavioral-trials-and-install-smoke.md) | archived 2026-12-22 | [`evals/results/2026-12-22-core-design-gdd-modes.md`](../../evals/results/2026-12-22-core-design-gdd-modes.md) |
| [0015 — Session Event seam and the Antigravity decoder](archive/0015-session-event-seam-and-agy-decoder.md) | archived 2026-12-31 | PR #346 (`af0e158`) |
| [0016 — Claude Code decoder and Subagent Sessions](archive/0016-claude-decoder-and-subagents.md) | archived 2026-12-31 | PR #351 (`939bc98`) |
| [0017 — Python 3.14 baseline](archive/0017-python-3-14-baseline.md) | archived 2026-12-31 | PR #344 (`8262701`) |
| [0018 — Codex decoders: rollout (plain and zstd) and thread store](archive/0018-codex-decoders.md) | archived 2026-12-31 | PR #358 (`e461cbb`) |
| [0019 — OMP and Pi decoders](archive/0019-omp-pi-decoders.md) | archived 2026-12-31 | PR #349 (`e121554`) |
| [0020 — Retire Cursor support](archive/0020-retire-cursor-support.md) | archived 2026-12-28 | PR #325 (`2454ee6`) |
| [0021 — Unified Session identity and schema-only error detection](archive/0021-unified-session-identity.md) | archived 2026-12-31 | PR #364 (`ee2e3ba`) |
| [0022 — Live run view in `state.json`](archive/0022-live-run-view-in-state.md) | archived 2026-12-31 | PR #343 (`d32641c`) |
| [0023 — The Paseo `gdd-observer` reads the live view from `state.json`](archive/0023-observer-reads-state.md) | archived 2026-12-31 | PR #345 (`f2077cc`) |
| [0024 — GDD stops saving Host stdout](archive/0024-stop-saving-host-stdout.md) | archived 2026-12-31 | PR #350 (`877760c`) |
| [0025 — Mirror report and compare tests fit the 1,000-line cap](0025-mirror-tests-under-size-cap.md) | ready | — |
| [0026 — Reflex and Learn/Evolve tests fit the 1,000-line cap](0026-reflex-and-learn-tests-under-size-cap.md) | ready | — |
| [0027 — Decision cascade tests fit the 1,000-line cap](0027-decision-cascade-tests-under-size-cap.md) | ready | — |
| [0028 — Decision backend tests fit the 1,000-line cap](0028-decisions-tests-under-size-cap.md) | ready | — |
| [0029 — Review evidence tests fit the 1,000-line cap](0029-review-evidence-tests-under-size-cap.md) | ready | — |
| [0030 — GDD dispatch and ledger tests fit the 1,000-line cap](0030-gdd-dispatch-tests-under-size-cap.md) | ready | — |
| [0031 — GDD nonconvergence tests fit the 1,000-line cap](0031-nonconvergence-tests-under-size-cap.md) | ready | — |
| [0032 — Test selection ignores the skill names in the config module's per-skill tables](0032-selection-skips-config-table-keys.md) | ready | — |
| [0033 — Skills suggest a hidden sibling instead of telling the model to use it](archive/0033-hidden-sibling-lines-say-the-user-runs-them.md) | archived 2027-01-02 | this PR |
| [0034 — The GDD nonconvergence tests run faster](0034-faster-nonconvergence-tests.md) | provisional | — |
| [0035 — The native PEP 723 parser no longer carries the alerted `rsa` crate](0035-rsa-alert-on-the-native-parser.md) | provisional | — |
| [0036 — `agent_run.py` fits the 1,000-line cap](0036-split-agent-run.md) | provisional | — |
| [0037 — `gdd.py` fits the 1,000-line cap](0037-split-gdd-dispatcher.md) | provisional | — |
| [0038 — `nonconvergence.py` fits the 1,000-line cap](0038-split-nonconvergence.md) | provisional | — |
