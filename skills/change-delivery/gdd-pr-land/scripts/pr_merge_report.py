"""Human-readable formatter and offline self-test suite for pr-merge-check.py."""

from __future__ import annotations

import json
from types import SimpleNamespace

from machine_review import DEFAULT_MARKER, make_evidence


def pr_state_line(facts: dict) -> str:
    state = facts.get("state") or "?"
    if state != "OPEN":
        return f"state: {state} (not open)"
    if facts.get("draft"):
        return "state: OPEN draft: yes"
    return "state: OPEN"


def head_line(head: dict) -> str:
    remote = str(head.get("remote") or "")[:7]
    mode = head.get("mode")
    if mode == "verified":
        return "head: {} verified {} {}".format(
            remote,
            str(head.get("verified") or "")[:7],
            "match" if head.get("match") else "MISMATCH",
        )
    if mode == "local":
        return "head: {} local {} {}".format(
            remote,
            str(head.get("local") or "")[:7],
            "match" if head.get("match") else "MISMATCH",
        )
    return "head: {} local: branch {} not checked out".format(
        remote, head.get("ref") or "?"
    )


def print_human(facts: dict, reasons: list[str]) -> None:
    if facts.get("pr_state"):
        print(pr_state_line(facts["pr_state"]))
    head = facts.get("head")
    if head:
        print(head_line(head))
    base_state = facts.get("base_state")
    if base_state:
        print(
            "base: {} mergeable={} state={} ancestor={}".format(
                base_state.get("ref") or "-",
                base_state.get("mergeable") or "-",
                base_state.get("merge_state") or "-",
                "yes"
                if base_state.get("ancestor") is True
                else ("no" if base_state.get("ancestor") is False else "-"),
            )
        )
    checks = facts.get("checks")
    if checks:
        print(
            "checks: {} total, {} ok, {} pending, {} failing{}".format(
                checks["total"],
                checks["ok"],
                checks["pending"],
                checks["failing"],
                " (no checks)" if checks["total"] == 0 else "",
            )
        )
    elif facts.get("checks_source") == "github":
        print(f"checks: enforced by GitHub on {facts['base']}")
    for check in facts.get("non_passing_checks", ()):
        print(f"  {check['name'] or '(unnamed)'}: {check['state'] or 'UNKNOWN'} - {check['link'] or '(no link)'}")
    review = facts.get("review")
    if review:
        marker = facts.get("marker") or DEFAULT_MARKER
        if review["found"]:
            findings = review["has_any_findings"]
            blocking = review.get("has_blocking_findings")
            findings_text = "-" if findings is None else json.dumps(findings)
            blocking_text = "-" if blocking is None else json.dumps(blocking)
            print(
                "review: marker={} status={} findings={} blocking={} sha={} head_match={} comment={} "
                "model={} provider={} report_hash={} reason={}".format(
                    marker,
                    review["status"],
                    findings_text,
                    blocking_text,
                    str(review["commit_sha"])[:7] if review["commit_sha"] else "-",
                    "yes" if review["head_match"] else "no",
                    review["comment_id"] if review["comment_id"] is not None else "-",
                    review.get("model") or "-",
                    review.get("provider") or "-",
                    "match" if review.get("hash_match") else "INVALID",
                    review["reason"],
                )
            )
        elif review.get("allowed"):
            print(
                "review: marker: none (no {!r} comment; accepted by "
                "--allow-no-machine-review)".format(marker)
            )
        else:
            print("review: marker: UNKNOWN (no {!r} comment; blocked)".format(marker))
    bot = facts.get("bot_review")
    if bot:
        state, receipt = bot.get("state") or {}, bot.get("receipt") or {}
        print(
            "bot-review: {} ({}) state_sha={} receipt_sha={} authors={}".format(
                bot["verdict"],
                bot["reason"],
                str(state.get("sha") or "-")[:10],
                str(receipt.get("sha") or "-")[:10],
                ",".join(bot["authors"]),
            )
        )
        decision = facts.get("review_decision") or {}
        print(f"review-decision: {'pass' if decision.get('pass') else 'block'} "
              f"source={decision.get('source') or '-'}")
    threads = facts.get("threads")
    if threads:
        print(f"threads: {threads['unresolved']} unresolved of {threads['total']}")
    gates = facts["gates"]
    note = f" note={gates['note']}" if gates.get("note") else ""
    if gates.get("status") == "UNKNOWN":
        print(
            "gates: UNKNOWN (rc={}) at {}{}".format(
                gates["rc"] if gates["rc"] is not None else "-", gates["ts"], note
            )
        )
    else:
        print(
            "gates: rc={} at {}{}".format(
                gates["rc"] if gates["rc"] is not None else "-", gates["ts"], note
            )
        )
    verdict = (
        facts.get("verdict", "MERGE-OK")
        if not reasons
        else "BLOCKED: " + ", ".join(reasons)
    )
    print(f"verdict: {verdict}")


