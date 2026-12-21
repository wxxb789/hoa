import hashlib
import importlib
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "gdd" / "gdd" / "scripts"
GOAL = "0123"


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(repo, message):
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


def make_repo(repo, *, required=False):
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main", "--template=")
    git(repo, "config", "user.name", "Test Operator")
    git(repo, "config", "user.email", "operator@example.invalid")
    git(repo, "config", "core.autocrlf", "false")
    goal = repo / "docs" / "goals" / f"{GOAL}-fixture.md"
    goal.parent.mkdir(parents=True)
    goal.write_bytes(b"# Goal\nState: active\n" + (b"Oracle: required\n" if required else b""))
    (repo / "app.txt").write_bytes(b"before\n")
    (repo / "oracle.py").write_bytes(
        b"import sys\nfrom pathlib import Path\n"
        b"assert Path('app.txt').read_text().strip() == sys.argv[1]\n"
        b"assert sys.argv[2] == 'argument with spaces'\n"
    )
    (repo / "previous.txt").write_bytes(b"required\n")
    sha = commit(repo, "freeze inputs")
    git(repo, "update-ref", "refs/remotes/origin/main", sha)
    return sha


@pytest.fixture
def workflow(tmp_path, monkeypatch):
    for key in os.environ:
        if key.startswith(("GDD_", "XDG_")):
            monkeypatch.delenv(key)
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    run_root = tmp_path / "runs"
    monkeypatch.setenv("GDD_RUN_ROOT", str(run_root))
    monkeypatch.setenv("GDD_TASK_ROOT", str(tmp_path / "tasks"))
    repo = tmp_path / "repo"
    head = make_repo(repo, required=True)
    return repo, head, run_root


def gdd(repo, command, *flags):
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "gdd.py"), command, "--repo", str(repo), *flags],
        capture_output=True, text=True, timeout=45,
    )


def invoke(repo, command, *flags):
    return gdd(repo, command, "--goal", GOAL, *flags)


def outputs(stream):
    return [json.loads(line) for line in stream.splitlines() if line.startswith("{")]


def freeze(repo, expected="after", *flags):
    return invoke(
        repo, "oracle-freeze", "--target", "oracle.py", "--verifier",
        shlex.join([sys.executable, "oracle.py", expected, "argument with spaces"]), *flags,
    )


@pytest.fixture
def launcher(tmp_path):
    script = tmp_path / "launcher.py"
    script.write_bytes(b'''import json, os, sys
from pathlib import Path

def option(key):
    return sys.argv[sys.argv.index(key) + 1]

name = option("--name")
repo = Path(option("--cwd"))
prompt = Path(option("--prompt"))
run_dir = Path(os.environ["GDD_RUN_ROOT"]) / "2026-01-01" / name
round_input = os.environ.get("GDD_FIXTURE_ROUND")
if round_input:
    with Path(round_input).with_suffix(".launches").open("a", encoding="utf-8") as log:
        log.write(str(run_dir) + "\\n")
run_dir.mkdir(parents=True)
mode = os.environ.get("GDD_FIXTURE_MODE", "author")
if round_input:
    round_data = json.loads(Path(round_input).read_bytes())
    (repo / "app.txt").write_bytes(b"after\\n")
    (repo / "details.txt").write_bytes(b"detail\\n" * round_data["lines"])
    findings = round_data["findings"]
    (run_dir / "findings.json").write_text(json.dumps({"findings": findings}), encoding="utf-8")
    evidence = {"run_name": name, "failures": findings, "open_findings": len(findings)}
    (run_dir / "gate-evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
elif "implement" in prompt.name and mode == "author":
    (repo / "app.txt").write_bytes(b"after\\n")
elif mode == "rogue":
    (repo / "rogue.txt").write_bytes(b"unexpected\\n")
elif mode == "repeat":
    evidence = {"run_name": name, "failures": [
        {"gate": "contract", "path": "app.txt", "signature": "wrong-reader"},
    ]}
    (run_dir / "gate-evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
(run_dir / "state.json").write_text(json.dumps({
    "name": name, "cwd": str(repo), "state": "done", "exit": 0,
}), encoding="utf-8")
(run_dir / "answer.md").write_text("Finished", encoding="utf-8")
print(f"started: {name}")
print(f"run dir: {run_dir}")
''')
    return str(script)


