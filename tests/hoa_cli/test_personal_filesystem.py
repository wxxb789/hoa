"""`hoa personal` contracts: read-only files, links, locks and retries on the host filesystem."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from hoa_cli import personal as P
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
    _make_dir_link,
    _remove_dir_link,
    FIXTURE,
)


def test_rename_with_retry_transient_and_persistent_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hoa_cli.io import rename_with_retry

    src = tmp_path / "src-dir"
    dst = tmp_path / "dst-dir"
    src.mkdir()
    (src / "SKILL.md").write_text("ok\n", encoding="utf-8")

    real_rename = Path.rename
    attempts = 0

    def transient_lock(self: Path, target: Path) -> Path:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise PermissionError(13, "Access is denied (WinError 5)")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", transient_lock)
    rename_with_retry(src, dst, retries=5, retry_delay=0.0)
    assert attempts == 3
    assert not src.exists() and (dst / "SKILL.md").read_text(encoding="utf-8") == "ok\n"

    # Persistent PermissionError exhausts retries and re-raises cleanly.
    src2 = tmp_path / "src-dir-2"
    dst2 = tmp_path / "dst-dir-2"
    src2.mkdir()
    fail_count = 0

    def always_locked(self: Path, target: Path) -> Path:
        nonlocal fail_count
        fail_count += 1
        raise PermissionError(13, "Access is denied (WinError 5)")

    monkeypatch.setattr(Path, "rename", always_locked)
    with pytest.raises(PermissionError, match="WinError 5"):
        rename_with_retry(src2, dst2, retries=3, retry_delay=0.0)
    assert fail_count == 3
    assert src2.exists() and not dst2.exists()


def test_rollback_succeeds_under_transient_rename_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    _personal_json(
        host, "update", "--apply", "--add-capability", "beta-cap", "--source", source
    )

    real_rename = Path.rename
    lock_hits = 0

    def flaky_rename(self: Path, target: Path) -> Path:
        nonlocal lock_hits
        if self.name == "beta-cap" and lock_hits < 2:
            lock_hits += 1
            raise PermissionError(13, "Access is denied (WinError 5)")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", flaky_rename)
    result = P.rollback_skill(name="my-flow", dest=host)
    assert result["removed_siblings"] == ["beta-cap"]
    assert lock_hits == 2
    assert not (host / "beta-cap").exists()
    assert not list(host.glob(".hoa-rollback-*"))


def test_readonly_staged_files_cleanup_across_init_discover_and_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno
    import stat
    from hoa_cli.io import remove_tree_readonly_safe
    from hoa_cli.personal import compose

    source = _source(tmp_path, "alpha-cap")
    ro_src = source / "skills" / "engineering" / "alpha-cap" / "assets" / "readonly.txt"
    ro_src.parent.mkdir(parents=True, exist_ok=True)
    ro_src.write_text("immutable-source-asset\n", encoding="utf-8")
    os.chmod(ro_src, stat.S_IREAD)
    orig_src_mode = stat.S_IMODE(os.lstat(ro_src).st_mode)
    orig_src_bytes = ro_src.read_bytes()

    try:
        # 1) _init_skill: aborted validation path cleans up read-only staged copy completely
        # without altering source permissions/contents or masking the primary PersonalError.
        host_init = tmp_path / "host-init-ro"
        host_init.mkdir()
        with monkeypatch.context() as mp:
            mp.setattr(
                compose,
                "check_skills_root",
                lambda *a, **kw: ["forced init validation failure"],
            )
            with pytest.raises(
                P.PersonalError, match="forced init validation failure"
            ) as exc_init:
                P.init_skill(
                    name="my-flow",
                    dest=host_init,
                    source=source,
                    capabilities=["alpha-cap"],
                    triggers=["ship release"],
                )
            assert not getattr(exc_init.value, "__notes__", [])
        assert not list(host_init.glob(".hoa-init-*"))
        assert stat.S_IMODE(os.lstat(ro_src).st_mode) == orig_src_mode
        assert ro_src.read_bytes() == orig_src_bytes

        # 2) discover_skills: both aborted validation cleanup AND successful replacement
        # backup (.previous) cleanup remove read-only staged files cleanly with no warnings.
        _write_skill(source / "skills", "engineering", "gamma-cap", hidden=True)
        gamma_ro = (
            source / "skills" / "engineering" / "gamma-cap" / "assets" / "ro-gamma.txt"
        )
        gamma_ro.parent.mkdir(parents=True, exist_ok=True)
        gamma_ro.write_text("gamma-readonly\n", encoding="utf-8")
        os.chmod(gamma_ro, stat.S_IREAD)
        orig_gamma_mode = stat.S_IMODE(os.lstat(gamma_ro).st_mode)

        host_disc = tmp_path / "host-disc-ro"
        host_disc.mkdir()
        with monkeypatch.context() as mp:
            mp.setattr(
                compose,
                "check_skills_root",
                lambda *a, **kw: ["forced discover validation failure"],
            )
            with pytest.raises(
                P.PersonalError, match="forced discover validation failure"
            ) as exc_disc:
                P.discover_skills(dest=host_disc, source=source, enable=["gamma-cap"])
            assert not getattr(exc_disc.value, "__notes__", [])
        assert not list(host_disc.glob(".hoa-discover-*"))

        # Pre-seed an existing read-only copy so successful discover moves it into `.previous`
        # and cleans up the `.previous` staging backup containing read-only files.
        shutil.copytree(
            source / "skills" / "engineering" / "gamma-cap", host_disc / "gamma-cap"
        )
        disc_report = P.discover_skills(
            dest=host_disc, source=source, enable=["gamma-cap"]
        )
        assert disc_report["ok"] is True
        assert "cleanup_warnings" not in disc_report
        assert not list(host_disc.glob(".hoa-discover-*"))
        assert stat.S_IMODE(os.lstat(gamma_ro).st_mode) == orig_gamma_mode
        assert gamma_ro.read_text(encoding="utf-8") == "gamma-readonly\n"

        # 3) rollback_snapshot: rolling back an added capability containing read-only files
        # cleans up `.hoa-rollback-*` staging with no cleanup_warnings and preserves rollback guarantees.
        _write_skill(source / "skills", "engineering", "beta-cap")
        beta_ro = (
            source / "skills" / "engineering" / "beta-cap" / "assets" / "ro-beta.txt"
        )
        beta_ro.parent.mkdir(parents=True, exist_ok=True)
        beta_ro.write_text("beta-readonly\n", encoding="utf-8")
        os.chmod(beta_ro, stat.S_IREAD)
        orig_beta_mode = stat.S_IMODE(os.lstat(beta_ro).st_mode)

        host_rb = tmp_path / "host-rb-ro"
        host_rb.mkdir()
        init_ok = P.init_skill(
            name="my-flow",
            dest=host_rb,
            source=source,
            capabilities=["alpha-cap"],
            triggers=["ship release"],
        )
        assert init_ok["ok"] is True
        assert "cleanup_warnings" not in init_ok
        assert not list(host_rb.glob(".hoa-init-*"))

        upd_ok = _personal_json(
            host_rb,
            "update",
            "--apply",
            "--add-capability",
            "beta-cap",
            "--source",
            source,
        )
        assert upd_ok["applied"] is True
        assert (host_rb / "beta-cap" / "assets" / "ro-beta.txt").is_file()

        rb_ok = P.rollback_skill(name="my-flow", dest=host_rb)
        assert rb_ok["ok"] is True
        assert "beta-cap" in rb_ok["removed_siblings"]
        assert "cleanup_warnings" not in rb_ok
        assert not (host_rb / "beta-cap").exists()
        assert not list(host_rb.glob(".hoa-rollback-*"))
        assert stat.S_IMODE(os.lstat(beta_ro).st_mode) == orig_beta_mode
        assert beta_ro.read_text(encoding="utf-8") == "beta-readonly\n"

        # Also verify rollback recovery-path cleanup (when rollback aborts mid-flight with a
        # read-only sibling staged in `.hoa-rollback-*`) restores live state cleanly and removes
        # staging without attaching cleanup failure notes or masking the primary error.
        _personal_json(
            host_rb,
            "update",
            "--apply",
            "--add-capability",
            "beta-cap",
            "--source",
            source,
        )
        assert (host_rb / "beta-cap" / "assets" / "ro-beta.txt").is_file()
        replace = Path.replace

        def fail_manifest(path: Path, target: Path) -> Path:
            if target == _manifest(host_rb):
                raise OSError("forced rollback manifest fail")
            return replace(path, target)

        with monkeypatch.context() as mp:
            mp.setattr(Path, "replace", fail_manifest)
            with pytest.raises(
                OSError, match="forced rollback manifest fail"
            ) as exc_rb:
                P.rollback_skill(name="my-flow", dest=host_rb)
            assert not getattr(exc_rb.value, "__notes__", [])
        assert (host_rb / "beta-cap" / "assets" / "ro-beta.txt").is_file()
        assert not list(host_rb.glob(".hoa-rollback-*"))

        # 4) Boundary, ownership & bounded-retry checks for remove_tree_readonly_safe:
        # - Never traverses or mutates an external read-only file via symlink.
        outside = tmp_path / "outside-ro"
        outside.mkdir()
        outside_file = outside / "protected.txt"
        outside_file.write_text("keep-me-readonly\n", encoding="utf-8")
        os.chmod(outside_file, stat.S_IREAD)
        outside_mode = stat.S_IMODE(os.lstat(outside_file).st_mode)

        staged_tree = tmp_path / "staged-boundary"
        staged_tree.mkdir()
        inner_ro = staged_tree / "inner.txt"
        inner_ro.write_text("staged-only\n", encoding="utf-8")
        os.chmod(inner_ro, stat.S_IREAD)
        try:
            os.symlink(outside, staged_tree / "ext-link", target_is_directory=True)
        except OSError:
            pass
        remove_tree_readonly_safe(staged_tree)
        assert not staged_tree.exists()
        assert outside_file.read_text(encoding="utf-8") == "keep-me-readonly\n"
        assert stat.S_IMODE(os.lstat(outside_file).st_mode) == outside_mode

        # - Hard-linked read-only regular file shared with an external path:
        #   * On Windows: MUST fail closed (st_nlink > 1), refusing chmod so external
        #     permissions & contents remain untouched, and surface PermissionError.
        #   * On POSIX: native shutil.rmtree unlinks the staged directory entry without
        #     chmodding, leaving the external file's permissions & contents untouched.
        ext_hl = outside / "shared-hardlink.txt"
        ext_hl.write_text("shared-immutable-data\n", encoding="utf-8")
        os.chmod(ext_hl, stat.S_IREAD)
        ext_hl_mode = stat.S_IMODE(os.lstat(ext_hl).st_mode)
        ext_hl_attrs = getattr(os.lstat(ext_hl), "st_file_attributes", 0)

        hl_stage = tmp_path / "staged-hardlink"
        hl_stage.mkdir()
        staged_hl = hl_stage / "linked.txt"
        os.link(ext_hl, staged_hl)
        if os.name == "nt":
            with pytest.raises(PermissionError):
                remove_tree_readonly_safe(hl_stage)
            assert staged_hl.exists()
            assert getattr(os.lstat(ext_hl), "st_file_attributes", 0) == ext_hl_attrs
            # Also prove discover_skills surfaces cleanup_warnings rather than mutating ext_hl
            # when an existing installed package contains a hard-linked read-only file.
            host_hl = tmp_path / "host-disc-hl"
            host_hl.mkdir()
            shutil.copytree(
                source / "skills" / "engineering" / "gamma-cap", host_hl / "gamma-cap"
            )
            # Replace installed ro-gamma.txt with a hard link to the source file (same digest,
            # st_nlink == 2) so discover_skills moves it into `.previous` and refuses chmod.
            installed_ro = host_hl / "gamma-cap" / "assets" / "ro-gamma.txt"
            os.chmod(installed_ro, stat.S_IWRITE | stat.S_IREAD)
            installed_ro.unlink()
            os.link(gamma_ro, installed_ro)
            gamma_ro_attrs = getattr(os.lstat(gamma_ro), "st_file_attributes", 0)
            disc_hl = P.discover_skills(
                dest=host_hl, source=source, enable=["gamma-cap"]
            )
            assert disc_hl["ok"] is True
            assert disc_hl.get("cleanup_warnings")
            assert (
                getattr(os.lstat(gamma_ro), "st_file_attributes", 0) == gamma_ro_attrs
            )
            assert stat.S_IMODE(os.lstat(gamma_ro).st_mode) == orig_gamma_mode
            assert gamma_ro.read_text(encoding="utf-8") == "gamma-readonly\n"
        else:
            remove_tree_readonly_safe(hl_stage)
            assert not hl_stage.exists()
        assert stat.S_IMODE(os.lstat(ext_hl).st_mode) == ext_hl_mode
        assert ext_hl.read_text(encoding="utf-8") == "shared-immutable-data\n"

        # - Persistent PermissionError on unlink: bounded attempts, no swallowing,
        #   preserving native error on both POSIX (fd-based rmtree) and Windows.
        locked_tree = tmp_path / "locked-tree"
        locked_tree.mkdir()
        locked_file = locked_tree / "held.txt"
        locked_file.write_text("locked\n", encoding="utf-8")
        real_unlink = os.unlink
        unlink_attempts = 0

        def always_deny_unlink(path: str, *, dir_fd: int | None = None) -> None:
            nonlocal unlink_attempts
            if os.fsdecode(path).endswith("held.txt"):
                unlink_attempts += 1
                raise PermissionError(errno.EACCES, "file held open by another process")
            real_unlink(path, dir_fd=dir_fd)

        with monkeypatch.context() as mp:
            mp.setattr(os, "unlink", always_deny_unlink)
            with pytest.raises(
                PermissionError, match="file held open by another process"
            ) as exc_ul:
                remove_tree_readonly_safe(locked_tree)
            assert exc_ul.value.errno == errno.EACCES
        # Writable file is NOT read-only -> zero chmod retry on Windows, single native attempt on POSIX.
        assert unlink_attempts == 1

        # On Windows, a genuinely read-only exclusively owned file with a persistent lock
        # gets at most ONE recovery retry (2 total unlink attempts: initial + 1 retry).
        if os.name == "nt":
            os.chmod(locked_file, stat.S_IREAD)
            unlink_attempts = 0
            with monkeypatch.context() as mp:
                mp.setattr(os, "unlink", always_deny_unlink)
                with pytest.raises(
                    PermissionError, match="file held open by another process"
                ) as exc_ul_ro:
                    remove_tree_readonly_safe(locked_tree)
                assert exc_ul_ro.value.errno == errno.EACCES
            assert unlink_attempts == 2
            assert bool(
                getattr(os.lstat(locked_file), "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_READONLY", 0)
            )

            # If restoring orig_mode after the failed unlink retry itself fails, keep the
            # primary unlink PermissionError and attach a diagnostic note naming the file
            # without triggering extra unlink retries.
            real_chmod = os.chmod
            chmod_calls = 0

            def fail_restore_chmod(
                path: object, mode: int, *args: object, **kwargs: object
            ) -> None:
                nonlocal chmod_calls
                if os.fsdecode(path).endswith("held.txt"):
                    chmod_calls += 1
                    if chmod_calls == 2:
                        raise PermissionError(errno.EACCES, "restore chmod blocked")
                real_chmod(path, mode, *args, **kwargs)

            unlink_attempts = 0
            with monkeypatch.context() as mp:
                mp.setattr(os, "unlink", always_deny_unlink)
                mp.setattr(os, "chmod", fail_restore_chmod)
                with pytest.raises(
                    PermissionError, match="file held open by another process"
                ) as exc_restore:
                    remove_tree_readonly_safe(locked_tree)
            assert unlink_attempts == 2
            assert chmod_calls == 2
            restore_notes = getattr(exc_restore.value, "__notes__", [])
            assert any(
                "held.txt" in n and "restore chmod blocked" in n for n in restore_notes
            )

            # Windows case-sensitive directory: preserve original ancestor casing during
            # os.lstat() verification and track case-distinct sibling files independently.
            cs_stage = tmp_path / "staged-case-sensitive"
            cs_stage.mkdir()
            cs_enable = subprocess.run(
                ["fsutil", "file", "setCaseSensitiveInfo", str(cs_stage), "enable"],
                capture_output=True,
                text=True,
            )
            if cs_enable.returncode == 0:
                mixed_dir = cs_stage / "MixedCaseAssets"
                mixed_dir.mkdir()
                subprocess.run(
                    [
                        "fsutil",
                        "file",
                        "setCaseSensitiveInfo",
                        str(mixed_dir),
                        "enable",
                    ],
                    capture_output=True,
                    text=True,
                )
                upper_ro = mixed_dir / "Data.txt"
                lower_ro = mixed_dir / "data.txt"
                upper_ro.write_text("upper\n", encoding="utf-8")
                lower_ro.write_text("lower\n", encoding="utf-8")
                os.chmod(upper_ro, stat.S_IREAD)
                os.chmod(lower_ro, stat.S_IREAD)
                assert sorted(p.name for p in mixed_dir.iterdir()) == [
                    "Data.txt",
                    "data.txt",
                ]
                remove_tree_readonly_safe(cs_stage)
                assert not cs_stage.exists()
            else:
                # Even when fsutil cannot enable NTFS case sensitivity (e.g. restricted runner),
                # prove ancestor os.lstat() preserves original mixed casing via strict lstat check.
                mixed_dir = cs_stage / "MixedCaseAssets"
                mixed_dir.mkdir()
                mixed_ro = mixed_dir / "Data.txt"
                mixed_ro.write_text("upper\n", encoding="utf-8")
                os.chmod(mixed_ro, stat.S_IREAD)
                real_lstat = os.lstat

                def strict_case_lstat(
                    path: object, *args: object, **kwargs: object
                ) -> os.stat_result:
                    p_str = os.fsdecode(path)
                    if "mixedcaseassets" in p_str:
                        raise FileNotFoundError(
                            errno.ENOENT, "lowercased ancestor rejected", p_str
                        )
                    return real_lstat(path, *args, **kwargs)

                with monkeypatch.context() as mp:
                    mp.setattr(os, "lstat", strict_case_lstat)
                    remove_tree_readonly_safe(cs_stage)
                assert not cs_stage.exists()

            # Also verify a Windows junction inside staging pointing at an external read-only dir
            # never traverses or mutates the external dir or its read-only files.
            junc_stage = tmp_path / "staged-junction"
            junc_stage.mkdir()
            junc_path = junc_stage / "ext-junc"
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(junc_path), str(outside)],
                check=True,
                capture_output=True,
            )
            remove_tree_readonly_safe(junc_stage)
            assert not junc_stage.exists()
            assert outside_file.read_text(encoding="utf-8") == "keep-me-readonly\n"
            assert stat.S_IMODE(os.lstat(outside_file).st_mode) == outside_mode
        remove_tree_readonly_safe(locked_tree)
        assert not locked_tree.exists()

        # - Persistent PermissionError on rmdir: strictly single attempt (no recursive rmtree retry)
        #   and exact original error propagated.
        locked_dir_tree = tmp_path / "locked-dir-tree"
        locked_subdir = locked_dir_tree / "sub"
        locked_subdir.mkdir(parents=True)
        real_rmdir = os.rmdir
        rmdir_attempts = 0

        def always_deny_rmdir(path: str, *, dir_fd: int | None = None) -> None:
            nonlocal rmdir_attempts
            if os.fsdecode(path).endswith("sub"):
                rmdir_attempts += 1
                raise PermissionError(errno.EACCES, "directory handle locked")
            real_rmdir(path, dir_fd=dir_fd)

        with monkeypatch.context() as mp:
            mp.setattr(os, "rmdir", always_deny_rmdir)
            with pytest.raises(
                PermissionError, match="directory handle locked"
            ) as exc_rd:
                remove_tree_readonly_safe(locked_dir_tree)
            assert exc_rd.value.errno == errno.EACCES
        assert rmdir_attempts == 1
        remove_tree_readonly_safe(locked_dir_tree)
        assert not locked_dir_tree.exists()
    finally:
        # Restore write bits on fixture files so pytest tmp_path teardown always succeeds.
        for ro_path in (
            ro_src,
            source / "skills" / "engineering" / "gamma-cap" / "assets" / "ro-gamma.txt",
            source / "skills" / "engineering" / "beta-cap" / "assets" / "ro-beta.txt",
            tmp_path / "outside-ro" / "protected.txt",
            tmp_path / "outside-ro" / "shared-hardlink.txt",
            tmp_path / "host-disc-ro" / "gamma-cap" / "assets" / "ro-gamma.txt",
            tmp_path / "host-disc-hl" / "gamma-cap" / "assets" / "ro-gamma.txt",
            tmp_path / "host-rb-ro" / "alpha-cap" / "assets" / "readonly.txt",
            tmp_path / "host-rb-ro" / "beta-cap" / "assets" / "ro-beta.txt",
        ):
            if ro_path.exists():
                os.chmod(ro_path, stat.S_IWRITE | stat.S_IREAD)
        # Also clear any read-only leftover staged files under host-disc-hl / staged-hardlink.
        for leftover_root in (tmp_path / "host-disc-hl", tmp_path / "staged-hardlink"):
            if leftover_root.exists():
                for p in leftover_root.rglob("*"):
                    if p.is_file():
                        os.chmod(p, stat.S_IWRITE | stat.S_IREAD)


@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("unrestorable", [False, True])
def test_rollback_recovers_observed_renames_independently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, as_json: bool, unrestorable: bool
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    for name in ("beta-cap", "gamma-cap"):
        _write_skill(source / "skills", "engineering", name)
    _personal_json(
        host,
        "update",
        "--apply",
        "--source",
        source,
        "--add-capability",
        "beta-cap,gamma-cap",
    )
    before = _tree_hash(host)
    manifest = _manifest(host).read_bytes()
    beta = host / "beta-cap"
    gamma = host / "gamma-cap"
    beta_bytes = (beta / "SKILL.md").read_bytes()
    gamma_bytes = (gamma / "SKILL.md").read_bytes()
    real_rename = Path.rename

    def rename(path: Path, target: Path) -> object:
        if target == gamma and unrestorable:
            raise PermissionError("restore gamma denied")
        moved = real_rename(path, target)
        if path == gamma:
            raise KeyboardInterrupt("interrupt after second rename")
        return moved

    monkeypatch.setattr(Path, "rename", rename)
    rc, out, err = _personal(host, "rollback", *(("--json",) if as_json else ()))
    assert rc == 130
    expected = "needs-manual-recovery" if unrestorable else "not-committed"
    assert (beta / "SKILL.md").read_bytes() == beta_bytes
    assert _manifest(host).read_bytes() == manifest
    if as_json:
        payload = json.loads(out)
        assert payload["status"] == expected
        assert payload["error"] == "interrupt after second rename"
    else:
        assert expected in err and "interrupt after second rename" in err
    if unrestorable:
        (backup,) = host.glob(".hoa-rollback-*")
        if as_json:
            assert Path(payload["recovery_path"]) == backup
            assert any(
                "restore gamma denied" in item for item in payload["recovery_errors"]
            )
        else:
            assert str(backup) in err and "restore gamma denied" in err
        assert not gamma.exists()
        assert (backup / gamma.name / "SKILL.md").read_bytes() == gamma_bytes
        assert (backup / ".current" / skillfile.MANIFEST_NAME).read_bytes() == manifest
    else:
        assert _tree_hash(host) == before
        assert not list(host.glob(".hoa-rollback-*"))


def test_rollback_refuses_historical_reference_with_distinct_lexical_and_physical_targets(
    tmp_path: Path,
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    _personal_json(
        host, "update", "--apply", "--source", source, "--add-capability", "beta-cap"
    )
    physical = tmp_path / "other-host"
    P.init_skill(
        name="other-flow",
        dest=physical,
        source=source,
        capabilities=["beta-cap"],
        triggers=["ship release"],
    )
    foreign = physical / "beta-cap" / "SKILL.md"
    foreign.write_bytes(
        foreign.read_bytes() + b"\nDifferent content at the physical target.\n"
    )
    lexical = host / "beta-cap" / "SKILL.md"
    assert lexical.read_bytes() != foreign.read_bytes()
    skill = physical / "other-flow" / "SKILL.md"
    # The kept snapshot is the only referrer to beta from this entry.
    P.update_skill(
        name="other-flow",
        dest=physical,
        apply=True,
        source=source,
        add_capabilities=["alpha-cap"],
    )
    P.update_skill(
        name="other-flow", dest=physical, apply=True, remove_capabilities=["beta-cap"]
    )
    assert b"../beta-cap/SKILL.md" not in skill.read_bytes()
    alias = host / "other-flow"
    if not _make_dir_link(physical / "other-flow", alias):
        pytest.skip("directory links are unavailable on this host")
    try:
        rc, out, err = _personal(host, "rollback", "--json")
        assert rc == 2, (out, err)
        assert json.loads(out)["status"] == "not-committed"
        assert "still needs sibling 'beta-cap'" in json.loads(out)["error"]
        assert lexical.is_file() and foreign.is_file()
    finally:
        _remove_dir_link(alias)


@pytest.mark.parametrize("relative", [False, True])
def test_personal_writes_accept_parent_components_in_dest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: bool
) -> None:
    source = _source(tmp_path, "alpha-cap", "beta-cap", hidden=("beta-cap",))
    cwd = tmp_path / "work"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    host = tmp_path / "host"
    dest = (Path() if relative else cwd) / ".." / host.name
    init = (
        "--source",
        source,
        "--capability",
        "alpha-cap",
        "--trigger",
        "ship release",
    )
    assert _personal_json(dest, "init", *init)["status"] == "committed"
    initial = _tree_hash(host)
    assert _personal_json(dest, "init", *init)["status"] == "unchanged"
    assert _tree_hash(host) == initial
    code, out, err = _run_cli(
        "personal",
        "discover",
        "--source",
        source,
        "--dest",
        dest,
        "--enable",
        "beta-cap",
        "--json",
    )
    assert code == 0, (out, err)
    assert json.loads(out)["status"] == "committed"
    assert (host / "beta-cap" / "SKILL.md").is_file()
    # Use the same noncanonical spelling for a separate, visible update source.
    update_source = _source(tmp_path / "update", "alpha-cap", "gamma-cap")
    assert (
        _personal_json(
            dest,
            "update",
            "--apply",
            "--source",
            update_source,
            "--add-capability",
            "gamma-cap",
        )["status"]
        == "committed"
    )
    assert _personal_json(dest, "rollback")["removed_siblings"] == ["gamma-cap"]
    assert (
        _personal_json(dest, "apply", "--file", FIXTURE, "--apply")["status"]
        == "committed"
    )
    assert json.loads(_manifest(host).read_bytes())["active_proposals"]


def test_linked_destination_is_reported_consistently_by_preview_and_write(
    tmp_path: Path,
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    alias = tmp_path / "linked-root"
    if not _make_dir_link(host, alias):
        pytest.skip("directory links are unavailable on this host")
    try:
        update = ("--source", source, "--add-capability", "beta-cap")
        before = _tree_hash(host)
        preview = _personal_json(alias, "update", "--preview", *update)
        assert _tree_hash(host) == before
        applied = _personal_json(alias, "update", "--apply", *update)
        assert preview["skills_dir"] == applied["skills_dir"] == str(host.resolve())
        assert applied["status"] == "committed"
        proposal = P.plan_proposal(
            json.loads(FIXTURE.read_bytes()), dest=alias, name="my-flow"
        )
        assert proposal["skill_dir"] == host.resolve() / "my-flow"
        assert P.discover_skills(dest=alias, source=source)["dest"]["path"] == str(
            host.resolve()
        )
    finally:
        _remove_dir_link(alias)


@pytest.mark.parametrize("fault", ["live", "candidate"])
def test_executor_rejects_replaced_tracked_file_even_with_identical_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill = host / "my-flow" / "SKILL.md"
    previous = _tree_hash(host)
    rename, replace = Path.rename, Path.replace
    new_inode = None

    def substitute(path: Path, target: Path) -> object:
        nonlocal new_inode
        if path.name == ".new-snapshot":
            changed = (
                skill if fault == "live" else path.with_name(".candidate") / skill.name
            )
            replacement = tmp_path / "replacement"
            replacement.write_bytes(changed.read_bytes())
            new_inode = replacement.stat().st_ino
            replace(replacement, changed)
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", substitute)
    rc, out, err = _personal(host, "apply", "--file", FIXTURE, "--apply", "--json")
    result = json.loads(out)
    assert rc == 2 and result["status"] == "not-committed", (out, err)
    assert ("ownership changed" if fault == "live" else "candidate changed") in result[
        "error"
    ]
    assert _tree_hash(host) == previous
    if fault == "live":
        assert skill.stat().st_ino == new_inode


def test_rollback_continues_tracked_file_recovery_after_first_restore_is_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    _personal_json(host, "apply", "--file", FIXTURE, "--apply")
    skill = host / "my-flow" / "SKILL.md"
    sidecar = skill.parent / "agents" / "openai.yaml"
    original_skill = skill.read_bytes()
    original_sidecar = sidecar.read_bytes()
    edited_sidecar = original_sidecar + b"\n# Operator annotation.\n"
    sidecar.write_bytes(edited_sidecar)
    original_manifest = _manifest(host).read_bytes()
    replace, write = Path.replace, mutation.atomic_write_bytes

    def fail_manifest(path: Path, target: Path) -> object:
        if target == _manifest(host):
            replace(path, target)
            raise OSError("interrupted after manifest replacement")
        return replace(path, target)

    def fail_restore(
        path: Path, data: bytes, *, retries: int = 5, retry_delay: float = 0.02
    ) -> None:
        if path == _manifest(host):
            raise PermissionError("manifest locked on restore")
        if path == sidecar:
            raise PermissionError("sidecar locked on restore")
        write(path, data, retries=retries, retry_delay=retry_delay)

    monkeypatch.setattr(Path, "replace", fail_manifest)
    monkeypatch.setattr(mutation, "atomic_write_bytes", fail_restore)
    rc, out, err = _personal(host, "rollback", "--json")
    result = json.loads(out)
    assert rc == 2 and result["status"] == "needs-manual-recovery", (out, err)
    assert result["error"] == "interrupted after manifest replacement"
    assert "manifest locked" in " ".join(result["recovery_errors"])
    assert "sidecar locked" in " ".join(result["recovery_errors"])
    backup = Path(result["recovery_path"]) / ".current"
    assert (backup / skillfile.MANIFEST_NAME).read_bytes() == original_manifest
    assert (backup / "agents" / sidecar.name).read_bytes() == edited_sidecar
    assert (
        skill.read_bytes() == original_skill
        and sidecar.read_bytes() == original_sidecar
    )


@pytest.mark.parametrize(
    "fault", ["before-mkdir", "after-mkdir", "external-mkdir", "parent-cleanup"]
)
def test_snapshot_parent_recovery_removes_only_owned_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    parent = host / "my-flow" / ".hoa-snapshots"
    before = _tree_hash(host)
    mkdir, rmdir, replace = Path.mkdir, Path.rmdir, Path.replace

    def race(
        path: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False
    ) -> None:
        if path == parent and fault != "parent-cleanup":
            if fault != "before-mkdir":
                mkdir(path, mode, parents, exist_ok)
            if fault == "external-mkdir":
                (path / "user-data").write_bytes(b"external data")
                raise PermissionError("external parent appeared")
            raise KeyboardInterrupt("interrupted while creating parent")
        return mkdir(path, mode, parents, exist_ok)

    def abort_apply(path: Path, target: Path) -> object:
        if target == _manifest(host):
            raise OSError("manifest refused")
        return replace(path, target)

    def interrupt_cleanup(path: Path) -> object:
        if path == parent:
            raise KeyboardInterrupt("parent cleanup interrupted")
        return rmdir(path)

    monkeypatch.setattr(Path, "mkdir", race)
    if fault == "parent-cleanup":
        monkeypatch.setattr(Path, "replace", abort_apply)
        monkeypatch.setattr(Path, "rmdir", interrupt_cleanup)
    rc, out, err = _personal(host, "apply", "--file", FIXTURE, "--apply", "--json")
    result = json.loads(out)
    assert rc == (130 if fault in {"before-mkdir", "after-mkdir"} else 2), (out, err)
    if fault == "before-mkdir":
        assert result["status"] == "not-committed" and not parent.exists()
        assert _tree_hash(host) == before
        assert not list(host.glob(".hoa-proposal-*"))
    else:
        assert result["status"] == "needs-manual-recovery"
        staging = Path(result["recovery_path"])
        assert (staging / ".current" / skillfile.MANIFEST_NAME).is_file()
        expected = (
            "parent cleanup interrupted"
            if fault == "parent-cleanup"
            else "directory ownership is uncertain"
        )
        assert any(
            str(parent) in message and expected in message
            for message in result["recovery_errors"]
        )
        if fault == "external-mkdir":
            assert (parent / "user-data").read_bytes() == b"external data"
        else:
            assert not list(parent.iterdir())


@pytest.mark.parametrize("command", ["update", "rollback"])
def test_locked_first_tracked_file_can_be_retried_without_orphaning_a_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    opts = ("--apply", "--source", source, "--add-capability", "beta-cap")
    if command == "rollback":
        _personal_json(host, "update", *opts)
        opts = ()
    skill = host / "my-flow" / "SKILL.md"
    before = _tree_hash(host)
    replace = Path.replace

    def deny_replace(path: Path, target: Path) -> object:
        if target == skill:
            raise PermissionError("tracked file locked")
        return replace(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", deny_replace)
        rc, out, err = _personal(host, command, *opts, "--json")
    result = json.loads(out)
    assert rc == 2 and result["status"] == "not-committed", (out, err)
    assert "tracked file locked" in result["error"] and _tree_hash(host) == before
    assert not list(host.glob(f".hoa-{command}-*"))
    assert _personal_json(host, command, *opts)["status"] == "committed"


def test_rollback_does_not_change_permissions_through_an_external_hardlink(
    tmp_path: Path,
) -> None:
    import stat

    source, host = _init_host(tmp_path, "alpha-cap")
    beta = _write_skill(source / "skills", "engineering", "beta-cap")
    (beta / "asset.txt").write_bytes(b"outside data")
    _personal_json(
        host, "update", "--apply", "--source", source, "--add-capability", "beta-cap"
    )
    installed = host / "beta-cap" / "asset.txt"
    external = tmp_path / "outside-link"
    os.link(installed, external)
    external.chmod(stat.S_IREAD)
    old_mode = stat.S_IMODE(external.stat().st_mode)
    try:
        result = _personal_json(host, "rollback")
        assert not installed.exists()
        assert external.read_bytes() == b"outside data"
        assert stat.S_IMODE(external.stat().st_mode) == old_mode
        if os.name == "nt":
            assert result["status"] == "committed-with-cleanup-failure"
            (staged,) = host.glob(".hoa-rollback-*")
            assert (staged / "beta-cap" / "asset.txt").samefile(external)
        else:
            assert result["status"] == "committed"
            assert external.stat().st_nlink == 1
    finally:
        external.chmod(stat.S_IWRITE | stat.S_IREAD)
