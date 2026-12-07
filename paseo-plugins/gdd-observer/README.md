# gdd-observer

A Paseo plugin that shows **gdd launcher runs** as a first-class Paseo surface. The gdd delivery
loop dispatches every stage as a detached headless agent run that outlives the session that started
it; each run writes its own run directory, so without this plugin that progress is invisible in the
app. This plugin opens a live `runs` screen from the **GDD runs** sidebar footer and shows an
agent-scoped **GDD** pill in chats that launched recorded GDD runs.

It is a **read-only observer**: it never writes into a run directory, never finalizes a run, and
never signals a process.

## Surfaces

| Surface                     | What it does                                                                                       |
| --------------------------- | -------------------------------------------------------------------------------------------------- |
| Sidebar footer **GDD runs** | Opens the unfiltered run list on the selected host. |
| Composer **GDD** pill       | Shows the active stage and goal, concurrent workers, or the latest goal when quiet. Remains visible after workers settle. Open it to inspect recent goals and follow a run without leaving the chat. |
| Screen `runs`               | Status summary over the whole scan (a proportional state bar, per-state counts, live/stale/flagged, turns/tools/cost), then a newest-first run list with state and liveness badges, the model each run used, elapsed time, turns/tools/cost, current tool, stale warnings; selecting a run opens its live tail, answer tail, and file paths. |
| Settings screen             | Run root override, poll interval, activity and answer tail limit, and the resolved root with its status summary. |

Both layouts are supported: on compact widths the list and the detail stack with a back row, on wide
windows the list sits beside the detail. Every color comes from the host theme, and all text is
translated (`en`, `zh-CN`).

## Data contract

The same package runs in Paseo on Windows, macOS, and Linux. The daemon reads paths on its own
machine using its native filesystem and process probe. HOA CI checks the package on all three OSes.

The plugin reads only what a run writes. Run root resolution, in order:

1. the plugin setting `runRoot`;
2. `GDD_RUN_ROOT` in the daemon process environment;
3. `$XDG_STATE_HOME/gdd/runs`;
4. `$HOME/.local/state/gdd/runs` (the documented default);
5. `%LOCALAPPDATA%\gdd\runs` on Windows.

A setting or `GDD_RUN_ROOT` is authoritative: a missing path is reported as missing rather than
silently replaced. Without either, the first path that exists on disk wins, and the UI always shows
the resolved root, its source, and every candidate, so a misconfigured path diagnoses itself.

Each run is `<root>/<YYYY-MM-DD>/<slug>/`:

| File                 | Meaning                                                                                                |
| -------------------- | ------------------------------------------------------------------------------------------------------ |
| `state.json`         | `state` (`running`, `done`, `killed`, `failed`), `exit`, `cwd`, `started`, `ended`, `duration_s`, `model`, `thinking`, `max_time`, `session_id`, `pid`, `agent_pid`, counters, loss accounting. `model` is what the launcher requested: `provider/model`, a link such as `@sol_high`, or absent when it left the choice to the tool's own default. |
| `events.ndjson`, `events.1.ndjson` | Current event segment and, after rotation, the previous segment. The observer tails the current segment; assistant events can identify the model that actually ran. |
| `events.stats.json`  | Legacy byte-accounting file (`total_bytes`, `retained_bytes`, `dropped_bytes`, `truncated`). The shared runner records loss in `state.json`. |
| `answer.md`          | Final assistant text, written when the run finalizes.                                                   |
| `lock`               | Legacy `{pid, agent_pid, backend, started_at}` fallback for liveness.                                     |
| `finalized`          | Present once the run ended; holds the exit code.                                                        |
| `lineage.json`       | Optional GDD-dispatch metadata: `goal` and `stage` from the dispatcher, and `parentAgentId` when the native Paseo adapter inherited one. Validated and included in both list and follow summaries (4 KiB maximum). |

The **Run lineage** section shows the recorded goal and stage, and the initiating Paseo agent ID
when available, with a link back to that agent on the same host when Paseo supports it. Old runs and
direct adapter starts may have no lineage. The plugin never infers a parent from a workspace, the
run's own session ID, process IDs, or filename. Filtered lists show the host label and stats for the
matching runs; **Show all runs** clears the filter.

Derived per run:

- **state**: from `state.json`; a missing file is `unknown`, never success. `finalized` is
  authoritative, so a stale `running` state plus `finalized` is classified from the exit code
  (`0` = `done`, `130`/`137`/`143`/`-2` = `killed`, otherwise `failed`).
