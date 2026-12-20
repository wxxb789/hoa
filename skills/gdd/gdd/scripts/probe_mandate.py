#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Diff-triggered Probe Mandate selector & structured JSON report helper (Pilot Classes 1, 2, 6).

Statically inspects a unified git diff (or supplied diff text) and activates only the
risk-relevant falsification probes with zero overhead on unrelated diffs:

  Class 1 (C1 — Assertion / Oracle / Fixture Regression):
    Triggered when a diff deletes or modifies assertions, expectations, or table-driven
    test/fixture lines in existing test files (not pure new-test additions).
    Requires: old-guarantee -> valid-input -> mutant -> named test row that turns red on
    new bytes (catches weakened or bypassed regression pins).

  Class 2 (C2 — Parser / Config / Static Guard / Classifier):
    Triggered when a diff touches parser, config-parser, static guard, or classifier
    code (excluding docs, markdown, and lockfiles).
    Requires: UTF-8 BOM (`\\xef\\xbb\\xbf`) variant, quoting/whitespace equivalence
    variants, and an explicit unknown/unclassified input fail-closed check.

  Class 6 (C6 — Queue / Merge / Runner / Evidence State Machine):
    Triggered when a diff touches landing queues, merge gates, runners, or evidence
    state machines (queue/merge/runner/state-machine/receipt/evidence scripts).
    Requires: missing-precondition, bad-exit-code, head-drift, delayed-merge, and
    repeated-recovery state transition checks.

Outputs a compact JSON report (zero overhead when no class triggers) suitable for
attaching to read-only `review` stage prompts via `gdd.py stage --stage review --probe-report <file>`
without modifying `deepseek-workers.md`.

Exit codes:
  0  selection completed (triggered or empty)
  1  when `--verify-c1 <file>` fails any C1 mutant proof check
  2  usage / git / IO error
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
sys.dont_write_bytecode = True

import gdd_process


DIFF_FILE_RE = re.compile(r"^diff --git a/(.+?) b/(.+?)$")

TEST_PATH_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|testdata|fixtures)(?:/|$)"
    r"|(?:_test\.[^/]+$|\.test\.[^/]+$|\.spec\.[^/]+$|test_[^/]+\.py$|test-[^/]+\.py$|\.golden$)",
    re.IGNORECASE,
)

# Recognized fixture / golden / snapshot paths where any removed/modified data line changes the test oracle.
FIXTURE_DATA_PATH_RE = re.compile(
    r"(?:^|/)(?:testdata|fixtures|__snapshots__)(?:/|$)|(?:\.golden$|\.snap$)",
    re.IGNORECASE,
)

# Removed lines inside existing test files that modify or weaken assertions / expectations / table rows.
ASSERTION_REMOVED_RE = re.compile(
    r"\b(?:assert\w*|expect|require|should|want|expected|Equal|NotEqual|Raises|True|False|Contains|Match|Error|Fail|Fatal)\b"
    r"|==|!=|<=|>=|\breturn\s+(?:true|false|nil|None)\b",
)

# Table-driven test row removals (Go struct literals, Python tuple/dict rows, JS/TS object rows).
TABLE_ROW_REMOVED_RE = re.compile(
    r"^\s*\{[^}]*(?:name|want|expect|input|case|err|status|verdict|code)\s*[:=]"
    r"|^\s*\(\s*[\"'][^\"']+[\"']\s*,",
    re.IGNORECASE,
)

# Docs, markdown, prose, and dependency lockfiles are excluded from C2 code-parser triggers.
NON_CODE_PATH_RE = re.compile(
    r"(?:\.(?:md|markdown|mdx|txt|rst|lock|svg|png|jpg|jpeg|gif|ico|woff2?)$)"
    r"|(?:^|/)(?:pnpm-lock\.yaml|package-lock\.json|yarn\.lock|uv\.lock|Cargo\.lock|poetry\.lock|go\.sum|composer\.lock)$"
    r"|(?:^|/)docs/",
    re.IGNORECASE,
)

CODE_EXT_RE = re.compile(
    r"\.(?:py|pyi|sh|bash|zsh|ps1|js|mjs|cjs|ts|tsx|go|rs|rb|pl|java|kt|cs|c|cc|cpp|h|hpp)$",
    re.IGNORECASE,
)

PARSER_GUARD_PATH_RE = re.compile(
    r"(?:^|/)(?:\.harness/checks/|scripts/ci/)"
    r"|(?:^|/|[-_])(?:parse|parser|scanner|guard|classifier|classify|frontmatter|skill[-_]config)(?:[-_./]|$)",
    re.IGNORECASE,
)

