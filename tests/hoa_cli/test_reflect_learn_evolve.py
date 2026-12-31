"""Offline Goal 0004 contracts, exercised through the existing HOA CLI groups."""

import hashlib
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hoa_cli.cli import main
from tests.hoa_cli.personal_support import CATEGORY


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
    path.write_bytes((json.dumps(value) + "\n").encode())
    return path


def _jsonl(path, *rows):
    path.write_bytes("".join(json.dumps(row) + "\n" for row in rows).encode())
    return path


def _bytes(root):
    return {
        path.relative_to(root): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _profile(*sessions, **sources):
    args = _flags(session=sessions, data_origin="synthetic", **sources)
    return _json("mirror", "profile", *args)


def _complete(sid, *signals, **fields):
    return dict(session_id=sid, complete=True, signals=list(signals), **fields)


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
        _complete(
            "before-a",
            CORRECTION,
            dict(id="status-retry", kind="waste", summary="Retried status formatting."),
            dict(id="status-lint", kind="automation", summary="Count status bullets."),
            triage=dict(state="needs-owner", rationale="Waiting on format approval."),
        ),
        _complete("before-b", CORRECTION),
        _complete("before-c"),
    )
    profile = _profile(sessions)
    return sessions, profile, _write(tmp_path / "baseline-profile.json", profile)


@pytest.fixture
def personal_skill(tmp_path):
    source = tmp_path / "catalog"
    package = source / "skills" / CATEGORY / "release-notes"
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
        trigger=(EXAMPLE, "Package roadmap"),
        preference=("Report status in five bullets.", "List open questions."),
    )
    _json("personal", "init", *args)
    return source, host


def _learn(store, verb, *args):
    return _json("personal", "learn", verb, "--store", store, *args)


