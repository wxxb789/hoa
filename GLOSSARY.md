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
One on-disk encoding of a **Host**'s session history at that **Host**'s latest schema, such as a JSONL transcript or a SQLite thread store. A **Host**'s stdout event stream is not one: no consumer reads it.
_Avoid_: host format, transcript type, schema

**Session Event**:
One normalized fact read from a single record of a **Session Log Format**, such as a user turn, a tool call, a tool result, an error, or token usage, together with its locator in the log.
_Avoid_: step, row, observation

## Rubric scoring

**Rubric Stage**:
A set of typed questions that a decision endpoint answers about one text, such as a span of a **Session**, plus the axes that score those answers: a mechanism choice with its routine labels and one novel label, and an ordered score. It is neither a GDD stage nor a skill of kind `stage`.
_Avoid_: stage (unqualified), stage config
