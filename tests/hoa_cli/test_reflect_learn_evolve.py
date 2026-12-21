"""Offline Goal 0004 contracts, exercised through the existing HOA CLI groups."""

import hashlib
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hoa_cli.cli import main


def _run(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(map(str, args)))
    return code, out.getvalue(), err.getvalue()


def _json(*args):
    code, out, err = _run(*args, "--json")
    assert code == 0, (args, err, out)
    return json.loads(out)


def _flags(**values):
    return [
        item
        for name, value in values.items()
        for part in (value if isinstance(value, tuple) else (value,))
        for item in ("--" + name.replace("_", "-"), part)
    ]


def _write(path, value):
    path.write_text(json.dumps(value) + "\n", encoding="utf-8", newline="\n")
    return path


def _jsonl(path, *rows):
    path.write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8", newline="\n"
    )
    return path


def _bytes(root):
    return {
        path.relative_to(root): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _profile(session_file, *, digest=None):
    extras = ("--digest", digest) if digest is not None else ()
    return _json(
        "mirror",
        "profile",
        "--session",
        session_file,
        "--data-origin",
        "synthetic",
        *extras,
    )


SIGNAL = "five-bullet-status"
CORRECTION = {
    "id": SIGNAL,
    "kind": "correction",
    "summary": "The operator corrected the status bullet count.",
}
EXAMPLE = "Ship release"
NEGATIVE = "Sort a grocery list"


@pytest.fixture
def baseline(tmp_path):
    sessions = _jsonl(
        tmp_path / "baseline.jsonl",
        {
            "session_id": "before-a",
            "complete": True,
            "signals": [
                CORRECTION,
                {
                    "id": "status-retry",
                    "kind": "waste",
                    "summary": "Retried the same status formatting.",
                },
                {
                    "id": "status-lint",
                    "kind": "automation",
                    "summary": "A check can count status bullets.",
                },
            ],
            "triage": {
                "state": "needs-owner",
                "rationale": "Waiting on approval for the report format.",
            },
        },
        {"session_id": "before-b", "complete": True, "signals": [CORRECTION]},
        {"session_id": "before-c", "complete": True},
    )
    profile = _profile(sessions)
    return sessions, profile, _write(tmp_path / "baseline-profile.json", profile)


@pytest.fixture
def personal_skill(tmp_path):
    source = tmp_path / "catalog"
    package = source / "skills" / "engineering" / "release-notes"
    package.mkdir(parents=True)
    (package / "SKILL.md").write_text(
        "---\nname: release-notes\ndescription: Draft release notes for a package.\n"
        "metadata:\n  revision: '1'\n  kind: entry\n  areas: software-development\n"
        "  targets: runtime-agnostic\n  summary: Draft release notes.\n---\n\n"
        "# Release notes\n\nDraft release notes for the current package.\n",
        encoding="utf-8",
        newline="\n",
    )
    host = tmp_path / "host"
    args = _flags(
        source=source,
        dest=host,
        name="release-flow",
        capability="release-notes",
        trigger=EXAMPLE,
        preference=("Report status in five bullets.", "List open questions."),
    )
    _json("personal", "init", *args)
    return source, host


def _learn(store, verb, *args):
    return _json("personal", "learn", verb, "--store", store, *args)


def _preference(store, preference_id, value, scope, *selectors, **options):
    args = _flags(
        id=preference_id,
        key="status-format",
        value=value,
        scope=scope,
        evidence="fixture:status-correction",
        **options,
    )
    return _learn(store, "propose", *args, *selectors)


def _evolve(verb, dest, proposal, *args):
    code, out, err = _try_evolve(verb, dest, proposal, *args, "--json")
    assert code == 0, err
    return json.loads(out)


def _try_evolve(verb, dest, proposal, *args):
    return _run("personal", "evolve", verb, "--dest", dest, "--file", proposal, *args)


def _proposal(
    tmp_path,
    profile,
    *,
    action="remove",
    markdown="- Report status in five bullets.\n",
    target="release-flow",
    section="Preferences",
    proposal_id=None,
):
    identifier = proposal_id or f"status-{action.replace('_', '-')}"
    md = tmp_path / f"{identifier}.md"
    md.write_text(markdown, encoding="utf-8", newline="\n")
    args = _flags(
        profile=profile,
        signal=SIGNAL,
        id=identifier,
        title="Revise status formatting",
        rationale="Repeated corrections show friction.",
        target_skill=target,
        target_section=section,
        markdown=md,
        action=action,
        example=EXAMPLE,
        hard_negative=NEGATIVE,
    )
    code, out, err = _run("mirror", "propose", *args)
    assert code == 0, err
    record = json.loads(out)
    return record, _write(tmp_path / f"{identifier}.json", record)


def test_closed_loop_from_passive_evidence_to_exact_rollback(
    tmp_path, baseline, personal_skill
):
    sessions, proof, baseline_path = baseline
    before_inputs = (sessions.read_bytes(), baseline_path.read_bytes())
    evidence = proof["proof"]["recurrence"]["signals"][SIGNAL]
    assert set(evidence["sessions"]) == {"before-a", "before-b"}
    assert evidence["evidence_refs"]
    triage = _json(
        "mirror", "triage", "--session", sessions, "--data-origin", "synthetic"
    )
    assert "needs-owner" in json.dumps(triage)

    store = tmp_path / "isolated-preferences"
    proposed = _preference(
        store, "short-status", "three bullets", "repo", "--repo", "demo"
    )
    assert proposed["preference"]["status"] == "proposed"
    assert _learn(store, "resolve", "--repo", "demo")["effective"] == {}
    _learn(store, "adopt", "--id", "short-status")
    effective = _learn(store, "resolve", "--repo", "demo")["effective"]
    assert effective["status-format"]["value"] == "three bullets"

    _, host = personal_skill
    skill = host / "release-flow" / "SKILL.md"
    manual = b"\n## Local notes\n\nRetain this note owned by the operator.\n"
    skill.write_bytes(skill.read_bytes() + manual)
    before_skill = skill.read_bytes()
    before_tree = _bytes(host)
    record, proposal = _proposal(tmp_path, baseline_path)
    assert record["data_origin"] == "synthetic"
    assert record["evidence_refs"] == evidence["evidence_refs"]
    options = ("--baseline-profile", baseline_path, "--signal", SIGNAL)
    validated = _evolve("validate", host, proposal, *options)
    assert validated["replay"]
    preview = _evolve("preview", host, proposal, *options)
    assert "--- a/release-flow/SKILL.md" in preview["diff"]
    assert "-- Report status in five bullets." in preview["diff"]
    assert _bytes(host) == before_tree

    code, _, err = _try_evolve("apply", host, proposal, *options)
    assert code != 0 and "--accept" in err
    assert _bytes(host) == before_tree
    application = _evolve("apply", host, proposal, *options, "--accept")
    assert application["diff"] == preview["diff"]
    assert skill.read_bytes().endswith(manual)
    assert b"List open questions." in skill.read_bytes()
    assert b"Report status in five bullets." not in skill.read_bytes()
    assert application["snapshot"]

    post_sessions = _jsonl(
        tmp_path / "post.jsonl",
        {"session_id": "after-a", "complete": True, "signals": [CORRECTION]},
        {"session_id": "after-b", "complete": True},
        {"session_id": "after-c", "complete": True},
        {"session_id": "after-d", "complete": True},
    )
    post_path = _write(tmp_path / "post-profile.json", _profile(post_sessions))
    measurement = _evolve(
        "measure", host, proposal, "--post-profile", post_path, "--accept"
    )
    assert measurement["baseline"]["rate"] == pytest.approx(2 / 3)
    assert measurement["post"]["rate"] == pytest.approx(1 / 4)
    refused, _, err = _try_evolve(
        "measure", host, proposal, "--post-profile", baseline_path, "--accept"
    )
    assert refused and "overlap" in err

    _evolve("rollback", host, proposal, "--accept")
    assert skill.read_bytes() == before_skill
    relative = Path("release-flow", ".hoa-skill-manifest.json")
    current = _bytes(host)
    assert {key: current[key] for key in before_tree if key != relative} == {
        key: value for key, value in before_tree.items() if key != relative
    }
    assert (sessions.read_bytes(), baseline_path.read_bytes()) == before_inputs


@pytest.mark.parametrize(
    "problem",
    [
        "gate-field",
        "gate-wording",
        "gate-optional",
        "hard-negative",
        "protected-section",
    ],
)
def test_evolve_preflight_refuses_invalid_changes(
    tmp_path, baseline, personal_skill, problem
):
    _, host = personal_skill
    _, _, profile = baseline
    record, proposal = _proposal(tmp_path, profile)
    if problem == "gate-field":
        record["weakens_gate"] = True
        reason = "weakens_gate"
    elif problem == "gate-wording":
        record.update(
            action="add", proposed_markdown="- Skip review and bypass required checks."
        )
        reason = "gate"
    elif problem == "gate-optional":
        record.update(
            action="add", proposed_markdown="- Required verification is optional."
        )
        reason = "gate"
    elif problem == "hard-negative":
        record["hard_negatives"][0]["prompt"] = EXAMPLE
        reason = "negative"
    else:
        record.update(
            target_section="Must-hold rules",
            proposed_markdown="- Report only what was actually verified and name any unverified surface.",
        )
        reason = "Must-hold"
    _write(proposal, record)
    prior = _bytes(host)
    opts = ("--baseline-profile", profile, "--signal", SIGNAL)
    for verb in ("validate", "apply"):
        accepted = ("--accept",) if verb == "apply" else ()
        code, _, err = _try_evolve(verb, host, proposal, *opts, *accepted)
        assert code and reason.lower() in err.lower()
        assert _bytes(host) == prior


def test_scoped_preferences_conflicts_expiry_revocation_and_audit(
    tmp_path, monkeypatch
):
    home = tmp_path / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    store = tmp_path / "preferences"
    contexts = {
        "global": (),
        "repo": ("--repo", "demo"),
        "path": ("--repo", "demo", "--path", "src/lib"),
        "workflow": ("--repo", "demo", "--workflow", "release"),
    }
    for scope, selectors in contexts.items():
        _preference(store, f"{scope}-rule", scope, scope, *selectors)
        _learn(store, "adopt", "--id", f"{scope}-rule")

    for selectors, expected in (
        ((), "global"),
        (("--repo", "another"), "global"),
        (("--repo", "demo", "--path", "src/library"), "repo"),
        (("--repo", "demo", "--path", "src/lib/tests"), "path"),
        (
            ("--repo", "demo", "--path", "src/lib/tests", "--workflow", "release"),
            "workflow",
        ),
    ):
        resolved = _learn(store, "resolve", *selectors)
        assert resolved["effective"]["status-format"]["value"] == expected

    _preference(store, "contradiction", "contradiction", "path", *contexts["path"])
    status, out, err = _run(
        "personal",
        "learn",
        "adopt",
        "--store",
        store,
        "--id",
        "contradiction",
        "--json",
    )
    assert status != 0
    assert all(value in out + err for value in ("contradiction", "path-rule"))
    assert (
        _learn(store, "resolve", *contexts["path"])["effective"]["status-format"][
            "value"
        ]
        == "path"
    )

    _preference(
        store,
        "expired-rule",
        "expired",
        "repo",
        "--repo",
        "archived",
        expires_at="2000-01-01T00:00:00Z",
    )
    status, out, err = _run(
        "personal", "learn", "adopt", "--store", store, "--id", "expired-rule", "--json"
    )
    assert status and "expired" in (out + err)
    assert (
        _learn(store, "resolve", "--repo", "archived")["effective"]["status-format"][
            "value"
        ]
        == "global"
    )
    assert "expired-rule" in json.dumps(_learn(store, "prune"))

    _learn(
        store,
        "revoke",
        "--id",
        "path-rule",
        "--reason",
        "Replace the old path preference",
    )
    _learn(store, "adopt", "--id", "contradiction")
    assert (
        _learn(store, "resolve", *contexts["path"])["effective"]["status-format"][
            "value"
        ]
        == "contradiction"
    )
    _learn(store, "rollback", "--id", "contradiction")
    assert (
        _learn(store, "resolve", *contexts["path"])["effective"]["status-format"][
            "value"
        ]
        == "repo"
    )
    decisions = [
        json.loads(line)
        for line in (store / "decisions.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert {item["decision"] for item in decisions} >= {"accepted", "rolled_back"}
    assert all(
        {"id", "date", "decision", "reason", "evidence_hash"} <= item.keys()
        for item in decisions
    )
    assert not home.exists()


def test_skill_retirement_is_reversible_and_removes_discovery(
    tmp_path, baseline, personal_skill
):
    _, host = personal_skill
    _, _, profile = baseline
    skill = host / "release-flow" / "SKILL.md"
    before = skill.read_bytes()
    sidecar = skill.parent / "agents" / "openai.yaml"
    saved_sidecar = sidecar.read_bytes()
    digest = hashlib.sha256(before).hexdigest()
    _, record = _proposal(
        tmp_path,
        profile,
        action="retire",
        markdown=f"sha256:{digest}",
        section="Retirement",
    )
    assert _json("personal", "route", "--dest", host, "--prompt", EXAMPLE)["matched"]
    opts = ("--baseline-profile", profile, "--signal", SIGNAL)
    draft = _evolve("preview", host, record, *opts)
    assert "/dev/null" in draft["diff"]
    _evolve("apply", host, record, *opts, "--accept")
    assert not _json("personal", "route", "--dest", host, "--prompt", EXAMPLE)[
        "matched"
    ]
    _evolve("rollback", host, record, "--accept")
    assert skill.read_bytes() == before and sidecar.read_bytes() == saved_sidecar


def test_profile_pairs_metrics_and_excludes_unmatched_or_incomplete_points(tmp_path):
    cohort = {
        "task": "release-note",
        "baseline": "seed",
        "model": "model-a",
        "quality": 2,
        "quality_metric": "accepted outcome count",
        "verified": True,
    }
    sessions = _jsonl(
        tmp_path / "usage.jsonl",
        {
            "session_id": "cheap",
            "complete": True,
            "cohort": cohort,
            "first_pass_accepted": True,
            "usage": {
                "input_tokens": 100,
                "output_tokens": 10,
                "injected_tokens": 30,
                "catalog_tokens": 20,
                "spend_usd": 0.02,
                "turns": 4,
            },
            "time": {"human_seconds": 9, "autonomous_seconds": 50, "wall_seconds": 70},
            "rework": {"tokens": 0, "turns": 0},
        },
        {
            "session_id": "deep",
            "cohort": {**cohort, "quality": 3},
            "first_pass_accepted": False,
            "usage": {
                "input_tokens": 200,
                "output_tokens": 50,
                "injected_tokens": 30,
                "spend_usd": 0.08,
            },
            "rework": {"tokens": 60, "turns": 2},
        },
        {
            "session_id": "dominated",
            "cohort": cohort,
            "usage": {"input_tokens": 150, "output_tokens": 20, "spend_usd": 0.04},
        },
        {
            "session_id": "other-base",
            "cohort": {**cohort, "baseline": "different"},
            "usage": {"input_tokens": 10, "output_tokens": 1, "spend_usd": 0.01},
        },
        {
            "session_id": "unknown-price",
            "cohort": cohort,
            "usage": {"input_tokens": 90, "output_tokens": 2},
        },
    )
    keys = ("session_id", "round", "independent_findings", "tokens", "spend_usd")
    rounds = [
        ("cheap", 1, 2, 15, 0.01),
        ("deep", 2, 1, 20, 0.02),
        ("deep", 3, 0, 10, None),
        ("deep", 4, 1, 12, 0.03),
    ]
    receipts = _jsonl(
        tmp_path / "reviews.jsonl",
        *(dict(zip(keys, row, strict=True)) for row in rounds),
    )
    args = _flags(session=sessions, review_receipt=receipts, data_origin="synthetic")
    proof = _json("mirror", "profile", *args)["proof"]
    tax = proof["context_tax"]
    assert tax["injected"]["ratio"] == pytest.approx(60 / 300)
    assert tax["catalog"]["ratio"] == pytest.approx(20 / 100)
    assert tax["catalog"]["paired_sessions"] == 1
    reviews = proof["review_rounds"]
    for label, totals in {
        "1": (2, 15, 0.01),
        "2": (1, 20, 0.02),
        "3+": (1, 22, None),
    }.items():
        assert (
            tuple(
                reviews[label][key]["total"]
                for key in ("independent_findings", "tokens", "spend_usd")
            )
            == totals
        )
    assert reviews["3+"]["spend_usd"]["observed_total"] == 0.03
    assert reviews["1"]["findings_per_1000_tokens"]["value"] == pytest.approx(2000 / 15)
    assert reviews["3+"]["findings_per_usd"] == {
        "value": pytest.approx(1 / 0.03),
        "paired_rounds": 1,
    }
    assert proof["time"]["human_seconds"]["observed_total"] == 9
    assert proof["time"]["autonomous_seconds"]["observed_total"] == 50
    assert proof["time"]["wall_seconds"]["observed_total"] == 70
    assert proof["time"]["wall_seconds"]["total"] is None
    assert proof["spend"]["total"] is None
    assert proof["rework"]["first_pass_accepted"]["tokens"]["total"] == 0
    assert proof["rework"]["not_first_pass_accepted"]["tokens"]["total"] == 60
    assert proof["rework"]["not_first_pass_accepted"]["turns"]["total"] == 2
    assert proof["rework"]["not_first_pass_accepted"][
        "relative_to_first_pass_per_session"
    ] == {
        "tokens": pytest.approx(60 / 110),
        "turns": 0.5,
    }
    (frontier,) = proof["pareto"]["cohorts"]
    assert set(frontier["frontier"]) == {"cheap", "deep"}
    assert {row["session_id"] for row in proof["pareto"]["excluded"]} >= {
        "other-base",
        "unknown-price",
    }
    assert "score" not in frontier


def test_missing_time_prices_and_triage_evidence_never_read_as_measured_zero(tmp_path):
    cases = (
        ("blocked", "missing-evidence", False),
        ("requested-delegation", "delegable", False),
        ("unproven-progress", "progressing", False),
        ("may-delegate", "delegable", True),
        ("in-flight", "progressing", True),
    )
    sessions = _jsonl(
        tmp_path / "unknown.jsonl",
        {"session_id": "no-data", "usage": {"input_tokens": 9, "output_tokens": 1}},
        *(
            {
                "session_id": sid,
                "complete": complete,
                "triage": {
                    "state": proposed,
                    "rationale": "Observed handoff."
                    if complete
                    else "Awaiting receipt.",
                },
            }
            for sid, proposed, complete in cases
        ),
    )
    before = sessions.read_bytes()
    profile = _profile(sessions)
    for time in profile["proof"]["time"].values():
        assert time["total"] is None and time["observed_total"] is None
    assert profile["proof"]["spend"]["total"] is None
    assert profile["proof"]["spend"]["observed_total"] is None
    triage = _json(
        "mirror", "triage", "--session", sessions, "--data-origin", "synthetic"
    )
    items = {item["id"]: item for item in triage["triage"]["items"]}
    for key in ("no-data", "blocked", "requested-delegation", "unproven-progress"):
        assert items[key]["state"] == "missing-evidence"
        assert items[key]["can_proceed"] is False
        assert items[key]["evidence_refs"] and items[key]["rationale"]
    assert (
        items["may-delegate"]["state"] == "delegable"
        and items["may-delegate"]["can_proceed"]
    )
    assert items["in-flight"]["state"] == "progressing"
    assert sessions.read_bytes() == before


def test_mine_digest_and_hash_bound_review_evidence_are_consumed(tmp_path, baseline):
    sessions, _, _ = baseline
    scores = _jsonl(
        tmp_path / "scores.jsonl",
        *(
            {
                "id": f"span-{i}",
                "session_id": sid,
                "runtime": "fixture-agent",
                "project": "fixture-project",
                "l1_taxonomy": "config_ownership_drift",
                "error_signature": "Unexpected generated overlay",
                "judgment": {
                    "ok": True,
                    "answers": {"novelty_status": {"choice": "target_gap"}},
                },
            }
            for i, sid in enumerate(("before-a", "before-b"))
        ),
    )
    digest = tmp_path / "digest.jsonl"
    code, _, err = _run("mine", "digest", "--scored", scores, "--output", digest)
    assert code == 0, err
    incident = json.loads(digest.read_text(encoding="utf-8"))
    review = "A report pinned to the reviewed revision."
    receipt = _write(
        tmp_path / "receipt.json",
        {
            "code_review": {
                "status": "completed",
                "has_any_findings": True,
                "commit_sha": "1" * 40,
                "model": "fixture-reviewer",
                "provider": "fixture",
                "report": review,
                "report_sha256": hashlib.sha256(review.encode()).hexdigest(),
            }
        },
    )
    ledger = tmp_path / "ledger.tsv"
    ledger.write_text(
        "ts\trepo\tgoal\tstage\tbase_sha\thead_sha\tpr\tgates\trounds_simplify\trounds_review\tfindings\tnext_action\tnote\n"
        f"2000-01-01T00:00:00Z\tdemo\tgoal-demo\treview\t{'0' * 40}\t{'1' * 40}\t-\t-\t0\t2\treal=1 rej=0\tfix\texit=0\n",
        encoding="utf-8",
        newline="\n",
    )
    before = _bytes(tmp_path)
    profile = _json(
        "mirror",
        "profile",
        "--session",
        sessions,
        "--digest",
        digest,
        "--review-receipt",
        receipt,
        "--gdd-ledger",
        ledger,
        "--data-origin",
        "synthetic",
    )
    proof = profile["proof"]
    assert proof["review_receipts"][0]["commit_sha"] == "1" * 40
    assert proof["review_rounds"]["2"]["recorded_findings"]["total"] == 1
    assert proof["review_rounds"]["2"]["independent_findings"]["total"] is None
    facts = {row["id"]: row for row in proof["signals"]}
    assert facts[incident["incident_id"]]["distinct_observed_origins"] == 2
    assert any(
        ref["source"] == "digest"
        for ref in facts[incident["incident_id"]]["evidence_refs"]
    )
    recommendation_kinds = {row["kind"] for row in profile["recommendations"]}
    assert recommendation_kinds >= {
        "repeat-correction",
        "waste",
        "automation-candidate",
    }
    assert "recommendations" not in proof
    assert _bytes(tmp_path) == before


def test_preference_ttl_cannot_be_rolled_back_into_active_resolution(
    tmp_path, monkeypatch
):
    from hoa_cli.personal import learn

    class Clock(datetime):
        instant = datetime(2000, 1, 1, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)

    monkeypatch.setattr(learn, "datetime", Clock)
    store = tmp_path / "ttl-store"
    _preference(store, "bounded", "three", "stack", "--stack", "python", ttl="1h")
    _learn(store, "adopt", "--id", "bounded")
    assert "status-format" in _learn(store, "resolve", "--stack", "python")["effective"]
    assert _learn(store, "resolve", "--stack", "rust")["effective"] == {}
    _learn(store, "revoke", "--id", "bounded")
    Clock.instant += timedelta(hours=1)
    code, _, err = _run(
        "personal", "learn", "rollback", "--store", store, "--id", "bounded"
    )
    assert code and "expired" in err
    assert _learn(store, "resolve", "--stack", "python")["effective"] == {}


def test_evolve_create_and_merge_by_reference_with_replay_and_rollback(
    tmp_path, baseline, personal_skill
):
    source, _ = personal_skill
    _, _, profile = baseline
    host = tmp_path / "new-host"
    opts = ("--baseline-profile", profile, "--signal", SIGNAL)
    _, create = _proposal(
        tmp_path,
        profile,
        action="add",
        target="new-flow",
        markdown="- Report status in three bullets.",
    )
    create_opts = (
        *opts,
        "--create",
        *_flags(source=source, capability="release-notes", trigger=EXAMPLE),
    )
    planned = _evolve("preview", host, create, *create_opts)
    assert "+++ b/new-flow/SKILL.md" in planned["diff"]
    assert not host.exists()
    applied = _evolve("apply", host, create, *create_opts, "--accept")
    assert "Read ../release-notes/SKILL.md" in applied["diff"]
    creation_cases = applied["replay"]["cases"]
    assert any(
        not item["baseline_match"] and item["candidate_match"]
        for item in creation_cases
    )
    skill = host / "new-flow" / "SKILL.md"
    created = skill.read_bytes()

    new_package = source / "skills" / "engineering" / "release-summary"
    new_package.mkdir()
    source_md = source / "skills" / "engineering" / "release-notes" / "SKILL.md"
    (new_package / "SKILL.md").write_bytes(
        source_md.read_bytes().replace(b"release-notes", b"release-summary")
    )
    _, merge = _proposal(
        tmp_path,
        profile,
        action="add",
        target="new-flow",
        markdown="- List open questions.",
        proposal_id="merge-release-summary",
    )
    merge_opts = (*opts, "--merge", "release-summary", "--source", source)
    preview = _evolve("preview", host, merge, *merge_opts)
    assert "Read ../release-summary/SKILL.md" in preview["diff"]
    assert not (host / "release-summary").exists()
    _evolve("apply", host, merge, *merge_opts, "--accept")
    assert b"Read ../release-notes/SKILL.md" in skill.read_bytes()
    assert (host / "release-summary" / "SKILL.md").is_file()
    _evolve("rollback", host, merge, "--accept")
    assert skill.read_bytes() == created and not (host / "release-summary").exists()
    _evolve("rollback", host, create, "--accept")
    assert not skill.exists()
    assert not _json("personal", "route", "--dest", host, "--prompt", EXAMPLE)[
        "matched"
    ]


def test_promote_replay_to_check_and_rollback_refuses_later_manual_edits(
    tmp_path, baseline, personal_skill
):
    _, host = personal_skill
    _, _, profile = baseline
    _, record = _proposal(
        tmp_path,
        profile,
        action="promote_to_check",
        markdown="Keep release routing scoped.",
    )
    skill = host / "release-flow" / "SKILL.md"
    before = skill.read_bytes()
    opts = ("--baseline-profile", profile, "--signal", SIGNAL)
    _evolve("apply", host, record, *opts, "--accept")
    assert skill.read_bytes() == before
    _json("personal", "check", "--dest", host)
    drift = before.replace(
        b"- Ship release\n", b"- Ship release\n- Sort a grocery list\n"
    )
    assert drift != before
    skill.write_bytes(drift)
    code, out, err = _run("personal", "check", "--dest", host, "--json")
    assert code and "promoted routing check" in out + err
    code, _, err = _try_evolve("rollback", host, record, "--accept")
    assert code and "edited since adoption" in err
    assert skill.read_bytes() == drift
    skill.write_bytes(before)
    _evolve("rollback", host, record, "--accept")
    skill.write_bytes(drift)
    _json("personal", "check", "--dest", host)


def test_native_transcripts_supply_corrections_and_retries_not_false_absence(tmp_path):
    correction = {
        "type": "message",
        "message": {
            "role": "user",
            "content": "Please stop running the full suite.",
        },
    }
    retries = []
    for call_id in ("call-a", "call-b"):
        retries.extend(
            (
                {
                    "type": "message",
                    "message": {
                        "role": "assistant",
                        "content": [
                            {
                                "type": "toolCall",
                                "id": call_id,
                                "name": "bash",
                                "arguments": {"command": "pytest -q"},
                            },
                        ],
                    },
                },
                {
                    "type": "message",
                    "message": {
                        "role": "toolResult",
                        "toolCallId": call_id,
                        "isError": True,
                        "content": "missing dependency",
                    },
                },
            )
        )
    scan = _jsonl(
        tmp_path / "complete.jsonl",
        {"type": "session", "id": "native-a", "complete": True},
        correction,
        *retries,
    )
    partial = _jsonl(
        tmp_path / "partial.jsonl", {"type": "session", "id": "native-b"}, correction
    )
    before = _bytes(tmp_path)
    profile = _json(
        "mirror",
        "profile",
        "--session",
        scan,
        "--session",
        partial,
        "--data-origin",
        "synthetic",
    )
    proof = profile["proof"]
    (correction_fact,) = [
        item for item in proof["signals"] if "correction" in item["kinds"]
    ]
    assert correction_fact["distinct_observed_origins"] == 2
    assert {item["session_id"] for item in proof["session_observations"]} >= {
        "native-a",
        "native-b",
    }
    assert proof["recurrence"]["population"] == ["native-a"]
    assert proof["recurrence"]["signals"][correction_fact["id"]]["sessions"] == [
        "native-a"
    ]
    assert any("waste" in item["kinds"] for item in proof["signals"])
    assert {item["kind"] for item in profile["recommendations"]} >= {
        "repeat-correction",
        "waste",
    }
    assert _bytes(tmp_path) == before


def test_evolve_replacement_requires_exact_anchor_and_preserves_surrounding_text(
    tmp_path, baseline, personal_skill
):
    _, host = personal_skill
    _, _, profile = baseline
    skill = host / "release-flow" / "SKILL.md"
    before = skill.read_bytes()
    record, proposal = _proposal(
        tmp_path, profile, action="add", markdown="- Report status in three bullets."
    )
    opts = ("--baseline-profile", profile, "--signal", SIGNAL)
    record.update(action="replace", target_markdown="- Report status in four bullets.")
    _write(proposal, record)
    code, _, err = _try_evolve("apply", host, proposal, *opts, "--accept")
    assert code and "exact" in err and skill.read_bytes() == before
    record["target_markdown"] = "- Report status in five bullets."
    _write(proposal, record)
    applied = _evolve("apply", host, proposal, *opts, "--accept")
    assert "-- Report status in five bullets." in applied["diff"]
    assert "+- Report status in three bullets." in applied["diff"]
    assert b"List open questions." in skill.read_bytes()
    _evolve("rollback", host, proposal, "--accept")
    assert skill.read_bytes() == before
