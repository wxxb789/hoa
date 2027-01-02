"""Run-plan configuration, validation, merging, atomic persistence, and budget/usage accounting."""

from __future__ import annotations

import glob
import json
import math
import os
import re
import secrets
import tempfile
from pathlib import Path

import agent_run
import gdd_process
import gdd_slots
import skill_config

SKILL = "gdd"
AGENT_STAGES = {"implement", "simplify", "apply", "review", "fix"}
STAGE_BUDGETS = {"implement": 2, "simplify": 2, "apply": 2, "review": 2, "fix": 2}
RUN_PLAN_ROLE_FIELDS = ("agent", "model", "thinking", "max_time", "profile")
RUN_PLAN_SUBROLE_FIELDS = ("agent", "model", "thinking", "max_time", "profile")
RUN_PLAN_TOP_KEYS = (
    "stages",
    "roles",
    "budgets",
    "notes",
    "tier",
    "tiers",
    "worker_guidance_file",
    "auto_stack",
)
RUN_PLAN_BUDGET_KEYS = (
    "rounds",
    "max_time",
    "token_cap",
    "escalate_finding_threshold",
    "escalate_after_rounds",
)

DURATION_RE = re.compile(r"(\d+(?:\.\d+)?)([smh]?)")
DURATION_SCALES = {"": 1, "s": 1, "m": 60, "h": 3600}
RUN_NOTE_RE = re.compile(r"^run=(\S+)(?:\s|$)")
RUN_NAME_LIMIT = len(agent_run.sanitize("x" * 4096))
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DELIVERY_STATE = os.path.join(SCRIPT_DIR, "delivery-state.py")

# agent_run.observed_state() may also answer "stale" for a dead `running` run; a stale attempt
# is terminal for accounting.
TERMINAL_RUN_STATES = tuple(name for name in agent_run.STATES if name != "running") + (
    "stale",
)


class LaunchError(Exception):
    """The launcher could not start the run; the ledger must not claim otherwise."""


class LedgerError(Exception):
    pass


def xdg_state_home():
    return os.environ.get("XDG_STATE_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "state"
    )


def config(key, *, flag=None, default=None, repo=None, allow_repo=False):
    """Resolve one documented GDD key through the shared resolver."""
    return skill_config.resolve(
        SKILL, key, flag=flag, default=default, repo_root=repo, allow_repo=allow_repo
    )


def configured_gates(repo=None):
    try:
        gates = json.loads(config("GDD_GATES", default="[]", repo=repo, allow_repo=False))
        if not isinstance(gates, list) or not all(
            isinstance(gate, str) and gate.strip() for gate in gates
        ):
            raise ValueError("expected an array of non-empty command strings")
    except ValueError as exc:
        raise ValueError(f"GDD_GATES: {exc}") from exc
    return gates


def state_file(repo=None):
    return config(
        "GDD_STATE_FILE",
        default=os.path.join(xdg_state_home(), "hoa", "gdd", "ledger.tsv"),
        repo=repo,
        allow_repo=False,
    )


def task_root(repo=None):
    return os.path.expanduser(
        config(
            "GDD_TASK_ROOT",
            default=os.path.join(xdg_state_home(), "hoa", "gdd", "tasks"),
            repo=repo,
            allow_repo=False,
        )
    )


def run_root(repo=None):
    return os.path.expanduser(
        config(
            "GDD_RUN_ROOT",
            default=os.path.join(xdg_state_home(), "hoa", "gdd", "runs"),
            repo=repo,
            allow_repo=False,
        )
    )


def base_branch(repo=None, remote="origin", flag=None):
    """Resolve the repo's default base branch: flag -> GDD_BASE_BRANCH -> config -> remote HEAD -> main."""
    explicit = config("GDD_BASE_BRANCH", flag=flag, default=None, repo=repo, allow_repo=False)
    if explicit:
        return explicit.strip()
    if repo:
        proc = gdd_process.run(
            [
                "git",
                "-C",
                repo,
                "symbolic-ref",
                "--quiet",
                f"refs/remotes/{remote}/HEAD",
            ],
            capture_output=True,
            text=True,
        )
        prefix = f"refs/remotes/{remote}/"
        if proc.returncode == 0 and proc.stdout.strip().startswith(prefix):
            detected = proc.stdout.strip()[len(prefix) :]
            if detected:
                return detected
    return "main"


