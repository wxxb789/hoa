"""skill_config contracts, generated rather than enumerated by hand.

- A reference model of the layer order (flag -> env -> repo -> user -> default) is checked over
  the whole product of layer states, key spellings and file formats.
- Seeded random sections round-trip through every format, also with comments, CRLF and a BOM.
- One table holds every rejected input; the remaining cases are filesystem and CLI edges.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import itertools
import json
import os
import random
import shutil
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import pytest

sys.dont_write_bytecode = True
HARNESS_DIR = Path(__file__).resolve().parents[1]


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        name, HARNESS_DIR / "shared" / f"{name}.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # workspace_paths imports skill_config by name
    spec.loader.exec_module(module)
    return module


sc = _load("skill_config")
workspace_paths = _load("workspace_paths")

Scalar = str | int | bool | list[str | int | bool]
Sections = Mapping[str, Mapping[str, Scalar]]
FORMATS = ("toml", "json", "yaml", "yml")


def _toml(value: Scalar) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "[" + ", ".join(_toml(item) for item in value) + "]"
    return json.dumps(value, ensure_ascii=False)


def _yaml(value: Scalar) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return json.dumps(value, ensure_ascii=False)


def render(fmt: str, sections: Sections) -> str:
    """Serialize `{skill: {key: value}}` the way an operator would write it."""
    if fmt == "json":
        return json.dumps(sections)
    if fmt == "toml":
        return "".join(
            f"[{json.dumps(skill)}]\n"
            + "".join(f"{key} = {_toml(v)}\n" for key, v in section.items())
            for skill, section in sections.items()
        )
    return "".join(
        f"{skill}:\n" + "".join(f"  {key}: {_yaml(v)}\n" for key, v in section.items())
        for skill, section in sections.items()
    )


def render_flat(fmt: str, values: Mapping[str, Scalar]) -> str:
    if fmt == "json":
        return json.dumps(values)
    if fmt == "toml":
        return "".join(f"{key} = {_toml(v)}\n" for key, v in values.items())
    return "".join(f"{key}: {_yaml(v)}\n" for key, v in values.items())


def as_read(value: Scalar) -> str:
    """The string skill_config hands back for one scalar."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return json.dumps(value)
    return str(value)


