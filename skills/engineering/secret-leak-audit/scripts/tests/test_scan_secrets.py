"""Unit tests for skills/engineering/secret-leak-audit/scripts/scan_secrets.py."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scan_secrets.py"


def _load():
    spec = importlib.util.spec_from_file_location("scan_secrets_mod", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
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
