"""CLI regressions for command casing and Codex tool lifecycle coverage."""

import json

import pytest

from hoa_cli.cli import main

TARGET = "release-flow"
TRIGGER = "Ship release"


@pytest.fixture
def hoa(capsys):
    def run(*args, reject=False):
        code = main(list(map(str, args)))
        captured = capsys.readouterr()
        if reject:
            assert code != 0 and "bounded" in captured.err
        else:
            assert code == 0, captured.err
        return captured.out

    return run


@pytest.fixture
def composition(tmp_path):
    catalog = tmp_path / "catalog"
    package = catalog / "skills" / "engineering" / "release-notes"
    package.mkdir(parents=True)
    (package / "SKILL.md").write_text(
        "---\nname: release-notes\ndescription: Draft release notes.\n"
        "metadata:\n  revision: '1'\n  kind: entry\n  areas: software-development\n"
        "  targets: runtime-agnostic\n  summary: Draft release notes.\n---\n\n"
        "# Release notes\n\nDraft release notes.\n",
        encoding="utf-8",
        newline="\n",
    )
    return ("--source", catalog, "--capability", "release-notes", "--trigger", TRIGGER)


def _profile(hoa, tmp_path, session_id, *rows):
    session = tmp_path / f"{session_id}.jsonl"
    session.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows))
    raw = hoa(
        "mirror",
        "profile",
        "--session",
        session,
        "--data-origin",
        "synthetic",
        "--json",
    )
    profile = tmp_path / f"{session_id}.json"
    profile.write_text(raw, encoding="utf-8", newline="\n")
    return profile, json.loads(raw)["proof"]["recurrence"]


def _propose(hoa, tmp_path, profile, signal, markdown, *, reject=False):
    text = tmp_path / "proposal.md"
    text.write_text(markdown, encoding="utf-8", newline="\n")
    return hoa(
        "mirror",
        "propose",
        "--profile",
        profile,
        "--signal",
        signal,
        "--id",
        "release-preference",
        "--title",
        "Refine release preferences",
        "--rationale",
        "Repeated observations show friction",
        "--target-skill",
        TARGET,
        "--target-section",
        "Preferences",
        "--action",
        "add",
        "--markdown",
        text,
        "--example",
        TRIGGER,
        "--hard-negative",
        "Sort groceries",
        reject=reject,
    )


@pytest.mark.parametrize(
    "directive", ["Use pytest -v", "Use pytest -V", "Use PYTEST -v"]
)
@pytest.mark.parametrize(
    "entry", ["init", "create", "personal-apply", "evolve-apply", "mirror-propose"]
)
def test_preference_command_requires_exact_executable_and_flag(
    hoa, tmp_path, composition, directive, entry
):
    reject = directive != "Use pytest -v"
    host = tmp_path / "host"
    skill = host / TARGET / "SKILL.md"
    init = ("personal", "init", "--dest", host, "--name", TARGET, *composition)
    markdown = f"- {directive}"
    before = None
    if entry == "init":
        hoa(*init, "--preference", directive, reject=reject)
    else:
        signal = "release-format"
        profile, _ = _profile(
            hoa,
            tmp_path,
            "baseline",
            dict(
                session_id="baseline",
                complete=True,
                signals=[
                    dict(
                        id=signal,
                        kind="correction",
                        summary="Corrected release formatting.",
                    )
                ],
            ),
        )
        if entry == "mirror-propose":
            raw = _propose(hoa, tmp_path, profile, signal, markdown, reject=reject)
            if not reject:
                assert json.loads(raw)["proposed_markdown"] == markdown
            return

        record = json.loads(
            _propose(hoa, tmp_path, profile, signal, "- Prefer concise diffs")
        )
        proposal = tmp_path / "proposal.json"
        apply = ("--dest", host, "--file", proposal)
        evolve = (
            "personal",
            "evolve",
            "apply",
            *apply,
            "--baseline-profile",
            profile,
            "--signal",
            signal,
            "--accept",
        )
        if entry == "create":
            proposal.write_bytes(json.dumps(record).encode())
            hoa(
                *evolve,
                "--create",
                *composition,
                "--preference",
                directive,
                reject=reject,
            )
        else:
            hoa(*init)
            before = skill.read_bytes()
            record["proposed_markdown"] = markdown
            if entry == "personal-apply":
                record.pop("action")
            proposal.write_bytes(json.dumps(record).encode())
            if entry == "personal-apply":
                hoa("personal", "apply", *apply, "--apply", reject=reject)
            else:
                hoa(*evolve, reject=reject)

    if not reject:
        assert markdown.encode() in skill.read_bytes().splitlines()
    elif before is None:
        assert not host.exists()
    else:
        assert skill.read_bytes() == before


