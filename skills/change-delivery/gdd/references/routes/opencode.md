# OpenCode route (`--agent opencode`)

Requires [gdd](../../SKILL.md) and the OpenCode CLI in PATH, or an executable
path in `OPENCODE_BIN`. Select
`GDD_AGENT=opencode` for gdd stages, or pass `--agent opencode` to
[gdd's runner](../../scripts/agent_run.py).

Verified on OpenCode 2.3.0. The route runs
`run --standalone --format json --auto`, taking the prompt as the last argv
element. The private standalone server lives inside the agent process tree
so the runner can stop it with the run. Exit 0 also requires the last
`step_finish` reason to be `stop` with no error event.

- `--resume ID` maps to `-s ID`. A model maps to `-m MODEL`; if thinking is
  set, it becomes `-m MODEL#VARIANT`. Thinking without a model is rejected
  before a run directory is created. For `gdd.py stage`, these values come
  from `GDD_MODEL` and `GDD_THINKING` when set.
- On Windows, use a native executable for multiline prompts; the shared runner
  refuses newlines or shell metacharacters in argv passed to a batch shim.
- There is no native schema flag in this route: the stage prompts for JSON
  and the runner validates the result.

See [gdd transport](../transport.md) for detach, logs and
recovery. Check the stage result and run the repository's gates independently.
