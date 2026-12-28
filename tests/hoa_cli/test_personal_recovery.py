"""`hoa personal` contracts: interrupted and failed writes leave a recoverable, recorded state."""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from typing import IO, Any
from pathlib import Path

import pytest

from hoa_cli.personal import mutation, skillfile
from tests.hoa_cli.personal_support import (
    _run_cli,
    _write_skill,
    _source,
    _tree_hash,
    _init_host,
    _personal,
    _personal_json,
    _manifest,
    FIXTURE,
)

StrPath = str | os.PathLike[str]
OnExc = Callable[[Callable[..., object], str, BaseException], object]


@pytest.mark.parametrize("as_json", [False, True])
def test_committed_rollback_cleanup_failure_matches_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, as_json: bool
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    initial = (host / "my-flow" / "SKILL.md").read_bytes()
    _write_skill(source / "skills", "engineering", "beta-cap")
    _personal_json(
        host, "update", "--apply", "--source", source, "--add-capability", "beta-cap"
    )
    (snapshot,) = json.loads(_manifest(host).read_bytes())["snapshots"]
    retired = host / "my-flow" / ".hoa-snapshots" / snapshot["id"]
    rmtree = shutil.rmtree

    def fail_cleanup(
        path: StrPath, ignore_errors: bool = False, onexc: OnExc | None = None
    ) -> None:
        if Path(path) == retired:
            error = FileNotFoundError("retired snapshot cleanup failed")
            error.add_note("cleanup detail must not be lost")
            raise error
        rmtree(path, ignore_errors, onexc=onexc)

    monkeypatch.setattr(shutil, "rmtree", fail_cleanup)
    rc, out, err = _personal(host, "rollback", *(("--json",) if as_json else ()))
    assert rc == 0
    manifest = json.loads(_manifest(host).read_bytes())
    assert manifest["base_refs"] == ["alpha-cap"] and manifest["snapshots"] == []
    assert manifest["rollbacks"][-1]["snapshot_id"] == snapshot["id"]
    assert (host / "my-flow" / "SKILL.md").read_bytes() == initial
    assert not (host / "beta-cap").exists()
    if as_json:
        payload = json.loads(out)
        assert payload["status"] == "committed-with-cleanup-failure"
        assert any(
            str(retired) in item and "cleanup detail must not be lost" in item
            for item in payload["cleanup_warnings"]
        )
    else:
        assert "committed-with-cleanup-failure" in err
        assert str(retired) in err and "cleanup detail must not be lost" in err
    assert retired.is_dir()


@pytest.mark.parametrize("modified", [False, True])
def test_interrupted_publish_never_removes_an_uncertain_live_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, modified: bool
) -> None:
    source = _source(tmp_path, "alpha-cap")
    host = tmp_path / "host"
    alpha = host / "alpha-cap"
    real_rename = Path.rename

    def rename(path: Path, target: Path) -> object:
        if target != alpha:
            return real_rename(path, target)
        if modified:
            real_rename(path, target)
        else:
            target.mkdir()
        (target / "user-file").write_bytes(b"not owned by the operation")
        raise KeyboardInterrupt("publish interrupted")

    monkeypatch.setattr(Path, "rename", rename)
    rc, out, err = _personal(
        host, "init", "--source", source, "--capability", "alpha-cap", "--json"
    )
    payload = json.loads(out)
    assert rc == 130 and payload["error"] == "publish interrupted", err
    assert payload["status"] == (
        "needs-manual-recovery" if modified else "not-committed"
    )
    assert (alpha / "user-file").read_bytes() == b"not owned by the operation"
    assert not (host / "my-flow").exists()


