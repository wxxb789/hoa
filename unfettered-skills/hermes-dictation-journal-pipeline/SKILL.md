---
name: hermes-dictation-journal-pipeline
description: "Run a daily voice/text dictation channel that lands into a notes vault: transcribe verbatim, then route the day's entries into the vault's own layers. Use when such a channel must be built, extended or debugged. Not for one-off audio transcription."
license: MIT
metadata:
  hermes:
    tags: [dictation, journal, vault, transcription, cron, routing, idempotency]
---

# Dictation → journal pipeline

## Outcome

A channel the operator talks into freely each day (voice or typing), where every day's entries end
up transcribed verbatim, kept as the audit copy, and **routed** into the right notes-vault layer
(journal entry, work chronology, task inbox, link intake) with no filing by hand.

Two stages, one pipeline: `collect` (deterministic) and `organize` (model-assisted). Both are
idempotent, and a day with no dictation produces no output at all.

## When to use

| You hear / see | Do |
|---|---|
| "voice journal / dictation channel", "每天说两句", "转写进笔记" | Stages + configuration below |
| Digest or routing lands in the wrong place, or duplicates | `references/routing-and-digest.md` |
| Re-runs churn or duplicate; cron speaks when idle; entries after midnight | `references/operations.md` |
| Why the split, where the model runs, why the cache key | `references/architecture.md` |

**Not for**: transcribing one audio file (plain transcription), or designing the vault's taxonomy —
that belongs to the vault's own `AGENTS.md` / `STRUCTURE.md`.

## Configuration

Resolve every environment value at run time: CLI flag → env var → config file → documented default.
There is deliberately **no portable default** for the vault root or the channel id; the pipeline
refuses to guess.

| Key (env) | Meaning | Default |
|---|---|---|
| `VOICE_LOG_FORUM` | channel/forum id that opens one post per day | none — required |
| `VOICE_LOG_VAULT` | notes-vault root the entries land in | none — required |
| `VOICE_LOG_HANDOFF_DIR` | verbatim handoff + digest cache directory | `<workspace>/handoff/voice-log` |
| `VOICE_LOG_SECTION` | heading of the machine-owned section in the daily note | the channel's own label — set it |
| `VOICE_LOG_PROMPT` | one-line opener posted with each day's thread | a permission-giving line — set it |
| `VOICE_LOG_INBOX_TAG` | tag that moves a personal task into the vault's attention inbox | the vault's inbox tag |
| `VOICE_LOG_MODEL`, `VOICE_LOG_WHISPER` | transcription model / binary | `small`, `whisper` on `PATH` |
| `VOICE_LOG_ORG_PROVIDER`, `VOICE_LOG_ORG_MODEL` | model used by `organize` | the runtime's configured default |
| `VOICE_LOG_REPORT_AFTER` | local `HH:MM` after which the last run posts its receipt | `23:00` |

## Invariants

1. **The verbatim transcript is the source of truth.** Model output is a view layered above it,
   never a replacement.
2. **One writer per region.** One component owns the daily-note section; the model stage writes a
   *cache*, and the deterministic stage renders it. Everything outside that section must survive
   byte-for-byte across re-runs.
3. **Idempotent and silent.** Re-running a stage on unchanged input writes nothing and prints
   nothing. A day without dictation never notifies.
4. **The model never writes the vault.** It emits structured data; deterministic code renders and
   places it.
5. **Write down the negative scope before enabling unattended writes into a private domain**: what
   is only ever listed as a candidate, what is never touched (hand-curated hubs, other blocks),
   and who commits (the operator's own sync job, never this pipeline).

## Pitfalls

- **Key the cache on the transcript, not the handoff file** — the handoff carries a fetch
  timestamp, so hashing it re-runs the model on every poll with identical content.
- **Hermes `cron --script` takes a bare filename, not arguments.** Keep arguments in a tiny
  launcher, and chain `collect → organize` inside that launcher so ordering is guaranteed.
- **Exclude the bot's own messages.** The opener and the receipt are otherwise ingested as
  dictation and transcribed back into the note.
- **A model failure must never block the verbatim landing.** Collect first; organize second and
  optional from collect's point of view.
- **Anchor the section on `^## `, not `^### `.** The lookahead stops at the next `## `, so a digest
  can live as `### ` subsections above the verbatim inside one machine-owned section.

## Validation

Run each stage twice for the same day and assert all three: the second run prints nothing, the
daily note's byte hash is unchanged, and the section body survives the vault's other daily writers.
`references/operations.md` has the commands and the before/after probe.

## Additional resources

- `references/architecture.md` — the two-stage split, where the model runs, single-writer
  boundaries, cache-key design.
- `references/routing-and-digest.md` — classification contract, digest layout, task/link/work
  routing, tag conventions, marker-block upserts.
- `references/operations.md` — cron and launcher wiring, silence rules, cross-midnight coverage,
  validation commands, rollback.
