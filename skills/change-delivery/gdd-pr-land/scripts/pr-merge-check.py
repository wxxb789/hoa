#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.14"
# dependencies = []
# ///
"""Mechanical merge gate for one PR: may it be squashed or queued for auto-merge?

By default this is read-only. With --auto, confirmed required status checks AND
required review-thread resolution (branch ruleset or classic protection) plus
allow_auto_merge delegate CI to GitHub, and passing the other gates submits the
auto-merge request for the full, verified PR head. Unconfirmed capability keeps
the ordinary manual gate. A submitted request is not proof of landing.

Usage:
    pr-merge-check.py 123 --repo PATH --gates-rc 0 --verified-head SHA
    pr-merge-check.py 123 --repo PATH --gates-rc 0 --verified-head SHA --json
    pr-merge-check.py 123 --repo PATH --gates-rc 0 --verified-head SHA --auto
    pr-merge-check.py 123 --repo PATH --marker 'my-bot-state:v2'
    pr-merge-check.py 123 --repo PATH --allow-no-machine-review
    pr-merge-check.py 123 --repo PATH --gates-rc 0 --verified-head SHA --bot-review-author LOGIN
    pr-merge-check.py 123 --repo PATH --gates-rc 0 --verified-head SHA --allow-no-checks
    pr-merge-check.py --selftest

Exit codes: 0 MERGE-OK or MERGE-QUEUED, 1 BLOCKED, 2 usage/gh/git error.

Checks:
  1. Manual CI reads `gh pr checks --json name,state,bucket,link`. All checks must
     pass, skip or be neutral; unknown buckets block. An unreadable response
     exits 2. `--allow-no-checks` accepts only a confirmed zero-check result.
  2. Newest --marker comment from a trusted author (repository admin/maintain/write
     or explicitly named via --allowed-review-authors): completed, 0 unresolved P0/P1
     findings (has_blocking_findings: false), full 40-hex commit_sha equal to the PR
     head, nonempty model/provider, and full UTF-8 report with matching SHA256.
     Untrusted authors' marker comments are ignored; a trusted author's malformed
     newest marker blocks older evidence.
     --allow-no-machine-review accepts only the absence of a trusted marker.
  2b. Review bot (opt-in, off unless a login is listed): the bot's newest summary state and
     newest receipt must both name the head with no findings (see bot_review.py). Listing the
     login is the trust grant. Either this or the marker satisfies check 2; the newest live
     source decides, a block wins a tie, and --allow-no-machine-review forgives only the absence
     of both.
  3. Base branch currency and mergeability: PR must not be CONFLICTING/DIRTY/BEHIND,
     and remote base must be an ancestor of headRefOid (unless --allow-behind-base).
  4. No unresolved review threads.
  5. Local gates supplied via --gates-rc 0 count only on the verified head.
Head precondition: verify the exact full PR head via --verified-head (the SHA
the gates ran on) or local HEAD when the PR branch is checked out.

Configuration: one key. `bot_review_authors` (repeatable `--bot-review-author`, env
`GDD_BOT_REVIEW_AUTHORS`, or `[gdd] bot_review_authors` in the user `hoa/skills.*`; comma or
space separated logins) lists the review bots that count; default none. Every other input is a
flag. The check never merges a manual verdict: run `gh pr merge` as its own command after exit 0.
Launcher: not used — this tool starts no run.
"""

import argparse
import json
import os
import re
import sys
from types import SimpleNamespace
from datetime import datetime
from urllib.parse import quote

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
sys.dont_write_bytecode = True  # no __pycache__ inside an installed skill
import gdd_process
from machine_review import (
    DEFAULT_MARKER, EvidenceError, parse_marker, review_facts, validate_marker,
)
from pr_merge_report import print_human, run_selftest
import bot_review
import skill_config

