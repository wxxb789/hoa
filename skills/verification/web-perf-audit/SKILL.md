---
name: web-perf-audit
disable-model-invocation: true
description: >-
  Diagnose why a browser or static-site metric moved or rank what remains to optimize: enforce one
  clock per claim, decompose transfer vs engine vs DOM layout cost, verify served artifact
  identity, and test virtualized-list reachability. Not for LLM speed (inference-latency) or
  pass/fail campaigns (bench-evidence).
metadata:
  revision: "3"
  areas: "software-development"
  targets: "runtime-agnostic"
  summary: "attribute browser and static-site latency with one clock per claim, layer decomposition (transfer/engine/page), cost curves, and served-artifact checks"
  summary_zh: "浏览器与静态站点性能归因：统一时钟、拆分传输/引擎/页面层耗时、测成本曲线并核验线上产物身份"
  kind: "entry"
---

# Web performance attribution

A performance number is valid only inside its instrument. Two numbers from different instruments are
not comparable until they share a clock origin, environment, and workload. Most apparent browser
regressions come from mismatched clocks, unpinned deployments, or costs in an unmeasured layer.

## When to Use

| You hear / see | Do |
|---|---|
| "Why did this page get slower/faster?" or a version-to-version latency/byte delta | §1 clock and instrument, then §2 layer attribution |
| "Where can we still optimize?" or a ranked browser cost inventory | §2 layers, §3 cost shape, then §4 report |
| A benchmark claim governing a ship/no-ship gate | Apply §1, and suggest the user run `bench-evidence` for the gate |
| LLM endpoint latency / TTFT / tokens per second regressed | Suggest the user run `inference-latency` |

Not for: server API throughput, static bundle size with no runtime question, or framework selection.

## 0. Name the question first

- *Why did it change?* -> cross-version delta: measure both sides on the same clock and name the
  mechanism per layer.
- *What is left to optimize?* -> cost inventory: rank transfer, startup, per-interaction, and render
  separately; they have different fixes and owners.
- *Is this UX trade acceptable?* -> policy question: present bytes vs latency vs reachability and let
  the owner decide.

## 1. Pin the instrument and served artifact before reading numbers

Record per number: artifact hash (commit/tarball), instrument path + hash, **clock origin**,
browser + device profile + CPU throttle, network (loopback vs real), cache state, corpus fixture +
seed, sample count, and quantile method.

- **One clock per claim.** Never compare a Node-side harness clock (`Date.now()` around Playwright
  `locator.hover()` / `waitFor()`) against a page-side observer (`performance.now()`). Locator
  actionability checks and polling add ~100-150 ms at 4x CPU throttle. Compare each side's
  page-clock sub-observation and state the harness residue separately — never subtract overhead from
  one side only.
- **Pin the deployed artifact.** Before benchmarking a claim about live readers, fetch a
  content-addressed filename or version banner from the live origin and confirm it matches the local
  build.

## 2. Attribute by layer before touching product code

1. **Transfer** — wire vs decoded bytes per asset class (`Accept-Encoding: gzip, deflate, br`; never
   judge compression from a bare `curl` with no `Accept-Encoding`), cache headers per asset.
2. **Engine** — fetch, integrity hash, WASM init, module import, query. Arm the app's telemetry seam
   *before first dispatch* via `context.addInitScript` and read its spans directly.
3. **Page** — DOM construction, style/layout, list growth, redraw. Check real rendered node bounds
   before trusting a synthetic microbenchmark; report the current-cap cost and the cliff separately.

## 3. Measure cost shape, virtualization, and A/B variance

- **Fixed tax vs corpus slope:** measure at least two corpus sizes to expose crossover points; check
  whether lazy init serializes behind hover/intent dwell timers; measure per-item append slope.
- **Bounded/virtualized lists:** wait on logical counters (`aria-posinset` / runtime count), never
  `childElementCount`; drive the window from `scrollTop` with >= 1 viewport prefetch margin; verify
  reachability (`scrollTo(0)` and wheel-up to row 1) and inspect Chrome's real AX tree
  (`Accessibility.getFullAXTree`) before claiming screen-reader parity.
- **A/B in one session, two rounds each, publishing every round** (never average away host-load
  outliers) and split early vs late scroll populations when cost tracks scroll depth.

## 4. Report and re-verify

- Every number carries its population (`n=30 p50`) and clock origin. State limits explicitly
  (emulation vs hardware, loopback vs mobile network, page-only throttle).
- Correct invalidated earlier records in place. Re-run the identical probe after any code change and
  save raw JSON output under the configured artifacts directory (`HOA_ARTIFACTS_DIR` or
  `${XDG_CACHE_HOME:-~/.cache}/hoa/scratch/<repo>/<slug>/artifacts`); compute medians/p95 in code.

## References and template

- [`references/measurement-recipes.md`](references/measurement-recipes.md) — probe scaffold,
  telemetry seam arming, rAF page-clock dispatch timing, table layout/AX checks, compression checks,
  and common pitfalls.
- [`templates/probe-browser-timing.mjs`](templates/probe-browser-timing.mjs) — copy-and-adapt
  Playwright + CDP probe configured via `HOA_WEB_PERF_SITE_DIR`, `HOA_WEB_PERF_PAGE_PATH`,
  `HOA_WEB_PERF_ACTION_SELECTOR`, `HOA_WEB_PERF_OBSERVED_SELECTOR`, `HOA_WEB_PERF_DEVICE`,
  `HOA_WEB_PERF_THROTTLE`, `HOA_WEB_PERF_ITERATIONS`, and `HOA_WEB_PERF_OUT`.
