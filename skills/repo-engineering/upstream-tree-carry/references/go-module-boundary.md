# Go module boundary around a carried tree

The layout that gives a carried upstream tree its own folder and build unit while your code keeps
importing its packages — with the carried bytes untouched.

## The rule, as measured

Go's `internal/` visibility rule is decided on **import paths**, not directories. A package whose
import path contains an `internal` element is importable by code whose import path sits inside the
tree rooted at the parent of `internal`. Because that comparison is an import-path prefix, a module
declaring a **subpath** of the carrying module's path is inside the tree; an unrelated module path
is not.

Measured with the local toolchain (three scratch modules, `go build ./...`):

| Module path | Target | Result |
|---|---|---|
| `example.org/upstream/ours` | `example.org/upstream/internal/db` via `replace` | builds and runs |
| `example.com/unrelated` | same package, same `replace` | `use of internal package example.org/upstream/internal/db not allowed` |

The refusal in the second row is what makes the first meaningful: without a negative control, a
quiet build cannot be told from a probe that never ran. Re-run both directions with
`uv run scripts/go_internal_boundary_probe.py` on any new host or toolchain.

## Layout

```text
<repo>/
  upstream/              # the carried tree, verbatim, its own module root
    go.mod               # module example.org/upstream   (upstream's own path)
    internal/...         # upstream import statements stay valid: unchanged
    cmd/...              # upstream binaries move with it
  ours/                  # your half, its own module
    go.mod               # module example.org/upstream/ours + require/replace below
    ...
  README.md, AGENTS.md   # yours, outside the carry -- no longer collide at upstream paths
```

`upstream/go.mod` (the carry) stays byte-identical to upstream (`module example.org/upstream`).
Because the module root moves *with* the tree, every internal import resolves as it did upstream.

`ours/go.mod` (your side):

```text
module example.org/upstream/ours

go 1.24

require example.org/upstream v0.0.0

replace example.org/upstream => ../upstream
```

The module path is deliberately a subpath of the carry's: that is what satisfies the `internal`
rule. The `replace` is the single seam — point it at a pristine clone of the pin to prove
portability, or at the carried folder for normal development.

## Shapes that do not work

- **Carry in a subfolder of the same module.** Moving `internal/...` down one directory while
  `go.mod` stays at the repo root rewrites every import path in the tree and destroys byte-parity.
- **Two modules with unrelated paths.** The sibling module cannot import `internal/...` at all,
  forcing either upstream edits (deviations) or forked imports.
- **One module, owned code anywhere.** Cheapest initially, but the boundary is an allowlist and your
  half cannot be built cleanly against a pristine upstream checkout.

## Facts that shrink the deviation list

- **GitHub reads workflows only from repository-root `.github/`.** A nested `.github/` inside a
  carry subdirectory dispatches nothing, so upstream workflow files can stay verbatim instead of
  being skipped.
- **Root-level owned files stop colliding.** Your own `README.md`, `AGENTS.md`, `.gitignore`, and
  `.gitattributes` live at repo root while upstream's stay inside `upstream/`.

## Costs to state when choosing this shape

- One whole-tree rename commit breaks linear `git log` continuity (provenance moves to the pin +
  ledger).
- Two build units: root-level `go test ./...` no longer covers the carry, so CI and local gates run
  both modules and parity checks target the carry folder.
- Update any root-path assumptions in release, packaging, and parity scripts in the same increment.
