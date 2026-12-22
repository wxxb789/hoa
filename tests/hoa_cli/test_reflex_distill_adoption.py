"""Distill retirement advice must not mutate a personal skill through Reflect."""

import json

from hoa_cli.cli import main
from hoa_cli.personal.proposal import is_pending_proposal, validate_proposal_record
from hoa_cli.reflex.distill import distill


def test_distill_retirement_advice_is_refused_by_both_apply_commands(tmp_path, capsys):
    def run(*args):
        code = main(list(map(str, args)))
        captured = capsys.readouterr()
        assert code == 0, captured.err
        return captured.out

    target = "release-flow"
    rule = "Report status in five bullets."
    catalog = tmp_path / "catalog"
    capability = catalog / "engineering" / "release-notes"
    capability.mkdir(parents=True)
    (capability / "SKILL.md").write_text(
        "---\nname: release-notes\ndescription: Draft release notes.\n"
        "metadata:\n  revision: '1'\n  kind: entry\n  areas: software-development\n"
        "  targets: runtime-agnostic\n  summary: Draft release notes.\n---\n"
        "\n# Release notes\n\nDraft release notes.\n",
        encoding="utf-8",
    )
    dest = tmp_path / "host"
    run(
        "personal", "init", "--dest", dest, "--name", target,
        "--source", catalog, "--capability", "release-notes",
        "--trigger", "Ship release", "--preference", rule,
    )
    skill = dest / target

    def skill_files():
        return {
            path.relative_to(skill): path.read_bytes()
            for path in skill.rglob("*")
            if path.is_file()
        }

    before = skill_files()
    assert f"- {rule}" in (skill / "SKILL.md").read_text(encoding="utf-8")

    packet = tmp_path / "incidents.json"
    packet_data = {
        "data_origin": "synthetic",
        "incidents": [
            {
                "incident_id": "status-length",
                "origin_fingerprint": f"origin-{index}",
                "source": "fixture",
                "ref": f"example-{index}",
                "summary": "A release status used the wrong number of bullets.",
            }
            for index in (1, 2)
        ],
        "minimal_repro": {"buggy": {"bullets": 4}, "fixed": {"bullets": 5}},
        "constraint": {"constraint_type": "test", "pointer": "/bullets", "equals": 5},
        "retire_prose": {
            "target_skill": target,
            "target_section": "Preferences",
            "target_text": rule,
            "positive_examples": [{"prompt": "Ship release", "expected_match": True}],
            "hard_negatives": [{"prompt": "Sort groceries", "expected_match": False}],
        },
    }
    packet.write_text(json.dumps(packet_data), encoding="utf-8")
    record = distill(packet)["retire_prose"]["proposal"]
    assert validate_proposal_record(record) == record
    assert record["pending_suggestions"] == [record["proposed_markdown"]]
    assert "action" not in record
    assert is_pending_proposal(record)
    proposal = tmp_path / "proposal.json"
    proposal.write_text(json.dumps(record), encoding="utf-8")

    session = tmp_path / "baseline.jsonl"
    baseline = {
        "session_id": "before",
        "complete": True,
        "signals": [{"id": "status-length", "kind": "correction", "summary": rule}],
    }
    session.write_text(json.dumps(baseline) + "\n", encoding="utf-8")
    profile = tmp_path / "profile.json"
    profile.write_text(
        run("mirror", "profile", "--session", session, "--data-origin", "synthetic", "--json"),
        encoding="utf-8",
    )

    args = ["--dest", str(dest), "--file", str(proposal)]
    for command in (
        ["personal", "apply", *args, "--apply"],
        [
            "personal", "evolve", "apply", *args, "--accept",
            "--baseline-profile", str(profile), "--signal", "status-length",
        ],
    ):
        assert main(command) != 0
        captured = capsys.readouterr()
        assert "pending_suggestions are advisory and cannot be adopted" in captured.err
        assert skill_files() == before
