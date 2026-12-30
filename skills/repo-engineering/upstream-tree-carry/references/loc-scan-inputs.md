# LOC scanner declarations

`hoa harness loc-scan <checkout> --json` counts physical lines in tracked source files. Its
report contains `ok`, `repo`, `path`, `threshold`, `scanned_files`, and `violations` (`path` and
`loc` per entry). Exit `0` means no violations; `1` means the threshold was exceeded; `2` means
the scanner could not establish the input or run. `scanned_files` does not depend on the threshold.
Git 2.38 or later supplies index file modes and exact declaration bytes. The scanner counts
working-tree source bytes as UTF-8. An indexed regular source file that is missing, has been
replaced by a filesystem link, or cannot be decoded is an input error, not an exemption. Indexed
symbolic links and submodules are not source files, even if presented as ordinary paths.
If a foreign Git root shadows an active indexed source or declaration, the scanner reports
the indexed path and stops without reading the foreign contents. A native indexed gitlink is
not scanned. Explicit carry and frozen scopes prune archives before their contents are inspected.
A requested subdirectory cannot redirect indexed paths through a symlink or junction, even via
another alias or when the target is in the same checkout. Dangling and cyclic links are input
errors. Explicit nested checkouts and aliases that do not redirect an indexed scope can be
scanned directly.

Declare generated files in staged `.gitattributes` using `linguist-generated` or
`linguist-generated=true`. The scanner queries Git. Generated-looking source comments and folder
names are not declarations. Untracked repository-local `info/attributes` can override the staged
attributes, so the scanner refuses to use a checkout with that override present.

## Carried inputs

The importer writes `.harness/upstream-manifest.toml` beside the harness it serves. Example:

```toml
schema_version = 1

[layout]
carry_root = "upstream"
own_dir = "src"

[carried]
files = ["cmd/tool.py", "with space.py"]
directories = ["third_party/imported"]
```

- Use canonical relative POSIX paths, including on Windows. `carry_root = "."` means the
  harness's working root. `own_dir`, when present, is relative to that working root; file and
  directory entries are relative to `carry_root`.
- Emit exact file and directory entries from the importer's known carried bytes. Include carried
  normalized bytes and inputs only when stored in the carry. Do not list a local override or
  the entire carry root by implication. Overlap with a declared first-party directory is an error.
- Nested harnesses can declare their own manifests without a root harness. Scope stays within the
  declaring harness and Git checkout. A parent or sibling is not part of a nested declaration.
  Copied declarations inside an explicit carried directory do not govern this checkout. Active
  declaration files and their directories must not be symbolic links or junctions.
- During a coordinated migration, generate the typed and legacy files from the same importer
  state and compare results before moving consumers. The typed scanner never reads legacy
  records. A tracked legacy manifest with no typed replacement is a migration error.

## Frozen evidence and fixture declarations

At the appropriate harness root, track `.harness/loc-exclusions.toml`:

```toml
schema_version = 1
frozen_evaluation = ["eng/evaluation/studies/historical-snapshot"]
fixture_roots = ["tests/data"]
```

`frozen_evaluation` omits only the named historical directory trees and cannot overlap a declared
first-party directory. Keep live evaluation tasks, runner source, and unlisted neighbors in scope.
`fixture_roots` suppresses discovery of copied harness declarations, not LOC checking of files
there. Neither field is inferred from a directory name. Stage declaration changes before scanning;
worktree edits do not apply. A missing optional declaration grants no exclusion.
