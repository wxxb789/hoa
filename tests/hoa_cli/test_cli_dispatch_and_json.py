import io
import json
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from hoa_cli.cli import main
from hoa_cli.history import commands as history
from hoa_cli.io import emit_json
from hoa_cli.rubrics import hillclimb_commands


def test_personal_json_errors_cover_usage_and_runtime(tmp_path, capsys):
    missing = tmp_path / "missing"
    for args, detail in (([], "--dest"), (["--dest", str(missing)], str(missing))):
        assert main(["personal", "check", *args, "--json"]) == 2
        out, err = capsys.readouterr()
        assert not err
        report = json.loads(out)
        assert report["ok"] is False
        assert detail in report["error"]


def test_non_personal_json_flag_keeps_usage_and_runtime_errors_on_stderr(
    tmp_path, capsys
):
    with pytest.raises(SystemExit) as exc:
        main(["deps", "list", "--json", "--manifest"])
    assert exc.value.code == 2
    out, err = capsys.readouterr()
    assert not out
    assert "usage: hoa deps list" in err
    assert "hoa deps list: error: argument --manifest: expected one argument" in err

    missing = tmp_path / "missing.yaml"
    assert main(["deps", "list", "--json", "--manifest", str(missing)]) == 2
    out, err = capsys.readouterr()
    assert not out
    assert err == f"hoa deps list: manifest not found: {missing}\n"


@pytest.mark.parametrize("mode", ["train", "holdout"])
def test_hillclimb_runtime_diagnostics_depend_on_evaluation_mode(
    monkeypatch, capsys, mode
):
    def fail(*_, **__):
        raise ValueError("dataset contains private-canary")

    monkeypatch.setattr(hillclimb_commands, "evaluate_dataset", fail)
    assert (
        main(
            [
                "hillclimb",
                "eval",
                "--mode",
                mode,
                "--rubric",
                "rubric.json",
                "--dataset",
                "data.jsonl",
            ]
        )
        == 2
    )
    out, err = capsys.readouterr()
    assert not out
    expected = (
        "invalid input or endpoint failure; no holdout diagnostics disclosed"
        if mode == "holdout"
        else "dataset contains private-canary"
    )
    assert err == f"hoa hillclimb eval: {expected}\n"


NOTE = "中文 — café"


@pytest.mark.parametrize("errors", ["strict", "replace"])
def test_emit_json_preserves_unicode_on_narrow_stdout(errors):
    with io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors=errors) as stdout:
        with redirect_stdout(stdout):
            emit_json({"note": NOTE})
        stdout.flush()
        assert json.loads(stdout.buffer.getvalue().decode(stdout.encoding)) == {
            "note": NOTE
        }


def test_decide_preserves_unicode_on_narrow_stdout(tmp_path):
    rubrics = tmp_path / "rubrics.json"
    rubrics.write_text(
        json.dumps(
            {
                "presets": {
                    "sample": {
                        "description": NOTE,
                        "questions": [
                            {
                                "name": "sample",
                                "type": "predicate",
                                "instructions": "Check this",
                            }
                        ],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    with io.TextIOWrapper(io.BytesIO(), encoding="cp1252") as stdout:
        with redirect_stdout(stdout):
            assert (
                main(["decide", "--list-presets", "--rubrics-file", str(rubrics)]) == 0
            )
        stdout.flush()
        report = json.loads(stdout.buffer.getvalue().decode(stdout.encoding))
    assert report["sample"]["description"] == NOTE


def test_history_preserves_unicode_on_narrow_stdout(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "extract_all", lambda *_, **__: {"note": NOTE})
    with io.TextIOWrapper(io.BytesIO(), encoding="cp1252") as stdout:
        with redirect_stdout(stdout):
            assert main(["history", "extract", "--out-dir", str(tmp_path)]) == 0
        stdout.flush()
        assert json.loads(stdout.buffer.getvalue().decode(stdout.encoding)) == {
            "note": NOTE
        }


def test_mirror_preserves_unicode_on_narrow_stdout(tmp_path):
    omp = tmp_path / "omp"
    omp.mkdir()
    (omp / "session.jsonl").write_text(
        '{"type":"session","id":"example-session"}\n'
        '{"type":"message","message":{"role":"assistant","usage":{"input":10,"output":2}}}\n',
        encoding="utf-8",
    )
    manifest = tmp_path / "mirror-fixture.json"
    manifest.write_text(
        json.dumps({"name": NOTE, "data_origin": "synthetic"}), encoding="utf-8"
    )
    rates = (
        Path(__file__).resolve().parents[1]
        / "fixtures/mirror/canonical-synthetic/rates.json"
    )
    with io.TextIOWrapper(io.BytesIO(), encoding="cp1252") as stdout:
        with redirect_stdout(stdout):
            assert (
                main(
                    [
                        "mirror",
                        "analyze",
                        "--logs-root",
                        str(tmp_path),
                        "--manifest",
                        str(manifest),
                        "--rates-file",
                        str(rates),
                    ]
                )
                == 0
            )
        stdout.flush()
        report = json.loads(stdout.buffer.getvalue().decode(stdout.encoding))
    assert report["cohort"]["name"] == NOTE


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_emit_json_rejects_non_finite_numbers_without_writing(value, capsys):
    with pytest.raises(ValueError, match="Out of range float values"):
        emit_json({"note": value})
    assert not capsys.readouterr().out