- **liveness**: `settled` when `finalized` exists; otherwise `running` while any recorded pid is
  alive, `stale` when every recorded pid is confirmed gone, `unknown` while unproven. Absence of
  `finalized` with a dead pid is reported `stale`, never `done`.
- **counters**: `turns` counts `turn_end`, `tool_calls` counts every `*tool*start*` event, `cost`
  sums assistant `message_end` usage. Live OMP and Pi runs can use the current event segment until
  it rotates. The launcher's `state.json` counters take precedence after rotation or finalization,
  and for other headless routes. The UI labels the source. Event-derived counters are partial if
  the log rotated, was spliced, or contains an unusable line; launcher counters follow the
  launcher's partial flags.
- **current tool**: the last `tool_execution_start` without a matching `tool_execution_end` in
  a run that has not finalized.
- **model attribution**: `requested` is `state.json`'s `model` verbatim, with a concrete
  `provider/model` split at the first `/` and a link (`@flash_max`) kept whole. `observed` is every
  model the retained assistant events name, with the number of messages each answered, in first-seen
  order. Finalized runs with launcher counters show the requested model on a cold list; observed
  models become available after following the run or from a fold already cached at the same log
  revision. A run that requested nothing shows a tool default next to the observed model, when known.
- **status summary**: the whole scan folded into counts per state and per liveness verdict, plus the
  totals of turns, tool calls, and cost over the runs that report them. It also reports how many
  runs supplied counters, how many are partial, and how many carry a warning, so a total is never
  read as complete when it is only what was reported.
- **loss accounting**: `eventsTruncated` and `eventsDroppedBytes` take the largest value reported by
  `state.json`, `events.stats.json`, and the splice marker when the event log has been folded.

### Liveness details

On Windows, `process.kill(pid, 0)` is libuv's `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` plus
`GetExitCodeProcess`, so a clean result and `EPERM` both prove the process exists; `EPERM` is never
read as death. An `ESRCH` verdict is unproven, so it is confirmed against one batched `tasklist`
listing, reused for 30 seconds, and run **off the scan path** (the next scan sees the verdict), so
a host with slow process listing cannot stall the screen. A failed listing leaves the previous
verdict in place instead of inventing death; failed attempts also have a 30-second reuse window.
An uncertain inline probe continues refreshing a previously confirmed verdict. A newer inline
proof of life is not overwritten by an older listing's absence, and a listing invoked before a pid
was first observed cannot prove its absence. On POSIX `process.kill(pid, 0)` is authoritative.

With successful OS listings, a conservative disappearance observation budget includes up to 8 seconds remaining
on a listing already in flight, its completion-based 30-second reuse window, another 8-second listing
timeout budget, and up to two scan intervals. This is 50 seconds at the screen's default 2-second
cadence, or 66 seconds with only the settings screen's 10-second cadence. A causally skipped listing
still opens the shared reuse window; it does not trigger a per-pid bypass. This is a scheduling/timeout
budget, not an OS/event-loop response-time SLA. OS failures have no finite confirmation bound; they
never turn uncertainty into `stale`.

## Settings

| Setting          | Default | Bounds        | Meaning                                              |
| ---------------- | ------- | ------------- | ---------------------------------------------------- |
| `runRoot`        | `""`    | 32,767 UTF-16 code units | Absolute path on the daemon host; empty resolves the order above. |
| `pollIntervalMs` | `2000`  | 500–60000     | Scan interval for the list and the selected run's tail. |
| `tailLines`      | `80`    | 10–500        | Maximum activity items and answer lines shown from their respective byte windows. |

Each plugin installation stores one bounded settings document on its daemon. Observation does not
append history or persist run data; per-poll diagnostics are not forwarded to the daemon log.
Paseo controls retention for its own logs, and the launcher owns its run artifacts. The list, the
selected detail (including lineage), and the file-path listing use `runs.list`, `runs.follow`, and
`runs.paths` respectively.

The mounted list, settings screen, and Composer popover share one list-query polling owner per host.
The fastest requested interval wins; settings still requests 10 seconds. Owner unmount transfers
polling to the remaining surfaces. A root-setting save refreshes
the shared scan. A joining surface waits for the active owner's next scheduled refresh, at most
the elected interval (at most 10 seconds when settings is mounted); reopening as the sole observer
still refetches stale data and retries an initial error immediately, including a one-commit surface
replacement. Selected-run following keeps its own configured cadence.
In compact mode the hidden list stops observing while the selected run is open. An open settings
screen still polls at its own cadence, and returning to the list resumes observation.

