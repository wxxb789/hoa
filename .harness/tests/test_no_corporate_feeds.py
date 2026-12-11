"""Reject corporate package feeds and legacy npm lockfile integrity hashes.

Scans every tracked file except `ref/` and the `unfettered-skills/` landing zone;
the landing-zone checker owns those candidates.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

HARNESS_DIR = Path(__file__).resolve().parents[1]
ROOT = HARNESS_DIR.parent
if str(HARNESS_DIR / "lib") not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR / "lib"))

from feed_host import FEED_HOST  # noqa: E402

SHA1_INTEGRITY = re.compile(rb'"integrity"\s*:\s*"(sha1-[^"\s]+)')
PNPM_SHA1_INTEGRITY = re.compile(rb"integrity:\s*['\"]?(sha1-[^\s'\"{},]+)")
PUBLIC_NPM_REGISTRY_PREFIX = "https://registry.npmjs.org/"


def _pnpm_tarball_findings(relative: str, raw: bytes) -> list[str]:
    """Parse pnpm-lock.yaml with PyYAML and flag any tarball URL outside public npm."""
    try:
        data = yaml.safe_load(raw.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        return [f"{relative}:0: unreadable pnpm-lock.yaml ({exc})"]
    if not isinstance(data, dict):
        return []
    findings: list[str] = []

    def _walk(node: object, path: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                child = f"{path}.{key}" if path else str(key)
                if key == "tarball" and isinstance(value, str):
                    if not value.startswith(PUBLIC_NPM_REGISTRY_PREFIX):
                        findings.append(f"{relative}:{child}: tarball={value}")
                else:
                    _walk(value, child)
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _walk(item, f"{path}[{idx}]")

    _walk(data, "")
    return findings


def git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(
        ["git", "-C", str(root), *args],
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )


def corporate_feed_findings(root: Path) -> list[str]:
    findings = []
    paths = git(root, "ls-files", "-z", "--", ".",
                ":(exclude,top)ref", ":(exclude,top)unfettered-skills")
    for path in paths.split(b"\0")[:-1]:
        relative = os.fsdecode(path)
        tracked = root / relative
        raw = tracked.read_bytes()
        for number, line in enumerate(raw.splitlines(), start=1):
            for match in FEED_HOST.finditer(line):
                findings.append(f"{relative}:{number}: {match[0].decode('ascii')}")
            if tracked.name == "package-lock.json":
                for match in SHA1_INTEGRITY.finditer(line):
                    findings.append(f"{relative}:{number}: {match[1].decode('ascii', 'replace')}")
            elif tracked.name == "pnpm-lock.yaml":
                for match in PNPM_SHA1_INTEGRITY.finditer(line):
                    findings.append(f"{relative}:{number}: {match[1].decode('ascii', 'replace')}")
        if tracked.name == "pnpm-lock.yaml":
            findings.extend(_pnpm_tarball_findings(relative, raw))
    return findings


def test_tracked_files_use_no_corporate_feeds_or_sha1_integrity():
    findings = corporate_feed_findings(ROOT)
    assert not findings, "\n".join(findings)


@pytest.mark.parametrize(
    "host, path",
    [
        ("mirror.PKGS." + "VisualStudio.COM", "/org/_packaging/npm"),
        ("pkgs." + "dev.azure.com", "/org/_packaging/npm"),
        ("artifacts." + "dev.azure.com", "/org/_packaging/npm"),
        ("feed.micro" + "soft.io", "/pypi/simple"),
        ("npm.packagefeed" + "proxy.example.test", "/npm"),
        ("visualstudio.com", "/_packaging"),
        ("team.visualstudio.com", "/project/_packaging/npm"),
        ("dev.azure.com", "/org/project/_packaging/npm"),
    ],
)
def test_feed_scan_reports_tracked_feeds_only(tmp_path, host, path):
    git(tmp_path, "init", "--quiet", "--template=")
    tracked = tmp_path / "lock file.json"
    tracked.write_text(
        "https://registry.npmjs.org/pkg/-/pkg-1.0.0.tgz\n"
        "https://dev.azure.com/org/project/_git/repo\n",
        encoding="utf-8",
    )
    (tmp_path / "ref").mkdir()
    url = f"https://{host}{path}\n"
    (tmp_path / "ref" / "excluded.txt").write_text(url, encoding="utf-8")
    (tmp_path / "unfettered-skills").mkdir()
    (tmp_path / "unfettered-skills" / "candidate.txt").write_text(url, encoding="utf-8")
    (tmp_path / "untracked.txt").write_text(url, encoding="utf-8")
    git(tmp_path, "add", "-f", "--", tracked.name, "ref/excluded.txt",
        "unfettered-skills/candidate.txt")
    assert corporate_feed_findings(tmp_path) == []

    with tracked.open("a", encoding="utf-8") as file:
        file.write(url)
    assert corporate_feed_findings(tmp_path) == [f"{tracked.name}:3: {host}"]


def test_feed_scan_rejects_sha1_only_in_tracked_package_locks(tmp_path):
    git(tmp_path, "init", "--quiet", "--template=")
    weak = '{"packages":{"node_modules/example":{"integrity":"sha1-dGVzdA=="}}}\n'
    strong = weak.replace("sha1-", "sha512-")
    for path in (
        "app/package-lock.json",
        "ref/package-lock.json",
        "unfettered-skills/package-lock.json",
        "ignored/package-lock.json",
        "other.json",
    ):
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(strong if path.startswith("app/") else weak, encoding="utf-8")
    git(tmp_path, "add", "-f", "--", "app/package-lock.json", "ref/package-lock.json",
        "unfettered-skills/package-lock.json", "other.json")
    assert corporate_feed_findings(tmp_path) == []

    (tmp_path / "app/package-lock.json").write_text(weak, encoding="utf-8")
    assert corporate_feed_findings(tmp_path) == ["app/package-lock.json:1: sha1-dGVzdA=="]


def test_feed_scan_rejects_sha1_in_tracked_pnpm_locks(tmp_path):
    git(tmp_path, "init", "--quiet", "--template=")
    lock = tmp_path / "app" / "pnpm-lock.yaml"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(
        "packages:\n  foo@1.0.0:\n    resolution: {integrity: sha512-abc==}\n",
        encoding="utf-8",
    )
    git(tmp_path, "add", "-f", "--", "app/pnpm-lock.yaml")
    assert corporate_feed_findings(tmp_path) == []

    lock.write_text(
        "packages:\n  foo@1.0.0:\n    resolution: {integrity: sha1-dGVzdA==}\n",
        encoding="utf-8",
    )
    assert corporate_feed_findings(tmp_path) == ["app/pnpm-lock.yaml:3: sha1-dGVzdA=="]


@pytest.mark.parametrize(
    "yaml_body, expected_tarball",
    [
        (
            "packages:\n"
            "  foo@1.0.0:\n"
            "    resolution:\n"
            "      integrity: sha512-abc==\n"
            "      tarball: https://mirror.example.invalid/npm/foo-1.0.0.tgz\n",
            "https://mirror.example.invalid/npm/foo-1.0.0.tgz",
        ),
        (
            "packages:\n"
            "  bar@2.0.0:\n"
            "    resolution: {integrity: sha512-def==, tarball: https://internal.registry.test/bar-2.0.0.tgz}\n",
            "https://internal.registry.test/bar-2.0.0.tgz",
        ),
    ],
)
def test_feed_scan_rejects_non_public_pnpm_tarball_urls(
    tmp_path, yaml_body, expected_tarball
):
    git(tmp_path, "init", "--quiet", "--template=")
    lock = tmp_path / "app" / "pnpm-lock.yaml"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(
        "packages:\n"
        "  ok@1.0.0:\n"
        "    resolution: {integrity: sha512-abc==, tarball: https://registry.npmjs.org/ok/-/ok-1.0.0.tgz}\n",
        encoding="utf-8",
    )
    git(tmp_path, "add", "-f", "--", "app/pnpm-lock.yaml")
    assert corporate_feed_findings(tmp_path) == []

    lock.write_text(yaml_body, encoding="utf-8")
    findings = corporate_feed_findings(tmp_path)
    assert any(expected_tarball in f for f in findings), findings