def stage(repo, name, launcher, *flags):
    return invoke(repo, "stage", "--stage", name, "--launcher", launcher, *flags)


def test_freeze_is_immutable_and_scoped_to_the_checkout(workflow, tmp_path):
    repo, head, _ = workflow
    manifest = tmp_path / "invariants.json"
    invariant = [sys.executable, "-c", "import sys; sys.exit(0)"]
    manifest.write_text(json.dumps({"paths": ["previous.txt"], "commands": [invariant]}), encoding="utf-8")
    first = freeze(repo, "before", "--invariants", str(manifest))
    assert first.returncode == 0, first.stderr
    receipt, = outputs(first.stdout)
    path = Path(receipt["path"])
    raw = path.read_bytes()
    oracle = json.loads(raw)
    assert not path.is_relative_to(repo)
    assert receipt["head_sha"] == head
    assert receipt["oracle_sha256"] == hashlib.sha256(raw).hexdigest()
    assert oracle["verifier"] == [sys.executable, "oracle.py", "before", "argument with spaces"]
    assert oracle["targets"] == {"oracle.py": hashlib.sha256((repo / "oracle.py").read_bytes()).hexdigest()}
    assert oracle["invariants"] == {"previous.txt": hashlib.sha256(b"required\n").hexdigest()}
    assert oracle["invariant_commands"] == [invariant]
    assert freeze(repo, "before", "--invariants", str(manifest)).returncode == 0
    assert freeze(repo, "after", "--invariants", str(manifest)).returncode != 0
    assert path.read_bytes() == raw

    other = tmp_path / "other" / repo.name
    make_repo(other)
    second = freeze(other, "before")
    assert second.returncode == 0, second.stderr
    assert Path(outputs(second.stdout)[0]["path"]) != path


def test_stage_hard_gate_cannot_be_forced_or_budgeted(workflow, launcher):
    repo, _, runs = workflow
    refused = stage(repo, "implement", launcher, "--force", "--over-budget", "--failover-from", "prior")
    assert refused.returncode == 3, refused.stderr
    signal, = outputs(refused.stderr)
    assert signal["status"] == "BLOCKED"
    assert signal["recommended_action"] == "rethink_premise"
    assert signal["reasons"][0]["code"] == "oracle_missing_or_invalid"
    assert signal["hard_gates_bypassed"] is False
    assert not runs.exists()

    # The existing FROZEN Bind pre-gate remains independent of oracle registration.
    assert freeze(repo, "before").returncode == 0
    frozen = gdd(repo, "freeze", "--goal", GOAL, "--open-findings", "1", "--no-fast-gates", "--no-fetch", "--json")
    assert frozen.returncode != 0
    assert json.loads(frozen.stdout)["checks"]["open_findings"]["pass"] is False


def test_explicit_opt_in_refuses_without_oracle(workflow, launcher, tmp_path):
    repo = tmp_path / "opt-in"
    make_repo(repo)
    refused = stage(repo, "implement", launcher, "--require-oracle", "--force")
    assert refused.returncode == 3
    assert outputs(refused.stderr)[0]["reasons"][0]["code"] == "oracle_missing_or_invalid"