GOOD_CONCLUSIONS = {"SUCCESS", "SKIPPED", "NEUTRAL"}
# A conclusion that waits: never ok, and reported as pending rather than failing so the verdict
# reason names the real state (`checks pending`, not `checks`).
PENDING_CONCLUSIONS = {"PENDING"}
# Only the structured bucket is authoritative; unknown tokens are pending.
CHECK_VOCABULARY = {
    "pass": "SUCCESS",
    "skipping": "SKIPPED",
    "neutral": "NEUTRAL",
    "fail": "FAILURE",
    "cancel": "CANCELLED",
    "pending": "PENDING",
}
GRAPHQL = (
    "query($owner:String!,$repo:String!,$pr:Int!,$cursor:String){"
    "repository(owner:$owner,name:$repo){pullRequest(number:$pr){"
    "reviewThreads(first:100,after:$cursor){pageInfo{hasNextPage endCursor}"
    "nodes{isResolved path line}}}}}"
)


class GateError(Exception):
    pass


def sh_raw(cmd, cwd=None):
    """Run cmd and hand back (returncode, stdout, stderr); a non-zero exit is data, not an error."""
    try:
        proc = gdd_process.run(cmd, cwd=cwd, capture_output=True, text=True)
    except OSError as exc:
        raise GateError(str(exc)) from exc
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def sh(cmd, cwd=None):
    returncode, stdout, stderr = sh_raw(cmd, cwd)
    if returncode != 0:
        reason = (stderr or stdout or f"exit {returncode}").strip()
        raise GateError(reason.splitlines()[0] if reason else f"exit {returncode}")
    return stdout.strip()


def extract_marker(body, marker=DEFAULT_MARKER):
    """Strict first-marker parsing, including duplicate-key rejection."""
    try:
        return parse_marker(body, marker)
    except EvidenceError:
        return None


TRUSTED_PERMISSIONS = {"admin", "maintain", "write"}


def comment_author(comment):
    """Return lowercase GitHub login for a comment dict, or None when absent."""
    user = comment.get("user")
    if isinstance(user, dict):
        login = user.get("login")
        if isinstance(login, str) and login.strip():
            return login.strip().lower()
    return None


def make_author_trust_checker(owner, name, repo, allowed_authors=None):
    """Return predicate(login) -> bool using explicit allowlist or GitHub collaborator permission.

    Fail closed (GateError -> exit 2) if collaborator permission lookup fails (e.g. 403 token).
    """
    if allowed_authors:
        allowed = {str(item).strip().lower() for item in allowed_authors if str(item).strip()}
        return lambda login: bool(login and login.lower() in allowed)
    cache = {}

    def is_trusted(login):
        if not login:
            return False
        key = login.lower()
        if key in cache:
            return cache[key]
        endpoint = f"repos/{owner}/{name}/collaborators/{quote(key, safe='')}/permission"
        rc, stdout, stderr = sh_raw(["gh", "api", endpoint], cwd=repo)
        if rc != 0:
            detail = (stderr or stdout or f"exit {rc}").strip()
            first = detail.splitlines()[0] if detail else f"exit {rc}"
            raise GateError(
                f"cannot verify review comment author {login!r} via {endpoint}: {first} "
                "(pass --allowed-review-authors to specify trusted logins explicitly)"
            )
        try:
            payload = json.loads(stdout)
        except ValueError as exc:
            raise GateError(f"unreadable permission response for {login!r}") from exc
        perm = str((payload or {}).get("permission") or "").strip().lower()
        trusted = perm in TRUSTED_PERMISSIONS
        cache[key] = trusted
        return trusted

    return is_trusted


def evaluate_base(base_ref, mergeable, merge_state, base_is_ancestor=True, allow_behind_base=False):
    """Pure. Check PR mergeability and base-branch currency: (facts, reasons)."""
    mergeable_norm = str(mergeable or "").strip().upper() or None
    state_norm = str(merge_state or "").strip().upper() or None
    facts = {
        "ref": base_ref or None,
        "mergeable": mergeable_norm,
        "merge_state": state_norm,
        "ancestor": base_is_ancestor,
        "allow_behind": bool(allow_behind_base),
    }
    reasons = []
    if mergeable_norm == "CONFLICTING" or state_norm in {"DIRTY", "CONFLICTING"}:
        reasons.append("pr conflicting")
    elif state_norm == "BEHIND" and not allow_behind_base:
        reasons.append("base behind")
    if base_is_ancestor is False and not allow_behind_base and "base behind" not in reasons:
        reasons.append("base behind")
    facts["pass"] = len(reasons) == 0
    return facts, reasons


