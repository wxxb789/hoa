# Mid-spin rescue

Read the recent turns plus read-only `git status --short` and `git diff --stat`.

1. Extract mixed-in **side quests and meta-ideas** that expanded the original
   acceptance envelope. Offer to park each via `park --kind side-quest` after
   confirmation; see [Commands](commands.md).
2. Output **at most 5 lines** of plain reckoning:

| Line | Content |
|---|---|
| 1 `Outcome` | The single original user-visible result requested. |
| 2 `Last verified fact` | The last directly observed fact, with exact `file:line`, command exit, or target surface. |
| 3 `Eliminated vs. live guesses` | Which hypothesis line 2 ruled out (say `0 eliminated` when none), versus the live unfalsified guesses. |
| 4 `Discriminating probe` | One minimal read-only command or observation that splits or falsifies the top live hypothesis, stating what pass vs. fail proves. |
| 5 `Decision` | `A. Run probe`: execute only the line-4 read-only probe. `B. Freeze & Park`: write a 4-line restart breadcrumb via `park --kind breadcrumb` and stop cleanly. `C. Retire branch/approach`: record the falsified lesson via `park`, then await explicit rollback authorization before touching Git state. |

## Breaking patch-to-pass review loops (root-cause consult)

When a bounded review/fix loop repeats the same defect class across >= 3 rounds, or each fix round
grows the reviewed diff without strictly shrinking findings (a gain > 1 fix operator), stop patching
counterexamples and run one read-only root-cause consult before any further edit:

1. **Require three answers (ban line-level patch recipes):** (a) what is the root cause of the
   recurring class, (b) what structural or contract change closes the invariant (or narrows the claim
   at an unowned boundary), and (c) how do we tell the root is closed rather than suppressed.
2. **Pass a class-history table, not prose:** list per round which finding classes retired,
   recurred at a new site, or were introduced by the round's own fix.
3. **Adjudicate against the tree before acting:** settle factual disagreements between lanes by
   reading the cited code directly; if the loop cannot converge under the current scope, supersede
   and re-cut to one minimal end-to-end unit rather than raising the round cap.
