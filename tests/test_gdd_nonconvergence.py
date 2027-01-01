import csv
import errno
import hashlib
import importlib
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "change-delivery" / "gdd" / "scripts"
PR_LAND_SCRIPTS = SCRIPTS.parents[1] / "gdd-pr-land" / "scripts"
sys.path.insert(0, str(SCRIPTS / "tests"))
from gdd_test_support import run_python_cli  # noqa: E402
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
def workflow_paths(tmp_path, monkeypatch):
    for key in os.environ:
        if key.startswith(("GDD_", "XDG_")):
            monkeypatch.delenv(key)
    home = tmp_path / "home"
    home.mkdir()
    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(home))
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    run_root = tmp_path / "runs"
    monkeypatch.setenv("GDD_RUN_ROOT", str(run_root))
    monkeypatch.setenv("GDD_TASK_ROOT", str(tmp_path / "tasks"))
    return state / "hoa" / "gdd" / "ledger.tsv", run_root


@pytest.fixture
def workflow(tmp_path, workflow_paths):
    _, run_root = workflow_paths
    repo = tmp_path / "repo"
    head = make_repo(repo, required=True)
    return repo, head, run_root


@pytest.fixture
def linked_worktrees(tmp_path, workflow_paths):
    repo, wt_a, wt_b = (tmp_path / name for name in ("repo", "wt-a", "wt-b"))
    make_repo(repo)
    for worktree in (wt_a, wt_b):
        git(repo, "worktree", "add", "-qb", worktree.name, str(worktree))
    return repo, wt_a, wt_b


def gdd(repo, command, *flags):
    """`gdd.py` in this process: same argv, exit code and streams as a child, without its startup."""
    return run_python_cli(SCRIPTS / "gdd.py", command, "--repo", str(repo), *flags, env=dict(os.environ))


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
    stage = prompt.name.split("-", 1)[0]
    if "lines" in round_data:
        (repo / "app.txt").write_bytes(b"after\\n")
        (repo / "details.txt").write_bytes(b"detail\\n" * round_data["lines"])
    result = {
        "stage": stage, "verdict": "MUST_FIX" if round_data["findings"] else "DONE",
        "summary": "Fixture findings and gates", "changed_files": [], "unmet_criteria": [],
        "findings": round_data["findings"], "gates": round_data["gates"],
    }
    schema = Path(option("--schema"))
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(schema.parent.parent / "scripts"))
    import stage_result
    result_state = stage_result.record(run_dir, "", result, schema)
    assert result_state["result"] == "valid", result_state
elif "implement" in prompt.name and mode == "author":
    (repo / "app.txt").write_bytes(b"after\\n")
elif mode == "rogue":
    (repo / "rogue.txt").write_bytes(b"unexpected\\n")
elif mode == "mixed":
    (repo / "app.txt").write_bytes(b"after\\n")
    with (repo / "oracle.py").open("ab") as oracle:
        oracle.write(b"# changed oracle\\n")
