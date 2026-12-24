# DeepSeek V4.1 Flash steering

This optional extension adds a bilingual suffix to user text sent to **DeepSeek V4.1 Flash** and **Flash Fast** on OMP, Pi, OmO Native, OpenCode V2, and Hermes. It does not intercept tools. Configure any tool restrictions in the host.

The suffix appears once per real user message in the outbound request, not in the transcript or system prompt. The extension skips messages marked synthetic, agent-authored, or plugin-authored, and tool-result-only messages. Adding a new turn does not change how earlier messages are rewritten.

The two exact base IDs in `spec/rules.json` match case-insensitively after removing the provider prefix and an optional `low`, `medium`, `high`, or `max` effort suffix (`:` or `#`). The free model is not included: it is not among the configured default routes. Unlisted models are not steered; hosts still dispatch the context or middleware hook.

| Setting | Behavior |
|---|---|
| `HOA_DSV41F_STEER=off` | Turns off the suffix. `0`, `false`, and `no` are equivalent. |
| `HOA_DSV41F_ENHANCE_DISABLE=1` | Turns off the extension's changes. `true`, `yes`, and `on` are equivalent. |
| `HOA_DSV41F_DEBUG=1` | Appends one JSONL record per rewritten outbound request. Off by default; no log is opened or written when off. |

The log is `${XDG_STATE_HOME:-~/.local/state}/hoa/dsv41f/steering.jsonl`. It includes a timestamp, adapter, model, and event name, but no prompt or response text. Set debug before loading the adapter.

The [paired suffix pilot](../../evals/results/2026-12-24-dsv41f-suffix-ab.md) reports accuracy, tokens, elapsed time, and estimated cost with steering off and on.

## Load an adapter

| Host | Entry point |
|---|---|
| OMP, Pi, OmO Native | Register `adapters/pi-family.ts` as a Pi-family extension. |
| OpenCode V2 | Re-export the default from `adapters/opencode.ts` as an OpenCode V2 plugin. |
| Hermes | Link `adapters/hermes/` into the Hermes plugins directory as `dsv41f-enhance` and enable it. |

Keep the adapters with the checkout so they can read the bundled spec. If the spec cannot be loaded, registration logs one warning and installs no hooks.
