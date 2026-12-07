# Adoption evidence: reading what a project proves about itself

Depth for step 3–4 of `external-project-review`: where a working project keeps the proof, how to read its
gates for holes, and how to check an installer against our machine. Generic across projects; substitute
real names of the artifacts you find.

## 1. Where the evidence of working lives

Look in this order. The first two are worth more than the README's feature table combined.

| Artifact | What it gives you | How to use it |
|---|---|---|
| Release acceptance manifest (e.g. `.github/release-acceptance.json`) + its checker script | The project grading itself: which capabilities passed, which were waived, and why | Parse it; print the split. The waiver reasons are the honest part |
| The job in CI that runs the acceptance checker | Whether the manifest has teeth or is decoration | A check that runs only in a nightly job, or after the release is published, is not a gate |
| Doctor / `check` / verified-status records shipped to users | Distinct statuses (`ready` vs `search_ready` vs `unverified`) reveal how much a "working" claim covers | A status that means "some action passed once" is not "the capability works" |
| `constraints.txt` / exact version pins / vendored stand-ins | Which upstream breakage they have already been forced to work around | Version pins with a comment are past incidents |
| Test files named after a report, advisory or incident | The maintainer's boundary list — what they now defend | Read these before the happy-path tests |
| CHANGELOG / release notes of the last two releases | Where the sharp edges were | Cross-check against the manifest: waivers usually reappear here |

Compute counts by script, never by eye — a 40-row manifest read visually produces a number you cannot
defend. Print `rows / passed / failed / waived`, the union of keys, the distinct dates and OSes, and the
backends used, then quote only the printed values.

Interpretation rules:

- **A declared feature with no artifact behind it is `Inference`; an acceptance row is `Fact`.** Keep the
  two apart in the report even when the feature obviously exists.
- A single date and a single OS across every acceptance row means one-machine, one-day evidence. Say so.
- A waiver with a written reason is *more* trustworthy than a clean sheet: it proves someone ran the
  thing and chose to ship it broken on purpose.
- A capability the manifest does not list at all is untested, not broken. Both go in the report as
  "declared but not evidenced".

## 2. Reading a gate for its blind spots

Before recommending someone's gate, answer these. Any "no" is a blind spot to report — not a reason to
reject the mechanism, but a reason not to quote it as a guarantee.

1. Is the required set re-derived from live code, or declared in the manifest being checked? Declared
   means the artifact can delete a requirement by deleting a row.
2. What does the source digest cover, and what does it skip? A digest with an exclusion list built from
   path *names* (any path part equal to a given string) silently stops invalidating a whole subtree the
   day someone creates that directory. Prefer include-by-extension; report exclusions as holes.
3. Which fields are checked only for truthiness? A self-declared platform string, or an "os" that any
   non-empty string satisfies, passes as coverage.
4. Is provenance self-reported by the recorder? If the row's method field is the only thing separating
   "real process" from "mock", the gate is an honour system.
5. Does evidence expire? A gate whose proof never ages reports yesterday's success forever.
6. Can an empty success pass? The check must reject `passed` with nothing returned — otherwise "ran"
   counts as "worked".
7. Are exceptions legal, and are they forced to carry a reason naming a real requirement? Unreasoned,
   free-form waivers turn the gate into paperwork.

## 3. Auditing an installer against our machine

Run this against the install / setup / management modules before writing the word "install" anywhere:

```bash
# what does it write outside its own directory?
grep -rn "\.hermes\|\.claude\|\.codex\|\.cursor\|/skills\|expanduser\|HOME" \
  <snapshot>/<pkg>/runtime/ <snapshot>/install* <snapshot>/setup* 2>/dev/null
```

Then read each hit and classify it:

- **Writes into our runtime** (`~/.hermes`, our skills directory, another agent's config dir): it will
  mutate the session that is serving the owner. Red-zone, owner approval, never a "quick trial".
- **Second credential store** outside the managed one: a new secret store to back up, migrate and audit.
- **Resident process / fixed port** (a browser on a debug port, a daemon): lives on the host forever.
- **Self-updating upstream packages** the project installs at setup and on every update: the supply
  chain we do not control.

Report the specific paths and `file:line`, because "it needs some setup" is not a blast radius. Also
state that the review itself installed and executed nothing — that sentence is what lets the owner trust
an artifact that quotes a live-looking record.

## 4. Shape of the report

Per mechanism, four fields, always in this order: **mechanism → the guard that enforces it (`file:line`)
→ cost (LOC, deps, maintenance) → the layer here that would carry it** (instruction / config / skill /
script / runtime source; runtime source means owner-decision scale).

Then rank them by value per cost, cheapest first, and close with an explicit *reported but not
recommended* section, each entry with the number that made it unaffordable. The owner reads the ranking
and the rejections; the mechanism prose is reference material behind the artifact path.

Options to close on: adopt mechanisms (no new dependency), evaluate the capability in a disposable
environment (never on the serving host), or archive and revisit when a task actually needs it. Name the
cost of each.
