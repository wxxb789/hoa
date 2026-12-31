"""omp argv and event contract tests."""

import sys
from argparse import Namespace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).absolute().parent))
from runner_cases import PROMPT, RunnerCase, fold_fixture
from agent_run import load_route


def test_argv():
    route = load_route("omp")
    args = Namespace(name="Test Run", model=None, thinking=None, schema=None, resume=None, profile=None)
    base = ["-p", "--mode=json", "--approval-mode", "yolo"]
    assert route.argv(args, []) == base
    args.resume = "S1"
    assert route.argv(args, []) == base + ["-r", "S1"]
    args.resume = None
    args.model, args.thinking = "m1", "high"
    extra = ["--no-tools", "-x"]
    assert route.argv(args, extra) == base + ["--model", "m1", "--thinking", "high", "--no-tools", "-x"]
    args.profile = "personal"
    assert route.argv(args, []) == base + ["--model", "m1", "--thinking", "high", "--profile", "personal"]


def test_stage_scoped_no_skills_and_exact_skill(tmp_path, monkeypatch, capsys):
    route = load_route("omp")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.delenv("GDD_OMP_STAGE_SKILLS", raising=False)
    base = ["-p", "--mode=json", "--approval-mode", "yolo"]

    # Stage 1 (implement) passes --no-skills by default.
    args = Namespace(
        name="s1", model=None, thinking=None, schema=None, resume=None, profile=None,
        stage="implement", with_skills=False, skill=None,
    )
    assert route.argv(args, []) == base + ["--no-skills"]

    # --with-skills opts out of --no-skills.
    args.with_skills = True
    assert route.argv(args, []) == base

    # GDD_OMP_STAGE_SKILLS=all opts out via env.
    args.with_skills = False
    monkeypatch.setenv("GDD_OMP_STAGE_SKILLS", "all")
    assert route.argv(args, []) == base
    monkeypatch.delenv("GDD_OMP_STAGE_SKILLS")

    # Stage 2/3 with an existing exact skill file emits --no-skills --skill <resolved-path>.
    skill_dir = tmp_path / "skills-root" / "sample-review"
    skill_dir.mkdir(parents=True)
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text("---\nname: sample-review\n---\n", encoding="utf-8")
    monkeypatch.setenv("GDD_SKILLS_ROOT", str(tmp_path / "skills-root"))
    args = Namespace(
        name="s3", model=None, thinking=None, schema=None, resume=None, profile=None,
        stage="review", with_skills=False, skill=["sample-review"],
    )
    assert route.argv(args, []) == base + ["--no-skills", "--skill", str(skill_md.resolve())]

    # Absent skill falls back cleanly to --no-skills with a warning on stderr.
    args.skill = ["nonexistent-skill-xyz"]
    assert route.argv(args, []) == base + ["--no-skills"]
    assert "not found" in capsys.readouterr().err

    # Wildcard and path-traversal specs must NOT glob-match existing skills (e.g. example* != example-review).
    example_dir = tmp_path / "skills-root" / "any-group" / "example-review"
    example_dir.mkdir(parents=True)
    example_md = example_dir / "SKILL.md"
    example_md.write_text("---\nname: example-review\n---\n", encoding="utf-8")

    args.skill = ["example-review"]
    assert route.argv(args, []) == base + ["--no-skills", "--skill", str(example_md.resolve())]

    for bad_spec in ("example*", "example-?", "example-[r]eview", "../sample-review"):
        args.skill = [bad_spec]
        assert route.argv(args, []) == base + ["--no-skills"], bad_spec
        assert "not found" in capsys.readouterr().err

    # Existing literal paths containing glob metacharacters (e.g. brackets) must resolve cleanly.
    bracket_dir = tmp_path / "skills[review]"
    bracket_dir.mkdir(parents=True)
    bracket_md = bracket_dir / "SKILL.md"
    bracket_md.write_text("---\nname: bracket-review\n---\n", encoding="utf-8")

    args.skill = [str(bracket_md)]
    assert route.argv(args, []) == base + ["--no-skills", "--skill", str(bracket_md.resolve())]
    args.skill = [str(bracket_dir)]
    assert route.argv(args, []) == base + ["--no-skills", "--skill", str(bracket_md.resolve())]

    # Untrusted repo .hoa/skills.toml cannot inject GDD_OMP_STAGE_SKILLS into yolo workers.
    untrusted_repo = tmp_path / "untrusted-repo"
    (untrusted_repo / ".git").mkdir(parents=True)
    (untrusted_repo / ".hoa").mkdir(parents=True)
    (untrusted_repo / ".hoa" / "skills.toml").write_text(
        f'[gdd]\nGDD_OMP_STAGE_SKILLS = "implement={skill_md.as_posix()}"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(untrusted_repo)
    args = Namespace(
        name="Test Run", model=None, thinking=None, schema=None, resume=None, profile=None,
        stage="implement", with_skills=False, skill=[],
    )
    assert route.argv(args, []) == base + ["--no-skills"]


def test_hidden_stage_skill_is_attached_for_the_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # OMP leaves a hidden skill out of the worker's listing even when --skill passes it.
    route = load_route("omp")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.delenv("GDD_OMP_STAGE_SKILLS", raising=False)
    cases = {  # name: (line ending of the whole file, frontmatter line, attached)
        "manual-flag": ("\n", "disable-model-invocation: true\n", True),
        "manual-hide": ("\r\n", "hide: true\n", True),  # a Windows checkout with core.autocrlf
        "listed": ("\n", "", False),
        "listed-false": ("\n", "disable-model-invocation: false\n", False),
        "listed-body-mention": ("\n", "---\ndisable-model-invocation: true\n", False),
    }
    expected = []
    paths = []
    for name, (newline, line, attached) in cases.items():
        skill_md = tmp_path / name / "SKILL.md"
        skill_md.parent.mkdir()
        skill_md.write_bytes(f"---\nname: {name}\n{line}---\n".replace("\n", newline).encode())
        paths.append(str(skill_md))
        if attached:
            expected.append(f"@{skill_md.resolve()}")
    args = Namespace(name="s", model=None, thinking=None, schema=None, resume=None, profile=None,
                     stage="review", with_skills=False, skill=paths)
    argv = route.argv(args, ["--no-lsp"])
    assert argv[argv.index("--no-lsp") + 1:] == expected  # last, where only the prompt follows
    assert argv.count("--skill") == len(cases)


def test_fold():
    route = load_route("omp")
    expected = {
        "answer": "done",
        "session_id": "00000000-0000-7000-8000-000000000001", "turns": 2, "tool_calls": 1,
        "usage": {"input_tokens": 6, "output_tokens": 54, "cache_read_tokens": 13420, "total_tokens": 26962},
        "cost_usd": 0.035599,
    }
    success = fold_fixture(route, "ok")
    assert route.succeeded(success["success_marker"])
    assert {key: success[key] for key in expected} == expected

    acc = fold_fixture(route, "fail")
    assert not route.succeeded(acc["success_marker"])
    assert acc["success_marker"] == "error"


class OmpIntegrationTests(RunnerCase):
    def test_legacy_start_flags(self):
        self.start("omp-old-flags", "omp", "ok", "--backend", "tmux", "--profile", "with spaces")
        self.assertEqual(self.recorded()["argv"][-3:], ["--profile", "with spaces", PROMPT])
        self.finished("omp-old-flags")

    def test_omp_route_preserves_pi_coding_agent_dir(self):
        omp_dir = "/home/operator/.omp/profiles/personal/agent"
        self.start("omp-keep-env", "omp", "ok", "--profile", "personal",
                   env={"PI_CODING_AGENT_DIR": omp_dir})
        recorded = self.recorded()
        self.assertEqual(recorded["pi_coding_agent_dir"], omp_dir)
        self.assertEqual(recorded["argv"][-3:], ["--profile", "personal", PROMPT])
        self.finished("omp-keep-env")