@pytest.mark.parametrize("wait", [False, True])
def test_wait_or_detached_reconciliation_binds_only_the_committed_tree(workflow, launcher, wait):
    repo, original_head, _ = workflow
    frozen = freeze(repo)
    assert frozen.returncode == 0, frozen.stderr
    oracle, = outputs(frozen.stdout)
    started = stage(repo, "implement", launcher, *(["--wait"] if wait else []))
    assert started.returncode == 0, started.stdout + started.stderr
    assert git(repo, "rev-parse", "HEAD") == original_head
    if wait:
        pending, = outputs(started.stdout)
        assert pending["status"] == "PENDING_COMMIT" and pending["head_sha"] is None
        assert "receipt" not in pending
    assert not list(Path(oracle["path"]).with_suffix(".runs").glob("verify-*.json"))

    candidate = commit(repo, "implement")
    review = stage(repo, "review", launcher, "--wait")
    assert review.returncode == 0, review.stdout + review.stderr
    verified, = outputs(review.stdout)
    path = Path(verified["receipt"])
    retained = json.loads(path.read_bytes())
    assert retained["status"] == "VERIFIED"
    assert retained["head_sha"] == candidate
    assert retained["oracle_sha256"] == oracle["oracle_sha256"]
    assert retained["commands"][0]["exit_code"] == 0


def test_detached_invariant_change_is_refused_before_next_launch(workflow, launcher, tmp_path):
    repo, _, runs = workflow
    manifest = tmp_path / "invariants.json"
    manifest.write_text(json.dumps({"paths": ["previous.txt"]}), encoding="utf-8")
    frozen = freeze(repo, "after", "--invariants", str(manifest))
    assert frozen.returncode == 0, frozen.stderr
    initial = stage(repo, "implement", launcher)
    assert initial.returncode == 0, initial.stderr
    (repo / "previous.txt").write_bytes(b"regressed\n")
    commit(repo, "implement with regression")
    next_stage = stage(repo, "review", launcher, "--force", "--over-budget")
    assert next_stage.returncode == 3, next_stage.stdout + next_stage.stderr
    refusal, = outputs(next_stage.stderr)
    assert refusal["reasons"] == [{"code": "frozen_invariant_drift", "paths": ["previous.txt"]}]
    assert len(list(runs.glob("*/*/state.json"))) == 1


def test_invariant_command_failure_does_not_mint_evidence(workflow, launcher, tmp_path):
    repo, _, _ = workflow
    manifest = tmp_path / "invariants.json"
    manifest.write_text(json.dumps({"commands": [[sys.executable, "-c", "raise SystemExit(7)"]]}), encoding="utf-8")
    frozen = freeze(repo, "before", "--invariants", str(manifest))
    assert frozen.returncode == 0, frozen.stderr
    checked = invoke(repo, "oracle-verify")
    failure, = outputs(checked.stdout)
    assert checked.returncode == 3
    assert failure["status"] == "FAILED"
    assert [(row["kind"], row["exit_code"]) for row in failure["commands"]] == [("oracle", 0), ("invariant", 7)]
    assert "receipt" not in failure


def test_gate_evidence_stops_repeat_even_with_dispatch_overrides(workflow, launcher, monkeypatch):
    repo, _, runs = workflow
    monkeypatch.setenv("GDD_FIXTURE_MODE", "repeat")
    assert freeze(repo, "before").returncode == 0
    first = stage(repo, "implement", launcher, "--wait")
    assert first.returncode == 0, first.stdout + first.stderr
    second = stage(repo, "implement", launcher, "--wait", "--force", "--over-budget")
    assert second.returncode == 3, second.stdout + second.stderr
    refusal, = outputs(second.stderr)
    assert refusal == {
        "status": "NONCONVERGENT",
        "recommended_action": "diagnostic_probe",
        "hard_gates_bypassed": False,
        "reasons": [{"code": "repeated_failure", "signatures": [["contract", "app.txt", "wrong-reader"]]}],
    }
    third = stage(repo, "implement", launcher, "--force", "--over-budget")
    assert third.returncode == 3
    assert len(list(runs.glob("*/*/state.json"))) == 2