def base_ref(repo, remote="origin", flag=None):
    return f"refs/remotes/{remote}/{base_branch(repo, remote=remote, flag=flag)}"


def non_negative_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def path_segment_problem(value):
    """Why `value` cannot stand as one portable path segment, or None."""
    if not isinstance(value, str) or not value.strip():
        return "is empty"
    if "/" in value or "\\" in value:
        return "contains a path separator"
    if os.path.splitdrive(value)[0]:
        return "contains a drive prefix"
    if value in (".", ".."):
        return "is a relative path component"
    return None


def forwarded_duration(value):
    """The string a plan duration reaches the launcher as, or None for a non-duration type.

    Numbers use plain decimal notation: `str(0.00001)` is `1e-05`, which the launcher rejects.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return format(value, "f").rstrip("0").rstrip(".") or "0"
    return value if isinstance(value, str) else None


def duration_seconds(value):
    """Positive finite seconds for a plan duration, or None when the launcher would reject it.

    Mirrors agent_run.max_time_seconds, which exits the launcher on invalid input, so setup
    cannot reuse it. A string keeps the launcher's grammar and is forwarded verbatim; a number is
    checked in the plain decimal form `forwarded_duration` sends.
    """
    value = forwarded_duration(value)
    if value is None:
        return None
    match = DURATION_RE.fullmatch(value.strip())
    if not match:
        return None
    try:
        seconds = float(match.group(1)) * DURATION_SCALES[match.group(2)]
    except (OverflowError, ValueError):
        return None
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def plan_path_problem(repo_name, goal, *, tasks_dir=None):
    """Why this repo+goal cannot name a plan path, or None when it can."""
    for value, label in ((repo_name, "repo"), (goal, "goal")):
        if problem := path_segment_problem(value):
            return f"run plan: {label} {value!r} {problem}"
    root = Path(task_root() if tasks_dir is None else tasks_dir).resolve()
    directory = root / f"{repo_name}-{goal}"
    if root not in directory.resolve().parents:
        return f"run plan directory {directory} resolves outside the task root {root}"
    return None


def run_plan_path(repo_name, goal, *, tasks_dir=None):
    """The goal's plan file under the resolved task root; refuse a segment or link escape."""
    if problem := plan_path_problem(repo_name, goal, tasks_dir=tasks_dir):
        raise ValueError(problem)
    return os.path.join(
        os.path.realpath(task_root() if tasks_dir is None else tasks_dir),
        f"{repo_name}-{goal}", "run-plan.json",
    )


def _role_fields_problem(role, prefix):
    """Validate scalar fields inside a role, fallback_role, or escalation_role object."""
    if not isinstance(role, dict):
        return f"run plan: '{prefix}' must be an object"
    for field, value in role.items():
        if field not in RUN_PLAN_SUBROLE_FIELDS:
            return f"run plan: unknown field '{prefix}.{field}'"
        if not isinstance(value, str) or not value.strip():
            return f"run plan: '{prefix}.{field}' must be a non-empty string"
        if field == "max_time" and duration_seconds(value) is None:
            return f"run plan: '{prefix}.max_time' must be a positive duration like 30m"
        if field in ("agent", "model", "thinking", "profile") and (
            re.search(r"\s", value) or "=" in value
        ):
            return f"run plan: '{prefix}.{field}' must not contain whitespace or '='"
    return None