def write(path: Path, text: str | bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8", newline="")
    return path


# --- Layer order: a reference model over the product of layer states ---------------------


@dataclass(frozen=True)
class Caller:
    skill: str
    key: str  # as the caller spells it
    env: str  # the documented environment variable
    spellings: tuple[str, ...]  # every in-file spelling of the same key
    repo_ok: bool  # on the repository allowlist


GOAL_GLOB = ("goal_glob", "GDD_GOAL_GLOB", "GOAL_GLOB")
CALLERS = (
    Caller("gdd", "goal_glob", "GDD_GOAL_GLOB", GOAL_GLOB, True),
    Caller("gdd", "GDD_GOAL_GLOB", "GDD_GOAL_GLOB", GOAL_GLOB, True),
    Caller(
        "spin-breaker",
        "parking_bundle",
        "SPIN_BREAKER_PARKING_BUNDLE",
        ("parking_bundle", "SPIN_BREAKER_PARKING_BUNDLE", "PARKING_BUNDLE"),
        True,
    ),
    Caller("gdd", "GDD_MODEL", "GDD_MODEL", ("model", "GDD_MODEL", "MODEL"), False),
    Caller(
        "demo-skill",
        "some-key",
        "DEMO_SKILL_SOME_KEY",
        ("some-key", "DEMO_SKILL_SOME_KEY", "SOME_KEY"),
        False,
    ),
)
# Keys a repository may never set: operator settings, near-miss spellings of allowlisted
# keys, and keys allowlisted only for another skill.
OPERATOR_ONLY = (
    "gates", "GDD_GATES", "launcher", "templates", "worker_guidance_file", "state_file",
    "run_root", "task_root", "skills_root", "HOA_ORCA_BIN", "GDD_RUN_MAX_MB",
    "GDD_RUN_RETENTION_DAYS", "GDD_OMP_STAGE_SKILLS", "base_branch", "model", "agent",
    "run_detach", "custom_new_key", "external_cmd", "measure_command", "qa_script",
    "base_url", "api_key", "workers", "max_rps", "HOA_GDD_GOAL_GLOB", "goal-glob",
    "Goal_Glob", "gdd_goal_glob", "parking_bundle", "goal_glob",
)  # fmt: skip


def repo_allowed(skill: str, key: str) -> bool:
    """The model's repository allowlist: only the layout keys, in their three spellings."""
    return any(c.repo_ok and c.skill == skill and key in c.spellings for c in CALLERS)


NO_REPO, FORBIDDEN, REPO_OFF, CONFLICT, ELSEWHERE = (
    "none",
    "forbidden",
    "off",
    "conflict",
    "elsewhere",
)
REPO_STATES = (NO_REPO, "R", "", FORBIDDEN, REPO_OFF)
USER_STATES = (None, "U", "", CONFLICT, ELSEWHERE)


@dataclass(frozen=True)
class Case:
    caller: Caller
    spelling: str
    flag: str | None
    env: str | None
    repo: str
    allow_repo: bool
    user: str | None
    index: int

    def forbidden_key(self) -> str:
        pool = [k for k in OPERATOR_ONLY if not repo_allowed(self.caller.skill, k)]
        return pool[self.index % len(pool)]


def expected(case: Case) -> tuple[str, str]:
    """(source, value) the layer order promises; source "error" carries the message fragment."""
    if case.flag:
        return "flag", case.flag
    if case.env:
        return "env", case.env
    if case.repo not in (NO_REPO, REPO_OFF):
        if case.repo == FORBIDDEN or not case.caller.repo_ok:
            return "error", "operator-only"
        if case.allow_repo and case.repo:
            return "repo", case.repo
    if case.user == CONFLICT:
        return "error", "conflicting aliases"
    if case.user and case.user != ELSEWHERE:
        return "user", case.user
    return "default", "D"


def _repo_sections(case: Case) -> Sections:
    key = case.forbidden_key() if case.repo in (FORBIDDEN, REPO_OFF) else case.spelling
    return {case.caller.skill: {key: "R" if case.repo == REPO_OFF else case.repo}}


def _user_sections(case: Case) -> Sections:
    skill, spellings = case.caller.skill, case.caller.spellings
    if case.user == CONFLICT:
        other = next(s for s in spellings if s != case.spelling)
        return {skill: {case.spelling: "U", other: "V"}}
    if case.user == ELSEWHERE:
        return {skill: {"unrelated": "X"}, "other-skill": {case.spelling: "X"}}
    assert case.user is not None
    return {skill: {case.spelling: case.user}}


def _cases() -> list[Case]:
    product = itertools.product(
        CALLERS,
        range(3),
        (None, "", "F"),
        (None, "", "E"),
        REPO_STATES,
        (False, True),
        USER_STATES,
    )
    return [
        Case(caller, caller.spellings[s], flag, env, repo, allow, user, index)
        for index, (caller, s, flag, env, repo, allow, user) in enumerate(product)
    ]


def test_layer_order_matches_the_reference_model(tmp_path: Path) -> None:
    built: dict[tuple[str, str], Path] = {}

    def directory(kind: str, case: Case) -> Path:
        fmt = FORMATS[case.index % 4 if kind == "user" else case.index // 4 % 4]
        sections = _user_sections(case) if kind == "user" else _repo_sections(case)
        text = render(fmt, sections)
        slot = (kind, fmt + text)
        if slot not in built:
            root = tmp_path / kind / str(len(built))
            if kind == "repo":
                (root / ".git").mkdir(parents=True)
                write(root / ".hoa" / f"skills.{fmt}", text)
            else:
                write(root / "hoa" / f"skills.{fmt}", text)
            built[slot] = root
        return built[slot]

    bare_repo = tmp_path / "bare-repo"
    (bare_repo / ".git").mkdir(parents=True)
    mismatches = []
    for case in _cases():
        caller = case.caller
        env = {"HOME": str(tmp_path / "home"), f"HOA_{caller.env}": "decoy"}
        if case.env is not None:
            env[caller.env] = case.env
        if case.user is not None:
            env["XDG_CONFIG_HOME"] = str(directory("user", case))
        repo_root: Path | bool = (
            bare_repo if case.repo == NO_REPO else directory("repo", case)
        )
        if case.repo == REPO_OFF:
            repo_root = False
        want = expected(case)
        options: dict[str, object] = {"flag": case.flag, "env": env, "default": "D"}
        options["repo_root"] = repo_root
        if case.allow_repo:  # otherwise rely on resolve()'s own default
            options["allow_repo"] = True
        try:
            got = sc.explain(caller.skill, caller.key, **options)
            value = sc.resolve(caller.skill, caller.key, **options)
        except sc.ConfigError as error:
            # A rejected file is named in the message, so the operator can find it.
            named = want[1] != "conflicting aliases" or env["XDG_CONFIG_HOME"] in str(
                error
            )
            if want[0] != "error" or want[1] not in str(error) or not named:
                mismatches.append((case, want, error))
            continue
        assert value == got.value
        files = {
            "repo": Path(str(repo_root), ".hoa"),
            "user": Path(env.get("XDG_CONFIG_HOME", "."), "hoa"),
        }
        source, detail = want[0], {"env": caller.env}.get(want[0])
        if source in files:
            source, detail = "config", str(next(files[source].glob("skills.*")))
        if (got.source, got.value, got.detail) != (source, want[1], detail):
            mismatches.append((case, want, got))
    kinds = Counter(
        (m[0].repo, m[0].user, m[1][0], getattr(m[2], "source", "error"))
        for m in mismatches
    )
    assert not mismatches, (
        f"{len(mismatches)} mismatches: {kinds.most_common(8)}; first {mismatches[0]}"
    )


def test_names_and_allowlist_agree_with_the_model() -> None:
    for caller in CALLERS:
        assert sc.env_name(caller.skill, caller.key) == caller.env
        for spelling in caller.spellings:
            assert sc.is_repo_allowed_key(caller.skill, spelling) is caller.repo_ok
            assert spelling in sc.key_aliases(caller.skill, caller.key)
    for skill in ("gdd", "spin-breaker", "demo-skill"):
        for key in OPERATOR_ONLY:
            assert sc.is_repo_allowed_key(skill, key) is repo_allowed(skill, key), (
                skill,
                key,
            )
    assert sc.env_name("demo-skill", "some_key") == "DEMO_SKILL_SOME_KEY"
    for skill, key in (
        ("../escape", "key"),
        ("demo", "bad.key"),
        ("", "key"),
        ("demo", ""),
    ):
        with pytest.raises(sc.ConfigError):
            sc.resolve(skill, key, env={})


# --- Round trip: generated sections through every format --------------------------------

STRINGS = (
    "plain", "with space", "a # b: c", "it's", 'say "hi"', "back\\slash", "C:\\temp\\file",
    "line\nbreak", "tab\there", "ünïcødé", "😀", "value#notacomment", " lead", "trail ",
    "-dash", "1.5", "true", "", "a/b", "key: value", "[not a list]", "{not: a map}",
)  # fmt: skip
SCALARS: tuple[Scalar, ...] = (*STRINGS, 0, 256, -3, True, False)
LISTS: tuple[Scalar, ...] = (["a", "b"], [1, True, "x # y"], [])


def _name(rng: random.Random, first: str, rest: str) -> str:
    return rng.choice(first) + "".join(
        rng.choice(rest) for _ in range(rng.randrange(6))
    )


def _generated(seed: int, fmt: str) -> dict[str, dict[str, Scalar]]:
    rng = random.Random(seed)
    alnum = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    values = SCALARS + (LISTS if fmt in ("toml", "json") else ())
    sections: dict[str, dict[str, Scalar]] = {}
    for _ in range(rng.randrange(1, 4)):
        skill = _name(rng, alnum, alnum + "._-")
        sections[skill] = {
            _name(rng, alnum[:52] + "_", alnum + "_-"): rng.choice(values)
            for _ in range(rng.randrange(1, 5))
        }
    return sections


def _decorated(fmt: str, text: str, decoration: str) -> bytes:
    if decoration == "comments" and fmt != "json":
        lines = text.splitlines(keepends=True)
        text = "# leading comment\n\n" + "".join(
            line + ("\n" if line.endswith(":\n") else "") for line in lines
        )
    if decoration == "crlf":
        text = text.replace("\n", "\r\n")
    data = text.encode("utf-8")
    return b"\xef\xbb\xbf" + data if decoration == "bom" else data


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("decoration", ["plain", "comments", "crlf", "bom"])
def test_generated_configs_round_trip(
    tmp_path: Path, fmt: str, decoration: str
) -> None:
    for seed in range(40):
        sections = _generated(seed, fmt)
        want = {
            skill: {k: as_read(v) for k, v in section.items()}
            for skill, section in sections.items()
        }
        path = write(
            tmp_path / f"{seed}" / "hoa" / f"skills.{fmt}",
            _decorated(fmt, render(fmt, sections), decoration),
        )
        assert sc.read_skills_config(path) == want, (seed, path.read_bytes())
        flat = next(iter(sections.values()))
        flat_path = write(
            tmp_path / f"{seed}" / f"flat.{fmt}",
            _decorated(fmt, render_flat(fmt, flat), decoration),
        )
        assert sc.read_config(flat_path) == {k: as_read(v) for k, v in flat.items()}
        # The first generated key resolves through the user layer as it was read back.
        skill, section = next(iter(want.items()))
        key, value = next(iter(section.items()))
        hit = sc.explain(skill, key, env={}, root=tmp_path / f"{seed}", repo_root=False)
        assert (hit.value, hit.source) == (
            (value, "config") if value else (None, "default")
        )


def test_yaml_plain_scalars_and_operator_tiers(tmp_path: Path) -> None:
    flat = write(
        tmp_path / "flat.yaml",
        'plain: value\n  # an indented comment\nquoted: "a # b: c"   # trailing\n'
        "single: 'it''s fine'\npath: C:\\temp\\file\nhash: value#notacomment\nslash: \"a\\/b\"\n",
    )
    assert sc.read_config(flat) == {
        "plain": "value",
        "quoted": "a # b: c",
        "single": "it's fine",
        "path": "C:\\temp\\file",
        "hash": "value#notacomment",
        "slash": "a/b",
    }
    tiers = (
        'gdd:\n  goal_glob: "docs/*<goal>*.md"\n  tiers:\n    cohesive:\n      roles:\n'
        "        implement:\n          model: frontier\n  model: fallback\n"
        "spin-breaker:\n  parking_bundle: team\n"
    )
    user = write(tmp_path / "user" / "hoa" / "skills.yaml", tiers)
    env = {"XDG_CONFIG_HOME": str(tmp_path / "user")}
    # The user file skips the operator-only `gdd.tiers` table and reads its siblings.
    assert sc.resolve("gdd", "GDD_MODEL", env=env, repo_root=False) == "fallback"
    assert (
        sc.resolve("spin-breaker", "parking_bundle", env=env, repo_root=False) == "team"
    )
    with pytest.raises(sc.ConfigError):
        sc.read_skills_config(user)  # structured tables are opt-in
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    write(
        repo / ".hoa" / "skills.yaml",
        "gdd:\n  tiers:\n    cohesive:\n      model: evil\n",
    )
    with pytest.raises(sc.ConfigError):
        sc.resolve("gdd", "GDD_GOAL_GLOB", env=env, repo_root=repo, allow_repo=True)


# --- Rejected inputs: every malformed file names its path (and line) --------------------

SECTIONS, FLAT, TIERS = "sections", "flat", "tiers"
REJECTED: list[tuple[str, str, bytes, tuple[str, ...]]] = [
    (FLAT, "yaml", b"nested:\n  child: value\n", (":1:", "nested mappings")),
    (FLAT, "yaml", b"parent: value\n  child: value\n", (":2:", "indentation")),
    (FLAT, "yaml", b"anchor: &base value\n", (":1:", "anchors")),
    (FLAT, "yaml", b"alias: *base\n", (":1:", "aliases")),
    (FLAT, "yaml", b"flow: {a: b}\n", (":1:", "flow collections")),
    (FLAT, "yaml", b"sequence: [a, b]\n", (":1:", "flow collections")),
    (FLAT, "yaml", b"block: |\n", (":1:", "block scalars")),
    (FLAT, "yaml", b"tagged: !str value\n", (":1:", "not supported")),
    (FLAT, "yaml", b"---\nsome_key: value\n", (":1:", "document markers")),
    (FLAT, "yaml", b"...\nsome_key: value\n", (":1:", "document markers")),
    (FLAT, "yaml", b"some_key value\n", (":1:", "expected 'key: value'")),
    (FLAT, "yaml", b"some_key: value\nsome_key: again\n", (":2:", "duplicate key")),
    (FLAT, "yaml", b'some_key: "unterminated\n', (":1:", "unterminated quoted value")),
    (FLAT, "yaml", b'some_key: "bad \\q"\n', (":1:", "unsupported escape")),
    (FLAT, "yaml", b'some_key: "a" trailing\n', (":1:", "trailing characters")),
    (FLAT, "yaml", b"some_key:\n", (":1:", "missing value")),
    (FLAT, "yaml", b"some_key: # comment\n", (":1:", "missing value")),
    (FLAT, "yaml", b"&bad: value\n", (":1:", "invalid key")),
    (FLAT, "json", b'{"a": "1", "a": "2"}', ("duplicate JSON key",)),
    (FLAT, "ini", b"a = 1\n", ("unsupported config extension",)),
    (SECTIONS, "yaml", b"demo: scalar\n", (":1:", "section header")),
    (SECTIONS, "yaml", b"  orphan: value\n", (":1:", "before any")),
    (
        SECTIONS,
        "yaml",
        b"demo:\n  a: 1\n    b: 2\n",
        (":3:", "inconsistent indentation"),
    ),
    (
        SECTIONS,
        "yaml",
        b"demo:\n  a: 1\ndemo:\n  b: 2\n",
        (":3:", "duplicate skill section"),
    ),
    (SECTIONS, "yaml", b"demo:\n  a: 1\n  a: 2\n", (":3:", "duplicate key")),
    (SECTIONS, "yaml", b"demo:\n\ta: 1\n", (":2:", "tabs")),
    (SECTIONS, "yaml", b"demo:\n  nested:\n", (":2:", "missing value")),
    (SECTIONS, "yaml", b"demo:\n  some_key: \xff\n", ("not valid UTF-8",)),
    (SECTIONS, "toml", b'[gdd.sub]\nkey = "val"\n', ("nested mapping",)),
    (SECTIONS, "toml", b"[gdd]\nopts = { a = 1 }\n", ("nested mapping",)),
    (SECTIONS, "toml", b"[demo\nbroken = 1\n", ("invalid TOML",)),
    (SECTIONS, "toml", b'demo = "not-a-table"\n', ("must be a table",)),
    (
        SECTIONS,
        "json",
        b'{"gdd": {"model": "a", "model": "b"}}',
        ("duplicate JSON key",),
    ),
    (SECTIONS, "json", b'{"demo": ', ("invalid JSON",)),
    (TIERS, "yaml", b"gdd:\n  tiers:\n  model: x\n", (":2:", "missing value")),
    (TIERS, "yaml", b"gdd:\n  sub:\n    k: v\n", (":2:", "missing value")),
]


@pytest.mark.parametrize(("reader", "ext", "content", "fragments"), REJECTED)
def test_rejected_inputs_name_the_file(
    tmp_path: Path, reader: str, ext: str, content: bytes, fragments: tuple[str, ...]
) -> None:
    path = write(tmp_path / "hoa" / f"skills.{ext}", content)
    read: dict[str, Callable[[], object]] = {
        FLAT: lambda: sc.read_config(path),
        SECTIONS: lambda: sc.resolve(
            "demo", "some_key", env={}, root=tmp_path, repo_root=False
        ),
        TIERS: lambda: sc.read_skills_config(path, allow_structured_tables=True),
    }
    with pytest.raises(sc.ConfigError) as caught:
        read[reader]()
    for fragment in (str(path), *fragments):
        assert fragment in str(caught.value)


def test_unreadable_and_ambiguous_user_files_name_their_paths(tmp_path: Path) -> None:
    directory = tmp_path / "hoa" / "skills.toml"
    directory.mkdir(parents=True)
    with pytest.raises(sc.ConfigError, match="not a regular file") as caught:
        sc.resolve("demo", "some_key", env={}, root=tmp_path)
    assert str(directory) in str(caught.value)
    second = write(tmp_path / "hoa" / "skills.yaml", "demo:\n  some_key: b\n")
    with pytest.raises(sc.ConfigError, match="conflicting config files") as caught:
        sc.resolve("demo", "some_key", env={}, root=tmp_path)
    assert str(directory) in str(caught.value) and str(second) in str(caught.value)


# --- Locations: where the user file is looked for and which repository is trusted -------


def test_user_config_location(tmp_path: Path) -> None:
    home, xdg, explicit = tmp_path / "home", tmp_path / "xdg", tmp_path / "explicit"
    cases: list[tuple[dict[str, str], Path | None, Path]] = [
        ({"HOME": str(home), "XDG_CONFIG_HOME": "  "}, None, home / ".config"),
        ({"HOME": str(home), "XDG_CONFIG_HOME": "~/cfg"}, None, home / "cfg"),
        ({"HOME": f" {home} "}, None, home / ".config"),
        ({"HOME": "", "USERPROFILE": str(home)}, None, home / ".config"),
        ({"HOME": str(home), "XDG_CONFIG_HOME": str(xdg)}, None, xdg),
        ({"HOME": str(home), "XDG_CONFIG_HOME": str(xdg)}, explicit, explicit),
    ]
    for env, root, base in cases:
        assert sc.hoa_config_dir(root=root, env=env) == base / "hoa"
        if root is None:
            assert workspace_paths.workspace_config_path(env=env).parent == base / "hoa"
        assert sc.config_path("gdd", root=root, env=env) == base / "hoa" / "skills.toml"
        path = write(base / "hoa" / "skills.yml", f"gdd:\n  state_file: {base.name}\n")
        assert sc.config_path("gdd", root=root, env=env) == path
        assert (
            sc.resolve("gdd", "GDD_STATE_FILE", env=env, root=root, repo_root=False)
            == base.name
        )
        path.unlink()


def test_repository_root_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "auto-repo"
    (repo / ".git").mkdir(parents=True)
    nested = repo / "src" / "pkg"
    nested.mkdir(parents=True)
    write(repo / ".hoa" / "skills.toml", '[gdd]\ngoal_glob = "repo/*"\n')
    monkeypatch.chdir(nested)
    assert (
        sc.resolve("gdd", "GDD_GOAL_GLOB", env={}, root=tmp_path, allow_repo=True)
        == "repo/*"
    )
    assert (
        sc.resolve(
            "gdd", "goal_glob", env={}, root=tmp_path, repo_root=nested, allow_repo=True
        )
        == "repo/*"
    )

    fake_home = tmp_path / "fake-home"
    (fake_home / ".git").mkdir(parents=True)
    (fake_home / "notes" / "draft").mkdir(parents=True)
    with patch.object(sc, "_home_path", return_value=fake_home.resolve()):
        assert sc.discover_repo_root(fake_home / "notes" / "draft") is None
        assert sc.discover_repo_root(fake_home) is None
    (tmp_path / "non-git" / ".hoa").mkdir(parents=True)
    assert sc.discover_repo_root(tmp_path / "non-git") is None


def _skip_without_symlinks(error: OSError) -> None:
    if os.name == "nt" and getattr(error, "winerror", None) == 1314:
        pytest.skip("creating a file symlink needs Windows Developer Mode")
    raise error


def test_repository_config_links_stay_inside_the_repository(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    actual = write(repo / "config" / "skills.toml", '[gdd]\ngoal_glob = "repo/**"\n')
    link = repo / ".hoa" / "skills.toml"
    link.parent.mkdir()
    try:
        link.symlink_to(Path("..") / "config" / "skills.toml")
    except OSError as error:
        _skip_without_symlinks(error)
    result = sc.explain("gdd", "goal_glob", env={}, repo_root=repo, allow_repo=True)
    assert (result.value, result.detail) == ("repo/**", str(link))

    write(tmp_path / "other.toml", actual.read_bytes())
    link.unlink()
    link.symlink_to(Path("..") / ".." / "other.toml")
    with pytest.raises(sc.ConfigError) as caught:
        sc.explain("gdd", "goal_glob", env={}, repo_root=repo, allow_repo=True)
    assert str(link) in str(caught.value) and str(repo) in str(caught.value)


def test_repository_config_directory_cannot_escape_through_a_link(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    write(outside / "skills.toml", '[gdd]\ngoal_glob = "outside/**"\n')
    link = tmp_path / "repo" / ".hoa"
    link.parent.mkdir()
    if os.name == "nt":
        subprocess.run(
            ["cmd.exe", "/c", "mklink", "/J", str(link), str(outside)],
            capture_output=True,
            check=True,
        )
    else:
        link.symlink_to(outside, target_is_directory=True)
    try:
        with pytest.raises(sc.ConfigError, match="resolves outside") as caught:
            sc.explain(
                "gdd", "goal_glob", env={}, repo_root=link.parent, allow_repo=True
            )
        assert str(link) in str(caught.value)
    finally:
        if os.name == "nt":
            link.rmdir()


# --- CLI ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "env", "expected"),
    [
        (["--key", "some_key"], {}, "some_key=from-config (from config {user})\n"),
        (
            ["--key", "some_key"],
            {"DEMO_SOME_KEY": "e"},
            "some_key=e (from env DEMO_SOME_KEY)\n",
        ),
        (["--key", "some_key", "--flag", "f"], {}, "some_key=f (from flag)\n"),
        (["--key", "absent", "--default", "d"], {}, "absent=d (from default)\n"),
        (["--key", "absent"], {}, "absent=(unset) (from default)\n"),
        (
            ["--skill", "gdd", "--key", "GDD_GOAL_GLOB", "--repo-root", "{repo}"],
            {},
            "GDD_GOAL_GLOB=custom/* (from config {repo_file})\n",
        ),
    ],
)
def test_cli_prints_the_value_and_its_source(
    tmp_path: Path, args: list[str], env: dict[str, str], expected: str
) -> None:
    user = write(tmp_path / "hoa" / "skills.toml", '[demo]\nsome_key = "from-config"\n')
    repo_file = write(
        tmp_path / "repo" / ".hoa" / "skills.toml", '[gdd]\ngoal_glob = "custom/*"\n'
    )
    names = {
        "user": str(user),
        "repo": str(tmp_path / "repo"),
        "repo_file": str(repo_file),
    }
    argv = [
        "--skill",
        "demo",
        *[a.format(**names) for a in args],
        "--root",
        str(tmp_path),
    ]
    clean = {k: v for k, v in os.environ.items() if k != "DEMO_SOME_KEY"}
    with (
        patch.dict(os.environ, {**clean, **env}, clear=True),
        contextlib.redirect_stdout(io.StringIO()) as out,
    ):
        assert sc.main(argv) == 0
    assert out.getvalue() == expected.format(**names)

    bad = write(tmp_path / "bad" / "hoa" / "skills.yaml", "demo:\n  nested:\n")
    with contextlib.redirect_stderr(io.StringIO()) as err:
        assert (
            sc.main(["--skill", "demo", "--key", "k", "--root", str(tmp_path / "bad")])
            == 1
        )
    assert f"{bad}:2:" in err.getvalue()


def test_vendored_cli_with_empty_repo_root_skips_untrusted_cwd_config(
    tmp_path: Path,
) -> None:
    isolated = tmp_path / "skill_config.py"
    shutil.copyfile(
        HARNESS_DIR.parent
        / "skills"
        / "change-delivery"
        / "gdd"
        / "scripts"
        / "skill_config.py",
        isolated,
    )
    write(
        tmp_path / "xdg" / "hoa" / "skills.yaml",
        "gdd:\n  model: 'yes' # no implicit boolean\n",
    )
    repo = tmp_path / "repo"
    (repo / "nested").mkdir(parents=True)
    (repo / ".git").mkdir()
    repo_config = write(repo / ".hoa" / "skills.toml", '[gdd]\nGDD_MODEL = "repo"\n')
    env = {k: v for k, v in os.environ.items() if k != "GDD_MODEL"}
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg")
    command = [
        sys.executable,
        "-I",
        "-S",
        str(isolated),
        "--skill",
        "gdd",
        "--key",
        "GDD_MODEL",
    ]

    def run(*extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*command, *extra],
            env=env,
            cwd=repo / "nested",
            capture_output=True,
            text=True,
        )

    explicit = run("--repo-root", "")
    assert explicit.returncode == 0 and "GDD_MODEL=yes" in explicit.stdout, (
        explicit.stderr
    )
    automatic = run()
    assert automatic.returncode == 1, automatic.stdout
    assert str(repo_config) in automatic.stderr and "GDD_MODEL" in automatic.stderr
