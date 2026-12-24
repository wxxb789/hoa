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
    if match is not None and match[0].lower().rstrip(".") not in allow_hosts:
        return match[0]
    return None


def _source_url_finding(
    relative: str,
    field: str,
    value: str,
    allow_hosts: frozenset[str],
    public_hosts: frozenset[str] | None,
    schemes: frozenset[str] = HTTP_SCHEMES,
) -> LockfileFinding | None:
    try:
        parsed = _parse_url(value)
        if parsed.scheme in schemes and not parsed.hostname:
            raise ValueError("missing host")
    except ValueError:
        return LockfileFinding(relative, "parse-error", f"{field}: malformed URL")
    if _is_non_public_url(
        value,
        allow_hosts=allow_hosts,
        public_hosts=public_hosts if parsed.scheme in schemes else None,
        parsed=parsed,
    ):
        return LockfileFinding(relative, "non-public-registry", f"{field}: {value}")
    return None


def _table(value: object) -> dict:
    return value if isinstance(value, dict) else {}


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
        if finding := _source_url_finding(
            relative,
            f"package {package.get('name')} source",
            source,
            allow_hosts,
            PUBLIC_CARGO_HOSTS,
            CARGO_HTTP_SCHEMES,
        ):
            findings.append(finding)
    return findings


def _cargo_dependencies(table: object, prefix: str) -> Iterable[tuple[str, str]]:
    for name, declaration in _table(table).items():
        fields = _table(declaration)
        for key in ("git", "registry", "index"):
            if isinstance(value := fields.get(key), str):
                yield f"{prefix}.{name}.{key}", value


def _cargo_manifest_sources(data: dict) -> Iterable[tuple[str, str]]:
    for name, registry in _table(data.get("registries")).items():
        if isinstance(index := _table(registry).get("index"), str):
            yield f"registries.{name}.index", index
    for source, dependencies in _table(data.get("patch")).items():
        yield f"patch.{source}", source
        yield from _cargo_dependencies(dependencies, f"patch.{source}")
    scopes = (
        ("", data),
        ("workspace.", _table(data.get("workspace"))),
        *(
            (f"target.{name}.", _table(target))
            for name, target in _table(data.get("target")).items()
        ),
    )
    for prefix, scope in scopes:
        for section in ("dependencies", "dev-dependencies", "build-dependencies"):
            yield from _cargo_dependencies(scope.get(section), f"{prefix}{section}")


def _scan_cargo_toml(
    relative: str, text: str, allow_hosts: frozenset[str]
) -> list[LockfileFinding]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        return [LockfileFinding(relative, "parse-error", f"invalid TOML: {exc}")]

    return [
        finding
        for field, value in _cargo_manifest_sources(data)
        if (
            finding := _source_url_finding(
                relative,
                field,
                value,
                allow_hosts,
                PUBLIC_CARGO_HOSTS,
                CARGO_HTTP_SCHEMES,
            )
        )
    ]


def _npm_resolved(
    packages: object, prefix: str, *, nested: bool
) -> Iterable[tuple[str, str]]:
    for name, package in _table(packages).items():
        row = _table(package)
        field = f"{prefix}.{name}"
        if isinstance(value := row.get("resolved"), str):
            yield f"{field}.resolved", value
        if nested:
            yield from _npm_resolved(
                row.get("dependencies"), f"{field}.dependencies", nested=True
            )


def _json_sources(
    data: dict, name: str
) -> Iterable[tuple[str, str, frozenset[str] | None]]:
    if name == "package-lock.json":
        for key in ("packages", "dependencies"):
            for field, value in _npm_resolved(
                data.get(key), key, nested=key == "dependencies"
            ):
                yield field, value, PUBLIC_NPM_HOSTS
    elif name == "composer.lock":
        for key in ("packages", "packages-dev"):
            packages = data.get(key)
            if isinstance(packages, list):
                for package in packages:
                    row = _table(package)
                    for kind in ("dist", "source"):
                        if isinstance(value := _table(row.get(kind)).get("url"), str):
                            yield f"{key}.{kind}.url", value, PUBLIC_COMPOSER_HOSTS
    elif name == "package.json":
        if isinstance(value := _table(data.get("publishConfig")).get("registry"), str):
            yield "publishConfig.registry", value, None


def _scan_json_lock_or_manifest(
    relative: str,
    text: str,
    allow_hosts: frozenset[str],
    *,
    name: str,
) -> list[LockfileFinding]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return [LockfileFinding(relative, "parse-error", f"invalid JSON: {exc}")]

    findings: list[LockfileFinding] = []
    sources = set()
    for field, source, public_hosts in _json_sources(_table(data), name):
        sources.add((field, source))
        if finding := _source_url_finding(
            relative, field, source, allow_hosts, public_hosts
        ):
            findings.append(finding)
    for key_path, value in _iter_json_strings(data):
        leaf = key_path.rsplit(".", 1)[-1].lower()
        if (
            name != "package.json"
            and leaf in ("integrity", "contenthash")
            and value.startswith("sha1-")
        ):
            findings.append(
                LockfileFinding(relative, "sha1-integrity", f"{key_path}: {value}")
            )
        if (key_path, value) not in sources and (
            token := _match_non_public_feed_string(value, allow_hosts=allow_hosts)
        ):
            findings.append(
                LockfileFinding(relative, "non-public-registry", f"{key_path}: {token}")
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
                try:
                    parsed = _parse_url(tarball)
                except ValueError:
                    findings.append(
                        LockfileFinding(
                            relative,
                            "parse-error",
                            f"package {pkg_name} tarball: malformed URL",
                        )
                    )
                    continue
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
    for elem in root.findall("./packageSources/add"):
        if (value := elem.get("value")) is not None and (
            finding := _source_url_finding(
                relative,
                f"packageSource {elem.get('key')}",
                value,
                allow_hosts,
                PUBLIC_NUGET_HOSTS,
            )
        ):
            findings.append(finding)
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
    if name in (
        "package-lock.json",
        "composer.lock",
        "packages.lock.json",
        "package.json",
    ):
        return _scan_json_lock_or_manifest(relative, text, allow_hosts, name=name)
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
