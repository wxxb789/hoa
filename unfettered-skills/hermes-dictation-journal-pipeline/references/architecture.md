# Architecture: why two stages

## The split

| Stage | Nature | Owns |
|---|---|---|
| `collect` | deterministic, no model | fetch the day's messages, download + transcribe audio, write the verbatim handoff, render the daily-note section |
| `organize` | model-assisted | classify the day's entries, write the digest cache, route work items / tasks / links |

Reasons, in order of how much pain each removes:

1. **Availability.** Transcription and landing keep working when the model endpoint is down, rate
   limited, or misconfigured. The transcript is the irreplaceable artifact; the digest is derived
   and can be regenerated later with `--force`.
2. **Auditability.** The classification is a cache file next to the transcript, so a bad routing is
   diagnosable without reading model logs, and re-classification is one command.
3. **Single writer.** The vault region has exactly one writer (see below), which keeps the
   deterministic stage in control of the file even though a model decided the content.

## Where the model runs

- Take the provider/model from the **runtime's own configuration** rather than a hard-coded id, so
  an operator changing the default changes this pipeline too.
- For scheduled, unattended work prefer the runtime's background/free pool; operator-facing
  interactive work may use the default front-line model.
- Call it as a **one-shot, no-tools print-mode invocation** of an available agent CLI. Do not
  hand-roll HTTP/SSE against the provider from the pipeline script.
- Ask for **strict JSON only**; render markdown in code, never in the model. Formatting drift in
  model output is otherwise indistinguishable from content drift, and it breaks diffs.

## Single-writer boundary and the cache bridge

The daily note is a shared file: other scheduled jobs own their own blocks in it.

```
handoff file  --(organize)-->  digest cache  --(collect, on every render)-->  daily-note section
```

- `organize` writes the cache, then **re-invokes `collect` for that day** so the section re-renders
  from the cache.
- Because `collect` renders from the cache on every run, a later `collect` (for example the next
  day's cross-midnight re-check of yesterday) cannot drop the digest.
- The section regex must terminate on the next `## ` heading, so `### ` subsections
  (digest, then verbatim) stay inside one machine-owned section.

## Cache key

```
key = sha256(transcript body)      # not the whole handoff file
```

The handoff's header carries a fetch timestamp that changes on every poll. Hashing the whole file
means the model re-runs twice a day on identical content and the digest can flap between two
readings of the same sentence. Hash the transcript section only.

## Failure isolation

- Missing handoff → nothing to organize → exit silently, success.
- Model call fails or returns non-JSON → the stage exits non-zero; the verbatim landing already
  happened, and the digest cache keeps its previous value.
- Cache present and transcript unchanged → exit silently **before** any network call.

## Boundaries this design does not cross

- The model never receives write access to the vault; only the deterministic stage merges rendered
  markdown into the file.
- Nothing deletes operator content: the stage only replaces its own marker-delimited block or its
  own machine-owned section.
- Committing is out of scope, on purpose: the vault's own sync job owns history, so the pipeline
  cannot produce half-staged trees.
