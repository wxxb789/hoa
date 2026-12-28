"""Contracts for `hoa harness scan-lockfiles`."""

from __future__ import annotations

import io
import json
import subprocess
from collections.abc import Mapping
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from hoa_cli.cli import main as hoa_main
from hoa_cli.harness.lockfiles import scan_repo_lockfiles


def _git(repo: Path, *args: str, input_text: str | None = None) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        input=input_text,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _repo(root: Path, files: Mapping[str, str | bytes]) -> Path:
    """Initialise `root` as a Git repository and stage `files` (text or raw bytes)."""
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "--quiet", "--template=")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test")
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
    if files:
        _git(root, "add", "--", *files)
    return root


def _cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = hoa_main(list(argv))
    return rc, out.getvalue(), err.getvalue()


# --- scan-lockfiles --------------------------------------------------------------

NPM_OK = {
    "resolved": "https://registry.npmjs.org/a/-/a-1.0.0.tgz",
    "integrity": "sha512-valid==",
}
BOM = b"\xef\xbb\xbf"
EXT = "HTTPS://MIRROR.example.invalid/archive"
BAD = "HTTPS://[invalid/package"
BAD_ART = "https://[bad/archive"
NOTE = "//[note] keep entries sorted"
FEED = "my." + "packagefeed" + ".example.invalid"
PROXY_URL = f"https://proxy.example.invalid/mirror/dependency.{'packagefeed'}.example.invalid/pkg"

