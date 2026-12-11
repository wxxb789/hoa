"""Cross-platform pinned gitleaks installer for CI (stdlib-only, SHA-256 verified).

Downloads the pinned gitleaks release archive for the current OS/arch, verifies
its SHA-256 digest before extracting, installs the binary into `--dest` (using
`tarfile` for `.tar.gz` and `zipfile` for `.zip`, never shelling out to `unzip`
or `.sh`), and appends `--dest` to `GITHUB_PATH` when set.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import stat
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

GITLEAKS_VERSION = "8.30.1"

# (system_key, arch_key) -> (asset_filename, expected_sha256)
PINNED_ASSETS: dict[tuple[str, str], tuple[str, str]] = {
    (
        "linux",
        "x64",
    ): (
        f"gitleaks_{GITLEAKS_VERSION}_linux_x64.tar.gz",
        "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb",
    ),
    (
        "linux",
        "arm64",
    ): (
        f"gitleaks_{GITLEAKS_VERSION}_linux_arm64.tar.gz",
        "e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080",
    ),
    (
        "windows",
        "x64",
    ): (
        f"gitleaks_{GITLEAKS_VERSION}_windows_x64.zip",
        "d29144deff3a68aa93ced33dddf84b7fdc26070add4aa0f4513094c8332afc4e",
    ),
    (
        "windows",
        "arm64",
    ): (
        f"gitleaks_{GITLEAKS_VERSION}_windows_arm64.zip",
        "b95f5e4f5c425cedca7ee203d9afd29597e692c4924a12ed42f970537c72cc0f",
    ),
    (
        "darwin",
        "x64",
    ): (
        f"gitleaks_{GITLEAKS_VERSION}_darwin_x64.tar.gz",
        "dfe101a4db2255fc85120ac7f3d25e4342c3c20cf749f2c20a18081af1952709",
    ),
    (
        "darwin",
        "arm64",
    ): (
        f"gitleaks_{GITLEAKS_VERSION}_darwin_arm64.tar.gz",
        "b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5",
    ),
}


def platform_key(
    system: str | None = None, machine: str | None = None
) -> tuple[str, str]:
    raw_sys = (platform.system() if system is None else system).lower()
    if raw_sys.startswith("linux"):
        sys_key = "linux"
    elif raw_sys.startswith("darwin"):
        sys_key = "darwin"
    elif raw_sys.startswith("win"):
        sys_key = "windows"
    else:
        raise ValueError(f"unsupported OS for gitleaks installer: {raw_sys!r}")

    raw_arch = (platform.machine() if machine is None else machine).lower()
    if raw_arch in {"x86_64", "amd64", "x64"}:
        arch_key = "x64"
    elif raw_arch in {"arm64", "aarch64"}:
        arch_key = "arm64"
    else:
        raise ValueError(
            f"unsupported architecture for gitleaks installer: {raw_arch!r}"
        )
    return sys_key, arch_key


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def extract_binary(archive: Path, dest_dir: Path, *, binary_name: str) -> Path:
    """Extract only the named gitleaks executable from a `.tar.gz` or `.zip` archive."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / binary_name
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            member = next(
                (
                    info
                    for info in zf.infolist()
                    if not info.is_dir() and Path(info.filename).name == binary_name
                ),
                None,
            )
            if member is None:
                raise RuntimeError(f"{binary_name} not found inside {archive.name}")
            with zf.open(member) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)
    elif archive.name.endswith(".tar.gz"):
        with tarfile.open(archive, "r:gz") as tf:
            member = next(
                (
                    info
                    for info in tf.getmembers()
                    if info.isfile() and Path(info.name).name == binary_name
                ),
                None,
            )
            if member is None:
                raise RuntimeError(f"{binary_name} not found inside {archive.name}")
            extracted = tf.extractfile(member)
            if extracted is None:
                raise RuntimeError(f"unable to read {binary_name} from {archive.name}")
            with extracted, target.open("wb") as dst:
                shutil.copyfileobj(extracted, dst)
    else:
        raise ValueError(f"unsupported archive format: {archive.name}")

    if os.name != "nt":
        mode = target.stat().st_mode
        target.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return target


def install_from_archive(
    archive: Path, expected_sha256: str, dest_dir: Path, *, binary_name: str
) -> Path:
    actual = sha256_file(archive)
    if actual.lower() != expected_sha256.lower():
        raise RuntimeError(
            f"SHA-256 mismatch for {archive.name}: expected {expected_sha256}, got {actual}"
        )
    return extract_binary(archive, dest_dir, binary_name=binary_name)


def default_dest_dir() -> Path:
    runner_temp = os.environ.get("RUNNER_TEMP", "").strip()
    if runner_temp:
        return Path(runner_temp) / "gitleaks-bin"
    return Path(tempfile.gettempdir()) / "hoa-gitleaks-bin"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dest",
        type=Path,
        default=default_dest_dir(),
        help="Directory to install the verified gitleaks executable into.",
    )
    args = parser.parse_args(argv)

    sys_key, arch_key = platform_key()
    asset, expected_sha256 = PINNED_ASSETS[(sys_key, arch_key)]
    binary_name = "gitleaks.exe" if sys_key == "windows" else "gitleaks"
    url = (
        f"https://github.com/gitleaks/gitleaks/releases/download/"
        f"v{GITLEAKS_VERSION}/{asset}"
    )

    with tempfile.TemporaryDirectory(prefix="hoa-gitleaks-dl-") as tmpdir:
        archive = Path(tmpdir) / asset
        urllib.request.urlretrieve(url, archive)
        installed = install_from_archive(
            archive, expected_sha256, args.dest, binary_name=binary_name
        )

    github_path = os.environ.get("GITHUB_PATH", "").strip()
    if github_path:
        with Path(github_path).open("a", encoding="utf-8") as handle:
            handle.write(f"{installed.parent}\n")

    print(f"installed gitleaks v{GITLEAKS_VERSION} -> {installed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