def check_base_ancestry(repo, remote, base_ref, head_sha):
    """Fetch remote/<base_ref> and verify FETCH_HEAD is an ancestor of head_sha."""
    if not base_ref or not head_sha:
        return None
    sh(["git", "-C", repo, "fetch", "--", remote, f"refs/heads/{base_ref}"])
    rc, _, stderr = sh_raw(
        ["git", "-C", repo, "merge-base", "--is-ancestor", "FETCH_HEAD", head_sha]
    )
    if rc == 0:
        return True
    if rc == 1:
        return False
    detail = (stderr or f"exit {rc}").strip()
    raise GateError(f"git merge-base --is-ancestor failed: {detail.splitlines()[0]}")


def evaluate_review(
    comments,
    head_sha,
    marker=DEFAULT_MARKER,
    allow_no_machine_review=False,
    is_trusted_author=None,
):
    """comments are newest-first. Pure when is_trusted_author is pure (no gh/git)."""
    validate_marker(marker)
    ignored_untrusted = []
    for comment in comments or []:
        if not isinstance(comment, dict):
            raise GateError("comment must be an object")
        body = comment.get("body", "")
        if body is None:
            body = ""
        if not isinstance(body, str):
            raise GateError("comment body must be text")
        if marker not in body:
            continue
        author = comment_author(comment)
        if is_trusted_author is not None and not is_trusted_author(author):
            ignored_untrusted.append({"comment_id": comment.get("id"), "author": author})
            continue
        parsed = extract_marker(body, marker)
        if parsed is None:
            return {
                "found": True,
                "allowed": False,
                "pass": False,
                "status": None,
                "has_any_findings": None,
                "has_blocking_findings": None,
                "commit_sha": None,
                "head_match": False,
                "created_at": comment.get("created_at"),
                "updated_at": comment.get("updated_at"),
                "comment_id": comment.get("id"),
                "author": author,
                "ignored_untrusted": ignored_untrusted,
                "reason": "marker unparsable",
            }
        return {
            **review_facts(parsed, head_sha),
            "found": True,
            "allowed": False,
            "created_at": comment.get("created_at"),
            "updated_at": comment.get("updated_at"),
            "comment_id": comment.get("id"),
            "author": author,
            "ignored_untrusted": ignored_untrusted,
        }
    return {
        "found": False,
        "allowed": bool(allow_no_machine_review),
        "pass": bool(allow_no_machine_review),
        "status": None,
        "has_any_findings": None,
        "has_blocking_findings": None,
        "commit_sha": None,
        "head_match": False,
        "comment_id": None,
        "author": None,
        "ignored_untrusted": ignored_untrusted,
        "reason": "none" if allow_no_machine_review else "marker unknown",
    }

def evaluate_checks(checks, allow_no_checks=False):
    """A PR with no check runs is not green: no workflow ran, or none was dispatched."""
    total = len(checks)
    ok = pending = failing = 0
    for check in checks:
        state = str(check.get("state") or "").upper()
        conclusion = str(check.get("conclusion") or "").upper()
        if state == "COMPLETED" and conclusion in GOOD_CONCLUSIONS:
            ok += 1
        elif state in {"PENDING", "QUEUED", "IN_PROGRESS", "WAITING"}:
            pending += 1
        else:
            failing += 1
    if total == 0:
        return {
            "total": 0,
            "ok": 0,
            "pending": 0,
            "failing": 0,
            "pass": bool(allow_no_checks),
            "reason": "no checks (allowed by flag)" if allow_no_checks else "no checks",
        }
    return {
        "total": total,
        "ok": ok,
        "pending": pending,
        "failing": failing,
        "pass": pending == 0 and failing == 0,
        "reason": "ok" if pending == 0 and failing == 0 else "checks not green",
    }


