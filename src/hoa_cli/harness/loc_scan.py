"""Single-repo read-only LOC cap scanner for tracked source and test files."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

DEFAULT_THRESHOLD = 1000
GENERATED_HEADER_LINES = 20
# Trivially complete lexical check for standard machine-generated file headers in the first 20 lines.
GENERATED_HEADER_RE = re.compile(
    r"(?:Code\s+generated|DO\s+NOT\s+EDIT|\x40generated)", re.IGNORECASE
)
SOURCE_EXTENSIONS = frozenset(
    {
        ".py",
        ".pyi",
        ".pyx",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".fs",
        ".fsx",
        ".fsi",
        ".cs",
        ".go",
        ".rs",
        ".sh",
        ".bash",
        ".zsh",
        ".ps1",
        ".psm1",
        ".psd1",
        ".rb",
        ".php",
        ".lua",
        ".pl",
        ".pm",
        ".r",
        ".java",
        ".kt",
        ".kts",
        ".scala",
        ".groovy",
        ".swift",
        ".m",
        ".mm",
        ".c",
        ".cc",
        ".cpp",
        ".cxx",
        ".h",
        ".hh",
        ".hpp",
        ".hxx",
        ".ex",
        ".exs",
        ".erl",
        ".hrl",
        ".clj",
        ".cljs",
        ".cljc",
        ".dart",
        ".zig",
        ".jl",
        ".sql",
        ".vue",
        ".svelte",
        ".astro",
    }
)
SKIP_DIR_NAMES = frozenset(
    {"vendor", "testdata", "fixtures", "generated", "__generated__"}
)
LOCKFILE_NAMES = frozenset(
    {
        "uv.lock",
        "package-lock.json",
        "pnpm-lock.yaml",
        "bun.lock",
        "bun.lockb",
        "yarn.lock",
        "packages.lock.json",
        "Cargo.lock",
        "poetry.lock",
        "Pipfile.lock",
        "composer.lock",
        "Gemfile.lock",
        "go.sum",
        "flake.lock",
        "deno.lock",
    }
)
UPSTREAM_MANIFEST = Path(".harness") / "upstream-manifest.txt"
GIT_TIMEOUT_SECS = 120.0
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


class LocScanError(RuntimeError):
    """Raised when a repository cannot be scanned deterministically."""


@dataclass(frozen=True)
class UpstreamExemption:
    paths: frozenset[str]
    prefixes: tuple[str, ...]

    def matches(self, relative: str) -> bool:
        return relative in self.paths or any(
            relative.startswith(prefix) for prefix in self.prefixes
        )


@dataclass(frozen=True)
class LocViolation:
    path: str
    loc: int

    def to_dict(self) -> dict[str, object]:
        return {"path": self.path, "loc": self.loc}


@dataclass(frozen=True)
class RepoLocScan:
    repo: str
    path: Path
    threshold: int
    scanned_files: int
    violations: tuple[LocViolation, ...]

    @property
    def ok(self) -> bool:
        return not self.violations

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "repo": self.repo,
            "path": self.path.as_posix(),
            "threshold": self.threshold,
            "scanned_files": self.scanned_files,
            "violations": [item.to_dict() for item in self.violations],
        }


def resolve_git_root(repo_path: Path) -> Path:
    """Return the Git top-level directory containing `repo_path`."""
    resolved = repo_path.resolve()
    if not resolved.is_dir():
        raise LocScanError(f"Repository path is not a directory: {repo_path}")
    try:
        proc = subprocess.run(
            ["git", "-C", str(resolved), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
            timeout=GIT_TIMEOUT_SECS,
            creationflags=_NO_WINDOW,
            check=False,
        )
    except OSError as exc:
        raise LocScanError(f"git unusable while inspecting {repo_path}: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise LocScanError(f"git rev-parse timed out under {repo_path}: {exc}") from exc

    if proc.returncode != 0 or not proc.stdout.strip():
        raise LocScanError(f"Repository is not a Git checkout: {repo_path}")
    return Path(proc.stdout.strip()).resolve()


def list_tracked_files(
    repo_root: Path, *, pathspecs: tuple[str, ...] = ()
) -> list[str]:
    """Return NUL-delimited tracked relative paths under `repo_root` via `git ls-files -z`."""
    cmd = ["git", "-C", str(repo_root), "ls-files", "-z"]
    if pathspecs:
        cmd.extend(["--", *pathspecs])
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
            timeout=GIT_TIMEOUT_SECS,
            creationflags=_NO_WINDOW,
            check=False,
        )
    except OSError as exc:
        raise LocScanError(f"git unusable while listing {repo_root}: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise LocScanError(f"git ls-files timed out under {repo_root}: {exc}") from exc

    if proc.returncode != 0:
        detail = next(
            (line.strip() for line in proc.stderr.splitlines() if line.strip()),
            "no stderr",
        )
        raise LocScanError(
            f"git ls-files failed under {repo_root} (exit {proc.returncode}): {detail}"
        )
    return [entry for entry in proc.stdout.split("\0") if entry]


def _manifest_fields(raw: str) -> list[str]:
    line = raw.strip()
    if not line or line.startswith("#"):
        return []
    if "\t" in line:
        return [field.strip() for field in line.split("\t")]
    head = line.split(None, 1)[0]
    if head in {"file", "skip", "input"}:
        return line.split(None, 4)
    if head == "layout":
        return line.split(None, 1)
    return line.split()


def load_upstream_manifest(repo_root: Path) -> UpstreamExemption:
    """Parse `.harness/upstream-manifest.txt` entries relative to the carry root."""
    manifest = repo_root / UPSTREAM_MANIFEST
    if not manifest.is_file():
        return UpstreamExemption(frozenset(), ())
    try:
        lines = manifest.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise LocScanError(f"{manifest}: unreadable upstream manifest ({exc})") from exc

    carry_root = ""
    for raw in lines:
        fields = _manifest_fields(raw)
        if fields and fields[0] == "layout" and len(fields) >= 2:
            root = fields[1].replace("\\", "/").strip("/")
            carry_root = "" if root in ("", ".") else f"{root}/"
            break

    paths: set[str] = set()
    prefixes: set[str] = set()
    for raw in lines:
        fields = _manifest_fields(raw)
        if not fields:
            continue
        kind = fields[0]
        if kind not in {"file", "skip", "input"}:
            continue
        if len(fields) < 5:
            raise LocScanError(f"{manifest}: malformed {kind} entry: {raw.strip()}")
        relative = fields[4].replace("\\", "/")
        while relative.startswith("./"):
            relative = relative[2:]
        relative = relative.lstrip("/")
        if not relative:
            raise LocScanError(f"{manifest}: empty path in {kind} entry")
        if kind == "skip":
            if not carry_root:
                continue
            relative = carry_root + relative
        elif carry_root:
            relative = carry_root + relative
        if relative.endswith("/"):
            prefixes.add(relative)
        else:
            paths.add(relative)
    return UpstreamExemption(frozenset(paths), tuple(sorted(prefixes)))


def _is_skipped_path(relative: str, exemption: UpstreamExemption) -> bool:
    parts = relative.split("/")
    if any(part.lower() in SKIP_DIR_NAMES for part in parts[:-1]):
        return True
    name = parts[-1]
    if name in LOCKFILE_NAMES:
        return True
    if Path(name).suffix.lower() not in SOURCE_EXTENSIONS:
        return True
    return exemption.matches(relative)


def is_generated_source(text: str) -> bool:
    header = "\n".join(text.splitlines()[:GENERATED_HEADER_LINES])
    return GENERATED_HEADER_RE.search(header) is not None


def _read_source_text(path: Path) -> str | None:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise LocScanError(f"{path}: unreadable ({exc})") from exc
    if b"\x00" in data[:8192]:
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def scan_repo_loc(
    repo_path: Path, *, threshold: int = DEFAULT_THRESHOLD
) -> RepoLocScan:
    """Scan tracked source/test files in one Git repository against `threshold`."""
    if threshold <= 0:
        raise ValueError("threshold must be a positive integer")
    resolved = repo_path.resolve()
    git_root = resolve_git_root(resolved)

    tracked = list_tracked_files(resolved)
    exemption = load_upstream_manifest(git_root)
    rel_prefix = (
        resolved.relative_to(git_root).as_posix() + "/" if resolved != git_root else ""
    )
    scanned = 0
    violations: list[LocViolation] = []

    for raw_relative in tracked:
        relative = raw_relative.replace("\\", "/")
        repo_relative = rel_prefix + relative
        if _is_skipped_path(repo_relative, exemption):
            continue
        path = resolved / relative
        # Symlink / containment guard BEFORE .resolve() so tracked symlinks cannot escape <repo>.
        if path.is_symlink() or not path.is_file():
            continue
        try:
            if not path.resolve().is_relative_to(resolved):
                continue
        except OSError:
            continue
        text = _read_source_text(path)
        if text is None or is_generated_source(text):
            continue
        scanned += 1
        loc = len(text.splitlines())
        if loc > threshold:
            violations.append(LocViolation(relative, loc))

    return RepoLocScan(
        repo=resolved.name,
        path=resolved,
        threshold=threshold,
        scanned_files=scanned,
        violations=tuple(violations),
    )
