"""Validate catalog/external-skills.yaml, check upstream skill drift, and render installs.

Modes:
    uv run python .harness/checks/check_external_skills.py
        Validate schema, disjointness (include ∩ exclude == ∅), non-empty reasons,
        optional metadata fields (`group`, `role`, `used_by`), and render-install
        determinism. Runs with zero local `ref/` submodules required. The gate's
        `run(ctx)` also renders the install commands, so an install token the CLI
        rejects fails CI too.
        (Packaged data sync is enforced by `.harness/vendor_shared.py`.)

    uv run python .harness/checks/check_external_skills.py --check-upstream
        Diff the manifest against upstream skill repositories. Uses the GitHub API
        by default (same as `--github`), or diffs against a local
        `wxxb789/awesome-skills` checkout when `--awesome-skills-dir <path>` is
        supplied (also verifying included-skill sibling closures and unused
        `closure_waivers` when checked out).

    uv run python .harness/checks/check_external_skills.py clone-upstream --dest <dir>
        Shallow-clone configured upstream repositories into `<dir>/.repos/<source>`
        (sparse checkout of each source's `skill_root`) for local or CI closure checks.

    uv run python .harness/checks/check_external_skills.py render-install [--source <name>] [--agent <agent>] [--local]
        Print deterministic `npx skills add` commands for included external skills.

Exit codes: 0 clean, 1 validation or drift failure, 2 CLI/IO error.
"""

from __future__ import annotations

import argparse
import json
import ntpath
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import quote, urlsplit

import yaml