elif mode in ("repeat", "repeat_dirty_fix"):
    if mode == "repeat_dirty_fix" and "fix" in prompt.name:
        (repo / "app.txt").write_bytes(b"after\\n\\n")
        (repo / "details.txt").write_bytes(b"same dirty candidate\\n")
    evidence = {"run_name": name, "failures": [
        {"gate": "contract", "path": "app.txt", "signature": "wrong-reader"},
    ]}
    (run_dir / "gate-evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
(run_dir / "state.json").write_text(json.dumps({
    "name": name, "cwd": str(repo), "state": "done", "exit": int(os.environ.get("GDD_FIXTURE_STAGE_EXIT", "0")),
    **(result_state if round_input else {}),
}), encoding="utf-8")
(run_dir / "answer.md").write_text("Finished", encoding="utf-8")
print(f"started: {name}")
print(f"run dir: {run_dir}")
''')
    return str(script)


def stage(repo, name, launcher, *flags):
    return invoke(repo, "stage", "--stage", name, "--launcher", launcher, *flags)


def premise_record(refused, oracle):
    payload, = outputs(refused.stderr)
    path = Path(payload.pop("receipt"))
    assert path.parent == Path(oracle["path"]).with_suffix(".runs")
    assert path.name.startswith("premise-reopen-") and path.suffix == ".json"
    assert json.loads(path.read_bytes()) == payload
    return payload


@pytest.fixture
def counting_verifier(workflow, tmp_path, monkeypatch):
    repo, _, _ = workflow
    counter = tmp_path / "verifier-invocations"
    monkeypatch.setenv("GDD_FIXTURE_COUNTER", str(counter))
    (repo / "oracle.py").write_text('''import os
from pathlib import Path

log = Path(os.environ["GDD_FIXTURE_COUNTER"])
with log.open("a", encoding="utf-8") as handle:
    handle.write("run\\n")
count = len(log.read_bytes().splitlines())
print(f"invocation {count}")
raise SystemExit(int(os.environ.get("GDD_FIXTURE_VERIFY_EXIT", "0")))
''', encoding="utf-8")
    git(repo, "update-ref", "refs/remotes/origin/main", commit(repo, "install counting verifier"))
    return counter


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


def _symlink(target, link):
    try:
        os.symlink(target, link, target_is_directory=target.is_dir())
    except OSError as error:
        if error.errno in (errno.EACCES, errno.EPERM, errno.ENOSYS, errno.ENOTSUP) or getattr(error, "winerror", None) == 1314:
            pytest.skip(f"symlinks are not permitted: {error}")
        raise


def test_freeze_resolves_symlink_above_state(workflow, tmp_path, monkeypatch):
    repo, _, _ = workflow
    real = tmp_path / "real"
    real.mkdir()
    alias = tmp_path / "alias"
    _symlink(real, alias)
    monkeypatch.setenv("XDG_STATE_HOME", str(alias / "state"))

    frozen = freeze(repo, "before")
    assert frozen.returncode == 0, frozen.stderr
    path = Path(outputs(frozen.stdout)[0]["path"])
    assert path.is_relative_to(real.resolve() / "state") and path.is_file()
    verified = invoke(repo, "oracle-verify")
    assert verified.returncode == 0, verified.stdout + verified.stderr


@pytest.mark.parametrize("component", ["key", "oracles", "payload"])
def test_freeze_rejects_symlink_below_state(workflow, tmp_path, component):
    repo, _, _ = workflow
    frozen = freeze(repo, "before")
    assert frozen.returncode == 0, frozen.stderr
    path = Path(outputs(frozen.stdout)[0]["path"])
    link = {"key": path.parents[1], "oracles": path.parent, "payload": path}[component]
    target = link.rename(tmp_path / "moved")
    _symlink(target, link)

    refused = freeze(repo, "before")
    assert refused.returncode != 0
    assert f"without symlinks: {link}" in refused.stderr


def test_freeze_rejects_state_inside_worktree(linked_worktrees, monkeypatch):
    _, wt_a, wt_b = linked_worktrees
    state_home = wt_a / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state_home))
    refused = freeze(wt_b, "before")
    assert refused.returncode != 0
    assert "oracle state must be outside the repository and worktrees" in refused.stderr
    assert not state_home.exists()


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


def _legacy_freeze(canonical, checkout):
    key = hashlib.sha256(os.fsencode(os.path.normcase(checkout.resolve()))).hexdigest()
    path = canonical.parents[2] / key / "oracles" / canonical.name
    data = json.loads(canonical.read_bytes())
    del data["repo_common_root"]
    data["repo"] = str(checkout.resolve())
    raw = (json.dumps(data, sort_keys=True, indent=2) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    return path, raw


def _use_legacy_ledger_key(ledger, checkout):
    with ledger.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        columns = reader.fieldnames
        rows = list(reader)
    assert rows
    with ledger.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({**row, "repo": checkout.name})


def _assert_invalid_oracle(blocked, detail):
    assert blocked.returncode == 3, blocked.stdout + blocked.stderr
    signal, = outputs(blocked.stderr)
    reason, = signal["reasons"]
    assert reason["code"] == "oracle_missing_or_invalid"
    assert detail in reason["detail"]


def test_linked_worktree_relative_verifier_uses_current_checkout(linked_worktrees):
    _, wt_a, wt_b = linked_worktrees
    frozen = freeze(wt_a)
    assert frozen.returncode == 0, frozen.stderr
    oracle, = outputs(frozen.stdout)

    (wt_b / "app.txt").write_bytes(b"after\n")
    head_b = commit(wt_b, "change only the second checkout")
    assert (wt_a / "app.txt").read_bytes() == b"before\n"
    checked = invoke(wt_b, "oracle-verify")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    evidence, = outputs(checked.stdout)
    assert (evidence["status"], evidence["head_sha"], evidence["oracle_sha256"]) == (
        "VERIFIED", head_b, oracle["oracle_sha256"],
    )


def test_active_writer_in_sibling_worktree_blocks_oracle_commands(linked_worktrees, workflow_paths):
    _, wt_a, wt_b = linked_worktrees
    frozen = freeze(wt_a, "before")
    assert frozen.returncode == 0, frozen.stderr
    oracle = Path(outputs(frozen.stdout)[0]["path"])
    _, runs = workflow_paths
    run_dir = runs / "2026-01-01" / "active-writer"
    run_dir.mkdir(parents=True)
    state = run_dir / "state.json"
    state.write_text(json.dumps({
        "name": run_dir.name, "cwd": str(wt_a.resolve()), "state": "running", "execution_owner": "external",
    }), encoding="utf-8")

    refused_freeze = freeze(wt_b, "before")
    refused_reopen = invoke(
        wt_b, "oracle-reopen", "--stop-receipt", str(runs / "stop.json"), "--reason", "Revised premise.",
    )
    refused_verify = invoke(wt_b, "oracle-verify")
    for refused in (refused_freeze, refused_reopen, refused_verify):
        assert refused.returncode != 0
        assert "while a writer is active" in refused.stderr
    assert not oracle.with_suffix(".runs").exists()

    state.unlink()
    verified = invoke(wt_b, "oracle-verify")
    assert verified.returncode == 0, verified.stdout + verified.stderr


def test_linked_worktree_round_cap_includes_legacy_dispatch(linked_worktrees, workflow_paths, launcher, monkeypatch):
    _, wt_a, wt_b = linked_worktrees
    ledger, runs = workflow_paths
    monkeypatch.setenv("GDD_FIXTURE_MODE", "noop")
    frozen = freeze(wt_a, "before")
    assert frozen.returncode == 0, frozen.stderr
    first = stage(wt_a, "implement", launcher)
    assert first.returncode == 0, first.stdout + first.stderr
    _use_legacy_ledger_key(ledger, wt_a)

    second = stage(wt_b, "implement", launcher)
    assert second.returncode == 0, second.stdout + second.stderr
    blocked = stage(wt_b, "implement", launcher, "--force")
    assert blocked.returncode == 3, blocked.stdout + blocked.stderr
    assert "implement has already run 2x for this goal (cap 2)" in blocked.stderr
    assert len(list(runs.glob("*/*/state.json"))) == 2


@pytest.mark.parametrize("legacy_key", [False, True], ids=["canonical", "legacy"])
def test_linked_worktree_cannot_first_freeze_after_implementation(
    linked_worktrees, workflow_paths, launcher, legacy_key,
):
    _, wt_a, wt_b = linked_worktrees
    dispatched = stage(wt_a, "implement", launcher)
    assert dispatched.returncode == 0, dispatched.stdout + dispatched.stderr
    if legacy_key:
        _use_legacy_ledger_key(workflow_paths[0], wt_a)
    blocked = freeze(wt_b)
    assert blocked.returncode != 0
    assert "cannot freeze oracle after implementation was dispatched" in blocked.stderr


@pytest.mark.parametrize("conflict", ["two-legacy", "canonical-and-legacy", "legacy-runs-only"])
def test_optional_oracle_blocks_ambiguous_worktree_state(linked_worktrees, workflow_paths, launcher, conflict):
    _, wt_a, wt_b = linked_worktrees
    frozen = freeze(wt_a, "before")
    assert frozen.returncode == 0, frozen.stderr
    canonical = Path(outputs(frozen.stdout)[0]["path"])
    _legacy_freeze(canonical, wt_a)
    if conflict != "canonical-and-legacy":
        other, _ = _legacy_freeze(canonical, wt_b)
        if conflict == "legacy-runs-only":
            other.unlink()
            other.with_suffix(".runs").mkdir()
        canonical.unlink()

    blocked = stage(wt_b, "implement", launcher)
    _assert_invalid_oracle(blocked, "ambiguous oracle state")
    assert not workflow_paths[1].exists()


@pytest.mark.parametrize("form", [
    "raw", "equals", "compact-absolute", "split-parent", "compact-parent", "invariant", "windows-flavor",
    "compact-pytest-config", "single-dash-equals", "windows-drive-relative",
])
def test_freeze_rejects_verifier_bound_to_other_worktree(linked_worktrees, tmp_path, monkeypatch, form):
    _, wt_a, wt_b = linked_worktrees
    sibling_script = str(wt_a.resolve() / "oracle.py")
    paths = {
        "raw": [sys.executable, sibling_script],
        "equals": [sys.executable, "oracle.py", f"--script={sibling_script}"],
        "compact-absolute": ["git", f"-C{wt_a.resolve()}", "rev-parse", "HEAD"],
        "split-parent": ["git", "-C", "../wt-a", "rev-parse", "HEAD"],
        "compact-parent": ["git", "-C../wt-a", "rev-parse", "HEAD"],
        "compact-pytest-config": ["pytest", "-c../wt-a/pyproject.toml", "tests/test_app.py"],
        "single-dash-equals": ["tool", "-dir=../wt-a/oracle.py"],
    }
    if form == "invariant":
        manifest = tmp_path / "invariants.json"
        manifest.write_text(json.dumps({"commands": [paths["raw"]]}), encoding="utf-8")
        rejected = freeze(wt_b, "before", "--invariants", str(manifest))
    else:
        if form == "windows-flavor":
            if os.name != "nt":
                pytest.skip("alternate Windows spelling needs a real Windows worktree")
            paths[form] = [sys.executable, (wt_a.resolve() / "oracle.py").as_posix().upper()]
        elif form == "windows-drive-relative":
            if os.name != "nt":
                pytest.skip("drive-relative paths need a real Windows worktree")
            monkeypatch.chdir(tmp_path)
            paths[form] = [sys.executable, f"{wt_b.drive.lower()}../wt-a/oracle.py"]
        rejected = invoke(
            wt_b, "oracle-freeze", "--target", "oracle.py", "--verifier", shlex.join(paths[form]),
        )
    assert rejected.returncode != 0
    assert "another worktree" in rejected.stderr


@pytest.mark.parametrize("replay", ["other-worktree", "different-data", "identical"])
def test_freeze_migrates_legacy_oracle_only_on_identical_replay(linked_worktrees, replay):
    _, wt_a, wt_b = linked_worktrees
    frozen = freeze(wt_a, "before")
    assert frozen.returncode == 0, frozen.stderr
    canonical = Path(outputs(frozen.stdout)[0]["path"])
    legacy, old_raw = _legacy_freeze(canonical, wt_a)
    canonical.unlink()
    sidecar = canonical.with_suffix(".migration")

    result = freeze(wt_b if replay == "other-worktree" else wt_a, "after" if replay == "different-data" else "before")
    if replay == "identical":
        assert result.returncode == 0, result.stderr
        receipt, = outputs(result.stdout)
        assert Path(receipt["path"]) == canonical
        assert canonical.read_bytes() == old_raw
        assert not legacy.exists() and sidecar.is_file()
    else:
        assert result.returncode != 0
        assert "immutable record already exists" in result.stderr
        assert legacy.read_bytes() == old_raw
        assert not canonical.exists() and not sidecar.exists()


def test_operator_freeze_does_not_migrate_legacy_oracle(linked_worktrees):
    _, worktree, _ = linked_worktrees
    frozen = freeze(worktree, "before")
    assert frozen.returncode == 0, frozen.stderr
    canonical = Path(outputs(frozen.stdout)[0]["path"])
    legacy, old_raw = _legacy_freeze(canonical, worktree)
    canonical.unlink()
    passed = invoke(
        worktree, "freeze", "--open-findings", "0", "--no-fetch", "--base-branch", "main",
        "--fast-gate", shlex.join([Path(sys.executable).as_posix(), "-c", "pass"]), "--json",
    )
    assert passed.returncode == 0, passed.stdout + passed.stderr
    assert legacy.read_bytes() == old_raw and not canonical.exists()
    assert "gate_evidence" not in json.loads(passed.stdout)


def test_legacy_oracle_and_ordered_history_survive_source_worktree_removal(
    linked_worktrees, workflow_paths, launcher,
):
    repo, wt_a, wt_b = linked_worktrees
    ledger, _ = workflow_paths
    frozen = freeze(wt_a, "after", "--scope", "app.txt")
    assert frozen.returncode == 0, frozen.stderr
    receipt, = outputs(frozen.stdout)
    canonical = Path(receipt["path"])
    canonical_hash = receipt["oracle_sha256"]
    implementation = stage(wt_a, "implement", launcher)
    assert implementation.returncode == 0, implementation.stdout + implementation.stderr
    candidate = commit(wt_a, "implement in the original checkout")
    checked = invoke(wt_a, "oracle-verify")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    evidence, = outputs(checked.stdout)
    git(wt_b, "merge", "--ff-only", candidate)

    # Restore the checkout-keyed v1 layout. The real history above differs from a
    # pre-upgrade run only in its repo key and the hash of its immutable freeze bytes.
    legacy, old_raw = _legacy_freeze(canonical, wt_a)
    legacy_hash = hashlib.sha256(old_raw).hexdigest()
    canonical.unlink()
    history = canonical.with_suffix(".runs")
    old_history = legacy.with_suffix(".runs")
    history.rename(old_history)
    for record in old_history.glob("*.json"):
        record.write_bytes(record.read_bytes().replace(canonical_hash.encode(), legacy_hash.encode()))
        if canonical_hash in record.name:
            record.rename(record.with_name(record.name.replace(canonical_hash, legacy_hash)))
    old_attempt, = old_history.glob("run-*.json")
    old_verification = old_history / Path(evidence["receipt"]).name.replace(canonical_hash, legacy_hash)
    old_records = {record.name: record.read_bytes() for record in (old_attempt, old_verification)}
    _use_legacy_ledger_key(ledger, wt_a)

    migrated = invoke(wt_b, "oracle-verify")
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    migration_evidence, = outputs(migrated.stdout)
    assert Path(migration_evidence["receipt"]) == history / old_verification.name
    assert canonical.read_bytes() == old_raw
    assert not legacy.exists() and not old_history.exists()
    sidecar = canonical.with_suffix(".migration")
    sidecar_bytes = sidecar.read_bytes()
    assert {name: (history / name).read_bytes() for name in old_records} == old_records

    git(repo, "worktree", "remove", str(wt_a))
    assert not wt_a.exists()

    review = stage(wt_b, "review", launcher)
    assert review.returncode == 0, review.stdout + review.stderr
    review_name, = [line.removeprefix("run: ") for line in review.stdout.splitlines() if line.startswith("run: ")]
    implement_name = old_attempt.stem.removeprefix("run-")
    # A repeated dispatch under the canonical key must not push the original run
    # past the review or make the not-yet-observed review an earlier attempt.
    duplicate = subprocess.run(
        [sys.executable, str(SCRIPTS / "delivery-state.py"), "append", "--repo", str(wt_b),
         "--goal", GOAL, "--stage", "implement", "--base", receipt["head_sha"],
         "--head", candidate, "--note", f"run={implement_name}", "--state-file", str(ledger)],
        capture_output=True, text=True, timeout=45,
    )
    assert duplicate.returncode == 0, duplicate.stdout + duplicate.stderr

    # A scope violation exposes the ordering in a public stop receipt without another dispatch.
    rogue = wt_b / "rogue.txt"
    rogue.write_bytes(b"out of scope\n")
    refused = invoke(wt_b, "oracle-verify")
    assert refused.returncode == 3, refused.stdout + refused.stderr
    stop = premise_record(refused, receipt)
    assert stop["reasons"] == [{"code": "out_of_scope", "paths": ["rogue.txt"]}]
    assert stop["compared_attempts"] == [implement_name, review_name]
    assert [(row["attempt"], row["stage"]) for row in stop["root_cause_matrix"]] == [
        (implement_name, "implement"), (review_name, "review"),
    ]
    rogue.unlink()

    reconciled = invoke(wt_b, "oracle-verify")
    assert reconciled.returncode == 0, reconciled.stdout + reconciled.stderr
    verified, = outputs(reconciled.stdout)
    assert (verified["status"], verified["head_sha"], verified["oracle_sha256"]) == (
        "VERIFIED", candidate, legacy_hash,
    )
    assert Path(verified["receipt"]) == history / old_verification.name
    assert json.loads((history / f"run-{review_name}.json").read_bytes())["observation"]["stage"] == "review"
    assert canonical.read_bytes() == old_raw
    assert sidecar.read_bytes() == sidecar_bytes
    assert {name: (history / name).read_bytes() for name in old_records} == old_records


@pytest.mark.parametrize("tamper", ["invalid-object", "different-source", "wrong-digest"])
def test_optional_oracle_fails_closed_on_tampered_migration_sidecar(
    linked_worktrees, launcher, workflow_paths, tamper,
):
    repo, wt_a, wt_b = linked_worktrees
    frozen = freeze(wt_a, "before")
    assert frozen.returncode == 0, frozen.stderr
    canonical = Path(outputs(frozen.stdout)[0]["path"])
    _legacy_freeze(canonical, wt_a)
    canonical.unlink()
    checked = invoke(wt_b, "oracle-verify")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    git(repo, "worktree", "remove", str(wt_a))

    sidecar = canonical.with_suffix(".migration")
    data = json.loads(sidecar.read_bytes())
    if tamper == "different-source":
        data["migrated_from_repo"] = str(wt_b.resolve())
    elif tamper == "wrong-digest":
        data["oracle_sha256"] = "0" * 64
    else:
        data = []
    sidecar.write_text(json.dumps(data), encoding="utf-8")
    _assert_invalid_oracle(stage(wt_b, "implement", launcher), "oracle migration sidecar")
    refused = invoke(wt_b, "oracle-verify")
    assert refused.returncode != 0
    assert "oracle migration sidecar" in refused.stderr
    assert not workflow_paths[1].exists()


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


@pytest.mark.parametrize("preverified", [False, True])
def test_review_after_manual_commit_verifies_the_new_head_once(
    workflow, launcher, counting_verifier, preverified, monkeypatch,
):
    repo, _, runs = workflow
    monkeypatch.setenv("GDD_FIXTURE_MODE", "passive")
    frozen = freeze(repo)
    assert frozen.returncode == 0, frozen.stderr
    oracle, = outputs(frozen.stdout)
    (repo / "app.txt").write_bytes(b"review one\n")
    first_head = commit(repo, "first review candidate")
    checked = invoke(repo, "oracle-verify")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    first = stage(repo, "review", launcher, "--wait")
    assert first.returncode == 0, first.stdout + first.stderr
    first_evidence, = outputs(first.stdout)
    assert first_evidence["head_sha"] == first_head
    assert counting_verifier.read_bytes().splitlines() == [b"run"]

    (repo / "app.txt").write_bytes(b"review two\n")
    first_state, = runs.glob("*/*/state.json")
    observation = Path(oracle["path"]).with_suffix(".runs") / f"run-{first_state.parent.name}.json"
    original = observation.read_bytes()
    dirty_review = stage(repo, "review", launcher, "--force", "--over-budget")
    assert dirty_review.returncode == 3
    assert [reason["code"] for reason in outputs(dirty_review.stderr)[0]["reasons"]] == ["oracle_requires_commit"]
    assert observation.read_bytes() == original
    second_head = commit(repo, "manually revise the reviewed candidate")
    if preverified:
        explicit = invoke(repo, "oracle-verify")
        assert explicit.returncode == 0, explicit.stdout + explicit.stderr
        assert outputs(explicit.stdout)[0]["head_sha"] == second_head
    second = stage(repo, "review", launcher, "--wait", "--over-budget")
    assert second.returncode == 0, second.stdout + second.stderr
    current, = outputs(second.stdout)
    assert (current["status"], current["head_sha"], current["oracle_sha256"]) == (
        "VERIFIED", second_head, oracle["oracle_sha256"],
    )
    assert current["receipt"] != first_evidence["receipt"]
    assert json.loads(Path(current["receipt"]).read_bytes())["head_sha"] == second_head
    assert observation.read_bytes() == original
    assert counting_verifier.read_bytes().splitlines() == [b"run", b"run"]


def test_first_inspection_requires_passing_verification_after_manual_commit(workflow, launcher):
    repo, _, runs = workflow
    assert freeze(repo).returncode == 0
    (repo / "app.txt").write_bytes(b"not yet fixed\n")
    head = commit(repo, "initial manual candidate")

    checked = invoke(repo, "oracle-verify")
    assert checked.returncode == 3, checked.stdout + checked.stderr
    failed, = outputs(checked.stdout)
    assert (failed["status"], failed["head_sha"]) == ("FAILED", head)
    assert "receipt" not in failed
    refused = stage(repo, "review", launcher, "--force", "--over-budget")
    assert refused.returncode == 3, refused.stdout + refused.stderr
    assert outputs(refused.stderr)[0]["reasons"][0]["code"] == "oracle_verification_required"
    assert not list(runs.glob("*/*/state.json"))

    (repo / "app.txt").write_bytes(b"after\n")
    repaired = commit(repo, "satisfy the frozen oracle")
    checked = invoke(repo, "oracle-verify")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    reviewed = stage(repo, "review", launcher, "--wait")
    assert reviewed.returncode == 0, reviewed.stdout + reviewed.stderr
    verification, = outputs(reviewed.stdout)
    assert verification["head_sha"] == repaired


def test_inspection_rejects_explicit_head_from_another_commit(workflow, launcher):
    repo, _, runs = workflow
    assert freeze(repo).returncode == 0
    (repo / "app.txt").write_bytes(b"after\n")
    a = commit(repo, "candidate A")
    (repo / "app.txt").write_bytes(b"after\n\n")
    b = commit(repo, "candidate B")
    checked = invoke(repo, "oracle-verify")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    receipt, = outputs(checked.stdout)
    assert receipt["head_sha"] == b

    refused = stage(repo, "review", launcher, "--head", a, "--force")
    assert refused.returncode == 3, refused.stdout + refused.stderr
    assert outputs(refused.stderr)[0]["reasons"] == [{
        "code": "oracle_head_mismatch", "target_head": a, "worktree_head": b,
    }]
    assert not list(runs.glob("*/*/state.json"))
    git(repo, "tag", "-a", "candidate-b", "-m", "annotated tag at the verified head")
    accepted = stage(repo, "review", launcher, "--head", "candidate-b", "--wait")
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    assert outputs(accepted.stdout)[0]["receipt"] == receipt["receipt"]


def test_explicit_exact_head_verification_allows_review_after_failed_stage(
    workflow, launcher, counting_verifier, monkeypatch,
):
    repo, _, _ = workflow
    monkeypatch.setenv("GDD_FIXTURE_MODE", "passive")
    assert freeze(repo).returncode == 0
    monkeypatch.setenv("GDD_FIXTURE_STAGE_EXIT", "1")
    assert stage(repo, "implement", launcher).returncode == 0
    monkeypatch.delenv("GDD_FIXTURE_STAGE_EXIT")
    (repo / "app.txt").write_bytes(b"manually repaired\n")
    head = commit(repo, "repair after failed stage")

    checked = invoke(repo, "oracle-verify")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    evidence, = outputs(checked.stdout)
    reviewed = stage(repo, "review", launcher, "--wait")
    assert reviewed.returncode == 0, reviewed.stdout + reviewed.stderr
    verified, = outputs(reviewed.stdout)
    assert verified["head_sha"] == head
    assert verified["receipt"] == evidence["receipt"]
    assert counting_verifier.read_bytes().splitlines() == [b"run"]


def test_explicit_verification_runs_once_and_invalidates_prior_success_at_exact_head(
    workflow, launcher, counting_verifier, monkeypatch,
):
    repo, _, _ = workflow
    monkeypatch.setenv("GDD_FIXTURE_MODE", "passive")
    frozen = freeze(repo)
    assert frozen.returncode == 0, frozen.stderr
    oracle, = outputs(frozen.stdout)
    initial = stage(repo, "implement", launcher, "--wait")
    assert initial.returncode == 0, initial.stdout + initial.stderr
    (repo / "app.txt").write_bytes(b"author candidate\n")
    head = commit(repo, "candidate to verify")

    checked = invoke(repo, "oracle-verify")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    verified, = outputs(checked.stdout)
    receipt_path = Path(verified["receipt"])
    assert receipt_path.is_file()
    assert verified["head_sha"] == head
    assert verified["commands"][0]["output"] == "invocation 2"
    assert counting_verifier.read_bytes().splitlines() == [b"run", b"run"]

    monkeypatch.setenv("GDD_FIXTURE_VERIFY_EXIT", "7")
    checked = invoke(repo, "oracle-verify")
    assert checked.returncode == 3, checked.stdout + checked.stderr
    failed, = outputs(checked.stdout)
    assert (failed["status"], failed["head_sha"], failed["oracle_sha256"]) == (
        "FAILED", head, oracle["oracle_sha256"],
    )
    command, = failed["commands"]
    assert (command["exit_code"], command["output"]) == (7, "invocation 3")
    assert "receipt" not in failed and not receipt_path.exists()
    assert counting_verifier.read_bytes().splitlines() == [b"run"] * 3
    refused = stage(repo, "review", launcher)
    assert refused.returncode == 3, refused.stdout + refused.stderr
    assert outputs(refused.stderr)[0]["reasons"] == [{"code": "oracle_verification_failed"}]
    assert counting_verifier.read_bytes().splitlines() == [b"run"] * 4

    # Authors may attempt a fix despite a failed gate; completion still reports the fresh failure.
    findings = repo / "docs" / "goals" / f"{GOAL}-fixture.md"
    fix = stage(repo, "fix", launcher, "--wait", "--findings", str(findings))
    assert fix.returncode == 3, fix.stdout + fix.stderr
    completed, = outputs(fix.stdout)
    assert (completed["status"], completed["head_sha"]) == ("FAILED", head)
    assert completed["commands"][0]["output"] == "invocation 6"
    assert not receipt_path.exists()


def test_silent_nonzero_verifier_stays_failed_without_identifying_a_defect(workflow, launcher, monkeypatch):
    repo, _, _ = workflow
    monkeypatch.setenv("GDD_FIXTURE_MODE", "passive")
    (repo / "oracle.py").write_bytes(b"raise SystemExit(7)\n")
    commit(repo, "silent verifier")
    frozen = freeze(repo, "after", "--scope", "app.txt")
    assert frozen.returncode == 0, frozen.stderr
    oracle, = outputs(frozen.stdout)
    initial = stage(repo, "implement", launcher)
    assert initial.returncode == 0, initial.stdout + initial.stderr
    rogue = repo / "rogue.txt"
    rogue.write_bytes(b"out of scope\n")
    refused = invoke(repo, "oracle-verify")
    assert refused.returncode == 3, refused.stdout + refused.stderr
    stop = premise_record(refused, oracle)
    assert stop["reasons"] == [{"code": "out_of_scope", "paths": ["rogue.txt"]}]
    attempt, = stop["compared_attempts"]
    attempt_record = Path(oracle["path"]).with_suffix(".runs") / f"run-{attempt}.json"
    assert "observation" not in json.loads(attempt_record.read_bytes())
    rogue.unlink()

    first = invoke(repo, "oracle-verify")
    assert first.returncode == 3, first.stdout + first.stderr
    assert outputs(first.stdout)[0]["commands"][0]["output"] == ""
    second = stage(repo, "implement", launcher, "--wait", "--over-budget")
    assert second.returncode == 3, second.stdout + second.stderr
    failed, = outputs(second.stdout)
    assert failed["status"] == "FAILED" and failed["commands"][0]["exit_code"] == 7
    recorded = [json.loads(path.read_bytes())["observation"] for path in attempt_record.parent.glob("run-*.json")]
    assert len(recorded) == 2
    for observation in recorded:
        gate, = observation["verification"]["gate_evidence"]["failures"]
        assert gate["coverage"] == "unavailable" and gate["failure_ids"] is None


def test_worker_gate_sidecar_remains_legacy_unattributed(workflow, launcher, monkeypatch):
    repo, _, runs = workflow
    monkeypatch.setenv("GDD_FIXTURE_MODE", "repeat")
    frozen = freeze(repo, "before")
    assert frozen.returncode == 0, frozen.stderr
    oracle, = outputs(frozen.stdout)
    for _ in range(2):
        attempted = stage(repo, "implement", launcher, "--wait", "--force", "--over-budget")
        assert attempted.returncode == 0, attempted.stdout + attempted.stderr
    states = sorted(runs.glob("*/*/state.json"))
    assert len(states) == 2
    for state in states:
        record = Path(oracle["path"]).with_suffix(".runs") / f"run-{state.parent.name}.json"
        observed = json.loads(record.read_bytes())["observation"]
        assert observed["legacy_sidecar"] is True
        assert observed["failures"] == []  # no review findings; the raw legacy sidecar is not evidence
        assert "gate_evidence" not in observed["verification"]


@pytest.mark.parametrize("producer", ["commit", "freeze"])
@pytest.mark.timeout(200)
def test_configured_gate_repeats_only_with_matching_executor_records(
    workflow, launcher, tmp_path, monkeypatch, producer,
):
    repo, _, runs = workflow
    monkeypatch.setenv("GDD_FIXTURE_MODE", "repeat")
    (repo / "gate.py").write_text(
        'import json, os, sys\n'
        'failure = os.environ.get("GDD_FIXTURE_GATE_DEFECT")\n'
        'if failure:\n'
        '    print(json.dumps({"schema": "gdd-gate-diagnostics:v1", "failure_ids": [failure]}))\n'
        'print("1 failed", file=sys.stderr)\n'
        'raise SystemExit(7)\n',
        encoding="utf-8",
    )
    base = commit(repo, "install configured gate")
    git(repo, "update-ref", "refs/remotes/origin/main", base)
    git(repo, "switch", "-c", "fixture")
    if producer == "commit":
        origin = tmp_path / "origin.git"
        git(repo, "init", "--bare", "-b", "main", str(origin))
        git(repo, "remote", "add", "origin", str(origin))
        git(repo, "push", "origin", "main")
        snap = subprocess.run(
            [sys.executable, str(SCRIPTS / "worktree-scope.py"), "snapshot",
             "--repo", str(repo), "--label", GOAL, "--json"], capture_output=True, text=True, timeout=30,
        )
        assert snap.returncode == 0, snap.stdout + snap.stderr
        flags, expected_rc = ("-m", "ship"), 4
    else:
        flags, expected_rc = ("--open-findings", "0", "--no-fetch"), 1
    frozen = freeze(repo, "before")
    assert frozen.returncode == 0, frozen.stderr
    oracle, = outputs(frozen.stdout)

    def launch():
        return stage(repo, "implement", launcher, "--over-budget")

    def gate_run(slot, defect, *, double_quotes=False):
        if defect is None:
            monkeypatch.delenv("GDD_FIXTURE_GATE_DEFECT", raising=False)
        else:
            monkeypatch.setenv("GDD_FIXTURE_GATE_DEFECT", defect)
        argv = [Path(sys.executable).as_posix(), "gate.py", slot]
        command = " ".join(f'"{token}"' for token in argv) if double_quotes else shlex.join(argv)
        monkeypatch.setenv("GDD_GATES", json.dumps([command]))
        gate = invoke(repo, producer, *flags, "--base-branch", "main", "--json")
        assert gate.returncode == expected_rc, gate.stdout + gate.stderr
        return json.loads(gate.stdout)

    cases = [("first slot", "x"), ("second slot", "x"), ("second slot", "y")] if producer == "freeze" else []
    for slot, defect in cases:
        result = launch()
        assert result.returncode == 0, result.stdout + result.stderr
        gate_run(slot, defect)

    if producer == "freeze":
        result = launch()
        assert result.returncode == 0, result.stdout + result.stderr
        gate_run("second slot", None)  # Same exit and count, but no typed defect.
        result = launch()
        assert result.returncode == 0, result.stdout + result.stderr
        # A real executor record for a different candidate must not feed this run.
        observed = invoke(repo, "oracle-verify")
        assert observed.returncode == 0, observed.stdout + observed.stderr
        (repo / "app.txt").write_bytes(b"foreign candidate\n")
        commit(repo, "other candidate")
        gate_run("second slot", "y")
        git(repo, "revert", "--no-edit", "HEAD")

    records = []
    for double_quotes in (False, True):
        result = launch()
        assert result.returncode == 0, result.stdout + result.stderr
        records.append(gate_run("second slot", "y", double_quotes=double_quotes))

    refused = launch()
    assert refused.returncode == 3, refused.stdout + refused.stderr
    stopped = premise_record(refused, oracle)
    assert stopped["status"] == "NONCONVERGENT"
    reason, = stopped["reasons"]
    assert reason["code"] == "repeated_failure"
    first, second = (record["gate_evidence"] for record in records)
    first_gate, = first["gates"]
    second_gate, = second["gates"]
    assert first_gate["gate_id"] == second_gate["gate_id"]
    assert reason["signatures"] == [["executor:gate", first_gate["gate_id"], "y"]]
    assert first_gate["argv"] == second_gate["argv"] and first_gate["exit_code"] == 7
    assert first["candidate_sha256"] == second["candidate_sha256"] and first["candidate_sha256"]
    assert first["run_name"] != second["run_name"]
    assert all((run / "gate-evidence.json").is_file() for run in (state.parent for state in runs.glob("*/*/state.json")))


@pytest.mark.timeout(200)
def test_operator_gate_evidence_refuses_unstable_or_untrusted_records(workflow, launcher, tmp_path, monkeypatch):
    repo, _, _ = workflow
    monkeypatch.setenv("GDD_FIXTURE_MODE", "passive")
    frozen = freeze(repo, "before", "--scope", "app.txt")
    assert frozen.returncode == 0, frozen.stderr
    run = stage(repo, "implement", launcher, "--wait")
    assert run.returncode == 0, run.stdout + run.stderr
    monkeypatch.syspath_prepend(str(SCRIPTS))
    rules = importlib.import_module("nonconvergence")
    executor = importlib.import_module("freeze_gate")
    oracle = rules.load_oracle(repo, GOAL)
    rogue = repo / "rogue.txt"

    def gate(code):
        return shlex.join([Path(sys.executable).as_posix(), "-c", code])

    def execute(*gates):
        return executor.evaluate_freeze(repo, goal=GOAL, open_findings=0, fast_gates=list(gates), fetch=False)

    def observation():
        rogue.touch()
        try:
            _, reasons, comparison = rules.reconcile(oracle, repo.name, "implement", explicit=True)
            assert reasons == [{"code": "out_of_scope", "paths": ["rogue.txt"]}]
            return comparison[3][-1][1]
        finally:
            rogue.unlink()

    diagnostic = 'print(\'{"schema":"gdd-gate-diagnostics:v1","failure_ids":["defect"]}\'); raise SystemExit(7)'
    dirty = execute(gate(f"from pathlib import Path; Path('rogue.txt').touch(); {diagnostic}"))
    assert not dirty["frozen"] and "gate_evidence" not in dirty
    assert not list(oracle.attempts.glob("gate-freeze-*.json"))
    rogue.unlink()

    with monkeypatch.context() as patches:
        patches.setattr(executor.gdd_launch, "active_runs", lambda _: [("another-writer", tmp_path)])
        blocked = execute(gate(diagnostic))
    assert not blocked["frozen"] and "gate_evidence" not in blocked
    assert not list(oracle.attempts.glob("gate-freeze-*.json"))

    partial = execute(gate(diagnostic), gate("pass"))["gate_evidence"]
    record, = oracle.attempts.glob("gate-freeze-*.json")
    observed = observation()
    assert observed["failures"] == [("executor:gate", partial["gates"][0]["gate_id"], "defect")]
    assert observed["gate_coverage"] == "unavailable"  # the second configured gate did not run

    for invalid in ({**partial, "gate_count": 0}, {**partial, "gates": [{**partial["gates"][0], "gate_id": "freeze:forged"}]}):
        record.write_text(json.dumps(invalid), encoding="utf-8")
        observed = observation()
        assert observed["failures"] is None and observed["gate_coverage"] == "unavailable"

    counter = (tmp_path / "first-gate-ran").as_posix()
    duplicate = gate(f"from pathlib import Path; p = Path({counter!r}); seen = p.exists(); p.touch(); raise SystemExit(7 if seen else 0)")
    repeated = execute(duplicate, duplicate)["gate_evidence"]
    assert [row["exit_code"] for row in repeated["gates"]] == [0, 7]
    assert repeated["gates"][0]["gate_id"] not in observation()["known_gate_slots"]

    target = tmp_path / "untrusted-evidence.json"
    target.write_text(json.dumps(partial), encoding="utf-8")
    record.unlink()
    if hasattr(os, "mkfifo"):
        os.mkfifo(record)
        observed = observation()
        assert observed["failures"] is None and observed["gate_coverage"] == "unavailable"
        record.unlink()
    try:
        _symlink(target, record)
    except pytest.skip.Exception:
        return  # All other refusal paths are covered even without symlink privileges.
    observed = observation()
    assert observed["failures"] is None and observed["gate_coverage"] == "unavailable"


def finding(ident, location, claim, severity="P1"):
    return {"id": ident, "severity": severity, "location": location, "claim": claim, "fix": None}


def gate(counts, exit_code=1, command="pytest tests"):
    return {"command": command, "exit_code": exit_code, "counts": counts}


@pytest.fixture
def convergence_rounds(workflow, launcher, tmp_path, monkeypatch):
    repo, base, _ = workflow
    control = tmp_path / "round.json"
    launches = control.with_suffix(".launches")
    monkeypatch.setenv("GDD_FIXTURE_ROUND", str(control))

    def run(second_findings, second_gates):
        frozen = freeze(repo, "after", "--scope", "app.txt", "--scope", "details.txt")
        assert frozen.returncode == 0, frozen.stderr
        oracle, = outputs(frozen.stdout)
        git(repo, "switch", "-c", "fixture")
        report = None
        for name, change, findings, gates in (
            ("implement", {"lines": 4}, [], []),
            ("review", {}, [
                finding("R1", "app.txt:7", "reader cap 17 failed in 0.12s"),
                finding("R2", "details.txt:1", "wrong defaults"),
            ], [gate("2 failed, 12 passed in 0.12s"), gate("12 passed", 0, "pytest smoke")]),
            ("fix", {"lines": 1}, [], []),
            ("review", {}, second_findings, second_gates),
        ):
            control.write_text(json.dumps({**change, "findings": findings, "gates": gates}), encoding="utf-8")
            flags = ("--findings", str(report)) if name == "fix" else ("--over-budget",) if name == "review" else ()
            result = stage(repo, name, launcher, *flags)
            assert result.returncode == 0, result.stdout + result.stderr
            run_dir = Path(launches.read_text(encoding="utf-8").splitlines()[-1])
            report = run_dir / "result.json"
            if change:
                head = commit(repo, name)
                assert git(repo, "diff", "--numstat", base, head, "--", "details.txt") == f"{change['lines']}\t0\tdetails.txt"

        assert len(launches.read_text(encoding="utf-8").splitlines()) == 4
        return oracle, head, report, launches

    return run


def test_shrinking_review_evidence_allows_next_fix(workflow, launcher, convergence_rounds):
    repo, _, _ = workflow
    oracle, head, findings, launches = convergence_rounds(
        [finding("R1", "app.txt:7", "reader cap 23 failed in 0.70s")],
        [gate("1 failed, 12 passed in 0.70s")],
    )

    launches.with_suffix(".json").write_text('{"lines": 0, "findings": [], "gates": []}', encoding="utf-8")
    retried = stage(repo, "fix", launcher, "--findings", str(findings))
    assert retried.returncode == 0, retried.stdout + retried.stderr
    implemented, reviewed, fixed, reinspected, next_fix = map(Path, launches.read_text(encoding="utf-8").splitlines())
    assert len({implemented, reviewed, fixed, reinspected, next_fix}) == 5
    attempts = Path(oracle["path"]).with_suffix(".runs")
    first, fix, second = [json.loads((attempts / f"run-{run_dir.name}.json").read_bytes())["observation"]
                          for run_dir in (reviewed, fixed, reinspected)]
    assert (first["open_after"], fix["open_before"], fix["open_after"], second["open_after"]) == (2, 2, None, 1)
    assert (first["net_loc"], second["net_loc"]) == (4, 1)
    assert second["failures"] == [
        ["result:finding", "app.txt", "reader cap 23 failed in <time>"],
    ]
    assert second["legacy_gates"] == [gate("1 failed, 12 passed in 0.70s")]
    receipt_path, = attempts.glob(f"verify-{head}-*.json")
    receipt = json.loads(receipt_path.read_bytes())
    assert (receipt["status"], receipt["head_sha"], receipt["oracle_sha256"]) == (
        "VERIFIED", head, oracle["oracle_sha256"],
    )
    assert [(row["kind"], row["exit_code"]) for row in receipt["commands"]] == [("oracle", 0)]

    # The controller automatically selects just the frozen verifier on the repaired HEAD
    # before the next review; a previous attempt's receipt cannot cover this change.
    final_head = commit(repo, "targeted fix of the shrinking finding set")
    launches.with_suffix(".json").write_text('{"findings": [], "gates": []}', encoding="utf-8")
    reviewed = stage(repo, "review", launcher, "--wait", "--over-budget")
    assert reviewed.returncode == 0, reviewed.stdout + reviewed.stderr
    final_receipt, = outputs(reviewed.stdout)
    assert (final_receipt["status"], final_receipt["head_sha"]) == ("VERIFIED", final_head)
    command, = final_receipt["commands"]
    assert command["argv"] == receipt["commands"][0]["argv"]
    assert command["exit_code"] == 0
    assert final_receipt["receipt"] != str(receipt_path)


def test_repeated_review_evidence_stops_next_fix_and_blocks_merge(
    workflow, launcher, convergence_rounds, monkeypatch, capsys,
):
    repo, _, _ = workflow
    # Timing, finding IDs, severity, and line numbers can vary; a different gate or status does not repeat.
    oracle, head, findings, launches = convergence_rounds([
        finding("R1", "app.txt:7", "reader cap 17 failed in 0.95s"),
        finding("R3", "details.txt:1", "wrong defaults"),
        finding("R2", "details.txt:1", "wrong defaults", "P2"),
        finding("R2", "details.txt:2", "wrong defaults"),
    ], [
        gate("2 failed, 12 passed in 0.95s"),
        gate("2 failed, 12 passed in 0.95s", 2),
        gate("2 failed, 12 passed in 0.95s", command="pytest other"),
        gate("2 failed, 12 passed in 0.95s", 0, "pytest smoke"),
    ])
    prior_launches = launches.read_bytes()
    implemented, reviewed, fixed, reinspected = map(Path, prior_launches.decode().splitlines())
    attempts = Path(oracle["path"]).with_suffix(".runs")
    prior_receipt, = attempts.glob(f"verify-{head}-*.json")
    prior_bytes = prior_receipt.read_bytes()
    refused = stage(repo, "fix", launcher, "--findings", str(findings))
    assert refused.returncode == 3, refused.stdout + refused.stderr
    signal = premise_record(refused, oracle)
    assert head in Path(outputs(refused.stderr)[0]["receipt"]).name
    repeated = [
        ["result:finding", "app.txt", "reader cap 17 failed in <time>"],
        ["result:finding", "details.txt", "wrong defaults"],
    ]
    assert len(signal.pop("candidate_sha256")) == 64
    assert signal == {
        "schema": "gdd-premise-reopen:v1",
        "status": "NONCONVERGENT",
        "goal": GOAL,
        "generation": 0,
        "head_sha": head,
        "oracle_sha256": oracle["oracle_sha256"],
        "recommended_action": "diagnostic_probe",
        "interrupt_level": "checkpoint_surface",
        "defect_class": "implementation_defect",
        "recovery_options": ["redesign", "reslice", "clarify", "justified_retry", "abandon"],
        "reset_by_handoff_allowed": False,
        "hard_gates_bypassed": False,
        "reasons": [{"code": "repeated_failure", "signatures": repeated}],
        "compared_attempts": [implemented.name, reviewed.name, fixed.name, reinspected.name],
        "root_cause_matrix": [
            {"attempt": implemented.name, "stage": "implement", "failures": [],
             "open_before": None, "open_after": None, "net_loc": 4},
            {"attempt": reviewed.name, "stage": "review", "failures": repeated,
             "open_before": None, "open_after": 2, "net_loc": 4},
            {"attempt": fixed.name, "stage": "fix", "failures": [],
             "open_before": 2, "open_after": None, "net_loc": 1},
            {"attempt": reinspected.name, "stage": "review", "failures": repeated,
             "open_before": None, "open_after": 4, "net_loc": 1},
        ],
    }
    assert launches.read_bytes() == prior_launches
    assert git(repo, "rev-parse", "HEAD") == head
    assert git(repo, "status", "--porcelain") == ""
    attempt = attempts / f"run-{findings.parent.name}.json"
    stopped = json.loads(attempt.read_bytes())["observation"]
    verified = stopped["verification"]
    assert (verified["status"], verified["head_sha"]) == ("VERIFIED", head)
    command, = verified["commands"]
    assert command["exit_code"] == 0
    assert prior_receipt.read_bytes() == prior_bytes

    # Fetch a real base from the local fixture; only GitHub observations are synthetic.
    git(repo, "remote", "add", "origin", str(repo))
    monkeypatch.syspath_prepend(str(PR_LAND_SCRIPTS))
    merge = importlib.import_module("pr-merge-check")
    machine_review = importlib.import_module("machine_review")
    monkeypatch.setattr(sys, "argv", [
        "pr-merge-check.py", "7", "--repo", str(repo), "--gates-rc", str(command["exit_code"]),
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
    open_findings = json.loads(report)["findings"]
    assert len(open_findings) == stopped["open_after"] == 4
    # Hold the same head and report bytes fixed; only the structured severity flags change.
    for findings_flag, blocking_flag, exit_code, verdict, reasons in (
        (True, True, 1, "BLOCKED", ["review"]),
        (True, False, 0, "MERGE-OK", []),
        (False, False, 0, "MERGE-OK", []),
    ):
        evidence = machine_review.make_evidence(
            report, head, "fixture-model", "fixture", findings_flag, blocking_flag
        )
        comments[:] = [{"id": 1, "user": {"login": "fixture-reviewer"},
                        "body": machine_review.evidence_comment(evidence)}]
        assert merge.main() == exit_code
        result = json.loads(capsys.readouterr().out)
        assert (result["verdict"], result["reasons"]) == (verdict, reasons)
        assert result["head"]["match"] and result["head"]["local"] == head
        assert all(result[key]["pass"] for key in ("gates", "base_state", "checks", "threads"))
        review = result["review"]
        assert review["commit_sha"] == head and review["head_match"] and review["hash_match"]
        assert (
            review["has_any_findings"],
            review["has_blocking_findings"],
            review["pass"],
            review["reason"],
        ) == (
            findings_flag,
            blocking_flag,
            not blocking_flag,
            "blocking_findings" if blocking_flag else "ok",
        )


def test_reopen_audits_new_candidate_and_keeps_verification_mandatory(workflow, launcher, convergence_rounds):
    repo, base, _ = workflow
    oracle, stopped_head, findings, launches = convergence_rounds(
        [finding("R1", "app.txt:7", "reader cap 17 failed in 0.95s")],
        [gate("2 failed, 12 passed in 0.95s")],
    )
    refused = stage(repo, "fix", launcher, "--findings", str(findings), "--force", "--over-budget")
    assert refused.returncode == 3, refused.stdout + refused.stderr
    stop, = outputs(refused.stderr)
    assert stop["reasons"][0]["code"] == "repeated_failure"
    artifact = Path(stop["receipt"])
    previous = {path: path.read_bytes() for path in artifact.parent.glob("*.json")}
    launch_log = launches.read_bytes()

    reason = "The reader requires an explicit default; replace the previous fallback premise."
    flags = ("--stop-receipt", str(artifact), "--reason", reason)
    same = invoke(repo, "oracle-reopen", *flags)
    assert same.returncode != 0 and "requires a clean commit with changed content" in same.stderr
    git(repo, "commit", "--allow-empty", "-qm", "empty commit cannot reopen a premise")
    empty = invoke(repo, "oracle-reopen", *flags)
    assert empty.returncode != 0 and "requires a clean commit with changed content" in empty.stderr
    (repo / "app.txt").write_bytes(b"new premise, verifier still red\n")
    dirty = invoke(repo, "oracle-reopen", *flags)
    assert dirty.returncode != 0 and "requires a clean commit with changed content" in dirty.stderr
    candidate = commit(repo, "reground the premise")
    blocked = invoke(repo, "oracle-verify")
    assert blocked.returncode == 3
    assert outputs(blocked.stderr)[0]["reasons"][0]["code"] == "repeated_failure"

    reopened = invoke(repo, "oracle-reopen", *flags)
    assert reopened.returncode == 0, reopened.stdout + reopened.stderr
    audit, = outputs(reopened.stdout)
    audit_path = Path(audit.pop("receipt"))
    assert audit.pop("status") == "REOPENED"
    assert json.loads(audit_path.read_bytes()) == audit
    assert (audit["generation"], audit["frozen_head"], audit["baseline_head"]) == (1, base, candidate)
    assert audit["oracle_sha256"] == oracle["oracle_sha256"]
    assert (audit["last_attempt"], audit["reason"]) == (findings.parent.name, reason)
    assert (audit["stop_artifact"], audit["stop_sha256"]) == (artifact.name, hashlib.sha256(previous[artifact]).hexdigest())
    assert stop["head_sha"] == stopped_head and not audit["hard_gates_bypassed"]
    replay = invoke(repo, "oracle-reopen", *flags)
    assert replay.returncode != 0 and "does not match oracle generation 1" in replay.stderr

    failed = invoke(repo, "oracle-verify")
    assert failed.returncode == 3
    evidence, = outputs(failed.stdout)
    assert (evidence["status"], evidence["head_sha"]) == ("FAILED", candidate)
    assert "receipt" not in evidence
    review = stage(repo, "review", launcher, "--force", "--over-budget")
    assert review.returncode == 3
    assert outputs(review.stderr)[0]["reasons"][0]["code"] == "oracle_verification_required"
    assert launches.read_bytes() == launch_log

    (repo / "app.txt").write_bytes(b"after\n")
    (repo / "details.txt").write_bytes(b"explicit default\n")
    ready = commit(repo, "make the revised premise pass the same frozen verifier")
    checked = invoke(repo, "oracle-verify")
    assert checked.returncode == 0, checked.stdout + checked.stderr
    verified, = outputs(checked.stdout)
    assert (verified["status"], verified["head_sha"], verified["oracle_sha256"]) == (
        "VERIFIED", ready, oracle["oracle_sha256"],
    )
    assert verified["generation"] == audit["generation"]
    launches.with_suffix(".json").write_text('{"findings": [], "gates": []}', encoding="utf-8")
    reviewed = stage(repo, "review", launcher, "--wait", "--over-budget")
    assert reviewed.returncode == 0, reviewed.stdout + reviewed.stderr
    assert outputs(reviewed.stdout)[0]["receipt"] == verified["receipt"]
    assert launches.read_bytes().startswith(launch_log)
    assert all(path.read_bytes() == raw for path, raw in previous.items())
    assert json.loads(audit_path.read_bytes()) == audit


def test_out_of_scope_detects_untracked_files(workflow, launcher, monkeypatch):
    repo, _, _ = workflow
    monkeypatch.setenv("GDD_FIXTURE_MODE", "rogue")
    assert freeze(repo, "before", "--scope", "app.txt").returncode == 0
    attempted = stage(repo, "implement", launcher, "--wait")
    assert attempted.returncode == 3, attempted.stdout + attempted.stderr
    refusal, = outputs(attempted.stderr)
    assert refusal["reasons"] == [{"code": "out_of_scope", "paths": ["rogue.txt"]}]
    assert refusal["recommended_action"] == "reverse_align"


def test_dirty_fix_stop_cannot_be_reopened_by_committing_its_candidate(workflow, launcher, monkeypatch):
    repo, _, _ = workflow
    (repo / "oracle.py").write_text(
        'import json\nprint(json.dumps({"schema": "gdd-gate-diagnostics:v1", "failure_ids": ["wrong-reader"]}))\nraise SystemExit(7)\n',
        encoding="utf-8",
    )
    (repo / "app.txt").write_bytes(b"after\n")
    stopped_head = commit(repo, "candidate before fix")
    frozen = freeze(repo, "after", "--scope", "app.txt", "--scope", "details.txt")
    assert frozen.returncode == 0, frozen.stderr
    oracle, = outputs(frozen.stdout)
    monkeypatch.setenv("GDD_FIXTURE_MODE", "repeat_dirty_fix")
    assert stage(repo, "implement", launcher, "--wait").returncode == 3
    findings = repo / "docs" / "goals" / f"{GOAL}-fixture.md"
    fix = stage(repo, "fix", launcher, "--findings", str(findings), "--wait")
    assert fix.returncode == 3, fix.stdout + fix.stderr
    stop, = outputs(fix.stderr)
    assert premise_record(fix, oracle)["status"] == "NONCONVERGENT"
    assert stop["reasons"][0]["code"] == "repeated_failure" and stop["head_sha"] == stopped_head
    assert set(git(repo, "status", "--porcelain").splitlines()) == {"M app.txt", "?? details.txt"}

    flags = ("--stop-receipt", stop["receipt"], "--reason", "Use an explicit reader default.")
    commit(repo, "commit the stopped dirty candidate unchanged")
    same = invoke(repo, "oracle-reopen", *flags)
    assert same.returncode != 0 and "changed content from the stopped candidate" in same.stderr
    (repo / "details.txt").write_bytes(b"explicit reader default\n")
    new_head = commit(repo, "revise the candidate")
    reopened = invoke(repo, "oracle-reopen", *flags)
    assert reopened.returncode == 0, reopened.stdout + reopened.stderr
    assert outputs(reopened.stdout)[0]["baseline_head"] == new_head


def test_dirty_observation_is_not_reused_after_same_path_changes(workflow, launcher, counting_verifier, monkeypatch):
    repo, _, runs = workflow
    assert freeze(repo).returncode == 0
    authored = stage(repo, "implement", launcher, "--wait")
    assert authored.returncode == 0, authored.stdout + authored.stderr
    pending, = outputs(authored.stdout)
    assert pending["status"] == "PENDING_COMMIT"
    monkeypatch.syspath_prepend(str(SCRIPTS))
    rules = importlib.import_module("nonconvergence")
    oracle = rules.load_oracle(repo.resolve(), GOAL)
    state, = runs.glob("*/*/state.json")
    attempt = oracle.attempts / f"run-{state.parent.name}.json"
    history = attempt.read_bytes()
    assert rules.reconcile(oracle, rules.normalize_repo(str(repo)), "fix") == (pending, [], None)
    dirty = git(repo, "status", "--porcelain")
    (repo / "app.txt").write_bytes(b"AFTER\n")
    assert git(repo, "status", "--porcelain") == dirty
    assert rules.reconcile(oracle, rules.normalize_repo(str(repo)), "fix") == (None, [], None)
    assert attempt.read_bytes() == history and counting_verifier.read_bytes().splitlines() == [b"run"]


def test_verifier_cannot_pass_after_mutating_already_dirty_path(workflow):
    repo, _, _ = workflow
    (repo / "oracle.py").write_bytes(b"from pathlib import Path\nPath('app.txt').write_bytes(b'AFTER\\n')\n")
    commit(repo, "install a verifier that changes the candidate")
    assert freeze(repo).returncode == 0
    (repo / "app.txt").write_bytes(b"after\n")
    dirty = git(repo, "status", "--porcelain")
    checked = invoke(repo, "oracle-verify")
    assert checked.returncode == 3, checked.stdout + checked.stderr
    verification, = outputs(checked.stdout)
    assert verification["commands"][0]["exit_code"] == 0
    assert verification["status"] == "FAILED" and not verification["tree_stable"]
    assert git(repo, "status", "--porcelain") == dirty and "receipt" not in verification


def test_reopen_keeps_terminal_attempt_observation_from_a_structural_stop(workflow, launcher):
    repo, _, _ = workflow
    frozen = freeze(repo, "after", "--scope", "app.txt")
    assert frozen.returncode == 0, frozen.stderr
    assert stage(repo, "implement", launcher).returncode == 0
    rogue = repo / "rogue.txt"
    rogue.write_bytes(b"out of scope\n")
    refused = invoke(repo, "oracle-verify")
    assert refused.returncode == 3
    stop, = outputs(refused.stderr)
    assert stop["reasons"] == [{"code": "out_of_scope", "paths": ["rogue.txt"]}]
    row, = stop["root_cause_matrix"]
    artifact = Path(stop["receipt"])
    attempt = artifact.with_name(f"run-{row['attempt']}.json")
    assert "observation" not in json.loads(attempt.read_bytes())

    rogue.unlink()
    commit(repo, "reconsider the fix without the out-of-scope file")
    reopened = invoke(repo, "oracle-reopen", "--stop-receipt", str(artifact), "--reason", "Restrict the fix to the app.")
    assert reopened.returncode == 0, reopened.stdout + reopened.stderr
    observation = json.loads(attempt.read_bytes())["observation"]
    assert observation == {**{key: value for key, value in row.items() if key != "attempt"}, "verification": None}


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
            ("clean_old", "PASS"), ("clean_new", "PASS"), ("base_old", "PASS"),
            ("fault_old", "ASSERTION_FAILURE"), ("fault_new", "ASSERTION_FAILURE"),
        )
    }
    for candidate, executed, base_old, expected in [
        (base, 1, True, True), (head, 0, True, True), (head, 1, False, True), (head, 1, True, False),
    ]:
        cells["fault_new"]["executed"] = executed
        cells["base_old"]["executed"] = int(base_old)
        receipt.write_text(json.dumps({"status": "PRESERVED", "base_sha": base, "head_sha": candidate, "cells": cells}), encoding="utf-8")
        result = invoke(repo, "oracle-verify", "--challenge-receipt", str(receipt))
        assert result.returncode == 3
        codes = {row["code"] for row in outputs(result.stderr or result.stdout)[0]["reasons"]}
        assert ("mixed_without_preserved_challenge" in codes) == expected
        assert "frozen_oracle_drift" in codes


@pytest.mark.parametrize("completion", [False, True])
def test_apply_is_a_mixed_retry_at_dispatch_and_completion(
    workflow, launcher, completion, tmp_path, monkeypatch,
):
    repo, head, runs = workflow
    frozen = freeze(repo, "before")
    assert frozen.returncode == 0, frozen.stderr
    oracle, = outputs(frozen.stdout)
    findings = tmp_path / "findings.json"
    findings.write_text(json.dumps({"findings": [finding("R1", "app.txt:1", "wrong default")]}), encoding="utf-8")
    if completion:
        monkeypatch.setenv("GDD_FIXTURE_MODE", "mixed")
    else:
        (repo / "app.txt").write_bytes(b"after\n")
        with (repo / "oracle.py").open("ab") as handle:
            handle.write(b"# changed oracle\n")
        head = commit(repo, "mixed apply inputs")
    result = stage(repo, "apply", launcher, "--force", "--wait", "--findings", str(findings))
    assert result.returncode == 3, result.stdout + result.stderr
    signal = premise_record(result, oracle)
    assert signal["head_sha"] == head
    assert [reason["code"] for reason in signal["reasons"]] == [
        "mixed_without_preserved_challenge", "frozen_oracle_drift",
    ]
    states = list(runs.glob("*/*/state.json"))
    assert len(states) == int(completion)
    assert signal["compared_attempts"] == [state.parent.name for state in states]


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

    reviews = [{"stage": "review", "failures": [sig]} for sig in (a, b, c)]
    fix = {"stage": "fix", "open_before": 2, "open_after": 0, "failures": []}
    assert [reason["code"] for reason in rules.stop_reasons([
        reviews[0], fix, reviews[1], fix, reviews[2],
    ])] == ["fixes_not_converging"]
    assert [reason["code"] for reason in rules.stop_reasons([
        {**reviews[0], "open_after": 2}, fix, {**reviews[1], "open_after": 2},
        fix, {**reviews[2], "open_after": 3, "failures": []},
    ])] == ["fixes_not_converging"]
