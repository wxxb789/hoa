"""Generate multi-harness plugin manifests, root package.json, .opencode/INSTALL.md, and llms.txt.

Single source of truth for HOA's cross-harness packaging: reads the package
version from root ``pyproject.toml`` and discovers general curated skills under
``skills/<category>/<name>/SKILL.md``.

Outputs (all generated deterministically with LF line endings):
  - ``.claude-plugin/marketplace.json`` (full ``hoa`` catalog + 5 opt-in zero-overhead category packs)
  - ``.cursor-plugin/plugin.json``
  - ``.cursor-plugin/marketplace.json``
  - ``.codex-plugin/plugin.json``
  - ``.agents/plugins/marketplace.json``
  - ``package.json`` (Pi / OMP ``pi.skills`` manifest, zero npm dependencies)
  - ``.opencode/INSTALL.md``
  - ``llms.txt`` (llmstxt.org Markdown index of guides and visible general skills)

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
for _p in (HARNESS_DIR / "checks", HARNESS_DIR / "lib", HARNESS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import yaml  # noqa: E402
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
    "HOA ships a default-lean six-skill personal base (core-design, define-goal, gdd, "
    "hoa-skill-create, spec-convergence, verification-probes) with composed "
    "user entry skills and hidden on-demand capabilities for zero unconditional "
    "prompt injection."
)
CODEX_DEFAULT_PROMPTS: tuple[str, ...] = (
    "Use core-design to challenge this product problem and iterate on a concrete prototype.",
    "Use spec-convergence to turn this brief into a testable spec.",
    "Use define-goal to draft a numbered GDD goal contract.",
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

# Source-only category ordering and opt-in pack metadata.
CATEGORY_SPECS: tuple[tuple[str, str, str, str], ...] = (
    (
        "gdd",
        "Goal-Driven Delivery (GDD)",
        "Goal-driven delivery: active product/engineering design (core-design), verification-first goal definition (define-goal), staged headless delivery with built-in CLI routes (gdd), and architectural consolidation (gdd-consolidate).",
        "engineering",
    ),
    (
        "engineering",
        "Engineering",
        "Core engineering skills: fail-closed mechanical gates, verification probes, latency and benchmark attribution, handoff acceptance, release verification, and host ops.",
        "engineering",
    ),
    (
        "productivity",
        "Productivity",
        "Spec convergence, reverse-alignment loops, exact deliverables, candidate revision, harness parity, agent contracts, and explicit-only decision rubrics.",
        "productivity",
    ),
    (
        "research-writing",
        "Research & Writing",
        "Sourced analytical writing, claim boundaries, report claim audits, corpus structuring, research merging, and technical prose.",
        "research",
    ),
    (
        "skill-authoring",
        "Skill Authoring",
        "Skill creation, porting, curation, review, skill-set audits, and explicit-only practice retrospectives for HOA-compatible catalogs.",
        "authoring",
    ),
)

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
    rel_dir: str  # e.g. "skills/gdd/gdd"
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


def _first_sentence(text: str) -> str:
    cleaned = " ".join(text.split())
    if not cleaned:
        return ""
    for sep in (". ", "; "):
        idx = cleaned.find(sep)
        if idx > 0:
            return cleaned[:idx].strip()
    return cleaned.rstrip(".")


def collect_general_skills(root: Path = ROOT) -> list[GeneralSkill]:
    """Discover curated general skills strictly under ``skills/<category>/<name>/SKILL.md``."""
    skills_root = root / "skills"
    if not skills_root.is_dir():
        raise ValueError(f"missing skills directory: {skills_root}")

    known_categories = {cat for cat, *_ in CATEGORY_SPECS}
    collected: list[GeneralSkill] = []
    seen_names: set[str] = set()

    for category_dir in sorted(
        p for p in skills_root.iterdir() if p.is_dir() and not p.name.startswith(".")
    ):
        category = category_dir.name
        if category not in known_categories:
            raise ValueError(
                f"unknown skills/ category {category!r}; register it in CATEGORY_SPECS"
            )
        for skill_dir in sorted(
            p
            for p in category_dir.iterdir()
            if p.is_dir() and not p.name.startswith(".")
        ):
            skill_md = skill_dir / "SKILL.md"
            if not skill_md.is_file():
                raise ValueError(f"skill directory without SKILL.md: {skill_dir}")
            text = skill_md.read_text(encoding="utf-8")
            _, parsed = sm.parse_frontmatter(text)
            if not isinstance(parsed, dict):
                raise ValueError(f"frontmatter must be a mapping in {skill_md}")
            name = parsed.get("name")
            if not isinstance(name, str) or name != skill_dir.name:
                raise ValueError(
                    f"skill name {name!r} does not match directory {skill_dir.name!r} in {skill_md}"
                )
            if name in seen_names:
                raise ValueError(f"duplicate general skill name: {name!r}")
            seen_names.add(name)

            meta = (
                parsed.get("metadata")
                if isinstance(parsed.get("metadata"), dict)
                else {}
            )
            summary = (
                meta.get("summary") if isinstance(meta.get("summary"), str) else ""
            )
            if not summary.strip():
                desc = (
                    parsed.get("description")
                    if isinstance(parsed.get("description"), str)
                    else ""
                )
                summary = _first_sentence(desc)
            if not summary:
                raise ValueError(f"missing summary/description in {skill_md}")

            hidden = parsed.get("disable-model-invocation") is True
            rel_dir = skill_dir.relative_to(root).as_posix()
            collected.append(
                GeneralSkill(
                    name=name,
                    category=category,
                    rel_dir=rel_dir,
                    summary=" ".join(summary.split()),
                    hidden=hidden,
                )
            )

    return sorted(collected, key=lambda s: (s.category, s.name))


def _dump_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _skill_rel_paths(
    skills: list[GeneralSkill], *, category: str | None = None
) -> list[str]:
    return [
        f"./{s.rel_dir}" for s in skills if category is None or s.category == category
    ]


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
    payload = {
        "name": "hoa",
        "owner": {"name": AUTHOR_NAME, "url": AUTHOR_URL},
        "description": (
            "HOA curated agent skills marketplace: install the full general "
            "catalog (`hoa`) or opt-in zero-overhead category packs."
        ),
        "plugins": plugins,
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
        "\n"
        "## Optional DeepSeek V4.1 Flash extension\n"
        "\n"
        "Only if you run **DeepSeek V4.1 Flash** sessions in OpenCode, enable the model-gated\n"
        "[`extensions/dsv41f-enhance`](../extensions/dsv41f-enhance/README.md) adapter\n"
        "(`adapters/opencode.ts`). Non-DSv4.1F models incur zero prompt tokens and zero overhead.\n"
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

    lines.extend(["", "## Curated Skills"])
    by_category: dict[str, list[GeneralSkill]] = {cat: [] for cat, *_ in CATEGORY_SPECS}
    for skill in skills:
        if not skill.hidden:
            by_category[skill.category].append(skill)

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


def render_all(root: Path = ROOT) -> dict[str, str]:
    """Return a deterministic mapping of repo-relative POSIX paths to expected file contents."""
    version = read_project_version(root)
    skills = collect_general_skills(root)
    return {
        ".claude-plugin/marketplace.json": _render_claude_marketplace(version, skills),
        ".cursor-plugin/plugin.json": _render_cursor_plugin(version, skills),
        ".cursor-plugin/marketplace.json": _render_cursor_marketplace(version),
        ".codex-plugin/plugin.json": _render_codex_plugin(version, skills),
        ".agents/plugins/marketplace.json": _render_codex_marketplace(),
        "package.json": _render_package_json(version),
        ".opencode/INSTALL.md": _render_opencode_install(),
        "llms.txt": _render_llms_txt(skills),
    }


def _diff_expected(root: Path, expected: dict[str, str]) -> list[str]:
    stale: list[str] = []
    for rel_path, content in expected.items():
        target = root / rel_path
        if not target.is_file():
            stale.append(
                f"generate_manifests: missing {rel_path}; run "
                "uv run --locked python .harness/generate_manifests.py"
            )
            continue
        try:
            raw = target.read_bytes()
        except OSError as exc:
            stale.append(
                f"generate_manifests: unreadable {rel_path} ({exc}); run "
                "uv run --locked python .harness/generate_manifests.py"
            )
            continue
        # Reject UTF-8 BOM and invalid UTF-8 explicitly, while normalizing CRLF/CR so
        # Windows `core.autocrlf=true` working-tree checkouts match `.harness/generate_index.py`
        # (Git index LF enforcement lives in `.harness/check.py`'s `_check_eol`).
        if raw.startswith(b"\xef\xbb\xbf"):
            stale.append(
                f"generate_manifests: {rel_path} has UTF-8 BOM; run "
                "uv run --locked python .harness/generate_manifests.py"
            )
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            stale.append(
                f"generate_manifests: {rel_path} is not valid UTF-8; run "
                "uv run --locked python .harness/generate_manifests.py"
            )
            continue
        if text.replace("\r\n", "\n").replace("\r", "\n") != content:
            stale.append(
                f"generate_manifests: {rel_path} is stale; run "
                "uv run --locked python .harness/generate_manifests.py"
            )
    return stale


def check_drift(root: Path = ROOT) -> list[str]:
    """Return drift diagnostics for any missing or stale generated manifest/llms.txt."""
    return _diff_expected(root, render_all(root))


def run(ctx: CheckContext) -> CheckResult:
    try:
        expected = render_all(ctx.root)
    except (ValueError, yaml.YAMLError, tomllib.TOMLDecodeError) as exc:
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
    root = args.root.resolve()

    try:
        expected = render_all(root)
    except (ValueError, yaml.YAMLError, tomllib.TOMLDecodeError) as exc:
        print(f"generate_manifests: {exc}", file=sys.stderr)
        return 1

    if args.check:
        stale = _diff_expected(root, expected)
        for line in stale:
            print(line, file=sys.stderr)
        return 1 if stale else 0

    for rel_path, content in expected.items():
        target = root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode("utf-8"))
        print(f"wrote {rel_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
