#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""Goal-driven delivery stage dispatcher.

Renders one stage prompt from a template, guards against two writers in one
worktree, records the increment in the delivery ledger, and launches a headless
agent run through a launcher adapter.

Usage:
    gdd.py stage --repo PATH --goal 0041 --stage implement
    gdd.py stage --repo PATH --goal 0041 --stage simplify --dry-run
    gdd.py stage --repo PATH --goal 0041 --stage apply --findings FILE --wait
    gdd.py setup --repo PATH --goal 0041 [--plan-file FILE]
    gdd.py status --repo PATH --goal 0041

Agent stages: implement, simplify, apply, review, fix. Every other stage is
mechanical and belongs to the orchestrator.

Environment or operator config file:
    GDD_STATE_FILE  ledger path passed to delivery-state.py
                    (default ${XDG_STATE_HOME:-$HOME/.local/state}/hoa/gdd/ledger.tsv)
    GDD_TASK_ROOT   prompt/state root
                    (default ${XDG_STATE_HOME:-$HOME/.local/state}/hoa/gdd/tasks)
    GDD_RUN_ROOT    run root exported to the launcher and used when it prints no
                    run dir (default ${XDG_STATE_HOME:-$HOME/.local/state}/hoa/gdd/runs)
    GDD_LAUNCHER    launcher command (default <script dir>/agent_run.py)
    GDD_AGENT       agent CLI exported to the launcher when set
                    (agent_run.py: a built-in or custom route; default omp)
    GDD_PROFILE     OMP profile forwarded as --profile when agent is omp or omitted
    GDD_TEMPLATES   template root
                    (default <script dir>/../references/stage-templates)
    GDD_GOAL_GLOB   goal-contract glob (default docs/goals/*<goal>*.md)
    GDD_BASE_BRANCH default base branch name (default: remote HEAD, else main)
    GDD_CYCLE_TIMING
                    opt in to the active-cycle dispatch cap and status timing (default: off)
    GDD_WORKER_GUIDANCE_FILE
                    optional operator-maintained worker guidance file; when set,
                    must exist and is injected as a Read-first pointer into
                    implement/apply/fix prompts (unset = zero overhead)
    GDD_RUN_PLAN_DEFAULTS
                    JSON defaults `setup` merges under --plan-file
    GDD_MODEL, GDD_THINKING, GDD_MAX_TIME
                    passed to the launcher only when set; never defaulted here
    GDD_OMP_STAGE_SKILLS
                    OMP stage-scoped skill control (`all` opts out of default
                    `--no-skills`; or `stage=skill` / JSON map for `--skill`)
    GDD_STAGES      skills bound to stage slots, JSON (references/stage-slots.md)

All keys above resolve through the shared resolver: flag, then run plan role
(where applicable), then environment, then [gdd] in
$XDG_CONFIG_HOME/hoa/skills.{toml,json,yaml,yml} (fallback ~/.config/hoa/skills.toml),
then the default (only GDD_GOAL_GLOB is allowlisted in <repo>/.hoa/skills.*).
The rule is owned by hoa-skill-port.

Launcher contract (agent_run.py is the bundled implementation):
    <launcher> start --name SLUG --prompt FILE --schema FILE [--cwd DIR] [--model M] [--thinking L]
                     [--max-time D]
    <launcher> list | status SLUG | result SLUG | answer SLUG | kill SLUG

The launcher owns <run_root>/<date>/<SLUG>/state.json with at least
{"name","state","exit","cwd","started","ended","duration_s"} (state is one of
running|done|killed|failed|unknown) and answer.md holding the final assistant text.
--schema is references/stage-result.schema.json; a launcher that checks the answer against
it records state.result (valid|invalid|missing) and writes result.json when valid.
This tool polls that file and treats a missing file as unknown, never success; a
`running` run whose recorded runner and agent pids are both gone reads as `stale`
unless the run is externally owned; a launcher that records neither `pid` nor
`agent_pid` is trusted as recorded.
A run that records `"execution_owner": "external"` belongs to an orchestrator
adapter: it reserves its worktree while running or unknown, regardless of local
monitor liveness, until a terminal state or finalized marker is recorded.

Each successful launch also writes a best-effort lineage sidecar, `lineage.json`
inside the run directory, holding the goal and stage of this dispatch. A launcher
that writes its own lineage fields first keeps them: the dispatcher merges. A
sidecar failure warns on stderr and never affects the run or the ledger.
"""

# Python 3.15 defers these until first use (PEP 810), so `--help` and light verbs skip the runner,
# the nonconvergence engine and the freeze gate. Older interpreters ignore the name and import
# eagerly. None of these modules has an import side effect a light verb depends on.
__lazy_modules__ = [
    "agent_run", "freeze_gate", "gdd_commit", "gdd_launch", "gdd_plan", "gdd_slots",
    "gdd_stage", "gdd_wave2", "nonconvergence", "repo_identity", "stage_result",
]

import argparse
import json
import os
import shlex
import sys
import time as time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from subprocess import CalledProcessError

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
sys.dont_write_bytecode = True  # no __pycache__ inside an installed skill
import agent_run as agent_run
import gdd_process
import gdd_slots
import skill_config
import stage_result
from gdd_commit import (
    execute_commit,
    git_inventory,
    pending_paths,
    process_detail,
    scope_diff,
    scope_run,
    scope_status,
    scope_tool,
)
from gdd_launch import (
    active_runs,
    launch,
    lineage_payload as lineage_payload,
    resolve_lineage_dir as resolve_lineage_dir,
    still_running as still_running,
    write_lineage_sidecar as write_lineage_sidecar,
)
from gdd_plan import (
    AGENT_STAGES,
    DELIVERY_STATE,
    STAGE_BUDGETS,
    LaunchError,
    LedgerError,
    accounted_usage,
    base_ref,
    budget_problem,
    config,
    configured_gates,
    duration_seconds as duration_seconds,
    find_run_plan_path,
    forwarded_duration,
    ledger_append,
    ledger_rounds,
    merge_plans,
    plan_problem,
    plan_run_name as plan_run_name,
    read_plan_source,
    read_run_plan,
    resolve_field,
    run_plan_path,
    run_root,
    state_file,
    task_root,
    unused_plan_run_name as unused_plan_run_name,
    write_run_plan,
)
from gdd_stage import (
    AUTHORING_STAGES,
    DIFF_STAGES,
    HardDispatchProblem,
    dispatch_problems,
    goal_cycle_budget_spec,
    goal_sizing_header,
    goal_state_header,
    inject_probe_report,
    inject_worker_guidance,
    render_template,
    resolve_goal_file,
    resolve_guidance_file,
    StageRun,
    wait_for_stage,
    write_stage_prompt,
)
import gdd_wave2
import freeze_gate
import nonconvergence
from repo_identity import normalize_repo as repo_key
from repo_identity import repo_legacy_names

STAGES = [
    "setup",
    "contract",
    "implement",
    "verify",
    "simplify",
    "apply",
    "review",
    "fix",
    "gates",
    "pr",
    "babysit",
    "merge",
    "done",
    "blocked",
]
NEEDS_FINDINGS = {"apply", "fix"}

DEFAULT_LAUNCHER = os.path.join(SCRIPT_DIR, "agent_run.py")
DEFAULT_TEMPLATES = os.path.normpath(
    os.path.join(SCRIPT_DIR, "..", "references", "stage-templates")
)


def fail(message, code=2):
    print(f"gdd: {message}", file=sys.stderr)
    sys.exit(code)


def git(repo, *args):
    proc = gdd_process.run(["git", "-C", repo, *args], capture_output=True, text=True)
    if proc.returncode != 0:
        reason = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        fail(f"git {' '.join(args)} failed: {reason.splitlines()[0]}")
    return proc.stdout.strip()


def resolve_ref(repo, value):
    """Commit SHA for a supplied endpoint; the value unchanged when git cannot resolve it."""
    if not value:
        return value
    proc = gdd_process.run(
        ["git", "-C", repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{value}^{{commit}}"],
        capture_output=True,
        text=True,
    )
    resolved = (proc.stdout or "").strip()
    return resolved if proc.returncode == 0 and resolved else value


def _stage_refusal(reasons, *, oracle=None, stage=None, comparison=None):
    signal = nonconvergence.refusal(reasons)
    if signal["status"] == "NONCONVERGENT":
        signal = nonconvergence.record_premise_reopen(oracle, stage, comparison, signal)
    print(json.dumps(signal), file=sys.stderr)
    return 3


def cmd_stage(args):
    if args.stage not in STAGES:
        fail(f"invalid stage {args.stage!r}; expected one of: {', '.join(STAGES)}")
    if args.stage in NEEDS_FINDINGS:
        if not args.findings:
            fail("--findings is required for stage " + args.stage)
        if not os.path.isfile(args.findings):
            fail(f"--findings file does not exist: {args.findings}")
    elif args.findings:
        fail(
            f"--findings is only consumed by apply/fix stages, not {args.stage}; "
            "for implement, point GDD_GOAL_GLOB at the contract/brief file"
        )
    if args.guidance_file is not None and args.stage not in AUTHORING_STAGES:
        fail(
            f"--guidance-file is only consumed by authoring stages "
            f"({', '.join(AUTHORING_STAGES)}), not {args.stage}"
        )
    if getattr(args, "probe_report", None) is not None and args.stage != "review":
        fail(f"--probe-report is only consumed by the read-only review stage, not {args.stage}")
    if getattr(args, "land", False) and args.stage != "fix":
        fail(f"--land marks a fix for a refused merge (the land-fix slot), not {args.stage}")

    # Timing is operator-only; don't discover a repo just to reject a mechanical stage.
    timing_setting = config("GDD_CYCLE_TIMING", default="", repo=False, allow_repo=False)
    timing_enabled = timing_setting is True or str(timing_setting).strip().lower() in ("1", "true", "yes", "on")
    mechanical_error = None
    if args.stage not in AGENT_STAGES:
        mechanical_error = (
            f"stage {args.stage!r} is mechanical and belongs to the orchestrator, "
            f"not the agent (agent stages: {', '.join(sorted(AGENT_STAGES))})"
        )
        if not timing_enabled:
            fail(mechanical_error)

    if not os.path.isdir(args.repo):
        fail(f"--repo is not a directory: {args.repo}")
    repo = os.path.realpath(git(args.repo, "rev-parse", "--show-toplevel"))
    repo_names = repo_legacy_names(repo)
    repo_name = repo_names[0]
    repo_keys = frozenset(repo_names)
    plan = read_run_plan(repo_name, args.goal, legacy_repos=repo_names)
    role = ((plan or {}).get("roles") or {}).get(args.stage) or {}
    guidance_file = (
        resolve_guidance_file(
            flag=args.guidance_file,
            repo=repo,
            plan_value=(plan or {}).get("worker_guidance_file"),
        )
        if args.stage in AUTHORING_STAGES
        else None
    )

    goal_file = resolve_goal_file(repo, args.goal)
    base = args.base or git(
        repo, "merge-base", base_ref(repo, flag=args.base_branch), "HEAD"
    )
    head = args.head or git(repo, "rev-parse", "HEAD")
    # Resolve supplied endpoints to commit SHAs: `--base <sha> --head HEAD` names one commit
    # twice, and a string compare would call that a non-empty range. A value git cannot resolve
    # is kept literally, so a caller may pass a SHA from another checkout.
    base = resolve_ref(repo, base)
    head = resolve_ref(repo, head)

    # Harness fixtures can skip advisory checks for synthetic goals, not hard limits.
    guard_off = os.environ.get("GDD_DISPATCH_GUARDS", "on").lower() in (
        "off",
        "0",
        "false",
        "no",
    )
    snapshot_tool = None
    status = None
    dirty = ()
    if not guard_off and args.stage in ("implement", *DIFF_STAGES):
        tool = scope_tool()
        status = scope_status(tool, repo, args.goal)
        inventory = git_inventory(repo)
        if status:
            scope = scope_diff(
                tool,
                repo,
                args.goal,
                preview_state=status["state_file"] if args.dry_run else None,
            )
            dirty = pending_paths(inventory, scope["excluded_preexisting_paths"]) | set(
                scope["overlapping_paths"]
            )
        else:
            dirty = pending_paths(inventory)
            if args.stage == "implement" and not inventory:
                snapshot_tool = tool

    budget_raw, budget = goal_cycle_budget_spec(goal_file) if args.stage == "implement" else (None, None)
    active_seconds = None
    if timing_enabled:
        import importlib.util

        spec = importlib.util.spec_from_file_location("delivery_state", DELIVERY_STATE)
        ds_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ds_mod)
        rows = [
            row for row in ds_mod.read_rows(os.path.expanduser(state_file(repo=repo)))
            if row["repo"] in repo_keys and row["goal"] == args.goal
        ]
        _, _, active_seconds = ds_mod.summarize_cycle_timing(rows)

    force = args.force or guard_off
    problems = dispatch_problems(
        args.stage,
        goal_file,
        goal_state_header(goal_file) if args.stage == "implement" and not force else "",
        sorted(dirty),
        base,
        head,
        bool(status),
        force=force,
        cycle_budget_raw=budget_raw,
        cycle_budget=budget,
        active_cycle_seconds=active_seconds,
    )
    if problems:
        for problem in problems:
            print(f"gdd: {problem}", file=sys.stderr)
        if any(isinstance(problem, HardDispatchProblem) for problem in problems):
            print(
                "gdd: dispatch refused (hard cycle-budget stop cannot be bypassed with --force; "
                "fix header, reslice, or replan)",
                file=sys.stderr,
            )
        else:
            print("gdd: dispatch refused (use --force to override)", file=sys.stderr)
        return 3

    if mechanical_error is not None:
        fail(mechanical_error)
    slots = gdd_slots.goal_slots(repo, plan, getattr(args, "bind", None) or ())
    if isinstance(slots, gdd_slots.SlotProblem):
        return slots.refuse()
    templates = os.path.expanduser(
        config("GDD_TEMPLATES", flag=args.templates, default=DEFAULT_TEMPLATES, allow_repo=False)
    )
    launcher = os.path.expanduser(
        config("GDD_LAUNCHER", flag=args.launcher, default=DEFAULT_LAUNCHER, allow_repo=False)
    )
    template_path = os.path.join(templates, args.stage + ".md")
    if not os.path.isfile(template_path):
        fail(f"template not found: {template_path}")
    with open(template_path, encoding="utf-8") as handle:
        template_text = handle.read()

    oracle = None
    if not args.dry_run:
        try:
            oracle = nonconvergence.stage_oracle(
                repo, args.goal, goal_file, required=args.require_oracle or bool(args.challenge_receipt),
            )
            target_head = head if args.head or args.stage not in AUTHORING_STAGES else None
            verification, reasons, comparison = nonconvergence.reconcile(
                oracle, repo_name, args.stage, args.challenge_receipt, target_head=target_head,
            ) if oracle else (None, [], None)
        except (OSError, ValueError) as error:
            return _stage_refusal([{"code": "oracle_missing_or_invalid", "detail": str(error)}])
        if reasons:
            return _stage_refusal(reasons, oracle=oracle, stage=args.stage, comparison=comparison)
        if oracle and args.stage not in AUTHORING_STAGES:
            if verification is None:
                code = "oracle_requires_commit" if git_inventory(repo) else "oracle_verification_required"
                return _stage_refusal([{"code": code, "detail": "run oracle-verify on the exact clean HEAD before inspection"}])
            if verification["status"] != "VERIFIED":
                code = "oracle_requires_commit" if verification["status"] == "PENDING_COMMIT" else "oracle_verification_failed"
                return _stage_refusal([{"code": code}])
            if verification["head_sha"] != head:
                return _stage_refusal([{"code": "oracle_head_mismatch", "target_head": head, "verified_head": verification["head_sha"]}])
        if verification and verification.get("receipt"):
            print(f"oracle evidence: {verification['receipt']}")

    rounds_state = os.path.expanduser(state_file())
    rounds_seen = ledger_rounds(
        rounds_state, repo_name, args.goal, args.stage, repos=repo_keys
    )
    budgets = (plan or {}).get("budgets") or {}
    failover_from = getattr(args, "failover_from", None)
    failover_role = None
    if failover_from:
        explicit_override = any(
            getattr(args, k, None) for k in ("agent", "model", "thinking", "profile")
        )
        failover_role, dirty_paths, failover_reason = gdd_wave2.resolve_failover_context(
            failover_from,
            repo,
            role,
            state_path=rounds_state,
            repo_name=repo_name,
            goal=args.goal,
            stage=args.stage,
            explicit_override=explicit_override,
            repos=repo_keys,
        )
        print(f"failover: from={failover_from} ({failover_reason})")
        if dirty_paths:
            print(f"failover worktree changes ({len(dirty_paths)}): {', '.join(dirty_paths[:10])}")
    cap = budgets.get("rounds", {}).get(args.stage)
    if cap is None:
        cap = STAGE_BUDGETS.get(args.stage)
    if not (failover_from and args.stage in ("implement", "fix")):
        budget_message = budget_problem(
            args.stage, rounds_seen, cap, over_budget=args.over_budget
        )
        if budget_message:
            print(f"gdd: {budget_message}", file=sys.stderr)
            return 3

    token_cap = budgets.get("token_cap")
    if token_cap is not None and not args.over_budget:
        used, unknown = accounted_usage(rounds_state, repo_name, args.goal, repos=repo_keys)
        if unknown > 0:
            print(
                f"gdd: {args.stage}: goal {args.goal} has {unknown} attempt(s) with unknown "
                f"token usage ({used} used); cannot verify token cap {token_cap} — pass "
                "--over-budget only if a different attempt is worth the tokens",
                file=sys.stderr,
            )
            return 3
        if used >= token_cap:
            print(
                f"gdd: {args.stage}: goal {args.goal} token cap {token_cap} reached "
                f"({used} used, {unknown} unknown) — pass --over-budget only if a "
                "different attempt is worth the tokens",
                file=sys.stderr,
            )
            return 3

    gates = args.gates
    if not gates:
        legacy = os.environ.get("GDD_GATES", "").strip()
        gates = (
            legacy
            if legacy and not legacy.startswith("[")
            else "\n".join(configured_gates(repo=repo)) or "-"
        )
    findings = (
        os.path.abspath(os.path.expanduser(args.findings)) if args.findings else "-"
    )

    variables = {
        "REPO_PATH": repo,
        "REPO_NAME": repo_name,
        "GOAL": args.goal,
        "GOAL_FILE": goal_file,
        "BASE_SHA": base,
        "HEAD_SHA": head,
        "GATES": gates,
        "FINDINGS_FILE": findings,
        "DATE": datetime.now().strftime("%Y-%m-%d"),
        "RESULT_SCHEMA": stage_result.SCHEMA,
    }
    rendered = render_template(template_text, variables)
    stack_guidance = None
    if args.stage in AUTHORING_STAGES and gdd_wave2.auto_stack_enabled(plan, repo=repo):
        stack_guidance = gdd_wave2.compose_auto_stack_guidance(
            repo, task_root(), repo_name, args.goal, args.stage
        )
    rendered = inject_worker_guidance(
        args.stage, rendered, guidance_file, stack_guidance_file=stack_guidance
    )
    rendered = inject_probe_report(
        args.stage, rendered, getattr(args, "probe_report", None), expected_head=head
    )
    notes = (plan or {}).get("notes") or []
    rendered = gdd_slots.attach(rendered, slots.for_stage("land-fix" if getattr(args, "land", False) else args.stage))
    prompt_path = write_stage_prompt(
        task_root(), repo_name, args.goal, args.stage, rendered, notes
    )
    print(f"prompt: {prompt_path}")

    running = [] if args.dry_run else active_runs(repo)
    if running and not args.force:
        names = ", ".join(name for name, _ in running)
        fail(
            f"refusing to start: run(s) still active in {repo}: {names} "
            "(use --force to override)",
            3,
        )

    if snapshot_tool and args.dry_run:
        print("scope snapshot: would record a clean baseline before launching")
    elif snapshot_tool:
        if git_inventory(repo):
            fail(
                "worktree changed before the automatic snapshot; review the dirt and run snapshot explicitly",
                3,
            )
        snapshot = scope_run(snapshot_tool, repo, args.goal, "snapshot")
        snapshot.check_returncode()
        print(f"scope snapshot: {json.loads(snapshot.stdout)['state_file']}")

    if args.dry_run:
        print("----- first 5 lines -----")
        with open(prompt_path, encoding="utf-8") as handle:
            for index, line in enumerate(handle):
                if index >= 5:
                    break
                print(line.rstrip("\n"))
        return 0

    effective_role, escalated = gdd_wave2.apply_stage_role_overrides(
        args.stage,
        role,
        budgets,
        failover_role=failover_role,
        findings_path=findings if findings != "-" else None,
        state_path=rounds_state,
        repo_name=repo_name,
        goal=args.goal,
        repos=repo_keys,
    )

    agent = resolve_field(args.agent, effective_role.get("agent"), config("GDD_AGENT", repo=repo))
    model = resolve_field(args.model, effective_role.get("model"), config("GDD_MODEL", repo=repo))
    thinking = resolve_field(
        args.thinking, effective_role.get("thinking"), config("GDD_THINKING", repo=repo)
    )
    max_time = resolve_field(
        args.max_time,
        effective_role.get("max_time") or budgets.get("max_time"),
        config("GDD_MAX_TIME", repo=repo),
    )
    profile_explicit = args.profile is not None or bool(effective_role.get("profile"))
    profile = resolve_field(
        args.profile, effective_role.get("profile"), config("GDD_PROFILE", repo=repo)
    )
    # Ambient GDD_PROFILE (env/config) applies only when using the bundled headless runner
    # targeting omp (or omitted agent, which defaults to omp) — never for custom/external
    # launchers or non-omp routes. An explicit --profile flag or role.profile is always
    # forwarded so an unsupported launcher or route fails clearly.
    using_bundled_runner = os.path.realpath(launcher) == os.path.realpath(
        DEFAULT_LAUNCHER
    )
    if (
        profile
        and not profile_explicit
        and (not using_bundled_runner or (agent and agent != "omp"))
    ):
        profile = None
    if isinstance(max_time, (int, float)) and not isinstance(max_time, bool):
        max_time = forwarded_duration(max_time)
    stage_omp_skills = using_bundled_runner and (not agent or agent == "omp")
    lineage_extra = {}
    if failover_from:
        lineage_extra["failover_from"] = failover_from
    if escalated:
        lineage_extra["escalated"] = True
    if oracle and args.stage not in AUTHORING_STAGES and (git_inventory(repo) or git(repo, "rev-parse", "HEAD") != head):
        return _stage_refusal([{"code": "oracle_worktree_changed_before_dispatch", "target_head": head}])
    try:
        run_name, run_dir, launch_run_root = launch(
            launcher,
            prompt_path,
            repo,
            args.goal,
            args.stage,
            agent,
            model,
            thinking,
            max_time,
            attempt=rounds_seen + 1 if plan is not None or oracle else None,
            profile=profile,
            stage_omp_skills=stage_omp_skills,
            with_skills=args.with_skills,
            skills=args.skill,
            lineage_extra=lineage_extra or None,
        )
    except (LaunchError, OSError) as exc:
        message = str(exc).strip() or exc.__class__.__name__
        first_line = message.splitlines()[0]
        print(f"gdd: launch failed: {first_line}", file=sys.stderr)
        ledger_append(
            repo,
            args.goal,
            "blocked",
            base,
            head,
            gates,
            note=f"launch-failed: {first_line}",
        )
        return 3

    dispatch_note = f"run={run_name}"
    if failover_from:
        dispatch_note += f" failover_from={failover_from}"
    if escalated:
        dispatch_note += " escalated=true"
    ledger_append(
        repo,
        args.goal,
        args.stage,
        base,
        head,
        gates,
        next_stage=args.stage,
        note=dispatch_note,
        rounds=rounds_seen + 1 if args.stage in ("simplify", "review") else None,
    )
    if oracle:
        nonconvergence.record_dispatch(
            oracle, run_name, run_dir, launch_run_root, args.stage,
            findings if findings != "-" else None,
        )
    print(f"run: {run_name}")
    print(f"run_dir: {run_dir}")
    print(
        f"poll: GDD_RUN_ROOT={shlex.quote(launch_run_root)} {launcher} status {run_name}"
    )

    if args.wait:
        return wait_for_stage(
            StageRun(
                repo=repo,
                goal=args.goal,
                stage=args.stage,
                base=base,
                head=head,
                head_supplied=bool(args.head),
                gates=gates,
                has_plan=plan is not None,
                agent=agent,
                model=model,
                thinking=thinking,
                rounds_seen=rounds_seen,
                run_name=run_name,
                run_dir=run_dir,
            ),
            fail=fail,
            git=git,
            complete=lambda: _finish_oracle(
                oracle, repo_name, args.stage, args.challenge_receipt,
                target_head=head if args.stage not in AUTHORING_STAGES else None,
            ),
        )
    return 0


def _finish_oracle(oracle, repo_name, stage, challenge_receipt, *, target_head):
    if not oracle:
        return 0
    verification, reasons, comparison = nonconvergence.reconcile(
        oracle, repo_name, stage, challenge_receipt, target_head=target_head, completing=True,
    )
    if reasons:
        return _stage_refusal(reasons, oracle=oracle, stage=stage, comparison=comparison)
    if verification:
        print(json.dumps(verification))
    if verification and verification["status"] == "FAILED":
        return _stage_refusal([{"code": "oracle_verification_failed"}])
    if target_head is not None and (not verification or verification["status"] != "VERIFIED"):
        return _stage_refusal([{"code": "oracle_requires_commit"}])
    if target_head is not None and verification["head_sha"] != target_head:
        return _stage_refusal([{"code": "oracle_head_mismatch", "target_head": target_head, "verified_head": verification["head_sha"]}])
    return 0


def cmd_setup(args):
    """Write the goal's run plan and record one setup row; never invent a field."""
    if not os.path.isdir(args.repo):
        fail(f"--repo is not a directory: {args.repo}")
    repo = os.path.realpath(git(args.repo, "rev-parse", "--show-toplevel"))
    repo_name = repo_key(repo)
    defaults = {}
    defaults_path = config("GDD_RUN_PLAN_DEFAULTS", allow_repo=False)
    if defaults_path:
        defaults = read_plan_source(defaults_path, "GDD_RUN_PLAN_DEFAULTS")
    override = read_plan_source(args.plan_file, "--plan-file") if args.plan_file else {}
    operator_tiers = gdd_wave2.load_operator_tiers(repo=repo)
    goal_file = resolve_goal_file(repo, args.goal)
    goal_sizing = goal_sizing_header(goal_file)
    effective_defaults, selected_tier = gdd_wave2.resolve_tier_plan(
        defaults,
        override=override,
        requested_tier=getattr(args, "tier", None),
        goal_sizing=goal_sizing,
        operator_tiers=operator_tiers,
        plan_problem_fn=plan_problem,
        merge_plans_fn=merge_plans,
    )
    path = run_plan_path(repo_name, args.goal)
    plan = merge_plans(effective_defaults, override)
    slots = gdd_slots.goal_slots(repo, plan)
    if isinstance(slots, gdd_slots.SlotProblem):
        return slots.refuse()
    write_run_plan(path, plan)
    setup_note = f"plan={path}" + (f" tier={selected_tier}" if selected_tier else "")
    ledger_append(repo, args.goal, "setup", "-", "-", "-", note=setup_note)
    print(f"run plan: {path}")
    if selected_tier:
        print(f"tier: {selected_tier}")
    return 0


def cmd_scope(args):
    print(scope_tool())
    return 0


def cmd_freeze(args):
    """Evaluate mechanical FROZEN eligibility before expensive Bind/acceptance runs."""
    return freeze_gate.run_freeze_cli(args)


def cmd_commit(args):
    return execute_commit(args)


def cmd_close(args):
    """Write the landing row: stage=done with the PR and the merged head.

    The operator used to record this by hand, and stopped: 36 ledger rows held zero
    `pr`/`done` entries, so a new session read every merged goal as still in `fix`.
    """
    if not os.path.isdir(args.repo):
        fail(f"--repo is not a directory: {args.repo}")
    repo = os.path.realpath(git(args.repo, "rev-parse", "--show-toplevel"))
    base = args.base or git(
        repo, "merge-base", base_ref(repo, flag=args.base_branch), "HEAD"
    )
    head = args.head or git(repo, "rev-parse", "HEAD")
    pr = args.pr or "-"
    note = args.note or f"pr={pr} head={head[:7]}"
    ledger_append(
        repo, args.goal, "done", base, head, args.gates or "-", note=note, pr=pr
    )
    print(f"closed: {os.path.basename(repo)} {args.goal} pr={pr} head={head[:7]}")
    return 0


def cmd_status(args):
    target_repo = os.path.expanduser(args.repo)
    if not os.path.isdir(target_repo):
        root = os.environ.get("GDD_REPO_ROOT")
        candidate = os.path.join(os.path.expanduser(root), args.repo) if root else ""
        target_repo = candidate if candidate and os.path.isdir(candidate) else False

    state_path = os.path.expanduser(state_file(repo=target_repo))
    tasks_dir = task_root(repo=target_repo)
    runs_dir = run_root(repo=target_repo)
    cmd = [
        agent_run.interpreter(),
        DELIVERY_STATE,
        "show",
        "--repo",
        args.repo,
        "--goal",
        args.goal,
        "--state-file",
        state_path,
        "--task-root",
        tasks_dir,
        "--run-root",
        runs_dir,
        *(
            ["--base-branch", args.base_branch]
            if getattr(args, "base_branch", None)
            else []
        ),
        *(
            ["--cycle-timing"]
            if getattr(args, "cycle_timing", False)
            else []
        ),
    ]
    result = gdd_process.run(
        cmd,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    if result.returncode != 0:
        return result.returncode

    repo_names = repo_legacy_names(target_repo or args.repo)
    repo_name = repo_names[0]
    path = find_run_plan_path(repo_name, args.goal, tasks_dir=tasks_dir, legacy_repos=repo_names)
    if path is None:
        return 0  # no plan file: exactly the legacy show output
    gdd_wave2.print_status_plan(
        read_plan_source(path, "run plan"),
        path,
        state_path,
        repo_name,
        args.goal,
        STAGES,
        runs_dir=runs_dir,
        repos=frozenset(repo_names),
    )
    return 0


EPILOG = """\
Environment or operator config file:
  GDD_STATE_FILE  ledger path passed to delivery-state.py
                  (default ${XDG_STATE_HOME:-$HOME/.local/state}/hoa/gdd/ledger.tsv)
  GDD_TASK_ROOT   prompt/state root
                  (default ${XDG_STATE_HOME:-$HOME/.local/state}/hoa/gdd/tasks)
  GDD_RUN_ROOT    run root exported to the launcher, and the fallback when it
                  prints no run dir
                  (default ${XDG_STATE_HOME:-$HOME/.local/state}/hoa/gdd/runs)
  GDD_LAUNCHER    launcher command (default <script dir>/agent_run.py)
  GDD_AGENT       agent CLI exported to the launcher when set
                  (agent_run.py: a built-in or custom route; default omp)
  GDD_PROFILE     OMP profile forwarded as --profile when agent is omp or omitted
  GDD_TEMPLATES   template root (default <script dir>/../references/stage-templates)
  GDD_GOAL_GLOB   goal-contract glob (default docs/goals/*<goal>*.md)
  GDD_BASE_BRANCH default base branch name (default: remote HEAD, else main)
  GDD_CYCLE_TIMING
                  opt in to the active-cycle dispatch cap and status timing (default: off)
  GDD_WORKER_GUIDANCE_FILE
                  optional operator-maintained worker guidance file; when set,
                  validated and injected into implement/apply/fix prompts
  GDD_RUN_PLAN_DEFAULTS
                  JSON defaults `setup` merges under --plan-file
  GDD_MODEL, GDD_THINKING, GDD_MAX_TIME
                  passed to the launcher only when set; never defaulted here
  GDD_OMP_STAGE_SKILLS
                  OMP stage-scoped skill control (`all` opts out of default
                  `--no-skills`; or `stage=skill` / JSON map for `--skill`)
  GDD_STAGES      skills bound to stage slots, JSON (references/stage-slots.md)

All keys above also resolve from [gdd] in $XDG_CONFIG_HOME/hoa/skills.{toml,json,yaml,yml}
(fallback ~/.config/hoa/skills.toml); only GDD_GOAL_GLOB is allowlisted in <repo>/.hoa/skills.*.
Order: CLI flag, then run plan role (where applicable), then environment
variable, then that file, then the default. The shared rule is documented
in hoa-skill-port.

Launcher contract:
  <launcher> start --name SLUG --prompt FILE --schema FILE [--cwd DIR] [--model M] [--thinking L]
                   [--max-time D] [--profile P]
  <launcher> list | status SLUG | result SLUG | answer SLUG | kill SLUG

The launcher writes <run_root>/<date>/<SLUG>/state.json with at least
{"name","state","exit","cwd","started","ended","duration_s"} and answer.md.
A missing state.json is unknown, never success.

Agent stages: implement, simplify, apply, review, fix
"""


def _deferred_arguments(parser: argparse.ArgumentParser, module_name: str) -> None:
    """Attach `module_name`'s freeze flags only when this subcommand is the one parsed.

    The flag builders live in the heavy modules; building them for every invocation would import
    those modules for `--help` and every light verb.
    """
    original = parser.parse_known_args
    loaded = False

    def parse_known_args(
        args: Sequence[str] | None = None, namespace: argparse.Namespace | None = None
    ) -> tuple[argparse.Namespace, list[str]]:
        nonlocal loaded
        if not loaded:
            loaded = True
            {"freeze_gate": freeze_gate, "nonconvergence": nonconvergence}[module_name].add_freeze_arguments(parser)
        return original(args, argparse.Namespace() if namespace is None else namespace)

    parser.parse_known_args = parse_known_args  # ty: ignore[invalid-assignment]


def build_parser():
    parser = argparse.ArgumentParser(
        description="Render a stage prompt and launch one headless agent run.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    stage = sub.add_parser("stage", help="render a prompt and launch a run")
    stage.add_argument("--repo", required=True, help="repo path")
    stage.add_argument("--goal", required=True, help="goal / increment id")
    stage.add_argument("--stage", required=True)
    stage.add_argument("--base", default=None, help="base sha (default merge-base)")
    stage.add_argument(
        "--base-branch",
        default=None,
        help="base branch name (default: $GDD_BASE_BRANCH, remote HEAD, or main)",
    )
    stage.add_argument("--head", default=None, help="head sha (default HEAD)")
    stage.add_argument("--findings", default=None, help="findings file (apply/fix)")
    stage.add_argument("--gates", default=None, help="gate command text")
    stage.add_argument(
        "--launcher",
        default=None,
        help="launcher command (default: $GDD_LAUNCHER, config file, or the bundled adapter)",
    )
    stage.add_argument(
        "--agent",
        default=None,
        help="agent route exported to the launcher (default: $GDD_AGENT, config file, "
        "or the launcher's own default)",
    )
    stage.add_argument("--model", default=None, help="passed through only when set")
    stage.add_argument("--thinking", default=None, help="passed through only when set")
    stage.add_argument("--max-time", default=None, help="passed through only when set")
    stage.add_argument(
        "--profile",
        default=None,
        help="OMP profile forwarded to the launcher (default: role, $GDD_PROFILE, or config file)",
    )
    stage.add_argument(
        "--with-skills",
        action="store_true",
        help="opt out of OMP default --no-skills for this stage",
    )
    stage.add_argument(
        "--skill",
        action="append",
        default=None,
        help="exact skill name or path forwarded as --no-skills --skill <path> on OMP (repeatable)",
    )
    stage.add_argument("--templates", default=None, help="template directory")
    stage.add_argument("--bind", action="append", metavar="SLOT=SKILL", help="bind a stage slot to a skill (repeatable)")
    stage.add_argument("--land", action="store_true", help="a fix for a refused merge: the land-fix slot")
    stage.add_argument(
        "--guidance-file",
        default=None,
        help="optional worker guidance file injected as a Read-first pointer into "
        "implement/apply/fix prompts (default: $GDD_WORKER_GUIDANCE_FILE or config file; unset = off)",
    )
    stage.add_argument(
        "--probe-report",
        default=None,
        help="optional JSON report from probe_mandate.py passed into read-only review prompts (ignored when untriggered)",
    )
    stage.add_argument(
        "--failover-from",
        default=None,
        help="same-worktree failover from an incomplete provider-error/quota run (selects next fallback_roles entry without charging a semantic round on implement/fix)",
    )
    stage.add_argument("--challenge-receipt", help="exact-head Challenge JSON receipt")
    stage.add_argument("--require-oracle", action="store_true", help="refuse dispatch without a frozen oracle")
    stage.add_argument("--dry-run", action="store_true", help="render only")
    stage.add_argument("--wait", action="store_true", help="poll until the run ends")
    stage.add_argument(
        "--force", action="store_true",
        help="override advisory and active-run guards, not malformed budgets or cycle limits",
    )
    stage.add_argument(
        "--over-budget",
        action="store_true",
        help="dispatch past the stage's round cap (implement/simplify/apply/review/fix: 2) or token_cap",
    )
    stage.set_defaults(func=cmd_stage)

    setup = sub.add_parser(
        "setup", help="write the goal's run plan and record a setup row"
    )
    setup.add_argument("--repo", required=True, help="repo path")
    setup.add_argument("--goal", required=True, help="goal / increment id")
    setup.add_argument(
        "--tier",
        default=None,
        help="named tier preset from GDD_RUN_PLAN_DEFAULTS or operator [gdd].tiers (e.g. cohesive, sliced)",
    )
    setup.add_argument(
        "--plan-file", default=None, help="plan JSON merged over $GDD_RUN_PLAN_DEFAULTS"
    )
    setup.set_defaults(func=cmd_setup)

    scope = sub.add_parser(
        "scope", help="print the resolved worktree-scope.py path (GDD_WORKTREE_SCOPE)"
    )
    scope.set_defaults(func=cmd_scope)

    freeze = sub.add_parser(
        "freeze",
        help="check mechanical FROZEN eligibility before expensive Bind/acceptance runs and optionally write an out-of-branch receipt",
    )
    _deferred_arguments(freeze, "freeze_gate")
    freeze.set_defaults(func=cmd_freeze)

    oracle_freeze = sub.add_parser("oracle-freeze", help="freeze the goal's oracle before implementation")
    _deferred_arguments(oracle_freeze, "nonconvergence")
    oracle_freeze.set_defaults(func=lambda args: nonconvergence.run_freeze_cli(args))

    oracle_verify = sub.add_parser("oracle-verify", help="verify the frozen oracle and invariants on HEAD")
    oracle_verify.add_argument("--repo", required=True)
    oracle_verify.add_argument("--goal", required=True)
    oracle_verify.add_argument("--challenge-receipt", help="exact-head Challenge JSON receipt")
    oracle_verify.set_defaults(func=lambda args: nonconvergence.run_verify_cli(args))

    oracle_reopen = sub.add_parser("oracle-reopen", help="audit a new premise and start a fresh convergence epoch")
    oracle_reopen.add_argument("--repo", required=True)
    oracle_reopen.add_argument("--goal", required=True)
    oracle_reopen.add_argument("--stop-receipt", type=Path, required=True, help="persisted premise-reopen JSON from the refusal")
    oracle_reopen.add_argument("--reason", required=True, help="what assumption changed and why this candidate is different")
    oracle_reopen.add_argument("--challenge-receipt", help="exact-head Challenge JSON receipt")
    oracle_reopen.set_defaults(func=lambda args: nonconvergence.run_reopen_cli(args))

    commit = sub.add_parser(
        "commit", help="seal, verify and optionally push a goal's increment"
    )
    commit.add_argument("--repo", required=True)
    commit.add_argument("--goal", required=True)
    message = commit.add_mutually_exclusive_group(required=True)
    message.add_argument("-m", dest="message", metavar="SUBJECT")
    message.add_argument("-F", dest="message_file", metavar="MSGFILE")
    commit.add_argument("--result", action="append", default=[])
    commit.add_argument("--gate", action="append")
    commit.add_argument("--accept-overlap", action="store_true")
    commit.add_argument("--no-push", action="store_true")
    commit.add_argument("--remote", default="origin")
    commit.add_argument(
        "--base-branch",
        default=None,
        help="base branch name (default: $GDD_BASE_BRANCH, remote HEAD, or main)",
    )
    commit.add_argument("--json", action="store_true")
    commit.set_defaults(func=cmd_commit)

    close = sub.add_parser(
        "close", help="record the landing row for a goal (stage=done, pr, merged head)"
    )
    close.add_argument("--repo", required=True)
    close.add_argument("--goal", required=True)
    close.add_argument("--pr", default=None, help="PR number")
    close.add_argument("--base", default=None, help="base sha (default merge-base)")
    close.add_argument(
        "--base-branch",
        default=None,
        help="base branch name (default: $GDD_BASE_BRANCH, remote HEAD, or main)",
    )
    close.add_argument("--head", default=None, help="merged head sha (default HEAD)")
    close.add_argument("--gates", default=None, help="gate summary")
    close.add_argument("--note", default=None, help="free-form note")
    close.set_defaults(func=cmd_close)

    status = sub.add_parser("status", help="delegate to delivery-state.py show")
    status.add_argument("--repo", required=True)
    status.add_argument("--goal", required=True)
    status.add_argument(
        "--base-branch",
        default=None,
        help="base branch name (default: $GDD_BASE_BRANCH, remote HEAD, or main)",
    )
    status.add_argument(
        "--cycle-timing",
        action="store_true",
        help="opt in to active vs external_wait cycle timing summary in LIVE output",
    )
    status.set_defaults(func=cmd_status)
    return parser


def main():
    args = build_parser().parse_args()
    try:
        return args.func(args)
    except (skill_config.ConfigError, freeze_gate.FreezeError, OSError, ValueError) as error:
        fail(str(error))
    except CalledProcessError as error:
        fail(process_detail(error))
    except LedgerError as error:
        fail(str(error), 1)


if __name__ == "__main__":
    sys.exit(main())