Each host installation has one agent-directory subscription and one revisioned scan in flight at
most. With no mounted list observer, the pill controller scans once at installation and refreshes
in response to agent updates or while a worker is still active; confirmed stale workers alone do
not keep it polling. Detached refreshes are throttled to at least 3 seconds (5 seconds until a
mounted surface reads the host setting). Idle, settled hosts
hold no scan timer. Only runs whose recorded `parentAgentId` matches the chat's agent appear in
its pill and popover. Paseo presents the popover above the Composer on desktop and as a sheet on
mobile. It shows at most four running or stale workers and six recent goals, grouping consecutive
retries in each goal's stage trail. Select a row to see live activity, the answer preview, and recent
stage attempts inline. **All runs** and **Full view** open the agent's filtered list or selected run
on the same host. The sidebar remains available on hosts without Composer pill registration.

**Recent activity** shows assistant progress, tool actions, failures and aborts, and log splice
markers from OMP/Pi, Codex, and Claude logs. It omits protocol bookkeeping, successful duplicate
tool ends, private reasoning, and missing timestamp placeholders. Counters still fold silent
frames; displayed activity does not change the retained byte window or the answer tail.

Overlapping list requests share one archive walk. The first request returns all summaries; later
requests can send their revision to receive only changed and removed rows, plus the full ID order
when it changes. Totals always describe the full returned population. A client with no retained
base gets a full snapshot. If the root becomes unavailable after a successful scan, the list keeps
the last known rows with a warning for up to 30 seconds; an unreadable date retains its last known
rows until that date can be read or is removed. Changing the configured root discards the old view.

## Trust model

Plugins are trusted, unsandboxed code. On the daemon host this plugin's server subprocess reads run
directories under the resolved root and spawns `tasklist` (Windows only) to confirm process
liveness. It writes nothing, kills nothing, and needs no credentials. Logging is restricted to
counters, tool names, and paths: transcript bodies, prompts, answers, and tokens are never logged.
Client code runs inside Paseo and uses only the plugin SDK and React Native primitives.

## Commands

Requires a Paseo daemon and app satisfying the manifest's `>=0.15.4` requirement. From a clean
checkout, complete the [development setup and checks](#development) first, then run these commands
from the HOA repository root. Installation is opt-in: copying or testing this directory does not
enable it, checkout checks do not certify a running installation, and automated tools must obtain
explicit permission before enabling the daemon-wide plugin switch.

The plugin id changed from `gdd-run-observer` to `gdd-observer`. Install and verify the new id
first, then remove the old one only if it is still installed — `paseo plugin remove` errors when
the id is absent. Settings are stored per plugin id on each host, so the renamed plugin starts
with defaults: reapply the run root override, poll interval, and tail length in the new
**Settings** screen. Observation is read-only, so the launcher's existing run data is preserved.

```bash
# install or refresh the renamed plugin first, from the HOA repository root
paseo plugin install ./paseo-plugins/gdd-observer
paseo plugin reload gdd-observer
paseo plugin ls
paseo plugin logs gdd-observer

# retire the pre-rename id only if it is still installed (remove errors when the id is absent)
paseo plugin remove gdd-run-observer

# stop or remove
paseo plugin disable gdd-observer
paseo plugin enable gdd-observer
paseo plugin remove gdd-observer

# the daemon-wide switch (do not flip to false unless every plugin should stop)
# edit $PASEO_HOME/config.json: "pluginsEnabled": false, then: paseo reload
```

## Development

Use npm with Node.js 20.19.4 or newer, as required by the locked React Native dependency. From a
clean checkout, install from the committed lockfile and keep npm's cache inside the repository's
ignored artifact directory; do not copy `node_modules` or caches from another installation.

```bash
cd paseo-plugins/gdd-observer
npm ci --cache ../../.tmp-artifacts/gdd-observer/npm-cache
npm run typecheck   # tsconfig.json (client + shared, no Node types) and tsconfig.server.json
npm test            # offline client surfaces and server suites against synthetic data
npm test -- --project client   # client behavior only; no Paseo host, window or network
GDD_LIVE_ROOT=<run root> npx vitest run server/tests/live-check.test.ts   # opt-in live check
```

Layout: `shared/` holds the Zod RPC and settings contracts, `server/` the filesystem and liveness
work, `client/` the surfaces (`runs-browser` the browser, `status-strip` the status summary and
badges, `model-card` the model attribution, `labels` the state and liveness key/color maps),
translations, and styles. Tests live in `server/tests/` and `client/tests/`.

Client tests render the actual components with `react-test-renderer` matching Paseo 0.16.1's React
19.2.3. The development React Native version also matches the host (0.86.3).
Dependabot ignores React, React Native, the test renderer, and their type packages; update them
together with `@getpaseo/plugin` to match the Paseo host. The SDK's
translation runtime, RPC validation, and React Query remain real. Only host-injected
React Native/UI primitives, settings persistence, clipboard and toast services are test adapters;
RPC responses are synthetic and never connect to a daemon. The client project fixes the timezone to
UTC and cleans up renderers and query caches after every test. Literal text, accessible props,
interactions and retained event-row instances are asserted instead of snapshots.

These checks do not verify Paseo's widget implementations, native accessibility announcements,
clipboard permissions, pixel layout or platform fonts. The renderer emits React's deprecation
warning; it is a development-only dependency pinned to the current React version. Identical event
occurrences have no source ID: distinct occurrence slots are retained, but eviction of one identical
leading event cannot identify which physical occurrence survived. No host-independent test can
recover identity the source does not supply.

The standalone plugin's evidence archive (behavior-to-test maps, deletion controls, scale
measurements) and its archived goal contracts are not part of this checkout; the suites under
`server/tests/` and `client/tests/` are the executable record.

