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
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parent
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))
from lib.result import CheckContext, CheckResult  # noqa: E402

ROOT = HARNESS_DIR.parent
SHARED = HARNESS_DIR / "shared"

# A root-level script that must be vendored like a shared one.
# Optional overrides when a canonical vendored source lives outside .harness/shared/.
SOURCES: dict[str, Path] = {
    "external-skills.yaml": ROOT / "catalog" / "external-skills.yaml",
}

# shared file name → destination skill dirs
CONSUMERS: dict[str, list[str]] = {
    "external-skills.yaml": ["src/hoa_cli/data"],
    "native-validation.md": [
        "skills/engineering/harness-engineering/references",
        "skills/engineering/mechanical-gate-design/references",
        "skills/engineering/verification-probes/references",
        "skills/gdd/gdd/references",
    ],
    "challenge.py": ["skills/gdd/gdd/scripts"],
    "_challenge_runner.py": ["skills/gdd/gdd/scripts"],
    "gdd_process.py": ["skills/gdd/gdd/scripts"],
    "skill_config.py": [
        "skills/gdd/gdd/scripts",
        "skills/engineering/inference-latency/scripts",
        "skills/productivity/spin-breaker/scripts",
    ],
    "workspace_paths.py": ["skills/gdd/gdd/scripts",
                           "skills/productivity/spin-breaker/scripts"],
    "check_workspace_hygiene.py": ["skills/gdd/gdd/scripts"],
    "worktree-scope.py": [
        "skills/engineering/accept-handoff/scripts",
        "skills/gdd/gdd/scripts",
    ],
    "findings.py": ["skills/skill-authoring/hoa-retro/scripts"],
    "skill_dependencies.py": ["skills/skill-authoring/hoa-skill-audit/scripts"],
    "loc-scan-inputs.md": ["skills/engineering/upstream-tree-carry/references"],
    "panel.md": ["skills/skill-authoring/hoa-retro/references"],
    "usage-based-recommendations.md": [
        "skills/skill-authoring/hoa-skill-curate/references"],
    # The configuration resolution order; skills that document configuration keys.
    "configuration.md": [
        "skills/productivity/exact-deliverable/references",
        "skills/research-writing/claim-boundary/references",
        "skills/gdd/gdd/references",
        "skills/engineering/git-auto-sync/references",
        "skills/skill-authoring/hoa-mine/references",
        "skills/skill-authoring/hoa-skill-curate/references",
        "skills/skill-authoring/hoa-skill-port/references",
        "skills/productivity/rubric-judge/references",
        "skills/productivity/rubric-tune/references",
        "skills/productivity/spec-convergence/references",
        "skills/productivity/spin-breaker/references",
    ],
    # Read on failure only; skills whose docs run commands with `uv run` or `uvx`.
    "troubleshooting.md": [
        "skills/productivity/agent-contract/references",
        "skills/gdd/gdd/references",
        "skills/research-writing/ghc-search/references",
        "skills/skill-authoring/hoa-mine/references",
        "skills/skill-authoring/hoa-retro/references",
        "skills/skill-authoring/hoa-skill-curate/references",
        "skills/skill-authoring/hoa-skill-audit/references",
        "skills/engineering/inference-latency/references",
        "skills/productivity/rubric-judge/references",
        "skills/productivity/rubric-tune/references",
        "skills/engineering/secret-leak-audit/references",
        "skills/productivity/spin-breaker/references",
        "skills/engineering/upstream-tree-carry/references",
        "skills/engineering/verification-probes/references",
        "skills/research-writing/writing/references",
    ],
}


CLI_MODULES = {
    "challenge.py": "harness/_challenge_engine.py",
    "_challenge_runner.py": "harness/_challenge_runner.py",
    "gdd_process.py": "harness/gdd_process.py",
    "skill_config.py": "_skill_config.py",
}


def vendor_cli_modules(root: Path, *, check: bool) -> list[str]:
    """Keep the CLI self-contained in the wheel."""
    errors = []
    for name, module in CLI_MODULES.items():
        source = root / ".harness" / "shared" / name
        dest = root / "src" / "hoa_cli" / module
        if dest.is_symlink():
            errors.append(f"vendor_shared: {dest.relative_to(root)} must be a regular file")
            continue
        header = f"# Code generated by .harness/vendor_shared.py from {name}. DO NOT EDIT.\n"
        expected = header.encode() + source.read_bytes()
        if dest.is_file() and dest.read_bytes() == expected:
            continue
        if check:
            errors.append(f"vendor_shared: {dest.relative_to(root)} is stale; run uv run python .harness/vendor_shared.py")
        else:
            dest.write_bytes(expected)
            print(f"vendored {name} → {dest.relative_to(root).as_posix()}")
    return errors


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(ctx: CheckContext) -> CheckResult:
    shared_dir = ctx.root / ".harness" / "shared"
    errors: list[str] = []
    checked = 0
    for name, consumers in sorted(CONSUMERS.items()):
        source = (
            ctx.root / SOURCES[name].relative_to(ROOT)
            if name in SOURCES
            else shared_dir / name
        )
        if not source.is_file():
            return CheckResult(
                "FAIL",
                f"vendor_shared: missing shared source {source}",
                setup_error=True,
            )
        src_hash = digest(source)
        for consumer in consumers:
            checked += 1
            dest = ctx.root / consumer / name
            if dest.is_symlink():
                errors.append(
                    f"vendor_shared: {dest} is a symlink; remove it and run "
                    "uv run python .harness/vendor_shared.py"
                )
            elif not dest.is_file() or digest(dest) != src_hash:
                errors.append(
                    f"vendor_shared: {dest} is stale; run "
                    "uv run python .harness/vendor_shared.py"
                )
    errors.extend(vendor_cli_modules(ctx.root, check=True))
    if errors:
        return CheckResult(
            "FAIL",
            f"vendor_shared: {len(errors)} stale/invalid vendored file(s)",
            tuple(errors),
        )
    return CheckResult("PASS", f"vendored shared files up to date ({checked + len(CLI_MODULES)} copies)")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="verify vendored copies match shared/; exit 1 on drift")
    mode.add_argument("--sync", dest="check", action="store_false", help="synchronize vendored copies (default)")
    ap.set_defaults(check=False)
    args = ap.parse_args(argv)

    status = 0
    for name, consumers in sorted(CONSUMERS.items()):
        source = SOURCES.get(name, SHARED / name)
        if not source.is_file():
            print(f"vendor_shared: missing shared source {source}", file=sys.stderr)
            return 1
        src_bytes = source.read_bytes()
        src_hash = hashlib.sha256(src_bytes).hexdigest()
        for consumer in consumers:
            dest = ROOT / consumer / name
            if dest.is_symlink():
                # A symlink passes content comparison (reads follow the link)
                # but is not a self-contained copy: an installed skill package
                # would carry a dangling link. Fail in both modes.
                print(f"vendor_shared: {dest} is a symlink; remove it and run "
                      "uv run python .harness/vendor_shared.py", file=sys.stderr)
                status = 1
                continue
            if args.check:
                if not dest.is_file() or digest(dest) != src_hash:
                    print(f"vendor_shared: {dest} is stale; run "
                          "uv run python .harness/vendor_shared.py", file=sys.stderr)
                    status = 1
            else:
                if dest.is_file() and digest(dest) == src_hash:
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(src_bytes)
                print(f"vendored {name} → {consumer}/")
    for error in vendor_cli_modules(ROOT, check=args.check):
        print(error, file=sys.stderr)
        status = 1
    if not args.check and status == 0:
        print("all consumers up to date")
    return status


if __name__ == "__main__":
    sys.exit(main())
