"""Advisory triage from explicit local artifacts; never a verification or merge gate.

The run JSON object can declare target_paths (exact repo-relative files or
slash-terminated directory prefixes), changed_paths, expected/observed_contracts,
ordered events, required_checks, required_edge_cases, ordered verifications,
revision, status (running/completed), and review_rounds. Missing scope is unknown;
an explicitly empty scope approves no paths. An edit at a new revision or a
progress marker resets the repeated-failure window; an A–B–A–B suffix signals
oscillation even though revisions changed.

Ledger rows are selected by their recorded repo/goal labels. A process exit or
dispatch is not check evidence. Only exact command exit statuses in commit,
verify, or gates rows qualify. A completion without a declared check list still
needs some fresh successful evidence and no unresolved current check failures.
Receipts must match the current revision when known; an edit supersedes earlier
ordered receipts, and a command receipt cannot change the edit's revision.
Within each receipt stream the latest applicable result wins; the explicit run
takes precedence over ledger evidence for the same command or case.

The review log (a JSON round/list/envelope or one round per JSONL record) is
the review history when supplied. Fewer than two rounds are unobserved, not
converging. Compare the latest pair by stable ID and severity: new or worsened
findings expand; resolved or downgraded findings converge. An unchanged nonempty
set stalls; two confirmed zero-finding rounds converge at zero.
"""

from __future__ import annotations

import codecs
import json
import math
import re
from dataclasses import dataclass, replace
from pathlib import Path


_LEDGER_COLUMNS = (
    "ts",
    "repo",
    "goal",
    "stage",
    "base_sha",
    "head_sha",
    "pr",
    "gates",
    "rounds_simplify",
    "rounds_review",
    "findings",
    "next_action",
    "note",
)
_AGENT_STAGES = {"implement", "simplify", "apply", "review", "fix"}
_LEDGER_STAGES = _AGENT_STAGES | {
    "setup",
    "contract",
    "verify",
    "commit",
    "gates",
    "pr",
    "babysit",
    "merge",
    "done",
    "blocked",
}
_STAGE_RESULT = re.compile(r"exit=(-?\d+) dur=\S+ head=\S+(?: |$)")
_COMMIT_RESULT = re.compile(
    r"exit=(-?\d+) code=(\S+) head=(\S+) scope=\S+ pushed=(?:yes|no)"
)
_GATE_RESULT = re.compile(r"(\S(?:.*\S)?) rc=(-?\d+)")
_GIT_QUOTED = re.compile(r'"(?:[^"\\]|\\(?:[0-3][0-7]{2}|[abfnrtv"\\]))*"')
_GIT_DESTINATION = re.compile(r' (?="?b/)')
_SEVERITY = {
    "info": 0,
    "nit": 0,
    "low": 1,
    "p3": 1,
    "medium": 2,
    "p2": 2,
    "high": 3,
    "p1": 3,
    "critical": 4,
    "p0": 4,
}


@dataclass(frozen=True, slots=True)
class _Receipt:
    command: str
    exit_code: int
    revision: str | None
    source: str
    case: str | None = None


def _text(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label}: expected a nonempty string")
    return value


def _object(value, label: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{label}: expected an object")
    return value


def _list(value, label: str) -> list:
    if not isinstance(value, list):
        raise ValueError(f"{label}: expected an array")
    return value


def _strings(value, label: str) -> list[str]:
    return [_text(item, f"{label}[{i}]") for i, item in enumerate(_list(value, label))]


def _optional_text(record: dict, field: str, label: str) -> str | None:
    value = record.get(field)
    return _text(value, f"{label}.{field}") if value is not None else None


def _read(path: Path, label: str) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"{label} {path}: {exc}") from exc


def _json(text: str, label: str):
    try:
        return json.loads(
            text,
            parse_constant=_nonfinite,
            parse_float=_json_float,
            object_pairs_hook=_json_object,
        )
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{label}: {exc}") from exc


