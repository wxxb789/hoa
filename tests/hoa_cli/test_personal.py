"""Contract tests for the default-lean catalog and `hoa personal ...`"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "hoa.proposal.v1.json"
BASE_SKILLS = (
    "core-design",
    "define-goal",
    "gdd",
    "hoa-skill-create",
    "spec-convergence",
    "verification-probes",
)
HOSTS = ("claude", "omp", "opencode", "pi", "codex")
AUXILIARY_NAMES = ("scripts", "assets", "references", "tests", "agents")

from hoa_cli import personal as P  # noqa: E402
from hoa_cli.cli import main as hoa_main  # noqa: E402
from hoa_cli.personal import skillfile  # noqa: E402


def _run_cli(*args: object) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = hoa_main([str(arg) for arg in args])
    return code, out.getvalue(), err.getvalue()


def _frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert lines[0].strip() == "---", path
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            return yaml.safe_load("\n".join(lines[1:index]))
    raise AssertionError(f"unterminated frontmatter: {path}")


def _write_skill(
    skills_root: Path,
    category: str,
    name: str,
    *,
    hidden: bool = False,
    body_extra: str = "",
    description: str | None = None,
) -> Path:
    directory = skills_root / category / name
    directory.mkdir(parents=True, exist_ok=True)
    flag = "disable-model-invocation: true\n" if hidden else ""
    if description is None:
        description = f"{name} handles its bounded workflow. Context for {name} adopters."
    (directory / "SKILL.md").write_text(
        "---\n"
        f"name: {name}\n"
        f"description: {json.dumps(description)}\n"
        f"{flag}"
        "metadata:\n"
        '  revision: "1"\n'
        '  kind: "entry"\n'
        '  areas: "software-development"\n'
        '  targets: "runtime-agnostic"\n'
        f'  summary: "{name} summary"\n'
        "---\n\n"
        f"# {name}\n\nBody.\n{body_extra}\n",
        encoding="utf-8",
    )
    if hidden:
        sidecar = directory / "agents" / "openai.yaml"
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        sidecar.write_text(
            "policy:\n  allow_implicit_invocation: false\n", encoding="utf-8"
        )
    return directory


def _source(
    tmp_path: Path,
    *names: str,
    hidden: tuple[str, ...] = (),
    descriptions: dict[str, str] | None = None,
) -> Path:
    root = tmp_path / "source"
    skills = root / "skills"
    categories = ("engineering", "productivity")
    for index, name in enumerate(names):
        _write_skill(
            skills,
            categories[index % len(categories)],
            name,
            hidden=name in hidden,
            description=descriptions.get(name) if descriptions else None,
        )
    return root


def _block(text: str, block_id: str) -> tuple[str, str, str]:
    pattern = re.compile(
        rf"<!-- hoa:block:begin {re.escape(block_id)} owner=(user|managed) "
        rf"sha256=([0-9a-f]{{64}}) -->\n(.*?)\n<!-- hoa:block:end {re.escape(block_id)} -->",
        re.DOTALL,
    )
    match = pattern.search(text)
    assert match is not None, f"missing block {block_id!r}"
    return match.group(1), match.group(2), match.group(3)


def _replace_block_body(text: str, block_id: str, new_body: str) -> str:
    pattern = re.compile(
        rf"(<!-- hoa:block:begin {re.escape(block_id)} owner=(?:user|managed) "
        rf"sha256=[0-9a-f]{{64}} -->\n)(.*?)(\n<!-- hoa:block:end {re.escape(block_id)} -->)",
        re.DOTALL,
    )
    match = pattern.search(text)
    assert match is not None, f"missing block {block_id!r}"
    return text[: match.start(2)] + new_body + text[match.end(2) :]


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def _tree_hash(directory: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*")):
        if path.is_file():
            digest.update(path.relative_to(directory).as_posix().encode("utf-8") + b"\0")
            digest.update(path.read_bytes() + b"\0")
    return digest.hexdigest()


def _init_host(
    tmp_path: Path,
    *names: str,
    hidden: tuple[str, ...] = (),
    triggers: tuple[str, ...] = ("ship release",),
    preferences: tuple[str, ...] = ("keep status terse",),
    skill_name: str = "my-flow",
    descriptions: dict[str, str] | None = None,
) -> tuple[Path, Path]:
    source = _source(tmp_path, *names, hidden=hidden, descriptions=descriptions)
    dest = tmp_path / "host"
    args: list[object] = [
        "personal",
        "init",
        "--name",
        skill_name,
        "--dest",
        dest,
        "--source",
        source,
        "--trigger",
        triggers[0],
        "--preference",
        preferences[0],
        "--json",
    ]
    for trigger in triggers[1:]:
        args.extend(["--trigger", trigger])
    for preference in preferences[1:]:
        args.extend(["--preference", preference])
    for name in names:
        args.extend(["--capability", name])
    code, out, err = _run_cli(*args)
    assert code == 0, err
    assert json.loads(out)["ok"]
    return source, dest


def _personal(host: Path, command: str, *args: object) -> tuple[int, str, str]:
    return _run_cli("personal", command, "--dest", host, "--name", "my-flow", *args)


def _personal_json(host: Path, command: str, *args: object) -> dict:
    code, out, err = _personal(host, command, *args, "--json")
    assert code == 0, err
    return json.loads(out)


def _manifest(host: Path) -> Path:
    return host / "my-flow" / ".hoa-skill-manifest.json"


def _assert_rollback_refused(host: Path, finding: str) -> None:
    skill_md = host / "my-flow" / "SKILL.md"
    os.utime(skill_md, (1_600_000_000, 1_600_000_000))
    before = _tree_hash(host)
    mtime = {path: path.stat().st_mtime_ns for path in (host, *host.rglob("*"))}
    code, _, err = _personal(host, "rollback")
    assert code != 0 and finding.casefold() in err.casefold(), err
    assert _tree_hash(host) == before
    assert {path: path.stat().st_mtime_ns for path in (host, *host.rglob("*"))} == mtime


def _make_dir_link(target: Path, link: Path) -> bool:
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        pass
    if os.name == "nt":
        try:
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
            return True
        except (ImportError, OSError):
            return False
    return False


def _remove_dir_link(link: Path) -> None:
    if link.is_symlink():
        link.unlink()
    else:
        try:
            os.rmdir(link)
        except OSError:
            shutil.rmtree(link, ignore_errors=True)


def _harness_checks(tmp_path: Path, host: Path) -> tuple[list[str], list[str], tuple[str, ...]]:
    for path in (
        ROOT / ".harness",
        ROOT / ".harness" / "lib",
        ROOT / ".harness" / "checks",
    ):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
    import check_contract_graph  # type: ignore
    import check_frontmatter  # type: ignore
    import check_skill_links  # type: ignore

    repo = tmp_path / "harness-repo"
    skills = repo / "skills" / "gdd"
    shutil.copytree(host, skills)
    frontmatter_findings = check_frontmatter.check_skill(skills / "my-flow" / "SKILL.md")
    link_errors = check_skill_links.check(repo / "skills")
    graph = check_contract_graph.analyze(repo)
    return frontmatter_findings, link_errors, graph.violations


# --- default-lean catalog -------------------------------------------------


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
            assert not (isinstance(policy, dict) and policy.get("allow_implicit_invocation") is False)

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


def test_generated_docs_and_manifests_reflect_default_lean_state() -> None:
    llms = (ROOT / "llms.txt").read_text(encoding="utf-8")
    for name in BASE_SKILLS:
        assert f"[{name}]" in llms
    for hidden in ("ghc-search", "mechanical-gate-design", "hoa-skill-audit", "spin-breaker"):
        assert f"[{hidden}]" not in llms
    index = (ROOT / "index.md").read_text(encoding="utf-8")
    visible_row = next(line for line in index.splitlines() if line.startswith("| verification-probes |"))
    hidden_row = next(line for line in index.splitlines() if line.startswith("| ghc-search |"))
    assert "| visible |" in visible_row
    assert "| hidden |" in hidden_row
    codex = json.loads((ROOT / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
    for prompt in codex["interface"]["defaultPrompt"]:
        assert any(name in prompt for name in BASE_SKILLS), prompt
        for hidden in ("mechanical-gate-design", "hoa-skill-audit", "ghc-search"):
            assert hidden not in prompt


# --- fresh setup, closure, harness checks ---------------------------------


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
    manifest = json.loads((skill_dir / ".hoa-skill-manifest.json").read_text(encoding="utf-8"))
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

    frontmatter_findings, link_errors, graph_violations = _harness_checks(tmp_path, host)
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
    (foreign / "SKILL.md").write_text("---\nname: taken\ndescription: foreign.\n---\n", encoding="utf-8")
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


# --- update preservation, idempotence, snapshots --------------------------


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

    assert _personal_json(host, "update", "--apply")["changed"] is False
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
def test_update_rejects_bad_managed_block_without_writes(tmp_path: Path, defect: str) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill_md = host / "my-flow" / "SKILL.md"
    text = skill_md.read_text(encoding="utf-8")
    if defect == "malformed-marker":
        text = text.replace("hoa:block:end capabilities", "hoa:block:end unknown")
        expected = "ownership block markers"
    else:
        _, digest, _ = _block(text, "capabilities")
        text = _replace_block_body(text, "capabilities", "unsanctioned capability change")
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
        pytest.param({"owner": "managed"}, "blocks.capabilities.sha256", id="missing-hash"),
        pytest.param({"owner": "managed", "sha256": ""}, "blocks.capabilities.sha256", id="empty-hash"),
    ],
)
def test_changes_reject_invalid_current_managed_block_record(
    tmp_path: Path, command: str, block: object, finding: str,
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill_dir = host / "my-flow"
    skill_md = skill_dir / "SKILL.md"
    original = skill_md.read_text(encoding="utf-8")
    edited = _replace_block_body(original, "capabilities", "Keep this manual capability edit.")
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
            skillfile.commit_skill_change(
                skill_dir, invalid_manifest, valid_manifest, "update", skill_text=original, newline="\n",
            )
    else:
        args = ("--file", FIXTURE, "--adopt") if command == "apply" else ()
        code, _, err = _personal(host, command, "--apply", *args)
        assert code != 0 and finding in err, err

    assert _tree_hash(host) == before
    assert not (skill_dir / ".hoa-snapshots").exists()


def test_commit_rejects_invalid_updated_block_owner_without_writes(tmp_path: Path) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill_dir = host / "my-flow"
    skill_md = skill_dir / "SKILL.md"
    manifest = json.loads(_manifest(host).read_bytes())
    blocks = manifest["blocks"]
    updated = dict(manifest, blocks={**blocks, "preferences": {**blocks["preferences"], "owner": "managed"}})
    edited = skill_md.read_text(encoding="utf-8").replace(
        "begin preferences owner=user", "begin preferences owner=managed"
    )
    before = _tree_hash(host)

    with pytest.raises(P.PersonalError, match=r"blocks\.preferences\.owner"):
        skillfile.commit_skill_change(
            skill_dir, manifest, updated, "proposal", skill_text=edited, newline="\n",
        )

    assert _tree_hash(host) == before
    assert not (skill_dir / ".hoa-snapshots").exists()


@pytest.mark.parametrize("fault", ["id", "path", "digest", "state", "sibling", "sibling-record"])
def test_rollback_preflights_snapshot_before_writes(tmp_path: Path, fault: str) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    _personal_json(host, "update", "--apply", "--add-capability", "beta-cap", "--source", source)
    manifest_path = _manifest(host)
    manifest = json.loads(manifest_path.read_bytes())
    entry, = manifest["snapshots"]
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
        pytest.param(("blocks", "capabilities", "sha256"), "not-a-digest", id="block-hash"),
        pytest.param(("blocks", "capabilities"), {"owner": "managed"}, id="missing-managed-hash"),
        pytest.param(("triggers",), {}, id="triggers-container"),
        pytest.param(("preferences",), [False], id="preferences-item"),
        pytest.param(("active_proposals",), {}, id="active-proposals-container"),
        pytest.param(("active_proposals",), [False], id="active-proposals-item"),
    ],
)
def test_rollback_rejects_malformed_snapshot_state(
    tmp_path: Path, field: tuple[str, ...], value: object,
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    _personal_json(host, "update", "--apply", "--add-capability", "beta-cap", "--source", source)
    manifest_path = _manifest(host)
    manifest = json.loads(manifest_path.read_bytes())
    snapshot, = manifest["snapshots"]
    state = snapshot["state"]
    for key in field[:-1]:
        state = state[key]
    state[field[-1]] = value
    manifest_path.write_bytes(json.dumps(manifest).encode("utf-8"))

    _assert_rollback_refused(host, "snapshot")


@pytest.mark.parametrize(
    "reference", ["live-markdown-only", "live-base-ref-only", "snapshot-base-ref-only", "snapshot-markdown-only"],
)
def test_rollback_keeps_sibling_needed_by_another_entry(tmp_path: Path, reference: str) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    _personal_json(host, "update", "--apply", "--add-capability", "beta-cap", "--source", source)
    other = host / "other-flow"
    capabilities = ["alpha-cap"] if reference.endswith("markdown-only") else ["alpha-cap", "beta-cap"]
    P.init_skill(name=other.name, dest=host, source=source, capabilities=capabilities, triggers=["ship release"])

    skill_md = other / "SKILL.md"
    if reference.endswith("base-ref-only"):
        skill_md.write_bytes(b"\n".join(
            line for line in skill_md.read_bytes().split(b"\n") if b"../beta-cap/SKILL.md" not in line
        ))
        if reference == "snapshot-base-ref-only":
            P.update_skill(name=other.name, dest=host, apply=True, adopt=True, remove_capabilities=["beta-cap"])
    else:
        note = b"\nRead ../beta-cap/SKILL.md for the additional workflow.\n"
        skill_md.write_bytes(skill_md.read_bytes() + note)
        if reference == "snapshot-markdown-only":
            proposal = dict(json.loads(FIXTURE.read_bytes()), target_skill=other.name)
            P.apply_proposal(proposal, dest=host, name=other.name)
            skill_md.write_bytes(skill_md.read_bytes().replace(note, b""))
    assert not P.check_skills_root(host)
    assert (b"../beta-cap/SKILL.md" in skill_md.read_bytes()) == (reference == "live-markdown-only")

    _assert_rollback_refused(host, "beta-cap")


@pytest.mark.parametrize(
    ("link", "target", "reference"),
    [
        pytest.param("beta-notes", "beta-cap/references", "../beta-notes/notes.md", id="subdirectory"),
        pytest.param("portal", ".", "../portal/beta-cap/references/notes.md", id="full-target"),
    ],
)
def test_rollback_keeps_sibling_with_a_historical_reference_into_a_subdirectory(
    tmp_path: Path, link: str, target: str, reference: str,
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    beta = _write_skill(source / "skills", "engineering", "beta-cap")
    docs = beta / "references"
    docs.mkdir()
    (docs / "notes.md").write_text("Capability notes.\n", encoding="utf-8")
    _personal_json(host, "update", "--apply", "--add-capability", "beta-cap", "--source", source)
    P.init_skill(name="other-flow", dest=host, source=source, capabilities=["alpha-cap"], triggers=["ship release"])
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

        _assert_rollback_refused(host, f"rollback snapshot still needs sibling {link!r}")
    finally:
        _remove_dir_link(alias)


@pytest.mark.parametrize(
    ("relative", "invalid", "finding", "remove_sibling"),
    [
        pytest.param(
            "SKILL.md", b"\nRead ../missing-cap/SKILL.md for context.\n", "missing sibling dependency", False,
            id="missing-dependency",
        ),
        pytest.param(
            "SKILL.md", b"\nRead ../beta-cap/SKILL.md for context.\n", "beta-cap", True,
            id="dependency-removed-by-rollback",
        ),
        pytest.param(
            "SKILL.md", b"\nRead ../my-flow/.hoa-snapshots/snap-0001/agents/openai.yaml for context.\n",
            "references internal .hoa-snapshots", False, id="internal-snapshot-dependency",
        ),
        pytest.param("agents/openai.yaml", b"policy: [\n", "invalid YAML", False, id="sidecar"),
    ],
)
def test_rollback_checks_digest_valid_snapshot_in_projected_root(
    tmp_path: Path, relative: str, invalid: bytes, finding: str, remove_sibling: bool,
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    if remove_sibling:
        _write_skill(source / "skills", "engineering", "beta-cap")
        _personal_json(host, "update", "--apply", "--add-capability", "beta-cap", "--source", source)
    else:
        _personal_json(host, "apply", "--file", FIXTURE, "--apply")
    manifest_path = _manifest(host)
    manifest = json.loads(manifest_path.read_bytes())
    snapshot, = manifest["snapshots"]
    payload = host / "my-flow" / ".hoa-snapshots" / snapshot["id"] / relative
    data = payload.read_bytes() + invalid
    payload.write_bytes(data)
    snapshot["files"][relative] = hashlib.sha256(data).hexdigest()
    manifest_path.write_bytes(json.dumps(manifest).encode("utf-8"))
    assert not P.check_skills_root(host)

    _assert_rollback_refused(host, finding)


def test_rollback_projects_away_alias_of_retired_snapshot(tmp_path: Path) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill_md = host / "my-flow" / "SKILL.md"
    original = skill_md.read_bytes()
    _personal_json(host, "apply", "--file", FIXTURE, "--apply")
    retired = skill_md.parent / ".hoa-snapshots" / "snap-0001"
    alias = host / "snapshot-alias"
    if not _make_dir_link(retired, alias):
        pytest.skip("directory links are unavailable on this host")
    try:
        _personal_json(host, "rollback")
        assert skill_md.read_bytes() == original
        assert not retired.exists()
        assert not (alias / "SKILL.md").exists()
    finally:
        _remove_dir_link(alias)


@pytest.mark.parametrize("command", ["update", "apply", "rollback"])
def test_manifest_write_failure_leaves_files_and_snapshots_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    update_args = ("--apply", "--add-capability", "beta-cap", "--source", source)
    args = update_args if command == "update" else ("--file", FIXTURE, "--apply")
    if command == "rollback":
        _personal_json(host, "update", *update_args)
        args = ("--snapshot", "snap-0001")

    def fail_manifest(*_args, **_kwargs) -> None:
        raise OSError("simulated manifest write failure")

    before = _tree_hash(host)
    monkeypatch.setattr(skillfile, "save_manifest", fail_manifest)
    code, _, err = _personal(host, command, *args)
    assert code != 0 and "simulated manifest write failure" in err
    assert _tree_hash(host) == before
    if command == "update":
        assert not (host / "beta-cap").exists()


# --- graph and visibility fail-closed checks ------------------------------


@pytest.mark.parametrize("through_alias", [False, True])
def test_check_rejects_internal_snapshot_dependencies(tmp_path: Path, through_alias: bool) -> None:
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
        assert any(ref in finding and "references internal .hoa-snapshots" in finding for finding in findings)
    finally:
        if through_alias:
            _remove_dir_link(alias)


def test_graph_fail_closed_collisions_cycles_missing_and_visibility(tmp_path: Path) -> None:
    source = _source(tmp_path, "alpha-cap", "hidden-cap", hidden=("hidden-cap",))
    host = tmp_path / "host"
    code, _out, err = _run_cli(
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
    )
    assert code == 0, err
    skill_md = host / "my-flow" / "SKILL.md"
    original = skill_md.read_bytes()

    missing_text = original.decode("utf-8") + (
        "\nRead ../missing-cap/SKILL.md (relative to this skill's directory) and "
        "follow it. Do not call the Skill tool for it.\n"
    )
    skill_md.write_bytes(missing_text.encode("utf-8"))
    code, out, _err = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    findings = json.loads(out)["findings"]
    assert any(
        "missing sibling dependency" in item
        and "missing-cap/SKILL.md" in item
        and str(skill_md) in item
        for item in findings
    ), findings
    skill_md.write_bytes(original)

    _write_skill(host, "engineering", "cycle-a", body_extra="Read ../cycle-b/SKILL.md")
    _write_skill(host, "engineering", "cycle-b", body_extra="Read ../cycle-a/SKILL.md")
    code, out, _err = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    findings = json.loads(out)["findings"]
    assert any(
        "reference cycle: cycle-a -> cycle-b -> cycle-a" in item for item in findings
    ), findings
    shutil.rmtree(host / "engineering")

    nested = _write_skill(host, "engineering", "duplicate", body_extra="")
    nested_skill = (nested / "SKILL.md").read_text(encoding="utf-8").replace(
        "name: duplicate", "name: my-flow"
    )
    (nested / "SKILL.md").write_text(nested_skill, encoding="utf-8")
    nested2 = host / "sub" / "my-flow"
    nested2.mkdir(parents=True)
    (nested2 / "SKILL.md").write_text(
        (host / "my-flow" / "SKILL.md").read_text(encoding="utf-8"), encoding="utf-8"
    )
    code, out, _err = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    findings = json.loads(out)["findings"]
    assert any(
        "name collision" in item
        and (host / "my-flow" / "SKILL.md").as_posix() in item
        and (nested2 / "SKILL.md").as_posix() in item
        for item in findings
    ), findings
    assert any(
        "name collision: frontmatter name" in item and (nested / "SKILL.md").as_posix() in item
        for item in findings
    ), findings
    shutil.rmtree(host / "sub")
    shutil.rmtree(host / "engineering")

    hidden_dir = next(source.glob("skills/*/hidden-cap"))
    shutil.copytree(hidden_dir, host / "hidden-cap")
    code, _out, err = _run_cli("personal", "check", "--dest", host)
    assert code == 0, err
    (host / "hidden-cap" / "agents" / "openai.yaml").unlink()
    code, out, _err = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    findings = json.loads(out)["findings"]
    assert any(
        "disable-model-invocation: true needs" in item
        and str(host / "hidden-cap" / "agents" / "openai.yaml") in item
        for item in findings
    ), findings
    assert "hidden-cap" in P.host_visible_names(host, "codex")
    assert "hidden-cap" not in P.host_visible_names(host, "claude")
    (host / "hidden-cap" / "agents" / "openai.yaml").write_text(
        "policy:\n  allow_implicit_invocation: false\n", encoding="utf-8"
    )
    assert _run_cli("personal", "check", "--dest", host)[0] == 0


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
            skills, "engineering", "dep",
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
        code, _, err = _personal(host, "update", mode, "--add-capability", "beta-cap", "--source", source)
        assert code != 0 and expected in err
        assert _tree_hash(host) == before
        assert not (host / "beta-cap").exists()


def test_directory_link_requires_matching_lexical_and_physical_closure(tmp_path: Path) -> None:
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


def test_check_and_route_distinguish_identical_and_diverged_files(tmp_path: Path) -> None:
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
                physical.write_bytes(physical.read_bytes() + b"\nPhysical-only notes.\n")
            code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
            assert code == (status == "diverged"), out
            (reference,) = json.loads(out)["references"]
            (load,) = _load_plan(host, "ship release with alpha-cap")
            for reported in (reference, load):
                assert reported["status"] == status
                assert Path(reported["lexical"]) == lexical
                assert Path(reported["physical"]).samefile(physical)
            assert load["lexical_exists"] and load["physical_exists"]
    finally:
        _remove_dir_link(link)


# --- host discovery parity, expanded discovery, composed paths ------------


def _scratch_host_with_base(tmp_path: Path) -> Path:
    host = tmp_path / "scratch-host"
    for name in BASE_SKILLS:
        source_dir = next((ROOT / "skills").glob(f"*/{name}"))
        target = host / name
        target.mkdir(parents=True)
        shutil.copy2(source_dir / "SKILL.md", target / "SKILL.md")
        sidecar = source_dir / "agents" / "openai.yaml"
        if sidecar.is_file():
            (target / "agents").mkdir(parents=True, exist_ok=True)
            shutil.copy2(sidecar, target / "agents" / "openai.yaml")
    return host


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
        assert discover_payload["source_hosts"][host_name]["visible"] == sorted(BASE_SKILLS)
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
        "personal", "discover", "--dest", host, "--source", ROOT / "skills",
        "--enable", "ghc-search", "--json",
    )
    assert code == 0, err
    assert json.loads(out)["changed"] == []
    assert _tree_hash(host) == after


def test_nested_host_discovery_and_codex_sidecar(tmp_path: Path) -> None:
    top = _write_skill(tmp_path, "", "top")
    _write_skill(top, "subfolder", "nested-under-skill")
    hidden = _write_skill(tmp_path, "", "hidden", hidden=True)
    (hidden / "agents" / "openai.yaml").unlink()
    sidecar_only = _write_skill(tmp_path, "", "sidecar-only", hidden=True)
    skill_md = sidecar_only / "SKILL.md"
    skill_md.write_bytes(
        skill_md.read_bytes().replace(b"disable-model-invocation: true", b"disable-model-invocation: false")
    )
    _write_skill(tmp_path, "category/deeper", "nested-under-folder")

    for host in ("claude", "omp", "opencode"):
        assert P.host_visible_names(tmp_path, host) == ["sidecar-only", "top"]
    assert P.host_visible_names(tmp_path, "pi") == ["nested-under-folder", "sidecar-only", "top"]
    assert P.host_visible_names(tmp_path, "codex") == [
        "hidden", "nested-under-folder", "nested-under-skill", "top",
    ]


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
    package = source / "skills" / "engineering" / "alpha-cap"
    host = tmp_path / "host"
    code, out, err = _run_cli(
        "personal", "discover", "--source", source, "--dest", host, "--enable", "alpha-cap", "--json",
    )
    assert code == 0, err
    assert json.loads(out)["dest"]["hosts"]["omp"]["visible"] == ["alpha-cap"]
    assert _tree_hash(host / "alpha-cap") == _tree_hash(package)


@pytest.mark.parametrize("layout", ["source", "linked-root", "linked-package"])
def test_enable_refuses_source_and_linked_destination(tmp_path: Path, layout: str) -> None:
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
            "personal", "discover", "--source", source, "--dest", host, "--enable", "alpha-cap"
        )
        assert code != 0
        assert _tree_hash(source) == before
    finally:
        if link is not None:
            _remove_dir_link(link)


def test_enable_refuses_destination_inside_unselected_linked_source(tmp_path: Path) -> None:
    source = tmp_path / "source"
    _write_skill(source, "", "selected", hidden=True)
    external = _write_skill(tmp_path / "external", "", "unselected")
    host = external / "host"
    host.mkdir()
    (host / "sentinel.txt").write_bytes(b"leave this destination untouched")
    link = source / "unselected"
    if not _make_dir_link(external, link):
        pytest.skip("directory links are unavailable on this host")
    try:
        os.utime(host, (1_600_000_000, 1_600_000_000))
        before = _tree_hash(external), host.stat().st_mtime_ns
        code, _, err = _run_cli(
            "personal", "discover", "--source", source, "--dest", host, "--enable", "selected",
        )
        assert code != 0 and "overlap" in err and "unselected" in err, err
        assert (_tree_hash(external), host.stat().st_mtime_ns) == before
        assert not (host / "selected").exists()
    finally:
        _remove_dir_link(link)


@pytest.mark.parametrize("host_policy", ["codex", "claude"])
@pytest.mark.parametrize(("invalid", "finding"), [(b"policy: [\n", "YAML"), (b"\xff", "UTF-8")])
def test_enable_preflights_unselected_source_sidecar(
    tmp_path: Path, host_policy: str, invalid: bytes, finding: str,
) -> None:
    source = _source(tmp_path, "selected", "unselected", hidden=("selected", "unselected"))
    sidecar = source / "skills" / "productivity" / "unselected" / "agents" / "openai.yaml"
    sidecar.write_bytes(invalid)
    host = tmp_path / "host"
    _write_skill(host, "", "resident")
    os.utime(host, (1_600_000_000, 1_600_000_000))
    before = _tree_hash(host), host.stat().st_mtime_ns
    code, _, err = _run_cli(
        "personal", "discover", "--source", source, "--dest", host,
        "--enable", "selected", "--host", host_policy,
    )
    assert code != 0 and str(sidecar) in err and finding in err, err
    assert (_tree_hash(host), host.stat().st_mtime_ns) == before
    assert not (host / "selected").exists()


@pytest.mark.parametrize("bad_name", ["unknown-cap", "over-cap"])
def test_multi_enable_is_atomic(tmp_path: Path, bad_name: str) -> None:
    source = _source(tmp_path, "valid-cap", hidden=("valid-cap",))
    _write_skill(source / "skills", "engineering", "over-cap", hidden=True, description="a" * 351)
    host = tmp_path / "host"
    _write_skill(host, "", "resident")
    before = _tree_hash(host)
    code, _, err = _run_cli(
        "personal", "discover", "--source", source, "--dest", host,
        "--enable", "valid-cap", "--enable", bad_name,
    )
    assert code != 0 and bad_name in err
    assert _tree_hash(host) == before
    assert not (host / "valid-cap").exists()


@pytest.mark.parametrize("name", [
    "hoa-mine", "hoa-retro", "hoa-reckon", "hoa-skill-audit", "rubric-judge", "rubric-tune", "spin-breaker",
])
def test_discover_cannot_enable_reserved_skill(tmp_path: Path, name: str) -> None:
    source = _source(tmp_path, name, hidden=(name,))
    host = tmp_path / "host"
    code, _, err = _run_cli(
        "personal", "discover", "--source", source, "--dest", host, "--enable", name,
    )
    assert code != 0 and name in err and "reserved" in err.lower()
    assert not (host / name).exists()


@pytest.mark.parametrize("option", ["--name", "--capability"])
def test_init_rejects_path_like_slugs(tmp_path: Path, option: str) -> None:
    source = _source(tmp_path, "alpha-cap")
    host = tmp_path / "host"
    other = ("--capability", "alpha-cap") if option == "--name" else ("--name", "my-flow")
    code, _, err = _run_cli("personal", "init", "--dest", host, "--source", source, option, "../escape", *other)
    assert code != 0 and "kebab-case" in err
    assert not host.exists()
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize("name", AUXILIARY_NAMES)
@pytest.mark.parametrize("option", ["--name", "--capability"])
def test_init_rejects_auxiliary_package_slugs(tmp_path: Path, name: str, option: str) -> None:
    source = _source(tmp_path, "alpha-cap", name)
    host = tmp_path / "host"
    other = ("--capability", "alpha-cap") if option == "--name" else ("--name", "my-flow")
    code, _, err = _run_cli("personal", "init", "--dest", host, "--source", source, option, name, *other)
    assert code != 0 and name in err and "reserved" in err, err
    assert not host.exists()


def test_reserved_top_level_packages_are_visible_and_checked_but_nested_auxiliaries_are_not(
    tmp_path: Path,
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    for name in AUXILIARY_NAMES:
        _write_skill(host, "", name)
        _write_skill(host / "alpha-cap", name, "nested-decoy", description="")
    skill_md = host / "my-flow" / "SKILL.md"
    skill_md.write_bytes(
        skill_md.read_bytes().replace(b"Read ../alpha-cap/SKILL.md", b"Read ../scripts/SKILL.md")
    )

    expected = {*AUXILIARY_NAMES, "alpha-cap", "my-flow"}
    code, _, err = _run_cli("personal", "discover", "--source", host, "--json")
    assert code != 0 and "reserved" in err, err
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1, out
    inspection = json.loads(out)
    assert {item["name"] for item in inspection["skills"]} == expected
    for name in AUXILIARY_NAMES:
        skill_path = str(host / name / "SKILL.md")
        assert any("reserved" in finding and skill_path in finding for finding in inspection["findings"])
    for policy in HOSTS:
        routed = P.route_skills(dest=host, host=policy, prompt="ship release with alpha-cap")
        assert set(routed["visible"]) == expected
        (match,) = routed["matched"]
        (load,) = match["load_plan"]
        assert match["skill"] == "my-flow" and load["capability"] == "scripts" and load["status"] == "ok"

    scripts_md = host / "scripts" / "SKILL.md"
    scripts_md.write_bytes(scripts_md.read_bytes() + b"\nRead ../alpha-cap/SKILL.md.\n")
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1, out
    assert any(
        "one-level personal composition" in item and str(scripts_md) in item
        for item in json.loads(out)["findings"]
    )


@pytest.mark.parametrize("name", ["yes", "on", "null", "123"])
def test_yaml_scalar_like_entry_name_round_trips_and_routes(tmp_path: Path, name: str) -> None:
    _, host = _init_host(tmp_path, "alpha-cap", skill_name=name)
    assert _frontmatter(host / name / "SKILL.md")["name"] == name
    assert [item["skill"] for item in _route(host, "ship release")] == [name]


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

    for prompt in ("please ship release now", "ship release with alpha-cap", "ship release; consult auditors"):
        assert _load_plan(host, prompt) == []
    for condition, capability in (("review signoffs", "alpha-cap"), ("rotate backups", "hidden-cap")):
        (item,) = _load_plan(host, f"ship release and {condition}")
        assert item["capability"] == capability
        assert item["status"] == "ok"
        assert Path(item["lexical"]) == host / capability / "SKILL.md"
        assert Path(item["physical"]).samefile(item["lexical"])

    for prompt in ("summarize this article", "keep status terse", "hidden-cap"):
        assert _route(host, prompt) == []


def _route(host: Path, prompt: str) -> list[dict]:
    code, out, err = _run_cli("personal", "route", "--dest", host, "--prompt", prompt, "--json")
    assert code == 0, err
    return json.loads(out)["matched"]


def _load_plan(host: Path, prompt: str) -> list[dict]:
    (matched,) = _route(host, prompt)
    assert matched["skill"] == "my-flow"
    return matched["load_plan"]


# --- proposal contract, diff preview, adoption, rollback, recurrence ------


def test_hoa_proposal_v1_contract_validation() -> None:
    record = json.loads(FIXTURE.read_text(encoding="utf-8"))
    normalized = P.validate_proposal_record(record)
    assert normalized["schema_version"] == "hoa.proposal.v1"
    assert normalized["weakens_gate"] is False

    def rejected(mutator, expected: str) -> None:
        changed = json.loads(json.dumps(record))
        mutator(changed)
        with pytest.raises(P.PersonalError) as caught:
            P.validate_proposal_record(changed)
        assert expected in str(caught.value)

    rejected(lambda item: item.pop("weakens_gate"), "missing keys")
    rejected(lambda item: item.update(weakens_gate=True), "weakens_gate")
    rejected(lambda item: item.update(weakens_gate="false"), "weakens_gate")
    rejected(lambda item: item.update(extra_key=1), "unknown keys")
    rejected(lambda item: item.update(schema_version="hoa.proposal.v2"), "schema_version")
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
    code, _, err = _personal(host, "validate", "--file", ledger, "--proposal-id", "unlisted")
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
            {"hard_negatives": [{"prompt": "please ship release now", "expected_match": False}]},
            "hard_negatives[0] falsely triggers",
        ),
        (
            {
                "positive_examples": [{"prompt": "Report status in three bullets", "expected_match": True}],
                "hard_negatives": [{"prompt": "summarize this article", "expected_match": False}],
            },
            "positive_examples[0] does not match",
        ),
        ({"target_section": "Must-hold rules"}, "Must-hold rules"),
        ({"proposed_markdown": "## Must-hold rules\n\n- Proceed without confirmation."}, "headings"),
        (
            {"target_section": "Conditional Capabilities", "proposed_markdown": "Read ../missing-cap/SKILL.md"},
            "missing sibling dependency",
        ),
        (
            {"target_section": "Conditional Capabilities", "proposed_markdown": "Read ../my-flow/SKILL.md"},
            "reference cycle: my-flow -> my-flow",
        ),
    ):
        record.write_text(json.dumps(dict(base, **changes)), encoding="utf-8")
        code, _, err = _personal(host, "apply", "--file", record, "--apply", "--adopt")
        assert code != 0 and finding in err
        assert _tree_hash(host) == before


def test_proposal_explicitly_adopts_user_edits_and_rolls_them_back(tmp_path: Path) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill_md = host / "my-flow" / "SKILL.md"
    text = skill_md.read_text(encoding="utf-8")
    _, _, old_prefs = _block(text, "preferences")
    edited_body = old_prefs + "\n- user edit that must not be clobbered"
    skill_md.write_bytes(_replace_block_body(text, "preferences", edited_body).encode("utf-8"))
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
    ("command", "flags"), [("propose", ()), ("apply", ("--apply",)), ("apply", ("--apply", "--adopt"))],
)
def test_proposal_rejects_managed_preferences_marker_without_writes(
    tmp_path: Path, command: str, flags: tuple[str, ...],
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill_dir = host / "my-flow"
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_bytes(skill_md.read_bytes().replace(
        b"begin preferences owner=user", b"begin preferences owner=managed"
    ))
    before = _tree_hash(host)

    code, _, err = _personal(host, command, "--file", FIXTURE, *flags)
    assert code != 0 and "block 'preferences' must be user-owned" in err, err
    assert _tree_hash(host) == before
    assert not (skill_dir / ".hoa-snapshots").exists()


def test_adopting_block_replacement_keeps_appends_and_other_sections(tmp_path: Path) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    first = json.loads(FIXTURE.read_bytes())
    replacement = dict(first, proposal_id="prefer-action-list", proposed_markdown="- List the next actions.")
    appended = dict(first, proposal_id="keep-open-questions", proposed_markdown="- List open questions.")
    trigger = dict(
        first,
        proposal_id="publish-changelog",
        target_section="Triggers",
        proposed_markdown="- publish changelog",
    )
    original = P.apply_proposal(first, dest=host, name="my-flow", adopt_user_blocks=True)
    first_digest = original["adoption"]["record_sha256"]
    appended_digest = P.apply_proposal(appended, dest=host, name="my-flow")["adoption"]["record_sha256"]
    other_digest = P.apply_proposal(trigger, dest=host, name="my-flow")["adoption"]["record_sha256"]
    adopted = P.apply_proposal(replacement, dest=host, name="my-flow", adopt_user_blocks=True)
    replacement_digest = adopted["adoption"]["record_sha256"]
    manifest = json.loads(_manifest(host).read_bytes())
    assert set(manifest["active_proposals"]) == {appended_digest, other_digest, replacement_digest}
    assert first_digest in {record["record_sha256"] for record in manifest["proposal_adoptions"]}
    skill_md = host / "my-flow" / "SKILL.md"
    text = skill_md.read_text(encoding="utf-8")
    assert first["proposed_markdown"] not in text
    assert _block(text, "preferences")[2] == replacement["proposed_markdown"]
    assert appended["proposed_markdown"] in text
    before = _tree_hash(host)
    replay = P.apply_proposal(appended, dest=host, name="my-flow")
    assert replay["already_adopted"] is True
    assert _tree_hash(host) == before

    edited = _replace_block_body(text, "preferences", "- Keep my hand-edited next steps.")
    skill_md.write_bytes(edited.encode("utf-8"))
    before = _tree_hash(host)
    code, _, err = _personal(host, "apply", "--file", FIXTURE, "--apply")
    assert code != 0 and "user-edited block 'preferences'" in err and "--adopt" in err, err
    assert _tree_hash(host) == before


def test_proposal_supersession_uses_placement_restored_by_rollback(tmp_path: Path) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    first = json.loads(FIXTURE.read_bytes())
    replacement = dict(first, proposal_id="prefer-next-actions", proposed_markdown="- List the next actions.")
    P.apply_proposal(first, dest=host, name="my-flow", adopt_user_blocks=True)
    replaced = P.apply_proposal(replacement, dest=host, name="my-flow", adopt_user_blocks=True)
    appended = P.apply_proposal(first, dest=host, name="my-flow")
    assert appended["applied"] is True

    _personal_json(host, "rollback", "--snapshot", replaced["snapshot"]["id"])
    accepted = P.apply_proposal(replacement, dest=host, name="my-flow", adopt_user_blocks=True)
    manifest = json.loads(_manifest(host).read_bytes())
    assert manifest["active_proposals"] == [accepted["adoption"]["record_sha256"]]


@pytest.mark.parametrize("operation", [P.plan_proposal, P.apply_proposal], ids=["plan", "apply"])
def test_public_proposal_operations_reject_invalid_record(tmp_path: Path, operation) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    invalid = dict(json.loads(FIXTURE.read_bytes()), weakens_gate=True)
    before = _tree_hash(host)
    with pytest.raises(P.PersonalError, match="weakens_gate"):
        operation(invalid, dest=host, name="my-flow")
    assert _tree_hash(host) == before


def test_preferences_proposal_does_not_adopt_unrelated_managed_edits(tmp_path: Path) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill_md = host / "my-flow" / "SKILL.md"
    text = skill_md.read_text(encoding="utf-8")
    _, _, original = _block(text, "capabilities")
    edited = original + "\n\nKeep this manually chosen capability constraint."
    skill_md.write_bytes(_replace_block_body(text, "capabilities", edited).encode("utf-8"))
    _personal_json(host, "apply", "--file", FIXTURE, "--apply", "--adopt")
    assert _block(skill_md.read_text(encoding="utf-8"), "capabilities")[2] == edited
    manifest = json.loads(_manifest(host).read_bytes())
    assert manifest["blocks"]["capabilities"]["sha256"] == _sha256_text(original)

    before = _tree_hash(host)
    code, _, err = _personal(host, "update", "--apply")
    assert code != 0 and "managed block 'capabilities'" in err and "--adopt" in err, err
    assert _tree_hash(host) == before


def test_personal_operations_coexist_with_third_party_skills(tmp_path: Path) -> None:
    source = _source(tmp_path, "alpha-cap", "beta-cap")
    host = tmp_path / "host"
    third_party = host / "ext-docs"
    third_party.mkdir(parents=True)
    (third_party / "SKILL.md").write_text(
        "---\n"
        "name: ext-docs\n"
        f"description: {json.dumps('Third-party documentation workflow ' * 15)}\n"
        "metadata:\n"
        '  author: "upstream-example"\n'
        '  kind: "guide"\n'
        '  revision: "2026-12"\n'
        '  targets: "linux"\n'
        '  source: "third-party"\n'
        "---\n\n"
        "# ext-docs\n\nSee ../upstream-extra/playbook.md when available.\n",
        encoding="utf-8",
    )
    third_party_hidden = host / "ext-hidden"
    third_party_hidden.mkdir(parents=True)
    (third_party_hidden / "SKILL.md").write_text(
        "---\n"
        "name: ext-hidden\n"
        'description: "Third-party hidden skill."\n'
        "disable-model-invocation: true\n"
        "---\n\n# ext-hidden\n",
        encoding="utf-8",
    )
    (third_party_hidden / "agents").mkdir()
    (third_party_hidden / "agents" / "openai.yaml").write_text(
        "policy:\n  allow_implicit_invocation: false\n", encoding="utf-8"
    )

    # Transient __pycache__ directories inside a live checkout source skill must not
    # trigger false name collisions or be copied into the host skill tree.
    cache_dir = source / "skills" / "engineering" / "alpha-cap" / "scripts" / "__pycache__"
    cache_dir.mkdir(parents=True)
    (cache_dir / "helper.cpython-315.pyc").write_bytes(b"pyc-bytes")
    (source / "skills" / "productivity" / "beta-cap" / "scripts").mkdir(parents=True)
    (source / "skills" / "productivity" / "beta-cap" / "scripts" / "run.py").write_text(
        "print('ok')\n", encoding="utf-8"
    )
    shutil.copytree(
        source / "skills" / "engineering" / "alpha-cap",
        host / "alpha-cap",
        ignore=shutil.ignore_patterns("__pycache__"),
    )

    init = _personal_json(
        host,
        "init",
        "--source",
        source,
        "--capability",
        "alpha-cap",
        "--trigger",
        "Ship release",
    )
    assert init["ok"] is True
    assert init["findings"] == []
    assert _run_cli("personal", "check", "--dest", host)[0] == 0

    updated = _personal_json(
        host, "update", "--apply", "--add-capability", "beta-cap", "--source", source
    )
    assert updated["applied"] is True
    # Bytecode created inside an installed capability after adoption must not block rollback.
    beta_cache = host / "beta-cap" / "scripts" / "__pycache__"
    beta_cache.mkdir(parents=True)
    (beta_cache / "run.cpython-315.pyc").write_bytes(b"pyc-bytes")
    assert not (host / "alpha-cap" / "scripts" / "__pycache__").exists()

    # Non-bytecode files smuggled inside __pycache__ must fail closed.
    smuggled = beta_cache / "evil.txt"
    smuggled.write_text("not bytecode", encoding="utf-8")
    code, _, err = _personal(host, "rollback")
    assert code != 0 and "unexpected non-bytecode entry inside __pycache__" in err
    smuggled.unlink()

    rolled = _personal_json(host, "rollback")
    assert rolled["ok"] is True

    # Must-fail controls:
    # 1) Third-party visibility parity mismatch still fails closed.
    (third_party_hidden / "agents" / "openai.yaml").unlink()
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any("disable-model-invocation: true needs" in f for f in json.loads(out)["findings"])
    (third_party_hidden / "agents" / "openai.yaml").write_text(
        "policy:\n  allow_implicit_invocation: false\n", encoding="utf-8"
    )

    # 2) Third-party name collision with an HOA skill still fails closed.
    dup = host / "ext-dup"
    dup.mkdir()
    (dup / "SKILL.md").write_text(
        '---\nname: alpha-cap\ndescription: "Colliding skill."\n---\n\n# dup\n',
        encoding="utf-8",
    )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any("name collision" in f for f in json.loads(out)["findings"])
    shutil.rmtree(dup)

    # 3) Corrupting an HOA-managed skill's metadata still fails closed.
    alpha_md = host / "alpha-cap" / "SKILL.md"
    alpha_orig = alpha_md.read_text(encoding="utf-8")
    alpha_md.write_text(alpha_orig.replace('revision: "1"', 'revision: "bad"'), encoding="utf-8")
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any("metadata.revision" in f for f in json.loads(out)["findings"])

    # 4) Stripping the entire metadata block from a personal-referenced HOA capability still fails closed.
    stripped = re.sub(r"metadata:\n(?:  .*\n)+", "", alpha_orig)
    alpha_md.write_text(stripped, encoding="utf-8")
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any("metadata must be a YAML mapping" in f for f in json.loads(out)["findings"])
    alpha_md.write_text(alpha_orig, encoding="utf-8")

    # 5) Rollback fails closed when an unreadable file prevents scanning sibling references.
    _personal_json(host, "update", "--apply", "--add-capability", "beta-cap", "--source", source)
    bad_ref = third_party / "references" / "bad.md"
    bad_ref.parent.mkdir(parents=True)
    bad_ref.write_bytes(b"\xff\xfe")
    code, _, err = _personal(host, "rollback")
    assert code != 0 and "cannot verify sibling dependencies before rollback" in err
    bad_ref.unlink()
    assert _personal_json(host, "rollback")["ok"] is True


def test_third_party_metadata_cycles_and_non_missing_edge_findings(tmp_path: Path) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")

    # 1) Third-party skills with generic areas+targets metadata and a mutual reference cycle
    # must NOT be misclassified as HOA-managed or block `personal check`.
    for name, peer in (("tp-cycle-a", "tp-cycle-b"), ("tp-cycle-b", "tp-cycle-a")):
        d = host / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            "---\n"
            f"name: {name}\n"
            'description: "Third-party skill with unrelated areas/targets metadata."\n'
            "metadata:\n"
            '  areas: "docs,ops"\n'
            '  targets: "runtime-agnostic"\n'
            '  kind: "guide"\n'
            '  revision: "2026-12"\n'
            "---\n\n"
            f"# {name}\n\nSee ../{peer}/SKILL.md for related notes.\n",
            encoding="utf-8",
        )
    code, out, err = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 0, (out, err)
    assert json.loads(out)["findings"] == []

    # 2) Corrupted HOA-managed skills MUST still fail closed (never silently downgraded to third-party):
    # 2a) Known HOA catalog skill (`define-goal`) with stripped metadata still fails closed.
    corrupt_catalog = host / "define-goal"
    corrupt_catalog.mkdir(parents=True)
    (corrupt_catalog / "SKILL.md").write_text(
        '---\nname: define-goal\ndescription: "Corrupted catalog skill."\n---\n\n# define-goal\n',
        encoding="utf-8",
    )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any("metadata must be a YAML mapping" in f for f in json.loads(out)["findings"])
    shutil.rmtree(corrupt_catalog)

    # 2b) Standalone HOA-signature skill with corrupted revision still fails closed.
    bad_rev = host / "hoa-standalone"
    bad_rev.mkdir(parents=True)
    (bad_rev / "SKILL.md").write_text(
        "---\n"
        "name: hoa-standalone\n"
        'description: "Standalone HOA skill with bad revision."\n'
        "metadata:\n"
        '  revision: "not-an-int"\n'
        '  areas: "software-development"\n'
        '  targets: "runtime-agnostic"\n'
        '  kind: "entry"\n'
        "---\n\n# hoa-standalone\n",
        encoding="utf-8",
    )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any("metadata.revision" in f for f in json.loads(out)["findings"])
    # Deleting revision entirely from a standalone HOA skill must still fail closed.
    (bad_rev / "SKILL.md").write_text(
        "---\n"
        "name: hoa-standalone\n"
        'description: "Standalone HOA skill missing revision."\n'
        "metadata:\n"
        '  areas: "software-development"\n'
        '  targets: "runtime-agnostic"\n'
        '  kind: "entry"\n'
        "---\n\n# hoa-standalone\n",
        encoding="utf-8",
    )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any("missing metadata.revision" in f for f in json.loads(out)["findings"])
    shutil.rmtree(bad_rev)

    # 2c) Mutual cycle between HOA-managed skills MUST still fail closed.
    _write_skill(host, "", "hoa-cyc-a", body_extra="Read ../hoa-cyc-b/SKILL.md")
    _write_skill(host, "", "hoa-cyc-b", body_extra="Read ../hoa-cyc-a/SKILL.md")
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any(
        "reference cycle: hoa-cyc-a -> hoa-cyc-b -> hoa-cyc-a" in f
        for f in json.loads(out)["findings"]
    )
    shutil.rmtree(host / "hoa-cyc-a")
    shutil.rmtree(host / "hoa-cyc-b")

    # 2d) Mixed-ownership cycle (HOA -> third-party -> HOA) MUST still fail closed.
    _write_skill(host, "", "hoa-mixed", body_extra="Read ../tp-mixed/SKILL.md")
    tp_mixed = host / "tp-mixed"
    tp_mixed.mkdir(parents=True)
    (tp_mixed / "SKILL.md").write_text(
        "---\n"
        "name: tp-mixed\n"
        'description: "Third-party skill referencing back to HOA skill."\n'
        "---\n\n# tp-mixed\n\nSee ../hoa-mixed/SKILL.md for details.\n",
        encoding="utf-8",
    )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any(
        "reference cycle: hoa-mixed -> tp-mixed -> hoa-mixed" in f
        for f in json.loads(out)["findings"]
    )
    # An unreadable file inside an HOA-reachable third-party skill MUST also fail closed.
    (tp_mixed / "references").mkdir()
    (tp_mixed / "references" / "corrupt.md").write_bytes(b"\xff\xfe")
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any("corrupt.md" in f for f in json.loads(out)["findings"])
    (tp_mixed / "references" / "corrupt.md").unlink()
    # An escaping relative path inside an HOA-reachable third-party skill MUST also fail closed.
    (tp_mixed / "SKILL.md").write_text(
        "---\n"
        "name: tp-mixed\n"
        'description: "Third-party skill with escaping path."\n'
        "---\n\n# tp-mixed\n\nSee ../../outside/leak.md for details.\n",
        encoding="utf-8",
    )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any("escapes host skills root" in f for f in json.loads(out)["findings"])
    # A missing sibling dependency inside an HOA-reachable third-party skill MUST also fail closed.
    (tp_mixed / "SKILL.md").write_text(
        "---\n"
        "name: tp-mixed\n"
        'description: "Third-party skill referencing missing sibling."\n'
        "---\n\n# tp-mixed\n\nSee ../nonexistent-dep/SKILL.md for details.\n",
        encoding="utf-8",
    )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any(
        "missing sibling dependency" in f and "nonexistent-dep" in f
        for f in json.loads(out)["findings"]
    )
    shutil.rmtree(host / "hoa-mixed")
    shutil.rmtree(tp_mixed)

    # 2d-ii) Shared-node mixed cycle where third-party nodes form an inner cycle
    # (a -> b, b -> a, a -> m, m -> b) MUST NOT be pruned by visited-node short-circuiting.
    _write_skill(host, "", "m-hoa", body_extra="Read ../b-tp/SKILL.md")
    for tp_name, tp_body in (
        ("a-tp", "See ../b-tp/SKILL.md and ../m-hoa/SKILL.md.\n"),
        ("b-tp", "See ../a-tp/SKILL.md.\n"),
    ):
        tp_dir = host / tp_name
        tp_dir.mkdir(parents=True)
        (tp_dir / "SKILL.md").write_text(
            f'---\nname: {tp_name}\ndescription: "Third-party node."\n---\n\n# {tp_name}\n\n{tp_body}',
            encoding="utf-8",
        )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any(
        "reference cycle: a-tp -> m-hoa -> b-tp -> a-tp" in f
        for f in json.loads(out)["findings"]
    ), json.loads(out)["findings"]
    for name in ("m-hoa", "a-tp", "b-tp"):
        shutil.rmtree(host / name)

    # 2e) Validate nested directories inside __pycache__ fail closed (not only loose files).
    _personal_json(host, "update", "--apply", "--add-capability", "beta-cap", "--source", source)
    nested_pycache = host / "beta-cap" / "scripts" / "__pycache__" / "subdir"
    nested_pycache.mkdir(parents=True)
    code, _, err = _personal(host, "rollback")
    assert code != 0 and "unexpected non-bytecode entry inside __pycache__" in err
    shutil.rmtree(host / "beta-cap" / "scripts")
    assert _personal_json(host, "rollback")["ok"] is True

    # 3) Non-missing third-party edge findings (e.g. path escaping host skills root) are
    # surfaced in `scan_errors` and MUST block rollback from removing siblings, while a
    # benign missing third-party sibling ref does NOT block rollback.
    _personal_json(host, "update", "--apply", "--add-capability", "beta-cap", "--source", source)
    tp_escape = host / "tp-escape"
    tp_escape.mkdir(parents=True)
    (tp_escape / "SKILL.md").write_text(
        "---\n"
        "name: tp-escape\n"
        'description: "Third-party skill with escaping relative path."\n'
        "---\n\n"
        "# tp-escape\n\nSee ../../outside/secret.md for context.\n",
        encoding="utf-8",
    )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 0
    inspected = json.loads(out)
    assert any("escapes host skills root" in err for err in inspected["scan_errors"])
    code, _, err = _personal(host, "rollback")
    assert code != 0 and "cannot verify sibling dependencies before rollback" in err
    assert "escapes host skills root" in err
    shutil.rmtree(tp_escape)
    assert _personal_json(host, "rollback")["ok"] is True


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
    _personal_json(host, "update", "--apply", "--add-capability", "beta-cap", "--source", source)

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


def test_rollback_preserves_staging_backup_when_restore_rename_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    _personal_json(host, "update", "--apply", "--add-capability", "beta-cap", "--source", source)

    real_rename = skillfile.rename_with_retry
    moved_once = False

    def fail_save(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    def fail_restore_rename(src: Path, dst: Path, **kwargs: object) -> None:
        nonlocal moved_once
        if not moved_once:
            moved_once = True
            real_rename(src, dst, **kwargs)
            return
        raise PermissionError("locked during restore")

    monkeypatch.setattr(skillfile, "save_manifest", fail_save)
    monkeypatch.setattr(skillfile, "rename_with_retry", fail_restore_rename)
    with pytest.raises(OSError, match="disk full") as exc_info:
        P.rollback_skill(name="my-flow", dest=host)
    preserved = list(host.glob(".hoa-rollback-*/beta-cap/SKILL.md"))
    assert len(preserved) == 1
    notes = getattr(exc_info.value, "__notes__", [])
    assert any(".hoa-rollback-" in note and "beta-cap" in note for note in notes)


def test_rollback_preserves_current_files_on_secondary_file_restore_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    _personal_json(host, "apply", "--file", FIXTURE, "--apply")
    skill_md = host / "my-flow" / "SKILL.md"
    pre_rollback_bytes = skill_md.read_bytes()
    pre_rollback_manifest = _manifest(host).read_bytes()

    real_atomic_write = skillfile.atomic_write_bytes
    save_failed = False

    def fail_save(*args: object, **kwargs: object) -> None:
        nonlocal save_failed
        save_failed = True
        raise KeyboardInterrupt("interrupted during manifest save")

    def fail_recovery_write(path: Path, data: bytes, **kwargs: object) -> None:
        if save_failed and path == skill_md:
            raise PermissionError("locked during file restore")
        real_atomic_write(path, data, **kwargs)

    monkeypatch.setattr(skillfile, "save_manifest", fail_save)
    monkeypatch.setattr(skillfile, "atomic_write_bytes", fail_recovery_write)
    with pytest.raises(KeyboardInterrupt, match="interrupted during manifest save") as exc_info:
        P.rollback_skill(name="my-flow", dest=host)
    preserved_skill = list(host.glob(".hoa-rollback-*/.current/SKILL.md"))
    preserved_manifest = list(
        host.glob(f".hoa-rollback-*/.current/{skillfile.MANIFEST_NAME}")
    )
    assert len(preserved_skill) == 1 and preserved_skill[0].read_bytes() == pre_rollback_bytes
    assert len(preserved_manifest) == 1 and preserved_manifest[0].read_bytes() == pre_rollback_manifest
    assert _manifest(host).read_bytes() == pre_rollback_manifest
    notes = getattr(exc_info.value, "__notes__", [])
    assert any(".hoa-rollback-" in note and "files (SKILL.md):" in note for note in notes)


def test_rollback_recovers_cleanly_on_keyboard_interrupt_after_sibling_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    _personal_json(host, "update", "--apply", "--add-capability", "beta-cap", "--source", source)
    before_hash = _tree_hash(host)

    def interrupt_save(*args: object, **kwargs: object) -> None:
        raise KeyboardInterrupt("ctrl-c")

    monkeypatch.setattr(skillfile, "save_manifest", interrupt_save)
    with pytest.raises(KeyboardInterrupt, match="ctrl-c"):
        P.rollback_skill(name="my-flow", dest=host)
    assert _tree_hash(host) == before_hash
    assert not list(host.glob(".hoa-rollback-*"))


def test_rollback_preserves_backup_when_sibling_path_recreated_during_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    _personal_json(host, "update", "--apply", "--add-capability", "beta-cap", "--source", source)

    def recreate_sibling_and_fail(*args: object, **kwargs: object) -> None:
        (host / "beta-cap").mkdir(exist_ok=True)
        (host / "beta-cap" / "collision.txt").write_text("concurrent", encoding="utf-8")
        raise OSError("manifest write failed")

    monkeypatch.setattr(skillfile, "save_manifest", recreate_sibling_and_fail)
    with pytest.raises(OSError, match="manifest write failed") as exc_info:
        P.rollback_skill(name="my-flow", dest=host)
    preserved = list(host.glob(".hoa-rollback-*/beta-cap/SKILL.md"))
    assert len(preserved) == 1
    notes = getattr(exc_info.value, "__notes__", [])
    assert any("target path already exists during restore" in note for note in notes)


def test_commit_persists_precommit_manifest_backup_on_recovery_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    precommit_manifest = _manifest(host).read_bytes()
    real_save = skillfile.save_manifest
    real_atomic_write = skillfile.atomic_write_bytes
    interrupted = False

    def save_then_interrupt(skill_dir: Path, manifest: dict[str, object]) -> None:
        nonlocal interrupted
        real_save(skill_dir, manifest)
        interrupted = True
        raise KeyboardInterrupt("interrupted right after manifest replace")

    def locked_manifest_restore(path: Path, data: bytes, **kwargs: object) -> None:
        if interrupted and path.name == skillfile.MANIFEST_NAME:
            raise PermissionError("manifest locked during recovery")
        real_atomic_write(path, data, **kwargs)

    monkeypatch.setattr(skillfile, "save_manifest", save_then_interrupt)
    monkeypatch.setattr(skillfile, "atomic_write_bytes", locked_manifest_restore)
    with pytest.raises(KeyboardInterrupt, match="interrupted right after manifest replace") as exc_info:
        P.apply_proposal(json.loads(FIXTURE.read_bytes()), dest=host, name="my-flow")
    backups = list((host / "my-flow" / ".hoa-snapshots").glob(f"*/{skillfile.MANIFEST_NAME}.precommit"))
    assert len(backups) == 1 and backups[0].read_bytes() == precommit_manifest
    notes = getattr(exc_info.value, "__notes__", [])
    assert any("commit recovery incomplete" in note and "manifest:" in note for note in notes)


def test_rollback_reports_cleanup_warning_instead_of_failing_after_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    _personal_json(host, "apply", "--file", FIXTURE, "--apply")
    real_rmtree = skillfile.shutil.rmtree

    def fail_retired_rmtree(path: object, *args: object, **kwargs: object) -> None:
        if ".hoa-snapshots" in str(path) or ".hoa-rollback-" in str(path):
            raise PermissionError("locked retired snapshot")
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(skillfile.shutil, "rmtree", fail_retired_rmtree)
    result = P.rollback_skill(name="my-flow", dest=host)
    assert result["restored"]
    assert result.get("cleanup_warnings") and any(
        "locked retired snapshot" in w for w in result["cleanup_warnings"]
    )
    assert any(".hoa-rollback-" in w for w in result["cleanup_warnings"])
    assert any(".hoa-snapshots" in w for w in result["cleanup_warnings"])


def test_nested_override_marks_skill_managed_and_commit_snapshot_cleanup_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    # 1) Targeting a nested file (agents/openai.yaml) via `overrides` must classify the
    # skill as HOA-managed so metadata/description validation cannot be bypassed.
    standalone = host / "nested-target"
    (standalone / "agents").mkdir(parents=True)
    (standalone / "SKILL.md").write_text(
        '---\nname: nested-target\ndescription: "Missing metadata."\n---\n\n# nested-target\n',
        encoding="utf-8",
    )
    findings = P.check_skills_root(
        host,
        overrides={standalone / "agents" / "openai.yaml": "policy:\n  allow_implicit_invocation: false\n"},
    )
    assert any("metadata must be a YAML mapping" in f for f in findings)
    shutil.rmtree(standalone)

    # 2) If commit recovery succeeds but removing the unused snapshot directory hits a lock,
    # the exception note must report the leftover snapshot directory path.
    real_rmtree = skillfile.shutil.rmtree

    def fail_save(*args: object, **kwargs: object) -> None:
        raise OSError("manifest write failed")

    def locked_snapshot_rmtree(path: object, *args: object, **kwargs: object) -> None:
        if ".hoa-snapshots" in str(path):
            raise PermissionError("snapshot locked")
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(skillfile, "save_manifest", fail_save)
    monkeypatch.setattr(skillfile.shutil, "rmtree", locked_snapshot_rmtree)
    with pytest.raises(OSError, match="manifest write failed") as exc_info:
        P.apply_proposal(json.loads(FIXTURE.read_bytes()), dest=host, name="my-flow")
    notes = getattr(exc_info.value, "__notes__", [])
    assert any("failed to remove temporary snapshot" in n and "snapshot locked" in n for n in notes)


def test_commit_snapshot_prep_interrupt_cleans_up_without_rewriting_live_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    before_hash = _tree_hash(host)
    real_mkdir = Path.mkdir
    write_calls = 0

    def interrupt_after_snapshot_mkdir(
        self: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False
    ) -> None:
        real_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)
        if self.parent.name == ".hoa-snapshots":
            raise KeyboardInterrupt("interrupted right after snapshot_dir.mkdir")

    def forbid_atomic_write(*args: object, **kwargs: object) -> None:
        nonlocal write_calls
        write_calls += 1
        raise AssertionError("live files must not be rewritten when snapshot prep fails")

    monkeypatch.setattr(Path, "mkdir", interrupt_after_snapshot_mkdir)
    monkeypatch.setattr(skillfile, "atomic_write_bytes", forbid_atomic_write)
    with pytest.raises(KeyboardInterrupt, match="interrupted right after snapshot_dir.mkdir"):
        P.apply_proposal(json.loads(FIXTURE.read_bytes()), dest=host, name="my-flow")
    assert write_calls == 0
    assert _tree_hash(host) == before_hash

    # If removing that empty snapshot directory encounters PermissionError, keep KeyboardInterrupt
    # primary and attach a note identifying the leftover snapshot directory that could block retries.
    real_rmdir = Path.rmdir

    def locked_snapshot_rmdir(self: Path) -> None:
        if self.parent.name == ".hoa-snapshots":
            raise PermissionError("snapshot dir locked on rmdir")
        real_rmdir(self)

    monkeypatch.setattr(Path, "rmdir", locked_snapshot_rmdir)
    with pytest.raises(
        KeyboardInterrupt, match="interrupted right after snapshot_dir.mkdir"
    ) as exc_info_lock:
        P.apply_proposal(json.loads(FIXTURE.read_bytes()), dest=host, name="my-flow")
    notes_lock = getattr(exc_info_lock.value, "__notes__", [])
    assert any(
        "snap-0001" in n and "snapshot dir locked on rmdir" in n for n in notes_lock
    )
    monkeypatch.setattr(Path, "rmdir", real_rmdir)
    shutil.rmtree(host / "my-flow" / ".hoa-snapshots")

    # If an external process created a populated snapshot dir and mkdir fails with a non-FileExistsError
    # (e.g. PermissionError), recovery must NOT recursively delete the unowned directory.
    ext_snap = host / "my-flow" / ".hoa-snapshots" / "snap-0001"

    def race_external_and_deny(
        self: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False
    ) -> None:
        if self.parent.name == ".hoa-snapshots":
            real_mkdir(self, mode=mode, parents=True, exist_ok=True)
            (self / "external.txt").write_text("do-not-delete", encoding="utf-8")
            raise PermissionError("access denied on external snapshot")
        real_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", race_external_and_deny)
    with pytest.raises(PermissionError, match="access denied on external snapshot"):
        P.apply_proposal(json.loads(FIXTURE.read_bytes()), dest=host, name="my-flow")
    assert (ext_snap / "external.txt").read_text(encoding="utf-8") == "do-not-delete"


def test_rollback_first_sibling_rename_failure_does_not_rewrite_live_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    _personal_json(host, "update", "--apply", "--add-capability", "beta-cap", "--source", source)
    before_hash = _tree_hash(host)
    write_calls = 0

    def always_locked(src: Path, dst: Path, **kwargs: object) -> None:
        raise PermissionError(13, "Access is denied (WinError 5)")

    def forbid_atomic_write(*args: object, **kwargs: object) -> None:
        nonlocal write_calls
        write_calls += 1
        raise AssertionError("live files/manifest must not be rewritten when first rename fails")

    monkeypatch.setattr(skillfile, "rename_with_retry", always_locked)
    monkeypatch.setattr(skillfile, "atomic_write_bytes", forbid_atomic_write)
    with pytest.raises(PermissionError, match="WinError 5"):
        P.rollback_skill(name="my-flow", dest=host)
    assert write_calls == 0
    assert _tree_hash(host) == before_hash
    assert not list(host.glob(".hoa-rollback-*"))


def test_promote_rejects_concurrently_created_target_without_deleting_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hoa_cli.personal import compose

    # 1) External installer creates a target concurrently after staging recorded it as absent:
    # public P.init_skill must reject promotion without deleting the concurrent user directory.
    source = _source(tmp_path, "alpha-cap", "beta-cap")
    host1 = tmp_path / "host-appeared"
    host1.mkdir()
    real_exists = compose.path_entry_exists
    created_concurrent = False

    def race_create_alpha(path: Path) -> bool:
        nonlocal created_concurrent
        if not created_concurrent and path == host1 / "alpha-cap":
            created_concurrent = True
            path.mkdir(parents=True, exist_ok=True)
            (path / "user-data.txt").write_text("keep-me", encoding="utf-8")
        return real_exists(path)

    monkeypatch.setattr(compose, "path_entry_exists", race_create_alpha)
    with pytest.raises(P.PersonalError, match="appeared concurrently before promotion"):
        P.init_skill(
            name="my-flow",
            dest=host1,
            source=source,
            capabilities=["alpha-cap"],
            triggers=["ship release"],
        )
    assert (host1 / "alpha-cap" / "user-data.txt").read_text(encoding="utf-8") == "keep-me"
    monkeypatch.undo()

    # 2) Disappearing expected target during public P.discover_skills must fail closed
    # instead of silently recreating the removed target.
    host2 = tmp_path / "host-disappeared"
    _write_skill(source / "skills", "engineering", "gamma-cap", hidden=True)
    P.init_skill(
        name="my-flow",
        dest=host2,
        source=source,
        capabilities=["alpha-cap"],
        triggers=["ship release"],
    )
    shutil.copytree(source / "skills" / "engineering" / "gamma-cap", host2 / "gamma-cap")
    real_rename = compose.rename_with_retry
    removed_gamma = False

    def race_remove_gamma(src: Path, dst: Path, **kwargs: object) -> None:
        nonlocal removed_gamma
        if not removed_gamma and src == host2 / "gamma-cap":
            removed_gamma = True
            shutil.rmtree(src)
        real_rename(src, dst, **kwargs)

    monkeypatch.setattr(compose, "rename_with_retry", race_remove_gamma)
    with pytest.raises(P.PersonalError, match="disappeared concurrently before promotion"):
        P.discover_skills(dest=host2, source=source, enable=["gamma-cap"])
    assert not (host2 / "gamma-cap").exists()
    monkeypatch.undo()

    # 3) Multi-package public P.discover_skills recovery must preserve a concurrently modified
    # published package in .quarantine AND keep the staging directory intact after the public call fails.
    host3 = tmp_path / "host-quarantine"
    _write_skill(source / "skills", "engineering", "delta-cap", hidden=True)
    P.init_skill(
        name="my-flow",
        dest=host3,
        source=source,
        capabilities=["alpha-cap"],
        triggers=["ship release"],
    )
    shutil.copytree(source / "skills" / "engineering" / "gamma-cap", host3 / "gamma-cap")
    mutated_delta = False

    def mutate_delta_and_remove_gamma(src: Path, dst: Path, **kwargs: object) -> None:
        nonlocal mutated_delta
        if src == host3 / "gamma-cap":
            shutil.rmtree(src)
        real_rename(src, dst, **kwargs)
        if not mutated_delta and dst == host3 / "delta-cap":
            mutated_delta = True
            (dst / "user-edit.txt").write_text("keep-user-edit", encoding="utf-8")

    monkeypatch.setattr(compose, "rename_with_retry", mutate_delta_and_remove_gamma)
    with pytest.raises(P.PersonalError, match="disappeared concurrently") as exc_info:
        P.discover_skills(dest=host3, source=source, enable=["delta-cap", "gamma-cap"])
    quarantined = list(host3.glob(".hoa-discover-*/.quarantine/delta-cap/user-edit.txt"))
    assert len(quarantined) == 1
    assert quarantined[0].read_text(encoding="utf-8") == "keep-user-edit"
    assert any(".quarantine" in n for n in getattr(exc_info.value, "__notes__", []))


def test_rollback_aborts_and_restores_sibling_modified_concurrently_before_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    _personal_json(host, "update", "--apply", "--add-capability", "beta-cap", "--source", source)
    manifest_before = _manifest(host).read_bytes()
    real_rename = skillfile.rename_with_retry
    injected = False

    def mutate_then_rename(src: Path, dst: Path, **kwargs: object) -> None:
        nonlocal injected
        if not injected and src == host / "beta-cap":
            injected = True
            (src / "concurrent.txt").write_text("do-not-lose", encoding="utf-8")
        real_rename(src, dst, **kwargs)

    monkeypatch.setattr(skillfile, "rename_with_retry", mutate_then_rename)
    with pytest.raises(P.PersonalError, match="snapshot sibling digest mismatch"):
        P.rollback_skill(name="my-flow", dest=host)
    assert (host / "beta-cap" / "concurrent.txt").read_text(encoding="utf-8") == "do-not-lose"
    assert _manifest(host).read_bytes() == manifest_before
    assert not list(host.glob(".hoa-rollback-*"))


def test_commit_recovery_quarantines_concurrently_modified_sibling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")

    def mutate_beta_and_fail_save(*args: object, **kwargs: object) -> None:
        (host / "beta-cap" / "user-edit.txt").write_text("keep-me", encoding="utf-8")
        raise OSError("manifest write failed")

    monkeypatch.setattr(skillfile, "save_manifest", mutate_beta_and_fail_save)
    with pytest.raises(OSError, match="manifest write failed") as exc_info:
        P.update_skill(name="my-flow", dest=host, add_capabilities=["beta-cap"], source=source, apply=True)
    quarantined = list((host / "my-flow" / ".hoa-snapshots").glob("*/.quarantine/beta-cap/user-edit.txt"))
    assert len(quarantined) == 1 and quarantined[0].read_text(encoding="utf-8") == "keep-me"
    assert any(".quarantine" in n for n in getattr(exc_info.value, "__notes__", []))


def test_path_entry_exists_propagates_permission_error_and_post_commit_oserror_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hoa_cli.io import path_entry_exists

    assert path_entry_exists(tmp_path / "does-not-exist") is False
    probe = tmp_path / "locked"
    probe.mkdir()

    def deny_lstat(path: object) -> object:
        if Path(path) == probe:
            raise PermissionError("access denied on lstat")
        return real_lstat(path)

    import os

    real_lstat = os.lstat
    monkeypatch.setattr(os, "lstat", deny_lstat)
    with pytest.raises(PermissionError, match="access denied on lstat"):
        path_entry_exists(probe)
    monkeypatch.undo()

    # Post-commit rollback sibling verification encountering OSError must warn & preserve staging
    # rather than failing an already-committed rollback (inject via Path.open after manifest commit).
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    _personal_json(host, "update", "--apply", "--add-capability", "beta-cap", "--source", source)
    manifest_file = _manifest(host)
    pre_rollback_manifest = manifest_file.read_bytes()
    real_open = Path.open

    def fail_post_commit_staged_open(self: Path, *args: object, **kwargs: object) -> object:
        if (
            any(part.startswith(".hoa-rollback-") for part in self.parts)
            and "beta-cap" in self.parts
            and manifest_file.read_bytes() != pre_rollback_manifest
        ):
            raise PermissionError("transient lock during post-commit verify")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_post_commit_staged_open)
    result = P.rollback_skill(name="my-flow", dest=host)
    assert result["ok"] is True and result["removed_siblings"] == ["beta-cap"]
    assert result.get("cleanup_warnings") and any(
        "unable to verify staged sibling before cleanup" in w for w in result["cleanup_warnings"]
    )
    assert list(host.glob(".hoa-rollback-*/beta-cap/SKILL.md"))


def test_iterative_scc_handles_deep_third_party_chain_and_deep_mixed_cycle(
    tmp_path: Path,
) -> None:
    # Exceed default recursion limit (~1000) via the public check_skills_root API:
    # a 1200-node pure third-party chain must produce zero findings and zero RecursionError,
    # and closing that chain through an HOA-managed skill must report the mixed cycle.
    depth = 1200
    _, host = _init_host(tmp_path, "alpha-cap")
    nodes = [f"tp-{i:04d}" for i in range(depth)]
    for i, node in enumerate(nodes):
        skill_dir = host / node
        skill_dir.mkdir()
        ref_line = (
            f"\nRead ../{nodes[i + 1]}/SKILL.md for context.\n"
            if i + 1 < depth
            else "\nLeaf skill.\n"
        )
        (skill_dir / "SKILL.md").write_text(
            f"---\nname: {node}\ndescription: Third-party skill {node}.\n---\n{ref_line}",
            encoding="utf-8",
        )

    assert P.check_skills_root(host) == []

    # Close the 1200-node third-party chain through HOA-managed `alpha-cap` to form a 1201-node mixed cycle.
    alpha_md = host / "alpha-cap" / "SKILL.md"
    alpha_orig = alpha_md.read_text(encoding="utf-8")
    alpha_md.write_text(
        alpha_orig + f"\nRead ../{nodes[0]}/SKILL.md for context.\n",
        encoding="utf-8",
    )
    (host / nodes[-1] / "SKILL.md").write_text(
        f"---\nname: {nodes[-1]}\ndescription: Third-party skill {nodes[-1]}.\n---\n\nRead ../alpha-cap/SKILL.md for context.\n",
        encoding="utf-8",
    )
    findings = P.check_skills_root(host)
    assert any(
        "reference cycle:" in finding and "alpha-cap" in finding
        for finding in findings
    )


def test_commit_first_file_lock_cleans_snapshot_so_retry_succeeds_after_unlock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    skill_md = host / "my-flow" / "SKILL.md"
    before_bytes = skill_md.read_bytes()
    before_manifest = _manifest(host).read_bytes()
    real_atomic_write = skillfile.atomic_write_bytes
    locked = True

    def locked_skill_write(path: Path, data: bytes, **kwargs: object) -> None:
        if locked and path == skill_md:
            raise PermissionError(13, "Access is denied (WinError 5)")
        real_atomic_write(path, data, **kwargs)

    monkeypatch.setattr(skillfile, "atomic_write_bytes", locked_skill_write)
    with pytest.raises(PermissionError, match="WinError 5"):
        P.apply_proposal(json.loads(FIXTURE.read_bytes()), dest=host, name="my-flow")
    assert skill_md.read_bytes() == before_bytes
    assert _manifest(host).read_bytes() == before_manifest
    assert not list((host / "my-flow" / ".hoa-snapshots").glob("*"))

    # Once the transient lock clears, retrying the exact same update must succeed cleanly
    # rather than failing with "snapshot already exists".
    locked = False
    result = P.apply_proposal(json.loads(FIXTURE.read_bytes()), dest=host, name="my-flow")
    assert result["applied"] is True

    # Symmetric rollback case: first-file lock during rollback must not leave `.hoa-rollback-*`
    # behind when the file was never altered, and retrying after unlock must succeed cleanly.
    before_rb_bytes = skill_md.read_bytes()
    before_rb_manifest = _manifest(host).read_bytes()
    locked = True
    with pytest.raises(PermissionError, match="WinError 5"):
        P.rollback_skill(name="my-flow", dest=host)
    assert skill_md.read_bytes() == before_rb_bytes
    assert _manifest(host).read_bytes() == before_rb_manifest
    assert not list(host.glob(".hoa-rollback-*"))

    locked = False
    rb_result = P.rollback_skill(name="my-flow", dest=host)
    assert rb_result["ok"] is True
    assert not list(host.glob(".hoa-rollback-*"))

    # If rollback recovery succeeds after a lock but removing `.hoa-rollback-*` itself hits a lock,
    # the original exception must be preserved with a note naming the leftover staging directory.
    P.apply_proposal(json.loads(FIXTURE.read_bytes()), dest=host, name="my-flow")
    real_rmtree = skillfile.shutil.rmtree

    def locked_rollback_cleanup(path: object, *args: object, **kwargs: object) -> None:
        if ".hoa-rollback-" in str(path):
            raise PermissionError("staging backup locked")
        real_rmtree(path, *args, **kwargs)

    locked = True
    monkeypatch.setattr(skillfile.shutil, "rmtree", locked_rollback_cleanup)
    with pytest.raises(PermissionError, match="WinError 5") as exc_info:
        P.rollback_skill(name="my-flow", dest=host)
    notes = getattr(exc_info.value, "__notes__", [])
    assert any(".hoa-rollback-" in n and "staging backup locked" in n for n in notes)
    assert list(host.glob(".hoa-rollback-*"))


def test_partial_file_recovery_restores_remaining_files_when_first_file_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Multi-file commit recovery: when both SKILL.md and agents/openai.yaml change and
    # manifest save fails, a lock on restoring SKILL.md must still restore agents/openai.yaml.
    _, host = _init_host(tmp_path, "alpha-cap")
    skill_dir = host / "my-flow"
    skill_md = skill_dir / "SKILL.md"
    sidecar = skill_dir / "agents" / "openai.yaml"
    orig_skill = skill_md.read_bytes()
    orig_sidecar = sidecar.read_bytes()
    import copy

    manifest = skillfile.load_manifest(skill_dir)
    updated = copy.deepcopy(manifest)
    real_atomic_write = skillfile.atomic_write_bytes
    save_failed = False

    def fail_save(*args: object, **kwargs: object) -> None:
        nonlocal save_failed
        save_failed = True
        raise OSError("manifest write failed")

    def lock_skill_on_recovery(path: Path, data: bytes, **kwargs: object) -> None:
        if save_failed and path == skill_md:
            raise PermissionError("SKILL.md locked on restore")
        real_atomic_write(path, data, **kwargs)

    monkeypatch.setattr(skillfile, "save_manifest", fail_save)
    monkeypatch.setattr(skillfile, "atomic_write_bytes", lock_skill_on_recovery)
    with pytest.raises(OSError, match="manifest write failed") as exc_info:
        skillfile.commit_skill_change(
            skill_dir,
            manifest,
            updated,
            "evolution",
            evolution_files={
                "SKILL.md": orig_skill + b"\n# mutated\n",
                "agents/openai.yaml": orig_sidecar + b"# mutated\n",
            },
            expected_files={
                "SKILL.md": orig_skill,
                "agents/openai.yaml": orig_sidecar,
            },
        )
    assert sidecar.read_bytes() == orig_sidecar
    assert skill_md.read_bytes() != orig_skill
    notes = getattr(exc_info.value, "__notes__", [])
    assert any("files (SKILL.md):" in n and "SKILL.md locked on restore" in n for n in notes)


def test_hoa_reachable_third_party_cycle_is_detected(tmp_path: Path) -> None:
    # hoa-managed (alpha-cap) -> tp-a -> tp-b -> tp-a:
    # The cycle itself contains only third-party nodes, but is reachable from HOA, so
    # check_skills_root must fail closed and report it while still ignoring an unrelated
    # third-party cycle (tp-u <-> tp-v).
    _, host = _init_host(tmp_path, "alpha-cap")
    for name, target in (
        ("tp-a", "tp-b"),
        ("tp-b", "tp-a"),
        ("tp-u", "tp-v"),
        ("tp-v", "tp-u"),
    ):
        d = host / name
        d.mkdir()
        (d / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Third-party {name}.\n---\n\nRead ../{target}/SKILL.md for context.\n",
            encoding="utf-8",
        )
    # Before HOA points to tp-a, both third-party cycles are unrelated and ignored.
    assert P.check_skills_root(host) == []

    alpha_md = host / "alpha-cap" / "SKILL.md"
    alpha_md.write_text(
        alpha_md.read_text(encoding="utf-8") + "\nRead ../tp-a/SKILL.md for context.\n",
        encoding="utf-8",
    )
    findings = P.check_skills_root(host)
    assert any("reference cycle:" in f and "tp-a" in f and "tp-b" in f for f in findings)
    assert not any("tp-u" in f or "tp-v" in f for f in findings)


def test_rollback_post_commit_verification_interrupt_attaches_note_and_preserves_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")
    _personal_json(host, "update", "--apply", "--add-capability", "beta-cap", "--source", source)
    manifest_file = _manifest(host)
    pre_rollback_manifest = manifest_file.read_bytes()
    real_open = Path.open

    def interrupt_post_commit_verify(self: Path, *args: object, **kwargs: object) -> object:
        if (
            any(part.startswith(".hoa-rollback-") for part in self.parts)
            and "beta-cap" in self.parts
            and manifest_file.read_bytes() != pre_rollback_manifest
        ):
            raise KeyboardInterrupt("ctrl-c during post-rollback verify")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", interrupt_post_commit_verify)
    with pytest.raises(KeyboardInterrupt, match="ctrl-c during post-rollback verify") as exc_info:
        P.rollback_skill(name="my-flow", dest=host)
    notes = getattr(exc_info.value, "__notes__", [])
    assert any("rollback committed" in n and ".hoa-rollback-" in n for n in notes)
    assert manifest_file.read_bytes() != pre_rollback_manifest
    assert list(host.glob(".hoa-rollback-*/beta-cap/SKILL.md"))

    # Interrupt during post-rollback rmtree cleanup must also attach a committed-status note.
    monkeypatch.undo()
    _personal_json(host, "update", "--apply", "--add-capability", "beta-cap", "--source", source)
    real_rmtree = skillfile.shutil.rmtree

    def interrupt_cleanup_rmtree(path: object, *args: object, **kwargs: object) -> None:
        if ".hoa-rollback-" in str(path):
            raise KeyboardInterrupt("ctrl-c during post-rollback rmtree")
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(skillfile.shutil, "rmtree", interrupt_cleanup_rmtree)
    with pytest.raises(KeyboardInterrupt, match="ctrl-c during post-rollback rmtree") as exc_info2:
        P.rollback_skill(name="my-flow", dest=host)
    notes2 = getattr(exc_info2.value, "__notes__", [])
    assert any("rollback committed" in n and ".hoa-rollback-" in n for n in notes2)


def test_promotion_post_commit_backup_verify_interrupt_preserves_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hoa_cli.personal import compose

    # 1) Existing hidden skill enabled via discover_skills: interrupt during `.previous`
    # digest verification preserves staging and attaches committed-status note.
    source = _source(tmp_path, "alpha-cap")
    host = tmp_path / "host"
    host.mkdir()
    real_exists = compose.path_entry_exists

    def interrupt_after_promote(path: Path) -> bool:
        if path.parent.name == ".previous":
            raise KeyboardInterrupt("ctrl-c during post-promotion verify")
        return real_exists(path)

    _write_skill(source / "skills", "engineering", "gamma-cap", hidden=True)
    shutil.copytree(source / "skills" / "engineering" / "gamma-cap", host / "gamma-cap")
    monkeypatch.setattr(compose, "path_entry_exists", interrupt_after_promote)
    with pytest.raises(KeyboardInterrupt, match="ctrl-c during post-promotion verify") as exc_info:
        P.discover_skills(dest=host, source=source, enable=["gamma-cap"])
    notes = getattr(exc_info.value, "__notes__", [])
    assert any("promotion committed" in n and ".hoa-discover-" in n for n in notes)
    assert list(host.glob(".hoa-discover-*"))
    monkeypatch.undo()

    # 2) Purely new package promotion (empty `.previous`): interrupting post-promotion
    # verification MUST still preserve staging (would fail without `recovery_state["committed"]`).
    host_new = tmp_path / "host-new"
    host_new.mkdir()
    real_promote = compose._promote_packages

    class InterruptOnSecondGet(dict):
        def __init__(self) -> None:
            super().__init__()
            self._gets = 0

        def get(self, key: object, default: object = None) -> object:
            self._gets += 1
            # First `.get()` happens during promotion loop; second happens during post-promotion
            # verification after `recovery_state["committed"] = True` with `.previous` empty.
            if self._gets > len(self):
                raise KeyboardInterrupt("ctrl-c during post-promotion verify on empty .previous")
            return super().get(key, default)

    def promote_with_interrupting_digests(
        dest: Path,
        staged: dict[Path, Path],
        staging: Path,
        *,
        expected_digests: dict[Path, str | None] | None = None,
        recovery_state: dict[str, bool] | None = None,
    ) -> list[str]:
        wrapped = InterruptOnSecondGet()
        if expected_digests:
            wrapped.update(expected_digests)
        return real_promote(
            dest,
            staged,
            staging,
            expected_digests=wrapped,
            recovery_state=recovery_state,
        )

    monkeypatch.setattr(compose, "_promote_packages", promote_with_interrupting_digests)
    with pytest.raises(
        KeyboardInterrupt, match="ctrl-c during post-promotion verify on empty .previous"
    ) as exc_info_new:
        P.init_skill(
            name="my-flow",
            dest=host_new,
            source=source,
            capabilities=["alpha-cap"],
            triggers=["ship release"],
        )
    notes_new = getattr(exc_info_new.value, "__notes__", [])
    assert any("promotion committed" in n and ".hoa-init-" in n for n in notes_new)
    assert (host_new / "alpha-cap" / "SKILL.md").is_file()
    staging_dirs = list(host_new.glob(".hoa-init-*"))
    assert len(staging_dirs) == 1
    assert list((staging_dirs[0] / ".previous").iterdir()) == []


def test_recovery_cleanup_interrupt_preserves_original_error_and_notes_leftover_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    before_skill = (host / "my-flow" / "SKILL.md").read_bytes()
    before_manifest = _manifest(host).read_bytes()
    real_rmtree = skillfile.shutil.rmtree

    def fail_save(*args: object, **kwargs: object) -> None:
        raise OSError("disk full")

    def interrupt_snapshot_rmtree(path: object, *args: object, **kwargs: object) -> None:
        if ".hoa-snapshots" in str(path):
            raise KeyboardInterrupt("ctrl-c during recovery rmtree")
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(skillfile, "save_manifest", fail_save)
    monkeypatch.setattr(skillfile.shutil, "rmtree", interrupt_snapshot_rmtree)
    with pytest.raises(OSError, match="disk full") as exc_info:
        P.apply_proposal(json.loads(FIXTURE.read_bytes()), dest=host, name="my-flow")
    assert (host / "my-flow" / "SKILL.md").read_bytes() == before_skill
    assert _manifest(host).read_bytes() == before_manifest
    notes = getattr(exc_info.value, "__notes__", [])
    assert any(".hoa-snapshots" in n and "ctrl-c during recovery rmtree" in n for n in notes)

    # Recovery-time staging inspection and empty-directory rmdir interrupts must also
    # keep the original transaction exception primary with a diagnostic note.
    monkeypatch.undo()
    from hoa_cli.personal import compose

    source = _source(tmp_path, "alpha-cap")
    host2 = tmp_path / "host-inspect-interrupt"
    host2.mkdir()
    real_exists = compose.path_entry_exists

    def interrupt_staging_inspect(path: Path) -> bool:
        if path.name == ".previous":
            raise KeyboardInterrupt("ctrl-c during staging inspect")
        return real_exists(path)

    monkeypatch.setattr(compose, "path_entry_exists", interrupt_staging_inspect)
    monkeypatch.setattr(
        compose,
        "check_skills_root",
        lambda *a, **kw: ["forced validation failure"],
    )
    with pytest.raises(P.PersonalError, match="forced validation failure") as exc_info2:
        P.init_skill(
            name="my-flow",
            dest=host2,
            source=source,
            capabilities=["alpha-cap"],
            triggers=["ship release"],
        )
    notes2 = getattr(exc_info2.value, "__notes__", [])
    assert any(".hoa-init-" in n and "ctrl-c during staging inspect" in n for n in notes2)
    assert list(host2.glob(".hoa-init-*"))
    monkeypatch.undo()

    # Interrupted rmdir of snapshot parent during commit recovery keeps primary OSError.
    host3 = tmp_path / "host-rmdir-interrupt"
    _, host3 = _init_host(tmp_path / "sub3", "alpha-cap")
    real_rmdir = Path.rmdir

    def interrupt_snapshot_parent_rmdir(self: Path) -> None:
        if self.name == ".hoa-snapshots":
            raise KeyboardInterrupt("ctrl-c during rmdir")
        real_rmdir(self)

    monkeypatch.setattr(skillfile, "save_manifest", fail_save)
    monkeypatch.setattr(Path, "rmdir", interrupt_snapshot_parent_rmdir)
    with pytest.raises(OSError, match="disk full") as exc_info3:
        P.apply_proposal(json.loads(FIXTURE.read_bytes()), dest=host3, name="my-flow")
    notes3 = getattr(exc_info3.value, "__notes__", [])
    assert any(".hoa-snapshots" in n and "ctrl-c during rmdir" in n for n in notes3)


def test_readonly_staged_files_cleanup_across_init_discover_and_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno
    import stat
    import subprocess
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
            with pytest.raises(P.PersonalError, match="forced init validation failure") as exc_init:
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
        gamma_ro = source / "skills" / "engineering" / "gamma-cap" / "assets" / "ro-gamma.txt"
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
        shutil.copytree(source / "skills" / "engineering" / "gamma-cap", host_disc / "gamma-cap")
        disc_report = P.discover_skills(dest=host_disc, source=source, enable=["gamma-cap"])
        assert disc_report["ok"] is True
        assert "cleanup_warnings" not in disc_report
        assert not list(host_disc.glob(".hoa-discover-*"))
        assert stat.S_IMODE(os.lstat(gamma_ro).st_mode) == orig_gamma_mode
        assert gamma_ro.read_text(encoding="utf-8") == "gamma-readonly\n"

        # 3) rollback_snapshot: rolling back an added capability containing read-only files
        # cleans up `.hoa-rollback-*` staging with no cleanup_warnings and preserves rollback guarantees.
        _write_skill(source / "skills", "engineering", "beta-cap")
        beta_ro = source / "skills" / "engineering" / "beta-cap" / "assets" / "ro-beta.txt"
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
            host_rb, "update", "--apply", "--add-capability", "beta-cap", "--source", source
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
            host_rb, "update", "--apply", "--add-capability", "beta-cap", "--source", source
        )
        assert (host_rb / "beta-cap" / "assets" / "ro-beta.txt").is_file()
        with monkeypatch.context() as mp:
            mp.setattr(
                skillfile,
                "save_manifest",
                lambda *a, **kw: (_ for _ in ()).throw(OSError("forced rollback manifest fail")),
            )
            with pytest.raises(OSError, match="forced rollback manifest fail") as exc_rb:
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
            disc_hl = P.discover_skills(dest=host_hl, source=source, enable=["gamma-cap"])
            assert disc_hl["ok"] is True
            assert disc_hl.get("cleanup_warnings")
            assert getattr(os.lstat(gamma_ro), "st_file_attributes", 0) == gamma_ro_attrs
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

        def always_deny_unlink(path: object, *args: object, **kwargs: object) -> None:
            nonlocal unlink_attempts
            if os.fsdecode(path).endswith("held.txt"):
                unlink_attempts += 1
                raise PermissionError(errno.EACCES, "file held open by another process")
            real_unlink(path, *args, **kwargs)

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

            def fail_restore_chmod(path: object, mode: int, *args: object, **kwargs: object) -> None:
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
                    ["fsutil", "file", "setCaseSensitiveInfo", str(mixed_dir), "enable"],
                    capture_output=True,
                    text=True,
                )
                upper_ro = mixed_dir / "Data.txt"
                lower_ro = mixed_dir / "data.txt"
                upper_ro.write_text("upper\n", encoding="utf-8")
                lower_ro.write_text("lower\n", encoding="utf-8")
                os.chmod(upper_ro, stat.S_IREAD)
                os.chmod(lower_ro, stat.S_IREAD)
                assert sorted(p.name for p in mixed_dir.iterdir()) == ["Data.txt", "data.txt"]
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

                def strict_case_lstat(path: object, *args: object, **kwargs: object) -> os.stat_result:
                    p_str = os.fsdecode(path)
                    if "mixedcaseassets" in p_str:
                        raise FileNotFoundError(errno.ENOENT, "lowercased ancestor rejected", p_str)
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

        def always_deny_rmdir(path: object, *args: object, **kwargs: object) -> None:
            nonlocal rmdir_attempts
            if os.fsdecode(path).endswith("sub"):
                rmdir_attempts += 1
                raise PermissionError(errno.EACCES, "directory handle locked")
            real_rmdir(path, *args, **kwargs)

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


def test_cleanup_exception_notes_preserved_at_transaction_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify cleanup exception notes propagate through init, discover, and rollback reporting boundaries."""
    import errno
    import stat
    import hoa_cli.personal.compose as compose
    import hoa_cli.personal.skillfile as skillfile
    from hoa_cli.io import format_exception_with_notes, is_benign_cleanup_absence

    # 1) Direct formatting behavior: ordinary error without notes stays clean; notes join verbatim.
    plain_err = PermissionError(errno.EACCES, "plain unlink denied")
    assert format_exception_with_notes(plain_err) == str(plain_err)
    assert is_benign_cleanup_absence(plain_err) is False
    plain_missing = FileNotFoundError(errno.ENOENT, "staging already gone")
    assert is_benign_cleanup_absence(plain_missing) is True
    blank_note_missing = FileNotFoundError(errno.ENOENT, "staging already gone")
    blank_note_missing.add_note("   ")
    assert is_benign_cleanup_absence(blank_note_missing) is True
    noted_missing = FileNotFoundError(errno.ENOENT, "vanished on retry")
    noted_missing.add_note("cleanup retry failed and could not restore read-only permissions on staged.txt: restore denied")
    assert is_benign_cleanup_absence(noted_missing) is False
    noted_err = PermissionError(errno.EACCES, "retry unlink denied")
    noted_err.add_note("cleanup retry failed and could not restore read-only permissions on staged.txt: restore denied")
    formatted = format_exception_with_notes(noted_err)
    assert "retry unlink denied" in formatted
    assert "could not restore read-only permissions" in formatted
    assert "restore denied" in formatted

    source = _source(tmp_path, "alpha-cap", "beta-cap", "gamma-cap", hidden=("gamma-cap",))
    cap_dirs = {
        cap: next((source / "skills").glob(f"*/{cap}"))
        for cap in ("alpha-cap", "beta-cap", "gamma-cap")
    }
    for cap, cap_dir in cap_dirs.items():
        assets = cap_dir / "assets"
        assets.mkdir(parents=True, exist_ok=True)
        ro = assets / f"ro-{cap}.txt"
        ro.write_text(f"{cap}-readonly\n", encoding="utf-8")
        os.chmod(ro, stat.S_IREAD)

    def _make_noted_cleanup_error(staging: Path, *, with_note: bool) -> PermissionError:
        err = PermissionError(errno.EACCES, "unlink retry denied")
        if with_note:
            err.add_note(
                f"cleanup retry failed and could not restore read-only permissions on "
                f"{staging / 'held.txt'}: restore chmod blocked"
            )
        return err

    def _make_absence_error(staging: Path, *, with_note: bool) -> FileNotFoundError:
        err = FileNotFoundError(errno.ENOENT, "vanished on retry")
        if with_note:
            err.add_note(
                f"cleanup retry failed and could not restore read-only permissions on "
                f"{staging / 'held.txt'}: restore chmod blocked"
            )
        return err

    try:
        # 2) Post-commit warning paths across init, discover, and rollback:
        #    both noted (unlink + restore failure) and ordinary no-note errors.
        for with_note in (True, False):
            suffix = "noted" if with_note else "plain"

            # 2a) init_skill post-commit staging cleanup warning
            host_init = tmp_path / f"host-init-warn-{suffix}"
            with monkeypatch.context() as mp:
                def fail_init_cleanup(path: Path, *, _wn: bool = with_note) -> None:
                    raise _make_noted_cleanup_error(path, with_note=_wn)

                mp.setattr(compose, "remove_tree_readonly_safe", fail_init_cleanup)
                report_init = P.init_skill(
                    name="my-flow",
                    dest=host_init,
                    capabilities=["alpha-cap"],
                    triggers=["ship release"],
                    source=source,
                )
            warnings = report_init.get("cleanup_warnings") or []
            assert len(warnings) == 1
            assert "unlink retry denied" in warnings[0]
            if with_note:
                assert "could not restore read-only permissions" in warnings[0]
                assert "restore chmod blocked" in warnings[0]
            else:
                assert "could not restore read-only permissions" not in warnings[0]

            # 2b) discover_skills post-commit staging cleanup warning
            host_disc = tmp_path / f"host-disc-warn-{suffix}"
            host_disc.mkdir()
            with monkeypatch.context() as mp:
                def fail_disc_cleanup(path: Path, *, _wn: bool = with_note) -> None:
                    raise _make_noted_cleanup_error(path, with_note=_wn)

                mp.setattr(compose, "remove_tree_readonly_safe", fail_disc_cleanup)
                report_disc = P.discover_skills(
                    dest=host_disc, source=source, enable=["gamma-cap"]
                )
            warnings = report_disc.get("cleanup_warnings") or []
            assert len(warnings) == 1
            assert "unlink retry denied" in warnings[0]
            if with_note:
                assert "could not restore read-only permissions" in warnings[0]
                assert "restore chmod blocked" in warnings[0]
            else:
                assert "could not restore read-only permissions" not in warnings[0]

            # 2c) rollback_skill post-commit staging cleanup warning
            host_rb = tmp_path / f"host-rb-warn-{suffix}"
            P.init_skill(
                name="my-flow",
                dest=host_rb,
                capabilities=["alpha-cap"],
                triggers=["ship release"],
                source=source,
            )
            _personal_json(
                host_rb, "update", "--apply", "--add-capability", "beta-cap", "--source", source
            )
            with monkeypatch.context() as mp:
                def fail_rb_cleanup(path: Path, *, _wn: bool = with_note) -> None:
                    raise _make_noted_cleanup_error(path, with_note=_wn)

                mp.setattr(skillfile, "remove_tree_readonly_safe", fail_rb_cleanup)
                report_rb = P.rollback_skill(name="my-flow", dest=host_rb)
            warnings = report_rb.get("cleanup_warnings") or []
            assert len(warnings) == 1
            assert "unlink retry denied" in warnings[0]
            if with_note:
                assert "could not restore read-only permissions" in warnings[0]
                assert "restore chmod blocked" in warnings[0]
            else:
                assert "could not restore read-only permissions" not in warnings[0]

        # 3) Recovery-path exception note preservation across init, discover, and rollback
        #    (both pre-mutation and post-mutation rollback abort) without masking the primary error.
        # 3a) init_skill abort recovery
        host_init_abort = tmp_path / "host-init-abort-noted"
        with monkeypatch.context() as mp:
            mp.setattr(
                compose,
                "check_skills_root",
                lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("forced init failure")),
            )
            mp.setattr(
                compose,
                "remove_tree_readonly_safe",
                lambda p: (_ for _ in ()).throw(_make_noted_cleanup_error(p, with_note=True)),
            )
            with pytest.raises(RuntimeError, match="forced init failure") as exc_init:
                P.init_skill(
                    name="my-flow",
                    dest=host_init_abort,
                    capabilities=["alpha-cap"],
                    triggers=["ship release"],
                    source=source,
                )
        init_notes = "\n".join(getattr(exc_init.value, "__notes__", []))
        assert "unlink retry denied" in init_notes
        assert "restore chmod blocked" in init_notes

        # 3b) discover_skills abort recovery
        host_disc_abort = tmp_path / "host-disc-abort-noted"
        host_disc_abort.mkdir()
        with monkeypatch.context() as mp:
            mp.setattr(
                compose,
                "check_skills_root",
                lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("forced discover failure")),
            )
            mp.setattr(
                compose,
                "remove_tree_readonly_safe",
                lambda p: (_ for _ in ()).throw(_make_noted_cleanup_error(p, with_note=True)),
            )
            with pytest.raises(RuntimeError, match="forced discover failure") as exc_disc:
                P.discover_skills(dest=host_disc_abort, source=source, enable=["gamma-cap"])
        disc_notes = "\n".join(getattr(exc_disc.value, "__notes__", []))
        assert "unlink retry denied" in disc_notes
        assert "restore chmod blocked" in disc_notes

        # 3c) rollback_skill pre-mutation abort recovery (before siblings_mutated)
        host_rb_pre = tmp_path / "host-rb-pre-abort-noted"
        P.init_skill(
            name="my-flow",
            dest=host_rb_pre,
            capabilities=["alpha-cap"],
            triggers=["ship release"],
            source=source,
        )
        _personal_json(
            host_rb_pre, "update", "--apply", "--add-capability", "beta-cap", "--source", source
        )
        with monkeypatch.context() as mp:
            real_mkdir = Path.mkdir

            def fail_current_backup_mkdir(self: Path, *a: object, **kw: object) -> None:
                if self.name == ".current" and self.parent.name.startswith(".hoa-rollback-"):
                    raise OSError("forced pre-mutation rollback failure")
                real_mkdir(self, *a, **kw)

            mp.setattr(Path, "mkdir", fail_current_backup_mkdir)
            mp.setattr(
                skillfile,
                "remove_tree_readonly_safe",
                lambda p: (_ for _ in ()).throw(_make_noted_cleanup_error(p, with_note=True)),
            )
            with pytest.raises(
                OSError, match="forced pre-mutation rollback failure"
            ) as exc_rb_pre:
                P.rollback_skill(name="my-flow", dest=host_rb_pre)
        rb_pre_notes = "\n".join(getattr(exc_rb_pre.value, "__notes__", []))
        assert "unlink retry denied" in rb_pre_notes
        assert "restore chmod blocked" in rb_pre_notes

        # 3d) rollback_skill post-mutation recovery (after siblings_mutated)
        host_rb_post = tmp_path / "host-rb-post-abort-noted"
        P.init_skill(
            name="my-flow",
            dest=host_rb_post,
            capabilities=["alpha-cap"],
            triggers=["ship release"],
            source=source,
        )
        _personal_json(
            host_rb_post, "update", "--apply", "--add-capability", "beta-cap", "--source", source
        )
        with monkeypatch.context() as mp:
            mp.setattr(
                skillfile,
                "save_manifest",
                lambda *a, **kw: (_ for _ in ()).throw(
                    OSError("forced post-mutation rollback failure")
                ),
            )
            mp.setattr(
                skillfile,
                "remove_tree_readonly_safe",
                lambda p: (_ for _ in ()).throw(_make_noted_cleanup_error(p, with_note=True)),
            )
            with pytest.raises(
                OSError, match="forced post-mutation rollback failure"
            ) as exc_rb_post:
                P.rollback_skill(name="my-flow", dest=host_rb_post)
        rb_post_notes = "\n".join(getattr(exc_rb_post.value, "__notes__", []))
        assert "unlink retry denied" in rb_post_notes
        assert "restore chmod blocked" in rb_post_notes

        # 4) End-to-end Windows test through real remove_tree_readonly_safe() (no helper stub):
        #    inject real os.unlink + second os.chmod failure on a read-only staged file during
        #    both a post-commit warning path (discover_skills) and a recovery path (init_skill),
        #    proving both unlink and restoration diagnostics reach the caller intact.
        if os.name == "nt":
            host_e2e_warn = tmp_path / "host-e2e-warn"
            host_e2e_warn.mkdir()
            # Pre-install gamma-cap so discover_skills backs it up into staging/.previous,
            # leaving its read-only ro-gamma.txt inside staging for post-promotion cleanup.
            shutil.copytree(
                cap_dirs["gamma-cap"],
                host_e2e_warn / "gamma-cap",
            )
            os.chmod(
                host_e2e_warn / "gamma-cap" / "assets" / "ro-gamma-cap.txt",
                stat.S_IREAD,
            )
            real_unlink = os.unlink
            real_chmod = os.chmod
            e2e_unlink_calls = 0
            e2e_chmod_calls = 0

            def e2e_deny_unlink(path: object, *a: object, **kw: object) -> None:
                nonlocal e2e_unlink_calls
                p_str = os.fsdecode(path)
                if p_str.endswith("ro-gamma-cap.txt") and ".hoa-discover-" in p_str:
                    e2e_unlink_calls += 1
                    raise PermissionError(errno.EACCES, "e2e staged unlink locked")
                real_unlink(path, *a, **kw)

            def e2e_fail_restore_chmod(
                path: object, mode: int, *a: object, **kw: object
            ) -> None:
                nonlocal e2e_chmod_calls
                p_str = os.fsdecode(path)
                # Staging copies can call chmod via copystat before cleanup starts.
                if (
                    e2e_unlink_calls > 0
                    and p_str.endswith("ro-gamma-cap.txt")
                    and ".hoa-discover-" in p_str
                ):
                    e2e_chmod_calls += 1
                    if e2e_chmod_calls == 2:
                        raise PermissionError(errno.EACCES, "e2e restore chmod denied")
                real_chmod(path, mode, *a, **kw)

            with monkeypatch.context() as mp:
                mp.setattr(os, "unlink", e2e_deny_unlink)
                mp.setattr(os, "chmod", e2e_fail_restore_chmod)
                e2e_disc = P.discover_skills(
                    dest=host_e2e_warn, source=source, enable=["gamma-cap"]
                )
            assert e2e_disc["ok"] is True
            assert e2e_unlink_calls == 2
            assert e2e_chmod_calls == 2
            e2e_warnings = e2e_disc.get("cleanup_warnings") or []
            assert len(e2e_warnings) == 1
            assert "e2e staged unlink locked" in e2e_warnings[0]
            assert "could not restore read-only permissions" in e2e_warnings[0]
            assert "e2e restore chmod denied" in e2e_warnings[0]

            # End-to-end recovery path via real remove_tree_readonly_safe() in init_skill:
            host_e2e_rec = tmp_path / "host-e2e-rec"
            rec_unlink_calls = 0
            rec_chmod_calls = 0

            def e2e_rec_deny_unlink(path: object, *a: object, **kw: object) -> None:
                nonlocal rec_unlink_calls
                p_str = os.fsdecode(path)
                if p_str.endswith("ro-alpha-cap.txt") and ".hoa-init-" in p_str:
                    rec_unlink_calls += 1
                    raise PermissionError(errno.EACCES, "e2e rec unlink locked")
                real_unlink(path, *a, **kw)

            def e2e_rec_fail_restore_chmod(
                path: object, mode: int, *a: object, **kw: object
            ) -> None:
                nonlocal rec_chmod_calls
                p_str = os.fsdecode(path)
                if (
                    rec_unlink_calls > 0
                    and p_str.endswith("ro-alpha-cap.txt")
                    and ".hoa-init-" in p_str
                ):
                    rec_chmod_calls += 1
                    if rec_chmod_calls == 2:
                        raise PermissionError(errno.EACCES, "e2e rec restore chmod denied")
                real_chmod(path, mode, *a, **kw)

            with monkeypatch.context() as mp:
                mp.setattr(
                    compose,
                    "check_skills_root",
                    lambda *a, **kw: (_ for _ in ()).throw(
                        RuntimeError("forced e2e init abort")
                    ),
                )
                mp.setattr(os, "unlink", e2e_rec_deny_unlink)
                mp.setattr(os, "chmod", e2e_rec_fail_restore_chmod)
                with pytest.raises(
                    RuntimeError, match="forced e2e init abort"
                ) as exc_e2e_rec:
                    P.init_skill(
                        name="my-flow",
                        dest=host_e2e_rec,
                        capabilities=["alpha-cap"],
                        triggers=["ship release"],
                        source=source,
                    )
            assert rec_unlink_calls == 2
            assert rec_chmod_calls == 2
            e2e_rec_notes = "\n".join(getattr(exc_e2e_rec.value, "__notes__", []))
            assert "e2e rec unlink locked" in e2e_rec_notes
            assert "could not restore read-only permissions" in e2e_rec_notes
            assert "e2e rec restore chmod denied" in e2e_rec_notes

            # End-to-end rollback paths via real remove_tree_readonly_safe() (warning & recovery):
            host_e2e_rb_warn = tmp_path / "host-e2e-rb-warn"
            P.init_skill(
                name="my-flow",
                dest=host_e2e_rb_warn,
                capabilities=["alpha-cap"],
                triggers=["ship release"],
                source=source,
            )
            _personal_json(
                host_e2e_rb_warn,
                "update",
                "--apply",
                "--add-capability",
                "beta-cap",
                "--source",
                source,
            )
            os.chmod(
                host_e2e_rb_warn / "beta-cap" / "assets" / "ro-beta-cap.txt",
                stat.S_IREAD,
            )
            rb_warn_unlink_calls = 0
            rb_warn_chmod = 0

            def e2e_rb_warn_unlink(path: object, *a: object, **kw: object) -> None:
                nonlocal rb_warn_unlink_calls
                p_str = os.fsdecode(path)
                if p_str.endswith("ro-beta-cap.txt") and ".hoa-rollback-" in p_str:
                    rb_warn_unlink_calls += 1
                    raise PermissionError(errno.EACCES, "e2e rb warn unlink locked")
                real_unlink(path, *a, **kw)

            def e2e_rb_warn_chmod(
                path: object, mode: int, *a: object, **kw: object
            ) -> None:
                nonlocal rb_warn_chmod
                p_str = os.fsdecode(path)
                if (
                    rb_warn_unlink_calls > 0
                    and p_str.endswith("ro-beta-cap.txt")
                    and ".hoa-rollback-" in p_str
                ):
                    rb_warn_chmod += 1
                    if rb_warn_chmod == 2:
                        raise PermissionError(errno.EACCES, "e2e rb warn restore denied")
                real_chmod(path, mode, *a, **kw)

            with monkeypatch.context() as mp:
                mp.setattr(os, "unlink", e2e_rb_warn_unlink)
                mp.setattr(os, "chmod", e2e_rb_warn_chmod)
                e2e_rb = P.rollback_skill(name="my-flow", dest=host_e2e_rb_warn)
            assert rb_warn_unlink_calls == 2
            assert rb_warn_chmod == 2
            rb_warnings = e2e_rb.get("cleanup_warnings") or []
            assert len(rb_warnings) == 1
            assert "e2e rb warn unlink locked" in rb_warnings[0]
            assert "could not restore read-only permissions" in rb_warnings[0]
            assert "e2e rb warn restore denied" in rb_warnings[0]

        # 5) Cleanup absence classification across all 7 staging cleanup boundaries
        #    (init, discover, rollback on both post-commit warning and abort-recovery paths):
        #    - plain FileNotFoundError (no notes): benign, suppressed (no warning / no recovery note)
        #    - noted FileNotFoundError (attached recovery failure): NEVER swallowed; surfaces both
        #      the FileNotFoundError and the attached note without masking primary exceptions.
        for with_note in (False, True):
            tag = "noted-fnf" if with_note else "plain-fnf"

            # 5a) init_skill post-commit staging cleanup
            host_i = tmp_path / f"host-init-{tag}"
            with monkeypatch.context() as mp:
                mp.setattr(
                    compose,
                    "remove_tree_readonly_safe",
                    lambda p, _wn=with_note: (_ for _ in ()).throw(
                        _make_absence_error(p, with_note=_wn)
                    ),
                )
                rep_i = P.init_skill(
                    name="my-flow",
                    dest=host_i,
                    capabilities=["alpha-cap"],
                    triggers=["ship release"],
                    source=source,
                )
            if with_note:
                w = rep_i.get("cleanup_warnings") or []
                assert len(w) == 1
                assert "vanished on retry" in w[0] and "restore chmod blocked" in w[0]
            else:
                assert not rep_i.get("cleanup_warnings")

            # 5b) init_skill abort recovery
            host_ia = tmp_path / f"host-init-abort-{tag}"
            with monkeypatch.context() as mp:
                mp.setattr(
                    compose,
                    "check_skills_root",
                    lambda *a, **kw: (_ for _ in ()).throw(
                        RuntimeError("primary init fnf abort")
                    ),
                )
                mp.setattr(
                    compose,
                    "remove_tree_readonly_safe",
                    lambda p, _wn=with_note: (_ for _ in ()).throw(
                        _make_absence_error(p, with_note=_wn)
                    ),
                )
                with pytest.raises(
                    RuntimeError, match="primary init fnf abort"
                ) as exc_ia:
                    P.init_skill(
                        name="my-flow",
                        dest=host_ia,
                        capabilities=["alpha-cap"],
                        triggers=["ship release"],
                        source=source,
                    )
            ia_notes = "\n".join(getattr(exc_ia.value, "__notes__", []))
            if with_note:
                assert "vanished on retry" in ia_notes and "restore chmod blocked" in ia_notes
            else:
                assert ia_notes == ""

            # 5c) discover_skills post-commit staging cleanup
            host_d = tmp_path / f"host-disc-{tag}"
            host_d.mkdir()
            with monkeypatch.context() as mp:
                mp.setattr(
                    compose,
                    "remove_tree_readonly_safe",
                    lambda p, _wn=with_note: (_ for _ in ()).throw(
                        _make_absence_error(p, with_note=_wn)
                    ),
                )
                rep_d = P.discover_skills(
                    dest=host_d, source=source, enable=["gamma-cap"]
                )
            if with_note:
                w = rep_d.get("cleanup_warnings") or []
                assert len(w) == 1
                assert "vanished on retry" in w[0] and "restore chmod blocked" in w[0]
            else:
                assert not rep_d.get("cleanup_warnings")

            # 5d) discover_skills abort recovery
            host_da = tmp_path / f"host-disc-abort-{tag}"
            host_da.mkdir()
            with monkeypatch.context() as mp:
                mp.setattr(
                    compose,
                    "check_skills_root",
                    lambda *a, **kw: (_ for _ in ()).throw(
                        RuntimeError("primary disc fnf abort")
                    ),
                )
                mp.setattr(
                    compose,
                    "remove_tree_readonly_safe",
                    lambda p, _wn=with_note: (_ for _ in ()).throw(
                        _make_absence_error(p, with_note=_wn)
                    ),
                )
                with pytest.raises(
                    RuntimeError, match="primary disc fnf abort"
                ) as exc_da:
                    P.discover_skills(
                        dest=host_da, source=source, enable=["gamma-cap"]
                    )
            da_notes = "\n".join(getattr(exc_da.value, "__notes__", []))
            if with_note:
                assert "vanished on retry" in da_notes and "restore chmod blocked" in da_notes
            else:
                assert da_notes == ""

            # 5e) rollback_skill post-commit staging cleanup
            host_r = tmp_path / f"host-rb-{tag}"
            P.init_skill(
                name="my-flow",
                dest=host_r,
                capabilities=["alpha-cap"],
                triggers=["ship release"],
                source=source,
            )
            _personal_json(
                host_r, "update", "--apply", "--add-capability", "beta-cap", "--source", source
            )
            with monkeypatch.context() as mp:
                mp.setattr(
                    skillfile,
                    "remove_tree_readonly_safe",
                    lambda p, _wn=with_note: (_ for _ in ()).throw(
                        _make_absence_error(p, with_note=_wn)
                    ),
                )
                rep_r = P.rollback_skill(name="my-flow", dest=host_r)
            if with_note:
                w = rep_r.get("cleanup_warnings") or []
                assert len(w) == 1
                assert "vanished on retry" in w[0] and "restore chmod blocked" in w[0]
            else:
                assert not rep_r.get("cleanup_warnings")

            # 5f) rollback_skill pre-mutation abort recovery
            host_rpre = tmp_path / f"host-rb-pre-{tag}"
            P.init_skill(
                name="my-flow",
                dest=host_rpre,
                capabilities=["alpha-cap"],
                triggers=["ship release"],
                source=source,
            )
            _personal_json(
                host_rpre, "update", "--apply", "--add-capability", "beta-cap", "--source", source
            )
            with monkeypatch.context() as mp:
                real_mkdir_fnf = Path.mkdir

                def fail_pre_mkdir(self: Path, *a: object, **kw: object) -> None:
                    if self.name == ".current" and self.parent.name.startswith(".hoa-rollback-"):
                        raise OSError("primary rb pre fnf abort")
                    real_mkdir_fnf(self, *a, **kw)

                mp.setattr(Path, "mkdir", fail_pre_mkdir)
                mp.setattr(
                    skillfile,
                    "remove_tree_readonly_safe",
                    lambda p, _wn=with_note: (_ for _ in ()).throw(
                        _make_absence_error(p, with_note=_wn)
                    ),
                )
                with pytest.raises(
                    OSError, match="primary rb pre fnf abort"
                ) as exc_rpre:
                    P.rollback_skill(name="my-flow", dest=host_rpre)
            rpre_notes = "\n".join(getattr(exc_rpre.value, "__notes__", []))
            if with_note:
                assert "vanished on retry" in rpre_notes and "restore chmod blocked" in rpre_notes
            else:
                assert rpre_notes == ""

            # 5g) rollback_skill post-mutation recovery
            host_rpost = tmp_path / f"host-rb-post-{tag}"
            P.init_skill(
                name="my-flow",
                dest=host_rpost,
                capabilities=["alpha-cap"],
                triggers=["ship release"],
                source=source,
            )
            _personal_json(
                host_rpost, "update", "--apply", "--add-capability", "beta-cap", "--source", source
            )
            with monkeypatch.context() as mp:
                mp.setattr(
                    skillfile,
                    "save_manifest",
                    lambda *a, **kw: (_ for _ in ()).throw(
                        OSError("primary rb post fnf abort")
                    ),
                )
                mp.setattr(
                    skillfile,
                    "remove_tree_readonly_safe",
                    lambda p, _wn=with_note: (_ for _ in ()).throw(
                        _make_absence_error(p, with_note=_wn)
                    ),
                )
                with pytest.raises(
                    OSError, match="primary rb post fnf abort"
                ) as exc_rpost:
                    P.rollback_skill(name="my-flow", dest=host_rpost)
            rpost_notes = "\n".join(getattr(exc_rpost.value, "__notes__", []))
            if with_note:
                assert "vanished on retry" in rpost_notes and "restore chmod blocked" in rpost_notes
            else:
                assert rpost_notes == ""

        # 6) End-to-end Windows counterexample regression through real remove_tree_readonly_safe():
        #    unlink retry raises FileNotFoundError + restore chmod fails -> NEVER swallowed.
        if os.name == "nt":
            host_e2e_fnf = tmp_path / "host-e2e-noted-fnf"
            host_e2e_fnf.mkdir()
            shutil.copytree(cap_dirs["gamma-cap"], host_e2e_fnf / "gamma-cap")
            os.chmod(
                host_e2e_fnf / "gamma-cap" / "assets" / "ro-gamma-cap.txt",
                stat.S_IREAD,
            )
            real_unlink_fnf = os.unlink
            real_chmod_fnf = os.chmod
            fnf_u_calls = 0
            fnf_c_calls = 0

            def e2e_fnf_unlink(path: object, *a: object, **kw: object) -> None:
                nonlocal fnf_u_calls
                p_str = os.fsdecode(path)
                if p_str.endswith("ro-gamma-cap.txt") and ".hoa-discover-" in p_str:
                    fnf_u_calls += 1
                    if fnf_u_calls == 1:
                        raise PermissionError(errno.EACCES, "initial readonly unlink denied")
                    raise FileNotFoundError(errno.ENOENT, "e2e retry vanished")
                real_unlink_fnf(path, *a, **kw)

            def e2e_fnf_chmod(path: object, mode: int, *a: object, **kw: object) -> None:
                nonlocal fnf_c_calls
                p_str = os.fsdecode(path)
                if (
                    fnf_u_calls > 0
                    and p_str.endswith("ro-gamma-cap.txt")
                    and ".hoa-discover-" in p_str
                ):
                    fnf_c_calls += 1
                    if fnf_c_calls == 2:
                        raise PermissionError(errno.EACCES, "e2e fnf restore blocked")
                real_chmod_fnf(path, mode, *a, **kw)

            with monkeypatch.context() as mp:
                mp.setattr(os, "unlink", e2e_fnf_unlink)
                mp.setattr(os, "chmod", e2e_fnf_chmod)
                rep_e2e_fnf = P.discover_skills(
                    dest=host_e2e_fnf, source=source, enable=["gamma-cap"]
                )
            assert fnf_u_calls == 2 and fnf_c_calls == 2
            fnf_warnings = rep_e2e_fnf.get("cleanup_warnings") or []
            assert len(fnf_warnings) == 1
            assert "e2e retry vanished" in fnf_warnings[0]
            assert "could not restore read-only permissions" in fnf_warnings[0]
            assert "e2e fnf restore blocked" in fnf_warnings[0]

            # End-to-end Windows counterexample on abort-recovery path (init_skill):
            host_e2e_fnf_rec = tmp_path / "host-e2e-noted-fnf-rec"
            fnf_rec_u = 0
            fnf_rec_c = 0

            def e2e_fnf_rec_unlink(path: object, *a: object, **kw: object) -> None:
                nonlocal fnf_rec_u
                p_str = os.fsdecode(path)
                if p_str.endswith("ro-alpha-cap.txt") and ".hoa-init-" in p_str:
                    fnf_rec_u += 1
                    if fnf_rec_u == 1:
                        raise PermissionError(errno.EACCES, "initial readonly unlink denied")
                    raise FileNotFoundError(errno.ENOENT, "e2e rec retry vanished")
                real_unlink_fnf(path, *a, **kw)

            def e2e_fnf_rec_chmod(path: object, mode: int, *a: object, **kw: object) -> None:
                nonlocal fnf_rec_c
                p_str = os.fsdecode(path)
                if (
                    fnf_rec_u > 0
                    and p_str.endswith("ro-alpha-cap.txt")
                    and ".hoa-init-" in p_str
                ):
                    fnf_rec_c += 1
                    if fnf_rec_c == 2:
                        raise PermissionError(errno.EACCES, "e2e rec fnf restore blocked")
                real_chmod_fnf(path, mode, *a, **kw)

            with monkeypatch.context() as mp:
                mp.setattr(
                    compose,
                    "check_skills_root",
                    lambda *a, **kw: (_ for _ in ()).throw(
                        RuntimeError("forced e2e fnf init abort")
                    ),
                )
                mp.setattr(os, "unlink", e2e_fnf_rec_unlink)
                mp.setattr(os, "chmod", e2e_fnf_rec_chmod)
                with pytest.raises(
                    RuntimeError, match="forced e2e fnf init abort"
                ) as exc_e2e_fnf_rec:
                    P.init_skill(
                        name="my-flow",
                        dest=host_e2e_fnf_rec,
                        capabilities=["alpha-cap"],
                        triggers=["ship release"],
                        source=source,
                    )
            assert fnf_rec_u == 2 and fnf_rec_c == 2
            fnf_rec_notes = "\n".join(getattr(exc_e2e_fnf_rec.value, "__notes__", []))
            assert "e2e rec retry vanished" in fnf_rec_notes
            assert "could not restore read-only permissions" in fnf_rec_notes
            assert "e2e rec fnf restore blocked" in fnf_rec_notes
    finally:
        for p in tmp_path.rglob("*"):
            if p.is_file():
                try:
                    os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
                except OSError:
                    pass
