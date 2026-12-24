# DeepSeek V4.1 Flash suffix pilot — 2026-12-24

Four fixed [two-turn engineering tasks](../trial_specs/dsv41f-suffix-ab.json), one session per arm per task, using OMP 19.8.14 and DeepSeek V4.1 Flash (`high`, OpenCode Go). The paired sessions used the same prompts and system instruction; the order alternated off/on, on/off. The only treatment toggle was `HOA_DSV41F_STEER`; each arm used its own temporary session and log path. The runner verified the actual model in every response, eight suffix injection records with steering on and none with it off, and both unchanged user turns in each persisted session.

| Metric | Suffix off | Suffix on |
|---|---:|---:|
| Correct JSON answers | 8/8 | 8/8 |
| OMP input tokens (`input`) | 4,901 | 8,214 |
| OMP output tokens (`output`) | 1,044 | 790 |
| OMP cache-read tokens (`cacheRead`), all turns | 6,016 | 3,584 |
| OMP cache-read tokens, second turns only | 4,864 | 2,560 |
| OMP cache-write tokens (`cacheWrite`) | 0 | 0 |
| Median elapsed time per invocation | 8.715 s | 7.018 s |
| Total elapsed time | 70.576 s | 62.774 s |
| OMP estimated cost | $0.001380 | $0.001717 |

The suffix arm produced **24.3% fewer output tokens** and took **11.1% less total elapsed time**, with identical observed accuracy. It received fewer cache-read tokens and had a **24.4% higher estimated cost**. Total estimated spend was $0.003096. Elapsed time includes CLI startup; usage and cost are OMP-reported, not provider billing. Provider cache allocation and network latency were not controlled. This ceiling-scoring pilot does not establish a speed or quality improvement, or a cache effect: the byte-prefix regression is independently covered by the Bun and Hermes tests.

| Task | Off correct | On correct | Off elapsed | On elapsed |
|---|---:|---:|---:|---:|
| Python aliasing | 2/2 | 2/2 | 19.951 s | 19.310 s |
| JavaScript microtask order | 2/2 | 2/2 | 13.388 s | 16.507 s |
| SQL outer join | 2/2 | 2/2 | 15.442 s | 14.035 s |
| CI status precedence | 2/2 | 2/2 | 21.795 s | 12.922 s |

## Reproduce

Run from the repository root with OMP and an authenticated DeepSeek V4.1 Flash route configured. The runner emits one JSON record per scored invocation, uses temporary sessions, and does not save prompts or provider output in the report:

```sh
python evals/run_dsv41f_suffix_ab.py --model opencode-go/deepseek-v4.1-flash
```

Frozen task JSON SHA-256: `56d48a48a8caa02a42fcacdb07cae9e98a6bcafdbefc8beecb0e3f07212e3749`.
Suffix SHA-256: `2028c622d8289173e83035822e2dfacf8f5e02eadf0411d4a02f97a6f3e38d81`.
