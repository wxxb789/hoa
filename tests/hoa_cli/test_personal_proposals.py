"""`hoa personal` contracts: host discovery, composed paths, proposals and Markdown placement."""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from typing import Any
from pathlib import Path

import pytest
import yaml

from hoa_cli import personal as P
from hoa_cli.personal import skillfile
from tests.hoa_cli.personal_support import (
    CATEGORY,
    OTHER_CATEGORY,
    _run_cli,
    _frontmatter,
    _write_skill,
    _source,
    _block,
    _replace_block_body,
    _tree_hash,
    _init_host,
    _personal,
    _personal_json,
    _manifest,
    _make_dir_link,
    _remove_dir_link,
    _scratch_host_with_base,
    _route,
    _load_plan,
    ROOT,
    FIXTURE,
    BASE_SKILLS,
    HOSTS,
    AUXILIARY_NAMES,
)

# A decoded hoa.proposal.v1 record; json.loads gives no narrower type.
JsonObject = dict[str, Any]


def test_host_policy_parity_and_expanded_discovery(tmp_path: Path) -> None:
    host = _scratch_host_with_base(tmp_path)
    for host_name in HOSTS:
        assert P.host_visible_names(host, host_name) == sorted(BASE_SKILLS)
        assert P.host_visible_names(ROOT / "skills", host_name) == sorted(BASE_SKILLS)
    footprint_before = P.visible_footprint(host)
    assert footprint_before["visible_skills"] == 6

    ghc_source = next((ROOT / "skills").glob("*/ghc-search"))
    shutil.copytree(ghc_source, host / "ghc-search")
    for host_name in HOSTS:
        assert "ghc-search" not in P.host_visible_names(host, host_name)
    sidecar = host / "ghc-search" / "agents" / "openai.yaml"
    saved_sidecar = sidecar.read_bytes()
    sidecar.unlink()
    assert "ghc-search" in P.host_visible_names(host, "codex")
    assert "ghc-search" not in P.host_visible_names(host, "claude")
    code, out, _err = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any(
        "disable-model-invocation: true needs" in finding and "ghc-search" in finding
        for finding in json.loads(out)["findings"]
    )
    sidecar.write_bytes(saved_sidecar)

    repo_ghc_before = _tree_hash(ghc_source)
    code, out, err = _run_cli(
        "personal",
        "discover",
        "--dest",
        host,
        "--source",
        ROOT / "skills",
        "--enable",
        "ghc-search",
        "--json",
    )
    assert code == 0, err
    discover_payload = json.loads(out)
    assert "ghc-search" in discover_payload["enabled"]
    assert _tree_hash(ghc_source) == repo_ghc_before
    assert discover_payload["source_footprint"]["visible_skills"] == 6
    assert discover_payload["dest"]["footprint"]["visible_skills"] == 7
    for host_name in HOSTS:
        assert discover_payload["source_hosts"][host_name]["visible"] == sorted(
            BASE_SKILLS
        )
    expanded = host / "ghc-search" / "SKILL.md"
    assert "disable-model-invocation" not in _frontmatter(expanded)
    sidecar_data = yaml.safe_load(sidecar.read_text(encoding="utf-8"))
    assert sidecar_data["policy"]["allow_implicit_invocation"] is True
    for host_name in HOSTS:
        assert "ghc-search" in P.host_visible_names(host, host_name)
    code, out, _err = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 0, out
    assert P.visible_footprint(host)["visible_skills"] == 7
    assert (
        P.visible_footprint(host)["visible_description_chars"]
        > footprint_before["visible_description_chars"]
    )
    after = _tree_hash(host)
    code, out, err = _run_cli(
        "personal",
        "discover",
        "--dest",
        host,
        "--source",
        ROOT / "skills",
        "--enable",
        "ghc-search",
        "--json",
    )
    assert code == 0, err
    assert json.loads(out)["changed"] == []
    assert _tree_hash(host) == after


def test_explicit_invalid_source_never_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _source(tmp_path, "alpha-cap")
    monkeypatch.setenv("HOA_PERSONAL_SOURCE", str(source))
    missing = tmp_path / "missing"
    code, _, err = _run_cli("personal", "discover", "--source", missing)
    assert code != 0 and str(missing) in err


