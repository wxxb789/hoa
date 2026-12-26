"""Tests for .harness/checks/check_public_privacy.py."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

CHECKER = Path(__file__).resolve().parents[1] / "checks" / "check_public_privacy.py"
HARNESS_DIR = Path(__file__).resolve().parents[1]
for _p in (HARNESS_DIR / "checks", HARNESS_DIR / "lib", HARNESS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import check_public_privacy as cpp  # noqa: E402
from lib.result import CheckContext  # noqa: E402

NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
BS = chr(92)


def _git(cwd: Path, *args: str, data: bytes = b"") -> bytes:
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
    result = subprocess.run(["git", "-C", str(cwd), *args], input=data, check=True,
                            capture_output=True, env=env, creationflags=NO_WINDOW)
    return result.stdout.strip()


def _run(root: Path, *extra: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.pop("HOA_PRIVACY_DENYLIST_FILE", None)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(CHECKER), "--root", str(root), *extra],
        capture_output=True, text=True, encoding="utf-8", env=env, creationflags=NO_WINDOW,
    )


def test_detects_real_home_path_and_allows_synthetic(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "clean.md").write_text(
        f"Example: C:{BS}Users{BS}ExampleUser{BS}.gitconfig and <trial>/home/.pi/agent\n",
        encoding="utf-8",
    )
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "clean")
    res = _run(tmp_path)
    assert res.returncode == 0, res.stdout + res.stderr

    (tmp_path / "docs" / "leak.md").write_text(
        f"Leak: C:{BS}Users{BS}realperson{BS}.gitconfig\n", encoding="utf-8",
    )
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "leak")
    res = _run(tmp_path)
    assert res.returncode == 1
    assert "docs/leak.md:1: home-path" in res.stdout


def test_base_catches_intermediate_commit_leak(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / "README.md").write_text("ok\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "base")
    base_sha = subprocess.check_output(
        ["git", "-C", str(tmp_path), "rev-parse", "HEAD"], text=True, creationflags=NO_WINDOW,
    ).strip()

    token = "gh" + "p_" + "A" * 22
    (tmp_path / "secret.txt").write_text(token + "\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "oops")

    (tmp_path / "secret.txt").unlink()
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "remove oops")

    # Worktree scan alone is clean, but --base catches the intermediate blob.
    assert _run(tmp_path).returncode == 0
    res = _run(tmp_path, "--base", base_sha)
    assert res.returncode == 1
    assert "github-token" in res.stdout


def test_scans_untracked_non_ignored_files_and_skips_ignored(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("ok\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "init")

    token = "gh" + "p_" + "B" * 22
    (tmp_path / "ignored.txt").write_text(token + "\n", encoding="utf-8")
    assert _run(tmp_path).returncode == 0

    (tmp_path / "untracked_draft.md").write_text(token + "\n", encoding="utf-8")
    res = _run(tmp_path)
    assert res.returncode == 1
    assert "untracked_draft.md:1: github-token" in res.stdout


def test_base_scans_fixture_blob_reused_under_public_name(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    token = b"gh" + b"p_" + b"F" * 22
    (tmp_path / "test_fixture.py").write_bytes(token)
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "test fixture")
    base = _git(tmp_path, "rev-parse", "HEAD").decode("ascii")

    (tmp_path / "public.txt").write_bytes(token)
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "publish fixture content")
    (tmp_path / "public.txt").unlink()
    findings = cpp.scan_introduced_blobs(tmp_path, base)
    assert len(findings) == 1
    assert findings[0].startswith("public.txt@")
    assert findings[0].endswith(":1: github-token")


def test_native_fixture_scopes_preserve_live_paths_and_introduced_result_scan(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    token = "gh" + "p_" + "D" * 22
    for path in (
        "package/test/fixture.txt", "package/tests/fixture.txt", "docs/test_fixture.py",
        "docs/sample.test.tsx", "evals/tasks/scenario/fixture.txt", "test_fixture.py", "sample.test.ts",
    ):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"{token}\n{path}\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "fixture scopes")
    base = _git(tmp_path, "rev-parse", "HEAD").decode("ascii")
    result = tmp_path / "evals/results/run.md"
    result.parent.mkdir(parents=True)
    result.write_text(token + "\n", encoding="utf-8")
    _git(tmp_path, "add", "evals/results/run.md")
    _git(tmp_path, "commit", "-q", "-m", "historical result")
    assert _run(tmp_path).returncode == 0
    assert _run(tmp_path, "--base", base).returncode == 1

    for path in ("test/live.txt", "tests/live.txt", "package/contests/live.txt", "docs/test_.py",
                 "docs/sample.test.tsx.bak", "evals/results-extra/live.txt"):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(token + "\n", encoding="utf-8")
        try:
            assert _run(tmp_path).returncode == 1, path
        finally:
            target.unlink()


def test_introduced_nonportable_git_names_do_not_get_fixture_exemptions(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "base")

    base = _git(tmp_path, "rev-parse", "HEAD").decode("ascii")
    blob = _git(tmp_path, "hash-object", "-w", "--stdin", data=b"gh" + b"p_" + b"E" * 22)
    for parent, name in ((b"package", b"not\\portable.txt"), (b"C:", b"source.txt")):
        # Git objects can contain POSIX names that cannot be checked out on Windows.
        tests = _git(tmp_path, "mktree", "-z", data=b"100644 blob " + blob + b"\t" + name + b"\0")
        folder = _git(tmp_path, "mktree", "-z", data=b"040000 tree " + tests + b"\ttests\0")
        tree = _git(tmp_path, "mktree", "-z", data=b"040000 tree " + folder + b"\t" + parent + b"\0")
        commit = _git(tmp_path, "commit-tree", tree.decode("ascii"), "-p", base, "-m", "nonportable fixture")
        findings = cpp.scan_introduced_blobs(tmp_path, base, commit.decode("ascii"))
        assert len(findings) == 1, (parent, name, findings)


def test_merge_preserves_newline_path_in_introduced_blob_report(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    empty_tree = _git(tmp_path, "mktree", "-z").decode("ascii")
    base = _git(tmp_path, "commit-tree", empty_tree, "-m", "base").decode("ascii")
    side = _git(tmp_path, "commit-tree", empty_tree, "-p", base, "-m", "side").decode("ascii")
    token = b"gh" + b"p_" + b"G" * 22
    blob = _git(tmp_path, "hash-object", "-w", "--stdin", data=token)
    child = _git(tmp_path, "mktree", "-z", data=b"100644 blob " + blob + b"\tpublic.txt\0")
    tree = _git(
        tmp_path, "mktree", "-z", data=b"040000 tree " + child + b"\ttest_fixture.py\n\0"
    ).decode("ascii")
    merge = _git(tmp_path, "commit-tree", tree, "-p", base, "-p", side, "-m", "merge").decode("ascii")
    findings = cpp.scan_introduced_blobs(tmp_path, base, merge)
    assert findings == [f"'test_fixture.py\\n/public.txt@{blob[:8].decode('ascii')}':1: github-token"]


def test_local_denylist_env_and_default_file(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text(".harness/local-privacy-denylist.txt\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "note.md").write_text("uses SecretInternalRelay endpoint\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "init")

    # Without a denylist, custom relay slugs are not flagged.
    assert _run(tmp_path).returncode == 0

    # Default local denylist file (gitignored) catches it case-insensitively without echoing the term.
    harness_dir = tmp_path / ".harness"
    harness_dir.mkdir()
    (harness_dir / "local-privacy-denylist.txt").write_text(
        "# private relay names\nsecretinternalrelay\n", encoding="utf-8",
    )
    res = _run(tmp_path)
    assert res.returncode == 1
    assert "docs/note.md:1: local-denylist" in res.stdout
    assert "secretinternalrelay" not in res.stdout.lower()

    # Env var pointing to a missing file fails closed.
    missing = _run(tmp_path, env_extra={"HOA_PRIVACY_DENYLIST_FILE": str(tmp_path / "missing.txt")})
    assert missing.returncode == 1


def test_tracked_denylist_is_rejected(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / "README.md").write_text("clean\n", encoding="utf-8")
    harness_dir = tmp_path / ".harness"
    harness_dir.mkdir()
    denylist = harness_dir / "local-privacy-denylist.txt"
    denylist.write_text("private-relay-slug\n", encoding="utf-8")
    _git(tmp_path, "add", "-f", ".")
    _git(tmp_path, "commit", "-q", "-m", "accidentally commit denylist")

    res = _run(tmp_path)
    assert res.returncode == 1
    assert ".harness/local-privacy-denylist.txt:1: tracked-denylist" in res.stdout


def test_push_event_scans_introduced_blobs(tmp_path: Path, monkeypatch) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / "README.md").write_text("ok\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "base")
    before_sha = subprocess.check_output(
        ["git", "-C", str(tmp_path), "rev-parse", "HEAD"], text=True, creationflags=NO_WINDOW,
    ).strip()

    token = "gh" + "p_" + "C" * 22
    (tmp_path / "leak.txt").write_text(token + "\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "leak")

    (tmp_path / "leak.txt").unlink()
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "clean")
    after_sha = subprocess.check_output(
        ["git", "-C", str(tmp_path), "rev-parse", "HEAD"], text=True, creationflags=NO_WINDOW,
    ).strip()

    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("PUSH_BEFORE", before_sha)
    monkeypatch.setenv("PUSH_AFTER", after_sha)
    monkeypatch.delenv("HOA_PRIVACY_DENYLIST_FILE", raising=False)
    result = cpp.run(CheckContext(tmp_path))
    assert result.status == "FAIL"
    assert any("github-token" in line for line in result.lines)


def test_scans_utf8_utf16_and_utf32_bom_files_without_duplicates(tmp_path: Path) -> None:
    token = "gh" + "p_" + "D" * 22
    secret_line = f"{token}\n"
    # Direct _scan_bytes coverage: exact single hit for plain UTF-8, UTF-8 BOM,
    # UTF-16 LE/BE BOM, and UTF-32 LE/BE BOM payloads (no duplicate findings).
    cases = (
        ("plain.txt", secret_line.encode("utf-8")),
        ("utf8bom.txt", b"\xef\xbb\xbf" + secret_line.encode("utf-8")),
        ("utf16le.txt", b"\xff\xfe" + secret_line.encode("utf-16-le")),
        ("utf16be.txt", b"\xfe\xff" + secret_line.encode("utf-16-be")),
        ("utf32le.txt", b"\xff\xfe\x00\x00" + secret_line.encode("utf-32-le")),
        ("utf32be.txt", b"\x00\x00\xfe\xff" + secret_line.encode("utf-32-be")),
    )
    for name, payload in cases:
        hits = cpp._scan_bytes(name, payload)
        assert hits == [f"{name}:1: github-token"], (name, hits)

    # End-to-end CLI coverage on a repo containing UTF-8 BOM, UTF-16 & UTF-32 BOM files.
    _git(tmp_path, "init", "-q")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "utf8bom.txt").write_bytes(b"\xef\xbb\xbf" + secret_line.encode("utf-8"))
    (tmp_path / "docs" / "wide16.txt").write_bytes(secret_line.encode("utf-16"))
    (tmp_path / "docs" / "wide32.txt").write_bytes(secret_line.encode("utf-32"))
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "bom secrets")

    res = _run(tmp_path)
    assert res.returncode == 1
    assert res.stdout.count("docs/utf8bom.txt:1: github-token") == 1
    assert res.stdout.count("docs/wide16.txt:1: github-token") == 1
    assert res.stdout.count("docs/wide32.txt:1: github-token") == 1
