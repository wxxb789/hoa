"""Generate multi-harness plugin manifests, root package.json, .opencode/INSTALL.md, and llms.txt.

Single source of truth for HOA's cross-harness packaging: reads the package
version from root ``pyproject.toml`` and discovers general curated skills under
``skills/<category>/<name>/SKILL.md``.

Outputs (all generated deterministically with LF line endings):
  - ``.claude-plugin/marketplace.json`` (full ``hoa`` catalog + 6 opt-in zero-overhead category packs)
  - ``.cursor-plugin/plugin.json``
  - ``.cursor-plugin/marketplace.json``
  - ``.codex-plugin/plugin.json``
  - ``.agents/plugins/marketplace.json``
  - ``package.json`` (Pi / OMP ``pi.skills`` manifest, zero npm dependencies)
  - ``.opencode/INSTALL.md``
  - ``llms.txt`` (llmstxt.org Markdown index of guides and visible general skills)
  - ``src/hoa_cli/__init__.py`` (``__version__``, so one run updates every version-bearing file
    after a ``project.version`` bump)

Note on Gemini CLI: Gemini CLI's extension loader scans ``<ext>/skills/`` at depth 1
only (``SKILL.md`` and ``*/SKILL.md``), so a root ``gemini-extension.json`` on HOA's
2-level ``skills/<category>/<name>/SKILL.md`` tree would silently load 0 skills.
Gemini CLI users install directly via ``gemini skills install ... --path skills/<category>``
(documented in ``README.md``).

Usage:
    uv run --locked python .harness/generate_manifests.py
    uv run --locked python .harness/generate_manifests.py --check
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Keep --check read-only, including helper/dependency import caches.
sys.dont_write_bytecode = True

HARNESS_DIR = Path(__file__).resolve().parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

from lib import catalog, generated, skill_paths  # noqa: E402
from lib import skill_metadata as sm  # noqa: E402
from lib.result import CheckContext, CheckResult  # noqa: E402

ROOT = HARNESS_DIR.parent
REPO_SLUG = "wxxb789/hoa"
REPO_URL = f"https://github.com/{REPO_SLUG}"
AUTHOR_NAME = "wxxb789"
AUTHOR_URL = "https://github.com/wxxb789"
RAW_BASE = f"https://raw.githubusercontent.com/{REPO_SLUG}/main"

PLUGIN_DESCRIPTION = (
    "Portable engineering, research, and goal-driven delivery (GDD) skills "
    "for coding agents with C++ zero-overhead opt-in packs."
)
CURSOR_DISPLAY_NAME = "HOA — Engineering Skills & Goal-Driven Delivery"
CODEX_SHORT_DESCRIPTION = (
    "Portable engineering, research, and goal-driven delivery (GDD) skills."
)
CODEX_LONG_DESCRIPTION = (
    "Every HOA skill ships hidden, so installing them all adds no skill listing to "
    "the prompt. Mention one to load it, for example $hoa:north-star, or compose "
    "your own entry skill with hoa personal."
)
# A hidden skill loads only when mentioned, and a plugin skill only under its plugin prefix.
CODEX_DEFAULT_PROMPTS: tuple[str, ...] = (
    "Use $hoa:north-star to turn this idea into a short design doc and the first goals.",
    "Use $hoa:spec-convergence to turn this brief into a testable spec.",
    "Use $hoa:define-goal to draft a numbered GDD goal contract.",
)
PLUGIN_KEYWORDS: tuple[str, ...] = (
    "agent-skills",
    "gdd",
    "goal-driven-delivery",
    "harness-engineering",
    "verification",
    "spec-convergence",
    "research",
)

# Category order and opt-in pack metadata.
CATEGORY_SPECS: tuple[tuple[str, str, str, str], ...] = (
    (
        "change-delivery",
        "Change Delivery",
        "Decide, hand off, steer and ship a change: design docs, specs, goal files, staged CLI runs, tmux agent panes, operator-run hosts, alignment checks, spin breaks, candidate revision, releases.",
        "engineering",
    ),
    (
        "repo-engineering",
        "Repository Engineering",
        "Build or restructure code and repo machinery correctly: .NET builds and NuGet locks, static-site image pipelines, vendored upstream trees, check harnesses, scheduled Git sync, consolidation sweeps.",
        "engineering",
    ),
    (
        "verification",
        "Verification & Diagnosis",
        "Verdicts and diagnoses on what already exists: hermetic probes, fail-closed gates, handoff and report audits, benchmarks, LLM and web latency, secret leaks, SSH forensics, rubric scoring and tuning.",
        "engineering",
    ),
    (
        "research-writing",
        "Research & Writing",
        "Find sources and write from them: web and X search, OCR corpus extraction, research-run merging, sourced analysis, claim boundaries, exact-count drafts and publishable prose.",
        "research",
    ),
    (
        "practice-reflection",
        "Practice Reflection",
        "Look back over completed work, never the current session: mine session history and memory for guardrails, retro practice across repos, reckon with one repository's practices. Reports only.",
        "productivity",
    ),
    (
        "agent-equipment",
        "Skills & Agent Equipment",
        "Skills and what agents run on: create, review, port, curate and audit skills; rewrite standing instructions, persona and permissions; keep model and approval settings equal across coding CLIs.",
        "authoring",
    ),
)

# Former Claude Code pack names, oldest first. A pack is renamed only when all of its skills
# moved to one pack. A pack whose skills now live in more than one pack maps to None, so Claude
# Code reports it removed instead of silently changing what a user has installed.
# Append-only: an install can still hold any former name, and Claude Code follows the chain
# from the oldest one, so a later rename adds an entry and leaves the earlier ones as they are.
PACK_RENAMES: dict[str, str | None] = {
    "hoa-gdd": None,
    "hoa-engineering": None,
    "hoa-productivity": None,
    "hoa-skill-authoring": None,
}

CORE_GUIDES: tuple[tuple[str, str, str], ...] = (
    (
        "README",
        "README.md",
        "Repository overview, Semi-Auto vs Full-Auto GDD modes, 30-second harness installs, and empirical evidence",
    ),
    (
        "Development Paradigm",
        "docs/development-paradigm.md",
        "Semi-Auto daily workflow, mode-driven Full-Auto GDD (Explore/Design/Deliver/Learn), and workspace path taxonomy",
    ),
    (
        "Goal-Driven Delivery (GDD)",
        "docs/gdd.md",
        "Local-first headless GDD protocol, 1-day max full-cycle guards, agent routes, and opt-in orchestrator adapters",
    ),
    (
        "Skill Catalog",
        "index.md",
        "Every curated skill with its path and the install commands; all ship hidden and load when invoked by name",
    ),
    (
        "Curated External Skill Packs",
        "catalog/external-skills.yaml",
        "Declarative manifest of curated external skills (ce-*, mattpocock/skills, pstack) managed by `hoa deps`",
    ),
    (
        "Evaluation Evidence",
        "evals/results/RESULTS.md",
        "Necessity evaluation methodology, routing distinctiveness results, and reproducible commands",
    ),
)


@dataclass(frozen=True)
class GeneralSkill:
    name: str
    category: str
    rel_dir: str  # e.g. "skills/change-delivery/gdd"
    summary: str
    hidden: bool


def read_project_version(root: Path = ROOT) -> str:
    pyproject_path = root / "pyproject.toml"
    if not pyproject_path.is_file():
        raise ValueError(f"missing {pyproject_path}")
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    version = data.get("project", {}).get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError(f"missing project.version in {pyproject_path}")
    return version.strip()


def collect_general_skills(root: Path = ROOT, *, ctx: CheckContext | None = None) -> list[GeneralSkill]:
    """Discover curated general skills strictly under ``skills/<category>/<name>/SKILL.md``."""
    if ctx is None:
        ctx = CheckContext(root)
    skills_root = ctx.skills_root
    if not skills_root.is_dir():
        raise ValueError(f"missing skills directory: {skills_root}")

    collected: list[GeneralSkill] = []
    seen_names: set[str] = set()

    for category_dir in sorted(skills_root.iterdir()):
        if (category_dir.is_dir() and category_dir.name not in sm.CATEGORIES
                and skill_paths.holds_manifest(category_dir)):
            raise ValueError(
                f"unknown skills/ category {category_dir.name!r}; expected one of {', '.join(sm.CATEGORIES)}"
            )
    for skill_dir in (*ctx.skill_dirs(),
                      *skill_paths.manifestless_dirs(skills_root, sm.CATEGORIES)):
        skill_md = skill_dir / "SKILL.md"
        if not skill_md.is_file():
            raise ValueError(f"skill directory without SKILL.md: {skill_dir}")
        parsed = ctx.get_frontmatter(skill_md)
        meta = parsed.require_catalog()
        name = parsed.data.get("name")
        if not isinstance(name, str) or name != skill_dir.name:
            raise ValueError(
                f"skill name {name!r} does not match directory {skill_dir.name!r} in {skill_md}"
            )
        if name in seen_names:
            raise ValueError(f"duplicate general skill name: {name!r}")
        seen_names.add(name)
        description = parsed.data.get("description")
        summary = catalog.note(
            meta.get("summary"), description if isinstance(description, str) else None
        )
        if not summary:
            raise ValueError(f"missing summary/description in {skill_md}")
        collected.append(GeneralSkill(
            name=name,
            category=skill_dir.parent.name,
            rel_dir=skill_dir.relative_to(ctx.root).as_posix(),
            summary=summary,
            hidden=parsed.hidden,
        ))

    return sorted(collected, key=lambda s: (s.category, s.name))


def _dump_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _skill_rel_paths(
    skills: list[GeneralSkill], *, category: str | None = None
) -> list[str]:
    return [
        f"./{s.rel_dir}" for s in skills if category is None or s.category == category
    ]


def _check_pack_renames(renames: dict[str, str | None], emitted: set[str]) -> None:
    """Require every former pack name to lead to None or to an emitted pack.

    A target may itself be a former name; `claude plugin validate` follows that chain.
    """
    for former, target in renames.items():
        chain = [former]
        while target is not None and target in renames and target not in chain:
            chain.append(target)
            target = renames[target]
        path = " -> ".join([*chain, str(target)])
        if former in emitted:
            problem = "former name is still an emitted pack"
        elif target in chain:
            problem = "chain is a cycle"
        elif target is not None and target not in emitted:
            problem = "chain ends at neither None nor an emitted pack"
        else:
            continue
        raise ValueError(f"PACK_RENAMES[{former!r}]: {problem}: {path}")


def _render_claude_marketplace(version: str, skills: list[GeneralSkill]) -> str:
    # Scope every plugin entry under `./skills` (never `./`) so Claude Code never
    # scans repo-only `agents/skill-scout.md` or non-skill repo directories.
    plugins: list[dict[str, Any]] = [
        {
            "name": "hoa",
            "source": "./skills",
            "version": version,
            "description": PLUGIN_DESCRIPTION,
            "author": {"name": AUTHOR_NAME, "url": AUTHOR_URL},
            "homepage": REPO_URL,
            "repository": REPO_URL,
            "license": "MIT",
            "category": "engineering",
            "keywords": list(PLUGIN_KEYWORDS),
            "skills": [f"./{s.category}/{s.name}" for s in skills],
        }
    ]
    for category, _title, desc, market_cat in CATEGORY_SPECS:
        pack_rel_skills = [f"./{s.name}" for s in skills if s.category == category]
        if not pack_rel_skills:
            continue
        plugins.append(
            {
                "name": f"hoa-{category}",
                "source": f"./skills/{category}",
                "version": version,
                "description": desc,
                "author": {"name": AUTHOR_NAME, "url": AUTHOR_URL},
                "homepage": REPO_URL,
                "repository": REPO_URL,
                "license": "MIT",
                "category": market_cat,
                "keywords": ["hoa", category, "agent-skills"],
                "skills": pack_rel_skills,
            }
        )
    _check_pack_renames(PACK_RENAMES, {plugin["name"] for plugin in plugins})
    payload = {
        "name": "hoa",
        "owner": {"name": AUTHOR_NAME, "url": AUTHOR_URL},
        "description": (
            "HOA curated agent skills marketplace: install the full general "
            "catalog (`hoa`) or opt-in zero-overhead category packs."
        ),
        "plugins": plugins,
        "renames": PACK_RENAMES,
    }
    return _dump_json(payload)


def _render_cursor_plugin(version: str, skills: list[GeneralSkill]) -> str:
    # Cursor's schemas/plugin.schema.json `$defs.author` has `additionalProperties: false`
    # and allows only `name` and optional `email` (never `url`).
    payload = {
        "name": "hoa",
        "displayName": CURSOR_DISPLAY_NAME,
        "version": version,
        "description": PLUGIN_DESCRIPTION,
        "author": {"name": AUTHOR_NAME},
        "homepage": REPO_URL,
        "repository": REPO_URL,
        "license": "MIT",
        "keywords": list(PLUGIN_KEYWORDS),
        "skills": _skill_rel_paths(skills),
    }
    return _dump_json(payload)


def _render_cursor_marketplace(version: str) -> str:
    # Cursor's validate-plugins.mjs requires every plugin entry's `source` dir to
    # contain `<source>/.cursor-plugin/plugin.json`, so keep the marketplace scoped
    # strictly to the verified root `hoa` plugin.
    payload = {
        "name": "hoa",
        "owner": {"name": AUTHOR_NAME},
        "metadata": {
            "description": ("HOA curated agent skills marketplace for Cursor."),
            "version": version,
        },
        "plugins": [
            {
                "name": "hoa",
                "source": "./",
                "description": PLUGIN_DESCRIPTION,
            }
        ],
    }
    return _dump_json(payload)


def _render_codex_plugin(version: str, skills: list[GeneralSkill]) -> str:
    payload = {
        "name": "hoa",
        "version": version,
        "description": PLUGIN_DESCRIPTION,
        "author": {"name": AUTHOR_NAME, "url": AUTHOR_URL},
        "homepage": REPO_URL,
        "repository": REPO_URL,
        "license": "MIT",
        "keywords": list(PLUGIN_KEYWORDS),
        "skills": _skill_rel_paths(skills),
        "interface": {
            "displayName": "HOA",
            "shortDescription": CODEX_SHORT_DESCRIPTION,
            "longDescription": CODEX_LONG_DESCRIPTION,
            "developerName": AUTHOR_NAME,
            "category": "Coding",
            "capabilities": ["Interactive", "Read", "Write"],
            "websiteURL": REPO_URL,
            "defaultPrompt": list(CODEX_DEFAULT_PROMPTS),
        },
    }
    return _dump_json(payload)


def _render_codex_marketplace() -> str:
    payload = {
        "name": "hoa",
        "interface": {"displayName": "HOA"},
        "plugins": [
            {
                "name": "hoa",
                "source": {"source": "local", "path": "./"},
                "policy": {
                    "installation": "AVAILABLE",
                    "authentication": "ON_INSTALL",
                },
                "category": "Coding",
            }
        ],
    }
    return _dump_json(payload)


def _render_package_json(version: str) -> str:
    payload = {
        "name": "hoa",
        "version": version,
        "private": True,
        "type": "module",
        "description": PLUGIN_DESCRIPTION,
        "homepage": REPO_URL,
        "repository": {"type": "git", "url": f"{REPO_URL}.git"},
        "license": "MIT",
        "pi": {
            "skills": [f"./skills/{cat}" for cat, *_ in CATEGORY_SPECS],
        },
    }
    return _dump_json(payload)


def _render_opencode_install() -> str:
    return (
        "# Installing HOA for OpenCode\n"
        "\n"
        "Install all general HOA skills globally for OpenCode with [`npx skills`](https://github.com/vercel-labs/skills):\n"
        "\n"
        "```sh\n"
        f"npx skills add {REPO_SLUG} -g -a opencode -s '*' -y\n"
        "```\n"
        "\n"
        "Install one skill or a sibling closure by name (`npx skills add wxxb789/hoa -g -a opencode -s <name>`).\n"
    )


def _render_llms_txt(skills: list[GeneralSkill]) -> str:
    lines: list[str] = [
        "# HOA — Agent Skills & Goal-Driven Delivery",
        "",
        (
            "> Open, harness-agnostic catalog of engineering, research, and "
            "goal-driven delivery (GDD) skills with C++ zero-overhead opt-in "
            "packs and falsifiable CI verification."
        ),
        "",
        "## Core Guides",
        "",
    ]
    for title, rel_path, summary in CORE_GUIDES:
        lines.append(f"- [{title}]({RAW_BASE}/{rel_path}): {summary}")

    by_category: dict[str, list[GeneralSkill]] = {cat: [] for cat, *_ in CATEGORY_SPECS}
    for skill in skills:
        if not skill.hidden:
            by_category[skill.category].append(skill)
    if any(by_category.values()):
        lines.extend(["", "## Curated Skills"])

    for category, title, _desc, _market_cat in CATEGORY_SPECS:
        visible = by_category[category]
        if not visible:
            continue
        lines.extend(["", f"### {title}", ""])
        for skill in visible:
            url = f"{RAW_BASE}/{skill.rel_dir}/SKILL.md"
            lines.append(f"- [{skill.name}]({url}): {skill.summary}")

    lines.append("")
    return "\n".join(lines)


def render_all(root: Path = ROOT, *, ctx: CheckContext | None = None) -> dict[str, str]:
    """Return a deterministic mapping of repo-relative POSIX paths to expected file contents."""
    if ctx is None:
        ctx = CheckContext(root)
    version = read_project_version(ctx.root)
    skills = collect_general_skills(ctx=ctx)
    return {
        ".claude-plugin/marketplace.json": _render_claude_marketplace(version, skills),
        ".cursor-plugin/plugin.json": _render_cursor_plugin(version, skills),
        ".cursor-plugin/marketplace.json": _render_cursor_marketplace(version),
        ".codex-plugin/plugin.json": _render_codex_plugin(version, skills),
        ".agents/plugins/marketplace.json": _render_codex_marketplace(),
        "package.json": _render_package_json(version),
        ".opencode/INSTALL.md": _render_opencode_install(),
        "llms.txt": _render_llms_txt(skills),
        "src/hoa_cli/__init__.py": f'__version__ = "{version}"\n',
    }


FIX = "uv run --locked python .harness/generate_manifests.py"


def _diff_expected(root: Path, expected: dict[str, str]) -> list[str]:
    # CRLF/CR compare equal to LF, so Windows `core.autocrlf=true` checkouts pass
    # (Git index LF enforcement lives in `.harness/check.py`'s `_check_eol`).
    return generated.check(root, expected, tool="generate_manifests", fix=FIX)


def run(ctx: CheckContext) -> CheckResult:
    try:
        expected = render_all(ctx=ctx)
    except ValueError as exc:
        return CheckResult("FAIL", f"generate_manifests: {exc}")
    stale = _diff_expected(ctx.root, expected)
    if stale:
        return CheckResult(
            "FAIL",
            f"{len(stale)} generated manifest file(s) stale",
            tuple(stale),
        )
    return CheckResult(
        "PASS",
        f"plugin manifests and llms.txt up to date ({len(expected)} files)",
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--check",
        action="store_true",
        help="verify generated manifests and llms.txt are up to date; exit 1 on drift",
    )
    ap.add_argument(
        "--root",
        type=Path,
        default=ROOT,
        help="repository root (defaults to parent of .harness/)",
    )
    args = ap.parse_args(argv)
    ctx = CheckContext(args.root)
    if args.check:
        result = run(ctx)
        if result.status == "FAIL":
            for line in result.lines or (result.detail,):
                print(line, file=sys.stderr)
            return 1
        return 0

    try:
        expected = render_all(ctx=ctx)
    except ValueError as exc:
        print(f"generate_manifests: {exc}", file=sys.stderr)
        return 1

    refused, _ = generated.sync(ctx.root, expected, tool="generate_manifests", fix=FIX)
    for rel_path in expected:
        if rel_path in refused:
            print(refused[rel_path], file=sys.stderr)
        else:
            print(f"wrote {rel_path}")
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
