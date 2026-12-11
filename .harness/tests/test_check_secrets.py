"""Regression tests for worktree staging and the gitleaks secret scan."""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

HARNESS_DIR = Path(os.path.realpath(__file__)).parents[1]
REPO_ROOT = HARNESS_DIR.parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

from checks import check_secrets  # noqa: E402
from lib import install_gitleaks, worktree  # noqa: E402
from lib.proc import resolve_executable  # noqa: E402
from lib.result import CheckContext  # noqa: E402


def _git(root: Path, *args: str) -> None:
    subprocess.check_call(
        ["git", "-C", str(root), *args],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )


def _init_repo(root: Path) -> None:
    _git(root, "init", "--quiet", "--template=")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    (root / ".gitleaks.toml").write_text(
        (REPO_ROOT / ".gitleaks.toml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (root / "README.md").write_text("# Synthetic repo\n", encoding="utf-8")
    _git(root, "add", ".gitleaks.toml", "README.md")


def _synthetic_aws_secret() -> str:
    # Assemble dynamically so the test file itself never carries a literal key.
    return "AKIA" + "Z9X8C7V6B5N4M3L2"


def _synthetic_github_pat() -> str:
    return "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


class CheckSecretsRegressionTests(unittest.TestCase):
    def test_missing_gitleaks_config_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hoa-sec-nocfg-") as tmp:
            root = Path(tmp)
            _git(root, "init", "--quiet", "--template=")
            (root / "a.txt").write_text("hello\n", encoding="utf-8")
            _git(root, "add", "a.txt")
            res = check_secrets.run(CheckContext(root, ci=False))
        self.assertEqual(res.status, "FAIL")
        self.assertTrue(res.setup_error)
        self.assertIn("missing committed gitleaks config", res.detail)

    def test_stage_fails_closed_when_zero_files_staged(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hoa-sec-empty-") as tmp:
            root = Path(tmp) / "repo"
            dest = Path(tmp) / "stage"
            root.mkdir()
            _git(root, "init", "--quiet", "--template=")
            count, err = worktree.stage(root, dest)
        self.assertEqual(count, 0)
        self.assertIsNotNone(err)
        self.assertIn("0 files", err)

    def test_stage_rejects_symlink_escaping_repo_root(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hoa-sec-symlink-") as tmp:
            base = Path(tmp)
            outside = base / "outside.txt"
            outside.write_text("outside secret\n", encoding="utf-8")
            root = base / "repo"
            dest = base / "stage"
            root.mkdir()
            _init_repo(root)
            escape = root / "escape.txt"
            try:
                os.symlink(outside, escape)
            except OSError:
                # Fallback when Windows lacks SeCreateSymbolicLinkPrivilege:
                # simulate os.path.realpath resolving a staged file outside root.
                escape.write_text("placeholder\n", encoding="utf-8")
                _git(root, "add", "escape.txt")
                real_realpath = os.path.realpath

                def fake_realpath(path: object) -> str:
                    if Path(os.fspath(path)).name == "escape.txt":
                        return real_realpath(outside)
                    return real_realpath(path)

                with mock.patch.object(worktree.os.path, "realpath", side_effect=fake_realpath):
                    count, err = worktree.stage(root, dest)
            else:
                _git(root, "add", "escape.txt")
                count, err = worktree.stage(root, dest)
        self.assertEqual(count, 0)
        self.assertIsNotNone(err)
        self.assertIn("escaping repository root", err)

    def test_gitleaks_synthetic_secret_fails_and_redacts(self) -> None:
        if resolve_executable("gitleaks") is None:
            self.skipTest("gitleaks binary not installed on host")
        secret = _synthetic_github_pat()
        with tempfile.TemporaryDirectory(prefix="hoa-sec-leak-") as tmp:
            root = Path(tmp)
            _init_repo(root)
            # Untracked non-ignored file outside tests/ must be staged and caught.
            (root / "leaked.txt").write_text(f"token = {secret}\n", encoding="utf-8")
            res = check_secrets.run(CheckContext(root, ci=True))
        self.assertEqual(res.status, "FAIL")
        self.assertFalse(res.setup_error)
        self.assertIn("potential secret", res.detail)
        joined = "\n".join(res.lines)
        self.assertIn("leaked.txt", joined)
        self.assertNotIn(secret, joined, "raw secret must never leak into diagnostics")
        self.assertNotIn(secret, res.detail)

    def test_gitleaks_gitignored_secret_passes(self) -> None:
        if resolve_executable("gitleaks") is None:
            self.skipTest("gitleaks binary not installed on host")
        secret = _synthetic_aws_secret()
        with tempfile.TemporaryDirectory(prefix="hoa-sec-ignore-") as tmp:
            root = Path(tmp)
            _init_repo(root)
            (root / ".gitignore").write_text("local_secret.env\n", encoding="utf-8")
            _git(root, "add", ".gitignore")
            (root / "local_secret.env").write_text(
                f"AWS_ACCESS_KEY_ID={secret}\n", encoding="utf-8"
            )
            res = check_secrets.run(CheckContext(root, ci=True))
        self.assertEqual(res.status, "PASS", f"{res.detail}: {res.lines}")

    def test_install_gitleaks_verifies_sha256_and_extracts_zip_and_targz(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hoa-gl-inst-") as tmp:
            root = Path(tmp)
            payload = b"fake-gitleaks-binary"

            # Zip archive (Windows path)
            zpath = root / "gitleaks_test_windows_x64.zip"
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("gitleaks.exe", payload)
            good_zip_sha = install_gitleaks.sha256_file(zpath)
            out_zip = install_gitleaks.install_from_archive(
                zpath, good_zip_sha, root / "win-bin", binary_name="gitleaks.exe"
            )
            self.assertEqual(out_zip.read_bytes(), payload)
            with self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
                install_gitleaks.install_from_archive(
                    zpath, "0" * 64, root / "win-bad", binary_name="gitleaks.exe"
                )

            # tar.gz archive (Linux/macOS path)
            tpath = root / "gitleaks_test_linux_x64.tar.gz"
            with tarfile.open(tpath, "w:gz") as tf:
                info = tarfile.TarInfo(name="gitleaks")
                info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload))
            good_tar_sha = install_gitleaks.sha256_file(tpath)
            out_tar = install_gitleaks.install_from_archive(
                tpath, good_tar_sha, root / "lin-bin", binary_name="gitleaks"
            )
            self.assertEqual(out_tar.read_bytes(), payload)


if __name__ == "__main__":
    unittest.main()