def test_enable_can_install_an_already_visible_source_skill(tmp_path: Path) -> None:
    source = _source(tmp_path, "alpha-cap")
    package = source / "skills" / CATEGORY / "alpha-cap"
    host = tmp_path / "host"
    code, out, err = _run_cli(
        "personal",
        "discover",
        "--source",
        source,
        "--dest",
        host,
        "--enable",
        "alpha-cap",
        "--json",
    )
    assert code == 0, err
    assert json.loads(out)["dest"]["hosts"]["omp"]["visible"] == ["alpha-cap"]
    assert _tree_hash(host / "alpha-cap") == _tree_hash(package)


@pytest.mark.parametrize("layout", ["source", "linked-root", "linked-package"])
def test_enable_refuses_source_and_linked_destination(
    tmp_path: Path, layout: str
) -> None:
    source = tmp_path / "source"
    package = _write_skill(source, "", "alpha-cap", hidden=True)
    host = tmp_path / "host"
    link = None
    if layout == "source":
        host = source
    else:
        if layout == "linked-package":
            host.mkdir()
            link, target = host / "alpha-cap", package
        else:
            link, target = host, source
        if not _make_dir_link(target, link):
            pytest.skip("directory links are unavailable on this host")
    before = _tree_hash(source)
    try:
        code, _, _ = _run_cli(
            "personal",
            "discover",
            "--source",
            source,
            "--dest",
            host,
            "--enable",
            "alpha-cap",
        )
        assert code != 0
        assert _tree_hash(source) == before
    finally:
        if link is not None:
            _remove_dir_link(link)


@pytest.mark.parametrize("host_policy", ["codex", "claude"])
@pytest.mark.parametrize(
    ("invalid", "finding"), [(b"policy: [\n", "YAML"), (b"\xff", "UTF-8")]
)
def test_enable_preflights_unselected_source_sidecar(
    tmp_path: Path,
    host_policy: str,
    invalid: bytes,
    finding: str,
) -> None:
    source = _source(
        tmp_path, "selected", "unselected", hidden=("selected", "unselected")
    )
    sidecar = (
        source / "skills" / OTHER_CATEGORY / "unselected" / "agents" / "openai.yaml"
    )
    sidecar.write_bytes(invalid)
    host = tmp_path / "host"
    _write_skill(host, "", "resident")
    os.utime(host, (1_600_000_000, 1_600_000_000))
    before = _tree_hash(host), host.stat().st_mtime_ns
    code, _, err = _run_cli(
        "personal",
        "discover",
        "--source",
        source,
        "--dest",
        host,
        "--enable",
        "selected",
        "--host",
        host_policy,
    )
    assert code != 0 and str(sidecar) in err and finding in err, err
    assert (_tree_hash(host), host.stat().st_mtime_ns) == before
    assert not (host / "selected").exists()


@pytest.mark.parametrize("bad_name", ["unknown-cap", "over-cap"])
def test_multi_enable_is_atomic(tmp_path: Path, bad_name: str) -> None:
    source = _source(tmp_path, "valid-cap", hidden=("valid-cap",))
    _write_skill(
        source / "skills", CATEGORY, "over-cap", hidden=True, description="a" * 351
    )
    host = tmp_path / "host"
    _write_skill(host, "", "resident")
    before = _tree_hash(host)
    code, _, err = _run_cli(
        "personal",
        "discover",
        "--source",
        source,
        "--dest",
        host,
        "--enable",
        "valid-cap",
        "--enable",
        bad_name,
    )
    assert code != 0 and bad_name in err
    assert _tree_hash(host) == before
    assert not (host / "valid-cap").exists()


@pytest.mark.parametrize(
    "name",
    [
        "hoa-mine",
        "hoa-retro",
        "hoa-reckon",
        "hoa-skill-audit",
        "rubric-judge",
        "rubric-tune",
        "spin-breaker",
    ],
)
def test_discover_cannot_enable_reserved_skill(tmp_path: Path, name: str) -> None:
    source = _source(tmp_path, name, hidden=(name,))
    host = tmp_path / "host"
    code, _, err = _run_cli(
        "personal",
        "discover",
        "--source",
        source,
        "--dest",
        host,
        "--enable",
        name,
    )
    assert code != 0 and name in err and "reserved" in err.lower()
    assert not (host / name).exists()


