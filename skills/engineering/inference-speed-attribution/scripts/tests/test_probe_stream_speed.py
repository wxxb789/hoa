"""Unit tests for skills/engineering/inference-speed-attribution/scripts/probe_stream_speed.py."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "probe_stream_speed.py"


def _load():
    spec = importlib.util.spec_from_file_location("probe_stream_speed_mod", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_parse_sse_stream_tracks_reasoning_and_content_ttft_with_usage():
    mod = _load()
    times = iter([10.0, 10.5, 11.5, 12.5])

    def fake_clock() -> float:
        return next(times)

    chunks = [
        b'data: {"choices":[{"delta":{"reasoning_content":"step 1"}}]}\n',
        b'data: {"choices":[{"delta":{"content":"answer"}}]}\n',
        b'data: {"choices":[],"usage":{"prompt_tokens":1200,"completion_tokens":300,'
        b'"completion_tokens_details":{"reasoning_tokens":180}}}\n',
        b"data: [DONE]\n",
    ]
    row = mod.parse_sse_stream(chunks, tag="ctx2000", clock=fake_clock)
    assert row["tag"] == "ctx2000"
    assert row["prompt_tokens"] == 1200
    assert row["total_tokens"] == 300
    assert row["reasoning_tokens"] == 180
    assert row["ttft_any_ms"] == 500
    assert row["ttft_content_ms"] == 1500
    assert row["usage_source"] == "usage"
    # decode_s = 2.5 - 0.5 = 2.0s => total_tps=150, content_tps=60
    assert row["total_tps"] == 150
    assert row["content_tps"] == 60


def test_parse_sse_stream_falls_back_to_delta_counts_without_usage():
    mod = _load()
    times = iter([0.0, 0.2, 1.2])
    chunks = [
        b'data: {"choices":[{"delta":{"content":"hi"}}]}\n',
        b'data: {"choices":[{"delta":{"content":" there"}}]}\n',
        b"data: [DONE]\n",
    ]
    row = mod.parse_sse_stream(chunks, tag="ctx1", clock=lambda: next(times))
    assert row["usage_source"] == "deltas(approx)"
    assert row["total_tokens"] == 2
    assert row["reasoning_tokens"] == 0
    assert row["ttft_any_ms"] == 200
    assert row["ttft_content_ms"] == 200


def test_resolve_setting_precedence(tmp_path: Path, monkeypatch):
    mod = _load()
    cfg_dir = tmp_path / "hoa"
    cfg_dir.mkdir()
    cfg_file = cfg_dir / "skills.toml"
    cfg_file.write_text(
        '[inference-speed-attribution]\nurl = "https://cfg.example.com"\nmodel = "cfg-m"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("HOA_INFERENCE_PROBE_URL", "https://env.example.com")

    assert (
        mod.resolve_probe_setting(
            "https://cli.example.com", "HOA_INFERENCE_PROBE_URL", "url"
        )
        == "https://cli.example.com"
    )
    assert (
        mod.resolve_probe_setting(None, "HOA_INFERENCE_PROBE_URL", "url")
        == "https://env.example.com"
    )
    monkeypatch.delenv("HOA_INFERENCE_PROBE_URL", raising=False)
    assert (
        mod.resolve_probe_setting(None, "HOA_INFERENCE_PROBE_URL", "url")
        == "https://cfg.example.com"
    )
    assert (
        mod.resolve_probe_setting(
            None, "HOA_INFERENCE_PROBE_MISSING", "missing", "fallback"
        )
        == "fallback"
    )


def test_main_refuses_missing_key_env(monkeypatch, capsys):
    mod = _load()
    monkeypatch.delenv("NONEXISTENT_PROBE_KEY_ENV", raising=False)
    rc = mod.main(
        [
            "--url",
            "https://relay.example.com",
            "--key-env",
            "NONEXISTENT_PROBE_KEY_ENV",
            "--model",
            "m1",
        ]
    )
    assert rc == 2
    assert "NONEXISTENT_PROBE_KEY_ENV" in capsys.readouterr().err


def test_make_prompt_scales_with_target_tokens():
    mod = _load()
    small = mod.make_prompt(100, "task")
    large = mod.make_prompt(2000, "task")
    assert len(large) > len(small)
    assert large.endswith("\n\ntask")
    assert json.dumps({"ok": True})


def test_build_endpoint_url_avoids_doubling_chat_completions():
    mod = _load()
    assert (
        mod.build_endpoint_url("https://relay.example.com/v1/")
        == "https://relay.example.com/v1/chat/completions"
    )
    assert (
        mod.build_endpoint_url("https://relay.example.com/v1/chat/completions/")
        == "https://relay.example.com/v1/chat/completions"
    )


def test_resolve_probe_setting_supports_json_bom_and_fails_closed(
    tmp_path: Path, monkeypatch
):
    mod = _load()
    cfg_dir = tmp_path / "hoa"
    cfg_dir.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("HOA_INFERENCE_PROBE_URL", raising=False)

    json_cfg = cfg_dir / "skills.json"
    json_cfg.write_bytes(
        b"\xef\xbb\xbf"
        + json.dumps(
            {"inference-speed-attribution": {"url": "https://json.example.com"}}
        ).encode("utf-8")
    )
    assert (
        mod.resolve_probe_setting(None, "HOA_INFERENCE_PROBE_URL", "url")
        == "https://json.example.com"
    )

    # Conflicting stems fail closed
    (cfg_dir / "skills.toml").write_text(
        '[inference-speed-attribution]\nurl = "https://toml.example.com"\n',
        encoding="utf-8",
    )
    with pytest.raises(mod.ConfigError, match="conflicting config files"):
        mod.resolve_probe_setting(None, "HOA_INFERENCE_PROBE_URL", "url")

    # Malformed TOML fails closed naming the file
    json_cfg.unlink()
    (cfg_dir / "skills.toml").write_text("[broken\n", encoding="utf-8")
    with pytest.raises(mod.ConfigError, match="skills.toml"):
        mod.resolve_probe_setting(None, "HOA_INFERENCE_PROBE_URL", "url")

    # Non-mapping section fails closed
    (cfg_dir / "skills.toml").write_text(
        'inference-speed-attribution = "oops"\n', encoding="utf-8"
    )
    with pytest.raises(mod.ConfigError, match="must be a table/object"):
        mod.resolve_probe_setting(None, "HOA_INFERENCE_PROBE_URL", "url")


def test_yaml_config_handles_quoted_inline_comments_other_sections_and_fails_closed(
    tmp_path: Path, monkeypatch, capsys
):
    mod = _load()
    cfg_dir = tmp_path / "hoa"
    cfg_dir.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("HOA_INFERENCE_PROBE_URL", raising=False)
    monkeypatch.delenv("HOA_INFERENCE_PROBE_MODEL", raising=False)

    yaml_cfg = cfg_dir / "skills.yaml"
    yaml_cfg.write_text(
        "gdd:\n"
        "  goal_glob: goals/*.md\n"
        "inference-speed-attribution:\n"
        '  url: "https://api.example.com/v1" # endpoint\n'
        "  model: m-yaml\n",
        encoding="utf-8",
    )
    assert (
        mod.resolve_probe_setting(None, "HOA_INFERENCE_PROBE_URL", "url")
        == "https://api.example.com/v1"
    )
    assert (
        mod.resolve_probe_setting(None, "HOA_INFERENCE_PROBE_MODEL", "model")
        == "m-yaml"
    )

    # Malformed scalar section must fail closed with exit code 2
    yaml_cfg.write_text("inference-speed-attribution: scalar\n", encoding="utf-8")
    rc = mod.main(
        [
            "--url",
            "https://relay.example.com",
            "--key-env",
            "SOME_KEY",
            "--model",
            "m1",
        ]
    )
    assert rc == 2
    err = capsys.readouterr().err
    assert "config error:" in err and "skills.yaml" in err


def test_main_validates_empty_key_timeout_and_concurrency(
    tmp_path: Path, monkeypatch, capsys
):
    mod = _load()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("EMPTY_KEY", "   ")
    base = [
        "--url",
        "https://relay.example.com",
        "--key-env",
        "EMPTY_KEY",
        "--model",
        "m1",
    ]
    assert mod.main(base) == 2
    assert "not set or empty" in capsys.readouterr().err

    monkeypatch.setenv("EMPTY_KEY", "tok")
    assert mod.main([*base, "--timeout", "0"]) == 2
    assert "must be > 0" in capsys.readouterr().err

    monkeypatch.setenv("HOA_INFERENCE_PROBE_TIMEOUT", "abc")
    assert mod.main(base) == 2
    assert "positive integer" in capsys.readouterr().err
    monkeypatch.delenv("HOA_INFERENCE_PROBE_TIMEOUT", raising=False)

    assert mod.main([*base, "--concurrency", "0"]) == 2
    assert "--concurrency" in capsys.readouterr().err
