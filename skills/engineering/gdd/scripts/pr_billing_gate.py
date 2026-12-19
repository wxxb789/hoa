"""Opt-in GitHub Actions billing-block CI verification for pr-merge-check.py.

Fail-closed invariants:
- Queries BOTH `commits/{head}/check-runs` (paginated) AND `commits/{head}/status`
  (paginated) so external StatusContext failures/pending states can never slip past.
- Rejects any non-completed check-run on `head`.
- Requires EVERY completed check-run whose conclusion is not in {success, skipped,
  neutral} to pass strict billing-block proof (catches startup_failure, stale,
  action_required, timed_out, cancelled, failure, and unknown conclusions).
- Requires exact count parity between non-passing check-runs and `checks["failing"]`.
- Requires explicit `app.slug == "github-actions"`, `runner_id in (None, 0)`, empty
  `steps`, non-negative duration `<= 15s`, and paginated annotations containing only
  platform paths (`.github` or empty/None) plus an explicit billing/spending-limit
  annotation.
"""

from __future__ import annotations

import json
import re
from datetime import datetime

# Regex is trivially complete for GitHub Actions' fixed billing/spending-limit annotations.
ACTIONS_BILLING_HINT = re.compile(
    r"(?:"
    r"job was not started.*(?:payment|spending limit|billing)"
    r"|recent account payments have failed"
    r"|spending limit (?:needs to be increased|exceeded|reached)"
    r"|actions spending limit"
    r"|check the ['\"]?billing\s*&\s*plans['\"]? section"
    r")",
    re.IGNORECASE,
)
MAX_BILLING_FAILURE_SECS = 15.0
PASSING_CHECK_RUN_CONCLUSIONS = frozenset({"success", "skipped", "neutral"})
PASSING_STATUS_CONTEXT_STATES = frozenset({"success"})


def _run_duration_seconds(run: dict) -> float | None:
    started = run.get("started_at")
    completed = run.get("completed_at")
    if not isinstance(started, str) or not isinstance(completed, str):
        return None
    try:
        t0 = datetime.fromisoformat(started)
        t1 = datetime.fromisoformat(completed)
    except (ValueError, TypeError):
        return None
    elapsed = (t1 - t0).total_seconds()
    if elapsed < 0.0:
        return None
    return elapsed


def _is_platform_annotation_path(path: object) -> bool:
    return path is None or (isinstance(path, str) and path.strip() in ("", ".github"))


def is_billing_blocked_run(run: dict, annotations: list[dict], job: dict | None) -> tuple[bool, str]:
    """Pure. Return (True, detail) iff structured API JSON proves a GitHub Actions billing block."""
    app = run.get("app")
    slug = app.get("slug") if isinstance(app, dict) else None
    if slug != "github-actions":
        return False, f"non-Actions check app {slug!r}"
    if not isinstance(job, dict):
        return False, "could not verify GitHub Actions job metadata"
    runner_id = job.get("runner_id")
    if runner_id is not None and (type(runner_id) is not int or runner_id != 0):
        return False, f"Actions job ran on runner_id={runner_id!r}"
    steps = job.get("steps")
    if not isinstance(steps, list) or len(steps) > 0:
        count = len(steps) if isinstance(steps, list) else "invalid"
        return False, f"Actions job has non-empty steps ({count})"
    duration = _run_duration_seconds(run)
    if duration is None:
        return False, "missing or invalid started_at/completed_at timestamps"
    if duration > MAX_BILLING_FAILURE_SECS:
        return False, (
            f"check-run ran for {duration:.0f}s "
            f"(exceeds {MAX_BILLING_FAILURE_SECS:.0f}s billing cap)"
        )
    if not annotations:
        return False, "no annotations"
    non_platform = [
        str(entry.get("path"))
        for entry in annotations
        if not isinstance(entry, dict) or not _is_platform_annotation_path(entry.get("path"))
    ]
    if non_platform:
        return False, f"code/test annotation at {non_platform[0]!r}"
    messages = [
        str(entry.get("message", ""))
        for entry in annotations
        if isinstance(entry.get("message"), str)
    ]
    joined = " ".join(messages).strip()
    if not any(ACTIONS_BILLING_HINT.search(msg) for msg in messages):
        return False, joined or "no GitHub Actions billing annotation"
    return True, joined


def _flatten_slurped_list(payload: object, label: str, error_cls: type[Exception]) -> list[dict]:
    if not isinstance(payload, list):
        raise error_cls(f"{label}: expected JSON array")
    items: list[dict] = []
    for entry in payload:
        if isinstance(entry, list):
            for sub in entry:
                if not isinstance(sub, dict):
                    raise error_cls(f"{label}: expected JSON object entry")
                items.append(sub)
        elif isinstance(entry, dict):
            items.append(entry)
        else:
            raise error_cls(f"{label}: expected JSON object entry")
    return items


