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
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import SplitResult, urlsplit

import yaml

from .loc_scan import LocScanError, list_tracked_files, resolve_git_root

PUBLIC_PYPI = "https://pypi.org/simple"
PUBLIC_PYPI_HOSTS = frozenset({"pypi.org", "files.pythonhosted.org"})
PUBLIC_GIT_HOSTS = frozenset({"github.com"})
PUBLIC_NPM_REGISTRY_PREFIX = "https://registry.npmjs.org/"
HTTP_SCHEMES = frozenset({"http", "https"})
CARGO_HTTP_SCHEMES = HTTP_SCHEMES | {
    f"{kind}+{scheme}"
    for kind in ("registry", "sparse", "git")
    for scheme in HTTP_SCHEMES
}
PYPI_URL = urlsplit(PUBLIC_PYPI)
NPM_REGISTRY = urlsplit(PUBLIC_NPM_REGISTRY_PREFIX)
PUBLIC_NPM_HOSTS = frozenset({"registry.npmjs.org", "registry.yarnpkg.com"})
PUBLIC_NUGET_HOSTS = frozenset({"api.nuget.org"})
PUBLIC_CARGO_HOSTS = frozenset({"github.com", "index.crates.io", "static.crates.io"})
PUBLIC_COMPOSER_HOSTS = frozenset(
    {
        "github.com",
        "api.github.com",
        "codeload.github.com",
        "packagist.org",
        "repo.packagist.org",
    }
)

DEPENDENCY_MANIFESTS = frozenset(
    {
        "pyproject.toml",
        "package.json",
        "Cargo.toml",
        "requirements.txt",
        "nuget.config",
        "NuGet.Config",
        "Directory.Packages.props",
        "packages.config",
    }
)

