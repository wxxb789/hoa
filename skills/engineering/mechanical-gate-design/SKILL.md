---
name: mechanical-gate-design
disable-model-invocation: true
description: >-
  Design or audit fail-closed pass/fail CI, merge, publish, or delete gates so degenerate inputs
  (empty check sets, truncated pagination, ambiguous refs, unbound verdicts, inherited env,
  regex-bypassed pins) never read green. Not for runtime fault probes (verification-probes) or
  script consolidation (harness-engineering).
metadata:
  revision: "4"
  areas: "software-development"
  targets: "runtime-agnostic"
  summary: "design fail-closed gates that reject degenerate inputs: empty sets, pagination, resolved refs, bound verdicts, pure guards, structural pins"
  summary_zh: "设计防退化输入的 fail-closed 门禁：拒绝空集通过、强制分页、解析标识、绑定裁决、纯函数守卫与结构化锚定"
  kind: "entry"
---

# Mechanical gate design

A gate is the last boundary between a claim and an irreversible action (merge, publish, delete).
Every rule below blocks a shape that lets a broken input through while the gate prints green.
Apply them in order when authoring or auditing a gate.

## When to Use

- Adding a pass/fail gate to a pipeline: merge gate, publish guard, integrity check, or
  "nothing left to fix" condition.
- Auditing a gate that reported clean on a suspicious input, or closing a hole a reviewer found.
- Evaluating someone else's gate before trusting its green exit code.

Not for: general unit-test design, refactoring sprawling scheduled scripts into a runner
(`harness-engineering`), or executing a probe to verify a specific claim (`verification-probes`).

## Core rules

1. **An empty result set is not a pass.** `pending == 0 and failing == 0` is true for zero checks,
   zero rows, or zero tests. Refuse empty sets by default; allow them only behind an explicit flag
   that names the intended state (`--allow-no-checks`). A failed read (`except Exception: return {}`),
   a suite that ran 0 tests, or an expected-failure arm that matches *any* error is the same empty
   set one level down. Per-plane floors must widen when the producer adds planes.
2. **Every list endpoint is truncated until you paginate.** Follow `pageInfo { hasNextPage endCursor }`
   or `?page=N` until a short page arrives. Prefer paginated APIs over convenience views that cap
   results silently.
3. **Resolve identifiers before comparing.** Never compare raw commit spellings (`HEAD` vs SHA) or
   short prefixes (`head.startswith(sha)`). Resolve through `git rev-parse --verify --quiet` first,
   and enforce a minimum prefix length (`>= 7` hex chars) in one shared helper.
4. **Bind the verdict to the verified artifact.** Record the exact head SHA a check or review ran on
   and refuse when the head has moved. Query commit-scoped check runs rather than PR-level check
   lists that lag after a push; separate historical round summaries from unresolved threads.
5. **The machine writes the record.** Give actions a verb that lands the fact rather than relying on
   manual notes. Snapshots must record mutable values (not just labels), and acceptance matrices
   should be machine-resolved tuples rather than prose (`references/structured-citation-manifest.md`).
6. **Make the guard pure and mutation-prove it.** Extract refusal logic into a pure function
   returning reasons (`problems(...) -> list[str]`), test every refusal and pass, and prove each
   rule with a targeted mutation that turns the suite red. Detail on pure-guard testing, stopping
   rules, and oracle freezes: [`references/guard-testing-and-oracles.md`](references/guard-testing-and-oracles.md).
7. **Resolve protocol commands through configuration.** Never hardcode bare script names or
   repo-specific paths in a shared gate; resolve via the project's config chain.
8. **Do not build a gate stricter than its contract.** Block on code, schema, and integrity — never
   on moving live business values. Compare parsed data when writers normalize formatting; pin
   `newline="\n"` beside `encoding="utf-8"` where byte equality is the contract; compute anchors on
   raw bytes before normalization.
9. **Put capacity gates in the deterministic pre-step.** Compute counts in the input builder and emit
   an explicit token (`AT_LIMIT` / `ROOM: <n>`) rather than asking an agent to self-judge a limit.
10. **A promoted check must change the final verdict.** Rewrite non-`PASS` required steps to `FAIL`
    *before* computing the exit status. Prove promotion with a fixture where only that required step
    returns `SKIP` while all other steps pass.
11. **Do not inherit the caller's environment.** Use a short gate-owned temp root, explicit working
    directory, absolute tool paths, and explicit platform-capability guards. Never let ambient
    `$HOME` state or runtime recursion/path defaults decide pass/fail.
12. **Treat never-ran external dependencies as a third state.** Separate `passed`, `ran-and-failed`,
    and `never-ran` (zero steps, infra/quota refusal). Keep never-ran blocking by default; any
    override must re-read live preconditions, match specific evidence, self-expire, and live in the
    caller.
13. **Scope silencers and prove them in pairs.** Store temporary suppressions as re-read data at the
    shared choke point, scoped to one resolved source. Prove with a control run (off -> fails,
    on -> silent for that source while neighbor findings survive).
14. **Harder verdict wins when exit status and parsed counts disagree.** Reject the entire batch on
    nonzero exit regardless of printed `PASS` markers; fail an item if both `FAIL`/`SKIP` and `PASS`
    appear; order outer timeouts strictly above inner timeouts and emit a named `FAIL` verdict.
15. **Parse documents structurally — never pin claims with raw text grep.** Tokenize or parse YAML/
    JSON/AST into the structure the consumer actually evaluates, fail closed on unmodeled constructs,
    and disclose any uncheckable residue explicitly.

Detailed operational rules for sections 7–15 live in
[`references/environment-and-structural-pins.md`](references/environment-and-structural-pins.md).

## Reporting

Emit one line per check with observed counts, followed by one verdict line naming every blocking
reason. Quote only numbers printed by the run itself; before reporting `FAIL`, verify the gate is
not stricter than its contract (§8).
