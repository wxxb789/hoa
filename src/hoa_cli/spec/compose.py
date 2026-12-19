"""Compose harness-agnostic, prompt-cache-ordered worker spec payloads.

All prompt modules, profiles, and extra stack overrides are operator-supplied
(zero hardcoded personal profiles or paths). Bundled engineering stack pitfall
overlays live in `hoa_cli/data/stacks/*.md` and are strictly opt-in.
"""

from __future__ import annotations

import json
import os
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from hoa_cli import config as hoa_config

PREFIX_DELIMITER = "\n\n---\n\n"

STACK_ALIASES: dict[str, str] = {
    "ts": "typescript",
    "js": "typescript",
}

STACK_MARKER_FILES: dict[str, str] = {
    "go.mod": "go",
    "Cargo.toml": "rust",
    "pyproject.toml": "python",
    "setup.py": "python",
    "requirements.txt": "python",
    "package.json": "typescript",
    "tsconfig.json": "typescript",
    "mix.exs": "elixir",
    "Chart.yaml": "k8s-win",
    "helmfile.yaml": "k8s-win",
}

DOTNET_PROJECT_SUFFIXES = frozenset({".fsproj", ".csproj", ".sln", ".slnx"})
AUTO_STACK_SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        "node_modules",
        "target",
        "_build",
        "dist",
        "build",
        "vendor",
        "bin",
        "obj",
    }
)
AUTO_STACK_MAX_DEPTH = 2


class SpecComposeError(ValueError):
    """Actionable failure when composing a worker spec payload."""


def bundled_stacks_dir() -> Path:
    """Return the package directory containing bundled portable stack overlays."""
    return Path(__file__).resolve().parents[1] / "data" / "stacks"


def normalize_module_name(raw: str) -> str:
    name = raw.strip().replace("\\", "/")
    if name.startswith("prompts/"):
        name = name.removeprefix("prompts/")
    if name.endswith(".md"):
        name = name.removesuffix(".md")
    if not name or "/" in name or ".." in name:
        raise SpecComposeError(
            f"Invalid prompt module name {raw!r}; pass a stem (e.g. 'coding-standards')."
        )
    return name


def normalize_stack_name(raw: str) -> str:
    name = raw.strip().replace("\\", "/")
    for prefix in ("prompts/stacks/", "stacks/"):
        if name.startswith(prefix):
            name = name.removeprefix(prefix)
            break
    if name.endswith(".local.md"):
        name = name.removesuffix(".local.md")
    elif name.endswith(".md"):
        name = name.removesuffix(".md")
    if not name or "/" in name or ".." in name:
        raise SpecComposeError(
            f"Invalid stack overlay name {raw!r}; pass a stem (e.g. 'python', 'typescript', or 'ts')."
        )
    return STACK_ALIASES.get(name, name)


def _normalize_lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _parse_structured_file(path: Path) -> dict[str, Any]:
    """Parse a TOML, JSON, or YAML profile/config file using real parsers."""
    suffix = path.suffix.lower()
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise SpecComposeError(f"{path}: cannot read UTF-8 file: {exc}") from exc

    if suffix == ".toml":
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise SpecComposeError(f"{path}: invalid TOML: {exc}") from exc
    elif suffix == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SpecComposeError(f"{path}: invalid JSON: {exc}") from exc
    elif suffix in (".yaml", ".yml"):
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise SpecComposeError(f"{path}: invalid YAML: {exc}") from exc
        if data is None:
            data = {}
    else:
        raise SpecComposeError(
            f"{path}: unsupported profile file format {suffix!r} "
            "(expected .toml, .json, .yaml, or .yml)."
        )

    if not isinstance(data, dict):
        raise SpecComposeError(f"{path}: top-level structure must be a mapping/object.")
    return data


