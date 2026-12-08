"""Stage prompt rendering, goal-contract resolution, and dispatch preflight guards."""

from __future__ import annotations

import glob
import os
import re
from datetime import datetime

from gdd_plan import config

DEFAULT_GOAL_GLOB = "docs/goals/*<goal>*.md"
NOT_READY_STATES = ("provisional", "superseded", "completed", "draft")
DIFF_STAGES = ("simplify", "apply", "review", "fix")
AUTHORING_STAGES = ("implement", "apply", "fix")


def render_template(template_text, variables):
    text = template_text
    for key, value in variables.items():
        text = text.replace("${" + key + "}", str(value))
    unresolved = sorted(set(re.findall(r"\$\{([^}]+)\}", text)))
    if unresolved:
        raise ValueError("unresolved placeholders: " + ", ".join(unresolved))
    return text


def resolve_goal_file(repo, goal):
    """Contract file for a goal from GDD_GOAL_GLOB; '-' when nothing matches."""
    pattern = config("GDD_GOAL_GLOB", default=DEFAULT_GOAL_GLOB)
    expanded = os.path.expanduser(pattern.replace("<goal>", goal))
    matches = sorted(glob.glob(os.path.join(repo, expanded)))
    if not matches and pattern == DEFAULT_GOAL_GLOB:
        archive = os.path.join("docs", "goals", "archive", os.path.basename(expanded))
        matches = sorted(glob.glob(os.path.join(repo, archive)))
    return matches[0] if matches else "-"


def goal_state_header(goal_file):
    """(state, status) words from the first 15 lines of a contract file."""
    try:
        with open(goal_file, encoding="utf-8", errors="replace") as handle:
            head_text = "".join(handle.readline() for _ in range(15))
    except OSError:
        return ""
    found = re.search(r"(?im)^[\s*#]*(?:state|status)[\s*]*:[*\s]*([a-z]+)", head_text)
    return found.group(1).lower() if found else ""


def dispatch_problems(
    stage, goal_file, goal_state, dirty_paths, base, head, has_baseline, force=False
):
    """Why this dispatch must not start. Pure: the caller supplies the facts."""
    if force:
        return []
    problems = []
    if stage == "implement":
        if goal_file in ("", "-"):
            problems.append(
                "no goal contract found — pass --goal that matches GDD_GOAL_GLOB, "
                "or write the contract first (phase 0)"
            )
        elif "/archive/" in goal_file.replace("\\", "/"):
            problems.append(
                f"contract {goal_file} is archived — an increment starts from an active goal"
            )
        elif goal_state in NOT_READY_STATES:
            problems.append(
                f"contract {goal_file} declares state {goal_state!r}; refine and activate it "
                "in its own commit before implementing"
            )
    if stage in ("implement", *DIFF_STAGES) and dirty_paths:
        hint = "commit stage output first with gdd.py commit --no-push"
        if not has_baseline:
            hint = (
                "review the dirt and run worktree-scope.py snapshot --label <goal> explicitly"
                if stage == "implement"
                else "resolve the dirt before dispatching without a baseline"
            )
        problems.append(
            f"worktree is dirty before {stage}: {', '.join(dirty_paths)} — {hint}"
        )
    if stage in DIFF_STAGES and base and head and base == head:
        problems.append(
            f"base == head ({head[:7]}): there is no committed range to read — commit the "
            "stage output first (phase 4) or pass --base/--head explicitly"
        )
    return problems


def final_head_for(stage, head_supplied, head, post_head):
    """The SHA a finished-stage row should record.

    An authoring stage changed the tree, so the post-run HEAD is the increment. A report-only
    stage (review, simplify) reviewed the head it was given: when the operator supplied one, the
    checkout may have moved on and the supplied SHA is the fact worth keeping.
    """
    if head_supplied:
        return head
    if stage in AUTHORING_STAGES:
        return post_head
    return head


def write_stage_prompt(root_dir, repo_name, goal, stage, rendered, notes):
    stamp = datetime.now().strftime("%H%M%S")
    prompt_dir = os.path.join(
        root_dir,
        datetime.now().strftime("%Y-%m-%d"),
        f"{repo_name}-{goal}",
        "prompts",
    )
    prompt_path = os.path.join(prompt_dir, f"{stage}-{stamp}.md")
    counter = 2
    while os.path.exists(prompt_path):
        prompt_path = os.path.join(prompt_dir, f"{stage}-{stamp}-{counter}.md")
        counter += 1
    os.makedirs(prompt_dir, exist_ok=True)
    with open(prompt_path, "w", encoding="utf-8") as handle:
        handle.write(rendered.rstrip("\n") if notes else rendered)
    if notes:
        # The notes suffix is written without newline translation, so a CRLF inside one
        # note reaches the prompt byte for byte.
        with open(prompt_path, "a", encoding="utf-8", newline="") as handle:
            handle.write(
                "\n\n## Owner notes (run plan)\n\n"
                + "\n".join(f"- {note}" for note in notes)
                + "\n"
            )
    return prompt_path
