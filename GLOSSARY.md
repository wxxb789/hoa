# HOA

HOA reads the local session logs that agent runtimes write and turns them into mining trajectories, usage records, and Mirror profiles.

## Session logs

**Host**:
An agent runtime whose local session logs HOA reads, such as Claude Code, OMP, Pi, Codex, or Antigravity. A **Host** writes one or more **Session Log Formats**, and several **Hosts** can share one.
_Avoid_: runtime, agent, source

**Session**:
One conversation on a **Host**, identified by the **Host**'s own session id.
_Avoid_: thread, conversation, transcript

**Subagent Session**:
A **Session** spawned from another **Session** and attributed to it as its parent.
_Avoid_: sidechain, worker, child agent

**Session Log Format**:
One on-disk encoding of a **Host**'s session history at that **Host**'s latest schema, such as a JSONL transcript, an exec event stream, or a SQLite thread store.
_Avoid_: host format, transcript type, schema

**GDD Run Event Stream**:
A **Session Log Format** written by GDD rather than by a **Host**: the stdout events of a **Host** that GDD dispatched headlessly, saved with the run.
_Avoid_: events log, run log

**Session Event**:
One normalized fact read from a single record of a **Session Log Format**, such as a user turn, a tool call, a tool result, an error, or token usage, together with its locator in the log.
_Avoid_: step, row, observation
