"""Unit tests for skills/verification/secret-leak-audit/scripts/scan_secrets.py."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scan_secrets.py"


def _load():
    spec = importlib.util.spec_from_file_location("scan_secrets_mod", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_scan_text_masks_hits_and_ignores_word_internal_sk():
    mod = _load()
    # Build synthetic tokens at runtime so the test file holds no secret literal.
    fake_sk = "sk-" + ("A1b2C3d4E5" * 4)
    fake_gh = "ghp_" + ("Z9y8X7w6V5" * 3)
    text = (
        "task-orders risk-managed Novorossiysk-port-terminal-schedule-1234567890\n"
        f"Authorization: Bearer {fake_sk}\n"
        f"token={fake_gh}\n"
    )
    hits = mod.scan_text("sample.log", text)
    labels = [h.label for h in hits]
    assert labels == ["sk_key", "github"]
    for hit in hits:
        assert fake_sk not in hit.masked
        assert fake_gh not in hit.masked
        assert hit.masked.endswith(
            f"(len{len(fake_sk) if hit.label == 'sk_key' else len(fake_gh)})"
        )


def test_scan_tree_skips_binary_and_git_and_emits_json(tmp_path: Path, capsys):
    mod = _load()
    fake_aws = "AKIA" + ("12345678" * 2)
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text(f"key={fake_aws}\n", encoding="utf-8")
    (tmp_path / "binary.dat").write_bytes(b"\x00\x01\x02" + fake_aws.encode("ascii"))
    (tmp_path / "leak.txt").write_text(f"aws={fake_aws}\n", encoding="utf-8")

    rc = mod.main(["--json", str(tmp_path)])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert len(payload) == 1
    assert payload[0]["label"] == "aws"
    assert payload[0]["path"].endswith("leak.txt")
    assert fake_aws not in json.dumps(payload)


def test_scan_tree_returns_zero_when_clean(tmp_path: Path):
    mod = _load()
    (tmp_path / "clean.txt").write_text(
        "just normal documentation text\n", encoding="utf-8"
    )
    assert mod.main([str(tmp_path)]) == 0


def test_scan_tree_fails_closed_on_missing_path(tmp_path: Path, capsys):
    mod = _load()
    missing = tmp_path / "does-not-exist"
    rc = mod.main([str(missing)])
    assert rc == 2
    assert "path not accessible" in capsys.readouterr().err


def test_scan_single_file_detects_secret(tmp_path: Path, capsys):
    mod = _load()
    fake_sk = "sk-" + ("A1b2C3d4E5" * 4)
    leak = tmp_path / "leak.txt"
    leak.write_text(f"KEY={fake_sk}\n", encoding="utf-8")
    rc = mod.main(["--json", str(leak)])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert len(payload) == 1
    assert payload[0]["label"] == "sk_key"
    assert fake_sk not in json.dumps(payload)


def test_scan_patterns_cover_stripe_github_underscore_pgp_and_short_mask():
    mod = _load()
    fake_stripe = "sk_live_" + ("A1b2C3d4" * 3)
    fake_gh = "ghp_" + ("Ab12_" * 6)
    fake_pgp = "-----BEGIN PGP " + "PRIVATE KEY BLOCK-----"
    text = f"a={fake_stripe}\nb={fake_gh}\n{fake_pgp}\n"
    hits = mod.scan_text("patterns.txt", text)
    assert [h.label for h in hits] == ["stripe", "github", "pem"]
    assert mod.mask_token("abcd") == "a...(len4)"
    assert mod.mask_token("ab") == "...(len2)"


def test_scan_utf8_bom_and_utf16_bom_files(tmp_path: Path):
    mod = _load()
    fake_aws = "AKIA" + ("12345678" * 2)
    utf8_bom = tmp_path / "bom8.txt"
    utf8_bom.write_bytes(b"\xef\xbb\xbf" + f"key={fake_aws}\n".encode("utf-8"))
    utf16_bom = tmp_path / "bom16.txt"
    utf16_bom.write_bytes(f"key={fake_aws}\n".encode("utf-16"))

    hits8 = mod.scan_tree(utf8_bom)
    assert len(hits8) == 1 and hits8[0].pre_context == "key="
    hits16 = mod.scan_tree(utf16_bom)
    assert len(hits16) == 1 and hits16[0].label == "aws"


def test_scan_refuses_symlink_root_and_skips_symlink_entries(tmp_path: Path, capsys):
    mod = _load()
    fake_aws = "AKIA" + ("87654321" * 2)
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "secret.txt"
    outside_file.write_text(f"aws={fake_aws}\n", encoding="utf-8")

    tree = tmp_path / "tree"
    tree.mkdir()
    link_file = tree / "linked.txt"
    link_dir = tree / "linked_dir"
    link_root = tmp_path / "link_root"
    try:
        os.symlink(outside_file, link_file)
        os.symlink(outside, link_dir, target_is_directory=True)
        os.symlink(outside, link_root, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks require elevated privileges on this Windows host")

    assert mod.main([str(tree)]) == 0
    rc = mod.main([str(link_root)])
    assert rc == 2
    assert "refusing to scan symlink root" in capsys.readouterr().err
