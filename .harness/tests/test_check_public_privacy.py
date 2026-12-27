"""Tests for .harness/checks/check_public_privacy.py.

Token-shaped, address-shaped, and feed-host samples are assembled at runtime so
this file carries no token-like or address-like literal.
"""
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


def ip4(a: int, b: int, c: int, d: int) -> str:
    """Assemble an IPv4 sample so this source carries no literal address."""
    return ".".join(str(part) for part in (a, b, c, d))


def ip6(*hextets: str) -> str:
    """Assemble an IPv6 sample; an empty hextet makes the `::` run."""
    return ":".join(hextets)


PRIVATE_KEY = "-----BEGIN RSA " + "PRIVATE KEY-----"
OPENSSH_KEY = "-----BEGIN OPENSSH " + "PRIVATE KEY-----"
ENCRYPTED_KEY = "-----BEGIN ENCRYPTED " + "PRIVATE KEY-----"
PGP_KEY = "-----BEGIN PGP " + "PRIVATE KEY BLOCK-----"
GITHUB_TOKEN = "gh" + "p_" + "A" * 20
GITHUB_PAT = "github" + "_pat_" + "A" * 20
SLACK_TOKEN = "xoxb" + "-" + "A" * 20
AWS_KEY = "AKIA" + "A1B2C3D4E5F6G7H8"
AWS_SESSION_KEY = "ASIA" + "A1B2C3D4E5F6G7H8"
OPENAI_PROJECT = "sk-" + "proj-" + "A" * 20
OPENAI_SERVICE = "sk-" + "svcacct-" + "A" * 20
OPENAI_LEGACY = "sk-" + "A" * 48
STRIPE_KEY = "sk_" + "live_" + "A" * 16
STRIPE_TEST_KEY = "sk_" + "test_" + "A" * 16
EMAIL_SAMPLE = "person@" + "acme-corp.com"
HOME_POSIX = "/home/" + "alice42"
HOME_WINDOWS = "C:" + BS + "Users" + BS + "bob"
FEED_URL = "https://" + "pkgs." + "dev" + ".azure.com/org/_packaging/npm"

CLEAN_SAMPLES = [
    "person@example.com",
    "person@" + "sub" + ".example.net",
    "person@host.test",
    "person@host.example",
    "person@host.invalid",
    "person@host.com1",
    "gh" + "p_" + "A" * 19,
    "gh" + "p_" + "A" * 20 + "-",
    "AKIA" + "A" * 15,
    "AKIA" + "A" * 17,
    "AKIA" + "A" * 16 + "z",
    "ASIA" + "A" * 15,
    "ASIA" + "A" * 17,
    "ASIA" + "A" * 16 + "z",
    "sk-" + "A" * 47,
    "sk-" + "svcacct-" + "A" * 19,
    "sk_" + "test_" + "A" * 15,
    "sk_" + "test_" + "A" * 16 + "-",
    "-----BEGIN PUBLIC " + "KEY-----",
    "/home/" + "<user>" + "/project",
    "/Users/" + "<name>",
    "/home/" + "~" + "/x",
    "C:" + BS + "Users" + BS + "Public" + BS + "x",
    "C:" + BS + "Users" + BS + "Default" + BS + "x",
    "C:" + BS + "Users" + BS + "Default User" + BS + "x",
    "C:" + BS + "Users" + BS + "All Users" + BS + "x",
    "C:" + BS + "Users" + BS + "~",
    "/srv/home/" + "alice",
    "/home//x",
    ip4(127, 0, 0, 1),
    ip4(169, 254, 10, 10),
    ip4(192, 0, 2, 1),
    ip4(198, 51, 100, 1),
    ip4(203, 0, 113, 1),
    ip6("fe80", "", "1"),
    ip6("", "", "1"),
    ip4(172, 15, 255, 255),
    ip4(172, 32, 0, 0),
    ip4(192, 169, 0, 1),
    ip4(11, 0, 0, 1),
    ip6("", "", "ffff", ip4(8, 8, 8, 8)),
    ip6("", "", "ffff", ip4(127, 0, 0, 1)),
    ip6("2001", "db8", "", "1"),
    "dev." + "azure.com/org/project/_git/repo",
]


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


def _scan(root: Path, files: dict[str, bytes]) -> list[str]:
    """Run the worktree scan over a fresh repository holding `files`."""
    _git(root, "init", "-q")
    for name, data in files.items():
        (root / name).write_bytes(data)
    return cpp.scan_worktree(CheckContext(root))


def _rules_by_line(root: Path, lines: list[str]) -> dict[int, list[str]]:
    """Scan one file holding `lines` and group the reported rules by line number."""
    hits: dict[int, list[str]] = {}
    for finding in _scan(root, {"sample.txt": "\n".join(lines).encode("utf-8")}):
        _path, lineno, rule = finding.split(":", 2)
        hits.setdefault(int(lineno), []).append(rule.strip())
    return hits