def bucket_check(entry):
    """Convert a GH check bucket and retain its observed state and link for reporting."""
    bucket = str(entry.get("bucket") or "").lower()
    conclusion = CHECK_VOCABULARY.get(bucket)
    # A declared pending bucket and an unknown one alike carry no completed verdict, so both reach
    # evaluate_checks as a pending state — an unknown bucket with no conclusion to report either.
    waits = conclusion is None or conclusion in PENDING_CONCLUSIONS
    return {
        "name": entry.get("name"),
        "state": "PENDING" if waits else "COMPLETED",
        "conclusion": conclusion,
        "observed_state": entry.get("state"),
        "link": entry.get("link"),
    }


def fetch_checks(pr, repo):
    returncode, stdout, stderr = sh_raw(
        ["gh", "pr", "checks", str(pr), "--json", "name,state,bucket,link"], cwd=repo
    )
    if returncode == 0:
        try:
            data = json.loads(stdout)
        except ValueError as exc:
            raise GateError(f"gh pr checks --json: malformed output: {exc}") from exc
        if not isinstance(data, list):
            raise GateError("gh pr checks --json: expected a list of checks")
        for entry in data:
            if not isinstance(entry, dict):
                raise GateError(
                    "gh pr checks --json: expected an object per check, got "
                    + type(entry).__name__
                )
        return [bucket_check(entry) for entry in data]

    # gh reports an empty rollup as an error before reaching its JSON exporter.
    if (returncode == 1 and not stdout.strip()
            and re.fullmatch(r"no checks reported on the '[^\r\n]+' branch", stderr.strip())):
        return []
    detail = (stderr or stdout).strip().splitlines()
    raise GateError(f"gh pr checks --json: exit {returncode}" + (f": {detail[0]}" if detail else ""))


def fetch_pull_reviews(owner, name, pr, repo):
    """Every pull-request review, oldest first, read only when a review bot is listed."""
    reviews, page = [], 1
    while True:
        raw = sh(
            ["gh", "api",
             f"repos/{owner}/{name}/pulls/{pr}/reviews?per_page=100&page={page}"],
            cwd=repo,
        )
        listed = json.loads(raw or "[]")
        if not isinstance(listed, list):
            raise GateError("gh api reviews: expected a JSON array")
        reviews.extend(listed)
        if len(listed) < 100:
            return reviews
        page += 1


def resolve_bot_authors(flag_values, repo):
    """Listed review-bot logins: flag, then env, then user config; none by default."""
    flag = ",".join(flag_values) if flag_values else None
    try:
        raw = skill_config.resolve(
            "gdd", "bot_review_authors", flag=flag, repo_root=repo, allow_repo=False
        )
        return bot_review.parse_logins(raw)
    except (skill_config.ConfigError, bot_review.BotConfigError) as exc:
        raise GateError(str(exc)) from exc


def fetch_review_threads(owner, name, pr, repo):
    """Every review thread, following pageInfo — a 100-thread PR must not hide one."""
    nodes, cursor = [], None
    while True:
        args = [
            "gh", "api", "graphql",
            "-f", f"query={GRAPHQL}",
            "-f", f"owner={owner}",
            "-f", f"repo={name}",
            "-F", f"pr={pr}",
        ]
        if cursor:
            args.extend(["-f", f"cursor={cursor}"])
        payload = json.loads(sh(args, cwd=repo))
        if payload.get("errors"):
            raise GateError(f"graphql: {payload['errors']}")
        block = (
            payload.get("data", {})
            .get("repository", {})
            .get("pullRequest", {})
            .get("reviewThreads", {})
            or {}
        )
        nodes.extend(block.get("nodes") or [])
        page = block.get("pageInfo") or {}
        cursor = page.get("endCursor")
        if not page.get("hasNextPage") or not cursor:
            return nodes


def fetch_issue_comments(owner, name, pr, repo):
    """Every issue comment, oldest first — `gh pr view --json comments` truncates on big PRs."""
    comments, page = [], 1
    while True:
        raw = sh(
            ["gh", "api",
             f"repos/{owner}/{name}/issues/{pr}/comments?per_page=100&page={page}"],
            cwd=repo,
        )
        batch = json.loads(raw or "[]")
        if not isinstance(batch, list):
            raise GateError("gh api comments: expected a JSON array")
        comments.extend(batch)
        if len(batch) < 100:
            return comments
        page += 1


