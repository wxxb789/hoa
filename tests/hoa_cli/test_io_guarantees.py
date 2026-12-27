"""Contracts for strict JSON reads and the output-alias guard in ``hoa_cli.io``."""

from pathlib import Path

import pytest

from hoa_cli.io import (
    loads_quoted_strict_json,
    loads_strict_json,
    read_strict_json,
    read_strict_jsonl,
    reject_output_aliases,
)

_LOADERS = [loads_strict_json, loads_quoted_strict_json]


@pytest.mark.parametrize("load", _LOADERS)
@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ('{"value": NaN}', "NaN"),
        ('{"value": Infinity}', "Infinity"),
        ('{"value": -Infinity}', "-Infinity"),
        ('{"value": 1e999}', "1e999"),
        ('{"value": -1e999}', "-1e999"),
        ('{"key": 1, "key": 2}', "key"),
    ],
)
def test_strict_json_rejects_non_finite_numbers_and_duplicate_keys(load, text, reason):
    with pytest.raises(ValueError, match=reason):
        load(text)


@pytest.mark.parametrize("load", _LOADERS)
def test_strict_json_keeps_finite_numbers(load):
    assert load('{"small": 1e-300, "large": 1e308, "whole": 10}') == {
        "small": 1e-300,
        "large": 1e308,
        "whole": 10,
    }


def test_strict_json_file_errors_name_the_path(tmp_path):
    path = tmp_path / "doc.json"
    path.write_text('{\n  "value": 1e999\n}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="1e999") as caught:
        read_strict_json(path)
    assert str(caught.value).startswith(f"{path}: ")

    path.write_text('{\n  "value": \n}\n', encoding="utf-8")
    with pytest.raises(ValueError) as caught:
        read_strict_json(path)
    assert str(caught.value).startswith(f"{path}:3: ")


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ('{"value": NaN}', "NaN"),
        ('{"value": 1e999}', "1e999"),
        ('{"key": 1, "key": 2}', "key"),
        ("{not json", "invalid JSON"),
        ("[1]", "expected a JSON object"),
    ],
)
def test_strict_jsonl_errors_name_the_path_and_line(tmp_path, line, reason):
    path = tmp_path / "rows.jsonl"
    path.write_text('{"ok": 1}\n\n' + line + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match=reason) as caught:
        read_strict_jsonl(path)
    assert str(caught.value).startswith(f"{path}:3: ")


def _hard_link(link: Path, target: Path) -> None:
    try:
        link.hardlink_to(target)
    except OSError as exc:
        pytest.skip(f"hard links unavailable: {exc}")


def test_alias_guard_rejects_a_hard_linked_input(tmp_path):
    source = tmp_path / "input.jsonl"
    source.write_text("{}\n", encoding="utf-8")
    output = tmp_path / "output.jsonl"
    _hard_link(output, source)
    with pytest.raises(ValueError, match="--output must not overwrite --input"):
        reject_output_aliases([("--output", output)], [("--input", source)])


def test_alias_guard_rejects_two_outputs_naming_one_file(tmp_path):
    first = tmp_path / "first.jsonl"
    with pytest.raises(ValueError, match="--second aliases --first"):
        reject_output_aliases([("--first", first), ("--second", first)])
    first.touch()
    second = tmp_path / "second.jsonl"
    _hard_link(second, first)
    with pytest.raises(ValueError, match="--second aliases --first"):
        reject_output_aliases([("--first", first), ("--second", second)])


def test_alias_guard_allows_declared_in_place_rewrites_and_distinct_files(tmp_path):
    spans = tmp_path / "spans.jsonl"
    spans.touch()
    outcomes = tmp_path / "outcomes.jsonl"
    outcomes.touch()
    inputs = [("--spans", spans), ("--outcomes", outcomes), ("--skeletons", None)]
    reject_output_aliases(
        [("--out", spans), ("--skeletons-out", None)],
        inputs,
        in_place=[("--spans", "--out")],
    )
    reject_output_aliases([("--out", tmp_path / "new.jsonl")], inputs)
    with pytest.raises(ValueError, match="--out must not overwrite --outcomes"):
        reject_output_aliases(
            [("--out", outcomes)], inputs, in_place=[("--spans", "--out")]
        )