def _check_status_contexts(owner: str, name: str, head: str, repo: str, sh_fn, error_cls) -> tuple[bool, str]:
    raw = sh_fn(
        [
            "gh", "api", "--paginate", "--slurp",
            f"repos/{owner}/{name}/commits/{head}/status?per_page=100",
        ],
        cwd=repo,
    )
    try:
        payload = json.loads(raw or "[]")
    except ValueError as exc:
        raise error_cls(f"gh api commit status: malformed JSON: {exc}") from exc
    pages = payload if isinstance(payload, list) else [payload]
    for page in pages:
        if not isinstance(page, dict):
            raise error_cls("gh api commit status: expected JSON object page")
        statuses = page.get("statuses", [])
        if not isinstance(statuses, list):
            raise error_cls("gh api commit status: expected statuses array")
        for status in statuses:
            if not isinstance(status, dict):
                return False, "malformed StatusContext entry on head"
            state = str(status.get("state") or "").strip().lower()
            if state not in PASSING_STATUS_CONTEXT_STATES:
                ctx = status.get("context") or "<unnamed>"
                return False, f"non-passing StatusContext {ctx!r} (state={state or 'unknown'})"
    return True, "ok"


def _fetch_non_passing_check_runs(
    owner: str, name: str, head: str, repo: str, sh_fn, error_cls
) -> tuple[list[dict] | None, str]:
    raw = sh_fn(
        [
            "gh", "api", "--paginate", "--slurp",
            f"repos/{owner}/{name}/commits/{head}/check-runs?per_page=100",
        ],
        cwd=repo,
    )
    try:
        payload = json.loads(raw or "[]")
    except ValueError as exc:
        raise error_cls(f"gh api check-runs: malformed JSON: {exc}") from exc
    pages = payload if isinstance(payload, list) else [payload]
    non_passing: list[dict] = []
    for page in pages:
        if not isinstance(page, dict):
            raise error_cls("gh api check-runs: expected JSON object page")
        runs = page.get("check_runs", [])
        if not isinstance(runs, list):
            raise error_cls("gh api check-runs: expected check_runs array")
        for run in runs:
            if not isinstance(run, dict):
                return None, "malformed check-run entry on head"
            status = str(run.get("status") or "").strip().lower()
            if status != "completed":
                run_name = run.get("name") or run.get("id") or "<unnamed>"
                return None, f"check-run {run_name!r} is not completed (status={status or 'unknown'})"
            conclusion = str(run.get("conclusion") or "").strip().lower()
            if conclusion not in PASSING_CHECK_RUN_CONCLUSIONS:
                if type(run.get("id")) is not int:
                    return None, "non-passing check-run missing integer id"
                non_passing.append(run)
    return non_passing, "ok"


def verify_billing_blocked_ci(
    owner: str,
    name: str,
    head: str,
    repo: str,
    checks: dict,
    *,
    head_verified: bool,
    gates_rc: int | None,
    sh_fn,
    sh_raw_fn,
    error_cls: type[Exception],
) -> tuple[bool, str]:
    """Verify every failed check on `head` is an Actions billing block (never bypasses pending)."""
    if not head_verified or gates_rc != 0:
        return False, "billing-blocked override requires --verified-head match and --gates-rc 0"
    if checks["pending"] > 0:
        return False, "checks pending"
    if checks["failing"] == 0:
        return False, "no failing checks to excuse"

    status_ok, status_detail = _check_status_contexts(owner, name, head, repo, sh_fn, error_cls)
    if not status_ok:
        return False, status_detail

    non_passing, runs_detail = _fetch_non_passing_check_runs(
        owner, name, head, repo, sh_fn, error_cls
    )
    if non_passing is None:
        return False, runs_detail
    if not non_passing:
        return False, "no failed check-runs found on head"
    if len(non_passing) != checks["failing"]:
        return False, (
            f"failed check-run count mismatch on head "
            f"(check-runs={len(non_passing)}, rollup failing={checks['failing']})"
        )

    for run in non_passing:
        check_id = run["id"]
        ann_raw = sh_fn(
            [
                "gh", "api", "--paginate", "--slurp",
                f"repos/{owner}/{name}/check-runs/{check_id}/annotations?per_page=100",
            ],
            cwd=repo,
        )
        try:
            ann_payload = json.loads(ann_raw or "[]")
        except ValueError as exc:
            raise error_cls(
                f"gh api annotations for check-run {check_id}: malformed JSON"
            ) from exc
        annotations = _flatten_slurped_list(
            ann_payload, f"gh api annotations for check-run {check_id}", error_cls
        )
        rc, job_out, _ = sh_raw_fn(
            ["gh", "api", f"repos/{owner}/{name}/actions/jobs/{check_id}"], cwd=repo
        )
        job = None
        if rc == 0:
            try:
                parsed_job = json.loads(job_out)
                if isinstance(parsed_job, dict):
                    job = parsed_job
            except ValueError:
                job = None
        ok, detail = is_billing_blocked_run(run, annotations, job)
        if not ok:
            return False, f"check-run {check_id}: {detail}"
    return True, f"{len(non_passing)} billing-blocked check-run(s) verified on {head[:7]}"
