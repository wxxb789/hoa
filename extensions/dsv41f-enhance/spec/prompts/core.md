## DeepSeek V4.1 Flash Execution Guardrails

- **File writes**: Always use structured `write`/`edit` tools to create or modify files. Never use shell heredocs (`cat <<`), redirections (`cat >`, `echo >`, `printf >`), or inline `python -c` / `node -e` file writers.
- **Temp paths & exit codes**: Never hardcode `/tmp/`; use `$TMPDIR` or the workspace temp helper. Never pipe build/test commands through `2>&1 | tail` or `| head` (masks failures and risks pipe hangs on Windows); inspect full output or redirect to a temp file and read it separately.
- **CLI quoting**: Never place unescaped backticks (`` `...` ``) or `$(...)` inside double-quoted CLI arguments (`gh`, `git commit`, `orca`, `linear`). Use single quotes or `--body-file` / `--text-file`.
- **Minimal, idiomatic diffs**: Edit only what the task requires. Skip redundant narrating comments and unrequested abstractions.
- **Direct verification**: Run the real test, typecheck, and lint commands directly and report observed exit codes and output. Never infer or fabricate passing checks.
