"""Unit tests for `.harness/lib/privacy_scan.py` (migrated from test_check_unfettered_scan.py).

Run: uv run pytest .harness/tests/test_privacy_scan.py

Token-shaped and address-shaped samples are assembled at runtime so this file
carries no token-like or address-like literal; the feed-host sample is assembled
for the same reason.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

HARNESS_DIR = Path(__file__).resolve().parents[1]
for _p in (HARNESS_DIR / "lib", HARNESS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import privacy_scan as ps  # noqa: E402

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


def _rules(line: bytes) -> list[str]:
    return [rule for rule, _start, _end in ps.scan_line(line)]


class TestScanLine:
    def test_each_signature_is_reported(self) -> None:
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
            (ip6("fdff", "ffff", "ffff", "ffff", "ffff", "ffff", "ffff", "ffff"),
             "private-ip"),
            (ip6("", "", "ffff", ip4(10, 20, 30, 40)), "private-ip"),
            ("[" + ip6("fd00", "", "1") + "]:443", "private-ip"),
            (ip4(192, 168, 1, 1) + ":8080", "private-ip"),
            (FEED_URL, "corporate-feed"),
        ]
        for sample, expected_rule in samples:
            hits = _rules(sample.encode("utf-8"))
            assert expected_rule in hits, f"{sample!r} expected {expected_rule}, got {hits}"

    def test_false_positives_and_placeholders_pass(self) -> None:
        for sample in CLEAN_SAMPLES:
            hits = _rules(sample.encode("utf-8"))
            assert hits == [], f"false positive for {sample!r}: {hits}"

    def test_exempt_candidate_does_not_hide_a_hit_on_the_same_line(self) -> None:
        lines = [
            ("/home/<user> and " + HOME_POSIX, "home-path"),
            ("C:" + BS + "Users" + BS + "Public and " + HOME_WINDOWS, "home-path"),
            (ip4(10, 0, 0, 1) + " " + ip4(10, 0, 0, 2), "private-ip"),
        ]
        for text, expected in lines:
            hits = _rules(text.encode("utf-8"))
            assert expected in hits, f"{text!r} -> {hits}"

    def test_malformed_addresses_are_not_reported(self) -> None:
        malformed = [
            ip4(10, 0, 0, 1) + ".:8080",
            ip4(10, 0, 0, 1) + "..",
            ip6("fc00", "", "1", "", ""),
        ]
        for sample in malformed:
            assert _rules(sample.encode("utf-8")) == [], sample

    def test_field_delimited_address_is_found(self) -> None:
        assert _rules(("src:" + ip4(10, 0, 0, 5)).encode("utf-8")) == ["private-ip"]

    def test_email_whole_candidate_validation(self) -> None:
        invalid_final_label = "person@" + "host.com.invalid9"
        unapproved_after_approved = "person@" + "example.com.evil.com"
        assert _rules(invalid_final_label.encode("utf-8")) == []
        assert _rules(unapproved_after_approved.encode("utf-8")) == ["email"]

    def test_binary_and_invalid_utf8_bytes_still_scan(self) -> None:
        for payload in (
            b"\x00\x01" + GITHUB_TOKEN.encode("ascii") + b"\xff",
            b"\xff" + GITHUB_TOKEN.encode("ascii") + b"\xfe",
        ):
            assert _rules(payload) == ["github-token"]
        for clean in (b"\xff\xfe\x81", b"\x00\x01\x02\xfe\xff"):
            assert _rules(clean) == []


class TestBomDecoding:
    def test_utf16_and_utf32_boms_decode_and_scan(self) -> None:
        sample = "x " + GITHUB_TOKEN + "\n"
        for enc in ("utf-16", "utf-32", "utf-8-sig"):
            decoded = ps._bom_text(sample.encode(enc))
            assert decoded is not None, enc
            assert _rules(decoded.encode("utf-8")) == ["github-token"]

    def test_non_bom_or_malformed_bom_returns_none(self) -> None:
        assert ps._bom_text(b"plain ascii") is None
        assert ps._bom_text(b"\xff\xfe\x81") is None


class TestGitBlobBatching:
    def test_batch_read_blobs_and_error_handling(self, tmp_path: Path) -> None:
        root = tmp_path / "repo"
        root.mkdir()
        env = dict(
            os.environ,
            GIT_AUTHOR_NAME="t",
            GIT_AUTHOR_EMAIL="t@example.invalid",
            GIT_COMMITTER_NAME="t",
            GIT_COMMITTER_EMAIL="t@example.invalid",
        )
        subprocess.run(
            ["git", "-C", str(root), "init", "-q"],
            check=True, capture_output=True, env=env, creationflags=NO_WINDOW,
        )
        (root / "a.txt").write_bytes(b"hello\n")
        (root / "b.bin").write_bytes(b"\x00\x01" + GITHUB_TOKEN.encode("ascii") + b"\xff")
        subprocess.run(
            ["git", "-C", str(root), "add", "-A"],
            check=True, capture_output=True, env=env, creationflags=NO_WINDOW,
        )
        subprocess.run(
            ["git", "-C", str(root), "commit", "-q", "-m", "init"],
            check=True, capture_output=True, env=env, creationflags=NO_WINDOW,
        )
        oid_a = ps.git(root, "rev-parse", "HEAD:a.txt").stdout.decode("ascii").strip()
        oid_b = ps.git(root, "rev-parse", "HEAD:b.bin").stdout.decode("ascii").strip()
        blobs = ps._batch_read_blobs(root, [oid_a, oid_b, oid_a])
        assert blobs[oid_a] == b"hello\n"
        assert _rules(blobs[oid_b]) == ["github-token"]
        assert ps._batch_read_blobs(root, []) == {}

        with pytest.raises(ps.CheckError):
            ps._batch_read_blobs(root, ["0" * 40])
        with pytest.raises(ps.CheckError):
            ps.git(root, "rev-parse", "HEAD:does-not-exist")