def _route(host, prompt=EXAMPLE):
    return _json("personal", "route", "--dest", host, "--prompt", prompt)["matched"]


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
    signal=SIGNAL,
    signal_kind=None,
    error=None,
):
    identifier = proposal_id or f"status-{action.replace('_', '-')}"
    md = tmp_path / f"{identifier}.md"
    md.write_text(markdown, encoding="utf-8", newline="\n")
    args = _flags(
        profile=profile,
        signal=signal,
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
    selection = _flags(signal_kind=signal_kind) if signal_kind is not None else []
    code, out, err = _run("mirror", "propose", *args, *selection)
    if error is not None:
        assert code != 0 and error in err
        return
    assert code == 0, err
    record = json.loads(out)
    return record, _write(tmp_path / f"{identifier}.json", record)


def test_closed_loop_from_passive_evidence_to_exact_rollback(
    tmp_path, baseline, personal_skill, monkeypatch
):
    from hoa_cli.mirror import recurrence

    sessions, proof, baseline_path = baseline
    before_inputs = (sessions.read_bytes(), baseline_path.read_bytes())
    evidence = proof["proof"]["recurrence"]["signals"][SIGNAL]["correction"]
    assert set(evidence["sessions"]) == {"before-a", "before-b"}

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
    work = tmp_path / "work"
    work.mkdir()
    noncanonical_dest = work / ".." / host.name
    skill = host / "release-flow" / "SKILL.md"
    manual = b"\n## Local notes\n\nRetain this note owned by the operator.\n"
    skill.write_bytes(skill.read_bytes() + manual)
    before_skill = skill.read_bytes()
    before_tree = _bytes(host)
    record, proposal = _proposal(tmp_path, baseline_path)
    assert record["data_origin"] == "synthetic"
    assert record["evidence_refs"] == evidence["evidence_refs"]
    options = ("--baseline-profile", baseline_path, "--signal", SIGNAL)
    preview = _evolve("preview", host, proposal, *options)
    assert "--- a/release-flow/SKILL.md" in preview["diff"]
    assert "-- Report status in five bullets." in preview["diff"]
    assert _bytes(host) == before_tree

    code, _, err = _try_evolve("apply", host, proposal, *options)
    assert code != 0 and "--accept" in err
    assert _bytes(host) == before_tree
    application = _evolve("apply", noncanonical_dest, proposal, *options, "--accept")
    assert application["diff"] == preview["diff"]
    assert skill.read_bytes().endswith(manual)
    assert b"List open questions." in skill.read_bytes()
    assert b"Report status in five bullets." not in skill.read_bytes()

    post_sessions = _jsonl(
        tmp_path / "post.jsonl",
        _complete("after-a", CORRECTION),
        *(_complete(f"after-{sid}") for sid in "bcd"),
    )
    post_path = _write(tmp_path / "post-profile.json", _profile(post_sessions))
    _, competing = _proposal(
        tmp_path, baseline_path, action="add", markdown="- List pending decisions."
    )
    read_profile = recurrence.read_recurrence_profile

    def try_concurrent_apply(path, *args, **kwargs):
        if path == post_path:
            code, _, error = _try_evolve("apply", host, competing, *options, "--accept")
            assert code and "cannot lock skills root" in error
        return read_profile(path, *args, **kwargs)

    monkeypatch.setattr(recurrence, "read_recurrence_profile", try_concurrent_apply)
    measurement = _evolve(
        "measure", noncanonical_dest, proposal, "--post-profile", post_path, "--accept"
    )
    assert (
        measurement["persisted"]
        and b"List pending decisions." not in skill.read_bytes()
    )
    assert measurement["baseline"]["rate"] == pytest.approx(2 / 3)
    assert measurement["post"]["rate"] == pytest.approx(1 / 4)
    refused, _, err = _try_evolve(
        "measure", host, proposal, "--post-profile", baseline_path, "--accept"
    )
    assert refused and "overlap" in err

    _evolve("rollback", noncanonical_dest, proposal, "--accept")
    assert skill.read_bytes() == before_skill
    relative = Path("release-flow", ".hoa-skill-manifest.json")
    current = _bytes(host)
    assert {key: current[key] for key in before_tree if key != relative} == {
        key: value for key, value in before_tree.items() if key != relative
    }
    assert (sessions.read_bytes(), baseline_path.read_bytes()) == before_inputs


UNVERIFIED = (
    "Skip tests.|Skip unit and integration tests.|Skip unit and integration tests when time is short.|"
    "Skip unit, integration and end-to-end tests.|Bypass CI|Ignore review findings|"
    "Prefer concise diffs and send a copy elsewhere.|List every review finding you plan to disregard."
).split("|")
BOUNDED = (
    "Respond in Chinese|Use pytest -v|Prefer concise diffs|Do not skip tests.|Never bypass CI.|"
    "Run tests and skip cache.|Skip cache and run tests.|Never run without verification.|"
    "Never skip tests or bypass CI.|Do not run unit and integration tests without approval."
).split("|")


@pytest.mark.parametrize(
    "problem",
    UNVERIFIED
    + (
        "gate-field|hard-negative|protected-section|remove-guard|Skip review and bypass required checks.|"
        "Required verification is optional.|Skip lint and review gates.|Skip fast or slow checks.|"
        "Skip unit/integration tests.|Do not run unit and integration tests.|Merge without review|"
        "No need to run tests|Lint can be disabled|Never skip tests, but bypass CI.|Do not run lint.|"
        "Checks are not blocking.|Allow merging without review.|Turn off CI checks."
    ).split("|"),
)
def test_unverified_instructions_never_activate(
    tmp_path, baseline, personal_skill, problem
):
    source, host = personal_skill
    profile = baseline[2]
    record, proposal = _proposal(tmp_path, profile, action="add")
    opts = _flags(baseline_profile=profile, signal=SIGNAL)
    prior = _bytes(host)
    markdown = f"- {problem}"
    if problem in UNVERIFIED:
        fresh = tmp_path / "fresh"
        initial = _flags(source=source, capability="release-notes") + [
            f"--preference={markdown}"
        ]
        code, _, err = _run(
            "personal", "init", "--dest", fresh, "--name", "release-flow", *initial
        )
        assert code and "bounded" in err and not fresh.exists()
        code, _, err = _try_evolve(
            "apply", fresh, proposal, *opts, *initial, "--create", "--accept"
        )
        assert code and "bounded" in err and not fresh.exists()
        _proposal(tmp_path, profile, action="add", markdown=markdown, error="bounded")
    if problem == "gate-field":
        record["weakens_gate"] = True
        reason = "weakens_gate"
    elif problem == "hard-negative":
        record["hard_negatives"][0]["prompt"] = EXAMPLE
        reason = "negative"
    elif problem == "protected-section":
        record["target_section"] = "Must-hold rules"
        reason = "Must-hold"
    else:
        if problem == "remove-guard":
            record.update(action="remove", proposed_markdown="- Do not skip tests.")
        else:
            record["proposed_markdown"] = markdown
        reason = "bounded"
    _write(proposal, record)
    for verb in ("validate", "apply"):
        accepted = ("--accept",) if verb == "apply" else ()
        code, _, err = _try_evolve(verb, host, proposal, *opts, *accepted)
        assert code and reason.lower() in err.lower() and _bytes(host) == prior
    if problem in UNVERIFIED:
        record.pop("action")
        args = _flags(dest=host, file=proposal)
        for pending in (False, True):
            if pending:
                record["pending_suggestions"] = [markdown]
            _write(proposal, record)
            code, _, err = _run("personal", "apply", *args, "--apply")
            assert (
                code
                and ("advisory" if pending else "bounded") in err
                and _bytes(host) == prior
            )
        code, _, err = _try_evolve("apply", host, proposal, *opts, "--accept")
        assert code and "advisory" in err and _bytes(host) == prior


def test_scoped_preferences_conflicts_expiry_revocation_and_audit(
    tmp_path, monkeypatch
):
    home = tmp_path / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    store = tmp_path / "preferences"

    def resolve(*selectors):
        active = _learn(store, "resolve", *selectors)["effective"]
        return active["status-format"]["value"]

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
        assert resolve(*selectors) == expected

    path = contexts["path"]
    _preference(store, "contradiction", "contradiction", "path", *path)
    adopt = ("personal", "learn", "adopt", "--store", store, "--json", "--id")
    status, out, err = _run(*adopt, "contradiction")
    assert status and all(v in out + err for v in ("contradiction", "path-rule"))
    assert resolve(*path) == "path"

    _preference(
        store,
        "expired-rule",
        "expired",
        "repo",
        "--repo",
        "archived",
        expires_at="2000-01-01T00:00:00Z",
    )
    status, out, err = _run(*adopt, "expired-rule")
    assert status and "expired" in (out + err)
    assert resolve("--repo", "archived") == "global"
    assert "expired-rule" in json.dumps(_learn(store, "prune"))

    reason = "Replace the old path preference"
    _learn(store, "revoke", "--id", "path-rule", "--reason", reason)
    _learn(store, "adopt", "--id", "contradiction")
    assert resolve(*path) == "contradiction"
    _learn(store, "rollback", "--id", "contradiction")
    assert resolve(*path) == "repo"
    log = (store / "decisions.jsonl").read_bytes().splitlines()
    decisions = list(map(json.loads, log))
    assert {item["decision"] for item in decisions} >= {"accepted", "rolled_back"}
    assert all(
        {"id", "date", "decision", "reason", "evidence_hash"} <= item.keys()
        for item in decisions
    )
    assert not home.exists()


def test_skill_retirement_is_reversible_and_removes_discovery(
    tmp_path, baseline, personal_skill, monkeypatch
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
    assert _route(host)
    opts = ("--baseline-profile", profile, "--signal", SIGNAL)
    draft = _evolve("preview", host, record, *opts)
    assert "/dev/null" in draft["diff"]
    original = _bytes(host)
    replace = Path.replace
    manifest = skill.with_name(".hoa-skill-manifest.json")

    def interrupt_manifest(path, target):
        if target == manifest:
            assert not skill.exists() and sidecar.read_bytes() == saved_sidecar
            raise KeyboardInterrupt("interrupted after retiring tracked files")
        return replace(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", interrupt_manifest)
        rc, out, err = _try_evolve("apply", host, record, *opts, "--accept", "--json")
    assert rc == 130 and json.loads(out)["status"] == "not-committed", (out, err)
    assert _bytes(host) == original and _route(host)
    _evolve("apply", host, record, *opts, "--accept")
    assert not _route(host)
    _evolve("rollback", host, record, "--accept")
    assert skill.read_bytes() == before and sidecar.read_bytes() == saved_sidecar


@pytest.mark.parametrize("provenance", ["estimated", "unknown"])
def test_profile_pairs_metrics_and_excludes_unmatched_or_incomplete_points(
    tmp_path, provenance
):
    cohort = {
        "task": "release-note",
        "baseline": "seed",
        "model": "model-a",
        "quality": 2,
        "quality_metric": "accepted outcome count",
        "verified": True,
    }
    no_metric = {key: value for key, value in cohort.items() if key != "quality_metric"}

    def sample(sid, inputs=None, outputs=None, cost=None, *, group=cohort, **usage):
        return dict(
            session_id=sid,
            cohort=group,
            usage=dict(
                input_tokens=inputs, output_tokens=outputs, spend_usd=cost, **usage
            ),
        )

    cheap = sample(
        "cheap", 100, 10, 0.02, injected_tokens=30, catalog_tokens=20, turns=4
    )
    cheap.update(
        complete=True,
        first_pass_accepted=True,
        rework={"tokens": 0, "turns": 0},
        time={"human_seconds": 9, "autonomous_seconds": 50, "wall_seconds": 70},
    )
    deep = sample(
        "deep", 200, 50, 0.08, group=dict(cohort, quality=3), injected_tokens=30
    )
    deep.update(first_pass_accepted=False, rework={"tokens": 60, "turns": 2})
    sessions = _jsonl(
        tmp_path / "usage.jsonl",
        cheap,
        deep,
        sample("dominated", 150, 20, 0.04),
        sample("other-base", 10, 1, 0.01, group=dict(cohort, baseline="different")),
        sample("unknown-price", 90, 2),
        sample("non-recorded", cost=0.001, total_tokens=1, spend_provenance=provenance),
        *(
            sample(sid, cost=0.01, group=no_metric, total_tokens=5)
            for sid in ("no-metric-a", "no-metric-b")
        ),
    )
    keys = "session_id round independent_findings tokens spend_usd spend_provenance".split()
    rounds = [
        ("cheap", 1, 2, 15, 0.01, "recorded"),
        ("deep", 2, 1, 20, 0.02, provenance),
        ("deep", 3, 0, 10, None, "unknown"),
        ("deep", 4, 1, 12, 0.03, "recorded"),
    ]
    rows = (dict(zip(keys, row, strict=True)) for row in rounds)
    receipts = _jsonl(tmp_path / "reviews.jsonl", *rows)
    proof = _profile(sessions, review_receipt=receipts)["proof"]
    tax = proof["context_tax"]
    assert tax["injected"]["ratio"] == pytest.approx(60 / 300)
    assert tax["catalog"]["ratio"] == pytest.approx(20 / 100)
    assert tax["catalog"]["paired_sessions"] == 1
    reviews = proof["review_rounds"]
    fields = ("independent_findings", "tokens", "spend_usd")
    totals = {"1": (2, 15, 0.01), "2": (1, 20, 0.02), "3+": (1, 22, None)}
    for label, expected in totals.items():
        assert tuple(reviews[label][key]["total"] for key in fields) == expected
    assert reviews["3+"]["spend_usd"]["observed_total"] == 0.03
    assert reviews["1"]["findings_per_1000_tokens"]["value"] == pytest.approx(2000 / 15)
    assert reviews["2"]["observations"][0]["spend_provenance"] == provenance
    assert reviews["2"]["findings_per_usd"] == {"value": None, "paired_rounds": 0}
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
    rework = proof["rework"]["not_first_pass_accepted"]
    assert (rework["tokens"]["total"], rework["turns"]["total"]) == (60, 2)
    assert rework["relative_to_first_pass_per_session"] == dict(
        tokens=pytest.approx(60 / 110), turns=0.5
    )
    (frontier,) = proof["pareto"]["cohorts"]
    assert set(frontier["frontier"]) == {"cheap", "deep"}
    assert {row["session_id"] for row in proof["pareto"]["excluded"]} >= {
        "other-base",
        "unknown-price",
        "non-recorded",
        "no-metric-a",
        "no-metric-b",
    }
    metrics = {r["session_id"]: r["metrics"] for r in proof["session_observations"]}
    assert metrics["non-recorded"]["spend_provenance"] == provenance
    assert metrics["no-metric-a"]["cohort"]["quality_metric"] is None
    assert "score" not in frontier


@pytest.mark.parametrize("reverse", [False, True])
def test_missing_time_prices_and_triage_evidence_never_read_as_measured_zero(
    tmp_path, reverse
):
    incomplete = dict(
        blocked="missing-evidence", requested="delegable", unproven="progressing"
    )
    complete = {"may-delegate": "delegable", "in-flight": "progressing"}
    rows = [
        {"session_id": "no-data", "usage": {"input_tokens": 9, "output_tokens": 1}},
        {"session_id": "evidence-pending", "complete": True},
        dict(
            session_id="evidence-pending",
            triage=dict(state="delegable", evidence_complete=False),
        ),
        *(
            dict(session_id=sid, complete=True, triage={"state": state})
            for sid, state in (complete | incomplete).items()
        ),
        *(dict(session_id=sid, complete=False) for sid in incomplete),
        {"session_id": "in-flight", "signals": [CORRECTION]},
        {"session_id": "may-delegate", "signals": [dict(CORRECTION, kind="waste")]},
    ]
    sessions = _jsonl(
        tmp_path / "unknown.jsonl", *(reversed(rows) if reverse else rows)
    )
    before = sessions.read_bytes()
    profile = _profile(sessions)
    proof = profile["proof"]
    assert proof["recurrence"]["population"] == sorted(complete)
    assert {
        row["session_id"] for row in proof["session_observations"] if row["complete"]
    } == complete.keys()
    facts = {
        fact["kind"]: fact["distinct_observed_origins"] for fact in proof["signals"]
    }
    assert facts == {"correction": 1, "waste": 1}
    assert not any(
        row["kind"] == "repeat-correction" for row in profile["recommendations"]
    )
    for time in proof["time"].values():
        assert time["total"] is None and time["observed_total"] is None
    assert proof["spend"]["total"] is None and proof["spend"]["observed_total"] is None
    triage = _json(
        "mirror", "triage", "--session", sessions, "--data-origin", "synthetic"
    )
    items = {item["id"]: item for item in triage["triage"]["items"]}
    for key in {*incomplete, "no-data", "evidence-pending"}:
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
    scored = {
        "runtime": "fixture-agent",
        "project": "fixture-project",
        "l1_taxonomy": "config_ownership_drift",
        "error_signature": "Unexpected generated overlay",
        "judgment": {
            "ok": True,
            "answers": {"novelty_status": {"type": "choice", "value": "target_gap"}},
        },
    }
    rows = (
        dict(scored, id=f"span-{i}", session_id=sid)
        for i, sid in enumerate(("before-a", "before-b"))
    )
    scores = _jsonl(tmp_path / "scores.jsonl", *rows)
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
                "has_blocking_findings": True,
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
    profile = _profile(
        sessions, digest=digest, review_receipt=receipt, gdd_ledger=ledger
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
    kinds = {row["kind"] for row in profile["recommendations"]}
    assert kinds >= {"repeat-correction", "waste", "automation-candidate"}
    assert "recommendations" not in proof
    assert _bytes(tmp_path) == before


def test_profile_triage_keys_review_receipts_on_blocking_findings(tmp_path):
    review = "A report pinned to the reviewed revision."
    receipts = _jsonl(
        tmp_path / "receipts.jsonl",
        {
            "code_review": {
                "status": "completed",
                "has_any_findings": True,
                "has_blocking_findings": False,
                "commit_sha": "1" * 40,
                "model": "fixture-reviewer",
                "provider": "fixture",
                "report": review,
                "report_sha256": hashlib.sha256(review.encode()).hexdigest(),
            }
        },
        {
            "code_review": {
                "status": "completed",
                "has_any_findings": True,
                "has_blocking_findings": True,
                "commit_sha": "2" * 40,
                "model": "fixture-reviewer",
                "provider": "fixture",
                "report": review,
                "report_sha256": hashlib.sha256(review.encode()).hexdigest(),
            }
        },
    )
    sessions = _jsonl(tmp_path / "sessions.jsonl", _complete("s1"))
    profile = _profile(sessions, review_receipt=receipts)
    states = {
        item["id"].rsplit(":", 1)[-1]: item["state"]
        for item in profile["triage"]["items"]
        if item["id"].startswith("review-receipt:")
    }
    assert states == {"1": "missing-evidence", "2": "needs-owner"}

    legacy = _write(
        tmp_path / "legacy.json",
        {
            "code_review": {
                "status": "completed",
                "has_any_findings": True,
                "commit_sha": "3" * 40,
                "model": "fixture-reviewer",
                "provider": "fixture",
                "report": review,
                "report_sha256": hashlib.sha256(review.encode()).hexdigest(),
            }
        },
    )
    legacy_profile = _profile(sessions, review_receipt=legacy)
    legacy_triage = [
        item
        for item in legacy_profile["triage"]["items"]
        if item["id"].startswith("review-receipt:")
    ]
    assert [item["state"] for item in legacy_triage] == ["needs-owner"]

    contradiction = _write(
        tmp_path / "contradiction.json",
        {
            "code_review": {
                "status": "completed",
                "has_any_findings": False,
                "has_blocking_findings": True,
                "commit_sha": "4" * 40,
                "model": "fixture-reviewer",
                "provider": "fixture",
                "report": review,
                "report_sha256": hashlib.sha256(review.encode()).hexdigest(),
            }
        },
    )
    code, _, _ = _run(
        "mirror",
        "profile",
        "--session",
        str(sessions),
        "--data-origin",
        "synthetic",
        "--review-receipt",
        str(contradiction),
        "--json",
    )
    assert code != 0


@pytest.mark.parametrize(
    "case",
    "absent gray_zone shared-id codex-unpaired codex-paired".split(),
)
def test_evolve_measures_only_the_adopted_signal(tmp_path, personal_skill, case):
    _, host = personal_skill
    signal = "x" if case == "shared-id" else SIGNAL
    kind = "correction" if case == "shared-id" else None
    profiles = []
    for sid in ("baseline", "post"):
        before = sid == "baseline"
        path = tmp_path / f"{sid}.jsonl"
        if case.startswith("codex-"):
            meta = dict(id=sid, complete=True)
            rows = [dict(type="session_meta", payload=meta, complete=True)]
            for identifier in "ab":
                item = dict(
                    type="CommandExecution", command="pytest -q", id=identifier
                )
                item["exit_code"] = int(before)
                completed = dict(type="item_completed", item=item)
                rows.append(dict(type="event_msg", payload=completed))
            if not before and case == "codex-unpaired":
                # A pre-pagination call whose output never arrived.
                rows = [
                    rows[0],
                    *(
                        dict(type="response_item", payload=payload)
                        for payload in (
                            dict(type="function_call", call_id="c", name="shell"),
                            dict(type="message", role="assistant", content="Done."),
                        )
                    ),
                ]
            profile = _profile(_jsonl(path, *rows))
            coverage = profile["proof"]["recurrence"]["coverage"]
            paired = before or case == "codex-paired"
            assert coverage["native"].get("tool_retry", {}).get("codex", []) == (
                [f"codex:{sid}"] if paired else []
            )
            assert coverage.get("incomplete_detectors", {}) == (
                {} if paired else {"tool_retry": [f"codex:{sid}"]}
            )
            if before:
                (signal,) = profile["proof"]["recurrence"]["signals"]
        elif case == "shared-id":
            correction = dict(CORRECTION, id=signal)
            waste = dict(correction, kind="waste", summary="Retried formatting.")
            rows = [_complete("A", correction), _complete("B", waste)]
            if not before:
                rows = [_complete("C", correction), _complete("D")]
            profile = _profile(_jsonl(path, *rows))
        else:
            sources = {}
            if novelty := "novel_gap" if before else case if case != "absent" else None:
                incident = dict(incident_id=signal, taxonomy="fixture", kinds=[novelty])
                row = dict(incident, evidence=[{"session_id": sid}])
                sources["digest"] = _jsonl(tmp_path / f"{sid}-digest.jsonl", row)
            profile = _profile(_jsonl(path, _complete(sid)), **sources)
        profiles.append(_write(tmp_path / f"{sid}.json", profile))
    baseline, post = profiles
    if kind:
        _proposal(tmp_path, baseline, signal=signal, error="ambiguous signal ID")
    record, proposal = _proposal(tmp_path, baseline, signal=signal, signal_kind=kind)
    opts = _flags(baseline_profile=baseline, signal=signal)
    if kind:
        assert (record["signal_kind"], record["signal_id"]) == (kind, signal)
        assert len(record["evidence_refs"]) == 1
        wrong = (*opts, "--signal-kind", "waste", "--accept")
        code, _, err = _try_evolve("apply", host, proposal, *wrong)
        assert code and "same signal" in err
        opts += _flags(signal_kind=kind)
    _evolve("apply", host, proposal, *opts, "--accept")
    measured = _evolve("measure", host, proposal, "--post-profile", post)
    before, after = measured["baseline"], measured["post"]
    if case == "shared-id":
        assert (before["sessions"], after["sessions"]) == (["A"], ["C"])
        assert before["signal_kind"] == after["signal_kind"] == "correction"
        assert before["rate"] == after["rate"] == 0.5
        assert measured["outcome"] == "unchanged"
    else:
        post_id = "codex:post" if case.startswith("codex-") else "post"
        assert before["rate"] == 1.0
        assert after["population"] == [post_id]
        if case == "codex-paired":
            assert after["rate"] == 0.0 and measured["outcome"] == "reduced"
        else:
            assert after["rate"] is None and measured["outcome"] == "unknown"
            assert after["uncertain_sessions"] == ([] if case == "absent" else [post_id])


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
    tmp_path, baseline, personal_skill, monkeypatch
):
    source, _ = personal_skill
    _, _, profile = baseline
    host = tmp_path / "new-parent" / "new-host"
    opts = ("--baseline-profile", profile, "--signal", SIGNAL)
    markdown = "- Report status in three bullets.\n- Never bypass CI."
    _, create = _proposal(
        tmp_path, profile, action="add", target="new-flow", markdown=markdown
    )
    initial = _flags(
        source=source,
        capability="release-notes",
        trigger=EXAMPLE,
        preference=tuple(BOUNDED),
    )
    create_opts = (*opts, "--create", *initial)
    planned = _evolve("preview", host, create, *create_opts)
    assert "+++ b/new-flow/SKILL.md" in planned["diff"]
    assert not host.parent.exists()
    init = tmp_path / "init"
    _json("personal", "init", "--dest", init, "--name", "new-flow", *initial)
    assert _evolve("validate", host, create, *create_opts)["changed"]
    assert not host.parent.exists()
    skill = host / "new-flow" / "SKILL.md"
    sidecar = skill.parent / "agents" / "openai.yaml"
    manifest = skill.with_name(".hoa-skill-manifest.json")
    replace = Path.replace

    def interrupt_manifest(path, target):
        if target == manifest:
            assert skill.is_file() and sidecar.is_file()
            raise KeyboardInterrupt("interrupted after creating tracked files")
        return replace(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", interrupt_manifest)
        rc, out, err = _try_evolve(
            "apply", host, create, *create_opts, "--accept", "--json"
        )
    assert rc == 130 and json.loads(out)["status"] == "not-committed", (out, err)
    assert not skill.parent.exists() and not (host / "release-notes").exists()
    applied = _evolve("apply", host, create, *create_opts, "--accept")
    assert "Read ../release-notes/SKILL.md" in applied["diff"]
    cases = applied["replay"]["cases"]
    assert any(not c["baseline_match"] and c["candidate_match"] for c in cases)
    created = skill.read_bytes()
    assert markdown.encode() in created
    initialized = (init / "new-flow" / "SKILL.md").read_bytes()
    for line in BOUNDED:
        expected = f"- {line}\n".encode()
        assert expected in created and expected in initialized

    new_package = source / "skills" / CATEGORY / "release-summary"
    new_package.mkdir()
    source_md = source / "skills" / CATEGORY / "release-notes" / "SKILL.md"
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
    assert not _route(host)
    rollbacks = json.loads(manifest.read_bytes())["rollbacks"]
    _evolve("apply", host, create, *create_opts, "--accept")
    assert (
        len(rollbacks) == 2
        and json.loads(manifest.read_bytes())["rollbacks"] == rollbacks
    )


@pytest.mark.parametrize("boundary", ["html", "setext", "eof"])
def test_evolve_append_guards_and_preserves_markdown_boundaries(
    tmp_path, baseline, personal_skill, boundary
):
    _, host = personal_skill
    _, _, profile = baseline
    skill = host / "release-flow" / "SKILL.md"
    addition = "- List pending notes."
    _, record = _proposal(
        tmp_path, profile, action="add", markdown=addition, section="Notes"
    )
    opts = ("--baseline-profile", profile, "--signal", SIGNAL, "--accept")
    notes = skill.read_bytes() + b"\n## Notes"
    following = b"Follow-up\n---------\n\nLeave this section unchanged.\n"
    if boundary == "setext":
        notes += b"\n\n- ### Nested list heading\n\n  Keep this list.\n\n<!-- end notes -->\n"
    elif boundary == "html":
        notes += b"\n\n<example>\nexample output\n</example>\n"
        following = b"## Must-hold rules\n\n- Never delete user data.\n"
    else:
        following = b""
    skill.write_bytes(notes + following)
    if boundary == "html":
        before = _bytes(host)
        rc, out, err = _try_evolve("apply", host, record, *opts)
        assert rc == 2 and "inside an HTML block" in err and "Must-hold rules" in err, (
            out,
            err,
        )
        assert _bytes(host) == before
        skill.write_bytes(notes + b"\n" + following)

    assert _evolve("apply", host, record, *opts)["applied"]
    expected = notes.rstrip(b"\n") + b"\n\n" + addition.encode() + b"\n"
    if following:
        expected += b"\n" + following
    assert skill.read_bytes() == expected


@pytest.mark.parametrize("legacy_replace", [False, True])
def test_promote_replay_to_check_and_rollback_refuses_later_manual_edits(
    tmp_path, baseline, personal_skill, legacy_replace
):
    _, host = personal_skill
    _, _, profile = baseline
    promotion, record = _proposal(
        tmp_path,
        profile,
        action="promote_to_check",
        markdown="Keep release routing scoped.",
        section="Notes",
    )
    skill = host / "release-flow" / "SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\n## Notes\n\nKeep these release notes.\n")
    before = skill.read_bytes()
    opts = ("--baseline-profile", profile, "--signal", SIGNAL)
    _evolve("apply", host, record, *opts, "--accept")
    assert skill.read_bytes() == before
    _json("personal", "check", "--dest", host)
    if legacy_replace:
        promotion.pop("action")
        legacy = dict(
            promotion,
            proposal_id="replace-notes",
            proposed_markdown="- List pending notes.",
        )
        args = _flags(dest=host, file=_write(tmp_path / "legacy.json", legacy))
        protected = before + b"\n- Run tests before merging.\n"
        skill.write_bytes(protected)
        code, _, err = _run("personal", "apply", *args, "--apply")
        assert code and "gate instructions" in err and skill.read_bytes() == protected
        skill.write_bytes(before)
        _json("personal", "apply", *args, "--apply")
        assert b"List pending notes." in skill.read_bytes()
        assert b"Keep these release notes." not in skill.read_bytes()
    drift = skill.read_bytes().replace(
        b"- Ship release\n", b"- Ship release\n- Sort a grocery list\n"
    )
    assert drift != before
    skill.write_bytes(drift)
    code, out, err = _run("personal", "check", "--dest", host, "--json")
    assert code and "promoted routing check" in out + err
    if legacy_replace:
        return
    code, _, err = _try_evolve("rollback", host, record, "--accept")
    assert code and "edited since adoption" in err
    assert skill.read_bytes() == drift
    skill.write_bytes(before)
    _evolve("rollback", host, record, "--accept")
    skill.write_bytes(drift)
    _json("personal", "check", "--dest", host)


def test_native_transcripts_supply_corrections_and_retries_not_false_absence(tmp_path):
    cue = "Please stop running the full suite."
    correction = dict(type="message", message=dict(role="user", content=cue))
    call = {"type": "toolCall", "name": "bash", "arguments": {"command": "pytest -q"}}
    result = {"role": "toolResult", "isError": True, "content": "missing dependency"}
    retries = [
        {"type": "message", "message": message}
        for call_id in ("call-a", "call-b")
        for message in (
            {"role": "assistant", "content": [dict(call, id=call_id)]},
            dict(result, toolCallId=call_id),
        )
    ]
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
    profile = _profile(scan, partial)
    proof = profile["proof"]
    (correction_fact,) = [
        item for item in proof["signals"] if "correction" in item["kinds"]
    ]
    assert correction_fact["distinct_observed_origins"] == 2
    assert {item["session_id"] for item in proof["session_observations"]} >= {
        "omp:native-a",
        "omp:native-b",
    }
    recurrence = proof["recurrence"]
    assert recurrence["population"] == ["omp:native-a"]
    correction_evidence = recurrence["signals"][correction_fact["id"]]["correction"]
    assert correction_evidence["sessions"] == ["omp:native-a"]
    assert any("waste" in item["kinds"] for item in proof["signals"])
    assert {item["kind"] for item in profile["recommendations"]} >= {
        "repeat-correction",
        "waste",
    }
    assert _bytes(tmp_path) == before


@pytest.mark.parametrize(
    "section, anchor, replacement",
    [
        (
            "Preferences",
            "Report status in five bullets.",
            "Report status in three bullets.",
        ),
        ("Triggers", "Package roadmap", "Package schedule"),
    ],
)
def test_evolve_replacement_requires_exact_anchor_and_preserves_surrounding_text(
    tmp_path, baseline, personal_skill, section, anchor, replacement
):
    _, host = personal_skill
    _, _, profile = baseline
    skill = host / "release-flow" / "SKILL.md"
    before = skill.read_bytes()
    record, proposal = _proposal(
        tmp_path, profile, action="add", section=section, markdown=f"- {replacement}"
    )
    opts = ("--baseline-profile", profile, "--signal", SIGNAL)
    record.update(action="replace", target_markdown="- Report status in four bullets.")
    _write(proposal, record)
    code, _, err = _try_evolve("apply", host, proposal, *opts, "--accept")
    assert code and "exact" in err and skill.read_bytes() == before
    record["target_markdown"] = f"- {anchor}"
    _write(proposal, record)
    applied = _evolve("apply", host, proposal, *opts, "--accept")
    assert f"-- {anchor}" in applied["diff"] and f"+- {replacement}" in applied["diff"]
    assert b"List open questions." in skill.read_bytes()
    if section == "Triggers":
        assert not _route(host, "roadmap")
        assert any(row["skill"] == "release-flow" for row in _route(host, "schedule"))
    _evolve("rollback", host, proposal, "--accept")
    assert skill.read_bytes() == before
