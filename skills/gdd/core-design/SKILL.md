---
name: core-design
description: >-
  Active product and engineering design partner for vague ideas, technical proposals, or existing
  product evolution: challenge the problem, iterate via low-cost prototypes/spikes, and maintain a
  living Core Design. Not for narrow boundary specs (spec-convergence), goal queues (define-goal),
  or direct fixes.
metadata:
  revision: "1"
  areas: "software-development,work-management"
  targets: "runtime-agnostic"
  summary: "active AI product and engineering design partner: challenge problems, iterate via low-cost prototypes and spikes, and maintain a progressive living Core Design"
  summary_zh: "主动式 AI 产品与工程设计伙伴：质疑原问题、用低成本原型/探针迭代反馈，并维护渐进式活 Core Design"
  kind: "entry"
  produces: "core-design"
---

# Core Design

**Outcome:** Converge on a grounded, living Core Design (`docs/core-design.md` or the repository's
convention) — or an explicit decision to reframe or not build — by confronting real product and
engineering uncertainties with concrete artifacts, prototypes, and evidence before writing goal
queues or production code.

**Done:** Either (a) the living Core Design separates stable principles/commitments/invariants from
revisable decisions, hypotheses, shipped reality, and open questions, with every critical trade-off
and testing seam anchored to evidence; or (b) the user accepted a reframed problem or explicit
decision not to build.

**Safe failure:** When decisive user, usage, or technical evidence is missing, name the exact
uncertainty and propose the smallest isolated prototype, spike, or evidence lookup to settle it —
never pad a questionnaire or invent certainty.

## Boundary & Neighbor Ownership

- **Use for:** Vague ideas, product direction, technical proposals, brownfield product evolution,
  and architectural design where the *right problem, user journey, or system shape* is still open.
- **Keep separate — reuse, never duplicate:**
  - `grilling`: stress-testing one already-framed decision tree via rapid Q&A rounds.
  - `spec-convergence`: locking narrow scope boundaries, `AC-*`, and one testing seam when the
    product shape is already chosen.
  - `codebase-design`: deep-module vocabulary and interface seams inside code; borrow its terms
    (`module`, `interface`, `depth`, `seam`, `adapter`) rather than inventing a second vocabulary.
  - `define-goal`: verification-first rolling-wave decomposition into ready `<= 1 day` Goals once
    Core Design principles and next capabilities are clear.
  - `reverse-align` / `Reflect`: post-increment comprehension alignment and historical usage
    retrospectives — feed their observed evidence back into living Core Design updates.
  - **Direct fixes:** Small, obvious bugs or one-line edits stay direct; do not invoke Core Design.

## Operating Posture

1. **Adapt to demonstrated expertise.** Read the user's code, artifacts, and phrasing first. Match
   their technical depth — skip textbook explanations for experts, and translate unfamiliar
   mechanisms into plain physical behavior when a domain is new.
2. **Proactively fill product blind spots.** Surface unmentioned users, failure journeys, migration
   or brownfield coexistence costs, operational ownership, abuse/privacy edges, and what real
   product success looks like beyond shipping code.
3. **Challenge the original problem first.** Before designing a solution, test whether the framing
   is right using actual repo/usage/research evidence, cross-domain analogies, and inversion (*how
   could this fail, worsen the status quo, or solve the wrong problem?*). Explicitly include
   **reframe** and **do not build / remove instead** as live options whenever evidence warrants.
   Read [references/challenge-and-alternatives.md](references/challenge-and-alternatives.md) when
   generating materially distinct alternatives or evaluating a brownfield/technical proposal.
4. **React to something concrete, not a questionnaire.** Never open with a 10-question form. After
   gathering repo/usage facts, put a concrete object on the table — a strawman journey, working
   low-cost interactive UI/vision prototype, CLI behavior mock, simulation, or focused technical
   spike — so the user reacts to real behavior. Run tight loops:
   `artifact -> user reaction -> revised design`.
5. **Single-model default; multi-model design is strictly opt-in.** Default to current-model
   creativity, inversion, and self-challenge to protect token quota. **Never** fan out to multiple
   independent models or peer agents for design exploration unless the owner explicitly opts in for
   this session or request. This opt-in boundary applies only to **Design exploration** — it never
   weakens mandatory independent delivery review during `gdd` or PR shipping.

## Concrete Prototypes & Reversible Spikes

Reach for an experiment whenever a user journey, interaction feel, latency/data risk, or
integration assumption is cheaper to observe than to debate. Read
[references/prototyping-and-spikes.md](references/prototyping-and-spikes.md) before building a
prototype or technical spike.

Must-hold rules for every prototype or spike:
- **One explicit uncertainty per experiment:** state the question it answers and what observation
  would change the design before writing a line.
- **Isolated & reversible:** write disposable prototypes (HTML/JS UI visions, CLI mocks, data
  simulations, technical spikes) outside the git working tree: place user-facing HTML/UI prototypes
  and backing assets in a self-contained bundle under the configured `artifacts_dir` (task-lifetime
  storage), and reserve process-local OS temp directories strictly for non-user-facing spikes
  destroyed on exit — never pollute tracked source trees.
- **Zero real-data or external side effects:** use synthetic/sanitized fixtures only; never mutate
  production data, live configs, personal installs, or remote services.
- **Validate what was actually shown:** report only behavior directly observed when running or
  viewing the prototype, plus what remained mocked or untested.
- **Never silently promote prototype code:** disposable prototypes prove direction and reveal
  reactions; production implementation enters through clean, verified engineering increments.

## Progressive Living Core Design

Maintain one concise living Core Design document (`docs/core-design.md`, or the repo's convention)
that grows with evidence without template bloat. Read
[references/living-design-contract.md](references/living-design-contract.md) when creating or
reconciling the document.

Must-hold structure and governance:
- **Trace the full spine:** `pain -> outcomes -> behavior -> decisions -> invariants -> verification -> capabilities`.
- **Separate stability tiers cleanly:**
  1. *Stable* — principles, commitments, non-goals, ownership boundaries, domain terms, public
     interfaces, critical failure/recovery rules, invariants, and testing seams.
  2. *Revisable* — active design decisions (with rejected alternatives and why), unvalidated
     hypotheses, emerging opportunities, and open questions.
  3. *Reality* — explicitly distinguish **shipped behavior**, **active hypotheses**, and **real
     product success** (observed user/outcome evidence, never just merged code).
- **Prevent accidental drift; invite intentional evolution:** routine discoveries and minor ideas
  are logged quietly under opportunities/hypotheses; material changes to stable principles,
  invariants, interfaces, or scope require concrete evidence and explicit owner approval before
  editing the stable section.
- **Hand off cleanly:** once the next capability's invariants, interfaces, and testing seams are
  clear, hand off to `define-goal` for verification-first rolling-wave Goals (or `spec-convergence`
  when only a narrow local boundary remains undecided).

## Additional resources

- [Challenge and alternatives](references/challenge-and-alternatives.md) — read when testing problem
  framing, generating materially distinct alternatives, or assessing technical and brownfield cases.
- [Prototyping and spikes](references/prototyping-and-spikes.md) — read before building disposable
  UI/vision prototypes, CLI behavior demos, simulations, or engineering spikes.
- [Living design contract](references/living-design-contract.md) — read when drafting, reconciling,
  or evolving `docs/core-design.md` across product and engineering increments.
