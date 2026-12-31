"""Shared builders for the `hoa personal` contract tests."""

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
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "hoa.proposal.v1.json"
BASE_SKILLS = (
    "define-goal",
    "gdd",
    "hoa-skill-create",
    "north-star",
    "spec-convergence",
    "verification-probes",
)
HOSTS = ("claude", "omp", "opencode", "pi", "codex")
AUXILIARY_NAMES = ("scripts", "assets", "references", "tests", "agents")

from hoa_cli.cli import main as hoa_main  # noqa: E402
from hoa_cli.personal.graph import CATALOG_CATEGORIES  # noqa: E402

# Fixture categories come from the live list; any two distinct ones do.
CATEGORY, OTHER_CATEGORY = sorted(CATALOG_CATEGORIES)[:2]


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
        description = (
            f"{name} handles its bounded workflow. Context for {name} adopters."
        )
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
    categories = (CATEGORY, OTHER_CATEGORY)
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
            digest.update(
                path.relative_to(directory).as_posix().encode("utf-8") + b"\0"
            )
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


def _add_capability(
    host: Path, source: Path, files: dict[str, bytes] | None = None
) -> dict[str, Any]:
    """Publish `beta-cap` in `source` and add it to the host skill: one snapshot."""
    beta = _write_skill(source / "skills", CATEGORY, "beta-cap")
    for relative, data in (files or {}).items():
        (beta / relative).parent.mkdir(exist_ok=True)
        (beta / relative).write_bytes(data)
    return _personal_json(
        host,
        "update",
        "--apply",
        "--source",
        source,
        "--add-capability",
        "beta-cap",
    )


def _manifest(host: Path) -> Path:
    return host / "my-flow" / ".hoa-skill-manifest.json"


def _assert_rollback_refused(host: Path, finding: str) -> None:
    skill_md = host / "my-flow" / "SKILL.md"
    os.utime(skill_md, (1_600_000_000, 1_600_000_000))
    before = _tree_hash(host)
    mtime = {path: path.stat().st_mtime_ns for path in (host, *host.rglob("*"))}
    code, _, err = _personal(host, "rollback")
    assert code != 0 and "not-committed" in err, err
    assert finding.casefold() in err.casefold(), err
    assert _tree_hash(host) == before
    assert {path: path.stat().st_mtime_ns for path in (host, *host.rglob("*"))} == mtime


def _make_dir_link(target: Path, link: Path) -> bool:
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError, NotImplementedError:
        pass
    if os.name == "nt":
        try:
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
            return True
        except ImportError, OSError:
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


def _harness_checks(
    tmp_path: Path, host: Path
) -> tuple[list[str], list[str], tuple[str, ...]]:
    for path in (
        ROOT / ".harness",
        ROOT / ".harness" / "lib",
        ROOT / ".harness" / "checks",
    ):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
    import check_contract_graph
    import check_frontmatter
    import check_skill_links

    repo = tmp_path / "harness-repo"
    skills = repo / "skills" / CATEGORY
    shutil.copytree(host, skills)
    frontmatter_findings = check_frontmatter.check_skill(
        skills / "my-flow" / "SKILL.md"
    )
    link_errors = check_skill_links.check(repo / "skills")
    graph = check_contract_graph.analyze(repo)
    return frontmatter_findings, link_errors, graph.violations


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


def _route(host: Path, prompt: str) -> list[dict]:
    code, out, err = _run_cli(
        "personal", "route", "--dest", host, "--prompt", prompt, "--json"
    )
    assert code == 0, err
    return json.loads(out)["matched"]


def _load_plan(host: Path, prompt: str) -> list[dict]:
    (matched,) = _route(host, prompt)
    assert matched["skill"] == "my-flow"
    return matched["load_plan"]