@pytest.mark.parametrize("substitute", [False, True])
def test_manifest_replace_interrupt_requires_observed_candidate_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, substitute: bool
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    manifest_path = _manifest(host)
    before = manifest_path.read_bytes()
    replace = Path.replace

    def interrupt(path: Path, target: Path) -> object:
        if target != manifest_path:
            return replace(path, target)
        if substitute:
            other = tmp_path / "other-writer.json"
            other.write_bytes(path.read_bytes())
            replace(other, target)
        else:
            replace(path, target)
        raise KeyboardInterrupt("manifest replacement interrupted")

    monkeypatch.setattr(Path, "replace", interrupt)
    rc, out, err = _personal(host, "apply", "--file", FIXTURE, "--apply", "--json")
    payload = json.loads(out)
    assert rc == 130 and payload["error"] == "manifest replacement interrupted", err
    if substitute:
        assert payload["status"] == "needs-manual-recovery"
        assert manifest_path.read_bytes() != before
        recovery = Path(payload["recovery_path"])
        assert (recovery / ".current" / skillfile.MANIFEST_NAME).read_bytes() == before
    else:
        assert payload["status"] == "not-committed"
        assert manifest_path.read_bytes() == before
        assert not list(host.glob(".hoa-proposal-*"))


@pytest.mark.parametrize("extra", ["legacy-file", "legacy-directory", "unknown-file"])
def test_rollback_accepts_only_the_legacy_precommit_file(
    tmp_path: Path, extra: str
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    old_manifest = _manifest(host).read_bytes()
    skill = host / "my-flow" / "SKILL.md"
    initial = skill.read_bytes()
    _write_skill(source / "skills", "engineering", "beta-cap")
    update = _personal_json(
        host, "update", "--apply", "--source", source, "--add-capability", "beta-cap"
    )
    snapshot = skill.parent / ".hoa-snapshots" / update["snapshot"]["id"]
    extra_path = snapshot / (
        "user-notes"
        if extra == "unknown-file"
        else f"{skillfile.MANIFEST_NAME}.precommit"
    )
    if extra == "legacy-directory":
        extra_path.mkdir()
        extra_path = extra_path / "user-file"
    extra_path.write_bytes(old_manifest)
    before = _tree_hash(host)

    rc, out, err = _personal(host, "rollback", "--json")
    result = json.loads(out)
    if extra == "legacy-file":
        assert rc == 0 and result["status"] == "committed", (out, err)
        assert skill.read_bytes() == initial and not snapshot.exists()
        assert result["removed_siblings"] == ["beta-cap"]
    else:
        assert rc == 2 and result["status"] == "not-committed", (out, err)
        assert "snapshot contains unrecorded files or directories" in result["error"]
        assert _tree_hash(host) == before


@pytest.mark.parametrize(
    "fault", ["destination", "source", "backup-disappeared", "publish-interrupted"]
)
def test_discover_guards_package_replacement_placement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    source = _source(
        tmp_path, "alpha-cap", "beta-cap", hidden=("alpha-cap", "beta-cap")
    )
    host = tmp_path / "host"
    alpha = host / "alpha-cap"
    beta = host / "beta-cap"
    shutil.copytree(source / "skills" / "engineering" / alpha.name, alpha)
    shutil.copytree(source / "skills" / "productivity" / beta.name, beta)
    original_alpha = _tree_hash(alpha)
    original_beta = _tree_hash(beta)
    rename = Path.rename
    if fault == "destination":
        # A new target can appear after planning even though there was no old package.
        shutil.rmtree(beta)

    def race(path: Path, target: Path) -> object:
        if target == alpha and path.parent.name.startswith(".hoa-discover-"):
            if fault == "source":
                (beta / "user-note").write_bytes(b"outside edit")
            elif fault == "destination":
                beta.mkdir()
                (beta / "user-note").write_bytes(b"outside placement")
            elif fault == "publish-interrupted":
                rename(path, target)
                raise KeyboardInterrupt("interrupted after publishing replacement")
        if path == beta and fault == "backup-disappeared":
            rename(path, tmp_path / "external-beta")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", race)
    code, out, err = _run_cli(
        "personal",
        "discover",
        "--dest",
        host,
        "--source",
        source,
        "--enable",
        "alpha-cap,beta-cap",
        "--json",
    )
    result = json.loads(out)
    assert result["status"] == (
        "needs-manual-recovery" if fault == "backup-disappeared" else "not-committed"
    ), (out, err)
    assert _tree_hash(alpha) == original_alpha
    if fault == "destination":
        assert code == 2 and "destination appeared concurrently" in result["error"]
        assert (beta / "user-note").read_bytes() == b"outside placement"
    elif fault == "source":
        assert code == 2 and "changed since planning" in result["error"]
        assert (beta / "user-note").read_bytes() == b"outside edit"
    elif fault == "backup-disappeared":
        assert code == 2 and not beta.exists()
        assert _tree_hash(tmp_path / "external-beta") == original_beta
        assert Path(result["recovery_path"]).is_dir()
    else:
        assert code == 130 and _tree_hash(beta) == original_beta
    if fault != "backup-disappeared":
        assert not list(host.glob(".hoa-discover-*"))


@pytest.mark.parametrize("fault", ["locked", "changed", "recreated", "stat-denied"])
def test_rollback_guards_sibling_move_and_preserves_external_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    _personal_json(
        host, "update", "--apply", "--source", source, "--add-capability", "beta-cap"
    )
    beta = host / "beta-cap"
    skill = host / "my-flow" / "SKILL.md"
    original = _manifest(host).read_bytes()
    previous = _tree_hash(beta)
    identity = skill.stat().st_ino
    rename, replace, lstat = Path.rename, Path.replace, Path.lstat

    def race(path: Path, target: Path) -> object:
        if path == beta:
            if fault == "locked":
                raise PermissionError("sibling locked")
            (path / "user-note").write_bytes(b"external edit")
        return rename(path, target)

    def fail_manifest(path: Path, target: Path) -> object:
        if target == _manifest(host):
            beta.mkdir()
            (beta / "user-note").write_bytes(b"external replacement")
            raise OSError("manifest refused")
        return replace(path, target)

    def deny_stat(path: Path, *args: object, **kwargs: object) -> object:
        if path.name == beta.name and path.parent.name.startswith(".hoa-rollback-"):
            raise PermissionError("backup lstat denied")
        return lstat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        if fault == "recreated":
            patch.setattr(Path, "replace", fail_manifest)
        elif fault == "stat-denied":
            patch.setattr(Path, "lstat", deny_stat)
        else:
            patch.setattr(Path, "rename", race)
        rc, out, err = _personal(host, "rollback", "--json")
    result = json.loads(out)
    assert rc == 2 and _manifest(host).read_bytes() == original, (out, err)
    if fault == "recreated":
        assert (
            result["status"] == "needs-manual-recovery"
            and result["error"] == "manifest refused"
        )
        backup = Path(result["recovery_path"]) / beta.name
        assert _tree_hash(backup) == previous
        assert (beta / "user-note").read_bytes() == b"external replacement"
    else:
        assert result["status"] == "not-committed"
        assert skill.stat().st_ino == identity
        assert not list(host.glob(".hoa-rollback-*"))
        if fault == "changed":
            assert "changed since planning" in result["error"]
            assert (beta / "user-note").read_bytes() == b"external edit"
        else:
            assert (
                "sibling locked" if fault == "locked" else "backup lstat denied"
            ) in result["error"]
            assert _tree_hash(beta) == previous


@pytest.mark.parametrize(
    "fault", ["interrupt", "noted-missing", "plain-missing", "permission"]
)
def test_failed_apply_keeps_original_error_and_reports_secondary_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    original = _tree_hash(host)
    replace, cleanup = Path.replace, mutation.remove_tree_readonly_safe
    staging = None

    def abort(path: Path, target: Path) -> object:
        if target == _manifest(host):
            raise OSError("manifest refused")
        return replace(path, target)

    def dispose(path: Path) -> object:
        nonlocal staging
        if not path.name.startswith(".hoa-proposal-"):
            return cleanup(path)
        staging = path
        if fault == "plain-missing":
            cleanup(path)
            raise FileNotFoundError("staging already gone")
        if fault == "interrupt":
            raise KeyboardInterrupt("staging cleanup interrupted")
        error = (
            FileNotFoundError("staging missing")
            if fault == "noted-missing"
            else PermissionError("staging locked")
        )
        error.add_note("permissions could not be restored")
        raise error

    monkeypatch.setattr(Path, "replace", abort)
    monkeypatch.setattr(mutation, "remove_tree_readonly_safe", dispose)
    rc, out, err = _personal(host, "apply", "--file", FIXTURE, "--apply", "--json")
    result = json.loads(out)
    assert (
        rc == 2
        and result["error"] == "manifest refused"
        and result["status"] == "not-committed"
    ), (out, err)
    if fault == "plain-missing":
        assert "cleanup_warnings" not in result and _tree_hash(host) == original
    else:
        assert Path(result["recovery_path"]) == staging and staging.is_dir()
        (warning,) = result["cleanup_warnings"]
        assert (
            "staging cleanup interrupted"
            if fault == "interrupt"
            else "permissions could not be restored"
        ) in warning
        cleanup(staging)
        assert _tree_hash(host) == original


@pytest.mark.parametrize(
    "fault",
    [
        "exit-apply",
        "backup-inspect",
        "backup-denied",
        "staging-cleanup",
        "snapshot-cleanup",
    ],
)
def test_post_commit_failures_keep_the_published_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    _personal_json(
        host, "update", "--apply", "--source", source, "--add-capability", "beta-cap"
    )
    _personal_json(host, "apply", "--file", FIXTURE, "--apply")
    snapshots = host / "my-flow" / ".hoa-snapshots"
    first, second = sorted(snapshots.iterdir())
    apply, open_file, rmtree = mutation.PersonalWrite._apply, Path.open, shutil.rmtree
    retired_backups = set()

    def interrupt_on_return(self: mutation.PersonalWrite) -> None:
        apply(self)
        raise KeyboardInterrupt("after successful apply")

    def inspect(
        path: Path,
        mode: str = "r",
        buffering: int = -1,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> IO[Any]:
        if path.parent in retired_backups:
            if fault == "backup-denied":
                raise PermissionError("backup inspection denied")
            raise KeyboardInterrupt("backup inspection interrupted")
        return open_file(path, mode, buffering, encoding, errors, newline)

    def dispose(
        path: StrPath, ignore_errors: bool = False, onexc: OnExc | None = None
    ) -> None:
        selected = (
            Path(path) == first
            if fault == "snapshot-cleanup"
            else Path(path).name.startswith(".hoa-rollback-")
        )
        if selected:
            raise KeyboardInterrupt("post-commit cleanup interrupted")
        rmtree(path, ignore_errors, onexc=onexc)

    if fault == "exit-apply":
        monkeypatch.setattr(mutation.PersonalWrite, "_apply", interrupt_on_return)
    elif fault.startswith("backup-"):
        replace = Path.replace

        def watch_commit(path: Path, target: Path) -> object:
            result = replace(path, target)
            if target == _manifest(host):
                retired_backups.add(path.parents[1] / "beta-cap")
            return result

        monkeypatch.setattr(Path, "replace", watch_commit)
        monkeypatch.setattr(Path, "open", inspect)
    else:
        monkeypatch.setattr(shutil, "rmtree", dispose)

    rc, out, err = _personal(host, "rollback", "--snapshot", first.name, "--json")
    result = json.loads(out)
    assert rc == (0 if fault == "backup-denied" else 130), (out, err)
    assert result["status"] == "committed-with-cleanup-failure"
    manifest = json.loads(_manifest(host).read_bytes())
    assert (
        manifest["snapshots"] == []
        and manifest["rollbacks"][-1]["snapshot_id"] == first.name
    )
    assert not (host / "beta-cap").exists()
    if fault == "backup-denied":
        assert not second.exists() and "backup inspection denied" in " ".join(
            result["cleanup_warnings"]
        )
    else:
        assert first.exists() and second.exists()  # Ctrl-C must stop cleanup.
    if fault != "snapshot-cleanup":
        (staging,) = host.glob(".hoa-rollback-*")
        assert (staging / "beta-cap" / "SKILL.md").is_file()
        if fault == "exit-apply":
            assert Path(result["recovery_path"]) == staging
            assert "cleanup" in " ".join(result["cleanup_warnings"])