LOCKFILE_NAMES = frozenset(
    {
        "uv.lock",
        "poetry.lock",
        "package-lock.json",
        "pnpm-lock.yaml",
        "bun.lock",
        "yarn.lock",
        "packages.lock.json",
        "Cargo.lock",
        "composer.lock",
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


def _parse_url(url: str) -> SplitResult:
    return urlsplit(url.strip())


def _url_host(parsed: SplitResult) -> str:
    return (parsed.hostname or "").rstrip(".")


def _is_non_public_url(
    url: str,
    *,
    allow_hosts: frozenset[str],
    public_hosts: frozenset[str] | None = None,
    parsed: SplitResult | None = None,
) -> str | None:
    """Return offending host/url if `url` points to a private/non-public registry."""
    host = _url_host(parsed if parsed is not None else _parse_url(url))
    if not host or host in allow_hosts:
        return None
    if NON_PUBLIC_FEED_HOST.search(url):
        return host
    if public_hosts is not None and host not in public_hosts:
        return url
    return None


def _match_non_public_feed_string(
    value: str, *, allow_hosts: frozenset[str]
) -> str | None:
    """Return matched non-public feed token unless its host is in `allow_hosts`."""
    match = NON_PUBLIC_FEED_HOST.search(value)
    if match is None:
        return None
    matched = match.group(0).lower().rstrip(".")
    if matched in allow_hosts:
        return None
    if "://" in value:
        parsed_host = _url_host(_parse_url(value))
        if parsed_host and parsed_host in allow_hosts:
            return None
    return match.group(0)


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


def _uv_source_findings(
    relative: str, name: object, source: dict[str, object], allow_hosts: frozenset[str]
) -> Iterable[LockfileFinding]:
    for kind in ("registry", "git", "url", "path", "directory", "editable", "virtual"):
        value = source.get(kind)
        if not isinstance(value, str):
            continue
        if kind in ("path", "directory", "editable", "virtual"):
            if PurePosixPath(value).anchor or PureWindowsPath(value).anchor:
                yield LockfileFinding(
                    relative,
                    "non-public-registry",
                    f"package {name} has non-relative {kind} source",
                )
            continue
        try:
            parsed = _parse_url(value)
        except ValueError:
            yield LockfileFinding(
                relative, "parse-error", f"package {name} has malformed {kind} URL"
            )
            continue
        host = _url_host(parsed)
        if host in allow_hosts:
            continue
        if kind == "registry":
            public = (
                parsed._replace(
                    netloc=parsed.netloc.lower(), path=parsed.path.rstrip("/")
                )
                == PYPI_URL
            )
        elif kind == "git":
            public = host in PUBLIC_GIT_HOSTS
        else:
            public = parsed.scheme in HTTP_SCHEMES and host in PUBLIC_PYPI_HOSTS
        if not public:
            yield LockfileFinding(
                relative,
                "non-public-registry",
                f"package {name} {kind} source: {host or 'no valid host'}",
            )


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
        pkg_name = package.get("name")
        source = package.get("source")
        if isinstance(source, dict):
            findings.extend(
                _uv_source_findings(relative, pkg_name, source, allow_hosts)
            )
        sdist = package.get("sdist")
        if isinstance(sdist, dict) and isinstance(sdist.get("url"), str):
            url = sdist["url"]
            bad = _is_non_public_url(
                url, allow_hosts=allow_hosts, public_hosts=PUBLIC_PYPI_HOSTS
            )
            if bad:
                findings.append(
                    LockfileFinding(
                        relative,
                        "non-public-registry",
                        f"package {pkg_name} sdist {url}",
                    )
                )
        wheels = package.get("wheels")
        if isinstance(wheels, list):
            for wheel in wheels:
                if isinstance(wheel, dict) and isinstance(wheel.get("url"), str):
                    url = wheel["url"]
                    bad = _is_non_public_url(
                        url, allow_hosts=allow_hosts, public_hosts=PUBLIC_PYPI_HOSTS
                    )
                    if bad:
                        findings.append(
                            LockfileFinding(
                                relative,
                                "non-public-registry",
                                f"package {pkg_name} wheel {url}",
                            )
                        )
    return findings


def _scan_poetry_lock(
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
        url = source.get("url")
        if isinstance(url, str):
            bad = _is_non_public_url(
                url, allow_hosts=allow_hosts, public_hosts=PUBLIC_PYPI_HOSTS
            )
            if bad:
                findings.append(
                    LockfileFinding(
                        relative,
                        "non-public-registry",
                        f"package {package.get('name')} source {url}",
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
    tool = data.get("tool")
    if not isinstance(tool, dict):
        return findings

    uv_section = tool.get("uv")
    if isinstance(uv_section, dict):
        indexes = uv_section.get("index", [])
        if isinstance(indexes, list):
            for entry in indexes:
                if not isinstance(entry, dict):
                    continue
                url = entry.get("url")
                if isinstance(url, str):
                    bad = _is_non_public_url(
                        url, allow_hosts=allow_hosts, public_hosts=PUBLIC_PYPI_HOSTS
                    )
                    if bad:
                        findings.append(
                            LockfileFinding(
                                relative, "non-public-registry", f"uv index {url}"
                            )
                        )

    poetry_section = tool.get("poetry")
    if isinstance(poetry_section, dict):
        sources = poetry_section.get("source", [])
        if isinstance(sources, list):
            for entry in sources:
                if not isinstance(entry, dict):
                    continue
                url = entry.get("url")
                if isinstance(url, str):
                    bad = _is_non_public_url(
                        url, allow_hosts=allow_hosts, public_hosts=PUBLIC_PYPI_HOSTS
                    )
                    if bad:
                        findings.append(
                            LockfileFinding(
                                relative, "non-public-registry", f"poetry source {url}"
                            )
                        )
    return findings


def _scan_cargo_lock(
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
        if not isinstance(source, str):
            continue
        parsed = _parse_url(source)
        if parsed.scheme in CARGO_HTTP_SCHEMES:
            bad = _is_non_public_url(
                source,
                allow_hosts=allow_hosts,
                public_hosts=PUBLIC_CARGO_HOSTS,
                parsed=parsed,
            )
            if bad:
                findings.append(
                    LockfileFinding(
                        relative,
                        "non-public-registry",
                        f"package {package.get('name')} source {source}",
                    )
                )
    return findings


def _scan_cargo_toml(
    relative: str, text: str, allow_hosts: frozenset[str]
) -> list[LockfileFinding]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        return [LockfileFinding(relative, "parse-error", f"invalid TOML: {exc}")]

    findings: list[LockfileFinding] = []
    # Check registries, patch, and dependency tables only (skip package.homepage/repository/docs).
    dep_tables = (
        "dependencies",
        "dev-dependencies",
        "build-dependencies",
        "workspace",
        "target",
    )

    registries = data.get("registries")
    if isinstance(registries, dict):
        for reg_name, cfg in registries.items():
            if not isinstance(cfg, dict):
                continue
            index = cfg.get("index")
            if isinstance(index, str):
                parsed = _parse_url(index)
                if parsed.scheme in CARGO_HTTP_SCHEMES:
                    bad = _is_non_public_url(
                        index,
                        allow_hosts=allow_hosts,
                        public_hosts=PUBLIC_CARGO_HOSTS,
                        parsed=parsed,
                    )
                    if bad:
                        findings.append(
                            LockfileFinding(
                                relative,
                                "non-public-registry",
                                f"registries.{reg_name}.index: {index}",
                            )
                        )

    patch = data.get("patch")
    if isinstance(patch, dict):
        for source_key, entries in patch.items():
            if (
                isinstance(source_key, str)
                and (parsed := _parse_url(source_key)).scheme in HTTP_SCHEMES
            ):
                bad = _is_non_public_url(
                    source_key,
                    allow_hosts=allow_hosts,
                    public_hosts=PUBLIC_CARGO_HOSTS,
                    parsed=parsed,
                )
                if bad:
                    findings.append(
                        LockfileFinding(
                            relative,
                            "non-public-registry",
                            f"patch.{source_key}: {source_key}",
                        )
                    )
            for key_path, value in _iter_json_strings(entries, f"patch.{source_key}"):
                leaf = key_path.rsplit(".", 1)[-1].lower()
                if (
                    leaf in ("git", "registry", "index")
                    and (parsed := _parse_url(value)).scheme in CARGO_HTTP_SCHEMES
                ):
                    bad = _is_non_public_url(
                        value,
                        allow_hosts=allow_hosts,
                        public_hosts=PUBLIC_CARGO_HOSTS,
                        parsed=parsed,
                    )
                    if bad:
                        findings.append(
                            LockfileFinding(
                                relative, "non-public-registry", f"{key_path}: {value}"
                            )
                        )

    for section in dep_tables:
        if section not in data:
            continue
        for key_path, value in _iter_json_strings(data[section], section):
            leaf = key_path.rsplit(".", 1)[-1].lower()
            if leaf not in ("git", "registry", "index"):
                continue
            parsed = _parse_url(value)
            if parsed.scheme in CARGO_HTTP_SCHEMES:
                bad = _is_non_public_url(
                    value,
                    allow_hosts=allow_hosts,
                    public_hosts=PUBLIC_CARGO_HOSTS,
                    parsed=parsed,
                )
                if bad:
                    findings.append(
                        LockfileFinding(
                            relative, "non-public-registry", f"{key_path}: {value}"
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
    url_keys: frozenset[str] = frozenset({"resolved", "tarball", "registry"}),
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
        parsed = _parse_url(value)
        if parsed.scheme in HTTP_SCHEMES:
            enforce_hosts = public_hosts if leaf in url_keys else None
            bad = _is_non_public_url(
                value,
                allow_hosts=allow_hosts,
                public_hosts=enforce_hosts,
                parsed=parsed,
            )
            if bad:
                findings.append(
                    LockfileFinding(
                        relative, "non-public-registry", f"{key_path}: {value}"
                    )
                )
        else:
            token = _match_non_public_feed_string(value, allow_hosts=allow_hosts)
            if token:
                findings.append(
                    LockfileFinding(
                        relative, "non-public-registry", f"{key_path}: {token}"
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
    seen_paths: set[str] = set()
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
                seen_paths.add(f"packages.{pkg_name}.resolution.tarball")
                parsed = _parse_url(tarball)
                if (parsed.scheme, parsed.netloc.lower()) != (
                    NPM_REGISTRY.scheme,
                    NPM_REGISTRY.netloc,
                ) and _url_host(parsed) not in allow_hosts:
                    findings.append(
                        LockfileFinding(
                            relative,
                            "non-public-registry",
                            f"package {pkg_name} tarball {tarball}",
                        )
                    )

    for key_path, value in _iter_json_strings(data):
        if key_path in seen_paths:
            continue
        token = _match_non_public_feed_string(value, allow_hosts=allow_hosts)
        if token:
            findings.append(
                LockfileFinding(relative, "non-public-registry", f"{key_path}: {token}")
            )
    return findings


def _scan_nuget_xml(
    relative: str, text: str, allow_hosts: frozenset[str]
) -> list[LockfileFinding]:
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        return [LockfileFinding(relative, "parse-error", f"invalid XML: {exc}")]

    findings: list[LockfileFinding] = []
    for elem in root.iter():
        for attr in ("value", "source"):
            val = elem.attrib.get(attr, "")
            parsed = _parse_url(val)
            if parsed.scheme in HTTP_SCHEMES:
                bad = _is_non_public_url(
                    val,
                    allow_hosts=allow_hosts,
                    public_hosts=PUBLIC_NUGET_HOSTS,
                    parsed=parsed,
                )
                if bad:
                    findings.append(
                        LockfileFinding(
                            relative, "non-public-registry", f"packageSource {val}"
                        )
                    )
    return findings


def _scan_line_text(
    relative: str,
    text: str,
    allow_hosts: frozenset[str],
    *,
    check_sha1: bool,
    public_hosts: frozenset[str] | None = None,
) -> list[LockfileFinding]:
    findings: list[LockfileFinding] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for match in URL_RE.finditer(line):
            url = match.group(0)
            bad = _is_non_public_url(
                url, allow_hosts=allow_hosts, public_hosts=public_hosts
            )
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
    if name == "poetry.lock":
        return _scan_poetry_lock(relative, text, allow_hosts)
    if name == "pyproject.toml":
        return _scan_pyproject_toml(relative, text, allow_hosts)
    if name == "Cargo.lock":
        return _scan_cargo_lock(relative, text, allow_hosts)
    if name == "Cargo.toml":
        return _scan_cargo_toml(relative, text, allow_hosts)
    if name == "pnpm-lock.yaml":
        return _scan_pnpm_lock(relative, text, allow_hosts)
    if name == "package-lock.json":
        return _scan_json_lock_or_manifest(
            relative, text, allow_hosts, is_lockfile=True, public_hosts=PUBLIC_NPM_HOSTS
        )
    if name == "composer.lock":
        return _scan_json_lock_or_manifest(
            relative,
            text,
            allow_hosts,
            is_lockfile=True,
            public_hosts=PUBLIC_COMPOSER_HOSTS,
            url_keys=frozenset({"url"}),
        )
    if name == "packages.lock.json":
        return _scan_json_lock_or_manifest(
            relative, text, allow_hosts, is_lockfile=True
        )
    if name == "package.json":
        return _scan_json_lock_or_manifest(
            relative, text, allow_hosts, is_lockfile=False
        )
    if name.lower() in ("nuget.config", "directory.packages.props", "packages.config"):
        return _scan_nuget_xml(relative, text, allow_hosts)
    if name in ("yarn.lock", "bun.lock"):
        return _scan_line_text(
            relative,
            text,
            allow_hosts,
            check_sha1=True,
            public_hosts=PUBLIC_NPM_HOSTS,
        )
    if name == "requirements.txt":
        return _scan_line_text(
            relative,
            text,
            allow_hosts,
            check_sha1=False,
            public_hosts=PUBLIC_PYPI_HOSTS,
        )
    return []


def scan_repo_lockfiles(
    repo_path: Path,
    *,
    allow_hosts: Sequence[str] = (),
) -> LockfileScanReport:
    """Scan tracked lockfiles and package manifests in `repo_path`."""
    resolved = repo_path.resolve()
    try:
        resolve_git_root(resolved)
        tracked = list_tracked_files(resolved)
    except LocScanError as exc:
        raise LockfileScanError(str(exc)) from exc

    if not tracked:
        raise LockfileScanError(
            f"{resolved}: git ls-files reported zero tracked files; refusing vacuous scan"
        )

    allowed = _normalize_allow_hosts(allow_hosts)
    target_names = LOCKFILE_NAMES | DEPENDENCY_MANIFESTS
    lower_xml_names = frozenset(
        {"nuget.config", "directory.packages.props", "packages.config"}
    )
    scanned = 0
    findings: list[LockfileFinding] = []

    for raw_relative in tracked:
        relative = raw_relative.replace("\\", "/")
        name = Path(relative).name
        if name not in target_names and name.lower() not in lower_xml_names:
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
        try:
            text = path.read_text(encoding="utf-8-sig")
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