## Known limits

- **Polling, not subscriptions.** The live tail uses bounded RPC polling, which also works on
  Paseo 0.15 hosts. Polling stops as soon as the last observing surface unmounts. File revision
  checks reuse unchanged event counters and bounded event/answer tails; warmed unchanged polls
  read and parse zero retained-event bytes. Small appends extend cached tails; large appends rebuild
  only the bounded tail, while the independent counter fold still reads all new event lines.
  Replacement, shrink and detected splicing invalidate the retained revision. Event and answer
  windows are capped at 256 KiB and 64 KiB. Visited tails use separate estimated memory budgets
  of 16 MiB and 2 MiB; small file bodies share a 16 MiB estimated budget. These are cache budgets,
  not process RSS limits.
- **Windowed list, whole-scan facts.** The SDK FlatList mounts a viewport window instead of every
  known run, retaining the same newest-first membership and global status totals. Directory
  discovery, sorting and cold full responses still scale with total runs. Scans reuse finalized
  summaries while directory metadata is unchanged, and recheck file revisions at least every
  30 seconds on the next poll. In-place edits may take that long to appear in the list if the
  detail isn't open. For finalized runs with launcher counters, list scans check the event log's
  presence and size without opening it. Event-only fields are populated by `runs.follow` or reused
  from a matching cached fold. Other runs still fold their event logs during list scans; that work
  scales with retained log bytes. Filesystem metadata is not an atomic multi-file snapshot, so
  concurrent launcher writes can still span scan observations.
- **Writer and filesystem signals.** Incremental tails follow the launcher's append-between-replacement
  or splice protocol. Arbitrary in-place growing rewrites are not that protocol. Revision caches
  depend on file identity, size, mtime and ctime; a same-size rewrite hidden within a coarse filesystem
  timestamp tick may be indistinguishable from unchanged content. Metadata-only changes can cause a
  conservative reread. Offscreen rows mount on the host's scroll/render schedule in batches of 10;
  a variable-height list can require progressive scrolling rather than a single jump to its end.
- **Spliced logs are not always valid NDJSON.** The launcher's compaction can leave a line that
  glues the JSON it cut to the `truncated` marker it inserted. The parser tolerates it, counts it as
  an unusable line, and reports counters folded from that log as partial.
- **Retained-window counters.** The shared runner rotates between two segments; legacy runs may
  instead contain a `truncated` marker. The event fold sees only the current segment. Use the source
  and partial labels to distinguish that fold from the runner's totals.
- **Retained-window model attribution.** The model that actually ran is read from the assistant
  events the log still holds, so a heavily spliced log may name fewer models than the run used, and
  a run with no assistant event shows only what the launcher requested. The model card explains
  where its numbers came from.
- **Unproven liveness reads `unknown`.** On Windows the first scan of a stale run shows `unknown`
  until the background listing confirms it; a run is only ever labelled `stale` after the OS stops
  listing its pid. Windows retains the 4,096 most recently observed PID records; overflow may
  leave verdicts unknown. POSIX uses fresh signal-zero checks without retaining PID history.
- **No kill.** Killing a stale run needs an explicit user action and signaling a run is outside the
  read-only contract, so no `killRun` RPC exists.
- **Answer tails are capped.** `answer.md` and the event window are read from the last 64 KiB and
  256 KiB respectively; larger content is truncated at the head.
