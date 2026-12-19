# Stack Overlay: Elixir / Phoenix

- Verify every sibling error/enum/state-clause variant and `@final_states` clause precedence against live callers and UI/domain values (guard against `FunctionClauseError`).
- Verify ETS table ownership (never create long-lived ETS tables on transient `DBConnection` workers) and `:global.trans` lock keys.
- Avoid `FOR KEY SHARE` inside `REPEATABLE READ READ ONLY` transactions; re-verify owner-fence tokens on lock release.
- Terminate or disable orphan helper daemons (`epmd`) cleanly on container shutdown; prove real Phoenix WebSocket/Channel framing end-to-end (HTTP `101` Upgrade, not `4xx`).