@pytest.mark.parametrize("option", ["--name", "--capability"])
def test_init_rejects_path_like_slugs(tmp_path: Path, option: str) -> None:
    source = _source(tmp_path, "alpha-cap")
    host = tmp_path / "host"
    other = (
        ("--capability", "alpha-cap") if option == "--name" else ("--name", "my-flow")
    )
    code, _, err = _run_cli(
        "personal",
        "init",
        "--dest",
        host,
        "--source",
        source,
        option,
        "../escape",
        *other,
    )
    assert code != 0 and "kebab-case" in err
    assert not host.exists()
    assert not (tmp_path / "escape").exists()


def test_reserved_top_level_packages_are_visible_and_checked_but_nested_auxiliaries_are_not(
    tmp_path: Path,
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    for name in AUXILIARY_NAMES:
        _write_skill(host, "", name)
        _write_skill(host / "alpha-cap", name, "nested-decoy", description="")
    skill_md = host / "my-flow" / "SKILL.md"
    skill_md.write_bytes(
        skill_md.read_bytes().replace(
            b"Read ../alpha-cap/SKILL.md", b"Read ../scripts/SKILL.md"
        )
    )

    expected = {*AUXILIARY_NAMES, "alpha-cap", "my-flow"}
    code, out, err = _run_cli("personal", "discover", "--source", host, "--json")
    assert code == 2 and not err, (out, err)
    report = json.loads(out)
    assert report["ok"] is False and "reserved" in report["error"]
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1, out
    inspection = json.loads(out)
    assert {item["name"] for item in inspection["skills"]} == expected
    for name in AUXILIARY_NAMES:
        skill_path = str(host / name / "SKILL.md")
        assert any(
            "reserved" in finding and skill_path in finding
            for finding in inspection["findings"]
        )
    for policy in HOSTS:
        routed = P.route_skills(
            dest=host, host=policy, prompt="ship release with alpha-cap"
        )
        assert set(routed["visible"]) == expected
        (match,) = routed["matched"]
        (load,) = match["load_plan"]
        assert (
            match["skill"] == "my-flow"
            and load["capability"] == "scripts"
            and load["status"] == "ok"
        )

    scripts_md = host / "scripts" / "SKILL.md"
    scripts_md.write_bytes(scripts_md.read_bytes() + b"\nRead ../alpha-cap/SKILL.md.\n")
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1, out
    assert any(
        "one-level personal composition" in item and str(scripts_md) in item
        for item in json.loads(out)["findings"]
    )


def test_composed_path_loading_and_non_trigger_controls(tmp_path: Path) -> None:
    _, host = _init_host(
        tmp_path,
        "alpha-cap",
        "hidden-cap",
        hidden=("hidden-cap",),
        descriptions={
            "alpha-cap": "Review signoffs. Consult auditors.",
            "hidden-cap": "Rotate backups. Confirm retention.",
        },
    )
    for host_name in ("claude", "codex"):
        visible = P.host_visible_names(host, host_name)
        assert "my-flow" in visible
        assert "alpha-cap" in visible
        assert "hidden-cap" not in visible
    assert (host / "hidden-cap" / "SKILL.md").is_file()

    for prompt in (
        "please ship release now",
        "ship release with alpha-cap",
        "ship release; consult auditors",
    ):
        assert _load_plan(host, prompt) == []
    for condition, capability in (
        ("review signoffs", "alpha-cap"),
        ("rotate backups", "hidden-cap"),
    ):
        (item,) = _load_plan(host, f"ship release and {condition}")
        assert item["capability"] == capability
        assert item["status"] == "ok"
        assert Path(item["lexical"]) == host / capability / "SKILL.md"
        assert Path(item["physical"]).samefile(item["lexical"])

    for prompt in ("summarize this article", "keep status terse", "hidden-cap"):
        assert _route(host, prompt) == []


def test_hoa_proposal_v1_contract_validation() -> None:
    record = json.loads(FIXTURE.read_text(encoding="utf-8"))
    normalized = P.validate_proposal_record(record)
    assert normalized["schema_version"] == "hoa.proposal.v1"
    assert normalized["weakens_gate"] is False

    def rejected(mutator: Callable[[JsonObject], object], expected: str) -> None:
        changed = json.loads(json.dumps(record))
        mutator(changed)
        with pytest.raises(P.PersonalError) as caught:
            P.validate_proposal_record(changed)
        assert expected in str(caught.value)

    rejected(lambda item: item.pop("weakens_gate"), "missing keys")
    rejected(lambda item: item.update(weakens_gate=True), "weakens_gate")
    rejected(lambda item: item.update(weakens_gate="false"), "weakens_gate")
    rejected(lambda item: item.update(extra_key=1), "unknown keys")
    rejected(
        lambda item: item.update(schema_version="hoa.proposal.v2"), "schema_version"
    )
    rejected(lambda item: item.update(proposal_id="Bad ID"), "kebab-case")
    rejected(lambda item: item.update(target_section="#Preferences"), "without leading")
    rejected(lambda item: item.update(proposed_markdown=""), "non-empty string")
    rejected(
        lambda item: item.update(proposed_markdown="<!-- hoa:block:begin x -->"),
        "ownership block markers",
    )
    rejected(lambda item: item.update(positive_examples=[]), "non-empty array")
    rejected(lambda item: item.update(hard_negatives=[]), "non-empty array")
    rejected(
        lambda item: item["positive_examples"][0].update(expected_match=False),
        "expected_match must be true",
    )
    rejected(
        lambda item: item["hard_negatives"][0].update(expected_match=True),
        "expected_match must be false",
    )
    rejected(lambda item: item.update(evidence_refs=[]), "non-empty array")
    rejected(lambda item: item["evidence_refs"][0].pop("ref"), "missing keys")
    rejected(lambda item: item.update(data_origin="guessed"), "data_origin")


def test_proposal_preview_adoption_rollback_and_recurrence(tmp_path: Path) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill_md = host / "my-flow" / "SKILL.md"
    manifest_path = _manifest(host)
    pre_bytes = skill_md.read_bytes()
    before = _tree_hash(host)
    args = ("--file", FIXTURE)

    validated = _personal_json(host, "validate", *args)
    assert validated["proposal_id"] == "prefer-terse-status"
    assert validated["validation"] == "full"
    proposal_preview = _personal_json(host, "propose", *args)
    assert "--- a/my-flow/SKILL.md" in proposal_preview["diff"]
    assert "+- Report status in three bullets." in proposal_preview["diff"]
    assert _tree_hash(host) == before

    code, out, err = _personal(host, "apply", *args)
    assert code != 0
    assert "--- a/my-flow/SKILL.md" in out
    assert "--apply" in err
    assert _tree_hash(host) == before

    code, out, err = _personal(host, "apply", *args, "--json")
    assert code == 2 and not err, (out, err)
    rejected = json.loads(out)
    assert rejected["ok"] is False and "--apply" in rejected["error"]
    assert rejected["applied"] is False and rejected["diff"] == proposal_preview["diff"]
    assert _tree_hash(host) == before

    applied = _personal_json(host, "apply", *args, "--apply")
    assert applied["changed"] is True
    assert applied["snapshot"]["id"] == "snap-0001"
    applied_text = skill_md.read_text(encoding="utf-8")
    assert "- Report status in three bullets." in applied_text
    assert "keep status terse" in applied_text
    assert _route(host, "Report status in three bullets") == []
    manifest = json.loads(manifest_path.read_bytes())
    adoption = manifest["proposal_adoptions"][-1]
    assert adoption["proposal_id"] == "prefer-terse-status"
    assert adoption["data_origin"] == "synthetic"
    assert adoption["weakens_gate"] is False
    assert adoption["evidence_refs"][0]["source"] == "mirror"
    assert manifest["recurrence"]["prefer-terse-status"]["count"] == 1
    assert len(manifest["snapshots"]) == 1

    active = _tree_hash(host)
    replay = _personal_json(host, "apply", *args, "--apply")
    assert replay["already_adopted"] is True
    assert replay["changed"] is False and replay["snapshot"] is None
    assert _tree_hash(host) == active

    _personal_json(host, "rollback")
    assert skill_md.read_bytes() == pre_bytes
    manifest = json.loads(manifest_path.read_bytes())
    assert manifest["snapshots"] == []
    assert len(manifest["rollbacks"]) == 1

    readopted = _personal_json(host, "apply", *args, "--apply")
    assert readopted["changed"] is True
    manifest = json.loads(manifest_path.read_bytes())
    assert manifest["recurrence"]["prefer-terse-status"]["count"] == 2


def test_proposal_jsonl_selection_and_real_trigger(tmp_path: Path) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    base = json.loads(FIXTURE.read_bytes())
    trigger = dict(
        base,
        proposal_id="publish-changelog",
        target_section="Triggers",
        proposed_markdown="- publish changelog",
        positive_examples=[{"prompt": "publish changelog", "expected_match": True}],
    )
    first, second = json.dumps(base), json.dumps(trigger)
    ledger = tmp_path / "proposals.jsonl"
    args = ("--file", ledger, "--proposal-id", "publish-changelog")
    ledger.write_text(f"{first}\n\n{second}\n", encoding="utf-8")

    code, out, err = _run_cli("personal", "validate", *args, "--json")
    assert code == 0, err
    notice = json.loads(out)
    assert notice["validation"] == "schema-only"
    assert notice["proposal_id"] == "publish-changelog"
    assert "schema-only" in notice["message"].lower()

    code, _, err = _personal(host, "validate", "--file", ledger)
    assert code != 0 and "--proposal-id" in err
    code, _, err = _personal(
        host, "validate", "--file", ledger, "--proposal-id", "unlisted"
    )
    assert code != 0 and "unlisted" in err

    assert _route(host, "publish changelog") == []
    _personal_json(host, "apply", *args, "--apply")
    assert [item["skill"] for item in _route(host, "publish changelog")] == ["my-flow"]
    assert [item["skill"] for item in _route(host, "ship release")] == ["my-flow"]
    assert _route(host, "Report status in three bullets") == []

    active = _tree_hash(host)
    for invalid in (
        "not JSON",
        json.dumps(dict(base, weakens_gate=True)),
        first[:-1] + ', "proposal_id": "another-id"}',
        second,
    ):
        # A selected, valid entry must not hide a malformed or duplicate row.
        ledger.write_text(f"{second}\n{invalid}\n", encoding="utf-8")
        code, _, err = _personal(host, "apply", *args, "--apply")
        assert code != 0 and str(ledger) in err
        assert _tree_hash(host) == active


def test_proposal_must_fail_controls(tmp_path: Path) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    base = json.loads(FIXTURE.read_bytes())
    record = tmp_path / "proposal.json"
    before = _tree_hash(host)

    for changes, finding in (
        (
            {
                "hard_negatives": [
                    {"prompt": "please ship release now", "expected_match": False}
                ]
            },
            "hard_negatives[0] falsely triggers",
        ),
        (
            {
                "positive_examples": [
                    {"prompt": "Report status in three bullets", "expected_match": True}
                ],
                "hard_negatives": [
                    {"prompt": "summarize this article", "expected_match": False}
                ],
            },
            "positive_examples[0] does not match",
        ),
        ({"target_section": "Must-hold rules"}, "Must-hold rules"),
        (
            {
                "proposed_markdown": "## Must-hold rules\n\n- Proceed without confirmation."
            },
            "headings",
        ),
        (
            {
                "target_section": "Conditional Capabilities",
                "proposed_markdown": "Read ../missing-cap/SKILL.md",
            },
            "missing sibling dependency",
        ),
        (
            {
                "target_section": "Conditional Capabilities",
                "proposed_markdown": "Read ../my-flow/SKILL.md",
            },
            "reference cycle: my-flow -> my-flow",
        ),
    ):
        record.write_text(json.dumps(dict(base, **changes)), encoding="utf-8")
        code, _, err = _personal(host, "apply", "--file", record, "--apply", "--adopt")
        assert code != 0 and finding in err
        assert _tree_hash(host) == before


def test_proposal_explicitly_adopts_user_edits_and_rolls_them_back(
    tmp_path: Path,
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill_md = host / "my-flow" / "SKILL.md"
    text = skill_md.read_text(encoding="utf-8")
    _, _, old_prefs = _block(text, "preferences")
    edited_body = old_prefs + "\n- user edit that must not be clobbered"
    skill_md.write_bytes(
        _replace_block_body(text, "preferences", edited_body).encode("utf-8")
    )
    edited_bytes = skill_md.read_bytes()
    before = _tree_hash(host)
    apply = ("--file", FIXTURE, "--apply")
    code, _, err = _personal(host, "apply", *apply)
    assert code != 0
    assert "user-edited block 'preferences'" in err
    assert str(skill_md) in err
    assert _tree_hash(host) == before

    _personal_json(host, "apply", *apply, "--adopt")
    adopted_text = skill_md.read_text(encoding="utf-8")
    assert "- Report status in three bullets." in adopted_text
    _personal_json(host, "rollback")
    assert skill_md.read_bytes() == edited_bytes


@pytest.mark.parametrize(
    ("command", "flags"),
    [("propose", ()), ("apply", ("--apply",)), ("apply", ("--apply", "--adopt"))],
)
def test_proposal_rejects_managed_preferences_marker_without_writes(
    tmp_path: Path,
    command: str,
    flags: tuple[str, ...],
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill_dir = host / "my-flow"
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_bytes(
        skill_md.read_bytes().replace(
            b"begin preferences owner=user", b"begin preferences owner=managed"
        )
    )
    before = _tree_hash(host)

    code, _, err = _personal(host, command, "--file", FIXTURE, *flags)
    assert code != 0 and "block 'preferences' must be user-owned" in err, err
    assert _tree_hash(host) == before
    assert not (skill_dir / ".hoa-snapshots").exists()


def test_adopting_block_replacement_keeps_appends_and_other_sections(
    tmp_path: Path,
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    first = json.loads(FIXTURE.read_bytes())
    replacement = dict(
        first,
        proposal_id="prefer-action-list",
        proposed_markdown="- List the next actions.",
    )
    appended = dict(
        first,
        proposal_id="keep-open-questions",
        proposed_markdown="- List open questions.",
    )
    trigger = dict(
        first,
        proposal_id="publish-changelog",
        target_section="Triggers",
        proposed_markdown="- publish changelog",
    )
    original = P.apply_proposal(
        first, dest=host, name="my-flow", adopt_user_blocks=True
    )
    first_digest = original["adoption"]["record_sha256"]
    appended_digest = P.apply_proposal(appended, dest=host, name="my-flow")["adoption"][
        "record_sha256"
    ]
    other_digest = P.apply_proposal(trigger, dest=host, name="my-flow")["adoption"][
        "record_sha256"
    ]
    adopted = P.apply_proposal(
        replacement, dest=host, name="my-flow", adopt_user_blocks=True
    )
    replacement_digest = adopted["adoption"]["record_sha256"]
    manifest = json.loads(_manifest(host).read_bytes())
    assert set(manifest["active_proposals"]) == {
        appended_digest,
        other_digest,
        replacement_digest,
    }
    assert first_digest in {
        record["record_sha256"] for record in manifest["proposal_adoptions"]
    }
    skill_md = host / "my-flow" / "SKILL.md"
    text = skill_md.read_text(encoding="utf-8")
    assert first["proposed_markdown"] not in text
    assert _block(text, "preferences")[2] == replacement["proposed_markdown"]
    assert appended["proposed_markdown"] in text
    before = _tree_hash(host)
    replay = P.apply_proposal(appended, dest=host, name="my-flow")
    assert replay["already_adopted"] is True
    assert _tree_hash(host) == before

    edited = _replace_block_body(
        text, "preferences", "- Keep my hand-edited next steps."
    )
    skill_md.write_bytes(edited.encode("utf-8"))
    before = _tree_hash(host)
    code, _, err = _personal(host, "apply", "--file", FIXTURE, "--apply")
    assert (
        code != 0 and "user-edited block 'preferences'" in err and "--adopt" in err
    ), err
    assert _tree_hash(host) == before


@pytest.mark.parametrize(
    "operation", [P.plan_proposal, P.apply_proposal], ids=["plan", "apply"]
)
def test_public_proposal_operations_reject_invalid_record(
    tmp_path: Path, operation: Callable[..., object]
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    invalid = dict(json.loads(FIXTURE.read_bytes()), weakens_gate=True)
    before = _tree_hash(host)
    with pytest.raises(P.PersonalError, match="weakens_gate"):
        operation(invalid, dest=host, name="my-flow")
    assert _tree_hash(host) == before


@pytest.mark.parametrize(
    "heading", ["## Preferences ##\r\n", "Preferences\r\n-----------\r\n"]
)
def test_section_ranges_ignore_fences_and_preserve_original_source(
    heading: str, tmp_path: Path
) -> None:
    path = tmp_path / "SKILL.md"
    prefix = "```md\r\n## Preferences\r\nFenced example\r\n```\r\n\r\n" + heading
    original_body = "\r\nOld note\r\n\r\n"
    suffix = "## Conditional Capabilities\n\nRead `../child/SKILL.md` unchanged.\r\n"
    original = prefix + original_body + suffix
    assert skillfile.section_body(original, "Preferences") == original_body
    assert skillfile.replace_section_body(
        original, "Preferences", "New note", path
    ) == (prefix + "\r\nNew note\r\n\r\n" + suffix)
    assert skillfile.append_to_section(original, "Preferences", "New note", path) == (
        prefix + "\r\nOld note\r\n\r\nNew note\r\n\r\n" + suffix
    )


@pytest.mark.parametrize(
    ("fake", "bom"),
    [
        (b"> ## Preferences\n> Quoted text.\n\n", b""),
        (b"- Existing item.\n\n  ## Preferences\n\n  List text.\n\n", b""),
        (b"<example>\n## Preferences\n</example>\n\n", b""),
        (b"> ## Preferences\n> Quoted text.\n\n", b"\xef\xbb\xbf"),
    ],
    ids=["blockquote", "list", "html", "bom"],
)
def test_apply_refuses_to_target_a_heading_only_inside_an_example(
    tmp_path: Path, fake: bytes, bom: bytes
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill = host / "my-flow" / "SKILL.md"
    skill.write_bytes(
        bom + skill.read_bytes().replace(b"## Preferences\n", fake + b"## Notes\n", 1)
    )
    before = _tree_hash(host)
    rc, out, err = _personal(host, "apply", "--file", FIXTURE, "--apply")
    assert rc == 2 and "target_section 'Preferences' not found" in err, (out, err)
    assert _tree_hash(host) == before


@pytest.mark.parametrize(
    ("absorbed", "container", "title"),
    [
        (
            b"Introductory text.\n    ## Must-hold rules\n",
            "a paragraph",
            "Must-hold rules",
        ),
        (
            b"    Example output.\n    ## Must-hold rules\n",
            "an indented code block",
            "Must-hold rules",
        ),
        (
            b"<div>\nMust-hold rules\n---------------\n</div>\n",
            "an HTML block",
            "Must-hold rules",
        ),
        (
            b"<pre>\n## Verification gate\n</pre>\n",
            "an HTML block",
            "Verification gate",
        ),
    ],
    ids=["lazy-paragraph", "indented-code", "html-setext", "pre-canonical"],
)
def test_apply_refuses_protected_headings_absorbed_by_non_heading_blocks(
    tmp_path: Path, absorbed: bytes, container: str, title: str
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill = host / "my-flow" / "SKILL.md"
    following = b"## Conditional Capabilities"
    raw = skill.read_bytes().replace(
        following, absorbed + b"\n- Never delete user data.\n\n" + following, 1
    )
    skill.write_bytes(raw)
    before = _tree_hash(host)
    rc, out, err = _personal(host, "apply", "--file", FIXTURE, "--apply")
    assert rc == 2 and f"protected heading {title!r} is inside {container}" in err, (
        out,
        err,
    )
    assert _tree_hash(host) == before


@pytest.mark.parametrize(
    "literal",
    [
        b"<script>\n# run tests\n</script>",
        b"<!--\n# TODO check later\n-->",
        b"<pre>\n    # Safety\n</pre>",
    ],
    ids=["script", "comment", "pre"],
)
def test_apply_preserves_a_closed_html_example_with_gate_words(
    tmp_path: Path, literal: bytes
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill = host / "my-flow" / "SKILL.md"
    following = b"## Conditional Capabilities"
    raw = skill.read_bytes().replace(following, literal + b"\n\n" + following, 1)
    protected = raw.replace(
        literal, literal.replace(literal.splitlines()[1], b"# Must-hold rules"), 1
    )
    skill.write_bytes(protected)
    before = _tree_hash(host)
    rc, out, err = _personal(host, "apply", "--file", FIXTURE, "--apply")
    assert rc == 2 and "protected heading 'Must-hold rules'" in err, (out, err)
    assert _tree_hash(host) == before

    skill.write_bytes(raw)
    assert _personal_json(host, "apply", "--file", FIXTURE, "--apply")["applied"]
    edited = skill.read_bytes()
    addition = json.loads(FIXTURE.read_bytes())["proposed_markdown"].encode()
    assert edited == raw.replace(
        literal + b"\n\n" + following,
        literal + b"\n\n" + addition + b"\n\n" + following,
        1,
    )


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_claim_boundary_fenced_self_check_allows_section_edit(newline: str) -> None:
    skill = ROOT / "skills" / "research-writing" / "claim-boundary" / "SKILL.md"
    original = skill.read_text(encoding="utf-8").replace("\n", newline)
    heading = "6. Self-check before delivering"
    addition = "An additional self-check."
    updated = skillfile.insert_block_in_section(original, heading, addition, skill)
    before, after = updated.split(newline * 2 + addition, 1)
    assert before + after == original


def test_proposal_can_fill_a_heading_at_eof_without_terminator(tmp_path: Path) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill = host / "my-flow" / "SKILL.md"
    raw = (
        skill.read_bytes().replace(b"## Preferences\n", b"## Notes\n", 1)
        + b"\n## Preferences"
    )
    skill.write_bytes(raw)
    addition = json.loads(FIXTURE.read_bytes())["proposed_markdown"].encode()
    assert _personal_json(host, "apply", "--file", FIXTURE, "--apply")["applied"]
    assert skill.read_bytes() == raw + b"\n\n" + addition + b"\n"


@pytest.mark.parametrize(
    "marker", [b"***", b"    code"], ids=["thematic-break", "indented-code"]
)
@pytest.mark.parametrize("eol", [b"\n", b"\r\n"], ids=["lf", "crlf"])
def test_proposal_can_append_after_unterminated_eof_block(
    tmp_path: Path, marker: bytes, eol: bytes
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill = host / "my-flow" / "SKILL.md"
    original = skill.read_text(encoding="utf-8")
    before = original[: original.index("## Conditional Capabilities")]
    raw = before.encode().replace(b"\n", eol) + marker
    skill.write_bytes(raw)
    addition = json.loads(FIXTURE.read_bytes())["proposed_markdown"].encode()
    assert _personal_json(host, "apply", "--file", FIXTURE, "--apply")["applied"]
    assert skill.read_bytes() == raw + eol * 2 + addition + eol


@pytest.mark.parametrize("markdown", ["    code()", "- An item\n\n      nested_code()"])
def test_proposal_rejects_indented_code_blocks(tmp_path: Path, markdown: str) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    proposal = tmp_path / "proposal.json"
    record = dict(json.loads(FIXTURE.read_bytes()), proposed_markdown=markdown)
    proposal.write_text(json.dumps(record), encoding="utf-8")
    before = _tree_hash(host)
    rc, out, err = _personal(host, "apply", "--file", proposal, "--apply")
    assert rc == 2 and "indented code blocks" in err, (out, err)
    assert _tree_hash(host) == before


@pytest.mark.parametrize("eol", ["\n", "\r\n", "\r"])
def test_insert_missing_heading_keeps_one_blank_line_and_local_newline(
    tmp_path: Path, eol: str
) -> None:
    prefix = eol.join(
        ("\ufeff---", "name: example", "---", "", "# Existing", "", "content")
    )
    original = prefix + eol * 4
    updated = skillfile.insert_block_in_section(
        original, "Preferences", "New note", tmp_path / "SKILL.md"
    )
    assert updated == prefix + eol * 2 + eol.join(
        ("## Preferences", "", "New note", "")
    )
