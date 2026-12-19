#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""Compact single-query PR status snapshot via GitHub GraphQL (`gh api graphql`).

Zero-overhead opt-in bot status: pass `--bot-login <login>` to include a
structured `botReview` section (omitted by default so users without a review
bot see zero vendor-specific schema noise).

Usage:
    pr-status.py <owner/repo#N> [--table] [--bot-login LOGIN]
    pr-status.py --repo <owner/repo> --pr <N> [--table] [--bot-login LOGIN]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Sequence
from datetime import datetime
from typing import Any

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
sys.dont_write_bytecode = True  # no __pycache__ inside an installed skill
import gdd_process

GH_TIMEOUT_SECS = 60.0
# Trivially complete lexical patterns for `<owner/repo#N>` and `<owner/repo>` CLI tokens.
PR_SPEC_RE = re.compile(r"^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#([1-9][0-9]*)$")
REPO_RE = re.compile(r"^([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)$")
# Matches a JSON state comment block emitted by structured review bots (`<!-- <prefix> {...} -->`).
BOT_STATE_MARKER_RE = re.compile(r"<!--\s*[a-z0-9_-]+-review-state:v\d+\s+(\{.*?\})\s*-->", re.DOTALL)
BOT_QUOTA_RE = re.compile(
    r"(?:usage limits? for code reviews|quota exceeded|rate limit exceeded)",
    re.IGNORECASE,
)
PASSING_CHECK_CONCLUSIONS = frozenset({"SUCCESS", "SKIPPED", "NEUTRAL"})
PASSING_STATUS_STATES = frozenset({"SUCCESS"})
FAILING_STATUS_STATES = frozenset({"FAILURE", "ERROR"})
PREVIEW_MAX_CHARS = 120

PR_STATUS_QUERY = """\
query($owner: String!, $name: String!, $number: Int!, $includeComments: Boolean!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      state
      isDraft
      mergeable
      baseRefName
      headRefOid
      commits(last: 1) {
        nodes {
          commit {
            statusCheckRollup {
              contexts(first: 100) {
                pageInfo {
                  hasNextPage
                }
                nodes {
                  __typename
                  ... on CheckRun {
                    name
                    status
                    conclusion
                  }
                  ... on StatusContext {
                    context
                    state
                  }
                }
              }
            }
          }
        }
      }
      reviewThreads(first: 100) {
        pageInfo {
          hasNextPage
        }
        nodes {
          id
          isResolved
          path
          line
          comments(first: 1) {
            nodes {
              author {
                login
              }
              body
            }
          }
        }
      }
      comments(last: 50) @include(if: $includeComments) {
        pageInfo {
          hasPreviousPage
        }
        nodes {
          author {
            login
          }
          body
          url
          createdAt
          updatedAt
        }
      }
    }
  }
}
"""


class PrStatusError(RuntimeError):
    """Actionable failure when querying or parsing PR status."""


def parse_target(
    spec: str | None, repo: str | None, pr: int | None
) -> tuple[str, str, int]:
    if spec is not None:
        if repo is not None or pr is not None:
            raise PrStatusError("Pass either <owner/repo#N> or --repo/--pr, not both.")
        match = PR_SPEC_RE.fullmatch(spec.strip())
        if not match:
            raise PrStatusError(f"Invalid PR spec {spec!r}; expected <owner/repo#N>.")
        repo_name, pr_str = match.group(1), match.group(2)
        owner, name = repo_name.split("/", 1)
        return owner, name, int(pr_str)

    if repo is None or pr is None:
        raise PrStatusError(
            "Provide <owner/repo#N> or both --repo <owner/repo> and --pr <N>."
        )
    match = REPO_RE.fullmatch(repo.strip())
    if not match:
        raise PrStatusError(f"Invalid --repo {repo!r}; expected <owner/repo>.")
    if pr <= 0:
        raise PrStatusError(f"Invalid --pr {pr!r}; expected a positive integer.")
    return match.group(1), match.group(2), pr


