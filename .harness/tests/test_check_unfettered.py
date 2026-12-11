"""Path-isolation, event-endpoint, shape, and collision CLI tests for check_unfettered.py.

Run: uv run pytest .harness/tests/test_check_unfettered.py
"""
from __future__ import annotations

import sys
import shutil
from pathlib import Path

import pytest

sys.dont_write_bytecode = True

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from _unfettered_fixtures import (  # noqa: E402
    EMAIL_SAMPLE,
    GITHUB_TOKEN,
    commit_all,
    git_text,
    init_repo,
    plumb_commit,
    pr_env,
    push_env,
    run_checker,
    valid_skill,
    write,
)


# --- path isolation --------------------------------------------------------

class TestPathIsolation:
    def test_inside_only_write_passes(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "keep.txt", "keep\n")
        base = commit_all(root)
        write(root, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
        commit_all(root)
        result = run_checker(root, "--base", base)
        assert result.returncode == 0, result.stdout + result.stderr

    def test_outside_only_change_passes(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "keep.txt", "keep\n")
        base = commit_all(root)
        write(root, "other.txt", "other\n")
        commit_all(root)
        result = run_checker(root, "--base", base)
        assert result.returncode == 0, result.stdout + result.stderr

    @pytest.mark.parametrize("action", ["add", "edit", "delete"])
    def test_mixed_inside_write_with_outside_change_fails(self, tmp_path, action):
        root = init_repo(tmp_path)
        write(root, "keep.txt", "keep\n")
        base = commit_all(root)
        if action == "add":
            write(root, "other.txt", "other\n")
            outside = "other.txt"
        elif action == "edit":
            write(root, "keep.txt", "edited\n")
            outside = "keep.txt"
        else:
            (root / "keep.txt").unlink()
            outside = "keep.txt"
        write(root, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
        commit_all(root)
        result = run_checker(root, "--base", base)
        assert result.returncode == 1
        assert "landing-zone write mixed with other paths" in result.stdout
        assert "inside  A unfettered-skills/probe/SKILL.md" in result.stdout
        status = {"add": "A", "edit": "M", "delete": "D"}[action]
        assert f"outside {status} {outside}" in result.stdout

    def test_promotion_delete_inside_add_outside_passes(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/foo/SKILL.md", valid_skill("foo"))
        base = commit_all(root)
        shutil.rmtree(root / "unfettered-skills/foo")
        write(root, "skills/foo/SKILL.md", valid_skill("foo"))
        commit_all(root)
        result = run_checker(root, "--base", base)
        assert result.returncode == 0, result.stdout + result.stderr

    def test_inbound_rename_fails(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "skills/foo/SKILL.md", valid_skill("foo"))
        base = commit_all(root)
        shutil.rmtree(root / "skills/foo")
        write(root, "unfettered-skills/foo/SKILL.md", valid_skill("foo"))
        commit_all(root)
        result = run_checker(root, "--base", base)
        assert result.returncode == 1
        assert "outside D skills/foo/SKILL.md" in result.stdout

    def test_internal_rename_passes(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/foo/SKILL.md", valid_skill("foo"))
        base = commit_all(root)
        shutil.rmtree(root / "unfettered-skills/foo")
        write(root, "unfettered-skills/bar/SKILL.md", valid_skill("bar"))
        commit_all(root)
        result = run_checker(root, "--base", base)
        assert result.returncode == 0, result.stdout + result.stderr

    def test_promotion_with_second_inside_edit_fails(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/foo/SKILL.md", valid_skill("foo"))
        write(root, "unfettered-skills/bar/SKILL.md", valid_skill("bar"))
        base = commit_all(root)
        shutil.rmtree(root / "unfettered-skills/foo")
        write(root, "skills/foo/SKILL.md", valid_skill("foo"))
        write(root, "unfettered-skills/bar/SKILL.md", valid_skill("bar", "edited."))
        commit_all(root)
        result = run_checker(root, "--base", base)
        assert result.returncode == 1
        assert "inside  M unfettered-skills/bar/SKILL.md" in result.stdout
        assert "outside A skills/foo/SKILL.md" in result.stdout

    def test_whitespace_and_lookalike_paths(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "keep.txt", "keep\n")
        base = commit_all(root)
        write(root, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
        write(root, "unfettered-skills/probe/with space.txt", "x\n")
        write(root, "unfettered-skills-extra/x.txt", "x\n")
        write(root, "unfettered-skillsx/y.txt", "x\n")
        commit_all(root)
        result = run_checker(root, "--base", base)
        assert result.returncode == 1
        assert "inside  A unfettered-skills/probe/with space.txt" in result.stdout
        assert "outside A unfettered-skills-extra/x.txt" in result.stdout
        assert "outside A unfettered-skillsx/y.txt" in result.stdout

    def test_newline_path_is_reported_escaped(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "keep.txt", "keep\n")
        base = commit_all(root)
        plumb_commit(root, {
            "unfettered-skills/probe/SKILL.md": valid_skill("probe").encode(),
            "unfettered-skills/probe/evil\nname.txt": b"x\n",
            "outside.txt": b"o\n",
        }, parent=base)
        result = run_checker(root, "--base", base)
        assert result.returncode == 1
        assert r"unfettered-skills/probe/evil\nname.txt" in result.stdout
        assert "outside.txt" in result.stdout


# --- CI event endpoint selection -------------------------------------------

class TestEventEndpoints:
    def test_push_squash_compares_before_to_after(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "keep.txt", "keep\n")
        base = commit_all(root)
        write(root, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
        write(root, "outside.txt", "o\n")
        squash = commit_all(root)
        result = run_checker(root, "--event", env=push_env(base, squash))
        assert result.returncode == 1
        assert "unfettered-skills/probe/SKILL.md" in result.stdout
        assert "outside.txt" in result.stdout

    def test_push_multi_commit_catches_earlier_outside_change(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "keep.txt", "keep\n")
        base = commit_all(root)
        write(root, "outside.txt", "o\n")
        commit_all(root, "first")
        write(root, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
        tip = commit_all(root, "second")
        result = run_checker(root, "--event", env=push_env(base, tip))
        assert result.returncode == 1
        assert "outside.txt" in result.stdout

    def test_push_force_uses_before_not_merge_base(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "keep.txt", "keep\n")
        base = commit_all(root)
        write(root, "gone.txt", "o\n")
        old_tip = commit_all(root, "old")
        git_text(root, "checkout", "--quiet", base)
        write(root, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
        new_tip = commit_all(root, "new")
        result = run_checker(root, "--event", env=push_env(old_tip, new_tip))
        assert result.returncode == 1
        assert "gone.txt" in result.stdout

    def test_push_all_zero_before_uses_empty_tree(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
        tip = commit_all(root)
        result = run_checker(root, "--event", env=push_env("0" * 40, tip))
        assert result.returncode == 0, result.stdout + result.stderr

    def test_push_all_zero_before_still_rejects_mixed(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
        write(root, "outside.txt", "o\n")
        tip = commit_all(root)
        result = run_checker(root, "--event", env=push_env("0" * 40, tip))
        assert result.returncode == 1
        assert "outside.txt" in result.stdout

    def test_push_missing_before_fails_with_sha(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
        tip = commit_all(root)
        missing = "1" * 40
        result = run_checker(root, "--event", env=push_env(missing, tip))
        assert result.returncode == 1
        assert f"commit unavailable: {missing}" in result.stderr

    def test_push_fetches_missing_before_from_origin(self, tmp_path):
        origin = tmp_path / "origin.git"
        origin.mkdir()
        git_text(origin, "init", "--bare", "--quiet", "--template=")
        git_text(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
        git_text(tmp_path, "clone", "--quiet", str(origin), "seed")
        seed = tmp_path / "seed"
        git_text(seed, "config", "user.email", "test@example.invalid")
        git_text(seed, "config", "user.name", "Test")
        write(seed, "keep.txt", "keep\n")
        git_text(seed, "add", "-A")
        git_text(seed, "commit", "--quiet", "-m", "base")
        git_text(seed, "push", "--quiet", "origin", "HEAD:main")
        git_text(origin, "symbolic-ref", "HEAD", "refs/heads/main")
        git_text(tmp_path, "clone", "--quiet", str(origin), "work")
        work = tmp_path / "work"
        write(seed, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
        git_text(seed, "add", "-A")
        git_text(seed, "commit", "--quiet", "-m", "landing")
        missing = git_text(seed, "rev-parse", "HEAD")
        git_text(seed, "push", "--quiet", "origin", "HEAD:main")
        after = git_text(work, "rev-parse", "HEAD")
        result = run_checker(work, "--event", env=push_env(missing, after))
        assert result.returncode == 0, result.stdout + result.stderr

    def test_pr_non_main_branch_compares_merge_base_to_head(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "keep.txt", "keep\n")
        fork = commit_all(root)
        git_text(root, "checkout", "--quiet", "-b", "release")
        write(root, "release-only.txt", "release\n")
        target = commit_all(root, "release change")
        git_text(root, "checkout", "--quiet", fork)
        git_text(root, "checkout", "--quiet", "-b", "feature")
        write(root, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
        head = commit_all(root, "candidate")
        assert target != fork
        result = run_checker(root, "--event", env=pr_env(target, head))
        assert result.returncode == 0, result.stdout + result.stderr

    def test_pr_non_main_branch_mixed_change_fails(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "keep.txt", "keep\n")
        fork = commit_all(root)
        git_text(root, "checkout", "--quiet", "-b", "release")
        write(root, "release-only.txt", "release\n")
        target = commit_all(root, "release change")
        git_text(root, "checkout", "--quiet", fork)
        git_text(root, "checkout", "--quiet", "-b", "feature")
        write(root, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
        write(root, "outside.txt", "o\n")
        head = commit_all(root, "candidate and outside")
        result = run_checker(root, "--event", env=pr_env(target, head))
        assert result.returncode == 1
        assert "outside.txt" in result.stdout
        assert "release-only.txt" not in result.stdout

    def test_pr_snapshot_uses_checked_out_merge_tree(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "keep.txt", "keep\n")
        base = commit_all(root)
        git_text(root, "checkout", "--quiet", "-b", "feature")
        write(root, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
        feature = commit_all(root)
        git_text(root, "checkout", "--quiet", base)
        git_text(root, "merge", "--quiet", "--no-ff", "--no-commit", "feature")
        write(root, "unfettered-skills/probe/secret.txt", "x " + GITHUB_TOKEN + "\n")
        commit_all(root, "merge with secret")
        result = run_checker(root, "--event", env=pr_env(base, feature))
        assert result.returncode == 1
        assert "unfettered-skills/probe/secret.txt:1: github-token" in result.stdout

    def test_pr_missing_ref_fails(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
        head = commit_all(root)
        missing = "1" * 40
        result = run_checker(root, "--event", env=pr_env(missing, head))
        assert result.returncode == 1
        assert f"pull_request base commit unavailable: {missing}" in result.stderr

    def test_manual_dispatch_runs_snapshot_only(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
        commit_all(root)
        env = {"GITHUB_EVENT_NAME": "workflow_dispatch", "PUSH_BEFORE": "1" * 40}
        result = run_checker(root, "--event", env=env)
        assert result.returncode == 0, result.stdout + result.stderr
        write(root, "unfettered-skills/probe/secret.txt", "x " + GITHUB_TOKEN + "\n")
        commit_all(root)
        result = run_checker(root, "--event", env=env)
        assert result.returncode == 1
        assert "github-token" in result.stdout

    def test_push_snapshot_scans_after_tree(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "keep.txt", "keep\n")
        base = commit_all(root)
        write(root, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
        write(root, "unfettered-skills/probe/secret.txt", "x " + GITHUB_TOKEN + "\n")
        after = commit_all(root)
        git_text(root, "checkout", "--quiet", base)
        result = run_checker(root, "--event", env=push_env(base, after))
        assert result.returncode == 1
        assert "unfettered-skills/probe/secret.txt:1: github-token" in result.stdout


# --- shape and collisions --------------------------------------------------

class TestShape:
    def test_absent_tree_passes(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "keep.txt", "keep\n")
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 0, result.stdout + result.stderr

    def test_readme_only_passes(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/README.md", "# Landing zone\n")
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 0, result.stdout + result.stderr

    def test_root_file_other_than_readme_fails(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/NOTES.md", "notes\n")
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 1
        assert "only README.md may sit in the landing root" in result.stdout

    def test_readme_as_symlink_fails(self, tmp_path):
        root = init_repo(tmp_path)
        plumb_commit(root, {
            "unfettered-skills/README.md": ("120000", b"real-readme.md"),
        })
        result = run_checker(root)
        assert result.returncode == 1
        assert "README.md must be a regular file" in result.stdout

    def test_missing_skill_md_fails(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/probe/notes.txt", "notes\n")
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 1
        assert "unfettered-skills/probe: missing SKILL.md" in result.stdout

    def test_empty_candidate_tree_reports_shape_and_path(self, tmp_path):
        root = init_repo(tmp_path)
        plumb_commit(root, {
            "unfettered-skills/" + EMAIL_SAMPLE: {},
        })
        result = run_checker(root)
        assert result.returncode == 1
        lines = result.stdout.splitlines()
        assert any(line.endswith("missing SKILL.md") for line in lines)
        assert any(line.endswith(":1: email") for line in lines)
        assert EMAIL_SAMPLE not in result.stdout + result.stderr

    def test_skill_md_as_symlink_fails(self, tmp_path):
        root = init_repo(tmp_path)
        plumb_commit(root, {
            "unfettered-skills/probe/SKILL.md": ("120000", b"elsewhere/SKILL.md"),
        })
        result = run_checker(root)
        assert result.returncode == 1
        assert "SKILL.md must be a regular file" in result.stdout

    def test_name_directory_mismatch_fails(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/probe/SKILL.md", valid_skill("other"))
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 1
        assert "does not match its directory name" in result.stdout

    @pytest.mark.parametrize("field, line", [
        ("name", 'name: ""'),
        ("name", 'name: "   "'),
        ("name", "name: 123"),
        ("name", "name: [a]"),
        ("description", 'description: ""'),
        ("description", 'description: "  "'),
        ("description", "description: 123"),
    ])
    def test_nonblank_string_fields(self, tmp_path, field, line):
        root = init_repo(tmp_path)
        fields = {"name": "name: probe", "description": "description: ok."}
        fields[field] = line
        text = f"---\n{fields['name']}\n{fields['description']}\n---\n\n# x\n"
        write(root, "unfettered-skills/probe/SKILL.md", text)
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 1
        assert f"{field} must be a nonblank string" in result.stdout

    @pytest.mark.parametrize("field", ["name", "description"])
    def test_missing_field_fails(self, tmp_path, field):
        root = init_repo(tmp_path)
        fields = {"name": "name: probe", "description": "description: ok."}
        del fields[field]
        text = "---\n" + "\n".join(fields.values()) + "\n---\n\n# x\n"
        write(root, "unfettered-skills/probe/SKILL.md", text)
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 1
        assert f"{field} must be a nonblank string" in result.stdout

    def test_invalid_yaml_fails(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/probe/SKILL.md",
              "---\nname: [unclosed\ndescription: ok\n---\n")
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 1
        assert "invalid YAML frontmatter" in result.stdout

    def test_frontmatter_must_be_mapping(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/probe/SKILL.md", "---\n- a\n- b\n---\n")
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 1
        assert "frontmatter must be a YAML mapping" in result.stdout

    @pytest.mark.parametrize("text, expected", [
        ("name: probe\ndescription: ok\n", "missing frontmatter opening"),
        ("---\nname: probe\ndescription: ok\n", "missing frontmatter closing"),
    ])
    def test_missing_delimiters_fail(self, tmp_path, text, expected):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/probe/SKILL.md", text)
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 1
        assert expected in result.stdout

    def test_nested_skill_md_fails(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/probe/SKILL.md", valid_skill("probe"))
        write(root, "unfettered-skills/probe/references/SKILL.md", "nested\n")
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 1
        assert "nested SKILL.md is not allowed" in result.stdout

    def test_extra_frontmatter_passes(self, tmp_path):
        root = init_repo(tmp_path)
        text = ("---\nname: probe\ndescription: probe does one thing.\n"
                "metadata:\n  revision: \"1\"\n---\n\n# probe\n")
        write(root, "unfettered-skills/probe/SKILL.md", text)
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 0, result.stdout + result.stderr

    def test_crlf_frontmatter_passes(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/probe/SKILL.md",
              valid_skill("probe").replace("\n", "\r\n"))
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 0, result.stdout + result.stderr

    def test_bom_frontmatter_passes(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/probe/SKILL.md",
              valid_skill("probe").encode("utf-8-sig"))
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 0, result.stdout + result.stderr


class TestCollisions:
    def test_curated_name_collision_fails(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/foo/SKILL.md", valid_skill("foo"))
        write(root, "skills/engineering/foo/SKILL.md", valid_skill("foo"))
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 1
        assert "name collides with curated skills/engineering/foo" in result.stdout

    def test_hermes_curated_name_collision_fails(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/hermes-foo/SKILL.md", valid_skill("hermes-foo"))
        write(root, "hermes-skills/hermes-foo/SKILL.md", valid_skill("hermes-foo"))
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 1
        assert "name collides with curated hermes-skills/hermes-foo" in result.stdout

    def test_candidate_named_for_a_category_does_not_collide(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/engineering/SKILL.md", valid_skill("engineering"))
        write(root, "skills/engineering/foo/SKILL.md", valid_skill("foo"))
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 0, result.stdout + result.stderr

    def test_retired_name_collision_fails(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, ".harness/retired_skills.toml",
              '[retired.foo]\nreplacement = "skills/bar"\nreason = "test"\n')
        write(root, "unfettered-skills/foo/SKILL.md", valid_skill("foo"))
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 1
        assert "name collides with a retired name" in result.stdout

    def test_collision_reported_on_outside_only_change(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/foo/SKILL.md", valid_skill("foo"))
        base = commit_all(root)
        write(root, "skills/engineering/foo/SKILL.md", valid_skill("foo"))
        commit_all(root)
        result = run_checker(root, "--base", base)
        assert result.returncode == 1
        assert "landing-zone write mixed" not in result.stdout
        assert "name collides with curated skills/engineering/foo" in result.stdout

    def test_empty_curated_tree_still_collides(self, tmp_path):
        root = init_repo(tmp_path)
        plumb_commit(root, {
            "unfettered-skills/foo/SKILL.md": valid_skill("foo").encode(),
            "skills/engineering/foo": {},
        })
        result = run_checker(root)
        assert result.returncode == 1
        assert "name collides with curated skills/engineering/foo" in result.stdout

    def test_curated_gitlink_is_not_a_curated_directory(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "keep.txt", "keep\n")
        seed = commit_all(root)
        plumb_commit(root, {
            "unfettered-skills/foo/SKILL.md": valid_skill("foo").encode(),
            "skills/engineering/foo": ("160000", seed.encode()),
        })
        result = run_checker(root)
        assert result.returncode == 0, result.stdout + result.stderr

    def test_retired_collision_on_outside_only_registry_change(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/foo/SKILL.md", valid_skill("foo"))
        base = commit_all(root)
        write(root, ".harness/retired_skills.toml",
              '[retired.foo]\nreplacement = "skills/bar"\nreason = "test"\n')
        commit_all(root)
        result = run_checker(root, "--base", base)
        assert result.returncode == 1
        assert "name collides with a retired name" in result.stdout

    def test_candidate_free_snapshot_ignores_a_malformed_registry(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "keep.txt", "keep\n")
        write(root, ".harness/retired_skills.toml", "this is not = [ toml\n")
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 0, result.stdout + result.stderr

    def test_malformed_registry_still_fails_with_candidates(self, tmp_path):
        root = init_repo(tmp_path)
        write(root, "unfettered-skills/foo/SKILL.md", valid_skill("foo"))
        write(root, ".harness/retired_skills.toml", "this is not = [ toml\n")
        commit_all(root)
        result = run_checker(root)
        assert result.returncode == 1
        assert "cannot read retired names" in result.stdout
