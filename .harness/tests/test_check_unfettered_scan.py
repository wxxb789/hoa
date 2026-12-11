"""Sensitive-scan and repo-integration CLI tests for check_unfettered.py.

Run: uv run pytest .harness/tests/test_check_unfettered_scan.py

Every repository here is synthetic and throwaway. Token-shaped and
address-shaped samples are assembled at runtime so this file carries no
token-like or address-like literal; the feed-host sample is assembled for the
same reason.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from _unfettered_fixtures import (  # noqa: E402
    AWS_KEY,
    AWS_SESSION_KEY,
    BS,
    CLEAN_SAMPLES,
    EMAIL_SAMPLE,
    ENCRYPTED_KEY,
    FEED_URL,
    GITHUB_PAT,
    GITHUB_TOKEN,
    HOME_POSIX,
    HOME_WINDOWS,
    NO_WINDOW,
    OPENAI_LEGACY,
    OPENAI_PROJECT,
    OPENAI_SERVICE,
    OPENSSH_KEY,
    PGP_KEY,
    PRIVATE_KEY,
    REPO,
    SLACK_TOKEN,
    STRIPE_KEY,
    STRIPE_TEST_KEY,
    assert_no_sample_leak,
    commit_all,
    init_repo,
    ip4,
    ip6,
    plumb_commit,
    run_checker,
    valid_skill,
    write,
)


def scan_repo(tmp_path: Path, assets: dict[str, str | bytes]) -> Path:
    root = init_repo(tmp_path)
    write(root, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
    for relative, content in assets.items():
        write(root, f"unfettered-skills/probe/{relative}", content)
    commit_all(root)
    return root


class TestSensitiveScan:
    def test_each_signature_is_reported(self, tmp_path):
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
        hits = "\n".join(sample for sample, _rule in samples) + "\n"
        root = scan_repo(tmp_path, {
            "assets/hits.txt": hits,
            "assets/wide16.txt": ("x " + GITHUB_TOKEN + "\n").encode("utf-16"),
            "assets/wide32.txt": ("x " + GITHUB_TOKEN + "\n").encode("utf-32"),
            "assets/binary.bin": b"\x00\x01" + GITHUB_TOKEN.encode() + b"\xff",
            "assets/invalid.bin": b"\xff" + GITHUB_TOKEN.encode() + b"\xfe",
        })
        expected = {
            f"unfettered-skills/probe/assets/hits.txt:{line}: {rule}"
            for line, (_sample, rule) in enumerate(samples, start=1)
        }
        expected |= {
            "unfettered-skills/probe/assets/wide16.txt:1: github-token",
            "unfettered-skills/probe/assets/wide32.txt:1: github-token",
            "unfettered-skills/probe/assets/binary.bin:1: github-token",
            "unfettered-skills/probe/assets/invalid.bin:1: github-token",
        }
        result = run_checker(root)
        assert result.returncode == 1
        assert set(result.stdout.splitlines()) == expected

    def test_false_positives_and_placeholders_pass(self, tmp_path):
        root = scan_repo(tmp_path, {
            "assets/clean.txt": "\n".join(CLEAN_SAMPLES) + "\n",
            "assets/malformed.bin": b"\xff\xfe\x81",
            "assets/clean.bin": b"\x00\x01\x02\xfe\xff",
        })
        result = run_checker(root)
        assert result.returncode == 0, result.stdout + result.stderr

    def test_exempt_candidate_does_not_hide_a_hit_on_the_same_line(self, tmp_path):
        root = scan_repo(tmp_path, {
            "assets/mixed.txt":
                "/home/<user> and " + HOME_POSIX + "\n"
                "C:" + BS + "Users" + BS + "Public and " + HOME_WINDOWS + "\n"
                + ip4(10, 0, 0, 1) + " " + ip4(10, 0, 0, 2) + "\n",
        })
        result = run_checker(root)
        assert result.returncode == 1
        assert set(result.stdout.splitlines()) == {
            "unfettered-skills/probe/assets/mixed.txt:1: home-path",
            "unfettered-skills/probe/assets/mixed.txt:2: home-path",
            "unfettered-skills/probe/assets/mixed.txt:3: private-ip",
        }

    def test_path_hit_is_reported_redacted(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
        write(root, "unfettered-skills/probe/" + EMAIL_SAMPLE + "+t1", "clean\n")
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 1
        assert result.stdout.splitlines() == [
            "unfettered-skills/<redacted>+t1:1: email",
        ]

    def test_home_path_in_a_tree_path_is_redacted(self, tmp_path):
        root = init_repo(tmp_path)
        plumb_commit(root, {
            "unfettered-skills/probe/SKILL.md": valid_skill("probe").encode(),
            "unfettered-skills/probe/" + HOME_WINDOWS + ".txt": b"clean\n",
        })
        result = run_checker(root)
        assert result.returncode == 1
        assert result.stdout.splitlines() == [
            "unfettered-skills/probe/<redacted>:1: home-path",
        ]

    def test_malformed_addresses_are_not_reported(self, tmp_path):
        malformed = [
            ip4(10, 0, 0, 1) + ".:8080",
            ip4(10, 0, 0, 1) + "..",
            ip6("fc00", "", "1", "", ""),
        ]
        root = scan_repo(tmp_path, {
            "assets/malformed.txt": "\n".join(malformed) + "\n",
        })
        result = run_checker(root)
        assert result.returncode == 0, result.stdout + result.stderr

    def test_field_delimited_address_is_found(self, tmp_path):
        root = scan_repo(tmp_path, {
            "assets/field.txt": "src:" + ip4(10, 0, 0, 5) + "\n",
        })
        result = run_checker(root)
        assert result.returncode == 1
        assert result.stdout.splitlines() == [
            "unfettered-skills/probe/assets/field.txt:1: private-ip",
        ]

    def test_email_whole_candidate_validation(self, tmp_path):
        invalid_final_label = "person@" + "host.com.invalid9"
        unapproved_after_approved = "person@" + "example.com.evil.com"
        root = scan_repo(tmp_path, {
            "assets/emails.txt":
                invalid_final_label + "\n" + unapproved_after_approved + "\n",
        })
        result = run_checker(root)
        assert result.returncode == 1
        assert result.stdout.splitlines() == [
            "unfettered-skills/probe/assets/emails.txt:2: email",
        ]

    def test_path_and_blob_hits_never_echo_the_filename(self, tmp_path):
        root = scan_repo(tmp_path, {
            "assets/" + EMAIL_SAMPLE + ".txt": "x " + GITHUB_TOKEN + "\n",
        })
        result = run_checker(root)
        assert result.returncode == 1
        output = result.stdout + result.stderr
        assert "email" in output and "github-token" in output
        assert_no_sample_leak(output, EMAIL_SAMPLE)
        assert_no_sample_leak(output, GITHUB_TOKEN)

    def test_unicode_prefix_path_hit_never_leaks_a_match_part(self, tmp_path):
        root = init_repo(tmp_path)
        plumb_commit(root, {
            "unfettered-skills/probe/SKILL.md": valid_skill("probe").encode(),
            "unfettered-skills/probe/\u65e5\u672c\u8a9e" + EMAIL_SAMPLE + ".txt":
                b"clean\n",
        })
        result = run_checker(root)
        assert result.returncode == 1
        output = result.stdout + result.stderr
        assert "email" in output
        assert_no_sample_leak(output, EMAIL_SAMPLE)

    def test_mixed_change_diagnostics_never_echo_matched_text(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "keep.txt", "keep\n")
        base = commit_all(root)
        write(root, "keep.txt", "edited\n")
        write(root, "unfettered-skills/" + EMAIL_SAMPLE + "/SKILL.md",
              valid_skill(EMAIL_SAMPLE) + "\n" + GITHUB_TOKEN + "\n")
        write(root, "outside/" + EMAIL_SAMPLE + ".txt", "o\n")
        commit_all(root)
        result = run_checker(root, "--base", base)
        assert result.returncode == 1
        output = result.stdout + result.stderr
        assert "landing-zone write mixed with other paths" in result.stdout
        assert_no_sample_leak(output, EMAIL_SAMPLE)
        assert_no_sample_leak(output, GITHUB_TOKEN)

    def test_shape_diagnostics_never_echo_a_frontmatter_value(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/probe/SKILL.md",
              "---\nname: " + EMAIL_SAMPLE + "\ndescription: ok.\n---\n\n# x\n")
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 1
        output = result.stdout + result.stderr
        assert "does not match its directory name" in result.stdout
        assert_no_sample_leak(output, EMAIL_SAMPLE)

    def test_collision_diagnostics_never_echo_a_candidate_name(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/" + EMAIL_SAMPLE + "/SKILL.md",
              valid_skill(EMAIL_SAMPLE))
        write(root, "skills/engineering/" + EMAIL_SAMPLE + "/SKILL.md",
              valid_skill(EMAIL_SAMPLE))
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 1
        output = result.stdout + result.stderr
        assert "name collides with curated" in result.stdout
        assert_no_sample_leak(output, EMAIL_SAMPLE)

    def test_diagnostics_never_echo_matched_text(self, tmp_path):
        samples = [PRIVATE_KEY, GITHUB_TOKEN, EMAIL_SAMPLE, HOME_POSIX, FEED_URL]
        root = scan_repo(tmp_path, {
            "assets/hits.txt": "\n".join(samples) + "\n",
            "assets/" + EMAIL_SAMPLE + ".txt": "clean\n",
        })
        result = run_checker(root)
        assert result.returncode == 1
        output = result.stdout + result.stderr
        for sample in samples:
            assert sample not in output
            assert_no_sample_leak(output, sample, min_len=5)


def test_pytest_root_collection_skips_landing_zone(tmp_path):
    shutil.copyfile(REPO / "pytest.ini", tmp_path / "pytest.ini")
    candidate = tmp_path / "unfettered-skills" / "test_candidate.py"
    candidate.parent.mkdir()
    candidate.write_text("def test_candidate():\n    assert True\n", encoding="utf-8")
    control = tmp_path / ".harness" / "tests" / "test_control.py"
    control.parent.mkdir(parents=True)
    control.write_text("def test_control():\n    assert True\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "."],
        cwd=tmp_path, capture_output=True, text=True, encoding="utf-8",
        errors="replace", creationflags=NO_WINDOW)
    assert result.returncode == 0, result.stderr
    assert "test_control" in result.stdout
    assert "test_candidate" not in result.stdout


def test_generated_install_commands_never_name_landing_zone():
    commands = []
    for name in ("index.md", "index.zh-CN.md"):
        for line in (REPO / name).read_text(encoding="utf-8").splitlines():
            if "npx skills add" in line:
                commands.append(line)
    assert commands
    for line in commands:
        assert "unfettered-skills" not in line