@pytest.fixture
def convergence_rounds(workflow, launcher, tmp_path, monkeypatch):
    repo, base, _ = workflow
    control = tmp_path / "round.json"
    launches = control.with_suffix(".launches")
    monkeypatch.setenv("GDD_FIXTURE_ROUND", str(control))

    def run(second_failures):
        frozen = freeze(repo, "after", "--scope", "app.txt", "--scope", "details.txt")
        assert frozen.returncode == 0, frozen.stderr
        oracle, = outputs(frozen.stdout)
        git(repo, "switch", "-c", "fixture")
        findings = None
        for name, lines, failures in (
            ("implement", 4, [("contract", "app.txt", "wrong-reader"), ("contract", "details.txt", "defaults")]),
            ("fix", 1, second_failures),
        ):
            control.write_text(json.dumps({"lines": lines, "findings": [
                {"gate": gate, "path": path, "signature": signature, "status": "open"}
                for gate, path, signature in failures
            ]}), encoding="utf-8")
            flags = ("--findings", str(findings)) if findings else ()
            result = stage(repo, name, launcher, *flags)
            assert result.returncode == 0, result.stdout + result.stderr
            run_dir = Path(launches.read_text(encoding="utf-8").splitlines()[-1])
            findings = run_dir / "findings.json"
            head = commit(repo, name)
            assert git(repo, "diff", "--numstat", base, head, "--", "details.txt") == f"{lines}\t0\tdetails.txt"

        assert len(launches.read_text(encoding="utf-8").splitlines()) == 2
        return oracle, head, findings, launches

    return run


def test_shrinking_review_evidence_allows_next_fix(workflow, launcher, convergence_rounds):
    repo, _, _ = workflow
    oracle, head, findings, launches = convergence_rounds([("contract", "app.txt", "wrong-writer")])

    launches.with_suffix(".json").write_text('{"lines": 0, "findings": []}', encoding="utf-8")
    retried = stage(repo, "fix", launcher, "--findings", str(findings))
    assert retried.returncode == 0, retried.stdout + retried.stderr
    implemented, fixed, next_fix = map(Path, launches.read_text(encoding="utf-8").splitlines())
    assert len({implemented, fixed, next_fix}) == 3
    attempts = Path(oracle["path"]).with_suffix(".runs")
    first, second = [json.loads((attempts / f"run-{run_dir.name}.json").read_bytes())["observation"]
                     for run_dir in (implemented, fixed)]
    assert (first["open_after"], second["open_before"], second["open_after"]) == (2, 2, 1)
    assert (first["net_loc"], second["net_loc"]) == (4, 1)
    assert second["failures"] == [["contract", "app.txt", "wrong-writer"]]
    receipt_path, = attempts.glob(f"verify-{head}-*.json")
    receipt = json.loads(receipt_path.read_bytes())
    assert (receipt["status"], receipt["head_sha"], receipt["oracle_sha256"]) == (
        "VERIFIED", head, oracle["oracle_sha256"],
    )
    assert [(row["kind"], row["exit_code"]) for row in receipt["commands"]] == [("oracle", 0)]


