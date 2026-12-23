# `dsv41f-enhance`

Allowlist-gated ephemeral user-turn prompt steering and deterministic pre-tool runtime guards for **DeepSeek V4.1 Flash** sessions across 6 coding-agent harnesses.

Models not in the explicit allowlist (Claude, Gemini, GPT, DeepSeek R1/V3/V4/V4.1 Pro, etc.) pay **zero prompt tokens**, **zero message/system mutations**, and **zero tool interception overhead**.

## Architecture (Single Source of Truth)

All allowlist profiles, prompt fragments, stack marker mappings, and guard rules live once under `spec/` and are consumed directly by both the zero-dependency ESM JS/TS core and the stdlib Python Hermes adapter:

```text
extensions/dsv41f-enhance/
├── spec/
│   ├── rules.json                      # Explicit model allowlist, per-model profiles, env keys, guard rules
│   └── prompts/
│       ├── user-turn-suffix.md         # Bilingual ephemeral per-turn user-message steering suffix (default ON)
│       ├── core.md                     # Slim opt-in system prompt guidance (HOA_DSV41F_SYSTEM_PROMPT=on)
│       └── stacks/*.md                 # Ultra-terse per-stack overlays (opt-in with system prompt)
├── core/                               # Zero-dependency ESM core (Node 20+ and Bun)
├── adapters/
│   ├── pi-family.ts                    # Adapter for omp, pi, and omo (native / Senpi edition)
│   ├── opencode.ts                     # Native OpenCode V2 & V1 plugin (also OmO Ultimate / omo-opencode)
│   ├── dsh.mjs                         # Native DeepSeek Harness (Cordis) plugin
│   └── hermes/                         # Native Hermes Python plugin (plugin.yaml + __init__.py)
└── tests/
    ├── vectors.json                    # Cross-language parity test vectors (allowlist/effort + L28/L34)
    ├── vectors-l27.json                # Cross-language parity test vectors (L27 write guard)
    ├── dsv41f-enhance.test.ts          # Bun test suite (core, profiles, suffix injection, WT1/LP1/debug, vectors)
    ├── adapters.test.ts                # Bun test suite (JS/TS harness adapter contracts)
    ├── node-smoke.test.mjs             # Node 20+ built-in test runner smoke & parity suite
    └── test_hermes_parity.py           # Pytest parity & Hermes hook contract suite
```

## What Activates on Allowlisted Models (Default: DeepSeek V4.1 Flash)

