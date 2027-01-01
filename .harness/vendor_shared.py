"""Vendor shared scripts into each skill package (single source of truth).

npx skills installs each skill folder as a self-contained package, so shared
helpers must be physically copied into every skill that needs them. This
script keeps that honest: the canonical copy lives in .harness/shared/ (or a
root-level source listed in SOURCES), and this vendoring pass copies it
(verbatim) to every consumer. Run it after editing a shared script, then
commit all updated copies together.

Usage:
    uv run python .harness/vendor_shared.py           # copy shared/ → each consumer
    uv run python .harness/vendor_shared.py --check   # exit 1 on drift (CI)
    uv run python .harness/vendor_shared.py --root <repo> [--check]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))
from lib import generated  # noqa: E402
from lib.result import CheckContext, CheckResult  # noqa: E402

ROOT = HARNESS_DIR.parent
# A root-level file that must be vendored like a shared one, relative to the repository root.
SOURCES: dict[str, Path] = {
    "external-skills.yaml": Path("catalog") / "external-skills.yaml",
}

# shared file name → destination skill dirs
CONSUMERS: dict[str, list[str]] = {
    "external-skills.yaml": ["src/hoa_cli/data"],
    "native-validation.md": [
        "skills/repo-engineering/harness-engineering/references",
        "skills/verification/mechanical-gate-design/references",
        "skills/verification/verification-probes/references",
        "skills/change-delivery/gdd/references",
    ],
    "challenge.py": ["skills/change-delivery/gdd/scripts"],
    "_challenge_runner.py": ["skills/change-delivery/gdd/scripts"],
    "gdd_process.py": ["skills/change-delivery/gdd/scripts",
                       "skills/change-delivery/gdd-pr-land/scripts",
                       "skills/repo-engineering/gdd-consolidate/scripts"],
    "skill_config.py": [
        "skills/change-delivery/gdd/scripts",
        "skills/change-delivery/gdd-pr-land/scripts",
        "skills/verification/inference-latency/scripts",
        "skills/change-delivery/spin-breaker/scripts",
    ],
    "workspace_paths.py": ["skills/change-delivery/gdd/scripts",
                           "skills/change-delivery/spin-breaker/scripts"],
    "check_workspace_hygiene.py": ["skills/change-delivery/gdd/scripts"],
    "worktree-scope.py": [
        "skills/verification/accept-handoff/scripts",
        "skills/change-delivery/gdd/scripts",
    ],
    "findings.py": ["skills/practice-reflection/hoa-retro/scripts"],
    "skill_dependencies.py": ["skills/agent-equipment/hoa-skill-audit/scripts",
                              "src/hoa_cli"],
    "loc-scan-inputs.md": ["skills/repo-engineering/upstream-tree-carry/references"],
    "panel.md": ["skills/practice-reflection/hoa-retro/references"],
    "usage-based-recommendations.md": [
        "skills/agent-equipment/hoa-skill-curate/references"],
    # The configuration resolution order; skills that document configuration keys.
    "configuration.md": [
        "skills/research-writing/exact-deliverable/references",
        "skills/research-writing/claim-boundary/references",
        "skills/change-delivery/gdd/references",
        "skills/change-delivery/gdd-pr-land/references",
        "skills/repo-engineering/git-auto-sync/references",
        "skills/practice-reflection/hoa-mine/references",
        "skills/agent-equipment/hoa-skill-curate/references",
        "skills/agent-equipment/hoa-skill-port/references",
        "skills/verification/rubric-judge/references",
        "skills/verification/rubric-tune/references",
        "skills/change-delivery/spec-convergence/references",
        "skills/change-delivery/spin-breaker/references",
    ],
    # Read on failure only; skills whose docs run commands with `uv run` or `uvx`.
    "troubleshooting.md": [
        "skills/agent-equipment/agent-contract/references",
        "skills/change-delivery/gdd/references",
        "skills/change-delivery/gdd-pr-land/references",
        "skills/research-writing/ghc-search/references",
        "skills/practice-reflection/hoa-mine/references",
        "skills/practice-reflection/hoa-retro/references",
        "skills/agent-equipment/hoa-skill-curate/references",
        "skills/agent-equipment/hoa-skill-audit/references",
        "skills/verification/inference-latency/references",
        "skills/verification/rubric-judge/references",
        "skills/verification/rubric-tune/references",
        "skills/verification/secret-leak-audit/references",
        "skills/change-delivery/spin-breaker/references",
        "skills/repo-engineering/upstream-tree-carry/references",
        "skills/verification/verification-probes/references",
        "skills/research-writing/writing/references",
    ],
}


CLI_MODULES = {
    "challenge.py": "harness/_challenge_engine.py",
    "_challenge_runner.py": "harness/_challenge_runner.py",
    "gdd_process.py": "harness/gdd_process.py",
    "skill_config.py": "_skill_config.py",
}


FIX = "uv run python .harness/vendor_shared.py"


def render(root: Path) -> dict[str, bytes]:
    """Every vendored copy: the skill copies verbatim, the CLI modules under a generated header.

    Raises MissingSource when a shared source does not exist.
    """
    shared = root / ".harness" / "shared"
    expected: dict[str, bytes] = {}
    for name, consumers in sorted(CONSUMERS.items()):
        source = root / SOURCES[name] if name in SOURCES else shared / name
        data = generated.read_source(source)
        for consumer in consumers:
            expected[f"{consumer}/{name}"] = data
    for name, module in CLI_MODULES.items():
        header = f"# Code generated by .harness/vendor_shared.py from {name}. DO NOT EDIT.\n"
        data = generated.read_source(shared / name)
        expected[f"src/hoa_cli/{module}"] = header.encode() + data
    return expected


def run(ctx: CheckContext) -> CheckResult:
    try:
        expected = render(ctx.root)
    except generated.MissingSource as exc:
        return CheckResult("FAIL", f"vendor_shared: {exc}", setup_error=True)
    errors = generated.check(ctx.root, expected, tool="vendor_shared", fix=FIX)
    if errors:
        return CheckResult(
            "FAIL",
            f"vendor_shared: {len(errors)} stale/invalid vendored file(s)",
            tuple(errors),
        )
    return CheckResult("PASS", f"vendored shared files up to date ({len(expected)} copies)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="verify vendored copies match shared/; exit 1 on drift")
    mode.add_argument("--sync", dest="check", action="store_false", help="synchronize vendored copies (default)")
    ap.set_defaults(check=False)
    ap.add_argument("--root", type=Path, default=ROOT,
                    help="repository root (defaults to parent of .harness/)")
    args = ap.parse_args(argv)
    ctx = CheckContext(args.root)

    if args.check:
        result = run(ctx)
        for line in result.lines or ((result.detail,) if result.status == "FAIL" else ()):
            print(line, file=sys.stderr)
        return 1 if result.status == "FAIL" else 0
    try:
        expected = render(ctx.root)
    except generated.MissingSource as exc:
        print(f"vendor_shared: {exc}", file=sys.stderr)
        return 1
    refused, written = generated.sync(ctx.root, expected, tool="vendor_shared", fix=FIX)
    for line in refused.values():
        print(line, file=sys.stderr)
    notes = {
        f"{consumer}/{name}": f"vendored {name} → {consumer}/"
        for name, consumers in CONSUMERS.items()
        for consumer in consumers
    } | {
        f"src/hoa_cli/{module}": f"vendored {name} → src/hoa_cli/{module}"
        for name, module in CLI_MODULES.items()
    }
    for rel in written:
        print(notes[rel])
    if refused:
        return 1
    print("all consumers up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