def test_repeated_review_evidence_stops_next_fix_and_blocks_merge(
    workflow, launcher, convergence_rounds, monkeypatch, capsys,
):
    repo, _, _ = workflow
    # The last three rows each differ from a prior failure on only one coordinate.
    oracle, head, findings, launches = convergence_rounds([
        ("contract", "app.txt", "wrong-reader"),
        ("compatibility", "details.txt", "defaults"),
        ("contract", "app.txt", "defaults"),
        ("contract", "details.txt", "default-writer"),
    ])
    prior_launches = launches.read_bytes()
    refused = stage(repo, "fix", launcher, "--findings", str(findings))
    assert refused.returncode == 3, refused.stdout + refused.stderr
    assert outputs(refused.stderr) == [{
        "status": "NONCONVERGENT",
        "recommended_action": "diagnostic_probe",
        "hard_gates_bypassed": False,
        "reasons": [{"code": "repeated_failure", "signatures": [["contract", "app.txt", "wrong-reader"]]}],
    }]
    assert launches.read_bytes() == prior_launches
    assert git(repo, "rev-parse", "HEAD") == head
    assert git(repo, "status", "--porcelain") == ""
    attempt = Path(oracle["path"]).with_suffix(".runs") / f"run-{findings.parent.name}.json"
    stopped = json.loads(attempt.read_bytes())["observation"]
    verified = stopped["verification"]
    assert (verified["status"], verified["head_sha"]) == ("VERIFIED", head)
    gate, = verified["commands"]
    assert gate["exit_code"] == 0

    # Fetch a real base from the local fixture; only GitHub observations are synthetic.
    git(repo, "remote", "add", "origin", str(repo))
    monkeypatch.syspath_prepend(str(SCRIPTS))
    merge = importlib.import_module("pr-merge-check")
    machine_review = importlib.import_module("machine_review")
    monkeypatch.setattr(sys, "argv", [
        "pr-merge-check.py", "7", "--repo", str(repo), "--gates-rc", str(gate["exit_code"]),
        "--verified-head", verified["head_sha"], "--json",
    ])
    comments = []
    observations = {
        ("pr", "view"): {
            "headRefOid": head, "headRefName": "fixture", "state": "OPEN", "isDraft": False,
            "baseRefName": "main", "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
        },
        ("pr", "checks"): [{"name": "CI", "state": "SUCCESS", "bucket": "pass"}],
        ("api", "repos/example/fixture/issues/7/comments?per_page=100&page=1"): comments,
        ("api", "repos/example/fixture/collaborators/fixture-reviewer/permission"): {"permission": "write"},
        ("api", "graphql"): {"data": {"repository": {"pullRequest": {"reviewThreads": {
            "nodes": [], "pageInfo": {"hasNextPage": False},
        }}}}},
    }
    real_sh_raw = merge.sh_raw

    def github_observations(cmd, cwd=None):
        if cmd[0] != "gh":
            return real_sh_raw(cmd, cwd=cwd)
        if cmd[1:3] == ["repo", "view"]:
            return 0, "example/fixture", ""
        return 0, json.dumps(observations[tuple(cmd[1:3])]), ""

    monkeypatch.setattr(merge, "sh_raw", github_observations)
    report = findings.read_bytes()
    open_findings = [row for row in json.loads(report)["findings"] if row["status"] == "open"]
    assert len(open_findings) == stopped["open_after"] == 4
    # Hold the same head and report bytes fixed; only the structured findings flag changes.
    for has_findings, exit_code, verdict, reasons in (
        (bool(open_findings), 1, "BLOCKED", ["review"]), (False, 0, "MERGE-OK", []),
    ):
        evidence = machine_review.make_evidence(report, head, "fixture-model", "fixture", has_findings)
        comments[:] = [{"id": 1, "user": {"login": "fixture-reviewer"},
                        "body": machine_review.evidence_comment(evidence)}]
        assert merge.main() == exit_code
        result = json.loads(capsys.readouterr().out)
        assert (result["verdict"], result["reasons"]) == (verdict, reasons)
        assert result["head"]["match"] and result["head"]["local"] == head
        assert all(result[key]["pass"] for key in ("gates", "base_state", "checks", "threads"))
        review = result["review"]
        assert review["commit_sha"] == head and review["head_match"] and review["hash_match"]
        assert (review["has_any_findings"], review["reason"]) == (
            has_findings, "findings" if has_findings else "ok",
        )


