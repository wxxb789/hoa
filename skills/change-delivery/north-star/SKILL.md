---
name: north-star
disable-model-invocation: true
description: >-
  Turn a vague idea into a project's starting point, a short design doc and first goals, for any
  kind of project; or rethink an existing project's living Core Design, prototyping where that
  settles a question. Not for one request's scope and acceptance criteria (spec-convergence) or
  goals from a settled design (define-goal).
metadata:
  revision: "2"
  areas: "software-development,work-management,self-management"
  targets: "runtime-agnostic"
  summary: "turn a vague idea into a project starting point: a short design doc and first goals that meet a seven-point outcome checklist, in the person's register, with GDD goal fields only when GDD runs the goals"
  summary_zh: "把模糊想法变成项目起点：一份简短设计文档加首批目标，满足七项结果清单，按对方的表达习惯写；只有交给 GDD 执行时才加 GDD 目标字段"
  kind: "entry"
  produces: "core-design"
---

# North Star

**Outcome:** a starting point the person can act on: a short design document and the first goals,
worked out with them in a few turns, for any kind of project.

**Done:** the document and the goals have every property below, the person has been told where
they are saved, and nothing the person did not decide is presented as decided.

**Safe failure:** when a fact that would change the plan is missing, ask for it, or state a working
assumption, labelled as assumed, and fit the first scope to it. Never present an invented budget,
deadline, audience or decision as the person's.

## What a great starting point has

1. Resources: budget, time, deadline and people/skills are each known (in the person's own words)
   or explicitly stated as unknown or assumed.
2. Open decisions: every choice the person has not made is labelled open, with the options.
3. Fit: the first scope fits the stated resources.
4. Reuse: existing work, reuse, or not building at all has been considered, with a reason.
5. Goals: someone else could tell from the text alone whether each goal is done, and each goal
   names what would show it is not done or not working.
6. Priorities: when there are several motivations, they are put in order.
7. Register: an expert gets precise terms without unrequested explanation; a non-technical person
   gets plain language (or is offered it).

Work however you judge best.

## Where it goes

- Write to the path the person names. Otherwise follow the project's existing convention for its
  design document and goals. Otherwise write `docs/core-design.md` and one file per goal,
  `docs/goals/0001-<short-name>.md`, under the project root (the current folder when there is no
  repository).
- Each goal states its purpose, its scope and what it leaves out, when it is done, and what would
  show it is not done.
- Say in your reply where the files are saved: the person may not see files you write.

## When the situation calls for more

- **GDD runs the goals** (the person says so, or the repository's goal files already carry
  `Status:` and `Cycle Budget:` headers): write the design document, then open `SKILL.md` in the
  `define-goal` folder beside this skill's folder and follow it for the goals; it adds the GDD
  fields and sizes each goal to a one-day delivery cycle. Do not call the Skill tool for it.
- **The project already has a living design document:** evolve it rather than starting a second
  one. Read [references/living-design-contract.md](references/living-design-contract.md) first.
  Changing its stable commitments needs the owner's explicit approval.
- **A prototype or spike would settle a question faster than talking:** read
  [references/prototyping-and-spikes.md](references/prototyping-and-spikes.md) before building
  one. Each prototype answers one stated question, lives outside the project's tracked files, uses
  synthetic data with no external side effects, and is never promoted into the project as is.
  Report only what you actually ran or saw.
- Explore with this one model. Fan out to other models or agents only when the person explicitly
  asks for it.

## Additional resources

- [Living design contract](references/living-design-contract.md) — read before creating a living
  design document that later goals and delivery will follow, or before evolving an existing one.
- [Prototyping and spikes](references/prototyping-and-spikes.md) — read before building a
  disposable prototype, mockup, simulation or technical spike.
