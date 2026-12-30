"""Opt-in Wave 2 dispatch helpers: auto-stack overlay composition, L23 failover, L38 escalation."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Collection
from pathlib import Path

import agent_run
import gdd_process
import skill_config
from gdd_plan import (
    SKILL,
    config,
    dispatch_run_name,
    ledger_rounds,
    ledger_rows,
    run_state_for,
)

# Recognized provider quota / rate-limit / transient server errors for L23 same-worktree failover.
FAILOVER_ERROR_RE = re.compile(
    r"\b(?:402|429|500|502|503|504|529)\b"
    r"|rate[\s_-]*limit|too many requests|quota|payment required|insufficient[\s_-]*(?:credit|quota|balance)"
    r"|overloaded|service unavailable|bad gateway|gateway timeout|temporarily unavailable"
    r"|upstream[\s_-]*(?:error|timeout|unavailable|failure|disconnect|reset|5\d\d)",
    re.IGNORECASE,
)

TRUTHY = frozenset({"1", "true", "yes", "on"})
FALSY = frozenset({"0", "false", "no", "off"})

# Severity tokens counted when structured findings JSON includes severity/status fields.
CLOSED_FINDING_STATUSES = frozenset({"fixed", "resolved", "dismissed", "closed", "wontfix", "skipped", "invalid"})


def parse_bool_setting(raw: object, *, label: str) -> bool:
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return False
    text = str(raw).strip().lower()
    if not text or text in FALSY:
        return False
    if text in TRUTHY:
        return True
    raise ValueError(f"{label} must be a boolean (true/false/1/0), got {raw!r}")


def auto_stack_enabled(plan: dict | None, *, repo: str | None = None) -> bool:
    """Resolve GDD_AUTO_STACK: env > plan.auto_stack > config > False (default off)."""
    env_raw = os.environ.get("GDD_AUTO_STACK")
    if env_raw is not None and env_raw.strip() != "":
        return parse_bool_setting(env_raw, label="GDD_AUTO_STACK")
    if isinstance(plan, dict) and "auto_stack" in plan and plan["auto_stack"] is not None:
        return parse_bool_setting(plan["auto_stack"], label="run plan auto_stack")
    cfg_raw = config("GDD_AUTO_STACK", default=None, repo=repo, allow_repo=False)
    if cfg_raw is not None and str(cfg_raw).strip() != "":
        return parse_bool_setting(cfg_raw, label="GDD_AUTO_STACK")
    return False


def compose_auto_stack_guidance(repo: str, task_dir: str, repo_name: str, goal: str, stage: str) -> str | None:
    """Compose HOA's portable stack overlays for `repo` into a stage guidance file under `task_dir`.

    Returns the written file path, or None when no portable stack markers match `repo`.
    Uses `hoa_cli.spec.compose` via `importlib` when installed, or falls back to `hoa spec compose --auto-stack`.
    """
    import importlib

    composed_text = ""
    try:
        spec_compose = importlib.import_module("hoa_cli.spec.compose")

        stacks = spec_compose.detect_repo_stacks(Path(repo))
        if not stacks:
            return None
        composed_text = spec_compose.compose_spec(
            auto_stack_dir=Path(repo),
        )
    except ModuleNotFoundError:
        proc = gdd_process.run(
            ["hoa", "spec", "compose", "--auto-stack", repo],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
            raise ValueError(f"GDD_AUTO_STACK failed running 'hoa spec compose --auto-stack': {detail}")
        composed_text = proc.stdout or ""
    if not composed_text.strip():
        return None
    out_dir = Path(task_dir) / f"{repo_name}-{goal}" / "guidance"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"auto-stack-{stage}.md"
    out_path.write_text(composed_text.rstrip("\n") + "\n", encoding="utf-8", newline="\n")
    return str(out_path.resolve())


def is_failover_eligible_state(state: dict, run_dir: str | None) -> tuple[bool, str]:
    """Check whether a previous run ended in a failed/rate-limited/quota/402/429/5xx state."""
    if not isinstance(state, dict) or not state:
        return False, "run state not found"
    obs = agent_run.observed_state(run_dir, state) if run_dir else state.get("state")
    if obs == "done":
        return False, "run already ended in state='done'"
    if obs == "running":
        return False, "run is still running"
    texts = [
        str(state.get("error") or ""),
        str(state.get("note") or ""),
        " ".join(str(e) for e in (state.get("errors") or []) if isinstance(e, str)),
    ]
    if run_dir:
        stderr_path = os.path.join(run_dir, "stderr.log")
        try:
            if os.path.isfile(stderr_path):
                with open(stderr_path, encoding="utf-8", errors="replace") as handle:
                    texts.append(handle.read(8192))
        except OSError:
            pass
    combined = "\n".join(t for t in texts if t)
    if FAILOVER_ERROR_RE.search(combined):
        return True, f"provider/quota failure detected (state={obs})"
    if obs in ("failed", "stale", "killed") and state.get("exit") not in (None, 0):
        return True, f"failed incomplete run (state={obs}, exit={state.get('exit')})"
    return False, f"run state={obs!r} exit={state.get('exit')!r} is not failover-eligible"


def _role_signature(agent: str | None, model: str | None, thinking: str | None, profile: str | None
                    ) -> tuple[str | None, str | None, str | None, str | None]:
    return (
        agent or None,
        model or None,
        thinking or None,
        profile or None,
    )


def select_failover_role(
    role: dict,
    prior_state: dict,
    *,
    prior_failovers: int = 0,
) -> dict | None:
    """Pick the next role from `role['fallback_roles']` that differs from `prior_state`."""
    fallbacks = role.get("fallback_roles")
    if not isinstance(fallbacks, list) or not fallbacks:
        return None
    prior_sig = _role_signature(
        prior_state.get("agent"),
        prior_state.get("observed_model") or prior_state.get("model"),
        prior_state.get("thinking"),
        prior_state.get("profile"),
    )
    start_index = max(0, prior_failovers)
    for idx in range(start_index, len(fallbacks)):
        candidate = fallbacks[idx]
        if not isinstance(candidate, dict):
            continue
        cand_sig = _role_signature(
            candidate.get("agent") or role.get("agent"),
            candidate.get("model"),
            candidate.get("thinking") or role.get("thinking"),
            candidate.get("profile") or role.get("profile"),
        )
        if cand_sig != prior_sig:
            return dict(candidate)
    # Fallback to indexed candidate if prior_state didn't record agent/model cleanly
    if start_index < len(fallbacks) and isinstance(fallbacks[start_index], dict):
        return dict(fallbacks[start_index])
    return None


def resolve_failover_context(
    run_name: str,
    repo: str,
    role: dict,
    *,
    state_path: str,
    repo_name: str,
    goal: str,
    stage: str,
    explicit_override: bool,
    exact: bool = False,
    repos: Collection[str] | None = None,
) -> tuple[dict | None, list[str], str]:
    """Validate `--failover-from <run_name>` and return (selected_fallback_role, dirty_paths, reason)."""
    state, run_dir = run_state_for(run_name)
    if not state or not run_dir:
        raise ValueError(f"--failover-from: no unique recorded run state for {run_name!r}")

    rows = ledger_rows(state_path, repo_name, goal, exact=exact, repos=repos)
    owned_dispatch = any(
        row_stage == stage
        and not note.startswith("exit=")
        and dispatch_run_name(note) == run_name
        for row_stage, note in rows
    )
    if not owned_dispatch:
        raise ValueError(
            f"--failover-from {run_name!r}: run is not a recorded {stage!r} dispatch for "
            f"repo={repo_name!r} goal={goal!r}"
        )
    state_cwd = state.get("cwd")
    if state_cwd and os.path.realpath(str(state_cwd)) != os.path.realpath(repo):
        raise ValueError(
            f"--failover-from {run_name!r}: run cwd {state_cwd!r} does not match repo {repo!r}"
        )
    lineage_path = os.path.join(run_dir, "lineage.json")
    if os.path.isfile(lineage_path):
        try:
            lineage_data = json.loads(Path(lineage_path).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            lineage_data = {}
        if isinstance(lineage_data, dict):
            if lineage_data.get("goal") and str(lineage_data["goal"]) != str(goal):
                raise ValueError(
                    f"--failover-from {run_name!r}: run lineage goal {lineage_data['goal']!r} != {goal!r}"
                )
            if lineage_data.get("stage") and str(lineage_data["stage"]) != str(stage):
                raise ValueError(
                    f"--failover-from {run_name!r}: run lineage stage {lineage_data['stage']!r} != {stage!r}"
                )

    # Enforce single-use consumption: a failed run may be failed over from at most once.
    consumed_token = f"failover_from={run_name}"
    already_consumed = any(
        row_stage == stage
        and not note.startswith("exit=")
        and consumed_token in note.split()
        for row_stage, note in rows
    )
    if already_consumed:
        raise ValueError(
            f"--failover-from {run_name!r}: already consumed by an earlier failover for "
            f"{stage!r} (pass the latest failed run name for a subsequent hop)"
        )

    eligible, reason = is_failover_eligible_state(state, run_dir)
    if not eligible:
        raise ValueError(f"--failover-from {run_name!r}: {reason}")

    # Audit uncommitted worktree changes so the operator sees partial work before takeover.
    proc = gdd_process.run(
        ["git", "-C", repo, "status", "--porcelain=v1", "-uall"],
        capture_output=True,
        text=True,
    )
    dirty_paths = []
    if proc.returncode == 0:
        for line in (proc.stdout or "").splitlines():
            if len(line) >= 4:
                dirty_paths.append(line[3:].strip())

    # Count how many failovers for this stage already happened in the ledger.
    prior_failovers = sum(
        1
        for row_stage, note in rows
        if row_stage == stage and "failover_from=" in note and not note.startswith("exit=")
    )
    chosen = select_failover_role(role, state, prior_failovers=prior_failovers)
    if chosen is None and not explicit_override:
        raise ValueError(
            f"--failover-from {run_name!r}: no unused fallback role available in "
            f"roles.{stage}.fallback_roles — supply --agent/--model explicitly or add fallback_roles"
        )
    return chosen, dirty_paths, reason


def count_open_json_findings(findings_path: str | None) -> int | None:
    """Parse structured JSON findings and count open items; returns None for non-JSON/markdown files."""
    if not findings_path or not os.path.isfile(findings_path):
        return None
    try:
        raw = Path(findings_path).read_text(encoding="utf-8-sig")
    except OSError:
        return None
    stripped = raw.lstrip()
    if not stripped or stripped[0] not in "{[":
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None

    items = None
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        for key in ("findings", "items", "issues", "open_findings"):
            if isinstance(data.get(key), list):
                items = data[key]
                break
        if items is None:
            for key in ("open_findings", "open_count"):
                if type(data.get(key)) is int and data[key] >= 0:
                    return data[key]
    if items is None:
        return None

    open_count = 0
    for item in items:
        if not isinstance(item, dict):
            open_count += 1
            continue
        status = str(item.get("status") or item.get("disposition") or item.get("state") or "").strip().lower()
        if status and status in CLOSED_FINDING_STATUSES:
            continue
        if item.get("resolved") is True or item.get("closed") is True:
            continue
        open_count += 1
    return open_count


def evaluate_escalation(
    stage: str,
    role: dict,
    budgets: dict,
    *,
    findings_path: str | None,
    state_path: str,
    repo_name: str,
    goal: str,
    exact: bool = False,
    repos: Collection[str] | None = None,
) -> tuple[dict | None, str | None]:
    """Evaluate L38 finding-density / non-convergence escalation for `fix` or `implement`.

    Returns `(escalation_role_or_None, trigger_reason_or_None)`.
    When triggered and `escalation_role` is configured, returns `(escalation_role, reason)`.
    When triggered and `escalation_role` is NOT configured, returns `(None, reason)` so caller
    can print a clear advisory without silently changing routing.
    """
    if stage not in ("fix", "implement"):
        return None, None
    threshold = budgets.get("escalate_finding_threshold")
    after_rounds = budgets.get("escalate_after_rounds")
    if threshold is None and after_rounds is None:
        return None, None

    reasons: list[str] = []
    if threshold is not None and findings_path:
        open_count = count_open_json_findings(findings_path)
        if open_count is not None and open_count >= threshold:
            reasons.append(f"open findings {open_count} >= escalate_finding_threshold {threshold}")

    if after_rounds is not None:
        stages = ("fix", "review") if stage == "fix" else (stage,)
        prior_stage = max(
            ledger_rounds(state_path, repo_name, goal, name, exact=exact, repos=repos)
            for name in stages
        )
        if prior_stage >= after_rounds:
            reasons.append(f"prior rounds {prior_stage} >= escalate_after_rounds {after_rounds}")

    if not reasons:
        return None, None

    trigger = "; ".join(reasons)
    esc_role = role.get("escalation_role")
    if isinstance(esc_role, dict) and esc_role:
        return dict(esc_role), trigger
    return None, trigger


def load_operator_tiers(repo: str | None = None) -> dict[str, dict]:
    """Read optional operator-only `[gdd]` `tiers` from `~/.config/hoa/skills.*` (never repo config).

    Supports TOML (`[gdd.tiers.<name>]` parsed directly via tomllib/yaml/json from user skills file)
    or a JSON string value for `tiers` / `GDD_TIERS`. Strictly operator-only (`allow_repo=False`).
    """
    # Check env var first (JSON object mapping tier_name -> tier_plan)
    env_raw = os.environ.get("GDD_TIERS")
    if env_raw and env_raw.strip():
        try:
            parsed = json.loads(env_raw)
        except ValueError as exc:
            raise ValueError(f"GDD_TIERS: invalid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError("GDD_TIERS: expected a JSON object mapping tier names to tier plans")
        return parsed

    # Check user skills.{toml,json,yaml,yml} for nested `[gdd.tiers]` or scalar `tiers` JSON.
    cfg_dir = skill_config.hoa_config_dir()
    skills_path = skill_config.find_stem_file(cfg_dir, skill_config.SKILLS_STEM)
    if skills_path is None:
        return {}
    text = skills_path.read_text(encoding="utf-8-sig")
    ext = skills_path.suffix.lower()
    data: dict = {}
    if ext == ".toml":
        import tomllib

        data = tomllib.loads(text)
    elif ext == ".json":
        data = json.loads(text)
    elif ext in (".yaml", ".yml"):
        import importlib

        try:
            yaml_mod = importlib.import_module("yaml")
        except ModuleNotFoundError:
            sections = skill_config.read_skills_config(skills_path, allow_structured_tables=True)
            scalar_tiers = (sections.get(SKILL) or {}).get("tiers")
            if scalar_tiers is not None:
                data = {SKILL: {"tiers": scalar_tiers}}
            else:
                try:
                    skill_config.read_skills_config(skills_path, allow_structured_tables=False)
                except skill_config.ConfigError as exc:
                    raise ValueError(
                        f"{skills_path}: nested YAML [gdd].tiers requires PyYAML "
                        "(install pyyaml, use skills.toml / skills.json, or set GDD_RUN_PLAN_DEFAULTS)"
                    ) from exc
                return {}
        else:
            try:
                loaded = yaml_mod.safe_load(text)
            except Exception as exc:
                raise ValueError(f"{skills_path}: invalid YAML: {exc}") from exc
            if isinstance(loaded, dict):
                data = loaded
    gdd_section = data.get(SKILL) if isinstance(data, dict) else None
    if not isinstance(gdd_section, dict):
        return {}
    raw_tiers = gdd_section.get("tiers")
    if raw_tiers is None:
        return {}
    if isinstance(raw_tiers, str):
        try:
            raw_tiers = json.loads(raw_tiers)
        except ValueError as exc:
            raise ValueError(f"{skills_path}: [gdd].tiers invalid JSON: {exc}") from exc
    if not isinstance(raw_tiers, dict):
        raise ValueError(f"{skills_path}: [gdd].tiers must be a table/object mapping tier names to plans")
    return raw_tiers


def resolve_tier_plan(
    defaults: dict,
    *,
    override: dict | None = None,
    requested_tier: str | None,
    goal_sizing: str,
    operator_tiers: dict[str, dict],
    plan_problem_fn: Callable[..., str | None],
    merge_plans_fn: Callable[[dict, dict], dict],
) -> tuple[dict, str | None]:
    """Resolve named tier preset from operator [gdd].tiers + defaults['tiers'] + override['tiers'].

    Returns (effective_defaults_without_tiers_key, selected_tier_name_or_None).
    Fails closed if --tier is explicitly given and does not exist.
    """
    defaults_tiers = defaults.get("tiers") if isinstance(defaults.get("tiers"), dict) else {}
    override_tiers = (
        override.get("tiers")
        if isinstance(override, dict) and isinstance(override.get("tiers"), dict)
        else {}
    )
    available_tiers: dict[str, dict] = {**operator_tiers, **defaults_tiers, **override_tiers}
    base_defaults = {k: v for k, v in defaults.items() if k != "tiers"}

    selected: str | None = None
    if requested_tier:
        selected = requested_tier.strip()
        if selected not in available_tiers:
            known = ", ".join(sorted(available_tiers)) or "(none configured)"
            raise ValueError(
                f"--tier {selected!r} not found in GDD_RUN_PLAN_DEFAULTS or [gdd].tiers (available: {known})"
            )
    elif goal_sizing and goal_sizing in available_tiers:
        selected = goal_sizing

    if not selected:
        return base_defaults, None

    tier_preset = available_tiers[selected]
    problem = plan_problem_fn(tier_preset, _allow_tiers=False)
    if problem:
        raise ValueError(f"tier {selected!r}: {problem}")
    merged = merge_plans_fn(base_defaults, tier_preset)
    merged["tier"] = selected
    return merged, selected


def apply_stage_role_overrides(
    stage: str,
    role: dict,
    budgets: dict,
    *,
    failover_role: dict | None,
    findings_path: str | None,
    state_path: str,
    repo_name: str,
    goal: str,
    exact: bool = False,
    repos: Collection[str] | None = None,
) -> tuple[dict, bool]:
    """Compute effective role dict after L23 failover or L38 escalation, plus escalated flag."""
    import sys

    effective = dict(role)
    if failover_role:
        effective.update(failover_role)
        return effective, False
    esc_role, esc_reason = evaluate_escalation(
        stage,
        role,
        budgets,
        findings_path=findings_path,
        state_path=state_path,
        repo_name=repo_name,
        goal=goal,
        exact=exact,
        repos=repos,
    )
    if esc_role:
        effective.update(esc_role)
        print(f"escalation: switched to roles.{stage}.escalation_role ({esc_reason})")
        return effective, True
    if esc_reason:
        print(
            f"gdd: advisory: escalation trigger reached ({esc_reason}), "
            f"but roles.{stage}.escalation_role is not configured",
            file=sys.stderr,
        )
    return effective, False


def print_status_plan(
    plan: dict,
    plan_path: str,
    state_path: str,
    repo_name: str,
    goal: str,
    stages: list[str],
    *,
    runs_dir: str,
    repos: Collection[str] | None = None,
) -> None:
    """Render the RUN PLAN section of `gdd.py status`."""
    from gdd_plan import AGENT_STAGES, STAGE_BUDGETS, accounted_usage

    print()
    print("RUN PLAN")
    print(f"plan: {plan_path}")
    print(json.dumps(plan, ensure_ascii=False, sort_keys=True))
    budgets = plan.get("budgets") or {}
    token_cap = budgets.get("token_cap")
    if token_cap is not None:
        total, unknown = accounted_usage(state_path, repo_name, goal, runs_dir=runs_dir, repos=repos)
        print(f"tokens: {total} used, {unknown} unknown (cap {token_cap})")
    for stage in [name for name in stages if name in AGENT_STAGES]:
        role = (plan.get("roles") or {}).get(stage)
        cap = budgets.get("rounds", {}).get(stage)
        if cap is None:
            cap = STAGE_BUDGETS.get(stage)
        used = ledger_rounds(state_path, repo_name, goal, stage, exact=True, repos=repos)
        if role is None and cap is None and not used:
            continue
        total, unknown = accounted_usage(state_path, repo_name, goal, stage, runs_dir=runs_dir, repos=repos)
        print(
            f"{stage}: rounds={used}/{cap if cap is not None else '-'} "
            f"tokens={total} unknown={unknown}"
        )
