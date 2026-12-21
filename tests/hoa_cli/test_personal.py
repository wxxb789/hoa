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
    "define-goal",
    "gdd",
    "hoa-skill-create",
    "spec-convergence",
    "verification-probes",
)
HOSTS = ("claude", "omp", "opencode", "pi", "codex")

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
    assert len(visible) == 5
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
    assert footprint["visible_skills"] == 5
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

    skill_md = host / "my-flow" / "SKILL.md"
    os.utime(skill_md, (1_600_000_000, 1_600_000_000))
    before_mtime = skill_md.stat().st_mtime_ns
    before = _tree_hash(host)
    code, _, err = _personal(host, "rollback")
    assert code != 0 and "snapshot" in err.lower()
    assert _tree_hash(host) == before
    assert skill_md.stat().st_mtime_ns == before_mtime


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
    assert footprint_before["visible_skills"] == 5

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
    assert discover_payload["source_footprint"]["visible_skills"] == 5
    assert discover_payload["dest"]["footprint"]["visible_skills"] == 6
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
    assert P.visible_footprint(host)["visible_skills"] == 6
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