# Each case: files, --allow-host values, expected {(path, kind, detail substring)} (exact set).
LOCK_CASES = [
    pytest.param(
        {
            "uv.lock": 'version = 1\n\n[[package]]\nname = "demo"\nsource = { registry = "https://pkgs.'
            + 'dev.azure.com/org/_packaging/feed/pypi/simple/" }\n',
            "package-lock.json": json.dumps(
                {
                    "packages": {
                        "node_modules/a": {
                            "resolved": NPM_OK["resolved"],
                            "integrity": "sha1-deadbeef1234",
                        },
                        "node_modules/b": {
                            "resolved": "https://private.example.invalid/npm/b-1.0.0.tgz",
                            "integrity": "sha512-valid==",
                        },
                    }
                }
            ),
            "pnpm-lock.yaml": "lockfileVersion: '9.0'\npackages:\n  foo@1.0.0:\n    resolution:\n      integrity: sha1-legacyhash123\n      tarball: https://mirror.example.invalid/foo-1.0.0.tgz\n",
            "NuGet.Config": '<?xml version="1.0" encoding="utf-8"?>\n<configuration><packageSources><add key="nuget" value="https://api.nuget.org/v3/index.json" /><add key="internal" value="https://internal.example.invalid/v3/index.json" /></packageSources></configuration>\n',
        },
        (),
        {
            ("uv.lock", "non-public-registry", "dev.azure.com"),
            ("package-lock.json", "sha1-integrity", ""),
            ("package-lock.json", "non-public-registry", "private.example.invalid"),
            ("pnpm-lock.yaml", "sha1-integrity", ""),
            ("pnpm-lock.yaml", "non-public-registry", "mirror.example.invalid"),
            ("NuGet.Config", "non-public-registry", "internal.example.invalid"),
        },
        id="registries-and-sha1",
    ),
    pytest.param(
        {
            "package-lock.json": json.dumps(
                {
                    "packages": {
                        "node_modules/a": {
                            "resolved": NPM_OK["resolved"],
                            "integrity": "sha1-deadbeef1234",
                        }
                    }
                }
            ),
            "NuGet.Config": '<configuration><packageSources><add key="internal" value="https://internal.example.invalid/v3/index.json" /></packageSources></configuration>',
        },
        ("internal.example.invalid",),
        {("package-lock.json", "sha1-integrity", "")},
        id="allow-host-keeps-sha1",
    ),
    pytest.param(
        {
            "uv.lock": 'version = 1\n\n[[package]]\nname = "demo"\nsource = { registry = "https://pypi.org/simple" }\n',
            "package-lock.json": BOM
            + json.dumps(
                {"name": "app", "packages": {"node_modules/a": NPM_OK}}
            ).encode(),
            "Cargo.toml": '[package]\nname = "demo"\nhomepage = "https://docs.example.invalid/demo"\n',
            "yarn.lock": '  resolved "https://registry.yarnpkg.com/a/-/a-1.0.0.tgz"\n',
        },
        (),
        set(),
        id="clean-public-bom-and-homepage",
    ),
    pytest.param(
        {
            "uv.lock": "version = 1\n"
            '# git = "https://ignored.example.invalid/not-a-source"\n'
            f'[[package]]\nname = "private-https"\nsource = {{ git = "https://git.example.invalid/org/a?branch=main#{"a" * 40}" }}\n'
            f'[[package]]\nname = "private-ssh"\nsource = {{ git = "ssh://git@ssh.example.invalid:2222/org/b?rev=v1#{"b" * 40}" }}\n'
            f'[[package]]\nname = "public"\nsource = {{ git = "https://github.com/example/c#{"c" * 40}" }}\n'
            '[[package]]\nname = "workspace"\nsource = { editable = "." }\n'
        },
        (),
        {
            ("uv.lock", "non-public-registry", "private-https"),
            ("uv.lock", "non-public-registry", "ssh.example.invalid"),
        },
        id="uv-git-sources",
    ),
    pytest.param(
        {
            "uv.lock": f'version = 1\n[[package]]\nname = "p"\nsource = {{ git = "https://git.example.invalid/a#{"a" * 40}" }}\n'
            f'[[package]]\nname = "q"\nsource = {{ git = "ssh://git@ssh.example.invalid:2222/b#{"b" * 40}" }}\n'
        },
        ("GIT.example.invalid,ssh.example.invalid",),
        set(),
        id="allow-host-comma-list-case-insensitive",
    ),
    pytest.param(
        {
            "uv.lock": 'version = 1\n[[package]]\nname = "direct"\n'
            'source = { url = "https://artifacts.example.invalid/direct-1.tar.gz", subdirectory = "pkg" }\n'
            f'sdist = {{ hash = "sha256:{"a" * 64}" }}\n'
        },
        (),
        {("uv.lock", "non-public-registry", "artifacts.example.invalid")},
        id="uv-direct-sdist",
    ),
    pytest.param(
        {
            "uv.lock": "version = 1\n"
            + "".join(
                f'[[package]]\nname = "external-{kind}"\nsource = {{ {kind} = "{value}" }}\n'
                f'[[package]]\nname = "local-{kind}"\nsource = {{ {kind} = "packages/demo" }}\n'
                for kind, value in {
                    "path": "C:/packages/demo.whl",
                    "directory": "//share.example.invalid/packages/demo",
                    "editable": "/workspaces/demo",
                    "virtual": "C:drive-relative",
                }.items()
            )
        },
        (),
        {
            ("uv.lock", "non-public-registry", f"external-{k}")
            for k in ("path", "directory", "editable", "virtual")
        },
        id="uv-nonportable-local-sources",
    ),
    pytest.param(
        {
            "package-lock.json": json.dumps({"packages": {"a": {"resolved": EXT}}}),
            "composer.lock": json.dumps({"packages": [{"dist": {"url": EXT}}]}),
            "Cargo.lock": f'[[package]]\nname = "demo"\nsource = "registry+{EXT}"\n',
            "Cargo.toml": f'[dependencies]\ndemo = {{ git = "{EXT}" }}\n',
            "NuGet.Config": f'<configuration><packageSources><add value="{EXT}"/></packageSources></configuration>',
            "yarn.lock": f'  resolved "{EXT}"\n',
            "uv.lock": 'version = 1\n[[package]]\nname = "demo"\nsource = { registry = "HTTPS://PYPI.ORG/simple/" }\n',
            "pnpm-lock.yaml": "packages:\n  demo@1.0:\n    resolution:\n      tarball: HTTPS://REGISTRY.NPMJS.ORG/demo.tgz\n",
        },
        (),
        {
            (p, "non-public-registry", "")
            for p in (
                "package-lock.json",
                "composer.lock",
                "Cargo.lock",
                "Cargo.toml",
                "NuGet.Config",
                "yarn.lock",
            )
        },
        id="scheme-and-host-case-normalized",
    ),
    pytest.param(
        {
            "package-lock.json": json.dumps({"packages": {"a": {"resolved": EXT}}}),
            "Cargo.lock": f'[[package]]\nname = "demo"\nsource = "registry+{EXT}"\n',
        },
        ("mirror.example.invalid",),
        set(),
        id="allow-host-case-insensitive",
    ),
    pytest.param(
        {
            "package.json": json.dumps({"//": NOTE}),
            "package-lock.json": json.dumps({"packages": {"a": {"description": NOTE}}}),
            "composer.lock": json.dumps({"packages": [{"description": NOTE}]}),
            "packages.lock.json": json.dumps(
                {"dependencies": {"net10.0": {"Demo": {"resolved": "1.0"}}}}
            ),
            "Cargo.toml": f'[dependencies]\ngit = "{NOTE}"\n',
            "NuGet.Config": f'<configuration><config><add key="note" value="{NOTE}"/></config></configuration>',
        },
        (),
        set(),
        id="non-source-metadata-ignored",
    ),
    pytest.param(
        {
            "package.json": json.dumps(
                {"publishConfig": {"registry": PROXY_URL}, "description": PROXY_URL}
            )
        },
        (),
        {
            (
                "package.json",
                "non-public-registry",
                f"publishConfig.registry: {PROXY_URL}",
            ),
            (
                "package.json",
                "non-public-registry",
                "description: dependency.packagefeed.example.invalid",
            ),
        },
        id="metadata-feed",
    ),
    pytest.param(
        {
            "package.json": json.dumps(
                {"publishConfig": {"registry": PROXY_URL}, "description": PROXY_URL}
            )
        },
        ("proxy.example.invalid",),
        {
            (
                "package.json",
                "non-public-registry",
                "description: dependency.packagefeed.example.invalid",
            )
        },
        id="allowlisted-proxy-keeps-metadata-feed",
    ),
    pytest.param(
        {
            "pnpm-lock.yaml": f"lockfileVersion: '9.0'\npackages:\n  foo@1.0.0:\n    resolution:\n      tarball: https://{FEED}/foo-1.0.0.tgz\n"
        },
        (FEED,),
        set(),
        id="allow-host-feed-pattern",
    ),
    pytest.param(
        {
            "uv.lock": BOM
            + b'version = 1\n[[package]]\nname = "pkg"\nsource = { registry = "https://pypi.org/simple" }\n'
            b'sdist = { url = "https://mirror.example.invalid/pkg-1.0.tar.gz" }\n'
        },
        (),
        {("uv.lock", "non-public-registry", "mirror.example.invalid")},
        id="bom-uv-lock",
    ),
    pytest.param(
        {
            "uv.lock": 'version = 1\n[[package]]\nname = "bad"\nsource = { registry = "https://[invalid/simple" }\n',
            "package.json": json.dumps({"publishConfig": {"registry": BAD}}),
            "package-lock.json": json.dumps({"packages": {"a": {"resolved": BAD}}}),
            "composer.lock": json.dumps({"packages-dev": [{"source": {"url": BAD}}]}),
            "Cargo.lock": f'[[package]]\nname = "demo"\nsource = "registry+{BAD}"\n',
            "Cargo.toml": f'[target.example.dependencies]\ndemo = {{ git = "{BAD}" }}\n',
            "NuGet.Config": f'<configuration><packageSources><add key="custom" value="{BAD}"/></packageSources></configuration>',
            "pnpm-lock.yaml": f"packages:\n  demo@1.0:\n    resolution:\n      tarball: {BAD}\n",
        },
        (),
        {
            (p, "parse-error", "")
            for p in (
                "uv.lock",
                "package.json",
                "package-lock.json",
                "composer.lock",
                "Cargo.lock",
                "Cargo.toml",
                "NuGet.Config",
                "pnpm-lock.yaml",
            )
        },
        id="malformed-declared-sources",
    ),
]


