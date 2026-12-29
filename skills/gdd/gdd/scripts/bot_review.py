"""Review-bot evidence for the merge gate: one reference adapter, stdlib only.

A review bot counts as machine-review evidence only for logins the operator lists
(`--bot-review-author`, env `GDD_BOT_REVIEW_AUTHORS`, or `bot_review_authors` in `[gdd]` of the
user `hoa/skills.*`; default none, so the source is off). The reference adapter reads the comment
formats of the Codex GitHub app. Three artifact shapes count, all from listed logins:

- state: the summary issue comment carrying `<!-- codex-review-state:v1 {json} -->`, edited in
  place, whose `code_review` names the newest review's full `commit_sha`, its `status`, and
  `has_unresolved_findings`;
- receipt: an issue comment or a pull-request review carrying `<!-- codex-review-receipt:v1 -->`
  and the reviewed commit, as a review's `commit_id` or as ``**Reviewed commit:** `<sha>` ``
  (7-40 hex, a prefix of the head). A receipt with findings also carries
  `<!-- codex-review-turn:<hash>:findings -->` (the findings are inline P-badge comments).

Only structured fields decide (`.harness/shared/native-validation.md`): the state's JSON is the
verdict, and a receipt contributes its commit and its findings marker, never its prose. Any other
bot comment, a usage-limit notice for one, is not evidence. Verdicts:

- pass: the newest state names the full head with status `completed` and
  `has_unresolved_findings: false`, and the newest receipt names the head with no findings marker;
- block: either newest artifact cannot be read, the receipt naming the head has findings, the state
  naming the head is not clean, or the two disagree about whether the head was reviewed;
- stale: neither names the head (a review of an older head neither satisfies nor vetoes);
- absent: no listed login left a state or a receipt.

Each listed login is judged on its own state and receipt, never another bot's. With several
listed, any block blocks; otherwise any pass passes, then stale, then absent.

`decide()` combines this with the marker evidence: either valid source satisfies the review
requirement, the newest non-stale source decides, a block wins a timestamp tie, a source without a
timestamp counts as newest when it blocks and as oldest when it passes, and
`--allow-no-machine-review` forgives only the absence of every source.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

Verdict = Literal["pass", "block", "stale", "absent"]

STATE_TOKEN = "<!-- codex-review-state:v1 "
STATE_BODY = re.compile(r"<!-- codex-review-state:v1 (\{.*?\}) -->", re.DOTALL)
RECEIPT_TOKEN = "<!-- codex-review-receipt:v1 -->"
FINDINGS_TURN = re.compile(r"<!-- codex-review-turn:[0-9a-f]+:findings -->")
REVIEWED_COMMIT = re.compile(r"\*\*Reviewed commit:\*\* `([0-9a-f]{7,40})`")
FULL_SHA = re.compile(r"[0-9a-f]{40}")
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\[bot\])?")
OLDEST = datetime.min.replace(tzinfo=UTC)
NEWEST = datetime.max.replace(tzinfo=UTC)


class BotConfigError(ValueError):
    pass


def parse_logins(raw: str | None) -> frozenset[str]:
    """Comma- or space-separated GitHub logins, lowercased; an invalid token is an error."""
    logins: set[str] = set()
    for token in re.split(r"[,\s]+", raw or ""):
        if not token:
            continue
        if LOGIN.fullmatch(token) is None:
            raise BotConfigError(f"bot_review_authors: invalid GitHub login {token!r}")
        logins.add(token.lower())
    return frozenset(logins)


def parse_time(value: object) -> datetime | None:
    """An ISO-8601 timestamp with an offset, as GitHub prints it, else None."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


@dataclass(frozen=True)
class Artifact:
    kind: Literal["state", "receipt"]
    ident: object
    at: datetime | None
    sha: str | None
    clean: bool
    readable: bool

    def facts(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "id": self.ident,
            "at": self.at.isoformat() if self.at else None,
            "sha": self.sha,
            "clean": self.clean,
            "readable": self.readable,
        }


