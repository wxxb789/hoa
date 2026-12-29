"""Review-bot verdict cells for the merge-gate matrix: synthetic fixtures, real comment shapes.

Each body copies the structure the Codex GitHub app posts on this repository's own pull requests
(read 2026-12-29): the summary comment edited in place with `codex-review-state:v1`, the clean
receipt comment, and the pull-request review whose findings are inline comments. Logins, SHAs and
times are invented. Every cell is driven through `main()` by `test_verdict_matrix.py`.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from machine_review import evidence_comment, make_evidence

BOT = "review-bot[bot]"
OTHER_BOT = "other-bot[bot]"
MAINTAINER = "fixture-maintainer"


def at(minute: int) -> str:
    return "2026-01-01T00:%02d:00Z" % minute


def state(
    sha: str,
    minute: int,
    *,
    status: str = "completed",
    unresolved: bool = False,
    login: str = BOT,
    edited: int | None = None,
    raw: str | None = None,
) -> dict:
    review = {
        "commit_sha": sha,
        "has_any_findings": unresolved,
        "has_unresolved_findings": unresolved,
        "status": status,
    }
    payload = (
        raw
        if raw is not None
        else json.dumps(
            {
                "code_review": review,
                "security_review": {"commit_sha": None, "status": None},
            },
            separators=(",", ":"),
        )
    )
    body = (
        "<!-- codex-pull-request-review-summary -->\n<!-- codex-review-state:v1 %s -->\n\n"
        "<details>\n<summary><strong>Codex Review Summary</strong></summary>\n</details>"
        % payload
    )
    return {
        "id": 9000 + minute,
        "user": {"login": login},
        "body": body,
        "created_at": at(0),
        "updated_at": at(edited if edited is not None else minute),
    }


def clean_receipt(sha: str, minute: int, login: str = BOT) -> dict:
    body = (
        "<!-- codex-review-receipt:v1 -->\n\nCodex Review: Didn't find any major issues. "
        ":rocket:\n\n**Reviewed commit:** `%s`\n\n<details> <summary>About Codex in GitHub"
        "</summary>\n</details>" % sha
    )
    return {
        "id": 8000 + minute,
        "user": {"login": login},
        "body": body,
        "created_at": at(minute),
    }


def findings_review(sha: str, minute: int, login: str = BOT) -> dict:
    body = (
        "<!-- codex-review-receipt:v1 -->\n\n\n### Codex Review\n\nHere are some automated "
        "review suggestions for this pull request.\n\n**Reviewed commit:** `%s`\n    \n\n"
        "<details> <summary>About Codex in GitHub</summary>\n</details>\n\n"
        "<!-- codex-review-turn:8a33450:findings -->" % sha[:10]
    )
    return {
        "id": 7000 + minute,
        "user": {"login": login},
        "body": body,
        "commit_id": sha,
        "submitted_at": at(minute),
        "state": "COMMENTED",
    }


def mixed_review(sha: str, minute: int) -> dict:
    """A review that carries the clean phrase and a findings turn: the turn marker decides."""
    review = findings_review(sha, minute)
    review["body"] = review["body"].replace(
        "Here are some automated",
        "Didn't find any major issues. Here are some automated",
    )
    return review


def prose_receipt(sha: str, minute: int) -> dict:
    """A receipt whose prose denies success; only the structured state may decide."""
    receipt = clean_receipt(sha, minute)
    receipt["body"] = receipt["body"].replace(
        "Didn't find any major issues. :rocket:",
        'The previous message "Didn\'t find any major issues" was incorrect; this review failed.',
    )
    return receipt


def reworded_receipt(sha: str, minute: int) -> dict:
    """A findings-free receipt whose wording changed: the structured fields still decide."""
    receipt = clean_receipt(sha, minute)
    receipt["body"] = receipt["body"].replace(
        "Didn't find any major issues. :rocket:", "No blocking issues in this diff."
    )
    return receipt


def model_marker(head: str, minute: int, model: str) -> dict:
    """A clean marker naming its reviewer model, for the cross-model clause."""
    evidence = make_evidence(
        b"review report\n", head, model, "fixture-provider", False, False
    )
    return {
        "id": 3000 + minute,
        "user": {"login": MAINTAINER},
        "body": evidence_comment(evidence),
        "created_at": at(minute),
        "updated_at": at(minute),
    }


def unparsable_marker(minute: int) -> dict:
    return {
        "id": 4000 + minute,
        "user": {"login": MAINTAINER},
        "body": "machine-review-state:v1 {not json",
        "created_at": at(minute),
        "updated_at": at(minute),
    }


def usage_limit(minute: int) -> dict:
    return {
        "id": 6000 + minute,
        "user": {"login": BOT},
        "created_at": at(minute),
        "body": "You have reached your Codex usage limits for code reviews.",
    }


def marker(
    head: str, minute: int, *, blocking: bool = False, edited: int | None = None
) -> dict:
    evidence = make_evidence(
        b"review report\n",
        head,
        "fixture-model",
        "fixture-provider",
        blocking,
        blocking,
    )
    return {
        "id": 5000 + minute,
        "user": {"login": MAINTAINER},
        "body": evidence_comment(evidence),
        "created_at": at(minute),
        "updated_at": at(edited if edited is not None else minute),
    }


def cells(cell: Callable[..., object], green: tuple, head: str) -> list:
    """Every bot cell; `cell` is the matrix's constructor, `green` its passing checks read."""
    old = "0badc0de" + "1" * 32

    def bot(
        cid: str,
        comments: list,
        reviews: list,
        verdict: str,
        reason: str | None,
        why: str,
        **extra: object,
    ) -> object:
        options = {
            "bot_authors": (BOT,),
            "allow_review": False,
            "review_pages": [reviews],
            **extra,
        }
        code = {"MERGE-OK": 0, "BLOCKED": 1, "ERROR": 2}[verdict]
        return cell(
            cid,
            green,
            False,
            code,
            verdict,
            reason,
            (1, 1, 0, 0) if code != 2 else None,
            why,
            comment_pages=[comments],
            **options,
        )

    clean = [state(head, 3), clean_receipt(head[:10], 4)]
    return [
        bot(
            "bot-clean-head-merges",
            clean,
            [],
            "MERGE-OK",
            None,
            "a clean state and a clean receipt that both name the head satisfy review",
        ),
        bot(
            "bot-seven-hex-receipt-merges",
            [state(head, 3), clean_receipt(head[:7], 4)],
            [],
            "MERGE-OK",
            None,
            "seven hex digits are the shortest receipt prefix accepted",
        ),
        bot(
            "bot-six-hex-receipt-blocks",
            [state(head, 3), clean_receipt(head[:6], 4)],
            [],
            "BLOCKED",
            "review",
            "a six-digit receipt SHA is unreadable, never a head match",
        ),
        bot(
            "bot-findings-at-head-blocks",
            [state(head, 5, unresolved=True)],
            [findings_review(head, 4)],
            "BLOCKED",
            "review",
            "findings on the head block, as the bot reports them",
        ),
        bot(
            "bot-newer-findings-receipt-blocks",
            clean,
            [findings_review(head, 6)],
            "BLOCKED",
            "review",
            "the newest receipt decides: findings after a clean receipt block",
        ),
        bot(
            "bot-tied-receipts-block",
            [state(head, 3), clean_receipt(head[:10], 6)],
            [findings_review(head, 6)],
            "BLOCKED",
            "review",
            "receipts at the same time resolve to the one with findings",
        ),
        bot(
            "bot-unresolved-state-blocks",
            [state(head, 5, unresolved=True), clean_receipt(head[:10], 4)],
            [],
            "BLOCKED",
            "review",
            "a state with unresolved findings on the head blocks",
        ),
        bot(
            "bot-failed-state-blocks",
            [state(head, 5, status="failed"), clean_receipt(head[:10], 4)],
            [],
            "BLOCKED",
            "review",
            "a state whose review did not complete blocks",
        ),
        bot(
            "bot-unreadable-state-blocks",
            [state(head, 5, raw="{not json"), clean_receipt(head[:10], 4)],
            [],
            "BLOCKED",
            "review",
            "an unreadable state blocks instead of being skipped",
        ),
        bot(
            "bot-receipt-without-state-blocks",
            [clean_receipt(head[:10], 4)],
            [],
            "BLOCKED",
            "review",
            "a receipt the state does not confirm blocks",
        ),
        bot(
            "bot-state-head-receipt-old-blocks",
            [state(head, 3), clean_receipt(old[:10], 4)],
            [],
            "BLOCKED",
            "review",
            "a state on the head with the newest receipt on an old head disagree",
        ),
        bot(
            "bot-state-old-receipt-head-blocks",
            [state(old, 3), clean_receipt(head[:10], 4)],
            [],
            "BLOCKED",
            "review",
            "a receipt on the head with the newest state on an old head disagree",
        ),
        bot(
            "bot-stale-review-blocks",
            [state(old, 3), clean_receipt(old[:10], 4)],
            [],
            "BLOCKED",
            "review",
            "a review of an older head is not a review of this one",
        ),
        bot(
            "bot-stale-not-forgiven-by-opt-out",
            [state(old, 3), clean_receipt(old[:10], 4)],
            [],
            "BLOCKED",
            "review",
            "--allow-no-machine-review forgives absence, not a stale review",
            allow_review=True,
        ),
        bot(
            "bot-unlisted-login-ignored",
            [
                state(head, 3, login=OTHER_BOT),
                clean_receipt(head[:10], 4, login=OTHER_BOT),
            ],
            [],
            "BLOCKED",
            "marker unknown",
            "only listed logins count as review evidence",
        ),
        bot(
            "bot-unlisted-findings-ignored",
            clean,
            [findings_review(head, 6, login=OTHER_BOT)],
            "MERGE-OK",
            None,
            "an unlisted login's review neither satisfies nor vetoes",
        ),
        bot(
            "bot-usage-limit-is-not-review",
            [usage_limit(4)],
            [],
            "BLOCKED",
            "marker unknown",
            "a usage-limit notice from the bot is no review",
        ),
        bot(
            "bot-off-without-listing",
            clean,
            [],
            "BLOCKED",
            "marker unknown",
            "with no login listed, the bot source is off",
            bot_authors=(),
        ),
        bot(
            "bot-reviews-page-2-blocks",
            clean,
            [],
            "BLOCKED",
            "review",
            "a findings review on reviews page 2 is read",
            review_pages=[
                [
                    {
                        "id": index,
                        "user": {"login": MAINTAINER},
                        "body": "lgtm",
                        "submitted_at": at(1),
                    }
                    for index in range(100)
                ],
                [findings_review(head, 6)],
            ],
        ),
        bot(
            "bot-env-lists-login",
            clean,
            [],
            "MERGE-OK",
            None,
            "the env var lists the bot",
            bot_authors=(),
            env={"GDD_BOT_REVIEW_AUTHORS": BOT},
        ),
        bot(
            "bot-config-lists-login",
            clean,
            [],
            "MERGE-OK",
            None,
            "the user config lists the bot",
            bot_authors=(),
            config_text='[gdd]\nbot_review_authors = "%s"\n' % BOT,
        ),
        bot(
            "bot-invalid-login-errors",
            clean,
            [],
            "ERROR",
            None,
            "an invalid configured login is an operator error",
            bot_authors=(),
            env={"GDD_BOT_REVIEW_AUTHORS": "bad login!"},
            error_contains=("invalid GitHub login",),
        ),
        bot(
            "marker-clean-then-bot-findings-blocks",
            [marker(head, 2)] + [state(head, 5, unresolved=True)],
            [findings_review(head, 4)],
            "BLOCKED",
            "review",
            "a newer blocking bot review overrides an older clean marker",
        ),
        bot(
            "bot-clean-then-marker-blocking-blocks",
            clean + [marker(head, 6, blocking=True)],
            [],
            "BLOCKED",
            "review",
            "a newer blocking marker overrides an older clean bot review",
        ),
        bot(
            "bot-findings-then-marker-clean-merges",
            [state(head, 3, unresolved=True), marker(head, 6)],
            [findings_review(head, 2)],
            "MERGE-OK",
            None,
            "a newer clean marker satisfies review over older bot findings",
        ),
        bot(
            "marker-clean-bot-stale-merges",
            [state(old, 3), clean_receipt(old[:10], 4), marker(head, 5)],
            [],
            "MERGE-OK",
            None,
            "a stale bot review does not veto a clean marker on the head",
        ),
        bot(
            "marker-stale-bot-clean-merges",
            [marker(old, 2)] + clean,
            [],
            "MERGE-OK",
            None,
            "a marker for an older head does not veto a clean bot review",
        ),
        bot(
            "marker-and-bot-tie-blocks",
            [marker(head, 4), state(head, 4, unresolved=True)],
            [findings_review(head, 4)],
            "BLOCKED",
            "review",
            "a clean marker and a blocking bot review at the same time block",
        ),
        bot(
            "bot-clean-text-with-findings-turn-blocks",
            [state(head, 3), clean_receipt(head[:10], 4)],
            [mixed_review(head, 6)],
            "BLOCKED",
            "review",
            "a findings turn marker blocks even beside the clean phrase",
        ),
        bot(
            "bot-receipt-prose-does-not-decide",
            [state(head, 3, unresolved=True), prose_receipt(head[:10], 4)],
            [],
            "BLOCKED",
            "review",
            "an unclean state blocks whatever the receipt's prose says",
        ),
        bot(
            "bot-clean-state-wordless-receipt-merges",
            [state(head, 3), prose_receipt(head[:10], 4)],
            [],
            "MERGE-OK",
            None,
            "receipt prose is not evidence either way: a clean state and a receipt with no "
            "findings marker on the head pass",
        ),
        bot(
            "bot-reworded-clean-receipt-merges",
            [state(head, 3), reworded_receipt(head[:10], 4)],
            [],
            "MERGE-OK",
            None,
            "a receipt's wording is not evidence: with a clean state, a reworded receipt with "
            "no findings marker passes",
        ),
        bot(
            "cross-model-bot-selected-blocks",
            [
                model_marker(old, 2, "reviewer-model"),
                state(head, 3),
                clean_receipt(head[:10], 4),
            ],
            [],
            "BLOCKED",
            "cross-model review missing",
            "a bot review names no model, so cross-model validation of a bot-selected review "
            "fails closed; a stale marker's model is not the selected evidence",
            extra_argv=("--require-cross-model", "--author-model", "author-model"),
        ),
        bot(
            "cross-model-marker-selected-merges",
            [
                state(old, 3),
                clean_receipt(old[:10], 4),
                model_marker(head, 5, "reviewer-model"),
            ],
            [],
            "MERGE-OK",
            None,
            "a clean marker on the head names a different model, so cross-model validation "
            "passes while the bot review is stale",
            extra_argv=("--require-cross-model", "--author-model", "author-model"),
        ),
        bot(
            "bot-tied-unreadable-receipt-blocks",
            [state(head, 3), clean_receipt(head[:10], 4), clean_receipt(head[:5], 4)],
            [],
            "BLOCKED",
            "review",
            "at a timestamp tie an unreadable receipt outranks a clean one, whatever the "
            "collection order",
        ),
        bot(
            "two-bots-never-mix-artifacts",
            [state(head, 4), state(head, 3, status="failed", login=OTHER_BOT)]
            + [clean_receipt(head[:10], 5, login=OTHER_BOT)],
            [findings_review(head, 1)],
            "BLOCKED",
            "review",
            "each listed bot is judged on its own state and receipt: one bot's clean state "
            "cannot pair with another bot's clean receipt",
            bot_authors=(BOT, OTHER_BOT),
        ),
        bot(
            "two-bots-one-blocks-blocks",
            clean + [state(head, 5, unresolved=True, login=OTHER_BOT)],
            [findings_review(head, 4, login=OTHER_BOT)],
            "BLOCKED",
            "review",
            "with two listed bots, one bot's findings block even when the other bot is clean",
            bot_authors=(BOT, OTHER_BOT),
        ),
        bot(
            "two-bots-one-clean-merges",
            clean,
            [],
            "MERGE-OK",
            None,
            "a second listed bot that left nothing does not block a clean first bot",
            bot_authors=(BOT, OTHER_BOT),
        ),
        bot(
            "unparsable-marker-then-clean-bot-merges",
            [unparsable_marker(1), state(head, 3), clean_receipt(head[:10], 4)],
            [],
            "MERGE-OK",
            None,
            "an older unparsable marker keeps its time, so a newer clean bot review supersedes it",
        ),
        bot(
            "clean-bot-then-unparsable-marker-blocks",
            [state(head, 3), clean_receipt(head[:10], 4), unparsable_marker(6)],
            [],
            "BLOCKED",
            "review",
            "a newer unparsable marker still blocks a clean bot review",
        ),
        bot(
            "marker-block-between-bot-artifacts-blocks",
            [
                state(head, 2),
                marker(head, 3, blocking=True),
                clean_receipt(head[:10], 4),
            ],
            [],
            "BLOCKED",
            "review",
            "a bot pass dates from its earliest artifact, so a blocking marker posted between "
            "the bot's state and receipt is newer and decides",
        ),
        bot(
            "edited-marker-dates-from-creation",
            [marker(head, 2, edited=9), state(head, 5, unresolved=True)],
            [findings_review(head, 4)],
            "BLOCKED",
            "review",
            "editing a clean marker later does not make it newer than a bot block",
        ),
    ]