def plan_problem(plan, *, _allow_tiers=True):
    """The validation message for a run plan, or None when it is well-formed."""
    if not isinstance(plan, dict):
        return "run plan: top level must be a JSON object"
    for key in plan:
        allowed = (
            RUN_PLAN_TOP_KEYS
            if _allow_tiers
            else tuple(k for k in RUN_PLAN_TOP_KEYS if k != "tiers")
        )
        if key not in allowed:
            return f"run plan: unknown key '{key}'"
    if "tier" in plan:
        tier_val = plan["tier"]
        if not isinstance(tier_val, str) or not tier_val.strip() or re.search(r"\s", tier_val):
            return "run plan: 'tier' must be a non-empty string without whitespace"
    if "worker_guidance_file" in plan:
        wgf = plan["worker_guidance_file"]
        if wgf is not None and (not isinstance(wgf, str) or not wgf.strip()):
            return "run plan: 'worker_guidance_file' must be a non-empty string or null"
    if "auto_stack" in plan:
        auto_stack = plan["auto_stack"]
        if auto_stack is not None and not isinstance(auto_stack, bool):
            return "run plan: 'auto_stack' must be a boolean or null"
    if "tiers" in plan:
        tiers = plan["tiers"]
        if not isinstance(tiers, dict):
            return "run plan: 'tiers' must be an object mapping tier names to plans"
        for tier_name, tier_plan in tiers.items():
            if not isinstance(tier_name, str) or not tier_name.strip() or re.search(r"\s", tier_name):
                return f"run plan: invalid tier name {tier_name!r}"
            sub_problem = plan_problem(tier_plan, _allow_tiers=False)
            if sub_problem:
                return f"run plan: tiers.{tier_name}: {sub_problem.removeprefix('run plan: ')}"
    roles = plan.get("roles", {})
    if not isinstance(roles, dict):
        return "run plan: 'roles' must be an object"
    for stage, role in roles.items():
        if stage not in AGENT_STAGES:
            return f"run plan: unknown role 'roles.{stage}'"
        if not isinstance(role, dict):
            return f"run plan: 'roles.{stage}' must be an object"
        for field, value in role.items():
            if field == "fallback_roles":
                if not isinstance(value, list):
                    return f"run plan: 'roles.{stage}.fallback_roles' must be a list of role objects"
                for idx, item in enumerate(value):
                    sub = _role_fields_problem(item, f"roles.{stage}.fallback_roles[{idx}]")
                    if sub:
                        return sub
                continue
            if field == "escalation_role":
                if value is None:
                    continue
                sub = _role_fields_problem(value, f"roles.{stage}.escalation_role")
                if sub:
                    return sub
                continue
            if field not in RUN_PLAN_ROLE_FIELDS:
                return f"run plan: unknown field 'roles.{stage}.{field}'"
            if not isinstance(value, str) or not value.strip():
                return f"run plan: 'roles.{stage}.{field}' must be a non-empty string"
            if field == "max_time" and duration_seconds(value) is None:
                return (
                    f"run plan: 'roles.{stage}.max_time' must be a positive duration "
                    "like 30m"
                )
            if field in ("agent", "model", "thinking", "profile") and (
                re.search(r"\s", value) or "=" in value
            ):
                return (
                    f"run plan: 'roles.{stage}.{field}' must not contain whitespace "
                    "or '='"
                )
    budgets = plan.get("budgets", {})
    if not isinstance(budgets, dict):
        return "run plan: 'budgets' must be an object"
    for key in budgets:
        if key not in RUN_PLAN_BUDGET_KEYS:
            return f"run plan: unknown key 'budgets.{key}'"
    rounds = budgets.get("rounds", {})
    if not isinstance(rounds, dict):
        return "run plan: 'budgets.rounds' must be an object"
    for stage, cap in rounds.items():
        if stage not in AGENT_STAGES:
            return f"run plan: unknown stage 'budgets.rounds.{stage}'"
        if cap is None:
            continue  # null means the default cap
        if not (isinstance(cap, int) and not isinstance(cap, bool) and cap > 0):
            return (
                f"run plan: 'budgets.rounds.{stage}' must be a positive integer or null"
            )
    for key in ("max_time", "token_cap"):
        if key not in budgets:
            continue
        value = budgets[key]
        if key == "token_cap":
            if value is None or non_negative_int(value):
                continue
            return (
                "run plan: 'budgets.token_cap' must be a non-negative integer or null"
            )
        if duration_seconds(value) is None:
            return "run plan: 'budgets.max_time' must be a positive duration like 30m"
    for key in ("escalate_finding_threshold", "escalate_after_rounds"):
        if key not in budgets:
            continue
        value = budgets[key]
        if value is None:
            continue
        if not (isinstance(value, int) and not isinstance(value, bool) and value > 0):
            return f"run plan: 'budgets.{key}' must be a positive integer or null"
    notes = plan.get("notes", [])
    if not isinstance(notes, list):
        return "run plan: 'notes' must be a list of strings"
    for index, note in enumerate(notes):
        if not isinstance(note, str):
            return f"run plan: 'notes[{index}]' must be a string"
    if plan.get("stages") is not None:
        if problem := gdd_slots.table_problem(plan["stages"]):
            return f"run plan: {problem.key}: {problem.detail}"
    return None