def _extract_profile_table(
    data: Mapping[str, Any], source: Path
) -> dict[str, tuple[str, ...]]:
    """Extract normalized profile -> tuple[module_name, ...] mapping."""
    raw_profiles: Any
    if "spec" in data:
        spec_section = data["spec"]
        if not isinstance(spec_section, Mapping):
            raise SpecComposeError(f"{source}: 'spec' section must be a mapping.")
        if "profiles" in spec_section:
            raw_profiles = spec_section["profiles"]
        else:
            raw_profiles = {}
    elif "profiles" in data:
        raw_profiles = data["profiles"]
    else:
        # Plain profile file mapping profile_name -> list[str]
        raw_profiles = data

    if not isinstance(raw_profiles, Mapping):
        raise SpecComposeError(f"{source}: profiles section must be a mapping.")

    profiles: dict[str, tuple[str, ...]] = {}
    for profile_name, value in raw_profiles.items():
        if not isinstance(profile_name, str) or not profile_name.strip():
            raise SpecComposeError(
                f"{source}: profile names must be non-empty strings."
            )
        if not isinstance(value, list) or not all(
            isinstance(item, str) for item in value
        ):
            raise SpecComposeError(
                f"{source}: profile {profile_name!r} must map to a list of module names."
            )
        deduped: list[str] = []
        for item in value:
            norm = normalize_module_name(item)
            if norm not in deduped:
                deduped.append(norm)
        profiles[profile_name.strip()] = tuple(deduped)
    return profiles


def load_profiles(
    *,
    profile_file: Path | None = None,
    config_root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, tuple[str, ...]]:
    """Load operator-defined profiles from `--profile-file` or `[spec.profiles]` in `skills.*`."""
    if profile_file is not None:
        if not profile_file.is_file():
            raise SpecComposeError(f"Profile file does not exist: {profile_file}")
        return _extract_profile_table(
            _parse_structured_file(profile_file), profile_file
        )

    environ = os.environ if env is None else env
    cfg_dir = hoa_config.hoa_config_dir(root=config_root, env=environ)
    try:
        skills_path = hoa_config.find_stem_file(cfg_dir, hoa_config.SKILLS_STEM)
    except hoa_config.ConfigError as exc:
        raise SpecComposeError(str(exc)) from exc
    if skills_path is None:
        return {}
    data = _parse_structured_file(skills_path)
    if "spec" not in data:
        return {}
    spec_section = data.get("spec")
    if not isinstance(spec_section, Mapping):
        raise SpecComposeError(f"{skills_path}: 'spec' section must be a mapping.")
    if "profiles" not in spec_section:
        return {}
    return _extract_profile_table({"profiles": spec_section["profiles"]}, skills_path)


def available_prompt_modules(module_dirs: Sequence[Path]) -> list[str]:
    """Return sorted unique prompt module stems available across `module_dirs`."""
    found: set[str] = set()
    for directory in module_dirs:
        if not directory.is_dir():
            continue
        for path in directory.glob("*.md"):
            if path.is_file():
                found.add(path.stem)
    return sorted(found)


def available_stack_overlays(
    *,
    stacks_dir: Path | None = None,
    extra_stack_dirs: Sequence[Path] = (),
) -> list[str]:
    """Return sorted canonical stack overlay IDs from bundled + extra stack dirs."""
    found: set[str] = set()
    base = bundled_stacks_dir() if stacks_dir is None else stacks_dir
    for directory in (base, *extra_stack_dirs):
        if not directory.is_dir():
            continue
        for path in directory.glob("*.md"):
            if not path.is_file():
                continue
            stem = path.name
            if stem.endswith(".local.md"):
                stem = stem.removesuffix(".local.md")
            else:
                stem = stem.removesuffix(".md")
            found.add(STACK_ALIASES.get(stem, stem))
    return sorted(found)


def _scan_dir_for_stacks(directory: Path, found: set[str]) -> None:
    try:
        entries = list(directory.iterdir())
    except OSError:
        return
    for entry in entries:
        if not entry.is_file():
            continue
        mapped = STACK_MARKER_FILES.get(entry.name)
        if mapped is not None:
            found.add(mapped)
        elif entry.suffix.lower() in DOTNET_PROJECT_SUFFIXES:
            found.add("dotnet")


