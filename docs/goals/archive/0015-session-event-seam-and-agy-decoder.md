# Goal 0015 — Session Event seam and the Antigravity decoder

Status: completed
Cycle Budget: 4-8h (justified: the seam is proven only when a real decoder feeds all three consumers, so the event vocabulary, shared tool pairing, and the Antigravity decoder land together; max 24h full cycle)
Prerequisite: none
Design: [`docs/plans/2026-12-27-session-log-decoders-design.md`](../../plans/2026-12-27-session-log-decoders-design.md)

## Purpose & Intended Advance

Establish the **Session Event** seam with its first **Session Log Format**: the Antigravity
transcript. Today mining, usage, and Mirror profile each parse Antigravity separately or not at
all. Usage reads every JSONL file (four copies of one **Session** plus `history.jsonl`), finds no
tokens because it looks for a nested usage dict, and would treat cache as part of input. Mirror
profile does not support Antigravity at all.

After this goal, one decoder reads one record and emits **Session Events**. All three consumers
read Antigravity through it, and they agree on one **Session**'s facts. Antigravity is the
smallest format, so it fixes the event vocabulary and the shared tool-pairing aggregation before
the larger formats arrive.

## Material Scope & Non-Goals

- In scope:
  - The Session Event vocabulary and locator contract.
  - Shared tool call ↔ result pairing, with the pairing key declared per format (order for
    Antigravity).
  - The Antigravity decoder, following the design record's format table: read only
    `transcript_full.jsonl`, additive cache, upstream step-status enum.
  - Mining, usage, and Mirror profile reading Antigravity through the decoder.
  - The `unsupported: <format> lacks <fact>` report for facts this format cannot give (subagent
    link).
- Non-goals:
  - Other formats.
  - Session identity changes (Goal 0021).
  - Deleting `EXIT_ERR_RE` for other formats.
  - Antigravity `file:` URI handling beyond keeping it outside the decoder.

## Done when

1. **Observable pass condition:** For one synthetic Antigravity fixture **Session**,
   `hoa history extract`, `hoa mirror analyze`, and `hoa mirror profile --session` all succeed.
   They report:
   - the same user-turn count, tool-call count, and tool-error count;
   - exactly one **Session**;
   - token totals computed from the top-level `PLANNER_RESPONSE` integers with cache added to
     input.

   Every emitted event carries a `file:line` locator.
2. **Judging artifacts:**
   - A cross-consumer test runs that fixture through all three consumers' public CLI and compares
     the facts above. The fixture is a committed synthetic Antigravity layout containing
     `transcript.jsonl`, `transcript_full.jsonl`, chunk copies, and `history.jsonl`.
   - The PR lists every behaviour change.
   - `uv run --locked python .harness/check.py` passes, including the Mirror AST import guard and
     the lazy-load test.
3. **Must-fail controls:**
   - Making usage read every `*.jsonl` again turns the cross-consumer test red, because the
     session and turn counts multiply.
   - Treating cache as included in input turns it red.
   - Pairing tool results by anything other than order turns it red.
   - Importing `urllib` into the decoder fails the Mirror AST guard.
4. **Stop & report rules:**
   - Stop if the Session Event vocabulary cannot express a fact one consumer needs without a
     consumer-specific field. Report the conflict; do not widen the event into a session object.
   - Stop at 24h active; report active time and external wait separately.
