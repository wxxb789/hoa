#!/usr/bin/env python3
"""Offline tests for check_skill_links: sibling and skill-relative references.

Run: python scripts/test_check_skill_links.py
Builds synthetic skills/ trees under .tmp-artifacts/; `gate:skill-links` runs the
check against this repository's own skills.
"""
from __future__ import annotations

import importlib.util
import io
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True
SCRIPT = Path(__file__).resolve().parent / "check_skill_links.py"
ARTIFACTS = SCRIPT.parent.parent / ".tmp-artifacts" / "skill-links-tests"
sys.path.insert(0, str(SCRIPT.parent))
spec = importlib.util.spec_from_file_location("check_skill_links", SCRIPT)
links = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = links  # dataclass field resolution needs the module registered
spec.loader.exec_module(links)


def make_temp_root() -> Path:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=ARTIFACTS))


class CheckSkillLinksTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_temp_root()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.skills = self.tmp / "skills"
        self.skills.mkdir()

    def skill(self, name: str, body: str = "", files: dict[str, str] | None = None,
              category: str = "engineering") -> Path:
        directory = self.skills / category / name
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(f"---\nname: {name}\n---\n{body}\n",
                                            encoding="utf-8")
        for relative, text in (files or {}).items():
            path = directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return directory

    def run_main(self):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(links, "SKILLS", self.skills), \
             redirect_stdout(out), redirect_stderr(err):
            code = links.main([])
        return code, out.getvalue(), err.getvalue()

    def test_sibling_references_resolve_relative_to_their_own_file(self):
        self.skill("child", files={"references/table.md": "rows\n"})
        self.skill("parent", "Read ../child/SKILL.md (relative to this skill's directory), "
                             "see [rows](../child/references/table.md#a) and "
                             "../child/references/<kind>/; not links: gh api .../contents/, "
                             "skills/x/../y/z, ../name and ../../../scripts/tool.py.",
                   files={"references/phases/one.md": "See ../../../child/SKILL.md.",
                          "references/transport.md": "Also ../../child/SKILL.md."})
        code, out, err = self.run_main()
        self.assertEqual(code, 0, out + err)
        self.assertIn("sibling references OK", out)

    def test_broken_sibling_references_fail(self):
        self.skill("child")
        self.skill("parent", "Read `../gone/SKILL.md` and ../child/references/old.md.",
                   files={"references/x.md": "Read ../child/SKILL.md and ../local/notes.md.",
                          "references/local/notes.md": "own file\n",
                          "references/phases/one.md": "Read ../child/SKILL.md."})
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual(len(out.splitlines()), 4, out)
        self.assertIn("skills/engineering/parent/SKILL.md:4: ../gone/SKILL.md names no sibling skill", out)
        self.assertIn("../child/references/old.md does not exist in skills/engineering/child/", out)
        self.assertIn("skills/engineering/parent/references/x.md:1: ../child/SKILL.md resolves inside "
                      "the skill; paths are relative to the file holding them, so the "
                      "sibling is ../../child/", out)
        self.assertIn("skills/engineering/parent/references/phases/one.md:1: ../child/SKILL.md resolves "
                      "inside the skill; paths are relative to the file holding them, so the "
                      "sibling is ../../../child/", out)
        self.assertIn("4 error(s)", err)

    def test_cross_category_reference_fails_after_a_move(self):
        self.skill("child")
        self.skill("parent", "Read ../child/SKILL.md.")
        code, out, err = self.run_main()
        self.assertEqual(code, 0, out + err)
        (self.skills / "productivity").mkdir()
        shutil.move(self.skills / "engineering" / "child", self.skills / "productivity" / "child")
        code, out, err = self.run_main()
        self.assertEqual(code, 1, out + err)
        self.assertIn("skills/engineering/parent/SKILL.md:4: ../child/SKILL.md is a "
                      "cross-category reference to skills/productivity/child/SKILL.md", out)

    def test_explicit_category_traversal_fails(self):
        self.skill("child")
        self.skill("moved", category="productivity")
        self.skill("parent", "Read ../child/SKILL.md and ../../engineering/child/SKILL.md "
                             "and ../../productivity/moved/SKILL.md.")
        code, out, err = self.run_main()
        self.assertEqual(code, 1, out + err)
        self.assertIn("../../engineering/child/SKILL.md climbs above engineering/ and resolves "
                      "to skills/engineering/child/SKILL.md", out)
        self.assertIn("../../productivity/moved/SKILL.md climbs above engineering/ and resolves "
                      "to skills/productivity/moved/SKILL.md", out)

    def test_sibling_suffix_that_escapes_the_sibling_fails(self):
        self.skill("child")
        self.skill("other")
        self.skill("parent", "Read ../child/../../other/SKILL.md.")
        code, out, err = self.run_main()
        self.assertEqual(code, 1, out + err)
        self.assertIn("../child/../../other/SKILL.md escapes skills/engineering/child/ through "
                      "'../../other/SKILL.md'", out)

    def test_cross_category_target_reached_through_references_fails(self):
        self.skill("child", category="productivity")
        self.skill("parent", files={"references/x.md":
                                    "See ../references/../../../productivity/child/SKILL.md."})
        code, out, err = self.run_main()
        self.assertEqual(code, 1, out + err)
        self.assertIn("skills/engineering/parent/references/x.md:1: "
                      "../references/../../../productivity/child/SKILL.md climbs above engineering/ "
                      "and resolves to skills/productivity/child/SKILL.md", out)

    def test_document_outside_the_curated_root_is_ignored(self):
        self.skill("parent", "Read ../../engineering/../../docs/contributing.md.")
        (self.tmp / "docs").mkdir()
        (self.tmp / "docs" / "contributing.md").write_text("outside\n", encoding="utf-8")
        code, out, err = self.run_main()
        self.assertEqual(code, 0, out + err)
        self.assertIn("sibling references OK", out)

    def test_terminal_parent_segment_is_not_punctuation(self):
        self.skill("peer")
        self.skill("parent", "Read ../peer/..")
        code, out, err = self.run_main()
        self.assertEqual(code, 1, out + err)
        self.assertIn("skills/engineering/parent/SKILL.md:4: ../peer/.. escapes "
                      "skills/engineering/peer/ through '..'", out)

    PEP_723 = "# /// script\n# requires-python = \">=3.13\"\n# dependencies = []\n# ///\n"

    def test_script_commands_that_follow_the_uv_convention_pass(self):
        self.skill("other", files={"scripts/shared.py": self.PEP_723})
        self.skill("tool", "Without uv: run the script with `python3` (`python` on Windows).\n"
                           "```bash\nuv run scripts/run.py --flag\n"
                           "uv run \"$TOOL_DIR/scripts/run.py\" x\n"
                           "uv run tool/scripts/run.py\n"
                           "uv run --no-project --with pyyaml python - <<'PY'\n"
                           "uv run --no-project python scripts/plain.py\n"
                           "python3 -c 'import sys'\npython3 scripts/test_run.py\n"
                           "python3 <repo>/tools/own.py\n```\n"
                           "Run `uv run ../other/scripts/shared.py`; prose python3 scripts/plain.py.",
                   files={"scripts/run.py": "#!/usr/bin/env -S uv run --script\n" + self.PEP_723,
                          "scripts/plain.py": "print()\n",
                          "scripts/test_run.py": "#!/usr/bin/env python3\n",
                          "scripts/tests/stub.py": "#!/usr/bin/env python3\n",
                          "scripts/probe.sh": "# python3 in a comment\n"
                                              "uv run --no-project python - <<'PY'\nPY\n",
                          "references/x.md": "`uv run scripts/run.py`"})
        code, out, err = self.run_main()
        self.assertEqual(code, 0, out + err)
        self.assertIn("script commands OK", out)

    def test_script_commands_that_break_the_uv_convention_fail(self):
        self.skill("tool", "```bash\nuv run --with pyyaml scripts/plain.py\n"
                           "uv run scripts/gone.py\npython -B scripts/run.py --x\n"
                           "uv run scripts/run.py && uv run \"$(uv run scripts/plain.py scope)\"\n"
                           "uv run --with pyyaml python -c 'import yaml'\n```\n"
                           "Measure with `python3\nscripts/run.py draft.md`.",
                   files={"scripts/run.py": self.PEP_723, "scripts/plain.py": "print()\n",
                          "scripts/legacy.py": "#!/usr/bin/env python3\n" + self.PEP_723,
                          "scripts/probe.sh": "#!/bin/sh\npython3 - \"$KEY\" <<'PY'\nPY\n"})
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual(out.splitlines(), [
            "skills/engineering/tool/SKILL.md:5: uv run target skills/engineering/tool/scripts/plain.py "
            "has no PEP 723 '# /// script' block",
            "skills/engineering/tool/SKILL.md:6: uv run target scripts/gone.py does not resolve to a "
            "file under skills/",
            "skills/engineering/tool/SKILL.md:7: bare python runs skills/engineering/tool/scripts/run.py; "
            "write uv run scripts/run.py",
            "skills/engineering/tool/SKILL.md:8: uv run target skills/engineering/tool/scripts/plain.py "
            "has no PEP 723 '# /// script' block",
            "skills/engineering/tool/SKILL.md:9: uv run python without --no-project syncs the user's "
            "project; write uv run --no-project python",
            "skills/engineering/tool/SKILL.md:11: bare python runs skills/engineering/tool/scripts/run.py; "
            "write uv run scripts/run.py",
            "skills/engineering/tool/scripts/legacy.py:1: shebang '#!/usr/bin/env python3' bypasses uv; "
            "write #!/usr/bin/env -S uv run --script",
            "skills/engineering/tool/scripts/probe.sh:2: bare python in a launcher; write uv run "
            "<script> or uv run --no-project python",
        ])
        self.assertIn("8 error(s)", err)

    def test_script_broken_reference_link_fails(self):
        self.skill("tool", "",
                   files={"references/real.md": "ok\n",
                          "scripts/probe.sh": "#!/bin/sh\n# See references/real.md and references/missing.md\n"})
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("scripts/probe.sh:2: script references missing references/missing.md", out)
        self.assertNotIn("references/real.md", out)

    def test_nested_fences_odd_backticks_and_shlex_command_bypasses(self):
        self.skill(
            "tool",
            "\n".join(
                [
                    "````markdown",
                    "```bash",
                    "python3 -X utf8 scripts/run.py",
                    "```",
                    "````",
                    "",
                    "Odd backtick ``python3 -X utf8 scripts/run.py # `tick` `` and `unclosed \"quote`.",
                    "",
                    "```bash",
                    "python3 -X utf8 scripts/run.py",
                    'uv run "scripts/my check.py"',
                    'uv run "scripts/missing space.py"',
                    "echo 'unclosed quote should not crash",
                    "```",
                ]
            ),
            files={
                "scripts/run.py": self.PEP_723,
                "scripts/my check.py": "print('no pep 723')\n",
            },
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        lines = out.splitlines()
        self.assertTrue(
            any("SKILL.md:13: bare python runs skills/engineering/tool/scripts/run.py" in line for line in lines),
            out,
        )
        self.assertTrue(
            any(
                "SKILL.md:14: uv run target skills/engineering/tool/scripts/my check.py has no PEP 723"
                in line
                for line in lines
            ),
            out,
        )
        self.assertTrue(
            any(
                "SKILL.md:15: uv run target scripts/missing space.py does not resolve to a file under skills/"
                in line
                for line in lines
            ),
            out,
        )
        self.assertTrue(
            any("SKILL.md:10: bare python runs skills/engineering/tool/scripts/run.py" in line for line in lines),
            out,
        )
        self.assertTrue(
            any("SKILL.md:6: bare python runs skills/engineering/tool/scripts/run.py" in line for line in lines),
            out,
        )

    def test_uv_run_quoted_script_with_spaces_passes_when_pep723_present(self):
        self.skill(
            "tool",
            '```bash\nuv run "scripts/my check.py" --flag\n'
            'uv run "$(dirname "$S")/scripts/my check.py"\n```\n',
            files={"scripts/my check.py": self.PEP_723},
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 0, out + err)
        self.assertIn("script commands OK", out)

    def test_shlex_separators_windows_paths_uv_arity_combined_python_flags_and_multiline_lines(self):
        self.skill(
            "tool",
            "\n".join(
                [
                    "```bash",
                    "(echo ok); python scripts/run.py",
                    'echo "&&" python scripts/run.py',
                    "uv run --script scripts/plain.py",
                    "uv run --python-platform windows scripts/plain.py",
                    "python3 -uX utf8 scripts/run.py",
                    "```",
                    "",
                    "```powershell",
                    r"python scripts\worktree-scope.py",
                    "```",
                    "",
                    'Inline windows `python scripts\\worktree-scope.py` and',
                    '[link](a.md "multi',
                    'line title") `python3 -uX utf8 scripts/run.py`.',
                ]
            ),
            files={
                "scripts/run.py": self.PEP_723,
                "scripts/plain.py": "print('plain')\n",
                "scripts/worktree-scope.py": self.PEP_723,
            },
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        lines = out.splitlines()
        # Line 5: (echo ok); python scripts/run.py (adj separator `);`)
        self.assertTrue(any("SKILL.md:5: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Line 6: echo "&&" python scripts/run.py must NOT trigger (quoted separator is an arg to echo)
        self.assertFalse(any("SKILL.md:6:" in l for l in lines), out)
        # Line 7: uv run --script scripts/plain.py (--script is a boolean flag, not a value option!)
        self.assertTrue(any("SKILL.md:7: uv run target skills/engineering/tool/scripts/plain.py has no PEP 723" in l for l in lines), out)
        # Line 8: uv run --python-platform windows scripts/plain.py (--python-platform consumes 'windows')
        self.assertTrue(any("SKILL.md:8: uv run target skills/engineering/tool/scripts/plain.py has no PEP 723" in l for l in lines), out)
        # Line 9: python3 -uX utf8 scripts/run.py (combined short flags)
        self.assertTrue(any("SKILL.md:9: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Line 13: powershell fence Windows backslash path
        self.assertTrue(any("SKILL.md:13: bare python runs skills/engineering/tool/scripts/worktree-scope.py" in l for l in lines), out)
        # Line 16: inline code Windows backslash path
        self.assertTrue(any("SKILL.md:16: bare python runs skills/engineering/tool/scripts/worktree-scope.py" in l for l in lines), out)
        # Line 18: inline code after multiline link title reports exact line 18 (not line 16/17)
        self.assertTrue(any("SKILL.md:18: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)

    def test_uv_run_script_flag_and_platform_option_pass_with_pep723(self):
        self.skill(
            "tool",
            "```bash\nuv run --script scripts/run.py\nuv run --python-platform windows scripts/run.py\n```\n",
            files={"scripts/run.py": self.PEP_723},
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 0, out + err)
        self.assertIn("script commands OK", out)

    def test_dialect_escapes_bash_midtoken_hash_powershell_backtick_and_cmd_caret(self):
        self.skill(
            "tool",
            "\n".join(
                [
                    "```bash",
                    "echo foo#bar ; python3 scripts/run.py",
                    "echo ok # comment ; python3 scripts/run.py",
                    "```",
                    "",
                    "```powershell",
                    r'echo `; python scripts\run.py',
                    r'echo "hello `"world`"" ; python scripts\run.py',
                    "```",
                    "",
                    "```cmd",
                    r"echo ^&^& python scripts\run.py",
                    r"echo foo#bar && python scripts\run.py",
                    r"REM python scripts\run.py",
                    "```",
                ]
            ),
            files={"scripts/run.py": self.PEP_723},
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        lines = out.splitlines()
        # Line 5: bash mid-token `#` is NOT a comment, so `; python3 scripts/run.py` IS flagged
        self.assertTrue(any("SKILL.md:5: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Line 6: bash token-start `#` IS a comment, must NOT flag
        self.assertFalse(any("SKILL.md:6:" in l for l in lines), out)
        # Line 10: powershell backtick-escaped `;` is a literal argument to echo, must NOT flag
        self.assertFalse(any("SKILL.md:10:" in l for l in lines), out)
        # Line 11: powershell backtick-escaped quotes close cleanly before `; python scripts\run.py`, MUST flag
        self.assertTrue(any("SKILL.md:11: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Line 15: cmd caret-escaped `^&^&` is literal, must NOT flag
        self.assertFalse(any("SKILL.md:15:" in l for l in lines), out)
        # Line 16: cmd does not treat `#` as comment, so `&& python scripts\run.py` MUST flag
        self.assertTrue(any("SKILL.md:16: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Line 17: cmd `REM` comment must NOT flag
        self.assertFalse(any("SKILL.md:17:" in l for l in lines), out)

    def test_r3_comment_apostrophes_cmd_at_rem_semicolon_and_whitespace_fence_info(self):
        self.skill(
            "tool",
            "\n".join(
                [
                    "```bash",
                    "python3 scripts/run.py # don't skip this command",
                    "```",
                    "",
                    "```powershell",
                    r"python scripts\run.py # can't skip powershell either",
                    "```",
                    "",
                    "```cmd",
                    r"@REM don't run & python scripts\run.py",
                    r"echo a; python scripts\run.py",
                    r"echo ok & @REM trailing & python scripts\run.py",
                    "```",
                    "",
                    "```   ",
                    "python3 scripts/run.py",
                    "```",
                ]
            ),
            files={"scripts/run.py": self.PEP_723},
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        lines = out.splitlines()
        # Line 5: bash command before `# don't ...` comment MUST still be checked and flagged
        self.assertTrue(any("SKILL.md:5: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Line 9: powershell command before `# can't ...` comment MUST still be checked and flagged
        self.assertTrue(any("SKILL.md:9: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Line 13: cmd `@REM ... & python` comments out rest of line including `&`, must NOT flag
        self.assertFalse(any("SKILL.md:13:" in l for l in lines), out)
        # Line 14: cmd `;` is NOT a command separator, so `echo a; python ...` is one echo cmd, must NOT flag
        self.assertFalse(any("SKILL.md:14:" in l for l in lines), out)
        # Line 15: cmd `@REM` after `&` comments out trailing `& python`, must NOT flag
        self.assertFalse(any("SKILL.md:15:" in l for l in lines), out)
        # Line 19: whitespace-only fence info (` ```   `) must NOT raise IndexError and still checks body
        self.assertTrue(any("SKILL.md:19: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)

    def test_r4_cmd_rem_rules_powershell_block_comments_and_wrapper_value_flags(self):
        self.skill(
            "tool",
            "\n".join(
                [
                    "```cmd",
                    r"@REM&python scripts\run.py",
                    r"REM. & python scripts\run.py",
                    "```",
                    "",
                    "```powershell",
                    r"python scripts\run.py <# don't skip this #>",
                    r"<# can't break #> python scripts\run.py",
                    "```",
                    "",
                    "```bash",
                    "env -u FOO python3 scripts/run.py",
                    "sudo -u nobody python3 scripts/run.py",
                    "timeout -s TERM 10s python3 scripts/run.py",
                    "```",
                ]
            ),
            files={"scripts/run.py": self.PEP_723},
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        lines = out.splitlines()
        # Line 5: `@REM&python ...` is a comment in native cmd.exe, must NOT flag
        self.assertFalse(any("SKILL.md:5:" in l for l in lines), out)
        # Line 6: `REM. & python ...` runs `python` in native cmd.exe, MUST flag
        self.assertTrue(any("SKILL.md:6: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Line 10 & 11: PowerShell `<# don't ... #>` block comments stripped before lexing, MUST flag both
        self.assertTrue(any("SKILL.md:10: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        self.assertTrue(any("SKILL.md:11: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Line 15, 16, 17: wrapper value-taking options skipped cleanly, MUST flag all three
        self.assertTrue(any("SKILL.md:15: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        self.assertTrue(any("SKILL.md:16: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        self.assertTrue(any("SKILL.md:17: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)

    def test_r5_cmd_rem_paren_quote_multiline_ps_block_comment_and_env_flags(self):
        self.skill(
            "tool",
            "\n".join(
                [
                    "```cmd",
                    r"REM) & python scripts\run.py",
                    r'REM"x" & python scripts\run.py',
                    "```",
                    "",
                    "```powershell",
                    "<#",
                    r"python scripts\run.py",
                    r"don't flag inside multiline comment",
                    r"#> python scripts\run.py",
                    "```",
                    "",
                    "```bash",
                    "env --block-signal python3 scripts/run.py",
                    "env -iu FOO python3 scripts/run.py",
                    "sudo -Eu nobody python3 scripts/run.py",
                    "```",
                ]
            ),
            files={"scripts/run.py": self.PEP_723},
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        lines = out.splitlines()
        # Line 5 & 6: native cmd.exe runs `& python` after `REM)` and `REM"x"`, MUST flag both
        self.assertTrue(any("SKILL.md:5: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        self.assertTrue(any("SKILL.md:6: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Line 11 (inside multiline `<# ... #>`) must NOT flag; line 13 (after `#>`) MUST flag with exact line 13
        self.assertFalse(any("SKILL.md:11:" in l for l in lines), out)
        self.assertTrue(any("SKILL.md:13: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Line 17, 18, 19: optional-arg `--block-signal` and clustered `-iu`/`-Eu` MUST flag all three
        self.assertTrue(any("SKILL.md:17: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        self.assertTrue(any("SKILL.md:18: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        self.assertTrue(any("SKILL.md:19: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)

    def test_r6_powershell_midtoken_and_herestring_block_comment_literals(self):
        self.skill(
            "tool",
            "\n".join(
                [
                    "```powershell",
                    r"echo foo<#literal ; python scripts\run.py",
                    "$s = @'",
                    "<# not a block comment",
                    "'@",
                    r"python scripts\run.py",
                    '$d = @"',
                    "<# also not a block comment",
                    '"@',
                    r"python scripts\run.py",
                    r'echo "<# quoted" ; python scripts\run.py',
                    r"{<# real block comment don't skip #> python scripts\run.py }",
                    "```",
                ]
            ),
            files={"scripts/run.py": self.PEP_723},
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        lines = out.splitlines()
        # Line 5: `foo<#literal` is mid-token (not a comment), so `; python scripts\run.py` MUST flag
        self.assertTrue(any("SKILL.md:5: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Line 9: after single-quoted here-string containing `<#`, `python scripts\run.py` MUST flag
        self.assertTrue(any("SKILL.md:9: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Line 13: after double-quoted here-string containing `<#`, `python scripts\run.py` MUST flag
        self.assertTrue(any("SKILL.md:13: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Line 14: `<#` inside double-quoted string does not open comment, `; python` MUST flag
        self.assertTrue(any("SKILL.md:14: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Line 15: `<# ... #>` right after `{` IS a real block comment; following `python` MUST flag
        self.assertTrue(any("SKILL.md:15: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)

    def test_r7_powershell_comma_comment_herestring_comment_closer_and_braced_variable(self):
        self.skill(
            "tool",
            "\n".join(
                [
                    "```powershell",
                    r"echo foo,<# don't break #>bar ; python scripts\run.py",
                    "$s = @'",
                    "<# inside here-string",
                    "'@# note after closer",
                    r"python scripts\run.py",
                    '$d = @"',
                    "<# inside double here-string",
                    r'"@; python scripts\run.py',
                    r"python ${PSScriptRoot}/scripts/run.py",
                    r"python ${PSScriptRoot}\scripts\run.py",
                    "```",
                ]
            ),
            files={"scripts/run.py": self.PEP_723},
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        lines = out.splitlines()
        # Line 5: `,` before `<# don't break #>` is a valid PowerShell comment start; `; python` MUST flag
        self.assertTrue(any("SKILL.md:5: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Line 9: `'@# note` closes the here-string cleanly; following `python` MUST flag
        self.assertTrue(any("SKILL.md:9: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Line 12: `"@; python` closes the here-string and runs `python` on the same line; MUST flag
        self.assertTrue(any("SKILL.md:12: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Line 13 & 14: `${PSScriptRoot}/scripts/run.py` and `${PSScriptRoot}\scripts\run.py` stay intact; MUST flag both
        self.assertTrue(any("SKILL.md:13: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        self.assertTrue(any("SKILL.md:14: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)

    def test_r8_powershell_plus_minus_comment_glued_herestring_and_complex_braced_vars(self):
        self.skill(
            "tool",
            "\n".join(
                [
                    "```powershell",
                    r"Write-Output value+<# ; python scripts\run.py",
                    r"Write-Output value+#notcomment ; python scripts\run.py",
                    r"Write-Output value-<# ; python scripts\run.py",
                    r"Write-Output value-#notcomment ; python scripts\run.py",
                    'Write-Output x@"',
                    r"python scripts\run.py",
                    '"@',
                    r"python scripts\run.py",
                    r"python ${script:Working Dir}/scripts/run.py",
                    r"python ${my;dir}/scripts/run.py",
                    r"python ${my,<#dir}/scripts/run.py",
                    r"python ${my#dir}/scripts/run.py",
                    "```",
                ]
            ),
            files={"scripts/run.py": self.PEP_723},
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        lines = out.splitlines()
        # Lines 5..8: `+`/`-` inside unquoted args do NOT start a comment (`<#` or `#`); `; python` MUST flag on all 4
        for ln in (5, 6, 7, 8):
            self.assertTrue(
                any(f"SKILL.md:{ln}: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines),
                f"missing line {ln} in:\n{out}",
            )
        # Line 10 is inside the multiline generic argument `x@"\n...\n"@` (verified with pwsh), so line 10 must NOT flag;
        # line 12 (immediately after `"@`) MUST flag!
        self.assertFalse(any("SKILL.md:10:" in l for l in lines), out)
        self.assertTrue(any("SKILL.md:12: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Lines 13..16: `${script:Working Dir}`, `${my;dir}`, `${my,<#dir}`, `${my#dir}` stay intact; MUST flag all 4
        for ln in (13, 14, 15, 16):
            self.assertTrue(
                any(f"SKILL.md:{ln}: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines),
                f"missing line {ln} in:\n{out}",
            )

    def test_r9_powershell_expr_comments_typed_herestring_multiline_generic_and_escaped_braced_vars(self):
        self.skill(
            "tool",
            "\n".join(
                [
                    "```powershell",
                    r"$n=1+<# python scripts\run.py #>2",
                    r"$n=<# python scripts\run.py #>2",
                    r"$n=1+# python scripts\run.py",
                    '[string]$text=@"',
                    r"python scripts\run.py",
                    '"@',
                    '$text="prefix"+@"',
                    r"python scripts\run.py",
                    '"@',
                    'Write-Output x@"',
                    r"python scripts\run.py",
                    '"@',
                    r'python "${my"dir}/scripts/run.py"',
                    r"python ${my`}/dir}/scripts/run.py",
                    r'python "${my`}/dir}/scripts/run.py"',
                    "```",
                ]
            ),
            files={"scripts/run.py": self.PEP_723},
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        lines = out.splitlines()
        # Lines 5..16 are comments / here-string bodies / multiline generic arg body — NONE may false-flag!
        for ln in range(5, 17):
            self.assertFalse(
                any(f"SKILL.md:{ln}:" in l for l in lines),
                f"unexpected false-positive on line {ln} in:\n{out}",
            )
        # Lines 17..19: double-quoted `${my"dir}` and backtick-escaped `${my`}/dir}` MUST ALL flag!
        for ln in (17, 18, 19):
            self.assertTrue(
                any(f"SKILL.md:{ln}: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines),
                f"missing expected bare-python finding on line {ln} in:\n{out}",
            )

    def test_r10_powershell_indented_expr_herestring_and_paren_command_mode(self):
        self.skill(
            "tool",
            "\n".join(
                [
                    "```powershell",
                    r"  $n=1+<#",
                    r"python scripts\run.py",
                    r"  #>2",
                    '  $text=@"',
                    '"',
                    '"@',
                    r"python scripts\run.py",
                    r"(Write-Output value+#note); python scripts\run.py",
                    r"(Write-Output value+<#); python scripts\run.py",
                    r"(1+<# python scripts\run.py #>2); python scripts\run.py",
                    "```",
                ]
            ),
            files={"scripts/run.py": self.PEP_723},
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        lines = out.splitlines()
        # Line 6 is inside indented `$n=1+<# ... #>2` multiline comment — must NOT flag.
        self.assertFalse(any("SKILL.md:6:" in l for l in lines), out)
        # Line 11: real `python` right after indented `$text=@"\n"\n"@` MUST flag.
        self.assertTrue(any("SKILL.md:11: bare python runs skills/engineering/tool/scripts/run.py" in l for l in lines), out)
        # Lines 12..14: `(Write-Output value+#note); python`, `(Write-Output value+<#); python`,
        # and `(1+<# python ... #>2); python` MUST flag the trailing `python` (and only once on line 14).
        for ln in (12, 13, 14):
            hits = [l for l in lines if f"SKILL.md:{ln}: bare python runs skills/engineering/tool/scripts/run.py" in l]
            self.assertEqual(len(hits), 1, f"expected 1 hit on line {ln}, got {hits} in:\n{out}")

    def test_r11_powershell_assignment_command_rhs_and_paren_leading_block_comment(self):
        self.skill(
            "tool",
            "\n".join(
                [
                    "```powershell",
                    r"Write-Output x; $result = Write-Output value+#note; python scripts\run.py",
                    r"Write-Output x; $result = Write-Output value+<#; python scripts\run.py",
                    r"$result = <# lead #> Write-Output value+#note; python scripts\run.py",
                    r"(<# lead #> 1+<# python scripts\run.py #>2); python scripts\run.py",
                    r"(<# lead #> Write-Output value+#note); python scripts\run.py",
                    "```",
                ]
            ),
            files={"scripts/run.py": self.PEP_723},
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        lines = out.splitlines()
        # Lines 5..9: all 5 trailing `python scripts\run.py` commands MUST flag exactly once
        # (and line 8's inner `<# python scripts\run.py #>` comment must NOT false-flag).
        for ln in (5, 6, 7, 8, 9):
            hits = [l for l in lines if f"SKILL.md:{ln}: bare python runs skills/engineering/tool/scripts/run.py" in l]
            self.assertEqual(len(hits), 1, f"expected 1 hit on line {ln}, got {hits} in:\n{out}")

    def test_r15_powershell_smart_quote_herestrings_and_doubled_quotes(self):
        self.skill(
            "tool",
            "\n".join(
                [
                    "```powershell",
                    "@\u201c",
                    "data \u201d inside",
                    "python scripts/run.py",
                    "\u201d@",
                    "python scripts/run.py",
                    "@\u2018",
                    "data \u2019 inside",
                    "python scripts/run.py",
                    "\u2019@",
                    "python scripts/run.py",
                    "& \u2018py\u2019\u2018thon\u2019 scripts/run.py",
                    "& 'py''thon' scripts/run.py",
                    "& \u201cpy\u201d\u201cthon\u201d scripts/run.py",
                    '& "py""thon" scripts/run.py',
                    "```",
                ]
            ),
            files={"scripts/run.py": self.PEP_723},
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        lines = out.splitlines()
        # Lines 7 & 12 (inside smart-quote here-strings) and lines 15..18 (doubled quotes => py'thon / py"thon)
        # MUST NOT false-flag!
        for ln in (7, 12, 15, 16, 17, 18):
            self.assertFalse(any(f"SKILL.md:{ln}:" in l for l in lines), f"false positive on line {ln}:\n{out}")
        # Lines 9 & 14 (real `python scripts/run.py` right after closing smart-quote here-strings) MUST flag!
        for ln in (9, 14):
            hits = [l for l in lines if f"SKILL.md:{ln}: bare python runs skills/engineering/tool/scripts/run.py" in l]
            self.assertEqual(len(hits), 1, f"expected 1 hit on line {ln}, got {hits} in:\n{out}")

    def test_r16_powershell_doubled_smart_quote_preserves_second_codepoint(self):
        # Verified against pwsh 7.7.1: doubled smart quotes inside PowerShell quoted strings
        # preserve the second quote code point verbatim (e.g. U+2019 / U+201D, NOT ASCII `'` / `"`).
        smart_s = "scripts/a\u2019b.py"
        smart_d = "scripts/c\u201dd.py"
        self.skill(
            "tool",
            "\n".join(
                [
                    "```powershell",
                    "python \u2018scripts/a\u2019\u2019b.py\u2019",
                    "python \u201cscripts/c\u201d\u201dd.py\u201d",
                    "python 'scripts/a''b.py'",
                    "```",
                ]
            ),
            files={
                smart_s: self.PEP_723,
                smart_d: self.PEP_723,
            },
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        lines = out.splitlines()
        # Line 5 (`scripts/a’b.py` via `’’`) and line 6 (`scripts/c”d.py` via `””`) MUST resolve & flag;
        # line 7 (`scripts/a'b.py` via ASCII `''`) has no matching ASCII file and MUST NOT false-flag!
        self.assertTrue(any(f"SKILL.md:5: bare python runs skills/engineering/tool/{smart_s}" in l for l in lines), out)
        self.assertTrue(any(f"SKILL.md:6: bare python runs skills/engineering/tool/{smart_d}" in l for l in lines), out)
        self.assertFalse(any("SKILL.md:7:" in l for l in lines), out)

    def test_r14_powershell_curly_quotes_after_unary_operators(self):
        self.skill(
            "tool",
            "\n".join(
                [
                    "```powershell",
                    "$r = !\u201cstr\u201d<# python scripts\\run.py #>; python scripts\\run.py",
                    "$r = !\u201cstr\u201d+<# python scripts\\run.py #>2; python scripts\\run.py",
                    "$r = !\u2018str\u2019+<# python scripts\\run.py #>2; python scripts\\run.py",
                    "$r = +\u201c1\u201d+<# python scripts\\run.py #>2; python scripts\\run.py",
                    "$r = -\u20181\u2019+<# python scripts\\run.py #>2; python scripts\\run.py",
                    "```",
                ]
            ),
            files={"scripts/run.py": self.PEP_723},
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        lines = out.splitlines()
        for ln in (5, 6, 7, 8, 9):
            hits = [l for l in lines if f"SKILL.md:{ln}: bare python runs skills/engineering/tool/scripts/run.py" in l]
            self.assertEqual(len(hits), 1, f"expected 1 hit on line {ln}, got {hits} in:\n{out}")

    def test_r12_powershell_unary_operators_stay_in_expression_mode(self):
        self.skill(
            "tool",
            "\n".join(
                [
                    "```powershell",
                    r"$r = -not $x+<# note #>2; python scripts\run.py",
                    r"$r = -bnot $x+<# note #>2; python scripts\run.py",
                    r"$r = !$x+<# note #>2; python scripts\run.py",
                    r"$r = +$x+<# note #>2; python scripts\run.py",
                    r"$r = -$x+<# note #>2; python scripts\run.py",
                    r"(-not $x+<# python scripts\run.py #>2); python scripts\run.py",
                    "```",
                ]
            ),
            files={"scripts/run.py": self.PEP_723},
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        lines = out.splitlines()
        for ln in (5, 6, 7, 8, 9, 10):
            hits = [l for l in lines if f"SKILL.md:{ln}: bare python runs skills/engineering/tool/scripts/run.py" in l]
            self.assertEqual(len(hits), 1, f"expected 1 hit on line {ln}, got {hits} in:\n{out}")

    def test_r13_powershell_spaced_unary_plus_vs_bang_command(self):
        self.skill(
            "tool",
            "\n".join(
                [
                    "```powershell",
                    r"$r = + $x+<# note #>2; python scripts\run.py",
                    r"$r = - $x+<# note #>2; python scripts\run.py",
                    r"$r = ! $x+<# note #>2; python scripts\run.py",
                    r"$r = !cmd+#note; python scripts\run.py",
                    r"$r = !cmd+<# ; python scripts\run.py",
                    "```",
                ]
            ),
            files={"scripts/run.py": self.PEP_723},
        )
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        lines = out.splitlines()
        # Lines 5..7: spaced unary `+ $x`, `- $x`, `! $x` stay in expression mode so `<# note #>` is comment;
        # Lines 8..9: `!cmd+#note` and `!cmd+<#` are bare command invocations (argument mode), so trailing `; python` MUST flag!
        for ln in (5, 6, 7, 8, 9):
            hits = [l for l in lines if f"SKILL.md:{ln}: bare python runs skills/engineering/tool/scripts/run.py" in l]
            self.assertEqual(len(hits), 1, f"expected 1 hit on line {ln}, got {hits} in:\n{out}")


if __name__ == "__main__":
    unittest.main()