HARNESS_DIR = Path(__file__).resolve().parents[1]
ROOT = HARNESS_DIR.parent
for _p in (HARNESS_DIR / "lib", HARNESS_DIR, ROOT / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lib.proc import NO_WINDOW  # noqa: E402
from lib.result import CheckContext, CheckResult  # noqa: E402

from hoa_cli.deps.manager import build_npx_skills_add_argv, format_command  # noqa: E402

DEFAULT_MANIFEST = ROOT / "catalog" / "external-skills.yaml"
REQUIRED_SOURCE_KEYS = ("repo", "branch", "skill_root", "install_source")
_SIBLING_REF_RE = re.compile(
    r"(?<![\w./-])((?:\.\./)+)([A-Za-z0-9][A-Za-z0-9._-]*)/([^\s)\]`'\"#]*)"
)
_WAIVED_REF_RE = re.compile(
    r"^\.\./([A-Za-z0-9][A-Za-z0-9._-]*)(?:/([A-Za-z0-9][A-Za-z0-9._/-]*))?$"
)
_PLACEHOLDER_RE = re.compile(r"[<>*]|\.\.\.")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")


def _clean_ref_tail(token: str) -> str:
    cleaned = token.split("#", 1)[0].split("?", 1)[0]
    if cleaned.endswith("..."):
        cleaned = cleaned[:-3]
    while cleaned and cleaned[-1] in ".,;:":
        if cleaned.endswith("..") and (len(cleaned) == 2 or cleaned[-3] == "/"):
            break
        cleaned = cleaned[:-1]
    return cleaned


class ManifestError(ValueError):
    """Raised when catalog/external-skills.yaml violates schema invariants."""


def _git_path(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    # Git emits canonical relative paths, not path expressions to normalize.
    if (
        not path.parts or path.is_absolute() or ".." in path.parts or path.as_posix() != value
    ):
        raise ManifestError(f"invalid relative Git path: {value!r}")
    return path


def _portable_git_path(value: str) -> PurePosixPath:
    path = _git_path(value)
    windows = PureWindowsPath(value)
    if windows.anchor or windows.parts != path.parts or ntpath.isreserved(value):
        raise ManifestError(f"not a portable relative Git path: {value!r}")
    return path


def _github_repo(value: str) -> PurePosixPath:
    url = urlsplit(value)
    path = _git_path(url.path)
    if len(path.parts) != 2 or url.path != value:
        raise ManifestError(f"GitHub repository must be owner/name: {value!r}")
    return path


class _UniqueKeyLoader(yaml.SafeLoader):
    """YAML SafeLoader that rejects duplicate mapping keys."""


def _construct_mapping_unique(
    loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ManifestError(
                f"duplicate YAML key {key!r} at line {key_node.start_mark.line + 1}"
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_mapping_unique,
)


def load_manifest(path: Path) -> dict[str, Any]:
    """Load and parse the YAML manifest, rejecting duplicate keys."""
    if not path.is_file():
        raise ManifestError(f"manifest not found: {path}")
    raw = path.read_text(encoding="utf-8")
    try:
        data = yaml.load(raw, Loader=_UniqueKeyLoader)
    except yaml.YAMLError as exc:
        raise ManifestError(f"invalid YAML in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ManifestError(f"manifest root must be a mapping: {path}")
    return data


def _validate_skill_map(source_name: str, field: str, raw: Any) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ManifestError(
            f"sources.{source_name}.{field} must be a mapping of skill -> reason"
        )
    out: dict[str, str] = {}
    for skill, reason in raw.items():
        if not isinstance(skill, str) or not skill.strip():
            raise ManifestError(
                f"sources.{source_name}.{field} contains invalid skill name {skill!r}"
            )
        try:
            _portable_git_path(skill)
        except ManifestError as error:
            raise ManifestError(
                f"sources.{source_name}.{field}.{skill!r} must be a clean relative skill path: {error}"
            ) from error
        if not isinstance(reason, str) or not reason.strip():
            raise ManifestError(
                f"sources.{source_name}.{field}.{skill} must have a non-empty reason"
            )
        out[skill] = reason.strip()
    return out


def _validate_closure_waivers(
    source_name: str,
    raw: Any,
    included: dict[str, str],
) -> dict[str, dict[str, str]]:
    """Validate optional `closure_waivers` mapping: `{included_skill: {'../sibling/target': reason}}`."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ManifestError(
            f"sources.{source_name}.closure_waivers must be a mapping of included skill -> {{ref: reason}}"
        )
    out: dict[str, dict[str, str]] = {}
    for skill, refs in raw.items():
        if not isinstance(skill, str) or not skill.strip():
            raise ManifestError(
                f"sources.{source_name}.closure_waivers contains invalid skill name {skill!r}"
            )
        if skill not in included:
            raise ManifestError(
                f"sources.{source_name}.closure_waivers.{skill} is only allowed for included skills"
            )
        if not isinstance(refs, dict) or not refs:
            raise ManifestError(
                f"sources.{source_name}.closure_waivers.{skill} must be a non-empty mapping of ref -> reason"
            )
        skill_waivers: dict[str, str] = {}
        for ref, reason in refs.items():
            if not isinstance(ref, str) or not ref.strip():
                raise ManifestError(
                    f"sources.{source_name}.closure_waivers.{skill} contains invalid ref {ref!r}"
                )
            cleaned = ref.strip()
            if (
                cleaned != ref
                or "*" in cleaned
                or "?" in cleaned
                or "[" in cleaned
                or "]" in cleaned
                or ".." in cleaned[3:]
                or _WAIVED_REF_RE.fullmatch(cleaned) is None
            ):
                raise ManifestError(
                    f"sources.{source_name}.closure_waivers.{skill}.{ref!r} must be an exact "
                    "sibling ref '../<sibling>/<target>' with no wildcards or traversal"
                )
            if not isinstance(reason, str) or not reason.strip():
                raise ManifestError(
                    f"sources.{source_name}.closure_waivers.{skill}.{ref} must have a non-empty reason"
                )
            skill_waivers[cleaned] = reason.strip()
        out[skill] = skill_waivers
    return out


def validate_manifest(data: dict[str, Any]) -> list[str]:
    """Validate schema, required fields, optional metadata, and include/exclude disjointness."""
    errors: list[str] = []
    if data.get("schema_version") != 1:
        errors.append(
            f"schema_version must be 1, got {data.get('schema_version')!r}"
        )
    sources = data.get("sources")
    if not isinstance(sources, dict) or not sources:
        errors.append("sources must be a non-empty mapping")
        return errors

    for source_name, spec in sources.items():
        if (
            not isinstance(source_name, str)
            or not source_name.strip()
            or source_name != source_name.strip()
            or source_name in (".", "..")
            or "/" in source_name
            or "\\" in source_name
            or Path(source_name).name != source_name
        ):
            errors.append(f"invalid source key: {source_name!r}")
            continue
        if not isinstance(spec, dict):
            errors.append(f"sources.{source_name} must be a mapping")
            continue
        if "submodule" in spec:
            errors.append(
                f"sources.{source_name}.submodule is deprecated; HOA no longer tracks local ref/ submodules"
            )
        for req in REQUIRED_SOURCE_KEYS:
            val = spec.get(req)
            if not isinstance(val, str) or not val.strip():
                errors.append(
                    f"sources.{source_name}.{req} must be a non-empty string"
                )
                continue
            try:
                if req == "repo":
                    _github_repo(val)
                elif req == "skill_root":
                    _portable_git_path(val)
            except ValueError as error:
                errors.append(f"sources.{source_name}.{req}: {error}")
        for opt_str in ("group", "role"):
            if opt_str in spec and spec[opt_str] is not None:
                val = spec[opt_str]
                if not isinstance(val, str) or not val.strip():
                    errors.append(
                        f"sources.{source_name}.{opt_str} must be a non-empty string when present"
                    )
        if "used_by" in spec and spec["used_by"] is not None:
            used_by = spec["used_by"]
            if not isinstance(used_by, list) or any(
                not isinstance(item, str) or not item.strip() for item in used_by
            ):
                errors.append(
                    f"sources.{source_name}.used_by must be a list of non-empty strings"
                )
        try:
            inc = _validate_skill_map(source_name, "include", spec.get("include"))
        except ManifestError as exc:
            errors.append(str(exc))
            inc = {}
        try:
            exc_map = _validate_skill_map(source_name, "exclude", spec.get("exclude"))
        except ManifestError as exc:
            errors.append(str(exc))
            exc_map = {}

        if "closure_waivers" in spec:
            try:
                _validate_closure_waivers(
                    source_name, spec.get("closure_waivers"), inc
                )
            except ManifestError as exc:
                errors.append(str(exc))

        overlap = sorted(set(inc) & set(exc_map))
        if overlap:
            errors.append(
                f"sources.{source_name}: skills listed in both include and exclude: {', '.join(overlap)}"
            )
        if not inc and not exc_map:
            errors.append(f"sources.{source_name}: must classify at least one skill")

    return errors


def resolve_local_source_dir(awesome_skills_dir: Path, source_name: str) -> Path:
    """Resolve a source directory inside a local awesome-skills checkout (`.repos/<name>` or `<name>`)."""
    dot_repos_candidate = awesome_skills_dir / ".repos" / source_name
    if dot_repos_candidate.is_dir():
        return dot_repos_candidate
    return awesome_skills_dir / source_name


def discover_local_skills(source_dir: Path, skill_root: str) -> list[str] | None:
    """Return sorted relative skill paths under source_dir/skill_root, or None if not checked out."""
    if not source_dir.is_dir():
        return None
    if not any(source_dir.iterdir()):
        return None
    base = source_dir.joinpath(*_portable_git_path(skill_root).parts)
    if not base.is_dir():
        return []
    found: list[str] = []
    for skill_md in base.rglob("SKILL.md", case_sensitive=True):
        if not skill_md.is_file(follow_symlinks=False):
            continue
        if skill_md.parent != base:
            found.append(skill_md.parent.relative_to(base).as_posix())
    return sorted(set(found))


def discover_github_skills(repo: str, branch: str, skill_root: str) -> list[str]:
    """Fetch live upstream skill list via `gh api` (falling back to GitHub REST API)."""
    base = _portable_git_path(skill_root)
    repo_path = quote(_github_repo(repo).as_posix(), safe="/")
    endpoint = f"repos/{repo_path}/git/trees/{quote(branch, safe='')}?recursive=1"
    try:
        out = subprocess.check_output(
            ["gh", "api", endpoint],
            encoding="utf-8",
            stderr=subprocess.PIPE,
            creationflags=NO_WINDOW,
            timeout=30,
        )
        data = json.loads(out)
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        url = f"https://api.github.com/{endpoint}"
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "hoa-external-skills-check",
        }
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))

    if not isinstance(data, dict) or not isinstance(data.get("truncated"), bool):
        raise ManifestError("Git tree response must include a boolean truncated field")
    if data["truncated"]:
        raise ManifestError(
            "GitHub returned a truncated tree; use a complete local checkout"
        )
    entries = data.get("tree")
    if not isinstance(entries, list):
        raise ManifestError("Git tree response must include a tree array")
    kinds = {
        "100644": "blob",
        "100755": "blob",
        "120000": "blob",
        "040000": "tree",
        "160000": "commit",
    }
    found: list[str] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise ManifestError(f"Git tree entry {index} must include a path string")
        try:
            path = _git_path(entry["path"])
        except ManifestError as error:
            raise ManifestError(f"Git tree entry {index}: {error}") from error
        mode, kind = entry.get("mode"), entry.get("type")
        if (
            not isinstance(mode, str)
            or mode not in kinds
            or kind != kinds[mode]
        ):
            raise ManifestError(
                f"Git tree entry {path.as_posix()!r} has an invalid mode/type pair: "
                f"{mode!r}/{kind!r}"
            )
        if path == base and kind != "tree":
            raise ManifestError(f"configured skill root {skill_root!r} is not a directory tree")
        if mode not in {"100644", "100755"} or path.name != "SKILL.md":
            continue
        if path.parent == base or not path.parent.is_relative_to(base):
            continue
        found.append(path.parent.relative_to(base).as_posix())
    return sorted(set(found))


def diff_source(
    source_name: str,
    spec: dict[str, Any],
    upstream_skills: list[str],
) -> tuple[list[str], list[str]]:
    """Return (unclassified_new, stale_removed) skill lists for one source."""
    declared = set(spec.get("include") or {}) | set(spec.get("exclude") or {})
    upstream = set(upstream_skills)
    new_skills = sorted(upstream - declared)
    stale_skills = sorted(declared - upstream)
    return new_skills, stale_skills


def is_source_checked_out(source_dir: Path, skill_root: str) -> bool:
    """Return True when a local upstream checkout is initialized and contains skill_root."""
    return (
        source_dir.is_dir()
        and any(source_dir.iterdir())
        and (source_dir / skill_root).is_dir()
    )


def _format_closure_coverage(checked: list[str], skipped: list[str]) -> str:
    total = len(checked) + len(skipped)
    if total == 0:
        return "closures: n/a (no local --awesome-skills-dir supplied)"
    if not skipped:
        return f"closures verified: {len(checked)}/{total}"
    return (
        f"closures verified: {len(checked)}/{total} "
        f"(skipped uninitialized: {', '.join(skipped)})"
    )


def check_include_closures(
    source_dir: Path, source_name: str, spec: dict[str, Any]
) -> list[str]:
    """Verify every `../<sibling>/<target>` in included skills resolves to an included sibling and existing target, and that every configured `closure_waivers` entry is matched."""
    if not is_source_checked_out(source_dir, spec["skill_root"]):
        return []
    base = source_dir / spec["skill_root"]
    included = spec.get("include") or {}
    included_dirs = {Path(skill).name: (base / skill) for skill in included}
    closure_waivers = spec.get("closure_waivers") or {}
    matched_waivers: set[tuple[str, str]] = set()
    redundant_waivers: dict[tuple[str, str], str] = {}
    errors: list[str] = []
    for skill in sorted(included):
        skill_dir = base / skill
        if not skill_dir.is_dir():
            continue
        waived_refs = set((closure_waivers.get(skill) or {}).keys())
        for md in sorted(skill_dir.rglob("*.md")):
            if not md.is_file():
                continue
            rel_parent = md.parent.relative_to(skill_dir)
            depth = 0 if rel_parent == Path(".") else len(rel_parent.parts)
            text = md.read_text(encoding="utf-8", errors="replace")
            fence_char = ""
            fence_len = 0
            for lineno, line in enumerate(text.splitlines(), start=1):
                fm = _FENCE_RE.match(line)
                if fm:
                    marker = fm.group(1)
                    if not fence_char:
                        fence_char, fence_len = marker[0], len(marker)
                        continue
                    if marker[0] == fence_char and len(marker) >= fence_len:
                        fence_char, fence_len = "", 0
                        continue
                if fence_char:
                    continue
                for match in _SIBLING_REF_RE.finditer(line):
                    ups = match.group(1).count("../")
                    if ups != depth + 1:
                        continue
                    sibling = match.group(2)
                    raw_tail = match.group(3)
                    tail = _clean_ref_tail(raw_tail)
                    if (
                        sibling == Path(skill).name
                        or _PLACEHOLDER_RE.search(sibling)
                        or _PLACEHOLDER_RE.search(raw_tail)
                    ):
                        continue
                    canonical_ref = f"../{sibling}/{tail}" if tail else f"../{sibling}"
                    rel_md = md.relative_to(skill_dir).as_posix()
                    ref_error: str | None = None
                    if sibling not in included_dirs:
                        ref_error = (
                            f"sources.{source_name}.include.{skill} ({rel_md}:{lineno}): "
                            f"broken sibling closure references excluded/missing '../{sibling}/'"
                        )
                    else:
                        sibling_root = included_dirs[sibling].resolve()
                        target = (
                            (sibling_root / tail).resolve() if tail else sibling_root
                        )
                        try:
                            target.relative_to(sibling_root)
                        except ValueError:
                            ref_error = (
                                f"sources.{source_name}.include.{skill} ({rel_md}:{lineno}): "
                                f"broken sibling target '../{sibling}/{tail}' escapes sibling directory"
                            )
                        else:
                            if not target.exists():
                                ref_error = (
                                    f"sources.{source_name}.include.{skill} ({rel_md}:{lineno}): "
                                    f"broken sibling target '../{sibling}/{tail}' not found"
                                )

                    if canonical_ref in waived_refs:
                        if ref_error is not None:
                            matched_waivers.add((skill, canonical_ref))
                        else:
                            redundant_waivers.setdefault(
                                (skill, canonical_ref), f"{rel_md}:{lineno}"
                            )
                        continue
                    if ref_error is not None:
                        errors.append(ref_error)
    for skill in sorted(closure_waivers):
        refs = closure_waivers.get(skill) or {}
        for ref in sorted(refs):
            if (skill, ref) in redundant_waivers:
                loc = redundant_waivers[(skill, ref)]
                errors.append(
                    f"sources.{source_name}.closure_waivers.{skill} ({ref}) at {loc}: "
                    "redundant/unnecessary closure waiver — sibling is included and target exists; "
                    "remove it from catalog/external-skills.yaml"
                )
            elif (skill, ref) not in matched_waivers:
                errors.append(
                    f"sources.{source_name}.closure_waivers.{skill} ({ref}): "
                    "unused/stale closure waiver was not matched by any included skill markdown; "
                    "remove it from catalog/external-skills.yaml"
                )
    return errors


def clone_upstream_sources(
    data: dict[str, Any],
    dest_dir: Path,
    *,
    sources_filter: set[str] | None = None,
) -> list[tuple[str, Path]]:
    """Shallow sparse-clone configured upstream sources into `<dest_dir>/.repos/<source>`."""
    sources = data.get("sources") or {}
    repos_root = dest_dir / ".repos"
    repos_root.mkdir(parents=True, exist_ok=True)
    cloned: list[tuple[str, Path]] = []
    for source_name in sorted(sources):
        if sources_filter is not None and source_name not in sources_filter:
            continue
        spec = sources[source_name]
        repo = spec["repo"]
        branch = spec["branch"]
        skill_root = spec["skill_root"]
        target = repos_root / source_name
        if target.exists():
            shutil.rmtree(target)
        url = f"https://github.com/{repo}.git"
        env = os.environ.copy()
        env["GIT_TERMINAL_PROMPT"] = "0"
        clone_cmd = [
            "git",
            "clone",
            "--depth",
            "1",
            "--filter=blob:none",
            "--sparse",
            "--branch",
            branch,
            "--single-branch",
            "--",
            url,
            str(target),
        ]
        subprocess.run(
            clone_cmd,
            check=True,
            env=env,
            creationflags=NO_WINDOW,
        )
        subprocess.run(
            ["git", "-C", str(target), "sparse-checkout", "set", "--cone", "--stdin"],
            # Git trims outer whitespace before normalizing cone directories.
            # Relative-directory syntax keeps the exact root inside that trim boundary.
            input=f"./{skill_root}/\n".encode(),
            check=True,
            env=env,
            creationflags=NO_WINDOW,
        )
        checked_out = target / skill_root
        if not checked_out.is_dir(follow_symlinks=False) or not checked_out.resolve().is_relative_to(target.resolve()):
            raise OSError(f"configured skill root is not a directory in the clone: {checked_out}")
        cloned.append((source_name, target))
    return cloned


def render_install_commands(
    data: dict[str, Any],
    *,
    sources_filter: set[str] | None = None,
    agent: str | None = None,
    global_install: bool = True,
) -> list[str]:
    """Render deterministic `npx skills add` commands for included skills."""
    commands: list[str] = []
    sources = data.get("sources") or {}
    for source_name in sorted(sources):
        if sources_filter is not None and source_name not in sources_filter:
            continue
        spec = sources[source_name]
        included = sorted((spec.get("include") or {}).keys())
        if not included:
            continue
        install_source = spec["install_source"]
        argv = build_npx_skills_add_argv(
            install_source,
            included,
            agent=agent,
            global_install=global_install,
            yes=True,
        )
        if argv:
            commands.append(format_command(argv))
    return commands

def format_triage_table(drift: dict[str, tuple[list[str], list[str]]]) -> str:
    """Format an actionable markdown/plain triage table for upstream drift."""
    lines = ["| Source | Status | Skill | Action |", "|---|---|---|---|"]
    for source_name in sorted(drift):
        new_skills, stale_skills = drift[source_name]
        for skill in new_skills:
            lines.append(
                f"| {source_name} | NEW (unclassified) | `{skill}` | Add to `include` or `exclude` with reason |"
            )
        for skill in stale_skills:
            lines.append(
                f"| {source_name} | STALE (removed/moved) | `{skill}` | Remove or update path in manifest |"
            )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        nargs="?",
        choices=("check", "render-install", "clone-upstream"),
        default="check",
        help="Subcommand: check (default), render-install, or clone-upstream",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST,
        help="Path to external-skills.yaml",
    )
    parser.add_argument(
        "--awesome-skills-dir",
        type=Path,
        default=None,
        help="Optional local wxxb789/awesome-skills checkout containing .repos/<source> (or <source>) clones",
    )
    parser.add_argument(
        "--dest",
        type=Path,
        default=None,
        help="Destination directory for clone-upstream (clones into <dest>/.repos/<source>)",
    )
    parser.add_argument(
        "--check-upstream",
        action="store_true",
        help="Diff manifest against upstream repos (GitHub API by default, or --awesome-skills-dir when supplied)",
    )
    parser.add_argument(
        "--require-checked-out",
        action="store_true",
        help="With --awesome-skills-dir, fail if any target source repo is not checked out",
    )
    parser.add_argument(
        "--github",
        action="store_true",
        help="Diff manifest against live GitHub API trees (default for --check-upstream without --awesome-skills-dir)",
    )
    parser.add_argument(
        "--source",
        action="append",
        default=[],
        help="Limit check or render-install to specific source(s)",
    )
    parser.add_argument(
        "--agent",
        default=None,
        help="Target agent for render-install (-a <agent>)",
    )
    parser.add_argument(
        "--local",
        action="store_true",
        help="Omit -g in render-install",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON summary")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        data = load_manifest(args.manifest)
    except ManifestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    errors = validate_manifest(data)
    if errors:
        for err in errors:
            print(f"manifest error: {err}", file=sys.stderr)
        return 1

    sources = data["sources"]
    selected = set(args.source) if args.source else set(sources)
    unknown_selected = sorted(selected - set(sources))
    if unknown_selected:
        print(
            f"error: unknown --source value(s): {', '.join(unknown_selected)}",
            file=sys.stderr,
        )
        return 2

    # Verify render-install determinism on every check run.
    sources_filter = selected if args.source else None
    try:
        cmds_a = render_install_commands(
            data,
            sources_filter=sources_filter,
            agent=args.agent,
            global_install=not args.local,
        )
        cmds_b = render_install_commands(
            data,
            sources_filter=sources_filter,
            agent=args.agent,
            global_install=not args.local,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if cmds_a != cmds_b:
        print("manifest error: render-install output is non-deterministic", file=sys.stderr)
        return 1

    if args.command == "render-install":
        for line in cmds_a:
            print(line)
        return 0

    if args.command == "clone-upstream":
        if args.dest is None:
            print("error: clone-upstream requires --dest <dir>", file=sys.stderr)
            return 2
        try:
            cloned = clone_upstream_sources(
                data,
                args.dest,
                sources_filter=sources_filter,
            )
        except (OSError, subprocess.CalledProcessError) as exc:
            print(f"error: clone-upstream failed: {exc}", file=sys.stderr)
            return 2
        for source_name, target in cloned:
            print(f"cloned {source_name} -> {target}")
        return 0

    drift: dict[str, tuple[list[str], list[str]]] = {}
    closure_errors: list[str] = []
    checked: list[str] = []
    skipped: list[str] = []
    checked_closures: list[str] = []
    skipped_closures: list[str] = []

    if args.awesome_skills_dir is not None:
        for source_name in sorted(selected):
            spec = sources[source_name]
            sub_dir = resolve_local_source_dir(args.awesome_skills_dir, source_name)
            if is_source_checked_out(sub_dir, spec["skill_root"]):
                checked_closures.append(source_name)
                closure_errors.extend(
                    check_include_closures(sub_dir, source_name, spec)
                )
            else:
                skipped_closures.append(source_name)

    use_github = args.github or (
        args.check_upstream and args.awesome_skills_dir is None
    )
    if args.check_upstream or args.github or args.require_checked_out:
        if args.require_checked_out and args.awesome_skills_dir is None and not args.github:
            print(
                "error: --require-checked-out requires --awesome-skills-dir <path>",
                file=sys.stderr,
            )
            return 2
        for source_name in sorted(selected):
            spec = sources[source_name]
            if use_github:
                try:
                    upstream = discover_github_skills(
                        spec["repo"], spec["branch"], spec["skill_root"]
                    )
                except Exception as exc:
                    print(
                        f"error: failed to fetch {spec['repo']}@{spec['branch']}: {exc}",
                        file=sys.stderr,
                    )
                    return 2
            else:
                assert args.awesome_skills_dir is not None
                sub_dir = resolve_local_source_dir(
                    args.awesome_skills_dir, source_name
                )
                upstream = discover_local_skills(sub_dir, spec["skill_root"])
                if upstream is None:
                    if args.require_checked_out:
                        print(
                            f"error: local source {sub_dir} is not checked out "
                            f"(run: uv run --locked python .harness/checks/check_external_skills.py "
                            f"clone-upstream --dest {args.awesome_skills_dir} --source {source_name} "
                            f"or python {args.awesome_skills_dir / 'scripts' / 'sync.py'} clone {source_name})",
                            file=sys.stderr,
                        )
                        return 1
                    skipped.append(source_name)
                    continue

            checked.append(source_name)
            new_skills, stale_skills = diff_source(source_name, spec, upstream)
            if new_skills or stale_skills:
                drift[source_name] = (new_skills, stale_skills)

    source_counts = {
        name: {
            "include": len(spec.get("include") or {}),
            "exclude": len(spec.get("exclude") or {}),
            "total": len(spec.get("include") or {}) + len(spec.get("exclude") or {}),
        }
        for name, spec in sorted(sources.items())
    }
    summary = {
        "ok": not drift and not closure_errors,
        "sources": source_counts,
        "checked_upstream": checked,
        "skipped_uninitialized": skipped,
        "closures_verified": checked_closures,
        "closures_skipped_uninitialized": skipped_closures,
        "drift": {k: {"new": v[0], "stale": v[1]} for k, v in sorted(drift.items())},
        "closure_errors": closure_errors,
    }

    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        totals = ", ".join(
            f"{name}={info['include']}in/{info['exclude']}ex"
            for name, info in source_counts.items()
        )
        coverage = _format_closure_coverage(checked_closures, skipped_closures)
        print(f"external-skills manifest valid: {totals}; {coverage}")
        if skipped:
            print(f"notice: skipped uninitialized sources: {', '.join(skipped)}")
        if drift:
            print("\nUpstream skill drift detected:")
            print(format_triage_table(drift))
        if closure_errors:
            print("\nSibling closure errors:", file=sys.stderr)
            for err in closure_errors:
                print(f"  {err}", file=sys.stderr)

    return 1 if (drift or closure_errors) else 0


def run(ctx: CheckContext) -> CheckResult:
    manifest_path = ctx.root / "catalog" / "external-skills.yaml"
    try:
        data = load_manifest(manifest_path)
    except ManifestError as exc:
        return CheckResult("FAIL", f"error: {exc}", setup_error=True)
    errors = validate_manifest(data)
    sources = data.get("sources") or {}
    if not errors:
        try:
            render_install_commands(data)
        except ValueError as exc:
            errors.append(f"render-install: {exc}")
    if errors:
        return CheckResult(
            "FAIL",
            f"external-skills manifest invalid ({len(errors)} error(s))",
            tuple(errors),
        )
    totals = ", ".join(
        f"{name}={len(spec.get('include') or {})}in/{len(spec.get('exclude') or {})}ex"
        for name, spec in sorted(sources.items())
    )
    return CheckResult("PASS", f"external-skills manifest valid: {totals}")


if __name__ == "__main__":
    sys.exit(main())