def run_selftest(gate: SimpleNamespace) -> int:
    """Run the offline cases against `gate`, pr-merge-check's evaluate_* and resolve_head functions."""
    head = "abc1234" + "0" * 33
    other = "5a6d4ea" + "0" * 33
    ref = "feat/x"
    marker_ok = make_evidence(
        b"No findings.\n", head, "fixture-model", "fixture-provider", False, False
    )
    marker_findings = make_evidence(
        b"P1: one blocking finding.\n", head, "fixture-model", "fixture-provider", True, True
    )
    marker_advisory = make_evidence(
        b"P2: one non-blocking finding.\n", head, "fixture-model", "fixture-provider", True, False
    )
    marker_old = make_evidence(
        b"No findings.\n", other, "fixture-model", "fixture-provider", False, False
    )
    custom_marker = "alt-review-state:v2"
    marker_cases = [
        (
            "marker-clean-on-head",
            [{"id": 1, "body": DEFAULT_MARKER + "\n" + json.dumps(marker_ok)}],
            DEFAULT_MARKER,
            False,
            True,
            "ok",
        ),
        (
            "marker-stale-sha",
            [{"id": 2, "body": DEFAULT_MARKER + "\n" + json.dumps(marker_old)}],
            DEFAULT_MARKER,
            False,
            False,
            "sha",
        ),
        (
            "marker-with-findings",
            [{"id": 3, "body": DEFAULT_MARKER + "\n" + json.dumps(marker_findings)}],
            DEFAULT_MARKER,
            False,
            False,
            "blocking_findings",
        ),
        (
            "marker-with-p2-only",
            [{"id": 31, "body": DEFAULT_MARKER + "\n" + json.dumps(marker_advisory)}],
            DEFAULT_MARKER,
            False,
            True,
            "ok",
        ),
        (
            "marker-unparsable",
            [{"id": 4, "body": DEFAULT_MARKER + "\n{not json"}],
            DEFAULT_MARKER,
            False,
            False,
            "marker unparsable",
        ),
        (
            "marker-absent-blocked",
            [{"id": 5, "body": "looks good to me"}],
            DEFAULT_MARKER,
            False,
            False,
            "marker unknown",
        ),
        (
            "marker-absent-allowed",
            [{"id": 6, "body": "looks good to me"}],
            DEFAULT_MARKER,
            True,
            True,
            "none",
        ),
        (
            "custom-marker-absent-by-default",
            [{"id": 7, "body": custom_marker + "\n" + json.dumps(marker_ok)}],
            DEFAULT_MARKER,
            False,
            False,
            "marker unknown",
        ),
        (
            "custom-marker-present",
            [{"id": 8, "body": custom_marker + "\n" + json.dumps(marker_ok)}],
            custom_marker,
            False,
            True,
            "ok",
        ),
        (
            "newest-bad-blocks-older-clean-even-with-opt-out",
            [
                {"id": 10, "body": DEFAULT_MARKER + "\n{not json"},
                {"id": 9, "body": DEFAULT_MARKER + "\n" + json.dumps(marker_ok)},
            ],
            DEFAULT_MARKER,
            True,
            False,
            "marker unparsable",
        ),
    ]
    head_cases = [
        (
            "verified-head-match",
            (head, ref, other, "main", head),
            "head: abc1234 verified abc1234 match",
            [],
            True,
        ),
        (
            "verified-head-mismatch",
            (head, ref, other, "main", other),
            "head: abc1234 verified 5a6d4ea MISMATCH",
            ["head mismatch"],
            False,
        ),
        (
            "no-verified-head-no-local-branch",
            (head, ref, other, "main", None),
            "head: abc1234 local: branch feat/x not checked out",
            ["head not verified"],
            False,
        ),
        (
            "local-branch-match",
            (head, ref, head, ref, None),
            "head: abc1234 local abc1234 match",
            [],
            True,
        ),
    ]
    gate_cases = [
        ("gates-unknown-without-rc", (None, None, True), ["gates missing"], "UNKNOWN"),
        (
            "gates-unknown-without-head",
            (0, None, False),
            ["verified head missing"],
            "UNKNOWN",
        ),
        ("gates-pass-on-verified-head", (0, None, True), [], "PASS"),
        ("gates-fail-on-verified-head", (1, None, True), ["gates unverified"], "FAIL"),
    ]
    state_cases = [
        (
            "merged-pr-not-mergeable",
            ("MERGED", False),
            "state: MERGED (not open)",
            ["pr not open"],
        ),
        (
            "closed-pr-not-mergeable",
            ("CLOSED", False),
            "state: CLOSED (not open)",
            ["pr not open"],
        ),
        (
            "draft-pr-not-mergeable",
            ("OPEN", True),
            "state: OPEN draft: yes",
            ["pr is draft"],
        ),
        (
            "open-ready-pr",
            ("OPEN", False),
            "state: OPEN",
            [],
        ),
    ]
    check_cases = [
        ("no-checks-refuses", ([], False), (False, "no checks")),
        (
            "no-checks-allowed-by-flag",
            ([], True),
            (True, "no checks (allowed by flag)"),
        ),
        (
            "checks-pending-blocks",
            ([{"state": "PENDING", "conclusion": None}], False),
            (False, "checks not green"),
        ),
        (
            "checks-failing-blocks",
            ([{"state": "COMPLETED", "conclusion": "FAILURE"}], False),
            (False, "checks not green"),
        ),
        (
            "checks-all-green-passes",
            (
                [
                    {"state": "COMPLETED", "conclusion": "SUCCESS"},
                    {"state": "COMPLETED", "conclusion": "SKIPPED"},
                ],
                False,
            ),
            (True, "ok"),
        ),
    ]
    bucket_cases = [
        ("bucket-pass", "SUCCESS", "pass", ("COMPLETED", "SUCCESS")),
        ("bucket-skipping", "SKIPPED", "skipping", ("COMPLETED", "SKIPPED")),
        ("bucket-neutral", "NEUTRAL", "neutral", ("COMPLETED", "NEUTRAL")),
        ("bucket-fail", "FAILURE", "fail", ("COMPLETED", "FAILURE")),
        ("bucket-cancel", "CANCELLED", "cancel", ("COMPLETED", "CANCELLED")),
        ("bucket-pending", "PENDING", "pending", ("PENDING", "PENDING")),
        ("bucket-unreleased", "MYSTERY", "unreleased-bucket", ("PENDING", None)),
        # The bucket is the authority: a recognized raw state under an unknown bucket is pending.
        (
            "bucket-unknown-with-success-state",
            "SUCCESS",
            "unreleased-bucket",
            ("PENDING", None),
        ),
    ]
    trust_cases = [
        (
            "untrusted-clean-marker-ignored",
            [
                {
                    "id": 21,
                    "user": {"login": "outsider"},
                    "body": DEFAULT_MARKER + "\n" + json.dumps(marker_ok),
                }
            ],
            lambda login: login == "maintainer",
            False,
            False,
            "marker unknown",
            1,
        ),
        (
            "untrusted-malformed-does-not-block-trusted-clean",
            [
                {
                    "id": 23,
                    "user": {"login": "outsider"},
                    "body": DEFAULT_MARKER + "\n{broken",
                },
                {
                    "id": 22,
                    "user": {"login": "maintainer"},
                    "body": DEFAULT_MARKER + "\n" + json.dumps(marker_ok),
                },
            ],
            lambda login: login == "maintainer",
            False,
            True,
            "ok",
            1,
        ),
        (
            "trusted-malformed-still-blocks-older-trusted-clean",
            [
                {
                    "id": 25,
                    "user": {"login": "maintainer"},
                    "body": DEFAULT_MARKER + "\n{broken",
                },
                {
                    "id": 24,
                    "user": {"login": "maintainer"},
                    "body": DEFAULT_MARKER + "\n" + json.dumps(marker_ok),
                },
            ],
            lambda login: login == "maintainer",
            True,
            False,
            "marker unparsable",
            0,
        ),
    ]
    base_cases = [
        ("base-clean-ancestor", ("main", "MERGEABLE", "CLEAN", True, False), []),
        (
            "base-behind-state",
            ("main", "MERGEABLE", "BEHIND", True, False),
            ["base behind"],
        ),
        (
            "base-dirty-state",
            ("main", "MERGEABLE", "DIRTY", True, False),
            ["pr conflicting"],
        ),
        (
            "base-conflicting",
            ("main", "CONFLICTING", "DIRTY", True, False),
            ["pr conflicting"],
        ),
        (
            "base-not-ancestor",
            ("main", "MERGEABLE", "CLEAN", False, False),
            ["base behind"],
        ),
        ("base-behind-allowed", ("main", "MERGEABLE", "BEHIND", False, True), []),
        (
            "base-conflict-never-allowed",
            ("main", "CONFLICTING", "DIRTY", False, True),
            ["pr conflicting"],
        ),
    ]
    total = (
        len(marker_cases)
        + len(trust_cases)
        + len(base_cases)
        + len(head_cases)
        + len(gate_cases)
        + len(state_cases)
        + len(check_cases)
        + len(bucket_cases)
        + 1  # bucket tally
    )
    passed = 0

    for name, comments, marker, allow, expected_pass, expected_reason in marker_cases:
        result = gate.evaluate_review(comments, head, marker, allow)
        actual = (result["pass"], result["reason"])
        expected = (expected_pass, expected_reason)
        mark = "ok" if actual == expected else "FAIL"
        print(
            f"  {mark}  {name}: pass={actual[0]} reason={actual[1]} "
            f"allowed={result['allowed']}"
        )
        passed += 1 if actual == expected else 0

    for (
        name,
        comments,
        checker,
        allow,
        expected_pass,
        expected_reason,
        expected_ignored,
    ) in trust_cases:
        result = gate.evaluate_review(
            comments, head, DEFAULT_MARKER, allow, is_trusted_author=checker
        )
        actual = (result["pass"], result["reason"], len(result["ignored_untrusted"]))
        expected = (expected_pass, expected_reason, expected_ignored)
        mark = "ok" if actual == expected else "FAIL"
        print(
            f"  {mark}  {name}: pass={actual[0]} reason={actual[1]} ignored={actual[2]}"
        )
        passed += 1 if actual == expected else 0

    for name, args, expected_reasons in base_cases:
        _, reasons = gate.evaluate_base(*args)
        mark = "ok" if reasons == expected_reasons else "FAIL"
        print(f"  {mark}  {name}: reasons={reasons}")
        passed += 1 if reasons == expected_reasons else 0

    for name, args, expected_line, expected_reasons, expected_verified in head_cases:
        facts, reasons, verified = gate.resolve_head(*args)
        actual = (head_line(facts), reasons, verified)
        expected = (expected_line, expected_reasons, expected_verified)
        mark = "ok" if actual == expected else "FAIL"
        print(
            f"  {mark}  {name}: {actual[0]!r} reasons={actual[1]} verified={actual[2]}"
        )
        passed += 1 if actual == expected else 0

    for name, args, expected_reasons, expected_status in gate_cases:
        gates, reasons = gate.evaluate_gates(*args, now="ts")
        actual = (reasons, gates["status"])
        expected = (expected_reasons, expected_status)
        mark = "ok" if actual == expected else "FAIL"
        print(f"  {mark}  {name}: status={gates['status']} reasons={reasons}")
        passed += 1 if actual == expected else 0

    for name, args, expected in check_cases:
        result = gate.evaluate_checks(*args)
        actual = (result["pass"], result["reason"])
        mark = "ok" if actual == expected else "FAIL"
        print(
            f"  {mark}  {name}: total={result['total']} pass={actual[0]} reason={actual[1]}"
        )
        passed += 1 if actual == expected else 0

    for name, state, bucket, expected in bucket_cases:
        row = gate.bucket_check({"name": name, "state": state, "bucket": bucket})
        actual = (row["state"], row["conclusion"])
        mark = "ok" if actual == expected else "FAIL"
        print(f"  {mark}  {name}: state={actual[0]} conclusion={actual[1]}")
        passed += 1 if actual == expected else 0

    tally = gate.evaluate_checks(
        [
            gate.bucket_check({"name": name, "state": state, "bucket": bucket})
            for name, state, bucket, _ in bucket_cases
        ]
    )
    actual = (
        tally["total"],
        tally["ok"],
        tally["pending"],
        tally["failing"],
        tally["pass"],
    )
    expected = (8, 3, 3, 2, False)
    mark = "ok" if actual == expected else "FAIL"
    print(f"  {mark}  bucket-tally: total/ok/pending/failing/pass={actual}")
    passed += 1 if actual == expected else 0

    for name, args, expected_line, expected_reasons in state_cases:
        pr_state, reasons = gate.evaluate_pr_state(*args)
        actual = (pr_state_line(pr_state), reasons)
        expected = (expected_line, expected_reasons)
        mark = "ok" if actual == expected else "FAIL"
        print(f"  {mark}  {name}: {actual[0]!r} reasons={actual[1]}")
        passed += 1 if actual == expected else 0

    print(f"selftest: {passed}/{total} ok")
    return 0 if passed == total else 1