def _gh_graphql(
    owner: str, name: str, number: int, *, include_comments: bool = False
) -> dict[str, Any]:
    cmd = [
        "gh",
        "api",
        "graphql",
        "-f",
        f"owner={owner}",
        "-f",
        f"name={name}",
        "-F",
        f"number={number}",
        "-F",
        f"includeComments={'true' if include_comments else 'false'}",
        "-f",
        f"query={PR_STATUS_QUERY}",
    ]
    try:
        proc = gdd_process.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT_SECS,
        )
    except OSError as exc:
        raise PrStatusError(f"gh api graphql: {exc}") from exc
    except Exception as exc:  # subprocess.TimeoutExpired
        raise PrStatusError(f"gh api graphql failed: {exc}") from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise PrStatusError(
            f"gh api graphql failed (exit {proc.returncode}): {detail}"
        )
    try:
        payload = json.loads(proc.stdout or "")
    except ValueError as exc:
        raise PrStatusError(f"gh api graphql returned invalid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise PrStatusError("gh api graphql returned non-object JSON payload.")
    return payload


def _preview_text(body: object) -> str:
    if not isinstance(body, str):
        return ""
    collapsed = " ".join(body.split())
    if len(collapsed) <= PREVIEW_MAX_CHARS:
        return collapsed
    return collapsed[: PREVIEW_MAX_CHARS - 3].rstrip() + "..."


def _page_flag(connection: object, field: str) -> bool:
    if not isinstance(connection, dict):
        return False
    page_info = connection.get("pageInfo")
    return isinstance(page_info, dict) and page_info.get(field) is True


def _parse_checks(pr_node: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    commits = pr_node.get("commits")
    commit_nodes = commits.get("nodes") if isinstance(commits, dict) else None
    contexts: list[dict[str, Any]] = []
    truncated = False
    if isinstance(commit_nodes, list) and commit_nodes:
        latest = commit_nodes[-1]
        commit = latest.get("commit") if isinstance(latest, dict) else None
        rollup = commit.get("statusCheckRollup") if isinstance(commit, dict) else None
        ctx = rollup.get("contexts") if isinstance(rollup, dict) else None
        truncated = _page_flag(ctx, "hasNextPage")
        nodes = ctx.get("nodes") if isinstance(ctx, dict) else None
        if isinstance(nodes, list):
            contexts = [node for node in nodes if isinstance(node, dict)]

    passed = 0
    failed = 0
    pending = 0
    non_passing: list[dict[str, Any]] = []

    for node in contexts:
        if node.get("__typename") == "StatusContext":
            name = str(node.get("context") or "")
            state = str(node.get("state") or "UNKNOWN").upper()
            if state in PASSING_STATUS_STATES:
                passed += 1
            elif state in FAILING_STATUS_STATES:
                failed += 1
                non_passing.append(
                    {"name": name, "status": "COMPLETED", "conclusion": state}
                )
            else:
                pending += 1
                non_passing.append({"name": name, "status": state, "conclusion": None})
            continue

        name = str(node.get("name") or "")
        status = str(node.get("status") or "UNKNOWN").upper()
        raw_conclusion = node.get("conclusion")
        conclusion = str(raw_conclusion).upper() if raw_conclusion is not None else None

        if status != "COMPLETED" or conclusion is None:
            pending += 1
            non_passing.append(
                {"name": name, "status": status, "conclusion": conclusion}
            )
        elif conclusion in PASSING_CHECK_CONCLUSIONS:
            passed += 1
        else:
            failed += 1
            non_passing.append(
                {"name": name, "status": status, "conclusion": conclusion}
            )

    return (
        {
            "total": len(contexts),
            "passed": passed,
            "failed": failed,
            "pending": pending,
            "nonPassing": non_passing,
        },
        truncated,
    )


def _parse_unresolved_threads(pr_node: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    threads = pr_node.get("reviewThreads")
    truncated = _page_flag(threads, "hasNextPage")
    nodes = threads.get("nodes") if isinstance(threads, dict) else None
    items: list[dict[str, Any]] = []
    if isinstance(nodes, list):
        for thread in nodes:
            if not isinstance(thread, dict) or thread.get("isResolved") is True:
                continue
            comments = thread.get("comments")
            comment_nodes = (
                comments.get("nodes") if isinstance(comments, dict) else None
            )
            first = (
                comment_nodes[0]
                if isinstance(comment_nodes, list)
                and comment_nodes
                and isinstance(comment_nodes[0], dict)
                else {}
            )
            author = first.get("author")
            login = (
                author.get("login")
                if isinstance(author, dict) and isinstance(author.get("login"), str)
                else None
            )
            items.append(
                {
                    "id": thread.get("id"),
                    "path": thread.get("path"),
                    "line": thread.get("line"),
                    "author": login,
                    "preview": _preview_text(first.get("body")),
                }
            )
    return {"count": len(items), "items": items}, truncated


def _extract_bot_state_json(body: str) -> dict[str, Any] | None:
    match = BOT_STATE_MARKER_RE.search(body)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(1).strip())
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _comment_timestamp(comment: dict[str, Any]) -> datetime | None:
    for field in ("updatedAt", "createdAt"):
        raw = comment.get(field)
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            return datetime.fromisoformat(raw.strip())
        except ValueError:
            continue
    return None


def _comment_ts_str(comment: dict[str, Any]) -> str | None:
    for field in ("updatedAt", "createdAt"):
        raw = comment.get(field)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return None


def _parse_bot_review(
    pr_node: dict[str, Any], bot_login: str
) -> tuple[dict[str, Any] | None, bool]:
    comments = pr_node.get("comments")
    truncated = _page_flag(comments, "hasPreviousPage")
    nodes = comments.get("nodes") if isinstance(comments, dict) else None
    if not isinstance(nodes, list):
        return None, truncated

    target = bot_login.strip().lower()
    bot_comments: list[dict[str, Any]] = []
    for comment in nodes:
        if not isinstance(comment, dict):
            continue
        author = comment.get("author")
        login = author.get("login") if isinstance(author, dict) else None
        if isinstance(login, str) and login.lower() == target:
            bot_comments.append(comment)

    if not bot_comments:
        return None, truncated

    state_payload: dict[str, Any] | None = None
    state_comment: dict[str, Any] | None = None
    quota_comment: dict[str, Any] | None = None

    for comment in bot_comments:
        body = comment.get("body")
        if not isinstance(body, str):
            continue
        parsed_state = _extract_bot_state_json(body)
        if parsed_state is not None:
            state_payload = parsed_state
            state_comment = comment
        if BOT_QUOTA_RE.search(body):
            quota_comment = comment

    quota_limited = False
    latest = state_comment or bot_comments[-1]
    if quota_comment is not None:
        if state_comment is None:
            quota_limited = True
            latest = quota_comment
        else:
            quota_ts = _comment_timestamp(quota_comment)
            state_ts = _comment_timestamp(state_comment)
            if quota_ts is not None and state_ts is not None:
                if quota_ts >= state_ts:
                    quota_limited = True
                    latest = quota_comment
                else:
                    quota_limited = False
                    latest = state_comment
            else:
                if bot_comments.index(quota_comment) >= bot_comments.index(state_comment):
                    quota_limited = True
                    latest = quota_comment
                else:
                    quota_limited = False
                    latest = state_comment

    return (
        {
            "login": bot_login.strip(),
            "state": state_payload,
            "quotaLimited": quota_limited,
            "commentUrl": latest.get("url"),
            "updatedAt": _comment_ts_str(latest),
        },
        truncated,
    )


def parse_pr_status(
    payload: dict[str, Any], *, bot_login: str | None = None
) -> dict[str, Any]:
    errors = payload.get("errors")
    if isinstance(errors, list) and errors:
        messages = [
            str(entry.get("message") or entry)
            for entry in errors
            if isinstance(entry, dict)
        ]
        raise PrStatusError(f"GraphQL error: {'; '.join(messages) or errors}")

    data = payload.get("data")
    repo = data.get("repository") if isinstance(data, dict) else None
    pr_node = repo.get("pullRequest") if isinstance(repo, dict) else None
    if not isinstance(pr_node, dict):
        raise PrStatusError("Pull request not found in GraphQL response.")

    checks, checks_truncated = _parse_checks(pr_node)
    threads, threads_truncated = _parse_unresolved_threads(pr_node)
    comments_truncated = False

    summary: dict[str, Any] = {
        "state": pr_node.get("state"),
        "isDraft": bool(pr_node.get("isDraft")),
        "mergeable": pr_node.get("mergeable"),
        "baseRefName": pr_node.get("baseRefName"),
        "headRefOid": pr_node.get("headRefOid"),
        "truncated": checks_truncated or threads_truncated,
        "checks": checks,
        "unresolvedThreads": threads,
    }
    if bot_login is not None and bot_login.strip():
        bot_review, comments_truncated = _parse_bot_review(pr_node, bot_login)
        summary["botReview"] = bot_review
        summary["truncated"] = summary["truncated"] or comments_truncated

    return summary


def format_table(summary: dict[str, Any]) -> str:
    head = str(summary.get("headRefOid") or "")
    head_short = head[:12] if head else "-"
    base = summary.get("baseRefName") or "-"
    checks = summary["checks"]
    threads = summary["unresolvedThreads"]

    lines = [
        f"State:     {summary.get('state')} (draft={summary.get('isDraft')}, mergeable={summary.get('mergeable')})",
        f"Target:    {base} @ {head_short}",
        f"Checks:    {checks['passed']} passed, {checks['failed']} failed, {checks['pending']} pending (total {checks['total']})",
    ]
    if summary.get("truncated"):
        lines.append(
            "Warning:   GraphQL connection page limit reached (truncated=true)"
        )
    for check in checks["nonPassing"]:
        detail = check["conclusion"] or check["status"]
        lines.append(f"  - {check['name']}: {detail}")

    lines.append(f"Threads:   {threads['count']} unresolved")
    for item in threads["items"]:
        loc = (
            f"{item['path']}:{item['line']}"
            if item.get("path") and item.get("line") is not None
            else str(item.get("path") or "-")
        )
        author = item.get("author") or "unknown"
        lines.append(f"  - [{item.get('id')}] {loc} ({author}): {item['preview']}")

    if "botReview" in summary:
        bot = summary["botReview"]
        if bot is None:
            lines.append("BotReview: none")
        else:
            cr = (
                bot["state"].get("code_review")
                if isinstance(bot.get("state"), dict)
                else None
            )
            cr_status = cr.get("status") if isinstance(cr, dict) else None
            cr_sha = str(cr.get("commit_sha") or "")[:7] if isinstance(cr, dict) else ""
            parts = [f"login={bot.get('login')}", f"status={cr_status or 'unknown'}"]
            if cr_sha:
                parts.append(f"sha={cr_sha}")
            if bot["quotaLimited"]:
                parts.append("quotaLimited=true")
            if bot.get("updatedAt"):
                parts.append(f"updatedAt={bot['updatedAt']}")
            lines.append(f"BotReview: {', '.join(parts)}")
            if bot.get("commentUrl"):
                lines.append(f"  url: {bot['commentUrl']}")

    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pr-status.py",
        description="Compact single-query PR status snapshot via gh api graphql.",
    )
    parser.add_argument(
        "spec",
        nargs="?",
        help="Target PR as <owner/repo#N> (alternative to --repo and --pr)",
    )
    parser.add_argument("--repo", help="Repository as <owner/repo>")
    parser.add_argument("--pr", type=int, help="Pull request number")
    parser.add_argument(
        "--bot-login",
        default=None,
        help="Optional review bot login to inspect in PR comments (omitted from output when unset)",
    )
    parser.add_argument(
        "--table",
        action="store_true",
        help="Print a compact one-screen table summary instead of JSON",
    )
    args = parser.parse_args(argv)

    try:
        owner, name, number = parse_target(args.spec, args.repo, args.pr)
    except PrStatusError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    try:
        include_comments = bool(args.bot_login and args.bot_login.strip())
        payload = _gh_graphql(
            owner, name, number, include_comments=include_comments
        )
        summary = parse_pr_status(payload, bot_login=args.bot_login)
    except PrStatusError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.table:
        print(format_table(summary))
    else:
        print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