def test_each_signature_is_reported(tmp_path: Path) -> None:
    samples = [
        (PRIVATE_KEY, "private-key"),
        (OPENSSH_KEY, "private-key"),
        (ENCRYPTED_KEY, "private-key"),
        (PGP_KEY, "private-key"),
        (GITHUB_TOKEN, "github-token"),
        (GITHUB_PAT, "github-token"),
        (SLACK_TOKEN, "slack-token"),
        (AWS_KEY, "aws-access-key"),
        (AWS_SESSION_KEY, "aws-access-key"),
        (OPENAI_PROJECT, "openai-key"),
        (OPENAI_SERVICE, "openai-key"),
        (OPENAI_LEGACY, "openai-key"),
        (STRIPE_KEY, "stripe-key"),
        (STRIPE_TEST_KEY, "stripe-key"),
        (EMAIL_SAMPLE, "email"),
        (HOME_POSIX, "home-path"),
        (HOME_WINDOWS, "home-path"),
        (ip4(10, 0, 0, 0), "private-ip"),
        (ip4(10, 255, 255, 255), "private-ip"),
        (ip4(172, 16, 0, 0), "private-ip"),
        (ip4(172, 31, 255, 255), "private-ip"),
        (ip4(192, 168, 0, 0), "private-ip"),
        (ip4(192, 168, 255, 255), "private-ip"),
        (ip6("fc00", "", ""), "private-ip"),
        (ip6("fdff", "ffff", "ffff", "ffff", "ffff", "ffff", "ffff", "ffff"), "private-ip"),
        (ip6("", "", "ffff", ip4(10, 20, 30, 40)), "private-ip"),
        ("[" + ip6("fd00", "", "1") + "]:443", "private-ip"),
        (ip4(192, 168, 1, 1) + ":8080", "private-ip"),
        (FEED_URL, "corporate-feed"),
    ]
    hits = _rules_by_line(tmp_path, [sample for sample, _rule in samples])
    for lineno, (sample, expected) in enumerate(samples, start=1):
        assert expected in hits.get(lineno, []), (sample, expected, hits.get(lineno))


def test_false_positives_and_placeholders_pass(tmp_path: Path) -> None:
    assert _rules_by_line(tmp_path, CLEAN_SAMPLES) == {}


def test_exempt_candidate_does_not_hide_a_hit_on_the_same_line(tmp_path: Path) -> None:
    lines = [
        ("/home/<user> and " + HOME_POSIX, "home-path"),
        ("C:" + BS + "Users" + BS + "Public and " + HOME_WINDOWS, "home-path"),
        (ip4(10, 0, 0, 1) + " " + ip4(10, 0, 0, 2), "private-ip"),
    ]
    hits = _rules_by_line(tmp_path, [text for text, _rule in lines])
    for lineno, (text, expected) in enumerate(lines, start=1):
        assert expected in hits.get(lineno, []), (text, hits.get(lineno))


def test_malformed_addresses_are_not_reported(tmp_path: Path) -> None:
    malformed = [
        ip4(10, 0, 0, 1) + ".:8080",
        ip4(10, 0, 0, 1) + "..",
        ip6("fc00", "", "1", "", ""),
    ]
    assert _rules_by_line(tmp_path, malformed) == {}


def test_field_delimited_address_is_found(tmp_path: Path) -> None:
    assert _rules_by_line(tmp_path, ["src:" + ip4(10, 0, 0, 5)]) == {1: ["private-ip"]}


def test_email_whole_candidate_validation(tmp_path: Path) -> None:
    invalid_final_label = "person@" + "host.com.invalid9"
    unapproved_after_approved = "person@" + "example.com.evil.com"
    hits = _rules_by_line(tmp_path, [invalid_final_label, unapproved_after_approved])
    assert hits == {2: ["email"]}


def test_binary_and_invalid_utf8_bytes_still_scan(tmp_path: Path) -> None:
    token = GITHUB_TOKEN.encode("ascii")
    findings = _scan(tmp_path, {
        "ctrl.txt": b"\x00\x01" + token + b"\xff",
        "high.txt": b"\xff" + token + b"\xfe",
        # Odd-length UTF-16 payload: the malformed BOM falls back to a raw byte scan.
        "bad-bom.txt": b"\xff\xfe" + token + b"\x81",
        "clean-bad-bom.txt": b"\xff\xfe\x81",
        "clean-binary.txt": b"\x00\x01\x02\xfe\xff",
    })
    assert findings == [
        f"{name}:1: github-token" for name in ("bad-bom.txt", "ctrl.txt", "high.txt")
    ]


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
    secret_line = f"x {GITHUB_TOKEN}\n"
    # Exactly one hit per file: BOM payloads are decoded once, never also scanned raw.
    files = {
        "plain.txt": secret_line.encode("utf-8"),
        "utf8bom.txt": b"\xef\xbb\xbf" + secret_line.encode("utf-8"),
        "utf16le.txt": b"\xff\xfe" + secret_line.encode("utf-16-le"),
        "utf16be.txt": b"\xfe\xff" + secret_line.encode("utf-16-be"),
        "utf32le.txt": b"\xff\xfe\x00\x00" + secret_line.encode("utf-32-le"),
        "utf32be.txt": b"\x00\x00\xfe\xff" + secret_line.encode("utf-32-be"),
    }
    assert _scan(tmp_path, files) == [f"{name}:1: github-token" for name in sorted(files)]
