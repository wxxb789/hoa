# Generated Artifacts Output

All generated HTML artifacts and their related assets **MUST** be written to the configured
`artifacts_dir` resolved by [`.harness/shared/workspace_paths.py`](../.harness/shared/workspace_paths.py) — never
scattered in the repository root, source directories, or repo-internal `.tmp-artifacts/` folders.

- **Scope**: rendered reports, dashboards, visualizations, session/insight
  reports, screenshots, and any backing assets they depend on (CSS, JS,
  images, fonts, and JSON/data files).
- **Location**: resolve `artifacts_dir` via `uv run --locked python .harness/shared/workspace_paths.py --repo . --slug <task-slug> --key artifacts`.
  By default this resolves outside the git working tree to
  `${XDG_CACHE_HOME:-~/.cache}/hoa/scratch/{repo}/{slug}/artifacts`
  (Windows: `%LOCALAPPDATA%/cache/hoa/scratch/{repo}/{slug}/artifacts`), and is 100% configurable via
  `--artifacts-dir` / `HOA_ARTIFACTS_DIR` / `~/.config/hoa/workspace.{toml,json,yaml,yml}` (see
  [HOA Development Paradigm & Workspace Path Contract](development-paradigm.md#3-non-tracked-path-taxonomy-4-way-contract)).
- **Bundle per artifact**: every artifact gets its **own subfolder** named
  after it, e.g. `<artifacts_dir>/<artifact-name>/`. The main file and **all**
  of its related assets (data JSON, CSS, JS, images, fonts) live together in
  that one subfolder so each bundle is self-contained and portable. Never drop
  loose files directly in `<artifacts_dir>/` — its root holds only bundle
  subfolders.
- **Version control & hygiene**: because `artifacts_dir` lives under `scratch_root` outside the
  git working tree, generated bundles never pollute `git status`. Repo-internal `.tmp-artifacts/`
  is treated as a legacy forbidden path by `.harness/shared/check_workspace_hygiene.py`.

Example layout:

```
<artifacts_dir>/
  session-report-20260626/      # one bundle
    session-report-20260626.html
    _session-report.json
    _session_index.json
  insights-report-zh-cn/        # another bundle
    insights-report-zh-cn.md
    _insights_data.json
```