def _findings(repo: Path, allow: tuple[str, ...]) -> tuple[int, list[dict]]:
    argv = ["harness", "scan-lockfiles", str(repo), "--json"]
    for host in allow:
        argv += ["--allow-host", host]
    rc, out, err = _cli(*argv)
    data = json.loads(out)
    assert data["ok"] is (rc == 0), err
    return rc, data["findings"]


@pytest.mark.parametrize(("files", "allow", "expected"), LOCK_CASES)
def test_scan_lockfiles_findings(
    tmp_path: Path,
    files: dict[str, str | bytes],
    allow: tuple[str, ...],
    expected: set[tuple[str, str, str]],
) -> None:
    _repo(tmp_path, files)
    rc, findings = _findings(tmp_path, allow)
    assert rc == (1 if expected else 0)
    assert len(findings) == len(expected), findings
    unmatched = set(expected)
    for item in findings:
        match = next(
            (
                e
                for e in unmatched
                if e[0] == item["path"]
                and e[1] == item["kind"]
                and e[2] in item["detail"]
            ),
            None,
        )
        assert match is not None, (item, unmatched)
        unmatched.discard(match)
    report = scan_repo_lockfiles(
        tmp_path, allow_hosts=tuple(h for a in allow for h in a.split(","))
    )
    assert [f.to_dict() for f in report.findings] == findings
    assert report.scanned_files == len(files)