def evaluate_pr_state(state, is_draft):
    """Pure. A merged/closed PR or a draft can never be merged right now."""
    facts = {"state": state or "?", "draft": bool(is_draft), "open": state == "OPEN"}
    if state != "OPEN":
        return facts, ["pr not open"]
    if facts["draft"]:
        return facts, ["pr is draft"]
    return facts, []


def resolve_head(head, ref, local_head, local_branch, verified_head):
    """Pure. Decide how the PR head was verified: (facts, reasons, verified)."""
    facts = {
        "local": local_head,
        "remote": head,
        "ref": ref,
        "verified": verified_head or None,
        "match": None,
    }
    if verified_head:
        facts["mode"] = "verified"
        facts["match"] = verified_head == head and bool(re.fullmatch(r"[0-9a-f]{40}", head))
        if not facts["match"]:
            return facts, ["head mismatch"], False
        return facts, [], True
    if ref and local_branch == ref:
        facts["mode"] = "local"
        facts["match"] = local_head == head and bool(re.fullmatch(r"[0-9a-f]{40}", head))
        if not facts["match"]:
            return facts, ["head mismatch"], False
        return facts, [], True
    facts["mode"] = "unknown"
    return facts, ["head not verified"], False


def evaluate_gates(gates_rc, gates_note, head_verified, now):
    """Pure. A gate result only counts when the head it ran on is known."""
    facts = {"rc": gates_rc, "ts": now, "note": gates_note, "pass": None}
    if gates_rc is None:
        facts["status"] = "UNKNOWN"
        return facts, ["gates missing"]
    if not head_verified:
        facts["status"] = "UNKNOWN"
        return facts, ["verified head missing"]
    facts["pass"] = gates_rc == 0
    facts["status"] = "PASS" if facts["pass"] else "FAIL"
    return facts, [] if facts["pass"] else ["gates unverified"]


def supports_auto_merge(repo, name_with_owner, base):
    """Only positive evidence of both required checks AND review-thread resolution permits --auto."""
    if not isinstance(base, str) or not base:
        return False
    endpoint = f"repos/{name_with_owner}"

    def api(path, *args):
        try:
            return json.loads(sh(["gh", "api", endpoint + path, *args], cwd=repo))
        except (GateError, ValueError):
            return None

    def named_checks(rows):
        return isinstance(rows, list) and any(
            isinstance(row, dict) and isinstance(row.get("context"), str) and row["context"].strip()
            for row in rows
        )

    if api("", "-q", ".allow_auto_merge") is not True:
        return False
    branch = quote(base, safe="")
    pages = api(f"/rules/branches/{branch}", "--paginate", "--slurp")
    rules = [
        rule
        for page in (pages if isinstance(pages, list) else [])
        if isinstance(page, list)
        for rule in page
        if isinstance(rule, dict)
    ]
    ruleset_checks = any(
        rule.get("type") == "required_status_checks"
        and isinstance(rule.get("parameters"), dict)
        and named_checks(rule["parameters"].get("required_status_checks"))
        for rule in rules
    )
    ruleset_threads = any(
        rule.get("type") == "pull_request"
        and isinstance(rule.get("parameters"), dict)
        and rule["parameters"].get("required_review_thread_resolution") is True
        for rule in rules
    )
    if ruleset_checks and ruleset_threads:
        return True

    protection = api(f"/branches/{branch}/protection")
    if not isinstance(protection, dict):
        return False
    status_checks = protection.get("required_status_checks")
    classic_checks = False
    if isinstance(status_checks, dict):
        contexts = status_checks.get("contexts")
        classic_checks = named_checks(status_checks.get("checks")) or (
            isinstance(contexts, list)
            and any(isinstance(context, str) and context.strip() for context in contexts)
        )
    conv = protection.get("required_conversation_resolution")
    classic_threads = isinstance(conv, dict) and conv.get("enabled") is True
    return (ruleset_checks or classic_checks) and (ruleset_threads or classic_threads)


