"""CLI entrypoint parity for Reflex."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from hoa_cli.cli import build_parser, main as cli_main
from hoa_cli.reflex.commands import register


def test_module_entrypoint_and_host_registration_use_same_contract(capsys):
    parser = argparse.ArgumentParser(prog="hoa")
    register(parser.add_subparsers(dest="group", required=True))
    args = parser.parse_args(
        ["reflex", "retrieve", "--query", "Plan a wedding banquet"]
    )
    assert args.func(args) == 0
    hosted = json.loads(capsys.readouterr().out)

    source = Path(__file__).resolve().parents[2] / "src"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "hoa_cli.reflex",
            "retrieve",
            "--query",
            "Plan a wedding banquet",
        ],
        env=os.environ | {"PYTHONPATH": str(source)},
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    assert json.loads(result.stdout) == hosted
    assert hosted["status"] == "abstain"


def test_hoa_root_cli_exposes_reflex_subcommands(capsys):
    parser = build_parser()
    args = parser.parse_args(
        ["reflex", "retrieve", "--query", "Plan a wedding banquet"]
    )
    assert args.group == "reflex"
    assert cli_main(["reflex", "retrieve", "--query", "Plan a wedding banquet"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "abstain"