def _iter_subdirs(directory: Path) -> list[Path]:
    try:
        children = sorted(directory.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    return [
        child
        for child in children
        if not child.is_symlink()
        and child.is_dir()
        and not child.name.startswith(".")
        and child.name not in AUTO_STACK_SKIP_DIRS
    ]


def _scan_harness_dir(target: Path, found: set[str]) -> None:
    """Explicitly recognize repo-local .harness/ toolchains without scanning arbitrary dot-dirs."""
    harness_dir = target / ".harness"
    if harness_dir.is_symlink() or not harness_dir.is_dir():
        return
    if (harness_dir / "pyproject.toml").is_file():
        found.add("python")
    if (harness_dir / "package.json").is_file():
        found.add("typescript")
    else:
        try:
            for entry in harness_dir.iterdir():
                if entry.is_file() and entry.suffix.lower() == ".ts":
                    found.add("typescript")
                    break
        except OSError:
            pass


def detect_repo_stacks(repo_dir: Path) -> tuple[str, ...]:
    """Detect canonical stack IDs across repo root, .harness/, and bounded subdirs (depth <= 2)."""
    target = repo_dir.resolve()
    if not target.is_dir():
        raise SpecComposeError(f"Auto-stack directory does not exist: {repo_dir}")
    found: set[str] = set()
    _scan_harness_dir(target, found)
    frontier = [target]
    for depth in range(AUTO_STACK_MAX_DEPTH + 1):
        next_frontier: list[Path] = []
        for directory in frontier:
            _scan_dir_for_stacks(directory, found)
            if depth < AUTO_STACK_MAX_DEPTH:
                next_frontier.extend(_iter_subdirs(directory))
        frontier = next_frontier
    return tuple(sorted(found))


def resolve_module_list(
    *,
    profile: str | None = None,
    profiles: Mapping[str, Sequence[str]] | None = None,
    modules: Sequence[str] = (),
    exclude: Sequence[str] = (),
    allow_empty: bool = False,
) -> tuple[str, ...]:
    """Resolve deterministic, deduplicated module order: profile modules first, then extras."""
    selected: list[str] = []
    if profile is not None:
        registry = profiles or {}
        if profile not in registry:
            known = (
                ", ".join(sorted(registry))
                or "(none — supply --profile-file or [spec.profiles] in skills.toml)"
            )
            raise SpecComposeError(
                f"Unknown spec profile {profile!r} (available: {known})."
            )
        for item in registry[profile]:
            norm = normalize_module_name(item)
            if norm not in selected:
                selected.append(norm)

    for raw in modules:
        name = normalize_module_name(raw)
        if name not in selected:
            selected.append(name)

    excluded = {normalize_module_name(raw) for raw in exclude}
    ordered = tuple(name for name in selected if name not in excluded)
    if not ordered and not allow_empty:
        raise SpecComposeError(
            "No prompt modules or stack overlays selected; pass --profile, --module, --stack, or --auto-stack."
        )
    return ordered


def resolve_stack_list(
    *,
    stacks: Sequence[str] = (),
    auto_stack_dir: Path | None = None,
) -> tuple[str, ...]:
    """Resolve deterministic, deduplicated canonical stack IDs: auto-detected first, then explicit."""
    selected: list[str] = []
    if auto_stack_dir is not None:
        for detected in detect_repo_stacks(auto_stack_dir):
            if detected not in selected:
                selected.append(detected)
    for raw in stacks:
        name = normalize_stack_name(raw)
        if name not in selected:
            selected.append(name)
    return tuple(selected)


def _locate_module_file(name: str, module_dirs: Sequence[Path]) -> Path:
    for directory in module_dirs:
        candidate = directory / f"{name}.md"
        if candidate.is_file():
            return candidate
    known = ", ".join(available_prompt_modules(module_dirs)) or "(none)"
    searched = ", ".join(str(d) for d in module_dirs) or "(no --module-dir supplied)"
    raise SpecComposeError(
        f"Prompt module {name!r} not found in {searched} (available: {known})."
    )


def _stack_candidate_names(canonical: str) -> tuple[str, ...]:
    names = [canonical]
    for alias, target in sorted(STACK_ALIASES.items()):
        if target == canonical and alias not in names:
            names.append(alias)
    return tuple(names)


def _read_stack_sections(
    canonical: str,
    *,
    base_dir: Path,
    extra_stack_dirs: Sequence[Path],
) -> list[str]:
    """Collect bundled base overlay plus any `<id>.md` or `<id>.local.md` addenda from extra dirs."""
    sections: list[str] = []
    base_path = base_dir / f"{canonical}.md"
    if base_path.is_file():
        sections.append(
            _normalize_lf(base_path.read_text(encoding="utf-8-sig")).strip("\n")
        )

    candidate_stems = _stack_candidate_names(canonical)
    for extra_dir in extra_stack_dirs:
        if not extra_dir.is_dir():
            continue
        for stem in candidate_stems:
            for suffix in (".md", ".local.md"):
                path = extra_dir / f"{stem}{suffix}"
                if path.is_file():
                    text = _normalize_lf(path.read_text(encoding="utf-8-sig")).strip(
                        "\n"
                    )
                    if text:
                        sections.append(text)

    if not sections:
        known = (
            ", ".join(
                available_stack_overlays(
                    stacks_dir=base_dir, extra_stack_dirs=extra_stack_dirs
                )
            )
            or "(none)"
        )
        raise SpecComposeError(
            f"Stack overlay {canonical!r} not found (available: {known})."
        )
    return sections


def render_stable_prefix(
    *,
    module_dirs: Sequence[Path] = (),
    profile: str | None = None,
    profiles: Mapping[str, Sequence[str]] | None = None,
    modules: Sequence[str] = (),
    exclude: Sequence[str] = (),
    stacks: Sequence[str] = (),
    auto_stack_dir: Path | None = None,
    stacks_dir: Path | None = None,
    extra_stack_dirs: Sequence[Path] = (),
) -> str:
    """Render the byte-identical, cache-stable prefix block for the chosen modules and stacks."""
    stack_names = resolve_stack_list(stacks=stacks, auto_stack_dir=auto_stack_dir)
    module_names = resolve_module_list(
        profile=profile,
        profiles=profiles,
        modules=modules,
        exclude=exclude,
        allow_empty=bool(stack_names),
    )

    blocks: list[str] = []
    for name in module_names:
        path = _locate_module_file(name, module_dirs)
        content = _normalize_lf(path.read_text(encoding="utf-8-sig")).strip("\n")
        blocks.append(f"<!-- hoa:module={name} -->\n{content}")

    base_stacks = bundled_stacks_dir() if stacks_dir is None else stacks_dir
    for name in stack_names:
        sections = _read_stack_sections(
            name,
            base_dir=base_stacks,
            extra_stack_dirs=extra_stack_dirs,
        )
        content = "\n\n".join(sections)
        blocks.append(f"<!-- hoa:stack={name} -->\n{content}")

    return PREFIX_DELIMITER.join(blocks) + "\n"


def compose_spec(
    *,
    module_dirs: Sequence[Path] = (),
    profile: str | None = None,
    profiles: Mapping[str, Sequence[str]] | None = None,
    modules: Sequence[str] = (),
    exclude: Sequence[str] = (),
    stacks: Sequence[str] = (),
    auto_stack_dir: Path | None = None,
    stacks_dir: Path | None = None,
    extra_stack_dirs: Sequence[Path] = (),
    task_text: str = "",
) -> str:
    """Compose a worker spec payload with stable prefix before variable task text."""
    # Prompt-cache invariant: stable byte-identical prefix MUST precede variable task text.
    prefix = render_stable_prefix(
        module_dirs=module_dirs,
        profile=profile,
        profiles=profiles,
        modules=modules,
        exclude=exclude,
        stacks=stacks,
        auto_stack_dir=auto_stack_dir,
        stacks_dir=stacks_dir,
        extra_stack_dirs=extra_stack_dirs,
    )
    normalized_task = _normalize_lf(task_text).strip("\n")
    if not normalized_task:
        return prefix
    return f"{prefix}\n---\n\n{normalized_task}\n"
