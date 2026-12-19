"""Generic lockfile & manifest hygiene scanner (non-public registry hosts + legacy SHA-1 integrity).

Parses structured lockfiles and manifests with real parsers (`json`, `tomllib`,
`yaml`, `xml.etree.ElementTree`) and falls back to bounded URL/integrity checks
only for line-oriented text lockfiles (`yarn.lock`, `bun.lock`, `requirements.txt`).
"""

from __future__ import annotations

import json
import re
import tomllib
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from .loc_scan import LocScanError, list_tracked_files

PUBLIC_PYPI = "https://pypi.org/simple"
PUBLIC_NPM_REGISTRY_PREFIX = "https://registry.npmjs.org/"
PUBLIC_NPM_HOSTS = frozenset({"registry.npmjs.org", "registry.yarnpkg.com"})
PUBLIC_NUGET_HOSTS = frozenset({"api.nuget.org"})
PUBLIC_CARGO_HOSTS = frozenset({"github.com", "index.crates.io", "static.crates.io"})

DEPENDENCY_MANIFESTS = frozenset(
    {
        "pyproject.toml",
        "package.json",
        "Cargo.toml",
        "requirements.txt",
        "nuget.config",
        "NuGet.Config",
    }
)

LOCKFILE_NAMES = frozenset(
    {
        "uv.lock",
        "package-lock.json",
        "pnpm-lock.yaml",
        "bun.lock",
        "yarn.lock",
        "packages.lock.json",
        "Cargo.lock",
    }
)

# Trivially complete lexical pattern matching known non-public / private artifact feed host shapes.
NON_PUBLIC_FEED_HOST = re.compile(
    r"(?<![a-z0-9_.-])"
    r"(?:[a-z0-9_-]+\.)*"
    r"(?:"
    r"pkgs\.(?:visualstudio|dev\.azure)\.com"
    r"|artifacts\.dev\.azure\.com"
    r"|[a-z0-9_-]*packagefeed[a-z0-9_-]*(?:\.[a-z0-9_-]+)*"
    r"|(?:visualstudio\.com|dev\.azure\.com)"
    r"(?=(?::[0-9]+)?/(?:[^\s\"'<>?#]*/)?_packaging(?:[/\s\"'<>?#]|$))"
    r")"
    r"(?![a-z0-9_-]|\.[a-z0-9_-])",
    re.IGNORECASE,
)
# Trivially complete lexical token for legacy SRI SHA-1 integrity strings (`sha1-<base64>`).
SHA1_INTEGRITY_RE = re.compile(r"sha1-[A-Za-z0-9+/=_-]{8,}")
# Trivially complete lexical URL extractor for unstructured line lockfiles (`yarn.lock`, `bun.lock`, `requirements.txt`).
URL_RE = re.compile(r"https?://[^\s\"'<>),]+", re.IGNORECASE)


class LockfileScanError(RuntimeError):
    """Raised when lockfile scanning cannot trust the tracked repository state."""


@dataclass(frozen=True)
class LockfileFinding:
    path: str
    kind: str
    detail: str
    line: int | None = None

    def format_human(self) -> str:
        loc = f"{self.path}:{self.line}" if self.line is not None else self.path
        return f"{loc}: {self.kind}: {self.detail}"

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "line": self.line,
            "kind": self.kind,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class LockfileScanReport:
    repo: str
    path: Path
    scanned_files: int
    findings: tuple[LockfileFinding, ...]

    @property
    def ok(self) -> bool:
        return not self.findings

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "repo": self.repo,
            "path": self.path.as_posix(),
            "scanned_files": self.scanned_files,
            "findings": [item.to_dict() for item in self.findings],
        }


def _normalize_allow_hosts(allow_hosts: Sequence[str]) -> frozenset[str]:
    result: set[str] = set()
    for raw in allow_hosts:
        for part in raw.split(","):
            host = part.strip().lower().rstrip(".")
            if host:
                result.add(host)
    return frozenset(result)


def _is_non_public_url(
    url: str, *, allow_hosts: frozenset[str], public_hosts: frozenset[str] | None = None
) -> str | None:
    """Return offending host/url if `url` points to a private/non-public registry."""
    parsed = urlsplit(url.strip())
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or host in allow_hosts:
        return None
    if NON_PUBLIC_FEED_HOST.search(url):
        return host
    if public_hosts is not None and host not in public_hosts:
        return url
    return None


def _iter_json_strings(node: object, key_path: str = "") -> Iterable[tuple[str, str]]:
    if isinstance(node, dict):
        for k, v in node.items():
            child_key = f"{key_path}.{k}" if key_path else str(k)
            yield from _iter_json_strings(v, child_key)
    elif isinstance(node, list):
        for item in node:
            yield from _iter_json_strings(item, key_path)
    elif isinstance(node, str):
        yield key_path, node


