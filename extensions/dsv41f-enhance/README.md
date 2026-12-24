# DeepSeek V4.1 Flash enhancement

This optional extension steers **DeepSeek V4.1 Flash** (`deepseek-v4.1-flash` and `deepseek-v4.1-flash-fast`) on OMP, Pi, OmO Native, OpenCode V2, and Hermes. DSH uses the shell guard but does not steer messages.

The steering suffix is applied to each real user message in the outbound request. It does not change the transcript or system prompt. It skips user-role messages marked synthetic, agent-authored, or plugin-authored, and tool-result-only messages. Earlier transformed messages remain unchanged as later turns are added.

Just the two base IDs in `spec/rules.json` match, case-insensitively, after removing the provider prefix and an optional `low`, `medium`, `high`, or `max` effort suffix (`:` or `#`). The free model is not included: it is not among the configured default routes.

## Configure

- `HOA_DSV41F_STEER=off` disables the suffix without affecting shell checks. `0`, `false`, and `no` also disable it.
- `HOA_DSV41F_ENHANCE_DISABLE=1` disables steering and shell checks. `true`, `yes`, and `on` also disable them.
- `HOA_DSV41F_DEBUG=1` writes diagnostic lines to standard error in the JS adapters.

The shell checks cover shell file writes, hardcoded `/tmp/` paths, build/test pipelines through `head` or `tail`, and shell quoting in selected CLI calls. They do not protect every way to write files (and do not replace host permissions).

## Load an adapter

| Host | Entry point |
|---|---|
| OMP, Pi, OmO Native | Register `adapters/pi-family.ts` as a Pi-family extension. |
| OpenCode V2 | Re-export the default from `adapters/opencode.ts` as an OpenCode V2 plugin. |
| DSH | Register `adapters/dsh.mjs` as a Cordis plugin. |
| Hermes | Link `adapters/hermes/` into the Hermes plugins directory as `dsv41f-enhance` and enable it. |

Keep adapter paths relative to the checkout so they can find the bundled rules and suffix. If the spec cannot be loaded, registration logs one warning and installs no hooks.