def merge_plans(defaults, override):
    """The plan file wins field by field over the defaults file; notes are replaced whole."""
    merged = {}
    roles = {stage: dict(role) for stage, role in (defaults.get("roles") or {}).items()}
    for stage, role in (override.get("roles") or {}).items():
        roles[stage] = {**(roles.get(stage) or {}), **role}
    if roles:
        merged["roles"] = roles
    default_budgets = defaults.get("budgets") or {}
    override_budgets = override.get("budgets") or {}
    budgets = {}
    rounds = {
        **(default_budgets.get("rounds") or {}),
        **(override_budgets.get("rounds") or {}),
    }
    if rounds:
        budgets["rounds"] = rounds
    for key in (
        "max_time",
        "token_cap",
        "escalate_finding_threshold",
        "escalate_after_rounds",
    ):
        if key in override_budgets:
            budgets[key] = override_budgets[key]
        elif key in default_budgets:
            budgets[key] = default_budgets[key]
    if budgets:
        merged["budgets"] = budgets
    stages = gdd_slots.merge_tables(defaults.get("stages") or {}, override.get("stages") or {})
    if stages:
        merged["stages"] = stages
    if "notes" in override:
        merged["notes"] = override["notes"]
    elif "notes" in defaults:
        merged["notes"] = defaults["notes"]
    for key in ("tier", "worker_guidance_file", "auto_stack"):
        if key in override:
            merged[key] = override[key]
        elif key in defaults:
            merged[key] = defaults[key]
    return merged


def read_plan_source(path, label):
    """Load and validate one JSON plan source; raise ValueError naming the file and key."""
    expanded = os.path.expanduser(path)
    try:
        with open(expanded, encoding="utf-8") as handle:
            plan = json.load(handle)
    except OSError as exc:
        raise ValueError(f"{label}: cannot read {expanded}: {exc}") from exc
    except ValueError as exc:
        raise ValueError(f"{label}: invalid JSON in {expanded}: {exc}") from exc
    problem = plan_problem(plan)
    if problem:
        raise ValueError(f"{problem} (in {expanded})")
    return plan


def find_run_plan_path(repo_name, goal, *, tasks_dir=None, legacy_repos=()):
    """Find the canonical plan or an unambiguous legacy plan for this repo+goal.

    A selector that cannot name a plan path (or whose directory redirects outside the task root)
    is treated as "no plan": plan lookup must not change the failure text, exit status or bytes
    of a command origin/main accepted. `setup` still refuses such a selector before writing.
    """
    try:
        path = run_plan_path(repo_name, goal, tasks_dir=tasks_dir)
    except ValueError:
        return None
    if Path(path).exists():
        return path

    matches = []
    for legacy_repo in dict.fromkeys(legacy_repos):
        if legacy_repo == repo_name:
            continue
        try:
            path = run_plan_path(legacy_repo, goal, tasks_dir=tasks_dir)
        except ValueError:
            continue
        if Path(path).exists():
            matches.append(path)
    if len(matches) > 1:
        raise ValueError(f"ambiguous legacy run plans for {repo_name!r} goal {goal!r}: {', '.join(matches)}")
    return matches[0] if matches else None


def read_run_plan(repo_name, goal, *, tasks_dir=None, legacy_repos=()):
    """Read the validated plan, if one exists for this repo+goal."""
    path = find_run_plan_path(repo_name, goal, tasks_dir=tasks_dir, legacy_repos=legacy_repos)
    return read_plan_source(path, "run plan") if path is not None else None


