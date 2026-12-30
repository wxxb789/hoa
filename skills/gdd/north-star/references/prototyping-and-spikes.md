# Low-Cost Prototypes, Interactive Visions & Technical Spikes

Read this before creating any prototype, mockup, simulation, or spike during design exploration.

## 1. Choose the Right Artifact for the Uncertainty

Pick the cheapest artifact that lets the user or engineer react to **real behavior** instead of
abstract prose:

| Uncertainty | Preferred Disposable Artifact | What Reaction / Evidence It Produces |
|---|---|---|
| UI layout, interaction feel, user journey, information hierarchy | Self-contained interactive HTML/CSS/JS prototype (single file or small bundle) with realistic synthetic states (empty, happy path, dense/error, mobile/desktop) and clickable alternative layouts | Concrete reaction ("A is too noisy, keep B's filter but expose status") instead of abstract preferences |
| CLI ergonomics, flags, output readability, error diagnostics | Runnable stub script or recorded command transcript showing real inputs, happy path, and failure diagnostics | Immediate clarity on flags, defaults, exit codes, and pipe/scriptability |
| Workflow / state transitions / multi-actor handoffs | Runnable state simulation or worked trace over realistic edge scenarios | Exposes deadlocks, race windows, missing recovery transitions, and authority gaps |
| Performance, parser edge cases, library/OS behavior, feasibility | Isolated technical spike measuring real timings, memory, exit codes, or API responses on representative inputs | Hard pass/fail facts that settle architecture before committing to a Goal |

## 2. Isolation, Safety & Non-Promotion Invariants

Every prototype or spike obeys five rules:

1. **Declare the question up front:** state in 1–2 lines what uncertainty the artifact tests and
   what result would change the design.
2. **Isolate outside tracked production code:** place user-facing HTML/UI prototypes, mockups, and
   backing assets in a self-contained bundle subfolder under the configured `artifacts_dir`
   (outside the git working tree — resolved via the operator's `artifacts_dir` config or default
   `${XDG_CACHE_HOME:-~/.cache}/hoa/scratch/<repo>/<slug>/artifacts`, or the target repository's
   configured scratch/artifacts directory when installed standalone) so users and subsequent turns
   can inspect them. Reserve OS temp directories strictly for
   process-local technical spikes destroyed on exit — never use OS temp for user-facing HTML
   prototypes, and never drop `.tmp/`, `.scratch/`, or throwaway prototype files into tracked source
   directories.
3. **Zero real data or external side effects:** use synthetic/anonymized fixtures only. Never
   mutate production databases, live user configs, external APIs, or personal installs.
4. **Verify what was actually shown:** open/run the artifact yourself (browser/headless check for
   HTML prototypes, real execution for CLI/spikes) and explicitly separate:
   - *Directly observed behavior* (what actually ran/rendered and passed),
   - *Mocked/simulated boundaries* (what was faked for speed),
   - *Still unverified risks* (what production implementation must still prove).
5. **Never silently promote prototype code:** disposable prototypes optimize for learning speed,
   not production invariants, error handling, or security. If the user approves the direction,
   capture the learned behavior and invariants in the living Core Design, then build production
   code cleanly through normal verified increments (`define-goal` / `gdd` or direct engineering).

## 3. Running the `Artifact -> Reaction -> Revised Design` Loop

1. Present the concrete artifact (with path/preview or runnable command) and **2–3 specific reaction
   prompts** focused on the real decision ("Does Flow A's error recovery feel obvious, or does B's
   inline banner work better?").
2. Treat pushback, confusion, or "neither of these" as high-value signal: revise the artifact or
   reframe the problem rather than defending the first draft.
3. Once a direction settles, record *what the prototype taught* (and what was rejected) in Core
   Design and mark the prototype disposable so stale mockups are never mistaken for the contract.
