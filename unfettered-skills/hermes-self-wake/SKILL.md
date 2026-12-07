---
name: hermes-self-wake
version: 1.0.0
description: "Use when the assistant should check back later on its own and wake only if something changed — a deferred re-check that costs no tokens while the state is unchanged. Hermes-coupled (wake queue + dispatcher + the 5-minute tick cron). Not for fixed schedules: use hermes-cron."
author: Zoe
license: MIT
metadata:
  hermes:
    tags: [hermes, proactive, scheduling, self-wake, sentinel, cron]
---

# Hermes Self-Wake

Defer a future re-check on a condition you cannot time in advance, and wake the
profile only when there is something new to say. Unchanged state costs nothing.

## When to use

| You hear / see | Do |
|---|---|
| "check back after the deploy lands", "nudge me if the PR gets a review", "follow up if it stalls" | `enqueue` with a `--check-script` |
| "remind me at 09:00 / every Monday" — a *known* time | use `hermes-cron`, not this |
| "one long task, tell me when it's done" | `enqueue` with a check on the task's status/log |

Anti-trigger: a fixed schedule belongs in `hermes-cron`. Self-wake is for the
case where the *timing is uncertain* and a cheap local probe can tell whether
anything changed.

## Mechanism

Three parts, all already installed:

- **Queue** `~/.hermes/state/wake_queue.json` — items `{id, profile, reason,
  wake_at, check_script, last_hash, retry, max_retries, backoff_min, ttl_at}`.
  Global cap 15 active items.
- **Dispatcher** `~/.hermes/scripts/wake-dispatcher.py` — `tick` (5-min cron,
  `[ops] self-wake tick`, `no_agent`, `deliver local`) and `enqueue`.
- **Wake** = `hermes send -t bot-chat:<profile>` injects a message the profile
  answers; if nothing needs saying it replies `[SILENT]`.

`tick` logic: prune (TTL 48h / retry cap / cap 15) → for each due item run its
`check_script` (`bash -lc`, 30s) and hash stdout+stderr →
**no baseline yet, or hash unchanged → record + defer (`retry+1`, next =
`now + backoff_min`), never wake**; changed, or no `check_script` → wake.

## Enqueue

```bash
python3 ~/.hermes/scripts/wake-dispatcher.py enqueue \
  --profile default --at +90m --reason "check if the deploy finished" \
  --check-script 'systemctl --user is-active foo >/dev/null 2>&1 && echo up || echo down' \
  --backoff-min 30 --max-retries 3 --ttl-h 48
```

`--at` accepts `+90m` / `+2h` / an epoch / an ISO time. Keep `--reason` one line
and actionable; it is pasted into the wake prompt.

## Design the check_script

- **Deterministic and cheap**: it is polled every `backoff_min`; print a
  stable snapshot (a status word, a git sha, a count). Empty output when the
  condition is not met is fine — the *change* is what fires.
- **First tick only records the baseline** and defers. A wake with a check
  fires on the second differing sample, not the first — expect one cycle of lag.
- Non-interactive, no prompts, no side effects. Parameterize paths (no host
  literals) if the script lives in the Hermes scripts tree.

## Silence gate (in the wake prompt)

The injected prompt carries four questions; if any fails, reply only `[SILENT]`:
① material new information or a flipped state? ② actionable within 2h?
③ this channel has not been pinged for something non-urgent in the last 2h?
④ will the reply give a conclusion + ≤3 concrete next steps?
No delta / no decision → stay silent. This is what keeps self-wake from
becoming noise.

## Pitfalls

- A wake is a *new* agent turn; its answer is judged by the four questions, so
  do not enqueue a wake you would not want delivered.
- `hermes send -t bot-chat:<profile>` needs the profile to exist; an unknown
  profile makes `wake` fail and the item retries with backoff until the cap.
- Do not use self-wake for a fixed time — that is a cron job, and duplicating
  it wastes a queue slot.