def _scan_uv_lock(
    relative: str, text: str, allow_hosts: frozenset[str]
) -> list[LockfileFinding]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        return [LockfileFinding(relative, "parse-error", f"invalid TOML: {exc}")]

    findings: list[LockfileFinding] = []
    for package in data.get("package", []):
        if not isinstance(package, dict):
            continue
        source = package.get("source")
        if not isinstance(source, dict):
            continue
        registry = source.get("registry")
        if isinstance(registry, str):
            norm = registry.rstrip("/")
            host = (urlsplit(norm).hostname or "").lower().rstrip(".")
            if norm != PUBLIC_PYPI and host not in allow_hosts:
                findings.append(
                    LockfileFinding(
                        relative,
                        "non-public-registry",
                        f"package {package.get('name')} resolves from {registry}",
                    )
                )
    return findings


def _scan_pyproject_toml(
    relative: str, text: str, allow_hosts: frozenset[str]
) -> list[LockfileFinding]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        return [LockfileFinding(relative, "parse-error", f"invalid TOML: {exc}")]

    findings: list[LockfileFinding] = []
    indexes = data.get("tool", {}).get("uv", {}).get("index", [])
    if isinstance(indexes, list):
        for entry in indexes:
            if not isinstance(entry, dict):
                continue
            url = entry.get("url")
            if isinstance(url, str):
                bad = _is_non_public_url(url, allow_hosts=allow_hosts)
                if bad:
                    findings.append(
                        LockfileFinding(
                            relative, "non-public-registry", f"uv index {url}"
                        )
                    )
    return findings


def _scan_cargo_lock_or_toml(
    relative: str, text: str, allow_hosts: frozenset[str]
) -> list[LockfileFinding]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        return [LockfileFinding(relative, "parse-error", f"invalid TOML: {exc}")]

    findings: list[LockfileFinding] = []
    for key_path, value in _iter_json_strings(data):
        if "http://" in value or "https://" in value:
            for match in URL_RE.finditer(value):
                bad = _is_non_public_url(match.group(0), allow_hosts=allow_hosts)
                if bad:
                    findings.append(
                        LockfileFinding(
                            relative,
                            "non-public-registry",
                            f"{key_path}: {match.group(0)}",
                        )
                    )
    return findings


def _scan_json_lock_or_manifest(
    relative: str,
    text: str,
    allow_hosts: frozenset[str],
    *,
    is_lockfile: bool,
    public_hosts: frozenset[str] | None = None,
) -> list[LockfileFinding]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return [LockfileFinding(relative, "parse-error", f"invalid JSON: {exc}")]

    findings: list[LockfileFinding] = []
    for key_path, value in _iter_json_strings(data):
        leaf = key_path.rsplit(".", 1)[-1].lower()
        if (
            is_lockfile
            and leaf in ("integrity", "contenthash")
            and value.startswith("sha1-")
        ):
            findings.append(
                LockfileFinding(relative, "sha1-integrity", f"{key_path}: {value}")
            )
        if value.startswith(("http://", "https://")):
            enforce_hosts = (
                public_hosts if leaf in ("resolved", "tarball", "registry") else None
            )
            bad = _is_non_public_url(
                value, allow_hosts=allow_hosts, public_hosts=enforce_hosts
            )
            if bad:
                findings.append(
                    LockfileFinding(
                        relative, "non-public-registry", f"{key_path}: {value}"
                    )
                )
        elif NON_PUBLIC_FEED_HOST.search(value):
            match = NON_PUBLIC_FEED_HOST.search(value)
            assert match is not None
            findings.append(
                LockfileFinding(
                    relative, "non-public-registry", f"{key_path}: {match.group(0)}"
                )
            )
    return findings


def _scan_pnpm_lock(
    relative: str, text: str, allow_hosts: frozenset[str]
) -> list[LockfileFinding]:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return [LockfileFinding(relative, "parse-error", f"invalid YAML: {exc}")]

    if not isinstance(data, dict):
        return []

    findings: list[LockfileFinding] = []
    packages = data.get("packages")
    if isinstance(packages, dict):
        for pkg_name, pkg_meta in packages.items():
            if not isinstance(pkg_meta, dict):
                continue
            resolution = pkg_meta.get("resolution")
            if not isinstance(resolution, dict):
                continue
            integrity = resolution.get("integrity")
            if isinstance(integrity, str) and integrity.startswith("sha1-"):
                findings.append(
                    LockfileFinding(
                        relative, "sha1-integrity", f"package {pkg_name}: {integrity}"
                    )
                )
            tarball = resolution.get("tarball")
            if isinstance(tarball, str):
                host = (urlsplit(tarball).hostname or "").lower().rstrip(".")
                if (
                    not tarball.startswith(PUBLIC_NPM_REGISTRY_PREFIX)
                    and host not in allow_hosts
                ):
                    findings.append(
                        LockfileFinding(
                            relative,
                            "non-public-registry",
                            f"package {pkg_name} tarball {tarball}",
                        )
                    )

    for key_path, value in _iter_json_strings(data):
        if NON_PUBLIC_FEED_HOST.search(value):
            match = NON_PUBLIC_FEED_HOST.search(value)
            assert match is not None
            findings.append(
                LockfileFinding(
                    relative, "non-public-registry", f"{key_path}: {match.group(0)}"
                )
            )
    return findings