PARSER_GUARD_CONTENT_RE = re.compile(
    r"\b(?:tomllib|yaml\.safe_load|ast\.parse|utf-8-sig)\b"
    r"|\bdef\s+(?:classify|evaluate|parse)_(?!args\b|known_args\b)\w+"
)

STATE_MACHINE_PATH_RE = re.compile(
    r"(?:^|/|[-_])(?:"
    r"land[-_]queue|merge[-_](?:check|gate|queue)|freeze[-_]gate|delivery[-_]state|"
    r"review[-_]evidence|machine[-_]review|state[-_]machine|receipts?|"
    r"agent[-_]run|gdd(?:[-_](?:commit|stage|launch))?\.py|watch[-_]pr[-_]checks|"
    r"queue[-_](?:runner|worker|manager)|job[-_]runner"
    r")(?:[-_./]|$)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ProbeSpec:
    probe_class: str
    title: str
    falsification_question: str
    required_checks: list[str]
    triggered_files: list[str] = field(default_factory=list)
    evidence_lines: list[str] = field(default_factory=list)


CLASS_DEFINITIONS: dict[str, tuple[str, str, list[str]]] = {
    "C1": (
        "Assertion / Oracle / Fixture Regression",
        "Does every guarantee enforced before the refactor still fail a named test row on the new bytes when the target predicate is mutated?",
        [
            "old_guarantee_mapping: map each removed/modified assertion or fixture row to its original contract guarantee and valid input precondition",
            "mutant_red_on_new_bytes: apply a targeted predicate mutant (e.g. operator flip or branch drop) and prove a named test row turns red (non-zero exit) on the new bytes",
            "valid_input_precondition: verify the test input passes entry validators before reaching the mutated predicate",
        ],
    ),
    "C2": (
        "Parser / Config / Static Guard / Classifier",
        "Can equivalent syntax (UTF-8 BOM, quoting, whitespace) or an unknown/unclassified input bypass the parser, guard, or classifier?",
        [
            "utf8_bom_variant: feed input prefixed with UTF-8 BOM (\\xef\\xbb\\xbf) and verify identical classification/rejection",
            "quoting_whitespace_variants: feed equivalent quoted/unquoted and multi-whitespace syntax variants and verify consistent parsing",
            "unknown_input_fail_closed: feed an explicit unknown/unclassified token or malformed payload and verify fail-closed rejection (non-zero / error)",
        ],
    ),
    "C6": (
        "Queue / Merge / Runner / Evidence State Machine",
        "Can missing preconditions, bad exit codes, head drift, delayed merge confirmation, or repeated recovery corrupt state or falsely report success?",
        [
            "missing_precondition: verify missing required SHA/report/verdict fails closed immediately without silent inference",
            "bad_exit_code_or_malformed_output: verify exit-0 with malformed/missing structured verdict and non-zero exits fail closed",
            "head_drift: verify HEAD moving away from reviewed/verified SHA stops cleanly without restamping stale evidence",
            "delayed_merge_reconciliation: verify eventual-consistency MERGED confirmation after transient error/OPEN response",
            "repeated_recovery: verify post-merge close/cleanup retries via recoverable state (CLOSE_PENDING -> CLOSED) without re-merging",
        ],
    ),
}


def parse_unified_diff(diff_text: str) -> list[dict]:
    """Parse a unified git diff into per-file records with path, new/deleted flags, added/removed lines."""
    files: list[dict] = []
    current: dict | None = None
    for line in diff_text.splitlines():
        m = DIFF_FILE_RE.match(line)
        if m:
            if current is not None:
                files.append(current)
            current = {
                "old_path": m.group(1),
                "path": m.group(2),
                "is_new": False,
                "is_deleted": False,
                "added": [],
                "removed": [],
            }
            continue
        if current is None:
            continue
        if line.startswith("new file mode "):
            current["is_new"] = True
        elif line.startswith("deleted file mode "):
            current["is_deleted"] = True
        elif line.startswith("--- ") or line.startswith("+++ ") or line.startswith("@@ "):
            continue
        elif line.startswith("+"):
            current["added"].append(line[1:])
        elif line.startswith("-"):
            current["removed"].append(line[1:])
    if current is not None:
        files.append(current)
    return files


def select_probes_from_diff(
    diff_text: str,
    *,
    base_sha: str | None = None,
    head_sha: str | None = None,
) -> dict:
    """Statically select pilot probe classes (C1, C2, C6) from unified diff text.

    Zero overhead on unrelated diffs: returns `triggered: False` and `probes: []`.
    """
    records = parse_unified_diff(diff_text)
    c1_files: list[str] = []
    c1_evidence: list[str] = []
    c2_files: list[str] = []
    c2_evidence: list[str] = []
    c6_files: list[str] = []
    c6_evidence: list[str] = []

    for rec in records:
        path = rec["path"]
        is_test = bool(TEST_PATH_RE.search(path))
        is_fixture_data = bool(FIXTURE_DATA_PATH_RE.search(path))
        is_code = bool(CODE_EXT_RE.search(path)) and not bool(NON_CODE_PATH_RE.search(path))

        # Class 1: Assertion deletion/relaxation or test oracle/fixture modification on existing test files
        if is_test and not rec["is_new"]:
            if is_fixture_data:
                matching_removed = [ln.strip() for ln in rec["removed"] if ln.strip()]
            else:
                matching_removed = [
                    ln.strip()
                    for ln in rec["removed"]
                    if ln.strip() and (ASSERTION_REMOVED_RE.search(ln) or TABLE_ROW_REMOVED_RE.search(ln))
                ]
            if matching_removed or rec["is_deleted"]:
                c1_files.append(path)
                for sample in matching_removed[:3]:
                    c1_evidence.append(f"{path}: -{sample[:120]}")
                if rec["is_deleted"] and not matching_removed:
                    c1_evidence.append(f"{path}: deleted test/fixture file")

        # Class 2: Parser / config-parser / static guard / classifier changes (code/script files only)
        if not is_test and is_code:
            path_hit = bool(PARSER_GUARD_PATH_RE.search(path))
            changed_lines = rec["added"] + rec["removed"]
            content_hits = [ln.strip() for ln in changed_lines if PARSER_GUARD_CONTENT_RE.search(ln)]
            if path_hit or content_hits:
                c2_files.append(path)
                if path_hit:
                    c2_evidence.append(f"{path}: parser/config/guard path")
                for sample in content_hits[:2]:
                    c2_evidence.append(f"{path}: {sample[:120]}")

        # Class 6: Queue / merge / runner / evidence state machine changes
        if not is_test and is_code and STATE_MACHINE_PATH_RE.search(path):
            c6_files.append(path)
            c6_evidence.append(f"{path}: state-machine path")

    probes: list[dict] = []
    for cls_id, files, evidence in (
        ("C1", c1_files, c1_evidence),
        ("C2", c2_files, c2_evidence),
        ("C6", c6_files, c6_evidence),
    ):
        if not files:
            continue
        title, question, checks = CLASS_DEFINITIONS[cls_id]
        spec = ProbeSpec(
            probe_class=cls_id,
            title=title,
            falsification_question=question,
            required_checks=list(checks),
            triggered_files=sorted(set(files)),
            evidence_lines=evidence[:6],
        )
        probes.append(asdict(spec))

    diff_sha256 = hashlib.sha256(diff_text.encode("utf-8")).hexdigest()
    return {
        "schema": "gdd-probe-mandate:v1",
        "pilot_classes": ["C1", "C2", "C6"],
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "base_sha": base_sha,
        "head_sha": head_sha,
        "diff_sha256": diff_sha256,
        "files_scanned": len(records),
        "triggered": len(probes) > 0,
        "triggered_classes": [p["probe_class"] for p in probes],
        "probes": probes,
    }


def evaluate_c1_mutant_proof(
    *,
    guarantee: str,
    valid_input_verified: bool,
    base_normal_rc: int,
    base_mutant_rc: int,
    head_normal_rc: int,
    head_mutant_rc: int,
    named_test_row: str,
    failure_phase: str = "assertion",
    red_log_sha256: str | None = None,
    red_output: str | None = None,
    mutant_id: str | None = None,
    mutant_diff: str | None = None,
) -> dict:
    """Mechanically judge a Class 1 (assertion refactor) mutant proof.

    A valid proof requires:
      - The input satisfies the production entry validator (`valid_input_verified=True`).
      - Both base and head pass on normal code (`rc == 0`).
      - The mutant fails on base AND still fails on head (`rc != 0`), specifically at
        the target `assertion` phase (build failures, setup timeouts, skips, or zero-test
        runs never count as killing a mutant).
      - A non-empty `named_test_row` is attributed.
      - When `red_output` is supplied, `named_test_row` must appear in the failing output.
      - When `red_log_sha256` is supplied, it must be a valid 64-hex SHA256 digest (and match
        `red_output` if both are present).
    """
    problems: list[str] = []
    if not guarantee.strip():
        problems.append("missing guarantee description")
    if not named_test_row.strip():
        problems.append("missing named_test_row")
    if not valid_input_verified:
        problems.append("input failed entry precondition validation (mutant never reached predicate)")
    if failure_phase != "assertion":
        problems.append(f"mutant failure phase {failure_phase!r} is not 'assertion' (build/setup/skip does not kill mutant)")
    if base_normal_rc != 0:
        problems.append(f"base normal control failed (rc={base_normal_rc})")
    if head_normal_rc != 0:
        problems.append(f"head normal control failed (rc={head_normal_rc})")
    if base_mutant_rc == 0:
        problems.append("mutant survived on base (invalid mutant)")
    if head_mutant_rc == 0:
        problems.append(f"REGRESSION: mutant survived on head — {named_test_row} did not turn red")

    computed_red_sha: str | None = None
    if red_output is not None:
        if not isinstance(red_output, str) or not red_output.strip():
            problems.append("red_output must be a non-empty string when supplied")
        else:
            computed_red_sha = hashlib.sha256(red_output.encode("utf-8")).hexdigest()
            if named_test_row.strip() and named_test_row.strip() not in red_output:
                problems.append(
                    f"named_test_row {named_test_row!r} does not appear in red_output"
                )
    effective_red_sha: str | None = computed_red_sha
    if red_log_sha256 is not None:
        cleaned_sha = str(red_log_sha256).strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", cleaned_sha):
            problems.append("red_log_sha256 must be a 64-char lowercase hex SHA256 digest")
        else:
            if computed_red_sha is not None and computed_red_sha != cleaned_sha:
                problems.append("red_log_sha256 does not match SHA256 of red_output")
            effective_red_sha = cleaned_sha

    effective_mutant_id: str | None = None
    if mutant_id is not None and str(mutant_id).strip():
        effective_mutant_id = str(mutant_id).strip()
    elif mutant_diff is not None and isinstance(mutant_diff, str) and mutant_diff.strip():
        effective_mutant_id = hashlib.sha256(mutant_diff.encode("utf-8")).hexdigest()[:16]

    result = {
        "probe_class": "C1",
        "guarantee": guarantee,
        "named_test_row": named_test_row,
        "passed": len(problems) == 0,
        "problems": problems,
    }
    if effective_red_sha is not None:
        result["red_log_sha256"] = effective_red_sha
    if effective_mutant_id is not None:
        result["mutant_id"] = effective_mutant_id
    return result


def format_review_probe_block(report: dict) -> str:
    """Render a compact, bounded markdown block for injection into read-only `review` prompts."""
    if not report.get("triggered"):
        return ""
    lines = [
        "## Diff-triggered probe mandate (read-only verification input)",
        "",
        f"Triggered classes: {', '.join(report.get('triggered_classes') or [])} "
        f"(schema `{report.get('schema', 'gdd-probe-mandate:v1')}`).",
        "Verify that evidence for each triggered class below is present and falsifiable; "
        "do not edit files in review.",
        "",
    ]
    for probe in report.get("probes") or []:
        cls_id = probe.get("probe_class", "?")
        title = probe.get("title", "")
        files = ", ".join(probe.get("triggered_files") or [])
        lines.append(f"- **{cls_id} ({title})** — files: `{files}`")
        lines.append(f"  - Question: {probe.get('falsification_question', '')}")
        for req in probe.get("required_checks") or []:
            lines.append(f"  - Required: {req}")
    return "\n".join(lines) + "\n"


def load_git_diff(repo: str | Path, base: str, head: str) -> str:
    rev_range = f"{base}...{head}"
    proc = gdd_process.run(
        ["git", "-C", str(repo), "diff", "--no-color", "--no-ext-diff", rev_range],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        raise RuntimeError(f"git diff {rev_range} failed: {detail}")
    return proc.stdout or ""


def _resolve_git_sha(repo: str | Path, ref: str) -> str:
    proc = gdd_process.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", ref],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return ref
    return (proc.stdout or "").strip() or ref


def _require_int_rc(item: dict, key: str) -> int:
    if key not in item:
        raise ValueError(f"missing required integer field {key!r}")
    val = item[key]
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"field {key!r} must be an int (not bool/str), got {val!r}")
    return val


def verify_c1_proof_file(path: str | Path) -> tuple[bool, list[dict]]:
    """Validate one C1 mutant proof JSON object or array via `evaluate_c1_mutant_proof`."""
    raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    items = raw if isinstance(raw, list) else [raw]
    if not items or not all(isinstance(item, dict) for item in items):
        raise ValueError(f"--verify-c1 expects a JSON object or non-empty array of objects: {path}")
    results = []
    for item in items:
        phase = item.get("failure_phase")
        red_output = item.get("red_output")
        if red_output is None and "failure_summary" in item:
            red_output = item.get("failure_summary")
        results.append(
            evaluate_c1_mutant_proof(
                guarantee=str(item.get("guarantee") or ""),
                valid_input_verified=item.get("valid_input_verified") is True,
                base_normal_rc=_require_int_rc(item, "base_normal_rc"),
                base_mutant_rc=_require_int_rc(item, "base_mutant_rc"),
                head_normal_rc=_require_int_rc(item, "head_normal_rc"),
                head_mutant_rc=_require_int_rc(item, "head_mutant_rc"),
                named_test_row=str(item.get("named_test_row") or ""),
                failure_phase=phase if isinstance(phase, str) else "",
                red_log_sha256=item.get("red_log_sha256"),
                red_output=red_output,
                mutant_id=item.get("mutant_id"),
                mutant_diff=item.get("mutant_diff"),
            )
        )
    # Multi-row L32/L53 duplicate-evidence / batched-log guard:
    # When multiple C1 proof rows are submitted, every row MUST supply distinct non-empty
    # red-log evidence (red_log_sha256 or red_output) and distinct mutant identifiers
    # (mutant_id or mutant_diff) so copy-pasted/batched red logs cannot rubber-stamp multiple mutants.
    if len(results) > 1:
        seen_red_shas: dict[str, int] = {}
        seen_mutants: dict[str, int] = {}
        for idx, res in enumerate(results):
            red_sha = res.get("red_log_sha256")
            if not red_sha:
                res["problems"].append(
                    "multi-row C1 proof requires non-empty red_log_sha256 or red_output per mutant row"
                )
                res["passed"] = False
            elif red_sha in seen_red_shas:
                first_idx = seen_red_shas[red_sha]
                res["problems"].append(
                    f"duplicate red_log_sha256 {red_sha[:12]} also claimed by row {first_idx} "
                    "(each mutant must carry its own distinct failing log)"
                )
                res["passed"] = False
            else:
                seen_red_shas[red_sha] = idx

            mid = res.get("mutant_id")
            if not mid:
                res["problems"].append(
                    "multi-row C1 proof requires non-empty mutant_id or mutant_diff per mutant row"
                )
                res["passed"] = False
            elif mid in seen_mutants:
                first_idx = seen_mutants[mid]
                res["problems"].append(
                    f"duplicate mutant identifier {mid!r} also claimed by row {first_idx}"
                )
                res["passed"] = False
            else:
                seen_mutants[mid] = idx
    return all(r["passed"] for r in results), results


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=None, help="git repository path (used with --base/--head)")
    parser.add_argument("--base", default=None, help="base commit/ref for git diff")
    parser.add_argument("--head", default="HEAD", help="head commit/ref for git diff (default: HEAD)")
    parser.add_argument("--diff-file", default=None, help="read unified diff from file instead of git")
    parser.add_argument(
        "--verify-c1",
        default=None,
        help="verify a JSON C1 mutant proof record (or array) and exit 1 if any proof fails",
    )
    parser.add_argument("--output", default=None, help="write JSON report to file path")
    parser.add_argument("--json", action="store_true", help="print JSON report to stdout")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.verify_c1:
            ok, results = verify_c1_proof_file(args.verify_c1)
            payload = {"schema": "gdd-c1-proof-check:v1", "passed": ok, "results": results}
            encoded = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
            if args.output:
                out_path = Path(os.path.abspath(os.path.expanduser(args.output)))
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(encoded, encoding="utf-8", newline="\n")
            if args.json or not args.output:
                sys.stdout.write(encoded)
            return 0 if ok else 1

        if args.diff_file:
            diff_text = Path(args.diff_file).read_text(encoding="utf-8-sig")
            base_sha = args.base
            head_sha = args.head if args.head != "HEAD" else None
        elif args.repo and args.base:
            diff_text = load_git_diff(args.repo, args.base, args.head)
            base_sha = _resolve_git_sha(args.repo, args.base)
            head_sha = _resolve_git_sha(args.repo, args.head)
        else:
            raise ValueError("supply --verify-c1 PATH, --diff-file PATH, or both --repo PATH and --base REF")

        report = select_probes_from_diff(diff_text, base_sha=base_sha, head_sha=head_sha)
        encoded = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        if args.output:
            out_path = Path(os.path.abspath(os.path.expanduser(args.output)))
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(encoded, encoding="utf-8", newline="\n")
        if args.json or not args.output:
            sys.stdout.write(encoded)
    except (KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
        print(f"probe-mandate: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
