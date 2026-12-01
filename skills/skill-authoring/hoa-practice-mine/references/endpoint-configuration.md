# Mining endpoint settings

Read before configuring or changing the decision endpoint for `judge` or `anchor-check`.

See [configuration lookup](configuration.md). To prevent accidental data transfer
of local session history to a generic eval endpoint, `hoa mine` resolves **only**
`HOA_PRACTICE_MINE_*`, its `config.yaml`, and the legacy `SESSION_HISTORY_MINING_*`
alias. It does **not** fall back to `RUBRIC_JUDGE_*`, `GHC_DECISIONS_*`, or `EVALS_*`.
The config file is `$XDG_CONFIG_HOME/hoa-practice-mine/config.yaml` (fallback
`~/.config/hoa-practice-mine/config.yaml`).

| Key | Flag | Environment variable | Default |
|---|---|---|---|
| `base_url` | `--base-url` | `HOA_PRACTICE_MINE_BASE_URL` | none (required for `judge` / `anchor-check`) |
| `model` | `--model` | `HOA_PRACTICE_MINE_MODEL` | none (required for `judge` / `anchor-check`) |
| `api` | `--api` | `HOA_PRACTICE_MINE_API` | `decisions` (`decisions` or `chat-completions`) |
| `workers` | `--workers` | `HOA_PRACTICE_MINE_WORKERS` | `16` |
| `api_key` | — | `HOA_PRACTICE_MINE_API_KEY` | `dummy` |