def test_out_of_scope_detects_untracked_files(workflow, launcher, monkeypatch):
    repo, _, _ = workflow
    monkeypatch.setenv("GDD_FIXTURE_MODE", "rogue")
    assert freeze(repo, "before", "--scope", "app.txt").returncode == 0
    attempted = stage(repo, "implement", launcher, "--wait")
    assert attempted.returncode == 3, attempted.stdout + attempted.stderr
    refusal, = outputs(attempted.stderr)
    assert refusal["reasons"] == [{"code": "out_of_scope", "paths": ["rogue.txt"]}]
    assert refusal["recommended_action"] == "reverse_align"


def test_excluded_scope_detects_deletion(workflow, launcher):
    repo, _, _ = workflow
    assert freeze(repo, "before", "--out-of-scope", "previous.txt").returncode == 0
    (repo / "previous.txt").unlink()
    refused = stage(repo, "implement", launcher, "--force")
    assert refused.returncode == 3
    assert outputs(refused.stderr)[0]["reasons"] == [{"code": "out_of_scope", "paths": ["previous.txt"]}]


def test_mixed_retry_requires_exact_nonvacuous_challenge_but_cannot_refreeze(workflow, tmp_path):
    repo, base, _ = workflow
    assert freeze(repo, "before").returncode == 0
    (repo / "app.txt").write_bytes(b"after\n")
    with (repo / "oracle.py").open("ab") as handle:
        handle.write(b"# changed oracle\n")
    head = commit(repo, "mixed edit")
    receipt = tmp_path / "challenge.json"
    cells = {
        name: {"status": status, "collected": 1, "executed": 1}
        for name, status in (
            ("clean_old", "PASS"), ("clean_new", "PASS"),
            ("fault_old", "ASSERTION_FAILURE"), ("fault_new", "ASSERTION_FAILURE"),
        )
    }
    for candidate, executed, expected in [(base, 1, True), (head, 0, True), (head, 1, False)]:
        cells["fault_new"]["executed"] = executed
        receipt.write_text(json.dumps({"status": "PRESERVED", "base_sha": base, "head_sha": candidate, "cells": cells}), encoding="utf-8")
        result = invoke(repo, "oracle-verify", "--challenge-receipt", str(receipt))
        assert result.returncode == 3
        codes = {row["code"] for row in outputs(result.stdout)[0]["reasons"]}
        assert ("mixed_without_preserved_challenge" in codes) == expected
        assert "frozen_oracle_drift" in codes


def test_growth_floor_and_ratio_are_both_strict(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    rules = importlib.import_module("nonconvergence")
    assert not rules.stop_reasons([], net_loc=1000)
    small = [{"stage": "implement", "net_loc": 40}]
    big = [{"stage": "implement", "net_loc": 400}]
    assert not rules.stop_reasons(small, net_loc=190)
    assert not rules.stop_reasons(big, net_loc=600)
    assert [reason["code"] for reason in rules.stop_reasons(big, net_loc=601)] == ["diff_growth"]


def test_two_fixing_transitions_churn_or_stalled_findings(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    rules = importlib.import_module("nonconvergence")
    a, b, c = (("gate", "file", signature) for signature in "abc")
    seed = {"stage": "implement", "failures": [a]}
    first = {"stage": "fix", "failures": [b]}
    second = {"stage": "fix", "failures": [c]}
    assert not rules.stop_reasons([seed, first])
    assert not rules.stop_reasons([seed, first, {**second, "failures": []}])
    assert not rules.stop_reasons([seed, first, {**second, "failures": None}])
    assert [reason["code"] for reason in rules.stop_reasons([seed, first, second])] == ["fixes_not_converging"]

    first = {"stage": "fix", "open_before": 2, "open_after": 2}
    second = {"stage": "fix", "open_before": 2, "open_after": 3}
    assert not rules.stop_reasons([first])
    assert not rules.stop_reasons([first, {**second, "open_after": 1}])
    assert not rules.stop_reasons([first, {**second, "open_after": None}])
    assert rules.refusal(rules.stop_reasons([first, second]))["recommended_action"] == "escalate_role"