@dataclass(frozen=True)
class BotReview:
    verdict: Verdict
    reason: str
    at: datetime | None
    state: Artifact | None
    receipt: Artifact | None
    login: str | None = None

    def facts(self, logins: frozenset[str]) -> dict[str, object]:
        return {
            "authors": sorted(logins),
            "login": self.login,
            "verdict": self.verdict,
            "reason": self.reason,
            "at": self.at.isoformat() if self.at else None,
            "state": self.state.facts() if self.state else None,
            "receipt": self.receipt.facts() if self.receipt else None,
        }


def _login(item: dict) -> str | None:
    user = item.get("user")
    login = user.get("login") if isinstance(user, dict) else None
    return login.strip().lower() if isinstance(login, str) and login.strip() else None


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    found: dict[str, object] = {}
    for key, value in pairs:
        if key in found:
            raise ValueError(f"duplicate JSON key: {key}")
        found[key] = value
    return found


def _state(comment: dict, body: str) -> Artifact:
    at = parse_time(comment.get("updated_at") or comment.get("created_at"))
    match = STATE_BODY.search(body)
    review: object = None
    if match is not None:
        try:
            payload = json.loads(match.group(1), object_pairs_hook=_unique)
        except ValueError:
            payload = None
        review = payload.get("code_review") if isinstance(payload, dict) else None
    if not isinstance(review, dict):
        return Artifact("state", comment.get("id"), at, None, False, False)
    sha = review.get("commit_sha")
    status = review.get("status")
    unresolved = review.get("has_unresolved_findings")
    readable = (
        isinstance(sha, str)
        and FULL_SHA.fullmatch(sha) is not None
        and isinstance(status, str)
        and isinstance(unresolved, bool)
        and at is not None
    )
    clean = readable and status == "completed" and unresolved is False
    return Artifact(
        "state", comment.get("id"), at, sha if readable else None, clean, readable
    )


def _receipt(item: dict, body: str, at_key: str, commit_id: object) -> Artifact:
    at = parse_time(item.get(at_key))
    printed = REVIEWED_COMMIT.search(body)
    sha = printed.group(1) if printed is not None else None
    if isinstance(commit_id, str):  # a pull-request review names its commit in full
        agrees = FULL_SHA.fullmatch(commit_id) is not None and (
            sha is None or commit_id.startswith(sha)
        )
        sha = commit_id if agrees else None
    clean = FINDINGS_TURN.search(body) is None
    return Artifact(
        "receipt", item.get("id"), at, sha, clean, sha is not None and at is not None
    )


def collect(
    comments: list[dict], reviews: list[dict], logins: frozenset[str]
) -> tuple[list[Artifact], list[Artifact]]:
    """The state and receipt artifacts the listed logins left, in any order."""
    states: list[Artifact] = []
    receipts: list[Artifact] = []
    for comment in comments:
        body = comment.get("body")
        if _login(comment) not in logins or not isinstance(body, str):
            continue
        if STATE_TOKEN in body:
            states.append(_state(comment, body))
        elif RECEIPT_TOKEN in body:
            receipts.append(_receipt(comment, body, "created_at", None))
    for review in reviews:
        body = review.get("body")
        if (
            _login(review) not in logins
            or not isinstance(body, str)
            or RECEIPT_TOKEN not in body
        ):
            continue
        receipts.append(_receipt(review, body, "submitted_at", review.get("commit_id")))
    return states, receipts


def _newest(items: list[Artifact]) -> Artifact | None:
    """A missing timestamp sorts newest; at a tie an unreadable or non-clean artifact is newest."""
    return max(
        items,
        key=lambda item: (
            item.at is None,
            item.at or OLDEST,
            not (item.clean and item.readable),
        ),
        default=None,
    )


# The order in which several bots' verdicts combine: the first kind present decides.
COMBINE_ORDER: tuple[Verdict, ...] = ("block", "pass", "stale", "absent")


