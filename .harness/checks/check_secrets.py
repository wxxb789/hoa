"""Secret scan: gitleaks over tracked + untracked-non-ignored working-tree files.

Fails closed if `.gitleaks.toml` is missing. If `gitleaks` is absent locally,
returns `SKIP` (optional locally); under `CI=true`, fails closed (`FAIL`).
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HARNESS_DIR = Path(__file__).resolve().parents[1]
if str(HARNESS_DIR) not in sys.path:
    sys.path.insert(0, str(HARNESS_DIR))

from lib import worktree  # noqa: E402
from lib.proc import CmdOutcome, failure_lines, resolve_executable, run_cmd  # noqa: E402
from lib.result import CheckContext, CheckResult  # noqa: E402

CONFIG_NAME = ".gitleaks.toml"
SCAN_TIMEOUT_SECS = 300.0


def _leak_lines(report_path: Path) -> tuple[str, ...] | None:
    try:
        findings = json.loads(report_path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    if not isinstance(findings, list):
        return None
    lines: list[str] = []
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        path = finding.get("File") or "?"
        line = finding.get("StartLine") or "?"
        rule = finding.get("RuleID") or "secret"
        lines.append(f"{path}:{line}: {rule}")
    return tuple(lines)


def _redacted_diagnostic_lines(
    outcome: CmdOutcome, leaks: tuple[str, ...]
) -> tuple[str, ...]:
    """Combine structured `file:line: rule` findings with gitleaks redacted verbose lines."""
    verbose = failure_lines(outcome)
    if not verbose:
        return leaks
    return (*leaks, *verbose)


def run(ctx: CheckContext) -> CheckResult:
    config = ctx.root / CONFIG_NAME
    if not config.is_file():
        return CheckResult(
            "FAIL",
            f"missing committed gitleaks config: {config}",
            setup_error=True,
        )

    executable = resolve_executable("gitleaks")
    if executable is None:
        if ctx.ci:
            return CheckResult(
                "FAIL",
                "gitleaks not found on PATH; CI=true requires the secret scan",
            )
        return CheckResult(
            "SKIP",
            "gitleaks not found on PATH; install it or run with CI=true to require it",
        )

    with tempfile.TemporaryDirectory(
        prefix="hoa-gitleaks-", ignore_cleanup_errors=True
    ) as tmpdir:
        tmp = Path(tmpdir)
        scan_root = tmp / "tree"
        staged_count, stage_error = worktree.stage(ctx.root, scan_root)
        if stage_error is not None:
            return CheckResult(
                "FAIL",
                f"cannot stage the working tree for gitleaks: {stage_error}",
                setup_error=True,
            )
        if staged_count <= 0:
            return CheckResult(
                "FAIL",
                "cannot stage the working tree for gitleaks: staged 0 files",
                setup_error=True,
            )
        report = tmp / "report.json"
        outcome = run_cmd(
            [
                executable,
                "dir",
                ".",
                "--config",
                str(config),
                "--no-banner",
                "-v",
                "--redact=100",
                "--exit-code",
                "1",
                "--report-format",
                "json",
                "--report-path",
                str(report),
            ],
            cwd=scan_root,
            timeout=SCAN_TIMEOUT_SECS,
        )
        if outcome.setup_error:
            return CheckResult("FAIL", outcome.stderr, setup_error=True)
        if outcome.returncode == 0:
            return CheckResult(
                "PASS", f"gitleaks: no leaks found ({staged_count} files)"
            )
        if outcome.returncode == 1:
            leaks = _leak_lines(report)
            if leaks is None:
                return CheckResult(
                    "FAIL",
                    "gitleaks reported leaks but its JSON report was unreadable",
                    failure_lines(outcome),
                )
            if not leaks:
                return CheckResult(
                    "FAIL",
                    "gitleaks exited 1 but its JSON report contains no findings",
                    failure_lines(outcome),
                )
            return CheckResult(
                "FAIL",
                f"gitleaks found {len(leaks)} potential secret(s)",
                _redacted_diagnostic_lines(outcome, leaks),
            )
        detail = (
            outcome.timeout_detail
            if outcome.timed_out
            else f"gitleaks failed (exit {outcome.returncode})"
        )
        return CheckResult("FAIL", detail, failure_lines(outcome))
