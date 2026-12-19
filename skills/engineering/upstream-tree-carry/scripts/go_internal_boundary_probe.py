#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Prove, against the local Go toolchain, whether a module may import another module's internal/ packages.

Go decides the internal rule on IMPORT PATHS, not directories: a module whose path is a subpath of
the carrying module's path may import its internal/ packages through a replace, while an unrelated
module path is refused. Run this before pricing a layout that gives a carried upstream tree its own
module, so the choice rests on a probe rather than on a remembered constraint.

Exit codes:
    0 = every control behaved as required (the layout is usable)
    1 = a control misbehaved (read the diagnostics)
    2 = no usable Go toolchain found
"""

from __future__ import annotations

import argparse
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
DEFAULT_CARRY_MODULE = "example.org/upstream"
DEFAULT_UNRELATED_MODULE = "example.com/unrelated"
DEFAULT_GO_VERSION = "1.24"

DB_GO = 'package db\n\n// Name gives an importer something to call.\nfunc Name() string { return "db" }\n'


def carry_go_mod(carry_module: str, go_version: str = DEFAULT_GO_VERSION) -> str:
    return f"module {carry_module}\n\ngo {go_version}\n"


def main_go(carry_module: str) -> str:
    return (
        "package main\n\n"
        "import (\n"
        '\t"fmt"\n\n'
        f'\t"{carry_module}/internal/db"\n'
        ")\n\n"
        "func main() { fmt.Println(db.Name()) }\n"
    )


def ours_go_mod(
    module_path: str,
    carry_module: str,
    replace_target: str,
    go_version: str = DEFAULT_GO_VERSION,
) -> str:
    return (
        f"module {module_path}\n\ngo {go_version}\n\n"
        f"require {carry_module} v0.0.0\n\n"
        f"replace {carry_module} => {replace_target}\n"
    )


def write_text_lf(path: pathlib.Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def scaffold_probe_tree(
    root: pathlib.Path,
    *,
    carry_module: str = DEFAULT_CARRY_MODULE,
    unrelated_module: str = DEFAULT_UNRELATED_MODULE,
    go_version: str = DEFAULT_GO_VERSION,
) -> list[tuple[str, pathlib.Path, int, str | None]]:
    """Create the two positive-control modules and one negative-control module under root."""
    ours_module = f"{carry_module}/ours"
    carry_mod_text = carry_go_mod(carry_module, go_version)
    main_text = main_go(carry_module)

    # Shape A: carried tree in its own folder, ours as a sibling module.
    carry = root / "carry"
    write_text_lf(carry / "go.mod", carry_mod_text)
    write_text_lf(carry / "internal" / "db" / "db.go", DB_GO)
    sibling = root / "ours-sibling"
    write_text_lf(
        sibling / "go.mod",
        ours_go_mod(ours_module, carry_module, "../carry", go_version),
    )
    write_text_lf(sibling / "main.go", main_text)

    # Shape B: carried tree at root, ours in a nested folder module.
    flat = root / "flat"
    write_text_lf(flat / "go.mod", carry_mod_text)
    write_text_lf(flat / "internal" / "db" / "db.go", DB_GO)
    write_text_lf(
        flat / "ours" / "go.mod",
        ours_go_mod(ours_module, carry_module, "../", go_version),
    )
    write_text_lf(flat / "ours" / "main.go", main_text)

    # Shape C (negative control): unrelated module path must be refused.
    unrelated = root / "unrelated"
    write_text_lf(
        unrelated / "go.mod",
        ours_go_mod(unrelated_module, carry_module, "../carry", go_version),
    )
    write_text_lf(unrelated / "main.go", main_text)

    return [
        ("A carry in its own folder + subpath sibling module", sibling, 0, None),
        ("B carry at the root + nested subpath module", flat / "ours", 0, None),
        (
            "C unrelated module path (must be refused)",
            unrelated,
            1,
            "use of internal package",
        ),
    ]


def build(directory: pathlib.Path) -> tuple[int, str]:
    proc = subprocess.run(
        ["go", "build", "./..."],
        cwd=directory,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=NO_WINDOW,
    )
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--carry-module",
        default=os.environ.get("HOA_GO_CARRY_MODULE", "").strip()
        or DEFAULT_CARRY_MODULE,
        help=f"Upstream module path to simulate (default: {DEFAULT_CARRY_MODULE})",
    )
    parser.add_argument(
        "--go-version",
        default=DEFAULT_GO_VERSION,
        help=f"Go version directive for scratch go.mod files (default: {DEFAULT_GO_VERSION})",
    )
    parser.add_argument(
        "--keep", action="store_true", help="Keep the scratch tree for inspection"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if shutil.which("go") is None:
        print(
            "PROBE: no `go` on PATH -- install a toolchain, or skip the layout question",
            file=sys.stderr,
        )
        return 2

    root = pathlib.Path(tempfile.mkdtemp(prefix="go-internal-boundary-"))
    try:
        checks = scaffold_probe_tree(
            root,
            carry_module=args.carry_module,
            go_version=args.go_version,
        )
        failures = 0
        for label, directory, want_code, want_text in checks:
            code, output = build(directory)
            ok = code == want_code and (want_text is None or want_text in output)
            failures += 0 if ok else 1
            print(f"{'PASS' if ok else 'FAIL'}: {label}")
            print(f"      exit={code}")
            if output:
                print("      " + output.replace("\n", "\n      ")[:1200])
        print()
        if failures:
            print("PROBE: a control misbehaved -- do not price the layout on this run")
            return 1
        print(
            "PROBE: a module whose path is a SUBPATH of the carrying module's path may import its\n"
            "       internal/ packages through a replace; an unrelated module path is refused.\n"
            "       => the carry can live in its own folder with its own go.mod, bytes untouched."
        )
        return 0
    finally:
        if args.keep:
            print(f"scratch kept: {root}")
        else:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