def _scan_nuget_config(
    relative: str, text: str, allow_hosts: frozenset[str]
) -> list[LockfileFinding]:
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        return [LockfileFinding(relative, "parse-error", f"invalid XML: {exc}")]

    findings: list[LockfileFinding] = []
    for elem in root.iter():
        val = elem.attrib.get("value", "")
        if val.startswith(("http://", "https://")):
            bad = _is_non_public_url(
                val, allow_hosts=allow_hosts, public_hosts=PUBLIC_NUGET_HOSTS
            )
            if bad:
                findings.append(
                    LockfileFinding(
                        relative, "non-public-registry", f"packageSource {val}"
                    )
                )
    return findings


def _scan_line_text(
    relative: str, text: str, allow_hosts: frozenset[str], *, check_sha1: bool
) -> list[LockfileFinding]:
    findings: list[LockfileFinding] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for match in URL_RE.finditer(line):
            url = match.group(0)
            bad = _is_non_public_url(url, allow_hosts=allow_hosts)
            if bad:
                findings.append(
                    LockfileFinding(relative, "non-public-registry", url, line=lineno)
                )
        if check_sha1:
            for match in SHA1_INTEGRITY_RE.finditer(line):
                findings.append(
                    LockfileFinding(
                        relative, "sha1-integrity", match.group(0), line=lineno
                    )
                )
    return findings


def _scan_single_file(
    relative: str, text: str, allow_hosts: frozenset[str]
) -> list[LockfileFinding]:
    name = Path(relative).name
    if name == "uv.lock":
        return _scan_uv_lock(relative, text, allow_hosts)
    if name == "pyproject.toml":
        return _scan_pyproject_toml(relative, text, allow_hosts)
    if name in ("Cargo.lock", "Cargo.toml"):
        return _scan_cargo_lock_or_toml(relative, text, allow_hosts)
    if name == "pnpm-lock.yaml":
        return _scan_pnpm_lock(relative, text, allow_hosts)
    if name == "package-lock.json":
        return _scan_json_lock_or_manifest(
            relative, text, allow_hosts, is_lockfile=True, public_hosts=PUBLIC_NPM_HOSTS
        )
    if name == "packages.lock.json":
        return _scan_json_lock_or_manifest(
            relative, text, allow_hosts, is_lockfile=True
        )
    if name == "package.json":
        return _scan_json_lock_or_manifest(
            relative, text, allow_hosts, is_lockfile=False
        )
    if name.lower() == "nuget.config":
        return _scan_nuget_config(relative, text, allow_hosts)
    if name in ("yarn.lock", "bun.lock"):
        return _scan_line_text(relative, text, allow_hosts, check_sha1=True)
    if name == "requirements.txt":
        return _scan_line_text(relative, text, allow_hosts, check_sha1=False)
    return []


def scan_repo_lockfiles(
    repo_path: Path,
    *,
    allow_hosts: Sequence[str] = (),
) -> LockfileScanReport:
    """Scan tracked lockfiles and package manifests in `repo_path`."""
    resolved = repo_path.resolve()
    if not resolved.is_dir() or not (resolved / ".git").exists():
        raise LockfileScanError(f"Repository is not a Git checkout: {repo_path}")

    try:
        tracked = list_tracked_files(resolved)
    except LocScanError as exc:
        raise LockfileScanError(str(exc)) from exc

    if not tracked:
        raise LockfileScanError(
            f"{resolved}: git ls-files reported zero tracked files; refusing vacuous scan"
        )

    allowed = _normalize_allow_hosts(allow_hosts)
    target_names = LOCKFILE_NAMES | DEPENDENCY_MANIFESTS
    scanned = 0
    findings: list[LockfileFinding] = []

    for raw_relative in tracked:
        relative = raw_relative.replace("\\", "/")
        name = Path(relative).name
        if name not in target_names and name.lower() != "nuget.config":
            continue
        path = resolved / relative
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            findings.append(LockfileFinding(relative, "read-error", str(exc)))
            continue
        scanned += 1
        findings.extend(_scan_single_file(relative, text, allowed))

    return LockfileScanReport(
        repo=resolved.name,
        path=resolved,
        scanned_files=scanned,
        findings=tuple(findings),
    )