1. **Explicit Allowlist + Per-Model Profile (`resolveModelProfile` / `isDsv41fModel`)**: Structured zero-regex matching after stripping provider prefixes, `@upstream` tags, route tags (`:free`, `:nitro`, ...), and trailing effort suffixes (`:high`, `:max`, `:low`, `:medium`, `:xhigh`, `:off`, `:none`, `#high`, `#max`). Matches `deepseek-v4.1-flash`, `deepseek-v4.1-flash-1214:high`, `opencode-go/deepseek-v4.1-flash#high`, `deepseek-v4.1-flash-fast:high`, etc., while bypassing all unlisted models with zero overhead.
2. **Ephemeral Per-Turn Bilingual User-Message Suffix (`injectUserTurnSuffix`, default ON)**: Appends `spec/prompts/user-turn-suffix.md` ephemerally to the latest real `user` message right before outbound LLM dispatch without mutating persisted transcripts or touching the system prompt (keeping prefix cache hot). Handles both string content and content-part arrays, skips tool-result-only and plugin-sourced user-role messages, and checks an idempotency sentinel to prevent double-appending.
   - `adapters/pi-family.ts`: `context` hook (OMP / Pi / OmO Native).
   - `adapters/opencode.ts`: V2 `session.hook("context")` and V1 `experimental.chat.messages.transform`.
   - `adapters/dsh.mjs`: `agent/pre-step` waterfall (clones and deep-freezes the entering `UserMessage` so DSH's `llm/stream` log-reconstruction invariant stays intact).
   - `adapters/hermes/`: `pre_api_request` / `pre_llm_call`.
3. **Opt-In Legacy System Prompt (`buildPromptAddon`, default OFF)**: System prompt stays untouched by default. Set `HOA_DSV41F_SYSTEM_PROMPT=on` to opt into appending slim `spec/prompts/core.md` plus cached workspace stack overlays (`spec/prompts/stacks/*.md`).
4. **Deterministic Pre-Tool Runtime Guards**:
   - **`L27`**: Blocks shell heredoc/redirection/inline-script file writes (`cat <<`, `echo >`, `python -c` file writers); directs to structured `write`/`edit` tools.
   - **`L28`**: Blocks hardcoded `/tmp/` paths and exit-code-hiding `| tail`/`| head` pipes on build/test commands.
   - **`L34`**: Quote-aware shell lexer blocking unescaped backticks or `$(...)` inside double-quoted CLI arguments (`gh`, `git commit`, `orca`, `linear`, `glab`, `jira`).
   - **`WT1` (Linked-Worktree Relative Path Guard)**: Detects linked git worktrees (`.git` file) via filesystem stat and blocks relative paths in `edit`/`apply_patch`/`write` with the resolved absolute path.
   - **`LP1` (Edit/Patch Retry Loop-Breaker)**: Tracks consecutive failed/blocked `edit`/`apply_patch` calls on the same file per session; blocks at `>= 3` consecutive failures until an intervening `read` or successful edit clears the streak.

## Configuration

| Environment Variable | Purpose | Default |
|---|---|---|
| `HOA_DSV41F_STEER` | Ephemeral bilingual user-turn suffix toggle (`off` / `0` / `false` / `no` disables immediately) | `on` (enabled for allowlisted profiles) |
| `HOA_DSV41F_SYSTEM_PROMPT` | Opt into legacy `core.md` + `stacks/*.md` system-prompt appending (`on` / `1` / `true` / `yes`) | `off` (prefix-cache safe) |
| `HOA_DSV41F_DEBUG` | Set to `1` / `true` / `yes` / `on` to emit structured `[dsv41f-enhance:debug]` lines to stderr on load, suffix injection, and guard blocks | unset (silent) |
| `HOA_DSV41F_ENHANCE_DISABLE` | Set to `1` / `true` / `yes` / `on` for an instant global kill-switch | unset (enabled for allowlisted models) |
| `HOA_DSV41F_ENHANCE_EXTRA_MODELS` | Comma-separated extra case-insensitive model substrings/patterns to allowlist | unset |
| `HOA_DSV41F_ENHANCE_SPEC_DIR` | Override path to the `spec/` directory (useful when copying a single adapter standalone) | bundled `../spec` |

## Install / Deployment (All 6 Harnesses)

Clone `wxxb789/hoa` (for example to `~/.local/share/hoa`), then wire the adapter for each harness you use:

1. **`omp` (oh-my-pi)**:
   Symlink or register `extensions/dsv41f-enhance/adapters/pi-family.ts` under your OMP extensions directory (e.g. `~/.omp/agent/extensions/dsv41f-enhance.ts` -> `<hoa>/extensions/dsv41f-enhance/adapters/pi-family.ts`).
2. **`pi` (Pi coding agent)**:
   Symlink or register `extensions/dsv41f-enhance/adapters/pi-family.ts` under `~/.pi/agent/extensions/dsv41f-enhance.ts` (or pass `--extension <hoa>/extensions/dsv41f-enhance/adapters/pi-family.ts`).
3. **`omo` (Oh My OpenAgent — depends on host edition)**:
   - **OmO Native (standalone `omo` CLI on Senpi, Pi-compatible)**: Symlink or register `extensions/dsv41f-enhance/adapters/pi-family.ts` under `~/.omo/agent/extensions/dsv41f-enhance.ts` (or `$OMO_CODING_AGENT_DIR/extensions/`).
   - **OmO Ultimate (OpenCode plugin edition / `omo-opencode`)**: Runs inside OpenCode, so install `extensions/dsv41f-enhance/adapters/opencode.ts` via OpenCode's plugin directory (`~/.config/opencode/plugins/dsv41f-enhance.ts` or `opencode.json`).
4. **`opencode` (OpenCode)**:
   - **OpenCode V2 (`>= 2.x`, verified against `opencode v2.5.1`) and newer V1 (`default.server`, e.g. `1.14.x`)**: Symlink or directly re-export `extensions/dsv41f-enhance/adapters/opencode.ts` under `~/.config/opencode/plugins/dsv41f-enhance.ts` (or register it in `opencode.json`: `"plugins"` with a plugin directory on V2.x, or singular `"plugin"` on V1.x). The default export (`OpenCodeV2Plugin`) satisfies the OpenCode V2 native plugin module contract (`{ id: "hoa-dsv41f-enhance", setup(ctx), server(input) }`), registering `session.hook("context")`, `tool.hook("execute.before")`, and `event.subscribe(...)`, while `default.server` retains V1 hook compatibility (`experimental.chat.messages.transform`, `experimental.chat.system.transform`, `tool.execute.before`, `tool.execute.after`, `event`).
   - **Legacy OpenCode V1 (`1.2.0`)**: Legacy OpenCode 1.2.0 invokes every module export as a plugin factory function (so importing the V2 object/string exports directly fails on 1.2.0). Use a 1-line factory-only wrapper in `~/.config/opencode/plugins/dsv41f-enhance.ts`:
     ```ts
     export { Dsv41fEnhancePlugin } from "<hoa>/extensions/dsv41f-enhance/adapters/opencode.ts";
     ```
5. **`dsh` (DeepSeek Harness)**:
   Register `<hoa>/extensions/dsv41f-enhance/adapters/dsh.mjs` as a Cordis plugin (`hoa-dsv41f-enhance`) in your `~/.dsh/cordis.yml` / plugin config.
6. **`hermes` (Hermes Agent)**:
   Symlink `<hoa>/extensions/dsv41f-enhance/adapters/hermes` to `~/.hermes/plugins/dsv41f-enhance` (or copy the folder and set `HOA_DSV41F_ENHANCE_SPEC_DIR=<hoa>/extensions/dsv41f-enhance/spec`), then explicitly enable it (Hermes plugins are opt-in by default):
   - Run `hermes plugins enable dsv41f-enhance`, **or**
   - Add `dsv41f-enhance` under `plugins.enabled:` in `~/.hermes/config.yaml`.

## Running Tests

```sh
# JS/TS core + adapter contract tests (Bun)
cd extensions/dsv41f-enhance && bun test

# Zero-dependency Node 20+ parity tests
cd extensions/dsv41f-enhance && node --test tests/node-smoke.test.mjs

# TypeScript strict typecheck (requires tsc on PATH)
cd extensions/dsv41f-enhance && tsc --noEmit -p tsconfig.json

# Python Hermes parity tests + lint + full hoa gate (from repo root)
uv run --locked pytest extensions/dsv41f-enhance/tests/test_hermes_parity.py
uv run --locked ruff check --config ruff.toml extensions/dsv41f-enhance
uv run --locked python .harness/check.py --group dsv41f-enhance
uv run --locked python .harness/check.py
```
