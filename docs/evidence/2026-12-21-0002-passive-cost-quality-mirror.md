# Evidence — Passive Cost–Quality Mirror, Attribution & Tradeoff Frontier

- [Goal 0002 contract](../goals/archive/0002-passive-cost-quality-mirror.md)
- [Implementation plan](../plans/2026-12-21-passive-cost-quality-mirror-plan.md)
- [Mirror user guide](../mirror.md)

## 1. Verification scope

The fix-stage checks cover Mirror and the HOA CLI, plus lint, formatting, document hygiene, and
public privacy. They do not replace the unified repository gate or independent exact-head review
required by the goal contract. The controller owns verification on the committed head.

| Check | Fix-stage result |
|---|---|
| `pytest tests/hoa_cli/test_mirror_usage.py tests/hoa_cli/test_mirror_compare.py tests/hoa_cli/test_mirror_report.py -v` | 79 passed |
| `pytest tests/hoa_cli -q` | 222 passed, 48 subtests passed |
| Ruff lint on Mirror, the usage extractors, CLI registration, and Mirror tests | Passed |
| Ruff format check on Mirror, the usage extractors, and Mirror tests | 15 files already formatted |
| `.harness/checks/check_doc_hygiene.py` | Passed; 40 documents scanned |
| `.harness/checks/check_public_privacy.py` | Passed |
| `git ls-files --eol` | 1,086 tracked paths; no CRLF or mixed line endings in the index |

The unified repository gate was not run in the fix stage.

## 2. Contract evidence

| Contract | Evidence surface |
|---|---|
| Read-only local source parsing and token normalization | `src/hoa_cli/history/usage.py`, `tests/hoa_cli/test_mirror_usage.py`: OMP/Pi, Claude Code, Codex rollout and SQLite, Cursor, Agy, and GDD states and ledgers. SQLite is opened immutable and does not create sidecars. |
| Non-double-counted attribution | `src/hoa_cli/mirror/analyze.py`, usage tests: cumulative checkpoints and later deltas, GDD dispatch vs completion, runner/session deduplication, parent/worker linkage, retry/review/rework roles. |
| Coverage and spend provenance | Usage and compare tests: unknown usage or prices remain null, estimates stay separate from exact local prices, and totals never price a partial token breakdown. |
| Outcomes and comparison | `tests/hoa_cli/test_mirror_compare.py`: cohort-wide deduplication of confirmed defects, retry/rework in the numerator, observed provider/model and task/outcome alignment, zero/negative gains, incomplete usage, confounded profile exclusion. |
| Text, JSON, and HTML | `tests/hoa_cli/test_mirror_report.py`: distributions, synthetic labeling, HTML escaping and self-containment, worktree boundary checks, and output paths that cannot overwrite inputs. |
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

The terminal output showed the synthetic banner, the before/after distributions, and the frontier.
Chromium rendered the generated HTML bundle at 1440 × 1000 CSS pixels: all four tables and the
synthetic banner were present, the frontier and strict-quality selection were visible, and there
was no horizontal overflow or page error. The page had no scripts or external asset links. The
full-page screenshot is in the local bundle under the configured `artifacts_dir`. That fixture
invocation measured 19.703 ms and 225,229 bytes of peak traced memory for two turns; these are
observations from one run, not performance thresholds.

Goal 0001's `validate_proposal_record` and `validate_proposal_triggers` accepted both the canonical
fixture and the generated proposal. The same consumer rejected the old hard negative containing
review, merge, and verification terms when substituted into either record.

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
