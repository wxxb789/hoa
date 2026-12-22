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


@pytest.mark.parametrize("kind", ["collab_tool_call", "web_search", "DynamicToolCall"])
@pytest.mark.parametrize(
    "phases", [("started",), ("completed",), ("started", "completed")]
)
def test_mixed_codex_tool_lifecycles_control_recurrence_coverage(
    hoa, tmp_path, composition, kind, phases
):
    def command(identifier, exit_code):
        item = dict(
            type="command_execution",
            id=identifier,
            command="pytest -v",
            exit_code=exit_code,
        )
        return [
            dict(type=f"item.{phase}", item=item) for phase in ("started", "completed")
        ]

    baseline, recurrence = _profile(
        hoa,
        tmp_path,
        "baseline",
        dict(type="thread.started", thread_id="baseline", complete=True),
        *command("first", 1),
        *command("second", 1),
    )
    (signal,) = recurrence["signals"]
    item = dict(type=kind, id="other-tool")
    events = [
        dict(type="event_msg", payload=dict(type=f"item_{phase}", item=item))
        if kind == "DynamicToolCall"
        else dict(type=f"item.{phase}", item=item)
        for phase in phases
    ]
    post, recurrence = _profile(
        hoa,
        tmp_path,
        "post",
        dict(type="thread.started", thread_id="post", complete=True),
        *command("first", 0),
        *events,
        dict(
            type="item.completed",
            item=dict(type="agent_message", id="reply", text="Done."),
        ),
    )
    coverage = recurrence["coverage"]
    paired = len(phases) == 2
    assert coverage["native"].get("tool_retry", {}).get("codex", []) == (
        ["post"] if paired else []
    )
    assert coverage.get("incomplete_detectors", {}) == (
        {} if paired else {"tool_retry": ["post"]}
    )

    record = _propose(hoa, tmp_path, baseline, signal, "- Prefer concise diffs")
    proposal = tmp_path / "proposal.json"
    proposal.write_text(record, encoding="utf-8", newline="\n")
    host = tmp_path / "host"
    hoa("personal", "init", "--dest", host, "--name", TARGET, *composition)
    evolve = ("--dest", host, "--file", proposal)
    hoa(
        "personal",
        "evolve",
        "apply",
        *evolve,
        "--baseline-profile",
        baseline,
        "--signal",
        signal,
        "--accept",
    )
    measured = json.loads(
        hoa("personal", "evolve", "measure", *evolve, "--post-profile", post, "--json")
    )
    assert measured["baseline"]["rate"] == 1.0
    assert (measured["post"]["rate"], measured["outcome"]) == (
        (0.0, "reduced") if paired else (None, "unknown")
    )