def evaluate_ci(pr, repo, facts, reasons, allow_no_checks):
    rows = fetch_checks(pr, repo)
    checks = evaluate_checks(rows, allow_no_checks=allow_no_checks)
    facts["checks"] = checks
    facts["checks_source"] = "json"
    if not checks["pass"]:
        facts["non_passing_checks"] = [
            {"name": row.get("name"), "state": row.get("observed_state"), "link": row.get("link")}
            for row in rows
            if row["state"] != "COMPLETED" or row["conclusion"] not in GOOD_CONCLUSIONS
        ]
        if checks["total"] == 0:
            reasons.append("no checks")
        elif checks["pending"] and not checks["failing"]:
            # A run still in flight is not a failure; the verdict must say which it is.
            reasons.append("checks pending")
        else:
            reasons.append("checks")


def _normalize_model_id(value):
    """Normalize a model identifier for cross-model equality comparison.

    Strips leading `req:` fallback prefix, provider prefix (`/`), and effort/upstream
    suffixes (`:` / `@`) regardless of suffix order.
    """
    if not isinstance(value, str):
        return ""
    text = value.strip().lower()
    if not text:
        return ""
    if text.startswith("req:"):
        text = text[4:].strip()
    if "/" in text:
        text = text.rsplit("/", 1)[-1]
    for sep in ("@", ":"):
        if sep in text:
            text = text.split(sep, 1)[0]
    return text.strip()


def evaluate_cross_model(review_facts_dict, author_model, *, require_cross_model=False):
    """Opt-in L52 cross-model check: reject review_model == author_model self-review.

    Zero overhead when neither `require_cross_model` nor `author_model` is active.
    """
    if not require_cross_model and not author_model:
        return None, []
    author_raw = (author_model or "").strip()
    if not author_raw:
        return {
            "required": True,
            "author_model": None,
            "review_model": review_facts_dict.get("model"),
            "pass": False,
            "reason": "author_model missing",
        }, ["cross-model author missing"]
    review_raw = str(review_facts_dict.get("model") or "").strip()
    if not review_raw:
        return {
            "required": True,
            "author_model": author_raw,
            "review_model": None,
            "pass": False,
            "reason": "review_model missing",
        }, ["cross-model review missing"]
    same_exact = author_raw.lower() == review_raw.lower()
    norm_author = _normalize_model_id(author_raw)
    norm_review = _normalize_model_id(review_raw)
    if not norm_author:
        return {
            "required": True,
            "author_model": author_raw,
            "review_model": review_raw,
            "pass": False,
            "reason": f"author_model normalized to empty ({author_raw!r})",
        }, ["cross-model author missing"]
    if not norm_review:
        return {
            "required": True,
            "author_model": author_raw,
            "review_model": review_raw,
            "pass": False,
            "reason": f"review_model normalized to empty ({review_raw!r})",
        }, ["cross-model review missing"]
    same_norm = norm_author == norm_review
    if same_exact or same_norm:
        return {
            "required": True,
            "author_model": author_raw,
            "review_model": review_raw,
            "pass": False,
            "reason": f"self-review rejected ({review_raw} matches author {author_raw})",
        }, ["self-review"]
    return {
        "required": True,
        "author_model": author_raw,
        "review_model": review_raw,
        "pass": True,
        "reason": "ok",
    }, []


