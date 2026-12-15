---
name: hermes-forget
description: Forget a topic from long-term memory — explicit, snapshotted, tombstoned.
metadata:
  summary: "remove a topic from the fact store and MEMORY/USER after a pre-delete snapshot"
  summary_zh: "经事前快照，把某个主题从事实库与 MEMORY/USER 中删除"
  kind: entry
---

# forget

## Trigger

The owner explicitly asks to remove a topic from long-term memory:

- `/forget <topic>`
- "忘掉 X / 把 X 从记忆里删掉 / 以后别提 X 了"

An explicit `/forget` **is** the authorization to delete — do not ask again for
confirmation. Do protect it with a snapshot first.

## Flow

1. **Find candidates.** `fact_store search "<topic>"`; when the topic names a
   person or thing, also `fact_store probe <entity>`. Collect fact ids + text.
   Check the always-on memory files for matching entries too.
2. **Snapshot before any deletion.** Write
   `$HERMES_HOME/state/forget-snapshots/<YYYYmmddTHHMMSS>-<slug>.json` holding
   `{topic, ts, facts:[{id, content, category, trust}], memory:[...]}`.
   `slug` = topic lowercased with every non `[a-z0-9]` run collapsed to `-`.
   Never delete before this file exists.
3. **Delete.**
   - Each matched fact: `fact_store forget {fact_id}` — permanent, keeps history
     and a tombstone. If the fact merely *changed* rather than being wrong, prefer
     `fact_store end {fact_id, valid_to}`; ask the owner only when the two readings
     differ materially.
   - Matching memory lines: `memory` `remove` (whole entry) or `patch` (narrow span).
4. **Report.** One short paragraph: counts + the forgotten ids + the snapshot path.

## Guarantees the platform already gives (do not rebuild)

- `fact_store forget` writes a tombstone (the id, never the text). The
  `dream-forget-sweep` cron cleans the dreaming plugin's copies from those
  tombstones, so the nightly consolidation does not re-add a forgotten fact.
- The weekly reflection history is not rewritten; a forgotten fact simply stops
  being recalled.

## Boundaries

- Only ids returned by a search/probe in *this* run — never forget from a guess.
- No matches: say so and change nothing (write no empty snapshot).
- Credentials and secrets are never read, so they are never in scope.
