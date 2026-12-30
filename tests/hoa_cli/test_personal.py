"""`hoa personal` contracts: catalog, init, update, snapshots and graph checks."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from hoa_cli import personal as P
from hoa_cli.personal import mutation
from tests.hoa_cli.personal_support import (
    _run_cli,
    _frontmatter,
    _write_skill,
    _source,
    _block,
    _replace_block_body,
    _sha256_text,
    _tree_hash,
    _init_host,
    _personal,
    _personal_json,
    _manifest,
    _assert_rollback_refused,
    _make_dir_link,
    _remove_dir_link,
    _harness_checks,
    _load_plan,
    ROOT,
    FIXTURE,
    BASE_SKILLS,
    HOSTS,
)


def test_default_lean_catalog_and_checkout_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    visible: dict[str, dict] = {}
    hidden: dict[str, dict] = {}
    for skill_md in sorted((ROOT / "skills").glob("*/*/SKILL.md")):
        fields = _frontmatter(skill_md)
        if fields.get("disable-model-invocation") is True:
            hidden[skill_md.parent.name] = fields
        else:
            visible[skill_md.parent.name] = fields
    assert set(visible) == set(BASE_SKILLS)
    assert len(visible) == 6
    assert len(hidden) == 38
    for name in hidden:
        skill_dir = next((ROOT / "skills").glob(f"*/{name}"))
        sidecar = yaml.safe_load(
            (skill_dir / "agents" / "openai.yaml").read_text(encoding="utf-8")
        )
        assert sidecar["policy"]["allow_implicit_invocation"] is False, name
        assert hidden[name].get("user-invocable") is not False, name
    for name in visible:
        skill_dir = next((ROOT / "skills").glob(f"*/{name}"))
        sidecar_path = skill_dir / "agents" / "openai.yaml"
        if sidecar_path.is_file():
            sidecar = yaml.safe_load(sidecar_path.read_text(encoding="utf-8"))
            policy = sidecar.get("policy") if isinstance(sidecar, dict) else None
            assert not (
                isinstance(policy, dict)
                and policy.get("allow_implicit_invocation") is False
            )

    description_chars = sum(len(fields["description"]) for fields in visible.values())
    assert description_chars < 10013
    monkeypatch.delenv("HOA_PERSONAL_SOURCE", raising=False)
    monkeypatch.chdir(tmp_path)
    code, out, err = _run_cli("personal", "discover", "--json")
    assert code == 0, err
    payload = json.loads(out)
    assert Path(payload["source"]) == (ROOT / "skills").resolve()
    footprint = payload["source_footprint"]
    assert footprint["visible_skills"] == 6
    assert footprint["hidden_skills"] == 38
    assert footprint["visible_description_chars"] == description_chars
    assert footprint["estimated_visible_tokens"] == (description_chars + 3) // 4
    for host in HOSTS:
        assert payload["source_hosts"][host]["visible"] == sorted(BASE_SKILLS)


def test_personal_init_standalone_offline_and_harness_checks(tmp_path: Path) -> None:
    source = _source(tmp_path, "alpha-cap", "beta-cap")
    before = _tree_hash(source)
    host = tmp_path / "host"
    code, out, err = _run_cli(
        "personal",
        "init",
        "--name",
        "my-flow",
        "--dest",
        host,
        "--source",
        source,
        "--capability",
        "alpha-cap",
        "--capability",
        "beta-cap",
        "--trigger",
        "ship release",
        "--preference",
        "keep status terse",
        "--json",
    )
    assert code == 0, err
    payload = json.loads(out)
    assert payload["created"] is True
    skill_dir = host / "my-flow"
    skill_md = skill_dir / "SKILL.md"
    text = skill_md.read_text(encoding="utf-8")
    fields = _frontmatter(skill_md)
    assert fields["name"] == "my-flow"
    assert 0 < len(fields["description"]) <= 350
    assert fields["metadata"]["revision"] == "1"
    assert fields["metadata"]["kind"] == "entry"
    assert "disable-model-invocation" not in fields
    first_link = text.index("Read ../alpha-cap/SKILL.md")
    assert text.index("## Must-hold rules") < first_link
    for capability in ("alpha-cap", "beta-cap"):
        assert (
            f"Read ../{capability}/SKILL.md (relative to this skill's directory) and "
            "follow it. Do not call the Skill tool for it." in text
        )
        assert (host / capability / "SKILL.md").read_bytes() == (
            next(source.glob(f"skills/*/{capability}")) / "SKILL.md"
        ).read_bytes()
    assert (skill_dir / "agents" / "openai.yaml").is_file()
    manifest = json.loads(
        (skill_dir / ".hoa-skill-manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["schema_version"] == "hoa.personal-skill.v1"
    assert manifest["base_refs"] == ["alpha-cap", "beta-cap"]
    assert manifest["blocks"].keys() == {"triggers", "preferences", "capabilities"}
    for block_id in ("triggers", "preferences", "capabilities"):
        owner, marker_hash, body = _block(text, block_id)
        assert owner == manifest["blocks"][block_id]["owner"]
        assert marker_hash == _sha256_text(body)
        assert manifest["blocks"][block_id]["sha256"] == _sha256_text(body)
    assert _tree_hash(source) == before

    code, out, err = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 0, err
    inspection = json.loads(out)
    assert inspection["findings"] == []
    assert inspection["references"]
    assert all(item["status"] == "ok" for item in inspection["references"])
    for item in inspection["references"]:
        assert Path(item["lexical"]).is_file()
        assert Path(item["physical"]).is_file()

    frontmatter_findings, link_errors, graph_violations = _harness_checks(
        tmp_path, host
    )
    assert frontmatter_findings == []
    assert link_errors == []
    assert graph_violations == ()

    before_bytes = {
        rel: (skill_dir / rel).read_bytes()
        for rel in ("SKILL.md", ".hoa-skill-manifest.json", "agents/openai.yaml")
    }
    code, out, err = _run_cli(
        "personal",
        "init",
        "--name",
        "my-flow",
        "--dest",
        host,
        "--source",
        source,
        "--capability",
        "alpha-cap",
        "--capability",
        "beta-cap",
        "--trigger",
        "ship release",
        "--preference",
        "keep status terse",
        "--json",
    )
    assert code == 0, err
    assert json.loads(out)["unchanged"] is True
    for rel, data in before_bytes.items():
        assert (skill_dir / rel).read_bytes() == data

    foreign = host / "taken"
    foreign.mkdir()
    (foreign / "SKILL.md").write_text(
        "---\nname: taken\ndescription: foreign.\n---\n", encoding="utf-8"
    )
    code, _out, err = _run_cli(
        "personal",
        "init",
        "--name",
        "taken",
        "--dest",
        host,
        "--source",
        source,
        "--capability",
        "alpha-cap",
    )
    assert code != 0
    assert "name collision" in err
    assert str(foreign) in err


def test_personal_update_preserves_user_edits_and_is_idempotent(tmp_path: Path) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    skill_dir = host / "my-flow"
    skill_md = skill_dir / "SKILL.md"
    original = skill_md.read_text(encoding="utf-8")
    _, _, old_body = _block(original, "preferences")
    edited_body = "\n" + old_body + "\n\n  - always cite file paths  \n"
    edited_text = _replace_block_body(original, "preferences", edited_body)
    skill_md.write_bytes(edited_text.replace("\n", "\r\n").encode("utf-8"))
    edited_bytes = skill_md.read_bytes()
    manifest_path = skill_dir / ".hoa-skill-manifest.json"
    manifest_before_preview = manifest_path.read_bytes()

    preview = _personal_json(host, "update", "--preview")
    assert preview["applied"] is False
    assert preview["changed"] is True
    assert skill_md.read_bytes() == edited_bytes
    assert manifest_path.read_bytes() == manifest_before_preview

    applied = _personal_json(host, "update", "--apply")
    assert applied["applied"] is True
    assert applied["snapshot"]["id"] == "snap-0001"
    updated_text = skill_md.read_text(encoding="utf-8")
    _, marker_hash, body = _block(updated_text, "preferences")
    assert body == edited_body
    assert marker_hash == _sha256_text(edited_body)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["blocks"]["preferences"]["sha256"] == _sha256_text(edited_body)
    stable_bytes = skill_md.read_bytes()
    assert b"\n" not in stable_bytes.replace(b"\r\n", b"")
    stable_manifest = manifest_path.read_bytes()

    unchanged = _personal_json(host, "update", "--apply")
    assert unchanged["changed"] is False and unchanged["status"] == "unchanged"
    assert skill_md.read_bytes() == stable_bytes
    assert manifest_path.read_bytes() == stable_manifest
    assert len(json.loads(stable_manifest)["snapshots"]) == 1

    source2 = _source(tmp_path / "second", "alpha-cap", "gamma-cap")
    add_gamma = ("--add-capability", "gamma-cap", "--source", source2)
    preview_gamma = _personal_json(host, "update", "--preview", *add_gamma)
    assert "gamma-cap handles its bounded workflow." in preview_gamma["diff"]
    assert "Read ../gamma-cap/SKILL.md" in preview_gamma["diff"]
    assert "Context for gamma-cap adopters" not in preview_gamma["diff"]
    assert skill_md.read_bytes() == stable_bytes
    assert manifest_path.read_bytes() == stable_manifest
    assert not (host / "gamma-cap").exists()

    _personal_json(host, "update", "--apply", *add_gamma)
    assert (host / "gamma-cap" / "SKILL.md").is_file()
    with_gamma = skill_md.read_text(encoding="utf-8")
    assert "Read ../gamma-cap/SKILL.md" in with_gamma
    assert _block(with_gamma, "preferences")[2] == edited_body
    fields = _frontmatter(skill_md)
    assert "gamma-cap" in fields["description"]
    assert "gamma-cap" in fields["metadata"]["summary"]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["base_refs"] == ["alpha-cap", "gamma-cap"]
    assert len(manifest["snapshots"]) == 2
    assert set(manifest["snapshots"][-1]["siblings"]) == {"gamma-cap"}
    _personal_json(host, "rollback")
    assert skill_md.read_bytes() == stable_bytes
    assert not (host / "gamma-cap").exists()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["base_refs"] == ["alpha-cap"]
    assert len(manifest["snapshots"]) == 1
    assert _block(skill_md.read_text(encoding="utf-8"), "preferences")[2] == edited_body

    bad_text = _replace_block_body(
        skill_md.read_text(encoding="utf-8"), "capabilities", "manual managed edit"
    )
    skill_md.write_bytes(bad_text.encode("utf-8"))
    bad_bytes = skill_md.read_bytes()
    code, _out, err = _personal(host, "update", "--apply", "--source", source)
    assert code != 0
    assert "capabilities" in err
    assert "--adopt" in err
    assert skill_md.read_bytes() == bad_bytes
    _personal_json(host, "update", "--apply", "--adopt", "--source", source)
    repaired = skill_md.read_text(encoding="utf-8")
    assert "manual managed edit" not in repaired
    assert "Read ../alpha-cap/SKILL.md" in repaired
    assert _block(repaired, "preferences")[2] == edited_body


@pytest.mark.parametrize("defect", ["malformed-marker", "forged-marker-hash"])
def test_update_rejects_bad_managed_block_without_writes(
    tmp_path: Path, defect: str
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill_md = host / "my-flow" / "SKILL.md"
    text = skill_md.read_text(encoding="utf-8")
    if defect == "malformed-marker":
        text = text.replace("hoa:block:end capabilities", "hoa:block:end unknown")
        expected = "ownership block markers"
    else:
        _, digest, _ = _block(text, "capabilities")
        text = _replace_block_body(
            text, "capabilities", "unsanctioned capability change"
        )
        text = text.replace(digest, _sha256_text("unsanctioned capability change"))
        expected = "--adopt"
    skill_md.write_bytes(text.encode("utf-8"))

    before = _tree_hash(host)
    code, _, err = _personal(host, "update", "--apply")
    assert code != 0 and expected in err
    assert _tree_hash(host) == before


@pytest.mark.parametrize("command", ["update", "apply", "commit"])
@pytest.mark.parametrize(
    ("block", "finding"),
    [
        pytest.param(None, "blocks.capabilities is required", id="missing-block"),
        pytest.param([], "invalid block entry 'capabilities'", id="malformed-block"),
        pytest.param(
            {"owner": "managed"}, "blocks.capabilities.sha256", id="missing-hash"
        ),
        pytest.param(
            {"owner": "managed", "sha256": ""},
            "blocks.capabilities.sha256",
            id="empty-hash",
        ),
    ],
)
def test_changes_reject_invalid_current_managed_block_record(
    tmp_path: Path,
    command: str,
    block: object,
    finding: str,
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill_dir = host / "my-flow"
    skill_md = skill_dir / "SKILL.md"
    original = skill_md.read_text(encoding="utf-8")
    edited = _replace_block_body(
        original, "capabilities", "Keep this manual capability edit."
    )
    skill_md.write_bytes(edited.encode("utf-8"))
    path = _manifest(host)
    valid_manifest = json.loads(path.read_bytes())
    invalid_manifest = json.loads(path.read_bytes())
    if block is None:
        del invalid_manifest["blocks"]["capabilities"]
    else:
        invalid_manifest["blocks"]["capabilities"] = block
    path.write_text(json.dumps(invalid_manifest), encoding="utf-8")
    before = _tree_hash(host)

    if command == "commit":
        with pytest.raises(P.PersonalError, match=re.escape(finding)):
            mutation.run_personal_write(
                host,
                "update",
                lambda operation: mutation.plan_skill_change(
                    operation,
                    skill_dir,
                    invalid_manifest,
                    valid_manifest,
                    "update",
                    skill_text=original,
                ),
            )
    else:
        args = ("--file", FIXTURE, "--adopt") if command == "apply" else ()
        code, _, err = _personal(host, command, "--apply", *args)
        assert code != 0 and finding in err, err

    assert _tree_hash(host) == before
    assert not (skill_dir / ".hoa-snapshots").exists()


def test_commit_rejects_invalid_updated_block_owner_without_writes(
    tmp_path: Path,
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill_dir = host / "my-flow"
    skill_md = skill_dir / "SKILL.md"
    manifest = json.loads(_manifest(host).read_bytes())
    blocks = manifest["blocks"]
    updated = dict(
        manifest,
        blocks={**blocks, "preferences": {**blocks["preferences"], "owner": "managed"}},
    )
    edited = skill_md.read_text(encoding="utf-8").replace(
        "begin preferences owner=user", "begin preferences owner=managed"
    )
    before = _tree_hash(host)

    with pytest.raises(P.PersonalError, match=r"blocks\.preferences\.owner"):
        mutation.run_personal_write(
            host,
            "proposal",
            lambda operation: mutation.plan_skill_change(
                operation,
                skill_dir,
                manifest,
                updated,
                "proposal",
                skill_text=edited,
            ),
        )

    assert _tree_hash(host) == before
    assert not (skill_dir / ".hoa-snapshots").exists()


@pytest.mark.parametrize(
    "fault", ["id", "path", "digest", "state", "sibling", "sibling-record"]
)
def test_rollback_preflights_snapshot_before_writes(tmp_path: Path, fault: str) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    _personal_json(
        host, "update", "--apply", "--add-capability", "beta-cap", "--source", source
    )
    manifest_path = _manifest(host)
    manifest = json.loads(manifest_path.read_bytes())
    (entry,) = manifest["snapshots"]
    if fault == "id":
        entry["id"] = "../snap-0001"
    elif fault == "path":
        entry["absent"].append("../sentinel.txt")
        (host / "sentinel.txt").write_bytes(b"outside the personal skill package")
    elif fault == "digest":
        # A corrupt second payload may never leave a valid first payload restored.
        snapshot_dir = host / "my-flow" / ".hoa-snapshots" / entry["id"]
        (snapshot_dir / "agents" / "openai.yaml").write_bytes(b"corrupt")
    elif fault == "state":
        entry["state"] = None
    elif fault == "sibling":
        (host / "beta-cap" / "notes.txt").write_bytes(b"user work after update")
    else:
        shutil.copytree(host / "beta-cap", host / "unrelated")
        entry["siblings"]["unrelated"] = entry["siblings"]["beta-cap"]
    manifest_path.write_bytes(json.dumps(manifest).encode("utf-8"))

    _assert_rollback_refused(host, "snapshot")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param(("base_refs",), "alpha-cap", id="base-refs-container"),
        pytest.param(("base_refs",), [42], id="base-refs-item"),
        pytest.param(("base_refs",), [], id="base-refs-empty"),
        pytest.param(("blocks",), [], id="blocks-container"),
        pytest.param(("blocks", "capabilities"), [], id="block-record"),
        pytest.param(("blocks", "capabilities", "owner"), "external", id="block-owner"),
        pytest.param(
            ("blocks", "capabilities", "sha256"), "not-a-digest", id="block-hash"
        ),
        pytest.param(
            ("blocks", "capabilities"), {"owner": "managed"}, id="missing-managed-hash"
        ),
        pytest.param(("triggers",), {}, id="triggers-container"),
        pytest.param(("preferences",), [False], id="preferences-item"),
        pytest.param(("active_proposals",), {}, id="active-proposals-container"),
        pytest.param(("active_proposals",), [False], id="active-proposals-item"),
    ],
)
def test_rollback_rejects_malformed_snapshot_state(
    tmp_path: Path,
    field: tuple[str, ...],
    value: object,
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    _personal_json(
        host, "update", "--apply", "--add-capability", "beta-cap", "--source", source
    )
    manifest_path = _manifest(host)
    manifest = json.loads(manifest_path.read_bytes())
    (snapshot,) = manifest["snapshots"]
    state = snapshot["state"]
    for key in field[:-1]:
        state = state[key]
    state[field[-1]] = value
    manifest_path.write_bytes(json.dumps(manifest).encode("utf-8"))

    _assert_rollback_refused(host, "snapshot")


@pytest.mark.parametrize(
    "reference",
    [
        "live-markdown-only",
        "live-base-ref-only",
        "snapshot-base-ref-only",
        "snapshot-markdown-only",
    ],
)
def test_rollback_keeps_sibling_needed_by_another_entry(
    tmp_path: Path, reference: str
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    _personal_json(
        host, "update", "--apply", "--add-capability", "beta-cap", "--source", source
    )
    other = host / "other-flow"
    capabilities = (
        ["alpha-cap"]
        if reference.endswith("markdown-only")
        else ["alpha-cap", "beta-cap"]
    )
    P.init_skill(
        name=other.name,
        dest=host,
        source=source,
        capabilities=capabilities,
        triggers=["ship release"],
    )

    skill_md = other / "SKILL.md"
    if reference.endswith("base-ref-only"):
        skill_md.write_bytes(
            b"\n".join(
                line
                for line in skill_md.read_bytes().split(b"\n")
                if b"../beta-cap/SKILL.md" not in line
            )
        )
        if reference == "snapshot-base-ref-only":
            P.update_skill(
                name=other.name,
                dest=host,
                apply=True,
                adopt=True,
                remove_capabilities=["beta-cap"],
            )
    else:
        note = b"\nRead ../beta-cap/SKILL.md for the additional workflow.\n"
        skill_md.write_bytes(skill_md.read_bytes() + note)
        if reference == "snapshot-markdown-only":
            proposal = dict(json.loads(FIXTURE.read_bytes()), target_skill=other.name)
            P.apply_proposal(proposal, dest=host, name=other.name)
            skill_md.write_bytes(skill_md.read_bytes().replace(note, b""))
    assert not P.check_skills_root(host)
    assert (b"../beta-cap/SKILL.md" in skill_md.read_bytes()) == (
        reference == "live-markdown-only"
    )

    _assert_rollback_refused(host, "beta-cap")


@pytest.mark.parametrize(
    ("link", "target", "reference"),
    [
        pytest.param(
            "beta-notes",
            "beta-cap/references",
            "../beta-notes/notes.md",
            id="subdirectory",
        ),
        pytest.param(
            "portal", ".", "../portal/beta-cap/references/notes.md", id="full-target"
        ),
    ],
)
def test_rollback_keeps_sibling_with_a_historical_reference_into_a_subdirectory(
    tmp_path: Path,
    link: str,
    target: str,
    reference: str,
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    beta = _write_skill(source / "skills", "engineering", "beta-cap")
    docs = beta / "references"
    docs.mkdir()
    (docs / "notes.md").write_text("Capability notes.\n", encoding="utf-8")
    _personal_json(
        host, "update", "--apply", "--add-capability", "beta-cap", "--source", source
    )
    P.init_skill(
        name="other-flow",
        dest=host,
        source=source,
        capabilities=["alpha-cap"],
        triggers=["ship release"],
    )
    alias = host / link
    if not _make_dir_link(host / target, alias):
        pytest.skip("directory links are unavailable on this host")
    try:
        skill_md = host / "other-flow" / "SKILL.md"
        note = f"\nRead {reference} for extra context.\n".encode()
        skill_md.write_bytes(skill_md.read_bytes() + note)
        proposal = dict(json.loads(FIXTURE.read_bytes()), target_skill="other-flow")
        P.apply_proposal(proposal, dest=host, name="other-flow")
        skill_md.write_bytes(skill_md.read_bytes().replace(note, b""))
        assert not P.check_skills_root(host)

        _assert_rollback_refused(
            host, f"rollback snapshot still needs sibling {link!r}"
        )
    finally:
        _remove_dir_link(alias)


@pytest.mark.parametrize(
    ("relative", "invalid", "finding", "remove_sibling"),
    [
        pytest.param(
            "SKILL.md",
            b"\nRead ../missing-cap/SKILL.md for context.\n",
            "missing sibling dependency",
            False,
            id="missing-dependency",
        ),
        pytest.param(
            "SKILL.md",
            b"\nRead ../beta-cap/SKILL.md for context.\n",
            "beta-cap",
            True,
            id="dependency-removed-by-rollback",
        ),
        pytest.param(
            "SKILL.md",
            b"\nRead ../my-flow/.hoa-snapshots/snap-0001/agents/openai.yaml for context.\n",
            "references internal .hoa-snapshots",
            False,
            id="internal-snapshot-dependency",
        ),
        pytest.param(
            "agents/openai.yaml", b"policy: [\n", "invalid YAML", False, id="sidecar"
        ),
    ],
)
def test_rollback_checks_digest_valid_snapshot_in_projected_root(
    tmp_path: Path,
    relative: str,
    invalid: bytes,
    finding: str,
    remove_sibling: bool,
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    if remove_sibling:
        _write_skill(source / "skills", "engineering", "beta-cap")
        _personal_json(
            host,
            "update",
            "--apply",
            "--add-capability",
            "beta-cap",
            "--source",
            source,
        )
    else:
        _personal_json(host, "apply", "--file", FIXTURE, "--apply")
    manifest_path = _manifest(host)
    manifest = json.loads(manifest_path.read_bytes())
    (snapshot,) = manifest["snapshots"]
    payload = host / "my-flow" / ".hoa-snapshots" / snapshot["id"] / relative
    data = payload.read_bytes() + invalid
    payload.write_bytes(data)
    snapshot["files"][relative] = hashlib.sha256(data).hexdigest()
    manifest_path.write_bytes(json.dumps(manifest).encode("utf-8"))
    assert not P.check_skills_root(host)

    _assert_rollback_refused(host, finding)


@pytest.mark.parametrize("through_alias", [False, True])
def test_check_rejects_internal_snapshot_dependencies(
    tmp_path: Path, through_alias: bool
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    _personal_json(host, "apply", "--file", FIXTURE, "--apply")
    snapshot = host / "my-flow" / ".hoa-snapshots" / "snap-0001"
    alias = host / "snapshot-agents"
    if through_alias and not _make_dir_link(snapshot / "agents", alias):
        pytest.skip("directory links are unavailable on this host")
    try:
        target = alias if through_alias else snapshot / "agents"
        ref = f"../{target.relative_to(host).as_posix()}/openai.yaml"
        _write_skill(host, "", "reader", body_extra=f"Read {ref} for context.")
        code, out, err = _run_cli("personal", "check", "--dest", host, "--json")
        assert code == 1, err
        findings = json.loads(out)["findings"]
        assert any(
            ref in finding and "references internal .hoa-snapshots" in finding
            for finding in findings
        )
    finally:
        if through_alias:
            _remove_dir_link(alias)


@pytest.mark.parametrize("defect", ["missing", "invalid", "chain", "traversal"])
def test_add_capability_validates_projected_graph(tmp_path: Path, defect: str) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    skills = source / "skills"
    beta_ref = "../dep/SKILL.md"
    if defect == "traversal":
        beta_ref = "../dep/../../outside/SKILL.md"
    _write_skill(skills, "engineering", "beta-cap", body_extra=f"Read {beta_ref}")
    if defect != "missing":
        _write_skill(
            skills,
            "engineering",
            "dep",
            description="" if defect == "invalid" else None,
        )
    expected = {
        "missing": "missing sibling dependency",
        "invalid": "description must be a non-empty string",
        "chain": "one-level personal composition",
        "traversal": "escapes",
    }[defect]
    before = _tree_hash(host)
    for mode in ("--preview", "--apply"):
        code, _, err = _personal(
            host, "update", mode, "--add-capability", "beta-cap", "--source", source
        )
        assert code != 0 and expected in err
        assert _tree_hash(host) == before
        assert not (host / "beta-cap").exists()


@pytest.mark.parametrize(
    ("dep_in_source", "declared_path", "missing"),
    [
        (True, "SKILL.md", None),
        (False, "SKILL.md", "dep/SKILL.md"),
        (True, "references/required.md", "dep/references/required.md"),
    ],
)
def test_init_stages_a_declared_sibling_only_when_its_file_exists(
    tmp_path: Path, dep_in_source: bool, declared_path: str, missing: str | None
) -> None:
    source = _source(tmp_path, "alpha-cap", *(("dep",) if dep_in_source else ()))
    (next(source.glob("skills/*/alpha-cap")) / "skill-dependencies.toml").write_text(
        f'[[dependencies]]\nskill = "dep"\npath = "{declared_path}"\n', encoding="utf-8"
    )
    host = tmp_path / "host"
    code, out, err = _run_cli(
        "personal", "init", "--name", "my-flow", "--dest", host,
        "--source", source, "--capability", "alpha-cap", "--json",
    )
    if missing is None:
        assert code == 0, err
        assert json.loads(out)["capabilities_closure"] == ["alpha-cap", "dep"]
        assert (host / "dep" / "SKILL.md").is_file()
    else:
        assert code != 0
        assert f"missing from the source catalog: {missing}" in json.loads(out)["error"]
        assert not host.exists()


def test_personal_update_preview_failure_reports_json(tmp_path: Path) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    before = _tree_hash(host)

    code, out, err = _personal(
        host, "update", "--preview", "--remove-capability", "not-installed", "--json"
    )

    assert code == 2 and not err, (out, err)
    report = json.loads(out)
    assert report["ok"] is False
    assert "'not-installed' is not in base_refs" in report["error"]
    assert _tree_hash(host) == before


def test_personal_json_preserves_non_ascii_error_on_cp1252_stdout(
    tmp_path: Path,
) -> None:
    dest = tmp_path / "missing-\u4e2d"
    source = Path(P.__file__).resolve().parents[2]
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "hoa_cli.cli",
            "personal",
            "check",
            "--dest",
            str(dest),
            "--json",
        ],
        env=os.environ | {"PYTHONPATH": str(source), "PYTHONIOENCODING": "cp1252"},
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 2 and not result.stderr, result.stderr
    report = json.loads(result.stdout)
    assert report["ok"] is False and str(dest) in report["error"]


def test_directory_link_requires_matching_lexical_and_physical_closure(
    tmp_path: Path,
) -> None:
    host = tmp_path / "host"
    _write_skill(host, "", "dep")
    outside = tmp_path / "outside"
    user_skill = _write_skill(
        outside,
        "engineering",
        "user-skill",
        body_extra="Read ../dep/SKILL.md (relative to this skill's directory) and follow it.",
    )
    link = host / "user-skill"
    if not _make_dir_link(user_skill, link):
        pytest.skip("directory links are unavailable on this host")
    try:
        code, out, _err = _run_cli("personal", "check", "--dest", host, "--json")
        assert code == 1
        findings = json.loads(out)["findings"]
        lexical = host / "dep" / "SKILL.md"
        physical = outside / "engineering" / "dep" / "SKILL.md"
        assert any(
            "broken sibling closure" in item
            and str(lexical) in item
            and str(physical) in item
            and "exists=True" in item
            and "exists=False" in item
            for item in findings
        ), findings
    finally:
        _remove_dir_link(link)


def test_check_and_route_distinguish_identical_and_diverged_files(
    tmp_path: Path,
) -> None:
    _, physical_root = _init_host(tmp_path / "physical", "alpha-cap")
    host = tmp_path / "host"
    host.mkdir()
    shutil.copytree(physical_root / "alpha-cap", host / "alpha-cap")
    lexical = host / "alpha-cap" / "SKILL.md"
    physical = physical_root / "alpha-cap" / "SKILL.md"
    assert not lexical.samefile(physical)
    link = host / "my-flow"
    if not _make_dir_link(physical_root / "my-flow", link):
        pytest.skip("directory links are unavailable on this host")
    try:
        for status in ("ok-identical", "diverged"):
            if status == "diverged":
                physical.write_bytes(
                    physical.read_bytes() + b"\nPhysical-only notes.\n"
                )
            code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
            assert code == (status == "diverged"), out
            report = json.loads(out)
            assert report["ok"] is (status != "diverged")
            (reference,) = report["references"]
            (load,) = _load_plan(host, "ship release with alpha-cap")
            for reported in (reference, load):
                assert reported["status"] == status
                assert Path(reported["lexical"]) == lexical
                assert Path(reported["physical"]).samefile(physical)
            assert load["lexical_exists"] and load["physical_exists"]
    finally:
        _remove_dir_link(link)