def evaluate(
    comments: list[dict], reviews: list[dict], head: str, logins: frozenset[str]
) -> BotReview:
    """The verdict on `head` (a full SHA): each listed login judged on its own artifacts."""
    verdicts = [
        _evaluate_one(comments, reviews, head, frozenset({login}))
        for login in sorted(logins)
    ]
    for kind in COMBINE_ORDER:
        matching = [item for item in verdicts if item.verdict == kind]
        if matching:
            # Among blocks the newest dates the block; among passes the earliest dates the pass.
            if kind == "pass":
                return min(matching, key=lambda item: item.at or OLDEST)
            return max(matching, key=lambda item: (item.at is None, item.at or OLDEST))
    return BotReview("absent", "none", None, None, None)


def _evaluate_one(
    comments: list[dict], reviews: list[dict], head: str, login: frozenset[str]
) -> BotReview:
    """One bot's verdict from its own newest state and newest receipt."""
    states, receipts = collect(comments, reviews, login)
    state, receipt = _newest(states), _newest(receipts)
    present = [item for item in (state, receipt) if item is not None]
    if not present:
        return BotReview("absent", "none", None, None, None)
    times = [item.at for item in present]

    def verdict(kind: Verdict, reason: str) -> BotReview:
        # A pass dates from its earliest artifact and a block from its latest, so a tie with the
        # marker always favours blocking; a missing time is ranked by decide().
        known = [moment for moment in times if moment is not None]
        at = (
            None
            if len(known) != len(times)
            else (min(known) if kind == "pass" else max(known))
        )
        return BotReview(kind, reason, at, state, receipt, ",".join(sorted(login)))

    if not isinstance(head, str) or FULL_SHA.fullmatch(head) is None:
        return verdict("block", "head unknown")
    if any(not item.readable for item in present):
        return verdict("block", "unreadable")
    state_at_head = state is not None and state.sha == head
    receipt_at_head = receipt is not None and head.startswith(receipt.sha or "-")
    if state_at_head and state is not None and not state.clean:
        return verdict("block", "state not clean")
    if receipt_at_head and receipt is not None and not receipt.clean:
        return verdict("block", "findings")
    if not state_at_head and not receipt_at_head:
        return verdict("stale", "stale")
    if state_at_head and receipt_at_head:
        return verdict("pass", "ok")
    return verdict("block", "state and receipt disagree")


def _marker_verdict(marker: dict) -> Verdict:
    if not marker.get("found"):
        return "absent"
    if marker.get("pass"):
        return "pass"
    if marker.get("reason") == "sha":
        return "stale"
    return "block"


def _rank(verdict: Verdict, at: datetime | None) -> tuple[datetime, bool]:
    if at is None:
        at = NEWEST if verdict == "block" else OLDEST
    return at, verdict == "block"


def decide(
    marker: dict, bot: BotReview, allow_no_machine_review: bool
) -> dict[str, object]:
    """One review verdict from the marker facts and the bot verdict (see the module docstring).

    A marker comment can be edited, so a passing marker dates from its creation and a blocking
    one from its last edit.
    """
    marker_verdict = _marker_verdict(marker)
    marker_time = (
        marker.get("updated_at")
        if marker_verdict == "block"
        else marker.get("created_at")
    )
    sources = [
        ("marker", marker_verdict, parse_time(marker_time or marker.get("created_at"))),
        ("bot", bot.verdict, bot.at),
    ]
    live = [source for source in sources if source[1] in ("pass", "block")]
    if live:
        name, verdict, _ = max(live, key=lambda source: _rank(source[1], source[2]))
        passed = verdict == "pass"
        return {"pass": passed, "source": name, "reason": "ok" if passed else "review"}
    if all(source[1] == "absent" for source in sources):
        allowed = bool(allow_no_machine_review)
        return {
            "pass": allowed,
            "source": None,
            "reason": "none" if allowed else "marker unknown",
        }
    return {"pass": False, "source": None, "reason": "review"}
