# Mining endpoint settings

Read before configuring or changing the decision endpoint for `judge` or `anchor-check`.

See [configuration lookup](configuration.md) for the generic skill-local pattern;
`hoa mine` resolves through `hoa_cli.config` with the `HOA_` names below. To prevent accidental data transfer
of local session history to a generic eval endpoint, `hoa mine` resolves **only**
`HOA_PRACTICE_MINE_*`, `[hoa-practice-mine]` in `skills.{toml,json,yaml,yml}`, and a provider shortcut from
`--provider`, `HOA_PRACTICE_MINE_PROVIDER`, or the config file's `provider` key.
It does **not** fall back to `HOA_DECISION_*`, `HOA_RUBRIC_JUDGE_*`, or
`HOA_EVALS_*` environment variables or to the shared
`$XDG_CONFIG_HOME/hoa/decision.{toml,json,yaml,yml}` file. The user config file is
`$XDG_CONFIG_HOME/hoa/skills.toml` (also `.json`/`.yaml`/`.yml`, fallback
`~/.config/hoa/skills.toml`; operator-only — `<repo>/.hoa/skills.*` is rejected).

| Key | Flag | Environment variable | Default |
|---|---|---|---|
| `provider` | `--provider` | `HOA_PRACTICE_MINE_PROVIDER` | none (`openai`, `gemini`, or `typesafe`) |
| `base_url` | `--base-url` | `HOA_PRACTICE_MINE_BASE_URL` | none without a provider (required for `judge` / `anchor-check`) |
| `model` | `--model` | `HOA_PRACTICE_MINE_MODEL` | none without a provider (required for `judge` / `anchor-check`) |
| `api` | `--api` | `HOA_PRACTICE_MINE_API` | `decisions`; also `gemini-decisions`, `systemone`, `chat-completions` |
| `workers` | `--workers` | `HOA_PRACTICE_MINE_WORKERS` | `16` |
| `api_key` | — | `HOA_PRACTICE_MINE_API_KEY` | none; required for a non-loopback base URL, optional for loopback. A provider's vendor variable is read only when the base URL is that provider's default. |
