"""Behavior checks for the Personal snapshot ledger and routing interfaces."""

from pathlib import Path

import pytest

from hoa_cli.personal import init_skill, update_skill
from hoa_cli.personal.graph import check_skills_root
from hoa_cli.personal.routing import (
    extract_trigger_terms,
    host_skill_dirs,
    host_visible_names,
    paired_replay,
    prompt_matches_terms,
    visible_footprint,
)
from hoa_cli.personal.skill_tree import _SkillsTree
from hoa_cli.personal.skillfile import (
    MANIFEST_NAME,
    PersonalError,
    load_manifest,
    split_frontmatter,
)
from hoa_cli.personal.snapshots import rollback_skill


def _write_skill(directory: Path, description: str, *, extra: str = "") -> Path:
    directory.mkdir(parents=True)
    entry = directory / "SKILL.md"
    entry.write_text(
        f"---\nname: {directory.name}\ndescription: {description}\n"
        f"{extra}---\n\n# {directory.name}\n",
        encoding="utf-8",
    )
    return entry


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ("description: duplicate\n", "duplicate YAML key 'description'"),
        ("metadata: {revision: '1', revision: '2'}\n", "duplicate YAML key 'revision'"),
        (
            "metadata: {options: [{kind: entry, kind: stage}]}\n",
            "duplicate YAML key 'kind'",
        ),
        ("metadata: {<<: {revision: '1'}}\n", "ambiguous/merge key"),
        ("metadata: {'<<': {revision: '1'}}\n", "ambiguous/merge key"),
        ("metadata: &shared {kind: entry}\n", "anchors and aliases"),
        ("metadata: *shared\n", "anchors and aliases"),
    ],
)
def test_frontmatter_rejects_ambiguous_yaml(tmp_path, extra, message):
    entry = _write_skill(tmp_path / "release", "Release notes", extra=extra)
    with pytest.raises(PersonalError, match=message):
        split_frontmatter(entry.read_text(encoding="utf-8"), entry)
    assert any(
        str(entry) in finding and message in finding
        for finding in check_skills_root(tmp_path)
    )
    assert host_visible_names(tmp_path, "claude") == []


def test_host_discovery_and_visibility_follow_distinct_host_rules(tmp_path):
    root = tmp_path / "skills"
    visible = _write_skill(root / "release", "Publish release notes").parent
    nested = _write_skill(
        visible / "nested",
        "Analyze traces",
        extra="disable-model-invocation: true\n",
    ).parent
    _write_skill(
        root / "handoff",
        "Prepare rollout",
        extra="metadata: {opencode/autoinvoke: false}\n",
    )
    assert set(host_skill_dirs(root, "pi")) == {visible, root / "handoff"}
    assert set(host_skill_dirs(root, "codex")) == {visible, nested, root / "handoff"}
    assert host_visible_names(root, "codex") == ["handoff", "nested", "release"]
    assert host_visible_names(root, "opencode") == ["release"]
    footprint = visible_footprint(root, host="opencode")
    assert footprint["hidden_skills"] == 1
    assert footprint["visible_description_chars"] == len("Publish release notes")


def test_trigger_terms_exclude_template_load_plan_and_comments(tmp_path):
    entry = _write_skill(
        tmp_path / "release",
        "'User-owned personal entry skill release: changelog. Conditionally loads deploy.'",
    )
    text = entry.read_text(encoding="utf-8") + (
        "\n## Triggers\n\n- Coordinate rollout. <!-- internal secret -->\n"
        "\n## Notes\n\n- Backfill history.\n"
    )
    terms = extract_trigger_terms(text)
    assert prompt_matches_terms("Prepare a changelog", terms)
    assert prompt_matches_terms("Coordinate rollout", terms)
    assert not prompt_matches_terms("release deploy internal secret backfill", terms)


def test_replay_applies_candidate_only_and_rejects_unrelated_trigger_regression(
    tmp_path,
):
    target = _write_skill(tmp_path / "release", "Changelog")
    other = _write_skill(tmp_path / "audit", "Audit logs")
    for entry in (target, other):
        (entry.parent / MANIFEST_NAME).write_text("{}", encoding="utf-8")
    baseline = _SkillsTree(tmp_path)
    examples = {
        "positive_examples": [{"prompt": "Prepare rollout", "expected_match": True}],
        "hard_negatives": [{"prompt": "Audit logs", "expected_match": False}],
    }
    text = target.read_text(encoding="utf-8").replace("Changelog", "Rollout")
    candidate = _SkillsTree(tmp_path, overrides={target: text})
    replay = paired_replay(examples, "release", baseline, candidate)
    positive = [case for case in replay["cases"] if case["expected_match"]]
    assert positive and all(
        not case["baseline_match"] and case["candidate"] == {"release": []}
        for case in positive
    )
    regression = _SkillsTree(
        tmp_path,
        overrides={
            target: text,
            other: other.read_text(encoding="utf-8").replace("Audit logs", "Rollout"),
        },
    )
    with pytest.raises(PersonalError, match="unrelated route changed"):
        paired_replay(examples, "release", baseline, regression)


def test_snapshot_rollback_restores_bytes_and_removes_only_recorded_install(tmp_path):
    source, dest = tmp_path / "catalog", tmp_path / "host"
    metadata = (
        "metadata: {revision: '1', kind: entry, areas: software-development, "
        "targets: runtime-agnostic}\n"
    )
    for name in ("alpha-cap", "beta-cap"):
        _write_skill(
            source / "skills" / "engineering" / name, "Bounded workflow", extra=metadata
        )
    init_skill(name="release", dest=dest, source=source, capabilities=["alpha-cap"])
    entry = dest / "release"
    original = (entry / "SKILL.md").read_bytes()
    outcome = update_skill(
        name="release",
        dest=dest,
        source=source,
        apply=True,
        add_capabilities=["beta-cap"],
    )
    snapshot = outcome["snapshot"]["id"]
    beta = dest / "beta-cap"
    unexpected = beta / "user-notes.txt"
    unexpected.write_bytes(b"keep this")
    changed = (entry / "SKILL.md").read_bytes()
    ledger = (entry / MANIFEST_NAME).read_bytes()
    with pytest.raises(
        PersonalError, match="snapshot sibling digest mismatch"
    ) as failed:
        rollback_skill(name="release", dest=dest, snapshot_id=snapshot)
    assert failed.value.personal_write_status.status == "not-committed"
    assert (entry / "SKILL.md").read_bytes() == changed != original
    assert (entry / MANIFEST_NAME).read_bytes() == ledger
    assert unexpected.read_bytes() == b"keep this"

    unexpected.unlink()
    result = rollback_skill(name="release", dest=dest, snapshot_id=snapshot)
    assert result["removed_siblings"] == ["beta-cap"] and not beta.exists()
    assert (entry / "SKILL.md").read_bytes() == original
    assert (dest / "alpha-cap" / "SKILL.md").is_file()
    assert load_manifest(entry)["rollbacks"] == [
        {"snapshot_id": snapshot, "reason": "update"}
    ]
