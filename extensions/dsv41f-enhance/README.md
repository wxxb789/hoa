# `dsv41f-enhance`

Model-gated prompt enhancement and deterministic pre-tool shell guardrails for **DeepSeek V4.1 Flash** sessions across 6 coding-agent harnesses.

Non-DeepSeek-V4.1-Flash models (Claude, Gemini, GPT, DeepSeek R1/V3/V4/V4.1 Pro, etc.) pay **zero prompt tokens** and **zero tool interception overhead**.

## Architecture (Single Source of Truth)

All model-matching rules, prompt fragments, stack marker mappings, and shell guard rules live once under `spec/` and are consumed directly by both the zero-dependency ESM JS/TS core and the stdlib Python Hermes adapter:

```text
extensions/dsv41f-enhance/
├── spec/
│   ├── rules.json               # Canonical model regexes, env keys, stack markers, guard rules
│   └── prompts/
│       ├── core.md              # Universal DSv4.1F guardrails (<= 1.5 KB)
│       └── stacks/*.md          # Ultra-terse per-stack overlays (<= 500 B each)
├── core/                        # Zero-dependency ESM core (Node 20+ and Bun)
├── adapters/
│   ├── pi-family.ts             # Adapter for omp, pi, and omo (native / Senpi edition)
│   ├── opencode.ts              # Native OpenCode plugin (also OmO Ultimate / omo-opencode)
│   ├── dsh.mjs                  # Native DeepSeek Harness (Cordis) plugin
│   └── hermes/                  # Native Hermes Python plugin (plugin.yaml + __init__.py)
└── tests/
    ├── vectors.json             # Cross-language parity test vectors (model + L28/L34)
    ├── vectors-l27.json         # Cross-language parity test vectors (L27 write guard)
    ├── dsv41f-enhance.test.ts   # Bun test suite (core + shared vectors)
    ├── adapters.test.ts         # Bun test suite (JS/TS harness adapter contracts)
    ├── node-smoke.test.mjs      # Node 20+ built-in test runner smoke & parity suite
    └── test_hermes_parity.py    # Pytest parity & Hermes hook contract suite
```

## What Activates on DeepSeek V4.1 Flash

1. **Model Matcher (`isDsv41fModel`)**: Case-insensitive matching across platform naming variants (`deepseek-v4.1-flash`, `deepseek-v4.1-flash-fast`, `-eco`, `-lite`, `-preview`, `deepseek_v4_1_flash`, `deepseek-v41-flash`, `dsv4.1-flash`, `dsv41f`, `deepseek/deepseek-v4.1-flash`, `opencode-go/deepseek-v4.1-flash`, `openrouter/deepseek/deepseek-v4.1-flash:free`, etc.), while excluding other DeepSeek tiers (`deepseek-r1`, `deepseek-v3`, `deepseek-v4`, `deepseek-v4.1-pro`) and non-DeepSeek models.
2. **Dynamic Prompt Enhancer (`buildPromptAddon`)**: Injects concise core guidance (`<= 1.5 KB`) plus automatic stack-specific notes (`<= 500 B` each) detected from workspace marker files (`pyproject.toml`, `package.json`/`tsconfig.json`, `Cargo.toml`, `go.mod`, `*.fsproj`/`*.csproj`/`*.sln`, `mix.exs`).
3. **Pre-Tool Shell Guard (`inspectToolCall`)**: Zero-millisecond deterministic inspection on shell tools:
   - **`L27`**: Blocks heredoc/redirection file writes (`cat <<`, `cat >`, `echo >`, `printf >` to non-`/dev/null` targets) and inline `python`/`node` `-c`/`-e`/heredoc file writers; directs to structured `write`/`edit` tools.
   - **`L28`**: Blocks hardcoded `/tmp/` paths (directs to `$TMPDIR` or workspace temp helper) and exit-code-hiding pipes (`2>&1 | tail`, `| head` on build/test commands).
   - **`L34`**: Quote-aware shell lexer/state machine blocking unescaped backticks (`` `...` ``) or `$(...)` inside **double-quoted** arguments of CLI tools (`gh`, `git commit`, `orca`, `linear`, `glab`, `jira`), while safely allowing single-quoted strings and escaped sequences.

## Configuration

| Environment Variable | Purpose | Default |
|---|---|---|
| `HOA_DSV41F_ENHANCE_DISABLE` | Set to `1` / `true` / `yes` / `on` for an instant kill-switch | unset (enabled for matching models) |
| `HOA_DSV41F_ENHANCE_EXTRA_MODELS` | Comma-separated extra case-insensitive model substrings/patterns to match | unset |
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
   - **OpenCode V2 (`>= 2.x`, verified against `opencode v2.5.1`) and newer V1 (`default.server`, e.g. `1.14.x`)**: Symlink or directly re-export `extensions/dsv41f-enhance/adapters/opencode.ts` under `~/.config/opencode/plugins/dsv41f-enhance.ts` (or register it in `opencode.json`: `"plugins"` with a plugin directory on V2.x, or singular `"plugin"` on V1.x). The default export (`OpenCodeV2Plugin`) satisfies the OpenCode V2 native plugin module contract (`{ id: "hoa-dsv41f-enhance", setup(ctx), server(input) }`), registering `session.hook("context")`, `tool.hook("execute.before")`, and `event.subscribe(...)`, while `default.server` retains newer V1 hook compatibility (`experimental.chat.system.transform`, `tool.execute.before`, `event`).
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
