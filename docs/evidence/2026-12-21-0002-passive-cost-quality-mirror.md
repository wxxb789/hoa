# Evidence — Passive Cost–Quality Mirror, Attribution & Tradeoff Frontier

- [Goal 0002 contract](../goals/archive/0002-passive-cost-quality-mirror.md)
- [Implementation plan](../plans/2026-12-21-passive-cost-quality-mirror-plan.md)
- [Mirror user guide](../mirror.md)

## 1. Verification scope

Round 2 verification is scoped to the Mirror fixes. These local checks do not replace the unified
repository gate or the independent review required on the exact committed head. Round 3 sign-off
is not asserted here.

| Check | Round 2 result |
|---|---|
| `pytest tests/hoa_cli/test_mirror_usage.py tests/hoa_cli/test_mirror_compare.py tests/hoa_cli/test_mirror_report.py -v` | 109 passed, including both Goal 0001 consumer cases |
| Ruff lint on Mirror, the usage extractors, and Mirror tests | Passed |
| Ruff format check on Mirror, the usage extractors, and Mirror tests | 15 files already formatted |

Public privacy is the final local check; its result is reported in the fix handoff. The broader
CLI suite (222 tests and 48 subtests), document hygiene scan (40 documents), and index line-ending
audit (1,086 tracked paths, no CRLF or mixed line endings) were run before Round 2 and were not
repeated. The unified repository gate was not run in either fix stage.

## 2. Contract evidence

| Contract | Evidence surface |
|---|---|
| Read-only local source parsing and token normalization | `src/hoa_cli/history/usage.py`, `tests/hoa_cli/test_mirror_usage.py`: OMP/Pi, Claude Code, Codex rollout and SQLite, Cursor, Agy, and GDD states and ledgers. SQLite is opened immutable and does not create sidecars. |
| Non-double-counted attribution | `src/hoa_cli/mirror/analyze.py`, usage tests: Codex checkpoints and replayed deltas, separate GDD executions in a resumed session without adding overlapping raw usage, Claude session-wide fallback, parent/worker linkage, retry/review/rework roles. |
| Coverage and spend provenance | Usage and compare tests cover non-terminal GDD snapshots, missing Codex turns across representations, and truncated input. Truncation leaves any readable subtotals descriptive and withholds complete coverage, savings claims, and proposals. |
| Outcomes and comparison | `tests/hoa_cli/test_mirror_compare.py`: cohort-wide deduplication of confirmed defects, retry/rework in the numerator, joint provider/model alignment per cohort and task, unlinked outcomes excluded from Pareto ranking, and incomplete or confounded comparisons. |
| Text, JSON, and HTML | `tests/hoa_cli/test_mirror_report.py`: distributions exclude partially timed tasks, synthetic labeling, HTML escaping and self-containment, worktree boundary checks, and output paths that cannot overwrite inputs. |
| Idle and active overhead | Report tests check fresh non-Mirror CLI invocations for heavy Mirror imports, and check separately reported wall-clock and peak traced memory on a fixture. These metrics describe the analysis on that invocation, not provider or CLI startup overhead. |
| Proposal interoperability | Compare tests cover the [canonical proposal fixture](../../tests/fixtures/hoa.proposal.v1.json), schema and gate-weakening rejection, and hard negatives outside the scope of the proposed text. Generated proposals are recommendations, not applied edits. |

## 3. Synthetic scenario

[`canonical-synthetic`](../../tests/fixtures/mirror/canonical-synthetic/) contains two cohorts with
explicit `synthetic` origin and pinned local rates. The test asserts the following arithmetic, not
personal measured evidence:

| Metric | Baseline | Candidate |
|---|---:|---:|
| Canonical tokens | 1,000 | 10,000 |
| Priced USD | 0.001 | 0.010 |
| Accepted results | 1 | 1 |
| Unique confirmed defects | 0 | 2 |
| Verified outcomes | 1 | 3 |

The two additional outcomes cost 4,500 marginal tokens and $0.0045 each. Duplicate defect IDs and
unconfirmed findings do not increase the count. Both points are on the descriptive Pareto frontier;
`strict-quality` selects the candidate, while `balanced` and `budget-capped` select the baseline.
The report exposes the synthetic origin and does not authorize causal or savings claims.

## 4. Render and consumer checks

In the earlier verification, terminal output showed the synthetic banner, the before/after
distributions, and the frontier.
Chromium rendered the generated HTML bundle at 1440 × 1000 CSS pixels: all four tables and the
synthetic banner were present, the frontier and strict-quality selection were visible, and there
was no horizontal overflow or page error. The page had no scripts or external asset links. The
full-page screenshot is in the local bundle under the configured `artifacts_dir`. That fixture
invocation measured 19.703 ms and 225,229 bytes of peak traced memory for two turns; these are
observations from one run, not performance thresholds.

The Round 2 run loaded the Goal 0001 consumer from
[PR #264 at `ab868b82`](https://github.com/wxxb789/hoa/pull/264/commits/ab868b82ad47114723a2435e9ff63303239cc672).
The pinned consumer loaded Mirror's exported proposals for both cases: HTML and Markdown in label
metadata, and labels also containing gate-weakening and synthetic-evidence language. The tests
validated triggers for the canonical fixture and the exports, and checked that the consumer rejects
an ownership marker injection and a false hard-negative trigger.

## 5. Must-fail controls

- Adding real cache/reasoning subsets again to a canonical total is rejected. Duplicate Codex
  snapshots and GDD completion rows must not inflate usage or attempts.
- Coercing unknown spend to zero is rejected. Incomplete usage does not yield token savings,
  marginal token values, or proposals.
- Conflicting or unaligned cohorts cannot emit causal claims or enter preference selection as a
  matched candidate. Observational matching does not establish causality.
- A confirmed defect reported across outcome rows still counts once at its highest confirmed
  severity.
- Test fixtures need a synthetic label. A `measured` override cannot overwrite a synthetic origin,
  and top-level, nested, and proposal origins must agree.

## 6. Limits

- The bundled rate table has no model rates. Operators must supply a pinned local USD table for
  priced spend comparisons. The Mirror does not fetch current prices.
- Immutable SQLite reads may exclude newer data still in a WAL. They use only checkpointed state.
- Bootstrap median bounds use a fixed seed and 200 resamples for at least five complete task
  samples. Smaller samples report an explicit uncertainty warning.