def evaluate(
    pr,
    repo,
    gates_rc,
    gates_note=None,
    verified_head=None,
    marker=DEFAULT_MARKER,
    allow_no_machine_review=False,
    allow_no_checks=False,
    auto=False,
    allowed_review_authors=None,
    allow_behind_base=False,
    remote="origin",
    require_cross_model=False,
    author_model=None,
    bot_review_authors=frozenset(),
):
    facts = {"pr": int(pr) if str(pr).isdigit() else pr, "gates": {}, "marker": marker}
    reasons = []
    now = datetime.now().astimezone().isoformat(timespec="seconds")

    local_head = sh(["git", "-C", repo, "rev-parse", "HEAD"])
    local_branch = sh(["git", "-C", repo, "rev-parse", "--abbrev-ref", "HEAD"])
    view_cmd = [
        "gh", "pr", "view", str(pr), "--json",
        "headRefOid,headRefName,state,isDraft,baseRefName,mergeable,mergeStateStatus",
    ]
    view = json.loads(sh(view_cmd, cwd=repo))
    pr_state, state_reasons = evaluate_pr_state(view.get("state"), view.get("isDraft"))
    facts["pr_state"] = pr_state
    if state_reasons:
        facts["gates"], _ = evaluate_gates(gates_rc, gates_note, False, now)
        return facts, state_reasons

    head = view.get("headRefOid") or ""
    head_facts, head_reasons, head_verified = resolve_head(
        head, view.get("headRefName"), local_head, local_branch, verified_head,
    )
    facts["head"] = head_facts
    reasons.extend(head_reasons)

    base = view.get("baseRefName")
    base_is_ancestor = True
    if base and not allow_behind_base and re.fullmatch(r"[0-9a-f]{40}", head):
        base_is_ancestor = check_base_ancestry(repo, remote, base, head)
    base_facts, base_reasons = evaluate_base(
        base,
        view.get("mergeable"),
        view.get("mergeStateStatus"),
        base_is_ancestor=base_is_ancestor,
        allow_behind_base=allow_behind_base,
    )
    facts["base_state"] = base_facts
    reasons.extend(base_reasons)

    facts["gates"], gate_reasons = evaluate_gates(gates_rc, gates_note, head_verified, now)
    reasons.extend(gate_reasons)

    name_with_owner = sh(
        ["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
        cwd=repo,
    )
    owner, _, name = name_with_owner.partition("/")

    if auto and supports_auto_merge(repo, name_with_owner, base):
        facts["checks_source"] = "github"
        facts["base"] = base
    else:
        evaluate_ci(pr, repo, facts, reasons, allow_no_checks)

    comments = fetch_issue_comments(owner, name, pr, repo)
    trust_checker = make_author_trust_checker(
        owner, name, repo, allowed_authors=allowed_review_authors
    )
    review = evaluate_review(
        list(reversed(comments)),
        head,
        marker,
        allow_no_machine_review,
        is_trusted_author=trust_checker,
    )
    facts["review"] = review
    selected_source = "marker"
    if bot_review_authors:
        reviews = fetch_pull_reviews(owner, name, pr, repo)
        bot = bot_review.evaluate(comments, reviews, head, bot_review_authors)
        facts["bot_review"] = bot.facts(bot_review_authors)
        decision = bot_review.decide(review, bot, allow_no_machine_review)
        facts["review_decision"] = decision
        selected_source = decision["source"]
        if not decision["pass"]:
            reasons.append(decision["reason"])
    elif not review["pass"]:
        reasons.append(review["reason"] if not review["found"] else "review")

    # Provenance belongs to the evidence the review clause accepted. A review bot's artifacts name
    # no model, so cross-model validation of a bot-selected review fails closed.
    selected = review
    if selected_source == "bot":
        selected = {"model": None}
    cross_facts, cross_reasons = evaluate_cross_model(
        selected,
        author_model,
        require_cross_model=require_cross_model,
    )
    if cross_facts is not None:
        facts["cross_model"] = cross_facts
        reasons.extend(cross_reasons)

    nodes = fetch_review_threads(owner, name, pr, repo)
    unresolved = [node for node in nodes if not node.get("isResolved")]
    facts["threads"] = {
        "total": len(nodes),
        "unresolved": len(unresolved),
        "pass": len(unresolved) == 0,
    }
    if unresolved:
        reasons.append("threads")

    facts["repo"] = name_with_owner
    return facts, reasons


def selftest():
    return run_selftest(
        SimpleNamespace(
            evaluate_review=evaluate_review,
            evaluate_base=evaluate_base,
            resolve_head=resolve_head,
            evaluate_gates=evaluate_gates,
            evaluate_checks=evaluate_checks,
            bucket_check=bucket_check,
            evaluate_pr_state=evaluate_pr_state,
        )
    )


def build_parser():
    parser = argparse.ArgumentParser(
        description="Mechanical merge gate for one PR.",
        epilog="Exit 0 MERGE-OK or MERGE-QUEUED, 1 BLOCKED, 2 usage/gh/git error.",
    )
    parser.add_argument("pr", nargs="?", help="PR number")
    parser.add_argument("--repo", default=os.getcwd(), help="repo path (default: cwd)")
    parser.add_argument("--gates-rc", type=int, default=None, help="local gate exit code")
    parser.add_argument("--gates-note", default=None, help="gate context")
    parser.add_argument(
        "--verified-head",
        default=None,
        help="SHA the gates actually ran on (required to make --gates-rc count)",
    )
    parser.add_argument(
        "--marker",
        default=DEFAULT_MARKER,
        help="machine-review marker token; same strict evidence schema for all markers (default: %(default)s)",
    )
    parser.add_argument(
        "--allow-no-machine-review",
        action="store_true",
        help="accept a repo with no machine-review marker (prints `marker: none`)",
    )
    parser.add_argument(
        "--allow-no-checks",
        action="store_true",
        help="accept a PR with zero check runs (only for repos with no CI; explicit opt-out)",
    )
    parser.add_argument(
        "--allowed-review-authors",
        action="append",
        default=None,
        help="trusted GitHub login(s) for machine-review comments (repeatable; default checks repo write/maintain/admin permission)",
    )
    parser.add_argument(
        "--allow-behind-base",
        action="store_true",
        help="allow merging when base branch has moved ahead (conflicts still block)",
    )
    parser.add_argument(
        "--remote",
        default="origin",
        help="git remote name used for base-branch ancestry check (default: %(default)s)",
    )
    parser.add_argument("--json", action="store_true", help="emit one JSON object")
    parser.add_argument("--auto", action="store_true",
                        help="submit auto-merge if GitHub enforces required checks and review-thread resolution; otherwise gate only")
    parser.add_argument(
        "--require-cross-model",
        action="store_true",
        help="opt-in L52 check: reject machine review when review_model matches --author-model",
    )
    parser.add_argument(
        "--author-model",
        default=None,
        help="author model ID used to verify cross-model review (rejects self-review when equal to review model)",
    )
    parser.add_argument(
        "--bot-review-author",
        action="append",
        default=None,
        help="login of a review bot whose exact-head review counts as machine review "
             "(repeatable; config key [gdd] bot_review_authors; default none)",
    )
    parser.add_argument("--selftest", action="store_true", help="offline fixture test")
    return parser


def main():
    args = build_parser().parse_args()
    if args.selftest:
        return selftest()
    if not args.pr:
        print("pr-merge-check: PR number is required", file=sys.stderr)
        return 2
    if not str(args.pr).isdigit():
        print(f"pr-merge-check: PR must be numeric, got {args.pr!r}", file=sys.stderr)
        return 2
    if args.require_cross_model and not (args.author_model and args.author_model.strip()):
        print(
            "pr-merge-check: --require-cross-model requires --author-model <id>",
            file=sys.stderr,
        )
        return 2
    try:
        validate_marker(args.marker)
        bot_authors = resolve_bot_authors(args.bot_review_author, args.repo)
        facts, reasons = evaluate(
            args.pr,
            args.repo,
            args.gates_rc,
            args.gates_note,
            verified_head=args.verified_head,
            marker=args.marker,
            allow_no_machine_review=args.allow_no_machine_review,
            allow_no_checks=args.allow_no_checks,
            auto=args.auto,
            allowed_review_authors=args.allowed_review_authors,
            allow_behind_base=args.allow_behind_base,
            remote=args.remote,
            require_cross_model=args.require_cross_model,
            author_model=args.author_model,
            bot_review_authors=bot_authors,
        )
        verdict = "BLOCKED" if reasons else "MERGE-OK"
        if not reasons and facts.get("checks_source") == "github":
            sh(["gh", "pr", "merge", args.pr, "--auto", "--squash", "--match-head-commit",
                facts["head"]["remote"]], cwd=args.repo)
            verdict = "MERGE-QUEUED"
    except (GateError, ValueError) as exc:
        print(f"pr-merge-check: {exc}", file=sys.stderr)
        return 2
    facts["verdict"] = verdict
    facts["reasons"] = reasons
    if args.json:
        print(json.dumps(facts, indent=2))
    else:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(errors="backslashreplace")
        print_human(facts, reasons)
    return 0 if not reasons else 1


if __name__ == "__main__":
    sys.exit(main())