def write_run_plan(path, plan):
    """Replace the plan atomically: a temp sibling keeps an interrupted write from truncating it."""
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(
        dir=directory, prefix=".run-plan.json.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(plan, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temp_path, path)
    except BaseException:
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise


def resolve_field(flag, plan_value, env_value):
    """One field's resolution: explicit flag, then the run plan, then the environment."""
    if flag is not None:
        return flag
    if plan_value:
        return plan_value
    return env_value


def budget_problem(stage, rounds, cap, over_budget=False):
    """The message that refuses one dispatch too many, or None."""
    if over_budget or not cap or rounds < cap:
        return None
    return (
        f"{stage} has already run {rounds}x for this goal (cap {cap}) — read the ledger, "
        "decide what changes the outcome, and pass --over-budget only if it does"
    )


def run_usage(state):
    """The launcher's normalized token count, or None when it reports none.

    `total_tokens` when the launcher records it; otherwise input + output only.
    Cache reads are never added: some routes count them inside the total. An
    all-zero accumulator is the bundled launcher's no-usage placeholder and is
    unknown, never an explicit zero: no state field records a usage event.
    """
    usage = state.get("usage") if isinstance(state.get("usage"), dict) else {}
    total = usage.get("total_tokens")
    if total is not None:
        return total if non_negative_int(total) and total > 0 else None
    parts = []
    for key in ("input_tokens", "output_tokens"):
        value = usage.get(key)
        if not non_negative_int(value):
            return None
        parts.append(value)
    total = sum(parts)
    return total if total > 0 else None


def ledger_rows(state_path, repo_name, goal, *, exact=False, repos=None):
    """(stage, note) for this repo+goal's ledger rows, oldest first.

    When supplied, repos takes precedence and matches those keys exactly. Otherwise
    keep the single-key exact/legacy substring behavior.
    """
    try:
        with open(
            os.path.expanduser(state_path), encoding="utf-8", errors="replace"
        ) as handle:
            lines = handle.read().splitlines()
    except OSError:
        return []
    if not lines:
        return []
    header = lines[0].split("\t")
    try:
        i_repo = header.index("repo")
        i_goal = header.index("goal")
        i_stage = header.index("stage")
    except ValueError:
        return []
    i_note = header.index("note") if "note" in header else None
    repo_keys = frozenset(repos) if repos is not None else None
    rows = []
    for line in lines[1:]:
        cells = line.split("\t")
        if len(cells) <= max(i_repo, i_goal, i_stage):
            continue
        if cells[i_goal] != goal:
            continue
        if repo_keys is not None:
            if cells[i_repo] not in repo_keys:
                continue
        elif repo_name:
            same_repo = (
                cells[i_repo] == repo_name if exact else repo_name in cells[i_repo]
            )
            if not same_repo:
                continue
        note = cells[i_note] if i_note is not None and len(cells) > i_note else ""
        rows.append((cells[i_stage], note))
    return rows


def ledger_rounds(state_path, repo_name, goal, stage, *, exact=False, repos=None):
    """How many runs of this stage the ledger already records for this repo+goal."""
    # `--wait` writes a dispatch row and then a completion row for the same stage (its note
    # starts with `exit=`). The cap counts dispatches, so a completion must not spend a round.
    # A same-worktree failover (`failover_from=<run>`) replacing an incomplete provider-error run
    # also does not charge an extra semantic round against `implement`/`fix`.
    return sum(
        1
        for row_stage, note in ledger_rows(state_path, repo_name, goal, exact=exact, repos=repos)
        if row_stage == stage
        and not note.startswith("exit=")
        and not (stage in ("implement", "fix") and "failover_from=" in note)
    )


def dispatch_run_name(note):
    """The run name a dispatch row records, or None for a legacy row."""
    match = RUN_NOTE_RE.match(note.strip())
    return match.group(1) if match else None


def run_state_for(run_name, *, runs_dir=None):
    """(state, run_dir) for one recorded run name; ({}, None) when it is missing or ambiguous.

    A plan-governed dispatch names its run `<repo>-<goal>-<stage>-a<n>`, so the name
    identifies exactly one `<run_root>/<date>/<run_name>/state.json`; zero or several
    matches stay unknown instead of a newest-mtime guess.
    """
    if not run_name or path_segment_problem(run_name):
        return {}, None
    try:
        matches = glob.glob(
            os.path.join(run_root() if runs_dir is None else runs_dir, "*", glob.escape(run_name), "state.json")
        )
    except (OSError, ValueError):
        return {}, None
    if len(matches) != 1:
        return {}, None
    run_dir = os.path.dirname(matches[0])
    return agent_run.read_state(run_dir), run_dir


def accounted_usage(state_path, repo_name, goal, stage=None, *, exact=True, runs_dir=None, repos=None):
    """(tokens known from launcher state, unknown attempts) over agent dispatch rows.

    Reading is best effort: a running, missing or malformed run state is unknown and is
    never summed, and accounting never fails the stage.
    """
    known = unknown = 0
    for row_stage, note in ledger_rows(state_path, repo_name, goal, exact=exact, repos=repos):
        if row_stage not in AGENT_STAGES or note.startswith("exit="):
            continue
        if stage is not None and row_stage != stage:
            continue
        value = None
        try:
            state, run_dir = run_state_for(dispatch_run_name(note), runs_dir=runs_dir)
            if (
                state
                and agent_run.observed_state(run_dir, state) in TERMINAL_RUN_STATES
            ):
                value = run_usage(state)
        except (OSError, ValueError, TypeError):
            value = None
        if value is None:
            unknown += 1
        else:
            known += value
    return known, unknown


def ledger_append(
    repo,
    goal,
    stage,
    base,
    head,
    gates,
    next_stage=None,
    note=None,
    pr=None,
    rounds=None,
):
    cmd = [
        agent_run.interpreter(),
        DELIVERY_STATE,
        "append",
        "--repo",
        repo,
    ]
    state = state_file()
    if state:
        cmd += ["--state-file", os.path.expanduser(state)]
    cmd += [
        "--goal",
        goal,
        "--stage",
        stage,
        "--base",
        base,
        "--head",
        head,
    ]
    if pr:
        cmd += ["--pr", str(pr)]
    if rounds and stage in ("simplify", "review"):
        cmd += [
            "--rounds-simplify" if stage == "simplify" else "--rounds-review",
            str(rounds),
        ]
    if gates and gates != "-":
        cmd += ["--gates", gates]
    if next_stage:
        cmd += ["--next", next_stage]
    if note:
        cmd += ["--note", note]
    proc = gdd_process.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        reason = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        raise LedgerError(f"ledger append failed: {reason}")


def plan_run_name(repo_name, goal, stage, attempt, ident):
    """A plan-governed run name whose `-<goal>-<stage>-a<n>-<id>` tail survives the launcher's sanitize.

    The launcher lowercases, substitutes and truncates the requested slug itself, so only the
    repo part is shortened here, using the launcher's own limit; the goal stays whole because
    `delivery-state.py show` finds a goal's runs by name. The result is verified through the
    same function.
    """
    suffix = f"-a{attempt}-{ident}"
    tail = "-" + agent_run.sanitize(f"{goal}-{stage}").strip("-") + suffix
    keep = RUN_NAME_LIMIT - len(tail)
    repo_part = agent_run.sanitize(repo_name).strip("-")[: max(keep, 0)].rstrip("-")
    name = (repo_part or "run") + tail
    final = agent_run.sanitize(name)
    if not final.endswith(suffix):
        raise LaunchError(
            f"launcher sanitize would drop the attempt suffix from {name!r}"
        )
    return final


def unused_plan_run_name(root, repo_name, goal, stage, attempt, new_id=None):
    """A plan run name no retained run dir under `root` uses, live or archived.

    The random id alone can repeat, and a ledger reset reuses attempt numbers, so the
    name is checked against every date directory before it is handed out.
    """
    new_id = new_id or (lambda: secrets.token_hex(3))
    while True:
        name = plan_run_name(repo_name, goal, stage, attempt, new_id())
        if not glob.glob(os.path.join(glob.escape(root), "*", glob.escape(name) + "*")):
            return name


def reported_field(state, key, requested, *, observed=False):
    """The launcher-observed value, else the requested value marked `req:`, else `default`.

    The bundled launcher records its request arguments as model/thinking, not what the
    provider actually resolved, so those fields are trusted only when the state marks them
    observed (`<key>_observed`: true, preferring `observed_<key>` when present). The route is
    what the launcher ran, so it stands as-is.
    """
    value = state.get(key)
    if observed:
        obs_flag = state.get(f"{key}_observed")
        obs_val = state.get(f"observed_{key}")
        if obs_flag is True:
            if isinstance(obs_val, str) and obs_val.strip():
                value = obs_val.strip()
        else:
            value = None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return f"req:{requested}" if requested else "default"