def test_scan_lockfiles_reads_every_source_field_of_every_format(
    tmp_path: Path,
) -> None:
    hosts: dict[str, list[str]] = {}

    def url(path: str, label: str) -> str:
        host = f"{label}.example.invalid"
        hosts.setdefault(path, []).append(host)
        return f"https://{host}/archive"

    uv, pyproject, cargo, npm, composer, nuget = (
        "uv.lock",
        "pyproject.toml",
        "Cargo.toml",
        "package-lock.json",
        "composer.lock",
        "NuGet.Config",
    )
    files = {
        uv: "version = 1\n"
        + "".join(
            f'[[package]]\nname = "{k}"\nsource = {{ {k} = "{url(uv, k)}" }}\n'
            for k in ("registry", "git", "url")
        )
        + '[[package]]\nname = "artifacts"\nsource = { editable = "." }\n'
        f'sdist = {{ url = "{url(uv, "sdist")}" }}\nwheels = [{{ url = "{url(uv, "wheel")}" }}]\n',
        "poetry.lock": f'[[package]]\nname = "demo"\n[package.source]\nurl = "{url("poetry.lock", "source")}"\n',
        pyproject: f'[[tool.uv.index]]\nurl = "{url(pyproject, "uv-index")}"\n'
        f'[[tool.poetry.source]]\nurl = "{url(pyproject, "poetry-source")}"\n',
        "Cargo.lock": f'[[package]]\nname = "demo"\nsource = "sparse+{url("Cargo.lock", "source")}"\n',
        cargo: "".join(
            f'[{prefix}{section}]\ndemo = {{ git = "{url(cargo, f"{label}-{section}")}" }}\n'
            for prefix, label in (
                ("", "root"),
                ("workspace.", "workspace"),
                ("target.example.", "target"),
            )
            for section in ("dependencies", "dev-dependencies", "build-dependencies")
        )
        + f'[registries.custom]\nindex = "{url(cargo, "registry-index")}"\n'
        f'[patch."{url(cargo, "patch-key")}"]\ndemo = {{ registry = "{url(cargo, "patch-registry")}", index = "{url(cargo, "patch-index")}" }}\n',
        npm: json.dumps(
            {
                "packages": {"a": {"resolved": url(npm, "packages")}},
                "dependencies": {
                    "a": {
                        "resolved": url(npm, "legacy"),
                        "dependencies": {"b": {"resolved": url(npm, "nested")}},
                    }
                },
            }
        ),
        composer: json.dumps(
            {
                section: [
                    {
                        kind: {
                            "url": url(composer, f"{section}-{kind}"),
                            "mirrors": [
                                {
                                    "url": url(composer, f"{section}-{kind}-mirror"),
                                    "preferred": True,
                                }
                            ],
                        }
                        for kind in ("dist", "source")
                    }
                ]
                for section in ("packages", "packages-dev")
            }
        ),
        "package.json": json.dumps(
            {"publishConfig": {"registry": url("package.json", "packagefeed")}}
        ),
        "packages.lock.json": json.dumps(
            {
                "dependencies": {
                    "net10.0": {
                        "Demo": {"source": url("packages.lock.json", "packagefeed")}
                    }
                }
            }
        ),
        "pnpm-lock.yaml": f"packages:\n  demo@1.0:\n    resolution:\n      tarball: {url('pnpm-lock.yaml', 'tarball')}\n",
        nuget: "<configuration>"
        + "".join(
            f'<{s}><add key="custom" value="{url(nuget, s.lower())}"/></{s}>'
            for s in ("packageSources", "auditSources")
        )
        + "</configuration>",
        **{
            name: f"{url(name, 'source')}\n"
            for name in ("yarn.lock", "bun.lock", "requirements.txt")
        },
    }
    _repo(tmp_path, files)
    findings = scan_repo_lockfiles(tmp_path).findings
    missed = {
        (path, host)
        for path, names in hosts.items()
        for host in names
        if not any(
            f.path == path and f.kind == "non-public-registry" and host in f.detail
            for f in findings
        )
    }
    assert not missed
    malformed = {
        uv: f'version = 1\n[[package]]\nname = "demo"\nsource = {{ editable = "." }}\nsdist = {{ url = "{BAD_ART}" }}\nwheels = [{{ url = "{BAD_ART}" }}]\n',
        "poetry.lock": f'[[package]]\nname = "demo"\n[package.source]\nurl = "{BAD_ART}"\n',
        pyproject: f'[[tool.uv.index]]\nurl = "{BAD_ART}"\n[[tool.poetry.source]]\nurl = "{BAD_ART}"\n',
        **{
            name: f"{BAD_ART}\n"
            for name in ("yarn.lock", "bun.lock", "requirements.txt")
        },
    }
    bad = _repo(tmp_path / "malformed", malformed)
    rc, found = _findings(bad, ())
    assert rc == 1
    assert sorted(item["path"] for item in found) == sorted([*malformed, uv, pyproject])
    assert {item["kind"] for item in found} == {"parse-error"}