def _json_object(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON object member")
    return result


def _nonfinite(value: str):
    raise ValueError(f"nonfinite JSON number {value!r}")


def _json_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        _nonfinite(value)
    return number


def _repo_path(path: str, label: str, *, directory: bool = False) -> str:
    body = path.removesuffix("/") if directory else path
    if (
        "\\" in path
        or "\0" in path
        or re.match(r"[a-zA-Z]:", body)
        or any(part in {"", ".", ".."} for part in body.split("/"))
    ):
        raise ValueError(f"{label}: unsafe repo-relative path {path!r}")
    return path


def _paths(value, label: str, *, directories: bool = False) -> set[str]:
    return {
        _repo_path(path, label, directory=directories)
        for path in _strings(value, label)
    }


def _git_path(token: str) -> str:
    if not token.startswith('"'):
        return token
    if not _GIT_QUOTED.fullmatch(token):
        raise ValueError(f"diff: invalid Git-quoted path {token!r}")
    try:
        return codecs.escape_decode(token[1:-1].encode())[0].decode("utf-8")
    except UnicodeError as exc:
        raise ValueError(f"diff: Git path is not UTF-8: {token!r}") from exc


def _git_header(header: str, metadata: set[str]) -> set[str]:
    options = []
    for boundary in _GIT_DESTINATION.finditer(header):
        left, right = header[: boundary.start()], header[boundary.end() :]
        if (left.startswith('"') and not _GIT_QUOTED.fullmatch(left)) or (
            right.startswith('"') and not _GIT_QUOTED.fullmatch(right)
        ):
            continue
        left, right = _git_path(left), _git_path(right)
        if left.startswith("a/") and right.startswith("b/"):
            options.append((left[2:], right[2:]))
    if len(options) != 1:
        options = [
            pair for pair in options if pair[0] == pair[1] or set(pair) <= metadata
        ]
    if len(options) != 1:
        raise ValueError(f"diff: cannot identify both paths in Git header {header!r}")
    return set(options[0]) | metadata


def _diff_paths(text: str) -> tuple[set[str], str | None]:
    if text.lstrip().startswith("{"):
        payload = _object(_json(text, "diff"), "diff")
        return (
            _paths(payload.get("changed_paths"), "diff.changed_paths"),
            _optional_text(payload, "head", "diff"),
        )

    paths: set[str] = set()
    metadata: set[str] = set()
    header = None
    in_body = False
    for line in text.split("\n"):
        if line.startswith("diff --git "):
            if header is not None:
                paths.update(_git_header(header, metadata))
            header = line.removeprefix("diff --git ")
            metadata.clear()
            in_body = False
        elif header is not None and not in_body:
            if line.startswith(("@@", "GIT binary patch")):
                in_body = True
            elif line.startswith(
                ("rename from ", "rename to ", "copy from ", "copy to ")
            ):
                metadata.add(_git_path(line.split(" ", 2)[2]))
            elif line.startswith(("--- ", "+++ ")):
                token = _git_path(line[4:].partition("\t")[0])
                if token != "/dev/null":
                    prefix = "a/" if line.startswith("--- ") else "b/"
                    if not token.startswith(prefix):
                        raise ValueError(
                            f"diff: expected Git path prefix {prefix!r}: {token!r}"
                        )
                    metadata.add(token[2:])
    if header is not None:
        paths.update(_git_header(header, metadata))
    elif text.strip():
        raise ValueError("diff: expected unified Git text or worktree-scope JSON")
    return {_repo_path(path, "diff") for path in paths}, None


def _records(value, label: str):
    for i, item in enumerate(_list(value, label)):
        key = f"{label}[{i}]"
        yield _object(item, key), key


def _receipt(record: dict, label: str) -> _Receipt:
    rc = record.get("exit_code")
    if type(rc) is not int:
        raise ValueError(f"{label}.exit_code: expected an integer exit status")
    return _Receipt(
        _text(record.get("command"), f"{label}.command"),
        rc,
        _optional_text(record, "revision", label),
        label,
        _optional_text(record, "case", label),
    )


class _Events:
    def __init__(self):
        self.revision: str | None = None
        self.latest_edit_revision: str | None = None
        self.edited = False
        self.first_current_receipt = 0
        self.revisions: list[str] = []
        self.failures: dict[tuple[str, str], int] = {}
        self.receipts: list[_Receipt] = []

    def see_revision(self, revision: str) -> None:
        if self.revision == revision:
            return
        self.failures.clear()
        self.revision = revision
        self.revisions.append(revision)
        if len(self.revisions) > 4:
            del self.revisions[0]

    def progress(self) -> None:
        self.failures.clear()
        self.revisions.clear()
        if self.revision is not None:
            self.revisions.append(self.revision)

    def edit(self, revision: str | None) -> None:
        self.edited = True
        self.latest_edit_revision = revision
        self.first_current_receipt = len(self.receipts)
        if revision is None:
            self.revision = None
            self.progress()
        else:
            self.see_revision(revision)

    def command(self, receipt: _Receipt, signature: str | None) -> None:
        if receipt.revision is not None:
            if self.edited and receipt.revision != self.latest_edit_revision:
                return
            self.see_revision(receipt.revision)
        if receipt.exit_code == 0:
            for key in list(self.failures):
                if key[0] == receipt.command:
                    del self.failures[key]
        else:
            key = receipt.command, signature or f"rc={receipt.exit_code}"
            self.failures[key] = self.failures.get(key, 0) + 1


def _run_events(value) -> _Events:
    events = _Events()
    for record, label in _records(value, "run.events"):
        match record.get("kind"):
            case "edit":
                events.edit(_optional_text(record, "revision", label))
            case "progress":
                events.progress()
            case "command":
                receipt = _receipt(record, label)
                events.command(
                    receipt, _optional_text(record, "error_signature", label)
                )
                if receipt.revision is None and events.revision is not None:
                    receipt = replace(receipt, revision=events.revision)
                events.receipts.append(receipt)
            case _:
                raise ValueError(f"{label}.kind: expected command, edit, or progress")
    return events


def _ledger_rows(
    text: str, repo: str | None, goal: str | None
) -> list[tuple[int, dict]]:
    rows = []
    for i, line in enumerate(text.split("\n"), start=1):
        if not line:
            continue
        cells = line.split("\t")
        if i == 1 and tuple(cells) == _LEDGER_COLUMNS:
            continue
        if len(cells) != len(_LEDGER_COLUMNS):
            raise ValueError(f"ledger line {i}: expected the 13 GDD TSV columns")
        row = dict(zip(_LEDGER_COLUMNS, cells, strict=True))
        if row["stage"] not in _LEDGER_STAGES or any(
            row[key] in {"", "-"} for key in ("repo", "goal")
        ):
            raise ValueError(f"ledger line {i}: expected a GDD stage, repo, and goal")
        if (repo is None or row["repo"] == repo) and (
            goal is None or row["goal"] == goal
        ):
            rows.append((i, row))
    pairs = {(row["repo"], row["goal"]) for _, row in rows}
    if not pairs:
        raise ValueError("ledger: no GDD rows matched the recorded repo and goal")
    if len(pairs) != 1:
        raise ValueError(
            "ledger: multiple repo/goal pairs matched; specify --repo and --goal"
        )
    return rows


def _ledger_revision(row: dict) -> str | None:
    head = row["head_sha"].strip()
    return head if head and head != "-" else None


def _ledger_events(rows: list[tuple[int, dict]]) -> _Events:
    events = _Events()
    for i, row in rows:
        revision = _ledger_revision(row)
        if revision is not None:
            events.see_revision(revision)
        stage = row["stage"]
        if stage in {"commit", "verify", "gates"} and revision is not None:
            note = row["note"]
            commit = _COMMIT_RESULT.fullmatch(note) if stage == "commit" else None
            if note.startswith("run=") or (
                stage == "commit" and (commit is None or commit[3] != revision[:7])
            ):
                continue
            can_prove_pass = commit is None or (commit[1], commit[2]) == ("0", "ok")
            gates = [
                _GATE_RESULT.fullmatch(cell.strip()) for cell in row["gates"].split(";")
            ]
            can_prove_pass = can_prove_pass and all(gates)
            for gate in gates:
                if gate is None:
                    continue
                command, rc = gate.groups()
                if (exit_code := int(rc)) or can_prove_pass:
                    receipt = _Receipt(command, exit_code, revision, f"ledger line {i}")
                    events.receipts.append(receipt)
                    events.command(receipt, f"rc={rc}")
        elif stage in _AGENT_STAGES and (result := _STAGE_RESULT.match(row["note"])):
            rc = int(result[1])
            receipt = _Receipt(f"GDD {stage}", rc, revision, f"ledger line {i}")
            events.command(receipt, f"exit={rc}")
    return events


def _finding(kind: str, code: str, **evidence) -> dict:
    return {"kind": kind, "code": code, "evidence": evidence}


def _spin(events: _Events) -> list[dict]:
    findings = [
        _finding(
            "spin",
            "repeated_failure",
            command=command,
            error_signature=signature,
            count=count,
        )
        for (command, signature), count in events.failures.items()
        if count >= 2
    ]
    revisions = events.revisions
    if len(revisions) == 4 and revisions[:2] == revisions[2:]:
        findings.append(_finding("spin", "revision_oscillation", revisions=revisions))
    return findings


def _drift(payload: dict, changed: set[str]) -> list[dict]:
    findings = []
    if "target_paths" in payload:
        targets = _paths(payload["target_paths"], "run.target_paths", directories=True)
        directories = tuple(target for target in targets if target.endswith("/"))
        findings.extend(
            _finding("drift", "out_of_scope", path=path)
            for path in sorted(changed)
            if path not in targets and not path.startswith(directories)
        )
    expected = _object(payload.get("expected_contracts", {}), "run.expected_contracts")
    observed = _object(payload.get("observed_contracts", {}), "run.observed_contracts")
    for name, value in expected.items():
        if name not in observed:
            findings.append(
                _finding("drift", "contract_missing", contract=name, expected=value)
            )
        elif json.dumps(value, sort_keys=True) != json.dumps(
            observed[name], sort_keys=True
        ):
            findings.append(
                _finding(
                    "drift",
                    "contract_mismatch",
                    contract=name,
                    expected=value,
                    observed=observed[name],
                )
            )
    return findings


def _verification_findings(
    payload: dict,
    events: _Events,
    ledger_receipts: list[_Receipt],
    revision: str | None,
    *,
    completed: bool,
) -> list[dict]:
    checks = _strings(payload.get("required_checks", []), "run.required_checks")
    edges = _strings(payload.get("required_edge_cases", []), "run.required_edge_cases")
    by_command: dict[str, _Receipt] = {}
    by_case: dict[str, _Receipt] = {}
    stale: _Receipt | None = None
    stale_commands: dict[str, _Receipt] = {}

    def consider(
        receipt: _Receipt, *, eligible: bool, post_edit_command: bool = False
    ) -> None:
        nonlocal stale
        if not eligible or (revision is not None and receipt.revision != revision):
            stale = receipt
            if post_edit_command and receipt.revision is not None:
                stale_commands[receipt.command] = receipt
            return
        stale_commands.pop(receipt.command, None)
        by_command[receipt.command] = receipt
        if receipt.case is not None:
            by_case[receipt.case] = receipt

    for receipt in ledger_receipts:
        consider(receipt, eligible=revision is not None)
    for i, receipt in enumerate(events.receipts):
        current = i >= events.first_current_receipt
        consider(receipt, eligible=current, post_edit_command=current and events.edited)
    for record, label in _records(
        payload.get("verifications", []), "run.verifications"
    ):
        consider(
            _receipt(record, label), eligible=revision is not None or not events.edited
        )

    if completed and events.edited and not (by_command or stale_commands) and stale:
        stale_commands[stale.command] = stale
    findings = [
        _finding(
            "verification_gap",
            "stale_verification",
            command=receipt.command,
            exit_code=receipt.exit_code,
            source=receipt.source,
            receipt_revision=receipt.revision,
            revision=revision,
        )
        for receipt in stale_commands.values()
    ]
    if completed:
        for command in dict.fromkeys(checks) if checks else by_command:
            result = by_command.get(command)
            if result is None:
                findings.append(
                    _finding(
                        "verification_gap",
                        "missing_check",
                        command=command,
                        revision=revision,
                    )
                )
            elif result.exit_code:
                findings.append(
                    _finding(
                        "verification_gap",
                        "failed_check",
                        command=command,
                        exit_code=result.exit_code,
                        source=result.source,
                    )
                )
        if not (checks or edges or by_command or stale_commands):
            findings.append(
                _finding("verification_gap", "missing_verification", revision=revision)
            )
    for case in dict.fromkeys(edges):
        result = by_case.get(case)
        if result is None:
            if completed:
                findings.append(
                    _finding(
                        "verification_gap",
                        "missing_edge_case",
                        case=case,
                        revision=revision,
                    )
                )
        elif result.exit_code:
            findings.append(
                _finding(
                    "verification_gap",
                    "failed_edge_case",
                    case=case,
                    command=result.command,
                    exit_code=result.exit_code,
                    source=result.source,
                )
            )
    return findings


def _review_log(text: str) -> list:
    if not text.strip():
        return []
    try:
        value = _json(text, "review log")
    except ValueError:
        return [
            _json(line, f"review log line {i}")
            for i, line in enumerate(text.split("\n"), start=1)
            if line.strip()
        ]
    if isinstance(value, dict):
        for key in ("review_rounds", "rounds"):
            if key in value:
                return _list(value[key], f"review log.{key}")
        return [value]
    return _list(value, "review log")


def _review(value, label: str) -> tuple[str, list[dict]]:
    previous = current = None
    for record, key in _records(value, label):
        previous, current = current, {}
        for finding, item in _records(record.get("findings"), f"{key}.findings"):
            ident = _text(finding.get("id"), f"{item}.id")
            severity = _text(finding.get("severity"), f"{item}.severity").lower()
            if severity not in _SEVERITY:
                raise ValueError(
                    f"{item}.severity: unknown review severity {severity!r}"
                )
            current[ident] = max(current.get(ident, 0), _SEVERITY[severity])
    if previous is None:
        return "unobserved", []
    added = sorted(current.keys() - previous.keys())
    worsened = sorted(
        ident
        for ident in current.keys() & previous.keys()
        if current[ident] > previous[ident]
    )
    if added or worsened:
        return "expanding", [
            _finding(
                "review_non_convergence",
                "review_expanding",
                added=added,
                worsened=worsened,
                previous_count=len(previous),
                current_count=len(current),
            )
        ]
    if current and previous == current:
        return "stalled", [
            _finding(
                "review_non_convergence",
                "review_stalled",
                outstanding=sorted(current),
                previous_count=len(previous),
                current_count=len(current),
            )
        ]
    return "converging", []


def sentinel(
    *,
    run: Path | None = None,
    ledger: Path | None = None,
    review_log: Path | None = None,
    diff: Path | None = None,
    repo: str | None = None,
    goal: str | None = None,
) -> dict:
    """Return an advisory recommendation, triggered findings, and review trajectory."""
    if all(path is None for path in (run, ledger, review_log, diff)):
        raise ValueError(
            "sentinel: supply at least one explicit run, ledger, review log, or diff artifact"
        )
    if ledger is None and (repo is not None or goal is not None):
        raise ValueError("sentinel: repo and goal filters require a ledger artifact")

    payload = _object(_json(_read(run, "run"), "run"), "run") if run is not None else {}
    status = payload.get("status", "running")
    if status not in ("running", "completed"):
        raise ValueError("run.status: expected running or completed")
    changed = _paths(payload.get("changed_paths", []), "run.changed_paths")
    diff_head = None
    if diff is not None:
        touched, diff_head = _diff_paths(_read(diff, "diff"))
        changed.update(touched)
    events = _run_events(payload.get("events", []))
    rows = (
        _ledger_rows(_read(ledger, "ledger"), repo, goal) if ledger is not None else []
    )
    ledger_events = _ledger_events(rows)
    ledger_head = _ledger_revision(rows[-1][1]) if rows else None
    declared_revision = _optional_text(payload, "revision", "run")
    revision = events.latest_edit_revision or declared_revision or diff_head
    if revision is None and not events.edited:
        revision = ledger_head or events.revision
    completed = status == "completed" or bool(rows and rows[-1][1]["stage"] == "done")

    if review_log is None:
        trajectory, review_findings = _review(
            payload.get("review_rounds", []), "run.review_rounds"
        )
    else:
        trajectory, review_findings = _review(
            _review_log(_read(review_log, "review log")), "review log"
        )
    findings = _drift(payload, changed) + _spin(events) + _spin(ledger_events)
    bindings = {
        "run": declared_revision,
        "diff": diff_head,
        "events_after_edit": events.latest_edit_revision,
        "ledger_head": ledger_head,
    }
    if (
        completed
        and len({value for value in bindings.values() if value is not None}) > 1
    ):
        findings.append(_finding("verification_gap", "revision_conflict", **bindings))
    findings.extend(
        _verification_findings(
            payload, events, ledger_events.receipts, revision, completed=completed
        )
    )
    findings.extend(review_findings)
    escalate = any(
        finding["kind"] == "verification_gap"
        or finding["code"]
        in {"contract_missing", "contract_mismatch", "review_expanding"}
        for finding in findings
    )
    return {
        "recommendation": "escalate_owner"
        if escalate
        else "reopen_premise"
        if findings
        else "continue",
        "findings": findings,
        "review_trajectory": trajectory,
        "advisory_only": True,
    }
