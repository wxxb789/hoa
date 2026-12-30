# Configuration

How every value that differs between installs is supplied to this skill.

Resolution order, everywhere:

```
CLI flag → environment variable → <repo>/.hoa/skills.{toml,json,yaml,yml} (optional) → $XDG_CONFIG_HOME/hoa/skills.{toml,json,yaml,yml} (fallback ~/.config/hoa/) → documented default
```

- **User config file:** `$XDG_CONFIG_HOME/hoa/skills.toml` (preferred; also `.json`, `.yaml`, or
  `.yml`), falling back to `~/.config/hoa/skills.toml`. All skills share one file with a section
  per skill (e.g. `[gdd]`, `[spin-breaker]`, `[rubric-judge]`). Keeping multiple formats for the
  same stem in the same directory raises `ConfigError`.
- **Optional repo override:** `<repo>/.hoa/skills.{toml,json,yaml,yml}` overrides user config for
  that repository when present using a **strict fail-closed allowlist** (`REPO_ALLOWED_KEYS`): only
  explicitly vetted, non-executable, repo-contained metadata keys are accepted (`goal_glob` for
  `gdd`, bounded inside the repository root; `parking_bundle` for `spin-breaker`, validated as a
  single safe bundle name). Every other key — including gates, launchers, templates, stage skills,
  `base_branch`, GC budgets, agent/model/profile/thinking, external commands, endpoints,
  credentials, rate/worker budgets, state/path roots, and any unlisted key — is operator-only and
  rejected in repository `.hoa/skills.*` with `ConfigError`.
  Both `.hoa` and the selected `skills.*` file must resolve inside the repository root. A file link
  may point outside `.hoa` to another location in the same repository; links and directory junctions
  that resolve outside the repository raise `ConfigError` even for an operator-only lookup.
- **Key names:** inside `[<skill>]`, clean lowercase keys (e.g. `model`, `thinking`) and
  uppercase env-style keys (e.g. `GDD_MODEL`, `GDD_THINKING`) both resolve cleanly; specifying both
  aliases in the same section raises `ConfigError`.
- **Environment variable:** one variable overrides one key. Its name is
  `<SKILL_BIG_SNAKE>_<KEY_BIG_SNAKE>`, except that a key already shaped like an environment variable
  (`GDD_STATE_FILE`) is used verbatim.
- **Default:** documented in the skill's SKILL.md; "no default" is stated where the operator must
  supply the value.

A skill may, and should, read that file to customise itself. What it may not do is encode one
machine's answer as the only answer.

A skill whose scripts resolve values ships its own copy of `skill_config.py`:
`resolve(skill, key, *, flag=None, env=None, default=None, root=None, repo_root=None, allow_repo=False)`
returns the value (defaulting to operator-only; callers opt into the repo allowlist explicitly), and
`explain(...)` also returns which step supplied it; run with `--skill <name> --key <KEY>` it prints the
value and its provenance.
