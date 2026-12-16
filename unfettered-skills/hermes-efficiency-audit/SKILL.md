---
name: hermes-efficiency-audit
description: Audit Hermes prompt/tool/skill/DB overhead.
version: 1.0.0
author: Hermes Agent
license: MIT
metadata:
  summary: "measure system-prompt, tool-schema, skill-index, memory and session-DB overhead; cut the biggest first"
  summary_zh: "量化 Hermes 的 system prompt、tool schema、skill index、memory 与 session DB 开销，按大头先砍"
  kind: entry
  hermes:
    tags: [hermes, performance, audit, prompt, skills]
    related_skills: [hermes-operations, hermes-models]
---

# Hermes Efficiency Audit

## When to Use

Owner asks to make Hermes faster / leaner / cheaper, or a deep review finds prompt or
session-store bloat. Read-only measurement first; every edit is a separate, backed-up step.

## Measure

Run `scripts/prompt-budget.py` (read-only). It reports:

- latest text system prompt bytes and the `<available_skills>` section bytes;
- latest tool-schema JSON bytes, tool count, and the largest schemas;
- `MEMORY.md` / `USER.md` bytes against their configured limits;
- `state.db` size, session/message counts, and age buckets.

Then run the routing audits from `hermes-models`: `scripts/audit-routing-inventory.py` and
`scripts/audit-config-drift.py`. Treat their findings as candidates, not commands: profile
isolation makes many diffs intentional.

## Cut order (highest leverage first)

1. **Tool schemas** — the largest single block. Add unused large tools to
   `tools.tool_search.defer` (whole-list JSON via `hermes config set`), or remove an unused
   toolset from `platform_toolsets.<surface>`. Keep a tool discoverable via tool_search before
   removing its toolset.
2. **Skill index** — disable skills that are neither used nor in the profile's
   `allowed_skills`; keep rare skills discoverable by re-enabling when needed.
3. **Memory** — consolidate near-full `MEMORY.md` / `USER.md` before the limit rejects new
   facts; keep P0 rules, drop stale wording.
4. **Session DB** — `state.db` over ~500 MB: check `dbstat`; `state_meta` admission
   results and FTS are the usual bloat. Schedule `hermes sessions optimize-storage` in a
   maintenance window (it refuses while the gateway holds the DB; never `--force` live).
5. **Routing** — fix self-fallbacks, unpinned agent cron jobs, and reasoning-effort drift;
   prove a changed route with a real one-shot and the session row.

## Skill library audit (set-wide)

When the owner asks for a full audit of the installed skills, run the hoa set-audit workflow
(`hoa-skill-set-audit`, when present) plus `hoa-skill-curate` for provenance and freshness. Keep the
pass **report-only** until the owner names the fixes: an audit does not edit, disable, or delete skill
content.

1. **Define the population first.** Offered set = the active profile's `hermes skills list`
   (`allowed_skills` + `skills.disabled` as the source of truth); disk set = `find -L ~/.hermes/skills
   -name SKILL.md` (skill name = parent dir). Report offered-not-on-disk, offered-twice, and
   hidden-but-offered (`disable-model-invocation: true` while still listed).
2. **Check closure and links.** Relative `../` links resolve in the hoa repo but not through the host
   symlink farm (`~/.hermes/skills/<category>/<name>`); report `closure-missing` /
   `closure-physical-only` separately from a broken local pointer. Verify every pointer exists.
3. **Hygiene findings.** Body-over-limit, unreferenced files, `.bak-*` clutter inside skill dirs,
   hub-lock updates/orphans, and archive duplicates.
4. **Evidence artifact.** Write `~/claw/tasks/<date>/skill-audit/REPORT.md` with `inventory.json` and
   `offered.txt`; state scope (single-context static, no runtime A/B) and that no skill content
   changed.
5. **Repair is a separate owner-approved pass.** The owner picks items; execute through
   `hoa-skill-curate` (backup → edit → verify) and keep report-only until then.

## Proof

Re-run `scripts/prompt-budget.py` after a fresh session; report before/after bytes and tool
count. Run `post-update-check.py`, `contract-drift-check.py`, and `hermes cron doctor` after
any config change. Never edit Hermes source.
