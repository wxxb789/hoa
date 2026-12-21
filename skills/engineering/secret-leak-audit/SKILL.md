---
name: secret-leak-audit
disable-model-invocation: true
description: >-
  Run a pre-commit or post-incident secret-leak audit across working trees, ignored directories, git
  history, remotes, and local agent/log/SQLite stores with masked reporting, full-population regex
  verification, and safe log-only redaction. Not for routine CI gate design (use
  mechanical-gate-design).
metadata:
  revision: "2"
  areas: "software-development"
  targets: "runtime-agnostic"
  summary: "find, classify, redact, and re-verify leaked credentials across working trees, git history, remotes, and SQLite log stores without leaking values or breaking operational auth stores"
  summary_zh: "凭据泄露审计与清理：覆盖工作区、Git 历史、远端与本地 SQLite 日志层，脱敏输出、全量正则核验且不破坏运行时凭据库"
  kind: "entry"
---

# Secret-leak audit

Find -> classify -> redact -> verify -> report. Two entry modes:

- **Pre-commit sweep:** before the first push of a new tree, sweep in the same session that stages
  the commit.
- **Post-incident recheck:** when a credential appears in a file, receipt, or log, scope every
  surface it could have reached — working tree, git history, remote, and local runtime stores.

## When to Use

- "Recheck for leakages", "is this safe to push?", "did key X leak?", or post-rotation residue checks.
- Pre-push audit of a new repository or imported tree.

Not for: general CI gate authoring (`mechanical-gate-design`) or repo-wide harness refactoring
(`harness-engineering`).

## Core rules

1. **Use standalone-token regexes, never bare substrings.** Bare `sk-` false-fires on ordinary text
   (`task-orders`, `risk-managed`). Anchor token prefixes (`(?<![A-Za-z0-9_])sk-[A-Za-z0-9_\-]{30,}`)
   and cover GitHub (`gh[pousr]_`, `github_pat_`), AWS (`AKIA`/`ASIA`), GCP (`AIza`), Slack
   (`xox[baprs]-`), PEM private keys, Hugging Face (`hf_`), Replicate (`r8_`), xAI (`xai-`), and JWTs.
   Classify every hit by its surrounding context before acting.
2. **Verify all candidates; never sample.** A `LIMIT 50` SQL query over hundreds of `LIKE '%sk-%'`
   rows misses real secrets when noise sorts first. Prefilter with `LIKE`, then regex-verify **every**
   fetched row in Python.
3. **Mask every hit you print** (prefix + length only, e.g. `sk-ab…(len67)`). Transcripts and logs
   are persisted; printing raw secrets spreads the leak.
4. **Redact before the first push; rotate any exposed secret.** Local redaction is defense-in-depth —
   any key that ever sat in a file or log should be rotated. State explicitly whether the value ever
   reached a remote.
5. **Never scrub operational credential stores or env-snapshot mechanisms.** Edit only log,
   transcript, receipt, or session-message layers. Never edit live `.env`, `auth.json`, tool
   credential/account tables, or 0600-permission shell env-snapshot files.
6. **Use file timestamps to dismiss binary false positives** (a file older than a key's creation
   cannot contain it), and write an audit log (counts and paths/rowids only, never values) under the
   configured scratch/artifacts directory.

## Sweep procedure

1. **Working tree (including gitignored dirs):**
   `uv run scripts/scan_secrets.py <root> [<root> ...]`
   Only if a script command fails (for example `uv` is not found), read
   [`references/troubleshooting.md`](references/troubleshooting.md).
2. **Git history:** search known fragments with `git log --all -S '<fragment>' --oneline`, or sweep
   all revisions with `git grep -lE '<pattern>' $(git rev-list --all)`.
3. **Remote:** inspect the pushed blob directly (`git show origin/main:<path>`), never assume local
   cleanup changed the remote.
4. **Local machine/runtime stores:** inspect configured agent/CLI session logs, tool-output caches,
   shell histories, and SQLite state DBs (for example `${XDG_DATA_HOME:-~/.local/share}/<agent>/`,
   `${XDG_STATE_HOME:-~/.local/state}/<agent>/`, and runtime-specific log/session directories).
5. **Classify -> redact -> re-verify:** redact flat log files in place; for SQLite message/log
   tables follow [`references/sqlite-redaction-recipe.md`](references/sqlite-redaction-recipe.md).

## Report shape

Masked findings table per surface -> executed redactions with zero-residue re-check counts ->
retained operational stores with reason -> key rotation recommendation -> SQLite WAL/free-page
caveat (`VACUUM` only on a quiesced store; rotation supersedes it).
